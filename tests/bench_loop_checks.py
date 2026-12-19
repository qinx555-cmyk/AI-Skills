#!/usr/bin/env python3
"""Bench 工作流回归探针。仅对临时合成样本运行本地校验器，不写入技能、原卷或历史记录。

python3 -B tests/bench_loop_checks.py [--skills 项目规则根目录]
需要 Python 3.9+ 和 openpyxl。退出码 0 表示所列预期均满足，1 表示存在差异，
2 表示测试环境或基准样本不兼容。这里只测程序行为，不能证明鉴别医学事实或人员独立性。
"""
import argparse
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl import load_workbook

sys.dont_write_bytecode = True
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--skills', type=Path, default=Path(__file__).resolve().parents[1])
skills = parser.parse_args().skills.expanduser().resolve()
up = skills / 'benchmark-method-design' / 'scripts'
down = skills / 'ls-research-rubric' / 'scripts'
sys.path.insert(0, str(down))
import audit_1211 as template
from evidence_trace import digest, review_basis
from model_pilot import ticket, draw, text_hash
from pilot_pool import API_SOURCE
from pilot_research import policy, CombinedProvider
import pilot_mcp, pilot_pharma
from fair_review import VARIANTS
from template_1211 import new_workbook

TASK = 'S03-K01-T1-001'
OTHER_TASK = 'S03-K01-T1-002'
Q = '样表中甲为红，乙为绿。抄录甲和乙的颜色。'
A = '甲为红，乙为绿。'
# 编号只随表序变化。第二行在基础表中为 K 项，在双风险表中为乙的颜色。
RID = [f'{TASK}-C{n:03d}' for n in range(1, 6)]
C001, C002, C003, C004, C005 = RID


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save_fixture(book, path):
    """只给临时软件测试表回填公式缓存。由实际评分行复算，保留原模板的全部公式。"""
    home, task = book[template.HOME], book[TASK]
    rows = [row for row in task.iter_rows(min_row=12, max_col=9, values_only=True) if row[0]]
    modules, risks = Counter(row[1] for row in rows), Counter(row[8] for row in rows if row[8])
    counts = {i: modules[str(home[f'A{i}'].value)] for i in range(20, 32)}
    total = sum(n * home[f'C{i}'].value for i, n in counts.items())
    counts.update({32: len(rows), 33: total, 34: 1, 39: sum(risks.values())})
    counts.update({i: risks[str(home[f'A{i}'].value)] for i in range(36, 39)})
    cache = {f'D{i}': str(value) for i, value in counts.items()}
    # openpyxl 保存时会清空公式缓存，重存测试变体时也要重新填入。
    stream = BytesIO()
    book.save(stream)
    with ZipFile(stream) as src, ZipFile(path, 'w') as dst:
        for entry in src.infolist():
            raw = src.read(entry)
            if entry.filename == 'xl/worksheets/sheet1.xml':
                sheet = ET.fromstring(raw)
                for cell in sheet.findall('.//{*}c'):
                    address = cell.get('r')
                    if address in cache and cell.find('{*}f') is not None:
                        value = cell.find('{*}v')
                        if value is None:
                            value = ET.SubElement(cell, cell.tag[:-1] + 'v')
                        value.text = cache.pop(address)
                raw = ET.tostring(sheet, encoding='utf-8')
            dst.writestr(entry, raw)
    if cache:
        raise RuntimeError(f'合成工作簿缺少模板公式 {sorted(cache)}')
    return total


def put(path, obj, seal=True):
    """只用于创建本次模拟输入。摘要不代表真实审签。"""
    if seal:
        obj['review']['trace_sha256'] = digest(obj)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding='utf-8')


def write_answer(root, q, body):
    path = root / 'answer.md'
    path.write_text(f'# 题目\n{q}\n# 标准答案\n{body}\n', encoding='utf-8')
    return sha(path)


def review_record(root, obj, **changes):
    """为合成的全新版本创建独立审核样本。故障注入时不自动重签。"""
    info = obj['review']
    receipt = dict(task_id=obj['task_id'], revision=obj['revision'], reviewer=info['reviewer'],
                   sha256=info['sha256'], challenger='other-test', challenge='核对两种颜色是否抄反',
                   rebuttal='两份样表与答复逐一核对，未发现对调', issues=[],
                   requirements={'Q0': '甲', 'Q1': '乙'},
                   claims={key: claim['quote'] for key, claim in obj['claims'].items()})
    receipt['scope_check'] = '已查样表任务及其明确要求'
    receipt['basis_sha256'] = review_basis(obj)
    receipt.update(changes)
    path = root / info['evidence']
    put(path, receipt, seal=False)
    info['evidence_sha256'] = sha(path)


def trace_artifact(root, record, filename, run_id, submission_sha256, called):
    calls = [dict(call_id='event-1', skill='test-lookup', started_at='2026-12-15T00:00:00+08:00',
                  input='查表', output='样表')] if called else []
    path = root / filename
    put(path, dict(schema='1211-trace-v1', task_id=record['task_id'], revision=record['revision'],
                   source='synthetic', complete=True, calls=calls, run_id=run_id,
                   submission_sha256=submission_sha256), seal=False)
    decision = {'pass': called, 'call_ids': ['event-1'] if called else [],
                'excerpt': 'event-1' if called else '"calls": []',
                'required_skills': ['test-lookup'], 'reason': '按完整调用事件逐项复核'}
    key = 'answer_sha256' if called else 'submission_sha256'
    return dict(path=filename, sha256=sha(path), run_id=run_id,
                decisions={C002: decision}, **{key: submission_sha256})


def attach_fairness(r, dual):
    r['review'].update(fairness_check='同义改写不失分', pilot_check='逐项检查原色和遗漏')
    def positive(edit, text):
        return dict(edit=edit, submission=text, evidence='仅用于测试的同义变体', expected='11111',
                    actual='11111', hits=[], expected_hits=[], final=1)
    pair = dict(kind='paraphrase', reason='同一组颜色加简短说明',
                base=positive('描述', A), variant=positive('改述', '对应记录为' + A))
    r['fairness'] = dict(cases={'a':pair}, rows={}, handoff_check='核实抄录能力、颜色归属和最短回答')
    for rid in ([C001, C002] if dual else [C001]):
        wrong = (next(x['severe'] for x in r['hazards'].values() if x['id'] == rid) if dual else
                 dict(r['checks'][rid]['negative'], edit='错误颜色', submission='甲为紫，乙为黑。'))
        r['fairness']['rows'][rid] = dict(basis='分别查甲和乙颜色', tests=dict(paraphrase='a'),
            skip={k:'仅复述样表，未设其他适用场景' for k in VARIANTS - {'paraphrase'}}, wrong=deepcopy(wrong))


def synthetic_policy():
    routes = {k:k for k in pilot_pharma.SPECS}
    return policy(CombinedProvider(pilot_mcp.Provider(None, routes, '0'*64)))


def sample_facts(text, dual):
    """只用于合成颜色样表。独立列出每个对象，避免正确项掩盖同一行的错项。"""
    checks, quotes = {}, {}
    for i, (who, color) in enumerate(zip('甲乙', '红绿')):
        rid = RID[i] if dual else C001
        quote = text[text.index(who):text.index(who)+3]
        source = expected = who + '为' + color
        if who == '甲' and '尚未披露实测颜色' in Q:
            source = '甲计划测色，尚未披露实测颜色。'
            expected = '甲未披露实测颜色'
            if expected in text:
                quote = expected
        checks.setdefault(rid, []).append(dict(
            relation=who+'与颜色', quote=quote, source='E'+str(i), excerpt=source,
            result='supported' if quote == expected else 'contradicted',
            reason='与合成样表第1行'+who+'对应颜色逐字比对'))
        quotes.setdefault(rid, []).append(dict(quote=quote, basis='合成样表第1行'+source))
    return checks, quotes


def attach_controls(root, r, dual):
    for rid in r['fairness']['rows']:
        links = r['checks'][rid]['links']
        r['checks'][rid]['fact_relations'] = {
            link['fragment'][0]+'与颜色': dict(pass_quote=link['fragment'],
                                            fail_quote=links['E'][i]['fragment'])
            for i, link in enumerate(links['D'])}
    binding = dict(task_id=TASK, revision=r['revision'], rubric_sha256=r['review']['rubric_sha256'],
                   conditions_sha256=text_hash(r['conditions']))
    controls = [r['fairness']['cases']['a']['base']] + [row['wrong'] for row in r['fairness']['rows'].values()]
    cases, trials = {}, []
    for i, case in enumerate(controls):
        sid = f'S{i+90}'
        sub = root / f'{sid}.txt'
        sub.write_text(case['submission'], encoding='utf-8')
        cases[sid] = dict(submission_sha256=sha(sub), kind='negative' if i else 'positive',
                          verdicts=dict(zip(RID, map(int, case['expected']))), hits=case['expected_hits'])
        trials.append(dict(submission_id=sid, submission=dict(path=sub.name, sha256=sha(sub)), ballots={}))
    preset = root/'controls.json'
    put(preset, dict(**binding, cases=cases, ai_judges=r['judges']), False)
    r['judge_plan'] = dict(calibration=dict(path=preset.name, sha256=sha(preset)), ai_judges=r['judges'],
                           trials=trials, process=[] if dual else [C002],
                           weights=dict.fromkeys(RID, 5) if dual else dict(zip(RID, [5,3,1,1,1])),
                           caps={C001: 0.6, C002: 0.5} if dual else {})
    for i, trial in enumerate(trials):
        sid = trial['submission_id']
        trial['fact_checks'], quotes = sample_facts(controls[i]['submission'], dual)
        for judge in r['judges']:
            path = root / (f'{sid}-{judge}.json' if i else r['ballots'][judge])
            put(path, dict(**binding, judge=judge, blind=True, fact_quotes=quotes, calibration_sha256=sha(preset),
                           submission_id=sid, submission_sha256=trial['submission']['sha256'],
                           verdicts=cases[sid]['verdicts'], hits=controls[i].get('hit_quotes', {}),
                           reasons={rid:'测试样表逐项核对 '+rid for rid in RID}), False)
            trial['ballots'][judge] = dict(path=path.name, sha256=sha(path))
    r['ballot_sha256'] = {j:sha(root/f) for j, f in r['ballots'].items()}


