"""返修按真实表格与前版锁票限定范围。跨版判票只在内存按行组合，不写成新原票。"""
from contextlib import closing
from copy import deepcopy

from blind_review import substantive
from evidence_trace import canonical, identity, read
from review_checks import attachment, require


def fingerprints(path):
    from openpyxl import load_workbook
    from calibration_scope import snapshot
    with closing(load_workbook(path)) as book:
        sheet = book.worksheets[1]
        rows = [row for row in sheet.iter_rows(min_row=12, max_col=9) if row[0].value]
        data = snapshot(book)
        fixed = [[sheet.title, *[sheet['B' + str(i)].value for i in (1, 3, 4, 5, 6, 8, 9)]],
                 [[c.value for c in row[:3]] for row in rows]]
        # 同义改写限 D/E，不能顺带改来源、风险或其他证据。
        rest = {r[0].value: canonical([[c.value, c.hyperlink.target if c.hyperlink else None]
                                      for i, c in enumerate(r) if i not in (3, 4)]) for r in rows}
        return dict(structure=canonical(fixed), rows=data, rest=rest)


def previous_batch(root, snap):
    ref = snap.get('source_batch')
    require(ref and ref['sha256'] == snap['batch_sha256'], '前版缺逐行指纹，须全量复判')
    return read(attachment(root, ref, '前版批次'))


def validate(root, current, snap, record=None):
    """只允许在已锁定的直接前版上申请小改。无法证明变更范围时使用默认全量分支。"""
    old = previous_batch(root, snap)
    repair = current['repair']
    kind = repair.get('kind')
    require(kind in ('layout', 'wording', 'local') and repair.get('approved') is True
            and all(substantive(repair.get(k)) for k in ('reason', 'reviewer', 'evidence')),
            '小改须有独立人核准范围、具体理由和凭据')
    for key in ('task_id', 'question_sha256', 'conditions_sha256', 'answer_sha256', 'coverage_sha256',
                'upstream_digest', 'split_sha256', 'handoff_sha256'):
        require(current[key] == old[key], '答案、题面、条件或拆项变更须走完整流程 ' + key)
    a, b = old['rules'], current['rules']
    ids = set(b['rows'])
    require(a['structure'] == b['structure'] and ids == a['rows'].keys(), '结构变化须全量复判')
    changed = {k for k in ids if a['rows'][k] != b['rows'][k]}
    targets = repair.get('targets')
    require(isinstance(targets, list) and len(set(targets)) == len(targets)
            and changed <= set(targets) < ids, '小改范围须覆盖变更项且不能涉及全表')
    if kind == 'layout':
        require(not targets and not changed, '排版修订不得更改任何判据、链接目标或权重')
    else:
        require(changed and substantive(repair.get('neighbor')), '局部改动须验证相邻正确例')
    if kind != 'local':
        require(current['scale_sha256'] == old['scale_sha256'] and a['rest'] == b['rest'],
                '小改复用不得更改证据、风险或算分')
        if kind == 'wording':
            require(substantive(repair.get('equivalence')), '同义修改须提供逐项等价依据')
    if kind == 'wording':
        require(not any(snap['priority'].get(k) or any(p['rows'][k]['cap'] is not None
                    for p in snap['papers'].values()) for k in changed), '重点项措辞须局部或全量复判')
    if kind == 'local':
        require(not any('decision' in snap['priority'].get(k, []) for k in changed),
                '核心决策判据变更须全量复判')
    if record is not None:
        from calibration_scope import neighborhood
        stages = record.get('judge_plan', {}).get('stages', {})
        require(identity(repair['reviewer']) not in {identity(k) for k in
                [*record.get('authors', []), *record['judges']]}, '小改核准人须独立于制作和判卷')
        if kind == 'local':
            require(not any('decision' in stages.get('priority', {}).get(k, []) for k in changed),
                    '核心决策判据变更须全量复判')
        graph = neighborhood(record, ids, stages.get('links', []))
        for k in changed:
            require(graph[k] | set(snap['neighbors'][k]) <= set(targets), k + ' 漏查受影响的关联项')
        current_design = design(record)
        for k in ids - set(targets):
            require(current_design[k] == snap['design'][k], k + ' 范围外事实关系、依据或条件变化')
        if kind == 'wording':
            marked = {k for k in changed if stages.get('priority', {}).get(k) or snap['priority'].get(k)}
            require(not marked, '重点项措辞变动须按局部或重大改动复判')
    return kind


def design(record):
    fields = ('links', 'fact_relations', 'required_skills', 'task_basis', 'source', 'target')
    return {k: canonical({f: check.get(f) for f in fields}) for k, check in record['checks'].items()}


