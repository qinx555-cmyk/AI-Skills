"""新版逐项公平性核验。逐字定位和算术由程序校验，语义归属交给独立审阅者。"""
from evidence_trace import assess_handoff, identity
from grading_boundaries import paper
from review_checks import require

VARIANTS = {'paraphrase', 'order', 'context', 'brief', 'source', 'method', 'inactive'}
MANUAL = {'contradiction', 'synonym', 'linked', 'new_source', 'context', 'same_error'}
BLOCKED = {'C': '按原规则复判', 'D': '退回评分设计', 'E': '退回制答',
           'F': '退回审题', 'H': '保留待核，补证或独立裁决'}


def notes(row, keys, label):
    for key in keys.split():
        s = row.get(key) if isinstance(row, dict) else None
        require(isinstance(s, str) and s.strip(' 。.!！\n\t').casefold() not in {
            '', '待核', '未核', '未实测', '无', '略', '同上', '不适用', '已核', '未测试',
            'todo', 'tbd', 'ok', 'n/a', '-', '?', '/'}, f'{label} 缺少具体依据 {key}')


def exact(data, keys, label):
    require(isinstance(data, dict) and data.keys() == set(keys), label + ' 缺项或含无关编号')


def coverage_plan(plan, question, needs=None):
    """出卷前只在本机核对通道，不决定检索词，不将核验资料送入模型。"""
    require(isinstance(plan, dict) and plan, '发题前须核实可答性 coverage')
    if needs is not None:
        exact(plan, needs, '工具覆盖与题意')
    for q, row in plan.items():
        notes(row, 'quote source channel basis', q)
        require(row['quote'] in question, q + ' 可答性依据未对应题面')
        require(row['channel'] in {'paper', 'prompt', 'equivalent'},
                q + ' 必要资料不可得或未核，退回题面或工具条件')
        if row['channel'] == 'equivalent':
            notes(row, 'alternative', q)


def pilot_conditions(upstream, coverage, retrieval):
    """抽签前和回放时复用同一份已审核的约束，不向模型透露内部字段。"""
    plan = assess_handoff(upstream)
    require(plan['mode'] in ('open', 'prompt') and plan['retrieval'] in ('combined', 'mcp-only'),
            '现行三卷协议不支持独立附件、禁检索、用户追答或未确定的工具条件，保留原题，退回核查')
    require(plan['retrieval'] == retrieval, '实际检索模式与上游工具权限不符')
    if plan['mode'] == 'prompt':
        require(isinstance(coverage, dict) and all(isinstance(row, dict) and row.get('channel') == 'prompt'
                                                   for row in coverage.values()),
                '题面自足模式的必要资料须已在原题中提供')


