"""把三位 Judge 的独立校准票绑定到本版已实测的最小充分答案和逐项错答。"""
from blind_review import verify_votes
import focused_review as focus
import calibration_bundles as bundles
import calibration_decisions as decisions
from fact_review import extend_sources, relations, verify_facts
from evidence_trace import read
from calibration_scope import scope_hash, stage_hash
from grading_boundaries import paper
from judge_reliability import analyze
from model_pilot import dispute_sources, text_hash
from review_checks import attachment, require


def verify_controls(record, root, upstream, weights, caps, process, *, current=None):
    plan = record.get('judge_plan')
    require(isinstance(plan, dict) and 'calibration' in plan, '缺预设正反例校准 judge_plan')
    require('scope' not in plan, '末轮校准必须整卷判定')
    minimum = paper({'submission': upstream['handoff']['minimum_answer']})
    wrong = [row['wrong'] for row in record['fairness']['rows'].values()]
    if bundles.active(record):
        from calibration_scope import worklist
        require(current and len(plan['trials']) == 2, '组合校准后须分别核末轮正反两张整卷')
        schedule = worklist(record, current, caps)
        bundles.inspect_packets(record, root, current, schedule, grading=upstream)
    if current is not None:
        stages = plan['stages']
        grouped = {}
        for case in wrong:
            require(case.get('scope'), '实质错答缺局部范围')
            grouped.setdefault(tuple(case['scope']), {})[paper(case)] = case
        limits = {}
        if focus.enabled(record):
            approved = focus.grouped(record, focus.counts(record, caps))
            grouped = {scope: {text: pair[0] for text, pair in cases.items()} for scope, cases in approved.items()}
            limits = {scope: {text: pair[1] for text, pair in cases.items()} for scope, cases in approved.items()}
        require(isinstance(stages['panels'], list), '缺局部校准原票')
        for group in stages['panels']:
            ids = tuple(group['scope'])
            require(ids in grouped, '局部校准范围重复或与错答不符')
            examples = grouped.pop(ids)
            local = dict(group, weights={k: weights[k] for k in ids},
                         caps={k: caps[k] for k in ids if k in caps},
                         process=sorted(process.intersection(ids)), ai_judges=record['judges'])
            verify_group(record, root, upstream, local, local['weights'], local['caps'],
                         set(local['process']), examples, set(examples), None,
                         local_hash=scope_hash(record, current, ids), limits=limits.get(ids))
        require(not grouped, '未覆盖全部专业项的局部实质错答')
        wrong = [plan['integrated']]
    examples = {paper(case): case for case in wrong}
    required = {minimum, *examples}
    for pair in record['fairness']['cases'].values():
        for key in ('base', 'variant'):
            case = pair[key]
            if 'scope' not in case and (current is None or paper(case) == minimum):
                examples[paper(case)] = case
    if 'minimum' in record['fairness']:
        examples[minimum] = record['fairness']['minimum']
    verify_group(record, root, upstream, plan, weights, caps, process, examples, required, minimum)


def verify_group(record, root, upstream, plan, weights, caps, process, examples, required,
                 minimum, *, local_hash=None, limits=None):
    preset = read(attachment(root, plan['calibration'], '预设正反例'))
    carry = False
    if not local_hash and preset.get('revision') != record['revision']:
        from pilot_delta import same_whole
        carry = same_whole(record, root, preset)
    if local_hash:
        # 只有未受本轮修订影响且判据、条件、卷文和凭据一致的局部组可以保留。
        affected = record['judge_plan']['stages']['rechecks']
        refresh = any(k in affected and paper(row['wrong']) in examples
                      for k, row in record['fairness']['rows'].items())
        if limits:
            refresh = bool(set(affected).intersection(plan['scope']))
        require(preset.get('scope') == plan['scope']
                and (not refresh or preset['revision'] == record['revision']),
                '局部范围不符或受影响项未用本轮新票')
    elif 'stages' in plan and not carry:
        require(preset.get('stages_sha256') == stage_hash(record),
                '整卷校准未绑定完成后的局部复查记录')
    require(preset.get('task_id') == record['task_id']
            and (carry or ((local_hash or preset.get('revision') == record['revision'])
                 and preset.get('rubric_sha256') == (local_hash or record['review']['rubric_sha256'])))
            and preset.get('conditions_sha256') == text_hash(record['conditions']),
            '预设正反例与题号、版本、评分表或条件不符')
    judges = set(record['judges'])
    require(isinstance(preset.get('cases'), dict) and set(preset['ai_judges']) == judges
            and isinstance(plan.get('ai_judges'), list) and len(plan['ai_judges']) == 3
            and set(plan['ai_judges']) == judges
            and plan['weights'] == weights and plan['caps'] == caps
            and set(plan.get('process', [])) == process, '校准名单、预设或算分条件与本版不符')
    report = analyze(plan, root)
    require((local_hash and limits) or (report['panel_status'] == 'three_ballots_per_paper'
            and (local_hash or report['controls']['has_both_kinds'])),
            '预设正反例须齐备，每卷须有 3 个独立 AI Judge 的原票')

    fact_plan = {k: v for k, v in relations(record).items() if k in weights}
    seen = set()
    for trial in plan['trials']:
        sid = trial['submission_id']
        control = preset['cases'][sid]
        text = paper({'submission': attachment(root, trial['submission'], '校准卷').read_text(encoding='utf-8-sig')})
        require(text in examples and text not in seen, '校准卷重复或未经本版公平性测试')
        seen.add(text)
        case = examples[text]
        preset_bits = dict(zip(weights, map(int, case['expected'])))
        require(control['verdicts'] == preset_bits and set(control['hits']) == set(case['expected_hits']),
                sid + ' 预设正反例与事前逐项预期不符')
        reviewed = decisions.verified(record, case, list(weights))
        require(reviewed or (case['actual'] == case['expected'] and set(case['hits']) == set(case['expected_hits'])),
                sid + ' 实判改变须有终局裁决')
        bits = dict(zip(weights, map(int, case['actual'])))
        if text == minimum:
            require(all(record['ballots'][j] == ref['path'] and record['ballot_sha256'][j] == ref['sha256']
                        for j, ref in trial['ballots'].items()), '最小充分答案的三张盲判原票与登记不符')
        votes = [read(attachment(root, ref, '校准原票')) for ref in trial['ballots'].values()]
        final = dict(verdicts=bits, hits=case.get('hit_quotes', {}), disputes=trial.get('disputes', {}))
        allowed = dispute_sources(record, upstream, text)
        if fact_plan:
            extend_sources(root, trial, allowed, fact_plan, text)
        single = bool(local_hash and limits and limits[text] == 1 and len(votes) == 1)
        if single:
            focus.single(votes, final, trial, sid)
        else:
            verify_votes(votes, final, label='校准 ' + sid, expected_ids=judges, allowed=allowed)
        if fact_plan:
            verify_facts(root, trial, votes, final, text, fact_plan, allowed, record, single=single)
    require(required <= seen, '本组校准缺预设对照卷或实质错答')
