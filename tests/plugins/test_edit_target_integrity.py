"""编辑定位与事务重试。校验最终字节，不能只看工具返回成功。"""

import json
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier

import pytest

ft = import_module("plugins.system-core.tools.file_tools")
guard = import_module("plugins.system-hooks.hooks.safety_guard")


@pytest.fixture
def sample(tmp_path):
    state = {}
    ctx = {"workdir": str(tmp_path), "services": {"window_state": {"get": state.get, "set": state.__setitem__}}}
    return tmp_path / "example.txt", ctx


@pytest.mark.parametrize("line", [1, 3])
@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
def test_stale_duplicate_cannot_jump_to_surviving_copy(sample, line, ending):
    path, ctx = sample
    path.write_bytes(b"same\nbetween\nsame\n")
    ref = ft._read_impl(ctx, path=path.name, startline=line, endline=line).data["ref"]
    rows = [b"same", b"between", b"same"]
    rows[line - 1] = b"external"
    current = ending.join(rows) + ending
    path.write_bytes(current)
    result = ft._edit_impl(ctx, path=path.name, ref=ref, edits=[{"start_line": line, "text": "wrong"}])
    assert not result.success and path.read_bytes() == current


def test_repeated_line_with_unique_context_survives_shift(sample):
    path, ctx = sample
    path.write_bytes(b"a\nsame\nb\nsame\nc\n")
    ref = ft._read_impl(ctx, path=path.name).data["ref"]
    path.write_bytes(b"prefix\r\na\r\nsame\r\nb\r\nsame\r\nc\r\n")
    result = ft._edit_impl(ctx, path=path.name, ref=ref, edits=[{"start_line": 4, "text": "right"}])
    assert result.success, result.error
    assert path.read_bytes() == b"prefix\r\na\r\nsame\r\nb\r\nright\r\nc\r\n"


def test_resume_preserves_original_implicit_coordinates(sample):
    path, ctx = sample
    path.write_bytes(b"first\ntarget\nlast\n")
    ft._read_impl(ctx, path=path.name)
    edits = [{"start_line": 2, "text": "changed"}, {"oldString": "typo", "newString": "end"}]
    fail = ft._multi_edit_impl(ctx, path=path.name, edits=edits)
    assert not fail.success and path.read_bytes() == b"first\ntarget\nlast\n"
    path.write_bytes(b"added\nfirst\ntarget\nlast\n")
    ft._read_impl(ctx, path=path.name)
    result = ft._multi_edit_impl(
        ctx,
        path=path.name,
        resume=fail.data["transaction"],
        corrections=[{"id": 2, "oldString": "last", "newString": "end"}],
    )
    assert result.success, result.error
    assert path.read_bytes() == b"added\nfirst\nchanged\nend\n"


def test_concurrent_resume_consumes_token_once(sample):
    path, ctx = sample
    path.write_bytes(b"base\n")
    ft._read_impl(ctx, path=path.name)
    failure = ft._edit_impl(ctx, path=path.name, oldString="typo", newString="x")
    barrier = Barrier(2)

    def retry(_):
        barrier.wait(timeout=5)
        return ft._edit_impl(
            ctx,
            path=path.name,
            resume=failure.data["transaction"],
            corrections=[{"id": 1, "action": "insert_before", "line": 1, "text": "added"}],
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(retry, range(2)))
    assert sum(r.success for r in results) == 1
    assert path.read_bytes() == b"added\nbase\n"


@pytest.mark.parametrize("read", [True, False])
@pytest.mark.parametrize("multi", [True, False])
def test_overlapping_candidates_are_ambiguous(sample, read, multi):
    path, ctx = sample
    path.write_bytes(b"aaa\n")
    if read:
        ft._read_impl(ctx, path=path.name)
    args = {"oldString": "aa", "newString": "b"}
    if multi:
        result = ft._multi_edit_impl(ctx, path=path.name, edits=[args])
    else:
        result = ft._edit_impl(ctx, path=path.name, **args)
    assert not result.success and path.read_bytes() == b"aaa\n"
    assert ft._edit_impl(ctx, path=path.name, replaceAll=True, **args).success
    assert path.read_bytes() == b"ba\n"


def test_overlap_after_normalizing_mixed_eol(sample):
    path, ctx = sample
    initial = b"a\r\na\na\n"
    path.write_bytes(initial)
    ft._read_impl(ctx, path=path.name)
    result = ft._edit_impl(ctx, path=path.name, oldString="a\na", newString="b")
    assert not result.success and path.read_bytes() == initial


@pytest.mark.parametrize(
    "args",
    [
        {"newText": "payload"},
        {"newstring": "payload"},
        {"edits": [{"start_line": 1, "text": "payload"}]},
        {"corrections": [{"id": 2, "newString": "payload"}]},
        {"edits": json.dumps([json.dumps({"new_string": "payload"})])},
    ],
)
def test_pre_hook_sees_actual_write_fields_only(args):
    assert guard._extract_write_content({"oldString": "ignored", **args}) == "payload"


