"""只在临时目录逐轮运行真实验收命令。所有判据、凭据与复核人均为合成测试数据。"""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, 'argv', [sys.argv[0]]):
    import bench_loop_checks as fx
import pilot_api
import check_question_review as qtests
import loop_guard as loop


def write(path, record):
    fx.put(path, record, seal=False)


def complete(form_path, reviewer, *, mutate=None, nonce='A'):
    form = loop.read(form_path)
    for key, review in form['rechecks'].items():
        review.update(cause='甲乙属性混淆', fix='按原表逐行对照', reviewer=reviewer)
        path = form_path.parent / review['evidence']['path']
        receipt = loop.read(path)
        receipt.update(reviewer=reviewer, approved=True)
        for kind, item in receipt['tests'].items():
            if kind != 'original':
                item['input'] = f'{nonce} {key} {kind} 改用两行颜色'
            item.update(expected='甲红乙绿', actual='甲红乙绿', basis='测试原表行1、2及逐项原判', passed=True)
        if mutate:
            mutate(receipt)
        write(path, receipt)
        review['evidence']['sha256'] = fx.sha(path)
    write(form_path, form)
    return form


class LoopTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix='bench-regression-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a, self.r = fx.fixtures(self.root)
        self.up = self.root/'up.json'
        self.down = self.root/'down.json'
        self.manifest = self.root/'frozen.json'

    def cli(self, script, *args, fail=None):
        cp = subprocess.run([sys.executable, '-B', script, *args], cwd=self.root,
                            text=True, capture_output=True, timeout=30)
        self.assertNotIn('Traceback', cp.stderr)
        self.assertEqual(cp.returncode, int(bool(fail)), cp.stderr + cp.stdout)
        if fail:
            self.assertRegex(cp.stderr, fail)
        return cp.stdout

    def manage(self, action, *args, task=fx.TASK, stage='answer', fail=None):
        return self.cli(fx.skills/'loop_guard.py', action, self.root, stage, task, *args, fail=fail)

    def answer(self, fail=None):
        fx.put(self.up, self.a)
        return self.cli(fx.up/'check_answer.py', self.up, 'answer.md', fail=fail)

    def release(self, fail=None, flags=None):
        fx.put(self.down, self.r)
        out = self.cli(fx.down/'check_release.py', self.down, 'answer.md', 'table.xlsx',
                       *(flags or ['--write-manifest', self.manifest]), fail=fail)
        if fail:
            self.assertFalse(self.manifest.exists())
        return out

    def form(self, stage='answer'):
        return max(self.root.glob(f'regression-{stage}-*.json'), key=lambda p:p.stat().st_mtime_ns)

    def test_clear_or_edit_issues_does_not_clear_history(self):
        self.answer()
        self.a['issues'] = ['遗漏甲组', '乙组误写为蓝色']
        self.answer('放行')
        self.a['issues'] = []
        self.answer('自动继承 2 项')
        path = self.form()
        data = loop.read(path)
        self.assertEqual(len(data['rechecks']), 2)
        broken = loop.read(path)
        broken['rechecks'].popitem()
        write(path, broken)
        self.answer('逐项复验')
        write(path, data)
        complete(path, 'up-review')
        self.answer()
        self.answer()  # 同一审批只读重放
        self.a['revision'] = 'synthetic-2'
        fx.review_record(self.root, self.a)
        self.answer('自动继承 2 项')
        current = self.form()
        self.assertNotEqual(path, current)
        complete(current, 'up-review')
        self.answer('未见变体已用过')
        complete(current, 'up-review', nonce='B', mutate=lambda r:
                 r['tests']['original'].update(expected='改写的预期', actual='改写的预期'))
        self.answer('原预期被替换')
        complete(current, 'up-review', nonce='B')
        self.answer()
        self.a['issues'] = ['乙组误写为蓝色']
        self.answer('放行')
        self.a['issues'] = []
        self.answer('自动继承 2 项')
        self.assertNotEqual(current, self.form())

    def test_declared_defect_requires_three_real_checks(self):
        self.manage('report', '--revision', 'v1', '--reason', '首次审查发现对象属性错配')
        self.answer('自动继承')
        path = self.form()
        self.answer('缺原因')
        complete(path, 'draft')
        self.answer('独立审核者')
        complete(path, 'up-review', mutate=lambda r: r['tests']['original'].update(passed='true'))
        self.answer('未通过')
        complete(path, 'up-review', mutate=lambda r: r['tests'].pop('unseen'))
        self.answer('未见变体')
        # 清除故障注入后用初始复验模板重建附件，不能换掉原缺陷。
        form = loop.read(path)
        path.unlink()
        for item in form['rechecks'].values():
            (path.parent/item['evidence']['path']).unlink()
        self.answer('自动继承')
        complete(path, 'up-review', mutate=lambda r: r['tests']['original'].update(input='改成另一个例子'))
        self.answer('原失败情形')
        complete(path, 'up-review', mutate=lambda r: r.update(context={}))
        self.answer('凭据与本轮')
        data = complete(path, 'up-review')
        key = next(iter(data['rechecks']))
        evidence = data['rechecks'][key]['evidence']
        with (self.root/evidence['path']).open('ab') as f:
            f.write(b' ')
        self.answer('摘要不符')

    def test_failed_recheck_becomes_mandatory_even_if_original_is_now_correct(self):
        self.manage('report', '--revision', 'v1', '--reason', '对象错配')
        self.answer('自动继承')
        old = self.form()
        complete(old, 'up-review', mutate=lambda r: r['tests']['neighbor'].update(
            actual='甲红乙黄', passed=False))
        self.answer('预期不符')
        complete(old, 'up-review')
        self.answer('自动继承 2 项')
        new = self.form()
        self.assertNotEqual(old, new)
        def change_target(r):
            if 'neighbor' in r['tests']['original']['input']:
                r['tests']['original'].update(actual='甲红乙黄', expected='甲红乙黄')
        complete(new, 'up-review', mutate=change_target, nonce='B')
        self.answer('原预期被替换')
        complete(new, 'up-review', nonce='C')
        self.answer()

    def test_incomplete_first_item_does_not_hide_later_failures(self):
        self.manage('report', '--revision', 'v1', '--reason', '缺第一项')
        self.manage('report', '--revision', 'v1', '--reason', '第二项错配',
                    '--input', '原表甲乙两项', '--expected', '甲红乙绿')
        self.answer('自动继承 2 项')
        path = self.form()
        form = complete(path, 'up-review', mutate=lambda r:
                        r['tests']['neighbor'].update(actual='异常', passed=False))
        next(iter(form['rechecks'].values()))['fix'] = ''
        write(path, form)
        self.answer('缺原因')
        self.answer('自动继承 3 项')
        complete(self.form(), 'up-review', nonce='B')
        self.answer()

    def test_version_folder_change_same_project_and_task(self):
        # 仅重定位项目根，台账、文件和跨目录检查都走真实实现。
        workspace = self.root/'workspace'
        with patch.object(loop, 'PROJECT', workspace/'bench-workflows'):
            for v in ('v1', 'v2'):
                (workspace/v).mkdir(parents=True)
            def gate(v, issues):
                return loop.Gate(workspace/v, 'question', fx.TASK, v, [], {'issues':issues}, ['R'], '原问')
            with self.assertRaisesRegex(ValueError, '退回'):
                gate('v1', ['附加条件错误']).approve()
            with self.assertRaisesRegex(ValueError, '自动继承'):
                gate('v2', []).approve()
            path = next((workspace/'v2').glob('regression-*.json'))
            complete(path, 'R')
            gate('v2', []).approve()
            loop.check_upstream(workspace/'v1', dict(task_id=fx.TASK, question='原问'))
            with self.assertRaisesRegex(ValueError, '题面变动'):
                loop.check_upstream(workspace/'v1', dict(task_id=fx.TASK, question='题目已换'))
            path.unlink()
            with self.assertRaisesRegex(ValueError, '复验原件'):
                loop.check_upstream(workspace/'v1', dict(task_id=fx.TASK, question='原问'))

    def test_partial_review_still_preserves_other_reviewers_findings(self):
        q = qtests.TestQuestionReview()
        q.setUp()
        self.addCleanup(q.doCleanups)
        q.records['science']['issues'] = ['科学审查已确认的缺陷']
        q.save('science')
        (q.root/'science').rename(self.root/'science')
        self.cli(fx.up/'check_question.py', q.original, q.question, self.root,
                 '--task', fx.TASK, '--identity', q.root/'task_identity.json', '--author', 'maker',
                 fail='intent 审题原件不可用')
        cases = json.loads(self.manage('list', stage='question'))['defects']
        self.assertEqual(len(cases), 2)
        self.assertIn('科学审查已确认的缺陷', [item['failure'] for item in cases.values()])

    def test_review_status_and_interstage_handoff(self):
        q = qtests.TestQuestionReview()
        q.setUp()
        self.addCleanup(q.doCleanups)
        # 审题与制答沿用同一份原问、题面及题号登记。
        q.original.write_text(self.a['handoff']['original'], encoding='utf-8')
        q.question.write_text(fx.Q, encoding='utf-8')
        for role, item in q.records.items():
            item['original_sha256'] = fx.sha(q.original)
            item['question_sha256'] = fx.sha(q.question)
            if role == 'intent':
                for row, quote in zip(item['equivalence'], ('甲为红', '乙为绿')):
                    row.update(original_quote=quote, question_quote=quote, minimal_path='逐行抄录样表颜色',
                               reverse_reason='原问和改写题均只需将颜色对应到该对象')
            q.save(role)
            (q.root/role).rename(self.root/role)
        args = (fx.up/'check_question.py', q.original, q.question, self.root,
                '--task', fx.TASK, '--identity', q.root/'task_identity.json', '--author', 'maker')
        path = self.root/'science/review.json'
        data = loop.read(path)
        data['checks']['可比性']['status'] = '退回'
        write(path, data)
        self.cli(*args, fail='可比性')
        self.answer('question 有未复验')
        data['checks']['可比性']['status'] = '通过'
        write(path, data)
        self.cli(*args, fail='自动继承')
        complete(self.form('question'), 'test-science')
        self.cli(*args)
        self.answer()
        self.manage('report', '--revision', 'v2', '--reason', '答案遗漏关键条件')
        self.release('answer 有未复验')
        self.answer('自动继承')
        complete(self.form(), 'up-review')
        self.answer()
        self.release()
        self.assertIn('regression_sha256', loop.read(self.manifest))

    def test_unresolved_answer_prevents_pilot_before_tool_or_model_calls(self):
        self.manage('report', '--revision', 'v1', '--reason', '待修正答案')
        write(self.root/'可答性.json', {})
        with patch.object(pilot_api, 'search_provider', side_effect=AssertionError('不应读取工具')), \
             self.assertRaisesRegex(ValueError, 'answer 有未复验'):
            pilot_api.run(None, self.root, task=fx.TASK, revision='v1', question=fx.Q,
                          answer=self.root/'answer.md', rubric=self.root/'table.xlsx',
                          conditions='合成样例', max_tokens=512)
        self.answer('自动继承')
        complete(self.form(), 'up-review')
        self.answer()
        self.assertEqual(pilot_api.verified_needs(self.up, fx.TASK, fx.Q, self.root/'answer.md'),
                         self.a['requirements'])

    def test_validator_failure_blocks_manifest_and_replay_is_read_only(self):
        self.r['gold'] = '0?111'
        self.release('未通过')
        self.r['gold'] = '1?111'
        self.release('自动继承')
        complete(self.form('rubric'), 'final')
        self.release()
        manifest = loop.read(self.manifest)
        self.assertIn('regression_sha256', manifest)
        self.manage('report', '--revision', 'next', '--reason', '新修订发现另一风险', stage='rubric')
        self.release(flags=['--manifest', self.manifest, '--expect-manifest', fx.sha(self.manifest),
                            '--expect-freeze', manifest['freeze_id']])
        self.manifest = self.root/'next.json'
        self.release('自动继承 2 项')

    def test_trial_and_crosscheck_accumulate_and_route(self):
        pilot = self.r['pilot']
        pilot['issues'] = ['跨卷出现错误判定']
        pilot['trials'][0]['issues'] = [dict(stage='answer', reason='参考答案写错属性')]
        self.release('跨卷复核')
        pilot['issues'] = []
        pilot['trials'][0]['issues'] = []
        self.release('answer 有未复验')
        self.answer('自动继承 1 项')
        complete(self.form(), 'up-review')
        self.answer()
        self.release('自动继承 2 项')
        complete(self.form('rubric'), 'final')
        self.release()

    def test_promote_only_general_rule(self):
        self.manage('report', '--revision', 'v1', '--reason', '私有案例甲乙颠倒')
        self.assertFalse(json.loads(self.manage('list', task=fx.OTHER_TASK))['defects'])
        self.answer('自动继承')
        f = complete(self.form(), 'up-review')
        self.answer()
        key = next(iter(f['defects']))
        self.manage('promote', '--id', key, '--rule', '检查对象和数值是否互换', '--reviewer', 'up-review')
        other = self.manage('list', task=fx.OTHER_TASK)
        self.assertNotIn('私有案例', other)
        self.assertIn('检查对象和数值是否互换', other)
        self.a['task_id'] = fx.OTHER_TASK
        self.a['task_identity'].update(serial='002', source='合成任务目录第2项')
        fx.review_record(self.root, self.a)
        self.answer('自动继承 1 项')

    def test_missing_database_fails_closed(self):
        self.manage('report', '--revision', 'v1', '--reason', '保留缺陷')
        loop.location(self.root).rename(self.root/'aside.sqlite3')
        self.answer('复验库缺失')


if __name__ == '__main__':
    unittest.main()
