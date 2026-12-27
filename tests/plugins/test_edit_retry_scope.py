"""事务补读和短串纠错必须保留原来的编辑边界。"""

from importlib import import_module

import pytest

ft = import_module("plugins.system-core.tools.file_tools")


@pytest.fixture
def sample(tmp_path):
    path = tmp_path / "example.txt"
    path.write_bytes(b"alpha 1\r\nalpha 2\r\nnonce=42 private\r\n")
    state = {}
    ctx = {"workdir": str(tmp_path), "services": {"window_state": {"get": state.get, "set": state.__setitem__}}}
    assert ft._read_impl(ctx, path=path.name, endline=1).success
    return path, ctx


def test_partial_retry_does_not_expand_a_previous_replace_all(sample):
    path, ctx = sample
    before = path.read_bytes()
    failure = ft._multi_edit_impl(
        ctx,
        path=path.name,
        edits=[
            {"oldString": "alpha", "newString": "beta", "replaceAll": True},
            {"oldString": "nonce=42", "newString": "nonce=54"},
        ],
    )
    assert not failure.success and path.read_bytes() == before
    assert "startline=3,endline=3" in failure.error and "private" not in failure.error
    retry = dict(path=path.name, resume=failure.data["transaction"], corrections=[{"id": 2}])
    assert not ft._edit_impl(ctx, **retry).success
    assert path.read_bytes() == before
    assert ft._read_impl(ctx, path=path.name, startline=2).success
    result = ft._edit_impl(ctx, **retry)
    assert result.success, result.error
    assert path.read_bytes() == b"beta 1\r\nalpha 2\r\nnonce=54 private\r\n"
    assert not ft._edit_impl(ctx, **retry).success


def test_old_only_reuses_replacement_even_for_deletion(sample):
    path, ctx = sample
    failure = ft._edit_impl(ctx, path=path.name, oldString="alpha 0", newString="")
    retry = dict(path=path.name, resume=failure.data["transaction"], corrections=[{"id": 1, "oldString": "alpha 1"}])
    assert not ft._edit_impl(dict(ctx, session_id="another"), **retry).success
    assert ft._edit_impl(ctx, **retry).success
    assert path.read_bytes() == b"\r\nalpha 2\r\nnonce=42 private\r\n"


@pytest.mark.parametrize(
    "operation",
    [
        {"start_line": 3, "text": "updated"},
        {"oldString": "nonce=42", "newString": "nonce=54", "replaceAll": True},
        {"oldString": "nonce=42"},
    ],
)
def test_id_alone_does_not_retry_incomplete_or_wide_operations(sample, operation):
    path, ctx = sample
    before = path.read_bytes()
    failure = ft._edit_impl(ctx, path=path.name, edits=[operation])
    assert not failure.success
    assert ft._read_impl(ctx, path=path.name).success
    retry = ft._edit_impl(ctx, path=path.name, resume=failure.data["transaction"], corrections=[{"id": 1}])
    assert not retry.success and path.read_bytes() == before


def test_reread_does_not_silently_retarget_an_unchanged_short_operation(sample):
    path, ctx = sample
    failure = ft._edit_impl(
        ctx,
        path=path.name,
        edits=[
            {"oldString": "alpha 1", "newString": "beta 1"},
            {"oldString": "nonce=42", "newString": "nonce=54"},
        ],
    )
    after = b"changed externally\nalpha 1\nnonce=42\n"
    path.write_bytes(after)
    assert ft._read_impl(ctx, path=path.name).success
    retry = ft._edit_impl(ctx, path=path.name, resume=failure.data["transaction"], corrections=[{"id": 2}])
    assert not retry.success and path.read_bytes() == after


def test_short_retry_rechecks_uniqueness(sample):
    path, ctx = sample
    before = path.read_bytes()
    failed = ft._edit_impl(ctx, path=path.name, oldString="alpa", newString="beta")
    assert ft._read_impl(ctx, path=path.name).success
    retry = ft._edit_impl(
        ctx, path=path.name, resume=failed.data["transaction"], corrections=[{"id": 1, "oldString": "alpha"}]
    )
    assert not retry.success and "不唯一" in retry.error
    assert path.read_bytes() == before


@pytest.mark.parametrize("old, corrected", [("alpha", "alpha 1"), ("nonce=41", "alpha 2\r\nnonce=42 private")])
def test_short_correction_cannot_silently_remove_added_context(sample, old, corrected):
    path, ctx = sample
    before = path.read_bytes()
    ft._read_impl(ctx, path=path.name)
    failed = ft._edit_impl(ctx, path=path.name, oldString=old, newString="beta")
    assert not failed.success
    retry = ft._edit_impl(
        ctx, path=path.name, resume=failed.data["transaction"], corrections=[{"id": 1, "oldString": corrected}]
    )
    assert not retry.success and "newString" in retry.error
    assert path.read_bytes() == before


def test_partial_retry_keeps_uncorrected_failed_operation_out_of_scope(sample):
    path, ctx = sample
    before = path.read_bytes()
    failed = ft._multi_edit_impl(
        ctx,
        path=path.name,
        edits=[
            {"oldString": "nonce=42", "newString": "nonce=43", "replaceAll": True},
            {"oldString": "alpa", "newString": "beta"},
        ],
    )
    assert not failed.success
    ft._read_impl(ctx, path=path.name)
    retry = ft._edit_impl(
        ctx, path=path.name, resume=failed.data["transaction"], corrections=[{"id": 2, "oldString": "alpha 1"}]
    )
    assert not retry.success and path.read_bytes() == before


def test_visible_whitespace_suggestion_is_exact_and_requires_another_call(sample):
    path, ctx = sample
    before = path.read_bytes()
    failed = ft._edit_impl(ctx, path=path.name, oldString="alpha  1", newString="beta 1")
    assert not failed.success and path.read_bytes() == before
    assert failed.data["suggested_corrections"] == [{"id": 1, "oldString": "alpha 1"}]
    assert "beta 1" not in failed.error
    result = ft._edit_impl(
        ctx, path=path.name, resume=failed.data["transaction"], corrections=failed.data["suggested_corrections"]
    )
    assert result.success, result.error
    assert path.read_bytes() == before.replace(b"alpha 1", b"beta 1")


def test_only_read_hints_for_two_hidden_matches(sample):
    path, ctx = sample
    before = path.read_bytes()
    failed = ft._multi_edit_impl(
        ctx,
        path=path.name,
        edits=[
            {"oldString": "alpha 2", "newString": "alpha 3"},
            {"oldString": "nonce=42", "newString": "nonce=43"},
        ],
    )
    assert not failed.success and path.read_bytes() == before
    assert failed.data["suggested_corrections"] == [{"id": 1}, {"id": 2}]
    assert "private" not in failed.error
    assert ft._read_impl(ctx, path=path.name, startline=2).success
    result = ft._multi_edit_impl(
        ctx, path=path.name, resume=failed.data["transaction"], corrections=failed.data["suggested_corrections"]
    )
    assert result.success, result.error
    assert path.read_bytes() == before.replace(b"alpha 2", b"alpha 3").replace(b"42", b"43")
