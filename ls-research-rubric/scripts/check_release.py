"""验收 1211 交付，设计态自动登记退回项并继承复验。冻结回放只读。"""

import argparse
import hashlib
import json
import re
import sys
from contextlib import closing, nullcontext
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from audit_1211 import HOME, audit, rows
from template_1211 import validate_template
from evidence_trace import canonical, digest, identity, local, read, verify_release
from review_checks import attachment
from evidence_trace import assess_handoff, assess_scope
from fair_review import fairness
import focused_review
from calibration_scope import preflight, snapshot, verify_scope, worklist
from granularity_review import verify_for_impact
from fact_review import check_plan, relations
from model_pilot import verify_pilot
from pilot_history import record_round
import calibration_decisions as decisions
from grading_boundaries import JudgmentLedger, paper, risk_marks, verify_boundaries
from risk_rules import parse_rule, split_links, substantive
from trace_integrity import identifiers, verify_trace
from weight_review import verify_weights
from fulltext_review import verify_fulltext
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from loop_guard import Gate
from delivery_checks import verify_answer_delivery, verify_rubric_delivery

PILOT_POLICY = "approved-non-gpt-v1"

REASONING_TYPES = {f"R{i:02d}" for i in range(1, 13)}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"验收记录键重复 {key}")
        result[key] = value
    return result


def note(obj, key):
    value = obj.get(key)
    require(isinstance(value, str) and value.strip().casefold() not in
            ("", "/", "-", "?", "待核", "未测试", "未实测", "todo", "tbd", "n/a"),
            f"缺少有效记录 {key}")
    return value.strip()


def names(values):
    require(isinstance(values, list) and all(isinstance(v, str) and v.strip() for v in values),
            "人员或编号清单格式错误")
    result = {v.strip() for v in values}
    require(len(result) == len(values), "清单有重复项")
    return result


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def worksheet(path, log, k_weight=None, *, historical=False, replay_pinned=False, identity=None,
              weight_profile=None):
    with closing(load_workbook(path, read_only=True)) as book, \
            closing(load_workbook(path, read_only=True, data_only=True)) as cache:
        home = rows(book[HOME], 4)
        title = home[19][3]
        require(audit(book, cache, title, review_log=log, k_weight=k_weight,
                      historical=historical, replay_pinned=replay_pinned,
                      identity=identity, weight_profile=weight_profile) == 0, "工作簿结构校验失败")
        data = rows(book[title], 9)
    return scoring_parameters(home, data)


def scoring_parameters(home, data):
    """收卷与验收共用实际工作簿的考点、权重、风险及过程项。"""
    title = home[19][3]
    weights = {r[0]: r[2] for r in home[20:32]}
    end = next(i for i in range(36, len(home)) if home[i][0] == "风险标记criteria总数")
    limits = {r[0]: r[2] for r in home[36:end]}
    points = {}
    caps = {}
    process = set()
    for row in data[12:]:
        if not any(row):
            continue
        rid, module, risk = row[0], row[1], row[8]
        require(isinstance(rid, str) and rid.strip() == rid, "考点编号无法唯一对应")
        weight = weights[module]
        require(type(weight) in (int, float) and weight > 0, f"{rid} 权重不可复算")
        points[rid] = weight
        if risk:
            cap = limits[risk]
            require(type(cap) in (int, float) and 0 <= cap <= 1, f"{rid} 上限不可复算")
            caps[rid] = cap
        if module.startswith("K_"):
            process.add(rid)
    # Only visible, substantive criteria can carry an inference failure.
    failures = {row[0]: row[4] for row in data[12:] if any(row)
                and not row[1].startswith(("K_", "L_"))}
    return title, data[3][1], points, caps, process, failures


