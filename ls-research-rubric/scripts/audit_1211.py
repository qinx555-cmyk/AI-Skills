"""只读核对 LS research rubric 1211 的评分行和首页统计，不执行 Excel 公式。"""

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sys
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from module_weight import ALLOWED_WEIGHTS, default_k_weight
from risk_rules import parse_rule
from weight_review import profile, signals

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from task_identity import criterion_id, parse_task_id, validate_metadata

HOME = "Rubrics说明"
# 分别按 1211 原始工作簿的 B18 和 B7 逐字核对。保留原标点、大小写和表名写法。
HOME_RULE = (
    "1、所有Criterion逐条语义判定、二元Pass/Fail，每条通过为1.0分，否则为0.0分。"
    "2、每个任务Criteria总分（归一化）=sum(每条criterion得分*权重系数)/标准答案满分，权重系数是所属rubric文件中每个criteria_module的权重系数。"
    "3、风险处理：每个任务中，每触发一条risk_type，执行对应的封顶得分（归一化），即Criteria总分不得高于risk_type对应的封顶得分，Criteria总分低于封顶得分或触发多个risk_type时，均取最低分（归一化）。"
)
TASK_RULE = (
    "所有Criterion逐条语义判定、二元PASS/FAIL，每条通过为1.0分，否则为0.0分，然后按照首页“Rubric说明“中的“评分规则”计算总分和归一化后的得分"
)
SCOPE_SCORING = re.compile(
    r"pass/?fail|按.{0,6}判[01]|除以理论满分|分母仍为|"
    r"触发.{0,5}封顶|归一化得分|(?:判|计|扣|评)分规则|只扣|正式总分|"
    r"原始分[为是]|(?:模块|判分|评分)权重|按首页.{0,8}权重|(?:该项|本项)判[01]"
)
# 仅检查明确的判分表达式。不要把临床量表、原始研究数值或风险上限当成考点分值。
RAW_SCORE = re.compile(
    r"(?P<state>未通过|不通过|通过|失败|pass|fail|[未不]?满足条件|[不]?符合条件|"
    r"(?:本项|该项|本条|该条|考点)(?:原始)?满分)(?:时|则|后|就)?"
    r"(?:原始(?:得分|分)|得分)?(?:记作|记为|计作|计为|判为|给予|计|记|给|得|为|判|=|:|：)?"
    r"(?P<score>[+-]?(?:\d+(?:\.\d+)?|\.\d+)|[零〇一二两三四五六七八九十半]+)"
    r"(?=分(?!钟|量表|制|组|期|级)|points?|$|[，。；、,/）)])"
)


def check_score_text(address, value, errors, *, scope=False):
    text = re.sub(r"\s+", "", str(value or "")).lower()
    if scope and (SCOPE_SCORING.search(text) or RAW_SCORE.search(text)):
        errors.append(f"{address} 只写任务范围，判分条件应在相应考点 D/E 中")
    for match in RAW_SCORE.finditer(text):
        expected = 0 if match["state"].startswith(("不", "未", "失败", "fail")) else 1
        allowed = r"(?:1(?:\.0+)?|一)" if expected else r"(?:0(?:\.0+)?|零|〇)"
        if not re.fullmatch(allowed, match["score"]):
            errors.append(f"{address} 的 {match[0]} 不符合 Pass=1、Fail=0，权重仅在汇总时乘一次")


FIELDS = ("rubric_id", "criteria_module", "criteria_title", "match_criteria_Pass if",
          "match_criteria_Fail if", "deliverables", "reference_facts", "sources", "risk_type")
L_TITLES = ("表达清晰度和条理性", "缩写和术语解释", "结构化文字表达")
K_MODULE = "K_Skill调用情况"
PRODUCT = "SUMPRODUCT(C20:C31,D20:D31)"
EXPANDED = "+".join(f"C{i}*D{i}" for i in range(20, 32))
# 原版 1211 空表会先检查有考点的模块都设置了正权重。
GUARDED_PRODUCT = ('IF(COUNTIFS(D20:D31,">0",C20:C31,">0")=COUNTIFS(D20:D31,">0"),'
                   + PRODUCT + ',"")')


