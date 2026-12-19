"""验收内部的对象对应表及最小答卷。文本与证据是否真能证明条件，仍须独立复核。"""
import re

from review_checks import identity, require
from evidence_trace import canonical, fields
from risk_rules import HEADER, split_links


def paper(case):
    """只统一文本传输差异，保留大小写、空格和排版。空答以空串表示。"""
    text = case.get('submission')
    require(isinstance(text, str), '每份对照须保留 submission 整卷原文')
    return text.removeprefix('\ufeff').replace('\r\n', '\n').replace('\r', '\n')


class JudgmentLedger:
    """判分单位是给定规则、条件和轨迹下的原卷，不是测试类型、文件名或初判人员。"""

    def __init__(self, record, frozen, *, ids=None, process=()):
        self.context = (record['task_id'], record['revision'], frozen, record['conditions'])
        self.ids = tuple(ids if ids is not None else record['checks'])
        self.process = set(process)
        self.decisions = {}
        self.references = {}
        self.overlap = {}

    def register(self, submission, trace_key, verdicts, hits, final, *, scope=None):
        """调用方先核实原件、轨迹、逐项判定与算术。只登记裁决后的结果。"""
        text = paper({'submission': submission})
        key = canonical([self.context, text, trace_key])
        shared = self.overlap.setdefault(key, {})
        for rid, bit in verdicts.items():
            mark = (bit, rid in hits)
            require(shared.setdefault(rid, mark) == mark,
                    '同卷同条件同轨迹的最终判定、风险或得分不一致，须先裁决并复验')
        if scope is not None:
            key = canonical([key, 'local', scope])
        # 验收允许百分比按小数四位保存。同一实际判定不要因为存储精度不同而误报。
        result = (verdicts, sorted(hits), None if final is None else round(float(final), 4))
        require(self.decisions.setdefault(key, result) == result,
                '同卷同条件同轨迹的最终判定、风险或得分不一致，须先裁决并复验')

    def trial(self, case, mode, rid=None):
        text = paper(case)
        trace = None
        if self.process and mode != 'missing':
            # 模拟轨迹由控制变量指定，禁止从实判结果、可改卷号或测试分组反推。
            failed_control = rid if rid in self.process and mode in ('negative', 'reverse') else None
            trace = ['synthetic', failed_control]
        reference = canonical([identity(case['edit']), identity(case['evidence']), trace])
        require(self.references.setdefault(reference, text) == text,
                '同卷改动及判卷凭据指向不同原文，须回查')
        bits = [int(b) if b != '?' else b for b in case['actual']]
        ids = case.get('scope', self.ids)
        require(len(bits) == len(ids), '逐项判定长度与实际评分行不符')
        self.register(text, trace, dict(zip(ids, bits)), case['hits'], case['final'], scope=case.get('scope'))

    def digest(self):
        return canonical(self.decisions)


def reason(item, key):
    fields(item, key)
    require(item[key].strip() not in ('无', '不适用', '略', '同上', '已核'), key + ' 缺具体依据')


def unique_list(items, label):
    require(isinstance(items, list) and items and len(set(map(identity, items))) == len(items),
            label + ' 缺失或重复')
    return set(items)


