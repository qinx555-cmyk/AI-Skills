"""Rubric 专业拆项。两稿独立提出，裁决，盲查。校验材料和实际判据，不代写判断。"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path

from evidence_trace import canonical, read, ids, verify_answer, assess_scope, assess_handoff
from review_checks import attachment, content_key, exact_keys, identity, require, research_note

SCHEMA = 'rubric-split-1'
SEATS = ('A', 'B', 'review')
KEY = 'need claim subject focus'.split()
QUESTIONS = 'value separate retained loss'.split()
ROLES = ('score', 'merge', 'condition', 'background')


def notes(row, keys, name):
    require(isinstance(row, dict) and all(research_note(row.get(k)) for k in keys.split()),
            name + ' 缺具体依据 ' + keys)


def strict(row, fields):
    exact_keys(row, fields.split(), '字段应为 ' + fields)


def reference(root, path):
    return dict(path=str(path.resolve().relative_to(root.resolve())),
                sha256=sha256(path.read_bytes()).hexdigest())


def proposal(up, seat):
    return dict(task_id=up['task_id'], basis=canonical(up), seat=seat, author='', context='',
                items=[dict.fromkeys(KEY + ['judgment','error','group'], '')])


def key(row):
    return 'U'+canonical([content_key(row[k]).casefold() for k in KEY])[:16]


def inventory(up, drafts):
    """用材料本身对齐。不同依据、对象或判断保持各自去向，禁止手填候选映射。"""
    pool = defaultdict(dict)
    for seat, draft in drafts.items():
        strict(draft, 'task_id basis seat author context items')
        require(draft['seat']==seat and draft['basis']==canonical(up) and
                draft['task_id']==up['task_id'], seat + ' 非同题同版原稿')
        notes(draft, 'author context', seat)
        require(isinstance(draft['items'], list) and draft['items'], seat+' 缺候选')
        for row in draft['items']:
            fields='need claim subject focus judgment error group'
            strict(row, fields)
            notes(row, fields, seat)
            q,c = row['need'],row['claim']
            require(q in up['requirements'] and c in up['claims'], seat+' 未知小问或主张')
            linked={need for need,cs in up['requirements'].items() if c in cs}
            require(not linked or q in linked,seat+' 主张与小问错配')
            quote=up['claims'][c]['quote']
            require(row['subject'] in quote, seat+' 对象未出现在该主张，须补充指代上下文')
            require(row['focus'] in quote, seat+' 判断摘录未落在该主张')
            bucket=pool[key(row)]
            require(seat not in bucket, seat+' 同一锚点重复，须用能区分判断的原句或合并同义项')
            bucket[seat]=row
    return dict(pool)


def read_drafts(plan, root, up, exclude=()):
    exact_keys(plan['drafts'], SEATS, '须有两份拆稿和一次独立反查原稿')
    drafts={s:read(attachment(root,plan['drafts'][s],s)) for s in SEATS}
    notes(plan,'arbiter','裁决者')
    people=[identity(d['author']) for d in drafts.values()]+[identity(plan['arbiter'])]
    require(len(set(people))==4 and not set(people).intersection(map(identity,exclude)),
            '拆稿、裁决、反查及后续盲判、终审须独立')
    require(len({identity(x['context']) for x in drafts.values()})==3,'原稿上下文复用')
    require(not set(people[:3]).intersection(map(identity,[*up['authors'],up['review']['reviewer']])),
            '独立拆稿及反查不能复用制答或答案终审人员')
    return inventory(up,drafts)


def anchor(pool,k):
    return next(iter(pool[k].values()))


def target(k, item):
    return k if item['action']=='score' else item['owner']


def decide(pool, decisions, up, formal=True):
    """单人诊断也可调用。只统计已写明的专业判断，不从自动生成的卷倒推结论。"""
    exact_keys(decisions,pool,'候选未逐项裁决，含单边发现和反查新增')
    owners, coverage, titles = {}, defaultdict(set), set()
    seen=set()
    for k, d in decisions.items():
        strict(d, 'action owner title reason checks' + (' review' if formal else ''))
        notes(d, 'reason'+(' review' if formal else ''), k)
        exact_keys(d['checks'], QUESTIONS, k+' 缺独立性检查')
        require(all(type(v) is bool for v in d['checks'].values()),k+' 四问须逐项判断')
        action=d['action']
        require(action in ROLES and (action=='score')==all(d['checks'].values()),k+' 四问与去向不符')
        ref=anchor(pool,k)
        q,c=ref['need'],ref['claim']
        seen.add((q,c))
        if action=='score':
            notes(d,'title',k)
            label=content_key(d['title']).casefold()
            require(label not in titles, k+' 重复计分标题')
            titles.add(label)
        else:
            require(d['title']=='',k+' 非独立成果不能另设标题')
        if action in ('score','background'):
            require(d['owner']=='',k+' 根项或背景不填归属')
        else:
            require(d['owner'] in decisions and decisions[d['owner']]['action']=='score',
                    k+' 合并或条件必须直接归入独立项')
        if action=='background':
            require(not d['checks']['value'], k+' 有评价价值的判断不能直接舍弃')
            continue
        require(c in up['requirements'][q],k+' 计分依据未覆盖本问，退回核对')
        owner=target(k,d)
        owners[k]=owner
        coverage[q].add(c)
    required={(q,c) for q,cs in up['requirements'].items() for c in cs}
    require(required<=seen and set(up['claims'])=={c for _,c in seen},
            '存在未审查的主张或题意关联 '+str(sorted(required-seen)))
    require(set(coverage)==set(up['requirements']),'存在未覆盖的题意')
    return owners, dict(coverage)


def disputes(pool, decisions):
    """只形成有实际拆合分歧或重复嫌疑的对照，不产生全排列试卷。"""
    groups=defaultdict(list)
    alerts={}
    pairs=set()
    for k,bucket in pool.items():
        if set(bucket)!=set(SEATS):
            alerts['source/'+k]=sorted(bucket)
        d=decisions[k]
        if d['action']!='background':
            groups[target(k,d)].append(k)
        if len({content_key(x['judgment']) for x in bucket.values()})>1:
            alerts['wording/'+k]=sorted(x['judgment'] for x in bucket.values())
    for leader, members in groups.items():
        if len(members)>=3:
            alerts['dense_criteria/'+leader]=sorted(members)
    for a,b in combinations(sorted(pool),2):
        x,y=decisions[a],decisions[b]
        ra,rb=anchor(pool,a),anchor(pool,b)
        together=bool(target(a,x)) and target(a,x)==target(b,y)
        votes={s:pool[a][s]['group']==pool[b][s]['group'] for s in pool[a].keys() & pool[b].keys()}
        same=any(content_key(v['judgment'])==content_key(w['judgment'])
                 for v in pool[a].values() for w in pool[b].values())
        cross=any(together!=v for v in votes.values())
        require(not (same and ra['subject']==rb['subject'] and
                     x['action']==y['action']=='score'), a+' 与 '+b+' 重复计算同一对象的相同判断')
        if cross or (same and not together):
            alerts['split_disagreement/'+a+'+'+b]=votes
        if 'background' in (x['action'],y['action']) or 'condition' in (x['action'],y['action']):
            continue
        if cross or (same and not together) or (together and not votes) or (
                not together and ra['subject']==rb['subject'] and ra['focus']==rb['focus']):
            pairs.add(a+'+'+b)
    return alerts,pairs


def verify_pair(name, test, pool, owners):
    """两处改动独立生成四种文本。裁决依据是复核者记录的具体损失。"""
    a,b=name.split('+')
    strict(test,'base edits readings reason')
    notes(test,'base reason',name)
    exact_keys(test['edits'],[a,b], name+' 对照两侧未对齐')
    spans=[]
    for k,edit in test['edits'].items():
        strict(edit,'good wrong')
        notes(edit,'good wrong',name)
        require(test['base'].count(edit['good'])==1 and edit['wrong']!=edit['good'] and
                edit['wrong'] not in test['base'],name+' 未定位唯一改动')
        start=test['base'].index(edit['good'])
        spans.append((start,start+len(edit['good'])))
        require(anchor(pool,k)['subject'] in edit['good'] or anchor(pool,k)['focus'] in edit['good'],
                k+' 对照改动缺对象或原文依据')
    require(sorted(spans)[0][1]<=sorted(spans)[1][0],name+' 对照原句不能重叠')
    exact_keys(test['readings'], ['11','01','10','00'],name+' 对照卷不全')
    texts=set()
    for code,row in test['readings'].items():
        text=test['base']
        for bit,k in zip(code,(a,b)):
            if bit=='0':
                e=test['edits'][k]
                require(text.count(e['good'])==1,name+' 两处改动重叠')
                text=text.replace(e['good'],e['wrong'])
        texts.add(text)
        strict(row,'text lost reason')
        notes(row,'reason',name)
        require(row['text']==text,name+' 四卷未按单处改动构造')
        if row['lost']!=[]:
            ids(row['lost'],{a,b},name)
    require(len(texts)==4, name+' 对照重复')
    loss={code:set(v['lost']) for code,v in test['readings'].items()}
    require(not loss['11'] and loss['00'],name+' 全对或双错观察不符')
    if owners[a]!=owners[b]:
        require(loss['01']=={a} and loss['10']=={b} and loss['00']=={a,b}, name+' 未证实不同损失')
    else:
        require(loss['01']==loss['10']==loss['00'] or (not loss['01'] and not loss['10']),
                name+' 可分别答错，不能合并')


def resolve(alerts, resolutions):
    exact_keys(resolutions,alerts,'异常尚未逐条复核或复核已过期')
    for k, v in resolutions.items():
        strict(v,'basis reason')
        notes(v,'reason',k)
        require(v['basis']==alerts[k], k+' 复核对象已变化')


def check_scope(plan, up):
    notes(plan,'minimum','合格答案')
    exact_keys(plan['routes'],up['requirements'],'逐问核对替代路线')
    for q,row in plan['routes'].items():
        strict(row,'minimum reason alternatives')
        notes(row,'minimum reason',q)
        require(row['minimum'] in plan['minimum'] and isinstance(row['alternatives'],list),
                q+' 缺对应的合格答案原句或替代路线')
        seen=set()
        for path in row['alternatives']:
            strict(path,'answer boundary evidence_ids')
            notes(path,'answer boundary',q)
            ids(path['evidence_ids'],up['evidence'],q)
            require(identity(path['answer']) not in seen,q+' 重复替代路线')
            seen.add(identity(path['answer']))


def review(plan,root,up,exclude=()):
    strict(plan,'schema upstream answer drafts arbiter decisions disputes resolutions minimum routes audit')
    require(plan['schema']==SCHEMA,'仅接受 Rubric 独立拆项记录')
    require(read(attachment(root,plan['upstream'],'核验记录'))==up,'拆稿与答案台账不一致')
    require(plan['answer']['sha256']==up['review']['sha256'],'标准答案版本不一致')
    attachment(root,plan['answer'],'核准答案')
    pool=read_drafts(plan,root,up,exclude)
    owners,coverage=decide(pool,plan['decisions'],up)
    alerts,pairs=disputes(pool,plan['decisions'])
    resolve(alerts,plan['resolutions'])
    exact_keys(plan['disputes'],pairs,'争议项未逐对实测')
    for pair in pairs:
        verify_pair(pair,plan['disputes'][pair],pool,owners)
    check_scope(plan,up)
    audit=plan['audit']
    strict(audit,'omissions split duplicate optional unresolved')
    notes(audit,'omissions split duplicate optional','独立反查')
    require(audit['unresolved']==[], '存在未解决的拆项问题')
    return pool,owners,coverage


def linked_coverage(record,up):
    """每个小问的可见专业主张。与独立审查材料交叉核对后才能放行。"""
    return {q:{cid for rid in record['requirements'].get(q,[])
               for link in record['checks'].get(rid,{}).get('links',{}).get('D',[])
               for cid in link['claim_ids'] if cid in cs}
            for q,cs in up['requirements'].items()}


def validate_rows(record,root,up,book):
    plan=record['split']
    pool,owners,coverage=review(plan,root,up,[*record['judges'],record['review']['reviewer']])
    check_rows(plan,record,book,pool,owners)
    linked=linked_coverage(record,up)
    require(all(v<=linked[q] for q,v in coverage.items()),
            '有已裁决的专业判断未落到本问可见判据')
    return grading_view(plan,up,pool)


def verify_for_impact(record,answer,book,root,replay):
    from evidence_trace import verify_release
    up=verify_release(record,answer,book,root,allow_legacy_synthesis=replay,
                      coverage=linked_coverage if 'split' in record else None)
    if 'split' in record:
        return validate_rows(record,root,up,book)
    return up


def grading_view(plan,up,pool):
    """只给下游的只读评分视图，不改制答记录、原始摘要或试答条件。"""
    roles=defaultdict(set)
    for k,d in plan['decisions'].items():
        roles[anchor(pool,k)['claim']].add(d['action'])
    claims={}
    for c,claim in up['claims'].items():
        role=('necessary' if roles[c] & {'score','merge'} else
              'conditional' if 'condition' in roles[c] else 'background')
        claims[c]=dict(claim,role=role,supplement=role=='background')
    return dict(up, claims=claims, openness=plan['routes'],
                handoff=dict(up['handoff'],minimum_answer=plan['minimum']))


def load_split(path,*,task,question=None,upstream=None,answer=None):
    require(path is not None,'请先提供 Rubric 拆项记录 --split')
    path=Path(path)
    plan=read(path)
    prior=attachment(path.parent,plan['upstream'],'核验记录')
    up=read(prior)
    require(up['task_id']==task and (question is None or up['question'].strip()==question.strip()),
            '拆项题号或题面不一致')
    require(upstream is None or up==upstream,'上游核验版本不符')
    require(answer is None or sha256(answer.read_bytes()).hexdigest()==plan['answer']['sha256'],
            '答案与拆项记录不一致')
    verify_answer(up,attachment(path.parent,plan['answer'],'标准答案'),prior.parent)
    assess_scope(up,prior.parent)
    assess_handoff(up)
    review(plan,path.parent,up)
    return plan


def titles(plan):
    return {d['title']:k for k,d in plan['decisions'].items() if d['action']=='score'}


def align(plan, rows):
    require(Counter(x for _,x in rows)==Counter(titles(plan).keys()),'专业行未逐一对应拆项结果')


def align_book(plan,book):
    from openpyxl import load_workbook
    with closing(load_workbook(book,read_only=True)) as wb:
        rows=[(key,title) for key,mod,title in wb.worksheets[1].iter_rows(
              min_row=12,max_col=3,values_only=True) if key and not mod.startswith(('K_','L_'))]
    align(plan,rows)
    return {titles(plan)[title]:key for key,title in rows}


def signals(record):
    """只有写出真实工作表后才能检查的三类信号。"""
    alerts={}
    counts=Counter(row['id'] for row in record.get('reasoning',{}).get('tests',{}).values())
    for rid,row in record['checks'].items():
        if 'links' not in row:
            continue
        primary={c for part in row['links']['D'] for c in part['claim_ids']}
        if len(primary)>1:
            alerts['coarse_mapping/'+rid]=sorted(primary)
        if counts[rid]>=2:
            alerts['concentrated_errors/'+rid]=counts[rid]
    for i,group in enumerate(record.get('boundaries',{}).get('groups',[])):
        profiles={tuple(sorted((k,len(v) if isinstance(v,list) else 0) for k,v in row.items()))
                  for row in group['cells'].values()}
        if len(group['cells'])>=2 and len(profiles)==1:
            alerts['uniform_structure/'+str(i)]=list(group['cells'])
    return alerts


def check_rows(plan, record, book, pool, owners):
    targets=align_book(plan,book)
    exact_keys(record['split_links'],owners,'未逐项核验通过和失分判据，包括条件项')
    allowed=defaultdict(set)
    for k,t in owners.items():
        rid=targets[t]
        row=anchor(pool,k)
        claim=row['claim']
        require(rid in record['requirements'][row['need']],k+' 成果移至其他小问')
        links=record['checks'][rid]['links']
        evidence=record['split_links'][k]
        strict(evidence,'D E')
        notes(evidence,'D E',k)
        for col in 'DE':
            require(any(claim in v['claim_ids'] and evidence[col] in v['fragment']
                        for v in links[col]),k+' 未落到本行可见 '+col)
        allowed[rid].add(claim)
    for rid in targets.values():
        actual={c for col in 'DE' for link in record['checks'][rid]['links'][col]
                for c in link['claim_ids']}
        require(actual==allowed[rid],rid+' 含未裁决或背景主张')
    notes(record['review'],'split_check','终审')


def empty(pool):
    return {k:dict(action='',owner='',title='',reason='',checks=dict.fromkeys(QUESTIONS),review='')
            for k in pool}


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cmd=cli.add_subparsers(dest='command',required=True)
    for op in ('draft','combine','scan','check','table'):
        p=cmd.add_parser(op)
        p.add_argument('path',type=Path)
        if op=='draft':
            p.add_argument('seat',choices=SEATS)
        if op=='combine':
            p.add_argument('answer',type=Path)
            p.add_argument('drafts',nargs='+',type=Path)
            p.add_argument('--prior',type=Path,help='合入盲查原稿时保留首轮裁决')
    a=cli.parse_args()
    data=read(a.path)
    if a.command=='draft':
        out=proposal(data,a.seat)
    elif a.command=='combine':
        require(len(a.drafts) in (2,3),'先合并两份原稿，复核后再加第三份')
        docs={s:read(p) for s,p in zip(SEATS,a.drafts)}
        pool=inventory(data,docs)
        root=a.path.parent
        out=dict(schema=SCHEMA,upstream=reference(root,a.path),answer=reference(root,a.answer),
                 drafts={s:reference(root,p) for s,p in zip(SEATS,a.drafts)},arbiter='',
                 decisions=empty(pool),disputes={},resolutions={},minimum='',
                 routes={q:dict(minimum='',reason='',alternatives=[]) for q in data['requirements']},
                 audit=dict(omissions='',split='',duplicate='',optional='',unresolved=[]))
        if a.prior:
            prior=read(a.prior)
            require(len(docs)==3 and prior['drafts']=={k:out['drafts'][k] for k in ('A','B')}
                    and prior['upstream']==out['upstream'] and prior['answer']==out['answer'],
                    '不能跨题跨稿沿用裁决')
            for k in ('arbiter','minimum','routes'):
                out[k]=prior[k]
            for k,v in prior['decisions'].items():
                require(k in pool,'两稿候选已变化')
                out['decisions'][k]=dict(v,review='')
    elif a.command=='table':
        out={k:dict(basis=v,reason='') for k,v in signals(data).items()}
    else:
        root=a.path.parent
        up=read(attachment(root,data['upstream'],'核验记录'))
        if a.command=='scan':
            pool=inventory(up,{s:read(attachment(root,r,s)) for s,r in data['drafts'].items()})
            alerts,pairs=disputes(pool,data['decisions'])
            out=dict(candidates=pool, resolutions={k:dict(basis=v,reason='') for k,v in alerts.items()},
                     disputes=sorted(pairs))
        else:
            plan=load_split(a.path,task=up['task_id'])
            out=dict(candidates=len(plan['decisions']),professional=len(titles(plan)),titles=list(titles(plan)))
    print(json.dumps(out,ensure_ascii=False,indent=2))


if __name__=='__main__':
    try:
        main()
    except (OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
        raise SystemExit('拆项未通过，'+str(exc))
