"""按同题、同版、同条件统计三位 AI Judge 裁决前的原票。只读，不发题、不验收、不改分。"""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
import hashlib
from itertools import combinations
import json
from pathlib import Path
import re
import sys

from evidence_trace import canonical, fields, local, read
from review_checks import attachment, identity, require


def ratio(count, total):
    return dict(n=count, denominator=total, rate=count / total if total else None)


def agreement(counts):
    return dict(items=ratio(counts['agree'], counts['compared']),
                skipped_pending=counts['pending'],
                risk_disagreement=ratio(counts['risk_disagree'], counts['risk_compared']))


def compare(counts, first, second, caps):
    for rid, bit in first['verdicts'].items():
        other = second['verdicts'][rid]
        if '?' in (bit, other):
            counts['pending'] += 1
            continue
        counts['compared'] += 1
        counts['agree'] += bit == other
        if rid in caps:
            counts['risk_compared'] += 1
            counts['risk_disagree'] += (rid in first['hits']) != (rid in second['hits'])


def score(vote, weights, caps):
    if '?' in vote['verdicts'].values():
        return None
    raw = sum(weights[rid] * value for rid, value in vote['verdicts'].items())
    return min([raw / sum(weights.values())] + [caps[rid] for rid in vote['hits']])


def ranking(pairs):
    """按未舍入的封顶后分值两两比较。单方并列也单列，不混入严格排序。"""
    ties = Counter()
    agree = compared = 0
    for (a, x), (b, y) in combinations(pairs, 2):
        if a == b or x == y:
            ties['both' if a == b and x == y else 'first' if a == b else 'second'] += 1
        else:
            compared += 1
            agree += (a > b) == (x > y)
    return dict(scored_papers=len(pairs), strict_order=ratio(agree, compared),
                ties={k: ties[k] for k in ('both', 'first', 'second')})


def number(value):
    require(type(value) in (int, float), '权重或上限应为数值')
    return Fraction(str(value))


def frozen_vote(vote, trial, text, weights, caps, process):
    # 正式原判可能没有匿名试答用的 reasons。只对已按正式流程核验过的卷做诊断。
    bits, hits = vote['verdicts'], vote['hits']
    require(bits.keys() == weights.keys() and hits.keys() <= caps.keys(), '考点或风险项不符')
    require(all((type(b) is int and b in (0, 1)) or (b == '?' and k in process)
                for k, b in bits.items()), '原判非二元或待核项不符')
    require(all(bits[k] == 0 and isinstance(q, str) and q.strip() and q in text
                for k, q in hits.items()), '风险与失分或原句不符')
    for k in ('run_id', 'trace_sha256'):
        require(vote.get(k) == trial.get(k), '轨迹或执行批次不符')
    if any(bits[r] != '?' for r in process):
        fields(vote, 'run_id trace_sha256')
        require(re.fullmatch('[a-f0-9]{64}', vote['trace_sha256']), '轨迹摘要格式不符')
    if {'raw', 'final', 'total'}.intersection(vote):
        total = sum(weights.values())
        require(number(vote['total']) == total, '原判分母与统计配置不一致')
        final = score(vote, weights, caps)
        if final is None:
            require(vote['raw'] is vote['final'] is None, '待核卷须暂缓总分')
        else:
            require(number(vote['raw']) == sum(weights[k] * b for k, b in bits.items())
                    and abs(number(vote['final']) - final) <= Fraction(1, 20000),
                    '原判和统计配置算分不一致')


def check_control(control, binding, weights, caps):
    require(all(control.get(k) == v for k, v in binding.items()), '预设与对照卷或条件不一致')
    kind, bits, hits = control['kind'], control['verdicts'], control['hits']
    require(kind in ('positive', 'negative') and bits.keys() == weights.keys()
            and all(type(x) is int and x in (0, 1) for x in bits.values())
            and (kind == 'negative') == (0 in bits.values()), '预设正反例或判定不符')
    require(isinstance(hits, list) and len(set(hits)) == len(hits)
            and set(hits) <= caps.keys() and all(bits[r] == 0 for r in hits), '预设风险不符')


