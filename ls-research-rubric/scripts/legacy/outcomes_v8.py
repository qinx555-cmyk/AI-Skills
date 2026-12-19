"""只复验已冻结 v8 的原始凭据。没有新制、封存或签发入口。"""
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations
from pathlib import Path

from bench_shared.evidence_trace import (assess_handoff, assess_scope, canonical, fields,
                                         ids, original, read, verify_answer)
from bench_shared.review_checks import (attachment, exact_keys, identity, require,
                                        research_note)

VIEWS = ('intent', 'evidence', 'counter')
STAGES = (*VIEWS, 'cases', 'observe', 'decide', 'rediscover', 'audit')
PLAN, LOCK = 'bench-inquiry-1', 'bench-outcomes-1'


def notes(d, keys, label):
    require(all(research_note(d.get(k)) for k in keys.split()), label + ' 缺具体说明 ' + keys)


def strict(d, keys):
    exact_keys(d, keys.split(), '只允许阶段字段 ' + keys)


def deck(nodes):
    """用全文摘要作卷号。裁决、题号和行号均不参与生成。"""
    papers, changes = {}, {}
    def add(key, replacements):
        body = '\n'.join(v for n, node in sorted(nodes.items())
                         if (v := replacements.get(n, node['good'])))
        code = canonical(body)
        papers[code] = body
        changes[key] = code
    add((), {})
    for n, node in nodes.items():
        add((n, 'omit'), {n: ''})
        for change in ('alternative', 'wrong'):
            add((n, change), {n: node[change]})
    for a, b in combinations(sorted(nodes), 2):
        add((a, b, 'both'), {x: nodes[x]['wrong'] for x in (a, b)})
    return dict(sorted(papers.items())), changes


def infer(nodes, observations):
    """纯函数。输入只有未分组的文本和盲读信息，不能输入预期行或是否可拆。"""
    strict(observations, 'facts readings')
    facts, readings = observations['facts'], observations['readings']
    papers, codes = deck(nodes)
    exact_keys(readings, papers, '对照未逐卷观察或原文已变动')
    require(isinstance(facts, dict) and facts, '未辨认任何必要信息')
    for f, item in facts.items():
        strict(item, 'title need necessity')
        notes(item, 'title need necessity', f)
    require(len({identity(v['title']) for v in facts.values()}) == len(facts), '信息标题重复')
    for code, r in readings.items():
        strict(r, 'lost reason')
        notes(r, 'reason', code)
        if r['lost'] != []:
            ids(r['lost'], facts, code)
    def lost(*args):
        return set(readings[codes[args]]['lost'])
    require(not lost(), '完整答案仍有信息损失，退回补全')
    groups, kinds, wrong = defaultdict(list), {}, {}
    for n, node in sorted(nodes.items()):
        missing, error = lost(n, 'omit'), lost(n, 'wrong')
        require(not lost(n, 'alternative'), n + ' 替换例证仍有损失，须补等价表达或重查必要分析')
        require(len(missing) <= 1, n + ' 一次删去了多项判断，须细拆后重新观察')
        require(missing <= error, n + ' 改错未复现遗漏损失，须重写对照')
        wrong[n] = error
        if missing:
            f, = missing
            require(facts[f]['need'] == node['need'], n + ' 损失与题意不对应')
            groups[f].append(n)
        else:
            kinds[n] = 'condition' if error else 'background'
    for a, b in combinations(sorted(nodes), 2):
        require(lost(a, b, 'both') == wrong[a] | wrong[b],
                a + '/' + b + ' 双错有新增或抵消的损失，退回检查替代路径或相互依赖')
    require(set(groups) == set(facts), '某项必要信息没有单独删失样本，退回补测')
    results = {}
    for f, members in groups.items():
        for n in members:
            require(wrong[n] == {f}, n + ' 改错波及其他判断，须重写最小反例')
            kinds[n] = 'independent' if len(members) == 1 else 'merge'
        fact = facts[f]
        oid = 'O' + canonical([fact['need'], fact['title']])[:16]
        conditions = sorted(n for n in nodes if kinds.get(n) == 'condition' and f in wrong[n])
        results[oid] = dict(**fact, members=members, conditions=conditions,
                            claims=sorted(set().union(*(nodes[n]['claims'] for n in members))))
    return dict(outcomes=results, kinds=kinds, papers=len(papers))


