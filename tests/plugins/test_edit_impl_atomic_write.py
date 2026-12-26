# -*- coding: utf-8 -*-
"""T-010 legacy edit 原子写回归测试。

覆盖：
1. 故障注入：os.replace 抛 OSError → 目标字节不变、无 tmp 残留
   （旧 `write_text` 实现不经过 os.replace，注入无效、文件已被改写 → 本用例必红）
2. 每次编辑恰好一次 os.replace
3. BOM + CRLF 字节级保留
4. `_write` 收到 expected=读取时的原始字节（外部改动兜底）
5. replaceAll 语义不变
6. POSIX 权限位保留
"""
import difflib
import importlib.util
import os
import statistics
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

_TOOL_FILE = Path(__file__).resolve().parents[2] / "plugins" / "system-core" / "tools" / "file_tools.py"
_spec = importlib.util.spec_from_file_location("_file_tools_edit_atomic_test", _TOOL_FILE)
_mod = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("_file_tools_edit_atomic_test", _mod)
_spec.loader.exec_module(_mod)
_edit_impl = _mod._edit_impl


def _call(workdir: Path, path: str, **kw):
    return _edit_impl({"workdir": str(workdir)}, path=path, **kw)


def test_os_replace_failure_keeps_target_bytes(tmp_path, monkeypatch):
    """故障注入：os.replace 抛 OSError → 目标原样、无 tmp 残留。

    旧实现 `write_text` 直接覆写，不调用 os.replace：注入不生效、文件被改写。
    """
    f = tmp_path / "a.txt"
    original = b"alpha = 1\nbeta = 2\n"
    f.write_bytes(original)

    def boom(src, dst):
        raise OSError("injected replace failure")

    monkeypatch.setattr(os, "replace", boom)
    r = _call(tmp_path, "a.txt", oldString="alpha = 1", newString="alpha = 11")
    monkeypatch.undo()

    assert not r.success, "os.replace 失败时编辑必须报错"
    assert f.read_bytes() == original, "原子替换失败时目标字节必须不变"
    leftovers = sorted(p.name for p in tmp_path.iterdir() if p.name != "a.txt")
    assert leftovers == [], f"不得残留临时文件: {leftovers}"


def test_os_replace_called_once_per_edit(tmp_path, monkeypatch):
    f = tmp_path / "b.txt"
    f.write_bytes(b"one\ntwo\n")
    calls = []
    real = os.replace

    def spy(src, dst):
        calls.append((str(src), str(dst)))
        return real(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    r = _call(tmp_path, "b.txt", oldString="two", newString="three")

    assert r.success, r.error
    assert len(calls) == 1, f"每次编辑应恰好一次原子替换，实际 {len(calls)}"
    assert f.read_bytes() == b"one\nthree\n"


def test_bom_and_crlf_preserved(tmp_path):
    f = tmp_path / "c.txt"
    original = b"\xef\xbb\xbfalpha = 1\r\nbeta = 2\r\n"
    f.write_bytes(original)

    r = _call(tmp_path, "c.txt", oldString="alpha = 1", newString="alpha = 11")

    assert r.success, r.error
    assert f.read_bytes() == b"\xef\xbb\xbfalpha = 11\r\nbeta = 2\r\n"


def test_write_receives_original_bytes_as_expected(tmp_path, monkeypatch):
    f = tmp_path / "d.txt"
    original = b"\xef\xbb\xbfkeep\n"
    f.write_bytes(original)
    captured = {}
    real_write = _mod._edit_engine._write

    def spy(path, expected, data):
        captured["expected"] = expected
        captured["data"] = data
        return real_write(path, expected, data)

    monkeypatch.setattr(_mod._edit_engine, "_write", spy)
    r = _call(tmp_path, "d.txt", oldString="keep", newString="kept")

    assert r.success, r.error
    assert captured["expected"] == original, "expected 必须是读取时的原始字节"
    assert captured["data"] == b"\xef\xbb\xbfkept\n"


def test_replace_all_still_works(tmp_path):
    f = tmp_path / "e.txt"
    f.write_bytes(b"x\nx\nx\n")

    r = _call(tmp_path, "e.txt", oldString="x", newString="y", replaceAll=True)

    assert r.success, r.error
    assert f.read_bytes() == b"y\ny\ny\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX 权限位")
def test_mode_preserved(tmp_path):
    f = tmp_path / "g.txt"
    f.write_bytes(b"a\n")
    f.chmod(0o640)

    r = _call(tmp_path, "g.txt", oldString="a", newString="b")

    assert r.success, r.error
    assert (f.stat().st_mode & 0o777) == 0o640



# ── 以下三条并入自 review T-033 验收脚本（去重后保留其独有用例）──


