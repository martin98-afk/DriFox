"""文件搜索与按行读取使用同一套行号，预览截断时仍统计全部命中文件。"""

import hashlib
from importlib import import_module
from io import StringIO

import pytest

ft = import_module("plugins.system-core.tools.file_tools")._ops


def test_directory_order_and_breadth_first_paths(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    for name in ("beta", "alpha"):
        folder = root / name
        folder.mkdir()
        (folder / "main.py").touch()
    for name in ("a.py", "A.py", "Z.py", "b.py"):
        (root / name).touch()
    # 大小写不敏感的文件系统可能只保留 a.py 和 A.py 之一。
    files = sorted((p.name for p in root.iterdir() if p.is_file()), key=lambda n: (n.casefold(), n))
    ctx = {"workdir": str(tmp_path), "structured_result": True}
    page = ft._list_impl(ctx, path="source", offset=1, limit=2)
    assert page.data == {"items": ["[DIR] beta", files[0]], "next_offset": 3}
    assert ft._list_impl(ctx, path="source", offset=3).data["items"] == files[1:]
    tree = ft._scan_repo_impl(ctx, path="source", max_depth=2)
    assert tree.content.splitlines()[1:] == [
        *sorted([*files, "alpha/", "beta/"], key=lambda n: (n.casefold(), n)),
        "alpha/main.py",
        "beta/main.py",
    ]


def test_read_uses_grep_line_numbers(tmp_path):
    (tmp_path / "example.py").write_bytes(b"first\nneedle\nlast\n")
    (tmp_path / "skip.txt").write_bytes(b"needle\n")
    ctx = {"workdir": str(tmp_path)}
    found = ft._grep_impl(ctx, pattern="needle", include="*.py")
    assert found.success and found.content.splitlines()[-1] == "2:needle"
    assert "skip.txt" not in found.content
    result = ft._read_impl(ctx, path="example.py", startline=2, endline=3, show_line_numbers=True)
    assert result.success and result.content.splitlines()[1:] == ["2:needle", "3:last"]


def test_symbols_read_reports_outline_hint_for_unknown_name(tmp_path):
    (tmp_path / "example.py").write_text("def first():\n    return 1\n\nclass Box:\n    pass\n", encoding="utf-8")
    result = ft._read_impl(
        {"workdir": str(tmp_path)},
        path="example.py",
        mode="symbols",
        symbols=["missing"],
    )
    assert not result.success
    assert "mode=outline" in result.error
    assert "first" in result.error and "Box" in result.error


def test_read_symbol_reports_qualified_candidates_and_duplicate_ranges(tmp_path):
    source = "class A:\n    def run(self): pass\nclass B:\n    def run(self): pass\ndef f(): pass\ndef f(): pass\n"
    (tmp_path / "mod.py").write_bytes(source.encode())
    ctx = {"workdir": str(tmp_path)}
    missing = ft._read_impl(ctx, path="mod.py", mode="symbols", symbols=["run"])
    assert not missing.success and "A.run(2-2)" in missing.error and "B.run(4-4)" in missing.error
    duplicate = ft._read_impl(ctx, path="mod.py", mode="symbols", symbols=["f"])
    assert not duplicate.success and "5-5" in duplicate.error and "6-6" in duplicate.error


@pytest.mark.parametrize("ending", ["\n", "\r", "\r\n"])
def test_symbol_ranges_include_decorators_and_preserve_line_endings(tmp_path, ending):
    source = ending.join(["# 注释", "@register(", "    flag=True,", ")", "async def job():", "    pass", "# end"])
    path = tmp_path / "job.py"
    path.write_bytes(source.encode())
    ctx = {"workdir": str(tmp_path)}
    result = ft._read_impl(ctx, path=path.name, mode="symbols", symbols=["job"])
    assert result.success
    assert result.data["text"] == "[job · 2-6]\n" + source[source.index("@") : source.index("# end")].rstrip()
    store, owner = ft._edit_engine.state(ctx)
    assert store.find(owner, path, result.data["ref"]).visible == ((2, 6),)


def test_grep_counts_files_after_preview_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(ft, "_MAX_GREP_CONTENT_LENGTH", 30)
    for name in ("one", "two", "three"):
        (tmp_path / name).write_bytes(b"needle\n")
    result = ft._grep_impl({"workdir": str(tmp_path)}, pattern="needle")
    assert result.success
    header, preview = result.content.split("\n", 1)
    assert header == "搜索到 3 个文件:"
    assert len(preview) == 30


def test_grep_context_merges_overlaps_and_marks_matches(tmp_path):
    (tmp_path / "a.py").write_bytes(b"one\r\nhit\r\nthree\r\nhit\r\nfive")
    found = ft._grep_impl({"workdir": str(tmp_path)}, path="a.py", pattern="^hit$", context=1)
    fingerprint = hashlib.blake2s((tmp_path / "a.py").read_bytes(), digest_size=2).hexdigest()
    assert found.content.splitlines() == [
        f"匹配文件: a.py#{fingerprint} [ref={found.data['refs']['a.py']}]",
        "1-one",
        "2:hit",
        "3-three",
        "4:hit",
        "5-five",
    ]


@pytest.mark.parametrize("files_only", [False, True])
def test_grep_global_limit_probes_one_more_hit(tmp_path, monkeypatch, files_only):
    ctx = {"workdir": str(tmp_path)}
    for name in ("a", "b", "c"):
        (tmp_path / name).write_bytes(b"hit\n")
    visited = []
    search = ft._grep_file

    def record(fp, *args):
        visited.append(fp.name)
        return search(fp, *args)

    monkeypatch.setattr(ft, "_grep_file", record)
    result = ft._grep_impl(ctx, pattern="hit", files_only=files_only, max_matches=1)
    assert visited == ["a", "b"] and "结果未全部展示" in result.content
    fingerprint = hashlib.blake2s(b"hit\n", digest_size=2).hexdigest()
    assert result.content.splitlines()[0] == (
        "a" if files_only else f"匹配文件: a#{fingerprint} [ref={result.data['refs']['a']}]"
    )
    assert ("1:hit" in result.content) is not files_only

    result = ft._grep_impl(ctx, pattern="hit", files_only=files_only, max_matches=3)
    assert "结果未全部展示" not in result.content
    if files_only:
        assert result.content.splitlines()[1:] == ["a", "b", "c"]


def test_grep_limited_context_keeps_trailing_lines(tmp_path):
    (tmp_path / "a").write_bytes(b"hit\nhit\nlast\n")
    ctx = {"workdir": str(tmp_path)}
    result = ft._grep_impl(ctx, path="a", pattern="hit", max_matches=1, context=2)
    assert result.content.splitlines()[1:4] == ["1:hit", "2-hit", "3-last"]
    assert "结果未全部展示" in result.content
    result = ft._grep_impl(ctx, path="a", pattern="hit", files_only=True, max_matches=1)
    assert result.content == "a"


@pytest.mark.parametrize("count", [0, 499, 500, 501])
def test_read_default_page_reports_real_eof(tmp_path, count):
    ctx = {"workdir": str(tmp_path)}
    (tmp_path / "a").write_bytes(b"x\n" * count)
    page = ft._read_impl(ctx, path="a").content.splitlines()
    assert len(page[1:]) == min(500, count)
    if count == 501:
        assert page[0].endswith("has_more=true next_startline=501")
        last = ft._read_impl(ctx, path="a", startline=501).content.splitlines()
        assert last[0].startswith("#File: a") and "(Lines 501-501 of 501) has_more=false" in last[0] and last[1] == "x"
    else:
        assert page[0].endswith("has_more=false")
    past = ft._read_impl(ctx, path="a", startline=count + 2).content
    assert "EOF" in past and "has_more=false" in past


def test_paginated_read_retains_line_recovery_after_pruning(tmp_path):
    from plugins.conversation_engine.core.context.tool_prune import prune_tool_result

    ctx = {"workdir": str(tmp_path)}
    (tmp_path / "a").write_bytes((b"x" * 60 + b"\n") * 600)
    page = ft._read_impl(ctx, path="a").content
    pruned = prune_tool_result(page, max_len=800, head_keep=400, tail_keep=200)
    assert "next_startline=501" in pruned and "read a startline=" in pruned


def test_grep_file_list_drops_partial_path_at_character_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(ft, "_MAX_GREP_CONTENT_LENGTH", 60)
    names = ["a.py", "b" * 45 + ".py", "c" * 45 + ".py"]
    for name in names:
        (tmp_path / name).write_bytes(b"hit\n")
    result = ft._grep_impl({"workdir": str(tmp_path)}, pattern="hit", files_only=True)
    header, *paths, marker = result.content.splitlines()
    assert header == "搜索到 3 个文件:" and paths == ["a.py"] and "结果未全部展示" in marker


@pytest.mark.parametrize("pattern", [r"def register\(", "中文", "\ufffd", r"a\\b", "missing"])
@pytest.mark.parametrize("options", [{}, {"files_only": True}, {"max_matches": 1}, {"context": 1}])
def test_literal_grep_matches_line_scan(tmp_path, monkeypatch, pattern, options):
    monkeypatch.setattr(ft, "_GREP_CHUNK", 8)
    ctx = {"workdir": str(tmp_path)}
    data = "1234567def register(\r\n中文\u2028a\\b\r中文\n".encode() + b"\xff\n\ndef register("
    (tmp_path / "a.py").write_bytes(data)
    assert ft._grep_literal(ft._compile_grep_pattern(pattern))
    fast = ft._grep_impl(ctx, pattern=pattern, **options)
    monkeypatch.setattr(ft, "_grep_literal", lambda _: None)
    baseline = ft._grep_impl(ctx, pattern=pattern, **options)
    assert fast.success and baseline.success and fast.content == baseline.content


@pytest.mark.parametrize("pattern", ["", "(?i)abc", r"\bword", r"x\d", "\n", "a|b", "a.b", "^abc$", "[ab]", "a+"])
def test_regex_is_not_a_literal(pattern):
    assert ft._grep_literal(ft._compile_grep_pattern(pattern)) is None


def test_grep_max_files_soft_truncates_with_notice(tmp_path):
    """候选文件超过 max_files 时只扫描前 N 个并显式标注不完整。"""
    for index in range(6):
        (tmp_path / f"f{index}.py").write_bytes(b"hit\n")
    ctx = {"workdir": str(tmp_path)}
    partial = ft._grep_impl(ctx, pattern="hit", include="*.py", max_files=3)
    assert partial.success and "结果不完整" in partial.content
    assert partial.content.startswith("搜索到 3 个文件:") and "f3.py" not in partial.content
    assert "候选文件超过 max_files=3" in partial.content
    assert partial.data["truncated"] is True

    exact = ft._grep_impl(ctx, pattern="hit", include="*.py", max_files=6)
    assert exact.success and "结果不完整" not in exact.content
    assert not (exact.data or {}).get("truncated")

    capped = ft._grep_impl(ctx, pattern="hit", include="*.py", max_files=3, max_matches=1)
    assert capped.success and "结果未全部展示" in capped.content


def test_grep_max_files_zero_hits_is_not_no_match(tmp_path):
    """截断且零命中时不能返回「无匹配」让人当成已搜完。"""
    for index in range(4):
        (tmp_path / f"f{index}.py").write_bytes(b"x\n")
    result = ft._grep_impl({"workdir": str(tmp_path)}, pattern="hit", include="*.py", max_files=2)
    assert result.success and not result.content.startswith("无匹配")
    assert "结果不完整" in result.content and result.data["truncated"] is True


def test_symbols_parse_once_and_reject_ambiguous_names(tmp_path, monkeypatch):
    file = tmp_path / "symbols.py"
    file.write_bytes(b"def a(): pass\ndef b(): pass\ndef a(): pass\n")
    parse = ft._read_engine.ast.parse
    calls = []

    def counted(*args, **kwargs):
        calls.append(True)
        return parse(*args, **kwargs)

    monkeypatch.setattr(ft._read_engine.ast, "parse", counted)
    ctx = {"workdir": str(tmp_path)}
    assert ft._read_impl(ctx, path=file.name, mode="outline").success
    assert ft._read_impl(ctx, path=file.name, mode="symbols", symbols=["b"]).success
    assert len(calls) == 1
    ambiguous = ft._read_impl(ctx, path=file.name, mode="symbols", symbols=["a"])
    assert not ambiguous.success and "不唯一" in ambiguous.error
    assert len(calls) == 1
    # 即使替换后大小、时间戳未变，也不能按路径复用符号。
    import os

    before = file.stat()
    file.write_bytes(file.read_bytes().replace(b"def b", b"def c"))
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert not ft._read_impl(ctx, path=file.name, mode="symbols", symbols=["b"]).success
    assert len(calls) == 2


def test_read_and_grep_share_fingerprint_and_ref_bytes(tmp_path, monkeypatch):
    path = tmp_path / "a.py"
    original = b"before\n"
    ctx = {"workdir": str(tmp_path)}
    snapshot = ft._snapshot_bytes

    def change_after_read(target):
        raw = snapshot(target)
        path.write_bytes(b"after\n")
        return raw

    monkeypatch.setattr(ft, "_snapshot_bytes", change_after_read)
    for mode in ("read", "grep"):
        path.write_bytes(original)
        if mode == "read":
            result = ft._read_impl(ctx, path=path.name)
            ref = result.data["ref"]
        else:
            result = ft._grep_impl(ctx, path=path.name, pattern="before")
            ref = result.data["refs"][path.name]
        store, owner = ft._edit_engine.state(ctx)
        assert store.find(owner, path, ref).raw == original
        assert "before" in result.content and hashlib.blake2s(original, digest_size=2).hexdigest() in result.content


def test_grep_skips_snapshot_reads_once_preview_full(tmp_path, monkeypatch):
    monkeypatch.setattr(ft, "_MAX_GREP_CONTENT_LENGTH", 40)
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_bytes(b"match " * 400)
    seen = []
    original = ft._snapshot_bytes

    def track(path):
        seen.append(path.name)
        return original(path)

    monkeypatch.setattr(ft, "_snapshot_bytes", track)
    result = ft._grep_impl({"workdir": str(tmp_path)}, pattern="match")
    assert result.content.startswith("搜索到 3 个文件:")
    assert seen == ["a.py"]


def test_webp_needs_both_signatures():
    assert not ft._looks_like_image(b"RIFF1234WAVE", ".webp")
    assert not ft._looks_like_image(b"invalid WEBP", ".webp")
    assert ft._looks_like_image(b"RIFF1234WEBP", ".webp")


@pytest.mark.parametrize("options", [{}, {"context": 1}, {"files_only": True}])
@pytest.mark.parametrize("term", ["\ufeffstart", "中文", "\ufffd", "start", "end"])
def test_grep_byte_filter_respects_decoding_and_chunk_boundaries(tmp_path, monkeypatch, term, options):
    monkeypatch.setattr(ft, "_GREP_CHUNK", 9)
    ctx = {"workdir": str(tmp_path)}
    (tmp_path / "log.txt").write_bytes("\ufeffstart中文\r\nnext\r".encode() + b"\xffend")
    fast = ft._grep_impl(ctx, pattern=term, **options)
    monkeypatch.setattr(ft, "_grep_literal", lambda _: None)
    slow = ft._grep_impl(ctx, pattern=term, **options)
    assert fast.success and slow.success and fast.content == slow.content


def test_grep_bom_first_line_matches_read(tmp_path):
    path = tmp_path / "bom.py"
    path.write_bytes(b"\xef\xbb\xbfvalue = 1\r\n")
    ctx = {"workdir": str(tmp_path)}
    result = ft._grep_impl(ctx, path=path.name, pattern="^value")
    assert result.success and result.data["refs"][path.name]
    assert result.content.splitlines()[1] == "1:value = 1"


@pytest.mark.parametrize("size", [1, 7, 61, 1024, 65536])
def test_literal_chunks_preserve_rows_and_cross_chunk_matches(monkeypatch, size):
    monkeypatch.setattr(ft, "_GREP_CHUNK", size)
    lines = ["", "中文needle", "needle" + " " * 330 + "needle", *(["miss"] * 400), "end needle"]
    text = "\n".join(lines)
    expected = [(n, line) for n, line in enumerate(lines, 1) if "needle" in line]
    assert list(ft._literal_rows(StringIO(text), "needle")) == expected
    for needle in ["needle", "中文", "文", "end needle", "missend", " " * 330 + "needle", "Z"]:
        assert ft._contains_literal(StringIO(text), needle) == (needle in text)


def test_literal_files_only_does_not_read_to_end_of_long_line(monkeypatch):
    monkeypatch.setattr(ft, "_GREP_CHUNK", 8)
    stream = StringIO("needle" + "x" * 10000)
    assert ft._contains_literal(stream, "needle")
    assert stream.tell() == 8


def test_grep_recursion_is_opt_out(tmp_path):
    ctx = {"workdir": str(tmp_path)}
    (tmp_path / "top.py").write_bytes(b"hello")
    child = tmp_path / "child"
    child.mkdir()
    (child / "other.py").write_bytes(b"hello")
    assert "other.py" in ft._grep_impl(ctx, pattern="hello").content
    result = ft._grep_impl(ctx, pattern="hello", recursive=False)
    assert result.success and "top.py" in result.content and "other.py" not in result.content
    assert not ft._grep_impl(ctx, pattern="hello", recursive="false").success


@pytest.mark.parametrize("link", ["symlink_to", "hardlink_to"])
def test_nonrecursive_grep_skips_file_links(tmp_path, link):
    child = tmp_path / "child"
    child.mkdir()
    target = child / "source.py"
    target.write_bytes(b"hello")
    try:
        getattr(tmp_path / "mirror.py", link)(target)
    except OSError:
        pytest.skip("当前环境不支持创建该链接")
    result = ft._grep_impl({"workdir": str(tmp_path)}, pattern="hello", recursive=False)
    assert result.success and "无匹配" in result.content
    (tmp_path / "ordinary.py").write_bytes(b"hello")
    result = ft._grep_impl({"workdir": str(tmp_path)}, pattern="hello", recursive=False)
    assert "ordinary.py" in result.content and "已查完" not in result.content


def test_missing_subdirectory_does_not_redirect_read(tmp_path):
    (tmp_path / "module.py").write_bytes(b"other file")
    ctx = {"workdir": str(tmp_path)}
    result = ft._read_impl(ctx, path="src/module.py")
    assert not result.success and "glob" in result.error and "other file" not in result.error
    result = ft._read_impl({**ctx, "structured_result": True}, path="src/module.py")
    assert not result.success and result.error == "File not found: src/module.py"


def test_scoped_grep_confirms_coverage_without_guessing_on_truncation(tmp_path):
    ctx = {"workdir": str(tmp_path)}
    for index in range(3):
        (tmp_path / f"demo{index}.cfg").write_bytes(b"status=on\n" if index == 1 else b"status=off\n")
    (tmp_path / "irrelevant.py").write_bytes(b"status=on\n")
    options = dict(include="*.cfg", recursive=False, max_matches=8, max_files=128)
    result = ft._grep_impl(ctx, pattern="status=on", **options)
    assert "本层已查完 3 个文本文件" in result.content and "命中 1 行" in result.content
    assert result.content.splitlines()[-1] == "1:status=on"
    result = ft._grep_impl(ctx, pattern="status=", **{**options, "max_matches": 1})
    assert "已查完" not in result.content and "结果未全部展示" in result.content
    result = ft._grep_impl(ctx, pattern="status=on", **{**options, "max_files": 2})
    assert "已查完" not in result.content and "结果不完整" in result.content


def test_scoped_grep_does_not_claim_complete_read_for_skipped_files(tmp_path, monkeypatch):
    (tmp_path / "one.py").write_bytes(b"hello\n")
    (tmp_path / "two.py").write_bytes(b"hello\n")
    monkeypatch.setattr(ft, "_is_binary", lambda path: path.name == "two.py")
    result = ft._grep_impl({"workdir": str(tmp_path)}, pattern="hello", recursive=False)
    assert "1:hello" in result.content and "已查完" not in result.content


def test_outline_without_symbols_does_not_imply_empty_file(tmp_path):
    (tmp_path / "settings.py").write_bytes(b"TIMEOUT = 90\n")
    ctx = {"workdir": str(tmp_path)}
    result = ft._read_impl(ctx, path="settings.py", mode="outline")
    assert result.success and "仍有正文" in result.content and "grep" in result.content
    assert "TIMEOUT" not in result.content
    raw = ft._read_impl({**ctx, "structured_result": True}, path="settings.py", mode="outline")
    assert raw.data["text"] == "无可定位的函数或类"


@pytest.mark.parametrize(
    "pattern",
    [
        r"^\s*def sample\w+\(",
        r"\bresult\s*=",
        r"^abcd?X",
        r"abcd(?#note)*X",
        r"abcd{0,2}X",
        r"abc|unrelated",
        r"(?i)SAMPLE",
        r"(?x)^abc d",
        "文档标题.*",
        r"^abc$",
    ],
)
@pytest.mark.parametrize("options", [{}, {"files_only": True}, {"context": 1, "max_matches": 2}])
def test_regex_prefilter_preserves_matches(tmp_path, monkeypatch, pattern, options):
    ctx = {"workdir": str(tmp_path)}
    monkeypatch.setattr(ft, "_GREP_CHUNK", 5)
    (tmp_path / "main.py").write_bytes(
        "\ufeff  def sample2():\r\nresult = 1\rabcX\nunrelated\n文档标题 1\nabc\nabcd\n".encode()
    )
    (tmp_path / "other.py").write_bytes(b"def sample\n# result invalid\nxabc\n")
    fast = ft._grep_impl(ctx, pattern=pattern, **options)
    monkeypatch.setattr(ft, "_grep_required_text", lambda _: None)
    monkeypatch.setattr(ft, "_grep_required_prefix", lambda _: None)
    monkeypatch.setattr(ft, "_grep_alternatives", lambda _: ())
    slow = ft._grep_impl(ctx, pattern=pattern, **options)
    assert fast.success and slow.success and fast.content == slow.content
    assert fast.data == slow.data


@pytest.mark.parametrize("size", [5, 37, 65536])
@pytest.mark.parametrize("pattern", ["foo|中文|bar", "bar|bar", "foo|foobar|bar", r"\bfoo\b", r"^\s*foo\b"])
@pytest.mark.parametrize("options", [{}, {"files_only": True}, {"max_matches": 3}, {"context": 1}])
def test_grep_candidate_lines_equal_full_regex(tmp_path, monkeypatch, size, pattern, options):
    monkeypatch.setattr(ft, "_GREP_CHUNK", size)
    ctx = {"workdir": str(tmp_path)}
    data = "\ufeffnone\r\nbar foo\r中文\u2028foo\nfoobar\nfoo\n" + "skip\n" * 51 + "中文\n" + "x" * 250 + "bar\nfoo"
    (tmp_path / "log.txt").write_bytes(data.encode())
    (tmp_path / "more.txt").write_bytes(b"other\n" * 300 + b"\xff\n foo\nbar\nfoo\n")
    result = ft._grep_impl(ctx, pattern=pattern, **options)
    for helper in ("_grep_required_text", "_grep_required_prefix", "_grep_alternatives"):
        monkeypatch.setattr(ft, helper, lambda _: None)
    control = ft._grep_impl(ctx, pattern=pattern, **options)
    assert result.success and control.success
    assert (result.content, result.data) == (control.content, control.data)


def test_alternative_file_probe_handles_long_lines_and_chunk_boundaries(monkeypatch):
    monkeypatch.setattr(ft, "_GREP_CHUNK", 5)
    stream = StringIO("abc目标词" + "x" * 10000)
    assert ft._contains_alternative(stream, ("absent", "目标词"))
    assert stream.tell() == 10
    assert ft._contains_alternative(StringIO("abc"), ("b", "c"))
    assert not ft._contains_alternative(StringIO("ab\nc"), ("abc", "cd"))


def test_grep_relative_include_matches_root_and_descendants(tmp_path):
    ctx = {"workdir": str(tmp_path), "structured_result": True}
    for path in ["a.py", "src/b.py", "src/lib/c.py", "src/lib/d.txt", "src/.git/skip.py"]:
        target = tmp_path / path
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(b"hit\n")

    def hits(include, **options):
        out = ft._grep_impl(ctx, pattern="hit", include=include, files_only=True, **options)
        assert out.success, out.error
        return [ft.Path(item).as_posix() for item in out.data["items"]]

    assert hits("**/*.py") == hits("*.py") == ["a.py", "src/b.py", "src/lib/c.py"]
    assert hits("src/**/*.py") == ["src/b.py", "src/lib/c.py"]
    assert hits("src/*.py") == ["src/b.py"]
    assert hits("**/*.py", path="src", recursive=False) == ["src/b.py"]
    assert not ft._grep_impl(ctx, pattern="hit", files_only="false").success


def test_outline_does_not_authorize_unseen_body(tmp_path):
    ctx = {"workdir": str(tmp_path)}
    path = tmp_path / "source.py"
    source = b"def one():\n    return 17\n\ndef two():\n    return 42\n"
    path.write_bytes(source)
    outline = ft._read_impl(ctx, path=path.name, mode="outline")
    assert outline.success and "two" in outline.content and "return" not in outline.content
    assert "[ref=" not in outline.content and not outline.data.get("ref")
    for args in (
        {"oldString": "return 42", "newString": "return 0"},
        {"edits": [{"start_line": 5, "text": "    pass"}]},
    ):
        assert not ft._edit_impl(ctx, path=path.name, **args).success
        assert path.read_bytes() == source
    body = ft._read_impl(ctx, path=path.name, mode="symbols", symbols=["one"])
    assert body.success and body.data["ref"]
    assert not ft._edit_impl(ctx, path=path.name, oldString="return 42", newString="return 0").success
    assert ft._edit_impl(ctx, path=path.name, oldString="return 17", newString="return 19").success
    assert path.read_bytes() == source.replace(b"17", b"19")
