"""三类合成边界记录，经真实 check_release.py 命令行验收。仅测程序，不代表模型盲判。

python3 -B tests/check_boundary_cases.py
python3 -B tests/check_boundary_cases.py --skills <变更前的规则根目录> --baseline
python3 -B tests/check_boundary_cases.py --audit-regressions --compare-with <12月14日规则根目录>
两次使用同一份测试生成器。旧版预期不读取新增的边界记录，新版须拒绝指定故障。
"""
import argparse
from copy import deepcopy
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook

# 两版始终用当前测试生成器。--skills 只选择实际运行的验收脚本。
with patch.object(sys, 'argv', [sys.argv[0]]):
    import bench_loop_checks as fx


def decision(edit, answer, passed):
    bits = '11111' if passed else '01111'
    return dict(edit=edit, evidence=answer, submission=answer, actual=bits, expected=bits,
                hits=[], expected_hits=[], final=1 if passed else 6 / 11)


def make_paths(root, unknown):
    """沿用原表五个考点的分值，改写颜色题及对应证据，保留合成试答标识。"""
    question = ('样表中甲计划测色，尚未披露实测颜色，乙为绿。仅据样表回答甲和乙的实测颜色，未披露时说明。'
                if unknown else '样表中甲为红，乙为绿。从甲和乙中任选至少一项，写明对象与颜色，资料编号可省略。')
    first = '甲未披露实测颜色' if unknown else '甲为红'
    answer = first + '，乙为绿。'
    with patch.object(fx, 'Q', question), patch.object(fx, 'A', answer):
        upstream, record = fx.fixtures(root)
        if unknown:
            path = root / 'S0.txt'
            fact = '甲计划测色，尚未披露实测颜色。'
            path.write_text(fact, encoding='utf-8')
            upstream['evidence']['E0'].update(excerpt=fact, fact=fact, sha256=fx.sha(path))
            upstream['claims']['C0']['quote'] = first
            upstream['handoff']['minimum_by_need']['Q0'] = first
            fx.review_record(root, upstream, challenge='区分甲的测色计划和乙的实测结果',
                             rebuttal='核实样表仅公布了乙的实测结果')
            fx.put(root / 'up.json', upstream)
            record['upstream_sha256'] = fx.sha(root / 'up.json')
            fx.attach_fulltext(root, record, upstream, fact)
        book = load_workbook(root / 'table.xlsx', rich_text=True)
        sheet = book[fx.TASK]
        links = record['checks'][fx.C001]['links']
        for col in ('D', 'G'):
            links[col][0]['fragment'] = first
        fails = (['未说明甲未披露实测颜色、只列计划或挪用他项颜色', '乙不为绿'] if unknown
                 else ['未正确写出甲为红', '未正确写出乙为绿'])
        for link, fragment in zip(links['E'], fails):
            link['fragment'] = fragment
        for col, joiner in zip('DEG', '且或，' if unknown else '或且，'):
            if col in ('D', 'E'):
                links[col][1]['join_before'] = joiner
            sheet[col + '12'] = joiner.join(row['fragment'] for row in links[col])
        fx.save_fixture(book, root / 'table.xlsx')
        book.close()
        record['review']['rubric_sha256'] = fx.sha(root / 'table.xlsx')
        fx.attach_pilot(root, record, 11)

    def route(i, minimum, missing, mismatch, extra):
        key = 'plan' if unknown else 'optional'
        tests = {op: decision(f'样表{i}-{op}', text, ok) for op, text, ok in [
            ('minimum', minimum, True), ('missing', missing, False),
            ('mismatch', mismatch, False), (key, extra, not unknown)]}
        for op, case in tests.items():
            positive = op in ('minimum', 'optional')
            if unknown:
                d = '11' if positive else '01'
            else:
                d = ('10', '01')[i] if positive else '00'
            case['matches'] = dict(D=d, E=d.translate(str.maketrans('10', '01')))
        if unknown:
            tests['missing']['change'] = dict(before=first + '，', after='')
            tests['mismatch']['change'] = dict(before=first, after='甲为绿')
            tests['plan']['change'] = dict(before=first, after='甲计划测色')
        else:
            tests['missing']['change'] = dict(before=minimum[1:], after='')
            tests['mismatch']['change'] = dict(before=minimum[-1], after=mismatch[-1])
            tests['optional']['edit'] = f'从“{minimum}（资料 S{i}）。”只删资料编号'
        return dict(id=fx.C001, kind='unknown' if unknown else 'choice',
                    pass_quote=links['D'][i]['fragment'], fail_quote=fails[i],
                    minimum=minimum, tests=tests)

    plan = record['boundaries']
    del plan['no_paths']
    if unknown:
        tests = plan['groups'][0]['tests']
        tests['swap']['submission'] = '甲为绿，乙未披露实测颜色。'
        tests['drop']['submission'] = first + '。'
        record['checks'][fx.C003]['negative']['submission'] = '它未披露实测颜色，它为绿。'
        record['checks'][fx.C004]['negative']['submission'] = answer + '（RGB）'
        record['checks'][fx.C005]['negative']['submission'] = first + '乙为绿'
        plan['paths'] = [route(0, answer, '乙为绿。', '甲为绿，乙为绿。', '甲计划测色，乙为绿。')]
    else:
        # 从“甲且乙”改成“甲或乙”后，单独答乙已经合格，不可沿用旧题反例。
        record['checks'][fx.C001]['negative'].update(edit='只写错值', submission='甲为蓝。')
        plan.update(groups=[], no_groups='只要求任选一个完整配对，不需逐对象交付',
                    paths=[route(0, '甲为红', '甲', '甲为绿', '甲为红。'),
                           route(1, '乙为绿', '乙', '乙为红', '乙为绿。')])
    record['review']['boundary_check'] = '逐条核对最低回答、缺答、错配与分支对照'
    fx.attach_split(root,record,upstream)
    return record