def verify_boundaries(record, substantive, trial, risk_rows=frozenset()):
    """利用原有 checks、requirements、试卷格式，不在成品工作簿中增加辅助列。"""
    plan = record.get('boundaries')
    require(isinstance(plan, dict), '缺少考点边界复核 boundaries')
    reason(record['review'], 'boundary_check')
    groups, paths = plan.get('groups'), plan.get('paths')
    require(isinstance(groups, list) and isinstance(paths, list), '对象表和判分路径须用数组')
    for key, entries in [('no_groups', groups), ('no_paths', paths)]:
        if not entries:
            reason(plan, key)
        else:
            require(key not in plan, key + ' 不可同时声明有与无')
    edits = {}

    def test(case, targets, name, *, positive=False, hazard=False, rid=None):
        fields(case, 'edit evidence')
        edit = identity(case['edit'])
        # 相同输入确实验证同一损失时可显式复用。禁止仅替换预期或以一份卷代替不同目标。
        binding = (targets, positive, {key: case.get(key) for key in
                   ('edit', 'evidence', 'submission', 'matches', 'expected', 'actual', 'expected_hits', 'hits',
                    'final', 'scope', 'dependency_review')})
        if edit in edits:
            require(case.get('reuse') is True and edits[edit] == binding,
                    name + ' 重复使用同一改动但未声明复用或目标、证据不符')
        else:
            edits[edit] = binding
        if positive and 'scope' in case:
            require(rid in case['scope'], name + ' 正确路径漏查本行')
            trial(case, rid, 'positive')
        else:
            trial(case, None, 'boundary', direct=targets)
        if positive:
            require('0' not in case['actual'], name + ' 正确路径被扣分')
        if not hazard:
            require(not case['hits'], name + ' 普通错误或遗漏不能自动封顶')

    for group in groups:
        objects = unique_list(group['objects'], '对象')
        columns = unique_list(group['fields'], '所问字段')
        cells, tests = group['cells'], group['tests']
        require(isinstance(cells, dict) and set(cells) == objects, '对象表缺行或多行')
        linked = {}
        for obj in objects:
            row = cells[obj]
            require(isinstance(row, dict) and set(row) == columns, obj + ' 所问字段没有逐格核对')
            for col, value in row.items():
                if isinstance(value, dict) and set(value) == {'skip'}:
                    reason(value, 'skip')
                    continue
                ids = unique_list(value, obj + '/' + col)
                require(ids <= substantive, obj + '/' + col + ' 未对应专业考点')
                linked[obj, col] = ids
            require(any(o == obj for o, _ in linked), obj + ' 整行都未关联判据')
        require(isinstance(tests, dict) and set(tests) == {'omit', 'swap', 'sort', 'alias', 'drop'},
                '缺漏格、交换、调序、别名或删行测试')
        for op, case in tests.items():
            if set(case) == {'skip'}:
                require(op not in ('omit', 'drop'), op + ' 必答格和整行不可跳过')
                reason(case, 'skip')
                continue
            if op in ('sort', 'alias'):
                direct = unique_list(case['targets'], op)
                require(direct <= substantive, op + ' 仅关联直接受损专业项')
            else:
                obj = case['object']
                require(obj in objects, op + ' 对象不在对应表内')
                if op == 'drop':
                    direct = set().union(*(v for (o, _), v in linked.items() if o == obj))
                else:
                    col = case['field']
                    require((obj, col) in linked, op + ' 未关联被改动的必答格')
                    direct = linked[obj, col]
                    if op == 'swap':
                        other = case['other']
                        require(other != obj and (other, col) in linked, '须交换两个不同对象的同一字段')
                        direct = direct | linked[other, col]
            test(case, direct, op, hazard=op in ('swap', 'alias'))
    verify_paths(record, substantive, paths, test, risk_rows)


OR = ('或', '或者')
AND = ('且', '和', '与', '并且', '以及')


def connector(row):
    """有明示连接词时以原文为准。纯标点的逻辑由终审另核。"""
    word = row.get('join_before') or row.get('logic_before')
    require(word in OR + AND, '判据连接词缺明确的且或关系')
    return word


def evaluate(links, bits, col):
    """D 列连续任选构成一组，E 列对应的连续未满足项构成一组。"""
    require(isinstance(bits, str) and len(bits) == len(links) and set(bits) <= {'0', '1'},
            col + ' 逐片段命中记录不全')
    same_group, within, across = (OR, any, all) if col == 'D' else (AND, all, any)
    groups = [[bits[0] == '1']]
    for link, bit in zip(links[1:], bits[1:]):
        if connector(link) not in same_group:
            groups.append([])
        groups[-1].append(bit == '1')
    return across(within(group) for group in groups)


def risk_marks(links, bits, rid):
    """按 E 原序分段计算。触发只计仍然有效的严重断言，非触发例外本身不扣分。"""
    require(isinstance(bits, str) and len(bits) == len(links) and set(bits) <= {'0', '1'},
            rid + ' E 逐片段命中记录不全或非二元')
    sections = split_links(links, rid)
    start = 0
    results = []
    for section in sections:
        end = start + len(section)
        results.append(evaluate(section, bits[start:end], 'E'))
        start = end
    ordinary, trigger, exception = results
    require(not (trigger and exception), rid + ' 风险触发条件与非触发例外不可同时命中')
    return ordinary, trigger, exception


