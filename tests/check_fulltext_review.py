"""用临时合成原件检查盲读隔离、全文留证及揭盲后的双向比对。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, 'argv', [sys.argv[0]]):
    import bench_loop_checks as fx
from fulltext_review import blind_packet, canonical, read, verify_fulltext


class FulltextTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.up, self.record = fx.fixtures(self.root)
        self.audit = self.record['review']['fulltext_review']
        self.blind = read(self.root / 'blind.json')
        self.source = self.blind['sources']['S0']
        self.check = self.audit['sources']['S0']
        self.text = self.root / self.source['fulltext']['path']

    def seal(self):
        path = self.root / 'blind.json'
        fx.put(path, self.blind, seal=False)
        self.audit['extraction']['sha256'] = fx.sha(path)

    def verify(self):
        verify_fulltext(self.record, self.root, self.up)

    def open_search(self):
        self.up['handoff']['mode'] = 'open'
        self.blind.update(packet_sha256=canonical(blind_packet(self.up)),
                          search=[dict(tool='样表检索', query='样表甲 颜色复测', result='核查两条，仅一期在范围内')])
        self.seal()

    def test_packet_omits_prior_conclusions_and_locators(self):
        self.up['sources']['S0'].update(title='预选主题', url='https://example.org/doc#page=54')
        self.up['sources']['S1']['url'] = 'https://example.org/app#/doc/5'
        packet = blind_packet(self.up)
        self.assertEqual(set(packet), {'task_id', 'question', 'cutoff', 'mode', 'retrieval', 'sources'})
        self.assertEqual(packet['sources']['S0'], dict(url='https://example.org/doc', version='v1'))
        self.assertTrue(packet['sources']['S1']['url'].endswith('#/doc/5'))
        self.assertNotIn('预选主题', json.dumps(packet, ensure_ascii=False))

    def test_closed_and_open(self):
        self.verify()
        self.open_search()
        self.verify()
        del self.blind['search']
        self.seal()
        with self.assertRaisesRegex(ValueError, '反向查证'):
            self.verify()

    def test_only_excerpts_are_not_fulltext(self):
        self.open_search()
        self.text.write_text('甲为红', encoding='utf-8')
        self.source['sections'][0]['through_line'] = 1
        self.source['fulltext']['sha256'] = fx.sha(self.text)
        self.seal()
        with self.assertRaisesRegex(ValueError, '只有上游摘录'):
            self.verify()

    def test_missing_or_unread_source(self):
        self.source['complete'] = False
        self.seal()
        with self.assertRaisesRegex(ValueError, '未完整通读'):
            self.verify()
        del self.blind['sources']['S0']
        self.seal()
        with self.assertRaisesRegex(ValueError, '全部原件'):
            self.verify()

    def test_incomplete_sections(self):
        for start, stop in ((1, 1), (2, 2), (1, 3)):
            with self.subTest(start=start, stop=stop):
                self.source['sections'][0].update(from_line=start, through_line=stop)
                self.seal()
                with self.assertRaisesRegex(ValueError, '末行|断档'):
                    self.verify()

    def test_tamper_and_stale(self):
        self.blind['reader'] = 'another'
        fx.put(self.root / 'blind.json', self.blind, seal=False)
        with self.assertRaisesRegex(ValueError, '摘要不符'):
            self.verify()
        self.seal()
        self.text.write_text('已改动', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '摘要不符'):
            self.verify()
        self.up['sources']['S0']['version'] = 'v2'
        with self.assertRaisesRegex(ValueError, '原件版本'):
            self.verify()

    def test_reader_collision(self):
        for name in (' DRAFT', 'other-test', 'UP-review', 'builder', 'judge1',
                     self.record['pilot']['trials'][0]['solver']):
            with self.subTest(name=name):
                self.blind['reader'] = name
                self.seal()
                with self.assertRaisesRegex(ValueError, '不独立'):
                    self.verify()

    def test_reference_must_match_independent_text(self):
        self.source['items']['F1']['quote'] = '甲不为红'
        self.seal()
        with self.assertRaisesRegex(ValueError, '无法.*定位'):
            self.verify()
        self.up['evidence']['E0']['excerpt'] = '乙为绿'
        with self.assertRaisesRegex(ValueError, '上游原句'):
            self.verify()

    def test_counter_contradicts_unqualified_answer(self):
        self.text.write_text('颜色样表，限本批次。\n甲为红\n复测时甲为绿', encoding='utf-8')
        self.source['fulltext']['sha256'] = fx.sha(self.text)
        self.source['sections'].append(dict(from_line=3, through_line=3, locator='附注', finding='复测时变色'))
        self.source['items']['F2'] = dict(quote='复测时甲为绿', locator='附注', scope='复测',
                                          observation='复测与首次记录不一致', polarity='counter')
        self.seal()
        with self.assertRaisesRegex(ValueError, '未逐条处置'):
            self.verify()
        self.check['items']['F2'] = dict(outcome='reconciled', evidence_ids=['E2'], reason='答案应区分两次结果')
        self.up['evidence']['E2'] = dict(source_id='S0', excerpt='复测时甲为绿')
        with self.assertRaisesRegex(ValueError, '差异的处置'):
            self.verify()
        self.check.update(status='resolved', omissions='初稿漏掉复测', selectivity='初稿只取首次结果',
                          counterevidence='附注明确复测时为绿色', resolution='补入复测结果并区分两次测量，核对修订判据')
        with self.assertRaisesRegex(ValueError, '判分的影响'):
            self.verify()
        self.check['items']['F2']['impact'] = '首次红色只能用于首次测量，不能以该结果否定复测绿色'
        self.verify()
        self.audit['issues'] = ['复测与首次的适用性仍待查']
        with self.assertRaisesRegex(ValueError, '未决问题'):
            self.verify()

    def test_reverse_check_and_wrong_source(self):
        self.check['items']['F1']['evidence_ids'] = ['E1']
        with self.assertRaisesRegex(ValueError, '跨来源'):
            self.verify()
        self.check['items']['F1'].update(outcome='excluded', evidence_ids=[])
        with self.assertRaisesRegex(ValueError, '上游证据未反查'):
            self.verify()

    def test_three_specific_findings_required(self):
        for field in ('omissions', 'selectivity', 'counterevidence'):
            with self.subTest(field=field), patch.dict(self.check, {field: '已核'}):
                with self.assertRaisesRegex(ValueError, field):
                    self.verify()
        self.check['omissions'] = self.check['selectivity']
        with self.assertRaisesRegex(ValueError, '分别说明'):
            self.verify()
        self.check.update(omissions='无遗漏', selectivity='未发现选择性引用', counterevidence='未见相反证据。')
        with self.assertRaisesRegex(ValueError, '分别说明'):
            self.verify()


if __name__ == '__main__':
    unittest.main()