def reasoning_checks(record, failures, trial, risk_rows=frozenset()):
    """Check the pre-design inventory against the visible rules and blind tests."""
    plan = record.get("reasoning")
    require(isinstance(plan, dict), "缺少事先盘点的 reasoning，旧记录须补做推理检查")
    note(plan, "plan")
    note(record["review"], "reasoning_check")
    excluded, scenarios, tests = plan["excluded"], plan["scenarios"], plan["tests"]
    require(all(isinstance(v, dict) for v in (excluded, scenarios, tests)),
            "推理排除项、预判错误和测试均须为对象")
    require(set(excluded) <= REASONING_TYPES, "推理排除项含未知编号")
    for code in excluded:
        reason = note(excluded, code)
        require(reason not in ("不适用", "无", "略"), f"{code} 未说明为何不适用")
    require(set(tests) == set(scenarios), "推理测试与预判错误不对应")
    if not scenarios:
        note(plan, "no_inference_reason")
    covered, targets, appended, edits = set(), set(), set(), set()
    needs, hazards = record["requirements"], record["hazards"]
    for key, scenario in scenarios.items():
        require(key.strip(), "推理场景编号为空")
        types = names(scenario["types"])
        require(types and types <= REASONING_TYPES | {"RX"}, f"{key} 推理错误类别有误")
        covered.update(types - {"RX"})
        need = note(scenario, "need")
        note(scenario, "boundary")
        note(scenario, "fault")
        test = tests[key]
        rid = note(test, "id")
        require(need in needs and rid in needs[need] and rid in failures,
                f"{key} 没有映射到该题意对应的专业考点")
        quote = note(test, "fail_quote")
        require(quote in failures[rid], f"{key} 对应的 Fail 条件在 {rid} 不可见")
        if rid in risk_rows:
            parts = parse_rule(failures[rid], True, rid)
            require(quote in parts[1 if "hazard" in test else 0],
                    f"{key} 请引用对应的普通失分或风险触发正文，非触发例外不能作失分依据")
        targets.add(rid)
        require(test["mode"] in ("append", "replace"), f"{key} 反例形式错误")
        if test["mode"] == "append":
            appended.add(rid)

        require(("hazard" in test) != ("negative" in test),
                f"{key} 需提供推理反例或引用已核验的高影响反例")
        if "hazard" in test:
            error = note(test, "hazard")
            require(error in hazards and hazards[error]["id"] == rid,
                    f"{key} 高影响反例与目标项不符")
            negative = hazards[error]["severe"]
        else:
            negative = test["negative"]
            trial(negative, rid, "reasoning")
        positive = test["positive"]
        trial(positive, rid, "positive")
        edit = note(negative, "edit")
        require(edit not in edits and edit != note(positive, "edit"),
                f"{key} 需独立反例和不同的合格对照，同一错误可合并多个类型")
        edits.add(edit)
    require(not covered.intersection(excluded), "同一推理类型同时被排除和采用")
    missing = REASONING_TYPES - covered - set(excluded)
    require(not missing, f"缺推理类型核查 {sorted(missing)}")
    if not focused_review.enabled(record):
        require(targets == appended, f"缺完整答卷追加错误测试 {sorted(targets - appended)}")


def legacy_freeze_id(record):
    """Reproduce a historical ID for read-only comparison, never for acceptance."""
    review = record["review"]
    fields = [record["task_id"], record["revision"], review["answer_sha256"],
              review["rubric_sha256"], note(record, "conditions"), record["upstream_sha256"],
              {rid: item.get("links",item.get("task_basis")) for rid,item in record["checks"].items()}]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def v2_freeze_id(record):
    """Bind the rules, preserving array order. Trial results live in trace_sha256."""
    review = record["review"]
    return canonical({
        "schema": "1211-freeze-v2",
        **({"boundaries": {k: [{key: v for key, v in entry.items() if key != "tests"}
                             for entry in records] for k, records in record["boundaries"].items()
                            if k in ("groups", "paths")}} if "boundaries" in record else {}),
        **({"k_weight_override": record["k_weight_override"]} if "k_weight_override" in record else {}),
        "task_id": record["task_id"], "revision": record["revision"],
        "answer": review["answer_sha256"], "rubric": review["rubric_sha256"],
        "upstream": record["upstream_sha256"], "conditions": note(record, "conditions"),
        "high_impact": record["high_impact"], "requirements": record["requirements"],
        "checks": {rid: {k: v for k, v in item.items() if k not in {"negative", "missing"}}
                   for rid, item in record["checks"].items()},
        "hazards": {error: item["id"] for error, item in record["hazards"].items()},
        "reasoning": record["reasoning"]["scenarios"],
    })


def v3_freeze_id(record):
    # 固定适用制度。兼容性不能由待核材料是否缺字段决定。
    return canonical({"schema": "1211-freeze-v3", "policy": PILOT_POLICY,
                      "rules": v2_freeze_id(record)})


def v4_freeze_id(record):
    prior = v3_freeze_id(record)
    if not record["hazards"]:
        return prior
    rules = {key: {k: item.get(k) for k in ("eligibility", "trigger")}
             for key, item in record["hazards"].items()}
    return canonical({"schema": "1211-freeze-v4", "previous": prior, "risk_rules": rules})


def freeze_id(record):
    # 试答结果不参与事前规则指纹。完整校准和判卷记录另由清单绑定。
    prior = canonical({'schema': '1211-freeze-v5', 'previous': v4_freeze_id(record)})
    if 'judge_plan' not in record:
        return prior
    v6 = canonical({'schema': '1211-freeze-v6', 'previous': prior,
                    'judges': sorted(record['judges']),
                    'preset': record['judge_plan']['calibration']['sha256']})
    if 'split' in record:
        return canonical(dict(schema='1211-freeze-v9', previous=v6,
                              split=record['split'], links=record['split_links']))
    if 'outcomes' in record:
        return canonical(dict(schema='1211-freeze-v8', previous=v6, outcomes=record['outcomes']['sha256']))
    if 'granularity' not in record:
        return v6
    design = record['granularity']
    require(isinstance(design, dict), '缺有效粒度设计记录')
    return canonical(dict(schema='1211-freeze-v7', previous=v6,
                          design={k: v for k, v in design.items() if k != 'pairs'}))


