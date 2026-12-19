"""离线验证精简后的派题、未审记录、1211 生成及可独立复制的来源。"""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
import check_source_delivery as delivery
with patch.object(sys, 'argv', [sys.argv[0]]):
    import bench_loop_checks as fx

sys.path.insert(0, str(fx.up))
from assignment import assignment
from check_question import CHECKS
from prepare_record import answer_record, question_record, receipt
from build_1211 import _render as build, blank, format_sources
from prepare_checks import table, boundary, locked
from delivery_checks import source_urls, verify_rubric_delivery
from evidence_trace import digest

ROOT = Path(__file__).resolve().parents[1]
FIRST = 'https://example.invalid/journals/Study%20A-2026.pdf?version=1&source=paper#page=3'
SECOND = 'https://example.invalid/trials#/record/2'
TEXT = f'[S1] 合成研究报告 2026 表 1\n{FIRST}\n[S2] 合成登记记录 2 结果\n{SECOND}'


def specification():
    data = blank()
    data.update(task_id='S03-K01-T1-002', title='样表中甲的代号',
                question='依合成资料写出甲的代号。', scenario='S03_合成场景',
                skill='未指定', type='T1_信息综合', scope='只查甲在表 1 的一行。',
                outline='甲的代号为 X7。', weights={'A': 5, 'L': 1})
    data['rows'][0].update({'id':'', 'title':'甲的代号', 'pass':'说明“甲的代号为 X7”。同义改写可接受。',
                          'fail':'未说明甲的代号，或给出错误代号。', 'facts':'甲的代号为 X7。', 'sources':TEXT})
    return data


