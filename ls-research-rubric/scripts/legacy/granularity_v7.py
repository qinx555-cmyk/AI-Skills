"""仅供旧签审项目和历史冻结原件回放。仅保留 v7 原始格式的校验。"""
from collections import Counter, defaultdict
from itertools import combinations
import json
from pathlib import Path

from evidence_trace import identity, read
from bench_shared.legacy_handoff import HANDOFF, LEGACY_HANDOFF, verify_evaluation
from fair_review import notes
from grading_boundaries import paper
from review_checks import attachment, exact_keys, require

QUESTIONS = ('necessary', 'separable', 'useful', 'distinct_loss')
ROLES = ('score', 'merge', 'condition', 'background')
SEATS = ('A', 'B')
SCHEMA = 'rubric-granularity-v1'


def candidate(final=False):
    item = dict(need='', claim_ids=[], deliverable='', minimum='', error='', loss='',
                disposition='', reason='')
    if final:
        item.update(refs={s: [] for s in SEATS}, target_id=None,
                    independence=dict.fromkeys(QUESTIONS))
    else:
        item.update(group=None)
    return item


def proposal(task, upstream_sha256):
    return dict(schema=SCHEMA, task_id=task, upstream_sha256=upstream_sha256,
                author='', context_id='', items={'P1': candidate()})


def draft():
    return dict(schema=SCHEMA, proposals={s: dict(path='', sha256='') for s in SEATS},
                arbiter='', items={'F1': candidate(True)}, pairs=[], resolutions={})


def claims_for(check, columns='D'):
    return {claim for col in columns for part in check['links'].get(col, [])
            for claim in part['claim_ids']}


def signals(record, upstream, items=None):
    """按现有材料提取需解释的现象。阈值不决定是否加行。"""
    alerts = {}
    def flag(kind, key, detail):
        alerts[kind + '/' + key] = detail

    counts = Counter(t['id'] for t in record.get('reasoning', {}).get('tests', {}).values())
    targets = defaultdict(list)
    for key, item in (items or {}).items():
        targets[item['target_id']].append(key)
    for rid, check in record['checks'].items():
        if 'links' not in check:
            continue
        claims = claims_for(check)
        bg = sorted(c for c in claims if upstream['claims'][c]['role'] == 'background')
        primary = sorted(claims - set(bg))
        if bg:
            flag('background_conflict', rid, bg)
        if len(targets[rid]) >= 3:
            flag('dense_criteria', rid, sorted(targets[rid]))
        if len(primary) > 1:
            flag('coarse_mapping', rid, primary)
        if counts[rid] >= 2:
            flag('concentrated_errors', rid, counts[rid])
    for i, group in enumerate(record.get('boundaries', {}).get('groups', [])):
        cells = group['cells']
        profiles = {tuple(sorted((k, len(v) if isinstance(v, list) else 0)
                                 for k, v in row.items())) for row in cells.values()}
        if len(cells) >= 2 and len(profiles) == 1:
            flag('uniform_structure', str(i), list(cells))
    return alerts


def _item(item, up, key):
    notes(item, 'need deliverable minimum error loss reason', key)
    refs = item['claim_ids']
    need = item['need']
    require(need in up['requirements'] and isinstance(refs, list) and refs
            and all(isinstance(c, str) for c in refs) and len(set(refs)) == len(refs)
            and set(refs) <= set(up['requirements'][need]), key + ' 题意、主张缺失或错配')
    require(item['disposition'] in ROLES, key + ' 成果去向无效')


def _proposals(record, root, up, plan):
    exact_keys(plan['proposals'], SEATS, '须有两份独立拆项原件')
    notes(plan, 'arbiter', '独立裁决')
    people = [identity(plan['arbiter'])]
    contexts, sources = set(), {}
    for seat, receipt in plan['proposals'].items():
        path = attachment(root, receipt, '独立拆项 ' + seat)
        src = read(path)
        require(src['schema'] == SCHEMA and src['task_id'] == record['task_id']
                and src['upstream_sha256'] == record['upstream_sha256'], seat + ' 拆项批次不符')
        notes(src, 'author context_id', seat)
        people.append(identity(src['author']))
        contexts.add(identity(src['context_id']))
        rows = sources[seat] = src['items']
        require(isinstance(rows, dict) and rows, seat + ' 缺候选清单')
        for key, item in rows.items():
            require(isinstance(key, str) and key.strip(), seat + ' 缺本席候选编号')
            _item(item, up, seat + '/' + key)
            group = item['group']
            if item['disposition'] == 'background':
                require(group is None, key + ' 背景不能预分组')
            else:
                require(group in rows and rows[group]['disposition'] == 'score'
                        and (item['disposition'] == 'score') == (key == group),
                        key + ' 缺本方案独立成果或组别错配')
        require({v['need'] for v in rows.values() if v['disposition'] == 'score'}
                == up['requirements'].keys(), seat + ' 未独立覆盖各问')
    require(len(contexts) == 2 and len(set(people)) == 3, '拆项两席和裁决必须分离')
    require(set(people) <= set(map(identity, record['authors'])), '独立拆项者及裁决者须登记为制作方')
    require(not set(people[1:]) & set(map(identity, up['authors'])), '两席须使用未参与上游的独立上下文')
    return sources