def annotate(snap, record, batch):
    from calibration_scope import neighborhood
    stages = record.get('judge_plan', {}).get('stages', {})
    graph = neighborhood(record, record['checks'], stages.get('links', []))
    snap.update(source_batch=record['pilot']['batch'], design=design(record),
                priority=stages.get('priority', {}), neighbors={k: sorted(v) for k, v in graph.items()})
    if 'judge_plan' in record:
        from calibration_scope import stage_hash
        plan = record['judge_plan']
        snap['whole_plan'] = canonical({k: v for k, v in plan.items() if k != 'stages'})
        snap['stages_sha256'] = stage_hash(record) if 'stages' in plan else None
    if 'repair' in batch:
        snap['repair'] = batch['repair']


def effective(root, batch, trial, raw, judges):
    """raw 已按当批核验卷号与摘要。返回每个判卷席位逐项的有效依据。"""
    if 'repair' not in batch:
        return raw
    from pilot_history import checked_snapshot
    slot = trial['model'].removeprefix('manual-')
    entries, visited = [], set()
    while 'repair' in batch:
        repair = batch['repair']
        targets = set(repair['targets']) if repair['kind'] == 'local' else set()
        require(set(raw) == (set(judges) if targets else set()), '局部改动每卷三张新票，排版或同义修订不收新票')
        if targets:
            entries.append((targets, raw))
        ref = batch['previous']
        require(ref['sha256'] not in visited, '复判依据出现循环')
        visited.add(ref['sha256'])
        snap = checked_snapshot(root, ref)
        before = snap['papers'][slot]
        require(before['run_id'] == trial['run_id'] and before['submission_sha256'] == trial['submission']['sha256'],
                '前版锁票与原卷不符')
        batch = previous_batch(root, snap)
        raw = {j: read(attachment(root, r, '前版原判')) for j, r in before['ballots'].items()}
        require(all(vote['judge'] == j and vote['batch_sha256'] == snap['batch_sha256']
                    and vote['run_id'] == trial['run_id'] and vote['submission_sha256'] == trial['submission']['sha256']
                    for j, vote in raw.items()), '前版原判与席位或批次不符')
    require(set(raw) == set(judges) and len(raw) == 3, '前版缺完整原票或判卷席位变化，须全量复判')
    result = deepcopy(raw)
    for targets, patch in reversed(entries):
        for j, vote in patch.items():
            base = result[j]
            require(vote['blind'] is True and not {'model','solver','expected','expected_hits','adjudication',
                    'disputes','ballots','control','cases','kind'}.intersection(vote), '局部原票须为独立盲判')
            for field in ('verdicts', 'reasons', 'hits', 'fact_quotes'):
                values = vote.get(field, {})
                wanted = targets & base.get(field, {}).keys() if field == 'fact_quotes' else targets
                require(isinstance(values, dict) and (values.keys() <= wanted if field == 'hits'
                        else values.keys() == wanted), '局部原票字段与批准范围不符 ' + field)
                for k in targets:
                    base.get(field, {}).pop(k, None)
                if values:
                    base.setdefault(field, {}).update(values)
            if 'review_flags' in vote or 'review_flags' in base:
                flags=vote.get('review_flags',{})
                require(isinstance(flags,dict) and flags.keys() <= targets, '局部票异常超出批准范围')
                for k in targets:
                    base.get('review_flags',{}).pop(k,None)
                base.setdefault('review_flags',{}).update(flags)
            if '?' in vote['verdicts'].values():
                require(substantive(vote.get('pending_reason')), '局部待核缺少理由')
                base['pending_reason'] = vote['pending_reason']
    return result


def same_whole(record, root, preset):
    """小改只在原整卷预设、实测卷和票据完全未变时复用。追溯至真正出卷的版本。"""
    from pilot_history import checked_snapshot
    pilot = record.get('pilot', {})
    if pilot.get('source') != 'manual':
        return False
    batch = read(attachment(root, pilot['batch'], '当前判卷批次'))
    plan = record['judge_plan']
    digest = canonical({k: v for k, v in plan.items() if k != 'stages'})
    visited = set()
    while batch.get('repair', {}).get('kind') in ('layout', 'wording'):
        ref = batch['previous']
        require(ref['sha256'] not in visited, '校准复用依据出现循环')
        visited.add(ref['sha256'])
        old = checked_snapshot(root, ref)
        if digest != old.get('whole_plan'):
            return False
        batch = previous_batch(root, old)
        if (preset['revision'] == batch['revision'] and preset['rubric_sha256'] == batch['rubric_sha256']
                and preset.get('stages_sha256') == old['stages_sha256']):
            return True
    return False
