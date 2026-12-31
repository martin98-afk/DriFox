"""文件工具的分页、检索和程序化结果要与原始行边界一致。"""

import io
import os
from importlib import import_module

import pytest

ft = import_module("plugins.system-core.tools.file_tools")._ops


@pytest.mark.parametrize("eol", ["\n", "\r", "\r\n", "\n\r\n\r"])
def test_late_pages_equal_stream_and_edit_windows(tmp_path, eol):
    prefix = ("填充\u2028行" + eol) * 18000
    body = prefix + "单" * 250 + "needle" + "尾" * 200 + eol + "end"
    path = tmp_path / "long.txt"
    path.write_bytes(body.encode("utf-8-sig"))
    ctx = {"workdir": str(tmp_path), "structured_result": True}
    rows = io.StringIO(body, newline=None).readlines()
    hit = next(i for i, line in enumerate(rows, 1) if "needle" in line)
    for start, end in [(501, 517), (8192, 8258), (hit, hit), (hit, len(rows)), (len(rows) + 1, len(rows) + 3)]:
        result = ft._read_impl(ctx, path=path.name, startline=start, endline=end)
        assert result.success, result.error
        assert result.data["text"] == "".join(rows[start - 1 : end]).removesuffix("\n")
        assert result.data["next_startline"] == (end + 1 if end < len(rows) else None)
    found = ft._grep_impl(ctx, pattern="needle", path=path.name)
    assert found.success and f"{hit}:…" in found.content
    store, owner = ft._edit_engine.state(ctx)
    ref = store.find(owner, path, found.data["refs"][path.name])
    left = body.index("needle") - 72
    assert ref.windows == ((left, left + 200),)
    assert not ref.visible


@pytest.mark.parametrize("options", [{}, {"files_only": True}, {"context": 1}, {"max_matches": 1}])
@pytest.mark.parametrize(
    "pattern",
    [r"^def foo\(", r"^foo$", r"\bfoo\b", r"foo$", r"^foo\$", r"foo\\b", r"^a|foo$", "(?i)^foo", "^\ufffd"],
)
def test_required_text_filter_matches_full_regex(tmp_path, monkeypatch, options, pattern):
    (tmp_path / "a.py").write_bytes(b"def foo():\r\nfoo\rfoo$\nfoo\\b\n\xff\n")
    (tmp_path / "b.py").write_bytes(b"food\nxfoo!\n  def foo():\n")
    (tmp_path / "c.py").write_bytes(b"nothing\n")
    ctx = {"workdir": str(tmp_path), "structured_result": True}
    monkeypatch.setattr(ft, "_GREP_CHUNK", 5)
    fast = ft._grep_impl(ctx, pattern=pattern, **options)
    monkeypatch.setattr(ft, "_grep_required_text", lambda pattern: None)
    monkeypatch.setattr(ft, "_grep_required_prefix", lambda pattern: None)
    monkeypatch.setattr(ft, "_grep_alternatives", lambda pattern: None)
    monkeypatch.setattr(ft, "_grep_literal", lambda pattern: None)
    slow = ft._grep_impl(ctx, pattern=pattern, **options)
    assert fast.success and slow.success
    assert (fast.content, fast.data) == (slow.content, slow.data)


def test_grep_paths_and_limits(tmp_path, monkeypatch):
    names = ["a.py", "b\nname.py" if os.name != "nt" else "b name.py", "z" * 65 + ".py"]
    ctx = {"workdir": str(tmp_path), "structured_result": True}
    for name in names:
        (tmp_path / name).write_bytes(b"foo\nbar\n")

    def find(pattern="foo", **opts):
        result = ft._grep_impl(ctx, pattern=pattern, files_only=True, **opts)
        assert result.success and result.data["text"] == result.content
        return result.data["items"], result.data["truncated"]

    assert find() == (names, False)
    assert find("missing") == ([], False)
    assert find("missing", max_files=1) == ([], True)
    assert find(max_matches=1) == (names[:1], True)
    assert find(max_matches=3) == (names, False)
    assert ft._grep_impl(ctx, pattern="foo", max_matches=1).data["truncated"]
    monkeypatch.setattr(ft, "_MAX_GREP_CONTENT_LENGTH", 60)
    assert find() == (names[:2], True)
    assert find(path=names[-1]) == ([], True)
