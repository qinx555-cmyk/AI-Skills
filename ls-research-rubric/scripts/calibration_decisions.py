"""校准裁决与三轮上限。只读生成待填清单、核对依据，不作判分或签审。"""
import argparse
import json
from pathlib import Path
import re

from blind_review import substantive
from evidence_trace import canonical, read
from grading_boundaries import paper
from review_checks import require

MAX_ROUNDS = 3
LOCAL = ('checks', 'fairness', 'hazards', 'reasoning', 'boundaries', 'exclusive_risks')
NOTES = ('no_double_count', 'no_false_loss', 'no_missed_loss')


def enabled(record):
    stages = record.get('judge_plan', {}).get('stages', {})
    return 'calibration_round' in stages or stages.get('bundles', {}).get('schema') == 'bundle-v3'


def round_number(record):
    """同一候选表的分组、补审、裁决、脚本重查及整卷属于同一轮。"""
    stages = record.get('judge_plan', {}).get('stages', {})
    version = re.fullmatch(r'(?i)(?:v|r|round[-_ ]?)([1-9][0-9]*)', str(record.get('revision', '')))
    number = stages.get('calibration_round', int(version[1]) if version else 1)
    require(type(number) is int and 1 <= number <= MAX_ROUNDS,
            '评分校准最多三轮，禁止开启第4轮。沿用第三轮证据继续后续工作，未决项须明确待核')
    if version and enabled(record):
        require(number == int(version[1]), '评分轮次与候选版编号不一致，不得回退或跳过三轮上限')
    return number


def details(record, case, ids):
    """按实卷和判定去重。保留表序、原预期及所有实判风险，禁止相似卷互借裁决。"""
    expected, actual = case['expected'], case['actual']
    require(isinstance(expected, str) and isinstance(actual, str) and ids
            and len(set(ids)) == len(ids) == len(expected) == len(actual)
            and set(expected + actual) <= {'0','1'}, '校准裁决缺完整二元判定')
    risks = {item['id'] for item in record.get('hazards', {}).values()}
    risks.update(record.get('judge_plan', {}).get('caps', {}))
    risks.update(k for k,v in record['judge_plan']['stages'].get('priority', {}).items() if 'risk' in v)
    for name, bits in (('expected_hits', expected), ('hits', actual)):
        hits = case[name]
        require(isinstance(hits, list) and len(set(hits)) == len(hits) and set(hits) <= risks
                and set(hits) <= {k for k, b in zip(ids, bits) if b == '0'},
                '风险须登记且对应本卷失分项 ' + name)
    quotes = case.get('hit_quotes', {})
    require(isinstance(quotes, dict) and quotes.keys() == set(case['hits'])
            and all(substantive(q) and q in paper(case) for q in quotes.values()), '实判风险须逐条定位命中原文')
    return dict(task=record['task_id'], revision=record['revision'],
                rubric=record['review']['rubric_sha256'], conditions=record.get('conditions'),
                scope=list(ids), local='scope' in case, submission=paper(case), simulation=case.get('simulation',''),
                expected=expected, actual=actual, expected_hits=sorted(case['expected_hits']),
                hits=sorted(case['hits']), hit_quotes=quotes)


def needed(case):
    return (case['expected'] != case['actual'] or set(case['expected_hits']) != set(case['hits'])
            or case['actual'].count('0') > 1)


def blank(data):
    losses = {k: dict(quote='', reason='') for k, bit in zip(data['scope'], data['actual']) if bit == '0'}
    result = dict(reviewer='', losses=losses, **dict.fromkeys(NOTES, ''))
    if data['hits'] or data['expected_hits']:
        result['risk_review'] = ''
    return result


