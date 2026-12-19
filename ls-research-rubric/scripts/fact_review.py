"""专业项事实核对。校验覆盖、答卷定位和同项原件，语义和出处可靠性由独立审阅者判断。"""
from blind_review import substantive
from evidence_trace import identity, original
from review_checks import attachment, require
from unanimous_review import verify_retests, missed_relations


def relations(record):
    return {rid: row['fact_relations'] for rid, row in record['checks'].items()
            if 'fact_relations' in row}


def literal(value):
    # “无”“不适用”等也可能是卷文或原始资料中要核验的真实回答。
    return isinstance(value, str) and bool(value.strip())


def check_plan(record, professional):
    """关系只解释已有 D/E，不能在隐藏字段中增设得分条件。"""
    plan = relations(record)
    require(plan.keys() == set(professional), '事实关系须恰好覆盖专业项，不含 K/L')
    for rid, rules in plan.items():
        require(isinstance(rules, dict) and rules and all(map(substantive, rules))
                and len({identity(s) for s in rules}) == len(rules), rid + ' 缺有效事实关系')
        for col, field in [('D', 'pass_quote'), ('E', 'fail_quote')]:
            parts = record['checks'][rid]['links'][col]
            required = {cid for part in parts for cid in part['claim_ids']}
            covered = set()
            for name, rule in rules.items():
                field_value = rule.get(field) if isinstance(rule, dict) else None
                quotes = field_value if isinstance(field_value, list) else [field_value]
                require(quotes and all(map(literal, quotes)), f'{rid} {name} 缺可见判据 {col}')
                for quote in quotes:
                    matches = [part for part in parts if quote in part['fragment']]
                    require(matches, f'{rid} {name} 未关联可见判据 {col}')
                    covered.update(cid for part in matches for cid in part['claim_ids'])
            require(covered == required, f'{rid} 事实关系未覆盖 {col} 的全部关联主张')
    return plan


def extend_sources(root, owner, allowed, plan, text):
    """补充材料只对本卷、本项开放。上游、K/L 和其他卷的来源表均不修改。"""
    extra = owner.get('fact_sources', {})
    require(isinstance(extra, dict) and extra.keys() <= plan.keys(), '补充原件未对应专业项')
    for rid, refs in extra.items():
        require(isinstance(refs, dict) and refs, rid + ' 缺补充来源')
        for key, ref in refs.items():
            require(substantive(key) and key.startswith('X:') and substantive(key[2:]) and key not in allowed[rid]
                    and isinstance(ref, dict) and all(substantive(ref.get(k)) for k in
                    ('origin', 'locator', 'scope', 'path', 'sha256')), rid + ' 补充来源须独立编号并注明出处、位置和适用范围')
            path = attachment(root, ref, rid + ' 补充原件')
            raw = path.read_text(encoding='utf-8-sig')
            require(literal(raw) and (not text.strip() or identity(raw) != identity(text)), rid + ' 不能把答卷用作补充原件')
            allowed[rid][key] = raw


def vote_claims(votes, ids, text):
    """保留三票中任一人识别的主张。空列表表示本票未找到相应事实。"""
    claims = {rid: set() for rid in ids}
    for vote in votes:
        found = vote.get('fact_quotes')
        require(isinstance(found, dict) and found.keys() == claims.keys(),
                '每张独立原票须逐专业项提取事实原句 fact_quotes')
        for rid, entries in found.items():
            require(isinstance(entries, list), rid + ' 原票事实须按主张分列')
            for item in entries:
                require(isinstance(item, dict) and literal(item.get('quote'))
                        and item['quote'] in text and substantive(item.get('basis')),
                        rid + ' 初判事实原句无法定位或缺少独立查证依据')
                claims[rid].add(item['quote'])
    return claims


def conditional_row(record, rid):
    """整项免答须有已经实测的条件分支，且不能绕过无条件必答的主张。"""
    row = record['fairness']['rows'][rid]
    claims = {cid for part in record['checks'][rid]['links']['D'] for cid in part['claim_ids']}
    return bool(claims and 'inactive' in row['tests'] and claims == row.get('conditions', {}).keys())


def verify_facts(root, owner, votes, final, text, plan, allowed, record, *, single=False, pilot_ids=None):
    """所有专业行均复核。仅有已查实的实质反证或确实遗漏才能据此判失分。"""
    claims = vote_claims(votes, plan, text)
    if pilot_ids is not None:
        require(not single and len(votes)==3, '试答重点复核需要三张原票')
        plan = {k:v for k,v in plan.items() if k in pilot_ids}
    checks = owner.get('fact_checks', {} if pilot_ids is not None else None)
    require(isinstance(checks, dict) and checks.keys() == plan.keys(), '缺逐项事实核验 fact_checks')
    for rid, rules in plan.items():
        items = checks[rid]
        require(isinstance(items, list) and items, rid + ' 缺事实记录')
        seen, quotes, outcomes = {}, set(), set()
        for row in items:
            require(isinstance(row, dict) and substantive(row.get('reason'))
                    and substantive(row.get('relation')) and row['relation'] in rules, rid + ' 未按预设关系记录核验理由')
            status = row.get('result')
            require(status in ('supported', 'contradicted', 'omitted', 'inactive', 'excluded'),
                    rid + ' 关键事实待核或处理无效，须先补证')
            states = seen.setdefault(row['relation'], set())
            states.add(status)
            require(not (states & {'omitted', 'inactive'} and len(states - {'excluded'}) > 1),
                    rid + ' 同一关系不能既有实质判断又记为遗漏或未触发')
            outcomes.add(status)
            if status in ('omitted', 'inactive'):
                require(not row.get('quote'), rid + ' 缺答或未触发不得伪造答卷引文')
                continue
            quote = row.get('quote')
            require(literal(quote) and quote in text, rid + ' 核验主张须逐字定位原卷')
            quotes.add(quote)
            if status == 'excluded':
                require(substantive(row.get('no_effect')), rid + ' 排除的主张须说明为何不影响结论')
                continue
            source, excerpt = row.get('source'), row.get('excerpt')
            require(substantive(source) and source in allowed[rid] and literal(excerpt)
                    and original(allowed[rid][source], excerpt),
                    rid + ' 支持或反驳证据无法在该项原件中定位')
        require(seen.keys() == rules.keys(), rid + ' 事实关系有遗漏')
        if pilot_ids is None:
            require(claims[rid] <= quotes, rid + ' 原票指出的主张未逐一复核')
        elif claims[rid] and not quotes:
            require(substantive(owner.get('recheck',{}).get(rid)),
                    rid + ' 已有引句但未采纳，须说明不适用或不足之处')
        require(all(states - {'excluded'} for states in seen.values()),
                rid + ' 不能只用排除的材料代替该关系的实质核验')
        failed = bool(outcomes & {'contradicted', 'omitted'})
        require(failed or 'supported' in outcomes or conditional_row(record, rid),
                rid + ' 整项免答须有已验证的未触发路径')
        require(final['verdicts'][rid] == int(not failed), rid + ' 实质错漏或已核事实与最终判定冲突')
    if single:
        require(len(votes) == 1 and not missed_relations(votes, final, checks) and not owner.get('retests'),
                '单审漏读事实或有异例，须升级三审')
    else:
        verify_retests(root, owner, votes, final, text, plan, binding(record), pilot=pilot_ids is not None)


def binding(record):
    return dict(task_id=record['task_id'], revision=record['revision'],
                rubric_sha256=record['review']['rubric_sha256'], judges=record['judges'])
