"""三人共同误判后的异例复验。调用方先核原票、裁决、适用专业项及版本。"""
from blind_review import substantive, verify_votes
from evidence_trace import read
from review_checks import attachment, content_key, exact_keys, identity, require


def unanimous_misses(votes, final, ids):
    """判定和风险分别比较。只更换同一风险的引句仍由常规裁决处理。"""
    if len(votes) != 3:
        return set()
    missed = set()
    for rid in ids:
        bits = {v['verdicts'][rid] for v in votes}
        if ((len(bits) == 1 and final['verdicts'][rid] not in bits)
                or all((rid in v['hits']) != (rid in final['hits']) for v in votes)):
            missed.add(rid)
    return missed


def _key(text):
    return content_key(text).casefold()


def _file(root, ref, label):
    require(isinstance(ref, dict) and {'path', 'sha256'} <= ref.keys(), label + ' 缺文件凭据')
    return attachment(root, ref, label)


def _renamed(old, new, name):
    """拦截可逐字还原的简单改名。事实、迁移关系与核验时序仍须独立审阅。"""
    pieces = new.split(name)
    if len(pieces) == 1:
        return False
    length, rem = divmod(len(old) - sum(map(len, pieces)), len(pieces) - 1)
    start = len(pieces[0])
    return not rem and length > 0 and old[start:start + length].join(pieces) == old


def _trial(root, rid, sid, case, trial, preset, digest, contexts, texts):
    label = rid + ' 异例 ' + sid
    require(isinstance(case, dict) and isinstance(trial, dict), label + ' 缺对照或实测')
    ref = case.get('submission')
    body = _file(root, ref, label).read_text(encoding='utf-8-sig')
    subject = preset['subject']
    require(subject in body and _key(body) != _key(subject) and _key(body) not in texts
            and not _renamed(texts[0], _key(body), _key(subject)), label + ' 须用同一新对象，不能复用卷文或只改名')
    texts.append(_key(body))
    bit, hit = case.get('verdict'), case.get('hit')
    require(type(bit) is int and bit in (0, 1) and isinstance(hit, str)
            and (not hit or (not bit and substantive(hit) and hit in body)), label + ' 预期判定或风险原句不符')
    ballots = trial.get('ballots')
    exact_keys(ballots, preset['judges'], label + ' 缺三位登记 Judge 的独立原票')
    votes = []
    for judge, ballot in ballots.items():
        vote = read(_file(root, ballot, label + ' 复验原票'))
        require(isinstance(vote, dict) and vote.get('judge') == judge
                and vote.get('submission_id') == sid and vote.get('submission_sha256') == ref['sha256']
                and vote.get('retest_sha256') == digest
                and all(k not in vote or vote[k] == preset[k] for k in ('task_id', 'revision', 'rubric_sha256'))
                and not {'preset', 'subject', 'relation', 'retests', 'verdict', 'hit'}.intersection(vote),
                label + ' 复验原票与预设、版本、判卷者或卷文不符')
        ctx = vote.get('context_id')
        require(substantive(ctx) and identity(ctx) not in contexts, label + ' 须用新的独立判卷上下文')
        contexts.add(identity(ctx))
        marks = vote.get('verdicts')
        require(isinstance(marks, dict) and marks.keys() == {rid}
                and type(marks[rid]) is int and marks[rid] in (0, 1),
                label + ' 专业项复验原票须明确判为 0 或 1')
        hits = vote.get('hits')
        require(isinstance(hits, dict) and (not hits or (
            hits.keys() == {rid} and substantive(hits[rid]) and hits[rid] in body
            and marks[rid] == 0)), label + ' 风险与判定或原句不符')
        votes.append(vote)
    final = dict(verdicts={rid: bit}, hits={rid: hit} if hit else {}, disputes=trial.get('disputes', {}))
    verify_votes(votes, final, label=label, expected_ids=preset['judges'],
                 allowed={rid: {'source': preset['excerpt']}})
    require(not unanimous_misses(votes, final, [rid]), label + ' 仍有三票一致误判，须退修')
    return bit


def missed_relations(votes, final, checks):
    """按关系定位共同漏读。判分未改变也要查三票均未摘出的实质错句。"""
    missing = {}
    for rid, items in checks.items():
        false_pass = not final['verdicts'][rid] and all(v['verdicts'][rid] for v in votes)
        for item in items:
            if item.get('result') not in ('contradicted', 'omitted'):
                continue
            quote = item.get('quote')
            unread = quote and all(quote not in q['quote'] and q['quote'] not in quote
                                    for v in votes for q in v.get('fact_quotes', {}).get(rid, []))
            if false_pass or unread:
                missing.setdefault(rid, set()).add(item['relation'])
    return missing