def manifest_for(record, frozen, ledger):
    plan = relations(record)
    return {**({"split_sha256": canonical(record['split']),
                "split_check": canonical([record['split_links'],record['split_alerts'],
                                          record['review']['split_check']])} if 'split' in record else {}),
            **({"outcomes_sha256": record["outcomes"]["sha256"],
                "outcome_check": canonical(record["review"]["outcome_check"])} if "outcomes" in record else {}),
            **({"granularity_sha256": canonical([record["granularity"], record["review"]["granularity_check"]])}
               if "granularity" in record else {}),
            **({"fact_plan_sha256": canonical(plan)} if plan else {}),
            "schema": "1211-manifest-v1", "task_id": record["task_id"],
            **({"fulltext_review_sha256": canonical(record["review"]["fulltext_review"])}
               if "fulltext_review" in record["review"] else {}),
            **({"weight_review_sha256": canonical([record.get("weight_plan"),
                                                   record["review"].get("weight_check")])}
               if "weight_plan" in record or "weight_check" in record["review"] else {}),
            **({"ai_judges": sorted(record["judges"]), "judge_plan_sha256": canonical(record["judge_plan"])}
               if "judge_plan" in record else {}),
            "revision": record["revision"], "freeze_id": frozen,
            **({"fairness_sha256": canonical(record["fairness"])}
               if frozen == freeze_id(record) else {}),
            "rubric_sha256": record["review"]["rubric_sha256"],
            "answer_sha256": record["review"]["answer_sha256"],
            "upstream_sha256": record["upstream_sha256"], "pilot_policy": PILOT_POLICY,
            "pilot_sha256": canonical(record["pilot"]), "judgments_sha256": ledger.digest(),
            "ballots_sha256": canonical(record["ballot_sha256"]),
            "required_skills": {rid: item["required_skills"] for rid, item in record["checks"].items()
                                if "required_skills" in item}}


def check_manifest(expected, path, trusted_sha):
    require(path and trusted_sha, "须提供独立冻结清单 --manifest 和事先保存的 --expect-manifest")
    raw = Path(path).read_bytes()
    require(hashlib.sha256(raw).hexdigest() == trusted_sha, "独立冻结清单摘要不符")
    saved = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    # 冻结时的回归附件已由外部保管的清单摘要固定，不拿最新任务状态改判历史卷。
    if isinstance(saved, dict) and 'regression_sha256' in saved and 'regression_sha256' not in expected:
        require(re.fullmatch('[a-f0-9]{64}', saved.pop('regression_sha256')), '复验凭据摘要无效')
    require(isinstance(saved, dict) and saved == expected,
            "冻结清单与当前版本、原表、试答材料或同卷最终判定不一致")


def check_people(record, root, upstream):
    prior_root = local(root, record["upstream_review"]).parent
    receipt = read(local(prior_root, upstream["review"]["evidence"]))
    authors = names(record["authors"])
    judges = names(record["judges"])
    makers = {identity(person) for person in authors}
    voters = {identity(person) for person in judges}
    prior = {identity(person) for person in upstream["authors"]}
    informed = prior | {identity(receipt["reviewer"]), identity(receipt["challenger"])}
    final = identity(note(record["review"], "reviewer"))
    require(makers and voters and len(makers) == len(authors) and len(voters) == len(judges),
            "初判或制作人员缺失、同一身份重复登记")
    require(not (voters & (makers | informed))
            and final not in makers | voters | prior, "制作者、独立盲判者与终审者须分离，含上游")
    require(type(record["high_impact"]) is bool, "需明确是否为高影响评测")
    if 'handoff' in upstream:
        require(len(voters) == 3, '须登记 3 个独立 AI Judge')
    else:
        require(not record["high_impact"] or len(voters) >= 2, "历史高影响评测缺两份独立初判")
    ballots, hashes = record.get("ballots"), record.get("ballot_sha256")
    require(isinstance(ballots, dict) and isinstance(hashes, dict)
            and set(ballots) == set(hashes) == judges, "独立初判原卷与摘要须逐人对应")
    for person in judges:
        attachment(root, {"path": note(ballots, person), "sha256": note(hashes, person)},
                   person + " 初判原卷")
    require(len(set(hashes.values())) == len(judges), "独立初判不得重复引用同一份记录")


