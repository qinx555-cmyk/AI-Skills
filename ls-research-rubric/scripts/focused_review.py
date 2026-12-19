"""精简流程仅影响局部校准。正式判卷、整卷校准和初次试答继续核三票。"""
from blind_review import substantive
from grading_boundaries import paper
from review_checks import require

POLICY = 'focused-v1'
FLAGS = {'risk', 'decision', 'disputed', 'complex', 'anomaly'}


def enabled(record):
    stages = record.get('judge_plan', {}).get('stages', {})
    require('policy' not in stages or stages['policy'] == POLICY, '未知复核制度')
    return stages.get('policy') == POLICY


def seed(book):
    page = book.worksheets[1]
    return dict(policy=POLICY, priority={row[0].value: ['risk'] if row[8].value else []
                for row in page.iter_rows(min_row=12, max_col=9) if row[0].value})


def counts(record, risks=()):
    stages = record['judge_plan']['stages']
    priorities = stages.get('priority')
    ids = record['checks'].keys()
    require(isinstance(priorities, dict) and priorities.keys() == ids, '须逐行确定校准级别 priority')
    for k, flags in priorities.items():
        require(isinstance(flags, list) and len(set(flags)) == len(flags) and set(flags) <= FLAGS,
                k + ' 校准类别无效')
    risks = set(risks) | set(record['judge_plan'].get('caps', {}))
    risks.update(item['id'] for item in record.get('hazards', {}).values())
    require(all('risk' in priorities[k] for k in risks), '风险行不得降为单审')
    if '-T5-' in record['task_id']:
        require(any('decision' in flags and 'links' in record['checks'][k]
                    for k, flags in priorities.items()), 'T5 须标出直接影响立项或决策的专业项 decision')
    return {k: 3 if flags else 1 for k, flags in priorities.items()}


def cases(record):
    """按实际题文和局部范围去重。相同卷同时承担多项目标时从严。"""
    from calibration_bundles import active
    bundled = active(record)
    if not bundled:
        for k, row in record['checks'].items():
            yield k, record['fairness']['rows'][k]['wrong'] if 'links' in row else row['negative']
    # 第③步维持三组各三票。与第②步同一材料且同范围、同预设的三审可直接关联。
    for item in record.get('hazards', {}).values():
        k = item['id']
        for key in ('ordinary', 'severe', 'control'):
            case = item[key]
            if bundled:
                wrong = record['fairness']['rows'][k]['wrong']
                if (paper(wrong) == paper(case) and wrong.get('scope') == case.get('scope')
                        and wrong.get('simulation') == case.get('simulation')):
                    require(all(wrong.get(f) == case.get(f) for f in
                            ('expected','expected_hits','actual','hits'))
                            and wrong.get('hit_quotes', {}) == case.get('hit_quotes', {}),
                            k + ' 第②步与风险专项同卷判定冲突')
                    continue
            yield k, case


def grouped(record, required):
    out = {}
    for k, case in cases(record):
        scope = tuple(case['scope'])
        require(k in scope, k + ' 局部卷缺直接目标')
        body = paper(case)
        group = out.setdefault(scope, {})
        other, count = group.get(body, (case, 0))
        require(all(other.get(key) == case.get(key) for key in ('expected', 'expected_hits', 'hit_quotes')),
                k + ' 同一局部卷的预判不一致')
        group[body] = (case, max(count, required[k]))
    return out


def single(votes, final, trial, label):
    # judge_reliability.analyze 已核文件、盲判身份、预设和逐项判定。
    require(len(votes) == 1 and not trial.get('disputes') and not trial.get('retests')
            and not trial.get('repeats'), label + ' 存在争议或重判，须升级三审')
    vote = votes[0]
    require(all(vote[k] == final[k] for k in ('hits', 'verdicts'))
            and all(map(substantive, vote['reasons'].values())), label + ' 单审与预设不符或依据不足，须升级三审')


def final_review(record, root, caps):
    """审核意见集中在关键判据、实质分歧和修订项。常规项沿用已核实的绑定证据。"""
    from evidence_trace import read
    from review_checks import attachment
    stages = record['judge_plan']['stages']
    required = {k for k, n in counts(record, caps).items() if n == 3} | set(stages['rechecks'])
    for plan in [record['judge_plan'], *stages['panels']]:
        for trial in plan['trials']:
            required.update(trial.get('disputes', {}))
            required.update(trial.get('retests', {}))
    for packet in stages.get('bundles', {}).get('packets', []):
        for sid, item in packet['items'].items():
            required.update(item.get('disputes', {}))
            required.update(item.get('retests', {}))
            if 'escalation' in item:
                preset = read(attachment(root, packet['calibration'], '组合卷预设'))
                required.update(preset['items'][sid]['targets'])
    pilot = record['pilot']
    from pilot_focus import enabled
    compact = enabled(record)
    if compact:
        required.update(pilot.get('crosscheck', {}))
    if pilot.get('source') == 'manual':
        batch = read(attachment(root, pilot['batch'], '复验批次'))
        required.update(batch.get('repair', {}).get('targets', []))
    for trial in pilot['trials']:
        if compact:
            required.update(trial['recheck'])
        grade = read(attachment(root, trial['grade'], '试答判定'))
        required.update(grade.get('disputes', {}))
        required.update(trial.get('retests', {}))
    notes = record['review'].get('focus', {})
    require(isinstance(notes, dict) and required <= notes.keys() <= record['checks'].keys()
            and all(map(substantive, notes.values())), '独立终审缺重点、争议或修改项查证意见 ' +
            str(sorted(required - set(notes or {}))))
