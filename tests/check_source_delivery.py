"""基于合成网页地址和工作簿的离线验收测试，不请求任何外部服务。"""
from pathlib import Path
import sys
import tempfile
import unittest

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from delivery_checks import verify_answer_delivery, verify_rubric_delivery


URL = 'https://example.invalid/paper(1)?a=2&b=3'
OTHER = 'https://example.invalid/db#/report/2'


def reviewed(*eids):
    return dict(checked='2026-01-02', evidence_ids=list(eids), finding='表 2 列出甲组人数，表注限定完成者。')


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'synthetic.xlsx'
        self.up = dict(
            requirements={'Q1': ['C1', 'C2']}, claims=dict(C1={}, C2=dict(supplement=True)),
            handoff=dict(mode='open'), cutoff='2025-12-31',
            sources={s: dict(url=u, accessed='2026-01-01', published='2025-12-01')
                     for s, u in [('S1', URL), ('S2', OTHER)]},
            evidence=dict(E1=dict(source_id='S1'), E2=dict(source_id='S1'), E3=dict(source_id='S2')))
        self.review = dict(source_checks=dict(S1=reviewed('E1', 'E2')))
        self.record = dict(
            task_id='T', requirements=dict(Q1=['A1']),
            checks=dict(A1=dict(links=dict(D=[dict(claim_ids=['C1'], evidence_ids=['E1'])],
                                          E=[dict(claim_ids=['C1'], evidence_ids=['E2'])]))),
            review=dict(scope_outline=dict(Q1=dict(scope='完成随访者', outline='仅见关联',
                                                   reason='A1 核对人群与归因限制', claim_ids=['C1'])),
                        source_checks=dict(S1=reviewed('E1', 'E2'))))
        self.book = Workbook()
        self.addCleanup(self.book.close)
        sheet = self.book.active
        sheet.title = 'T'
        sheet['B8'], sheet['B9'] = '限完成随访者。', '仅见关联，未证实因果。'
        sheet['A12'], sheet['B12'], sheet['H12'] = 'A1', 'A_事实', 'S1 ' + URL

    def check(self, answer_urls=None):
        self.book.save(self.path)
        verify_rubric_delivery(self.record, self.up, self.path, answer_urls or set())

    def test_markdown_pdf_and_date_after_cutoff(self):
        urls = verify_answer_delivery(self.up, f'[S1]({URL}#page=3)。', self.review)
        self.assertEqual(urls, {URL})
        self.book.active['H12'] = 'S1 表 2，见答案来源索引'
        self.check(urls)
        with self.assertRaisesRegex(ValueError, '公开网址'):
            self.check()

    def test_url_identity(self):
        for target in (URL + '&v=4', URL + '#/other', 'https://', OTHER.replace('/2', '/1')):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, '链接|网址'):
                verify_answer_delivery(self.up, target, self.review)

    def test_review_record(self):
        for change in [dict(checked='2025-12-01'), dict(checked='2026-02-30'),
                       dict(checked='2999-01-01'), dict(finding='可打开'),
                       dict(evidence_ids=['E1', 'E3']), dict(evidence_ids=['E2']),
                       dict(evidence_ids=['E1', 'E2', 'E2'])]:
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'S1'):
                item = dict(reviewed('E1', 'E2'), **change)
                verify_answer_delivery(self.up, URL, {'source_checks': {'S1': item}})

    def test_scope_and_outline(self):
        self.check()
        item = self.record['review']['scope_outline']['Q1']
        for key, value in [('scope', '所有入组者'), ('outline', '已证实因果'), ('reason', '已核'),
                           ('claim_ids', ['C2']), ('claim_ids', ['C7'])]:
            with self.subTest(key=key, value=value):
                old = item[key]
                item[key] = value
                with self.assertRaisesRegex(ValueError, 'Q1'):
                    self.check()
                item[key] = old

    def test_hyperlink_target_and_formula(self):
        cell = self.book.active['H12']
        cell.hyperlink = URL
        self.check()
        cell.hyperlink = OTHER
        with self.assertRaisesRegex(ValueError, 'A1 H'):
            self.check()
        cell.hyperlink = None
        cell.value = f'=HYPERLINK("{URL}","S1 表2")'
        self.check()
        cell.value = f'=HYPERLINK("{OTHER}","S1 表2")'
        with self.assertRaisesRegex(ValueError, 'A1 H'):
            self.check({URL})

    def test_mixed_and_dynamic_links(self):
        cell = self.book.active['H12']
        cell.value = '=HYPERLINK(B1,"S1 结果")'
        with self.assertRaisesRegex(ValueError, '公式'):
            self.check({URL})
        cell.value = 'S1 表 2'
        cell.hyperlink = 'htps://example.invalid/typo'
        with self.assertRaisesRegex(ValueError, '原生链接'):
            self.check({URL})
        cell.hyperlink = None
        self.record['checks']['A1']['links']['D'][0]['evidence_ids'].append('E3')
        self.record['review']['source_checks']['S2'] = reviewed('E3')
        cell.value = f'S1 {URL}\nS2 {OTHER}'
        self.check()
        cell.value = f'S1 {OTHER}\nS2 {URL}'
        with self.assertRaisesRegex(ValueError, '标记不符'):
            self.check()

    def test_independent_rubric_review(self):
        self.record['review'].pop('source_checks')
        with self.assertRaisesRegex(ValueError, 'source_checks'):
            self.check({URL})

    def test_local_sources(self):
        self.book.active['H12'] = 'S1 题内表格'
        self.up['handoff']['mode'] = 'prompt'
        self.up['sources']['S1']['url'] = 'prompt:table-1'
        self.record['review'].pop('source_checks')
        self.check()
        self.assertEqual(verify_answer_delivery(self.up, '仅据题内材料', {}), set())
        self.up['handoff']['mode'] = 'attachment'
        self.up['sources']['S1']['url'] = 'materials/table-1.pdf'
        self.book.active['H12'].hyperlink = 'materials/table-1.pdf'
        self.check()


if __name__ == '__main__':
    unittest.main()