class Tools(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_phase_reader(self):
        from bench_shared.guide import guide, PHASES
        for name in PHASES:
            self.assertIn(".md】", guide(name))
        self.assertNotIn("六答一裁",guide("question"))
        self.assertNotIn("版本比较与独立设计",guide("design"))
        self.assertIn("判卷",guide("calibrate"))
        self.assertIn("pilot_manual.py", guide("pilot"))
        self.assertNotIn("pilot_api.py run", guide("pilot"))
        self.assertIn("--write-manifest",guide("release"))

    def test_role_assignment(self):
        for i in '123':
            free, standard = assignment('A'+i), assignment('B'+i)
            self.assertNotIn('十二步', free)
            self.assertNotIn('S01', free)
            self.assertEqual(len(re.findall(r'\| S\d\d \|', standard)), 12)
            for task in (free, standard):
                self.assertNotIn('交卷后主控', task)
                self.assertNotIn('trace.md', task)
        with self.assertRaises(ValueError):
            assignment('C1')

    def test_record_has_no_signoff(self):
        original, question, baseline = [self.root/n for n in ('original', 'question', 'baseline')]
        for file in (original, question, baseline):
            file.write_text(file.name+' 甲？', encoding='utf-8')
        for role in CHECKS:
            record = question_record(role, original, question, baseline)
            self.assertEqual(set(record['checks']), set(CHECKS[role]))
            self.assertFalse(record['approved'])
            self.assertEqual(record['question_sha256'], fx.sha(question))
            self.assertTrue(all(c==dict(status='待核', reason='') for c in record['checks'].values()))
        registration = dict(scene='S03', skills=['K01'], task_type='T1', serial='001',
                            type_reason='按样表综合两项记录', source='合成任务目录第1项')
        (self.root/'task_identity.json').write_text(json.dumps(registration), encoding='utf-8')
        a = answer_record(fx.TASK, 'v1', original, question, 'synthesis', ['Q1', 'Q2'])
        self.assertEqual(a['task_identity'], registration)
        self.assertFalse({'evaluation','minimum_answer','minimum_by_need'} & a['handoff'].keys())
        self.assertNotIn('openness',a)
        self.assertFalse(a['review']['approved'])
        self.assertEqual(receipt(self.root,'original')['sha256'], fx.sha(original))
        with self.assertRaises(ValueError):
            receipt(self.root, str(original))
        with self.assertRaises(ValueError):
            answer_record(fx.TASK, 'v1', original, question, 'direct', ['Q1', 'Q1'])

    def test_both_cli_paths(self):
        path = self.root/'record.json'
        record = {'review':{},'question':'测试'}
        path.write_text(json.dumps(record), encoding='utf-8')
        for side in (fx.up, fx.down):
            result = subprocess.check_output([sys.executable, '-B',side/'evidence_trace.py', path],
                                             cwd=self.root, text=True)
            self.assertEqual(result.strip(), digest(record))

    def test_workbook_round_trip(self):
        data, out = specification(), self.root/'new.xlsx'
        report = build(data, out)
        self.assertEqual((report['total'],report['rows'],report['k_weight']), (8,4,3))
        self.assertFalse(report['approved'])
        with self.assertRaises(FileExistsError):
            build(data, out)
        moved = self.root/'separate'
        moved.mkdir()
        path = moved/'portable.xlsx'
        shutil.move(out, path)
        with closing(load_workbook(path)) as book:
            h,t = book.worksheets
            self.assertEqual(t['H12'].value, TEXT)
            self.assertTrue(t['H12'].alignment.wrap_text)
            self.assertEqual(source_urls(t['H12'].value),[FIRST,SECOND])
            self.assertIsNone(t['H12'].hyperlink)
            self.assertEqual(t['F12'].value, '["output.md"]')
            self.assertEqual(h['C30'].value, 3)
            self.assertIn(t.title, h['D20'].value)
            self.assertEqual([t[f'A{i}'].value for i in (13,14,15)], [f'{t.title}-C{i:03d}' for i in (2,3,4)])
        plan = table(path)
        self.assertEqual(plan['review']['rubric_sha256'], sha256(path.read_bytes()).hexdigest())
        self.assertFalse(plan['review']['approved'])
        first_id = data['task_id'] + '-C001'
        self.assertEqual(plan['checks'][first_id]['source'], TEXT)
        self.assertEqual(set(plan['fairness']['rows']), {first_id})
        self.assertFalse(plan['checks'][first_id]['aligned'])

    def test_block_local_and_bad_input(self):
        for s in ('file:///Users/alice/x.pdf', 'C:\\tmp\\study.pdf', '/Users/alice/a',
                  'https://localhost/a', 'https://127.0.0.1/a', 'https://user:password@example.org',
                  FIRST+' '+SECOND):
            with self.subTest(s=s), self.assertRaises(ValueError):
                source_urls(s)
        data = specification()
        data['weights'].pop('A')
        with self.assertRaises(ValueError):
            build(data, self.root/'bad.xlsx')
        self.assertFalse((self.root/'bad.xlsx').exists())

    def test_lock_and_cases(self):
        self.assertEqual(len(boundary('group')['tests']),5)
        self.assertIn('optional',boundary('choice')['tests'])
        self.assertIn('plan',boundary('unknown')['tests'])
        _,record = fx.fixtures(self.root)
        file = self.root/'record.json'
        fx.put(file,record)
        plan = locked(file)
        self.assertEqual(len(plan['by_paper']),3)
        self.assertEqual(plan['crosscheck'].keys(), record['checks'].keys())
        self.assertTrue(all(not r['finding'] for r in plan['crosscheck'].values()))
        record['pilot']['trials'][0]['ballots'].clear()
        fx.put(file,record)
        with self.assertRaises(ValueError):
            locked(file)

    def test_split_urls_without_editing_them(self):
        self.assertEqual(format_sources(TEXT), TEXT)
        self.assertEqual(format_sources(TEXT.replace("\nhttps", " https")), TEXT)
        with self.assertRaises(ValueError):
            format_sources("S1 " + FIRST + " 备注")

    def test_only_claimed_answer_sources_required(self):
        item = delivery.DeliveryTest()
        try:
            item.setUp()
            item.up["claims"] = {"C1": {"evidence_ids": ["E1"]}}
            delivery.verify_answer_delivery(item.up, delivery.URL, item.review, portable=True)
            with self.assertRaisesRegex(ValueError, "原始公开网址"):
                delivery.verify_answer_delivery(item.up, "S1 见本机文档", {}, portable=True)
        finally:
            item.doCleanups()

    def test_portability_gate(self):
        item = delivery.DeliveryTest()
        try:
            item.setUp()
            up, record = item.up, item.record
            up['sources']['S1']['url'] = FIRST
            up['sources']['S2']['url'] = SECOND
            record['checks']['A1']['links']['D'][0]['evidence_ids'].append('E3')
            record['review']['source_checks']['S2'] = delivery.reviewed('E3')
            def verify(value):
                item.book.active['H12'] = value
                item.book.save(item.path)
                verify_rubric_delivery(record, up, item.path, {FIRST, SECOND}, portable=True)
            verify(TEXT)
            for s in ('S1 S2 见答案', TEXT.replace(SECOND, ''), TEXT.replace('%20','%21'),
                      TEXT.replace(FIRST,'file:///Users/alice/f.pdf'),
                      f'[S2]\n{FIRST}\n[S1]\n{SECOND}', f'=HYPERLINK("{FIRST}","S1 原件")'):
                with self.subTest(text=s), self.assertRaises(ValueError):
                    verify(s)
            up['handoff']['mode'] = 'prompt'
            with self.assertRaises(ValueError):
                verify("S1 S2 见答案")
            up['handoff']['mode'] = 'open'
            up['sources']['S2']['url'] = '/Users/alice/f.pdf'
            with self.assertRaisesRegex(ValueError, '原始公开网址'):
                verify(TEXT.split('[S2]')[0])
        finally:
            item.doCleanups()

    def test_project_docs(self):
        areas=[fx.up.parent,fx.down.parent,ROOT/'bench_shared']
        for area in areas:
            for path in area.rglob('*.md'):
                text=path.read_text(encoding='utf-8')
                for link in re.findall(r'\]\(([^)\n]+)\)',text):
                    if '://' in link:
                        continue
                    name,_,anchor=link.partition('#')
                    target=path.parent/name if name else path
                    self.assertTrue(target.is_file(), (path,link))
                    if anchor:
                        dest=target.read_text(encoding='utf-8')
                        titles=[t.replace(' ','-').lower() for t in re.findall(r'^#+ (.+)$',dest,re.M)]
                        self.assertTrue(f'id="{anchor}"' in dest or anchor.lower() in titles,(path,link))


if __name__ == '__main__':
    unittest.main()
