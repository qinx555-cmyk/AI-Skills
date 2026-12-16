"""逐题证据索引。只核结构、版本和原文片段，不能代替科学判断。"""
import argparse, hashlib, json, re, sys
from datetime import date
from pathlib import Path
from urllib.parse import urldefrag
from .review_checks import identity, calculate, independent
from task_identity import criterion_id, validate_metadata, verify_required_skills, verify_upstream

def ensure(flag, reason):
    if not flag:
        raise ValueError(reason)

def unique(pairs):
    obj = {}
    for k,v in pairs:
        ensure(k not in obj, '重复键 '+k)
        obj[k] = v
    return obj

def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'), object_pairs_hook=unique)

def canonical(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                         separators=(',', ':'),allow_nan=False).encode()).hexdigest()

def review_basis(record):
    """独立终审前固定完整的制答材料，排除会回指终审附件的 review。"""
    ensure(all(key in record for key in ('task_id', 'revision', 'mode', 'question', 'cutoff',
                                          'requirements', 'sources', 'evidence', 'claims', 'authors')),
           '缺制答材料，无法计算终审依据摘要')
    return canonical({k: v for k, v in record.items() if k != 'review'})

def digest(record):
    data = dict(record)
    review = dict(data.pop('review'))
    review.pop('trace_sha256',None)
    return canonical([data,review])

def meaningful(v):
    return isinstance(v, str) and v.strip().casefold() not in {
        '', '-', '待核', '未核', '未实测', '未测试', '/', '?', 'todo', 'tbd', 'n/a'}

def fields(d,keys):
    for key in keys.split():
        ensure(meaningful(d.get(key)), '空白或占位字段 '+key)

def ids(obj, pool, name):
    ensure(isinstance(obj,list) and obj and all(isinstance(x,str) and x in pool for x in obj)
           and len(obj)==len(set(obj)), '编号缺失、重复或无法回查 '+name)
    return set(obj)

def local(root,filename):
    root = Path(root).resolve()
    ensure(isinstance(filename, str) and not Path(filename).is_absolute(),'应提供本题相对路径')
    path = (root / filename).resolve()
    ensure(root in path.parents and path.is_file(), '应提供本题目录内文件 '+filename)
    return path

def original(text,part):
    return bool(part.strip()) and ' '.join(part.split()) in ' '.join(text.split())

def complete(item):
    fields(item,'decision reason')
    ensure(item['decision'] in ('完全支持','有条件支持'), '存在未解决的证据问题')
    if item['decision']=='有条件支持':
        fields(item,'condition')