def audit_regressions(root, kind, record):
    if kind == '对象':
        for same_label in (True, False):
            bad = deepcopy(record)
            swap = bad['boundaries']['groups'][0]['tests']['swap']
            both = bad['multi_risk'][0]
            swap['submission'] = both['submission']
            if same_label:
                both['edit'] = swap['edit'] = '互换甲乙颜色'
                both['evidence'] = swap['evidence'] = both['submission']
            yield ('同卷风险冲突' if same_label else '同卷改名后风险冲突'), bad, '同卷同条件'
        bad = deepcopy(record)
        bad['boundaries']['groups'][0]['tests']['swap'].pop('submission')
        yield '缺原始答卷', bad, '整卷原文'
    if kind == '任选':
        bad = deepcopy(record)
        bad['checks'][fx.C001]['negative'].update(edit='沿用原题单独答乙的反例', submission='乙为绿。')
        yield '同卷在单项和任选组一正一负', bad, '同卷同条件'
        bad = deepcopy(record)
        paths = bad['boundaries']['paths']
        paths[1]['tests'] = deepcopy(paths[0]['tests'])
        for case in paths[1]['tests'].values():
            case['reuse'] = True
        yield '四卷复制其他路径并声明复用', bad, '最低合格卷与登记'
        bad = deepcopy(record)
        routes = bad['boundaries']['paths']
        copy = routes[1]['tests']['mismatch']
        copy['submission'] = routes[0]['tests']['mismatch']['submission']
        yield '错配卷实际使用另一分支', bad, '无法从本分支'
        bad = deepcopy(record)
        bad['boundaries']['paths'][1]['tests']['minimum']['matches']['E'] = '00'
        yield '未满足项命中被手填清零', bad, '未选分支'
        bad = deepcopy(record)
        bad['boundaries']['paths'][1]['tests']['minimum']['matches']['E'] = '11'
        yield '最简正确卷同时命中失败', bad, '不互斥'
        # 同步实际评分表、链接、凭据与试签，使拒绝确实来自条件核验。修改工作簿后不再复用原记录。
        bad = deepcopy(record)
        links = bad['checks'][fx.C001]['links']['E']
        links[1]['join_before'] = '或'
        book = load_workbook(root / 'table.xlsx', rich_text=True)
        book[fx.TASK]['E12'] = '或'.join(x['fragment'] for x in links)
        question = book[fx.TASK]['B3'].value
        fx.save_fixture(book, root / 'table.xlsx')
        book.close()
        bad['review']['rubric_sha256'] = fx.sha(root / 'table.xlsx')
        with patch.object(fx, 'Q', question):
            fx.attach_pilot(root, bad, 11)
        yield '可见得分与失分条件都用或', bad, '不互斥'
    if kind == '未知':
        bad = deepcopy(record)
        bad['boundaries']['paths'][0]['tests']['minimum']['matches']['E'] = '10'
        yield '正确说明未披露仍命中失败', bad, '不互斥'