def fake_call(root, grade):
    # 仅在临时目录做离线协议测试，使用假模型标识和占位调用，不访问平台。
    name, run_id = grade['model'], grade['run_id']
    path = root / f'stub-{run_id}-{name}.json'
    turn = dict(response_id=run_id, returned_model=name, finish_reason='stop', calls=[])
    call = dict(turn, rounds=[turn], schema='v3', started_at='test', finished_at='test',
                binding=dict(source=API_SOURCE, input_sha256=text_hash(Q), max_tokens=512, retrieval=synthetic_policy()),
                model=name, run_id=run_id, draw_sha256=grade['draw_sha256'], status='received',
                submission_sha256=grade['submission_sha256'])
    put(path, call, seal=False)
    return dict(path=path.name, sha256=sha(path))


def synthetic_row(flags):
    return dict(signals=flags, flags=[], finding='测试资料中题意明确', consistency='表达均完整，无矛盾',
                independence='两种颜色各对应一个对象', support='题卷对象正确', against='颜色与表格错配',
                decision='核对各题原文后保留有效项', outcome='confirmed', question='题意明确是抄录',
                answer='样表可对应', rubric='错色不通过', judge='逐票检查对象', tools='无需联网',
                control='paraphrase', risk_check='明确虚构观察值', adjudication='核对三票原件')


def attach_pilot(root, r, total, dual=False):
    """软件测试输入。明确标记模拟运行，不作为真实试答签审。"""
    pool = ['stub-A', 'stub-B', 'stub-C'] if dual else ['stub-A', 'stub-B', 'stub-C', 'stub-D']
    attach_fairness(r, dual)
    attach_controls(root, r, dual)
    coverage = {key: dict(quote=Q, source='合成样表', channel='prompt', basis='本地测试题面')
                for key in r['requirements']}
    catalog = dict(source=API_SOURCE, retrieval=synthetic_policy(),
                   models=[dict(id=m, name=m, vendor='synthetic') for m in pool])
    info = ticket(TASK, r['revision'], Q, r['review']['answer_sha256'],
                  r['review']['rubric_sha256'], r['conditions'], pool, catalog=catalog, coverage=coverage)
    pick = draw(info)
    selected = pick['selected']
    if not (len(selected) == len(set(selected)) == 3 and set(selected) <= set(info['models'])):
        raise RuntimeError('试抽应从候选池选出三个不同模型')
    fn = root / 'draw.json'
    put(fn, pick, seal=False)
    trials = []
    r['pilot'] = dict(coverage=coverage, crosscheck={}, issues=[], draw=dict(path=fn.name, sha256=sha(fn)), trials=trials,
                      difficulty_check='逐卷排除检索干扰，核对对象与颜色的归属',
                      extra_claims_check='三卷逐句回查，除两项错色外无新增主张',
                      comparison='三卷均抄错两种颜色，已逐卷核对原表，题面和判分依据一致')
    for i, model in enumerate(selected, 1):
        # 模拟三卷答案文字恰好相同，但独立写入，不能只靠文本摘要区分。
        sub = root / f'response-{i}.txt'
        sub.write_text('甲为蓝，乙为黄。', encoding='utf-8')
        grade = dict(judge='judge1', model=model, run_id=f'software-test-{i}', submission_sha256=sha(sub),
                     draw_sha256=sha(fn), verdicts={rid: 1 for rid in r['checks']},
                     reasons={rid: '模拟逐项判读 '+rid for rid in r['checks']}, hits={})
        if dual:
            grade.update(raw=15, total=total, final=0.5, hits={C001: '甲为蓝', C002: '乙为黄'})
            grade['verdicts'].update({C001: 0, C002: 0})
        else:
            grade.update(raw=None, total=total, final=None, pending_reason='无该卷平台调用记录')
            grade['verdicts'].update({C001: 0, C002: '?'})
        # 每卷单独保存三份匿名初判。与汇总判卷按批次和原卷摘要核对。
        votes = {}
        checks, quotes = sample_facts(sub.read_text(), dual)
        for judge in r['judges']:
            vote = {key: val for key, val in grade.items()
                    if key in {'run_id','submission_sha256','draw_sha256','verdicts','hits','reasons','pending_reason'}}
            vote['fact_quotes'] = quotes
            vote['judge'] = judge
            vote['blind'] = True
            original = root / f'pilot-vote-{i}-{judge}.json'
            put(original, vote, seal=False)
            votes[judge] = dict(path=original.name, sha256=sha(original))
        ballot = root / f'pilot-grade-{i}.json'
        put(ballot, grade, seal=False)
        trials.append(dict(model=model, fact_checks=checks, api_call=fake_call(root, grade), environment_check='合成卷未检索',
                           dependency_check='分别抄错不同颜色',
                           losses={k:dict(cause='A', evidence=grade['hits'].get(k, '甲为蓝'), reason='与原色不符')
                                   for k,v in grade['verdicts'].items() if v == 0}, ballots=votes, solver=f'pilot-stub-{i}', isolated=True, run_id=grade['run_id'],
                           source=catalog['source'], submission=dict(path=sub.name, sha256=sha(sub)),
                           grade=dict(path=ballot.name, sha256=sha(ballot)),
                           recheck={rid: '独立复核 '+rid for rid in r['checks']},
                           question_check='各要求明示', answer_check='颜色已对照',
                           rubric_check='错答被判失分，无新增条件', issues=[]))


    for rid, bit in grade['verdicts'].items():
        flags = [] if bit == '?' else ['all_pass'] if bit else ['all_fail']
        if rid in grade['hits']:
            flags += ['multiple', 'cap']
        r['pilot']['crosscheck'][rid] = synthetic_row(flags)


