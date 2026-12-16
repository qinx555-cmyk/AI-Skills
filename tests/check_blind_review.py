"""合成匿名票，只验证逐项争议的定位与裁决绑定。"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric' / 'scripts'))
from blind_review import verify_votes


class BlindReview(unittest.TestCase):
    def setUp(self):
        self.final = dict(verdicts={'A': 0, 'K': '?'}, hits={'A': '甲为蓝'})
        self.ids = ['j1', 'j2', 'j3']
        self.votes = [dict(deepcopy(self.final), judge=j, blind=True,
                           reasons={'A': '所答颜色与样表不符', 'K': '缺本卷轨迹'}) for j in self.ids]
        self.ruling = dict(source='E0', excerpt='甲为红', reason='表中甲为红，排除蓝色', decision=0)

    def verify(self, **kwargs):
        return verify_votes(self.votes, self.final, label='测试', **kwargs)

    def test_agreement_and_extra_dispute(self):
        self.assertEqual(self.verify(expected_ids=self.ids[::-1]), set())
        self.final['disputes'] = {'A': self.ruling}
        with self.assertRaisesRegex(ValueError, '争议裁决'):
            self.verify()

    def test_three_distinct_blind_judges(self):
        with self.assertRaisesRegex(ValueError, '指定名单'):
            self.verify(expected_ids=['j1', 'j2', 'j4'])
        original = self.votes[0]
        for changes in [dict(judge=' Ｊ２ '), dict(model=None), dict(solver='X'),
                        dict(blind=1), dict(blind=False), dict(reasons={'A': '同上', 'K': '缺轨迹'})]:
            self.votes[0] = dict(original, **changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.verify()
        self.votes.pop(0)
        with self.assertRaisesRegex(ValueError, '三份'):
            self.verify()

    def test_hit_addition_removal_and_rewording(self):
        self.final['disputes'] = {'A': self.ruling}
        for hits in ({}, {'A': '甲为蓝色'}):
            self.votes[1]['hits'] = hits
            self.assertEqual(self.verify(), {'A'})
        self.final['hits'] = {}
        self.assertEqual(self.verify(), {'A'})

    def test_unanimous_overturn_needs_evidence(self):
        for vote in self.votes:
            vote['verdicts']['A'] = 1
            vote['hits'] = {}
        with self.assertRaisesRegex(ValueError, '争议裁决'):
            self.verify()
        self.final['disputes'] = {'A': self.ruling}
        self.assertEqual(self.verify(allowed={'A': {'E0': '样表甲为红。'}}), {'A'})
        for wrong in ({}, {'K': {'E0': '甲为红'}}, {'A': {'E1': '甲为红'}}, {'A': {'E0': '甲为蓝'}}):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, '逐字定位'):
                self.verify(allowed=wrong)

    def test_external_review_and_exact_decision_type(self):
        self.votes[2]['hits'] = {}
        for bad in [dict(excerpt=''), dict(source='待核'), dict(reason='同上'), dict(reason='TODO'),
                    dict(decision=1), dict(decision=False), dict(decision='0')]:
            self.final['disputes'] = {'A': dict(self.ruling, **bad)}
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.verify()

    def test_pending_decision_and_multiple_disputes(self):
        self.votes[0]['verdicts']['K'] = 0
        self.votes[2]['hits'] = {}
        self.final['disputes'] = {'A': self.ruling}
        with self.assertRaisesRegex(ValueError, '争议裁决'):
            self.verify()
        self.final['disputes']['K'] = dict(source='T', excerpt='缺轨迹', reason='轨迹缺失应待核', decision='?')
        self.assertEqual(self.verify(), {'A', 'K'})


if __name__ == '__main__':
    unittest.main()