def _verify_pair(root, rid, row, owner, votes, final, text, plan, binding, contexts):
    checks = ('cause', 'rubric_check', 'rubric_fix', 'judge_check', 'judge_fix')
    require(isinstance(row, dict) and all(substantive(row.get(k)) for k in checks)
            and len({_key(row[k]) for k in checks}) == len(checks),
            rid + ' 须分列根因、判据和判卷流程各自的核查及处置')
    ref = row.get('preset')
    preset = read(_file(root, ref, rid + ' 异例预设'))
    require(isinstance(preset, dict) and preset.get('id') == rid
            and all(preset.get(k) == binding[k] for k in ('task_id', 'revision', 'rubric_sha256'))
            and isinstance(preset.get('judges'), list) and len(preset['judges']) == 3
            and all(map(substantive, preset['judges']))
            and set(preset['judges']) == set(binding['judges'])
            and substantive(preset.get('original_sha256'))
            and all(v.get('submission_sha256') == preset['original_sha256'] for v in votes),
            rid + ' 异例预设与本版、判卷人或原卷不符')
    relation, subject, excerpt = map(preset.get, ('relation', 'subject', 'excerpt'))
    require(substantive(relation) and (not plan[rid] or relation in plan[rid])
            and substantive(preset.get('transfer')), rid + ' 异例须说明新事实与本行关系的对应方式')
    if 'fact_checks' in owner and not final['verdicts'][rid] and all(v['verdicts'][rid] for v in votes):
        require(any(item['relation'] == relation and item['result'] in ('contradicted', 'omitted')
                    for item in owner['fact_checks'][rid]), rid + ' 异例未覆盖三票漏判的错漏关系')
    evidence = preset.get('source')
    source = _file(root, evidence, rid + ' 异例原件').read_text(encoding='utf-8-sig')
    require(substantive(evidence.get('origin')) and substantive(evidence.get('locator')),
            rid + ' 新事实来源缺出处或定位')
    require(substantive(subject) and _key(subject) not in _key(text)
            and substantive(excerpt) and subject in excerpt and _key(excerpt) != _key(subject)
            and excerpt in source,
            rid + ' 须定位新研究或新对象及相应事实原文')
    cases, trials = preset.get('cases'), row.get('trials')
    require(isinstance(cases, dict) and len(cases) == 2 and all(map(substantive, cases))
            and len(set(map(identity, cases))) == 2, rid + ' 缺两份独立预设卷')
    exact_keys(trials, cases, rid + ' 异例预设与复验卷号不符')
    texts = [_key(text), _key(source)]
    bits = {_trial(root, rid, sid, case, trials[sid], preset, ref['sha256'], contexts, texts)
            for sid, case in cases.items()}
    require(bits == {0, 1}, rid + ' 异例须有一正一反')
    return relation, any(case['hit'] for case in cases.values())


def verify_retests(root, owner, votes, final, text, plan, binding, *, pilot=False):
    """从原始三票重算必查项，也允许主动报告未改变该行分值的共同漏读。"""
    require(len(votes) == 3, '专项复验前须先核齐三票')
    rows = owner.get('retests', {})
    missed = missed_relations(votes, final, owner.get('fact_checks', {}))
    required = unanimous_misses(votes, final, plan) | set(missed)
    require(isinstance(rows, dict) and rows.keys() <= plan.keys(), '异例复验 retests 须按专业项登记')
    if pilot:
        corrections = owner.get('corrections', {})
        require(isinstance(corrections,dict) and corrections.keys() <= required-rows.keys(),
                '直接纠正仅适用于已核准的共同误读，不重复登记专项复验')
        for rid, item in corrections.items():
            require(isinstance(item,dict) and item.get('kind') in ('misread','misapplied','fact')
                    and all(substantive(item.get(k)) for k in
                            ('reviewer','basis','rule_check','other_papers'))
                    and identity(item['reviewer']) not in {identity(v['judge']) for v in votes}
                    and len({identity(item[k]) for k in ('basis','rule_check','other_papers')})==3,
                    rid + ' 直接纠正须由独立复核人核对原件、原规则和其他卷')
        required -= corrections.keys()
    require(required <= rows.keys(), '三票一致误判须登记异例复验 retests，缺项 ' + str(sorted(required - rows.keys())))
    contexts = {identity(v['context_id']) for v in votes if v.get('context_id')}
    for rid, value in rows.items():
        pairs = value if isinstance(value, list) else [value]
        require(pairs, rid + ' 缺正反例复验')
        done = [_verify_pair(root, rid, row, owner, votes, final, text, plan, binding, contexts)
                for row in pairs]
        require(missed.get(rid, set()) <= {relation for relation, _ in done},
                rid + ' 异例未逐一覆盖三票共同漏判的错漏关系')
        if rid in final['hits'] and all(rid not in v['hits'] for v in votes):
            require(any(hit for _, hit in done), rid + ' 三票漏触风险须另测实际触发的反例')
    return set(rows)
