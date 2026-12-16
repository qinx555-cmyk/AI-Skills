"""经指定平台的官方 API 并发试答。首轮仅发送原题和统一检索工具定义。"""
import argparse
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile

from evidence_trace import assess_scope, read, verify_answer
from fair_review import coverage_plan, pilot_conditions
from model_pilot import (PILOT_SIZE, check_draw, draw, file_hash, replacements, text_hash,
                         ticket, unique_files, verify_api_receipts)
from pilot_http import Gateway, GatewayError
import pilot_research
import pilot_mcp
import pilot_reader
from pilot_pool import API_SOURCE, api_catalog, eligible_models
from review_checks import attachment, require
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from loop_guard import check_upstream
from task_identity import verify_upstream

from pilot_endpoints import PRIVATE
MCP_KEY_NAME = 'retrieval.key'


def connect(timeout):
    key = PRIVATE / 'gateway.key'
    require(key.is_file() and not key.is_symlink(), '本机缺少指定平台密钥，不会调用网页')
    stat = key.stat()
    require(stat.st_uid == os.getuid() and not stat.st_mode & 0o077, '密钥须为本人所有且仅本人可读写')
    return Gateway(key.read_text(encoding='utf-8').strip(), timeout=timeout)


def search_provider(require_readers=False, *, mcp_only=False):
    key = PRIVATE / MCP_KEY_NAME
    require(key.is_file() and not key.is_symlink(), '缺少独立的指定平台 MCP Key 文件')
    stat = key.stat()
    require(stat.st_uid == os.getuid() and not stat.st_mode & 0o077,
            'MCP Key 文件须为本人所有且仅本人可读写')
    secret = key.read_text(encoding='utf-8').strip()
    gateway_key = PRIVATE / 'gateway.key'
    if gateway_key.is_file():
        require(secret != gateway_key.read_text(encoding='utf-8').strip(),
                '请提供独立的开放平台 MCP Key，不能复用模型网关密钥')
    mcp = pilot_mcp.discover(pilot_mcp.Transport(secret), allow_readers=False)
    if not mcp_only:
        pilot_reader.check()
    provider = mcp if mcp_only else pilot_research.CombinedProvider(mcp)
    missing = pilot_mcp.READERS.keys() - provider.routes.keys()
    emit(retrieval=provider.binding['version'], tools=list(provider.routes),
         unavailable_readers=sorted(missing), schema_sha256=mcp.binding['schema_sha256'],
         tools_sha256=provider.binding['tools_sha256'])
    require(not require_readers or not missing, '缺少网页或 PDF 原文读取工具，未发题')
    return provider


def catalog_for(api, max_tokens):
    config = PRIVATE / 'models.json'
    policy = read(config) if config.is_file() else {}
    payload = api.models()
    catalog = api_catalog(payload, **policy)
    for item in payload['data']:
        limit = item.get('max_tokens')
        if type(limit) is int and 0 < limit < max_tokens:
            catalog['exclude'].setdefault(item['id'], '低于本题统一输出上限')
    eligible_models(catalog)
    return catalog


