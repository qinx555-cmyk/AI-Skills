"""精简流程合成测试。所有验收材料及台账均置于独立临时目录。"""
from contextlib import closing
from copy import deepcopy
import sys
from unittest import TestCase, main
from unittest.mock import patch

from openpyxl import load_workbook

with patch.object(sys, 'argv', [sys.argv[0]]):
    import bench_loop_checks as fx
    import check_calibration_scope as calibrated
    import check_fulltext_review as reading
    import check_manual_pilot as manual

from calibration_scope import stage_hash
from check_release import check_risk_cases
from delivery_checks import _check_receipts, source_basis
from evidence_trace import read
from focused_review import counts, seed
from judge_controls import verify_group
from judge_reliability import analyze
from pilot_history import checked_snapshot
from pilot_delta import validate as validate_delta


class Focus(TestCase):
    def fixture(self, typ):
        case = typ()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_long_reading(self):
        t = self.fixture(reading.FulltextTests)
        s = t.source
        s.update(reading_mode='focused', complete=False, scope_complete=True, kind='annual_report',
                 selection_basis='本期报表仅第二行有甲', counter_search='复核所有更正和其他色号',
                 counter_result='未找到本期改色记录',
                 sections=[dict(from_line=i, through_line=i, reviewed=(i==2), finding='核对表头所指批次',
                                locator='报表第' + str(i) + '行') for i in (1, 2)])
        t.seal()
        t.verify()
        for key, value in [('complete', True), ('counter_search', ''), ('kind', 'core_paper')]:
            old = s[key]
            s[key] = value
            t.seal()
            with self.assertRaises(ValueError):
                t.verify()
            s[key] = old
        for part in s['sections']:
            part['reviewed'] = not part['reviewed']
        t.seal()
        with self.assertRaisesRegex(ValueError, '补读'):
            t.verify()

    def test_local_single_and_escalation(self):
        t = self.fixture(calibrated.Staged)
        t.stage_votes()
        with closing(load_workbook(t.book)) as book:
            t.stages.update(seed(book))
        r = t.record
        self.assertEqual(counts(r)[fx.C001], 1)
        with self.assertRaisesRegex(ValueError, '风险'):
            counts(r, {fx.C001})
        with self.assertRaisesRegex(ValueError, 'decision'):
            counts(dict(r, task_id='S03-K01-T5-001'))
        group = t.stages['panels'][0]
        case = r['fairness']['rows'][fx.C001]['wrong']
        text = case['submission']
        weights = {k: t.plan['weights'][k] for k in group['scope']}
        trial = group['trials'][0]
        trial['ballots'] = dict(list(trial['ballots'].items())[:1])
        def check(limit):
            plan = dict(group, ai_judges=r['judges'], weights=weights, process=[], caps={})
            verify_group(r, t.root, t.up, plan, weights, {}, set(), {text: case}, {text}, None,
                         local_hash=t.todo['local_hashes'][fx.C001], limits={text: limit})
        check(1)
        with self.assertRaisesRegex(ValueError, '三份'):
            check(3)
        trial['disputes'] = {fx.C001: {}}
        with self.assertRaisesRegex(ValueError, '升级'):
            check(1)
        trial.pop('disputes')
        ref = next(iter(trial['ballots'].values()))
        vote = read(t.root / ref['path'])
        vote['verdicts'][fx.C001] = 1
        ref.update(t.attach('changed.json', vote))
        with self.assertRaisesRegex(ValueError, '升级'):
            check(1)

    def test_focused_freeze_and_replay(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from calibration_scope import worklist
        from check_release import validate, freeze_id
        from evidence_trace import digest
        t = self.fixture(calibrated.Staged)
        r = t.record
        with closing(load_workbook(t.book)) as book:
            t.stages.update(seed(book), findings={}, links=[], rechecks={})
        t.todo = worklist(r, t.current)
        t.stage_votes()
        t.stages['priority'][fx.C001].append('decision')
        r['review']['focus'] = {fx.C001: '复核原始颜色重点判据及合格对照'}
        for k in fx.RID[1:]:
            case = r['checks'][k]['negative']
            sub = t.root / (k + '.txt')
            sub.write_text(case['submission'], encoding='utf-8')
            sid, judge = k + '-local', r['judges'][0]
            ref = dict(path=sub.name, sha256=fx.sha(sub))
            pre = read(t.root/t.plan['calibration']['path'])
            pre.pop('stages_sha256')
            pre.update(scope=[k], rubric_sha256=t.todo['local_hashes'][k], cases={
                sid: dict(kind='negative', submission_sha256=ref['sha256'], verdicts={k: 0}, hits=[])})
            preset = t.attach(k + '-preset.json', pre)
            vote = {key: pre[key] for key in ('task_id', 'revision', 'rubric_sha256', 'conditions_sha256')}
            vote.update(calibration_sha256=preset['sha256'], judge=judge, blind=True, submission_id=sid,
                        submission_sha256=ref['sha256'], verdicts={k: 0}, hits={}, reasons={k:'合成反例验证缺失'})
            trial = dict(submission=ref, submission_id=sid, ballots={judge:t.attach(k + '-vote.json',vote)})
            t.stages['panels'].append(dict(scope=[k], calibration=preset, trials=[trial]))
        old = read(t.root/t.plan['calibration']['path'])
        old['stages_sha256'] = stage_hash(r)
        ref = t.plan['calibration'] = t.attach('full-final.json', old)
        for trial in t.plan['trials']:
            for j, ballot in trial['ballots'].items():
                vote = read(t.root/ballot['path'])
                vote['calibration_sha256'] = ref['sha256']
                trial['ballots'][j] = t.attach(ballot['path'],vote)
        r['ballot_sha256'] = {j:fx.sha(t.root/f) for j,f in r['ballots'].items()}
        r['review']['trace_sha256'] = digest(r)
        output = t.root/'focused-frozen.json'
        with redirect_stdout(StringIO()):
            validate(r,t.root/'answer.md',t.book,write_manifest=output)
            validate(r,t.root/'answer.md',t.book,expect_freeze=freeze_id(r),
                     manifest=output,expect_manifest=fx.sha(output))

    def test_three_risk_cases(self):
        t = self.fixture(calibrated.Staged)
        r = fx.two_risks(t.root, t.record)
        item = next(iter(r['hazards'].values()))
        rid = item['id']
        item.pop('positive')
        item.pop('append')
        with closing(load_workbook(t.book)) as book:
            rule = book.worksheets[1]['E12'].value
        def verify():
            check_risk_cases(item, r['checks'][rid], rule, read(t.root/'up.json')['claims'],
                             lambda *args: None, focused=True)
        verify()
        item['control']['risk_matches'] = '000'
        with self.assertRaisesRegex(ValueError, '例外'):
            verify()

    def test_reuse_source(self):
        t = self.fixture(calibrated.Staged)
        basis = source_basis(t.up, 'S0')
        one = dict(finding='表中甲的颜色为红', source_basis=basis, checked=t.up['sources']['S0']['accessed'],
                   evidence_ids=['E0'])
        prior = dict(reviewer='独立审阅者', issues=[], task_id=fx.TASK, source_checks={'S0': one})
        new = dict(source_checks={'S0':dict(one, reuse=t.attach('prior.json', prior), reuse_reason='核对同一份样表')})
        _check_receipts(new, t.up, {'S0': {'E0'}}, t.root)
        t.up['evidence']['E0']['excerpt'] = '表格数据变化'
        with self.assertRaisesRegex(ValueError, '原件或证据'):
            _check_receipts(new, t.up, {'S0': {'E0'}}, t.root)

    def prepare(self):
        t = self.fixture(manual.ManualPilot)
        t.bind_synthetic_votes()
        t.lock()
        return t

    def change(self, t, kind, revision):
        targets = [] if kind == 'layout' else [fx.C003]
        repair = dict(kind=kind, reviewer='独立复核人', approved=True, targets=targets,
                      reason='核对改动仅限表达行', evidence='对照两版单元格内容',
                      neighbor='核对邻近表达未受影响', equivalence='同义改写未变动原意')
        file = t.root / (revision + '-repair.json')
        fx.put(file, repair, False)
        path = t.args['rubric']
        with closing(load_workbook(path, rich_text=True)) as book:
            page = book.worksheets[1]
            if targets:
                page['D14'] = str(page['D14'].value) + '（同义表达）'
            else:
                page.row_dimensions[14].height = 100
            fx.save_fixture(book, path)
        pilot = t.record['pilot']
        old = deepcopy(pilot)
        ready = t.submit(revision=revision, repair=file)['pilot']
        t.record['revision'] = revision
        t.record['review']['rubric_sha256'] = fx.sha(path)
        fx.attach_controls(t.root, t.record, False)
        pilot.pop('revision_check', None)
        pilot.update(ready)
        for before, trial in zip(old['trials'], pilot['trials']):
            trial.update(deepcopy(before))
            if kind != 'local':
                trial['ballots'] = {}
            for ref in [trial['grade'], *trial['ballots'].values()]:
                item = read(t.root/ref['path'])
                item['batch_sha256'] = ready['batch']['sha256']
                if item.get('blind'):
                    item['context_id'] = revision + trial['model'] + item['judge']
                    for key in ('verdicts', 'hits', 'fact_quotes', 'reasons'):
                        item[key] = {k:v for k,v in item.get(key, {}).items() if k in targets}
                path = t.root / (revision + '-' + ref['path'])
                fx.put(path, item, False)
                ref.update(path=path.name, sha256=fx.sha(path))
        return pilot

    def test_local_then_layout(self):
        t = self.prepare()
        for i, kind in enumerate(('local', 'layout')):
            pilot = self.change(t, kind, 'edit' + str(i))
            from pilot_focus import plan as focus_plan
            signature, papers, selected = focus_plan(t.record,t.root)
            self.assertEqual(signature['round'],i+2)
            self.assertTrue(all(len(p['votes']) == 3 for p in papers.values()))
            if kind=='local':
                self.assertTrue(all('revised' in q[fx.C003] for q in selected.values()))
            result = t.lock()
            comparison = t.complete_comparison(result)
            self.assertEqual(list(comparison['papers']['A']['rows']), [fx.C003] if i == 0 else [])
            self.assertFalse(t.lock()['comparison_pending'])
            plan = dict(t.record['judge_plan'], batch=pilot['batch'], trials=pilot['trials'])
            del plan['calibration']
            stats = analyze(plan, t.root)
            self.assertEqual(stats['panel_status'], 'three_ballots_per_paper' if i == 0 else 'carried_forward')
            if i == 0:
                self.assertEqual(stats['local_targets'], [fx.C003])
                self.assertEqual(stats['strict_order']['denominator'], 0)

        with self.assertRaisesRegex(ValueError,'最多三轮'):
            self.change(t, 'layout', 'edit2')

    def test_layout_release_and_wording(self):
        t = self.prepare()
        self.change(t, 'layout', 'typeset')
        t.complete_comparison(t.lock())
        t.lock()
        t.validate()
        self.change(t, 'wording', 'synonym')
        t.complete_comparison(t.lock())
        self.assertFalse(t.lock()['comparison_pending'])

    def test_unchanged_calibration_reuse(self):
        t = self.prepare()
        with patch.object(fx, 'attach_controls'):
            self.change(t, 'layout', 'typeset')
        t.complete_comparison(t.lock())
        t.lock()
        t.validate()
        t.record['judge_plan']['trials'][0]['tampered'] = True
        with self.assertRaisesRegex(ValueError, '预设正反例'):
            t.validate()

    def test_reject_bad_scope(self):
        t = self.prepare()
        pilot = self.change(t, 'local', 'edit')
        batch = read(t.root/pilot['batch']['path'])
        old = checked_snapshot(t.root, batch['previous'])
        for change in ({'targets':[]}, {'targets':fx.RID}, {'kind':'layout'}, {'approved':False}):
            with self.assertRaises(ValueError):
                validate_delta(t.root, dict(batch,repair=dict(batch['repair'], **change)), old, t.record)
        trial = pilot['trials'][0]
        ref = next(iter(trial['ballots'].values()))
        item = read(t.root/ref['path'])
        item['verdicts'][fx.C001] = 1
        fx.put(t.root/ref['path'], item, False)
        ref.update(sha256=fx.sha(t.root/ref['path']))
        with self.assertRaisesRegex(ValueError, '批准范围'):
            t.lock()


if __name__ == '__main__':
    main()
