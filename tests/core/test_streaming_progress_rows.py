"""分包预览与逐帧完整重算逐项核对。"""

import json

import pytest

from plugins.tool_runtime.execution.tool_arg_lines import StreamingLineCounter, _changed_lines


class _Preview:
    def __init__(self, before):
        self.rows = before.splitlines()

    def original(self, _args, _item):
        return self.rows


@pytest.mark.parametrize("name", ["write", "edit"])
@pytest.mark.parametrize("ascii_only", [True, False])
def test_each_preview_matches_fresh_diff(name, ascii_only):
    old = "a\r\n🦊\v中\x1c一\u2029二\n三\n四\n旧值\n相同\n相同\n末尾"
    new = "a\r\n🦊\v中\x1c一\u2029二\n三\n四\n新值\n相同\n相同\n末尾\r\n"
    snap = _Preview(old)
    if name == "edit":
        counter = StreamingLineCounter(name)
        counter.feed('{"oldString":' + json.dumps(old) + ',"newString":"')
    else:
        counter = StreamingLineCounter(name, snap)
        counter.feed('{"content":"')
    for index, char in enumerate(new, 1):
        for byte in json.dumps(char, ensure_ascii=ascii_only)[1:-1]:
            counter.feed(byte)
            expected = _changed_lines(snap.rows, counter._string_value(), True)
            assert counter.lines == expected
            assert counter.lines == expected  # 同一进度可反复读取，不重复计行。
        assert counter.lines == _changed_lines(snap.rows, new[:index], True)
    counter.feed('"}')
    assert counter.lines == (1, 1)
    assert counter._progress is None


def test_reading_does_not_duplicate_text_or_drop_an_unpaired_surrogate():
    counter = StreamingLineCounter("edit")
    counter.feed(r'{"oldString":"a","newString":"\ud83e')
    assert counter._string_value() == ""
    counter.feed(r"\udd8a" + "正文" * 2048)
    body = counter._string_value()
    assert body == "🦊" + "正文" * 2048
    assert counter._string_value() is body
    counter.feed(r"\ud800")
    assert counter._string_value() == body
    counter.feed('"}')
    assert counter._item["newString"] == body + "\ud800"
    assert not counter._prefix


def test_partial_row_cache_released_between_items():
    counter = StreamingLineCounter("multi_edit")
    counter.feed('{"edits":[{"oldString":"first","newString":"updated')
    assert counter.lines == (1, 0)
    counter.feed('"},{"oldString":"second","newString":"seco')
    assert counter.lines == (1, 1)
    counter.feed('nd"}]}')
    assert counter.lines == (1, 1)
    assert counter._progress is None
