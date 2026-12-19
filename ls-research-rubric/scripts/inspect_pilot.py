"""三卷全部锁票后的本地检查清单。默认只读，--lock 封存人工原票并提取跨版对照。"""
import argparse
import json
from pathlib import Path
import sys

from evidence_trace import canonical, read, identity
from fair_review import environment, signals
from review_checks import attachment, require
from blind_review import verify_votes
from fact_review import relations, vote_claims
from unanimous_review import missed_relations, unanimous_misses
from model_pilot import manual_receipt, text_hash, unique_files, verify_marks, verify_score
from pilot_history import ROUND, record_round
from pilot_delta import effective


def inspect(record, root, *, lock=False):
    pilot = record['pilot']
    trials = pilot['trials']
    require(len(trials) == 3 and len({t['run_id'] for t in trials}) == 3, '须先取得三份独立原卷并锁定原判')
    manual = pilot.get('source') == 'manual'
    require(manual or not lock, '只为人工原卷建立返修记录')
    if manual:
        check = unique_files(root, [])
        binding = manual_receipt(pilot, check)
    else:
        binding = {'draw_sha256': pilot['draw']['sha256']}
    batch = read(attachment(root, pilot['batch'], '本版判卷批次')) if manual else {}
    verify = lock or batch.get('schema') == ROUND
    if verify:
        require(batch['conditions_sha256'] == text_hash(record['conditions']), '作答条件不符')
        plan = record['judge_plan']
        weights, caps, process = plan['weights'], plan['caps'], set(plan.get('process', []))
        if 'scale_sha256' in batch:
            require(batch['scale_sha256'] == canonical([weights, caps, sorted(process)]),
                    '判卷权重、上限或过程项与本版实际评分表不符')
        require(weights.keys() == record['checks'].keys() and caps.keys() <= weights.keys() - process
                and process <= weights.keys(), '锁票时的判据、风险及过程项与校准不符')
    papers, work = [], []
    import pilot_focus
    compact = pilot_focus.enabled(record)
    if compact:
        from evidence_trace import local
        sig, _, queue = pilot_focus.plan(record,root)
        upstream = read(local(root, record['upstream_review']))
    plan = relations(record)
    ids = record['checks'].keys()
    for n, trial in enumerate(trials, 1):
        grade = read(attachment(root, trial['grade'], '已锁判卷'))
        raw = {j: read(attachment(root, ref, '匿名原判')) for j, ref in trial.get('ballots', {}).items()}
        require(all(v.get('judge') == j for j, v in raw.items()), '匿名原票判卷人错配')
        judges = record['judges']
        actual = effective(root, batch, trial, raw, judges)
        votes = list(actual.values())
        require(len(votes) == len(judges) == len({identity(j) for j in judges}) == 3
                and set(actual) == set(judges)
                and all(v.get('judge') == j and v.get('blind') is True
                        and not {'model','solver','expected','expected_hits'}.intersection(v)
                        for j, v in actual.items()), '每卷须先锁定三个独立 AI Judge 的匿名原票')
        if manual:
            path = check(trial['submission'], '原卷')
            if verify:
                check(trial['grade'], '汇总判卷')
                for ref in trial['ballots'].values():
                    check(ref, '匿名原判')
                require(grade['model'] == trial['model'] and grade['judge'] in judges, '汇总判卷身份错配')
                text = path.read_text(encoding='utf-8-sig')
                for vote in votes:
                    verify_marks(vote, text, weights, caps, process)
                pending = verify_marks(grade, text, weights, caps, process)
                verify_score(grade, pending, weights, caps)
                verify_votes(votes, grade, label='锁票', expected_ids=judges)
                if plan:
                    vote_claims(votes, plan, text)
        else:
            attachment(root, trial['submission'], '原卷')
        for row in [grade, *raw.values()]:
            require(row['run_id'] == trial['run_id'] and row['submission_sha256'] == trial['submission']['sha256']
                    and all(row.get(k) == v for k, v in binding.items()) and (row['verdicts'].keys() == ids
                    or ('repair' in batch and row is not grade)),
                    '原判不全或非同一卷次')
        events = None  # 人工转交未附环境回执，不能推断为未检索。
        if not manual:
            call = read(attachment(root, trial['api_call'], '调用回执'))
            require(call['run_id'] == trial['run_id'] and call['submission_sha256'] == grade['submission_sha256'],
                    '环境记录与答卷不匹配')
            events = sorted(environment(call))
        papers.append((grade, votes))
        if compact:
            selected = pilot_focus.preflight(record, root, trial, grade, votes, queue[trial['run_id']],
                                             text, batch, upstream)
            work.append(dict(paper=n, losses=sorted(k for k in selected if grade['verdicts'][k] == 0),
                             fact_rows=sorted(plan.keys() & selected), environment=events))
            continue
        work.append(dict(paper=n, losses=sorted(k for k, bit in grade['verdicts'].items() if bit == 0),
                         environment=events))
        if plan:
            missed = missed_relations(votes, grade, trial.get('fact_checks', {}))
            work[-1].update(fact_rows=sorted(plan),
                            unanimous_misses=sorted(unanimous_misses(votes, grade, plan) | set(missed)))
    if compact:
        ids = pilot_focus.cross_ids(record, papers)
    result = dict(trials=work, signals={rid: sorted(signals(papers, rid)) for rid in sorted(ids)})
    if compact:
        result.update(workflow=pilot_focus.POLICY, pilot_round=sig['round'],
                      max_pilot_rounds=pilot_focus.MAX_PILOT_ROUNDS)
    if verify:
        draft = record_round(record, root, weights, caps, preview=True, read_only=not lock)
    if lock:
        result['locked'] = True
        result['comparison_pending'] = draft is not None
        if draft is not None:
            result['revision_check'] = draft
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('record', type=Path)
    parser.add_argument('--lock', action='store_true', help='封存本版三卷九票，生成或核验返修逐项对照')
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(read(args.record), args.record.parent, lock=args.lock), ensure_ascii=False, indent=2))
    except (OSError, LookupError, ValueError, TypeError, AttributeError) as exc:
        sys.exit('暂不能跨卷比较，' + str(exc))