def verify_answer(a,answer,root, *, allow_legacy_synthesis=False):
    fields(a,'task_id cutoff revision question')
    ensure(a['review']['trace_sha256']==digest(a),'上游记录变动，重新核验并签审')
    ensure(a['review']['sha256']==hashlib.sha256(Path(answer).read_bytes()).hexdigest(),'答案版本错配')
    ensure(isinstance(a['authors'],list) and a['authors'] and all(map(meaningful, a['authors'])), '上游作者缺失或占位')
    ensure(a['review']['approved'] is True and a['issues']==[],'上游尚未放行')
    fields(a['review'],'reviewer evidence')
    ensure(a['review']['reviewer'].strip() not in [x.strip() for x in a['authors']],'终审不独立')
    material=Path(answer).read_text(encoding='utf-8-sig')
    ensure(a['question'] in material, '题面与台账不符')
    body=material.split(a['question'],1)[1]
    src,ev,claims=a['sources'],a['evidence'],a['claims']
    for group in (src,ev,claims,a['requirements']):
        ensure(isinstance(group,dict) and group and all(map(meaningful, group)),
               '来源、证据、主张或题面要求编号缺失或占位')
    need=set()
    for q,cs in a['requirements'].items():
        selected = ids(cs,claims,q)
        ensure(any(not claims[c].get('supplement') for c in selected), q+' 必答要求不能只关联补充材料')
        need.update(selected)
    ensure(need,'未覆盖题面')
    labels=[v.get('label',s) for s,v in src.items()]
    ensure(all(map(meaningful,labels)) and len(set(labels))==len(labels),'来源标记为空或重复')
    for s,v in src.items():
        fields(v,'url version published accessed')
        ensure(date.fromisoformat(v['published'])<=date.fromisoformat(a['cutoff'])
               and date.fromisoformat(v['published'])<=date.fromisoformat(v['accessed']),s+' 公开日期越界')
    source_index(src)
    evidence_used=set()
    captures = {}
    for e,v in ev.items():
        fields(v,'source_id locator excerpt fact boundary capture sha256 counter')
        ensure(v['source_id'] in src,e+' 来源缺失')
        f=local(root,v['capture'])
        raw=f.read_bytes()
        ensure(hashlib.sha256(raw).hexdigest()==v['sha256'],e+' 原文留证变化')
        captures[e] = raw.decode('utf-8-sig')
        ensure(original(captures[e],v['excerpt']),e+' 摘录与留证不符')
    for c,v in claims.items():
        fields(v,'quote source boundary')
        ensure(v['verified'] is True and v['quote'] in body, c+' 答案原句缺失或未核')
        ensure(type(v['numeric']) is bool, c+' 缺少数字标志')
        ensure(type(v.get('supplement', False)) is bool, c+' 补充标记须为布尔值')
        if v['numeric']: calculate(v,ev,root,fields,captures=captures,body=body)
        complete(v)
        if v['decision']=='有条件支持':
            ensure(v['condition'] in v['quote'],c+' 条件未写入答案原句')
        evidence_used.update(ids(v['evidence_ids'],ev,c))
        ensure(c in need or v.get('supplement') is True,c+' 未关联题意且未标补充')
    for q, scope in a.get('openness', {}).items():
        for route in scope.get('alternatives', []):
            evidence_used.update(ids(route['evidence_ids'], ev, q + ' 替代路线'))
    # 只把通过裁决及独立复核的舍弃依据计入台账，不扩展可用于评分的主张。
    evidence_used.update(independent(a,root,read,fields,review_basis(a),
                                     allow_legacy_synthesis=allow_legacy_synthesis))
    ensure(evidence_used==set(ev) and {x['source_id'] for x in ev.values()}==set(src),'主台账含游离证据或来源')

def assess_scope(record, root):
    """新版交接核对题意分类与开放路径。只读历史证据、旧清单回放不补造审签。"""
    receipt = read(local(root, record['review']['evidence']))
    def substantive(row, names):
        fields(row, names)
        ensure(all(identity(row[key]).strip('。 ') not in {'无', '略', '同上', '已核', 'ok', '不适用'}
                   for key in names.split()), '未给实际理由 ' + names)
    substantive(receipt, 'scope_check')
    scope = record.get('openness')
    ensure(isinstance(scope, dict) and scope.keys() == record['requirements'].keys(),
           '各小问须独立核查可答性和可接受的替代路径 openness')
    for cid, claim in record['claims'].items():
        role = claim.get('role')
        ensure(role in ('explicit', 'necessary', 'conditional', 'background'),
               cid + ' 缺主张分类 role')
        ensure((role == 'background') == claim.get('supplement', False),
               cid + ' 补充背景与 supplement 不一致')
        if role == 'necessary':
            substantive(claim, 'necessity')
        if role == 'conditional':
            substantive(claim, 'when')
            ensure(claim['when'] in claim['quote'], cid + ' 适用前提未落到答案原句')
    for q, item in scope.items():
        substantive(item, 'access')
        paths = item.get('alternatives')
        ensure(isinstance(paths, list), q + ' 缺替代路径数组')
        if not paths:
            substantive(item, 'exclusive')
            continue
        ensure('exclusive' not in item, q + ' 已有替代路径却声明无替代')
        seen = set()
        for path in paths:
            substantive(path, 'answer boundary')
            label = identity(path['answer'])
            ensure(label not in seen, q + ' 替代路线重复')
            seen.add(label)
            ids(path['evidence_ids'], record['evidence'], q + ' 替代路线')


