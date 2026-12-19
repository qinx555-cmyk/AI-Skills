"""以同一合成记录比对制答交接、评分和影响回查，检查来源、题号登记及考点编号。"""
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

with patch.object(sys, 'argv', [sys.argv[0]]):
    import bench_loop_checks as fx
from evidence_trace import aliases


def source(fragment, version='v1', **extra):
    return dict(url='https://example.invalid/portal' + fragment, version=version, **extra)


class SourceIdentity(unittest.TestCase):
    def test_documents_and_pages(self):
        for first, second, together in [
            (source('#/articles/100'), source('#/articles/200'), False),
            (source('#page=1'), source('#page=2'), True),
            (source('#page=1'), source('#page=2', 'v2'), False),
            (source('?id=1#page=1'), source('?id=2#page=2'), False),
            (source('#page=1', document_id='x'), source('#page=2', document_id='y'), False),
            (source('#page=1', document_id='x', document_sha256='a'*64),
             source('#page=2', document_id='y', document_sha256='b'*64), False),
            (source('#/a', document_id='x'), source('#/b', document_id='x'), True),
            (source('#/a', document_sha256='a'*64), source('#/b', document_sha256='a'*64), True),
        ]:
            with self.subTest(first=first, second=second):
                found = aliases({'A': first, 'B': second}, ['A'])
                self.assertEqual(found, {'A', 'B'} if together else {'A'})

    def test_ambiguous_entry_and_transitive_identity(self):
        docs = {'A': source('#page=1', document_id='x', document_sha256='a'*64),
                'B': source('#page=2', document_id='y', document_sha256='b'*64),
                'C': source('#page=3'), 'D': source('#/another', document_id='x')}
        with self.assertRaisesRegex(ValueError, '归属待核'):
            aliases(docs, ['A'])
        docs['C']['document_sha256'] = 'a'*64
        self.assertEqual(aliases(docs, ['C']), {'A', 'C', 'D'})
        self.assertEqual(aliases(docs, ['B']), {'B'})
        docs['D']['document_sha256'] = 'c'*64
        with self.assertRaisesRegex(ValueError, '摘要冲突'):
            aliases(docs, ['A'])

    def check_all(self, root, a, r, reason=None, *, workbook_only=False):
        # 故障样本重新生成模拟审签和上下游摘要，避免被其他版本检查提前拦截。
        fx.review_record(root, a, requirements={k: text for k, text in zip(a['requirements'], '甲乙')})
        fx.put(root / 'up.json', a)
        r['upstream_sha256'] = fx.sha(root / 'up.json')
        if not reason:
            fx.attach_split(root,r,a)
        fx.put(root / 'down.json', r)
        commands = [(fx.down / 'check_release.py', 'down.json', 'answer.md', 'table.xlsx')]
        if not workbook_only:
            commands.insert(0, (fx.up / 'check_answer.py', 'up.json', 'answer.md'))
        for side in (fx.up, fx.down):
            commands.append((side / 'evidence_trace.py', 'down.json', '--impact', 'S1',
                             '--answer', 'answer.md', '--workbook', 'table.xlsx'))
        for script, *args in commands:
            # 各入口须独立查出错配，不能因前一次失败留下的复验要求而误判成功。
            with fx.probe_dir(root, reason is not None) as folder:
                cp = subprocess.run([sys.executable, '-B', script, *args], cwd=folder, text=True,
                                    capture_output=True, timeout=60)
            self.assertEqual(cp.returncode, int(reason is not None), (script, cp.stderr, cp.stdout))
            if reason:
                self.assertIn(reason, cp.stderr)
                self.assertNotIn('affected_weight', cp.stdout)
            elif '--impact' in args:
                result = json.loads(cp.stdout)
                self.assertEqual(result['sources'], ['S1'])
                self.assertEqual(result['criteria'], [fx.C001])
                self.assertEqual(result['affected_weight'], 5)
                self.assertFalse(result['freeze_checked'])

    def test_all_entry_points(self):
        for defect in ('control', 'authors', 'requirements', 'claims', 'conflict', 'missing-id', 'serial'):
            with self.subTest(defect=defect), TemporaryDirectory() as td:
                root = Path(td)
                a, r = fx.fixtures(root)
                reason = '占位'
                if defect == 'missing-id':
                    del a['task_identity']
                    reason = 'task_identity'
                elif defect == 'serial':
                    a['task_identity']['serial'] = '002'
                    reason = '题号与 task_identity'
                elif defect == 'authors':
                    a['authors'] = ['待核']
                elif defect == 'requirements':
                    for record in (a, r):
                        record['requirements'] = {'待核': record['requirements']['Q0'],
                                                  'Q1': record['requirements']['Q1']}
                elif defect == 'claims':
                    a['claims']['待核'] = a['claims'].pop('C0')
                    a['requirements']['Q0'] = ['待核']
                    for links in r['checks'][fx.C001]['links'].values():
                        links[0]['claim_ids'] = ['待核']
                else:
                    reason = '摘要冲突' if defect == 'conflict' else None
                    for i, record in enumerate(a['sources'].values()):
                        record.update(source(f'#page={i+1}', document_sha256=str(i)*64,
                                             document_id='x' if reason else f'doc-{i}'))
                    if defect == 'control':
                        fx.attach_fulltext(root, r, a)
                self.check_all(root, a, r, reason)

    def test_workbook_identity_before_impact(self):
        for sheet, changes, reason in [
            (fx.template.HOME, {'D19': fx.OTHER_TASK}, 'D19'),
            (fx.TASK, {'B1': fx.OTHER_TASK}, 'B1'),
            (fx.TASK, {'B4': 'S04_合成场景'}, 'B4'),
            (fx.TASK, {'B5': 'K22 test-lookup'}, 'B5'),
            (fx.TASK, {'B6': 'T2_方案设计'}, 'B6'),
            # 集合不变，仅交换同模块两行的编号，仍应拒绝给出影响权重。
            (fx.TASK, {'A14': fx.C004, 'A15': fx.C003}, '考点编号'),
        ]:
            with self.subTest(changes=changes), TemporaryDirectory() as td:
                root = Path(td)
                a, r = fx.fixtures(root)
                path = root / 'table.xlsx'
                with closing(load_workbook(path, rich_text=True)) as book:
                    for address, value in changes.items():
                        book[sheet][address] = value
                    total = fx.save_fixture(book, path)
                r['review']['rubric_sha256'] = fx.sha(path)
                fx.attach_pilot(root, r, total)
                self.check_all(root, a, r, reason, workbook_only=True)


if __name__ == '__main__':
    unittest.main()
