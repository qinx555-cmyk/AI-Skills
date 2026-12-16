"""按本卷模型请求分派 PubMed、PMC 和指定平台 MCP，按原工具版本核对回执。"""
from datetime import datetime, timezone
import json

from evidence_trace import canonical, unique
from pilot_http import GatewayError
from pilot_literature import LiteratureTools, TOOLS
import pilot_mcp
import pilot_reader
from pilot_pool import verified_model
from review_checks import require

MAX_ROUNDS = 10
MAX_CALLS = 20
NAMES = {t['function']['name'] for t in TOOLS}
PREVIOUS = 'pubmed-pmc+approved-pharma-v2'
COMBINED = PREVIOUS + '+' + pilot_reader.VERSION


class CombinedProvider:
    """One immutable menu. The two services never receive each other's requests or credentials."""
    def __init__(self, mcp, *, readers=True):
        require(mcp.binding['version'] == pilot_mcp.VERSION and NAMES.isdisjoint(mcp.routes),
                'MCP 版本或工具名称冲突')
        self.mcp = mcp
        self.tools = [*TOOLS, *mcp.tools]
        self.routes = dict(search_papers='PubMed', read_paper='PMC', **mcp.routes)
        self.readers = readers
        if readers:
            require(set(pilot_reader.METHODS).isdisjoint(mcp.routes), '原文读取不得分派给 MCP')
            self.tools.extend(pilot_reader.definitions())
            self.routes.update(dict.fromkeys(pilot_reader.METHODS, pilot_reader.SOURCE))
        self.binding = dict(version=COMBINED if readers else PREVIOUS, mcp=mcp.binding,
                            tools_sha256=canonical(self.tools))

    def session(self, question):
        return CombinedSession(self.mcp.session(question), pilot_reader.Readers(question) if self.readers else None)


class CombinedSession:
    def __init__(self, mcp, readers):
        self.readers = readers
        self.mcp, self.literature, self.papers = mcp, LiteratureTools(), {}

    def call(self, name, args):
        if self.readers and name in pilot_reader.METHODS:
            return self.readers.call(name, args)
        out = self._search(name, args)
        if self.readers:
            self.readers.remember(out)
        return out

    def _search(self, name, args):
        if name not in NAMES:
            return self.mcp.call(name, args)
        if name == 'search_papers':
            query = ''.join(str(args.get('query', '')).split()).casefold()
            if self.mcp.question and self.mcp.question in query:
                return dict(status='invalid', message='请自行选择公开关键词，勿发送整道题。')
        out = self.literature.call(name, args)
        return dict(out, result_sha256=canonical([name, args, out]))

    def verify(self, name, args, out, seen):
        if self.readers and name in pilot_reader.METHODS:
            return self.readers.verify(name, args, out, seen)
        self._verify_search(name, args, out, seen)
        if self.readers:
            self.readers.remember(out)

    def _verify_search(self, name, args, out, seen):
        if name not in NAMES:
            return self.mcp.verify(name, args, out, seen)
        payload = {k: v for k, v in out.items() if k != 'result_sha256'}
        require(out.get('result_sha256') == canonical([name, args, payload]), 'NCBI 检索回执有变动')
        if out['status'] != 'error':
            source = 'PubMed' if name == 'search_papers' or out['status'] == 'unavailable' else 'PMC'
            require(out.get('source') == source, 'NCBI 检索来源不符')
        _verify_literature(name, args, out, self.papers)


def _verify_literature(name, args, out, papers):
    status = out['status']
    require(name in NAMES and status in ('ok', 'no_results', 'unavailable', 'error'),
            '未识别的工具或状态')
    if name == 'search_papers' and status == 'ok':
        require(out['results'] and args['query'].strip(), '缺少检索词或结果')
        papers.update((row['paper_id'], row.get('pmcid')) for row in out['results'])
    if name == 'read_paper':
        pid = args['paper_id']
        require(pid in papers and (status == 'error' or out.get('paper_id') == pid),
                '读取了非本卷检索所得的文献或编号不一致')
        if status == 'ok':
            require(out.get('source') == 'PMC' and papers[pid] and papers[pid] == out.get('pmcid')
                    and out.get('text'), '原文片段缺失或来源不符')


def policy(provider=None):
    if provider is not None:
        return dict(provider.binding, max_rounds=MAX_ROUNDS, max_calls=MAX_CALLS)
    return dict(version='pubmed-pmc-v1', tools_sha256=canonical(TOOLS),
                max_rounds=MAX_ROUNDS, max_calls=MAX_CALLS)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def parse_call(raw):
    if not isinstance(raw, dict) or raw.get('type') != 'function':
        raise GatewayError('工具请求类型不明')
    func, cid = raw.get('function'), raw.get('id')
    if (not isinstance(func, dict) or not isinstance(cid, str) or not cid.strip()
            or not isinstance(func.get('name'), str) or not func['name'].strip()
            or not isinstance(func.get('arguments'), str)):
        raise GatewayError('工具名称、参数或调用编号缺失')
    # 签名只送回发起请求的模型，不写入回执，不存推理过程。
    call = dict(type='function', id=cid, function=dict(name=func['name'], arguments=func['arguments']))
    for key in ('extra_content', 'thought_signature'):
        if key in raw:
            call[key] = raw[key]
    try:
        args = json.loads(func['arguments'], object_pairs_hook=unique)
    except (ValueError, RecursionError):
        args = None
    return call, args


