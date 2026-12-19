"""只读核对一份 1211 正式原判与冻结原表、答卷、调用轨迹，独立复算得分。"""
import argparse
from contextlib import closing, redirect_stdout
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
import sys
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from blind_review import verify_votes
from check_release import HOME, PILOT_POLICY, freeze_id, note, require, unique, worksheet
from evidence_trace import canonical, local, original
from model_pilot import dispute_sources
from fact_review import check_plan, extend_sources, relations, verify_facts
from risk_rules import substantive
from trace_integrity import identifiers, token, verify_trace


def checked_bytes(path, expected, label):
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == expected, label + '摘要不符')
    return raw


def checked_json(path, expected, label):
    obj = json.loads(checked_bytes(path, expected, label).decode('utf-8-sig'),
                     object_pairs_hook=unique)
    require(isinstance(obj, dict), label + '必须是 JSON 对象')
    return obj


def frozen_rows(manifest, grade, workbook, freeze, historical):
    """使用事先核实的清单和原表。既有指定 K 权重沿用冻结值。"""
    require(manifest.get('schema') == '1211-manifest-v1'
            and manifest.get('pilot_policy') == PILOT_POLICY, '不是适用的 1211 冻结清单')
    require(historical == ('fairness_sha256' not in manifest),
            '原冻结清单与指定版本不符，不能以缺失字段自动降级')
    require(('ai_judges' in manifest) == ('judge_plan_sha256' in manifest)
            and not (historical and 'ai_judges' in manifest), '冻结判卷名单与校准记录不完整或版本不符')
    if 'fact_plan_sha256' in manifest:
        require('ai_judges' in manifest and isinstance(manifest['fact_plan_sha256'], str)
                and re.fullmatch('[0-9a-f]{64}', manifest['fact_plan_sha256']), '事实核验清单或校准记录不完整')
    for key in ('freeze_id', 'answer_sha256', 'rubric_sha256', 'upstream_sha256',
                'pilot_sha256', 'judgments_sha256', 'ballots_sha256', 'fairness_sha256',
                'judge_plan_sha256', 'weight_review_sha256', 'fulltext_review_sha256'):
        if key in ('fairness_sha256', 'judge_plan_sha256', 'weight_review_sha256',
                   'fulltext_review_sha256') and key not in manifest:
            continue
        value = manifest.get(key)
        require(isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value),
                '冻结清单缺少有效标识 ' + key)
    require(manifest['freeze_id'] == freeze and all(
        token(manifest.get(k)) and grade.get(k) == manifest[k]
        for k in ('task_id', 'revision', 'freeze_id', 'rubric_sha256')),
        '冻结清单与原判的题号、版本、冻结标识或原表不符')
    raw = checked_bytes(workbook, manifest['rubric_sha256'], '冻结评分表')
    with closing(load_workbook(BytesIO(raw), read_only=True)) as book:
        k_weight = book[HOME]['C30'].value
    # 只使用经摘要匹配的同一份字节。正式评分前由 check_release 回放整套冻结依据。
    with redirect_stdout(StringIO()):
        task, _, weights, caps, process, _ = worksheet(
            BytesIO(raw), [], k_weight=k_weight, historical=historical, replay_pinned=True)
    require(task == manifest['task_id'], '计分表题号与冻结清单不符')
    required = manifest.get('required_skills')
    require(isinstance(required, dict) and required.keys() == process
            and all(skills and identifiers(skills) for skills in required.values()),
            '冻结清单的指定技能与原表 K 项不符')
    return weights, caps, required


def check_calls(grade, required, pending, trace, expect_trace):
    known = {rid: grade['verdicts'][rid] for rid in required if rid not in pending}
    decisions = grade.get('k_decisions', {})
    if not known:
        require(trace is None and expect_trace is None and grade.get('trace_sha256') is None
                and decisions == {}, '没有已判 K 项，不能混入调用证据')
        return ''
    require(trace and expect_trace and grade.get('trace_sha256') == expect_trace,
            '已判 K 项须核实同卷轨迹及独立摘要')
    raw = checked_bytes(trace, expect_trace, '调用轨迹')
    verify_trace(raw, grade['task_id'], grade['revision'], grade['run_id'],
                 grade['submission_sha256'], known, decisions, required)
    text = raw.decode('utf-8-sig')
    for rid, decision in decisions.items():
        if 'pass' in decision:
            require(decision['pass'] is bool(known[rid]), rid + ' 轨迹判定与原判不一致')
        if 'excerpt' in decision:
            require(note(decision, 'excerpt') in text, rid + ' 轨迹引文不符')
    return text


