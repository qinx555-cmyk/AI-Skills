"""第④步人工三卷专用。核对本版原票，生成可续作的异常清单，不代替裁决。"""
import argparse
from hashlib import sha256
from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import os

from blind_review import substantive, verify_votes
from evidence_trace import canonical, read, local
from fact_review import relations, vote_claims
from fair_review import signals
from pilot_delta import effective
from pilot_history import MAX_PILOT_ROUNDS, ROUND, pilot_round, seal
from review_checks import attachment, identity, require

POLICY = 'pilot-focus-v1'


def enabled(record):
    p = record.get('pilot', {})
    if 'focus' not in p:
        return False
    require(p.get('source') == 'manual' and isinstance(p['focus'], dict)
            and p['focus'].get('schema') == POLICY, '精简复核只用于真实人工试答')
    return True


def collect_votes(record, root):
    """只有三卷的全部独立席位均通过核验，才能生成第一份复核材料。"""
    from model_pilot import manual_receipt, verify_marks, unique_files, text_hash
    pilot, plan = record['pilot'], record['judge_plan']
    require(pilot.get('source') == 'manual', '只支持人工试答')
    check = unique_files(root, [])
    binding = manual_receipt(pilot, check)
    batch = read(attachment(root, pilot['batch'], '原三卷判卷批次'))
    weights, caps, process = plan['weights'], plan['caps'], set(plan.get('process', []))
    require(batch['schema'] == ROUND and batch['task_id'] == record['task_id']
            and batch['revision'] == record['revision']
            and all(record['review'][k] == batch[k] for k in ('answer_sha256','rubric_sha256'))
            and batch['conditions_sha256'] == text_hash(record['conditions'])
            and batch['scale_sha256'] == canonical([weights,caps,sorted(process)])
            and weights.keys() == record['checks'].keys(), '批次与本版评分表、条件或题号不符')
    if 'split' in record:
        require(batch.get('split_sha256') == canonical(record['split']), '拆项版本错配')
    judges = record['judges']
    require(len(judges) == len(set(map(identity,judges))) == 3, '须有三位不同原判人')
    seen, papers, refs = set(), {}, {}
    for t in pilot['trials']:
        run = t['run_id']
        require(isinstance(run,str) and run and Path(run).name == run and run not in {'.','..'},
                '匿名卷号不得带目录')
        text = check(t['submission'],'原卷').read_text(encoding='utf-8-sig')
        require('ballots' in t and isinstance(t['ballots'],dict), '原票未齐，请从未完成的席位恢复')
        raw = {}
        for j, ref in t['ballots'].items():
            vote = read(check(ref,'原始票'))
            ctx = vote.get('context_id')
            require(substantive(ctx) and identity(ctx) not in seen, '盲判上下文 context_id 缺失或重复')
            seen.add(identity(ctx))
            require(j in judges and vote['judge'] == j and vote['blind'] is True
                    and vote['submission_sha256'] == t['submission']['sha256'] and vote['run_id'] == run
                    and all(vote.get(k) == v for k,v in binding.items())
                    and not {'model','solver','expected','expected_hits','control','disputes','adjudication',
                             'ballots','cases','kind'}.intersection(vote), '原票、匿名席位或批次不符')
            raw[j] = vote
        votes = effective(root,batch,t,raw,judges)
        require(votes.keys() == set(judges), '未收齐本轮原票，禁止汇总或跨卷')
        rows = [votes[j] for j in sorted(judges)]
        for v in rows:
            verify_marks(v, text, weights, caps, process)
            flags = v.get('review_flags', {})
            require(isinstance(flags,dict) and flags.keys() <= weights.keys()
                    and all(map(substantive,flags.values())), '原票异常须对应本版考点及理由')
        quotes = vote_claims(rows, relations(record), text) if relations(record) else {}
        papers[run] = dict(votes=rows, text=text, quotes=quotes)
        refs[run] = [t['submission']['sha256'], {j:b['sha256'] for j,b in t['ballots'].items()}]
    signature = dict(schema=POLICY, batch_sha256=pilot['batch']['sha256'], round=pilot_round(batch),
                     tickets_sha256=canonical(refs))
    if enabled(record):
        require(pilot['focus'] == signature, '原票、批次或试答轮次与断点不符')
    return batch, signature, papers