def assess_handoff(record):
    """核对内部任务交接。材料与工具可达性由评分端在抽签前另查。"""
    plan = record.get('handoff')
    ensure(isinstance(plan, dict) and plan.get('schema') == 'bench-handoff-v1',
           '缺少新版任务交接 handoff，旧卷只能凭原冻结清单回放')
    def substantive(value):
        return meaningful(value) and identity(value).strip('。 ') not in {
            '无', '略', '同上', '已核', 'ok', '不适用', '待定'}
    for name in ('original', 'ability', 'difficulty_source', 'materials'):
        ensure(substantive(plan.get(name)), '任务交接缺具体依据 ' + name)
    ensure(plan.get('mode') in ('open', 'prompt', 'attachment', 'closed', 'clarification'),
           '任务交接须明确答题模式')
    ensure(plan.get('retrieval') in ('combined', 'mcp-only', 'none', 'pending'),
           '任务交接须明确检索权限')
    ensure(plan['mode'] != 'closed' or plan['retrieval'] == 'none', '封闭题不能开放检索')
    # 极短事实回答（包括“无”）可以合格，不能用一般审核意见的禁用词表。
    minimum, mapping = plan.get('minimum_answer'), plan.get('minimum_by_need')
    ensure(isinstance(minimum, str) and minimum.strip(), '缺最小充分答案')
    ensure(isinstance(mapping, dict) and mapping.keys() == record['requirements'].keys(),
           '最小充分答案未逐问对齐')
    for need, quote in mapping.items():
        ensure(isinstance(quote, str) and quote.strip() and quote in minimum,
               need + ' 缺最小充分答案中的对应原句')
    return plan


