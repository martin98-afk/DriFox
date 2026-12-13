# -*- coding: utf-8 -*-
"""T-035 `_unified_diff_fast` 逐字节一致性回归。

硬要求：输出与 `difflib.unified_diff` 完全一致（格式、n=3 上下文、hunk 头、行尾）。
覆盖：20 组随机编辑 + 边界（纯插入/纯删除/多处替换/头尾改动/单行/空文件/无改动）。
"""
import difflib
import importlib.util
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

_TOOL_FILE = Path(__file__).resolve().parents[2] / "plugins" / "system-core" / "tools" / "file_tools.py"
_spec = importlib.util.spec_from_file_location("_file_tools_diff_fast_test", _TOOL_FILE)
_mod = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("_file_tools_diff_fast_test", _mod)
_spec.loader.exec_module(_mod)


def _fast(a, b, fromfile="f.py", tofile="f.py"):
    return list(_mod._unified_diff_fast(a, b, fromfile, tofile, lineterm=""))


def _ref(a, b, fromfile="f.py", tofile="f.py"):
    return list(difflib.unified_diff(a, b, fromfile, tofile, lineterm=""))


def _assert_same(a, b, label=""):
    fast, ref = _fast(a, b), _ref(a, b)
    assert fast == ref, f"{label} 输出不一致\nfast={fast[:8]}\nref ={ref[:8]}"


def test_random_edits_match_stdlib():
    rng = random.Random(20261213)
    for case in range(20):
        n = rng.randint(1, 400)
        a = [f"line {i} = value_{rng.randint(0, 30)}" for i in range(n)]
        b = list(a)
        for _ in range(rng.randint(1, 5)):
            op = rng.choice(["replace", "insert", "delete"])
            if not b:
                b.append("new line")
                continue
            pos = rng.randrange(len(b))
            if op == "replace":
                b[pos] = f"changed_{rng.randint(0, 99)}"
            elif op == "insert":
                b.insert(pos, f"inserted_{rng.randint(0, 99)}")
            elif len(b) > 1:
                del b[pos]
        _assert_same(a, b, f"case{case}")


def test_pure_insert():
    a = [f"l{i}" for i in range(50)]
    b = a[:20] + ["new1", "new2"] + a[20:]
    _assert_same(a, b, "pure_insert")


def test_pure_delete():
    a = [f"l{i}" for i in range(50)]
    b = a[:20] + a[23:]
    _assert_same(a, b, "pure_delete")


def test_multiple_replacements():
    a = [f"l{i}" for i in range(300)]
    b = list(a)
    for pos in (5, 150, 295):
        b[pos] = f"x{pos}"
    _assert_same(a, b, "multi_replace")


def test_head_change():
    a = [f"l{i}" for i in range(100)]
    b = ["head_changed"] + a[1:]
    _assert_same(a, b, "head")


def test_tail_change():
    a = [f"l{i}" for i in range(100)]
    b = a[:-1] + ["tail_changed"]
    _assert_same(a, b, "tail")


def test_single_line_file():
    _assert_same(["only"], ["changed"], "single_line")
    _assert_same(["only"], ["only"], "single_same")


def test_empty_files():
    _assert_same([], [], "both_empty")
    _assert_same([], ["a", "b"], "from_empty")
    _assert_same(["a", "b"], [], "to_empty")


def test_no_change():
    a = [f"l{i}" for i in range(200)]
    _assert_same(a, list(a), "no_change")


def test_large_file_single_edit_matches_stdlib():
    a = [f"v{i:06d} = compute({i:06d})" for i in range(5000)]
    b = list(a)
    b[2500] = "edited"
    _assert_same(a, b, "large_single")


def test_edit_impl_diff_unchanged(tmp_path):
    """端到端：`_edit_impl` 返回的 diff 与 stdlib 逐字节一致。"""
    f = tmp_path / "e.py"
    original = "".join(f"line {i}\n" for i in range(40))
    f.write_text(original, encoding="utf-8", newline="")

    r = _mod._edit_impl({"workdir": str(tmp_path)}, path="e.py", oldString="line 20", newString="changed 20")

    assert r.success, r.error
    old_lines = original.splitlines()
    new_lines = original.replace("line 20", "changed 20").splitlines()
    expected = "\n".join(
        difflib.unified_diff(old_lines, new_lines, fromfile="e.py", tofile="e.py", lineterm="")
    )
    assert r.diff == expected