def marks(votes, rid):
    return {(v['verdicts'][rid],v['hits'].get(rid)) for v in votes}


def select(record, signature, papers, batch):
    """抽样仅依赖已锁材料，补充异常不能挤掉原样本。"""
    stages = record['judge_plan'].get('stages', {})
    criteria = record['checks']
    priority = stages.get('priority', {})
    landed = {run:defaultdict(set) for run in papers}
    same = defaultdict(dict)
    links = [link['ids'] for link in stages.get('links', [])]
    for run, p in papers.items():
        rows, q, chosen = p['votes'], p['quotes'], landed[run]
        failed = set()
        for rid in criteria:
            values = marks(rows,rid)
            if len(values) != 1:
                chosen[rid].add('dispute')
            if any(hit is not None for _,hit in values):
                chosen[rid].add('cap')
            if 'decision' in priority.get(rid, []):
                chosen[rid].add('decision')
            if rid in batch.get('repair',{}).get('targets', []):
                chosen[rid].add('revised')
            if any(bit == 0 for bit,_ in values):
                failed.add(rid)
            if rid in q and not q[rid] and any(bit == 1 for bit,_ in values):
                chosen[rid].add('no_anchor')
            for quote in q.get(rid,()):
                same[rid,quote][run] = values
            if any(v.get('review_flags',{}).get(rid) for v in rows):
                chosen[rid].add('flagged')
        for a,b in links:
            if {a,b} <= failed and q.get(a,set()) & q.get(b,set()):
                chosen[a].add('linked')
                chosen[b].add('linked')
    for (rid,_), by_run in same.items():
        if len(by_run) > 1 and len(set.union(*by_run.values())) > 1:
            for run in by_run:
                landed[run][rid].add('same_text')
    # 三卷共同失分由 cross_ids 跨卷核一次，不重复生成三项人工任务。
    for run, selected in landed.items():
        rest = [k for k in criteria if k not in selected and
                marks(papers[run]['votes'],k) != {('?',None)}]
        rest.sort(key=lambda k:canonical([signature['batch_sha256'],run,k]))
        for k in rest[:(len(rest)+9)//10]:
            selected[k].add('sample')
    return {r:{k:sorted(s) for k,s in sorted(flags.items())} for r,flags in landed.items()}


def plan(record, root):
    batch, signature, data = collect_votes(record,root)
    return signature, data, select(record,signature,data,batch)


def focus_ids(trial, grade, votes, selected):
    flags = trial.get('focus_flags',{})
    require(isinstance(flags,dict) and flags.keys() <= grade['verdicts'].keys()
            and all(map(substantive,flags.values())), '异常须注明考点及实际原因')
    ids = set(selected) | flags.keys() | set(grade['hits']) | set(grade.get('disputes',{}))
    for rid,bit in grade['verdicts'].items():
        if marks(votes,rid) != {(bit,grade['hits'].get(rid))}:
            ids.add(rid)
    return ids


def cross_ids(record, pairs):
    """同文不同判、三卷共错、判票分歧和实际风险自动进入跨卷核查。"""
    found = set()
    seen = defaultdict(set)
    for grade, votes in pairs:
        for vote in votes:
            for k, entries in vote.get('fact_quotes',{}).items():
                for entry in entries:
                    seen[k,entry['quote']].add((grade['verdicts'][k], k in grade['hits']))
    for (k,_), results in seen.items():
        if len(results)>1:
            found.add(k)
    for k in record['checks']:
        if signals(pairs,k) & {'all_fail','dispute','cap'}:
            found.add(k)
    for t in record['pilot']['trials']:
        found.update(t.get('focus_flags',{}))
        found.update(t.get('corrections',{}))
        found.update(t.get('retests',{}))
    for k,row in record['pilot'].get('crosscheck',{}).items():
        if row.get('flags'):
            found.add(k)
    return found


def cross_template(items):
    return {k:dict(signals=v, flags=[], finding='', outcome='', decision='',
                   **({'shared_cause':''} if 'all_fail' in v else {}),
                   **({'risk_check':''} if 'cap' in v else {}))
            for k,v in items.items()}


def spans(quotes, text):
    """合并同卷显示位置，原句和逐项关联始终保留，不推断事实等价。"""
    found = defaultdict(set)
    for rid, members in quotes.items():
        for q in members:
            found[q].add(rid)
    blocks = []
    for q in sorted(found,key=lambda x:(-len(x),x)):
        existing = next((b for b in blocks if q in b['text']),None)
        if existing is None:
            existing = dict(text=q,first=text.index(q),links=[])
            blocks.append(existing)
        offset = existing['text'].index(q)
        existing['links'].append([offset,offset+len(q),sorted(found[q])])
    return sorted(blocks,key=lambda b:b['first'])


def expand_facts(record, trial):
    """只复用事实依据，关系、原文、适用条件和判分仍逐卷核实。"""
    cache = record['pilot'].get('facts', {})
    require(isinstance(cache, dict), '公共证据索引格式无效')
    owner = dict(trial)
    owner['fact_checks'] = deepcopy(trial.get('fact_checks',{}))
    owner['fact_sources'] = deepcopy(trial.get('fact_sources',{}))
    for rid, checks in owner['fact_checks'].items():
        for item in checks:
            if 'fact' not in item:
                continue
            ref = cache[item['fact']]
            require(substantive(ref.get('scope')) and item.get('scope') == ref['scope']
                    and substantive(item.get('application')) and item['result'] in ('supported','contradicted')
                    and not {'source','excerpt'}.intersection(item), '复用事实须核对象、条件和适用范围')
            item.update(source=ref['source'],excerpt=ref['excerpt'])
            if 'attachment' in ref:
                target=owner['fact_sources'].setdefault(rid,{})
                require(target.setdefault(ref['source'],ref['attachment']) == ref['attachment'],
                        '复用事实与本项原件冲突')
    return owner


def check_review(record, trial, grade, votes, selected):
    required = focus_ids(trial,grade,votes,selected)
    checks = trial.get('recheck')
    require(isinstance(checks,dict) and required <= checks.keys() <= grade['verdicts'].keys()
            and all(map(substantive,checks.values())), '试答重点、异常或10%抽样漏核')
    require(substantive(trial.get('focus_scan')), '缺新增事实、等义表达、共误和关联项核查结论')
    for rid in set(grade['verdicts'])-checks.keys():
        require(marks(votes,rid)=={(grade['verdicts'][rid],None)} and
                grade['reasons'][rid] in [v['reasons'][rid] for v in votes],
                rid+' 沿用项须保留一致原判和原票依据')
    return set(checks)


def preflight(record, root, trial, grade, votes, selected, text, batch, upstream):
    """先检查汇总稿再锁分。退回稿可保留已注明的问题，正式验收仍须核结。"""
    from model_pilot import verify_grade, verify_marks, dispute_sources, unique_files, comment
    from fact_review import extend_sources, verify_facts
    from fair_review import check_trial
    scale = record['judge_plan']
    args = (scale['weights'], scale['caps'], set(scale.get('process', [])))
    require(canonical(upstream) == batch['upstream_digest'], '试答依据与本批次不符')
    ids = check_review(record, trial, grade, votes, selected)
    pending = verify_marks(grade, text, *args)
    trace = verify_grade(trial, grade, pending, *args, unique_files(root, []), record,
                         batch.get('original_revision', record['revision']), preview=True)
    allowed = dispute_sources(record, upstream, text, trace)
    owner = expand_facts(record, trial)
    rules = relations(record)
    extend_sources(root, owner, allowed, rules, text)
    if verify_votes(votes, grade, label='试答裁决', expected_ids=record['judges'], allowed=allowed):
        comment(grade, 'adjudication')
    if rules:
        verify_facts(root, owner, votes, grade, text, rules, allowed, record, pilot_ids=ids)
    check_trial(trial, grade, text, None, focus=ids)
    return ids


def evidence_list(record, rows):
    return {rid:dict(relations=list(record['checks'][rid].get('fact_relations',{})),
                     evidence=sorted({eid for parts in record['checks'][rid].get('links',{}).values()
                                      for part in parts for eid in part.get('evidence_ids',[])})) for rid in rows}


def put(path, value, *, template=False):
    require(not path.is_symlink(), '不得使用符号链接替换断点')
    if path.exists():
        require(template or read(path)==value, '工作目录与已锁材料不符，请恢复该版目录')
        return
    with tempfile.NamedTemporaryFile(dir=path.parent,mode='w',encoding='utf-8') as out:
        json.dump(value,out,ensure_ascii=False,indent=2)
        out.flush()
        os.link(out.name,path)


def prepare(record, root, folder):
    sig, data, queue = plan(record,root)
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    put(folder/'binding.json',sig)
    put(folder/'facts.json',{},template=True)
    summaries={}
    for run, p in data.items():
        target=queue[run]
        groups=spans(p['quotes'],p['text'])
        put(folder/(run+'.index.json'),dict(spans=groups, evidence=evidence_list(record,record['checks'])))
        put(folder/(run+'.focus.json'),{rid:dict(flags=flags,initial=[
            [v['verdicts'][rid],v['hits'].get(rid),v['reasons'][rid]] for v in p['votes']])
            for rid,flags in target.items()})
        edits={k:dict(bit=None,hit=None,reason='',dispute={}) for k,f in target.items() if 'dispute' in f}
        form=folder/(run+'.review.json')
        put(form, dict(binding=canonical(sig),run_id=run,judge='',overrides=edits,adjudication='',
                       focus_flags={},focus_scan='',recheck=dict.fromkeys(target,''),
                       fact_checks={},fact_sources={},corrections={},losses={},dependency_check='',
                       question_check='',answer_check='',rubric_check='',issues=[]),template=True)
        review=read(form)
        require(review['binding']==canonical(sig) and review['run_id']==run,'复核稿不属于本轮或本卷')
        remaining=[k for k in set(target)|set(review['focus_flags']) if not substantive(review['recheck'].get(k))]
        summaries[run]=dict(items=len(target),sample=sum('sample' in x for x in target.values()),
                           disputes=len(edits),remaining=sorted(remaining),unique=len(set().union(*p['quotes'].values())),
                           spans=len(groups))
    return dict(round=sig['round'],max_rounds=MAX_PILOT_ROUNDS,original_votes=sum(
        len(t['ballots']) for t in record['pilot']['trials']),papers=summaries)


def combine(record, root, folder):
    """只复制三票一致的判定及原有理由。缺人工裁决的分歧始终阻断合并。"""
    signature,papers,queue=plan(record,root)
    require(read(folder/'binding.json')==signature,'断点与当前原卷或判票不符')
    result=deepcopy(record)
    pilot=result['pilot']
    pilot.update(focus=signature,facts=read(folder/'facts.json'))
    batch = read(attachment(root, pilot['batch'], '本版判卷批次'))
    upstream = read(local(root, record['upstream_review']))
    weights=record['judge_plan']['weights']
    caps=record['judge_plan']['caps']
    ready = []
    for trial in pilot['trials']:
        run=trial['run_id']
        votes=papers[run]['votes']
        form=read(folder/(run+'.review.json'))
        require(form.pop('binding')==canonical(signature) and form.pop('run_id')==run,'复核稿与原票不符')
        judge=form.pop('judge')
        require(judge in record['judges'],'汇总者须对应登记席位')
        changes=form.pop('overrides')
        require(changes.keys()<=weights.keys(),'改判考点越界')
        grade=dict(judge=judge,run_id=run,model=trial['model'],batch_sha256=signature['batch_sha256'],
                   submission_sha256=trial['submission']['sha256'],verdicts={},hits={},reasons={},
                   disputes={},adjudication=form.pop('adjudication'),total=sum(weights.values()))
        for rid in weights:
            if rid in changes:
                item=changes[rid]
                grade['verdicts'][rid]=item['bit']
                grade['reasons'][rid]=item['reason']
                if item['hit'] is not None:
                    grade['hits'][rid]=item['hit']
                if item.get('dispute'):
                    grade['disputes'][rid]=item['dispute']
            else:
                require(len(marks(votes,rid))==1,rid+' 仍缺分歧裁决')
                grade['verdicts'][rid]=votes[0]['verdicts'][rid]
                grade['reasons'][rid]=votes[0]['reasons'][rid]
                if rid in votes[0]['hits']:
                    grade['hits'][rid]=votes[0]['hits'][rid]
        if '?' in grade['verdicts'].values():
            grade.update(raw=None,final=None,pending_reason=form.pop('pending_reason',None) or
                         next((v.get('pending_reason') for v in votes if v.get('pending_reason')),''))
        else:
            raw=sum(weights[k]*int(bit) for k,bit in grade['verdicts'].items())
            grade.update(raw=raw, final=min([raw/grade['total']]+[caps[k] for k in grade['hits']]))
        require(form.keys() <= {'focus_flags','focus_scan','recheck','fact_checks','fact_sources','corrections',
                               'losses','dependency_check','question_check','answer_check','rubric_check',
                               'issues','retests','environment_check'},
                '复核稿不得修改原票或原卷')
        trial.update(form)
        preflight(result,root,trial,grade,votes,queue[run],papers[run]['text'],batch,upstream)
        ready.append((trial, grade))
    for trial, grade in ready:
        trial['grade']=seal(root,'试答汇总-'+trial['run_id'],grade)
    # 九张原票已绑定。先列跨卷疑点，允许锁定汇总前依据原票纠正执行错误。
    pairs=[(grade,papers[trial['run_id']]['votes']) for trial,grade in ready]
    if not pilot.get('crosscheck'):
        pilot['crosscheck']=cross_template({k:sorted(signals(pairs,k)) for k in sorted(cross_ids(result,pairs))})
    for k in ('comparison','extra_claims_check','difficulty_check','issues'):
        pilot.setdefault(k,[] if k=='issues' else '')
    # 拆项复核保留原表字段次序。仅单卷判分可按键排序封存。
    blob=json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8')
    digest=sha256(blob).hexdigest()
    path=root/('试答待锁-'+digest[:20]+'.json')
    put(path,result)
    require(path.read_bytes()==blob,'试答草稿原文已变化')
    return dict(path=path.name,sha256=digest)


def cli():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('record',type=Path)
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--prepare',type=Path)
    group.add_argument('--collect',type=Path)
    args=parser.parse_args()
    root=args.record.resolve().parent
    try:
        record=read(args.record)
        if args.prepare or args.collect:
            folder=(root/(args.prepare or args.collect)).resolve()
            require(root in folder.parents,'工作目录必须在本题私有目录下')
            if args.prepare:
                out=prepare(record,root,folder)
            else:
                out=combine(record,root,folder)
        else:
            sig,data,queue=plan(record,root)
            out=dict(signature=sig,review={k:len(v) for k,v in queue.items()},
                     sample={k:sum('sample' in flags for flags in v.values()) for k,v in queue.items()})
        print(json.dumps(out,ensure_ascii=False,indent=2))
    except (ValueError,KeyError,TypeError,AttributeError,OSError) as exc:
        parser.error(str(exc))


if __name__=='__main__':
    cli()