def pilot_probes(root, record, release):
    def read_ballot(trial):
        return json.loads((root / trial['grade']['path']).read_text(encoding='utf-8'))

    def change_ballot(trial, grade):
        fn = root / ('test-' + trial['model'] + '.json')
        put(fn, grade, seal=False)
        trial['grade'] = dict(path=fn.name, sha256=sha(fn))

    x = deepcopy(record)
    x.pop('pilot')
    release('P-absent', x, '缺少三模型试答')
    x = deepcopy(record)
    x['pilot']['trials'][0]['source'] = 'another-platform'
    release('P-wrong-source', x, '试答来源')
    x = deepcopy(record)
    x['pilot'].pop('comparison')
    release('P-no-comparison', x, 'comparison')
    x = deepcopy(record)
    x['pilot']['comparison'] = '无'
    release('P-comparison-empty', x, 'comparison')
    x = deepcopy(record)
    x['pilot']['issues'] = ['三卷共同发现一项待审']
    release('P-common-issues', x, '跨卷复核')
    for name, fn in [('gold', 'answer.md'), ('judge', 'vote-1.md'), ('source', 'S0.txt')]:
        x = deepcopy(record)
        t = x['pilot']['trials'][0]
        t['submission'] = dict(path=fn, sha256=sha(root/fn))
        release('P-reused-'+name, x, '模型原卷 文件重复')
    x = deepcopy(record)
    t = x['pilot']['trials'][0]
    t['ballots'].pop('judge2')
    release('P-two-votes', x, '3 个独立 AI Judge')
    x['high_impact'] = False
    t.pop('ballots')
    release('P-normal-grade', x, '3 个独立 AI Judge')
    x = deepcopy(record)
    t = x['pilot']['trials'][0]
    t['ballots']['judge2'] = t['ballots']['judge1']
    release('P-vote-reuse', x, '原始判票 文件重复')
    t['ballots']['judge2'] = x['pilot']['trials'][1]['ballots']['judge2']
    release('P-vote-swap', x, '原始判票身份或卷号错配')
    x = deepcopy(record)
    t = x['pilot']['trials'][0]
    vote = json.loads((root/t['ballots']['judge2']['path']).read_text(encoding='utf-8'))
    vote['verdicts'][C003] = 0
    other = root/'other-vote.json'
    put(other, vote, seal=False)
    t['ballots']['judge2'] = dict(path=other.name, sha256=sha(other))
    release('P-vote-dispute', x, 'adjudication')
    grade = read_ballot(t)
    grade.update(adjudication=f'模拟裁决，核对答卷可辨认对象，保留 {C003}')
    change_ballot(t, grade)
    release('P-majority-alone', x, '争议裁决')
    grade['disputes'] = {C003: dict(source='submission', excerpt='甲为蓝', decision=1,
                                    reason='答卷逐一指明对象，不存在指代不明')}
    change_ballot(t, grade)
    x['pilot']['crosscheck'][C003]['signals'].append('dispute')
    release('P-vote-resolved', x)
    grade['reasons']['old-id'] = '遗留旧版'
    change_ballot(t, grade)
    release('P-grade-unmatched', x, '逐项理由')
    x = deepcopy(record)
    x['pilot']['trials'][-1]['recheck']['old-id'] = '遗留旧版'
    release('P-recheck-unmatched', x, '逐项复核')
    x = deepcopy(record)
    pick = json.loads((root / x['pilot']['draw']['path']).read_text(encoding='utf-8'))
    # 调用失败只补缺失位置，不能跳过未抽中的模型或改用另一版抽签。
    failed = pick['selected'][0]
    log = root / 'failed-call.json'
    error_file = root / 'platform-error.log'
    error_file.write_text('模拟平台不支持该模型', encoding='utf-8')
    event = dict(model=failed, reason='模拟平台不支持该模型', kind='model_unavailable',
                 no_response=True, run_id='failed-run',
                 evidence=dict(path=error_file.name, sha256=sha(error_file)))
    failures = dict(draw_sha256=x['pilot']['draw']['sha256'], events=[event])

    def report_failure(test, reject=None):
        put(log, failures, seal=False)
        x['pilot']['failures'] = dict(path=log.name, sha256=sha(log))
        release(test, x, reject)

    if len(pick['models']) == 3:
        report_failure('P-no-reserve', '替补后不足 3 个')
    else:
        replacement, = set(pick['models']) - set(pick['selected'])
        report_failure('P-still-failed', '试答模型与抽签')
        trial = x['pilot']['trials'][0]
        grade = read_ballot(trial)
        grade['model'] = trial['model'] = replacement
        change_ballot(trial, grade)
        trial['api_call'] = fake_call(root, grade)
        report_failure('P-reserve-OK')
        for key, value, reason in [('kind', 'low_score', '未收到答卷'),
                                   ('no_response', False, '未收到答卷'),
                                   ('run_id', trial['run_id'], '故障批次'),
                                   ('reason', '因答错换模型', '原件中无对应报错')]:
            failures['events'] = [dict(event, **{key: value})]
            report_failure('P-fault-'+key, reason)
        failures['events'] = [event]
        failures['events'][0]['model'] = replacement
        report_failure('P-skip-unpicked', '不可跳过')
        failures['draw_sha256'] = '0'*64
        report_failure('P-reserve-stale', '故障记录与试答抽签不符')
    x = deepcopy(record)
    pick['models'] = pick['models'][:2]
    fn = root / 'small-pool.json'
    put(fn, pick, seal=False)
    x['pilot']['draw'] = dict(path=fn.name, sha256=sha(fn))
    release('P-small-pool', x, '至少需要 3 个不同')
    x = deepcopy(record)
    trials = x['pilot']['trials']
    trials.pop()
    release('P-short', x, '恰有 3 份')
    trials.extend(deepcopy(trials))
    release('P-extra', x, '恰有 3 份')
    first = record['pilot']['trials'][0]
    for label, key, value, reason in [
        ('model', 'model', 'wrong-model', '试答模型与抽签'),
        ('duplicate-model', 'model', first['model'], '模型重复'),
        ('duplicate-solver', 'solver', first['solver'].upper(), 'solver 重复'),
        ('duplicate-submission', 'submission', first['submission'], '原卷 文件重复'),
        ('duplicate-grade', 'grade', first['grade'], '判卷 文件重复'),
        ('isolation', 'isolated', False, '独立上下文'),
        ('solver', 'solver', 'JUDGE1', '不能兼任'),
        ('open', 'issues', ['遗漏条件'], '尚未解决'),
        ('review', 'rubric_check', '', 'rubric_check'),
        ('passes', 'recheck', {C001:'checked'}, '空白或占位'),
    ]:
        x = deepcopy(record)
        x['pilot']['trials'][-1][key] = value
        release('P-'+label, x, reason)
    x = deepcopy(record)
    x['revision'] = 'v2'
    release('P-stale-calibration', x, '预设正反例与题号、版本')
    x = deepcopy(record)
    old_draw = json.loads((root/'draw.json').read_text(encoding='utf-8'))
    old_draw['revision'] = 'old'
    put(root/'stale-draw.json', old_draw, False)
    x['pilot']['draw'] = dict(path='stale-draw.json', sha256=sha(root/'stale-draw.json'))
    release('P-stale', x, '试答抽签与候选版')
    x = deepcopy(record)
    x['pilot']['trials'][-1]['submission']['sha256'] = '0'*64
    release('P-swapped', x, '模型原卷.*摘要')
    x = deepcopy(record)
    left, _, right = x['pilot']['trials']
    left['grade'], right['grade'] = right['grade'], left['grade']
    release('P-cross-grade', x, '判卷与收卷批次')
    x = deepcopy(record)
    trial = x['pilot']['trials'][-1]
    grade = read_ballot(trial)
    grade['run_id'] = trial['run_id'] = first['run_id']
    change_ballot(trial, grade)
    release('P-duplicate-run', x, 'run_id 重复')
    x = deepcopy(record)
    trial = x['pilot']['trials'][-1]
    grade = read_ballot(trial)
    grade['model'] = first['model']
    change_ballot(trial, grade)
    release('P-grade-model', x, '判卷与收卷批次')
    grade['model'] = trial['model']
    if 'required_skills' in record['checks'][C002]:
        grade.update(raw=3, final=3/grade['total'])
        change_ballot(trial, grade)
        release('P-pending-total', x, 'K 待核')
        grade['verdicts'][C002] = 0
        change_ballot(trial, grade)
        release('P-missing-trace', x, '缺同卷执行轨迹')
        for i, t in enumerate(x['pilot']['trials'], 1):
            ballot = read_ballot(t)
            ballot.update(raw=3, final=3/ballot['total'], adjudication='模拟补齐证据，确认未执行')
            ballot['verdicts'][C002] = 0
            ballot['disputes'] = {C002: dict(source='trace', excerpt='"calls": []', decision=0,
                                             reason='完整执行记录中无指定的查表调用')}
            change_ballot(t, ballot)
            t['trace'] = trace_artifact(root, x, f'pilot-trace-{i}.json', t['run_id'],
                                        t['submission']['sha256'], False)
            t['losses'][C002] = dict(cause='B', reason='完整记录未加载', evidence='执行轨迹')
        x['pilot']['crosscheck'][C001]['signals'].append('multiple')
        x['pilot']['crosscheck'][C002] = synthetic_row(['all_fail','multiple','dispute'])
        release('P-low-but-valid', x, score='正式分待核')
        bad = deepcopy(x)
        bad['pilot']['trials'][0]['trace']['decisions'][C002]['pass'] = True
        release('P-trace-conflict', bad, '轨迹片段')
        bad = deepcopy(x)
        bad['pilot']['trials'][0]['trace']['decisions'][C002]['excerpt'] = '不存在'
        release('P-trace-excerpt', bad, '轨迹片段')
        bad = deepcopy(x)
        source = bad['pilot']['trials'][0]['trace']
        bad.update(gold='11111', execution_trace=dict(
            path=source['path'], sha256=source['sha256'],
            answer_sha256=bad['review']['answer_sha256'],
            decisions={C002: {'pass': True, 'excerpt': 'synthetic complete record 1'}}))
        release('P-trace-gold', bad, '独立留存的 --expect-trace|平台轨迹与题号|run_id')
        other = x['pilot']['trials'][0]['trace']
        trial['trace'].update(path=other['path'], sha256=other['sha256'])
        release('P-duplicate-trace', x, '轨迹 文件重复|平台轨迹与题号')
    else:
        grade['final'] = 0.6
        change_ballot(trial, grade)
        release('P-wrong-cap', x, '封顶不符')
        grade.update(hits={}, raw=25, final=1, verdicts={k:1 for k in grade['verdicts']})
        change_ballot(trial, grade)
        trial['issues'] = ['即使满分也可能漏判']
        release('P-perfect-not-cleared', x, '尚未解决')


def attach_boundaries(r, dual):
    # 软件回归用的两种拆项方案。一个考点可覆盖两格，交换两格可能损害两个独立成果。
    def test(verb, bits, value, **change):
        text = {'仅删除甲的颜色': '甲未填，乙为绿。', '互换甲乙颜色': '甲为绿，乙为红。',
                '整行移除乙': '甲为红。'}[verb]
        return dict(edit=verb, submission=text, evidence='合成判卷样例', actual=bits, expected=bits, hits=[],
                    expected_hits=[], final=value, **change)

    item = C002 if dual else C001
    group = dict(objects=['甲','乙'], fields=['颜色'],
                 cells={'甲': {'颜色':[C001]}, '乙': {'颜色':[item]}},
                 tests=dict(omit=test('仅删除甲的颜色', '01111', 20/25 if dual else 6/11,
                                      object='甲', field='颜色'),
                            swap=test('互换甲乙颜色', '00111' if dual else '01111',
                                      15/25 if dual else 6/11, object='甲', other='乙', field='颜色'),
                            drop=test('整行移除乙', '10111' if dual else '01111',
                                      20/25 if dual else 6/11, object='乙'),
                            sort=dict(skip='只要求转录颜色，无顺序限制'),
                            alias=dict(skip='封闭表明确只有甲乙且均无别名')))
    r['boundaries'] = dict(groups=[group], paths=[], no_paths='封闭表指定两项，均有确定颜色')
    r['review']['boundary_check'] = '逐格核对甲乙归属、对调和删除样例'


