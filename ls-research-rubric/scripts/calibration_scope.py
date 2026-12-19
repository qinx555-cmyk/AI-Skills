"""按工作簿差异及考点关系汇总复查范围。只读，不签发验收结论。"""
import argparse
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import re

from openpyxl import load_workbook

from blind_review import substantive
import focused_review as focus
import calibration_decisions as decisions
from evidence_trace import canonical, read
from review_checks import require, attachment
from grading_boundaries import paper


def snapshot(book):
    home, page = book.worksheets
    weights = {name: value for name, _, value in home.iter_rows(
        min_row=20, max_row=31, max_col=3, values_only=True)}
    limits = {name: value for name, _, value in home.iter_rows(
        min_row=36, max_col=3, values_only=True) if name}
    return {row[0].value: canonical([page['B3'].value, weights.get(row[1].value), limits.get(row[8].value),
                                    [cell.value for cell in row],
                                    [c.hyperlink.target if c.hyperlink else None for c in row]])
            for row in page.iter_rows(min_row=12, max_col=9) if row[0].value}


def draft(book):
    before = snapshot(book)
    return dict(baseline=before, scan=dict.fromkeys(before, ''), links=[], findings={},
                rechecks={}, panels=[])


def neighborhood(record, ids, links):
    """同一判据主张自动关联。人工补充其他实际联动，不按模块或同一篇文献扩张。"""
    by_claim = defaultdict(set)
    for rid in ids:
        row = record['checks'][rid].get('links', {})
        for col in 'DE':
            for part in row.get(col, []):
                for cid in part['claim_ids']:
                    by_claim[cid].add(rid)
    graph = {k: {k} for k in ids}
    for peers in by_claim.values():
        for k in peers:
            graph[k].update(peers)
    require(isinstance(links, list), '缺人工关联清单')
    for link in links:
        a, b = link['ids']
        require(a in graph and b in graph and a != b and substantive(link.get('reason')),
                '关联考点或理由无效')
        graph[a].add(b)
        graph[b].add(a)
    return graph


def expand(graph, targets):
    require(targets and set(targets) <= graph.keys(), '局部复查缺有效目标')
    nearby = set().union(*(graph[k] for k in targets))
    return [k for k in graph if k in nearby]


def stage_hash(record):
    """锁定局部判票及实测内容，不含稍后生成的整卷票、试答和终审。"""
    cases = {}

    def collect(value, path):
        if isinstance(value, dict):
            if 'scope' in value and 'submission' in value:
                cases[path] = value
            else:
                for k, v in value.items():
                    collect(v, path + (k,))
        elif isinstance(value, list):
            for i, v in enumerate(value):
                collect(v, path + (str(i),))

    for key in ('checks', 'fairness', 'hazards', 'reasoning', 'boundaries', 'exclusive_risks'):
        collect(record.get(key), (key,))
    return canonical([record['judge_plan']['stages'], sorted(cases.items())])


def scope_hash(record, current, ids):
    # 不含无关行、票据、结果及文件排版。局部判据、来源、工具条件变化时旧票失效。
    fields = ('links', 'fact_relations', 'task_basis', 'required_skills', 'source', 'target')
    return canonical([record['task_id'], record.get('conditions'),
                      [[k, current[k], {f: record['checks'][k].get(f) for f in fields}] for k in ids]])


def worklist(record, current, risks=()):
    stages = record['judge_plan']['stages']
    prior, scan = stages['baseline'], stages['scan']
    require(isinstance(prior, dict) and prior and all(re.fullmatch('[a-f0-9]{64}', h)
            for h in prior.values()), '缺集中找错前的逐行摘要')
    require(isinstance(scan, dict) and isinstance(stages['findings'], dict), '缺初查或统一修订记录')
    graph = neighborhood(record, current, stages['links'])
    rows = prior.keys() | current.keys()
    changed = {k for k in rows if prior.get(k) != current.get(k)}
    problems = []
    if not substantive(record.get('conditions')):
        problems.append('补齐已确定的统一作答条件 conditions')
    unchecked = [k for k in sorted(rows) if not substantive(scan.get(k))]
    if unchecked or scan.keys() - rows:
        problems.append('初查缺失或多余 ' + str(unchecked + sorted(scan.keys() - rows)))
    targets = set()
    for key, issue in stages['findings'].items():
        ids = issue['targets']
        if (not key.strip() or not isinstance(ids, list) or not set(ids) <= rows
                or not (current.keys() & set(ids)) or len(ids) != len(set(ids))
                or not all(substantive(issue.get(f)) for f in ('problem', 'fix'))):
            problems.append('问题、修订或存续目标不完整 ' + key)
            continue
        targets.update(ids)
    if changed - targets:
        problems.append('改动未并入问题清单 ' + str(sorted(changed - targets)))
    affected_ids = (targets | changed) & current.keys()
    affected = expand(graph, affected_ids) if affected_ids else []
    results = stages['rechecks']
    require(isinstance(results, dict), '缺局部复查记录')
    for k in affected:
        if not all(substantive(results.get(k, {}).get(f)) for f in ('failure','neighbor','variant')):
            problems.append(k + ' 缺原失败、相邻正确或新变体复查凭据')
    if results.keys() - set(affected):
        problems.append('复查范围外项目请先登记关联或问题 ' + str(sorted(results.keys() - set(affected))))
    scopes = {k: expand(graph, [k]) for k in current}
    extra = {}
    if decisions.enabled(record):
        extra.update(calibration_round=decisions.round_number(record), max_rounds=decisions.MAX_ROUNDS)
    if focus.enabled(record):
        try:
            extra['votes_required'] = focus.counts(record, risks)
        except (ValueError, KeyError, TypeError) as exc:
            problems.append(str(exc))
    return dict(**extra, changed=sorted(changed), recheck=affected, scopes=scopes,
                local_hashes={k: scope_hash(record, current, scope) for k, scope in scopes.items()},
                problems=problems)


