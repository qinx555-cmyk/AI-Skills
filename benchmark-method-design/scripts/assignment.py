"""从唯一一份派题说明中取 A/B 对应段落。无权读取答卷或其他任务数据。"""
import argparse
from pathlib import Path

GUIDE = Path(__file__).resolve().parents[1] / "references" / "standard-answer-workflow.md"


def assignment(role):
    text = GUIDE.read_text(encoding="utf-8")
    common, choices = text.split("**共同要求**", 1)[1].split("**自由组 A1–A3**", 1)
    free, standard = choices.split("**标准组 B1–B3**", 1)
    if role in ("A1", "A2", "A3"):
        task = free
    elif role in ("B1", "B2", "B3"):
        task = standard.split("交卷后主控", 1)[0]
    else:
        raise ValueError("仅支持 A1–A3 和 B1–B3")
    return common.strip() + "\n\n" + task.strip()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=[g + str(i) for g in "AB" for i in (1, 2, 3)])
    print(assignment(parser.parse_args().role))