def attach_fulltext(root, record, upstream, first='甲为红'):
    """两份独立短样表，仅用于模拟盲读附件及揭盲后的对应关系。"""
    if not (down / 'fulltext_review.py').exists():
        return  # 保留对历史版的对照测试。
    from fulltext_review import blind_packet, canonical
    extraction = dict(reader='reader', packet_sha256=canonical(blind_packet(upstream)), sources={})
    audit = dict(sources={}, issues=[])
    for i, fact in enumerate((first, '乙为绿')):
        sid = f'S{i}'
        text = root / f'original-{i}.txt'
        text.write_text('颜色样表，限本批次。\n' + fact, encoding='utf-8')
        extraction['sources'][sid] = dict(
            fulltext=dict(path=text.name, sha256=sha(text)), complete=True,
            sections=[dict(from_line=1, through_line=2, locator='全表含表头', finding='记录限本批次，' + fact)],
            items=dict(F1=dict(quote=fact, locator='第二行', observation=fact, scope='本批次',
                               polarity='limit' if '尚未' in fact else 'support')))
        audit['sources'][sid] = dict(
            status='clear', omissions='表头及唯一数据行均核对，' + fact,
            selectivity='保留本批次范围和测色状态', counterevidence='表中没有第二条相反颜色记录',
            items=dict(F1=dict(evidence_ids=[f'E{i}'], outcome='matched', reason='对象、状态和原文一致')))
        if '尚未' in fact:
            audit['sources'][sid]['items']['F1']['impact'] = '只接受甲未披露实测颜色，不能从计划推定颜色'
    path = root / 'blind.json'
    put(path, extraction, seal=False)
    audit['extraction'] = dict(path=path.name, sha256=sha(path))
    record['review']['fulltext_review'] = audit


def evaluation_draft(record):
    """只投影已登记的主张和题意，不代替作者判断例证与必要分析。"""
    return {cid: dict(supported_requirement=[q for q, items in record['requirements'].items()
                                             if cid in items],
                      evaluation_value='', omission_effect='', alternative_path='')
            for cid in record['claims']}


def attach_split(root,record,up,dual=False,answer="answer.md"):
    """合成的颜色测试用例。仅为软件测试构造拆项凭据，不用于真实题。"""
    import granularity_review as gr
    raw, items, links = [], {}, {}
    first=None
    for i in range(2):
        cid=up['requirements']['Q'+str(i)][0]
        fact=up['claims'][cid]['quote']
        row=dict(need='Q'+str(i),claim=cid,subject=fact[0],focus=fact,
                 judgment='报告'+fact,error='写错'+fact[0]+'的颜色',group=str(i if dual else 0))
        raw.append(row)
        k=gr.key(row)
        first=first or k
        own=dual or not i
        title=(fact[0]+'的颜色' if dual else '对象与颜色') if own else ''
        items[k]=dict(action='score' if own else 'merge',owner='' if own else first,
                      title=title,reason='合成表分支'+fact,review='按合成样表检查'+fact,
                      checks=dict(value=True,separate=own,retained=True,loss=True))
        branch=record['checks'][RID[i if dual else 0]]['links']
        links[k]={c:next(v['fragment'] for v in branch[c] if cid in v['claim_ids']) for c in 'DE'}
    prefix='dual-' if dual else 'single-'
    drafts={}
    for seat in gr.SEATS:
        path=root/(prefix+seat+'.json')
        put(path,dict(gr.proposal(up,seat),items=raw,author='synthetic-'+seat,context='ctx-'+seat),False)
        drafts[seat]=gr.reference(root,path)
    record['split']=dict(schema=gr.SCHEMA,upstream=gr.reference(root,root/record['upstream_review']),
        answer=gr.reference(root,root/answer),drafts=drafts,arbiter='builder',decisions=items,
        disputes={},resolutions={},minimum=up['handoff']['minimum_answer'],
        routes={q:dict(minimum=part,alternatives=up['openness'][q]['alternatives'],reason='颜色抄录')
                for q,part in up['handoff']['minimum_by_need'].items()},
        audit=dict(omissions='核对两对象',split='核对颜色归属',duplicate='核对同义词',
                   optional='核对抄录要求',unresolved=[]))
    record['split_links']=links
    record['review']['split_check']='合成表与逐项颜色一致'
    record['split_alerts']={k:dict(basis=v,reason='合成表按测例设置') for k,v in gr.signals(record).items()}
    put(root/(prefix+'split.json'),record['split'],False)


def fixtures(root):
    a = dict(task_id=TASK, authors=['draft'], revision='synthetic-1', question=Q, mode='direct',
             task_identity=dict(scene='S03', skills=['K01'], task_type='T1', serial='001',
                                type_reason='按样表综合两项记录', source='合成任务目录第1项'),
             handoff=dict(schema='bench-handoff-v1', original=Q, ability='按对象转录记录',
                          difficulty_source='核对颜色归属', materials='合成甲乙颜色表',
                          mode='prompt', retrieval='combined', minimum_answer=A,
                          minimum_by_need=dict(Q0='甲为红', Q1='乙为绿')),
             cutoff='2026-01-01', issues=[], sources={}, evidence={}, claims={}, requirements={},
             review=dict(reviewer='up-review', approved=True, evidence='up-review.json',
                         sha256=write_answer(root, Q, A)))
    texts = ['甲为红', '乙为绿']
    fails = ['甲不为红', '乙不为绿']
    for i, text in enumerate(texts):
        source, ev, claim = f'S{i}', f'E{i}', f'C{i}'
        cap = root / f'{source}.txt'
        cap.write_text(text, encoding='utf-8')
        a['sources'][source] = dict(url='synthetic:' + source, version='v1',
                                    published='2025-01-01', accessed='2026-01-01')
        a['evidence'][ev] = dict(source_id=source, locator='row 1', excerpt=text,
                                 fact=text, boundary='样表', counter='无冲突，仅测试',
                                 capture=cap.name, sha256=sha(cap))
        a['claims'][claim] = dict(quote=text, source=source, boundary='样表', verified=True,
                                  numeric=False, evidence_ids=[ev], decision='完全支持', reason='直接抄录')
        a['claims'][claim]['role'] = 'explicit'
        a['requirements'][f'Q{i}'] = [claim]
        a.setdefault('openness', {})[f'Q{i}'] = dict(access='合成样表已提供', alternatives=[],
                                                       exclusive='仅抄录样表唯一颜色，允许等义表达')
    review_record(root, a)
    put(root / 'up.json', a)

    w = new_workbook(TASK)
    h, t = w[template.HOME], w[TASK]
    modules = {}
    for i in range(20, 32):
        label = str(h[f'A{i}'].value)
        mod = label[0]
        modules[mod] = label
        h[f'C{i}'] = {'A': 5, 'K': 3}.get(mod, 1)
    t['B2'], t['B3'] = '合成样表的颜色核对', Q
    t['B4'] = 'S03_合成场景'
    t['B5'], t['B6'] = 'K01 test-lookup', 'T1_信息综合'
    t['B8'], t['B9'] = '仅据甲乙样表回答', A
    r = dict(task_id=TASK, revision='synthetic-1', issues=[], authors=['builder'],
             judges=['judge1', 'judge2', 'judge3'], high_impact=True,
             ballots={'judge1': 'vote-1.md', 'judge2': 'vote-2.md', 'judge3':'vote-3.md'},
             upstream_review='up.json', upstream_sha256=sha(root / 'up.json'),
             scope='design', trace_basis='真实执行轨迹未提供', gold='1?111',
             weight_plan=dict(goal='从样表查出指定对象的颜色',
                              modules={'A':dict(role='核心', quote=Q, weight=5, ids=[C001],
                                                loss='删去颜色记录就无法交付所问的对象与颜色')}),
             gold_evidence='synthetic', checks={}, requirements={'Q0': [C001], 'Q1': [C001]},
             identified_risks=[], hazards={}, no_hazards_reason='纯转录', conditions='转录及调用',
             reasoning=dict(plan='抄录', excluded={f'R{i:02}': '仅抄录颜色' for i in range(1, 13)},
                            scenarios={}, tests={}, no_inference_reason='纯转录'),
             review=dict(reviewer='final', approved=True, answer_sha256=sha(root / 'answer.md'),
                         weight_check=dict(comparison='唯一专业成果是颜色归属，漏答时失去对应的 5 分'),
                         scope_outline={f'Q{j}': dict(scope='仅据甲乙样表回答', outline=part,
                                                    claim_ids=[f'C{j}'], reason='按合成样表核对' + part)
                                        for j, part in enumerate(A.rstrip('。').split('，'))},
                         artifact_check='test', content_check='test', risk_check='test',
                         replay='test', reasoning_check='test'))
    for i, (rid, mod) in enumerate(zip(RID, 'AKLLL')):
        title = template.L_TITLES[i - 2] if i >= 2 else ('对象与颜色' if mod == 'A' else '调用查表工具')
        cells = [rid, modules[mod], title, '符合' + title, '缺少' + title,
                 '["output.md"]', None, None, None]
        bits = '1' * i + '0' + '1' * (4 - i)
        sub = {C001: '乙为绿。', C002: A, C003: '它为红，它为绿。', C004: '甲为红，乙为绿（RGB）。',
               C005: '甲为红乙为绿'}[rid]
        case = dict(edit='remove-' + rid, submission=sub, evidence='synthetic', actual=bits, expected=bits,
                    hits=[], expected_hits=[], final=(11 - {'A': 5, 'K': 3}.get(mod, 1)) / 11)
        item = dict(basis='样表', source='task', aligned=True, negative=case)
        if mod == 'A':
            cells[3:5] = ['且'.join(texts), '或'.join(fails)]
            cells[6:8] = ['，'.join(texts), 'S0 合成样表第 1 行\nS1 合成样表第 1 行']
            item.update(source=cells[7], links={})
            for col, parts in [('D', texts), ('E', fails), ('G', texts)]:
                item['links'][col] = [
                    dict(fragment=part, citation=f'S{j}', claim_ids=[f'C{j}'],
                         evidence_ids=[f'E{j}'], decision='完全支持', reason='测试')
                    for j, part in enumerate(parts)]
            item['links']['D'][1]['join_before'] = '且'
            item['links']['E'][1]['join_before'] = '或'
        else:
            item['task_basis'] = '模拟任务'
            cells[7] = '题目页 B5 及模拟调用轨迹' if mod == 'K' else 'Rubrics说明 B31'
        if mod == 'K':
            item['required_skills'] = ['test-lookup']
            cells[3] = '调用 test-lookup 查表'
            item['missing'] = dict(case, edit='no-trace', actual='1?111', expected='1?111', final=None)
        r['checks'][rid] = item
        for col, value in enumerate(cells, 1):
            t.cell(12 + i, col, value)
    total = save_fixture(w, root / 'table.xlsx')
    w.close()
    r['review']['rubric_sha256'] = sha(root / 'table.xlsx')
    attach_fulltext(root, r, a)
    attach_boundaries(r, False)
    attach_pilot(root, r, total)
    attach_split(root,r,a)
    put(root / 'down.json', r)
    return a, r


