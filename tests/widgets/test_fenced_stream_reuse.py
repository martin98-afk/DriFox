"""原生 Markdown 流式稳定前缀、回收和语法高亮预算。"""

import pytest

from plugins.qt_frontend.widgets import markdown_block_viewer as viewer


@pytest.mark.parametrize(
    "chunks",
    [
        ["\n\n标题\n", "```py\n1\n```", "多了字\n", "```  ", "\n\n正文", "中文🦊"],
        ["\t```c++\n", "a\n\t``` \t\n", "  ```\nx\n  ```\n", "下一段"],
        ["a\n\n```x\n1\n```\n", "\n\n|键|值|\n|-|-|\n|a|b|\n", "x < y", "\n<think>abc</think>"],
        ["```\n", "```\n", "```java\n", "x\r\n```\r", "\n```\n\n", "<tool>\nname: read\nresult: ok\n</tool>"],
        ["   ", "```\n", "   ```\n\n", "   ```\n", "未闭合"],
    ],
)
def test_stream_matches_whole_document(qapp, chunks):
    previous = ""
    state = None
    for part in chunks:
        text = previous + part
        blocks, state = viewer._parse_viewer_blocks(text, previous, state)
        assert blocks == viewer.parse_blocks(text)
        blocks.append({"type": "tool_streaming"})
        previous = text
    replaced = "新开头\n```py\n0\n```\n"
    blocks, state = viewer._parse_viewer_blocks(replaced, previous, state)
    assert blocks == viewer.parse_blocks(replaced)


def test_closed_code_is_only_reused_with_matching_style(qapp, monkeypatch):
    first = "标题\n```python\n1\n```\n"
    blocks, state = viewer._parse_viewer_blocks(first, "", None)
    next_blocks, state = viewer._parse_viewer_blocks(first + "下一段", first, state)
    assert next_blocks[1] is blocks[1]
    monkeypatch.setattr(viewer, "_config_fingerprint", lambda: "changed")
    changed, _ = viewer._parse_viewer_blocks(first + "下一段", first + "下一段", state)
    assert changed[1] is not blocks[1]
    assert changed == viewer.parse_blocks(first + "下一段")


def test_cleanup_stops_queued_work(qtbot):
    view = viewer.MarkdownBlockViewer()
    qtbot.addWidget(view)
    view._streaming = False
    view.set_markdown("中文说明\n```py\nprint(0)\n```\n\n" * 200)
    assert view.paged_render_pending()
    view._render_timer.start(0)
    view._lazy_markdown_cb = lambda: "late"
    view._append_text_incremental("late")
    view.cleanup()
    view.cleanup()
    assert not any(timer.isActive() for timer in (view._page_timer, view._render_timer, view._incr_timer))
    assert not view._page_md and not view.paged_render_pending()
    assert view._lazy_markdown_cb is None
    qtbot.wait(10)
    assert not view._widgets


def test_highlight_budget_counts_wide_strings():
    cache = viewer._CODE_HIGHLIGHT_CACHE
    cache.clear()
    try:
        for i in range(64):
            cache[(str(i), "py", "friendly")] = "🦊" * 100_000 + str(i)
        assert 0 < cache._used_bytes <= 2 * 1024 * 1024
        assert ("0", "py", "friendly") not in cache
        assert cache[("63", "py", "friendly")].endswith("63")
    finally:
        cache.clear()


def test_stream_and_full_render_identical_pixels(qtbot):
    streamed, complete = viewer.MarkdownBlockViewer(), viewer.MarkdownBlockViewer()
    for view in (streamed, complete):
        qtbot.addWidget(view)
        view.resize(680, 520)
        view.show()
    text = "标题 **中文**\n\n```python\nprint(123)\n```\n\n第二段\n\n```js\nlet a = 1;\n```\n末尾"
    for end in range(7, len(text), 7):
        streamed.set_markdown(text[:end])
    for view in (streamed, complete):
        view.set_markdown(text)
        view.finish_streaming()
    qtbot.wait(80)
    assert len(complete._widgets) == len(streamed._widgets) == 5
    assert streamed.grab().toImage() == complete.grab().toImage()


