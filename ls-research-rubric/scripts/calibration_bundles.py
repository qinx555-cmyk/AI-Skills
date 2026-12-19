"""第②步组合校准。只整理材料、核实预设和原票，不代替裁判作答。"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sys

from openpyxl import load_workbook

from blind_review import substantive, verify_votes
from evidence_trace import canonical, identity, read
from grading_boundaries import paper
from review_checks import attachment, require
import focused_review as focus
import calibration_decisions as decisions


LEGACY = 'bundle-v1'
ISOLATED = 'bundle-v2'
SCHEMA = 'bundle-v3'
KINDS = ('paraphrase', 'inactive', 'context', 'order', 'brief', 'source', 'method')


def draft():
    return dict(schema=SCHEMA, packets=[])


def active(record):
    stages = record.get('judge_plan', {}).get('stages', {})
    if 'bundles' not in stages:
        return False
    require(focus.enabled(record) and isinstance(stages['bundles'], dict)
            and stages['bundles'].get('schema') in (SCHEMA, ISOLATED, LEGACY), '组合校准须绑定分级审核与有效版本')
    if decisions.enabled(record):
        decisions.round_number(record)
    return True


def direct_targets(record):
    result = defaultdict(set)
    for rid, row in record['fairness']['rows'].items():
        for kind, refs in row['tests'].items():
            for ref in [refs] if isinstance(refs, str) else refs:
                require(record['fairness']['cases'][ref]['kind'] == kind, rid + ' 变体类别不符')
                result[ref].add(rid)
    require(result.keys() == record['fairness']['cases'].keys(), '正确变体未关联直接目标')
    return result


def split_even(items, count):
    if not items:
        return []
    size, extra = divmod(len(items), count)
    groups, pos = [], 0
    for i in range(count):
        stop = pos + size + int(i < extra)
        groups.append(items[pos:stop])
        pos = stop
    return groups


def separate(placed, scopes, size):
    """同级材料内换位或移入空位。只接受减少同卷直接关联对的调整，不增加卷数。"""
    neighbors = {k: set((scopes or {}).get(k, ())) - {k} for group in placed for k in group}
    for k, others in neighbors.items():
        for other in others:
            if other in neighbors:
                neighbors[other].add(k)

    def conflicts(k, group, skip=None):
        return sum(j != skip and j in neighbors[k] for j in group)

    while True:
        best, change = 0, None
        for i, left in enumerate(placed):
            for k in left:
                cost = conflicts(k, left)
                if not cost:
                    continue
                for j, right in enumerate(placed):
                    if i == j:
                        continue
                    choices = right + ([None] if len(right) < size and len(left) > 1 else [])
                    for other in choices:
                        gain = cost - conflicts(k, right, other)
                        if other is not None:
                            gain += conflicts(other, right) - conflicts(other, left, k)
                        if gain > best:
                            best, change = gain, (left, k, right, other)
        if change is None:
            break
        left, k, right, other = change
        left.remove(k)
        right.append(k)
        if other is not None:
            right.remove(other)
            left.append(other)
    return [[a, b] for group in placed for a in sorted(group) for b in sorted(group)
            if a < b and b in neighbors[a]]


def partition(placed, keys, scopes, size):
    """比较原有均衡分配与优先安置可选卷最少的考点，同卷关联对越少越好。"""
    residual = separate(placed, scopes, size)
    if not residual or len(placed) < 2:
        return placed, residual
    other = [[] for _ in placed]
    pending = set(keys)
    neighbors = {k: (set(scopes.get(k, ())) & pending) - {k} for k in keys}
    while pending:
        def rank(k):
            used = sum(bool(neighbors[k].intersection(b)) for b in other)
            return -used, -len(neighbors[k]), -len(scopes.get(k, ())), k
        k = min(pending, key=rank)
        pending.remove(k)
        best = min((b for b in other if len(b) < size),
                   key=lambda b: (len(neighbors[k].intersection(b)), len(b)))
        best.append(k)
    remaining = separate(other, scopes, size)
    return (other, remaining) if len(remaining) < len(residual) else (placed, residual)


def arrange(priority, variants, scopes=None, *, legacy=False):
    """先分逻辑测试组，再装入盲审材料。同一材料下的改动始终分别作用于原底稿。"""
    groups, packets, remaining = {}, {}, []
    totals = Counter()
    for level, size, tag in ((1, 7, 'ordinary'), (3, 6, 'priority')):
        keys = sorted(k for k, n in priority.items() if n == level)
        totals[tag] = len(keys)
        buckets = split_even(keys, (len(keys) + size - 1) // size)
        # 优先分开检查范围重叠的项目。余下冲突按独立替换片段隔离。
        placed = [[] for _ in buckets]
        def nearby(k):
            return set((scopes or {}).get(k, [k]))
        for k in sorted(keys, key=lambda k: (-len(nearby(k)), k)):
            choices = [i for i, bucket in enumerate(placed) if len(bucket) < len(buckets[i])]
            pos = min(choices, key=lambda i: (sum(k in nearby(j) or j in nearby(k)
                        for j in placed[i]), len(placed[i]), i))
            placed[pos].append(k)
        if not legacy:
            placed, conflicts = partition(placed, keys, scopes, size)
            remaining.extend(conflicts)
        for i, bucket in enumerate(placed, 1):
            name = tag + str(i)
            groups[name] = ['row/' + k for k in sorted(bucket)]
            packets[name] = dict(ids=groups[name], votes=level)
    correct = [[], []]
    for kind in KINDS:
        keys = sorted((key for key, item in variants.items() if item['kind'] == kind),
                      key=lambda k: (sorted(variants[k]['targets']), k))
        if not keys:
            continue
        ids = ['variant/' + k for k in keys]
        chunk = dict(paraphrase=12, method=5, inactive=2).get(kind, 6)
        count = min(3, (len(ids) + chunk - 1) // chunk)
        for i, block in enumerate(split_even(ids, count), 1):
            groups[kind + str(i)] = block
        if kind == 'paraphrase':
            # 同义变化优先按普通和重点分卷，极不均衡时平分。
            sides = [int(any(priority[k] == 3 for k in variants[key]['targets'])) for key in keys]
            if abs(2 * sum(sides) - len(sides)) > 1:
                sides = [i % 2 for i in range(len(keys))]
        else:
            sides = [(i + int(kind in ('order', 'source'))) % 2 for i in range(len(keys))]
        for key, side in zip(ids, sides):
            correct[side].append(key)
        totals[kind] = len(keys)
    for side, ids in enumerate(correct):
        if ids:
            packets['variants' + 'AB'[side]] = dict(ids=ids, votes=3)
    require(sum(len(p['ids']) for p in packets.values()) == len(priority) + len(variants),
            '缺少可识别的组合卷类型')
    base, planned = sum(priority.values()) + 6, sum(p['votes'] for p in packets.values()) + 6
    # 分母沿用旧基础口径，不虚增正确变体、风险专项或试答票数。
    stats = dict(cases=len(priority) + len(variants) + 2, by_type=dict(totals, final=2),
                 groups=len(groups) + 2, local_packets=len(packets), materials=len(packets) + 2,
                 original_reviews=base, planned_reviews=planned, final_reviews=6,
                 reduction_percent=round(100 * (base - planned) / base, 2),
                 meets_70_percent=10 * planned <= 3 * base)
    return dict(summary=stats, groups=groups, packets=packets,
                schema=LEGACY if legacy else SCHEMA, same_packet_links=remaining if not legacy else None)


def inventory(record, schedule, candidate=None):
    if candidate is not None:
        require(record['task_id'] == candidate['task_id']
                and candidate['rows'].keys() == record['checks'].keys(), '候选清单题号或考点不符')
        raw = candidate['variants']
        variants = dict(raw) if isinstance(raw, dict) else {str(i): v for i, v in enumerate(raw, 1)}
        for q, paths in candidate['alternatives'].items():
            for i, path in enumerate(paths, 1):
                key = q + '/' + str(i)
                require(key not in variants, '候选路径重复')
                variants[key] = path
    else:
        targets = direct_targets(record)
        variants = {key: dict(kind=item['kind'], targets=sorted(targets[key]))
                    for key, item in record['fairness']['cases'].items()}
    schema = record['judge_plan']['stages'].get('bundles', {}).get('schema',SCHEMA)
    legacy = schema == LEGACY
    out = arrange(schedule['votes_required'], variants, schedule['scopes'], legacy=legacy)
    out['schema'] = schema
    if candidate is not None:
        out['candidate_only'] = True
        out['pending_routes'] = [k for k, v in variants.items() if v.get('proposed_only')]
    return out


def negative(record, k):
    row = record['checks'][k]
    return record['fairness']['rows'][k]['wrong'] if 'links' in row else row['negative']


def cases(record, schedule):
    from calibration_scope import verify_scope
    fair = record['fairness']
    base = paper(fair['minimum'])
    require(base.strip() and 'scope' not in fair['minimum'], '组合卷须有完整共同底稿 fairness.minimum')
    examples = {}

    def add(key, case, targets, negative):
        ids = verify_scope(case, targets, schedule['scopes'])
        expected = case['expected']
        hits = case['expected_hits']
        require(isinstance(expected, str) and len(expected) == len(ids) and set(expected) <= {'0','1'}
                and isinstance(hits, list) and len(hits) == len(set(hits)) and set(hits) <= set(ids)
                and all(expected[ids.index(k)] == '0' for k in hits), key + ' 预设判定或风险不全')
        require(all(expected[ids.index(k)] == '0' for k in targets) if negative
                else '0' not in expected and not hits, key + ' 正反例预期错误')
        text = paper(case)
        require(text.strip(), key + ' 不得以空卷代替局部测试')
        simulation = case.get('simulation', '')
        require(isinstance(simulation, str), key + ' 模拟条件须为文本')
        if negative and any('required_skills' in record['checks'][k] for k in targets):
            require(substantive(simulation), key + ' K 反例须附可见的模拟执行记录')
        else:
            require(text != base, key + ' 对照与底稿完全相同')
        examples[key] = (case, sorted(targets))

    for k in record['checks']:
        add('row/' + k, negative(record, k), {k}, True)
    for ref, targets in direct_targets(record).items():
        pair = fair['cases'][ref]
        require(paper(pair['base']).strip() and paper(pair['base']) != paper(pair['variant']),
                ref + ' 正确对照缺少独立变化')
        add('variant/' + ref, pair['variant'], targets, False)
    return base, examples


def patch(base, change):
    """用共同前后文定位单个替换区间。零基、左闭右开，单位为 Unicode 字符。"""
    left = 0
    while left < min(len(base), len(change)) and base[left] == change[left]:
        left += 1
    right = 0
    while (right < min(len(base), len(change)) - left
           and base[-right-1] == change[-right-1]):
        right += 1
    end = len(base) - right
    return dict(start=left, end=end, before=base[left:end], after=change[left:len(change)-right])


def check_transfer(record, rid, adjacent, text, move, current):
    """局部卷仍须另有单项反例。复杂原情形只归入已有的末轮综合反例。"""
    full = record['judge_plan']['integrated']
    ids = move['ids']
    require(isinstance(ids, list) and len(set(ids)) == len(ids) >= 2 and rid in ids
            and set(ids) <= adjacent | {rid} and set(ids) <= set(full['targets']),
            '转综合卷须指明目标及受影响的相邻项，并登记为综合卷直接目标')
    bits = full['expected']
    require('scope' not in full and isinstance(bits, str) and len(bits) == len(current)
            and set(bits) <= {'0','1'} and all(bits[list(current).index(k)] == '0' for k in ids),
            '综合卷预期未覆盖转入的错误')
    quote = move['quote']
    require(substantive(quote) and quote in paper(full) and quote not in text
            and substantive(move['reason']), '须定位综合卷新增的复合错误及原因，局部反例不可照搬')


def screen(record, schedule, current, only=None):
    """第②步制卷人自查。逐项列出待改写处，不生成语义判断、原票或得分。"""
    from calibration_scope import verify_scope
    base = paper(record['fairness']['minimum'])
    require(base.strip(), '组合卷缺共同底稿')
    selected = set(current) if only is None else set(only)
    require(selected and selected <= current.keys(), '预检目标缺失或不在本版考点内')
    results, problems, seen = {}, [], {}
    for rid in current:
        if rid not in selected:
            continue
        ids = schedule['scopes'][rid]
        adjacent = set(ids) - {rid}
        row = results[rid] = dict(neighbors=[k for k in ids if k != rid])
        try:
            case = negative(record, rid)
            verify_scope(case, {rid}, schedule['scopes'])
            text, sim = paper(case), case.get('simulation', '')
            require(isinstance(sim, str) and text.strip(), '反例正文或模拟条件无效')
            row['change'] = patch(base, text)
            row['basis_sha256'] = canonical([rid, schedule['local_hashes'][rid], base, text, sim,
                                             case.get('edit'), case['expected'], case['expected_hits']])
            bits, hits = case['expected'], case['expected_hits']
            require(isinstance(bits,str) and len(bits) == len(ids) and set(bits) <= {'0','1'}
                    and bits[ids.index(rid)] == '0', '反例须覆盖直接目标并给出范围内完整预期')
            losses = {k for k, bit in zip(ids, bits) if bit == '0'}
            require(isinstance(hits,list) and len(hits) == len(set(hits)) and set(hits) <= losses
                    and all('risk' in record['judge_plan']['stages']['priority'][k] for k in hits),
                    '风险须对应已登记且预期失分的考点')
            row['expected_losses'] = [k for k in ids if k in losses]
            require(substantive(case.get('edit')), '请写明本例改动的事实或判断')
            process = 'required_skills' in record['checks'][rid]
            if process:
                require(substantive(sim), 'K 反例缺模拟条件')
            else:
                require(text != base and not sim, '正文反例须单独改变正文，不得叠加模拟条件')
            duplicate = seen.setdefault((text, sim), rid)
            require(duplicate == rid, '与另一目标使用完全相同的反例 ' + duplicate)
            guard = case.get('isolation')
            # 已封存 v2 的保留依据按原口径校核。新批次以逐项裁决核实合理联动。
            original = record['judge_plan']['stages']['bundles']['schema'] == ISOLATED
            if not original and guard in (None, dict(basis_sha256='', kept=[])) and not (process and text != base):
                continue
            adjacent -= losses
            if not adjacent and guard in (None, dict(basis_sha256='', kept=[])) and not (process and text != base):
                continue
            require(isinstance(guard, dict) and guard.get('basis_sha256') == row['basis_sha256'],
                    '缺相邻项预检或底稿、改动、范围已变化，请按本次 basis_sha256 重核')
            require(guard.keys() <= {'basis_sha256','kept','transfer','simulation_reason'}
                    and isinstance(guard.get('kept'), list), '预检缺 kept 或含未识别字段')
            if process and text != base:
                require(substantive(guard.get('simulation_reason')), 'K 同时变更正文时须说明仅同步模拟事实')
            covered = set()
            for group in guard['kept']:
                keys, quote = group['ids'], group['quote']
                require(isinstance(keys, list) and keys and len(keys) == len(set(keys))
                        and set(keys) <= adjacent - covered, '相邻项重复、越界或包含目标本身')
                require(substantive(quote) and (quote in text or quote in sim)
                        and substantive(group.get('reason')), '相邻项须写出本片段仍成立的原文及理由')
                covered.update(keys)
            require(covered == adjacent, '缺相邻项仍通过的依据 ' + str(sorted(adjacent - covered)))
            if 'transfer' in guard:
                check_transfer(record, rid, adjacent, text, guard['transfer'], current)
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            problems.append(rid + ' ' + str(exc))
    # 两个改动触及同一处原文时提示制卷人核对因果关系。位置相交本身不等于同一考点。
    spans = {k: row['change'] for k, row in results.items() if 'change' in row
             and (row['change']['before'] or row['change']['after'])}
    for k, change in spans.items():
        results[k]['shared_span'] = [
            j for j, c in spans.items() if j != k and (change['start'] == c['start']
            or change['start'] < c['start'] < change['end'] or c['start'] < change['start'] < c['end'])]
    return dict(rows=results, problems=problems, partial=only is not None, passed=not problems)


def build(record, schedule, current, *, replay=False):
    """从实际卷文和逐项预设重新计算材料。只将无答案标签的 public 文件交给判卷人。"""
    from calibration_scope import scope_hash
    stages = record['judge_plan']['stages']
    require(active(record), '缺组合校准草稿')
    schema = stages['bundles']['schema']
    legacy = schema == LEGACY
    if not replay:
        require(stages['bundles']['packets'] == [], '本批已组卷，沿用原分组、预设及原票，不重复出卷')
        require(schema == SCHEMA, '旧版仅核对已封存卷。已组卷原样继续，尚未组卷的草稿使用 bundle-v3')
    if not legacy:
        report = screen(record, schedule, current)
        require(report['passed'], '反例预检未通过 ' + ' / '.join(report['problems']))
    base, examples = cases(record, schedule)
    layout = inventory(record, schedule)
    judges = record['judges']
    require(len(judges) == len({identity(j) for j in judges}) == 3, '须登记三个独立判卷席位')
    require(substantive(record['conditions']), '缺统一作答条件')
    built = {}
    for name, specs in layout['packets'].items():
        keys = specs['ids']
        ids = set().union(*(set(examples[k][0]['scope']) for k in keys))
        scope = [k for k in current if k in ids]
        local = scope_hash(record, current, scope)
        # 正确变体保留原格式。独立反例的预检摘要只进私有预设。
        wire = LEGACY if legacy or name.startswith('variants') else schema
        pid = canonical([wire, local, name, keys])[:16]
        parts, secret = {}, {}
        for key in keys:
            case, targets = examples[key]
            text = paper(case)
            sid = canonical([pid, key, text])[:16]
            require(sid not in parts, '卷内编号碰撞')
            part = dict(scope=case['scope'], change=patch(base, text))
            if case.get('simulation'):
                part['simulation'] = case['simulation']
            parts[sid] = part
            secret[sid] = dict(key=key, targets=targets, scope=case['scope'],
                               submission_sha256=sha256(text.encode()).hexdigest(),
                               expected=case['expected'], expected_hits=sorted(case['expected_hits']))
            if wire != LEGACY:
                secret[sid]['isolation_sha256'] = canonical([report['rows'][targets[0]]['basis_sha256'],
                                                              case.get('isolation')])
        public = dict(packet_id=pid, base=base, items=dict(sorted(parts.items())))
        preset = dict(schema=wire, task_id=record['task_id'], revision=record['revision'],
                      packet_id=pid, rubric_sha256=local, judges=sorted(judges),
                      conditions_sha256=sha256(record['conditions'].strip().replace('\r\n', '\n').encode()).hexdigest(),
                      scope=scope, votes=specs['votes'], items=secret,
                      priority={rid: stages['priority'][rid] for rid in scope})
        built[pid] = (public, preset)
    return layout, examples, built


def write_packets(root, folder, generated):
    root, folder = Path(root).resolve(), Path(folder).resolve()
    require(root in folder.parents and not folder.exists(), '请在记录目录内指定一个全新的相对目录')
    layout, _, packets = generated
    require(layout['schema'] == SCHEMA, '禁止按旧版生成新卷')
    def save(name, data):
        path = folder / name
        raw = (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()
        with path.open('xb') as stream:
            stream.write(raw)
        return dict(path=str(path.relative_to(root)), sha256=sha256(raw).hexdigest())
    folder.mkdir(mode=0o700, parents=True)
    (folder/'public').mkdir()
    (folder/'private').mkdir(mode=0o700)
    result, dispatch = draft(), {}
    for pid, (public, preset) in packets.items():
        ref = save('public/' + pid + '.json', public)
        sealed = save('private/' + pid + '.json', dict(preset, submission_sha256=ref['sha256']))
        dispatch[pid] = dict(packet_id=pid, submission_sha256=ref['sha256'],
                             calibration_sha256=sealed['sha256'])
        result['packets'].append(dict(packet_id=pid, submission=ref, calibration=sealed, ballots={},
                                      items={k: {} for k in public['items']}))
    save('private/dispatch.json', dispatch)
    save('private/plan.json', layout)
    save('private/bundles.json', result)
    return dict(summary=layout['summary'], bundles=str(folder/'private/bundles.json'))


def _read_votes(root, packet, refs, expected, items, contexts):
    require(isinstance(refs, dict) and refs.keys() == expected, '组合卷独立裁判或票数不符')
    results = []
    for judge, ref in refs.items():
        data = read(attachment(root, ref, '组合卷原票'))
        fields = {'packet_id', 'judge', 'blind', 'context_id', 'items',
                  'calibration_sha256', 'submission_sha256'}
        require(isinstance(data, dict) and data.keys() == fields and data['blind'] is True
                and data['judge'] == judge and data['packet_id'] == packet['packet_id']
                and data['calibration_sha256'] == packet['calibration']['sha256']
                and data['submission_sha256'] == packet['submission']['sha256'],
                '组合卷原票与裁判、批次、预设或材料不符')
        context = data['context_id']
        require(substantive(context) and identity(context) not in contexts, '组合卷须使用独立新上下文')
        contexts.add(identity(context))
        require(isinstance(data['items'], dict) and data['items'].keys() == set(items),
                '组合卷漏判或多判片段')
        for item in data['items'].values():
            require(isinstance(item, dict) and {'verdicts', 'hits', 'reasons'} <= item.keys()
                    <= {'verdicts', 'hits', 'reasons', 'fact_quotes'}, '片段原票缺项或混入预期或身份信息')
        results.append(data)
    return results


def inspect_packets(record, root, current, schedule, *, grading=None):
    """逐片段从原始组合票取证。局部片段不生成额外票据或全卷得分。"""
    from model_pilot import dispute_sources, verify_marks
    from fact_review import extend_sources, relations, verify_facts, vote_claims
    from unanimous_review import missed_relations
    layout, examples, built = build(record, schedule, current, replay=True)
    stages = record['judge_plan']['stages']
    packets = stages['bundles']['packets']
    require(isinstance(packets, list) and len(packets) == len(built)
            and {p['packet_id'] for p in packets} == built.keys(), '组合材料缺卷、重复或不属本版')
    judges = set(record['judges'])
    contexts, extras = set(), 0
    facts = relations(record)
    for packet in packets:
        public, expected = built[packet['packet_id']]
        payload = read(attachment(root, packet['submission'], '匿名组合材料'))
        preset = read(attachment(root, packet['calibration'], '组合卷预设'))
        require(canonical(payload) == canonical(public), '组合材料与已登记正文、模拟条件或范围不符')
        # 未受影响的一组可连同原票原版留用，内容、范围、证据、条件均须逐一重新匹配。
        if not set(expected['scope']).intersection(stages['rechecks']):
            require(substantive(preset['revision']), '缺原版预设版本')
            expected['revision'] = preset['revision']
        require(canonical(preset) == canonical(dict(expected, submission_sha256=packet['submission']['sha256'])),
                '组合卷预期、判据、分级、版本或编号发生变化')
        items = packet['items']
        require(packet.keys() == {'packet_id', 'submission', 'calibration', 'items', 'ballots'},
                '组合材料字段无效，不得另交未计数的票据')
        require(isinstance(items, dict) and items.keys() == expected['items'].keys(), '组合材料缺逐段复核')
        refs = packet['ballots']
        require(isinstance(refs, dict) and len(refs) == expected['votes'] and refs.keys() <= judges,
                '组合材料缺单审或三审原票')
        primary = _read_votes(root, packet, refs, set(refs), items, contexts)
        for sid, control in expected['items'].items():
            case, _ = examples[control['key']]
            text = paper(case)
            ids = control['scope']
            reviewed = decisions.verified(record, case, ids)
            bits = dict(zip(ids, map(int, case['actual'])))
            item = items[sid]
            require(isinstance(item, dict) and item.keys() <= {
                'disputes','fact_sources','fact_checks','retests','escalation'}, sid + ' 复核字段不符')
            require((reviewed or (case.get('actual') == case['expected'] and set(case['hits']) == set(case['expected_hits'])))
                    and set(case.get('hit_quotes', {})) == set(case['hits']) and case['final'] is None,
                    sid + ' 预期与实判不符或局部卷混入总分')
            require((all(bits[k] == 0 for k in control['targets']) if control['key'].startswith('row/')
                     else all(bits.values()) and not case['hits']), sid + ' 未覆盖目标或误扣正确变体')
            final = dict(verdicts=bits, hits=case.get('hit_quotes', {}), disputes=item.get('disputes', {}))
            voters = list(primary)
            if 'escalation' in item:
                escalation = item['escalation']
                require(len(primary) == 1 and substantive(escalation.get('reason')), '仅单审异常片段可补两票')
                voters += _read_votes(root, packet, escalation['ballots'], judges - refs.keys(), [sid], contexts)
                extras += 2
            votes = [dict(v['items'][sid], judge=v['judge'], blind=True, context_id=v['context_id'])
                     for v in voters]
            plan = {k: facts[k] for k in ids if k in facts}
            process = {k for k in ids if 'required_skills' in record['checks'][k]}
            risks = {k for k in ids if 'risk' in stages['priority'][k]}
            require(all(k in risks and not bits[k] and substantive(q) and q in text
                        for k, q in final['hits'].items()), sid + ' 风险原句不在对应片段')
            for vote in votes:
                verify_marks(vote, text, dict.fromkeys(ids), dict.fromkeys(risks), process)
                require('?' not in vote['verdicts'].values()
                        and set(vote.get('fact_quotes', {})) == plan.keys(), sid + ' 缺逐项明确判定或事实摘录')
            if plan:
                vote_claims(votes, plan, text)
                require(set(item.get('fact_checks', {})) == plan.keys(), sid + ' 缺逐项事实复核')
            else:
                require(not any(item.get(k) for k in ('fact_checks','fact_sources','retests')),
                        sid + ' 非专业项混入事实或异例')
            allowed = None
            if grading is not None:
                allowed = dispute_sources(record, grading, text)
                if plan:
                    extend_sources(root, item, allowed, plan, text)
            if len(votes) == 1:
                focus.single(votes, final, item, sid)
                require(not missed_relations(votes, final, item.get('fact_checks', {})),
                        sid + ' 单审漏读事实，须补两票')
            else:
                verify_votes(votes, final, label='组合片段 ' + sid, expected_ids=judges, allowed=allowed)
            if grading is not None and plan:
                verify_facts(root, item, votes, final, text, plan, allowed, record, single=len(votes) == 1)
    summary = layout['summary']
    return dict(summary, local_ballots=len(contexts), escalation_reviews=extras,
                with_escalations=summary['planned_reviews'] + extras,
                meets_70_with_escalations=10 * (summary['planned_reviews'] + extras)
                <= 3 * summary['original_reviews'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('record', type=Path)
    parser.add_argument('workbook', type=Path)
    options = parser.add_mutually_exclusive_group()
    options.add_argument('--candidate', type=Path, help='只估算候选分配，不能生成已审凭据')
    options.add_argument('--preflight', action='store_true', help='只读列出反例变更、预检摘要及相邻项缺口，结果仅供制卷人')
    parser.add_argument('--only', action='append', metavar='ID', help='随 --preflight 仅检查指定反例，可重复，不可代替全量预检')
    options.add_argument('--write', type=Path, help='在记录目录下另建材料目录，禁止覆盖')
    options.add_argument('--check', action='store_true', help='只读核对组合卷实判，正式验收另核事实原件')
    args = parser.parse_args()
    if args.only and not args.preflight:
        parser.error('--only 仅可用于 --preflight')
    from calibration_scope import snapshot, worklist
    try:
        root = args.record.resolve().parent
        record = read(args.record)
        with closing(load_workbook(args.workbook)) as book:
            current = snapshot(book)
            risks = [k for k, flags in focus.seed(book)['priority'].items() if flags]
            require(book.worksheets[1].title == record['task_id'] and current.keys() == record['checks'].keys(),
                    '评分表与登记题号或考点不符')
        schedule = worklist(record, current, risks)
        require('votes_required' in schedule, '请先完成分级 ' + str(schedule['problems'][-1:]))
        if args.write or args.check or args.preflight:
            require(active(record), '先在 judge_plan.stages 中加入 bundles 组合校准草稿')
            require(record['review']['rubric_sha256'] == sha256(args.workbook.read_bytes()).hexdigest(),
                    '工作簿与登记的原件摘要不符')
        if args.preflight:
            out = screen(record, schedule, current, args.only)
            out['schema'] = record['judge_plan']['stages']['bundles']['schema']
            out['same_packet_links'] = arrange(schedule['votes_required'], {}, schedule['scopes'])['same_packet_links']
        elif args.write:
            generated = build(record, schedule, current)
            out = write_packets(root, root / args.write, generated)
        elif args.check:
            out = inspect_packets(record, root, current, schedule)
        else:
            out = inventory(record, schedule, read(args.candidate) if args.candidate else None)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        if args.preflight and not out['passed']:
            raise SystemExit(1)
    except (OSError, LookupError, ValueError, AttributeError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