def check_marks(grade, body, weights, caps, required):
    bits, hits = grade['verdicts'], grade['hits']
    require(isinstance(bits, dict) and bits.keys() == weights.keys(), '原判考点与冻结评分行不一致')
    pending = {rid for rid, value in bits.items() if value == '?'}
    require(pending <= required.keys() and all(type(v) is int and v in (0, 1)
            for rid, v in bits.items() if rid not in pending), '只允许 0、1 和 K 项待核')
    require(isinstance(hits, dict) and hits.keys() <= caps.keys(), '原判包含表外风险')
    for rid, quote in hits.items():
        substantive(quote, rid + ' 风险原句')
        require(bits[rid] == 0 and quote in body, rid + ' 风险与逐项判定或答卷原句不符')
    return pending


def check_score(grade, weights, caps, pending):
    total = sum(weights.values())
    require(type(grade['total']) in (int, float) and grade['total'] == total > 0, '原判分母不符')
    cap = min((caps[rid] for rid in grade['hits']), default=1)
    if 'cap' in grade:
        require(type(grade['cap']) in (int, float) and grade['cap'] == cap, '原判封顶线不符')
    if pending:
        require(grade['raw'] is None and grade['final'] is None, 'K 待核时原始分和最终分应为 null')
        raw = final = None
    else:
        raw = sum(weight * grade['verdicts'][rid] for rid, weight in weights.items())
        final = min(raw / total, cap)
        require(type(grade['raw']) in (int, float) and grade['raw'] == raw, '原判加权分不符')
        require(type(grade['final']) in (int, float) and 0 <= grade['final'] <= 1
                and abs(grade['final'] - final) <= 0.00005, '原判归一化得分或封顶不符')
    return dict(cap=cap, raw=raw, total=total, final=final)


def check_sources(review, frozen, disputes, body, trace_text, root, grade):
    """逐项回查本版绑定的证据原件，不能用其他考点的真引文消解争议。"""
    require(review, '事实核验或争议裁决须提供同版审核记录 --review')
    record = json.loads(review.read_text(encoding='utf-8-sig'), object_pairs_hook=unique)
    require(freeze_id(record) == frozen['freeze_id'], '争议回查的审核记录与冻结标识不符')
    require(canonical(record['judge_plan']) == frozen['judge_plan_sha256'],
            '争议回查的判卷校准记录与冻结清单不符')
    require(canonical(record['fairness']) == frozen['fairness_sha256'],
            '争议回查的替代路线与冻结清单不符')
    path = local(review.parent, record['upstream_review'])
    upstream = checked_json(path, frozen['upstream_sha256'], '上游审核记录')
    allowed = dispute_sources(record, upstream, body, trace_text)
    if 'fact_plan_sha256' in frozen:
        plan = check_plan(record, record['fairness']['rows'])
        require(canonical(plan) == frozen['fact_plan_sha256'], '事实关系与冻结清单不符')
        # 即使没有争议，也复读每条可用证据的冻结原件。
        for rid in plan:
            for key, excerpt in allowed[rid].items():
                evidence = upstream['evidence'][key]
                raw = checked_bytes(local(path.parent, evidence['capture']), evidence['sha256'],
                                    rid + ' 证据原件')
                require(original(raw.decode('utf-8-sig'), excerpt), rid + ' 证据原件与摘录不符')
        extend_sources(root, grade, allowed, plan, body)
    for rid, item in disputes.items():
        source = note(item, 'source')
        require(source in allowed.get(rid, {}), rid + ' 争议引文未关联本项原始证据')
        if 'links' in record['checks'][rid]:
            if 'fact_plan_sha256' in frozen and source in grade.get('fact_sources', {}).get(rid, {}):
                continue
            evidence = upstream['evidence'][source]
            raw = checked_bytes(local(path.parent, evidence['capture']), evidence['sha256'],
                                rid + ' 证据原件')
            require(original(raw.decode('utf-8-sig'), note(item, 'excerpt')),
                    rid + ' 争议引文与证据原件不符')
    return allowed, record


