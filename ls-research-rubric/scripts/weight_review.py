"""1211 专业模块赋权。制表者判断研究目标，脚本核对实际行、分档和删项损失。"""
from collections import defaultdict

from review_checks import require
from risk_rules import substantive


TIERS = {"核心": 5, "分析": 3, "支撑": 2}


def profile(rows, weights):
    """只取 A–J 实际考点。条数以题页为准，不依赖首页公式缓存。"""
    modules = {}
    for rid, name, *_ in rows:
        if rid and name[0] in "ABCDEFGHIJ":
            group = modules.setdefault(name[0], dict(weight=int(weights[name]), ids=[]))
            group["ids"].append(rid)
    return modules


def signals(modules, roles=None):
    """草稿按默认档估计支撑和核心占分。终审用已核角色，保留指定权重。"""
    flags = {}
    if len(modules) >= 2 and all(m["weight"] == 5 for m in modules.values()):
        labels = "、".join(sorted(modules))
        flags["all_five"] = f"专业模块 {labels} 全为 5 分，逐项核实并列核心成果或指定依据"
    totals = defaultdict(int)
    for code, group in modules.items():
        weight = group["weight"]
        tier = TIERS[roles[code]] if roles is not None else weight
        totals[tier] += weight * len(group["ids"])
    if totals[5] and totals[2] > totals[5]:
        flags["support_over_core"] = (
            f"支撑项合计 {totals[2]} 分超过核心项 {totals[5]} 分，核查拆项、重复计分和实际用途")
    return flags


def draft(modules):
    """只预填表内事实和待查项，不从现有权重反推任务角色。"""
    plan = dict(goal="", modules={code: dict(group, role="", quote="", loss="")
                                  for code, group in modules.items()})
    return plan, dict(comparison="", **dict.fromkeys(signals(modules), ""))


def reason(obj, key, label):
    text = substantive(obj.get(key), f"{label}.{key}")
    require(text not in {"已核", "已核实", "合理", "同意", "已通过", "确认", "核心", "分析",
                         "支撑", "重要", "必要", "无问题", "ok"}, f"{label}.{key} 缺少具体依据")
    return text


def check_plan(plan, modules, question, original):
    require(isinstance(plan, dict), "缺少按研究目标定档的 weight_plan")
    reason(plan, "goal", "weight_plan")
    entries = plan.get("modules")
    require(isinstance(entries, dict) and entries.keys() == modules.keys(),
            "weight_plan.modules 须恰好覆盖有考点的 A–J 模块")
    roles, losses = {}, set()
    for code, group in modules.items():
        item = entries[code]
        require(isinstance(item, dict) and item.get("ids") == group["ids"]
                and type(item.get("weight")) is int and item["weight"] == group["weight"],
                f"{code} 赋权记录的考点或权重与最终评分表不符")
        role = item.get("role")
        require(role in TIERS, f"{code} 须按研究目标区分核心、分析、支撑")
        roles[code] = role
        quote = item.get("quote")
        require(isinstance(quote, str) and any(c.isalnum() for c in quote)
                and (quote in question or quote in original), f"{code} 缺少题面或原问原句")
        loss = reason(item, "loss", code)
        require(loss not in losses, f"{code} 删除损失与其他模块重复，核查独立成果和重复计分")
        losses.add(loss)
        if "override" in item:
            override = item["override"]
            require(isinstance(override, dict) and override.get("source") in ("user", "dataset", "frozen")
                    and type(override.get("weight")) is int and override["weight"] == item["weight"],
                    f"{code} 指定权重须有适用来源且与表内数值一致")
            reason(override, "basis", code + ".override")
        else:
            require(item["weight"] == TIERS[role],
                    f"{code} 的{role}任务应为 {TIERS[role]} 分，另有指定须核原件并登记 override")
    require(not modules or "核心" in roles.values(), "缺少承载最终研究成果的核心模块，请核对任务目标")
    return roles


def verify_weights(record, modules, question, original, weights):
    """使用已核过同卷、无封顶且按表序记录的普通反例，连带损失一并计入。"""
    roles = check_plan(record.get("weight_plan"), modules, question, original)
    flags = signals(modules, roles)
    losses = defaultdict(list)
    for code, group in modules.items():
        for rid in group["ids"]:
            case = record["checks"][rid]["negative"]
            lost = sum(weights[k] for k, bit in zip(case.get("scope", weights), case["actual"])
                       if bit == "0")
            losses[TIERS[roles[code]]].append((lost, rid))
    # 相邻层级各取最不利的一对，能发现任意跨档持平或倒挂。
    tiers = sorted(losses, reverse=True)
    conflicts = []
    for high, low in zip(tiers, tiers[1:]):
        a, first = min(losses[high])
        b, second = max(losses[low])
        if b >= a:
            conflicts.append(f"{second} 损失 {b} 分，{first} 损失 {a} 分")
    if conflicts:
        flags["loss_order"] = "普通反例失分跨档持平或倒挂，核查联动及指定权重。" + "。".join(conflicts)
    review = record["review"].get("weight_check")
    require(isinstance(review, dict), "缺独立终审 review.weight_check")
    seen = {reason(review, "comparison", "review.weight_check")}
    for key, message in flags.items():
        text = reason(review, key, f"{message}，须填写 review.weight_check")
        require(text not in seen, f"{key} 须单列复核依据")
        seen.add(text)