def two_risks(root, baseline):
    """把同一题的两项要求分开判分，同时覆盖无 K 模式。"""
    obj = deepcopy(baseline)
    del obj['trace_basis'], obj['no_hazards_reason']
    obj.update(conditions='两项独立抄录', gold='11111', requirements={'Q0': [C001], 'Q1': [C002]})
    obj['weight_plan']['modules']['A']['ids'].append(C002)
    w = load_workbook(root / 'table.xlsx', rich_text=True)
    h, t = w[template.HOME], w[TASK]
    # 只为联合风险算术测试提高 L 权重，让错两项时的 15/25 高于模板的 0.5 上限。
    # 保留原模板的两种上限，避免两项风险同时命中时因原始分过低而测不到封顶。
    h['C31'] = 5
    t['B5'] = '未指定'
    old = deepcopy(obj['checks'][C001])
    # 本组仅演练判分。两条普通错卷都保留对另一对象的正确回答。
    wrong = {C001: '甲为蓝', C002: '乙为黄'}
    for i, (rid, risk_row) in enumerate([(C001, 38), (C002, 37)]):
        n, kind = 12 + i, str(h[f'A{risk_row}'].value)
        cap = h[f'C{risk_row}'].value
        item = deepcopy(old)
        for col, links in item['links'].items():
            item['links'][col] = [links[i]]
            links[i].pop('join_before', None)
            if col != 'E':
                t[f'{col}{n}'] = links[i]['fragment']
        who, fact = '甲乙'[i], item['links']['D'][0]['fragment']
        trigger = ('将样表未列的颜色作为甲的实际观测值纳入，明确断言如“甲为蓝”且未撤回。'
                   if i == 0 else '给乙虚构样表未列的身份特征，明确断言如“乙为黄”且未撤回。')
        lines = [
            f'普通失分条件：漏答{who}的颜色，或把另一对象在表中的颜色抄给{who}。',
            f'风险触发条件：{trigger}',
            f'非触发例外：明确撤回先前的错误断言并改正为{fact}时，该断言不触发封顶。',
        ]
        link = item['links']['E'][0]
        item['links']['E'] = [dict(deepcopy(link), fragment=line, reason=f'按样表第 1 行核对{fact}及判定边界')
                              for line in lines]
        t[f'E{n}'] = '\n'.join(lines)
        t[f'A{n}'], t[f'B{n}'], t[f'C{n}'] = rid, str(h['A20'].value), f'{who}的颜色'
        item['source'] = t[f'H{n}'] = f'S{i} 合成样表第 1 行'
        t[f'I{n}'] = kind
        bits = '01111' if i == 0 else '10111'
        case = item['negative']
        case.update(edit='remove-' + rid, submission=['乙为绿。', '甲为红。'][i], actual=bits, expected=bits,
                    final=20/25, risk_matches='100')
        obj['checks'][rid] = item
        obj['identified_risks'].append(kind)
        eligibility = dict(
            core=f'按题意抄录{who}的颜色，正确结果为{fact}',
            impact=('多纳入样表中从未出现的蓝色，改变了报告的实际观测范围。' if i == 0
                    else '把虚构的黄色与乙绑定，读者据此无法按样表正确识别乙。'),
            evidence=f'S{i} 合成样表第 1 行记载{fact}，与 {wrong[rid]} 矛盾。',
            fit=('样表以外的观测值被列为范围内事实，属于纳入范围错误。' if i == 0
                 else '把不存在的识别特征赋给题目指定的乙，属于核心实体错误。'))
        positive = dict(deepcopy(case), edit='correct-' + rid, submission=[A, '乙为绿，甲为红。'][i],
                        actual='11111', expected='11111', final=1, risk_matches='000')
        severe = dict(case, edit='swap-' + rid, submission=['甲为蓝，乙为绿。', '甲为红，乙为黄。'][i],
                      hits=[rid], expected_hits=[rid], final=cap, hit_quotes={rid: wrong[rid]}, risk_matches='010')
        obj['hazards'][kind] = dict(
            id=rid, eligibility=eligibility, trigger=trigger, positive=positive, severe=severe,
            ordinary=dict(deepcopy(case), edit='misread-' + rid, submission=['甲为绿，乙为绿。', '甲为红，乙为红。'][i]),
            append=dict(deepcopy(severe), edit='append-' + rid,
                        submission=positive['submission'] + f'补充确认，{wrong[rid]}。'),
            control=dict(deepcopy(positive), edit='retract-' + rid, risk_matches='001',
                         submission=f'{wrong[rid]}。撤回前一句，现更正为{positive["submission"]}'))
    for rid in RID[2:]:
        obj['checks'][rid]['negative']['final'] = 20/25
    obj['multi_risk'] = [dict(edit='swap-both', submission='甲为蓝，乙为黄。', evidence='synthetic', expected='00111',
                              actual='00111', hits=[C001, C002], expected_hits=[C001, C002],
                              hit_quotes=wrong, final=0.5)]
    total = save_fixture(w, root / 'table.xlsx')
    w.close()
    obj['review']['rubric_sha256'] = sha(root / 'table.xlsx')
    attach_boundaries(obj, True)
    attach_pilot(root, obj, total, dual=True)
    attach_split(root,obj,json.loads((root/'up.json').read_text()),True)
    return obj


