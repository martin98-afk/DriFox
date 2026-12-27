"""校验改动文件里 from drifox_zero.sdk import 的符号都真实存在。

背景：本轮批量把越界 import 改成 sdk，出现过「改了 import 行但漏改使用处」
（_detectors.py 的 detect_provider_family）与「sdk 没收录就 import」两类错。
编译期抓不到（PEP 562 __getattr__ 运行时才抛），故静态核对一遍。
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "drifox-zero"))


def changed_py_files() -> list[str]:
    files: set[str] = set()
    for args in (
        ["diff", "--diff-filter=ACMR", "--name-only", "HEAD"],
        ["ls-files", "--others", "--exclude-standard"],
    ):
        output = subprocess.check_output(["git", *args, "-z"], cwd=ROOT, text=True)
        files.update(path for path in output.split("\0") if path.endswith(".py"))
    return sorted(files)


def sdk_symbols() -> set[str]:
    """从分发清单读取公开名称，不导入 Qt 或实现模块。"""
    from drifox_zero import configure

    configure(ROOT)
    from drifox_zero import sdk

    return set(sdk.__all__) | {"sdk_stability", "use"}


def main() -> int:
    known = sdk_symbols()
    problems = []
    for rel in changed_py_files():
        path = ROOT / rel
        try:
            source = path.read_text(encoding="utf-8-sig")
            if "drifox_zero" not in source:
                continue
            tree = ast.parse(source, filename=rel)
        except SyntaxError as e:
            problems.append(f"{rel}: 语法错误 {e}")
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.level or node.module != "drifox_zero.sdk":
                continue
            for alias in node.names:
                name = alias.name
                if name == "*" or (rel.startswith("tests/") and name in {"_SYMBOLS", "_STABLE"}):
                    continue
                if name not in known:
                    problems.append(f"{rel}:{node.lineno} from drifox_zero.sdk import {name} 未收录")
    if problems:
        print("[sdk-import-check] 发现问题：")
        for p in problems:
            print("  " + p)
        return 1
    print(f"[sdk-import-check] OK（{len(known)} 个 sdk 符号，改动文件全部命中）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