def answer(api, model, question, max_tokens):
    provider = getattr(api, 'research', None)
    if provider is not None:
        tools = provider.session(question)
        names = provider.routes.keys()
    else:
        tools, names = LiteratureTools(), NAMES
    history, rounds = [], []
    remaining = MAX_CALLS
    for turn in range(MAX_ROUNDS + 1):
        enabled = turn < MAX_ROUNDS and remaining > 0
        started = timestamp()
        try:
            result = api.chat(model, question, max_tokens, history=tuple(history), tools_active=enabled)
        except GatewayError as exc:
            exc.rounds = rounds
            raise
        calls = result.get('tool_calls')
        events = []
        rounds.append(dict(response_id=result['id'], returned_model=result.get('returned_model', model),
                           started_at=started, finish_reason=result['finish_reason'], calls=events))
        if not calls:
            return dict(result, rounds=rounds)
        if not enabled:
            raise GatewayError('检索额度用完后仍收到工具请求，未收到最终答卷')
        parsed = [parse_call(c) for c in calls]
        if len({c['id'] for c, _ in parsed}) != len(parsed):
            raise GatewayError('同一轮有重复工具请求编号')
        history.append(dict(role='assistant', content=result['content'], tool_calls=[c for c, _ in parsed]))
        for call, args in parsed:
            name, cid = call['function']['name'], call['id']
            when = timestamp()
            if not remaining:
                output = dict(status='budget', message='本卷检索次数已用完，请根据已有证据作答。')
            else:
                remaining -= 1
                if name not in names or not isinstance(args, dict):
                    output = dict(status='invalid', message='仅可用指定工具和 JSON 对象参数。')
                elif name == 'search_papers' and str(args.get('query', '')).strip() == question.strip():
                    output = dict(status='invalid', message='请自行选择公开关键词，勿发送整道题。')
                else:
                    output = tools.call(name, args)
            events.append(dict(call_id=cid, name=name, arguments=call['function']['arguments'],
                               started_at=when, finished_at=timestamp(), output=output))
            history.append(dict(role='tool', tool_call_id=cid,
                                content=json.dumps(output, ensure_ascii=False, separators=(',', ':'))))
    raise GatewayError('没有取得最终答卷')


def verify_rounds(call, catalog, seen):
    """回执单独核验。检索记录不替代 K 指定技能轨迹。"""
    rules = catalog['retrieval']
    provider = None
    if rules.get('version') in (PREVIOUS, COMBINED):
        provider = CombinedProvider(pilot_mcp.replay(rules['mcp']), readers=rules['version'] == COMBINED)
    elif rules.get('version') in (pilot_mcp.VERSION, pilot_mcp.LEGACY_VERSION):
        provider = pilot_mcp.replay(rules)
    require(rules == policy(provider) and call['binding'].get('retrieval') == rules,
            '检索条件与原签不符')
    session = provider.session('') if provider else None
    turns = call['rounds']
    require(isinstance(turns, list) and 1 <= len(turns) <= MAX_ROUNDS + 1,
            '缺检索轮次或轮数超限')
    remaining, papers = MAX_CALLS, {}
    for i, turn in enumerate(turns):
        rid = turn['response_id']
        require(isinstance(rid, str) and rid.strip() and rid not in seen
                and verified_model(catalog, call['model'], turn['returned_model']),
                '检索回包身份异常或重复')
        seen.add(rid)
        events = turn['calls']
        require(isinstance(events, list) and bool(events) == (i < len(turns) - 1)
                and (not events or remaining > 0), '工具轮次或收卷状态错误')
        call_ids = set()
        for event in events:
            cid, name, out = event['call_id'], event['name'], event['output']
            require(isinstance(cid, str) and cid and cid not in call_ids
                    and event['started_at'] and event['finished_at']
                    and isinstance(event['arguments'], str) and isinstance(out, dict),
                    '检索事件不完整或重复')
            call_ids.add(cid)
            status = out['status']
            if not remaining:
                require(status == 'budget', '超出检索预算')
                continue
            remaining -= 1
            if status == 'invalid':
                continue
            args = json.loads(event['arguments'], object_pairs_hook=unique)
            if session is not None:
                session.verify(name, args, out, seen)
            else:
                _verify_literature(name, args, out, papers)
    require(turns[-1]['response_id'] == call['response_id']
            and turns[-1]['returned_model'] == call['returned_model']
            and turns[-1]['finish_reason'] == call['finish_reason'], '最后一轮与原卷回执不符')
