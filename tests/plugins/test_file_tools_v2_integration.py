"""V2 引用式文件工具端到端回归：真实 file_tools 模块、真实磁盘状态。"""
import importlib.util
import sys
from pathlib import Path

import pytest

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


def test_read_header_includes_short_content_fingerprint(tmp_path):
    target = tmp_path / "fingerprint.py"
    target.write_bytes(b"alpha = 1\nbeta = 2\n")
    result = _read(_ctx(tmp_path), path="fingerprint.py", startline=1, endline=1)
    import hashlib

    expected = hashlib.blake2s(target.read_bytes(), digest_size=2).hexdigest()
    assert f"#File: fingerprint.py#{expected}" in result.content


def test_grep_header_includes_short_content_fingerprint(tmp_path):
    target = tmp_path / "fingerprint.py"
    target.write_bytes(b"alpha = 1\nbeta = 2\n")
    result = ft._grep_impl(_ctx(tmp_path), pattern="alpha", path="fingerprint.py")
    assert result.success
    import hashlib

    expected = hashlib.blake2s(target.read_bytes(), digest_size=2).hexdigest()
    assert f"fingerprint.py#{expected}" in result.content


def test_grep_fingerprint_is_kept_when_edit_reference_is_unavailable(tmp_path, monkeypatch):
    target = tmp_path / "fingerprint.py"
    target.write_bytes(b"alpha = 1\n")
    monkeypatch.setattr(ft, "_grep_ref", lambda *args: None)
    result = ft._grep_impl(_ctx(tmp_path), pattern="alpha", path="fingerprint.py")
    assert result.success
    import hashlib

    expected = hashlib.blake2s(target.read_bytes(), digest_size=2).hexdigest()
    assert f"fingerprint.py#{expected}" in result.content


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


@pytest.mark.parametrize("protocol", [4, ft._edit_engine.Store.protocol])
def test_multi_edit_after_reload_preserves_refs_and_transactions(tmp_path, protocol):
    """热重载前的窗口缓存缺少 matching，已读范围和未提交事务应能继续使用。"""
    old_engine = _load()._edit_engine
    del old_engine.Store.matching
    old_engine.Store.protocol = protocol
    old = old_engine.Store()
    state = {"file_edit_v2": old}
    ctx = _ctx(tmp_path)
    ctx["services"]["window_state"] = {"get": state.get, "set": state.__setitem__}
    path = tmp_path / "reload.txt"
    raw = b"first\nhidden\nlast\n"
    path.write_bytes(raw)
    owner = (ctx["window_id"], ctx["session_id"], ctx["workdir"])
    first = old.issue(owner, path, raw, [(1, 1)])
    last = old.issue(owner, path, raw, [(3, 3)])
    token = old.save(owner, path, [(first, {"oldString": "typo", "newString": "one"})])

    result = ft._multi_edit_impl(ctx, path=path.name, ref=last, edits=[{"oldString": "last", "newString": "end"}])
    assert result.success, result.error
    upgraded = state["file_edit_v2"]
    assert upgraded is not old and callable(upgraded.matching)
    assert upgraded.find(owner, path, first).raw == raw
    resumed = ft._edit_impl(
        ctx, path=path.name, resume=token, corrections=[{"id": 1, "oldString": "first", "newString": "one"}]
    )
    assert resumed.success, resumed.error
    assert token not in upgraded.pending
    assert not ft._edit_impl(ctx, path=path.name, oldString="hidden", newString="oops").success
    assert path.read_bytes() == b"one\nhidden\nend\n"


def test_continue_after_insert_with_old_line_ref(tmp_path):
    path = tmp_path / "lines.txt"
    path.write_bytes(b"first\nsecond\nthird\n")
    ctx = _ctx(tmp_path)
    ref = _read(ctx, path=path.name).data["ref"]
    inserted = ft._edit_impl(ctx, path=path.name, edits=[{"action": "insert_before", "line": 1, "text": "zero"}])
    assert inserted.success, inserted.error
    updated = ft._multi_edit_impl(ctx, path=path.name, ref=ref, edits=[{"start_line": 2, "text": "changed"}])
    assert updated.success, updated.error
    assert path.read_bytes() == b"zero\nfirst\nchanged\nthird\n"


def test_implicit_multi_edit_combines_read_and_grep_ranges(tmp_path):
    path = tmp_path / "ranges.txt"
    path.write_bytes(b"first\nhidden\nlast\n")
    ctx = _ctx(tmp_path)
    _read(ctx, path=path.name, endline=1)
    grep = ft._grep_impl(ctx, path=path.name, pattern="last", context=1)
    ref = grep.data["refs"][path.name]
    assert not ft._edit_impl(ctx, path=path.name, ref=ref, oldString="first", newString="oops").success
    result = ft._multi_edit_impl(
        ctx, path=path.name, edits=[{"start_line": 1, "text": "one"}, {"oldString": "last", "newString": "end"}]
    )
    assert result.success, result.error
    assert not ft._edit_impl(ctx, path=path.name, oldString="hidden", newString="oops").success
    followup = ft._edit_impl(ctx, path=path.name, ref=ref, oldString="end", newString="done")
    assert followup.success, followup.error
    assert path.read_bytes() == b"one\nhidden\ndone\n"


@pytest.mark.parametrize("op", ["write", "edit", "multi_edit", "reference"])
def test_small_changes_report_disk_verification(tmp_path, op):
    target = tmp_path / "note.txt"
    target.write_bytes(b"old\r\n")
    ctx = _ctx(tmp_path)
    change = {"oldString": "old", "newString": "new"}
    if op == "write":
        result = ft._write_impl(ctx, path=target.name, content="new\n")
    elif op == "multi_edit":
        result = ft._multi_edit_impl(ctx, path=target.name, edits=[change])
    else:
        if op == "reference":
            _read(ctx, path=target.name)
        result = ft._edit_impl(ctx, path=target.name, **change)
    assert result.success and result.data["write_verified"] is True
    assert "回读字节一致" in result.content
    assert target.read_bytes() == b"new\r\n"


def test_verification_does_not_replace_an_external_change(tmp_path, monkeypatch):
    save = ft._edit_engine._write

    def change_after_save(path, expected, data):
        save(path, expected, data)
        path.write_bytes(b"changed by another process")

    monkeypatch.setattr(ft._edit_engine, "_write", change_after_save)
    result = ft._write_impl(_ctx(tmp_path), path="note.txt", content="requested")
    assert result.data["write_verified"] is False
    assert "回读不一致" in result.content and "回读字节一致" not in result.content
    assert (tmp_path / "note.txt").read_bytes() == b"changed by another process"


def test_auto_readback_is_bounded_and_never_uses_stale_proof(tmp_path):
    ctx = _ctx(tmp_path)
    assert ft._write_impl(ctx, path="a.txt", content="").data["write_verified"]
    large = "a" * 300_000
    result = ft._write_impl(ctx, path="b.txt", content=large)
    assert result.success and "回读" not in result.content and "write_verified" not in (result.data or {})
    ctx["verify_write"] = True
    verified = ft._write_impl(ctx, path="c.txt", content=large)
    assert verified.data["write_verified"] is True