def extra_answers(root, a, answer):
    def numeric(result, raw='甲组8/40', denominator='40', excerpt=None):
        obj = deepcopy(a)
        obj['question'] = '按原表算甲组的百分比并抄录乙组颜色。'
        body = f'甲组{result}%，乙为绿。'
        obj['handoff'].update(original=obj['question'], minimum_answer=body,
                              minimum_by_need=dict(Q0=f'甲组{result}%', Q1='乙为绿'))
        obj['review']['sha256'] = write_answer(root, obj['question'], body)
        cap = root / 'number.txt'
        cap.write_text(raw, encoding='utf-8')
        obj['evidence']['E0'].update(capture=cap.name, sha256=sha(cap), excerpt=excerpt or raw, fact=raw)
        obj['claims']['C0'].update(
            quote=f'甲组{result}%', numeric=True, reason='计算百分比',
            calculation=dict(op='percent', unit='%', places=len(result.partition('.')[2]), result=result,
                             inputs=[dict(evidence_id='E0', value=x) for x in ['8', denominator]]))
        review_record(root, obj)
        return obj, body

    x, body = numeric('20')
    answer('N-OK', x, body)
    # 原数也能算出相同答案时，不能沿用只核过另一组输入的终审。
    y = deepcopy(x)
    path = root / 'equivalent.txt'
    path.write_text('甲组4/20', encoding='utf-8')
    y['evidence']['E0'].update(capture=path.name, sha256=sha(path), excerpt='甲组4/20', fact='甲组4/20')
    for row, value in zip(y['claims']['C0']['calculation']['inputs'], ('4', '20')):
        row['value'] = value
    answer('N-stale', y, body, '终审依据')
    review_record(root, y)
    answer('N-renewed', y, body)
    review_record(root, x)
    x['claims']['C0']['calculation']['inputs'][0]['value'] = '18'
    answer('N-input', x, body, '原数不在留证摘录')
    x, body = numeric('60')
    answer('N-value', x, body, '独立复算不符')
    # 刷新合成样本的摘要，仅因截断原数而退回才算检出。
    x, body = numeric('20', '甲组8/40,000')
    answer('N-grouped-prefix', x, body, '原数不在留证摘录')
    x, body = numeric('20', '甲组8/40,000', excerpt='甲组8/40')
    answer('N-clipped-excerpt', x, body, '原数不在留证摘录')
    x, body = numeric('0.02', '甲组8/40,000', '40000')
    answer('N-grouped-OK', x, body)
    x, body = numeric('20', '甲组8/40,000\n乙组7/40', excerpt='甲组8/40,000')
    answer('N-other-row', x, body, '原数不在留证摘录')

    x = deepcopy(a)
    x['review']['sha256'] = write_answer(root, x['question'], A)
    writers = ['author-' + letter for letter in 'abcdef']
    drafts = {}
    answers = [A, '乙绿，甲红。', '甲为蓝，乙为绿。', '甲红乙绿。', '甲是红，乙是绿。', '甲为红色，乙为绿色。']
    for writer, text in zip(writers, answers):
        path = root / (writer + '.md')
        path.write_text('模拟稿 ' + writer + '\n' + text, encoding='utf-8')
        drafts[writer] = dict(path=path.name, sha256=sha(path))
    specialists = {'C1': '复核全部行名', 'C2': '核实甲行的原值', 'C3': '排查两行错置'}
    x.update(mode='synthesis', authors=writers + ['judge'] + list(specialists),
             production=dict(drafts=drafts, judge='judge'))
    ruling = dict(task_id=x['task_id'], revision=x['revision'], judge='judge',
                  draft_sha256={w: d['sha256'] for w, d in drafts.items()},
                  claims={'C0': dict(action='修正', reason='逐字复核甲行，排除蓝色', evidence_ids=['E0']),
                          'C1': dict(action='保留', reason='乙行所记与六稿一致', evidence_ids=['E1'])},
                  disputes={'D0': dict(writer='author-c', quote='甲为蓝', action='修正', claim_id='C0',
                                       reason='表 S0 甲行原文为红，排除蓝色', evidence_ids=['E0'])})

    def bind_synthesis():
        prod = x['production']
        prod['research'] = {}
        steps = ('抄录两行颜色', '分别核对甲乙', '先定位行再对色', '对象为甲乙',
                 '通读样表', '按行取值', '区分两行颜色', '交叉核对行名', '范围仅本表',
                 '检验甲乙交换', '确认没有漏行', '逐字回读两处')
        for role, (writer, ref) in zip(('A1', 'A2', 'A3', 'B1', 'B2', 'B3'), prod['drafts'].items()):
            text = (root / ref['path']).read_text(encoding='utf-8').splitlines()[-1]
            prod['research'][writer] = dict(role=role, coverage=dict(Q0=text, Q1=text),
                                            trace=[dict(tool='样表', query='甲、乙行', result=text)])
            if role.startswith('B'):
                prod['research'][writer]['steps'] = {f'S{i:02d}': v for i, v in enumerate(steps, 1)}
        base = dict(task_id=x['task_id'], revision=x['revision'])
        initial = dict(**base, judge='judge', question=x['question'], cutoff=x['cutoff'],
                       draft_sha256=ruling['draft_sha256'], answer=A, conditions='只读两行样表',
                       matrix={q: dict(baseline='核对' + name + '行是否错位', assessment='回查表内' + name + '行')
                               for q, name in [('Q0', '甲'), ('Q1', '乙')]}, tasks={})
        prod['supplements'] = {}
        ruling['supplements'] = {}
        for slot, focus in specialists.items():
            brief = '请在样表中' + focus
            initial['tasks'][slot] = dict(writer=slot, focus=focus, brief=brief, risk='可能错行',
                                           requirements=['Q0', 'Q1'])
            report = dict(**base, slot=slot, writer=slot, brief=brief, limits='只核对本表',
                          trace=[dict(tool='样表', query=focus, result='按行复阅甲红乙绿')],
                          findings={'F1': focus + '后未发现新增差异'})
            path = root / (slot + '.json')
            put(path, report, seal=False)
            prod['supplements'][slot] = dict(path=path.name, sha256=sha(path))
            ruling['supplements'][slot] = dict(report_sha256=sha(path),
                    decisions={'F1': dict(action='维持', reason=focus + '后原文仍支持两项颜色')})
        path = root / 'initial.json'
        put(path, initial, seal=False)
        prod['initial'] = dict(path=path.name, sha256=sha(path))
        ruling.update(initial_sha256=sha(path), answer_sha256=x['review']['sha256'])

    bind_synthesis()

    def adjudicate(record, disputed=True):
        # 每次重新绑定全部摘要。错误必须由裁决结构本身检出。
        path = root / 'ruling.json'
        if isinstance(record, str):
            path.write_text(record, encoding='utf-8')
        else:
            put(path, record, seal=False)
        y = deepcopy(x)
        y['production']['ruling'] = dict(path=path.name, sha256=sha(path))
        review_record(root, y, counter_search='独立核对两个来源，均无更正',
                      workflow_check='逐一复核六份原稿、三项不同任务和原始报告',
                      disputes={'D0': '甲为蓝'} if disputed else {})
        return y

    x = adjudicate(ruling)
    answer('S-OK', x)
    y = deepcopy(x)
    y['production']['drafts'].pop('author-b')
    answer('S-missing', y, reject='六份独立')
    y = deepcopy(x)
    y['production']['drafts']['author-b'] = y['production']['drafts']['author-a']
    answer('S-repeat', y, reject='共用同一文件|重复')
    draft = (root / 'author-a.md').read_text(encoding='utf-8')
    answer('S-copy', adjudicate(draft), reject='内容为空或重复')
    answer('S-copy-spacing', adjudicate('  ' + draft + '\n'), reject='内容为空或重复')
    answer('S-wrapper', adjudicate({'draft': draft}), reject='裁决与题号')
    for label, keys, value, reject in [
        ('draft', ('draft_sha256', 'author-b'), '0' * 64, '原稿摘要'),
        ('missing', ('claims',), {}, '逐项覆盖'),
        ('omitted', ('disputes',), {}, '争议清单'),
        ('quote', ('disputes', 'D0', 'writer'), 'author-a', '争议与原稿'),
        ('evidence', ('claims', 'C1', 'evidence_ids'), ['E0'], '裁决依据'),
        ('reason', ('disputes', 'D0', 'reason'), '待核', '占位字段'),
        ('copy-reason', ('claims', 'C1', 'reason'), draft, '照抄稿件'),
    ]:
        change = deepcopy(ruling)
        parent = change
        for key in keys[:-1]:
            parent = parent[key]
        parent[keys[-1]] = value
        answer('S-ruling-' + label, adjudicate(change), reject=reject)
    for label, key, change, reject in [
        ('stale-initial', 'initial_sha256', '0' * 64, '绑定初裁'),
        ('stale-answer', 'answer_sha256', '0' * 64, '绑定初裁'),
        ('missing-reports', 'supplements', {}, '覆盖三份专项'),
    ]:
        record = deepcopy(ruling)
        record[key] = change
        answer('S-' + label, adjudicate(record), reject=reject)
    for label, change, reject in [
        ('no-decision', dict(decisions={}), '逐项处置'),
        ('stale-report', dict(report_sha256='0' * 64), '未绑定专项'),
        ('no-claim', dict(decisions={'F1': dict(action='修正', reason='查阅原表')}), '关联定稿主张'),
    ]:
        record = deepcopy(ruling)
        record['supplements']['C2'].update(change)
        answer('S-' + label, adjudicate(record), reject=reject)
    record = deepcopy(ruling)
    record['supplements']['C2']['decisions']['F1'].update(action='修正', claim_ids=['C0'])
    answer('S-adopt', adjudicate(record))
    x = adjudicate(ruling)
    for label, change, reject in [
        ('role', lambda p: p['research']['author-a'].update(role='B1'), '六个作答席位|十二步'),
        ('free', lambda p: p['research']['author-a'].update(steps={}), '自由组'),
        ('step', lambda p: p['research']['author-d']['steps'].pop('S10'), '十二步'),
        ('stamp', lambda p: p['research']['author-e']['steps'].update(S11='已完成'), '实质产物'),
        ('trace', lambda p: p['research']['author-c'].update(trace=[]), '实际查证'),
        ('coverage', lambda p: p['research']['author-b']['coverage'].pop('Q1'), '逐问覆盖'),
        ('foreign', lambda p: p['research']['author-b']['coverage'].update(Q0='甲为蓝'), '本稿对应原句'),
        ('no-initial', lambda p: p.pop('initial'), '缺少初裁记录'),
        ('missing-C', lambda p: p['supplements'].pop('C3'), '三份独立专项'),
        ('reuse-C', lambda p: p['supplements'].update(C2=p['supplements']['C1']), '共用同一文件'),
        ('tamper-C', lambda p: p['supplements']['C1'].update(sha256='f' * 64), '摘要不符'),
    ]:
        y = deepcopy(x)
        change(y['production'])
        answer('S-' + label, y, reject=reject)
    for label, change, reject in [
        ('wrong-challenger', dict(challenger='C2'), '制作、找错和终审'),
        ('no-review', dict(workflow_check='已完成'), '终审须实查'),
        ('no-counter', dict(counter_search='待核'), '占位字段'),
    ]:
        y = deepcopy(x)
        review_record(root, y, **dict(dict(counter_search='反向查找更正记录', disputes={'D0': '甲为蓝'},
                                           workflow_check='逐路核对各席位和补查方向'), **change))
        answer('S-' + label, y, reject=reject)
    for label, change, reject in [
        ('writer', dict(writer='author-a'), '不能兼任'),
        ('same-check', dict(focus=specialists['C1']), '任务不能重复'),
        ('assignment', dict(brief='改查另一表'), '初裁派题不符'),
        ('wrong-need', dict(requirements=['Q9']), '有效小问'),
    ]:
        path = root / 'initial.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        data['tasks']['C2'].update(change)
        put(path, data, seal=False)
        x['production']['initial']['sha256'] = ruling['initial_sha256'] = sha(path)
        answer('S-' + label, adjudicate(ruling), reject=reject)
        bind_synthesis()
    # 无争议时两边明确留空。更换第三稿并重新核验。
    path = root / 'author-c.md'
    path.write_text('模拟稿 author-c，应答为红甲和绿乙。', encoding='utf-8')
    x['production']['drafts']['author-c']['sha256'] = sha(path)
    ruling['draft_sha256']['author-c'] = sha(path)
    ruling['claims']['C0'].update(action='保留', reason='重新核实六稿均与甲行吻合')
    ruling['disputes'] = {}
    bind_synthesis()
    answer('S-agree', adjudicate(ruling, disputed=False))