@pytest.mark.parametrize("literal", ["if a < b:", "std::vector<int> xs;", "<p>内容🦊</p>", "<custom>html</custom>"])
def test_angles_in_code_reuse_prefix_but_keep_outer_markers(qapp, literal):
    first = f"说明\n```html\n{literal}\n```\n"
    blocks, state = viewer._parse_viewer_blocks(first, "", None)
    extended = first + "下一条\n```python\nif x <"
    next_blocks, state = viewer._parse_viewer_blocks(extended, first, state)
    assert next_blocks[1] is blocks[1]
    assert next_blocks == viewer.parse_blocks(extended)
    for tail in ("tool>\nname: read\n</tool>", "think>解释</think>", "/tool>", "/think>"):
        text = extended + tail
        current, _ = viewer._parse_viewer_blocks(text, extended, state)
        assert current == viewer.parse_blocks(text)


def test_plugin_tags_outside_code_are_resolved_again(qapp, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    tags = []
    monkeypatch.setattr(UIPluginRegistry, "get_registered_tag_names", lambda self: tags)
    monkeypatch.setattr(viewer, "_render_plugin_tag_html", lambda tag, content, closed: f"<b>{content}</b>")
    first = "```html\n<b>1</b>\n```\n<custom>hello</custom>\n```py\n1\n```\n"
    blocks, state = viewer._parse_viewer_blocks(first, "", None)
    tags.append("custom")
    current, _ = viewer._parse_viewer_blocks(first + "尾", first, state)
    assert current[0] is blocks[0]
    assert any(block["type"] == "tag" for block in current)
    assert current == viewer.parse_blocks(first + "尾")


def test_finalized_code_keeps_widgets_without_parse_state(qtbot):
    view = viewer.MarkdownBlockViewer()
    qtbot.addWidget(view)
    text = "标题\n```python\nif x < y: print(x)\n```\n\n完成"
    view.set_markdown(text)
    assert view._parse_cache[1]
    widgets = view._widgets.copy()
    view.finish_streaming()
    assert view._parse_cache == (None, None)
    assert view._widgets == widgets and view.get_plain_text() == text


def test_long_plain_code_append_matches_whole_document(qtbot):
    text = "def step(value):\n    return value < 42  # 注释🦊\n" * 140
    chunks = ["x = 1", "2\r", "\n下一行\t= 3\n", "空格\u00a0换行\u2028结束\n", "尾行" * 130]
    streamed = viewer.CodeBlockWidget(text, "python")
    complete = viewer.CodeBlockWidget(text + "".join(chunks), "python")
    for block in (streamed, complete):
        qtbot.addWidget(block)
        block.resize(580, 600)
        block.show()
    for chunk in chunks:
        text += chunk
        streamed.update_content({"code": text, "lang": "python"})
    qtbot.wait(60)
    assert streamed._raw_code == text
    assert streamed.text_edit.toPlainText() == complete.text_edit.toPlainText()
    current, expected = streamed.text_edit.document(), complete.text_edit.document()
    assert current is not None and expected is not None
    assert current.blockCount() == expected.blockCount()
    assert not current.isModified()
    for block in (streamed, complete):
        bar = block.text_edit.verticalScrollBar()
        assert bar is not None
        bar.setValue(bar.maximum())
    qtbot.wait(40)
    assert streamed.grab().toImage() == complete.grab().toImage()


def test_long_code_append_keeps_selection_and_rebuilds_after_replacement(qtbot):
    from PyQt5.QtGui import QTextCursor

    text = "value = 1\n" * 500
    block = viewer.CodeBlockWidget(text, "python")
    qtbot.addWidget(block)
    edit = block.text_edit
    cursor = edit.textCursor()
    cursor.setPosition(5, QTextCursor.KeepAnchor)
    edit.setTextCursor(cursor)
    text += "after\n"
    block.update_content({"code": text, "lang": "python"})
    assert edit.textCursor().selectedText() == "value"
    doc = edit.document()
    assert doc is not None
    revision = doc.revision()
    block.update_content({"code": text, "lang": "python", "closed": True})
    assert doc.revision() == revision
    edit.setPlainText("external change")
    block.update_content({"code": text + "tail", "lang": "python"})
    assert edit.toPlainText() == text + "tail"
    block.update_content({"code": "int x;\n", "lang": "cpp"})
    assert block._lang == "cpp" and edit.toPlainText().strip() == "int x;"
