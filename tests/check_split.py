"""只使用本地合成题和临时表。拆项记录与独立人员均为软件测试数据。"""
from copy import deepcopy
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

with patch.object(sys,'argv',[sys.argv[0]]):
    import bench_loop_checks as fx
import granularity_review as gr
from check_release import validate,freeze_id
from build_1211 import build
from check_skill_tools import specification
from evidence_trace import ANSWER_HANDOFF, assess_handoff, assess_scope, digest, read


class SplitTest(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=self.root=Path(tmp.name)
        self.up,self.r=fx.fixtures(root)
        self.plan=self.r['split']
        self.items=self.plan['decisions']
        self.first,self.other=self.items
        self.pool=gr.read_drafts(self.plan,root,self.up)
        self.file=root/'single-split.json'

    def test_neutral_answer_and_freeze(self):
        u,r,p=self.up,self.r,self.plan
        for item in u['claims'].values():
            item.pop('role')
        u.pop('openness')
        for k in ('minimum_answer','minimum_by_need'):
            del u['handoff'][k]
        u['handoff']['schema']=ANSWER_HANDOFF
        fx.review_record(self.root,u)
        fx.put(self.root/'up.json',u)
        assess_handoff(u)
        assess_scope(u,self.root)
        p['upstream']=gr.reference(self.root,self.root/'up.json')
        r['upstream_sha256']=p['upstream']['sha256']
        for seat,ref in p['drafts'].items():
            path=self.root/ref['path']
            fx.put(path,dict(read(path),basis=gr.canonical(u)),False)
            ref['sha256']=fx.sha(path)
        r['review']['trace_sha256']=digest(r)
        manifest=self.root/'manifest.json'
        with redirect_stdout(StringIO()):
            validate(r,self.root/'answer.md',self.root/'table.xlsx',root=self.root,write_manifest=manifest)
            self.assertEqual(read(manifest)['split_sha256'],gr.canonical(p))
            validate(r,self.root/'answer.md',self.root/'table.xlsx',root=self.root,manifest=manifest,
                     expect_freeze=freeze_id(r),expect_manifest=fx.sha(manifest))
        self.assertNotIn('minimum_answer',u['handoff'])
        self.assertNotIn('role',u['claims']['C0'])

    def test_no_downgrade(self):
        r=self.r
        del r['split']
        r['review']['trace_sha256']=digest(r)
        with self.assertRaisesRegex(ValueError,'Rubric 拆项'):
            validate(r,self.root/'answer.md',self.root/'table.xlsx',root=self.root)

    def test_blind_addition_and_bad_anchor(self):
        raw={s:read(self.root/ref['path']) for s,ref in self.plan['drafts'].items()}
        new=dict(raw['review']['items'][1],focus='绿',judgment='颜色取值')
        raw['review']['items'].append(new)
        pool=gr.inventory(self.up,raw)
        self.assertEqual(len(pool),3)
        with self.assertRaisesRegex(ValueError,'单边发现'):
            gr.decide(pool,self.items,self.up)
        new['subject']='甲'
        with self.assertRaisesRegex(ValueError,'对象'):
            gr.inventory(self.up,raw)

    def test_same_claim_can_have_two_targets(self):
        raw={'A':read(self.root/self.plan['drafts']['A']['path'])}
        raw['A']['items'].append(dict(raw['A']['items'][0],focus='红',judgment='颜色取值'))
        pool=gr.inventory(self.up,raw)
        self.assertEqual(len(pool),3)
        raw['A']['items'].append(raw['A']['items'][-1])
        with self.assertRaisesRegex(ValueError,'重复'):
            gr.inventory(self.up,raw)

    def test_condition_must_reach_both_columns(self):
        self.items[self.other]['action']='condition'
        pool,owners,_=gr.review(self.plan,self.root,self.up)
        for col in 'DE':
            r=deepcopy(self.r)
            r['split_links'][self.other][col]=r['split_links'][self.first][col]
            with self.assertRaisesRegex(ValueError,'本行可见'):
                gr.check_rows(self.plan,r,self.root/'table.xlsx',pool,owners)

    def test_disagreement_forces_contrast(self):
        self.pool[self.other]['B']['group']='new'
        _,pairs=gr.disputes(self.pool,self.items)
        self.assertEqual(len(pairs),1)
        name=next(iter(pairs))
        a,b=name.split('+')
        words=[gr.anchor(self.pool,i)['focus'] for i in (a,b)]
        left,right=words
        test=dict(base=left+'；'+right,reason='单改颜色能否保留另一侧',
                  edits={a:dict(good=left,wrong='左侧误报'),b:dict(good=right,wrong='右侧误报')},
                  readings={'11':dict(text=left+'；'+right,lost=[],reason='完整'),
                            '01':dict(text='左侧误报；'+right,lost=[a],reason='只损失左侧'),
                            '10':dict(text=left+'；右侧误报',lost=[b],reason='只损失右侧'),
                            '00':dict(text='左侧误报；右侧误报',lost=[a,b],reason='两侧均损失')})
        gr.verify_pair(name,test,self.pool,{a:a,b:b})
        with self.assertRaisesRegex(ValueError,'不能合并'):
            gr.verify_pair(name,test,self.pool,{a:a,b:a})
        test['readings']['10']['lost']=[]
        test['readings']['01']['lost']=[]
        test['readings']['00']['lost']=[a]
        gr.verify_pair(name,test,self.pool,{a:a,b:a})
        with self.assertRaisesRegex(ValueError,'不同损失'):
            gr.verify_pair(name,test,self.pool,{a:a,b:b})

    def test_alerts(self):
        self.assertFalse(gr.disputes(self.pool,self.items)[1])
        self.pool[self.other].pop('B')
        self.assertIn('source/'+self.other,gr.disputes(self.pool,self.items)[0])
        self.r['reasoning']['tests']={s:dict(id=fx.C001) for s in ('a','b')}
        hints=gr.signals(self.r)
        for key in ('coarse_mapping/'+fx.C001,'concentrated_errors/'+fx.C001,'uniform_structure/0'):
            self.assertIn(key,hints)
        self.plan['audit']['unresolved']=['待复核']
        with self.assertRaisesRegex(ValueError,'未解决'):
            gr.review(self.plan,self.root,self.up)

    def test_public_commands(self):
        run=[sys.executable,'-B',gr.__file__]
        for args in [('draft','up.json','review'),('combine','up.json','answer.md','single-A.json','single-B.json'),
                     ('scan',self.file),('check',self.file)]:
            subprocess.run([*run,*args],cwd=self.root,stdout=subprocess.PIPE,check=True)
        data=specification()
        data.update(task_id=fx.TASK,question=fx.Q)
        path=self.root/'built.xlsx'
        with self.assertRaisesRegex(ValueError,'--split'):
            build(data,path)
        with self.assertRaisesRegex(ValueError,'专业行'):
            build(data,path,split=self.file)
        data['rows'][0]['title']='对象与颜色'
        build(data,path,split=self.file)
        output=subprocess.check_output([sys.executable,'-B',fx.down/'prepare_checks.py','--table',path,
                                        '--split',self.file],cwd=self.root)
        import json
        self.assertEqual(json.loads(output)['split'],self.plan)


if __name__=='__main__':
    unittest.main()
