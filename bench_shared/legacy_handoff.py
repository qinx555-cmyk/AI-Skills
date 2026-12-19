"""只核验已签 v1–v3 交接材料，保留冻结时的完整性约束。无新制入口。"""
from .evidence_trace import ensure, identity, ids, meaningful

OUTCOME_HANDOFF = 'bench-handoff-v3'
HANDOFF = 'bench-handoff-v2'
LEGACY_HANDOFF = 'bench-handoff-v1'


SCHEMAS=(OUTCOME_HANDOFF, HANDOFF, LEGACY_HANDOFF)


def check_scope(record,substantive):
    scope = record.get('openness')
    ensure(isinstance(scope, dict) and scope.keys() == record['requirements'].keys(),
           '各小问须独立核查可答性和可接受的替代路径 openness')
    for cid, claim in record['claims'].items():
        role = claim.get('role')
        ensure(role in ('explicit', 'necessary', 'conditional', 'background'),
               cid + ' 缺主张分类 role')
        ensure((role == 'background') == claim.get('supplement', False),
               cid + ' 补充背景与 supplement 不一致')
        if role == 'necessary':
            substantive(claim, 'necessity')
        if role == 'conditional':
            substantive(claim, 'when')
            ensure(claim['when'] in claim['quote'], cid + ' 适用前提未落到答案原句')
    for q, item in scope.items():
        substantive(item, 'access')
        paths = item.get('alternatives')
        ensure(isinstance(paths, list), q + ' 缺替代路径数组')
        if not paths:
            substantive(item, 'exclusive')
            continue
        ensure('exclusive' not in item, q + ' 已有替代路径却声明无替代')
        seen = set()
        for path in paths:
            substantive(path, 'answer boundary')
            label = identity(path['answer'])
            ensure(label not in seen, q + ' 替代路线重复')
            seen.add(label)
            ids(path['evidence_ids'], record['evidence'], q + ' 替代路线')


def verify_evaluation(record, entries):
    expected={cid:[q for q,cs in record['requirements'].items() if cid in cs]
              for cid in record['claims']}
    ensure(isinstance(entries, dict) and entries.keys() == expected.keys(),
           '交接须逐主张说明分析价值，含可省例证')
    for cid, row in entries.items():
        needs = row.get('supported_requirement') if isinstance(row, dict) else None
        ensure(isinstance(needs, list) and all(isinstance(n, str) for n in needs)
               and sorted(needs) == sorted(expected[cid]),
               cid + ' 支撑题意与上游映射不一致')
        for field in ('evaluation_value', 'omission_effect', 'alternative_path'):
            value = row.get(field)
            ensure(meaningful(value) and identity(value).strip('。 ') not in
                   {'无', '略', '同上', '已核', 'ok', '不适用', '待定', '待填'},
                   cid + ' 缺具体分析说明 ' + field)


def check_handoff(record,plan):
    # 极短事实回答（包括“无”）可以合格，不能用一般审核意见的禁用词表。
    minimum, mapping = plan.get('minimum_answer'), plan.get('minimum_by_need')
    ensure(isinstance(minimum, str) and minimum.strip(), '缺最小充分答案')
    ensure(isinstance(mapping, dict) and mapping.keys() == record['requirements'].keys(),
           '最小充分答案未逐问对齐')
    for need, quote in mapping.items():
        ensure(isinstance(quote, str) and quote.strip() and quote in minimum,
               need + ' 缺最小充分答案中的对应原句')
    if plan['schema'] in (OUTCOME_HANDOFF, HANDOFF):
        verify_evaluation(record, plan.get('evaluation'))
    else:
        ensure('evaluation' not in plan, '新版分析记录不能降为旧版交接')
    return plan