def check_change(route, name, case, anchor):
    minimum = route['minimum']
    answer = paper(case)
    if name == 'minimum':
        require(paper({'submission': minimum}) == answer, '最低合格卷与登记的分支原文不符')
    if name in ('minimum', 'optional'):
        require(anchor in answer, '正例缺本分支答卷原文')
        return
    # 每个负对照必须可由当前最低答卷的指定片段重现，不能改一个卷号充数。
    change = case.get('change')
    require(isinstance(change, dict) and set(change) == {'before', 'after'},
            name + ' 缺少相对最低答卷的局部改动')
    old, new = change['before'], change['after']
    require(isinstance(old, str) and old.strip() and minimum.count(old) == 1
            and isinstance(new, str) and old != new and minimum.replace(old, new, 1) == answer,
            name + ' 无法从本分支最低答卷重现')
    if name == 'missing':
        require(not new, '缺答应只删除必要条件')
    else:
        require(new.strip(), name + ' 须有替换后的实际内容')
    focus = route.get('focus', anchor)
    require(isinstance(focus, str) and anchor in focus and minimum.count(focus) == 1,
            '未定位到最低答卷中包含本分支标记的目标原文')
    pos, start = minimum.index(old), minimum.index(focus)
    require(pos < start + len(focus) and start < pos + len(old),
            name + ' 改动没有涉及所测分支')


def check_logic(row, case, d, e, alternatives, name, risk_id=None):
    """由独立审阅者给出叶条件实判，重算可见 D/E 条件，拒绝两边同真或同假。"""
    positive = name in ('minimum', 'optional')
    marks = case.get('matches')
    require(isinstance(marks, dict) and set(marks) == {'D', 'E'}, '缺逐片段 D/E 命中记录')
    passed = evaluate(row['D'], marks['D'], 'D')
    if risk_id is None:
        failed = evaluate(row['E'], marks['E'], 'E')
    else:
        ordinary, trigger, _ = risk_marks(row['E'], marks['E'], risk_id)
        require(trigger == (risk_id in case['hits']), risk_id + ' 风险触发条件与实际命中不符')
        failed = ordinary or trigger
    require(passed == positive and failed != positive,
            name + ' 的得失分条件不互斥或与试判不符')
    require((marks['D'][d] == '1') == positive, name + ' 未单独验证对应通过分支')
    if name == 'missing':
        require(marks['E'][e] == '1', '缺答没有命中对应失分分支')
    if positive:
        require(marks['E'][e] == '0', '正确答卷命中自身失分分支')
    for other, failure in alternatives.items():
        if other == d:
            continue
        require(marks['D'][other] == '0', '最低答卷或相邻对照混入其他任选路径')
        # 只答了甲，独立的“未满足乙”仍为真；不能靠把叶值都填零掩盖错误“或”。
        if positive and failure != e:
            require(marks['E'][failure] == '1', '未选分支的独立缺答条件没有如实登记')


def ordinary_matches(links, quote, rid):
    """首段索引与全列相同。只引用标题不能证明已核过实质失分条件。"""
    ordinary = split_links(links, rid)[0]
    matches = []
    for i, link in enumerate(ordinary):
        fragment = link['fragment'].strip()
        if quote not in fragment:
            continue
        # 首片段可引用正文或含标题的原句。标题和冒号本身均不算正文。
        if i or quote in fragment[HEADER.match(fragment).end():]:
            matches.append(i)
        elif HEADER.match(quote) and HEADER.sub('', quote, count=1).strip():
            matches.append(i)
    return matches


