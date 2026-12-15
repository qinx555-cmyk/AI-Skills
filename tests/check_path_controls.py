"""边界判定的正反对照。实际工作簿与整卷计分另见 check_boundary_cases.py。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric/scripts'))
from grading_boundaries import JudgmentLedger, evaluate, verify_boundaries


def review(record):
    def check_trial(sample, rid, mode, *, direct):
        if mode != 'boundary' or direct != ({'A1'} if sample['actual'] == '0' else set()):
            raise AssertionError('对照目标不符')
    verify_boundaries(record, {'A1'}, check_trial)


def sample():
    routes = []
    for name, kind, d, wrong in [('甲为红', 'choice', '10', '甲为绿'), ('乙无实测结果', 'unknown', '01', '乙为绿')]:
        def good(label, submission):
            return dict(edit=label, hits=[], evidence='正确对照 ' + name, submission=submission,
                        actual='1', matches={'D': d, 'E': '0'})

        def bad(label, submission):
            return dict(edit=label, hits=[], evidence='反例 ' + label, submission=submission, actual='0',
                        change={'before': name, 'after': submission}, matches={'D': '00', 'E': '1'})

        tests = dict(minimum=good(name + '正例', name), missing=bad('整题留空', ''),
                     mismatch=bad(name + '错值', wrong))
        if kind == 'choice':
            tests['optional'] = good('甲删除注释正例', name + '。')
        else:
            tests['missing']['reuse'] = True
            tests['plan'] = bad('乙只列计划', '乙计划测色')
        routes.append(dict(kind=kind, id='A1', minimum=name, pass_quote=name, fail_quote='错误或缺答', tests=tests))
    return dict(boundaries=dict(groups=[], no_groups='任选一题', paths=routes),
                checks={'A1': dict(links={'D':[dict(fragment='甲为红'),dict(fragment='乙无实测结果',join_before='或')],
                                          'E':[dict(fragment='错误或缺答')]})},
                review=dict(boundary_check='实测两个分支及单独的未披露路径'))


class Controls(unittest.TestCase):
    def test_unknown_is_an_allowed_alternative(self):
        review(sample())

    def test_reuse_only_identical_test(self):
        item = sample()
        review(item)
        item['boundaries']['paths'][1]['tests']['missing']['evidence'] = '另一份卷'
        with self.assertRaisesRegex(ValueError, '证据不符'):
            review(item)

    def test_no_silent_reuse(self):
        item = sample()
        item['boundaries']['paths'][1]['tests']['missing'].pop('reuse')
        with self.assertRaisesRegex(ValueError, '明确声明'):
            review(item)

    def test_reject_unbound_quote(self):
        item = sample()
        item['boundaries']['paths'][1]['pass_quote'] = '另有报道'
        with self.assertRaisesRegex(ValueError, '未在 D'):
            review(item)

    def test_simple_question(self):
        item = sample()
        item['boundaries'].update(paths=[], no_paths='给定单一对象的确定事实')
        item['checks']['A1']['links']['D'].pop()
        review(item)
        item['boundaries']['no_groups'] = '略'
        with self.assertRaisesRegex(ValueError, '缺具体依据'):
            review(item)

    def test_missing_boundaries_in_score_mode(self):
        with self.assertRaisesRegex(ValueError, '缺少考点边界'):
            review({'scope': 'score'})

    def test_joint_failure_requires_branch_support(self):
        item = sample()
        links = item['checks']['A1']['links']
        for index, leaf in enumerate(links['D']):
            leaf['claim_ids'] = ['C' + str(index)]
        links['E'][0]['claim_ids'] = ['C0']
        with self.assertRaisesRegex(ValueError, '失分条件'):
            review(item)
        links['E'][0]['claim_ids'].append('C1')
        review(item)

    def test_shared_negative_scope(self):
        for clause in ('甲或乙没答对', '甲或乙没有回答正确', '未正确写出甲或未正确写出乙', '甲乙均未答对'):
            item = sample()
            item['checks']['A1']['links']['E'][0]['fragment'] = clause
            for route in item['boundaries']['paths']:
                route['fail_quote'] = clause
            with self.subTest(clause=clause):
                if clause == '甲乙均未答对':
                    review(item)
                else:
                    with self.assertRaisesRegex(ValueError, '否定范围'):
                        review(item)

    def test_do_not_combine_two_minimum_answers(self):
        item = sample()
        route = item['boundaries']['paths'][0]
        route['minimum'] = route['tests']['minimum']['submission'] = '甲为红，乙无实测结果'
        with self.assertRaisesRegex(ValueError, '混入另一任选分支'):
            review(item)

    def test_renamed_duplicate_mismatch(self):
        item = sample()
        first, second = item['boundaries']['paths']
        b = second['tests']['mismatch']
        b['submission'] = b['change']['after'] = first['tests']['mismatch']['submission']
        b['reuse'] = True
        with self.assertRaisesRegex(ValueError, '跨分支复用'):
            review(item)

    def test_no_untested_alternative_by_skipping_optional(self):
        item = sample()
        first, second = item['boundaries']['paths']
        first['tests']['optional'] = {'skip': '无补充项可删'}
        second['tests']['plan'] = {'skip': '材料未涉及计划'}
        review(item)
        first['tests']['minimum']['matches']['D'] = '01'
        with self.assertRaisesRegex(ValueError, '未单独验证'):
            review(item)

    def test_choice_answer_may_use_equivalent_wording(self):
        item = sample()
        route = item['boundaries']['paths'][0]
        route.update(anchor='甲', focus='甲为红', pass_quote='甲的颜色为红色')
        item['checks']['A1']['links']['D'][0]['fragment'] = route['pass_quote']
        route['tests']['mismatch']['change'] = {'before': '红', 'after': '绿'}
        review(item)

    def test_punctuation_and_mixed_logic(self):
        # 在既定分组下，D=(甲或乙)且丙，E=(非甲且非乙)或非丙。
        d = [{}, {'join_before': '或者'}, {'logic_before': '且'}]
        e = [{}, {'join_before': '并且'}, {'join_before': '或'}]
        for raw in range(8):
            bits = f'{raw:03b}'
            self.assertEqual(evaluate(d, bits, 'D'), bits in ('011', '101', '111'))
            self.assertNotEqual(evaluate(d, bits, 'D'), evaluate(e, f'{7-raw:03b}', 'E'))
        with self.assertRaisesRegex(ValueError, '记录不全'):
            evaluate(e, '00', 'E')
        with self.assertRaisesRegex(ValueError, '缺明确'):
            evaluate([{}, {}], '01', 'E')


class Consistency(unittest.TestCase):
    def setUp(self):
        self.context = dict(task_id='T', revision='1', conditions='同题同工具', checks={'A1': {}, 'A2': {}})
        self.log = JudgmentLedger(self.context, 'freeze-1')

    def test_risks_and_verdicts_are_independent(self):
        grade = dict(A1=0, A2=0)
        self.log.register('原卷\r\n正文', None, grade, ['A1', 'A2'], 0)
        self.log.register('原卷\n正文', None, grade, ['A2', 'A1'], 0.0)
        for changed in [(grade, ['A1'], 0), ({'A1': 1, 'A2': 0}, ['A2'], 0),
                        (grade, ['A1', 'A2'], 0.1)]:
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, '同卷同条件'):
                self.log.register('原卷\n正文', None, *changed)

    def test_equivalent_record_digest(self):
        ledger = JudgmentLedger(self.context, 'freeze-1')
        self.log.register('原卷', None, {'A1': 1, 'A2': 0}, [], 3/13)
        ledger.register('原卷', None, {'A2': 0, 'A1': 1}, [], 0.2308)
        self.assertEqual(ledger.digest(), self.log.digest())
        ledger = JudgmentLedger(self.context, 'freeze-2')
        ledger.register('原卷', None, {'A2': 0, 'A1': 1}, [], 0.2308)
        self.assertNotEqual(ledger.digest(), self.log.digest())

    def test_process_evidence_is_not_the_answer(self):
        ledger = JudgmentLedger(self.context, 'freeze-1', ids=['A1', 'K1'], process={'K1'})
        case = dict(edit='改调用', evidence='初判依据', submission='原卷', actual='10', hits=[], final=0.5)
        ledger.trial(case, 'negative', 'K1')
        ledger.trial(dict(case, actual='1?', final=None), 'missing', 'K1')
        ledger.trial(dict(case, actual='11', final=1), 'boundary')
        ledger.register('原卷', None, {'A1': 1, 'K1': '?'}, [], None)
        ledger.register('原卷', 'a'*64, {'A1': 1, 'K1': 0}, [], 0.5)
        ledger.register('原卷', 'b'*64, {'A1': 1, 'K1': 1}, [], 1)
        with self.assertRaisesRegex(ValueError, '同卷同条件'):
            ledger.register('原卷', 'a'*64, {'A1': 1, 'K1': 1}, [], 1)

    def test_renamed_trial_and_relabelled_evidence(self):
        case = dict(edit='互换', evidence='记录一', submission='同卷', actual='00', hits=[], final=0)
        self.log.trial(case, 'boundary')
        with self.assertRaisesRegex(ValueError, '同卷同条件'):
            self.log.trial(dict(case, edit='另取卷号', evidence='记录二', hits=['A1', 'A2']), 'multi')
        with self.assertRaisesRegex(ValueError, '不同原文'):
            self.log.trial(dict(case, submission='另一卷'), 'boundary')


if __name__ == '__main__':
    unittest.main()