def check_process(record, root, process, pending, expect_trace):
    note(record, "trace_basis")
    require(record.get("scope") in ("design", "score"), "需明确是制表还是正式判卷")
    require(not pending or record["scope"] == "design", "缺实际执行轨迹，不可发布正式分")
    trace = record.get("execution_trace")
    if process == pending:
        require(trace is None, "K 全部待核时请在 trace_basis 说明缺失，勿登记已判轨迹")
        return
    require(isinstance(trace, dict), "K 已判但没有可回查的平台轨迹")
    require(trace.get("answer_sha256") == record["review"]["answer_sha256"],
            "平台轨迹未绑定同版定稿")
    path = attachment(root, trace, "平台轨迹")
    require(expect_trace and expect_trace == trace["sha256"], "须用独立留存的 --expect-trace 核实平台轨迹")
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    decisions = trace.get("decisions")
    require(isinstance(decisions, dict) and set(decisions) == process - pending,
            "K 已判项与实际轨迹判定不符")
    verify_trace(raw, record["task_id"], record["revision"], note(trace, "run_id"),
                 trace["answer_sha256"], {rid: 1 for rid in decisions}, decisions,
                 {rid: record["checks"][rid]["required_skills"] for rid in process})
    for rid, result in decisions.items():
        require(result.get("pass") is True and note(result, "excerpt") in text,
                rid + " 缺少与通过结论一致的轨迹片段")


def check_risk_cases(item, check, rule, claims, trial, *, focused=False):
    """精简版核三组，旧版核六组。触发与例外分开算，例外不覆盖普通失分。"""
    rid = item["id"]
    basis = item.get("eligibility")
    require(isinstance(basis, dict), f"{rid} 缺少风险标注依据")
    keys = {substantive(basis.get(k), f"{rid} eligibility.{k}")
            for k in ("core", "impact", "evidence", "fit")}
    require(len(keys) == 4, f"{rid} 须分别说明核心成果、后果、证据和分类依据")
    require(note(item, "trigger") == parse_rule(rule, True, rid)[1],
            f"{rid} 风险触发条件与 E 栏正文不一致")
    links = check["links"]
    needed = {c for link in links["D"] for c in link["claim_ids"] if not claims[c].get("supplement")}
    for i, group in enumerate(split_links(links["E"], rid)):
        covered = {c for link in group for c in link["claim_ids"]}
        require(needed <= covered if i == 0 else bool(needed & covered),
                f"{rid} E 栏第 {i+1} 段缺少与 D 对应的核心事实依据")

    # severe 与 control 在公共流程中验过。普通失分可兼用逐行反例。
    trial(item["ordinary"], rid, "reasoning")
    require("0" not in item["control"]["actual"], f"{rid} 撤回并完全改正的对照须通过")
    specimens = {k: item[k] for k in ("ordinary", "severe", "control")}
    if not focused:
        trial(item["positive"], rid, "positive")
        trial(item["append"], rid, "severe")
        specimens.update(negative=check["negative"], positive=item["positive"], append=item["append"])
    require(len({note(s, "edit") for s in specimens.values()}) == len(specimens)
            and len({paper(s).strip() for s in specimens.values()}) == len(specimens),
            f"{rid} 风险边界须有{len(specimens)}份不同的对照")
    for mode, case in specimens.items():
        ordinary, trigger, exception = risk_marks(links["E"], case.get("risk_matches"), rid)
        require(trigger == (rid in case["hits"]), f"{rid} {mode} 触发条件与风险命中不符")
        if mode in ("negative", "ordinary"):
            require(ordinary and not trigger, f"{rid} {mode} 必须只作普通失分")
        elif mode in ("control", "positive"):
            require(not ordinary and exception == (mode == "control"),
                    f"{rid} {mode} 合格卷与例外对照未正确区分")
    if focused:
        return
    good, appended = paper(item["positive"]), paper(item["append"])
    quote = item["append"]["hit_quotes"][rid]
    require(good.strip() and appended.startswith(good) and quote in appended[len(good):],
            f"{rid} 追加卷须保留完整正确答卷且触发原句出自新增部分")


def check_combinations(record, caps, trial, edits):
    cases = record.get("multi_risk", [])
    exclusions = record.get("exclusive_risks", {})
    require(isinstance(cases, list) and isinstance(exclusions, dict), "联合风险记录格式错误")
    if len(caps) < 2:
        require(not cases and not exclusions, "风险行少于两行，不应登记并发或互斥")
        return
    covered = set()
    for case in cases:
        trial(case, None, "multi")
        edit = note(case, "edit")
        require(edit not in edits, "联合风险卷不能重复或复用单风险反例")
        edits.add(edit)
        covered.update(names(case["hits"]))
    require(set(exclusions) == set(caps) - covered,
            f"未覆盖的风险行须补联合试卷或确证互斥 {sorted(set(caps) - covered)}")
    for rid, proof in exclusions.items():
        require(note(proof, "reason") not in {"互斥", "不适用", "无", "略"}, rid + " 缺互斥依据")
        case = proof["control"]
        trial(case, rid, "severe")
        edit = note(case, "edit")
        require(edit not in edits, rid + " 缺独立互斥对照")
        edits.add(edit)


