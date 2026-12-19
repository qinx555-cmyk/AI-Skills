"""合成两份研究记录，测试同判纠错、异例预锁和逐票校验。"""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric' / 'scripts'))
from unanimous_review import unanimous_misses, verify_retests


def _save(root, name, obj):
    raw = (obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)).encode()
    (root / name).write_bytes(raw)
    return dict(path=name, sha256=sha256(raw).hexdigest())


def _seal(root, preset, row, prefix=''):
    row['preset'] = _save(root, prefix+'补测预设', preset)
    row['trials'] = {}
    rid = preset['id']
    for sid, case in preset['cases'].items():
        refs = {}
        row['trials'][sid] = dict(ballots=refs)
        for j in preset['judges']:
            vote = dict(judge=j, blind=True, context_id=prefix+sid+j, submission_id=sid,
                        submission_sha256=case['submission']['sha256'],
                        retest_sha256=row['preset']['sha256'],
                        verdicts={rid: case['verdict']}, hits={rid: case['hit']} if case['hit'] else {},
                        reasons={rid: '逐行对照合成记录验证' + preset['relation']})
            refs[j] = _save(root, prefix+'补测'+sid+j, vote)


def make_retest(root, rid, relation, original_sha256, binding, *, prefix='', subject='乙研究',
                positive='乙研究在三月达到最高值。', negative='乙研究在七月达到最高值。', hit='',
                transfer='另用乙研究的时序资料，核对三月与七月的对应关系'):
    source = _save(root, prefix+'补测原件', '合成记录第一行：' + positive)
    preset = dict(binding, id=rid, original_sha256=original_sha256, subject=subject,
                  relation=relation, source=dict(source, origin='合成研究记录', locator='第一行'),
                  excerpt=positive, transfer=transfer,
                  cases={'X': dict(submission=_save(root, prefix+'补测X', positive), verdict=1, hit=''),
                         'Y': dict(submission=_save(root, prefix+'补测Y', negative), verdict=0, hit=hit)})
    row = dict(cause='三票只看到了对象名称', rubric_check='核实通过条件中的对象归属',
               rubric_fix='在正反对照中明确归属', judge_check='初判未查记录原文',
               judge_fix='逐一对照原件中的' + relation)
    _seal(root, preset, row, prefix)
    return row


