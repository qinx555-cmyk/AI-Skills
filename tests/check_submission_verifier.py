"""离线合成 1211 原判，按评分端真实签出的测试清单核对单卷。"""
from contextlib import redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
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
from check_release import validate as release

# 测试入口与被测脚本同名，按实际路径载入，兼容 unittest discover。
SCRIPT = fx.down / 'check_submission.py'
spec = spec_from_file_location('submission_verifier', SCRIPT)
checker = module_from_spec(spec)
spec.loader.exec_module(checker)


class CheckSubmission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory(prefix='bench-submissions-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        for group in ('calls', 'risks'):
            root = cls.root / group
            root.mkdir()
            _, record = fx.fixtures(root)
            if group == 'risks':
                record = fx.two_risks(root, record)
                fx.put(root / 'down.json', record)
            with redirect_stdout(StringIO()):
                release(record, root / 'answer.md', root / 'table.xlsx',
                        root=root, write_manifest=root / 'frozen.json')

    def sample(self, state=1):
        risks = state == 'risk'
        root = self.root / ('risks' if risks else 'calls')
        manifest = root / 'frozen.json'
        frozen = json.loads(manifest.read_text(encoding='utf-8'))
        self.frozen = frozen
        self.answer = root / 'paper.md'
        self.record = root / 'original.json'
        self.answer.write_text('甲为蓝，乙为黄。' if risks else '甲为红，乙为蓝。', encoding='utf-8')
        self.args = dict(record=self.record, answer=self.answer, workbook=root / 'table.xlsx',
                         review=root / 'down.json',
                         submission='007', manifest=manifest, expect_manifest=fx.sha(manifest),
                         expect_freeze=frozen['freeze_id'])
        self.grade = {k: frozen[k] for k in ('task_id', 'revision', 'freeze_id', 'rubric_sha256')}
        self.grade.update(submission_id='007', submission_sha256=fx.sha(self.answer),
                          verdicts=dict(zip(fx.RID, [0, 0 if risks else state, 1, 1, 1])), hits={},
                          raw=None, total=11, final=None)
        if risks:
            self.grade.update(hits={fx.C001: '甲为蓝', fx.C002: '乙为黄'}, raw=15, total=25, final=0.5)
        elif state != '?':
            trace = fx.trace_artifact(root, self.grade, 'events.json', 'run-007',
                                      self.grade['submission_sha256'], bool(state))
            self.grade.update(run_id=trace['run_id'], trace_sha256=trace['sha256'],
                              k_decisions=trace['decisions'], raw=3 + 3 * state,
                              final=round((3 + 3 * state) / 11, 4))
            self.args.update(trace=root / 'events.json', expect_trace=trace['sha256'])
        self.grade['fact_checks'], self.quotes = fx.sample_facts(self.answer.read_text(), risks)
        self.make_votes()
        self.save()

    def make_votes(self):
        self.grade['ballots'] = {}
        for n, judge in enumerate(self.frozen['ai_judges']):
            vote = {k: self.grade[k] for k in (
                'task_id', 'revision', 'freeze_id', 'rubric_sha256', 'submission_id',
                'submission_sha256', 'run_id', 'trace_sha256', 'verdicts', 'hits') if k in self.grade}
            vote.update(judge=judge, blind=True, fact_quotes=self.quotes,
                        reasons={rid: f'合成判票{n}逐项核实 {rid} 得 {bit}'
                                 for rid, bit in vote['verdicts'].items()})
            if '?' in vote['verdicts'].values():
                vote['pending_reason'] = '无该卷平台记录'
            path = self.record.parent / f'formal-vote-{n}.json'
            fx.put(path, vote, seal=False)
            self.grade['ballots'][judge] = dict(path=path.name, sha256=fx.sha(path))

    def revise_vote(self, index=0, **values):
        ref = self.grade['ballots'][self.frozen['ai_judges'][index]]
        path = self.record.parent / ref['path']
        vote = json.loads(path.read_text(encoding='utf-8'))
        vote.update(values)
        fx.put(path, vote, seal=False)
        ref['sha256'] = fx.sha(path)
        self.save()

    def save(self):
        fx.put(self.record, self.grade, seal=False)
        self.args['expect_record'] = fx.sha(self.record)

    def reject(self, message, **changes):
        with self.assertRaisesRegex(ValueError, message):
            checker.validate(**dict(self.args, **changes))

    def cli(self, code):
        argv = [sys.executable, '-B', str(SCRIPT), self.record, self.answer, self.args['workbook']]
        for key, value in self.args.items():
            if key not in ('record', 'answer', 'workbook'):
                argv.extend(['--' + key.replace('_', '-'), value])
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, code, proc.stderr + proc.stdout)
        self.assertNotIn('Traceback', proc.stderr)
        return proc.stderr if code == 1 else json.loads(proc.stdout)

    def test_unanimity_does_not_waive_fact_review(self):
        self.sample()
        self.reject('审核记录', review=None)
        self.grade.pop('fact_checks')
        self.save()
        self.reject('fact_checks')
        self.sample()
        self.revise_vote(fact_quotes={})
        self.reject('fact_quotes')

    def test_call_pass_and_failure(self):
        for state in (0, 1):
            self.sample(state)
            result = self.cli(0)
            self.assertEqual(result['status'], 'checked')
            self.assertEqual(result['blind_review'], 'verified')
            self.assertEqual(result['final'], (3 + 3 * state) / 11)
            self.reject('同卷轨迹', trace=None, expect_trace=None)
            self.grade['k_decisions'][fx.C002]['pass'] = not bool(state)
            self.save()
            self.reject('轨迹判定')

    def test_pending(self):
        self.sample('?')
        result = self.cli(2)
        self.assertEqual((result['status'], result['pending']), ('pending', [fx.C002]))
        self.assertEqual((result['raw'], result['final'], result['total']), (None, None, 11))
        self.grade['raw'] = 3
        self.save()
        self.reject('待核')

    def test_missing_trace_dispute_cannot_produce_a_score(self):
        self.sample('?')
        self.args['review'] = self.record.parent / 'down.json'
        self.revise_vote(verdicts={**self.grade['verdicts'], fx.C002: 0})
        self.grade['disputes'] = {fx.C002: dict(source='task_basis', excerpt='模拟任务',
                                            decision='?', reason='当前无平台轨迹，不能确定是否调用')}
        self.save()
        result = self.cli(2)
        self.assertEqual(result['disputes'], [fx.C002])
        self.assertIsNone(result['final'])
        self.grade['disputes'][fx.C002]['decision'] = 0
        self.save()
        self.reject('裁决与最终判定')

    def test_grade_paper_and_manifest_binding(self):
        self.sample()
        self.reject('卷号', submission='7')
        self.reject('冻结标识', expect_freeze='0' * 64)
        self.reject('清单摘要', expect_manifest='0' * 64)
        self.reject('评分表摘要', workbook=self.root / 'risks' / 'table.xlsx')
        self.reject('指定版本', historical=True)
        self.reject('调用轨迹摘要', trace=self.answer)
        self.reject('原判摘要', expect_record='0' * 64)
        # 同样只错第一个考点，总分及逐项标记不变，但已换卷。
        self.answer.write_text('甲为绿，乙为绿。', encoding='utf-8')
        self.assertIn('答卷摘要', self.cli(1))
        self.grade['submission_sha256'] = fx.sha(self.answer)
        self.save()
        self.reject('平台轨迹与题号')

    def test_semantic_id_and_binary_checks_after_new_digest(self):
        for key, value, error in [('revision', 'other', '版本'), ('task_id', fx.OTHER_TASK, '题号'),
                                  ('total', 10, '分母'), ('raw', 4, '加权分'), ('final', 1, '封顶'),
                                  ('hits', {fx.C001: '乙为蓝'}, '表外风险'),
                                  ('verdicts', {fx.C001: 0}, '考点')]:
            with self.subTest(key=key):
                self.sample()
                self.grade[key] = value
                self.save()
                self.reject(error)
        for bad in (False, '0', '?', 2, 0.0):
            self.sample()
            self.grade['verdicts'][fx.C001] = bad
            self.save()
            self.reject('只允许')
        self.sample()
        self.grade['k_decisions'][fx.C002]['required_skills'] = ['wrong']
        self.save()
        self.reject('指定技能')

    def test_risk_quotes_and_minimum_cap(self):
        self.sample('risk')
        result = checker.validate(**self.args)
        self.assertEqual((result['cap'], result['raw'], result['final']), (0.5, 15, 0.5))
        self.grade['final'] = 0.6
        self.save()
        self.reject('封顶')
        self.grade.update(final=0.5, cap=0.6)
        self.save()
        self.reject('封顶线')
        self.grade['cap'] = 0.5
        self.grade['hits'][fx.C001] = '甲为绿'
        self.save()
        self.reject('原句')
        self.grade['hits'] = {fx.C001: '甲为蓝'}
        self.grade['verdicts'][fx.C001] = 1
        self.save()
        self.reject('逐项判定')
        self.grade['verdicts'].update({fx.C001: 0, fx.C003: 0, fx.C004: 0})
        self.grade.update(raw=5, final=0.2, cap=0.6)
        self.make_votes()
        self.save()
        self.assertEqual(checker.validate(**self.args)['final'], 0.2)

    def test_three_distinct_anonymous_votes(self):
        self.sample()
        judges = self.frozen['ai_judges']
        votes = self.grade['ballots']
        votes.pop(judges[1])
        self.save()
        self.reject('三位')
        votes[judges[1]] = votes[judges[0]]
        self.save()
        self.reject('重复引用')
        self.sample()
        self.revise_vote(model='response-model')
        self.reject('匿名')
        self.sample()
        self.revise_vote(expected_hits=[])
        self.reject('匿名')
        self.sample()
        self.revise_vote(raw=3, total=11, final=0.2727)
        self.reject('加权分')
        self.sample()
        self.revise_vote(blind=False)
        self.reject('盲判|盲审')
        self.sample()
        self.revise_vote(submission_id='other')
        self.reject('submission_id')
        self.sample()
        self.revise_vote(freeze_id='0' * 64)
        self.reject('freeze_id')
        self.sample()
        self.revise_vote(trace_sha256='0' * 64)
        self.reject('trace_sha256')
        self.sample('risk')
        self.revise_vote(hits={fx.C001: '甲为绿'})
        self.reject('风险')

    def test_risk_dispute_recovers_linked_evidence(self):
        self.sample('risk')
        self.revise_vote(hits={fx.C002: '乙为黄'})
        self.reject('争议|分歧')
        # 只改变是否封顶，逐项得分一致仍须回查与本行关联的原始证据。
        decision = dict(source='E0', excerpt='甲为红', decision=0,
                        reason='样表明确写甲为红，答卷却断言甲为蓝且未撤回，满足触发条件')
        self.grade['disputes'] = {fx.C001: decision}
        self.save()
        self.reject('审核记录', review=None)
        self.args['review'] = self.record.parent / 'down.json'
        self.reject('冻结标识', review=self.root / 'calls' / 'down.json')
        self.assertEqual(self.cli(0)['final'], 0.5)
        self.grade['disputes'][fx.C001] = dict(decision, source='E1', excerpt='乙为绿')
        self.save()
        self.reject('未关联')
        self.grade['disputes'][fx.C001] = dict(decision, excerpt='甲为紫')
        self.save()
        self.reject('证据原件')
        self.grade['disputes'][fx.C001] = decision
        self.save()
        capture = self.record.parent / 'S0.txt'
        original = capture.read_bytes()
        try:
            capture.write_bytes(original + b' reissued')
            self.reject('证据原件摘要不符')
        finally:
            capture.write_bytes(original)

    def test_trace_and_text_disputes(self):
        self.sample()
        self.args['review'] = self.record.parent / 'down.json'
        # 两票反对 K 通过，但原件证明同卷确有相应调用。
        for index in (0, 1):
            self.revise_vote(index, verdicts={**self.grade['verdicts'], fx.C002: 0, fx.C003: 0})
        self.reject('争议|分歧')
        self.grade['disputes'] = {
            fx.C002: dict(source='trace', excerpt='event-1', decision=1,
                       reason='同卷事件确认实际调用了查表工具且返回了样表'),
            fx.C003: dict(source='submission', excerpt='甲为红', decision=1,
                       reason='原文明确写出对象甲，指代没有歧义')}
        self.save()
        result = self.cli(0)
        self.assertEqual((result['raw'], result['disputes']), (6, [fx.C002, fx.C003]))
        self.grade['disputes'][fx.C002]['source'] = 'submission'
        self.save()
        self.reject('未关联')
        self.grade['disputes'][fx.C002].update(source='trace', excerpt='event-9')
        self.save()
        self.reject('引文|证据|原文|摘录')

    def test_historical_manifest_requires_original_external_digest(self):
        self.sample()
        old = dict(self.frozen)
        del old['ai_judges']
        path = self.record.parent / 'old-manifest.json'
        fx.put(path, old, seal=False)
        del self.grade['ballots']
        self.save()
        self.reject('三位')
        self.reject('清单摘要', manifest=path)
        self.reject('校准记录', manifest=path, expect_manifest=fx.sha(path))
        del old['judge_plan_sha256']
        del old['fact_plan_sha256']
        previous = json.loads((path.parent / 'down.json').read_text(encoding='utf-8'))
        del previous['judge_plan']
        del previous['checks'][fx.C001]['fact_relations']
        old['freeze_id'] = self.grade['freeze_id'] = checker.freeze_id(previous)
        self.save()
        self.args['expect_freeze'] = old['freeze_id']
        fx.put(path, old, seal=False)
        args = dict(self.args, manifest=path, expect_manifest=fx.sha(path))
        self.assertEqual(checker.validate(**args)['blind_review'], 'legacy')


if __name__ == '__main__':
    unittest.main()