def against_control(counts, vote, control, caps):
    for rid, expected in control['verdicts'].items():
        bit = vote['verdicts'][rid]
        if bit == '?':
            counts['pending'] += 1
            continue
        counts[expected, bit] += 1
        if rid in caps:
            counts['risk', rid in control['hits'], rid in vote['hits']] += 1


def control_stats(c):
    return dict(false_reject=ratio(c[1, 0], c[1, 0] + c[1, 1]),
                false_pass=ratio(c[0, 1], c[0, 0] + c[0, 1]),
                missed_risk=ratio(c['risk', True, False], c['risk', True, False] + c['risk', True, True]),
                extra_risk=ratio(c['risk', False, True], c['risk', False, True] + c['risk', False, False]),
                skipped_pending=c['pending'])


def batch(plan, root):
    sources = {'batch', 'draw', 'manifest', 'calibration'}.intersection(plan)
    require(len(sources) == 1, '试答、正式卷和预设对照须分批统计')
    source = sources.pop()
    ref = plan[source]
    meta = read(attachment(root, ref, '批次依据'))
    fields(meta, 'task_id revision rubric_sha256')
    context = {k: meta[k] for k in ('task_id', 'revision', 'rubric_sha256')}
    key = 'freeze_id' if source == 'manifest' else 'conditions_sha256'
    context[key] = meta[key]
    if source in ('batch', 'draw'):
        context[source + '_sha256'] = ref['sha256']
    elif source == 'manifest':
        require(meta.get('schema') == '1211-manifest-v1', '冻结清单格式不符')
    else:
        context['calibration_sha256'] = ref['sha256']
    for name in (key, 'rubric_sha256'):
        require(isinstance(meta[name], str) and re.fullmatch('[a-f0-9]{64}', meta[name]),
                '缺有效版本摘要 ' + name)
    return source, context, meta


