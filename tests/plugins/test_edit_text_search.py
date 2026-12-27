"""短串匹配只允许折叠物理换行。错误提示也必须遵守原读取窗口。"""

import itertools
from importlib import import_module

import pytest

ft = import_module("plugins.system-core.tools.file_tools")


def test_projection_matches_every_window_and_preserves_original_offsets():
    # 从逻辑字符独立构造物理坐标，包含窗口恰好切开 CRLF 的情况。
    for endings in itertools.product(("\r", "\n", "\r\n"), repeat=3):
        chars = ["甲", endings[0], "甲", endings[1], "乙", endings[2]]
        offsets = list(itertools.accumulate(map(len, chars), initial=0))
        source = "".join(chars)
        search = ft._edit_engine.TextSearch(source)
        for old in ("甲\n", "\n甲", "\n", "甲", "甲\n甲\n乙\n", "\n乙\n", "甲\n乙"):
            logical = "甲\n甲\n乙\n"
            hits = [(offsets[i], offsets[i + len(old)]) for i in range(len(logical)) if logical.startswith(old, i)]
            for left, right in itertools.combinations(range(len(source) + 1), 2):
                wanted = [(a, b) for a, b in hits if left <= a and b <= right]
                assert list(search.matches(old, [(left, right)])) == wanted


@pytest.mark.parametrize("use_read", [True, False])
@pytest.mark.parametrize("batch", [True, False])
def test_mixed_eol_uniqueness_and_local_replacement(tmp_path, use_read, batch):
    path = tmp_path / "source.txt"
    original = b"\xef\xbb\xbfalpha\r\nbeta\nalpha\nbeta\rend"
    path.write_bytes(original)
    ctx = {"workdir": str(tmp_path)}
    if use_read:
        assert ft._read_impl(ctx, path=path.name).success

    def change(old, new):
        pair = {"oldString": old, "newString": new}
        if batch:
            return ft._multi_edit_impl(ctx, path=path.name, edits=[pair])
        return ft._edit_impl(ctx, path=path.name, **pair)

    assert not change("alpha\nbeta", "oops").success
    assert path.read_bytes() == original
    result = change("alpha\nbeta\nend", "start\r\nmiddle\r\nlast")
    assert result.success, result.error
    assert path.read_bytes() == b"\xef\xbb\xbfalpha\r\nbeta\nstart\nmiddle\rlast"


@pytest.mark.parametrize("use_read", [True, False])
def test_replace_all_with_local_endings(tmp_path, use_read):
    path = tmp_path / "source.txt"
    path.write_bytes(b"abc\r\nabc\nabc\rabc")
    ctx = {"workdir": str(tmp_path)}
    if use_read:
        assert ft._read_impl(ctx, path=path.name).success
    result = ft._edit_impl(ctx, path=path.name, oldString="abc", newString="a\nb", replaceAll=True)
    assert result.success, result.error
    assert path.read_bytes() == b"a\r\nb\r\na\nb\na\rb\ra\r\nb"


def test_preview_stays_in_grep_window_and_cannot_trigger_a_write(tmp_path):
    path = tmp_path / "a.txt"
    before = ("private-left" + " " * 1200 + "retry_budget = 13" + " " * 1200 + "private-right").encode()
    path.write_bytes(before)
    ctx = {"workdir": str(tmp_path)}
    result = ft._grep_impl(ctx, path=path.name, pattern="retry_budget")
    assert result.success and "private" not in result.content
    failure = ft._edit_impl(ctx, path=path.name, oldString="retry_budget = 12", newString="retry_budget = 21")
    assert not failure.success and "retry_budget = 13" in failure.error
    assert "private" not in failure.error and len(failure.error) < 400
    assert path.read_bytes() == before


def test_aliases_never_override_other_fields(tmp_path):
    path = tmp_path / "test.py"
    source = b"x = 1\ny = 2\n"
    path.write_bytes(source)
    ctx = {"workdir": str(tmp_path)}
    assert ft._read_impl(ctx, path=path.name).success
    items = [{"oldString": "x", "newText": "a"}, {"oldText": "y", "newText": "b", "action": "replace"}]
    for conflict in ({"newString": "z"}, {"start_line": 2}, {"old_string": "x"}, {"action": "delete"}):
        bad = [items[0], {**items[1], **conflict}]
        assert not ft._multi_edit_impl(ctx, path=path.name, edits=bad).success
        assert path.read_bytes() == source
    assert ft._multi_edit_impl(ctx, path=path.name, edits=items).success
    assert path.read_bytes() == b"a = 1\nb = 2\n"