def store(path, data):
    """先在同目录写全，再原子替换进度文件。"""
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data.encode('utf-8'))
    os.replace(f.name, path)
    return dict(path=path.name, sha256=file_hash(path))


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def emit(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def prepare(api, root, task, revision, question, answer, rubric, conditions, max_tokens, coverage):
    pick_path, state_path = root / '抽签.json', root / '试答进度.json'
    catalog_path = root / '目录.json'
    binding = dict(source=API_SOURCE, input_sha256=hashlib.sha256(question.encode()).hexdigest(),
                   max_tokens=max_tokens, retrieval=pilot_research.policy(getattr(api, 'research', None)))
    if binding['input_sha256'] != text_hash(question):
        binding['normalized_input_sha256'] = text_hash(question)
    if pick_path.exists():
        require(state_path.is_file(), '已有抽签但缺 API 进度，请核实既有调用，禁止重抽')
        state = read(state_path)
        require('retrieval' in state['binding'], '旧版无检索批次仅供回查，不续发或重抽')
        require(state['binding'] == binding, '试答输入或参数已变更')
        pick = read(attachment(root, state['draw'], '原始抽签'))
        require(state['draw']['path'] == pick_path.name, '抽签路径不符')
        catalog = read(catalog_path)
        require(catalog['source'] == API_SOURCE and catalog.get('retrieval') == binding['retrieval'],
                '旧版试答或检索策略不同，禁止重复发送')
    else:
        require(not any(p.exists() for p in (catalog_path, state_path, root / '故障.json')),
                '试答目录已有记录但缺少原签，请先核实')
        catalog = catalog_for(api, max_tokens)
        catalog['retrieval'] = binding['retrieval']
    info = ticket(task, revision, question, file_hash(answer), file_hash(rubric), conditions,
                  eligible_models(catalog), catalog=catalog, coverage=coverage)
    if pick_path.exists():
        require(state.get('coverage') == coverage, '可答性记录改变或为旧批次，禁止续发')
        check_draw(pick, info)
    else:
        pick = draw(info)
        store(catalog_path, catalog)
        state = dict(binding=binding, coverage=coverage, draw=store(pick_path, pick), attempts=[], trials=[])
        store(state_path, state)
    return info, pick, state


def verified_needs(upstream, task, question, answer, *, rubric=None, coverage=None, mcp_only=False):
    upstream = upstream or answer.with_name('up.json')
    require(upstream.is_file(), '请用 --upstream 指明已核验的上游记录')
    original = read(upstream)
    require(original['task_id'] == task and text_hash(original['question']) == text_hash(question),
            '发题内容与上游原题不符')
    verify_answer(original, answer, upstream.parent)
    registration = verify_upstream(original)
    if rubric is not None:
        from template_1211 import validate_template
        validate_template(rubric, identity=registration, question=original['question'])
    assess_scope(original, upstream.parent)
    check_upstream(upstream.parent, original)
    if coverage is not None:
        pilot_conditions(original, coverage, 'mcp-only' if mcp_only else 'combined')
    return original['requirements']


def run(api, root, task, revision, question, answer, rubric, conditions, max_tokens=4096,
        *, mcp_only=False, require_readers=False, upstream=None):
    require(type(max_tokens) is int and max_tokens > 0, '输出上限须为正整数')
    path = root / '可答性.json'
    require(path.is_file() and not path.is_symlink(), '请先在本题私有目录核实并保存可答性.json')
    coverage = read(path)
    needs = verified_needs(upstream, task, question, answer, rubric=rubric,
                           coverage=coverage, mcp_only=mcp_only)
    coverage_plan(coverage, question, needs)
    api.research = search_provider(require_readers, mcp_only=mcp_only)
    expected = pilot_mcp.VERSION if mcp_only else pilot_research.COMBINED
    require(api.research is not None and api.research.binding['version'] == expected,
            '未获得指定检索工具，不能更改试答条件')
    with (root / '.api.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('本题已有并发试答运行，禁止重复发送') from None
        info, pick, state = prepare(api, root, task, revision, question, answer, rubric,
                                    conditions, max_tokens, coverage)
        if isinstance(api, Gateway):
            api.catalog = info['catalog']
        return collect(api, root, info, pick, state, question)


def collect(api, root, info, pick, state, question):
    progress, failures = root / '试答进度.json', root / '故障.json'
    digest, binding = state['draw']['sha256'], state['binding']
    active = pick['selected']
    if 'failures' in state:
        report = read(attachment(root, state['failures'], '替补记录'))
        active = replacements(info, pick, report, digest, file_for=unique_files(root, []))
    else:
        require(not failures.exists(), '有未关联故障记录，先核实上轮进度')
        report = dict(draw_sha256=digest, events=[])
    done = {}
    for trial in state['trials']:
        submission = attachment(root, trial['submission'], '原卷')
        call = read(attachment(root, trial['api_call'], '平台回执'))
        model = trial['model']
        require(model in active and model not in done and call['model'] == model
                and call['run_id'] == trial['run_id'] and call['binding'] == binding
                and call['draw_sha256'] == digest and call['submission_sha256'] == file_hash(submission),
                '已有试答和本轮调用不匹配')
        done[model] = trial
    verify_api_receipts(state['trials'], info['catalog'], digest, unique_files(root, []),
                        question_sha256=info['question_sha256'])

    # 每次提交前落盘。进程中断时，不能把结果未知的请求视作空答重发。
    attempts = state['attempts']
    by_model = {a['model']: a for a in attempts}
    pending = {}
    emit(selected=active, completed=len(done), draw_sha256=digest)

    def start(mid):
        attempt = dict(model=mid, run_id=secrets.token_hex(12), started_at=now(), status='pending')
        attempts.append(attempt)
        by_model[mid] = attempt
        store(progress, state)
        pending[executor.submit(pilot_research.answer, api, mid, question, binding['max_tokens'])] = attempt

    with ThreadPoolExecutor(max_workers=PILOT_SIZE) as executor:
        for mid in active:
            if mid in done:
                continue
            prev = by_model.get(mid)
            if not prev or prev['status'] == 'retry':
                start(mid)
            else:
                emit(model=mid, status='待核', reason=prev.get('reason', '上次请求结果未知'))
        while pending:
            for future in wait(pending, return_when=FIRST_COMPLETED).done:
                attempt = pending.pop(future)
                mid, rid = attempt['model'], attempt['run_id']
                attempt['finished_at'] = now()
                try:
                    result = future.result()
                except GatewayError as error:
                    attempt.update(status='blocked', reason=error.reason)
                    if getattr(error, 'rounds', None):
                        attempt['partial'] = store(root / (rid + '-partial.json'), error.rounds)
                    count = sum(a['model'] == mid for a in attempts)
                    if error.kind and count == 1:
                        attempt['status'] = 'retry'
                        emit(model=mid, status='仅重试故障模型', reason=error.reason)
                        start(mid)
                        continue
                    if error.kind:
                        evidence = store(root / (rid + '-error.txt'), error.reason)
                        report['events'].append(dict(model=mid, run_id=rid, kind=error.kind,
                            no_response=True, reason=error.reason, evidence=evidence))
                        state['failures'] = store(failures, report)
                        attempt['status'] = 'failed'
                        store(progress, state)
                        try:
                            updated = replacements(info, pick, report, digest,
                                                   file_for=unique_files(root, []))
                        except ValueError as exc:
                            emit(model=mid, status='无法补位', reason=str(exc))
                            continue
                        replacement, = set(updated) - set(active)
                        active = updated
                        emit(model=mid, status='按原签补位', replacement=replacement)
                        start(replacement)
                        continue
                    emit(model=mid, status='待核', reason=error.reason)
                else:
                    require(result['model'] == mid and result['content'].strip(), '模型或原卷异常')
                    submission = store(root / (rid + '.txt'), result['content'])
                    attempt['status'] = 'received'
                    receipt = dict(attempt, schema='v3', binding=binding, draw_sha256=digest,
                                   rounds=result['rounds'],
                                   submission_sha256=submission['sha256'], response_id=result['id'],
                                   returned_model=result.get('returned_model', mid),
                                   usage=result['usage'], finish_reason=result['finish_reason'])
                    trial = dict(model=mid, run_id=rid, solver='api-' + rid, isolated=True,
                                 source=API_SOURCE, submission=submission,
                                 api_call=store(root / (rid + '-call.json'), receipt))
                    done[mid] = trial
                    state['trials'].append(trial)
                    calls = [event for turn in result['rounds'] for event in turn['calls']]
                    emit(status='已收卷', run_id=rid, submission=submission, tools=len(calls),
                         tool_errors=sum(c['output']['status'] == 'error' for c in calls))
                store(progress, state)
    require(set(done) == set(active), '保留原签和已收卷，核查待核请求')
    verify_api_receipts(state['trials'], info['catalog'], digest, unique_files(root, []),
                        question_sha256=info['question_sha256'])
    emit(status='三卷已齐，待独立盲判与复核', count=len(done))
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timeout', type=int, default=180, help='每次请求最长秒数')
    parser.add_argument('--max-tokens', type=int, default=4096)
    modes = parser.add_subparsers(dest='mode', required=True)
    modes.add_parser('check', help='只验证授权和模型目录，不发题')
    search = modes.add_parser('check-search', help='查看工具清单并检查 MCP 及 Codex 读取环境，不发题')
    batch = modes.add_parser('run', help='每题每版使用独立的私有目录')
    for mode in (batch, search):
        mode.add_argument('--mcp-only', action='store_true',
                          help='只用指定平台 MCP 检索，省略时同时提供 PubMed、PMC 和 Codex 原文读取')
        mode.add_argument('--require-readers', action='store_true',
                          help='必须同时支持原网页及 PDF 阅读，能力不足时不发题')
    for name in ('question', 'answer', 'rubric', 'directory'):
        batch.add_argument(name, type=Path)
    batch.add_argument('--upstream', type=Path, help='已核验的上游记录，默认取定稿同目录 up.json')
    batch.add_argument('--task', required=True)
    batch.add_argument('--revision', required=True)
    batch.add_argument('--conditions-file', required=True, type=Path)
    args = parser.parse_args()
    if args.mode == 'check-search':
        search_provider(args.require_readers, mcp_only=args.mcp_only)
        return
    api = connect(args.timeout)
    if args.mode == 'check':
        catalog = catalog_for(api, args.max_tokens)
        pool = eligible_models(catalog)
        emit(available=len(catalog['models']), eligible=len(pool),
             gemini=sum(m.startswith('gemini-') for m in pool),
             claude=sum(m.startswith('claude-') for m in pool))
        return
    def load(path):
        return path.read_text(encoding='utf-8-sig')
    protected = (args.answer, args.rubric, args.conditions_file, PRIVATE / 'gateway.key',
                 PRIVATE / MCP_KEY_NAME, PRIVATE / 'models.json', PRIVATE / 'endpoints.json')
    require(not any(p.exists() and args.question.samefile(p) for p in protected), '禁止发送内部文件')
    upstream = args.upstream or args.answer.with_name('up.json')
    require(upstream.is_file(), '请用 --upstream 指明已核验的上游记录')
    private_plan = args.directory / '可答性.json'
    require(not args.question.samefile(upstream) and
            not (private_plan.exists() and args.question.samefile(private_plan)), '禁止发送内部文件')
    run(api, args.directory, args.task, args.revision, load(args.question), args.answer,
        args.rubric, load(args.conditions_file), args.max_tokens, mcp_only=args.mcp_only,
        require_readers=args.require_readers, upstream=upstream)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except (GatewayError, ValueError, LookupError, TypeError, OSError, AttributeError) as exc:
        sys.exit('API 试答未完成，' + str(exc))