def fairness(record, upstream, professional, trial):
    audit = record.get('fairness', {})
    notes(record['review'], 'fairness_check', '独立终审')
    rows, cases = audit.get('rows'), audit.get('cases')
    exact(rows, professional, '专业考点误伤测试')
    require(isinstance(cases, dict), '缺公平性对照卷')
    from calibration_bundles import active, direct_targets
    targets = direct_targets(record) if active(record) else {}
    used, exercised, kinds = set(), {}, {}
    positives = set()
    def normalized(value):
        return ''.join(value.split())
    for rid, row in rows.items():
        notes(row, 'basis', rid)
        selected, skipped = row.get('tests'), row.get('skip', {})
        require(isinstance(selected, dict) and selected and isinstance(skipped, dict)
                and not selected.keys() & skipped.keys()
                and selected.keys() | skipped.keys() == VARIANTS,
                rid + ' 逐类登记适用的正确变体和排除理由')
        for key in skipped:
            notes(skipped, key, rid)
        links = record['checks'][rid]['links']
        claims = {c for branch in links['D'] for c in branch['claim_ids']}
        require(not any(upstream['claims'][c]['role'] == 'background' for c in claims),
                rid + ' 补充背景不得混入通过要求')
        conditional = {c for c in claims if upstream['claims'][c]['role'] == 'conditional'}
        # 限定条件须写进实际可见的通过和失败判据，不得藏在参考事实里。
        if conditional:
            require('inactive' in selected, rid + ' 条件性要求缺不适用正对照')
        exact(row.get('conditions', {}), conditional, rid + ' 条件性要求')
        for cid, edge in row.get('conditions', {}).items():
            notes(edge, 'pass_quote fail_quote', rid)
            for col, key in [('D', 'pass_quote'), ('E', 'fail_quote')]:
                require(any(edge[key] in part['fragment'] and cid in part['claim_ids']
                            for part in links[col]), rid + ' 条件分支未关联可见原句')
        pairs = []
        for kind, refs in selected.items():
            if isinstance(refs, str):
                refs = [refs]
            require(isinstance(refs, list) and refs and all(isinstance(v, str) for v in refs)
                    and len(refs) == len(set(refs)), rid + ' 对照编号缺漏或重复')
            pairs.extend((kind, ref) for ref in refs)
        for kind, ref in pairs:
            require(isinstance(ref, str) and ref in cases, rid + ' 缺正确变体 ' + kind)
            row_case = cases[ref]
            base, variant = row_case['base'], row_case['variant']
            a, b = paper(base), paper(variant)
            pair = (normalized(a), normalized(b))
            require(all(pair) and pair[0] != pair[1], rid + ' 对照卷未实质变化')
            require(kinds.setdefault(pair, kind) == kind, rid + ' 禁止将同一变化冒充不同测试类型')
            for case in (base, variant):
                if 'scope' in case:
                    require(rid in case['scope'], rid + ' 共用正确变体须核本项及关联项')
                elif ref in used:
                    continue
                if ref in targets and 'scope' in case:
                    if ref not in used:
                        trial(case, rid, 'positive', direct=targets[ref])
                else:
                    trial(case, rid, 'positive')
                if 'scope' not in case:
                    positives.add(paper(case))
            used.add(ref)
            require(row_case['kind'] == kind, rid + ' 变体类型不符')
            notes(row_case, 'reason', rid)
            if kind == 'context':
                notes(row_case, 'scope application', rid)
                before, later = row_case['scope'], row_case['application']
                require(before in b and later in b and before != later
                        and b.index(before) + len(before) <= b.rindex(later),
                        rid + ' 缺前文限定和后文承接原句')
            if kind == 'source':
                notes(row_case, 'locator', rid)
        # 源记录中的逐项删除卷另由 check_release 实测。此处再测实质错答。
        wrong = row['wrong']
        from focused_review import enabled
        require(paper(wrong).strip() and (enabled(record) or
                normalized(paper(wrong)) != normalized(paper(record['checks'][rid]['negative']))),
                rid + ' 错答和删除对照须可区分')
        trial(wrong, rid, 'severe' if rid in wrong.get('hits', []) else 'negative')
        exercised[rid] = set(selected)
    require(used == cases.keys(), '存在未核验的正确变体')
    if 'handoff' in upstream:
        notes(audit, 'handoff_check', '任务与考点交接')
        minimum = paper({'submission': upstream['handoff']['minimum_answer']})
        # 已有合格卷完全相同时可直接复用盲判，禁止以另一份更长的答案代替。
        if 'minimum' in audit:
            case = audit['minimum']
            require(isinstance(case, dict) and paper(case) == minimum, '最小充分答案与实测卷不一致')
            require('scope' not in case, '最小充分答案须整卷校准')
            trial(case, '最小充分答案', 'positive')
        else:
            require(minimum in positives, '缺最小充分答案的完整盲判')
    routes = {key: value['alternatives'] for key, value in upstream['openness'].items()
              if value['alternatives']}
    tested_routes = audit.get('alternatives', {})
    exact(tested_routes, routes, '替代路线与上游小问')
    for key, paths in routes.items():
        items = tested_routes[key]
        require(isinstance(items, list) and len(items) == len(paths), key + ' 替代路线未逐条试判')
        for path, item in zip(paths, items):
            rid = item['id']
            notes(item, 'quote reason', key)
            require(rid in record['requirements'][key] and rid in exercised
                    and item['kind'] in exercised[rid] and item['answer'] == path['answer'],
                    key + ' 替代路线与实际考点、测试类型或答案错配')
            refs = rows[rid]['tests'][item['kind']]
            ref = refs if isinstance(refs, str) else item.get('ref')
            require(isinstance(refs, str) or ref in refs, key + ' 缺对应的替代路径对照编号')
            require(item['quote'] in paper(cases[ref]['variant']), key + ' 替代路径未在通过卷定位')
    return exercised


def environment(call):
    signals = {c['output']['status'] for t in call.get('rounds', []) for c in t['calls']}
    flags = signals & {'invalid', 'unavailable', 'error', 'budget', 'no_results'}
    if any(c['output'].get('truncated') for t in call.get('rounds', []) for c in t['calls']):
        flags.add('truncated')
    if call.get('finish_reason') not in (None, 'stop'):
        flags.add('cutoff')
    if not signals and 'rounds' in call:
        flags.add('no_search')
    return flags


def signals(papers, rid):
    """从实际的汇总判定和锁票计算。K 待核不视为失败。"""
    bits = [g['verdicts'][rid] for g, votes in papers]
    out = set()
    # 三份原卷均被一致判零时，即使裁决后有改判，也保留最初的共同失分信号。
    initial = [all(v['verdicts'][rid] == 0 for v in (votes or [g])) for g, votes in papers]
    if bits.count(0) == 3 or (len(initial) == 3 and all(initial)):
        out.add('all_fail')
    elif bits.count(0) == 2:
        out.add('two_fail')
    if bits.count(1) == 3:
        out.add('all_pass')
    for g, votes in papers:
        if rid in g['hits'] or any(rid in v['hits'] for v in votes):
            out.add('cap')
        if any(v['verdicts'][rid] != g['verdicts'][rid]
               or v['hits'].get(rid) != g['hits'].get(rid) for v in votes):
            out.add('dispute')
        if g['verdicts'][rid] == 0 and list(g['verdicts'].values()).count(0) > 1:
            out.add('multiple')
    return out