def validate(record, answer, workbook, expect_freeze=None, root=None, *,
             manifest=None, expect_manifest=None, write_manifest=None, expect_trace=None):
    root = root or answer.parent
    replay_pinned = bool(expect_freeze and manifest and expect_manifest and not write_manifest)
    gate = None
    if not replay_pinned and record.get('scope') != 'score':
        gate = Gate(root, 'rubric', record['task_id'], record['revision'], [answer, workbook],
                    record, [record['review'].get('reviewer')], '')
    with gate.capture() if gate else nullcontext():
        return _validate(record, answer, workbook, expect_freeze, root, manifest, expect_manifest,
                         write_manifest, expect_trace, replay_pinned, gate)


def _validate(record, answer, workbook, expect_freeze, root, manifest, expect_manifest,
              write_manifest, expect_trace, replay_pinned, gate):
    import granularity_review as split
    active = 'split' in record
    require(active or replay_pinned, '新制与实改须提交 Rubric 拆项记录，历史版本只凭原冻结清单回放')
    if active:
        require(not {'granularity','outcomes'}.intersection(record), '不能混用新旧拆项记录')
    upstream = verify_release(record, answer, workbook, root, allow_legacy_synthesis=replay_pinned,
                              coverage=split.linked_coverage if active else None)
    grading = upstream
    # 旧题只按原冻结号、原清单及独立清单摘要回放。新题的登记原件随上游摘要冻结。
    old_id = replay_pinned and "task_identity" not in upstream
    registration = upstream.get("task_identity")
    log = []
    override = record.get("k_weight_override")
    if "k_weight_override" in record:
        require(isinstance(override, dict) and override.get("source") in ("user", "dataset", "frozen")
                and type(override.get("weight")) is int, "K 指定权重须注明适用来源和整数值")
        note(override, "basis")
    scoring = record.get("scope") == "score"
    require(not scoring or expect_freeze is not None, "正式判卷前须提供事先留存的 --expect-freeze")
    require(not write_manifest or (not scoring and not manifest and not expect_manifest),
            "只可在新建设计验收时另存冻结清单，禁止从待判记录生成基准")
    # 新设计一律对照内置空白版。已冻结原卷复核仍以其独立留存的文件摘要和清单为准。
    if not scoring:
        validate_template(workbook, replay_pinned=old_id, identity=registration)
    # 仅按独立保管的旧冻结号及原清单重放旧版。新设计不能靠删掉检查记录降级。
    historical = scoring and bool(record["hazards"]) and expect_freeze == v3_freeze_id(record)
    weight_profile = {}
    title, question, weights, caps, process, failures = worksheet(
        workbook, log, override["weight"] if override else None, historical=historical,
        replay_pinned=old_id, identity=registration, weight_profile=weight_profile)
    risk_rows = set() if historical else set(caps)
    ids = list(weights)
    pool = set(ids)
    total = sum(weights.values())
    require(record["task_id"] == title, "题号错配，退回版本交接")
    require(record.get("scope") in ("design", "score"), "验收模式应为 design 或 score")
    note(record, "upstream_review")
    note(record, "revision")
    require(record["issues"] == [], "仍有未关闭缺陷，退回责任环节")
    review = record["review"]
    for msg in log:
        note(review["audit_resolutions"], msg)
    for field, path in (("answer_sha256", answer), ("rubric_sha256", workbook)):
        require(fingerprint(path) == review[field], f"{path.name} 已变化，重新验收")
    md = answer.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    question = question.strip().replace("\r\n", "\n")
    require(question in md, "题面与工作簿 B3 不一致，退回题面或导出")
    blocks = re.search(r"(?ms)^#{1,6}[ \t]+题目[ \t]*\n(.*?)^#{1,6}[ \t]+标准答案[ \t]*\n(.*)", md)
    if blocks:
        require(blocks[1].strip() == question and blocks[2].strip(), "题面不一致或答案为空")
    else:
        require(md.replace(question, "", 1).strip(), "缺少答案")
        note(review, "layout_check")

    check_people(record, root, upstream)
    if active:
        grading = split.validate_rows(record,root,upstream,workbook)
    elif 'outcomes' in record:
        from legacy.outcomes_v8 import align_book, load_lock
        require('outcomes' in record and 'granularity' not in record, '新版须提供唯一的制表前成果锁')
        path = attachment(root, record['outcomes'], '专业成果锁')
        approved = load_lock(path, task=title, question=question, upstream=upstream, answer=answer,
                             exclude=[*record['judges'], review['reviewer']])
        align_book(approved, workbook, record)
        note(review, 'outcome_check')
    require(review.get("approved") is True, "独立终审未通过")
    for key in ("artifact_check", "content_check", "risk_check", "replay"):
        note(review, key)

    checks = record["checks"]
    require(set(checks) == pool, f"逐项对照缺失或多余 {sorted(pool ^ set(checks))}")
    needs = record["requirements"]
    require(isinstance(needs, dict) and needs, "缺题面要求对照")
    for need, keys in needs.items():
        require(need.strip() and names(keys) and set(keys) <= pool, f"题面要求未覆盖 {need}")
    for rid in ids:
        for field in ("basis", "source"):
            note(checks[rid], field)
        require(checks[rid].get("aligned") is True, f"{rid} 与定稿或证据不一致")
    note(record, "gold_evidence")
    gold = record["gold"]
    require(isinstance(gold, str) and len(gold) == len(ids), "定稿判定缺项")
    pending = set()
    for rid, bit in zip(ids, gold):
        if bit == "?" and rid in process:
            pending.add(rid)
        else:
            require(bit == "1", f"定稿 {rid} 未通过，核查答案或判据")
    require({rid for rid, item in checks.items() if "required_skills" in item} == process,
            "须为且仅为每个 K 项登记必需调用的 required_skills")
    for rid in process:
        skills = checks[rid]["required_skills"]
        require(skills and identifiers(skills), rid + " 指定的 Skill 清单缺失或重复")
    if not (process - pending):
        require(not expect_trace, "无已判 K 不应登记轨迹摘要")
    if process:
        check_process(record, root, process, pending, expect_trace)
    else:
        require(record.get("execution_trace") is None, "无 K 考点，不能混入其他轨迹判定")

    # 允许已签原件只读重放，绝不由缺字段自动选择旧规则，也不签发旧清单。
    prior = bool(manifest and expect_manifest and not write_manifest and
                 expect_freeze in {v3_freeze_id(record), v4_freeze_id(record)})
    require(not (active and prior),'新版不可套用旧冻结清单')
    frozen = expect_freeze if prior else freeze_id(record)
    ledger = JudgmentLedger(record, frozen, ids=ids, process=process)
    plan = record.get("judge_plan", {})
    current = scopes = None
    if decisions.enabled(record):
        decisions.validate(record)
    if "stages" in plan:
        with closing(load_workbook(workbook)) as book:
            current = snapshot(book)
        require(list(current) == ids, "复查清单与评分行不符")
        schedule = worklist(record, current, caps)
        problems = preflight(record, schedule, root, current)
        require(not problems, "局部复查未完成 " + " / ".join(problems))
        scopes = schedule["scopes"]

    def trial(case, rid, mode, *, direct=None):
        label = f"{rid} {mode}" if rid else ("边界对照" if mode == "boundary" else "联合风险")
        note(case, "edit")
        note(case, "evidence")
        local_case = "scope" in case
        selected = ids
        if local_case:
            require(mode != "multi", "联合风险须在最终批次核整卷")
            selected = verify_scope(case, direct if direct is not None else {rid}, scopes)
        bits = case["actual"]
        reviewed = mode != 'missing' and decisions.verified(record, case, selected)
        require(isinstance(bits, str) and (reviewed or bits == case["expected"]) and len(bits) == len(selected),
                f"{label} 逐项判定不符")
        verdict = dict(zip(selected, bits))
        for key, value in verdict.items():
            require(value in "01" or (mode == "missing" and key in process and value == "?"),
                    f"{label} 存在未决判定")
        hits = names(case["hits"])
        require((reviewed or hits == names(case["expected_hits"])) and hits <= set(caps) and hits <= verdict.keys(),
                f"{label} 风险触发与预期或表内配置不符")
        require(all(verdict[k] == "0" for k in hits), f"{label} 风险触发与判分矛盾")
        if not historical:
            quotes = case.get("hit_quotes", {})
            require(isinstance(quotes, dict) and set(quotes) == hits, f"{label} 风险命中与引文不对应")
            for target, quote in quotes.items():
                substantive(quote, f"{label} {target} 触发原句")
                require(quote in paper(case), f"{label} {target} 触发原句不在本卷")
        if mode == "missing":
            require(verdict[rid] == "?" and hits == set() and case["final"] is None
                    and "0" not in bits, f"{label} 缺轨迹应待核且保留分母")
            ledger.trial(case, mode, rid)
            return
        failed = {key for key, bit in verdict.items() if bit == "0"}
        if mode == "boundary":
            require(direct <= failed, f"边界对照未检出直接错误 {sorted(direct-failed)}")
            require(reviewed or hits <= direct, "边界对照附带无关风险")
        elif mode == "multi":
            require(len(hits) >= 2, "联合风险卷应同时触发至少两个考点")
        elif mode == "reverse":
            require(failed == {rid}, f"{label} 反向对照须只损失该独立成果")
        elif mode == "positive":
            require(not hits and "0" not in bits, f"{label} 合格推理对照被误扣或封顶")
        elif mode == "control":
            require(not hits, f"{label} 误触风险")
        else:
            require(verdict[rid] == "0", f"{label} 未检出目标错误")
            if mode == "severe":
                require(rid in hits and (reviewed or hits == {rid}), f"{label} 漏触风险或附带未经裁决的风险")
            if mode == "reasoning":
                require(not hits or (reviewed and rid not in hits),
                        f"{label} 普通反例本项不能封顶，高影响错误请关联 hazard")
        if mode in ("negative", "reverse") and (not historical or "boundaries" in record):
            require(not hits or (reviewed and rid not in hits),
                    f"{label} 普通遗漏不得自动触发封顶，请另测严重卷")
        extra = failed - (direct if mode == "boundary" else hits if mode == "multi" else {rid})
        if extra and not reviewed:
            proofs = case.get("dependency_review")
            require(isinstance(proofs, dict) and set(proofs) == extra,
                    f"{label} 连带失分须逐项给出独立缺损和反向对照 {sorted(extra)}")
            seen = {note(case, "edit")}
            for target, proof in proofs.items():
                require(note(proof, "loss") not in {"相关", "联动", "无", "略"},
                        f"{target} 缺独立损失依据")
                reverse = proof["reverse"]
                edit = note(reverse, "edit")
                require(edit not in seen, f"{target} 反向对照不可重复")
                seen.add(edit)
                if local_case and "scope" in reverse:
                    require((direct or {rid}) <= set(reverse["scope"]), "反向对照漏查原目标")
                trial(reverse, target, "reverse")
        if local_case:
            ledger.trial(case, mode, rid)
            return
        raw = sum(weights[k] for k in ids if verdict[k] == "1")
        score = min([raw / total] + [caps[k] for k in hits])
        require(type(case["final"]) in (int, float) and abs(case["final"] - score) <= 0.00005,
                f"{label} 归一化或封顶错误，应为 {score:.6f}")

        ledger.trial(case, mode, rid)

    edits = set()
    for rid in ids:
        test = checks[rid]["negative"]
        require(not scopes or "scope" in test, rid + " 逐项删除应按局部范围复查")
        trial(test, rid, "negative")
        edit = note(test, "edit")
        require(edit not in edits, f"{rid} 未单独构造反例")
        edits.add(edit)
        if rid in process:
            trial(checks[rid]["missing"], rid, "missing")

    if not replay_pinned:
        verify_weights(record, weight_profile, question, upstream.get("handoff", {}).get("original", ""),
                       weights)

    hazards = record["hazards"]
    require(isinstance(hazards, dict), "缺少高影响错误清单")
    require(names(record["identified_risks"]) == set(hazards), "高影响错误清单与实测项目不一致")
    if not hazards:
        note(record, "no_hazards_reason")
    covered = set()
    severe_edits = set()
    for error, item in hazards.items():
        rid = item["id"]
        require(error.strip() and rid in caps, f"高影响错误未配置适用风险 {error}")
        severe = item["severe"]
        control = item["control"]
        trial(severe, rid, "severe")
        trial(control, rid, "control")
        if not historical:
            require(rid in failures, f"{rid} 风险标记须对应专业考点")
            check_risk_cases(item, checks[rid], failures[rid], upstream["claims"], trial,
                             focused=focused_review.enabled(record))
        edit = note(severe, "edit")
        require(edit != note(control, "edit") and edit not in severe_edits,
                f"高影响错误缺少独立正反试卷 {error}")
        severe_edits.add(edit)
        covered.add(rid)
    require(covered == set(caps), f"未测试的风险行 {sorted(set(caps)-covered)}")
    check_combinations(record, caps, trial, severe_edits)
    reasoning_checks(record, failures, trial, risk_rows)
    verify_boundaries(record, set(failures), trial, risk_rows=risk_rows)
    if expect_freeze is not None:
        require(frozen == expect_freeze, "与事前冻结的版本、文件或任务条件不符")
    tested = None
    if not active and "outcomes" not in record:
        from legacy.granularity_v7 import applies, verify_granularity
        if applies(record, upstream):
            verify_granularity(record, root, upstream, set(failures), ids, trial)
    if active:
        split.resolve(split.signals(record),record['split_alerts'])
    if not prior:
        assess_scope(upstream, local(root, record["upstream_review"]).parent)
        # 旧 v5 缺交接字段时只允许按事前独立清单原样回查。下文仍逐项核实清单。
        replay = manifest and expect_manifest and expect_freeze == frozen and not write_manifest
        if 'handoff' in upstream or not replay:
            assess_handoff(upstream)
        tested = fairness(record, grading, set(failures), trial)
    # 仅独立原清单回放允许沿用没有事实核验字段的旧版。
    if not replay_pinned or relations(record):
        check_plan(record, failures)
    if 'handoff' in upstream:
        from judge_controls import verify_controls
        if scopes:
            integrated = plan["integrated"]
            targets = names(integrated["targets"])
            require("scope" not in integrated and targets and targets <= pool,
                    "最终综合反例须整卷判定并指定直接失分项")
            trial(integrated, None, "boundary", direct=targets)
        verify_controls(record, root, grading, weights, caps, process, current=current)
    else:
        require('judge_plan' not in record, '历史版不得混入新校准记录')
    # 仅按事前固定的原清单回放时，才可能没有新版全文复核材料。
    if not replay_pinned or 'fulltext_review' in record['review']:
        verify_fulltext(record, root, upstream)
    # 重放留存的三份原卷，不再调用模型。未留证的版本仅可另作历史比对。
    verify_pilot(record, root, question, upstream, weights, caps, process,
                 answer=answer, workbook=workbook, ledger=ledger, tested=tested)
    record_round(record, root, weights, caps, replay=replay_pinned)
    if not scoring and not replay_pinned:
        answer_root = local(root, record["upstream_review"]).parent
        receipt = read(local(answer_root, upstream["review"]["evidence"]))
        answer_urls = verify_answer_delivery(upstream, md.split(question, 1)[1], receipt, portable=True, root=answer_root)
        verify_rubric_delivery(record, grading, workbook, answer_urls, portable=True, root=root)
    if focused_review.enabled(record):
        focused_review.final_review(record, root, caps)
    current = manifest_for(record, frozen, ledger)
    if gate:
        gate.question = question
        receipt = gate.approve(upstream)
        if receipt:
            current['regression_sha256'] = receipt
    if scoring or manifest is not None or expect_manifest is not None:
        check_manifest(current, manifest, expect_manifest)
    if write_manifest is not None:
        raw = (json.dumps(current, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
        with Path(write_manifest).open("xb") as out:
            out.write(raw)
        print("冻结清单 SHA256", hashlib.sha256(raw).hexdigest())
    known = total - sum(weights[k] for k in pending)
    result = f"正文及可核项 {known}，正式分待核" if pending else f"定稿实测 {known}/{total}"
    if 'handoff' not in upstream or old_id:
        print("按原清单回放历史版，不构成新版设计验收。")
    print(f"验收记录校验通过：{title}，{len(ids)} 个考点，{len(hazards)} 类高影响错误，{result}。")
    print(f"冻结标识 {frozen}")


def compare_legacy(record, answer, workbook, root, expected, algorithm=legacy_freeze_id):
    """No acceptance status or new freeze is issued by this historical check."""
    review = record["review"]
    require(review["trace_sha256"] == digest(record), "历史评分记录摘要变化")
    require(review["answer_sha256"] == fingerprint(answer)
            and review["rubric_sha256"] == fingerprint(workbook)
            and record["upstream_sha256"] == fingerprint(local(root, record["upstream_review"])),
            "历史输入文件摘要变化")
    require(algorithm(record) == expected, "历史冻结标识不一致")
    print("历史标识一致，仅供只读比对，未执行新版验收。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("record", "answer", "workbook"):
        parser.add_argument(name, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--expect-freeze", help="与正式评测前另行留存的冻结标识核对")
    mode.add_argument("--compare-legacy-freeze", help="仅比对旧算法标识，不执行新版验收")
    mode.add_argument("--compare-v2-freeze", help="只读比对 v2 冻结号及文件，不执行验收")
    parser.add_argument("--write-manifest", type=Path, help="设计验收后新建冻结清单，不覆盖已有文件")
    parser.add_argument("--manifest", type=Path, help="与审核记录分开保管的原始冻结清单")
    parser.add_argument("--expect-manifest", help="冻结时独立保管的清单 SHA256")
    parser.add_argument("--expect-trace", help="定稿已判 K 需要的平台原始轨迹 SHA256")
    args = parser.parse_args()
    try:
        record = json.loads(args.record.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
        if args.compare_legacy_freeze is not None or args.compare_v2_freeze is not None:
            require(not any((args.write_manifest, args.manifest, args.expect_manifest, args.expect_trace)),
                    "历史只读比对不能签发或接受新版清单")
            legacy = args.compare_legacy_freeze is not None
            compare_legacy(record, args.answer, args.workbook, args.record.parent,
                           args.compare_legacy_freeze if legacy else args.compare_v2_freeze,
                           legacy_freeze_id if legacy else v2_freeze_id)
        else:
            validate(record, args.answer, args.workbook, args.expect_freeze, args.record.parent,
                     manifest=args.manifest, expect_manifest=args.expect_manifest,
                     write_manifest=args.write_manifest, expect_trace=args.expect_trace)
    except (OSError, BadZipFile, InvalidFileException, LookupError, ValueError,
            TypeError, AttributeError, SyntaxError, StopIteration, OverflowError) as exc:
        print(f"禁止交付，退回核查：{exc}", file=sys.stderr)
        sys.exit(1)