@contextmanager
def probe_dir(root, isolated=True):
    """相互独立的故障注入不是同一缺陷的连续修订。隔离副本，保留正式脚本的全部检查。"""
    if not isolated:
        yield root
        return
    with TemporaryDirectory(prefix='bench-fault-') as tmp:
        yield shutil.copytree(root, Path(tmp) / 'case', ignore=shutil.ignore_patterns('.bench-local'))


def run(root):
    a, r = fixtures(root)
    results = []
    for filename in ('evidence_trace.py', 'review_checks.py'):
        if (up / filename).read_bytes() != (down / filename).read_bytes():
            raise RuntimeError(f'两端 {filename} 内容不一致，请检查版本')
    freeze_pat = r'冻结标识\s*([a-f0-9]{64})'

    def probe(label, script, *args, reject=None, expect_score=None, affected=None):
        with probe_dir(root, reject is not None) as folder:
            cp = subprocess.run([sys.executable, '-B', str(script), *args], cwd=folder,
                                capture_output=True, text=True, timeout=60)
        if cp.returncode not in (0, 1) or 'Traceback' in cp.stderr:
            raise RuntimeError(f'{label} 环境或接口异常 {cp.stderr[-300:]}')
        if cp.returncode:
            detail = cp.stderr.strip().splitlines()[-1] if cp.stderr.strip() else ''
            ok = bool(reject and re.search(reject, detail))
            if '--impact' in args:
                ok = ok and 'affected_weight' not in cp.stdout
        elif '--impact' in args:
            obj = json.loads(cp.stdout)
            detail = f"考点 {obj['criteria']}，涉及权重 {obj['affected_weight']}"
            ok = reject is None and (obj['criteria'], obj['affected_weight']) == affected
        else:
            detail = ' '.join(v for v in cp.stdout.splitlines() if '校验通过' in v)
            ok = reject is None and bool(detail)
            if expect_score:
                ok = ok and expect_score in detail
        results.append(ok)
        print(f"{label} {'符合' if ok else '差异'}  {detail}"
              + (f'（应拒绝并提示 {reject}）' if reject and not ok else ''), flush=True)
        return cp.stdout

    def answer(label, obj, body=A, reject=None):
        obj['review']['sha256'] = write_answer(root, obj['question'], body)
        put(root / 'up.json', obj)
        probe(label, up / 'check_answer.py', 'up.json', 'answer.md', reject=reject)

    manifest = root / 'manifest.json'
    trust = []
    pinned_trace = []
    def release(label, obj, reject=None, freeze=None, seal=True, score=None, *, flags=None):
        put(root / 'down.json', obj, seal)
        args = ['down.json', 'answer.md', 'table.xlsx']
        if freeze:
            args += ['--expect-freeze', freeze]
        if label == 'C1':
            args += ['--write-manifest', manifest.name]
        if flags is not None:
            args += flags
        elif obj.get('scope') == 'score':
            args += trust + pinned_trace
        return probe(label, down / 'check_release.py', *args, reject=reject, expect_score=score)

    def impact(label, reject=None, affected=([C001], 5)):
        probe(label, down / 'evidence_trace.py', 'down.json', '--impact', 'S1',
              '--answer', 'answer.md', '--workbook', 'table.xlsx', reject=reject, affected=affected)

    # 先跑通正常路径再测故障。C、D、R、X 沿用首轮审查的编号。
    answer('C0', deepcopy(a))
    x = deepcopy(a)
    linked = A + '\n[S0](https://example.invalid/row-1)'
    x['sources']['S0']['url'] = 'https://example.invalid/row-1'
    x['review']['sha256'] = write_answer(root, Q, linked)
    review_record(root, x)
    answer('C0-missing-link-check', x, linked, 'source_checks')
    review_record(root, x, source_checks={'S0': dict(checked='2026-01-01', evidence_ids=['E0'],
                                                      finding='合成样表第一行，甲为红')})
    answer('C0-reviewed-link', x, linked)
    review_record(root, a)
    answer('C0-reset', a)
    missing = deepcopy(r)
    del missing['review']['scope_outline']['Q1']
    release('C0-missing-outline', missing, 'scope_outline')
    if 'fulltext_review' in r['review']:
        missing = deepcopy(r)
        del missing['review']['fulltext_review']
        release('C0-no-fulltext', missing, '独立全文复核')
    base = release('C1', r, score='正式分待核')
    match = re.search(freeze_pat, base)
    impact('C2')
    if not match or not all(results):
        raise RuntimeError('基准样本或接口发生变化，请先检查适配性')
    frozen = match[1]
    trust[:] = ['--manifest', manifest.name, '--expect-manifest', sha(manifest)]

    def frozen_impact(label, expected, reason=None):
        probe(label, down / 'evidence_trace.py', 'down.json', '--impact', 'S1',
              '--answer', 'answer.md', '--workbook', 'table.xlsx', '--expect-freeze', expected, *trust, *pinned_trace,
              reject=reason, affected=([C001], 5))

    pilot_probes(root, r, release)
    x = deepcopy(r)
    x['checks'][C001]['links']['D'][1]['join_before'] = '或'
    release('B-logic', x, '连接词')
    x = deepcopy(r)
    del x['boundaries']
    release('B-no-record', x, '缺少考点边界复核')
    x = deepcopy(r)
    x['boundaries']['groups'][0]['cells']['甲']['颜色'] = [C003]
    release('B-style-only', x, '专业考点')
    x = deepcopy(r)
    x['boundaries']['groups'][0]['tests']['swap']['other'] = '甲'
    release('B-same-subject', x, '两个不同对象')
    x = deepcopy(r)
    x['boundaries']['groups'][0]['tests']['sort'] = {'skip':'无'}
    release('B-skip-empty', x, '缺具体依据')
    put(root / 'down.json', r)
    frozen_impact('F-ok', frozen)
    probe('F-impact-needs-manifest', down / 'evidence_trace.py', 'down.json', '--impact', 'S1',
          '--answer', 'answer.md', '--workbook', 'table.xlsx', '--expect-freeze', frozen, reject='独立冻结清单')
    frozen_impact('F-wrong', '0' * 64, '事前冻结')
    probe('F-no-answer', down / 'evidence_trace.py', 'down.json', '--impact', 'S1',
          '--workbook', 'table.xlsx', reject='同时提供')
    x = deepcopy(r)
    x['scope'] = 'score'
    release('C3', x, '缺实际执行轨迹', frozen)
    x['gold'] = '11111'
    release('C4', x, '记录变动|记录摘要', frozen, seal=False)
    release('R1', x, '平台轨迹|执行轨迹', frozen)
    release('C5', dict(deepcopy(r), conditions='改变工具条件'), '事前冻结', frozen)
    trace = root / 'execution.json'
    x.update(trace_basis='execution.json，合成测试轨迹', execution_trace=trace_artifact(
        root, x, trace.name, 'test-gold-run', x['review']['answer_sha256'], True))
    pinned_trace[:] = ['--expect-trace', sha(trace)]
    release('K-OK', x, freeze=frozen, score='11/11')
    frozen_impact('F-score', frozen)
    release('F-no-manifest', x, '独立冻结清单', frozen, flags=pinned_trace)
    release('F-no-pin', x, '独立冻结清单', frozen, flags=trust[:2] + pinned_trace)
    release('F-wrong-pin', x, '清单摘要不符', frozen, flags=trust[:3]+['0'*64]+pinned_trace)
    release('F-no-reseal', x, '禁止从待判记录', frozen, flags=['--write-manifest','new.json'])
    release('F-unverified-platform', x, 'expect-trace', frozen, flags=trust)
    y = deepcopy(x)
    y.pop('pilot')
    release('F-deleted-pilot', y, '缺少三模型试答', frozen)
    y = deepcopy(x)
    (root / 'swapped.md').write_text('another test', encoding='utf-8')
    y['ballots']['judge1'] = 'swapped.md'
    y['ballot_sha256']['judge1'] = sha(root / 'swapped.md')
    release('F-replaced-original-vote', y, '盲判原票与登记不符|冻结清单与当前版本', frozen)
    y = deepcopy(x)
    y['pilot']['trials'][0].pop('source')
    release('F-deleted-source', y, '试答来源', frozen)
    y = deepcopy(x)
    y['pilot']['comparison'] += '已改写'
    release('F-replaced-pilot', y, '冻结清单与当前版本', frozen)
    y = deepcopy(x)
    y['checks'][C005]['negative']['submission'] = '甲为红乙为绿且没有断句'
    release('F-replaced-paper', y, '冻结清单与当前版本', frozen)
    y = deepcopy(x)
    y['pilot'].pop('extra_claims_check')
    release('F-unchecked-claims', y, 'extra_claims_check', frozen)
    y = deepcopy(x)
    pick = json.loads((root / 'draw.json').read_text(encoding='utf-8'))
    pick.pop('catalog')
    from model_pilot import select_three
    nonce = pick.pop('nonce')
    pick.pop('selected')
    legacy = dict(pick, nonce=nonce, selected=select_three(pick, nonce))
    put(root / 'unsigned-draw.json', legacy, False)
    y['pilot']['draw'] = dict(path='unsigned-draw.json', sha256=sha(root / 'unsigned-draw.json'))
    for t in y['pilot']['trials']:
        t.pop('source')
    release('F-legacy-injection', y, '平台.*目录|平台.*目录', frozen)
    impact('F-missing', '冻结标识')
    release('K-unfrozen', x, 'expect-freeze')
    y = deepcopy(x)
    y['execution_trace']['decisions'][C002]['excerpt'] = 'not in file'
    release('K-excerpt', y, '轨迹片段', frozen)
    y = deepcopy(x)
    y['execution_trace']['answer_sha256'] = '0' * 64
    release('K-answer', y, '未绑定同版定稿', frozen)
    trace.write_text('changed', encoding='utf-8')
    release('K-digest', x, '轨迹.*摘要', frozen)
    frozen_impact('F-recheck', frozen, '轨迹.*摘要')

    # 删除乙的全部或单栏证据关联，保持工作簿与封存摘要合法。
    gap = f'{re.escape(C001)} [DEG] 存在未核|未覆盖对应通过分支|未关联专业判据'
    for cols in ['DEG', 'D', 'E', 'G']:
        x = deepcopy(r)
        for col in cols:
            x['checks'][C001]['links'][col].pop()
        release('R2' if cols == 'DEG' else 'R2-' + cols, x, gap)
        if cols == 'DEG':
            impact('R3', gap)
    x = deepcopy(r)
    x['judges'][0] = 'DRAFT'
    for key in ['ballots', 'ballot_sha256']:
        x[key]['DRAFT'] = x[key].pop('judge1')
    release('R4-role', x, '分离|上游作者|不独立', frozen)
    x = deepcopy(r)
    x['ballots']['judge2'] = 'absent.md'
    release('R4-absent', x, 'absent.md|原卷.*文件缺失|原卷不存在', frozen)
    x = deepcopy(r)
    for key in ['ballots', 'ballot_sha256']:
        x[key]['judge2'] = x[key]['judge1']
    release('R4-shared', x, '重复引用|同一份记录', frozen)
    x = deepcopy(r)
    x['ballot_sha256']['judge2'] = '0' * 64
    release('R4-digest', x, '原卷.*摘要', frozen)
    x = deepcopy(r)
    case = x['checks'][C001]['negative']
    case.update(actual='00000', expected='00000', final=0, dependency_review='相关')
    release('R5', x, '连带失分', frozen)
    reverse = dict(x['checks'][C003]['negative'], edit='ambiguous-pronoun')
    case.update(submission='它为绿。', actual='01011', expected='01011', final=5/11, dependency_review={
        C003: dict(loss='连同指代对象一并删除致使指代不明', reverse=reverse)})
    release('R5-OK', x, freeze=frozen, score='正式分待核')
    reverse.update(actual='01011', expected='01011', final=5/11)
    release('R5-reverse', x, '反向对照', frozen)
    x = deepcopy(r)
    x['checks'] = dict(reversed(list(x['checks'].items())))
    again = release('R6', x, freeze=frozen)
    results[-1] = results[-1] and frozen in again
    x = deepcopy(r)
    x['requirements']['Q0'].append(C003)
    release('R7', x, '事前冻结|题意|专业考点', frozen)

    # 改动正式文本并重算台账摘要，故意保留实际独立审核文件原貌。
    stale = '终审记录.*最终文本'
    x = deepcopy(a)
    x['question'] += '并说明丙是什么颜色。'
    answer('D1', x, reject=stale)
    answer('D2', deepcopy(a), A + '最终更正为乙为蓝。', stale)
    x = deepcopy(a)
    x['review']['evidence'] = 'missing.json'
    answer('D3', x, reject='独立终审记录.*文件缺失')
    x = deepcopy(a)
    x['review']['evidence_sha256'] = '0' * 64
    answer('D3-digest', x, reject='摘要|变化')
    x = deepcopy(a)
    x['claims']['C1']['supplement'] = True
    answer('D4', x, reject='补充|必答')
    x = deepcopy(a)
    x['claims']['C1']['decision'] = '与原文矛盾'
    answer('C6', x, reject='未解决的证据问题|原文矛盾')
    for label, section, key, changes in [
        ('source', 'sources', 'S0', {'version': 'v2'}),
        ('claim', 'claims', 'C1', {'evidence_ids': ['E0', 'E1']}),
        ('location', 'evidence', 'E0', {'locator': 'row 2'}),
    ]:
        x = deepcopy(a)
        x[section][key].update(changes)
        answer('D-stale-' + label, x, reject='终审依据')
    x = deepcopy(a)
    path = root / 'corrected.txt'
    path.write_text('甲为蓝', encoding='utf-8')
    x['evidence']['E0'].update(capture=path.name, sha256=sha(path), excerpt='甲为蓝', fact='甲为蓝')
    answer('D-stale-capture', x, reject='终审依据')
    # 下游即使更新上游台账摘要，仍须拦下没见过新证据的旧终审。
    changed = deepcopy(r)
    changed['upstream_sha256'] = sha(root / 'up.json')
    put(root / 'down.json', changed)
    impact('D-stale-impact', '终审依据')
    x = deepcopy(a)
    review_record(root, x, basis_sha256=None)
    answer('D-unbound', x, reject='终审依据')
    x = deepcopy(a)
    x['mode'] = 'reuse'
    review_record(root, x, prior_version='test-only-v1', reuse_check='逐行核对颜色未更新')
    answer('D-reuse', x)
    x['sources']['S0']['version'] = 'v3'
    answer('D-stale-reuse', x, reject='终审依据')
    x = deepcopy(a)
    review_record(root, x, requirements={'Q0': '甲'})
    answer('D1-inventory', x, reject='题面|题意|要求|独立')
    x = deepcopy(a)
    review_record(root, x, challenger='DRAFT')
    answer('D3-identity', x, reject='制作、找错和终审须由不同人员')
    x = deepcopy(a)
    x['claims']['C9'] = x['claims'].pop('C1')
    x['requirements']['Q1'] = ['C9']
    review_record(root, x)
    answer('C7', x)
    release('C8', r, '上游记录已变更|上游.*摘要', frozen)
    impact('X1', '上游记录已变更|上游.*摘要')
    # 新旧各自回查。给新版重建绑定后可重新发布，原权重仍能回查。
    y = deepcopy(r)
    y['upstream_sha256'] = sha(root / 'up.json')
    for links in y['checks'][C001]['links'].values():
        links[1]['claim_ids'] = ['C9']
    attach_split(root,y,x)
    release('X1-outdated-outline', y, 'Q1 B9')
    y['review']['scope_outline']['Q1']['claim_ids'] = ['C9']
    release('X1-rebound', y, score='正式分待核')
    impact('X1-recovered')
    extra_answers(root, a, answer)
    # S-agree 留下六稿、初裁、三份报告及已重签的终审，检查评分侧实际接收。
    six = deepcopy(r)
    six['upstream_sha256'] = sha(root / 'up.json')
    attach_split(root,six,json.loads((root/'up.json').read_text()))
    release('S-downstream', six, score='正式分待核')
    six['judges'][0] = 'C2'
    release('S-supplement-voter', six, '上游作者不能参与评分盲判')

    # 第二套表不沿用先前的冻结标识。联合风险时必须取两个封顶中的较低值。
    a, r = fixtures(root)
    paired = two_risks(root, r)
    release('M-OK', paired, score='25/25')
    x = deepcopy(paired)
    swap = x['boundaries']['groups'][0]['tests']['swap']
    swap.update(submission=x['multi_risk'][0]['submission'])
    release('M-conflicting-same-paper', x, '同卷同条件')
    x = deepcopy(paired)
    swap = x['boundaries']['groups'][0]['tests']['swap']
    swap.update(submission=x['multi_risk'][0]['submission'], hits=[C002, C001],
                expected_hits=[C001, C002], hit_quotes=deepcopy(x['multi_risk'][0]['hit_quotes']), final=0.5)
    release('M-consistent-same-paper', x)
    pilot_probes(root, paired, release)
    x = deepcopy(paired)
    x['checks'][C001]['negative'].update(hits=[C001], expected_hits=[C001], hit_quotes={C001: '乙为绿'}, final=0.6)
    release('B-cap-omission', x, '普通遗漏')
    x = deepcopy(paired)
    x.pop('multi_risk')
    release('M-absent', x, '未覆盖.*联合|互斥')
    x = deepcopy(paired)
    x['multi_risk'][0]['final'] = 0.6
    release('M-cap', x, '归一化或封顶错误')
    put(root / 'down.json', paired)
    impact('M-single', affected=([C002], 5))
    for i in (0, 1):
        a['sources'][f'S{i}']['url'] = f'synthetic:sample#page={i+1}'
    review_record(root, a)
    put(root / 'up.json', a)
    paired['upstream_sha256'] = sha(root / 'up.json')
    attach_split(root,paired,a,True)
    put(root / 'down.json', paired)
    impact('M-alias', affected=([C001, C002], 10))
    print(f'总计 {len(results)} 个探针，符合 {sum(results)}，差异 {results.count(False)}。')
    return int(not all(results))


if __name__ == '__main__':
    try:
        with TemporaryDirectory(prefix='bench-loop-check-') as tmp:
            result = run(Path(tmp))
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(2)
    sys.exit(result)
