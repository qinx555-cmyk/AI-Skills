"""离线合成测试。阶段标识只在临时样表中模拟，不用真实题、试答或历史考点。"""
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, 'argv', [sys.argv[0]]):
    import bench_loop_checks as fx
from legacy import outcomes_v8 as o
from bench_shared.legacy_handoff import OUTCOME_HANDOFF
from granularity_review import reference
from check_release import freeze_id


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf8')


def form(plan, role, done):
    o.ready(role, done)
    if role in (*o.VIEWS, 'rediscover'):
        data = {'1': dict(question='', object='', result='', scope='', error='', loss='', claims=[])}
    elif role == 'cases':
        data = {r + '/' + k: dict(origins=[r + '/' + k], need='', claims=v['claims'],
                                  good='', wrong='', alternative='')
                for r in o.VIEWS for k, v in done[r].items()}
    elif role == 'observe':
        data = dict(facts={'1': dict(title='', need='', necessity='')},
                    readings={k: dict(lost=[], reason='') for k in o.deck(done['cases'])[0]})
    elif role == 'decide':
        data = {k: dict(kind='', reason='') for k in done['cases']}
    else:
        data = dict(matches={k: dict(cases=[], reason='') for k in done['rediscover']},
                    reviews={k: dict(origins=dict.fromkeys(v['origins'], ''), omission='', merge='', split='')
                             for k, v in done['cases'].items()}, unresolved=[])
    return dict(role=role, actor='', context='', basis=o.basis(plan, role), data=data)


def fixture(root):
    up, record = fx.fixtures(root)
    ev = fx.evaluation_draft(up)
    for cid, row in ev.items():
        row.update(evaluation_value='样表对象的颜色'+cid, omission_effect='丢失样表记录'+cid,
                   alternative_path='可按列名省略对象')
    up['handoff'].update(schema=OUTCOME_HANDOFF, evaluation=ev)
    fx.review_record(root, up)
    fx.put(root/'up.json', up)
    plan = dict(schema=o.PLAN, upstream=reference(root, root/'up.json'),
                answer=reference(root, root/'answer.md'), phases={})
    for role in o.STAGES:
        _, done, _ = o.replay(plan, root)
        packet = form(plan, role, done)
        packet.update(actor='test-'+role, context='ctx-'+role)
        data = packet['data']
        if role in (*o.VIEWS, 'rediscover'):
            packet['data'] = {k:dict(question=obj, object=obj, result=color, scope='样表',
                                       error='错写成蓝色', loss='不知'+obj+'的颜色', claims=['C'+k])
                              for k, obj, color in [('0','甲','红'),('1','乙','绿')]}
        elif role == 'cases':
            packet['data'] = {k:dict(origins=[r+'/'+k for r in o.VIEWS], need='Q'+k, claims=['C'+k],
                                      good=obj+'为'+color, wrong=obj+'为蓝', alternative=obj+'是'+color+'色')
                              for k, obj, color in [('0','甲','红'),('1','乙','绿')]}
        elif role == 'observe':
            data['facts'] = {k:dict(title=obj+'的颜色', need='Q'+k, necessity='题面要求'+obj)
                             for k, obj in [('0','甲'), ('1','乙')]}
            for code, text in o.deck(done['cases'])[0].items():
                data['readings'][code] = dict(lost=[k for k,col in [('0','红'),('1','绿')] if col not in text],
                                               reason='按样表核对 '+text)
        elif role == 'decide':
            for k in data:
                data[k].update(kind='independent', reason='单改只影响该对象'+k)
        else:
            for k,v in data['matches'].items():
                v.update(cases=[k], reason='同一对象的颜色'+k)
            for k,v in data['reviews'].items():
                v.update(origins=dict.fromkeys(v['origins'],'对象与颜色一致'),
                         omission='表中仅两个对象', merge='两种颜色可分别错', split='单个颜色只有一值')
        path=root/(role+'.json')
        save(path, packet)
        plan['phases'][role]=reference(root, path)
    path=root/'lock.json'
    _, results, _ = o.replay(plan, root, True)
    save(path, dict(schema=o.LOCK, task_id=up['task_id'],question=up['question'],
                    plan=plan,**results['result']))
    return path, up, record


