"""新版判分复核的本地故障注入。所有材料均为临时合成样例。"""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, 'argv', [sys.argv[0]]):
    import bench_loop_checks as fx
from check_release import validate, freeze_id, v4_freeze_id, check_manifest
from evidence_trace import assess_handoff, assess_scope, digest, impact, read
from fair_review import check_trial, coverage_plan, fairness, signals, pilot_conditions
from judge_reliability import analyze
from fact_review import binding
from check_unanimous_review import make_retest
from model_pilot import dispute_sources
from inspect_pilot import inspect
import pilot_api


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a, self.r = fx.fixtures(self.root)
        self.audit = self.r['fairness']
        self.row = self.audit['rows'][fx.C001]
        self.pilot = self.r['pilot']
        self.check = self.pilot['crosscheck'][fx.C001]

    def validate(self, root=None, **opts):
        root = root or self.root
        self.r['review']['trace_sha256'] = digest(self.r)
        with redirect_stdout(StringIO()):
            validate(self.r, root/'answer.md', root/'table.xlsx', root=root, **opts)

    def rejects(self, match):
        with fx.probe_dir(self.root) as root, self.assertRaisesRegex(ValueError, match):
            self.validate(root)

    def change_kind(self, kind):
        self.row['tests'] = {kind:'a'}
        self.row['skip']['paraphrase'] = self.row['skip'].pop(kind)
        self.check['control'] = self.audit['cases']['a']['kind'] = kind

    def test_necessary_claim(self):
        c = self.a['claims']['C0']
        c['role'] = 'necessary'
        with self.assertRaisesRegex(ValueError, 'necessity'):
            assess_scope(self.a, self.root)
        c['necessity'] = '删掉甲就不能回答两个对象'
        assess_scope(self.a, self.root)

    def test_mixed_background(self):
        self.a['claims']['C0'].update(role='background', supplement=True)
        with self.assertRaisesRegex(ValueError, '混入'):
            fairness(self.r, self.a, {fx.C001}, lambda *args: None)

    def test_conditional_requires_actual_branches(self):
        self.a['claims']['C0'].update(role='conditional', when='甲')
        with self.assertRaisesRegex(ValueError, '不适用正对照'):
            fairness(self.r, self.a, {fx.C001}, lambda *args: None)
        self.change_kind('inactive')
        self.row['conditions'] = {'C0':dict(pass_quote='未写明前提', fail_quote='甲不为红')}
        with self.assertRaisesRegex(ValueError, '可见原句'):
            fairness(self.r, self.a, {fx.C001}, lambda *args: None)
        self.row['conditions']['C0']['pass_quote'] = '甲为红'
        fairness(self.r, self.a, {fx.C001}, lambda *args: None)

    def test_additional_evidence_and_alternative(self):
        a = self.a
        x = a['openness']['Q0']
        del x['exclusive']
        a['sources']['S2'] = dict(a['sources']['S0'], label='S2', title='另一份样表', url='https://example.org/extra')
        a['evidence']['E2'] = dict(a['evidence']['E0'], source_id='S2')
        x['alternatives'] = [dict(answer='甲为红', boundary='另一张表对应甲', evidence_ids=['E2'])]
        self.assertIn(fx.C001, impact(a, self.r, ['S2'])['criteria'])
        assess_scope(a, self.root)
        with self.assertRaisesRegex(ValueError, '替代路线'):
            fairness(self.r, a, {fx.C001}, lambda *args: None)
        self.change_kind('source')
        self.audit['cases']['a']['locator'] = '另一张样表第一行'
        self.audit['alternatives'] = {'Q0':[dict(id=fx.C001, answer='甲为红', kind='source',
                                                   quote='甲为红', reason='核对主张与另一表')]}
        fairness(self.r, a, {fx.C001}, lambda *args: None)
        self.audit['alternatives']['Q0'][0]['quote'] = '未出现在卷中'
        with self.assertRaisesRegex(ValueError, '未在通过卷定位'):
            fairness(self.r, a, {fx.C001}, lambda *args: None)

    def test_context_control(self):
        self.check['flags'] = ['context']
        self.rejects('跨段争议')
        self.change_kind('context')
        pair = self.audit['cases']['a']
        pair.update(scope='甲为红', application='乙为绿')
        pair['variant']['submission'] = '甲为红。\n另一项乙为绿。'
        self.validate()
        pair.update(scope='乙为绿', application='甲为红')
        self.rejects('前文限定')

    def test_reject_relabelled_control(self):
        self.audit['cases']['a']['variant']['submission'] = '  ' + fx.A
        self.rejects('未实质变化')

    def test_wrong_distinct_from_omission(self):
        self.row['wrong'] = self.r['checks'][fx.C001]['negative']
        self.rejects('删除对照')

    def test_crosscheck_mandatory(self):
        self.pilot.pop('crosscheck')
        self.rejects('三卷逐项比较')

    def test_same_fail_requires_five_checks_even_when_unanimous(self):
        result = inspect(self.r, self.root)
        self.assertEqual(result['signals'][fx.C001], ['all_fail'])
        self.assertEqual(result['signals'][fx.C002], [])
        for field in ('question','answer','rubric','judge','tools'):
            old = self.check.pop(field)
            self.rejects(field)
            self.check[field] = old

    def test_same_reason_both_sides(self):
        self.check['support'] = self.check['against']
        self.rejects('正反依据相同')

    def test_no_silent_pass(self):
        self.pilot['crosscheck'][fx.C003].pop('consistency')
        self.rejects('consistency')

    def test_disagreement_and_duplicate_loss(self):
        g = dict(verdicts={'A':0,'B':0}, hits={})
        v = dict(verdicts={'A':1,'B':0}, hits={})
        self.assertEqual(signals([(g,[v,g]), (g,[g]), (v,[v])], 'A'), {'multiple','dispute','two_fail'})
        self.assertEqual(signals([(v,[g,g])] * 3, 'A'), {'dispute','all_fail','all_pass'})
        self.check['flags'] = ['linked']
        self.rejects('reverse')

    def test_correct_the_grader_first(self):
        loss = self.pilot['trials'][0]['losses'][fx.C001]
        for label in 'CDEFH':
            loss['cause'] = label
            self.rejects('复判|退回|待核')

    def test_environment_requires_proof(self):
        trial = self.pilot['trials'][0]
        trial['losses'][fx.C001].update(cause='G', impact='输出不足', event='cutoff', scope='local')
        self.rejects('本卷回执')
        check_trial(trial, dict(verdicts={fx.C001:0}, hits={}), '', {'finish_reason':'length'})
        trial['losses'][fx.C001]['event'] = 'truncated'
        check_trial(trial, dict(verdicts={fx.C001:0}, hits={}), '',
                    {'rounds':[{'calls':[{'output':{'status':'ok', 'truncated':True}}]}]})

    def test_access_and_mapping(self):
        row = dict(quote='甲', source='样表', channel='equivalent', basis='可核表')
        with self.assertRaisesRegex(ValueError, 'alternative'):
            coverage_plan({'Q0':row}, fx.Q)
        row['alternative'] = '公开表'
        with self.assertRaisesRegex(ValueError, '覆盖'):
            coverage_plan({'Q0':row}, fx.Q, self.a['requirements'])

    def test_check_entire_upstream_before_catalog(self):
        api = Mock()
        args = (self.root, fx.TASK, 'test', fx.Q, self.root/'answer.md', self.root/'table.xlsx', '测试')
        fx.put(self.root/'可答性.json', {'Q0':self.pilot['coverage']['Q0']}, seal=False)
        with self.assertRaisesRegex(ValueError, '工具覆盖'):
            pilot_api.run(api, *args)
        fx.put(self.root/'可答性.json', self.pilot['coverage'], seal=False)
        with patch.object(pilot_api, 'search_provider') as search, \
             patch.object(pilot_api, 'prepare', side_effect=ValueError('到达抽签前')) as gate:
            search.return_value.binding = {'version': pilot_api.pilot_research.COMBINED}
            with self.assertRaisesRegex(ValueError, '到达抽签前'):
                pilot_api.run(api, *args)
            gate.assert_called_once()
        with self.assertRaisesRegex(ValueError, '与上游原题不符'):
            pilot_api.verified_needs(self.root/'up.json', fx.TASK, '原题外加材料', self.root/'answer.md')
        self.assertEqual(api.mock_calls, [])

    def test_no_unsealed_downgrade(self):
        self.r.pop('fairness')
        self.assertNotEqual(freeze_id(self.r), v4_freeze_id(self.r))
        self.rejects('误伤测试')

    def test_handoff_binding(self):
        self.a['handoff']['minimum_by_need'].pop('Q0')
        with self.assertRaisesRegex(ValueError, '逐问对齐'):
            assess_handoff(self.a)
        self.a['handoff']['minimum_by_need']['Q0'] = '根本没有这句'
        with self.assertRaisesRegex(ValueError, '对应原句'):
            assess_handoff(self.a)
        self.a['handoff']['minimum_by_need']['Q0'] = '甲为红'
        self.a['handoff']['minimum_answer'] = '甲为红。乙为绿。'
        with self.assertRaisesRegex(ValueError, '最小充分答案'):
            fairness(self.r, self.a, {fx.C001}, lambda *args: None)
        self.audit['minimum'] = dict(self.audit['cases']['a']['base'],
                                     submission=self.a['handoff']['minimum_answer'])
        fairness(self.r, self.a, {fx.C001}, lambda *args: None)

    def test_incompatible_mode_stops_before_catalog(self):
        coverage = self.pilot['coverage']
        fx.put(self.root/'可答性.json', coverage, False)
        for mode, retrieval in [('attachment','combined'), ('closed','none'), ('clarification','pending'),
                                ('open','mcp-only'), ('prompt','none')]:
            with self.subTest(mode=mode, retrieval=retrieval), patch.object(pilot_api, 'search_provider') as search:
                self.a['handoff'].update(mode=mode, retrieval=retrieval)
                fx.review_record(self.root, self.a)
                fx.put(self.root/'up.json', self.a)
                with self.assertRaisesRegex(ValueError, '三卷协议|工具权限'):
                    pilot_api.run(Mock(), self.root, fx.TASK, 'v', fx.Q, self.root/'answer.md',
                                  self.root/'table.xlsx', '条件')
                search.assert_not_called()
        self.a['handoff'].update(mode='open', retrieval='mcp-only')
        pilot_conditions(self.a, coverage, 'mcp-only')
        coverage['Q0']['channel'] = 'paper'
        self.a['handoff']['mode'] = 'prompt'
        with self.assertRaisesRegex(ValueError, '题面自足'):
            pilot_conditions(self.a, coverage, 'mcp-only')

    def test_no_unverified_controls(self):
        plan = self.r.pop('judge_plan')
        self.rejects('judge_plan')
        self.r['judge_plan'] = plan
        plan['trials'][1]['ballots'].pop('judge2')
        self.rejects('原票')

    def test_control_error_needs_real_evidence_even_with_three_agreeing(self):
        plan = self.r['judge_plan']
        trial = plan['trials'][1]
        for ref in trial['ballots'].values():
            path = self.root / ref['path']
            vote = read(path)
            vote['verdicts'][fx.C001] = 1
            fx.put(path, vote, False)
            ref['sha256'] = fx.sha(path)
        result = analyze(plan, self.root)
        self.assertEqual(result['controls']['pooled']['false_pass']['n'], 3)
        self.assertEqual(result['review_items'], {trial['submission_id']: {fx.C001: ['preset']}})
        self.rejects('争议裁决')
        trial['disputes'] = {fx.C001:dict(source='E0', excerpt='错色仍算通过', decision=0,
                                       reason='样表甲为红，反例抄为紫色')}
        self.rejects('逐字定位')
        trial['disputes'][fx.C001]['excerpt'] = '甲为红'
        self.rejects('一致误判')
        trial['retests'] = {fx.C001: make_retest(
            self.root, fx.C001, '甲与颜色', trial['submission']['sha256'], binding(self.r),
            subject='丙样本', positive='丙样本呈橙色。', negative='丙样本呈绿色。',
            transfer='换用一份新样本记录考查对象与颜色是否配对')}
        self.rejects('错漏关系')
        second = make_retest(
            self.root, fx.C001, '乙与颜色', trial['submission']['sha256'], binding(self.r),
            subject='丁样本', positive='丁样本记录为白色。', negative='丁样本记录为黑色。', prefix='样本丁',
            transfer='以另一份样本的实际记录核对乙所涉及的颜色关系')
        trial['retests'][fx.C001] = [trial['retests'][fx.C001], second]
        self.validate()

    def test_fact_plan_is_required_before_release(self):
        del self.r['checks'][fx.C001]['fact_relations']
        self.rejects('事实关系')

    def test_all_pass_controls_and_pilot_still_need_checks(self):
        trial = self.r['judge_plan']['trials'][0]
        facts = trial.pop('fact_checks')
        self.rejects('fact_checks')
        trial['fact_checks'] = facts
        del self.pilot['trials'][0]['fact_checks']
        self.rejects('fact_checks')

    def test_alternative_evidence_only_belongs_to_its_point(self):
        self.a['evidence']['E9'] = dict(excerpt='甲为赤色')
        self.a['openness']['Q0']['alternatives'] = [dict(evidence_ids=['E9'])]
        self.audit['alternatives'] = {'Q0':[dict(id=fx.C001)]}
        self.r['split']['routes']['Q0']['alternatives']=self.a['openness']['Q0']['alternatives']
        scope = dispute_sources(self.r, self.a, fx.A)
        self.assertEqual(scope[fx.C001]['E9'], '甲为赤色')
        self.assertNotIn('E9', scope[fx.C003])

    def test_cannot_compare_before_all_nine_pilot_votes(self):
        self.r['high_impact'] = False
        self.pilot['trials'][0]['ballots'].pop('judge3')
        with self.assertRaisesRegex(ValueError, '三个独立'):
            inspect(self.r, self.root)

    def test_no_post_hoc_change_to_control(self):
        plan = self.r['judge_plan']
        batch = self.root / plan['calibration']['path']
        preset = read(batch)
        preset['cases'][plan['trials'][1]['submission_id']]['verdicts'][fx.C001] = 1
        fx.put(batch, preset, False)
        self.rejects('预设正反例.*摘要')
        previous = freeze_id(self.r)
        plan['calibration']['sha256'] = fx.sha(batch)
        self.assertNotEqual(previous, freeze_id(self.r))
        self.rejects('批次不符')

    def test_signed_calibration(self):
        path = self.root/'freeze.json'
        self.validate(write_manifest=path)
        self.assertIn('fairness_sha256', read(path))
        self.assertIn('fulltext_review_sha256', read(path))
        self.row['basis'] = '在清单生成后改动判断理由'
        with self.assertRaisesRegex(ValueError, '冻结清单'):
            self.validate(expect_freeze=freeze_id(self.r), manifest=path, expect_manifest=fx.sha(path))

    def test_v5_two_vote_history_read_only(self):
        # 合成缺交接和题号登记字段的旧记录。仅在临时目录模拟已保管的清单，不签发新版。
        for k in ('split','split_links','split_alerts'):
            self.r.pop(k)
        self.r['review'].pop('split_check')
        self.a.pop('handoff')
        self.a.pop('task_identity')
        fx.review_record(self.root, self.a)
        fx.put(self.root/'up.json', self.a)
        self.r['upstream_sha256'] = fx.sha(self.root/'up.json')
        self.r.pop('judge_plan')
        self.r['checks'][fx.C001].pop('fact_relations')
        self.r['review'].pop('fulltext_review', None)
        self.r['judges'].remove('judge3')
        self.r['ballots'].pop('judge3')
        self.r['ballot_sha256'].pop('judge3')
        self.audit.pop('handoff_check')
        self.pilot.pop('difficulty_check')
        for trial in self.pilot['trials']:
            trial['ballots'].pop('judge3')
        old = freeze_id(self.r)
        manifest = self.root/'old.json'
        with self.assertRaisesRegex(ValueError, '历史版本'):
            self.validate(write_manifest=manifest)
        self.assertFalse(manifest.exists())
        fx.put(manifest, {}, False)
        with patch('check_release.check_manifest', wraps=check_manifest) as compare:
            with self.assertRaisesRegex(ValueError, '冻结清单与当前版本'):
                self.validate(expect_freeze=old, manifest=manifest, expect_manifest=fx.sha(manifest))
            snapshot = compare.call_args.args[0]
        self.assertNotIn('ai_judges', snapshot)
        self.assertNotIn('fulltext_review_sha256', snapshot)
        fx.put(manifest, snapshot, False)
        trusted = fx.sha(manifest)
        self.validate(expect_freeze=old, manifest=manifest, expect_manifest=trusted)
        self.assertEqual(fx.sha(manifest), trusted)
        self.pilot['comparison'] += '回放后改动'
        with self.assertRaisesRegex(ValueError, '冻结清单与当前版本'):
            self.validate(expect_freeze=old, manifest=manifest, expect_manifest=trusted)


if __name__ == '__main__':
    unittest.main()
