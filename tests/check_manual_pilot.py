"""人工收卷、暂停、盲判及验收的本地合成用例。"""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, 'argv', [sys.argv[0]]):
    import bench_loop_checks as fx

from check_release import validate, freeze_id
from evidence_trace import digest, read
from fair_review import check_trial
from inspect_pilot import inspect
from judge_reliability import analyze
from pilot_manual import collect, intake


class ManualPilot(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        _, self.record = fx.fixtures(root)
        (root / 'question.txt').write_text(fx.Q, encoding='utf-8')
        (root / 'conditions.txt').write_text(self.record['conditions'], encoding='utf-8')
        fx.put(root / '可答性.json', self.record['pilot']['coverage'], False)
        self.args = dict(question=root/'question.txt', answer=root/'answer.md', rubric=root/'table.xlsx',
                         directory=root, task=fx.TASK, revision=self.record['revision'],
                         conditions_file=root/'conditions.txt', upstream=root/'up.json', split=root/'single-split.json')
        self.answers = [(letter, root/f'response-{i}.txt') for i, letter in enumerate('ABC', 1)]

    def submit(self, *rows, **changes):
        return collect(**{**self.args, **changes}, response=rows)

    def test_cli_wait_resume(self):
        args = [sys.executable, '-B', str(fx.down/'pilot_manual.py')]
        for key, val in self.args.items():
            if key not in ('question', 'answer', 'rubric', 'directory'):
                args.append('--' + key.replace('_', '-'))
            args.append(str(val))
        for count in range(4):
            extra = ['--response', *self.answers[count-1]] if count else []
            status = json.loads(subprocess.check_output(args+extra, text=True, cwd=self.root))
            self.assertEqual(status['received'], list('ABC'[:count]))
            self.assertEqual(status['ready'], count == 3)
            self.assertEqual('pilot' in status, count == 3)
        self.assertEqual(self.submit(*self.answers), status)
        self.assertEqual(len({t['run_id'] for t in status['pilot']['trials']}), 3)
        self.assertNotIn('draw', status['pilot'])

    def test_no_overwrite_or_partial_import(self):
        a,b,c = self.answers
        first = self.submit(c)
        for rows in [(('C', b[1]),), (a, ('B', a[1])), (a, ('D', b[1])), (('B', self.args['answer']),)]:
            with self.assertRaises(ValueError):
                self.submit(*rows)
        b[1].write_text('  \n ', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '空白'):
            self.submit(a, b)
        self.assertEqual(self.submit(), first)

    def test_changed_inputs(self):
        self.submit(*self.answers[:2])
        with self.assertRaisesRegex(ValueError, '版本'):
            self.submit(self.answers[2], revision='changed')
        with self.assertRaisesRegex(ValueError, '上游原题'):
            self.submit(question=self.args['conditions_file'])
        self.answers[0][1].write_text('篡改', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '摘要'):
            self.submit(self.answers[2])

    def bind_synthetic_votes(self):
        pilot = self.record['pilot']
        ready = self.submit(*self.answers)['pilot']
        old_trials = pilot['trials']
        pilot.pop('draw')
        pilot.update(ready)
        for old, trial in zip(old_trials, pilot['trials']):
            trial.update({k:v for k,v in old.items() if k not in {
                'model','run_id','solver','source','submission','api_call','environment_check','isolated'}})
            for ref in [trial['grade'], *trial['ballots'].values()]:
                path = self.root / ref['path']
                row = read(path)
                del row['draw_sha256']
                if 'model' in row:
                    row['model'] = trial['model']
                else:
                    row['context_id'] = '首轮-' + trial['model'] + '-' + row['judge']
                row.update(run_id=trial['run_id'], batch_sha256=pilot['batch']['sha256'])
                fx.put(path, row, False)
                ref['sha256'] = fx.sha(path)
        return pilot

    def validate(self, **opts):
        self.record['review']['trace_sha256'] = digest(self.record)
        with redirect_stdout(StringIO()):
            validate(self.record, self.args['answer'], self.args['rubric'], root=self.root, **opts)

    def test_focus_resume_collect_release_and_replay(self):
        import pilot_focus as focus
        pilot = self.bind_synthetic_votes()
        pilot.pop('crosscheck')
        folder = self.root / '重点复核'
        status = focus.prepare(self.record,self.root,folder)
        self.assertEqual((status['original_votes'],status['round']), (9,1))
        self.assertTrue(all(v['sample'] == 1 for v in status['papers'].values()))
        before = deepcopy([t['ballots'] for t in pilot['trials']])
        with self.assertRaises(ValueError):
            focus.combine(self.record,self.root,folder)
        shared = dict(scope='本次合成甲的颜色', source='E0', excerpt='甲为红')
        fx.put(folder/'facts.json',{'甲':shared},False)
        for t in pilot['trials']:
            path = folder/(t['run_id']+'.review.json')
            form = read(path)
            form.update(judge='judge1',focus_scan='已查三票误读、答卷新增说法及关联项',
                        focus_flags={fx.C001:'主动查证甲乙颜色的对应关系'})
            for k in ('dependency_check','question_check','answer_check','rubric_check','losses','fact_checks'):
                form[k] = deepcopy(t[k])
            for k in set(form['recheck'])|{fx.C001}:
                form['recheck'][k]=t['recheck'][k]
            item=form['fact_checks'][fx.C001][0]
            item.pop('source')
            item.pop('excerpt')
            item.update(fact='甲',scope=shared['scope'],application='本卷也是同一甲')
            fx.put(path,form,False)
        again = focus.prepare(self.record,self.root,folder)
        self.assertTrue(all(not v['remaining'] for v in again['papers'].values()))
        out=focus.combine(self.record,self.root,folder)
        self.assertEqual(out,focus.combine(self.record,self.root,folder))
        self.record=read(self.root/out['path'])
        pilot=self.record['pilot']
        self.assertEqual(before,[t['ballots'] for t in pilot['trials']])
        t=pilot['trials'][0]
        t['fact_checks'][fx.C001][0]['scope']='另一对象'
        with self.assertRaisesRegex(ValueError,'适用范围'):
            self.lock()
        t['fact_checks'][fx.C001][0]['scope']=shared['scope']
        removed=t['recheck'].pop(fx.C001)
        with self.assertRaisesRegex(ValueError,'漏核'):
            self.lock()
        t['recheck'][fx.C001]=removed
        self.assertEqual(set(pilot['crosscheck']), {fx.C001})
        self.assertEqual(pilot['crosscheck'][fx.C001]['shared_cause'], '')
        pilot['crosscheck']={}
        result=self.lock()
        self.assertEqual(set(result['signals']),{fx.C001})
        self.assertEqual(result['pilot_round'],1)
        from fair_review import crosscheck
        _,papers,_ = focus.plan(self.record,self.root)
        pairs = [(read(self.root/t['grade']['path']),papers[t['run_id']]['votes']) for t in pilot['trials']]
        with self.assertRaisesRegex(ValueError,'跨卷异常'):
            crosscheck(self.record,pairs,{})
        pilot['crosscheck'][fx.C001]=dict(signals=['all_fail'],flags=[],finding='三卷均未对应',
             decision='按证据确认失分',shared_cause='逐卷可查，非规则缺陷',outcome='confirmed')
        manifest=self.root/'focus-manifest.json'
        self.validate(write_manifest=manifest)
        self.validate(expect_freeze=freeze_id(self.record), manifest=manifest, expect_manifest=fx.sha(manifest))

    def test_focus_no_missing_votes_or_forged_resume(self):
        import pilot_focus as focus
        pilot = self.bind_synthetic_votes()
        t=pilot['trials'][0]
        sig,data,queue=focus.plan(self.record,self.root)
        pilot['focus']=dict(sig,round=2)
        with self.assertRaisesRegex(ValueError,'断点'):
            focus.plan(self.record,self.root)
        pilot['focus']=sig
        t['ballots'].pop('judge1')
        folder=self.root/'不得生成'
        with self.assertRaisesRegex(ValueError,'原票'):
            focus.prepare(self.record,self.root,folder)
        self.assertFalse(folder.exists())

    def test_focus_sample_disputes_and_unanimous_correction(self):
        import pilot_focus as focus
        from unanimous_review import verify_retests
        pilot = self.bind_synthetic_votes()
        batch,sig,data=focus.collect_votes(self.record,self.root)
        run=next(iter(data))
        v=data[run]['votes']
        k=fx.C001
        v[0]['hits'][k]='甲为蓝'
        selected=focus.select(self.record,sig,data,batch)[run]
        self.assertTrue({'cap','dispute'} <= set(selected[k]))
        self.assertEqual(sum('sample' in flags for flags in selected.values()),1)
        v[0]['hits'].clear()
        correction=dict(kind='misread',reviewer='独立终审',basis='原件颜色',rule_check='判据清楚',other_papers='其余卷无同误')
        owner=dict(corrections={k:correction})
        args=(self.root,owner,v,dict(verdicts={k:1},hits={}), '摘录',{k:{}},{})
        self.assertEqual(verify_retests(*args,pilot=True),set())
        with self.assertRaisesRegex(ValueError,'异例'):
            verify_retests(*args)
        correction['reviewer']=v[0]['judge']
        with self.assertRaisesRegex(ValueError,'独立复核人'):
            verify_retests(*args,pilot=True)

    def test_manual_release_and_replay(self):
        pilot = self.bind_synthetic_votes()
        with self.assertRaisesRegex(ValueError, '先用.*--lock'):
            inspect(self.record, self.root)
        self.lock()
        result = inspect(self.record, self.root)
        self.assertEqual(result['signals'][fx.C001], ['all_fail'])
        self.assertTrue(all(t['environment'] is None for t in result['trials']))
        plan = dict(self.record['judge_plan'], batch=pilot['batch'], trials=pilot['trials'])
        del plan['calibration']
        self.assertEqual(analyze(plan, self.root)['scope'], 'batch')
        manifest = self.root/'manual-manifest.json'
        self.validate(write_manifest=manifest)
        self.validate(expect_freeze=freeze_id(self.record), manifest=manifest, expect_manifest=fx.sha(manifest))
        pilot['trials'].pop()
        with self.assertRaisesRegex(ValueError, '三份'):
            analyze(plan, self.root)
        with self.assertRaisesRegex(ValueError, '3 份'):
            self.validate()

    def test_mixing_sources_and_missing_votes(self):
        pilot = self.bind_synthetic_votes()
        trial = pilot['trials'][0]
        trial['api_call'] = {}
        with self.assertRaisesRegex(ValueError, '收卷批次'):
            inspect(self.record, self.root)
        del trial['api_call']
        trial['ballots'].pop('judge1')
        with self.assertRaisesRegex(ValueError, '原票'):
            inspect(self.record, self.root)
        with self.assertRaisesRegex(ValueError, '判票'):
            self.validate()

    def early(self, *rows):
        return intake(self.args['question'], self.root, fx.TASK, self.args['conditions_file'], rows)

    def test_early_and_no_answer_leak(self):
        hidden = [self.root / name for name in ('answer.md', 'table.xlsx', '可答性.json', 'up.json')]
        for path in hidden:
            path.rename(path.with_suffix('.hidden'))
        self.assertIn('0/3', self.early()['prompt'])
        self.assertEqual(self.early(self.answers[2])['received'], ['C'])
        status = self.early(*self.answers[:2])
        self.assertTrue(status['complete'])
        self.assertFalse(status['ready'])
        self.assertNotIn('pilot', status)
        self.assertNotIn(self.answers[0][1].read_text(), str(status))
        for path in hidden:
            path.with_suffix('.hidden').rename(path)
        self.assertTrue(self.submit()['ready'])

    def test_new_question_requires_three_new_papers(self):
        old = self.submit(*self.answers)['pilot']
        self.args['question'].write_text(fx.Q + '请注明来源。', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '重新提交'):
            self.early(self.answers[0])
        notice = self.early()
        self.assertIn('请按新版原题重新提交三份试答（0/3）', notice['prompt'])
        self.assertIn('请注明来源。', notice['prompt'])
        self.assertEqual(notice['received'], [])
        self.assertTrue(notice['resubmit'])
        self.assertEqual(notice, self.early())
        with self.assertRaisesRegex(ValueError, '旧卷'):
            self.early(*self.answers)
        new = [(s, self.root / ('new-' + s)) for s in 'ABC']
        for s, path in new:
            path.write_text('新题回答' + s, encoding='utf-8')
        self.assertTrue(self.early(*new)['complete'])
        self.assertEqual(fx.sha(self.root / old['batch']['path']), old['batch']['sha256'])
        self.args['conditions_file'].write_text('新增可用资料', encoding='utf-8')
        self.assertEqual(self.early()['received'], [])
        with self.assertRaisesRegex(ValueError, '旧卷'):
            self.early(*new)

    def revise(self, version):
        """构造独立的合成试判文件，旧版判卷文件不得覆写。"""
        pilot = self.record['pilot']
        old = deepcopy(pilot)
        ready = self.submit(revision=version)['pilot']
        self.record['revision'] = version
        fx.attach_controls(self.root, self.record, False)
        pilot.pop('revision_check', None)
        pilot.update(ready)
        self.assertNotEqual(old['batch'], ready['batch'])
        for before, trial in zip(old['trials'], pilot['trials']):
            for key in ('model', 'run_id', 'submission'):
                self.assertEqual(trial[key], before[key])
            trial.update(deepcopy(before))
            for ref in [trial['grade'], *trial['ballots'].values()]:
                row = read(self.root / ref['path'])
                row['batch_sha256'] = ready['batch']['sha256']
                if row.get('blind'):
                    row['context_id'] = '-'.join((version, trial['model'], row['judge']))
                row['reasons'] = {key: f'合成复判 {version} {key}' for key in row['verdicts']}
                path = self.root / (version + '-' + ref['path'])
                fx.put(path, row, False)
                ref.update(path=path.name, sha256=fx.sha(path))
        return old

    def lock(self):
        return inspect(self.record, self.root, lock=True)

    def complete_comparison(self, result):
        self.assertTrue(result['comparison_pending'])
        comparison = result['revision_check']
        for slot, paper in comparison['papers'].items():
            for key, item in [('总分', paper['score']), *paper['rows'].items()]:
                item.update(conclusion=f'对照样表复核 {slot} {key} 的原句与判据', resolved=True)
                if 'basis' in item:
                    item['basis'] = '根据本轮样表记录核对'
        self.record['pilot']['revision_check'] = comparison
        return comparison

    def test_three_rounds_and_frozen_replay(self):
        pilot = self.bind_synthetic_votes()
        with self.assertRaisesRegex(ValueError, '前版九票'):
            self.submit(revision='v2')
        self.assertFalse(self.lock()['comparison_pending'])
        self.revise('v2')
        result = self.lock()
        with self.assertRaisesRegex(ValueError, '逐项对照'):
            self.submit(revision='v3')
        comparison = self.complete_comparison(result)
        row = comparison['papers']['A']['rows'].pop(fx.C001)
        with self.assertRaisesRegex(ValueError, '核结'):
            self.lock()
        comparison['papers']['A']['rows'][fx.C001] = row
        self.assertFalse(self.lock()['comparison_pending'])
        self.revise('v3')
        path = self.root / 'revision.json'
        fx.put(path, self.record)
        result = json.loads(subprocess.check_output([sys.executable, '-B', fx.down/'inspect_pilot.py',
                                                    path, '--lock'], text=True, cwd=self.root))
        self.assertEqual(result['revision_check']['before']['revision'], 'v2')
        self.complete_comparison(result)
        self.assertEqual(set(pilot['revision_check']['papers']['B']['rows']), set(self.record['checks']))
        manifest = self.root/'manual-revised.json'
        self.validate(write_manifest=manifest)
        self.assertEqual(self.submit(revision='v3')['pilot_round'],3)
        with self.assertRaisesRegex(ValueError,'最多三轮'):
            self.submit(revision='v4')
        self.args['question'].write_text('换题后仍能按旧清单回放', encoding='utf-8')
        self.assertTrue(self.early()['resubmit'])
        self.validate(expect_freeze=freeze_id(self.record), manifest=manifest, expect_manifest=fx.sha(manifest))
        self.assertEqual(self.early()['received'], [])

    def test_reject_missing_comparison_on_release(self):
        self.bind_synthetic_votes()
        self.lock()
        self.revise('v2')
        with self.assertRaisesRegex(ValueError, 'revision_check'):
            self.validate()

    def test_reject_old_or_relabelled_ballots(self):
        pilot = self.bind_synthetic_votes()
        self.lock()
        prior = self.revise('v2')
        refs = pilot['trials'][0]['ballots']
        good = refs['judge1']
        refs['judge1'] = prior['trials'][0]['ballots']['judge1']
        with self.assertRaisesRegex(ValueError, '卷次'):
            self.lock()
        refs['judge1'] = good
        path = self.root / good['path']
        vote = read(path)
        vote.pop('context_id')
        fx.put(path, vote, False)
        good['sha256'] = fx.sha(path)
        with self.assertRaisesRegex(ValueError, 'context_id'):
            self.lock()
        vote['context_id'] = read(self.root / refs['judge2']['path'])['context_id']
        fx.put(path, vote, False)
        good['sha256'] = fx.sha(path)
        with self.assertRaisesRegex(ValueError, 'context_id'):
            self.lock()

    def test_reject_replaced_papers_and_history(self):
        pilot = self.bind_synthetic_votes()
        self.lock()
        self.revise('v2')
        trials = pilot['trials']
        trials[0]['submission'], trials[1]['submission'] = trials[1]['submission'], trials[0]['submission']
        with self.assertRaisesRegex(ValueError, '原卷'):
            self.lock()
        trials.reverse()
        trials[2]['submission'], trials[1]['submission'] = trials[1]['submission'], trials[2]['submission']
        batch = read(self.root / pilot['batch']['path'])
        (self.root / batch['previous']['path']).write_text('{}')
        with self.assertRaisesRegex(ValueError, '前版锁票'):
            self.lock()

    def test_old_partial_allows_completion_after_draft_update(self):
        self.submit(self.answers[1])
        self.early(self.answers[2], self.answers[0])
        self.assertTrue(self.submit(revision='different-before-judging')['ready'])

    def test_old_format_cannot_skip_new_question_prompt(self):
        batch = dict(schema='manual-pilot-v1', task_id=fx.TASK, revision='v1',
                     question_sha256='9' * 64, conditions_sha256='0' * 64, entries={})
        for i, (slot, path) in enumerate(self.answers):
            batch['entries'][slot] = dict(run_id=str(i) * 32,
                                          submission=dict(path=path.name, sha256=fx.sha(path)))
        fx.put(self.root / '人工收卷.json', batch, False)
        with self.assertRaisesRegex(ValueError, '重新提交'):
            self.early(*self.answers)
        self.assertIn('重新提交三份试答（0/3）', self.early()['prompt'])
        with self.assertRaisesRegex(ValueError, '旧卷'):
            self.early(self.answers[0])
        self.assertEqual(self.early()['received'], [])

    def test_locks_match_workbook_and_contexts(self):
        pilot = self.bind_synthetic_votes()
        weights = self.record['judge_plan']['weights']
        weights[fx.C001] -= 1
        with self.assertRaisesRegex(ValueError, '实际评分表'):
            self.lock()
        weights[fx.C001] += 1
        ref = pilot['trials'][0]['ballots']['judge1']
        vote = read(self.root / ref['path'])
        vote.pop('context_id')
        fx.put(self.root / ref['path'], vote, False)
        ref['sha256'] = fx.sha(self.root / ref['path'])
        with self.assertRaisesRegex(ValueError, 'context_id'):
            self.lock()

    def test_answer_and_workbook_edits_keep_original_submissions(self):
        pilot = self.bind_synthetic_votes()
        self.lock()
        up = read(self.args['upstream'])
        up['revision'] = 'answer-v2'
        self.args['answer'] = self.root / 'answer-revised.md'
        self.args['answer'].write_text(f'# 题目\n{fx.Q}\n# 标准答案\n甲为红。乙为绿。\n', encoding='utf-8')
        up['review'].update(sha256=fx.sha(self.args['answer']), evidence='revised-review.json')
        fx.review_record(self.root, up)
        self.args['upstream'] = self.root / 'revised-up.json'
        fx.put(self.args['upstream'], up)
        with self.assertRaisesRegex(ValueError, '上游核验版本'):
            self.submit()
        self.record['upstream_review']=self.args['upstream'].name
        fx.attach_split(self.root,self.record,up,answer=self.args['answer'].name)
        with self.assertRaisesRegex(ValueError, '须用新评分版本'):
            self.submit()
        revised = self.submit(revision='修订答案')['pilot']
        self.assertEqual([t['submission'] for t in pilot['trials']], [t['submission'] for t in revised['trials']])
        self.record['review']['answer_sha256'] = fx.sha(self.args['answer'])
        self.revise('修订答案')
        self.complete_comparison(self.lock())
        self.lock()
        from openpyxl import load_workbook
        book = load_workbook(self.args['rubric'], rich_text=True)
        book[fx.TASK]['B9'] = '分别提取甲和乙的颜色。'
        self.args['rubric'] = self.root / 'table-revised.xlsx'
        fx.save_fixture(book, self.args['rubric'])
        book.close()
        self.record['review']['rubric_sha256'] = fx.sha(self.args['rubric'])
        self.revise('修订评分表')
        self.complete_comparison(self.lock())
        self.assertFalse(self.lock()['comparison_pending'])
        self.assertEqual(self.early()['received'], list('ABC'))

    def test_original_trace_survives_rescoring(self):
        pilot = self.bind_synthetic_votes()
        trial = pilot['trials'][0]
        trial['trace'] = fx.trace_artifact(self.root, self.record, 'A-trace.json', trial['run_id'],
                                           trial['submission']['sha256'], False)
        for ref in [trial['grade'], *trial['ballots'].values()]:
            path = self.root / ref['path']
            row = read(path)
            row['verdicts'][fx.C002] = 0
            row.pop('pending_reason')
            if 'total' in row:
                row.update(raw=3, final=3/row['total'])
            fx.put(path, row, False)
            ref['sha256'] = fx.sha(path)
        trial['losses'][fx.C002] = dict(cause='B', evidence='完整空调用表', reason='模拟未调用')
        pilot['crosscheck'][fx.C001]['signals'].append('multiple')
        pilot['crosscheck'][fx.C002]['signals'].append('multiple')
        self.lock()
        self.revise('v2')
        self.complete_comparison(self.lock())
        self.validate()

    def test_missing_log_is_not_evidence_of_tool_failure(self):
        loss = dict(cause='G', scope='local', event='error', impact='无法打开', evidence='无日志', reason='猜测')
        with self.assertRaisesRegex(ValueError, '回执'):
            check_trial(dict(losses={'x':loss}, environment_check='未附日志'),
                        dict(verdicts={'x':0}, hits={}), '合成卷', None)


if __name__ == '__main__':
    unittest.main()