def verify_release(r,answer,workbook,root, *, allow_legacy_synthesis=False):
    from openpyxl import load_workbook
    from contextlib import closing
    ensure(isinstance(r,dict) and r.get('upstream_review'), '缺上游正式核验记录，历史重建台账仅可作线索')
    ensure(digest(r)==r['review']['trace_sha256'],'评分核查记录变动')
    ensure(r['review']['answer_sha256']==hashlib.sha256(Path(answer).read_bytes()).hexdigest(),'答案版本不匹配')
    ensure(r['review']['rubric_sha256']==hashlib.sha256(Path(workbook).read_bytes()).hexdigest(),'工作簿版本不匹配')
    upstream=local(root,r['upstream_review'])
    ensure(hashlib.sha256(upstream.read_bytes()).hexdigest()==r['upstream_sha256'],'上游记录已变更')
    a=read(upstream)
    verify_answer(a,answer,upstream.parent, allow_legacy_synthesis=allow_legacy_synthesis)
    ensure(a['task_id']==r['task_id'],'上游题号错配')
    # 发版与两端的来源影响回查共用同一检查。回放还须由调用方核实独立冻结清单。
    registration = None
    if not allow_legacy_synthesis or 'task_identity' in a:
        registration = verify_upstream(a, pinned=allow_legacy_synthesis)
    who = identity(r['review']['reviewer'])
    makers = {identity(x) for x in a['authors']}
    ensure(who not in makers,'上游作者不能终审评分表')
    ensure(not makers.intersection(identity(x) for x in r['judges']), '上游作者不能参与评分盲判')
    covered = {q:set() for q in a['requirements']}
    ensure(set(r['requirements'])==set(a['requirements']),'题面要求跨阶段不一致')
    with closing(load_workbook(workbook,read_only=False)) as w:
        if registration:
            ensure(w.sheetnames == ['Rubrics说明', r['task_id']], '评分表页名与上游题号不符')
        sheet=w[r['task_id']]
        if registration:
            ensure(w['Rubrics说明']['D19'].value == sheet.title == sheet['B1'].value,
                   '首页 D19、题页名和 B1 必须为同一题号')
            validate_metadata(sheet.title, *(sheet[f'B{i}'].value for i in (4, 5, 6)),
                              identity=registration)
        ensure(str(sheet['B3'].value).strip()==a['question'].strip(), '题面原文和上游不一致')
        actual = {}
        for row in sheet.iter_rows(min_row=12,max_col=9):
            rid = row[0].value
            if not any(cell.value is not None for cell in row):
                continue
            ensure(isinstance(rid,str) and rid.strip() and rid not in actual,'空白或重复的实际考点')
            if registration:
                ensure(row[0].row == 12 + len(actual) and rid == criterion_id(sheet.title, len(actual) + 1),
                       f'{row[0].coordinate} 考点编号须按本题表序连续')
            actual[rid] = row
        for q,rr in r['requirements'].items():
            ids(rr, actual, q)
        ensure(set(actual)==set(r['checks']),'实际考点集合不匹配')
        if registration:
            process = {rid for rid, row in actual.items() if str(row[1].value).startswith('K_')}
            verify_required_skills(registration, r['checks'], process)
        for rid,row in actual.items():
            v=r['checks'][rid]
            if row[1].value.startswith(('K_','L_')):
                fields(v,'task_basis')
                continue
            cs={c for q,rr in r['requirements'].items() if rid in rr for c in a['requirements'][q]}
            ensure(cs, rid+' 未关联上游题意')
            expected={col for col in 'DEG' if str(row[ord(col)-65].value or '').strip() not in ('','/','-')}
            ensure({'D','E'}<=expected,rid+' 缺少可见判据')
            ensure(set(v['links'])==expected,rid+' 判据或参考事实未逐栏回查')
            h=str(row[7].value or '')
            ensure(v['source']==h and v.get('target','')==(row[7].hyperlink.target if row[7].hyperlink else ''), rid+' H栏来源或链接变化')
            mapped = {}
            for col in sorted(expected):
                links=v['links'][col]
                ensure(isinstance(links,list) and links,rid+' 缺证据分支')
                text=str(row[ord(col)-65].value)
                mapped[col] = set()
                fragments = []
                for link in links:
                    fields(link,'fragment citation')
                    ensure(link['fragment'] in text and link['citation'] in h,rid+' 判据片段或引用与表格不符')
                    fragments.append(link['fragment'])
                    complete(link)
                    if link['decision']=='有条件支持':
                        ensure(link['condition'] in link['fragment'],rid+' 相应分支缺判据适用条件')
                    chosen=ids(link['claim_ids'],cs,rid)
                    mapped[col].update(chosen)
                    allowed={e for c in chosen for e in a['claims'][c]['evidence_ids']}
                    evidence=ids(link['evidence_ids'],allowed,rid)
                    ensure(all(evidence.intersection(a['claims'][c]['evidence_ids']) for c in chosen),rid+' 关联主张缺依据')
                    for e in evidence:
                        sid=a['evidence'][e]['source_id']
                        label=a['sources'][sid].get('label',sid)
                        ensure(re.search(r'(?<![A-Za-z0-9])'+re.escape(label)+r'(?![A-Za-z0-9])',link['citation']),rid+' 缺来源标记 '+sid)
                    if col=='D':
                        ensure(any(not a['claims'][c].get('supplement') for c in chosen),rid+' 补充材料不能单独变为必答')
                # 逐片段匹配出现位置。仅允许相邻已核分支间留下排版符号或连接词。
                pending = text
                for link, fragment in zip(links, fragments):
                    before, sep, pending = pending.partition(fragment)
                    ensure(sep and connector(before), rid+' '+col+' 存在未核文本、重复或乱序片段')
                    if 'boundaries' in r and col in ('D', 'E'):
                        # 标点可省，且/或会改变最低答题要求，须显式核对。
                        logic = ''.join(re.findall('[且或和与并者以及]', before))
                        ensure(logic == link.get('join_before', ''), rid+' '+col+' 连接词与分支记录不符')
                ensure(connector(pending), rid+' '+col+' 存在未核尾部条件')
                if 'boundaries' in r and col in ('D','E'):
                    ensure(not re.search('[且或和与并者以及]', pending), rid+' '+col+' 末尾存在悬空连接词')
            for q, rows in r['requirements'].items():
                if rid not in rows:
                    continue
                supporting = {c for c in a['requirements'][q] if not a['claims'][c].get('supplement')}
                matching = supporting & mapped['D']
                ensure(matching, rid+' 未在通过条件体现 '+q)
                ensure(matching <= mapped['E'], rid+' 失败条件未覆盖对应通过分支 '+q)
                covered[q].update(matching)
    for q, claims in a['requirements'].items():
        required = {c for c in claims if not a['claims'][c].get('supplement')}
        ensure(required <= covered[q], q+' 必答或等价主张未关联专业判据 '+str(sorted(required-covered[q])))
    return a


