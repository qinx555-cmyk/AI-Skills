"""按环节读取规则原文，不读题库、答卷、运行记录或密钥。命令从任一技能目录执行。"""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "benchmark-method-design" / "references"
RUBRIC = ROOT / "ls-research-rubric" / "references"
COMMON = ROOT / "bench_shared"

# 主控用。角色派题另由 assignment.py 取词，不能把主控材料发给盲判者。
PHASES = {
    "question": [(COMMON, "task-identity"), (BENCH, "biomedical-single-item", "## 后续按需进入")],
    "answer": [(BENCH, "answer"), (COMMON, "trace", '<a id="delivery-checks">')],
    "design": [(RUBRIC, "scientific-reasoning"), (RUBRIC, "granularity-review"),
               (RUBRIC, "scoring-design"),
               (RUBRIC, "validation", '<a id="challenge">')],
    "table": [(RUBRIC, "template-1211"), (RUBRIC, "risk-1211"), (COMMON, "criteria")],
    "calibrate": [(RUBRIC, "release", "## 4. 最终文件独立终审"),
                  (RUBRIC, "fulltext-review"),
                  (RUBRIC, "calibration-bundles"),
                  (RUBRIC, "judge-reliability", "## 离线命令"),
                  (RUBRIC, "fair-review", "## 九票锁定后逐项检查")],
    "pilot": [(RUBRIC, "model-pilot"), (RUBRIC, "pilot-focus")],
    "release": [(RUBRIC, "release", None, "## 退回、复验和放行")],
}


def guide(stage):
    sections = []
    if stage in ("answer", "calibrate", "pilot", "release"):
        text = (COMMON / "focused.md").read_text(encoding="utf-8")
        if stage == "answer":
            text = text.split("## 局部校准")[0]
        sections.append("【bench_shared/focused.md】\n" + text.strip())
    for folder, name, *limits in PHASES[stage]:
        path = folder / (name + ".md")
        text = path.read_text(encoding="utf-8")
        end, start = (limits + [None, None])[:2]
        if start:
            text = text[text.index(start):]
        if end:
            text = text[:text.index(end)]
        sections.append(f"【{path.relative_to(ROOT)}】\n{text.strip()}")
    return "\n\n".join(sections)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=PHASES)
    print(guide(parser.parse_args().stage))
