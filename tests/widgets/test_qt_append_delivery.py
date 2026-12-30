"""原生 Markdown 分片的即时读取、触发边界和最终图像。"""

import pytest

from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer


def test_pending_reads_replacements_and_callback(qtbot):
    viewer = MarkdownBlockViewer()
    qtbot.addWidget(viewer)
    viewer.append_chunk("开始")
    for _ in range(5000):
        viewer.append_chunk("🦊")
    assert viewer.get_plain_text() == "开始" + "🦊" * 5000
    assert viewer._markdown_text is viewer.get_plain_text()
    viewer.append_chunk("将被覆盖")
    viewer.set_markdown("替换后的文本")
    viewer.append_chunk("下一批")
    assert viewer._markdown_text == "替换后的文本下一批"
    viewer.append_chunk("旧内容")
    viewer._lazy_markdown_cb = lambda: "回调的内容"
    viewer.finish_streaming()
    assert viewer.get_plain_text() == "回调的内容"
    assert not viewer._render_timer.isActive()


@pytest.mark.parametrize(
    "chunks",
    [
        ["abc", "\n", "\n"],
        ["正文<", "/th", "ink>  "],
        ["a" * 100, "``", "`" + " " * 60],
        ["~", "~~", "\t"],
        ["!\u3000", " " * 63],
        ["句子。", "\t " * 30],
        ["</think>", "\u3000", "\n"],
        ["a" * 90, "~\n~", "   "],
    ],
)
def test_dispatch_matches_full_text(qtbot, chunks):
    viewer = MarkdownBlockViewer()
    qtbot.addWidget(viewer)
    calls = []
    viewer._perform_update = lambda: calls.append(True)
    expected = ""
    for chunk in chunks:
        calls.clear()
        expected += chunk
        viewer._last_render_ts = 0
        viewer.append_chunk(chunk)
        assert bool(calls) == (
            viewer._has_reached_clean_boundary(expected) or viewer._has_reached_soft_boundary(expected)
        )
    assert viewer.get_plain_text() == expected


def test_stream_and_full_text_have_identical_pixels(qtbot):
    streamed, complete = MarkdownBlockViewer(), MarkdownBlockViewer()
    for viewer in (streamed, complete):
        qtbot.addWidget(viewer)
        viewer.resize(640, 480)
        viewer.show()
    text = "标题 **中文**\n\n```python\nprint(123)\n```\n\n第二段 🦊\n\n末尾"
    for char in text:
        streamed.append_chunk(char)
    complete.set_markdown(text)
    for viewer in (streamed, complete):
        viewer.finish_streaming()
    qtbot.wait(80)
    assert streamed.get_plain_text() == text
    assert streamed.grab().toImage() == complete.grab().toImage()