def connector(text):
    return not re.sub(r'[\s、，。；,;:：()（）\[\]【】/|·。]|或者|并且|以及|且|或|和|与', '', text)


def source_index(sources):
    """文档标识和整份原件摘要优先，同版链接仅在归属明确时补足缺失的标识。"""
    groups = {}
    for key, item in sources.items():
        fields(item, 'url version')
        if item.get('document_id') is not None:
            fields(item, 'document_id')
        sha = item.get('document_sha256')
        if sha is not None:
            ensure(isinstance(sha, str) and re.fullmatch('[0-9a-f]{64}', sha), '原件摘要格式不符')
        # 只忽略页码定位，保留 SPA 的 #/articles/ID、查询参数等文档身份。
        url = item['url']
        base, fragment = urldefrag(url)
        if re.fullmatch(r'page=[0-9]+', fragment, re.I):
            url = base
        groups.setdefault((url, item['version']), []).append(key)

    index, originals, ambiguous = {}, {}, []
    for (url, version), group in groups.items():
        docs = {sources[k]['document_id'] for k in group if sources[k].get('document_id')}
        for key in group:
            item = sources[key]
            sha, doc = item.get('document_sha256'), item.get('document_id')
            links = index[key] = {('original', sha)} if sha else set()
            if not doc and len(docs) > 1:
                # 同一入口下的不同文件不能经由缺标识的记录串联。
                ambiguous.append((key, sha, docs, version))
                continue
            doc = doc or next(iter(docs), None)
            identity_key = ('document', doc, version) if doc else ('url', url, version)
            links.add(identity_key)
            if sha:
                ensure(originals.setdefault(identity_key, sha) == sha,
                       key + ' 同版原件摘要冲突，文档身份待核')
    for key, sha, docs, version in ambiguous:
        ensure(sha and any(originals.get(('document', d, version)) == sha for d in docs),
               key + ' 同版入口对应多份文档，原件归属待核')
    return index


def aliases(sources, changed):
    """只把整份原件的摘要和带版本的文档身份用于同源关联，不按摘录摘要合并。"""
    ensure(changed and set(changed)<=sources.keys(),'指定本题来源编号，变更前后分别查')
    index = source_index(sources)
    result = set(changed)
    while True:
        seen = set().union(*(index[x] for x in result))
        added = {x for x, keys in index.items() if keys & seen} - result
        if not added:
            return result
        result.update(added)


