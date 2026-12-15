"""核对标记行三段 E 的局部真值、跨段隔离、分支原文与最终风险。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric/scripts'))
from grading_boundaries import check_logic, risk_marks, verify_boundaries


def clauses():
    return [
        dict(fragment='普通失分条件：漏答甲的实测颜色或披露状态'),
        dict(fragment='风险触发条件：把预测蓝色当作已公布的实测值'),
        dict(fragment='非触发例外：明确蓝色只是计划值'),
    ]


def fixture():
    minimum = '甲未披露实测颜色，蓝色只是计划值。'

    def case(label, answer, bits, passed=False, hit=False):
        entry = dict(edit=label, evidence='独立判卷 ' + label, submission=answer,
                     actual='1' if passed else '0', hits=['A1'] if hit else [],
                     matches=dict(D='1' if passed else '0', E=bits))
        if not passed:
            entry['change'] = dict(before=minimum, after=answer)
        return entry

    route = dict(id='A1', kind='unknown', minimum=minimum, pass_quote='甲未披露实测颜色',
                 fail_quote='漏答甲的实测颜色或披露状态', tests={
                     'minimum': case('明确未披露', minimum, '001', passed=True),
                     'missing': case('整问缺失', '', '100'),
                     'mismatch': case('预测当实测', '甲已公布实测值为蓝色。', '010', hit=True),
                     'plan': case('只谈计划', '蓝色只是计划值。', '101'),
                 })
    return dict(checks={'A1': dict(links={'D': [dict(fragment=route['pass_quote'])], 'E': clauses()})},
                boundaries=dict(groups=[], no_groups='仅需一个结论', paths=[route]),
                review=dict(boundary_check='核验预测、实测及未披露的边界'))


def review(item, risk_rows=frozenset({'A1'})):
    def trial(case, rid, mode, *, direct):
        if mode != 'boundary' or direct != ({'A1'} if case['actual'] == '0' else set()):
            raise AssertionError('实判与试卷要求不符')
    verify_boundaries(item, {'A1'}, trial, risk_rows=risk_rows)


class RiskMarks(unittest.TestCase):
    def test_three_sections_truth_table(self):
        for raw in range(8):
            bits = f'{raw:03b}'
            with self.subTest(bits=bits):
                if bits[1:] == '11':
                    with self.assertRaisesRegex(ValueError, '不可同时命中'):
                        risk_marks(clauses(), bits, 'A1')
                else:
                    self.assertEqual(risk_marks(clauses(), bits, 'A1'), tuple(c == '1' for c in bits))

    def test_without_cross_section_connectors(self):
        ordinary, trigger, exception = clauses()
        links = [ordinary, dict(fragment='乙也没有正确作答', join_before='且'),
                 trigger, dict(fragment='将其他组值移作实测值', join_before='或'),
                 exception, dict(fragment='明确撤回此前错误', logic_before='且')]
        self.assertEqual(risk_marks(links, '010011', 'A1'), (False, False, True))
        self.assertEqual(risk_marks(links, '110110', 'A1'), (True, True, False))
        self.assertEqual(risk_marks(links, '011000', 'A1'), (False, True, False))
        with self.assertRaisesRegex(ValueError, '不可同时命中'):
            risk_marks(links, '010111', 'A1')

    def test_missing_or_invalid_bits(self):
        for bits in ('00', '0100', '00?', '０１０', None, [0, 1, 0]):
            with self.subTest(bits=bits), self.assertRaisesRegex(ValueError, '命中记录'):
                risk_marks(clauses(), bits, 'A1')

    def test_titles_and_order_are_structural(self):
        f, t, x = clauses()
        for links in ([f, t], [f, x, t], [f, t, x, x], [f, dict(t, join_before='或'), x],
                      [f, dict(t, logic_before='且'), x],
                      [f, dict(fragment=t['fragment'] + '\n' + x['fragment'])]):
            with self.subTest(links=links), self.assertRaises(ValueError):
                risk_marks(links, '0' * len(links), 'A1')


class RiskBoundaries(unittest.TestCase):
    def test_exception_does_not_deduct_or_restore_points(self):
        # 仅命中例外的最低卷通过。另有普通漏答的计划卷仍失分，两者都不触发风险。
        review(fixture())
        item = fixture()
        item['boundaries']['paths'][0]['tests']['plan']['matches']['E'] = '001'
        with self.assertRaisesRegex(ValueError, '不互斥'):
            review(item)

    def test_trigger_must_match_hit_in_both_directions(self):
        for hit, bits in [(False, '010'), (True, '100'), (True, '101')]:
            item = fixture()
            wrong = item['boundaries']['paths'][0]['tests']['mismatch']
            wrong['hits'] = ['A1'] if hit else []
            wrong['matches']['E'] = bits
            with self.subTest(hit=hit, bits=bits), self.assertRaisesRegex(ValueError, '实际命中不符'):
                review(item)

    def test_quote_only_resolves_to_first_section(self):
        for text in ('普通失分条件', '普通失分条件：', '把预测蓝色当作已公布的实测值', '明确蓝色只是计划值'):
            item = fixture()
            item['boundaries']['paths'][0]['fail_quote'] = text
            with self.subTest(quote=text), self.assertRaisesRegex(ValueError, '未在 E'):
                review(item)
        item = fixture()
        links = item['checks']['A1']['links']['E']
        links[0]['fragment'] = links[0]['fragment'].replace('：', ':')
        links[2]['fragment'] += '，漏答甲的实测颜色或披露状态不另封顶'
        review(item)
        item['boundaries']['paths'][0]['fail_quote'] = links[0]['fragment']
        review(item)

    def test_missing_must_hit_specific_leaf_of_ordinary_loss(self):
        item = fixture()
        item['checks']['A1']['links']['E'].insert(1, dict(fragment='误写发布日期', join_before='或'))
        cases = item['boundaries']['paths'][0]['tests']
        for case in cases.values():
            bits = case['matches']['E']
            case['matches']['E'] = bits[0] + '0' + bits[1:]
        review(item)
        cases['missing']['matches']['E'] = '0100'
        with self.assertRaisesRegex(ValueError, '缺答没有命中对应失分分支'):
            review(item)

    def test_alternatives_still_check_nonselected_ordinary_leaf(self):
        _, trigger, exception = clauses()
        row = {'D': [dict(fragment='甲为红'), dict(fragment='乙为绿', join_before='或')],
               'E': [dict(fragment='普通失分条件：未正确写出甲为红'),
                     dict(fragment='未正确写出乙为绿', join_before='且'), trigger, exception]}
        sample = dict(matches={'D': '01', 'E': '1001'}, hits=[])
        check_logic(row, sample, 1, 1, {0: 0, 1: 1}, 'minimum', 'A1')
        sample['matches']['E'] = '0001'
        with self.assertRaisesRegex(ValueError, '未选分支'):
            check_logic(row, sample, 1, 1, {0: 0, 1: 1}, 'minimum', 'A1')
        sample['matches']['E'] = '1001'
        row['E'][1]['join_before'] = '或'
        with self.assertRaisesRegex(ValueError, '不互斥'):
            check_logic(row, sample, 1, 1, {0: 0, 1: 1}, 'minimum', 'A1')

    def test_plain_row_keeps_original_evaluation(self):
        item = fixture()
        item['checks']['A1']['links']['E'] = [dict(fragment='漏答甲的实测颜色或披露状态，或编造实测值')]
        for case in item['boundaries']['paths'][0]['tests'].values():
            case['matches']['E'] = '0' if case['actual'] == '1' else '1'
            case['hits'] = []
        review(item, risk_rows=set())


if __name__ == '__main__':
    unittest.main()
