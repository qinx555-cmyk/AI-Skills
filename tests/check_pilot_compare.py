"""逐项复判对照的离线合成样例。只在临时目录内读写。"""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric' / 'scripts'))
from pilot_compare import draft, snapshot, verify


class Comparison(unittest.TestCase):
    def save(self, name, value):
        raw = json.dumps(value).encode()
        (self.root / name).write_bytes(raw)
        return dict(path=name, sha256=sha256(raw).hexdigest())

    def version(self, revision, changed=False):
        batch = self.save(revision, dict(revision=revision))
        trials = []
        weights = {'Risk': 3 if changed else 2, 'New' if changed else 'Old': 3, 'K': 1, 'L': 1}
        for slot in 'CBA' if changed else 'ABC':
            run_id = slot * 32
            # 三份独立原卷可以同文，卷号仍须一一对应。
            submission = self.save(slot, '蓝色，但来源有误。')
            key = revision + slot
            verdicts = dict.fromkeys(weights, 1)
            verdicts['K'] = '?' if slot == 'C' or (slot == 'B' and not changed) else 1
            verdicts['Risk'] = int(slot == 'B' and changed)
            hits = {} if verdicts['Risk'] else {'Risk': '来源有误' if changed else '蓝色'}
            votes = {j: self.save(key + j, dict(judge=j, run_id=run_id, batch_sha256=batch['sha256']))
                     for j in ('J1', 'J2', 'J3')}
            total = sum(weights.values())
            cap = 0.4 if changed else 0.5
            raw = None if verdicts['K'] == '?' else total - (weights['Risk'] if hits else 0)
            final = None if raw is None else min(raw / total, cap if hits else 1)
            grade = self.save(key, dict(run_id=run_id, batch_sha256=batch['sha256'],
                                        submission_sha256=submission['sha256'], verdicts=verdicts,
                                        hits=hits, raw=raw, total=total, final=final))
            trials.append(dict(model='manual-' + slot, run_id=run_id, submission=submission,
                               ballots=votes, grade=grade))
        record = dict(task_id='t1', revision=revision, pilot=dict(trials=trials, batch=batch))
        return snapshot(record, self.root, weights, {'Risk': cap})

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.old = self.version('v1')
        self.new = self.version('v2', changed=True)
        self.form = draft(self.old, self.new)
        for slot, paper in self.form['papers'].items():
            for key, row in [('总分', paper['score']), *paper['rows'].items()]:
                row.update(conclusion=f'{slot} 卷 {key} 依修订后的判据核对原句', resolved=True)
                if 'basis' in row:
                    row['basis'] = f'{slot} 卷的依据见 {key} 对应表格'

    def test_union_and_stable_seats(self):
        a, b, c = (self.form['papers'][slot] for slot in 'ABC')
        self.assertEqual(set(a['rows']), {'New', 'Old', 'Risk', 'K', 'L'})
        self.assertIsNone(a['rows']['Old']['after'])
        self.assertIsNone(b['rows']['New']['before'])
        self.assertEqual(a['rows']['Risk']['after'], dict(weight=3, cap=0.4, verdict=0, hit='来源有误'))
        self.assertEqual(b['rows']['K']['before']['verdict'], '?')
        self.assertEqual(b['rows']['K']['after']['verdict'], 1)
        self.assertEqual(b['score']['after']['final'], 1)
        self.assertIsNone(c['score']['after']['raw'])
        self.assertNotIn('basis', c['rows']['K'])
        verify(self.old, self.new, json.loads(json.dumps(self.form)))

    def test_unchanged_requires_conclusion_and_new_votes(self):
        same = self.version('v3')
        form = draft(self.old, same)
        for paper in form['papers'].values():
            for row in [paper['score'], *paper['rows'].values()]:
                self.assertNotIn('basis', row)
                row.update(conclusion='对照同一处原句，判定仍成立', resolved=True)
        verify(self.old, same, form)
        form['papers']['C']['rows']['K']['conclusion'] = '同上'
        with self.assertRaisesRegex(ValueError, '结论'):
            verify(self.old, same, form)

    def test_rule_changed_even_when_all_scores_match(self):
        same = self.version('v3')
        self.old['criteria']['Risk'] = {'D': [['', '颜色正确']]}
        same['criteria']['Risk'] = {'D': [['', '对象和颜色对应']]}
        form = draft(self.old, same)
        self.assertIn('Risk', form['criteria_changes'])
        for paper in form['papers'].values():
            self.assertIn('basis', paper['rows']['Risk'])
            self.assertNotIn('basis', paper['rows']['L'])

    def test_wrong_identity_or_old_receipts(self):
        for key in ('task_id', 'revision', 'batch_sha256', 'submission_sha256', 'run_id',
                    'ballot', 'grade', 'duplicate', 'missing'):
            new = deepcopy(self.new)
            a, b = new['papers']['A'], new['papers']['B']
            old = self.old['papers']['C']
            if key == 'task_id':
                new[key] = 't2'
            elif key in ('revision', 'batch_sha256'):
                new[key] = self.old[key]
            elif key in ('submission_sha256', 'run_id'):
                a[key] = 'f' * len(a[key])
            elif key == 'grade':
                a['grade'] = old['grade']
            elif key == 'ballot':
                a['ballots']['J2'] = dict(old['ballots']['J3'], path='renamed')
            elif key == 'duplicate':
                b['ballots']['J2'] = a['ballots']['J2']
            else:
                del b['ballots']['J2']
            with self.subTest(key=key), self.assertRaises(ValueError):
                draft(self.old, new)

    def test_unresolved_or_unsubstantiated(self):
        for key, value in [('conclusion', ' '), ('resolved', False), ('resolved', 1),
                           ('basis', '待核'), ('basis', 'TODO')]:
            form = deepcopy(self.form)
            form['papers']['A']['rows']['Risk'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                verify(self.old, self.new, form)

    def test_missing_or_tampered_comparison(self):
        for key in ('paper', 'score', 'row', 'extra', 'batch', 'type', 'cap'):
            form = deepcopy(self.form)
            paper = form['papers']['B']
            if key == 'paper':
                del form['papers']['C']
            elif key == 'score':
                del paper['score']
            elif key == 'row':
                del paper['rows']['Old']
            elif key == 'extra':
                paper['rows']['Other'] = paper['rows']['New']
            elif key == 'batch':
                form['before'] = form['after']
            elif key == 'type':
                paper['rows']['L']['after']['verdict'] = True
            else:
                paper['rows']['Risk']['before']['cap'] = 0.8
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify(self.old, self.new, form)
        self.assertEqual(self.old['papers']['B']['rows']['Risk']['cap'], 0.5)


if __name__ == '__main__':
    unittest.main()