def cases(root, kind, audit_only=False):
    if kind == '对象':
        _, base = fx.fixtures(root)
        record = fx.two_risks(root, base)
        yield '两对象分别计分', record, None
        yield from audit_regressions(root, kind, record)
        if audit_only:
            return
        bad = deepcopy(record)
        del bad['boundaries']['groups'][0]['cells']['乙']['颜色']
        yield '漏映射一格', bad, '逐格核对'
        for name in ('omit', 'swap', 'drop'):
            bad = deepcopy(record)
            del bad['boundaries']['groups'][0]['tests'][name]
            yield '漏测-' + name, bad, '缺漏格、交换、调序、别名或删行'
        # 同时改动预期、实判和总分，防止只靠两串判分相等或算术正确而蒙混过关。
        for label, op, bits, score, error in [
                ('漏一格又误扣表达', 'omit', '01011', 15 / 25, '连带失分'),
                ('交换只扣一边', 'swap', '01111', 20 / 25, '未检出直接错误'),
                ('删除乙却扣甲', 'drop', '01111', 20 / 25, '未检出直接错误')]:
            bad = deepcopy(record)
            bad['boundaries']['groups'][0]['tests'][op].update(
                actual=bits, expected=bits, final=score)
            yield label, bad, error
        return
    unknown = kind == '未知'
    record = make_paths(root, unknown)
    yield '有界未知' if unknown else '两条任选路径', record, None
    if audit_only:
        yield from audit_regressions(root, kind, record)
        return
    if not unknown:
        bad = deepcopy(record)
        bad['boundaries']['paths'].pop()
        yield '漏掉整个任选分支', bad, '任选分支未逐个试判'
    for i, route in enumerate(record['boundaries']['paths']):
        prefix = ('甲', '乙')[i]
        for op, test in route['tests'].items():
            bad = deepcopy(record)
            case = bad['boundaries']['paths'][i]['tests'][op]
            should_pass = test['actual'] == '11111'
            case.update(decision(test['edit'], test['evidence'], not should_pass))
            label = {'minimum': '误扣最低回答', 'optional': '误扣可选项',
                     'missing': '漏答却通过', 'plan': '仅列计划却通过',
                     'mismatch': '挪用他项却通过' if unknown else '错配却通过'}[op]
            yield prefix + label, bad, '连带失分|正确路径被扣分' if should_pass else '未检出直接错误'
        bad = deepcopy(record)
        del bad['boundaries']['paths'][i]['tests']['missing']
        yield prefix + '未测漏答', bad, '未完成最低答卷'
    yield from audit_regressions(root, kind, record)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--skills', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--audit-regressions', action='store_true', help='只用最新复查的新增反例及对应正例')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--baseline', action='store_true')
    mode.add_argument('--compare-with', type=Path, help='使用旧版根目录逐份比对完全相同的输入')
    args = parser.parse_args()
    checker = args.skills.resolve() / 'ls-research-rubric/scripts/check_release.py'
    failures = good = refused = missed = old_good = old_missed = 0
    for kind in ('对象', '任选', '未知'):
        with TemporaryDirectory(prefix='bench-boundary-') as tmp:
            root = Path(tmp)
            for label, record, error in cases(root, kind, args.audit_regressions):
                fx.put(root / 'down.json', record)
                if args.compare_with:
                    old = args.compare_with.resolve() / 'ls-research-rubric/scripts/check_release.py'
                    prior = subprocess.run([sys.executable, '-B', str(old), 'down.json', 'answer.md',
                                            'table.xlsx'], cwd=root, capture_output=True, text=True, timeout=60)
                    accepted_before = prior.returncode == 0 and '验收记录校验通过' in prior.stdout
                    if not accepted_before:
                        print('旧版结果与原预期不符', kind, label, prior.stderr[-160:])
                        failures += 1
                    old_good += int(accepted_before and not error)
                    old_missed += int(accepted_before and bool(error))
                with fx.probe_dir(root, bool(error)) as folder:
                    cp = subprocess.run([sys.executable, '-B', str(checker), 'down.json',
                                         'answer.md', 'table.xlsx'], cwd=folder,
                                        capture_output=True, text=True, timeout=60)
                accepted = cp.returncode == 0 and '验收记录校验通过' in cp.stdout
                rejected = cp.returncode == 1 and 'Traceback' not in cp.stderr and bool(
                    error and re.search(error, cp.stderr))
                ok = accepted if args.baseline or not error else rejected
                failures += not ok
                good += int(accepted and not error)
                refused += int(rejected)
                missed += int(accepted and bool(error))
                detail = '通过' if accepted else (cp.stderr.strip() or cp.stdout[-200:])
                print(kind, label, '符合预期' if ok else '差异', detail, flush=True)
    if args.compare_with:
        print(f'同一批输入旧版合格通过 {old_good}，故障放行 {old_missed}。')
    print(f'合格通过 {good}，故障拦截 {refused}，故障放行 {missed}，与本次预期不符 {failures}。')
    return int(bool(failures))


if __name__ == '__main__':
    sys.exit(main())
