"""把三位 Judge 的独立校准票绑定到本版已实测的最小充分答案和逐项错答。"""
from blind_review import verify_votes
from evidence_trace import read
from grading_boundaries import paper
from judge_reliability import analyze
from model_pilot import dispute_sources, text_hash
from review_checks import attachment, require


def verify_controls(record, root, upstream, weights, caps, process):
    plan = record.get('judge_plan')
    require(isinstance(plan, dict) and 'calibration' in plan, '缺预设正反例校准 judge_plan')
    preset = read(attachment(root, plan['calibration'], '预设正反例'))
    require(preset.get('task_id') == record['task_id'] and preset.get('revision') == record['revision']
            and preset.get('rubric_sha256') == record['review']['rubric_sha256']
            and preset.get('conditions_sha256') == text_hash(record['conditions']),
            '预设正反例与题号、版本、评分表或条件不符')
    judges = set(record['judges'])
    require(isinstance(preset.get('cases'), dict) and set(preset['ai_judges']) == judges
            and isinstance(plan.get('ai_judges'), list) and len(plan['ai_judges']) == 3
            and set(plan['ai_judges']) == judges
            and plan['weights'] == weights and plan['caps'] == caps
            and set(plan.get('process', [])) == process, '校准名单、预设或算分条件与本版不符')
    report = analyze(plan, root)
    require(report['panel_status'] == 'three_ballots_per_paper' and report['controls']['has_both_kinds'],
            '预设正反例须齐备，每卷须有 3 个独立 AI Judge 的原票')

    minimum = paper({'submission': upstream['handoff']['minimum_answer']})
    wrong = [row['wrong'] for row in record['fairness']['rows'].values()]
    required = {minimum, *(paper(case) for case in wrong)}
    examples = {paper(case): case for case in wrong}
    # 正确变体可额外加入盲判。其余制表测试仍按原来的逐项验收规则处理。
    for pair in record['fairness']['cases'].values():
        for key in ('base', 'variant'):
            examples[paper(pair[key])] = pair[key]
    if 'minimum' in record['fairness']:
        examples[minimum] = record['fairness']['minimum']
    seen = set()
    for trial in plan['trials']:
        sid = trial['submission_id']
        control = preset['cases'][sid]
        text = paper({'submission': attachment(root, trial['submission'], '校准卷').read_text(encoding='utf-8-sig')})
        require(text in examples and text not in seen, '校准卷重复或未经本版公平性测试')
        seen.add(text)
        case = examples[text]
        bits = dict(zip(weights, map(int, case['expected'])))
        require(control['verdicts'] == bits and set(control['hits']) == set(case['expected_hits']),
                sid + ' 预设正反例与事前逐项预期不符')
        if text == minimum:
            require(all(record['ballots'][j] == ref['path'] and record['ballot_sha256'][j] == ref['sha256']
                        for j, ref in trial['ballots'].items()), '最小充分答案的三张盲判原票与登记不符')
        votes = [read(attachment(root, ref, '校准原票')) for ref in trial['ballots'].values()]
        final = dict(verdicts=bits, hits=case.get('hit_quotes', {}), disputes=trial.get('disputes', {}))
        verify_votes(votes, final, label='校准 ' + sid, expected_ids=judges,
                     allowed=dispute_sources(record, upstream, text))
    require(required <= seen, '校准须包含最小充分答案和每个专业项的实质错答')