def preflight(record, schedule, root=None, current=None):
    """集中列出逐项案例和局部组的缺口，避免到整卷校准后才发现漏项。"""
    errors = list(schedule['problems'])
    if record.get('issues'):
        errors.append('仍有未解决问题')
    if decisions.enabled(record):
        try:
            decisions.validate(record, local_only=True)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            errors.append('校准裁决 ' + str(exc))
    controls = record['fairness']['rows']
    for rid, row in record['checks'].items():
        cases = [('negative', row.get('negative'))]
        if 'required_skills' in row:
            cases.append(('missing', row.get('missing')))
        if 'links' in row:
            cases.append(('wrong', controls.get(rid, {}).get('wrong')))
        for name, case in cases:
            try:
                ids = verify_scope(case, {rid}, schedule['scopes'])
                bits = case['actual']
                reviewed = name != 'missing' and decisions.verified(record, case, ids)
                require(isinstance(bits, str) and len(bits) == len(ids) and (reviewed or bits == case['expected'])
                        and bits[ids.index(rid)] == ('?' if name == 'missing' else '0'),
                        '目标未检出或预期与实判不符')
                require(substantive(case['evidence']) and substantive(case['edit']), '缺实测凭据')
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                errors.append(f'{rid} {name} {exc}')
    panels = record['judge_plan']['stages']['panels']
    focused = focus.enabled(record)
    import calibration_bundles as bundles
    if bundles.active(record):
        try:
            require(root is not None and current, '组合卷预检须核工作簿与原票')
            bundles.inspect_packets(record, root, current, schedule)
        except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
            errors.append('第②步组合校准 ' + str(exc))
    required = {tuple(schedule['scopes'][k]) for k in controls}
    if focused:
        try:
            if 'votes_required' not in schedule:
                return errors or ['缺逐项审阅级别']
            for k, case in focus.cases(record):
                verify_scope(case, {k}, schedule['scopes'])
            groups = focus.grouped(record, schedule['votes_required'])
            required = set(groups)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return errors + ['局部复查材料不齐 ' + str(exc)]
    for group in panels:
        scope = tuple(group['scope'])
        if scope not in required:
            errors.append('局部组重复或范围有误 ' + str(scope))
        required.discard(scope)
        if focused and scope in groups:
            trials = group.get('trials', [])
            limits = [n for _, n in groups[scope].values()]
            judges = set(record['judges'])
            if (not group.get('calibration') or len(trials) != len(limits)
                    or any(len(t.get('ballots', {})) not in (1, 3) or not set(t['ballots']) <= judges
                           or (t.get('disputes') and len(t['ballots']) != 3) for t in trials)
                    or sum(len(t['ballots']) == 3 for t in trials) < limits.count(3)):
                errors.append('局部校准缺预设或单审、三审票数不足 ' + str(scope))
            elif root is not None:
                remaining = dict(groups[scope])
                try:
                    for trial in trials:
                        path = attachment(root, trial['submission'], '局部校准卷')
                        body = paper(dict(submission=path.read_text(encoding='utf-8-sig')))
                        require(body in remaining, '局部卷重复或与预设正文不符')
                        _, need = remaining.pop(body)
                        require(len(trial['ballots']) >= need, '重点卷须三位独立判卷人')
                except (OSError, KeyError, ValueError, TypeError) as exc:
                    errors.append('局部校准卷 ' + str(scope) + ' ' + str(exc))
            continue
        if not group.get('calibration') or not group.get('trials') or any(
                set(t.get('ballots', {})) != set(record['judges']) or len(t['ballots']) != 3
                for t in group['trials']):
            errors.append('缺局部预设或三票 ' + str(scope))
    errors.extend('缺局部组 ' + str(scope) for scope in sorted(required))
    return errors


def verify_scope(case, targets, scopes):
    ids = case.get('scope')
    require(scopes and targets and set(targets) <= scopes.keys(), '局部判定须有分阶段记录和直接目标')
    required = set().union(*(scopes[k] for k in targets))
    require(isinstance(ids, list) and ids == [k for k in scopes if k in required],
            '局部范围须按表序覆盖目标和关联项 ' + str(sorted(required)))
    require(case['final'] is None, '局部复查不得填写整卷分数')
    return ids


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ready', action='store_true', help='末轮前集中核查案例和局部组，齐备时给出摘要')
    parser.add_argument('record', type=Path)
    parser.add_argument('workbook', type=Path)
    args = parser.parse_args()
    try:
        data = read(args.record)
        with closing(load_workbook(args.workbook)) as book:
            risks = [k for k, flags in focus.seed(book)['priority'].items() if flags]
            current = snapshot(book)
            result = worklist(data, current, risks)
        import calibration_bundles as bundles
        if bundles.active(data) and 'votes_required' in result:
            try:
                result['bundle_plan'] = bundles.inventory(data, result)['summary']
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                result['problems'].append('组合候选清单仍待补齐 ' + str(exc))
        if args.ready:
            result['problems'] = preflight(data, result, args.record.parent, current)
            if not result['problems']:
                result['stages_sha256'] = stage_hash(data)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result['problems']:
            raise SystemExit(1)
    except (LookupError, OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