class Outcomes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.path, cls.up, cls.record = fixture(cls.root)
        cls.obj = o.read(cls.path)
        cls.nodes = o.read(cls.root/'cases.json')['data']
        cls.obs = o.read(cls.root/'observe.json')['data']

    def test_legacy_replay(self):
        approved = o.load_lock(self.path, task=fx.TASK, question=fx.Q, upstream=self.up)
        self.assertEqual(len(approved), 2)
        self.assertEqual(self.obj['papers'], 8)
        with self.assertRaisesRegex(ValueError, '题面'):
            o.load_lock(self.path, task=fx.TASK, question='changed')
        with self.assertRaisesRegex(ValueError, '兼任'):
            o.load_lock(self.path, task=fx.TASK, exclude=['Test-Observe'])

    def test_no_self_exemption(self):
        plan=deepcopy(self.obj['plan'])
        del plan['phases']['audit']
        with self.assertRaisesRegex(ValueError, '未完成'):
            o.replay(plan, self.root, True)
        plan['phases']['intent']['sha256']='0'*64
        with self.assertRaisesRegex(ValueError,'摘要'):
            o.replay(plan,self.root)
        with self.assertRaisesRegex(ValueError,'前置'):
            o.ready('observe',{})
        obs=deepcopy(self.obs)
        obs['separable']=False
        with self.assertRaises(ValueError):
            o.infer(self.nodes,obs)

    def test_unblinded_and_missing(self):
        _,done,_=o.replay(self.obj['plan'], self.root)
        for role, change in [('intent', lambda x:x['0'].update(target_id='C001')),
                             ('cases', lambda x:x.pop('0')),
                             ('audit',lambda x:x.update(unresolved=['漏项'])),
                             ('decide',lambda x:x['0'].update(kind='background')),
                             ('observe',lambda x:x['readings'].popitem())]:
            data=deepcopy(done[role])
            change(data)
            with self.subTest(role=role), self.assertRaises(ValueError):
                o.check_stage(role,data,self.up,done)

    def test_joint_and_alternative(self):
        _,codes=o.deck(self.nodes)
        for key, losses in [(('0','alternative'),['0']),(('0','1','both'),['1']),
                            (('1','omit'),['0','1']), ((),['0'])]:
            obs=deepcopy(self.obs)
            obs['readings'][codes[key]]['lost']=losses
            with self.subTest(key=key), self.assertRaises(ValueError):
                o.infer(self.nodes,obs)

    def test_same_loss_and_conditional(self):
        nodes=deepcopy(self.nodes)
        nodes['1']['need']='Q0'
        nodes['2']=dict(nodes['0'],good='附加细节',wrong='甲记为蓝色',alternative='补充说明')
        nodes['3']=dict(nodes['0'],good='样表材质',wrong='印刷材质',alternative='纸张说明')
        readings={}
        for code, text in o.deck(nodes)[0].items():
            lost = '红' not in text or '绿' not in text or '蓝色' in text
            readings[code]=dict(lost=['0'] if lost else [],reason='合成配对题须同时写对')
        result=o.infer(nodes,dict(facts={'0':self.obs['facts']['0']},readings=readings))
        self.assertEqual(result['kinds'],dict(zip('0123',['merge','merge','condition','background'])))
        self.assertEqual(len(result['outcomes']),1)

    def test_freeze(self):
        r=deepcopy(self.record)
        r.pop('split')
        r['outcomes']=reference(self.root,self.path)
        first=freeze_id(r)
        r['outcomes']['sha256']='0'*64
        self.assertNotEqual(first,freeze_id(r))


if __name__ == '__main__':
    unittest.main()
