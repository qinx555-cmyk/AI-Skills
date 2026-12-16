"""仅用临时合成样本检查舍弃争议的专用反证及其独立复核。"""
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'benchmark-method-design' / 'scripts'))
from evidence_trace import digest, review_basis, verify_answer


class DisputeEvidence(unittest.TestCase):
    def save(self, name, body):
        if not isinstance(body, str):
            body = json.dumps(body, ensure_ascii=False)
        raw = body.encode('utf-8')
        (self.root / name).write_bytes(raw)
        return dict(path=name, sha256=hashlib.sha256(raw).hexdigest())

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        question = '按表列出甲的颜色。'
        answer = '甲为红。'
        final = self.save('answer.txt', question + '\n' + answer)
        drafts = {w: self.save(w + '.txt', f'合成测试稿 {w}。{text}') for w, text in
                  [('A', answer), ('B', '甲的颜色是红。'), ('C', answer + '另有乙为蓝。')]}
        self.record = dict(
            task_id='synthetic', revision='test', question=question, mode='synthesis',
            authors=[*drafts, 'judge'], issues=[], cutoff='2026-01-01', requirements={'Q': ['C1']},
            production=dict(judge='judge', drafts=drafts), sources={}, evidence={},
            claims={'C1': dict(quote=answer, source='S1', boundary='样表甲行', verified=True,
                               numeric=False, evidence_ids=['E1'], decision='完全支持', reason='甲行原值')},
            review=dict(reviewer='reviewer', approved=True, sha256=final['sha256']))
        for i, text in enumerate((answer, '本表无乙。'), 1):
            capture = self.save(f'row{i}.txt', text)
            self.record['sources'][f'S{i}'] = dict(url=f'synthetic:{i}', version='test',
                                                   published='2025-12-01', accessed='2026-01-01')
            self.record['evidence'][f'E{i}'] = dict(source_id=f'S{i}', locator='样表', excerpt=text,
                                                    fact=text, boundary='仅合成样本', counter='核对对象',
                                                    capture=capture['path'], sha256=capture['sha256'])
        self.ruling = dict(
            task_id='synthetic', revision='test', judge='judge',
            draft_sha256={w: ref['sha256'] for w, ref in drafts.items()},
            claims={'C1': dict(action='保留', reason='所有答卷均符合甲行', evidence_ids=['E1'])},
            disputes={'D': dict(writer='C', quote='另有乙为蓝。', action='舍弃',
                                reason='E2 明示没有乙行', evidence_ids=['E2'])})
        self.review = dict(
            reviewer='reviewer', challenger='challenger', task_id='synthetic', revision='test',
            sha256=final['sha256'], challenge='质疑多余乙行', rebuttal='以表中对象为准', issues=[],
            requirements={'Q': question}, claims={'C1': answer}, counter_search='复查表内名单',
            disputes={'D': '另有乙为蓝。'})

    def check(self, *, replay=True):
        obj = self.record
        obj['production']['ruling'] = self.save('ruling.json', self.ruling)
        self.review['basis_sha256'] = review_basis(obj)
        receipt = self.save('review.json', self.review)
        obj['review'].update(evidence=receipt['path'], evidence_sha256=receipt['sha256'])
        obj['review']['trace_sha256'] = digest(obj)
        verify_answer(obj, self.root / 'answer.txt', self.root, allow_legacy_synthesis=replay)

    def test_old_three_drafts_not_allowed_for_new_work(self):
        with self.assertRaisesRegex(ValueError, '六份独立'):
            self.check(replay=False)

    def test_replay_cannot_mix_old_and_new_records(self):
        self.record['production']['supplements'] = {}
        with self.assertRaisesRegex(ValueError, '六份独立'):
            self.check()

    def test_discarded_evidence_not_added_to_claim(self):
        self.check()
        self.assertEqual(self.record['claims']['C1']['evidence_ids'], ['E1'])

    def test_orphan_still_rejected(self):
        self.ruling['disputes']['D']['evidence_ids'] = ['E1']
        with self.assertRaisesRegex(ValueError, '游离证据'):
            self.check()

    def test_dispute_requires_review_and_matching_evidence(self):
        self.review['disputes'] = {}
        with self.assertRaisesRegex(ValueError, '争议清单'):
            self.check()
        self.review['disputes'] = {'D': '另有乙为蓝。'}
        self.ruling['disputes']['D']['evidence_ids'] = ['unknown']
        with self.assertRaisesRegex(ValueError, '裁决依据'):
            self.check()

    def test_cannot_use_discard_path_for_retained_claim(self):
        self.ruling['disputes']['D']['action'] = '保留'
        with self.assertRaisesRegex(ValueError, '未关联裁决后的主张'):
            self.check()
        self.ruling['disputes']['D']['claim_id'] = 'C1'
        with self.assertRaisesRegex(ValueError, '裁决依据'):
            self.check()

    def test_unreviewed_production_in_direct_mode_does_not_count(self):
        self.record['mode'] = 'direct'
        with self.assertRaisesRegex(ValueError, '游离证据'):
            self.check()


if __name__ == '__main__':
    unittest.main()
