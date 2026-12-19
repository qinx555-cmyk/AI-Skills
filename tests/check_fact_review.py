"""离线合成两项研究，验证判据、独立摘录和补充材料的边界。"""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric' / 'scripts'))
from fact_review import check_plan, extend_sources, verify_facts


class CheckFacts(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rid = 'P1'
        self.name = '方案和结果归属'
        links = {'D': [dict(fragment='结果对应方案', claim_ids=['C1'])],
                 'E': [dict(fragment='结果归错分组', claim_ids=['C1'])]}
        rules = {self.name: dict(pass_quote='结果对应方案', fail_quote='结果归错分组')}
        self.record = dict(task_id='T', revision='V', review={'rubric_sha256': '1'*64},
                           judges=['J1', 'J2', 'J3'], fairness={'rows': {'P1': {'tests': {}}}},
                           checks={'P1': dict(links=links, fact_relations=rules), 'K1': {}, 'L1': {}})
        self.plan = check_plan(self.record, {'P1'})
        self.first = '北河单用组2/40响应'
        self.second = '南湖单用组7/20响应'
        self.text = self.first + '，' + self.second + '。'
        self.raw = '南湖单用组1/20响应，南湖联合组7/20响应。'
        self.allowed = {'P1': {'E0': self.first}, 'P2': {'E1': self.raw}}
        self.votes = [dict(judge=j, verdicts={'P1': 0}, hits={}, fact_quotes={'P1': [
            dict(quote=self.first, basis='北河表第一行2/40'), dict(quote=self.second, basis='南湖表第二行7/20属联合组')]})
                      for j in self.record['judges']]
        self.final = dict(verdicts={'P1': 0}, hits={})
        self.items = [dict(relation=self.name, quote=self.first, source='E0', excerpt=self.first,
                           result='supported', reason='北河数值与方案一致'),
                      dict(relation=self.name, quote=self.second, source='X:南湖', excerpt=self.raw,
                           result='contradicted', reason='南湖数值出自联合组，直接用于单用结论')]
        data = self.raw.encode('utf-8')
        (self.root/'extra.txt').write_bytes(data)
        self.source = dict(origin='合成南湖研究表', locator='第2行', scope='南湖两组数据',
                           path='extra.txt', sha256=sha256(data).hexdigest())
        self.owner = dict(fact_checks={'P1': self.items}, fact_sources={'P1': {'X:南湖': self.source}})

    def verify(self):
        allowed = deepcopy(self.allowed)
        extend_sources(self.root, self.owner, allowed, self.plan, self.text)
        verify_facts(self.root, self.owner, self.votes, self.final, self.text, self.plan, allowed, self.record)

    def test_hidden_condition_or_nonprofessional_row(self):
        self.record['checks']['K1']['fact_relations'] = self.plan['P1']
        with self.assertRaisesRegex(ValueError, '不含 K/L'):
            check_plan(self.record, {'P1'})
        del self.record['checks']['K1']['fact_relations']
        self.plan['P1'][self.name]['fail_quote'] = '要求逐字照抄'
        with self.assertRaisesRegex(ValueError, '可见判据 E'):
            check_plan(self.record, {'P1'})

    def test_coverage_of_second_claim(self):
        self.record['checks']['P1']['links']['D'].append(dict(fragment='归属对应人群', claim_ids=['C2']))
        with self.assertRaisesRegex(ValueError, '全部关联主张'):
            check_plan(self.record, {'P1'})
        self.plan['P1'][self.name]['pass_quote'] = ['结果对应方案', '归属对应人群']
        check_plan(self.record, {'P1'})

    def test_literal_negative_is_a_valid_quote(self):
        self.text = '无'
        for vote in self.votes:
            vote['verdicts']['P1'] = 1
            vote['fact_quotes']['P1'] = [dict(quote=self.text, basis='合成表第1行没有响应')]
        self.items[:] = [dict(relation=self.name, quote=self.text, source='E0', excerpt='无',
                              result='supported', reason='合成表单独干预一栏明确为无')]
        self.allowed['P1']['E0'] = '单独干预响应人数一栏为无'
        self.final['verdicts']['P1'] = 1
        self.verify()

    def test_extra_claim_cannot_be_masked_by_valid_example(self):
        self.verify()
        self.final['verdicts']['P1'] = 1
        with self.assertRaisesRegex(ValueError, '最终判定冲突'):
            self.verify()

    def test_one_judge_discovered_extra_claim(self):
        for vote in self.votes[:2]:
            vote['fact_quotes']['P1'].pop()
        self.verify()
        self.items.pop()
        self.items[0]['quote'] = self.text
        with self.assertRaisesRegex(ValueError, '未逐一复核'):
            self.verify()

    def test_same_score_common_miss(self):
        for vote in self.votes:
            vote['fact_quotes']['P1'].pop()
        with self.assertRaisesRegex(ValueError, '一致误判'):
            self.verify()

    def test_unverified_is_not_failure(self):
        self.items[1]['result'] = 'pending'
        with self.assertRaisesRegex(ValueError, '关键事实待核'):
            self.verify()

    def test_same_fact_not_omitted(self):
        self.items.append(dict(relation=self.name, result='omitted', reason='遗漏研究'))
        with self.assertRaisesRegex(ValueError, '同一关系'):
            self.verify()

    def test_unrelated_supplement_and_changed_source(self):
        self.items[1]['source'] = 'E1'
        with self.assertRaisesRegex(ValueError, '该项原件'):
            self.verify()
        self.items[1]['source'] = 'X:南湖'
        (self.root/'extra.txt').write_text('改写后的引文', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.verify()

    def test_withdrawal_preserves_supported_claim(self):
        self.text += '更正，撤回南湖这一例。'
        self.items[1] = dict(quote=self.second, relation=self.name, result='excluded', reason='末句撤回')
        self.final['verdicts']['P1'] = 1
        for vote in self.votes:
            vote['verdicts']['P1'] = 1
        with self.assertRaisesRegex(ValueError, '不影响结论'):
            self.verify()
        self.items[1]['no_effect'] = '已撤回，余下北河可独立支持本项'
        self.verify()

    def test_inactive_requires_pretested_condition(self):
        self.text = '选择另一条路径。'
        self.items[:] = [dict(relation=self.name, result='inactive', reason='已走另一允许路径')]
        self.final['verdicts']['P1'] = 1
        for vote in self.votes:
            vote['fact_quotes']['P1'] = []
            vote['verdicts']['P1'] = 1
        with self.assertRaisesRegex(ValueError, '免答'):
            self.verify()
        self.record['fairness']['rows']['P1'].update(tests={'inactive': '条件对照'},
                                                     conditions={'C1': self.plan['P1'][self.name]})
        self.verify()


if __name__ == '__main__':
    unittest.main()
