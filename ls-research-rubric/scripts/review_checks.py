"""保留技能原有的命令行入口和模块名。"""
from pathlib import Path as _Path
import sys as _sys

_root = str(_Path(__file__).resolve().parents[2])
if _root not in _sys.path:
    _sys.path.insert(0, _root)
from bench_shared.review_checks import *  # noqa: E402,F403
