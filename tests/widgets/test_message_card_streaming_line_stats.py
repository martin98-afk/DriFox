# -*- coding: utf-8 -*-
"""运行框进度徽标测试：编辑类工具显示 +N/-M 胶囊（与完成框同款），非编辑类保持字数。

⚠️ QApplication 必须先于 message_card 导入（qfluentwidgets 的 qconfig 需 QApplication 已存在，
否则构造 QWidget 抛 RuntimeError / 连锁 native 崩 0xC0000409）。
"""

import sys

from bs4 import BeautifulSoup
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
_APP = QApplication.instance() or QApplication(sys.argv)

from plugins.qt_frontend.widgets import message_card as mc  # noqa: E402
from plugins.qt_frontend.widgets.message_card import MessageCard, _render_tool_streaming_block  # noqa: E402


class _StubPage:
    def __init__(self):
        self.calls = []

    def runJavaScript(self, js, cb=None):
        self.calls.append(js)


class _StubViewer:
    def __init__(self):
        self._page = _StubPage()
        self._streaming = True
        self._tool_target_id = "tool-content"
        self._tool_compact_mode = True
        self._tool_dom_dirty = False
        self._tool_dom_dirty_gen = 0
        self._injected_pending_tools = set()

    def page(self):
        return self._page

    def _schedule_render(self, immediate=False):
        pass


def _make_card(monkeypatch):
    monkeypatch.setattr(mc, "_edit_tools", lambda: frozenset({"edit", "write", "multi_edit"}))
    card = MessageCard(role="assistant")
    card._lazy_rendered = True
    card.viewer = _StubViewer()
    return card


def test_badge_shows_line_stats_and_hides_chars():
    html = _render_tool_streaming_block(
        tool_call_id="t1",
        tool_name="edit",
        preview='编辑 "a.py" 中',
        char_count=0,
        completed=False,
        add_lines=8,
        del_lines=3,
    )
    badge = BeautifulSoup(html, "html.parser").select_one(".tool-diff-stats.tool-streaming-badge")
    assert badge is not None
    assert [span.get_text() for span in badge.select(".tool-diff-stats__add")] == ["+8"]
    assert [span.get_text() for span in badge.select(".tool-diff-stats__del")] == ["-3"]
    assert [span.get_text() for span in badge.select(".tool-diff-stats__sep")] == ["/"]
    assert "字符" not in html


def test_badge_renders_zero_deletions_like_completed_card():
    """删除行为 0 也照完成框的样式显示（+N/-0）"""
    html = _render_tool_streaming_block(
        tool_call_id="t6",
        tool_name="write",
        preview='写入 "a.md" 中',
        char_count=0,
        completed=False,
        add_lines=68,
        del_lines=0,
    )
    badge = BeautifulSoup(html, "html.parser").select_one(".tool-diff-stats.tool-streaming-badge")
    assert badge is not None
    assert [span.get_text() for span in badge.select(".tool-diff-stats__add")] == ["+68"]
    assert [span.get_text() for span in badge.select(".tool-diff-stats__del")] == ["-0"]


def test_badge_keeps_char_count_for_other_tools():
    html = _render_tool_streaming_block(
        tool_call_id="t2",
        tool_name="read",
        preview='读取 "a.py" 中',
        char_count=42,
        completed=False,
    )
    assert "(42字符)" in html


def test_badge_silent_when_completed():
    html = _render_tool_streaming_block(
        tool_call_id="t3",
        tool_name="edit",
        preview='编辑 "a.py"',
        char_count=99,
        completed=True,
        add_lines=8,
        del_lines=3,
    )
    assert "字符" not in html and "+8" not in html


def test_update_tool_streaming_passes_line_stats(monkeypatch):
    card = _make_card(monkeypatch)
    card.update_tool_streaming(
        tool_call_id="t4",
        tool_name="edit",
        partial_args={"_status": "loading", "_args_len": 120, "_path": "a.py", "_add_lines": 9, "_del_lines": 4},
    )
    js = card.viewer._page.calls[-1]
    # JS 里的 HTML 经 json.dumps 转义（引号变 \"），故按片段断言
    assert "tool-diff-stats__add" in js and "+9" in js
    assert "tool-diff-stats__del" in js and "-4" in js
    assert "字符)" not in js  # 编辑类工具不再显示 (N字符)


def test_update_tool_streaming_fallback_text_without_path(monkeypatch):
    """progress 阶段 path 还没到达：显示工具级文案，不再空窗「准备中...」"""
    card = _make_card(monkeypatch)
    card.update_tool_streaming(
        tool_call_id="t5", tool_name="edit", partial_args={"_status": "loading", "_args_len": 10}
    )
    js = card.viewer._page.calls[-1]
    assert "准备中" not in js
    assert "编辑文件" in js


def test_full_args_keep_badge_until_result(monkeypatch):
    from plugins.qt_frontend.widgets.render.block_render import render_block
    from plugins.qt_frontend.widgets.render.blocks import RenderCtx

    card = _make_card(monkeypatch)
    card.viewer._render_v2 = True
    card._content_data = []
    card.update_tool_streaming("t7", "edit", {"_status": "loading", "_add_lines": 1, "_del_lines": 3})
    block = card._find_tool_progress("t7")
    ctx = RenderCtx(streaming=True)
    before = render_block(block, ctx, completed=False)
    card.update_tool_streaming(
        "t7", "edit", {"path": "x", "edits": [{"start_line": 8, "end_line": 10, "text": "a\nb\n"}]}
    )
    assert card._find_tool_progress("t7") is block
    after = render_block(block, ctx, completed=False)
    assert before.key != after.key
    for frame, expected in [(before, "+1/-3"), (after, "+2/-3")]:
        badge = BeautifulSoup(frame.html, "html.parser").select_one(".tool-diff-stats")
        assert badge.get_text(strip=True) == expected


def test_snapshot_badge_survives_start_event_and_zero_changes(monkeypatch):
    from plugins.qt_frontend.widgets.render.block_render import render_block
    from plugins.qt_frontend.widgets.render.blocks import RenderCtx

    card = _make_card(monkeypatch)
    card.viewer._render_v2 = True
    card._content_data = []
    ctx = RenderCtx(streaming=True)
    args = {"path": "x", "edits": [{"start_line": 1, "end_line": 3, "text": "a\nnew\nc\n"}]}

    def badge(payload):
        card.update_tool_streaming("t8", "edit", payload)
        frame = render_block(card._find_tool_progress("t8"), ctx, completed=False)
        return BeautifulSoup(frame.html, "html.parser").select_one(".tool-streaming-badge")

    assert badge({"_status": "loading", "_args_len": 127, "_path": "x"}) is None
    assert badge({**args, "_snapshot_lines": (1, 1)}).get_text(strip=True) == "+1/-1"
    assert badge(args).get_text(strip=True) == "+1/-1"
    assert badge({**args, "_snapshot_lines": [0, 0]}) is None
    assert badge(args) is None
