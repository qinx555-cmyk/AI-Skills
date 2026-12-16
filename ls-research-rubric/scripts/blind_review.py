"""核对三份匿名初判和逐项裁决。卷号、分值、K 项与凭据由调用方另验。"""
from collections.abc import Collection

from evidence_trace import ensure, identity, meaningful


def substantive(text):
    return meaningful(text) and identity(text).strip(' 。.!！') not in {
        '', '无', '略', '同上', '不适用', '已核', '待定', '待核', '待补', '占位',
        '通过', '失败', 'ok', 'todo', 'tbd', 'n/a', '?', '-', '/'}


def verify_votes(votes, final, *, label, expected_ids=None, allowed=None):
    """返回所有需裁决的考点，含三票一致但被改判、风险命中原句发生变化的情形。"""
    ensure(isinstance(votes, list) and len(votes) == 3, f'{label} 必须有三份独立盲判原票')
    ensure(isinstance(final, dict) and isinstance(final.get('verdicts'), dict)
           and final['verdicts'], f'{label} 缺最终逐项判定')
    verdicts = final['verdicts']
    for ballot in [final, *votes]:
        ensure(isinstance(ballot, dict) and isinstance(ballot.get('verdicts'), dict)
               and ballot['verdicts'].keys() == verdicts.keys()
               and all(bit == '?' or (type(bit) is int and bit in (0, 1))
                       for bit in ballot['verdicts'].values()), f'{label} 逐项判定缺漏或格式错误')
        ensure(isinstance(ballot.get('hits'), dict) and ballot['hits'].keys() <= verdicts.keys()
               and all(isinstance(s, str) and s.strip() for s in ballot['hits'].values()),
               f'{label} 风险编号或命中原句无效')

    judges, disputed = set(), set()
    for vote in votes:
        ensure(vote.get('blind') is True and not {'model', 'solver', 'expected', 'expected_hits',
               'adjudication', 'disputes', 'ballots', 'control', 'cases', 'kind'}.intersection(vote),
               f'{label} 须提供不含答题者身份的盲判原票')
        ensure(meaningful(vote.get('judge')), f'{label} 缺判卷人标识')
        judges.add(identity(vote['judge']))
        reasons = vote.get('reasons')
        ensure(isinstance(reasons, dict) and reasons.keys() == verdicts.keys()
               and all(map(substantive, reasons.values())), f'{label} 缺逐项初判依据')
        for rid, bit in verdicts.items():
            if vote['verdicts'][rid] != bit or vote['hits'].get(rid) != final['hits'].get(rid):
                disputed.add(rid)
    ensure(len(judges) == 3, f'{label} 须有三位不同的独立判卷人')
    if expected_ids is not None:
        ensure(isinstance(expected_ids, Collection) and not isinstance(expected_ids, str) and len(expected_ids) == 3
               and judges == {identity(s) for s in expected_ids}, f'{label} 判卷人与指定名单不符')

    disputes = final.get('disputes', {})
    ensure(isinstance(disputes, dict) and disputes.keys() == disputed,
           f'{label} 争议裁决须逐项对应原票分歧与最终改判')
    for rid, row in disputes.items():
        ensure(isinstance(row, dict) and all(substantive(row.get(k)) for k in ('source', 'excerpt', 'reason')),
               f'{label} {rid} 争议裁决缺来源、原文或具体理由')
        ensure(type(row.get('decision')) is type(verdicts[rid]) and row['decision'] == verdicts[rid],
               f'{label} {rid} 裁决与最终判定不一致')
        if allowed is not None:
            sources = allowed.get(rid) if isinstance(allowed, dict) else None
            text = sources.get(row['source']) if isinstance(sources, dict) else None
            ensure(isinstance(text, str) and row['excerpt'] in text,
                   f'{label} {rid} 裁决引文无法在该项对应来源逐字定位')
    return disputed
