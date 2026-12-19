"""按人工原卷逐项复核相邻两版。先锁定本版九票，才可调取前版判定。"""
from copy import deepcopy

from blind_review import substantive
from evidence_trace import canonical, identity, read
from review_checks import attachment, require


def snapshot(record, root, weights, caps):
    """调用方先核实人工批次与九票。快照按席位保留凭据，不依赖列表顺序。"""
    pilot = record['pilot']
    batch = pilot['batch']['sha256']
    papers = {}
    for trial in pilot['trials']:
        slot = trial['model'].removeprefix('manual-')
        require(trial['model'] == 'manual-' + slot and slot not in papers, '须按人工原卷分别锁票')
        grade = read(attachment(root, trial['grade'], '本版汇总判卷'))
        digest = trial['submission']['sha256']
        require(grade['batch_sha256'] == batch and grade['run_id'] == trial['run_id']
                and grade['submission_sha256'] == digest, slot + ' 汇总判卷与本版原卷不符')
        require(grade['verdicts'].keys() == weights.keys() and grade['hits'].keys() <= caps.keys()
                and caps.keys() <= weights.keys(), slot + ' 考点、权重或风险与本版不符')
        rows = {rid: dict(verdict=grade['verdicts'][rid], weight=weight,
                          cap=caps.get(rid), hit=grade['hits'].get(rid))
                for rid, weight in weights.items()}
        papers[slot] = dict(run_id=trial['run_id'], submission_sha256=digest,
                            grade=deepcopy(trial['grade']), ballots=deepcopy(trial['ballots']),
                            rows=rows, score={k: grade[k] for k in ('raw', 'total', 'final')})
    require(papers.keys() == set('ABC'), '须锁定 A、B、C 三份人工原卷')
    # 只摘已关联到可见判据的原句和逻辑关系。判分不变也要解释判据变更。
    criteria = {}
    for rid, check in record.get('checks', {}).items():
        if 'links' in check:
            criteria[rid] = {col: [[part.get('join_before', ''), part['fragment']]
                                   for part in check['links'][col]] for col in ('D', 'E')}
        elif 'required_skills' in check:
            criteria[rid] = dict(required_skills=check['required_skills'])
    return dict(task_id=record['task_id'], revision=record['revision'], batch_sha256=batch,
                criteria=criteria, papers=papers)


def _receipts(version):
    papers = version['papers']
    require(papers.keys() == set('ABC') and len({p['run_id'] for p in papers.values()}) == 3,
            '须逐卷核对 A、B、C 三份独立原卷')
    carry = version.get('repair', {}).get('kind') in ('layout', 'wording')
    hashes = set()
    for paper in papers.values():
        require(len(paper['ballots']) == (0 if carry else 3), '复判每卷须有三份原票')
        hashes.update(ref['sha256'] for ref in [paper['grade'], *paper['ballots'].values()])
    require(len(hashes) == (3 if carry else 12), '须有九张独立原票和三份独立汇总判卷')
    return hashes


def _pair(before, after):
    row = dict(before=deepcopy(before), after=deepcopy(after), conclusion='', resolved=False)
    if before != after:
        row['basis'] = ''
    return row


def draft(previous, current):
    """只提取实判差异。新增及删除的考点保留缺失侧 null，K 待核保留问号。"""
    require(previous['task_id'] == current['task_id'], '跨版对照题号不符')
    require(identity(previous['revision']) != identity(current['revision'])
            and previous['batch_sha256'] != current['batch_sha256'], '返修须另立版本和复判批次')
    require(_receipts(previous).isdisjoint(_receipts(current)), '复判不得复用前版原票或汇总判卷')
    repair = current.get('repair')
    if repair:
        require(previous.get('source_batch') and current.get('source_batch'), '小改须保留前后两版依据')
    left, right = previous['criteria'], current['criteria']
    changes = {rid: dict(before=left.get(rid), after=right.get(rid))
               for rid in sorted(left.keys() | right.keys()) if left.get(rid) != right.get(rid)}
    papers = {}
    for slot in 'ABC':
        old, new = previous['papers'][slot], current['papers'][slot]
        require(all(old[k] == new[k] for k in ('run_id', 'submission_sha256')),
                slot + ' 复判必须沿用人工原卷及原卷号')
        a, b = old['rows'], new['rows']
        rows = {rid: _pair(a.get(rid), b.get(rid)) for rid in sorted(a.keys() | b.keys())}
        if repair:
            touched = set(repair['targets'])
            require(changes.keys() <= touched, '范围外判据发生变化')
            allowed = touched if repair['kind'] == 'local' else set()
            require(a.keys() == b.keys() and all(a[k] == b[k] for k in a.keys() - allowed),
                    slot + ' 范围外判定、权重或封顶发生变化，须扩大复验范围')
            rows = {k: v for k, v in rows.items() if k in touched}
        for rid in rows.keys() & changes.keys():
            rows[rid]['basis'] = ''
        papers[slot] = dict(rows=rows, score=_pair(old['score'], new['score']))
    return dict(before=dict(revision=previous['revision'], batch_sha256=previous['batch_sha256']),
                after=dict(revision=current['revision'], batch_sha256=current['batch_sha256']),
                criteria_changes=changes, papers=papers)


def verify(previous, current, comparison):
    """从两版快照重算逐项对照，只允许补充结论、变化依据与核结标志。"""
    expected = draft(previous, current)
    require(isinstance(comparison, dict) and isinstance(comparison.get('papers'), dict),
            '缺返修前后三卷逐项对照 revision_check')

    def review(item, actual, label):
        require(isinstance(actual, dict) and actual.get('resolved') is True, label + ' 缺对照或尚未核结')
        require(substantive(actual.get('conclusion')), label + ' 缺具体对照结论')
        item.update(resolved=True, conclusion=actual['conclusion'])
        if 'basis' in item:
            require(substantive(actual.get('basis')), label + ' 变化缺核验依据')
            item['basis'] = actual['basis']

    for slot, paper in expected['papers'].items():
        actual = comparison['papers'].get(slot)
        require(isinstance(actual, dict) and isinstance(actual.get('rows'), dict),
                slot + ' 卷缺返修前后逐项对照')
        review(paper['score'], actual.get('score'), slot + ' 卷总分')
        for rid, row in paper['rows'].items():
            review(row, actual['rows'].get(rid), slot + ' 卷 ' + rid)
    require(canonical(comparison) == canonical(expected), '跨版逐项对照与实际版本、原判或复判不符')
