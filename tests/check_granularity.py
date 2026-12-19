"""全为临时合成数据。两席、签审、试卷和颜色只在软件测试中模拟。"""
from contextlib import redirect_stdout
from copy import deepcopy
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "argv", [sys.argv[0]]):
    import bench_loop_checks as fx
from check_release import freeze_id, validate
from evidence_trace import assess_handoff, read
from bench_shared.legacy_handoff import HANDOFF
from legacy.granularity_v7 import (QUESTIONS, applies, draft, proposal, review_plan,
                                verify_granularity, check_pair, signals)
from prepare_checks import trial


def contrast():
    return dict(left="", right="", reason="",
                changes={side: dict(before="", after="") for side in ("left", "right")},
                tests={k: trial() for k in ("11", "01", "10", "00")})


class Granularity(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = root = Path(work.name)
        up, baseline = fx.fixtures(root)
        self.record = r = fx.two_risks(root, baseline)
        self.up = up
        for key in ('split','split_links','split_alerts'):
            r.pop(key)
        r['review'].pop('split_check')
        ev = fx.evaluation_draft(up)
        for cid, row in ev.items():
            row.update(evaluation_value='对象对应的颜色'+cid, omission_effect='缺一项样表观察',
                       alternative_path='可按表头省略重复对象')
        up['handoff'].update(schema=HANDOFF, evaluation=ev)
        fx.review_record(root, up)
        fx.put(root/'up.json', up)
        r['upstream_sha256'] = fx.sha(root/'up.json')
        r['authors'] += ['test-one', 'test-two']
        self.g = g = r['granularity'] = draft()
        g.update(arbiter='builder', items={})
        r['review']['granularity_check'] = '甲和乙可分别错色，各有独立信息'
        for seat, person in zip(('A','B'), ('test-one', 'test-two')):
            obj = proposal(fx.TASK, r['upstream_sha256'])
            obj.update(author=person, context_id='synthetic-'+seat, items={})
            for i, fact in enumerate(['甲为红', '乙为绿']):
                key = 'k'+str(i)
                item = dict(need='Q'+str(i), claim_ids=['C'+str(i)], deliverable=fact,
                            minimum='按样表给出'+fact, error='调换观察值', loss='不能确定'+fact,
                            disposition='score', reason='样表逐个要求转录'+fact)
                obj['items'][key] = dict(item, group=key)
                g['items'][key] = dict(item, refs=dict(A=[key],B=[key]),
                                        independence=dict.fromkeys(QUESTIONS,True),
                                        target_id=(fx.C001,fx.C002)[i])
            p = root/(seat+'.json')
            fx.put(p,obj,seal=False)
            g['proposals'][seat] = dict(path=p.name,sha256=fx.sha(p))
        self.pro = {fx.C001, fx.C002}
        alerts, pairs = review_plan(r, root, up, self.pro)
        self.assertFalse(pairs)
        g['resolutions'] = {k:dict(reason='合成表要求逐个给出颜色',basis=v) for k,v in alerts.items()}

    def check(self):
        verify_granularity(self.record, self.root, self.up, self.pro, fx.RID,
                           lambda *args, **kwargs: None)

    def test_v2_signed_roundtrip(self):
        r = self.record
        path = self.root/'manifest.json'
        def run(obj, **options):
            obj['review']['trace_sha256'] = fx.digest(obj)
            with redirect_stdout(io.StringIO()):
                validate(obj, self.root/'answer.md', self.root/'table.xlsx', root=self.root, **options)
        with self.assertRaisesRegex(ValueError,'历史版本'):
            run(deepcopy(r), write_manifest=path)
        self.assertFalse(path.exists())
        # 复建只读旧版测试夹具，仅在独立模拟环境使用历史规则生成基准清单。
        from check_release import check_manifest
        fx.put(path,{},False)
        with patch('check_release.check_manifest',wraps=check_manifest) as compare:
            with self.assertRaisesRegex(ValueError,'冻结清单与当前版本'):
                run(dict(deepcopy(r),scope='score'),expect_freeze=freeze_id(r),
                    manifest=path,expect_manifest=fx.sha(path))
            fx.put(path,compare.call_args.args[0],False)
        self.assertIn('granularity_sha256',read(path))
        run(dict(deepcopy(r),scope='score'), expect_manifest=fx.sha(path),
            expect_freeze=freeze_id(r),manifest=path)
        initial = freeze_id(r)
        self.g['items']['k0']['loss'] += '改变判断'
        self.assertNotEqual(initial, freeze_id(r))

    def test_missing_design(self):
        del self.record['granularity']
        del self.record['review']['granularity_check']
        self.assertTrue(applies(self.record,self.up))
        with self.assertRaisesRegex(ValueError, '缺新版拆项'):
            self.check()

    def test_incomplete_handoff(self):
        assess_handoff(self.up)
        del self.up['handoff']['evaluation']['C0']
        with self.assertRaisesRegex(ValueError,'逐主张'):
            assess_handoff(self.up)

    def test_independence(self):
        self.g['proposals']['B']=self.g['proposals']['A']
        with self.assertRaisesRegex(ValueError, '分离'):
            self.check()

    def test_edited_proposal(self):
        (self.root/'B.json').write_text('{}')
        with self.assertRaisesRegex(ValueError,'摘要'):
            self.check()

    def test_lost_candidate(self):
        del self.g['items']['k1']
        with self.assertRaisesRegex(ValueError,'恰有一项|未全部'):
            self.check()

    def test_unjustified_merge(self):
        self.g['items']['k1'].update(disposition='merge')
        with self.assertRaisesRegex(ValueError,'四问'):
            self.check()

    def test_known_gap(self):
        self.g['resolutions']={}
        with self.assertRaisesRegex(ValueError,'提示'):
            self.check()

    def test_background(self):
        self.up['claims']['C0']['role']='background'
        self.assertIn('background_conflict/'+fx.C001, signals(self.record,self.up))
        with self.assertRaisesRegex(ValueError,'非背景'):
            self.check()

    def test_merged_branch_requires_reverse_test(self):
        # 将同一试验中的人群与结果抽象为同一小问下的两个判断。
        item = self.g['items']['k0']
        item_b = deepcopy(item)
        item_b.update(deliverable='样本属于甲组', disposition='merge', refs=dict(A=['m'], B=['m']))
        item_b['independence']['useful'] = False
        self.g['items']['m'] = item_b
        for receipt in self.g['proposals'].values():
            path = self.root / receipt['path']
            obj = read(path)
            obj['items']['m'] = dict(obj['items']['k0'], deliverable='样本属于甲组',
                                     group='k0', disposition='merge')
            fx.put(path, obj, seal=False)
            receipt['sha256'] = fx.sha(path)
        alerts, pairs = review_plan(self.record,self.root,self.up,self.pro)
        self.assertEqual(pairs, {('k0','m')})
        with self.assertRaisesRegex(ValueError,'缺可分别改错'):
            self.check()
        item_b['independence']['separable'] = False
        self.check()

    def test_missing_reference(self):
        self.g['items']['k1']['refs']['B'] = []
        with self.assertRaisesRegex(ValueError,'未全部裁决'):
            self.check()

    def test_reclassifying_necessary_as_optional(self):
        self.g['items']['k0'].update(disposition='condition',
                                     independence={q: False for q in QUESTIONS})
        with self.assertRaisesRegex(ValueError,'必答不可降'):
            self.check()

    def test_legacy_answer_new_sheet(self):
        self.up['handoff']['schema']='bench-handoff-v1'
        ev = self.up['handoff'].pop('evaluation')
        self.assertTrue(applies(self.record,self.up))
        with self.assertRaisesRegex(ValueError,'逐主张'):
            self.check()
        self.g['evaluation']=ev
        self.check()

    def test_disagreement_not_ignored(self):
        ref=self.g['proposals']['B']
        path=self.root/ref['path']
        src=read(path)
        src['items']['also']=dict(src['items']['k0'], group='k0',
                                  deliverable='颜色证据与甲的匹配', disposition='merge')
        fx.put(path,src,seal=False)
        ref['sha256']=fx.sha(path)
        self.g['items']['k0']['refs']['B'].append('also')
        alerts,_=review_plan(self.record,self.root,self.up,self.pro)
        self.assertIn('split_disagreement/k0',alerts)
        with self.assertRaisesRegex(ValueError,'提示'):
            self.check()

    def test_pair(self):
        pair=contrast()
        pair.update(left='k0',right='k1',reason='可各自调换颜色')
        pair['changes']=dict(left=dict(before='红',after='黄'),right=dict(before='绿',after='蓝'))
        for key, case in pair['tests'].items():
            case.update(submission='甲'+('红' if key[0]=='1' else '黄')+'乙'+('绿' if key[1]=='1' else '蓝'),
                        actual=key+'111')
        calls=[]
        check=lambda: check_pair(pair,self.g['items'],fx.RID,
                                 lambda *a,**kw:calls.append(kw['direct']))
        check()
        self.assertEqual(calls,[set(),{fx.C001},{fx.C002},self.pro])
        pair['tests']['01']['actual']='00111'
        with self.assertRaisesRegex(ValueError,'失分'):
            check()
        pair['tests']['01']['actual']='01111'
        pair['tests']['00']['submission']+='增加别的内容'
        with self.assertRaisesRegex(ValueError,'另有改动'):
            check()


if __name__=='__main__':
    unittest.main()
