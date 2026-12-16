"""用判定所见原句核对复算的百分数，确保正负号、数字及单位来自同一处。"""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
UP = ROOT / 'benchmark-method-design' / 'scripts'
DOWN = ROOT / 'ls-research-rubric' / 'scripts'
sys.path.insert(0, str(UP))
from evidence_trace import fields
from review_checks import calculate


def verify(quote, numerator='8', result='20', unit='%', *, excerpt=None,
           denominator='40', denominator_unit=None):
    evidence = {'row': {'excerpt': excerpt or f'原表 {numerator}/40'}}
    inputs = [dict(evidence_id='row', value=value) for value in (numerator, denominator)]
    if denominator_unit is not None:
        inputs[1]['unit'] = denominator_unit
    calc = dict(op='percent', inputs=inputs, result=result, unit=unit,
                places=len(result.partition('.')[2]))
    calculate(dict(calculation=calc, quote=quote, evidence_ids=['row']), evidence, ROOT, fields)


def ratio(top, bottom, result, unit='无量纲', *, denominator='40', same_row=False):
    raw = [f'8 {top}'.strip(), f'{denominator} {bottom}'.strip()]
    inputs = [dict(value='8', evidence_id='A'),
              dict(value=denominator, evidence_id='A' if same_row else 'B')]
    for row, u in zip(inputs, (top, bottom)):
        if u:
            row['unit'] = u
    captures = {'A': ' / '.join(raw)} if same_row else {'A': raw[0], 'B': raw[1]}
    evidence = {k: dict(excerpt=v) for k, v in captures.items()}
    calc = dict(op='ratio', inputs=inputs, unit=unit, result=result, places=len(result.partition('.')[2]))
    quote = '比值为 ' + result + ('' if unit == '无量纲' else ' ' + unit)
    calculate(dict(calculation=calc, quote=quote, evidence_ids=list(evidence)),
              evidence, ROOT, fields, captures=captures, body=quote)