def candidates(data, up, role):
    require(isinstance(data, dict) and data, role + ' 需独立列举候选')
    for key, row in data.items():
        strict(row, 'question object result scope error loss claims')
        notes(row, 'question object result scope error loss', key)
        require(original(up['question'], row['question']), key + ' 题面摘录不符')
        if role == 'evidence' or row['claims'] != []:
            ids(row['claims'], up['claims'], key)
    if role == 'evidence':
        covered = {c for r in data.values() for c in r['claims']}
        require(covered == set(up['claims']), '证据视角漏主张 ' + str(sorted(set(up['claims']) - covered)))


def check_cases(data, up, done):
    origins = {r + '/' + k: v for r in VIEWS for k, v in done[r].items()}
    seen = Counter()
    for n, node in data.items():
        strict(node, 'origins need claims good wrong alternative')
        notes(node, 'need good wrong alternative', n)
        require(len({identity(node[k]) for k in ('good','wrong','alternative')}) == 3,
                n + ' 缺最小改错或等价替换')
        seen.update(ids(node['origins'], origins, n))
        views = [source.split('/', 1)[0] for source in node['origins']]
        require(len(views) == len(set(views)), n + ' 同一视角的多条候选须分别实测')
        cs = ids(node['claims'], up['claims'], n)
        require(node['need'] in up['requirements'], n + ' 未关联题意')
        for source in node['origins']:
            require(set(origins[source]['claims']) <= cs, source + ' 主张丢失')
    require(seen == Counter(origins.keys()), '每条原始候选都须有单独去向，不能删掉或重复使用')
    require(len({identity(n['good']) for n in data.values()}) == len(data), '同义原件应保留出处并共用测试文本')


def check_stage(role, data, up, done):
    if role in (*VIEWS, 'rediscover'):
        candidates(data, up, role)
    elif role == 'cases':
        check_cases(data, up, done)
    elif role == 'observe':
        result = infer(done['cases'], data)
        require({o['need'] for o in result['outcomes'].values()} == set(up['requirements']),
                '题意有遗漏，须补测')
        required = {(q, c) for q, claims in up['requirements'].items() for c in claims
                    if up['claims'][c]['role'] in ('explicit','necessary')}
        for o in result['outcomes'].values():
            eligible = set(up['requirements'][o['need']]).intersection(o['claims'])
            require(any(up['claims'][c]['role'] in ('explicit','necessary') for c in eligible),
                    o['title'] + ' 缺必要主张，须复查上游')
            required.difference_update((o['need'], c) for c in eligible)
        require(not required, '必要主张被降为背景或仅列为条件 ' + str(sorted(required)))
        done['result'] = result
    elif role == 'decide':
        kinds = done['result']['kinds']
        exact_keys(data, kinds, '须逐项裁决')
        for k, d in data.items():
            strict(d, 'kind reason')
            notes(d, 'reason', k)
            require(d['kind'] == kinds[k], k + ' 裁决与信息损失不符，退回重测')
    else:
        strict(data, 'matches reviews unresolved')
        require(data['unresolved'] == [], '存在未解决的遗漏、过拆或误并')
        exact_keys(data['matches'], done['rediscover'], '盲提取尚未逐一对照')
        for k, d in data['matches'].items():
            strict(d, 'cases reason')
            ids(d['cases'], done['cases'], k)
            notes(d, 'reason', k)
        exact_keys(data['reviews'], done['cases'], '须反查每条原始测试')
        for k, d in data['reviews'].items():
            strict(d, 'origins omission merge split')
            exact_keys(d['origins'], done['cases'][k]['origins'], '源候选缺语义对齐复核')
            require(all(map(research_note, d['origins'].values())), '缺同义或差异理由')
            notes(d, 'omission merge split', k)