def check_trial(trial, grade, response, call, *, focus=None):
    losses = {rid for rid, bit in grade['verdicts'].items() if bit == 0}
    if focus is None:
        exact(trial.get('losses'), losses, '逐项失分归因')
    else:
        require(isinstance(trial.get('losses'),dict)
                and losses & focus <= trial['losses'].keys() <= losses, '重点失分或风险缺归因')
    events = environment(call) if call is not None else set()
    if events:
        notes(trial, 'environment_check', '检索或收卷异常 ' + ','.join(sorted(events)))
    if len(losses) > 1:
        notes(trial, 'dependency_check', '同卷多项失分，核查重复扣分')
    for rid, item in trial['losses'].items():
        notes(item, 'cause evidence reason', rid)
        cause = item['cause']
        require(cause in ('A', 'B', 'G'), rid + ' ' + BLOCKED.get(cause, '归因类型错误'))
        if cause == 'A':
            require(item['evidence'] in response, rid + ' 错答引文未在原卷定位')
        if cause == 'G':
            notes(trial, 'environment_check', rid)
            notes(item, 'impact', rid)
            require(item.get('scope') == 'local', rid + ' 统一环境不可答须退回设计')
            require(item.get('event') in events - {'no_search', 'invalid', 'no_results'},
                    rid + ' 须用本卷回执证实检索或输出受限')
        if rid in grade['hits']:
            require(cause == 'A' and item['evidence'] == grade['hits'][rid],
                    rid + ' 封顶须核对仍有效的明确原句')


def crosscheck(record, papers, tested):
    """同判也需反证。人工识别等义、矛盾、共因和新证据，脚本验证覆盖和处理结果。"""
    pilot = record['pilot']
    require(pilot.get('issues') == [], '跨卷问题须核结并显式登记')
    checks = pilot.get('crosscheck')
    from pilot_focus import enabled, cross_ids
    compact=enabled(record)
    if compact:
        required=cross_ids(record,papers)
        require(isinstance(checks,dict) and required <= checks.keys() <= record['checks'].keys(),
                '跨卷异常缺复核 ' + str(sorted(required-set(checks or {}))))
    else:
        exact(checks, record['checks'], '三卷逐项比较')
    notes(record['review'], 'pilot_check', '独立终审')
    for rid, row in checks.items():
        auto = signals(papers, rid)
        manual = row.get('flags')
        require(isinstance(manual, list) and len(set(manual)) == len(manual) and set(manual) <= MANUAL, rid + ' 缺语义异常核查')
        require(isinstance(row.get('signals'), list) and sorted(row['signals']) == sorted(auto), rid + ' 重算异常应为 ' + str(sorted(auto)))
        notes(row, 'finding', rid)
        if compact:
            require(row.get('outcome') in ('confirmed','regraded'), rid+' 异常结论未核结')
            if row['outcome']=='regraded':
                require('dispute' in auto, rid+' 改判须保留原判')
                notes(row, 'replay', rid)
            if 'cap' in auto:
                notes(row,'risk_check',rid)
            if 'all_fail' in auto:
                notes(row,'shared_cause',rid+' 同一考点三卷失分须集中排除判据或题面问题')
            notes(row,'decision',rid)
            continue
        if 'outcome' in row:
            require(row['outcome'] in ('confirmed', 'regraded'), rid + ' 仍有未决争议')
        if 'all_pass' in auto:
            notes(row, 'consistency', rid + ' 三卷通过仍须查矛盾或错误放行')
        if 'multiple' in auto:
            notes(row, 'independence', rid + ' 检查独立损失与连扣')
        if row.get('outcome') == 'regraded':
            require('dispute' in auto, rid + ' 改判须保留不同于原判的判票')
            notes(row, 'replay', rid)
        if not (manual or auto & {'all_fail', 'two_fail', 'cap', 'dispute'}):
            continue
        notes(row, 'support against decision', rid + ' 反向复核')
        require(identity(row['support']) != identity(row['against']), rid + ' 正反依据相同')
        if 'all_fail' in auto:
            notes(row, 'question answer rubric judge tools', rid + ' 三卷共同失分专项核查')
            require(len({identity(row[k]) for k in ('question','answer','rubric','judge','tools')}) == 5,
                    rid + ' 共同失分须分别核查五种原因')
        if 'dispute' in auto:
            notes(row, 'adjudication', rid + ' 分歧与改判')
        if 'cap' in auto:
            notes(row, 'risk_check', rid)
        if 'contradiction' in manual:
            notes(row, 'conflict_check', rid)
        if 'synonym' in manual:
            notes(row, 'equivalence_check', rid)
        if 'new_source' in manual:
            notes(row, 'source_check', rid)
        if 'same_error' in manual:
            notes(row, 'shared_cause', rid)
        if 'linked' in manual:
            notes(row, 'reverse', rid)
        if rid in tested:
            kind = row.get('control')
            require(kind in tested[rid], rid + ' 缺已验证的相邻正确对照')
            if 'context' in manual:
                require(kind == 'context', rid + ' 跨段争议须复测上下文承接')
        else:
            notes(row, 'control', rid + ' 平台或表达对照复核')
        require(row.get('outcome') in ('confirmed', 'regraded'),
                rid + ' 存在未关闭缺陷，须退回、复判及复验')
