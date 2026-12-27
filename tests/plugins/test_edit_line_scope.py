"""行编辑使用局部换行和实际读写边界。"""

from importlib import import_module

import pytest

ft = import_module("plugins.system-core.tools.file_tools")


@pytest.fixture
def file(tmp_path):
    state = {}
    ctx = {"workdir": str(tmp_path), "services": {"window_state": {"get": state.get, "set": state.__setitem__}}}
    path = tmp_path / "input.txt"
    path.write_bytes(b"\xef\xbb\xbfheader\r\none\ntwo\r\nthree\nlast")
    return ctx, path


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ({"action": "replace", "line": 2, "end_line": 3, "text": "a\r\nb\n"}, b"a\nb\r\nthree\nlast"),
        ({"start_line": 2, "end_line": 4, "text": "a\nb\nc"}, b"a\nb\r\nc\nlast"),
        ({"line": 2, "action": "insert_after", "text": "a\nb"}, b"one\na\nb\ntwo\r\nthree\nlast"),
        ({"line": 3, "action": "delete"}, b"one\nthree\nlast"),
        ({"line": 4, "end_line": 5, "text": "a\nb\n"}, b"one\ntwo\r\na\nb"),
    ],
)
def test_local_line_ending(file, item, expected):
    ctx, path = file
    ft._read_impl(ctx, path=path.name)
    result = ft._multi_edit_impl(ctx, path=path.name, edits=[item])
    assert result.success, result.error
    assert path.read_bytes() == b"\xef\xbb\xbfheader\r\n" + expected


def test_conflicting_line_numbers_cancel_batch(file):
    ctx, path = file
    before = path.read_bytes()
    ft._read_impl(ctx, path=path.name)
    result = ft._edit_impl(
        ctx, path=path.name, edits=[{"start_line": 5, "text": "end"}, {"line": 3, "start_line": 2, "text": "a"}]
    )
    assert not result.success and path.read_bytes() == before


def test_write_returns_reusable_scope_and_rejects_external_drift(file):
    ctx, path = file
    path.write_bytes(b"\xef\xbb\xbfold\r\ncontent\r\n")
    ft._read_impl(ctx, path=path.name, endline=1)
    result = ft._write_impl(ctx, path=path.name, content="one\ntwo\n")
    ref = result.data["ref"]
    assert ref and ref in result.content
    assert path.read_bytes() == b"\xef\xbb\xbfone\r\ntwo\r\n"
    changed = ft._edit_impl(ctx, path=path.name, ref=ref, edits=[{"line": 2, "text": "new"}])
    assert changed.success and path.read_bytes() == b"\xef\xbb\xbfone\r\nnew\r\n"
    path.write_bytes(b"one\nexternal\n")
    denied = ft._edit_impl(ctx, path=path.name, edits=[{"line": 2, "text": "wrong"}])
    assert not denied.success and path.read_bytes() == b"one\nexternal\n"


def test_full_coverage_does_not_resplit_result_or_widen_explicit_ref(file, monkeypatch):
    ctx, path = file
    first = ft._read_impl(ctx, path=path.name, endline=2).data["ref"]
    ft._read_impl(ctx, path=path.name, startline=3)
    denied = ft._edit_impl(ctx, path=path.name, ref=first, edits=[{"line": 4, "text": "wrong"}])
    assert not denied.success
    engine = ft._edit_engine
    split = engine.lines
    calls = []

    def track(text):
        calls.append(len(text))
        return split(text)

    monkeypatch.setattr(engine, "lines", track)
    result = ft._edit_impl(ctx, path=path.name, edits=[{"line": 4, "text": "new"}])
    assert result.success and len(calls) == 1
    assert ft._edit_impl(ctx, path=path.name, ref=result.data["ref"], edits=[{"line": 1, "text": "start"}]).success


def test_gap_stays_hidden_after_two_partial_reads(file):
    ctx, path = file
    ft._read_impl(ctx, path=path.name, endline=2)
    ft._read_impl(ctx, path=path.name, startline=4)
    edit = ft._edit_impl(ctx, path=path.name, edits=[{"line": 2, "text": "x\ny"}])
    assert edit.success
    raw = path.read_bytes()
    denied = ft._edit_impl(ctx, path=path.name, ref=edit.data["ref"], edits=[{"line": 4, "text": "wrong"}])
    assert not denied.success and path.read_bytes() == raw
    assert ft._edit_impl(ctx, path=path.name, edits=[{"line": 5, "text": "visible"}]).success