def rows(sheet, width):
    sheet.reset_dimensions()  # 不依赖旧文件声明的末行
    return [None, *sheet.iter_rows(max_col=width, values_only=True)]


def weighted_sum(expression):
    """核对每个模块按同一行的 C × D 加权一次，允许交换因子或项的顺序。"""
    if expression in (PRODUCT, "SUMPRODUCT(D20:D31,C20:C31)", EXPANDED):
        return True
    terms = expression.split("+")
    return (len(terms) == 12 and
            {tuple(sorted(term.split("*"))) for term in terms}
            == {(f"C{i}", f"D{i}") for i in range(20, 32)})


def normalized_formula(formula):
    f = formula[1:].strip().upper()
    # 工作表名和条件字符串中的空格、美元符不能被当作引用格式抹掉。
    parts = re.split(r"""('(?:[^']|'')*'|"(?:[^"]|"")*")""", f)
    return "".join(part if n % 2 else re.sub(r"[\s$]", "", part)
                   for n, part in enumerate(parts))


def ratio_expression(f):
    guard = re.fullmatch(r'IF(?:ERROR\(|\(D33>0,)(.+),(?:0|"N\.A\."|"")\)', f)
    return guard[1] if guard else f


def check_formula(i, formula, title, first, last, end, total, errors, review):
    """校验引用本身。正确的缓存值不能证明公式引用了 K 行。"""
    f = normalized_formula(formula)
    if i < 32 or 36 <= i < end:
        match = re.fullmatch(r"COUNTIF\((.+)!([A-Z]+)(\d*):([A-Z]+)(\d*),\s*([A-Z]+\d+)\)", f)
        if match:
            sheet, left, start, right, stop, key = match.groups()
            col = "B" if i < 32 else "I"
            quoted = "'" + title.upper().replace("'", "''") + "'"
            if (sheet not in (title.upper(), quoted)
                    or left != col or right != col or key != f"A{i}"):
                errors.append(f"D{i} 计数页、列或条件引用不符，应为 {title} 的 {col} 列和 A{i}")
            if (bool(start) != bool(stop) or
                    not 1 <= int(start or 1) <= first <= last <= int(stop or 1048576) <= 1048576):
                errors.append(f"D{i} 统计范围漏行，须覆盖 {col}{first}:{col}{last}")
            return
    elif i == 32 or i == end:
        expected = "SUM(D20:D31)" if i == 32 else f"SUM(D36:D{end-1})"
        if re.fullmatch(r"SUM\([A-Z]+\d+:[A-Z]+\d+\)", f):
            if f != expected:
                errors.append(f"D{i} 合计范围有误，预期 {expected}")
            return
    elif i == 33:
        if f == GUARDED_PRODUCT or weighted_sum(f):
            return
        errors.append("D33 无法确认每个模块恰好加权一次，须完整覆盖 C20:D31（含 C30×D30）")
        return
    elif i == 34:
        numerator, _, denominator = ratio_expression(f).rpartition("/")
        if denominator == "D33":
            if numerator == "D33" or (numerator.startswith("SUMPRODUCT(") and weighted_sum(numerator)):
                return
            if numerator.startswith("(") and numerator.endswith(")") and weighted_sum(numerator[1:-1]):
                return
        errors.append("D34 应引用 D33 归一化，分子须引用 D33 或完整加权范围（含 K）")
        return
    (errors if 20 <= i <= 34 else review).append(f"D{i} 未识别的公式 {formula}")