def test_payload_reuse_preserves_scope_across_pages_and_reload(sample, monkeypatch):
    path, ctx = sample
    engine = ft._edit_engine
    raw = b"first\nsecond\nhidden\nlast\n"
    path.write_bytes(raw)
    monkeypatch.setattr(engine, "MAX_CACHE", len(raw) + 3 * 64)
    refs = [ft._read_impl(ctx, path=path.name, startline=n, endline=n).data["ref"] for n in (1, 2, 4)]
    store, owner = engine.state(ctx)
    assert len(set(refs)) == 3 and store.size == len(raw) + 3 * 64
    store.protocol = 6
    upgraded, _ = engine.state(ctx)
    assert upgraded is not store and upgraded.size == store.size
    pages = [upgraded.find(owner, path, ref) for ref in refs]
    assert all(p.raw is pages[0].raw for p in pages)
    assert not ft._edit_impl(ctx, path=path.name, ref=refs[0], oldString="last", newString="end").success
    assert not ft._edit_impl(ctx, path=path.name, oldString="hidden", newString="oops").success
    assert path.read_bytes() == raw
    assert ft._edit_impl(ctx, path=path.name, ref=refs[0], oldString="first", newString="start").success


def test_payload_eviction_and_isolation(sample, monkeypatch):
    path, ctx = sample
    engine = ft._edit_engine
    store, owner = engine.state(ctx)
    other = ("other", "s", ctx["workdir"])
    monkeypatch.setattr(engine, "MAX_CACHE", 150)
    key = store.issue(owner, path, b"aaaa", [(1, 1)])
    second = store.issue(other, path, b"aaaa", [(1, 1)])
    assert key != second and store.size == 132
    with pytest.raises(ValueError):
        store.find(owner, path, second)
    assert store.issue(other, path, b"aaaa", [(1, 1)]) == second
    assert len(store.matching(owner, path, b"aaaa")) == 1
    store.issue(owner, path, b"bbbb", [(1, 1)])
    assert store.size == 136 and not store.matching(owner, path, b"aaaa")
    assert store.find(other, path, second).raw == b"aaaa"
    store.issue(owner, path, b"cccc", [(1, 1)])
    assert store.size == 136 and b"aaaa" not in store._payloads
    assert store.issue(owner, path, b"xxxx", [(1, 1)] * 4) is None
    assert store.size == 136


def test_snapshot_indexes_follow_actual_payload_lifetime(sample, monkeypatch):
    path, ctx = sample
    engine = ft._edit_engine
    store, owner = engine.state(ctx)
    raw = b"def f(): pass\n"
    spans = [(1, 1, "f")]
    monkeypatch.setattr(engine, "MAX_CACHE", len(raw) + 64)
    assert store.issue(owner, path, raw, [(1, 1)])
    store.remember_python_spans(raw, spans)
    tag = store.fingerprint(raw)
    assert store.python_spans(raw) == tuple(spans)
    assert store._fingerprints == {raw: tag}
    assert store.issue(owner, path, b"other", [(1, 1)])
    # 淘汰后才完成的索引或哈希计算不能把已释放的正文重新挂回缓存。
    store.remember_python_spans(raw, spans)
    assert store.fingerprint(raw) == tag
    assert raw not in store._fingerprints and store.python_spans(raw) is None


def test_cache_sharing_never_transfers_visibility(sample):
    path, ctx = sample
    path = path.with_suffix(".py")
    path.write_bytes(b"def first(): return 1\ndef last(): return 2\n")
    a, b = ({**ctx, "session_id": sid} for sid in ("a", "b"))
    first = ft._read_impl(a, path=path.name, mode="symbols", symbols=["first"])
    last = ft._read_impl(b, path=path.name, mode="symbols", symbols=["last"])
    assert first.success and last.success
    assert "first" not in last.content and "last" not in first.content
    for ref in (first.data["ref"], last.data["ref"], None):
        result = ft._edit_impl(b, path=path.name, ref=ref, oldString="return 1", newString="return 3")
        assert not result.success
    assert path.read_bytes() == b"def first(): return 1\ndef last(): return 2\n"


def test_grep_does_not_parse_filename_as_matching_lines(sample):
    path, ctx = sample
    path = path.with_name("demo\n1:not-a-match.txt")
    try:
        path.write_bytes(b"before\nactual\n")
    except OSError:
        pytest.skip("当前文件系统不支持文件名含换行")
    output = ft._grep_impl(ctx, path=path.name, pattern="actual")
    assert output.success and path.name + "#" in output.content
    store, owner = ft._edit_engine.state(ctx)
    ref = output.data["refs"][path.name]
    assert store.find(owner, path, ref).visible == ((2, 2),)
