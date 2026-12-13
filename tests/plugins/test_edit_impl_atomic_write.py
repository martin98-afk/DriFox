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
import importlib.util
import os
import sys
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
