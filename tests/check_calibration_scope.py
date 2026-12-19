"""用临时合成卷核对集中修订、局部判定和末轮整卷验收。"""
from contextlib import closing, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import subprocess
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

with patch.object(sys, 'argv', [sys.argv[0]]):
    import bench_loop_checks as fx
from calibration_scope import draft, snapshot, worklist, verify_scope, preflight, stage_hash
from check_release import validate, freeze_id
from evidence_trace import digest, read
from grading_boundaries import JudgmentLedger
from judge_controls import verify_controls


class Staged(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.up, self.record = fx.fixtures(self.root)
        self.book = self.root/'table.xlsx'
        self.plan = self.record['judge_plan']
        with closing(load_workbook(self.book)) as book:
            self.current = snapshot(book)
            self.stages = self.plan['stages'] = draft(book)
        self.stages['scan'] = {k:'已比对原件、正反例和相邻判据 ' + k for k in self.current}
        self.stages['links'] = [dict(ids=[fx.C001, fx.C003], reason='颜色归属和代词指向可能重复扣分')]
        self.stages['findings'] = {'F1':dict(targets=[fx.C001], problem='甲乙主体易混',
                                             fix='补充主体错配对照')}
        for k in [fx.C001, fx.C003]:
            self.stages['rechecks'][k] = dict(failure='原错答色号', neighbor='对象合法别称', variant='新样本')
        self.todo = worklist(self.record, self.current)

    def attach(self, name, obj):
        path = self.root/name
        fx.put(path, obj, False)
        return dict(path=name, sha256=fx.sha(path))

    def stage_votes(self):
        def local(case, rid):
            scope = self.todo['scopes'][rid]
            bits = ''.join(case['expected'][fx.RID.index(k)] for k in scope)
            case.update(scope=scope, actual=bits, expected=bits, final=None)
        for rid, row in self.record['checks'].items():
            local(row['negative'], rid)
            if 'missing' in row:
                local(row['missing'], rid)
        wrong = self.record['fairness']['rows'][fx.C001]['wrong']
        self.plan['integrated'] = dict(deepcopy(wrong), targets=[fx.C001])
        local(wrong, fx.C001)
        scope = wrong['scope']
        original = read(self.root/self.plan['calibration']['path'])
        trial = deepcopy(self.plan['trials'][1])
        sid = trial['submission_id']
        control = deepcopy(original['cases'][sid])
        control['verdicts'] = {k: control['verdicts'][k] for k in scope}
        local_hash = self.todo['local_hashes'][fx.C001]
        preset = dict(original, scope=scope, rubric_sha256=local_hash, cases={sid: control})
        ref = self.attach('local.json', preset)
        for j, ballot in trial['ballots'].items():
            vote = read(self.root/ballot['path'])
            vote.update(rubric_sha256=local_hash, calibration_sha256=ref['sha256'])
            for key in ['verdicts', 'reasons']:
                vote[key] = {k: vote[key][k] for k in scope}
            trial['ballots'][j] = self.attach('local-'+j+'.json', vote)
        self.stages['panels'] = [dict(scope=scope, calibration=ref, trials=[trial])]
        original['stages_sha256'] = stage_hash(self.record)
        ref = self.plan['calibration'] = self.attach('last.json', original)
        for trial in self.plan['trials']:
            for j, ballot in trial['ballots'].items():
                vote = read(self.root/ballot['path'])
                vote['calibration_sha256'] = ref['sha256']
                trial['ballots'][j] = self.attach(ballot['path'], vote)
        self.record['ballot_sha256'] = {j:fx.sha(self.root/f) for j,f in self.record['ballots'].items()}

    def controls(self):
        verify_controls(self.record, self.root, self.up, self.plan['weights'], {}, {fx.C002},
                        current=self.current)

    def test_cli_with_draft_and_completed_batch(self):
        from prepare_checks import table
        source = self.root/'stage.json'
        def run(record, *options):
            source.write_text(json.dumps(record), encoding='utf-8')
            result = subprocess.run([sys.executable, '-B', fx.down/'calibration_scope.py',
                                     source, self.book, *options], capture_output=True, text=True)
            self.assertFalse(result.stderr)
            return result.returncode, json.loads(result.stdout)
        status, report = run(table(self.book))
        self.assertEqual(status, 1)
        self.assertGreaterEqual(len(report['problems']), 2)
        self.assertNotIn('stages_sha256', report)
        self.stage_votes()
        status, report = run(self.record, '--ready')
        self.assertEqual(status, 0)
        self.assertEqual(report['stages_sha256'], stage_hash(self.record))

    def test_partial_then_one_full_batch_and_freeze(self):
        self.stage_votes()
        self.record['review']['trace_sha256'] = digest(self.record)
        manifest = self.root/'frozen.json'
        with redirect_stdout(StringIO()):
            validate(self.record, self.root/'answer.md', self.book, write_manifest=manifest)
            validate(self.record, self.root/'answer.md', self.book, expect_freeze=freeze_id(self.record),
                     manifest=manifest, expect_manifest=fx.sha(manifest))

    def test_collect_multiple_problems(self):
        self.stages['scan'][fx.C004] = ''
        self.stages['baseline'][fx.C002] = '1'*64
        self.stages['rechecks'].clear()
        result = worklist(self.record, self.current)
        self.assertEqual(result['recheck'], [fx.C001, fx.C002, fx.C003])
        self.assertEqual(len(result['problems']), 5)

    def test_include_shared_claim_but_do_not_spread_across_module(self):
        self.record['checks'][fx.C004]['links'] = {'E':[dict(claim_ids=['C0'])]}
        result = worklist(self.record, self.current)
        self.assertEqual(result['recheck'], [fx.C001, fx.C003, fx.C004])
        self.assertNotIn(fx.C005, result['recheck'])

    def test_no_padding_no_partial_total(self):
        for ids, final in [([fx.C001],None), ([fx.C001,fx.C003],1), (fx.RID,None)]:
            with self.assertRaises(ValueError):
                verify_scope(dict(scope=ids, final=final), {fx.C001}, self.todo['scopes'])

    def test_overlap_opposite_grades(self):
        ledger = JudgmentLedger(self.record, 'synthetic')
        ledger.register('同一答卷',None,{fx.C001:0},[],None,scope=[fx.C001])
        with self.assertRaisesRegex(ValueError,'同卷'):
            ledger.register('同一答卷',None,dict.fromkeys(fx.RID,1),[],1)

    def test_show_all_local_errors_before_final(self):
        self.assertGreater(len(preflight(self.record, self.todo)), 4)
        self.stage_votes()
        self.assertEqual(preflight(self.record, self.todo), [])
        self.record['checks'][fx.C001]['negative']['evidence'] = '替换凭据'
        with self.assertRaisesRegex(ValueError, '未绑定'):
            self.controls()

    def test_missing_local_ballot(self):
        self.stage_votes()
        self.stages['panels'][0]['trials'][0]['ballots'].pop('judge2')
        with self.assertRaisesRegex(ValueError, '原票'):
            self.controls()

    def test_changed_rule_invalidates_local_votes(self):
        self.stage_votes()
        self.current[fx.C005] = '0'*64
        self.controls()
        self.current[fx.C003] = '0'*64
        with self.assertRaisesRegex(ValueError, '评分表'):
            self.controls()

    def test_no_edit_after_final_batch(self):
        self.stage_votes()
        self.stages['rechecks'][fx.C003]['variant'] = '再次修订'
        with self.assertRaisesRegex(ValueError, '未绑定'):
            self.controls()

    def test_missing_final_negative(self):
        self.stage_votes()
        self.plan['trials'].pop()
        with self.assertRaisesRegex(ValueError, '漏卷'):
            self.controls()


if __name__ == '__main__':
    unittest.main()