def analyze(plan, root):
    source, context, meta = batch(plan, root)
    key = source + '_sha256'
    binding = {key: context[key]} if source in ('batch', 'draw') else context
    weights = {k: number(v) for k, v in plan['weights'].items()}
    caps = {k: number(v) for k, v in plan['caps'].items()}
    process = plan.get('process', [])
    require(weights and all(k.strip() and w > 0 for k, w in weights.items()), '考点或权重无效')
    require(isinstance(process, list) and len(set(process)) == len(process)
            and set(process) <= weights.keys(), '过程项无效')
    process = set(process)
    require(caps.keys() <= weights.keys() - process and all(0 <= c <= 1 for c in caps.values()),
            '风险项或上限无效')
    if source == 'manifest':
        require(process == set(meta['required_skills']), '过程项与冻结清单不符')

    panel = meta.get('ai_judges', plan.get('ai_judges'))
    if panel is not None:
        require(isinstance(panel, list) and len(panel) == len({identity(j) for j in panel}) == 3,
                '固定名单须为三位不同 AI Judge')
        require('ai_judges' not in plan or (isinstance(plan['ai_judges'], list)
                and len(plan['ai_judges']) == 3 and set(plan['ai_judges']) == set(panel)),
                '名单与批次不符')
    trials = plan['trials']
    require(isinstance(trials, list) and trials, '缺少样本')
    if source == 'batch':
        from model_pilot import manual_trials
        if 'repair' in meta:
            repair = meta['repair']
            if repair['kind'] != 'local':
                require(len(trials) == 3 and all(t.get('ballots') == {} for t in trials)
                        and {t['run_id']: t['submission'] for t in trials} ==
                        {t['run_id']: t['submission'] for t in manual_trials(meta)}, '复用范围与原卷不符')
                return dict(scope='batch', panel_status='carried_forward', papers=3,
                            plan_sha256=canonical(plan), new_ballots=0)
            ids = set(repair['targets'])
            require(ids and ids <= weights.keys(), '局部判票统计范围不符')
            weights = {k: weights[k] for k in ids}
            caps = {k: caps[k] for k in ids if k in caps}
            process = process & ids
        expected = {t['run_id']: t['submission'] for t in manual_trials(meta)}
        require(len(trials) == 3 and {t['run_id']: t['submission'] for t in trials} == expected,
                '人工试答须用收齐的同版三份原卷')
    cases = meta.get('cases') if source == 'calibration' else None
    if source == 'calibration' and 'cases' in meta:
        require(isinstance(cases, dict) and cases.keys() == {t['submission_id'] for t in trials},
                '预设案例必须逐卷对应，不能漏卷或额外加卷')
    identities, initial, repeat = {}, Counter(), Counter()
    pairs, repeats = defaultdict(Counter), defaultdict(Counter)
    scores = defaultdict(list)
    seen, used, coverage = set(), set(), Counter()

    controls, control_cases = defaultdict(Counter), Counter()
    three_way, not_three, review_items = Counter(), {}, {}
    for trial in trials:
        id_key = 'run_id' if source in ('batch', 'draw') else 'submission_id'
        sid = trial[id_key]
        require(identity(sid) not in seen, '卷号重复')
        seen.add(identity(sid))
        submission = trial['submission']
        raw = local(root, submission['path']).read_bytes()
        require(hashlib.sha256(raw).hexdigest() == submission['sha256'], sid + ' 答卷摘要不符')
        text = raw.decode('utf-8-sig')
        expected = {**binding, id_key: sid, 'submission_sha256': submission['sha256']}

        def load_vote(name, receipt):
            path = attachment(root, receipt, '判票')
            digest = receipt['sha256']
            require(digest not in used and digest != trial.get('grade', {}).get('sha256'),
                    sid + ' 判票复用或拿汇总判卷作初判')
            used.add(digest)
            vote = read(path)
            require(not {'adjudication', 'disputes', 'ballots', 'model', 'solver',
                         'expected', 'expected_hits', 'control', 'cases', 'kind'}.intersection(vote),
                    sid + ' 需要独立盲判原票')
            historical = source not in ('calibration', 'batch') and panel is None
            require(vote.get('blind', historical) is True, sid + ' 缺少盲判标识')
            require(vote.get('judge') == name
                    and all(vote.get(k) == v for k, v in expected.items())
                    and all(k not in vote or vote[k] == v for k, v in context.items()),
                    sid + ' 判票与判卷者、卷号、原卷或批次不符')
            if source != 'manifest':
                from model_pilot import verify_marks
                verify_marks(vote, text, weights, caps, process)
            else:
                frozen_vote(vote, trial, text, weights, caps, process)
            return vote

        ballots = trial.get('ballots', {})
        require(isinstance(ballots, dict), sid + ' 初判格式不符')
        require(panel is None or ballots.keys() <= set(panel), sid + ' 判票含非本批次 Judge')
        for j in ballots:
            require(identities.setdefault(identity(j), j) == j, '判卷者标识归一化后重复')
        votes = {j: load_vote(j, r) for j, r in ballots.items()}
        require(('control' in trial) == (source == 'calibration' and cases is None),
                '仅独立文件形式的校准集逐卷提供预设对照')
        if source == 'calibration':
            if cases is not None:
                control = cases[sid]
                require(all(k not in control or control[k] == v for k, v in expected.items()),
                        '内置预设与批次冲突')
                check_control(control, {'submission_sha256': submission['sha256']}, weights, caps)
            else:
                control = read(attachment(root, trial['control'], '预设对照'))
                check_control(control, expected, weights, caps)
            control_cases[control['kind']] += 1
            for judge, vote in votes.items():
                against_control(controls[judge], vote, control, caps)
        if len(votes) != 3:
            not_three[sid] = len(votes)
        else:
            for rid in weights:
                bits = {v['verdicts'][rid] for v in votes.values()}
                quotes = {v['hits'].get(rid) for v in votes.values()}
                flags = []
                if len(bits) > 1:
                    flags.append('verdict')
                if len(quotes) > 1:
                    flags.append('risk' if None in quotes else 'quote')
                if source == 'calibration' and (bits != {control['verdicts'][rid]}
                        or any((rid in v['hits']) != (rid in control['hits']) for v in votes.values())):
                    flags.append('preset')
                if flags:
                    review_items.setdefault(sid, {})[rid] = flags
                if '?' in bits:
                    three_way['pending'] += 1
                    continue
                three_way['compared'] += 1
                three_way['agree'] += len(bits) == 1
                if rid in caps:
                    three_way['risk_compared'] += 1
                    three_way['risk_disagree'] += len({rid in v['hits'] for v in votes.values()}) > 1
        repeat_refs = trial.get('repeats', {})
        require(repeat_refs.keys() <= votes.keys(), sid + ' 重判缺少同一 Judge 初判')
        for judge, refs in repeat_refs.items():
            require(isinstance(refs, list) and refs, '重判须逐次提供原始票据')
            for r in refs:
                compare(repeats[judge], votes[judge], load_vote(judge, r), caps)
        coverage['without_ballots' if not votes else 'one_ballot' if len(votes) == 1
                 else 'multiple_ballots'] += 1
        for pair in combinations(sorted(votes), 2):
            a, b = (votes[j] for j in pair)
            counts = pairs[pair]
            counts['papers'] += 1
            compare(counts, a, b, caps)
            if ((source == 'calibration' and plan.get('scope'))
                    or (source == 'batch' and 'repair' in meta)):
                continue  # 局部对照只统计逐项分歧，不能据此算整卷分或排名。
            first, second = score(a, weights, caps), score(b, weights, caps)
            if first is not None and second is not None:
                scores[pair].append((first, second))

    by_pair = []
    concordant = comparable = 0
    for pair, counts in sorted(pairs.items()):
        initial.update(counts)
        order = ranking(scores[pair])
        concordant += order['strict_order']['n']
        comparable += order['strict_order']['denominator']
        by_pair.append(dict(judges=list(pair), papers=counts['papers'],
                            initial=agreement(counts), ranking=order))
    for counts in repeats.values():
        repeat.update(counts)
    result = dict(scope=source, context=context,
                panel_status='incomplete' if not_three or len(identities) != 3 else 'three_ballots_per_paper',
                non_triplets=not_three, review_items=review_items,
                judge_count=len(identities), three_way=agreement(three_way),
                settings_sha256=canonical([plan['weights'], plan['caps'], sorted(process)]),
                plan_sha256=canonical(plan), papers=len(trials),
                coverage={k: coverage[k] for k in ('without_ballots', 'one_ballot', 'multiple_ballots')},
                initial=agreement(initial), repeat=agreement(repeat),
                strict_order=ratio(concordant, comparable), by_pair=by_pair,
                repeat_by_judge={j: agreement(repeats[j]) for j in sorted(identities.values())})

    if source == 'batch' and 'repair' in meta:
        result['local_targets'] = sorted(weights)
    if source == 'calibration':
        if (meta.get('scope') and not_three and set(not_three.values()) == {1}):
            # 原票描述。是否允许单审由校准范围及最终预设对照另行判断。
            result['panel_status'] = 'local_single_or_triple'
        total = Counter()
        for counts in controls.values():
            total.update(counts)
        positive, negative = control_cases['positive'], control_cases['negative']
        result['controls'] = dict(positive=positive, negative=negative,
                                  has_both_kinds=bool(positive and negative),
                                  pooled=control_stats(total),
                                  by_judge={j: control_stats(c) for j, c in sorted(controls.items())})
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path, help='校准清单或含 judge_plan 的评分核查记录 JSON')
    args = parser.parse_args()
    try:
        record = read(args.plan)
        plan = record.get('judge_plan', record)
        if 'judge_plan' in record:
            require(isinstance(record.get('judges'), list) and len(record['judges']) == 3
                    and set(record['judges']) == set(plan['ai_judges']), '核查记录与校准名单不符')
        print(json.dumps(analyze(plan, args.plan.parent), ensure_ascii=False, indent=2))
    except (OSError, LookupError, ValueError, TypeError, AttributeError, OverflowError) as exc:
        sys.exit('校准输入无法核实，' + str(exc))