def _alignment(items, sources):
    used = {s: set() for s in SEATS}
    differences = {}
    for key, item in items.items():
        refs, role = item['refs'], item['disposition']
        exact_keys(refs, SEATS, key + ' 缺差异对照')
        require(any(refs.values()), key + ' 缺独立初稿来源')
        for seat, keys in refs.items():
            require(isinstance(keys, list) and len(set(keys)) == len(keys)
                    and all(k in sources[seat] and sources[seat][k]['need'] == item['need']
                            for k in keys), key + ' 初稿编号或题意不符')
            used[seat].update(keys)
            if len(keys) != 1 or any(sources[seat][k]['disposition'] != role for k in keys):
                differences['split_disagreement/' + key] = refs
    for seat in SEATS:
        require(used[seat] == sources[seat].keys(), seat + ' 候选未全部裁决')
    return differences


def check_outcomes(record, up, professional, items):
    """逐项核对题意、四问、上游角色及真实判据。仅此步不构成双人盲拆。"""
    require(isinstance(items, dict) and items, '缺逐项裁决')
    leaders, routed, seen = [], set(), set()
    for key, item in items.items():
        require(isinstance(key, str) and key.strip() and '+' not in key, '候选编号须非空且不能含 +')
        _item(item, up, key)
        role, rid = item['disposition'], item['target_id']
        signature = item['need'], identity(item['deliverable'])
        require(signature not in seen, key + ' 同一题意成果重列')
        seen.add(signature)
        decision = item['independence']
        exact_keys(decision, QUESTIONS, key + ' 四问缺失')
        require(all(type(v) is bool for v in decision.values())
                and (role == 'score') == all(decision.values()), key + ' 四问与去向冲突，须重审拆分')
        primary = {c for c in item['claim_ids'] if up['claims'][c]['role'] != 'background'}
        if role == 'background':
            require(rid is None and not decision['necessary'] and not primary,
                    key + ' 不得丢弃必要分析或给背景加分')
            continue
        require(rid in professional and rid in record['requirements'][item['need']],
                key + ' 未落到本问专业行')
        check = record['checks'][rid]
        require(set(item['claim_ids']) <= claims_for(check, 'DEG'), key + ' 缺实际判据或参考事实')
        if role == 'score':
            require(primary and primary <= claims_for(check) and primary <= claims_for(check, 'E'),
                    key + ' 计分须有非背景主张及对应 D/E')
            leaders.append(rid)
        elif role == 'condition':
            require(not decision['necessary'] and all(up['claims'][c]['role'] == 'conditional'
                                                 for c in primary), key + ' 独立必答不可降为可选例证')
        else:
            require(primary and primary <= claims_for(check) and primary <= claims_for(check, 'E'),
                    key + ' 合并项须对应通过与失分条件，背景不能并作必答')
        routed.update((item['need'], c) for c in primary)
    require(Counter(leaders) == Counter(list(professional)), '各专业行须恰有一项独立成果，父项不重复给分')
    required = {(q, c) for q, cs in up['requirements'].items() for c in cs
                if up['claims'][c]['role'] != 'background'}
    require(required <= routed, '存在遗漏的必要分析 ' + str(sorted(required - routed)))


def _pair_keys(items, sources, differences):
    """只对拟合并且可分别改错、或分组存在争议的成果做四卷对照。"""
    required = set()
    for (a, left), (b, right) in combinations(items.items(), 2):
        if not left['target_id'] or not right['target_id']:
            continue
        same = left['target_id'] == right['target_id']
        disagree = False
        for seat in SEATS:
            groups = sources[seat]
            for x in left['refs'][seat]:
                for y in right['refs'][seat]:
                    gx, gy = groups[x]['group'], groups[y]['group']
                    if gx and gy and (gx == gy) != same:
                        disagree = True
        if disagree:
            differences['split_disagreement/' + '+'.join(sorted((a,b)))] = '分组变化'
        if (same or disagree) and all(row['independence']['separable'] for row in (left, right)):
            required.add(tuple(sorted((a, b))))
    return required


