"""合成匿名票和冻结卷的离线测试，不读取业务数据。"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'ls-research-rubric' / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from judge_reliability import analyze, ranking


class Calibration(unittest.TestCase):
    def save(self, name, data):
        path = self.root / name
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding='utf-8')
        return dict(path=name, sha256=hashlib.sha256(path.read_bytes()).hexdigest())

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.meta = dict(task_id='q1', revision='r1', rubric_sha256='d'*64, conditions_sha256='a'*64)
        self.plan = dict(draw=self.save('draw', self.meta), weights={'A': 1, 'B': 5, 'K': 1},
                         caps={'A': 0.5}, process=['K'], trials=[])

    def ballot(self, paper, name, bits, risk=False, round_id='first', **changes):
        items = {k: (int(v) if v != '?' else v) for k, v in zip('ABK', bits)}
        data = dict(judge=name, blind=True, verdicts=items, hits={'A': '错误断言'} if risk else {},
                    submission_sha256=paper['submission']['sha256'], round_id=round_id)
        if 'calibration' in self.plan:
            data.update(self.meta, submission_id=paper['submission_id'],
                        calibration_sha256=self.plan['calibration']['sha256'],
                        reasons={k: '逐项复核' for k in items})
        elif 'draw' in self.plan:
            data.update(run_id=paper['run_id'], draw_sha256=self.plan['draw']['sha256'],
                        reasons={k: '逐项复核' for k in items})
        else:
            data.update(submission_id=paper['submission_id'], task_id='q1', revision='r1',
                        freeze_id='b'*64, rubric_sha256='d'*64)
            for k in ('run_id', 'trace_sha256'):
                if k in paper:
                    data[k] = paper[k]
        if '?' in bits:
            data['pending_reason'] = '轨迹缺失'
        data.update(changes)
        return self.save(f'{len(list(self.root.iterdir()))}-vote', data)

    def paper(self, sid, **changes):
        t = dict(submission=self.save(sid, '错误断言' + sid), ballots={})
        t['run_id' if 'draw' in self.plan else 'submission_id'] = sid
        t.update(changes)
        self.plan['trials'].append(t)
        return t

    def analyze(self):
        return analyze(self.plan, self.root)

    def test_agreement_and_repeat(self):
        a = self.paper('01')
        a['ballots'] = {j: self.ballot(a, j, bits, risk=j == 'J1') for j, bits in
                        [('J1', '01?'), ('J2', '01?'), ('J3', '10?')]}
        a['repeats'] = {'J3': [self.ballot(a, 'J3', '11?', round_id='2')]}
        b = self.paper('02')
        b['ballots'] = {'J3': self.ballot(b, 'J3', '010', risk=True)}
        report = self.analyze()
        self.assertEqual(report['panel_status'], 'incomplete')
        self.assertEqual(report['non_triplets'], {'02': 1})
        self.assertEqual(report['three_way']['items'], dict(n=0, denominator=2, rate=0))
        self.assertEqual(report['three_way']['risk_disagreement']['rate'], 1)
        self.assertEqual(report['initial']['items'], dict(n=2, denominator=6, rate=1/3))
        self.assertEqual(report['initial']['risk_disagreement'], dict(n=2, denominator=3, rate=2/3))
        self.assertEqual(report['initial']['skipped_pending'], 3)
        self.assertEqual(report['repeat_by_judge']['J3']['items']['rate'], .5)
        self.assertEqual(report['repeat']['items']['rate'], .5)
        self.assertEqual(report['repeat']['skipped_pending'], 1)
        self.assertIsNone(report['strict_order']['rate'])
        self.assertEqual(report['by_pair'][0]['initial']['items']['rate'], 1)
        self.assertEqual(report['by_pair'][0]['initial']['risk_disagreement']['rate'], 1)
        self.assertEqual(report['coverage']['one_ballot'], 1)

    def test_ranking_after_cap_and_ties(self):
        # 未封顶时 5/7 大于 4/7。J1 的第一卷封顶 0.5，严格次序逆转。
        self.plan['weights'] = {'A': 2, 'B': 3, 'K': 2}
        for index, bits in enumerate(['011', '101', '101']):
            t = self.paper(str(index))
            t['ballots']['J1'] = self.ballot(t, 'J1', bits, risk=index == 0)
            t['ballots']['J2'] = self.ballot(t, 'J2', bits)
        report = self.analyze()
        self.assertEqual(report['panel_status'], 'incomplete')
        self.assertEqual(report['three_way']['items']['denominator'], 0)
        stats = report['by_pair'][0]['ranking']
        self.assertEqual(stats['strict_order'], dict(n=0, denominator=2, rate=0))
        self.assertEqual(stats['ties'], dict(both=1, first=0, second=0))
        self.assertEqual(ranking([(2, 3), (2, 1), (1, 1)])['ties'], dict(both=0, first=1, second=1))

    def test_cli_single_or_missing_ballots(self):
        t = self.paper('x')
        t['ballots']['甲'] = self.ballot(t, '甲', '111')
        t = self.paper('y', grade=self.save('grade', dict(model='merged')))
        t.pop('ballots')
        self.save('plan.json', self.plan)
        raw = subprocess.check_output([sys.executable, '-B', SCRIPTS/'judge_reliability.py', 'plan.json'],
                                      cwd=self.root, text=True)
        result = json.loads(raw)
        self.assertEqual(result['coverage']['without_ballots'], 1)
        self.assertIsNone(result['initial']['items']['rate'])
        self.assertIsNone(result['repeat']['items']['rate'])
        self.assertIsNone(result['strict_order']['rate'])
        self.assertNotIn('错误断言', raw)

    def test_three_judges_on_prespecified_controls(self):
        self.plan.pop('draw')
        self.plan['calibration'] = self.save('batch', self.meta)
        for sid, kind, bits, hits in [('pos', 'positive', '111', []), ('neg', 'negative', '011', ['A'])]:
            t = self.paper(sid)
            pre = dict(self.meta, calibration_sha256=self.plan['calibration']['sha256'],
                       submission_sha256=t['submission']['sha256'], submission_id=sid,
                       kind=kind, hits=hits, verdicts=dict(zip('ABK', map(int, bits))))
            t['control'] = self.save(sid + '-pre', pre)
            for j in ['J1', 'J2', 'J3']:
                guess = ('101' if sid == 'pos' else '111') if j == 'J1' else bits
                t['ballots'][j] = self.ballot(t, j, guess, risk=bool(hits) and j == 'J2')
        report = self.analyze()
        self.assertEqual(report['panel_status'], 'three_ballots_per_paper')
        self.assertEqual(report['three_way']['items'], dict(n=4, denominator=6, rate=4/6))
        self.assertTrue(report['controls']['has_both_kinds'])
        pooled = report['controls']['pooled']
        self.assertEqual(pooled['false_reject'], dict(n=1, denominator=15, rate=1/15))
        self.assertEqual(pooled['false_pass'], dict(n=1, denominator=3, rate=1/3))
        self.assertEqual(pooled['missed_risk'], dict(n=2, denominator=3, rate=2/3))
        self.assertEqual(report['controls']['by_judge']['J3']['missed_risk']['rate'], 1)
        self.assertEqual(report['review_items'], {'pos':{'B':['verdict','preset']},
                                                  'neg':{'A':['verdict','risk','preset']}})
        t['control'] = self.plan['trials'][0]['control']
        with self.assertRaisesRegex(ValueError, '预设'):
            self.analyze()

    def test_no_post_hoc_control(self):
        self.paper('01', control=self.save('pre', dict(kind='positive')))
        with self.assertRaisesRegex(ValueError, '校准集'):
            self.analyze()

    def test_frozen_controls_in_batch(self):
        del self.plan['draw']
        cases = {}
        for sid, kind, bits in [('p', 'positive', '111'), ('n', 'negative', '011')]:
            t = self.paper(sid)
            cases[sid] = dict(submission_sha256=t['submission']['sha256'], kind=kind,
                              verdicts=dict(zip('ABK', map(int, bits))), hits=[])
        panel = ['a', 'b', 'c']
        self.plan['ai_judges'] = panel
        self.plan['calibration'] = self.save('batch', dict(self.meta, cases=cases, ai_judges=panel))
        for t in self.plan['trials']:
            t['ballots'] = {j: self.ballot(t, j, '111') for j in panel}
        result = self.analyze()
        self.assertEqual(result['panel_status'], 'three_ballots_per_paper')
        self.assertEqual(result['three_way']['items']['rate'], 1)
        self.assertEqual(result['controls']['pooled']['false_pass']['rate'], 1)
        cli = [sys.executable, '-B', SCRIPTS/'judge_reliability.py', 'record.json']
        self.save('record.json', dict(judges=panel, judge_plan=self.plan))
        self.assertEqual(json.loads(subprocess.check_output(cli, cwd=self.root, text=True)), result)
        self.save('record.json', dict(judges=['a', 'b', 'd'], judge_plan=self.plan))
        bad = subprocess.run(cli, cwd=self.root, text=True, capture_output=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn('名单不符', bad.stderr)
        t['ballots']['c'] = self.ballot(t, 'c', '111', blind=False)
        with self.assertRaisesRegex(ValueError, '盲判'):
            self.analyze()
        del t['ballots']['c']
        self.assertEqual(self.analyze()['non_triplets'], {'n': 2})
        t['control'] = self.save('extra', {})
        with self.assertRaisesRegex(ValueError, '预设'):
            self.analyze()
        self.plan['trials'].pop()
        with self.assertRaisesRegex(ValueError, '漏卷'):
            self.analyze()

    def test_no_reuse_or_wrong_batch(self):
        t = self.paper('01')
        for bad in [dict(run_id='another'), dict(draw_sha256='0'*64), dict(revision='wrong'),
                    dict(task_id='other'), dict(conditions_sha256='0'*64), dict(judge='乙'),
                    dict(model='leaked'), dict(adjudication='汇总判卷'), dict(hits={'A': '错误断言'}),
                    dict(submission_sha256='0'*64), dict(verdicts={'A': True, 'B': 1, 'K': 1})]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                t['ballots']['甲'] = self.ballot(t, '甲', '111', **bad)
                self.analyze()
        t['ballots']['甲'] = self.ballot(t, '甲', '111')
        t['repeats'] = {'甲': [t['ballots']['甲']]}
        with self.assertRaisesRegex(ValueError, '复用'):
            self.analyze()
        t.pop('repeats')
        t['ballots'][' 甲'] = self.ballot(t, ' 甲', '111')
        with self.assertRaisesRegex(ValueError, '标识归一化'):
            self.analyze()
        del t['ballots'][' 甲']
        self.save('01', '另一卷')
        with self.assertRaisesRegex(ValueError, '答卷摘要'):
            self.analyze()

    def test_formal_separate_freeze_and_trace(self):
        self.plan.pop('draw')
        self.plan['manifest'] = self.save('manifest', dict(
            self.meta, schema='1211-manifest-v1', freeze_id='b'*64, required_skills={'K': ['lookup']},
            ai_judges=['甲', '乙', '丁']))
        t = self.paper('x', run_id='r', trace_sha256='f'*64)
        t['ballots']['丁'] = self.ballot(t, '丁', '110')
        t['ballots']['甲'] = self.ballot(t, '甲', '110', raw=6, total=7, final=6/7)
        self.assertEqual(self.analyze()['initial']['items']['rate'], 1)
        t['ballots']['丙'] = self.ballot(t, '丙', '110')
        with self.assertRaisesRegex(ValueError, '非本批次'):
            self.analyze()
        t['ballots'].pop('丙')
        for bad in [dict(freeze_id='0'*64), dict(trace_sha256='0'*64), dict(submission_id='y'),
                    dict(raw=6, total=7, final=1), dict(raw=6, total=9, final=6/7)]:
            t['ballots']['甲'] = self.ballot(t, '甲', '110', **bad)
            with self.assertRaises(ValueError):
                self.analyze()


if __name__ == '__main__':
    unittest.main()