def test_hidden_mixed_eol_hint_allows_targeted_read(file):
    ctx, path = file
    ft._read_impl(ctx, path=path.name, endline=1)
    result = ft._edit_impl(ctx, path=path.name, oldString="one\ntwo\nthree", newString="first\nsecond\nthird")
    assert not result.success and "startline=2,endline=4" in result.error
    assert "last" not in result.error
    ft._read_impl(ctx, path=path.name, startline=2, endline=4)
    retry = ft._edit_impl(ctx, path=path.name, resume=result.data["transaction"], corrections=[{"id": 1}])
    assert retry.success and path.read_bytes() == b"\xef\xbb\xbfheader\r\nfirst\nsecond\r\nthird\nlast"


@pytest.mark.parametrize(
    ("text", "raw"),
    [
        ("header\none\ntwo\nthree\nlast", b"header\r\none\ntwo\r\nthree\nlast"),
        ("header\nnew\ntwo\nthree\nlast\n", b"header\r\nnew\ntwo\r\nthree\nlast\n"),
        ("header\none\nextra\ntwo\nthree\nlast", b"header\r\none\nextra\ntwo\r\nthree\nlast"),
        ("header\ntwo\nthree\nlast", b"header\r\ntwo\r\nthree\nlast"),
        ("", b""),
    ],
)
def test_overwrite_keeps_mixed_endings_and_bom(file, text, raw):
    ctx, path = file
    result = ft._write_impl(ctx, path=path.name, content=text)
    assert result.success and result.data["write_verified"]
    assert path.read_bytes() == b"\xef\xbb\xbf" + raw
    identity = path.stat().st_ino
    repeated = ft._write_impl(ctx, path=path.name, content=text)
    assert repeated.success and "未重复写入" in repeated.content
    assert path.stat().st_ino == identity and repeated.data["ref"] == result.data["ref"]


def test_failed_readback_has_no_edit_ref(file, monkeypatch):
    ctx, path = file

    def replace_before_verification(ctx, path, payload):
        path.write_bytes(b"external")
        ctx["write_verified"] = False

    monkeypatch.setattr(ft._edit_engine, "verify_payload", replace_before_verification)
    result = ft._write_impl(ctx, path=path.name, content="new")
    assert result.data["write_verified"] is False
    assert not result.data.get("ref") and "[ref=" not in result.content
    assert not ft._edit_impl(ctx, path=path.name, edits=[{"line": 1, "text": "wrong"}]).success
    assert path.read_bytes() == b"external"


@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r", "\r\n\n"])
@pytest.mark.parametrize("tail", ["", "\n"])
def test_visible_rows_follow_exact_byte_windows(eol, tail):
    """遍历切在行首、正文中、CRLF 内和 EOF 的区间，与独立逐行判断对照。"""
    from itertools import combinations

    engine = ft._edit_engine
    text = eol.join(("甲", "", "abc", "尾")) + tail
    physical = text.splitlines(keepends=True)
    for left, right in combinations(range(len(text) + 1), 2):
        windows = [(0, 1), (left, right)] if left > 1 else [(left, right)]
        actual, kept = engine._next_scope(windows, [], text)
        assert kept == windows
        expected = []
        start = 0
        for number, line in enumerate(physical, 1):
            stop = start + len(line)
            if any(a <= start and stop <= b for a, b in windows):
                expected.append(number)
            start = stop
        assert [n for a, b in actual for n in range(a, b + 1)] == expected


@pytest.mark.parametrize("gap", ["near\n", "a\n" * 24, "z" * 1100 + "\n"])
def test_combine_only_nearby_short_read_hints(file, gap):
    ctx, path = file
    source = ("read\nalpha\n" + gap + "beta\n").encode()
    path.write_bytes(source)
    ft._read_impl(ctx, path=path.name, endline=1)
    edits = [{"oldString": s, "newString": s.upper()} for s in ("alpha", "beta")]
    result = ft._multi_edit_impl(ctx, path=path.name, edits=edits)
    assert not result.success and path.read_bytes() == source
    assert "near" not in result.error and "zzzz" not in result.error
    assert result.error.count("read(startline=") == (1 if gap == "near\n" else 2)
    if gap == "near\n":
        assert "read(startline=2,endline=4)" in result.error
        ft._read_impl(ctx, path=path.name, startline=2, endline=4)
        retry = ft._multi_edit_impl(
            ctx, path=path.name, resume=result.data["transaction"], corrections=result.data["suggested_corrections"]
        )
        assert retry.success and path.read_bytes() == b"read\nALPHA\nnear\nBETA\n"