def check_pair(pair, items, ids, trial):
    """用整卷中的两处单因素替换复原四个组合，复用现有判分账。"""
    left, right = pair['left'], pair['right']
    tests = pair['tests']
    exact_keys(tests, ['11', '01', '10', '00'], '四卷对照不全')
    base = paper(tests['11'])
    patches = pair['changes']
    exact_keys(patches, ['left', 'right'], '须逐侧登记原句改动')
    a, b = (patches[k]['before'] for k in ('left', 'right'))
    require(a and b and base.count(a) == base.count(b) == 1
            and (base.index(a)+len(a) <= base.index(b) or base.index(b)+len(b) <= base.index(a)),
            '两处原句须能在完整合格卷中独立定位')
    for slot in patches.values():
        require(isinstance(slot['after'], str) and slot['after'] != slot['before'], '须实改一处')
    seen = set()
    for bits, case in tests.items():
        text = base
        changes, failed = [], set()
        for bit, side, name in zip(bits, ('left', 'right'), (left, right)):
            if bit == '0':
                patch = patches[side]
                changes.append((base.index(patch['before']), patch))
                failed.add(items[name]['target_id'])
        for start, patch in sorted(changes, reverse=True):
            text = text[:start] + patch['after'] + text[start+len(patch['before']):]
        require(text not in seen and paper(case) == text, '四卷不独立或另有改动 ' + bits)
        seen.add(text)
        require(case['actual'] == ''.join('0' if rid in failed else '1' for rid in ids),
                '四卷实测失分与独立成果不符 ' + bits)
        trial(case, None, 'boundary', direct=failed)


def review_plan(record, root, upstream, professional):
    plan = record.get('granularity')
    require(isinstance(plan, dict) and plan.get('schema') == SCHEMA, '缺新版拆项核验 granularity')
    if upstream['handoff']['schema'] == LEGACY_HANDOFF:
        verify_evaluation(upstream, plan.get('evaluation'))
    else:
        require('evaluation' not in plan, '已按新版交接，禁止覆盖原分析')
    sources = _proposals(record, root, upstream, plan)
    items = plan['items']
    check_outcomes(record, upstream, professional, items)
    differences = _alignment(items, sources)
    pairs = _pair_keys(items, sources, differences)
    alerts = signals(record, upstream, items)
    alerts.update(differences)
    return alerts, pairs


def verify_granularity(record, root, upstream, professional, ids, trial):
    alerts, required = review_plan(record, root, upstream, professional)
    plan = record['granularity']
    exact_keys(plan['resolutions'], alerts, '粒度提示须逐项核实，不得遗漏或保留失效意见')
    for key, resolution in plan['resolutions'].items():
        notes(resolution, 'reason', key)
        require(resolution['basis'] == alerts[key], key + ' 复核依据已变化')
    seen = set()
    require(isinstance(plan['pairs'], list), '四卷对照应使用数组')
    for pair in plan['pairs']:
        key = tuple(sorted((pair['left'], pair['right'])))
        require(key[0] != key[1] and key not in seen
                and all(k in plan['items'] and plan['items'][k]['target_id'] in professional for k in key),
                '四卷对照须指向不同的有效候选且不可重复')
        notes(pair, 'reason', '四卷对照')
        check_pair(pair, plan['items'], ids, trial)
        seen.add(key)
    require(required <= seen, '缺可分别改错的四卷对照 ' + str(sorted(required - seen)))
    notes(record['review'], 'granularity_check', '独立终审')


def applies(record, upstream):
    # 保留已签 v1 在制批次及其原清单。新版交接或新版制表任一存在就必须验证。
    return (upstream.get('handoff', {}).get('schema') == HANDOFF
            or 'granularity' in record or 'granularity_check' in record.get('review', {}))


def scan(record, up):
    items = record.get('granularity', {}).get('items')
    return dict(mode='diagnostic', task=up['task_id'],
                claims=dict(Counter(c['role'] for c in up['claims'].values())),
                professional=sum('links' in c for c in record['checks'].values()),
                signals=signals(record, up, items))
