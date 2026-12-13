"""V2 引用式文件工具端到端回归：真实 file_tools 模块、真实磁盘状态。"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load():
    path = ROOT / "plugins/system-core/tools/file_tools.py"
    spec = importlib.util.spec_from_file_location("_ft_v2_integration", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ft = _load()


def _ctx(tmp_path, session="s1"):
    return {"workdir": str(tmp_path), "window_id": "w1", "session_id": session, "services": {}}


def _read(ctx, **kwargs):
    result = ft._read_impl(ctx, **kwargs)
    assert result.success, result.error
    return result


def _lines(n, prefix="line"):
    return "".join(f"{prefix}{i} = {i}\n" for i in range(1, n + 1))


def test_read_then_reference_edit(tmp_path):
    target = tmp_path / "a.py"
    target.write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8", newline="")
    ctx = _ctx(tmp_path)
    read = _read(ctx, path="a.py", startline=1, endline=3)
    ref = read.data["ref"]
    assert ref and f"[ref={ref}]" in read.content
    edited = ft._edit_impl(ctx, path="a.py", ref=ref,
                           edits=[{"action": "replace", "start_line": 2, "end_line": 2, "text": "b = 20\n"}])
    assert edited.success, edited.error
    assert edited.data["ref"] != ref
    assert target.read_text(encoding="utf-8") == "a = 1\nb = 20\nc = 3\n"


def test_unrelated_external_insert_is_merged(tmp_path):
    target = tmp_path / "b.py"
    target.write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8", newline="")
    ctx = _ctx(tmp_path)
    ref = _read(ctx, path="b.py", startline=1, endline=3).data["ref"]
    target.write_text(_lines(20, "pad") + "a = 1\nb = 2\nc = 3\n", encoding="utf-8", newline="")
    edited = ft._edit_impl(ctx, path="b.py", ref=ref,
                           edits=[{"action": "replace", "start_line": 2, "end_line": 2, "text": "b = 20\n"}])
    assert edited.success, edited.error
    text = target.read_text(encoding="utf-8")
    assert text.startswith("pad1 = 1\n") and "b = 20\n" in text and "pad19 = 19\npad20 = 20" in text


def test_same_region_external_change_is_rejected(tmp_path):
    target = tmp_path / "c.py"
    target.write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8", newline="")
    ctx = _ctx(tmp_path)
    ref = _read(ctx, path="c.py", startline=1, endline=3).data["ref"]
    target.write_text("a = 1\nb = 99\nc = 3\n", encoding="utf-8", newline="")
    edited = ft._edit_impl(ctx, path="c.py", ref=ref,
                           edits=[{"action": "replace", "start_line": 2, "end_line": 2, "text": "b = 20\n"}])
    assert not edited.success
    assert edited.data["transaction"].startswith("T")
    assert target.read_text(encoding="utf-8") == "a = 1\nb = 99\nc = 3\n", "冲突必须不写盘"


def test_edit_outside_read_range_is_rejected(tmp_path):
    target = tmp_path / "d.py"
    target.write_text(_lines(10), encoding="utf-8", newline="")
    ctx = _ctx(tmp_path)
    ref = _read(ctx, path="d.py", startline=1, endline=3).data["ref"]
    edited = ft._edit_impl(ctx, path="d.py", ref=ref,
                           edits=[{"action": "replace", "start_line": 9, "end_line": 9, "text": "x\n"}])
    assert not edited.success and "已读取区间" in (edited.error or "")
    assert target.read_text(encoding="utf-8") == _lines(10)


def test_multi_edit_batch_and_transaction_resume(tmp_path):
    target = tmp_path / "e.py"
    target.write_text(_lines(6), encoding="utf-8", newline="")
    ctx = _ctx(tmp_path)
    ref = _read(ctx, path="e.py", startline=1, endline=6).data["ref"]
    ok = ft._multi_edit_impl(ctx, path="e.py", ref=ref, edits=[
        {"action": "replace", "start_line": 1, "end_line": 1, "text": "line1 = 100\n"},
        {"action": "replace", "start_line": 6, "end_line": 6, "text": "line6 = 600\n"},
    ])
    assert ok.success, ok.error
    text = target.read_text(encoding="utf-8")
    assert "line1 = 100" in text and "line6 = 600" in text

    ref2 = _read(ctx, path="e.py", startline=1, endline=6).data["ref"]
    target.write_text(text.replace("line3 = 3", "line3 = 777"), encoding="utf-8", newline="")
    conflict = ft._multi_edit_impl(ctx, path="e.py", ref=ref2, edits=[
        {"action": "replace", "start_line": 4, "end_line": 4, "text": "line4 = 400\n"},
        {"action": "replace", "start_line": 3, "end_line": 3, "text": "line3 = 300\n"},
    ])
    assert not conflict.success
    assert conflict.data["failed_edits"] == [2]
    token = conflict.data["transaction"]
    fresh = _read(ctx, path="e.py", startline=1, endline=6).data["ref"]
    resumed = ft._multi_edit_impl(ctx, path="e.py", ref=fresh, resume=token,
                                  corrections=[{"id": 2, "action": "replace", "start_line": 3,
                                                "end_line": 3, "text": "line3 = 300\n"}])
    assert resumed.success, resumed.error
    final = target.read_text(encoding="utf-8")
    assert "line4 = 400" in final and "line3 = 300" in final


def test_legacy_old_string_still_supported(tmp_path):
    target = tmp_path / "f.py"
    target.write_text("a = 1\nb = 2\n", encoding="utf-8", newline="")
    ctx = _ctx(tmp_path)
    edited = ft._edit_impl(ctx, path="f.py", oldString="b = 2", newString="b = 20")
    assert edited.success, edited.error
    assert "b = 20" in target.read_text(encoding="utf-8")


def test_write_is_atomic_and_keeps_bom(tmp_path):
    target = tmp_path / "g.py"
    target.write_bytes("\ufeffa = 1\n".encode("utf-8"))
    ctx = _ctx(tmp_path)
    written = ft._write_impl(ctx, path="g.py", content="a = 2\n")
    assert written.success, written.error
    assert target.read_bytes() == "\ufeffa = 2\n".encode("utf-8")


def test_reference_is_scoped_to_session(tmp_path):
    target = tmp_path / "h.py"
    target.write_text(_lines(3), encoding="utf-8", newline="")
    first = _ctx(tmp_path, "s1")
    second = _ctx(tmp_path, "s2")
    ref = _read(first, path="h.py", startline=1, endline=3).data["ref"]
    denied = ft._edit_impl(second, path="h.py", ref=ref,
                           edits=[{"action": "replace", "start_line": 1, "end_line": 1, "text": "x\n"}])
    assert not denied.success and "不匹配" in (denied.error or "")
    assert target.read_text(encoding="utf-8") == _lines(3)