def impact(a,r,changed):
    expanded = aliases(a['sources'], changed)
    e = {k for k,v in a['evidence'].items() if v['source_id'] in expanded}
    c = {k for k,v in a['claims'].items() if e.intersection(v['evidence_ids'])}
    affected = {i for i,v in r['checks'].items() if any(c.intersection(x['claim_ids'])
                for paths in v.get('links',{}).values() for x in paths)}
    for q, row in a.get('openness', {}).items():
        if any(e.intersection(route['evidence_ids']) for route in row['alternatives']):
            affected.update(r['requirements'][q])
    return {'sources':sorted(expanded), 'evidence':sorted(e),'claims':sorted(c),'criteria':sorted(affected)}


def verified_impact(args, record, *, entry):
    from openpyxl import load_workbook
    from contextlib import closing
    ensure(isinstance(record,dict) and record.get('upstream_review'),
           '需要正式评分记录，旧台账须先另行核对版本与来源映射')
    ensure(args.answer and args.workbook, '请同时提供 --answer 和 --workbook')
    ensure(record['review']['approved'] is True and record['issues']==[], '评分记录未通过或仍有未决问题')
    replay = bool(args.expect_freeze and args.manifest and args.expect_manifest)
    a = verify_release(record, args.answer, args.workbook, args.record.parent,
                       allow_legacy_synthesis=replay)
    if record.get('scope') == 'score':
        ensure(args.expect_freeze, '正式评测须核实独立留存的冻结标识')
    if args.expect_freeze is not None or args.manifest or args.expect_manifest or args.expect_trace:
        ensure(args.expect_freeze, '回查清单或平台轨迹须同时提供冻结标识')
        ensure(args.manifest and args.expect_manifest, '冻结回查须同时核实独立冻结清单和事前清单摘要')
        ensure(Path(entry).with_name('check_release.py').is_file(), '请用评分侧脚本核实冻结标识')
        from check_release import validate
        from contextlib import redirect_stdout
        from io import StringIO
        with redirect_stdout(StringIO()):
            validate(record, args.answer, args.workbook, args.expect_freeze, args.record.parent,
                     manifest=args.manifest, expect_manifest=args.expect_manifest,
                     expect_trace=args.expect_trace)
    result = impact(a,record,args.impact)
    result['freeze_checked'] = bool(args.expect_freeze)
    with closing(load_workbook(args.workbook,read_only=True)) as w:
        home=w['Rubrics说明']
        weights={home.cell(i,1).value:home.cell(i,3).value for i in range(20,32)}
        rows={row[0]:row for row in w[record['task_id']].iter_rows(min_row=12,max_col=9,values_only=True) if row[0]}
        ensure(set(rows)==set(record['checks']),'考点集合不符')
        ensure(all(type(weights[row[1]]) in (int,float) and weights[row[1]]>0 for row in rows.values()),
               '工作簿权重不可复算')
        result['affected_weight']=sum(weights[rows[i][1]] for i in result['criteria'])
        result['risks']={i:rows[i][8] for i in result['criteria'] if rows[i][8]}
    return result


def main(*, entry):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('record',type=Path)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument('--impact',nargs='+')
    mode.add_argument('--review-basis',action='store_true',help='输出独立终审须核对的制答材料摘要')
    p.add_argument('--answer',type=Path)
    p.add_argument('--workbook',type=Path)
    p.add_argument('--expect-freeze',help='评分侧核对事先留存的冻结标识')
    p.add_argument('--manifest', type=Path)
    p.add_argument('--expect-manifest')
    p.add_argument('--expect-trace')
    args=p.parse_args()
    try:
        r=read(args.record)
        if args.impact:
            print(json.dumps(verified_impact(args,r,entry=entry),ensure_ascii=False,allow_nan=False))
        else:
            ensure(not (args.answer or args.workbook or args.expect_freeze or args.manifest or args.expect_manifest or args.expect_trace),'回查时须指定 --impact')
            print(review_basis(r) if args.review_basis else digest(r))
    except Exception as exc:
        print(('影响未知，禁止据此关闭问题' if args.impact else '摘要计算失败')+'，'+str(exc),file=sys.stderr)
        sys.exit(1)
