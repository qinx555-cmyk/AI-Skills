"""不放回抽取三个试答模型并记录候选版。模型调用和独立判卷由主控分开执行。"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import secrets
import sys

from evidence_trace import canonical, fields, identity, local, read
from fair_review import coverage_plan, check_trial, crosscheck, pilot_conditions
from pilot_pool import API_SOURCE, eligible_models, verified_model
from trace_integrity import verify_trace
from review_checks import attachment, require


PILOT_SIZE = 3


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text_hash(text):
    return hashlib.sha256(text.strip().replace('\r\n', '\n').encode()).hexdigest()


def ticket(task, revision, question, answer_hash, rubric_hash, conditions, models, *,
           catalog=None, historical=False, legacy=False, coverage=None):
    require(isinstance(models, list), "需要模型清单")
    candidates = sorted({m.strip() for m in models if m.strip()})
    require(candidates and len(candidates) == len({identity(m) for m in candidates}),
            '需要无别名冲突的可用模型清单')
    require(legacy or len(candidates) >= PILOT_SIZE, '至少需要 3 个不同的可用模型')
    require(all(v.strip() for v in [task, revision, question, conditions]), '任务与工具条件不完整')
    info = dict(task_id=task, revision=revision, question_sha256=text_hash(question),
                answer_sha256=answer_hash, rubric_sha256=rubric_hash,
                conditions_sha256=text_hash(conditions), models=candidates)
    if coverage is not None:
        coverage_plan(coverage, question)
        info['coverage_sha256'] = canonical(coverage)
    if not historical:
        require(candidates == eligible_models(catalog), '候选池与平台目录筛选结果不符')
        info['catalog'] = catalog
    return info


def _preferred_families(info):
    """仅新 API 目录按厂商和模型 ID 双重匹配。历史抽签沿用原排序。"""
    catalog = info.get('catalog') or {}
    if catalog.get('source') != API_SOURCE:
        return {}
    prefixes = {'google': 'gemini-', 'anthropic': 'claude-'}
    families = {}
    for row in catalog['models']:
        vendor, mid = identity(row['vendor']), row['id']
        if vendor in prefixes and identity(mid).startswith(prefixes[vendor]):
            families[mid] = vendor
    return families


def select_three(info, nonce, unavailable=()):
    """同一份随机排序依次覆盖两家、优先两家、其余补缺。替补不动其他卷。"""
    models = info['models']
    require(len({identity(m) for m in models}) == len(models) >= PILOT_SIZE,
            '至少需要 3 个不同的可用模型')
    ranked = sorted(models, key=lambda model: canonical([info, nonce, model]))
    families = _preferred_families(info)
    selected = []

    def add_one():
        require(ranked, '替补后不足 3 个不同的可用模型')
        covered = {families[m] for m in selected if m in families}
        preferred = [m for m in ranked if m in families]
        missing = [m for m in preferred if families[m] not in covered]
        pick = (missing or preferred or ranked)[0]
        selected.append(pick)
        ranked.remove(pick)

    for _ in range(PILOT_SIZE):
        add_one()
    for model in unavailable:
        require(model in selected, '不可跳过未抽中或已替补的模型')
        selected.remove(model)
        add_one()
    return selected


def draw(info):
    require(info['models'] == eligible_models(info.get('catalog')), '抽签池与平台目录不符')
    nonce = secrets.token_hex(32)
    return dict(info, nonce=nonce, selected=select_three(info, nonce))


def check_draw(actual, info, *, legacy=False):
    nonce = actual['nonce']
    require(isinstance(nonce, str) and re.fullmatch('[0-9a-f]{64}', nonce), '无效的试抽记录')
    if legacy:  # 仅在正式判卷核对已冻结的旧版单卷记录。
        selected = info['models'][int(canonical([info, nonce]), 16) % len(info['models'])]
    else:
        selected = select_three(info, nonce)
    require(actual == dict(info, nonce=nonce, selected=selected),
            '试答抽签与候选版、候选池或所选模型不一致')


def replacements(info, pick, failures, draw_hash, *, file_for, occupied=()):
    """替补只能顺延。无答卷的真实故障由终审另核原件。"""
    require(failures['draw_sha256'] == draw_hash, '故障记录与试答抽签不符')
    events = failures['events']
    require(isinstance(events, list) and events, '缺少调用故障记录')
    used = set(occupied)
    for event in events:
        fields(event, 'model reason')
        require(event.get('kind') in ('platform_error', 'model_unavailable')
                and event.get('no_response') is True
                and not {'submission', 'submission_sha256'}.intersection(event),
                '只能替补未收到答卷的平台故障或不可用模型')
        fields(event, 'run_id')
        key = identity(event['run_id'])
        require(key not in used, '故障批次重复或已取得答卷')
        used.add(key)
        evidence = file_for(event['evidence'], '调用故障原件').read_text(encoding='utf-8-sig')
        require(comment(event, 'reason') in evidence, '调用故障原件中无对应报错')
    return select_three(info, pick['nonce'], [event['model'] for event in events])


def file_key(path):
    stat = Path(path).stat()
    return stat.st_dev, stat.st_ino


def unique_files(root, reserved):
    """识别硬链接和路径别名。不同独立原件可以有相同答题文字。"""
    used = {file_key(path) for path in reserved if path is not None}

    def check(ref, label):
        path = attachment(root, ref, label)
        key = file_key(path)
        require(key not in used, label + ' 文件重复使用')
        used.add(key)
        return path

    return check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('question', 'answer', 'rubric', 'out'):
        parser.add_argument(field, type=Path)
    for field in ('task', 'revision', 'conditions'):
        parser.add_argument('--' + field, required=True)
    parser.add_argument('--catalog', type=Path, required=True, help='指定平台模型目录 JSON')
    parser.add_argument('--failures', type=Path, help='按原签顺序替补，仅限有调用故障记录时使用')
    args = parser.parse_args()
    catalog = read(args.catalog)
    info = ticket(args.task, args.revision, args.question.read_text(encoding='utf-8-sig'),
                  file_hash(args.answer), file_hash(args.rubric), args.conditions,
                  eligible_models(catalog), catalog=catalog)
    if args.out.exists():
        pick = read(args.out)
        check_draw(pick, info)
    else:
        require(args.failures is None, '替补必须使用原始抽签文件')
        pick = draw(info)
        with args.out.open('x', encoding='utf-8') as stream:
            json.dump(pick, stream, ensure_ascii=False, indent=2)
    draw_hash = file_hash(args.out)
    selected = pick['selected']
    if args.failures is not None:
        check = unique_files(args.out.parent, [args.question, args.answer, args.rubric,
                                               args.out, args.failures])
        selected = replacements(info, pick, read(args.failures), draw_hash, file_for=check)
    print(json.dumps({'selected': selected, 'pool_size': len(info['models']),
                      'draw_sha256': draw_hash}, ensure_ascii=False))


def pilot_files(record, root, upstream, answer, workbook):
    """试答不能挪用已核验的定稿、原稿、审核材料或其他卷的轨迹。"""
    root = Path(root)
    prior = local(root, record['upstream_review'])
    review = upstream['review']
    receipt = attachment(prior.parent, {'path': review['evidence'],
                                       'sha256': review['evidence_sha256']}, '上游终审')
    reserved = [answer, workbook, prior, receipt]
    reserved.extend(root / path for path in record.get('ballots', {}).values())
    reserved.extend(prior.parent / item['capture'] for item in upstream['evidence'].values())
    if record.get('execution_trace'):
        reserved.append(root / record['execution_trace']['path'])
    if upstream.get('mode') == 'synthesis':
        prod = upstream['production']
        files = [*prod['drafts'].values(), prod['ruling']]
        if 'initial' in prod:
            files.extend([prod['initial'], *prod['supplements'].values()])
        reserved.extend(prior.parent / item['path'] for item in files)
    return read(receipt), unique_files(root, reserved)


def comment(obj, key):
    value = obj.get(key)
    require(isinstance(value, str) and value.strip().strip('。.!！').strip().casefold()
            not in ('', '-', '?', '/', '无', '略', '同上', '待核', '未核', '未实测', '未测试',
                    'todo', 'tbd', 'n/a', 'ok'), '空白或占位字段 ' + key)
    return value.strip()


def verify_api_receipts(trials, catalog, digest, file_for, *, question_sha256=None):
    """API 原卷须各有独立回执，三次请求的正文摘要和输出上限须相同。"""
    response_ids, settings, calls = set(), None, {}
    for trial in trials:
        call = read(file_for(trial['api_call'], '试答 API 回执'))
        fields(call, 'response_id started_at finished_at finish_reason')
        # 首版接口只接受请求与回包 ID 完全相等的结果，两者共用 model。
        # 支持别名后须记录两个 ID，绝不把空值或不同版本视为同一模型。
        retrieval = 'retrieval' in catalog
        if retrieval:
            require(call.get('schema') == 'v3', '检索试答须保留 v3 回执')
        else:
            require(call.get('schema', 'v1') in ('v1', 'v2') and 'retrieval' not in call['binding'],
                    '未知的 API 回执格式')
        if call.get('schema') in ('v2', 'v3') or 'returned_model' in call:
            fields(call, 'returned_model')
        require(call['response_id'] not in response_ids and call['status'] == 'received'
                and call['run_id'] == trial['run_id'] and call['model'] == trial['model']
                and verified_model(catalog, call['model'], call.get('returned_model', call['model']))
                and call['draw_sha256'] == digest
                and call['submission_sha256'] == trial['submission']['sha256'],
                'API 回执与原签、模型、调用或原卷不符')
        if retrieval:
            from pilot_research import verify_rounds
            if question_sha256:
                binding = call['binding']
                require(binding.get('normalized_input_sha256', binding['input_sha256']) == question_sha256,
                        '试答首轮输入与题面不一致')
            verify_rounds(call, catalog, response_ids)
        else:
            response_ids.add(call['response_id'])
        binding = call['binding']
        require(binding['source'] == API_SOURCE and re.fullmatch('[a-f0-9]{64}', binding['input_sha256'])
                and type(binding['max_tokens']) is int and binding['max_tokens'] > 0
                and (settings is None or settings == binding), 'API 输入或条件不一致')
        settings = binding
        calls[trial["run_id"]] = call
    return calls


def dispute_sources(record, upstream, response, trace_text=''):
    """只在已经核实过的题卷及证据关系中，为每个考点单独建立可回查范围。"""
    allowed = {}
    for rid, item in record['checks'].items():
        if 'required_skills' in item:
            allowed[rid] = {'trace': trace_text} if trace_text else {'task_basis': item['task_basis']}
        elif 'links' in item:
            allowed[rid] = {eid: upstream['evidence'][eid]['excerpt']
                            for links in item['links'].values() for link in links
                            for eid in link['evidence_ids']}
        else:
            allowed[rid] = {'submission': response, 'task_basis': item['task_basis']}
    # 已逐条通过公平性验证的其他解法，可能使用不同于参考答案的独立原件。
    for need, items in record.get('fairness', {}).get('alternatives', {}).items():
        for item, route in zip(items, upstream['openness'][need]['alternatives']):
            allowed[item['id']].update({eid: upstream['evidence'][eid]['excerpt']
                                        for eid in route['evidence_ids']})
    return allowed


def verify_pilot(record, root, question, upstream, weights, caps, process, *, answer=None, workbook=None, ledger, tested=None):
    """验收真实开发卷。低分可以成立，满分也必须有逐项反查。"""
    pilot = record.get('pilot')
    require(isinstance(pilot, dict), '缺少随机模型试答和反查记录')
    trials = pilot.get('trials')
    require(isinstance(trials, list) and len(trials) == PILOT_SIZE
            and all(isinstance(t, dict) for t in trials), '试答必须恰有 3 份独立答卷')
    comment(pilot, 'comparison')
    comment(pilot, 'extra_claims_check')
    require(pilot.get('issues', []) == [], '跨卷复核仍有未决问题')
    receipt, file_for = pilot_files(record, root, upstream, answer, workbook)
    pick = read(file_for(pilot['draw'], '试答抽签'))
    review = record['review']
    info = ticket(record['task_id'], record['revision'], question, review['answer_sha256'],
                  review['rubric_sha256'], record['conditions'], pick['models'],
                  catalog=pick.get('catalog'), coverage=pilot.get('coverage'))
    check_draw(pick, info)
    for trial in trials:
        fields(trial, 'model run_id solver')
        require(trial.get('source') == info['catalog']['source'], '试答来源与指定平台原签不一致')
    selected = pick['selected']
    if 'failures' in pilot:
        failures = read(file_for(pilot['failures'], '试答调用故障'))
        selected = replacements(info, pick, failures, pilot['draw']['sha256'], file_for=file_for,
                                occupied={identity(t['run_id']) for t in trials})
    require(sorted(t['model'] for t in trials) == sorted(selected),
            '实际试答模型与抽签不一致或模型重复')
    for key, label in [('run_id', '试答执行批次 run_id'), ('solver', '试答者 solver')]:
        require(len({identity(t[key]) for t in trials}) == len(trials), label + ' 重复')
    if tested is not None:
        coverage_plan(pilot.get('coverage'), question, upstream['requirements'])
        require(info['catalog']['source'] == API_SOURCE and 'retrieval' in info['catalog'],
                '新设计须使用指定平台的官方 API 和同版自主检索回执')
        if 'handoff' in upstream:
            import pilot_mcp, pilot_pharma
            from pilot_research import COMBINED
            rules = info['catalog']['retrieval']
            modes = {COMBINED: 'combined', pilot_mcp.VERSION: 'mcp-only'}
            require(rules.get('version') in modes, '旧检索版本只允许历史回放')
            mode = modes[rules['version']]
            pilot_conditions(upstream, pilot['coverage'], mode)
            mcp = rules['mcp'] if mode == 'combined' else rules
            require(set(mcp['routes']) == set(pilot_pharma.SPECS),
                    '检索工具清单与任务交接不符')
            comment(pilot, 'difficulty_check')
    collected = []
    excluded = {identity(person) for person in [*record['authors'], *upstream['authors'],
                *record['judges'], review['reviewer'], receipt['reviewer'], receipt['challenger']]}
    for trial in trials:
        require(identity(trial['solver']) not in excluded,
                '试答者不能兼任制作、判卷或审核角色')
        require(trial.get('isolated') is True, '试答须使用未见标准答案和评分表的独立上下文')
        response = file_for(trial['submission'], '模型原卷').read_text(encoding='utf-8-sig')
        require(response.strip(), '没有收到模型原卷')
        grade = read(file_for(trial['grade'], '试答判卷'))
        binding = dict(submission_sha256=trial['submission']['sha256'],
                       draw_sha256=pilot['draw']['sha256'], run_id=trial['run_id'])
        require(all(grade.get(k) == v for k, v in binding.items())
                and grade.get('model') == trial['model'],
                '判卷与抽签、试答模型、原卷或执行批次不符')
        fields(grade, 'judge')
        require(grade['judge'] in record['judges'], '试答须由登记的独立盲判者判卷')
        pending = verify_marks(grade, response, weights, caps, process)
        trace_text = verify_grade(trial, grade, pending, weights, caps, process, file_for, record)
        ledger.register(response, trial.get('trace', {}).get('sha256'),
                        grade['verdicts'], grade['hits'], grade['final'])
        votes = []
        collected.append((trial, grade, response, votes))
        if 'handoff' in upstream or 'ballots' in trial or record['high_impact']:
            ballots = trial.get('ballots')
            if 'handoff' in upstream:
                require(isinstance(ballots, dict) and ballots.keys() == set(record['judges'])
                        and len(ballots) == 3, '每卷须有 3 个独立 AI Judge 的原始判票')
            else:
                require(isinstance(ballots, dict) and ballots.keys() <= set(record['judges'])
                        and grade['judge'] in ballots and len(ballots) >= (2 if record['high_impact'] else 1),
                        '历史试答原票不足或与登记名单不符')
            for judge, ref in ballots.items():
                vote = read(file_for(ref, '试答原始判票'))
                require(vote['judge'] == judge and all(vote.get(k) == v for k, v in binding.items())
                        and not {'model', 'solver'}.intersection(vote), '试答原始判票身份或卷号错配')
                verify_marks(vote, response, weights, caps, process)
                votes.append(vote)
                if any(vote[k] != grade[k] for k in ('hits', 'verdicts')):
                    comment(grade, 'adjudication')
            if 'handoff' in upstream:
                from blind_review import verify_votes
                verify_votes(votes, grade, label='试答 ' + trial['run_id'],
                             expected_ids=record['judges'],
                             allowed=dispute_sources(record, upstream, response, trace_text))
    if info['catalog']['source'] == API_SOURCE:
        calls = verify_api_receipts(trials, info['catalog'], pilot['draw']['sha256'], file_for,
                                    question_sha256=info['question_sha256'])
    if tested is not None:
        for trial, grade, response, votes in collected:
            check_trial(trial, grade, response, calls[trial['run_id']])
        crosscheck(record, [(grade, votes) for _, grade, _, votes in collected], tested)
    return True


def verify_marks(ballot, answer, weights, caps, process):
    verdicts, hits = ballot['verdicts'], ballot['hits']
    require(isinstance(verdicts, dict) and verdicts.keys() == weights.keys(), '试答逐项判定不齐')
    require(isinstance(hits, dict) and hits.keys() <= caps.keys(), '试答风险不在候选表内')
    require(isinstance(ballot['reasons'], dict) and ballot['reasons'].keys() == weights.keys(),
            '试答逐项理由与判据不对应')
    pending = set()
    for rid, bit in verdicts.items():
        if bit == '?' and rid in process:
            pending.add(rid)
        else:
            require(type(bit) is int and bit in (0, 1), rid + ' 试答非二元判定')
        comment(ballot['reasons'], rid)
    for rid, quote in hits.items():
        require(verdicts[rid] == 0 and isinstance(quote, str) and quote.strip() and quote in answer,
                rid + ' 风险与试答原句或逐项得分不符')
    if pending:
        comment(ballot, 'pending_reason')
    return pending


def verify_grade(trial, grade, pending, weights, caps, process, file_for, record):
    verdicts, hits = grade['verdicts'], grade['hits']
    content = ''
    require(isinstance(trial['recheck'], dict) and trial['recheck'].keys() == weights.keys(),
            '空白或占位字段，试答逐项复核与判据不对应')
    for rid in weights:
        comment(trial['recheck'], rid)
    if process - pending or 'trace' in trial:
        trace = trial.get('trace')
        require(isinstance(trace, dict) and trace.get('run_id') == trial['run_id']
                and trace.get('submission_sha256') == trial['submission']['sha256'],
                '试答已判 K 缺同卷执行轨迹')
        path = file_for(trace, '试答轨迹')
        decisions = trace.get('decisions')
        require(process - pending and isinstance(decisions, dict)
                and decisions.keys() == process - pending, '试答 K 轨迹与已判项目不符')
        raw = path.read_bytes()
        content = raw.decode('utf-8-sig')
        verify_trace(raw, record['task_id'], record['revision'], trial['run_id'],
                     trial['submission']['sha256'], {rid: verdicts[rid] for rid in decisions},
                     decisions, {rid: record['checks'][rid]['required_skills'] for rid in process})
        for rid, decision in decisions.items():
            require(decision.get('pass') is bool(verdicts[rid])
                    and comment(decision, 'excerpt') in content, rid + ' 试答 K 结论或轨迹片段不符')
    total = sum(weights.values())
    require(grade['total'] == total, '试答分母改变')
    if pending:
        require(grade['raw'] is None and grade['final'] is None, '试答 K 待核不得给出总分')
    else:
        raw = sum(weights[rid] * bit for rid, bit in verdicts.items())
        final = min([raw / total] + [caps[rid] for rid in hits])
        require(type(grade['raw']) in (int, float) and grade['raw'] == raw
                and type(grade['final']) in (int, float) and abs(grade['final'] - final) <= 0.00005,
                '试答加权分或封顶不符')
    for field in ('question_check', 'answer_check', 'rubric_check'):
        comment(trial, field)
    require(trial.get('issues') == [], '试答发现的问题尚未解决，应退回修订并重新试答')
    return content


if __name__ == '__main__':
    try:
        main()
    except (ValueError, LookupError, TypeError, OSError, AttributeError) as e:
        sys.exit('未能完成试抽，' + str(e))