def basis(plan, role):
    deps = () if role in (*VIEWS, 'rediscover') else STAGES[:STAGES.index(role)]
    return canonical([plan['upstream'], plan['answer'], role,
                      {s: plan['phases'][s] for s in deps}])


def replay(plan, root, complete=False):
    strict(plan, 'schema upstream answer phases')
    require(plan['schema'] == PLAN, '拆项计划版本不符')
    source = attachment(root, plan['upstream'], '上游核验')
    answer = attachment(root, plan['answer'], '标准答案')
    up = read(source)
    verify_answer(up, answer, source.parent)
    assess_scope(up, source.parent)
    assess_handoff(up)
    phases = plan['phases']
    require(isinstance(phases, dict) and set(phases) <= set(STAGES), '未知阶段')
    if complete:
        exact_keys(phases, STAGES, '拆项未完成，不得制表')
    done, people, contexts = {}, set(), set()
    for role in STAGES:
        if role not in phases:
            continue
        ready(role, done)
        packet = read(attachment(root, phases[role], role))
        strict(packet, 'role actor context basis data')
        fields(packet, 'actor context')
        require(packet['role'] == role and packet['basis'] == basis(plan, role), role + ' 依据或阶段不符')
        actor, context = identity(packet['actor']), identity(packet['context'])
        if role in (*VIEWS, 'observe', 'rediscover', 'audit'):
            require(actor not in {identity(a) for a in (*up['authors'], up['review']['reviewer'])},
                    role + ' 不得复用已知上游结论的人员')
        require(actor not in people and context not in contexts, role + ' 人员或上下文复用')
        people.add(actor)
        contexts.add(context)
        check_stage(role, packet['data'], up, done)
        done[role] = packet['data']
    return up, done, people


def ready(role, done):
    require(role in STAGES and role not in done, '未知或已封存阶段')
    if role not in VIEWS:
        require(set(STAGES[:STAGES.index(role)]) <= done.keys(), role + ' 前置材料未封存')


def load_lock(path, *, task, question=None, upstream=None, answer=None, exclude=()):
    require(path is not None, '请先完成专业考点拆项并提供 --outcomes')
    path = Path(path)
    obj = read(path)
    require(obj.get('schema') == LOCK, '缺正式成果锁，诊断材料不得制表')
    plan = obj['plan']
    up, done, people = replay(plan, path.parent, True)
    require(obj == dict(schema=LOCK, task_id=up['task_id'], question=up['question'],
                        plan=plan, **done['result']), '成果锁内容与原件不一致')
    require(task == up['task_id'] and (question is None or question.strip() == up['question'].strip()),
            '题号或题面与成果锁不符')
    require(upstream is None or upstream == up, '上游版本与成果锁不符')
    require(answer is None or sha256(answer.read_bytes()).hexdigest() == plan['answer']['sha256'],
            '答案与成果锁不符')
    require(people.isdisjoint(map(identity, exclude)), '拆项人员不可兼任盲判或终审')
    return obj['outcomes']


def align(outcomes, rows, record=None):
    expected = {v['title']:v for v in outcomes.values()}
    require(Counter(title for _, title in rows) == Counter(expected.keys()), '专业行须逐一对应锁定成果')
    if record:
        for key, title in rows:
            o = expected[title]
            require(key in record['requirements'][o['need']], key + ' 对应题意有变')
            for col in 'DE':
                chosen = {c for link in record['checks'][key]['links'][col] for c in link['claim_ids']}
                require(chosen.intersection(o['claims']), key + ' 判据脱离锁定的证据')
            cited = {c for group in record['checks'][key]['links'].values() for link in group
                     for c in link['claim_ids']}
            require(set(o['claims']) <= cited, key + ' 缺锁定成果所依据的主张')


def align_book(outcomes, book, record=None):
    from openpyxl import load_workbook
    from contextlib import closing
    with closing(load_workbook(book, read_only=True)) as wb:
        rows = [(key, title) for key, mod, title in wb.worksheets[1].iter_rows(
                min_row=12, max_col=3, values_only=True) if key and not mod.startswith(('K_', 'L_'))]
    align(outcomes, rows, record)