class UnanimousReview(unittest.TestCase):
    def save(self, name, obj):
        return _save(self.root, name, obj)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.binding = dict(task_id='T', revision='v2', rubric_sha256='a'*64, judges=['J1', 'J2', 'J3'])
        self.plan = {'R': {'对象与时点': dict(pass_quote='正确对应', fail_quote='时点错配')}}
        self.text = '甲研究在六月观察到峰值。'
        self.final = dict(verdicts={'R': 0}, hits={})
        digest = self.save('orig', self.text)['sha256']
        self.votes = [dict(verdicts={'R': 1}, hits={}, submission_sha256=digest,
                           context_id='prev'+j) for j in self.binding['judges']]
        self.row = make_retest(self.root, 'R', '对象与时点', digest, self.binding, hit='七月')
        self.preset = json.loads((self.root / '补测预设').read_text(encoding='utf-8'))
        self.owner = dict(retests={'R': self.row})

    def seal(self):
        _seal(self.root, self.preset, self.row)

    def change(self, j='J1', **kw):
        ref = self.row['trials']['Y']['ballots'][j]
        vote = json.loads((self.root / ref['path']).read_text(encoding='utf-8'))
        ref.update(self.save(ref['path'], dict(vote, **kw)))

    def verify(self):
        return verify_retests(self.root, self.owner, self.votes, self.final, self.text, self.plan, self.binding)

    def test_trigger_and_optional_hidden_miss(self):
        self.assertEqual(self.verify(), {'R'})
        self.owner.clear()
        with self.assertRaisesRegex(ValueError, '三票一致误判'):
            self.verify()
        self.final['verdicts']['R'] = 1
        self.assertEqual(self.verify(), set())
        self.owner.update(retests={'R': self.row})
        self.assertEqual(self.verify(), {'R'})
        del self.row['judge_fix']
        with self.assertRaisesRegex(ValueError, '判卷流程'):
            self.verify()

    def test_risk_independent_of_verdict_and_wording(self):
        self.final['verdicts']['R'] = 1
        for v in self.votes:
            v['verdicts']['R'] = 0
        self.assertEqual(unanimous_misses(self.votes, self.final, self.plan), {'R'})
        self.final['verdicts']['R'] = 0
        self.final['hits'] = {'R': '六月'}
        self.assertEqual(unanimous_misses(self.votes, self.final, self.plan), {'R'})
        self.verify()
        self.preset['cases']['Y']['hit'] = ''
        self.seal()
        with self.assertRaisesRegex(ValueError, '漏触风险'):
            self.verify()
        for v in self.votes:
            v['hits']['R'] = '六月观察到峰值'
        self.assertFalse(unanimous_misses(self.votes, self.final, self.plan))
        self.final['hits'] = {}
        self.assertEqual(unanimous_misses(self.votes, self.final, self.plan), {'R'})

    def test_unrelated_relation_or_source(self):
        self.plan['R']['对象与样本量'] = {}
        self.owner['fact_checks'] = {'R': [dict(relation='对象与时点', result='contradicted'),
                                          dict(relation='对象与样本量', result='supported')]}
        self.verify()
        self.preset['relation'] = '对象与样本量'
        self.seal()
        with self.assertRaisesRegex(ValueError, '错漏关系'):
            self.verify()
        self.preset['relation'] = '对象与时点'
        self.preset['source'].pop('origin')
        self.seal()
        with self.assertRaisesRegex(ValueError, '缺出处'):
            self.verify()
        self.preset['source'].update(self.preset['cases']['X']['submission'], origin='答卷自述')
        self.seal()
        with self.assertRaisesRegex(ValueError, '复用卷文'):
            self.verify()

    def test_evidence_resolves_split_only(self):
        self.change(hits={})
        with self.assertRaisesRegex(ValueError, '争议裁决'):
            self.verify()
        self.row['trials']['Y']['disputes'] = {
            'R': dict(source='source', excerpt='三月达到最高值', reason='七月与记录矛盾', decision=0)}
        self.verify()
        for j in ['J2', 'J3']:
            self.change(j, hits={})
        with self.assertRaisesRegex(ValueError, '仍有三票一致误判'):
            self.verify()

    def test_professional_vote_cannot_be_pending_even_after_adjudication(self):
        self.change(verdicts={'R': '?'}, hits={})
        self.row['trials']['Y']['disputes'] = {
            'R': dict(source='source', excerpt='三月达到最高值', reason='七月与原件不符', decision=0)}
        with self.assertRaisesRegex(ValueError, '专业项复验原票'):
            self.verify()

    def test_no_reuse_or_changed_binding(self):
        for change in [dict(context_id='prevJ1'), dict(context_id='XJ3'), dict(retest_sha256='a'*64),
                       dict(hits={'R': '八月'}), dict(revision='v3'), dict(submission_id='X')]:
            self.seal()
            self.change(**change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.verify()
        self.seal()
        self.row['trials']['X']['ballots'].pop('J2')
        with self.assertRaisesRegex(ValueError, '独立原票'):
            self.verify()
        self.seal()
        (self.root / '补测预设').write_text('{}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '摘要'):
            self.verify()

    def test_fresh_subject_and_distinct_examples(self):
        saved = deepcopy(self.preset)
        for change in [dict(subject='甲研究'), dict(excerpt='乙研究八月见峰'), dict(relation='样本数'),
                       dict(revision='v1'), dict(transfer='略')]:
            self.preset = dict(saved, **change)
            self.seal()
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.verify()
        self.preset = saved
        for text in ['乙研究在六月观察到峰值。', '乙研究在三月达到最高值。', '丙研究在五月达到最高值。']:
            self.preset['cases']['Y'].update(submission=self.save('Y', text), hit='')
            self.seal()
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, '改名'):
                self.verify()


if __name__ == '__main__':
    unittest.main()
