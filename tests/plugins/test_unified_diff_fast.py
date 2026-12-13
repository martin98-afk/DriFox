# -*- coding: utf-8 -*-
"""T-035 `_unified_diff_fast` 一致性与 T-036 重复行语义等价回归。

口径：
- **逐字节用例只覆盖唯一行场景**（格式、n=3 上下文、hunk 头、行尾与 stdlib 完全一致）。
- **重复行跨剥离边界时按语义等价验收**：剥离前后缀会改变 SequenceMatcher 的
  最长匹配块选择，输出行序可能与 stdlib 不同（hunk 头与行集合一致）。
  验证方式：把两个 diff 分别应用到 a 上，结果都等于 b（`_apply_unified`）。
覆盖：20 组随机编辑 + 边界（纯插入/纯删除/多处替换/头尾改动/单行/空文件/无改动）
     + 重复行跨边界（review 最小复现 + 3 组随机搜索构造）。
"""
import difflib
import importlib.util
import random
import re
import sys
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


def _apply_unified(a, diff):
    """把 unified diff 应用到 a（只处理本模块产生的格式：无日期、lineterm=""）。"""
    out, i = [], 0
    for line in diff:
        if line.startswith("---") or line.startswith("+++"):
            continue
        if line.startswith("@@"):
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+", line)
            start = int(m.group(1)) - 1
            if m.group(2) is not None and int(m.group(2)) == 0:
                start += 1  # _format_range_unified 对 length=0 做了 beginning-=1
            out.extend(a[i:start])
            i = start
            continue
        tag, text = line[0], line[1:]
        if tag == " ":
            out.append(text)
            i += 1
        elif tag == "-":
            i += 1
        elif tag == "+":
            out.append(text)
    out.extend(a[i:])
    return out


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



# ── T-036：重复行跨剥离边界 → 语义等价（行序可能不同，应用结果相同）──


def test_duplicate_lines_across_boundary_minimal_repro():
    """review 最小复现：行序不同，但两个 diff 应用到 a 都等于 b。"""
    a = ["", "c", "c", "a"]
    b = ["c", "", "c", "c", "", "c", "c", "a"]
    fast, ref = _fast(a, b), _ref(a, b)
    assert fast != ref, "该用例应触发行序差异（否则不再覆盖已知边界）"
    assert _apply_unified(a, fast) == b
    assert _apply_unified(a, ref) == b


def test_duplicate_lines_across_boundary_constructions():
    """3 组随机搜索出的重复行跨边界构造：语义等价。"""
    cases = [
        (["}", "}", "}", "}", "a"], ["c", "}", "}", "}", "a"]),
        (["}", "", "", "", "", "}"], ["}", "a", "", "", "}", "", "", "", "}"]),
        (["c", "c", "c", "c", "", "c"], ["c", "c", "c", "c", "c", "c", "", "", "}"]),
    ]
    mismatched = 0
    for i, (a, b) in enumerate(cases):
        fast, ref = _fast(a, b), _ref(a, b)
        if fast != ref:
            mismatched += 1
        assert _apply_unified(a, fast) == b, f"case{i} fast 应用结果 != b"
        assert _apply_unified(a, ref) == b, f"case{i} stdlib 应用结果 != b"
    assert mismatched >= 1, "3 组构造至少一组应触发行序差异，否则用例失去覆盖力"


def test_duplicate_lines_edit_result_still_correct(tmp_path):
    """端到端：重复行文件编辑后字节正确（diff 只用于展示，不影响落盘）。"""
    f = tmp_path / "dup.py"
    f.write_text("}\n}\n}\n}\na\n", encoding="utf-8", newline="")

    r = _mod._edit_impl({"workdir": str(tmp_path)}, path="dup.py", oldString="a\n", newString="b\n")

    assert r.success, r.error
    assert f.read_text(encoding="utf-8") == "}\n}\n}\n}\nb\n"
