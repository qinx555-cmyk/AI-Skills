"""第②步组合校准。仅在合成卷临时目录测试，禁用模型与联网。"""
from contextlib import closing, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

with patch.object(sys, 'argv', [sys.argv[0]]):
    import bench_loop_checks as fx
    import check_calibration_scope as fixture

from calibration_bundles import arrange, build, draft, inspect_packets, write_packets, screen, negative, LEGACY
from calibration_scope import preflight, stage_hash, worklist
from check_release import freeze_id, validate
from evidence_trace import digest, read
from focused_review import cases, seed
from prepare_checks import table
import calibration_decisions as decisions


class BundleTests(unittest.TestCase):
    def test_98_into_10(self):
        pri = {str(k):3 if k < 18 else 1 for k in range(39)}
        groups = dict(paraphrase=35, method=15, context=1, order=1, source=1, brief=1, inactive=3)
        variants = {kind + str(i):dict(kind=kind, targets=[str(i)])
                    for kind, n in groups.items() for i in range(n)}
        result = arrange(pri, variants)
        info, packets = result['summary'], result['packets']
        self.assertEqual([info[k] for k in ('cases','groups','materials','original_reviews',
                                          'planned_reviews','reduction_percent')], [98,20,10,81,24,70.37])
        self.assertTrue(info['meets_70_percent'])
        self.assertEqual([len(x['ids']) for x in packets.values()], [7,7,7,6,6,6,29,28])
        self.assertEqual(len({key for b in packets.values() for key in b['ids']}), 96)
        self.assertEqual([len([x for x in packets['variantsA']['ids'] if x.startswith('variant/'+kind)])
                          for kind in groups], [17,8,1,0,0,1,2])
        for k in groups:
            self.assertTrue(1 <= sum(name.startswith(k) for name in result['groups']) <= 3)
        self.assertFalse(arrange({'K':1}, {})['summary']['meets_70_percent'])

    def prepare(self):
        t = fixture.Staged()
        t.setUp()
        self.addCleanup(t.doCleanups)
        r = t.record
        with closing(load_workbook(t.book)) as book:
            t.stages.update(seed(book), links=[], findings={}, rechecks={}, bundles=draft())
        t.stages['priority'][fx.C001] = ['decision']
        t.todo = worklist(r, t.current)
        t.stage_votes()
        t.stages['panels'] = []
        r['review']['focus'] = {fx.C001:'核实独立颜色条件及相邻合格变体'}
        r['checks'][fx.C002]['negative']['simulation'] = '模拟执行记录中没有调用事件'
        fair = r['fairness']
        fair['minimum'] = deepcopy(fair['cases']['a']['base'])
        fair['cases']['a']['variant'].update(scope=[fx.C001], final=None, actual='1', expected='1')
        return t

    def attach(self, t):
        r, root = t.record, t.root
        generated = build(r, t.todo, t.current)
        write_packets(root, root/'work', generated)
        bundles = t.stages['bundles'] = read(root/'work/private/bundles.json')
        for packet in bundles['packets']:
            public = read(root/packet['submission']['path'])
            preset = read(root/packet['calibration']['path'])
            votes = {}
            self.assertEqual(set(public), {'packet_id','base','items'})
            for sid, check in preset['items'].items():
                part = public['items'][sid]
                self.assertFalse({'kind','expected','expected_hits','targets'} & part.keys())
                p = part['change']
                self.assertEqual(public['base'][p['start']:p['end']], p['before'])
                text = public['base'][:p['start']] + p['after'] + public['base'][p['end']:]
                self.assertEqual(text, generated[1][check['key']][0]['submission'])
                bits = dict(zip(check['scope'], map(int,check['expected'])))
                votes[sid] = dict(verdicts=bits, hits={}, reasons={k:'合成测试依据 ' + k for k in bits})
                if fx.C001 in bits:
                    checks, quotes = fx.sample_facts(text,False)
                    packet['items'][sid].update(fact_checks=checks)
                    votes[sid].update(fact_quotes=quotes)
            for judge in r['judges'][:preset['votes']]:
                tag = judge + packet['packet_id']
                vote = dict(packet_id=packet['packet_id'], judge=judge, blind=True, context_id=tag,
                            calibration_sha256=packet['calibration']['sha256'],
                            submission_sha256=packet['submission']['sha256'], items=deepcopy(votes))
                packet['ballots'][judge] = t.attach(tag+'.json',vote)
        return bundles['packets']

    def bind_final(self, t):
        original = read(t.root/t.plan['calibration']['path'])
        original['stages_sha256'] = stage_hash(t.record)
        ref = t.plan['calibration'] = t.attach('last.json', original)
        for trial in t.plan['trials']:
            for judge, ballot in trial['ballots'].items():
                vote = read(t.root/ballot['path'])
                vote['calibration_sha256'] = ref['sha256']
                trial['ballots'][judge] = t.attach(ballot['path'], vote)
        t.record['ballot_sha256'] = {j:fx.sha(t.root/f) for j,f in t.record['ballots'].items()}

    def inspect(self,t):
        return inspect_packets(t.record,t.root,t.current,t.todo,grading=t.up)

    def test_release_replay_and_cli(self):
        t = self.prepare()
        template=table(t.book)
        self.assertEqual(template['judge_plan']['stages']['bundles'],draft())
        self.assertEqual(draft()['schema'],'bundle-v3')
        self.assertEqual(template['judge_plan']['stages']['calibration_round'],1)
        for k in t.current:
            self.assertEqual(negative(template,k)['isolation'],dict(basis_sha256='',kept=[]))
        self.attach(t)
        self.bind_final(t)
        self.assertFalse(preflight(t.record,t.todo,t.root,t.current))
        path=t.root/'bundle.json'
        fx.put(path,t.record,False)
        for script, opt in [('calibration_scope','--ready'),('calibration_bundles','--check')]:
            out = subprocess.check_output([sys.executable,'-B',fx.down/(script+'.py'),path,t.book,opt],text=True)
            result = json.loads(out)
            if opt=='--check':
                self.assertEqual(result['local_ballots'],7)
            else:
                self.assertEqual(result['stages_sha256'],stage_hash(t.record))
        t.record['review']['trace_sha256'] = digest(t.record)
        manifest=t.root/'frozen.json'
        with redirect_stdout(StringIO()):
            validate(t.record,t.root/'answer.md',t.book,write_manifest=manifest)
            validate(t.record,t.root/'answer.md',t.book,manifest=manifest,
                     expect_freeze=freeze_id(t.record),expect_manifest=fx.sha(manifest))

    def test_cli_emit_and_no_overwrite(self):
        t=self.prepare()
        path=t.root/'bundle.json'
        fx.put(path,t.record,False)
        cmd=[sys.executable,'-B',fx.down/'calibration_bundles.py',path,t.book,'--write','generated']
        self.assertEqual(json.loads(subprocess.check_output(cmd,text=True))['summary']['local_packets'],3)
        self.assertTrue((t.root/'generated/private/bundles.json').is_file())
        self.assertNotEqual(subprocess.run(cmd,capture_output=True).returncode,0)
        self.assertNotEqual(subprocess.run(cmd[:-1]+['../escape'],capture_output=True).returncode,0)

    def test_tamper_and_omissions(self):
        t=self.prepare()
        packets=self.attach(t)
        with self.assertRaisesRegex(ValueError, '不重复出卷'):
            build(t.record,t.todo,t.current)
        self.inspect(t)
        missing = packets.pop()
        with self.assertRaisesRegex(ValueError,'缺卷'):
            self.inspect(t)
        packets.append(missing)
        packet = next(p for p in packets if len(p['ballots'])==3)
        judge = next(iter(packet['ballots']))
        old = packet['ballots'].pop(judge)
        with self.assertRaisesRegex(ValueError,'三审'):
            self.inspect(t)
        packet['ballots'][judge]=old
        for kind in ('extra','missing','context','binding','injection','fact'):
            vote=read(t.root/old['path'])
            item=next(iter(vote['items'].values()))
            if kind=='extra':
                vote['items']['invented']={}
            if kind=='missing':
                vote['items'].popitem()
            if kind=='context':
                other = next(ref for j, ref in packet['ballots'].items() if j != judge)
                vote['context_id']=read(t.root/other['path'])['context_id']
            if kind=='binding':
                vote['submission_sha256']='b'*64
            if kind=='injection':
                item['expected']={}
            if kind=='fact':
                item['fact_quotes'][fx.C001][0]['quote']='不在此片段中的文字'
            packet['ballots'][judge]=t.attach('bad.json',vote)
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.inspect(t)
        packet['ballots'][judge]=old
        current = read(t.root/packet['submission']['path'])
        current['base']='错误材料'
        packet['submission']=t.attach('bad.json',current)
        with self.assertRaisesRegex(ValueError,'组合材料'):
            self.inspect(t)

    def test_only_individual_escalation(self):
        t=self.prepare()
        packets=self.attach(t)
        one=next(p for p in packets if len(p['ballots'])==1)
        first=next(iter(one['ballots']))
        vote=read(t.root/one['ballots'][first]['path'])
        sid=next(k for k,v in vote['items'].items() if fx.C003 in v['verdicts'])
        added={}
        for j in t.record['judges'][1:]:
            patch_vote=dict(vote,judge=j,context_id='补审-'+j,items={sid:deepcopy(vote['items'][sid])})
            added[j]=t.attach(j+'-patch.json',patch_vote)
        vote['items'][sid]['verdicts'][fx.C003]=1
        one['ballots'][first]=t.attach('initial.json',vote)
        with self.assertRaisesRegex(ValueError,'升级'):
            self.inspect(t)
        one['items'][sid].update(escalation=dict(reason='代词指向发生分歧',ballots=added),
                disputes={fx.C003:dict(source='submission',excerpt='它为红',reason='无法确定对象归属',decision=0)})
        self.assertEqual(self.inspect(t)['escalation_reviews'],2)
        added.popitem()
        with self.assertRaisesRegex(ValueError,'裁判'):
            self.inspect(t)

    def test_risk_requires_separate_triplets_unless_exact(self):
        t=self.prepare()
        wrong=t.record['fairness']['rows'][fx.C001]['wrong']
        t.stages['priority'][fx.C001]=['risk']
        t.record['hazards']={'风险':dict(id=fx.C001,ordinary=dict(wrong,submission='普通遗漏'),
                                      severe=deepcopy(wrong),control=dict(wrong,submission='已经纠正'))}
        self.assertEqual(len(list(cases(t.record))),2)
        t.record['hazards']['风险']['severe']['expected']='1'
        with self.assertRaisesRegex(ValueError,'同卷判定冲突'):
            list(cases(t.record))
        t.record['hazards']['风险']['severe']['submission']='新严重错误'
        self.assertEqual(len(list(cases(t.record))),3)

    def test_shared_variant_preserves_all_targets(self):
        t = self.prepare()
        r = fx.two_risks(t.root,t.record)
        with closing(load_workbook(t.book)) as book:
            from calibration_scope import draft as stage_draft, snapshot
            current = snapshot(book)
            r['judge_plan']['stages'] = dict(stage_draft(book), **seed(book), bundles=draft())
        todo = worklist(r, current)
        fair = r['fairness']
        fair['minimum'] = deepcopy(fair['cases']['a']['base'])
        variant = fair['cases']['a']['variant']
        variant.update(scope=[fx.C001,fx.C002], final=None, actual='11', expected='11')
        for rid in current:
            row = fair['rows'][rid]['wrong'] if rid in fair['rows'] else r['checks'][rid]['negative']
            row.update(scope=[rid], final=None, actual='0', expected='0')
        layout, examples, packets = build(r,todo,current)
        self.assertEqual(examples['variant/a'][1], [fx.C001,fx.C002])
        self.assertEqual(len([p for p in packets.values() if
                          any(row['key']=='variant/a' for row in p[1]['items'].values())]),1)
        variant['scope']=[fx.C001]
        with self.assertRaisesRegex(ValueError,'关联项'):
            build(r,todo,current)

    def test_no_fake_single_or_k_case(self):
        t=self.prepare()
        t.record['checks'][fx.C002]['negative'].pop('simulation')
        with self.assertRaisesRegex(ValueError,'模拟'):
            build(t.record,t.todo,t.current)
        t.record['checks'][fx.C002]['negative']['simulation']='模拟空列表'
        t.record['fairness']['cases']['a']['variant']['expected']='0'
        with self.assertRaisesRegex(ValueError,'正反例'):
            build(t.record,t.todo,t.current)

    def neighbors(self):
        t = self.prepare()
        a, b = fx.C001, fx.C003
        t.stages['links'] = [dict(ids=[a,b], reason='指代变化可能混淆对象与颜色')]
        t.todo = worklist(t.record, t.current)
        for rid, text, bits in [(a, '甲为紫，乙为绿。', '01'), (b, '甲为红，乙为绿。它另有作用。', '10')]:
            case = negative(t.record, rid)
            case.update(scope=[a,b], submission=text, expected=bits, actual=bits)
        t.record['fairness']['cases']['a']['variant'].update(scope=[a,b], expected='11', actual='11')
        info = screen(t.record, t.todo, t.current)
        self.assertTrue(info['passed'])
        for rid, peer, quote, reason in [(a,b,'甲为紫','明确保留了指代对象甲'),
                                         (b,a,'甲为红，乙为绿','新增的代词指向不明，原有颜色保留')]:
            case = negative(t.record, rid)
            case['isolation'] = dict(basis_sha256=info['rows'][rid]['basis_sha256'],
                                     kept=[dict(ids=[peer], quote=quote, reason=reason)])
        self.assertTrue(screen(t.record,t.todo,t.current)['passed'])
        return t

    def test_multiple_losses_before_dispatch_and_risk_limits(self):
        t = self.neighbors()
        case = negative(t.record,fx.C001)
        old=case.pop('isolation')
        case['expected']='00'
        build(t.record,t.todo,t.current)
        self.assertEqual(screen(t.record,t.todo,t.current)['rows'][fx.C001]['expected_losses'],[fx.C001,fx.C003])
        case['expected_hits']=[fx.C003]
        with self.assertRaisesRegex(ValueError, '风险须对应'):
            build(t.record,t.todo,t.current)
        t.stages['priority'][fx.C003]=['risk']
        t.todo=worklist(t.record,t.current)
        build(t.record,t.todo,t.current)
        case['expected']='01'
        with self.assertRaisesRegex(ValueError, '风险须对应'):
            build(t.record,t.todo,t.current)
        case['expected_hits']=[]
        case['isolation']=old
        case['submission']+='所以没有其他颜色。'
        with self.assertRaisesRegex(ValueError, '重核'):
            build(t.record,t.todo,t.current)

    def test_proof_is_private_bound_and_covers_every_neighbor(self):
        t = self.neighbors()
        case = negative(t.record,fx.C001)
        ref = case['isolation']['kept'][0]
        for change in (dict(ids=[]),dict(ids=[fx.C001]),dict(ids=[fx.C003,fx.C003]),
                       dict(reason='已核'),dict(quote='另一卷的原文')):
            old=deepcopy(ref)
            ref.update(change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError,'相邻项'):
                build(t.record,t.todo,t.current)
            ref.update(old)
        case['isolation']['kept']=[]
        with self.assertRaisesRegex(ValueError, '缺相邻项'):
            build(t.record,t.todo,t.current)
        case['isolation']['kept']=[ref]
        packets=self.attach(t)
        for packet in packets:
            public=json.dumps(read(t.root/packet['submission']['path']), ensure_ascii=False)
            self.assertNotIn('isolation',public)
            self.assertNotIn(ref['reason'],public)
        self.inspect(t)
        ref['reason']='封存后更改保留依据'
        with self.assertRaisesRegex(ValueError, '预期、判据'):
            self.inspect(t)

    def test_transfer_is_additional_coverage(self):
        t = self.neighbors()
        a,b=fx.C001,fx.C003
        guard=negative(t.record,a)['isolation']
        guard['transfer']=dict(ids=[a,b], quote='它为紫', reason='复合情形同时破坏颜色和归属')
        with self.assertRaisesRegex(ValueError, '综合卷直接目标'):
            build(t.record,t.todo,t.current)
        t.plan['integrated'].update(targets=[a,b],submission='它为紫，乙为绿。')
        with self.assertRaisesRegex(ValueError, '预期未覆盖'):
            build(t.record,t.todo,t.current)
        t.plan['integrated']['expected']='01011'
        result=build(t.record,t.todo,t.current)
        self.assertIn('row/'+a,result[1])
        self.assertIn('row/'+b,result[1])
        guard['transfer']['quote']='乙为绿'
        with self.assertRaisesRegex(ValueError, '不可照搬'):
            build(t.record,t.todo,t.current)

    def test_cli_preflight_cannot_publish_incomplete(self):
        t=self.neighbors()
        path=t.root/'bundle.json'
        negative(t.record,fx.C001)['isolation']['kept']=[]
        fx.put(path,t.record,False)
        cmd=[sys.executable,'-B',fx.down/'calibration_bundles.py',path,t.book]
        check=subprocess.run(cmd+['--preflight'],capture_output=True,text=True)
        self.assertEqual(check.returncode,1)
        info=json.loads(check.stdout)
        self.assertFalse(info['passed'])
        self.assertIn('basis_sha256',info['rows'][fx.C001])
        self.assertIn(fx.C003,info['rows'][fx.C001]['neighbors'])
        partial=json.loads(subprocess.check_output(cmd+['--preflight','--only',fx.C003],text=True))
        self.assertTrue(partial['passed'] and partial['partial'])
        for opts in [[],['--only',fx.C003]]:
            self.assertNotEqual(subprocess.run(cmd+['--write','bad']+opts,capture_output=True).returncode,0)
            self.assertFalse((t.root/'bad').exists())

    def test_legacy_read_only_and_duplicate_change(self):
        t=self.prepare()
        negative(t.record,fx.C004)['submission']=negative(t.record,fx.C003)['submission']
        with self.assertRaisesRegex(ValueError, '相同的反例'):
            build(t.record,t.todo,t.current)
        t.stages['bundles']['schema']=LEGACY
        with self.assertRaisesRegex(ValueError, '仅核对已封存卷'):
            build(t.record,t.todo,t.current)
        generated=build(t.record,t.todo,t.current,replay=True)
        self.assertTrue(all(p[1]['schema']==LEGACY for p in generated[2].values()))
        with self.assertRaisesRegex(ValueError, '禁止按旧版'):
            write_packets(t.root,t.root/'old',generated)

    def test_separate_strong_links_without_more_reviews(self):
        pri={str(i):1 for i in range(8)}
        links={k:[k] for k in pri}
        for a,b in [('0','6'),('0','7'),('2','5'),('3','7'),('5','6')]:
            links[a].append(b)
            links[b].append(a)
        old=arrange(pri,{},links,legacy=True)
        new=arrange(pri,{},links)
        self.assertEqual(old['summary'],new['summary'])
        self.assertNotEqual(old['packets'],new['packets'])
        self.assertEqual(new['same_packet_links'],[])
        for p in new['packets'].values():
            self.assertLessEqual(len(p['ids']),7)
            self.assertFalse(any('row/'+m in p['ids'] for k in p['ids'] for m in links[k[4:]] if m!=k[4:]))
        unavoidable=arrange({'a':3,'b':3},{},{'a':['a','b'],'b':['a','b']})
        self.assertEqual(unavoidable['same_packet_links'],[['a','b']])
        self.assertEqual(unavoidable['summary']['local_packets'],1)

    def test_overlap_detection_and_process_change(self):
        t = self.prepare()
        case = negative(t.record,fx.C002)
        case['submission']='甲为紫，乙为绿。'
        info = screen(t.record,t.todo,t.current)
        self.assertIn(fx.C001,info['rows'][fx.C002]['shared_span'])
        self.assertFalse(info['passed'])
        case['isolation']=dict(basis_sha256=info['rows'][fx.C002]['basis_sha256'],kept=[])
        self.assertIn('模拟事实',screen(t.record,t.todo,t.current)['problems'][0])
        case['submission']=t.record['fairness']['minimum']['submission']
        del case['isolation']
        self.assertTrue(screen(t.record,t.todo,t.current)['passed'])

    def test_complete_plan_does_not_drop_or_demote_linked_items(self):
        pri={str(i):1 if i < 21 else 3 for i in range(39)}
        scopes={k:[j for j in pri if abs(int(k)-int(j))<4] for k in pri}
        variants={str(i):dict(kind='method',targets=['0']) for i in range(57)}
        new=arrange(pri,variants,scopes)
        self.assertEqual(new['summary']['planned_reviews'],24)
        self.assertEqual(new['summary']['reduction_percent'],70.37)
        self.assertEqual(new,arrange(dict(reversed(list(pri.items()))),variants,scopes))
        linked=[]
        for spec in new['packets'].values():
            group=[k.split('/')[1] for k in spec['ids'] if k.startswith('row/')]
            if not group:
                continue
            self.assertLessEqual(len(group),7 if spec['votes']==1 else 6)
            self.assertTrue(all(pri[k]==spec['votes'] for k in group))
            linked += [[a,b] for a in group for b in group if a<b and b in scopes[a]]
        self.assertCountEqual(linked,new['same_packet_links'])

    @staticmethod
    def loss_note(quote='甲为紫'):
        return dict(reviewer='合成复核员',
                    losses={fx.C001:dict(quote=quote,reason='甲的颜色与原件不符'),
                            fx.C003:dict(quote=quote,reason='另一个必写主体的指代未交代')},
                    no_double_count='实测颜色和归属是两项独立成果',
                    no_false_loss='逐条核对可见判据和保留的正确部分',
                    no_missed_loss='已对比本卷其余条件，未发现其他缺失')

    def test_local_adjudication_reuses_case_and_preserves_original(self):
        t = self.neighbors()
        packets=self.attach(t)
        a=negative(t.record,fx.C001)
        t.stages['calibration_round']=2
        a['actual']='00'
        t.record['checks'][fx.C001]['negative']=deepcopy(a)
        info=decisions.template(t.record)
        self.assertEqual(len(info['local']),1)
        key=next(iter(info['local']))
        self.assertEqual(len(info['index'][key]['paths']),2)
        with self.assertRaisesRegex(ValueError,'最终裁决'):
            self.inspect(t)
        t.stages['loss_reviews']={key:self.loss_note()}
        with self.assertRaisesRegex(ValueError,'争议裁决'):
            self.inspect(t)
        for p in packets:
            original=read(t.root/p['calibration']['path'])
            for sid, item in original['items'].items():
                if item['key']!='row/'+fx.C001:
                    continue
                self.assertEqual(item['expected'],'01')
                for j, b in p['ballots'].items():
                    v = read(t.root/b['path'])
                    v['items'][sid]['verdicts'][fx.C003]=0
                    p['ballots'][j]=t.attach('local-decision-'+j+'.json',v)
        self.inspect(t)
        self.assertFalse(preflight(t.record,t.todo,t.root,t.current))
        self.assertEqual(decisions.validate(t.record,local_only=True)['local'],1)
        a['expected']='00'
        with self.assertRaisesRegex(ValueError,'(预期|预检)'):
            self.inspect(t)

    def test_signed_checks_cannot_be_skipped_or_reused_for_different_input(self):
        t=self.neighbors()
        a=negative(t.record,fx.C001)
        a['actual']='00'
        key=next(iter(decisions.template(t.record)['local']))
        for missing in ('reviewer','no_false_loss','no_missed_loss','no_double_count','losses'):
            rec=self.loss_note()
            del rec[missing]
            t.stages['loss_reviews']={key:rec}
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                decisions.validate(t.record)
        for name in ('duplicate','extra','bad_quote','missing','placeholder','stale'):
            rec=self.loss_note()
            t.stages['loss_reviews']={key:rec}
            if name=='duplicate':
                rec['losses'][fx.C003]['reason']=rec['losses'][fx.C001]['reason']
            elif name=='bad_quote':
                rec['losses'][fx.C003]['quote']='摘自其他材料'
            elif name=='missing':
                rec['losses'].pop(fx.C001)
            elif name=='extra':
                rec['losses'][fx.C004]=dict(quote='甲为紫',reason='多写了一项')
            elif name=='placeholder':
                rec['no_missed_loss']='待核'
            elif name=='stale':
                a['submission']+='改变依据'
            with self.subTest(name=name), self.assertRaises(ValueError):
                decisions.validate(t.record)

    def test_risk_and_predicted_joint_losses_need_adjudication(self):
        t=self.neighbors()
        a=negative(t.record,fx.C001)
        t.stages['priority'][fx.C001]=['risk']
        t.stages['priority'][fx.C003]=['risk']
        a.update(actual='00', expected='00', expected_hits=[fx.C001], hits=[fx.C001,fx.C003],
                 hit_quotes={fx.C001:'甲为紫',fx.C003:'乙为绿'})
        key=next(iter(decisions.template(t.record)['local']))
        t.stages['loss_reviews']={key:self.loss_note()}
        with self.assertRaisesRegex(ValueError,'最终裁决'):
            decisions.validate(t.record)
        t.stages['loss_reviews'][key]['risk_review']='两个触发条件分别核对，各按其命中计算最低上限'
        self.assertTrue(decisions.verified(t.record,a,a['scope']))
        a['expected_hits']=a['hits']
        with self.assertRaisesRegex(ValueError,'最终裁决'):
            decisions.validate(t.record)
        a.update(actual='01')
        with self.assertRaisesRegex(ValueError,'风险须登记'):
            decisions.validate(t.record)

    def test_integrated_adjudication_and_freeze_use_actual_score(self):
        t=self.prepare()
        t.stages['calibration_round']=3
        self.attach(t)
        self.bind_final(t)
        c=t.plan['integrated']
        c.update(actual='01011',final=5/11)
        ticket=t.plan['trials'][1]
        for j,b in ticket['ballots'].items():
            v=read(t.root/b['path'])
            v['verdicts'][fx.C003]=0
            ticket['ballots'][j]=t.attach('final-decision-'+j+'.json',v)
        before=stage_hash(t.record)
        key=next(iter(decisions.template(t.record)['whole']))
        t.plan['loss_reviews']={key:self.loss_note()}
        self.assertEqual(before,stage_hash(t.record))
        self.assertEqual(decisions.validate(t.record)['next'],'continue')
        t.record['review']['trace_sha256']=digest(t.record)
        with redirect_stdout(StringIO()):
            validate(t.record,t.root/'answer.md',t.book,write_manifest=t.root/'valid.json')
        self.assertEqual(c['expected'],'01111')
        c['final']=6/11
        t.record['review']['trace_sha256']=digest(t.record)
        with self.assertRaisesRegex(ValueError,'归一化或封顶'):
            validate(t.record,t.root/'answer.md',t.book)

    def test_round_limit_and_legacy_adoption(self):
        t=self.prepare()
        for n in (1,2,3):
            t.stages['calibration_round']=n
            self.assertEqual(worklist(t.record,t.current)['calibration_round'],n)
        for bad in (4,5,0,-1,True,'2',None):
            t.stages['calibration_round']=bad
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError,'最多三轮'):
                build(t.record,t.todo,t.current)
        t.record['revision']='v4'
        t.stages['calibration_round']=1
        with self.assertRaisesRegex(ValueError,'三轮上限'):
            worklist(t.record,t.current)
        t.stages['bundles']['schema']=LEGACY
        t.record['revision']='v2'
        t.stages['calibration_round']=2
        self.assertTrue(decisions.enabled(t.record))
        self.assertEqual(build(t.record,t.todo,t.current,replay=True)[0]['schema'],LEGACY)


if __name__ == '__main__':
    unittest.main()