def check_ballots(root, frozen, grade, body, weights, caps, required, review, trace_text):
    """每张独立原票须对应本卷与已核验的冻结版本。"""
    if 'ai_judges' not in frozen:
        # 仅凭外部独立摘要匹配的旧清单回查，不为旧原判补造新判票。
        return None
    judges = frozen['ai_judges']
    refs = grade.get('ballots')
    require(identifiers(judges) and len(judges) == 3 and isinstance(refs, dict)
            and refs.keys() == set(judges), '正式原判缺少冻结的三位 AI Judge 独立判票')
    votes, used = [], set()
    for judge in judges:
        ref = refs[judge]
        path = local(root, ref['path'])
        vote = checked_json(path, ref['sha256'], judge + ' 原票')
        require(ref['sha256'] not in used, '不能重复引用同一张判票')
        used.add(ref['sha256'])
        require(vote.get('judge') == judge and not {
            'model', 'solver', 'adjudication', 'disputes', 'ballots', 'expected',
            'expected_hits', 'control', 'cases', 'kind', 'calibration_sha256', 'draw_sha256', 'batch_sha256'
        }.intersection(vote), '判票必须是对应 Judge 的独立匿名原票')
        for key in ('task_id', 'revision', 'freeze_id', 'rubric_sha256', 'submission_id',
                    'submission_sha256', 'run_id', 'trace_sha256'):
            require(vote.get(key) == grade.get(key), judge + ' 判票与本卷不符 ' + key)
        pending = check_marks(vote, body, weights, caps, required)
        if {'raw', 'total', 'final'}.intersection(vote):
            check_score(vote, weights, caps, pending)
        votes.append(vote)
    disputes = grade.get('disputes', {})
    require(isinstance(disputes, dict), '争议裁决应按考点登记')
    allowed = {}
    if disputes or 'fact_plan_sha256' in frozen:
        allowed, record = check_sources(review, frozen, disputes, body, trace_text, root, grade)
    checked = verify_votes(votes, grade, label='正式原判', expected_ids=judges, allowed=allowed)
    if 'fact_plan_sha256' in frozen:
        verify_facts(root, grade, votes, grade, body, relations(record), allowed, record)
    return checked


def validate(record, answer, workbook, *, submission, expect_record, manifest,
             expect_manifest, expect_freeze, trace=None, expect_trace=None, historical=False,
             review=None):
    grade = checked_json(record, expect_record, '原判')
    require(token(submission) and grade.get('submission_id') == submission, '原判卷号不符')
    body = checked_bytes(answer, grade['submission_sha256'], '答卷').decode('utf-8-sig')
    frozen = checked_json(manifest, expect_manifest, '冻结清单')
    weights, caps, required = frozen_rows(frozen, grade, workbook, expect_freeze, historical)
    pending = check_marks(grade, body, weights, caps, required)
    trace_text = check_calls(grade, required, pending, trace, expect_trace)
    disputes = check_ballots(record.parent, frozen, grade, body, weights, caps, required,
                             review, trace_text)
    score = check_score(grade, weights, caps, pending)
    return dict(status='pending' if pending else 'checked', task_id=grade['task_id'],
                submission_id=submission, revision=grade['revision'], freeze_id=expect_freeze,
                record_sha256=expect_record, submission_sha256=grade['submission_sha256'],
                rubric_sha256=grade['rubric_sha256'], pending=sorted(pending),
                blind_review='verified' if disputes is not None else 'legacy',
                disputes=sorted(disputes) if disputes is not None else None,
                hits=sorted(grade['hits']), **score)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('record', type=Path, help='正式原判 JSON')
    parser.add_argument('answer', type=Path, help='该卷原文')
    parser.add_argument('workbook', type=Path, help='原冻结评分表')
    parser.add_argument('--submission', required=True, help='原始卷号')
    parser.add_argument('--manifest', type=Path, required=True, help='事前冻结清单')
    parser.add_argument('--trace', type=Path, help='已判 K 项的同卷轨迹')
    parser.add_argument('--review', type=Path, help='含事实关系的新清单或发生争议时提供同版评分审核记录，以回查原始证据')
    parser.add_argument('--historical', action='store_true', help='仅按已核实的 v3/v4 原清单回查')
    for key in ('record', 'manifest', 'freeze', 'trace'):
        parser.add_argument('--expect-' + key, required=key != 'trace',
                            help='独立留存的冻结标识或对应文件 SHA-256')
    try:
        result = validate(**vars(parser.parse_args()))
    except (OSError, BadZipFile, InvalidFileException, LookupError, TypeError,
            AttributeError, ValueError, StopIteration, SyntaxError) as exc:
        sys.exit('正式原判核对失败：' + str(exc))
    print(json.dumps(result, ensure_ascii=False))
    return 2 if result['pending'] else 0


if __name__ == '__main__':
    sys.exit(main())