def audit(book, cache, sheet, *, review_log=None, k_weight=None, frozen=False, historical=False,
          replay_pinned=False, identity=None, weight_profile=None):
    errors, review = [], []
    home, saved = rows(book[HOME], 5), rows(cache[HOME], 5)
    title = sheet or home[19][3]
    if title not in book.sheetnames:
        raise ValueError("未找到首页 D19 对应的题目页，请用 --sheet 指定")
    data = rows(book[title], 9)
    if len(data) <= 11 or data[11] != FIELDS:
        raise ValueError(f"{title} 的 A11:I11 与 1211 表头不符，预期 {FIELDS}")
    strict = not (historical or replay_pinned)
    if strict:
        parse_task_id(title)
        if title != home[19][3] or title != data[1][1]:
            errors.append("首页 D19、题页名和 B1 必须为同一题号")
        try:
            validate_metadata(title, data[4][1], data[5][1], data[6][1], identity=identity)
        except ValueError as exc:
            errors.append(str(exc))
    elif not data[1][1] or data[1][1] != home[19][3]:
        errors.append("题目页 B1 题号缺失或与首页 D19 不符")
    if not data[2][1] or not data[3][1]:
        errors.append("题目页缺少 Title 或 Instruction")
    if home[18][1] != HOME_RULE:
        errors.append("Rubrics说明!B18 必须逐字保留 1211 原模板首页评分规则")
    if data[7][1] != TASK_RULE:
        errors.append(f"{title}!B7 必须逐字保留 1211 原模板题目页评分规则")
    check_score_text(f"{title}!B8", data[8][1], errors, scope=True)
    check_score_text(f"{title}!B9", data[9][1], errors)
    end = next((i for i in range(36, len(home)) if home[i][0] == "风险标记criteria总数"), None)
    if not end or end == 36:
        raise ValueError("首页缺少风险统计表或风险标记criteria总数")
    modules = {home[i][0]: i for i in range(20, 32)}
    risks = {home[i][0]: i for i in range(36, end)}
    if sorted(str(m)[:2] for m in modules) != [c + "_" for c in "ABCDEFGHIJKL"]:
        raise ValueError("首页 A20:A31 应各列一次 A–L 模块全名")
    if home[30][0] != K_MODULE:
        errors.append(f"首页 A30 必须为 {K_MODULE}，K 权重填 C30，条数填 D30")
    if len(risks) != end - 36 or not all(risks):
        raise ValueError("首页风险类型重复或缺失")

    ids, counts, flags, labels, used = {}, Counter(), Counter(), [], []
    for n, row in enumerate(data[12:], 12):
        values = ["" if v is None else str(v).strip() for v in row]
        if not any(values) and not (strict and any(v is not None for v in row)):
            continue
        if strict:
            next_row = used[-1] + 1 if used else 12
            if n != next_row:
                errors.append(f"{title}!A{next_row} 缺少考点，评分行须从第 12 行连续填写")
            expected_id = criterion_id(title, n - 11)
            if row[0] != expected_id:
                errors.append(f"{title}!A{n} 考点编号应为 {expected_id}")
        used.append(n)
        rid, mod, name, passed, failed, deliverables, _, _, risk = values
        if not historical:
            try:
                parse_rule(row[4], risk, f"{title}!E{n}（I{n}）")
            except ValueError as exc:
                errors.append(str(exc))
        for j, value in enumerate(values):
            optional = mod.startswith(("K_", "L_")) and j in (6, 7)
            if j < 8 and not optional and value in ("", "/"):
                errors.append(f"第 {n} 行缺少 {FIELDS[j]}")
            elif value in {"#REF!", "#N/A", "#VALUE!", "#DIV/0!", "#NAME?", "#NUM!", "#NULL!"}:
                errors.append(f"第 {n} 行 {FIELDS[j]} 含 Excel 错误值 {value}")
            elif value.startswith("=") and not (j == 7 and value.upper().startswith("=HYPERLINK(")):
                review.append(f"第 {n} 行 {FIELDS[j]} 使用公式，请核对实际内容")
        if rid in ids:
            errors.append(f"A{n} rubric_id {rid} 与 A{ids[rid]} 重复")
        if rid:
            ids.setdefault(rid, n)
        if passed and passed == failed:
            errors.append(f"第 {n} 行 Pass 和 Fail 条件相同")
        for j in (2, 3, 4, 6):
            check_score_text(f"{title}!{chr(65+j)}{n}", values[j], errors)
        if deliverables and not deliverables.startswith("="):
            try:
                files = json.loads(deliverables)
                if not isinstance(files, list) or not files or not all(isinstance(v, str) and v.strip() for v in files):
                    raise ValueError("invalid deliverables")
                if files != ["output.md"]:
                    review.append(f"F{n} 交付物与 1211 默认的 output.md 不同，核对任务约定")
            except ValueError:
                errors.append(f"F{n} deliverables 应为 JSON 文件名列表")
        if mod not in modules or mod != row[1]:
            errors.append(f"B{n} 模块与首页不符 {row[1]!r}")
        counts[mod] += 1
        if mod.startswith("L_"):
            labels.append(name)
        if risk:
            if risk not in risks or risk != row[8]:
                errors.append(f"I{n} 风险类型与首页不符 {row[8]!r}")
            flags[risk] += 1
    if not used:
        raise ValueError("从第 12 行起未找到评分项")
    if strict and counts[K_MODULE] and str(data[5][1]).strip() == "未指定":
        errors.append(f"{title}!B5 未指定调用，不能设置 K 考点")
    if Counter(labels) != Counter(L_TITLES):
        errors.append("L 模块应各有一条 " + "、".join(L_TITLES))

    print(f"题目页 {title}　评分行 {len(used)} 条　风险标记 {sum(flags.values())} 条")
    if any(m.startswith("K_") for m in counts):
        print("K 项涉及的调用与时序需另查执行轨迹。本次仅核对表格。")
    expected, points = {}, {}
    for mod, i in modules.items():
        weight = home[i][2]
        expected[i] = counts[mod]
        if str(weight).startswith("="):
            review.append(f"C{i} 权重使用公式，无法独立确认，缓存为 {saved[i][2]!r}")
        elif type(weight) not in (int, float) or weight not in ALLOWED_WEIGHTS:
            errors.append(f"C{i} 权重无效或无法确认 {weight!r}")
        else:
            points[mod] = counts[mod] * weight
            if weight == 10 and not mod.startswith("K_"):
                review.append(f"C{i} 保留 10 分档，核对用户、数据集或原版本依据")
    # 不用 D33 或旧 C30 反推基数，K 为零条时仍核对展示权重。
    k = next(m for m in modules if m.startswith("K_"))
    idx = modules[k]
    if k_weight is not None and (type(k_weight) is not int or k_weight not in ALLOWED_WEIGHTS):
        errors.append("K 指定权重无效")
    elif k not in points or not (counts.keys() - {k} <= points.keys()):
        errors.append("无法独立复算 K 权重，请核查模块、条数及数值权重")
    else:
        base = int(sum(value for mod, value in points.items() if mod != k))
        tier = default_k_weight(base)
        target = tier if k_weight is None else k_weight
        source = "默认分档" if k_weight is None else ("封存权重" if frozen else "指定权重")
        print(f"K 核对：非 K 满分 {base}，{source} {target}，K 条数 {counts[k]}，实际贡献 {points[k]}")
        if home[idx][2] != target:
            errors.append(f"C{idx} K 权重为 {home[idx][2]}，非 K 满分 {base}，按{source}应为 {target}")
        if k_weight is not None and target != tier and not frozen:
            review.append(f"C{idx} K 指定权重 {target} 与默认档 {tier} 不同，核对指定依据")
    total = sum(points.values()) if counts.keys() <= points.keys() else None
    if strict and not frozen and not errors and total:
        active = profile(data[12:], {mod: home[i][2] for mod, i in modules.items()})
        if weight_profile is None:
            review.extend(signals(active).values())
        else:
            # 终审单独核 weight_check，避免再把同一事项作为通用结构提示签一次。
            weight_profile.update(active)
    print("模块\t条数\t权重\t实际占分\t占比")
    for mod, i in modules.items():
        pct = f"{points[mod]/total:.2%}" if total and mod in points else "待核"
        print(mod[0], counts[mod], home[i][2], points.get(mod, "待核"), pct, sep="\t")
    print("理论满分", total if total is not None else "待核", "（按评分行复算，非实测）")
    expected.update({32: len(used), 33: total, 34: 1 if total else None, end: sum(flags.values())})
    for risk, i in risks.items():
        cap = home[i][2]
        if str(cap).startswith("="):
            review.append(f"C{i} 风险上限使用公式，无法独立确认，缓存为 {saved[i][2]!r}")
        elif type(cap) not in (int, float) or not 0 <= cap <= 1:
            errors.append(f"C{i} 风险上限无效或无法确认 {cap!r}")
        expected[i] = flags[risk]
        print(f"{risk}　{flags[risk]} 条　归一化上限 {cap}")

    missing = []
    # 1211 原模板没有 E 列占比。带“加权占比”的扩展表还要检查其 K 行。
    if len(home[19]) > 4 and home[19][4] == "加权占比" and total and k in points:
        cell, value = home[30][4], saved[30][4]
        formula = isinstance(cell, str) and cell.startswith("=")
        if formula and ratio_expression(normalized_formula(cell)) not in (
                "C30*D30/D33", "D30*C30/D33", "(C30*D30)/D33", "(D30*C30)/D33"):
            errors.append("E30 加权占比须用 C30×D30 除以 D33")
        if formula and value is None:
            missing.append("E30")
        elif type(value) not in (int, float) or abs(value - points[k] / total) > 1e-10:
            errors.append("E30 加权占比与 K 实际贡献及理论满分不符")
    for i, value in sorted(expected.items()):
        cell = home[i][3]
        if str(cell).startswith("="):
            check_formula(i, cell, title, used[0], used[-1], end, total, errors, review)
            if saved[i][3] is None:
                missing.append(f"D{i}")
                continue
        if value is not None and (type(saved[i][3]) not in (int, float) or saved[i][3] != value):
            errors.append(f"D{i} 首页值或公式缓存 {saved[i][3]!r} 与复算 {value} 不符，重算复核")
    if missing:
        review.append("缺少公式缓存，请在表格软件中重算核对 " + "、".join(missing))
    for item in dict.fromkeys(errors):
        print("错误", item)
    for item in dict.fromkeys(review):
        print("待复核", item)
    print(f"发现 {len(errors)} 个错误，{len(review)} 项待复核。未执行公式或核验判据语义、来源。")
    if review_log is not None:
        review_log.extend(dict.fromkeys(review))
    return int(bool(errors))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", help="1211 评分表.xlsx")
    parser.add_argument("--sheet", help="题目页名，默认使用首页 D19 的题号")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--historical", action="store_true", help="只读复核旧版数值及结构，不能代替新表验收")
    mode.add_argument("--identity", type=Path, help="核对新表与本题的题号登记文件")
    parser.add_argument("--k-weight", type=int, choices=ALLOWED_WEIGHTS,
                        help="仅用于明确指定或同版复建的 K 权重，缺省按非 K 满分定档")
    args = parser.parse_args()
    try:
        if args.historical:
            print("仅供历史结构比对，未执行新版空白模板检查，不签发验收结论。")
        else:
            from template_1211 import validate_template
            validate_template(args.workbook, identity=args.identity)
            if args.identity is None:
                print("仅核对表内题号与字段一致性，未核验题号登记来源")
        with closing(load_workbook(args.workbook, read_only=True)) as book, \
                closing(load_workbook(args.workbook, read_only=True, data_only=True)) as cache:
            raise SystemExit(audit(book, cache, args.sheet, k_weight=args.k_weight, historical=args.historical))
    except (OSError, BadZipFile, InvalidFileException, IndexError, KeyError, ValueError, SyntaxError) as exc:
        parser.error(f"无法核对，请检查文件、表名或 1211 布局。{exc}")