def check_note(review, data, key):
    default = blank(data)
    require(isinstance(review, dict) and review.keys() == default.keys(),
            '缺多项失分或预期差异的最终裁决 ' + key)
    require(substantive(review['reviewer']), '校准裁决缺裁决者 ' + key)
    notes = [review[k] for k in NOTES]
    require(all(map(substantive, notes)) and len({s.strip() for s in notes}) == len(notes),
            '须分别说明为何无重复扣分、无误扣、无漏扣 ' + key)
    if 'risk_review' in default:
        require(substantive(review['risk_review']), '未说明风险触发、排除或变动依据 ' + key)
    losses = review['losses']
    require(isinstance(losses, dict) and losses.keys() == default['losses'].keys(),
            '独立损失清单须恰好覆盖实判全部失分项 ' + key)
    reasons = set()
    for rid, item in losses.items():
        require(isinstance(item, dict) and substantive(item.get('reason')) and substantive(item.get('quote')),
                rid + ' 缺失分原句或独立损失说明')
        quote = item['quote']
        require(quote in data['submission'] or quote in data['simulation'], rid + ' 失分引文不在该卷或模拟条件内')
        reason = ''.join(item['reason'].split())
        require(reason not in reasons, rid + ' 独立损失理由重复，请排除同一缺失重复扣分')
        reasons.add(reason)


def verified(record, case, ids):
    """有完整依据时采用实判。调用端仍校验独立原票、事实、目标和得分。"""
    if not enabled(record) or not needed(case):
        return False
    data = details(record, case, ids)
    key = canonical(data)
    plan = record['judge_plan']
    reviews = (plan['stages'] if data['local'] else plan).get('loss_reviews', {})
    require(isinstance(reviews, dict), 'loss_reviews 须按案例摘要登记')
    check_note(reviews.get(key), data, key)
    return True


def examples(record):
    def walk(v, path):
        if isinstance(v, dict):
            if 'expected' in v and isinstance(v.get('submission'), str):
                if v.get('actual') and '?' not in v['actual'] and needed(v):
                    yield path, v
                return
            for k, child in v.items():
                yield from walk(child, path + '.' + k)
        elif isinstance(v, list):
            for i, child in enumerate(v):
                yield from walk(child, path + '.' + str(i))
    for part in (*LOCAL, 'multi_risk'):
        yield from walk(record.get(part), part)
    yield from walk(record['judge_plan'].get('integrated'), 'judge_plan.integrated')


def template(record):
    local, whole, index = {}, {}, {}
    for path, case in examples(record):
        ids = case.get('scope', list(record['checks']))
        data = details(record, case, ids)
        key = canonical(data)
        where = local if data['local'] else whole
        where[key] = blank(data)
        info = index.setdefault(key, dict(paths=[], scope=ids, expected=data['expected'], actual=data['actual'],
                                           expected_hits=data['expected_hits'], hits=data['hits']))
        info['paths'].append(path)
    return dict(calibration_round=round_number(record), local=local, whole=whole, index=index)


def validate(record, *, local_only=False):
    number = round_number(record)
    require(enabled(record), '在制批次请登记 judge_plan.stages.calibration_round，保留原预设和判票')
    plan = record['judge_plan']
    found = {'local':set(), 'whole':set()}
    for path, case in examples(record):
        if local_only and 'scope' not in case:
            continue
        data = details(record, case, case.get('scope',list(record['checks'])))
        key = canonical(data)
        where = 'local' if data['local'] else 'whole'
        if key not in found[where]:
            verified(record, case, data['scope'])
            found[where].add(key)
    for name, parent in [('local', plan['stages']), ('whole', plan)]:
        if name == 'whole' and local_only:
            continue
        reviews = parent.get('loss_reviews', {})
        require(isinstance(reviews, dict) and reviews.keys() == found[name], name + ' 存在无对应实卷或失效的裁决')
    return dict(calibration_round=number, max_rounds=MAX_ROUNDS,
                next='continue' if number == MAX_ROUNDS else 'revise_only_if_defect',
                local=len(found['local']), whole=None if local_only else len(found['whole']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('record', type=Path)
    opts = parser.add_mutually_exclusive_group()
    opts.add_argument('--template', action='store_true', help='输出待填裁决清单及原案例位置')
    opts.add_argument('--local', action='store_true', help='仅查局部裁决，末轮前使用')
    args = parser.parse_args()
    try:
        record = read(args.record)
        result = template(record) if args.template else validate(record, local_only=args.local)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, LookupError, ValueError, AttributeError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