def test_legacy_write_text_would_fail_the_same_check(tmp_path, monkeypatch):
    """区分力证明：把 `_write` 换回旧实现（write_text 直写），同一条断言必失败。

    旧实现不经过 os.replace，注入 OSError 也拦不住它 → 文件已被改写。
    这证明 `test_os_replace_failure_keeps_target_bytes` 不是恒真。
    """
    f = tmp_path / "h.txt"
    f.write_bytes(b"alpha\nbeta\n")
    before = f.read_bytes()

    def legacy_write(path, expected, data):
        path.write_bytes(data)  # 旧实现：无 tmp、无 replace、直接覆写

    monkeypatch.setattr(_mod._edit_engine, "_write", legacy_write)

    def boom(src, dst):
        raise OSError("injected replace failure")

    monkeypatch.setattr(os, "replace", boom)
    r = _call(tmp_path, "h.txt", oldString="beta", newString="BETA")

    assert r.success is True
    assert f.read_bytes() != before, "旧实现在 replace 失败时仍改写了文件（预期行为）"


def test_edit_perf_5mb_120k_lines(tmp_path):
    """5MB / 12 万行 20 次单行替换：p50/p95 与旧实现同轮对照。

    基线（改前）：p50 76.6ms / p95 88.0ms（scripts/perf/baseline_pre.json c1）。
    机器负载会让绝对值抖动 3~4 倍，这里只挡数量级劣化；p50/p95 原样打印供报告引用。
    """
    rows = [f"v{i:06d} = compute({i:06d})".ljust(41) + "\n" for i in range(120_000)]
    payload = "".join(rows).encode("utf-8")

    new_target = tmp_path / "big_new.py"
    new_target.write_bytes(payload)
    new_ms = []
    for k in range(20):
        idx = 5000 + k * 1000
        old = f"v{idx:06d} = compute({idx:06d})"
        new = f"v{idx:06d} = compute_edited({idx:06d})"
        t0 = time.perf_counter()
        r = _call(tmp_path, "big_new.py", oldString=old, newString=new)
        new_ms.append((time.perf_counter() - t0) * 1000.0)
        assert r.success, r.error

    legacy_target = tmp_path / "big_legacy.py"
    legacy_target.write_bytes(payload)
    legacy_ms = []
    for k in range(20):
        idx = 5000 + k * 1000
        old = f"v{idx:06d} = compute({idx:06d})"
        new = f"v{idx:06d} = compute_edited({idx:06d})"
        t0 = time.perf_counter()
        # 旧实现全链路：read 全文 + write_text 全文 + 全量 unified_diff
        raw = legacy_target.read_bytes()
        old_content = raw.decode("utf-8", errors="replace")
        new_content = old_content.replace(old, new, 1)
        legacy_target.write_text(new_content, encoding="utf-8", newline="")
        list(
            difflib.unified_diff(
                old_content.splitlines(), new_content.splitlines(),
                fromfile="a", tofile="a", lineterm="",
            )
        )
        legacy_ms.append((time.perf_counter() - t0) * 1000.0)

    def pct(values, q):
        values = sorted(values)
        return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]

    new_p50, new_p95 = statistics.median(new_ms), pct(new_ms, 0.95)
    print(
        f"\n[T-010 perf] new p50={new_p50:.1f}ms p95={new_p95:.1f}ms | "
        f"legacy p50={statistics.median(legacy_ms):.1f}ms p95={pct(legacy_ms, 0.95):.1f}ms | "
        f"baseline p50=76.6ms p95=88.0ms"
    )
    assert new_p95 < 1500.0, f"p95 {new_p95:.1f}ms 数量级劣化"


def test_expected_mismatch_rejects_write(tmp_path):
    """expected 字节不符时 `_write` 必须拒写且不留 tmp。"""
    f = tmp_path / "i.txt"
    f.write_bytes(b"abc")

    with pytest.raises(ValueError, match="提交前文件再次变化"):
        _mod._edit_engine._write(f, expected=b"wrong", data=b"xyz")

    assert f.read_bytes() == b"abc"
    leftovers = sorted(p.name for p in tmp_path.iterdir() if p.name != "i.txt")
    assert leftovers == []


@pytest.mark.parametrize("original", [b"a\xff", b"a\x00b"])
def test_edit_invalid_text_preserves_bytes(tmp_path, original):
    path = tmp_path / "data.txt"
    path.write_bytes(original)
    result = _call(tmp_path, path.name, oldString="a", newString="b")
    assert not result.success
    assert path.read_bytes() == original


def test_write_existing_python_bom(tmp_path):
    path = tmp_path / "data.py"
    path.write_bytes(b"\xef\xbb\xbfa = 1\r\n")
    result = _mod._write_impl({"workdir": str(tmp_path)}, path=path.name, content="a = 2\n")
    assert result.success, result.error
    assert path.read_bytes() == b"\xef\xbb\xbfa = 2\r\n"
    assert "-a = 1" in result.diff


def test_missing_write_content_preserves_file(tmp_path):
    path = tmp_path / "data.txt"
    path.write_bytes(b"keep")
    result = _mod._write_impl({"workdir": str(tmp_path)}, path=path.name)
    assert not result.success and path.read_bytes() == b"keep"