class TestPercentClaims(unittest.TestCase):
    def test_both_workflows_use_the_same_check(self):
        self.assertEqual((UP / 'review_checks.py').read_bytes(),
                         (DOWN / 'review_checks.py').read_bytes())

    def test_integer_decimal_and_sign(self):
        for quote, numerator, result in [
            ('共20件，占20%', '8', '20'),
            ('占20 ％。', '8', '20'),
            ('增幅 22.5%', '9', '22.5'),
            ('变化为 -20 %', '-8', '-20'),
            ('变化为 −22.5％', '-9', '-22.5'),
            ('变化为 0%', '0', '0'),
        ]:
            with self.subTest(quote=quote):
                verify(quote, numerator, result)

    def test_wrong_occurrence_or_unit(self):
        for quote in ['共20件，占120%', '共20件，占1.20％', '共20件，占-20%',
                      '占−20%', '占－20％', '占１20％', '占20.5%', '占20‰',
                      '比例20个百分点', '占20%%', '占20\n%']:
            with self.subTest(quote=quote):
                with self.assertRaisesRegex(ValueError, '百分数与单位不符'):
                    verify(quote)
        with self.assertRaisesRegex(ValueError, '百分数与单位不符'):
            verify('占20%', unit='件')

    def test_wrong_decimal_or_negative_value(self):
        with self.assertRaisesRegex(ValueError, '百分数与单位不符'):
            verify('均值22.5，占122.5%', '9', '22.5')
        with self.assertRaisesRegex(ValueError, '百分数与单位不符'):
            verify('变化为20%', '-8', '-20')
        with self.assertRaisesRegex(ValueError, '独立复算不符'):
            verify('占21%', '8', '21')

    def test_change_only_source_then_restore_inputs(self):
        verify('占20%', excerpt='甲组 8/40')
        for raw in ('40,000', '４０，０００', '40\u202f000', '40, 000'):
            with self.subTest(raw=raw):
                excerpt = '甲组 8/' + raw
                with self.assertRaisesRegex(ValueError, '原数不在留证摘录'):
                    verify('占20%', excerpt=excerpt)
                verify('占0.02%', result='0.02', denominator='40000', excerpt=excerpt)
        verify('占12.5%', numerator='1250.5', denominator='10004', result='12.5',
               excerpt='1,250.5/10,004')

    def test_sign_belongs_to_number(self):
        with self.assertRaisesRegex(ValueError, '百分数与单位不符'):
            verify('占− 20%')
        with self.assertRaisesRegex(ValueError, '原数不在留证摘录'):
            verify('占20%', excerpt='− 8/40')
        verify('占− 20%', '-8', '-20', excerpt='− 8/40')

    def test_wrong_unit_and_adjacent_row(self):
        for excerpt in ('8/40.5', '8/40,00', '8/40%', '8/40 ％', '8/40‰',
                        '8/40 000', '甲组 8/40,000\n乙组 7/40', '甲组 8/40,000，乙组 7/40'):
            with self.subTest(excerpt=excerpt), self.assertRaisesRegex(ValueError, '原数不在留证摘录|多组分数'):
                verify('占20%', excerpt=excerpt)
        verify('占20%', excerpt='8人/40人', denominator_unit='人')
        with self.assertRaisesRegex(ValueError, '原数不在留证摘录'):
            verify('占20%', excerpt='8人/40件', denominator_unit='人')
        with self.assertRaisesRegex(ValueError, '原数不在留证摘录'):
            verify('占20%', excerpt='8 mg/40 mg/kg', denominator_unit='mg')


    def test_distinct_operands_and_their_order(self):
        verify('占100%', denominator='8', result='100', excerpt='甲组8/8')
        for raw, d, result in [('甲组40/8', '40', '20'), ('甲组8/40', '8', '100'),
                               ('甲组8人/40,000人（其中40人）', '40', '20'),
                               ('甲组8人/40,000人，乙组7人/40人', '40', '20')]:
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, '对应分子|多组分数'):
                verify('占'+result+'%', denominator=d, result=result, excerpt=raw)
        verify('占0.02%', denominator='40000', result='0.02', excerpt='甲组8人/40,000人')

    def test_derived_units(self):
        for suffix in ('mg / kg', 'mg／kg', 'mg²', 'mg·h', 'mg / d', 'mg kg⁻¹'):
            with self.subTest(suffix=suffix), self.assertRaisesRegex(ValueError, '原数不在'):
                verify('占20%', excerpt='8/40 '+suffix, denominator_unit='mg')
        for raw in ('8/40×10³', '8/40 kg'):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, '原数不在'):
                verify('占20%', excerpt=raw)
        with self.assertRaisesRegex(ValueError, '百分数与单位不符'):
            verify('占20%/年')

    def test_calculated_units(self):
        rows = [dict(evidence_id='E', value=x, unit='mg') for x in ['8', '40']]
        inp = {'E': dict(excerpt='8 mg、40 mg')}
        for op, value, unit, bad in [('sum','48','mg','48 g'), ('ratio','0.2','倍','0.2%'),
                                     ('difference','-32','mg','-32 mg/kg')]:
            calc = dict(op=op, result=value, unit=unit, inputs=rows, places=len(value.partition('.')[2]))
            item = dict(calculation=calc, quote=value+' '+unit, evidence_ids=['E'])
            calculate(item, inp, ROOT, fields)
            with self.subTest(op=op), self.assertRaisesRegex(ValueError, '结果或单位'):
                calculate(dict(item, quote=bad), inp, ROOT, fields)

    def test_dimensionless_ratio_converts_before_rounding(self):
        ratio('', '', '0.2')
        ratio('mg', 'mg', '0.2000')
        for same_row in (False, True):
            with self.subTest(same_row=same_row):
                ratio('mg', 'g', '0.0002', same_row=same_row)
                with self.assertRaisesRegex(ValueError, '独立复算不符，应为 0.0002'):
                    ratio('mg', 'g', '0.2000', same_row=same_row)
        ratio('g', 'mg', '200', '倍')
        ratio('mg', 'g', '0.0003', denominator='32')  # 0.00025 按四位小数四舍五入
        for micro in ('µ', 'μ', 'u'):
            ratio(micro + 'g', 'mg', '0.0002')
            ratio('mL', micro + 'L', '200')
        with self.assertRaisesRegex(ValueError, '分母为零'):
            ratio('mg', 'g', '0', denominator='0')

    def test_quotient_units_and_unsupported_conversions(self):
        ratio('mg', 'mL', '0.2', 'mg/mL')
        ratio('mg', 'kg', '0.2', 'mg / kg')
        ratio('mg', 'kg', '0.0000002')
        ratio('mg', '', '0.2', 'mg')
        for top, bottom, unit in [
            ('mg', 'mL', '无量纲'), ('mg', 'G', '倍'), ('mg', 'mg/kg', '倍'),
            ('mg', '', '无量纲'), ('', 'mg', '无量纲'), ('mg', 'kg', 'mg/g'),
            ('mg', 'g', '毫克'), ('mg', 'g', '%'),
        ]:
            with self.subTest(top=top, bottom=bottom, unit=unit), self.assertRaisesRegex(ValueError, 'external'):
                ratio(top, bottom, '0.2', unit)

    def test_ratio_cannot_hide_printed_units(self):
        calc = dict(op='ratio', result='0.2', unit='无量纲', places=1,
                    inputs=[dict(evidence_id='E', value=x) for x in ('8', '40')])
        item = dict(calculation=calc, quote='比值为 0.2', evidence_ids=['E'])
        for excerpt in ('8 mg / 40 g', '8mg/40g'):
            with self.subTest(excerpt=excerpt), self.assertRaisesRegex(ValueError, '原数不在留证摘录'):
                calculate(item, {'E': dict(excerpt=excerpt)}, ROOT, fields)

    def test_repeated_number_in_answer(self):
        calc = dict(op='percent', result='20', unit='%', places=0,
                    inputs=[dict(evidence_id='E', value=x) for x in ['8', '40']])
        item = dict(calculation=calc, quote='20%', evidence_ids=['E'])
        calculate(item, {'E':dict(excerpt='8/40')}, ROOT, fields, body='另项为120%，目标项为20%。')


if __name__ == '__main__':
    unittest.main()