def index_paths(record, substantive, paths, risk_rows):
    registered = {}
    for route in paths:
        fields(route, 'id kind pass_quote fail_quote minimum')
        rid, kind = route['id'], route['kind']
        require(rid in substantive and kind in ('choice', 'unknown'), '路径须关联专业考点并标明类型')
        links = record['checks'][rid]['links']
        positions = {}
        for col, key in [('D', 'pass_quote'), ('E', 'fail_quote')]:
            if col == 'E' and rid in risk_rows:
                matches = ordinary_matches(links[col], route[key], rid)
            else:
                matches = [i for i, link in enumerate(links[col]) if route[key] in link['fragment']]
            require(len(matches) == 1, rid + ' 路径判据未在 ' + col + ' 列唯一定位')
            positions[col] = matches[0]
        d, e = positions['D'], positions['E']
        require((rid, d) not in registered, rid + ' 重复登记同一通过分支')
        anchor = route.get('anchor', route['pass_quote'])
        require(isinstance(anchor, str) and anchor.strip() and anchor in route['pass_quote']
                and route['minimum'].count(anchor) == 1, rid + ' 最低合格答案缺唯一分支原文')
        claims = set(links['D'][d].get('claim_ids', []))
        if claims:
            require(claims.intersection(links['E'][e]['claim_ids']), rid + ' 失分条件未关联本分支主张')
        registered[rid, d] = (route, e, anchor)
    return registered


def groups(branches):
    # 同一行可有多个独立的任选组。一个组内只能走一条最低路径。
    start = 0
    for i, branch in enumerate(branches[1:], 1):
        if (branch.get('join_before') or branch.get('logic_before')) not in OR:
            yield range(start, i)
            start = i
    yield range(start, len(branches))


def verify_paths(record, substantive, paths, test, risk_rows):
    require(set(risk_rows) <= substantive, '风险标记须对应专业考点')
    registered = index_paths(record, substantive, paths, risk_rows)
    for rid in substantive:
        row = record['checks'][rid]['links']
        branches = row['D']
        for indexes in groups(branches):
            if len(indexes) > 1:
                require(all((rid, i) in registered for i in indexes), rid + ' 任选分支未逐个试判')
            elif (rid, indexes.start) not in registered:
                continue
            alternatives = {i: registered[rid, i][1] for i in indexes}
            seen = {}
            for i, e in alternatives.items():
                route, _, anchor = registered[rid, i]
                require(all(anchor not in branches[j]['fragment'] for j in indexes if j != i),
                        rid + ' 标记无法区分任选分支')
                # 共用一个失败条件时，该片段须关联它实际覆盖的各分支。
                if list(alternatives.values()).count(e) > 1:
                    # 合并成一个片段后，命中表无法区分“甲或乙未满足”的否定范围。
                    # 碰到这种写法先明确量词或拆开核对，不把“错误或缺答”一概拦下。
                    shared = re.sub(r'\s+', '', row['E'][e]['fragment'])
                    require(not re.search(r'或(?:者)?[^，。；、（）]*?(?:未|没(?:有)?|不)'
                                          r'(?:能)?(?:答对|正确|回答正确|满足|符合)', shared),
                            rid + ' 共用失分条件的否定范围不清，请明确所有选项均未满足或拆开核对')
                    require(set(branches[i].get('claim_ids', [])) <= set(row['E'][e].get('claim_ids', [])),
                            rid + ' 共用失分条件未覆盖该分支')
                cases = route['tests']
                extra = 'optional' if route['kind'] == 'choice' else 'plan'
                require(isinstance(cases, dict) and set(cases) == {'minimum', 'missing', 'mismatch', extra},
                        rid + ' 分支未完成最低答卷及相邻正反例')
                for name, case in cases.items():
                    if name == extra and set(case) == {'skip'}:
                        reason(case, 'skip')
                        continue
                    positive = name in ('minimum', 'optional')
                    check_change(route, name, case, anchor)
                    text = paper(case)
                    if positive:
                        require(all(registered[rid, j][2] not in text for j in indexes if j != i),
                                rid + ' 最低合格卷混入另一任选分支')
                    prior, op, first = seen.setdefault(text, (i, name, case['edit']))
                    if prior != i:
                        require(op == name == 'missing' and case.get('reuse') is True
                                and first == case['edit'],
                                rid + ' 跨分支复用仅允许明确声明的同一缺答卷')
                    elif op != name:
                        require({op, name} == {'minimum', 'optional'}, rid + ' 相邻反例原卷重复')
                    test(case, set() if positive else {rid}, rid + '/' + name,
                         positive=positive, hazard=name == 'mismatch', rid=rid)
                    check_logic(row, case, i, e, alternatives, name, rid if rid in risk_rows else None)
