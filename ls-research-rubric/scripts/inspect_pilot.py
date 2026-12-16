"""三卷全部锁票后的本地检查清单。只列触发项，无网络、打分和自动裁决。"""
import argparse
import json
from pathlib import Path
import sys

from evidence_trace import read, identity
from fair_review import environment, signals
from review_checks import attachment, require


def inspect(record, root):
    pilot = record['pilot']
    trials = pilot['trials']
    require(len(trials) == 3 and len({t['run_id'] for t in trials}) == 3, '须先取得三份独立原卷并锁定原判')
    papers, work = [], []
    ids = record['checks'].keys()
    for n, trial in enumerate(trials, 1):
        grade = read(attachment(root, trial['grade'], '已锁判卷'))
        votes = [read(attachment(root, ref, '匿名原判')) for ref in trial.get('ballots', {}).values()]
        judges = record['judges']
        require(len(votes) == len(judges) == len({identity(j) for j in judges}) == 3
                and set(trial['ballots']) == set(judges)
                and all(v.get('judge') == j and v.get('blind') is True
                        and not {'model','solver','expected','expected_hits'}.intersection(v)
                        for j, v in zip(trial['ballots'], votes)), '每卷须先锁定三个独立 AI Judge 的匿名原票')
        attachment(root, trial['submission'], '原卷')
        for row in [grade, *votes]:
            require(row['run_id'] == trial['run_id'] and row['submission_sha256'] == trial['submission']['sha256']
                    and row['draw_sha256'] == pilot['draw']['sha256'] and row['verdicts'].keys() == ids,
                    '原判不全或非同一卷次')
        call = read(attachment(root, trial['api_call'], '调用回执'))
        require(call['run_id'] == trial['run_id'] and call['submission_sha256'] == grade['submission_sha256'],
                '环境记录与答卷不匹配')
        papers.append((grade, votes))
        work.append(dict(paper=n, losses=sorted(k for k, bit in grade['verdicts'].items() if bit == 0),
                         environment=sorted(environment(call))))
    return dict(trials=work, signals={rid: sorted(signals(papers, rid)) for rid in sorted(ids)})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('record', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(read(args.record), args.record.parent), ensure_ascii=False, indent=2))
    except (OSError, LookupError, ValueError, TypeError, AttributeError) as exc:
        sys.exit('暂不能跨卷比较，' + str(exc))
