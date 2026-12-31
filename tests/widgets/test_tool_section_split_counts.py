# -*- coding: utf-8 -*-
"""「工具与思考」折叠区头部计数拆分：思考 / 操作 / 失败操作。

背景（2026-11-12）：头部此前只有一个合并计数「N 项」，思考块与工具块混在一起，
看不出失败了几次调用。改为三段：
    3 次思考 · 5 次操作 · 1 次失败操作
0 值段隐藏（无失败时不显示失败段）。

失败判据：工具块根节点 `data-tool-success="false"`。该属性只在渲染期
success is False 时输出（render_helpers._tool_success_attr）——运行中块
（success=None / 流式块）不得带标，否则失败数会虚高。
"""

import re
from pathlib import Path

import pytest

from tests.widgets.card_skeleton_source import skeleton_source

_WIDGETS = Path(__file__).resolve().parents[2] / "plugins" / "qt_frontend" / "widgets"


def _src(name: str) -> str:
    return (_WIDGETS / name).read_text(encoding="utf-8")


# ── 渲染端：失败标记只打在失败块上 ──────────────────────────────


def _render(success, **kwargs):
    from plugins.qt_frontend.widgets.render_helpers import render_tool_block

    return render_tool_block(
        "bash", {"command": "ls"}, "out", success, tool_call_id="tc1", **kwargs
    )


def test_failure_marker_only_on_failed_blocks():
    assert 'data-tool-success="false"' in _render(False, collapsed=True)
    assert 'data-tool-success="false"' not in _render(True, collapsed=True)
    # 运行中/未知（success=None）不得算失败
    assert 'data-tool-success="false"' not in _render(None, collapsed=True)


def test_failure_marker_on_all_render_branches():
    """折叠/展开/懒注入/无折叠四个分支都要带标记，漏一个分支就漏统计。"""
    for kwargs in (
        {"collapsed": True},
        {"collapsed": False},
        {"collapsed": True, "lazy_body": True},
        {"collapsed": False, "lazy_body": True},
    ):
        html = _render(False, **kwargs)
        assert 'data-tool-success="false"' in html, f"分支 {kwargs} 丢失败标记"


def test_failure_marker_on_inline_render_mode(monkeypatch):
    """render_mode="inline" 的紧凑单行卡也要带标记。"""
    from plugins.tool_backend.toolkit.registry import ToolRegistry
    from plugins.qt_frontend.widgets.render_helpers import render_tool_block

    monkeypatch.setattr(ToolRegistry.get_instance(), "get_render_mode", lambda _n: "inline")
    html = render_tool_block("read", {"path": "a.py"}, "out", False, tool_call_id="tc1")
    assert 'data-tool-success="false"' in html


def test_markdown_path_propagates_failure():
    """历史/整串 markdown 渲染链（协议文本 → render_tool_block）不得丢标记。"""
    from plugins.qt_frontend.widgets.card_render_core import _render_tool_block_content

    proto = "name: bash\nargs: {}\nresult: oops\nsuccess: False"
    html = _render_tool_block_content(proto, compact=True)
    assert 'data-tool-success="false"' in html


# ── WebEngine 骨架：三段计数逻辑 ───────────────────────────────


def _header_js() -> str:
    src = skeleton_source()
    start = src.index("function _updateToolSectionHeader()")
    end = src.index("自动展开：流式时有新工具且当前折叠", start)
    return src[start:end]


def test_skeleton_counts_three_kinds():
    block = _header_js()
    assert ".think-block" in block and ".think-streaming" in block and ".think-compact" in block
    assert "'.tool-block'" in block
    assert 'data-tool-success="false"' in block
    assert "' 次思考'" in block or "次思考" in block
    assert "次操作" in block
    assert "次失败操作" in block


def test_skeleton_hides_zero_segments():
    block = _header_js()
    # 只有 >0 才 push，最后 join —— 0 值段必须不出现在文本里
    assert re.search(r"if \(thinkN > 0\)", block)
    assert re.search(r"if \(toolN > 0\)", block)
    assert re.search(r"if \(failN > 0\)", block)
    assert "join(' · ')" in block


def test_skeleton_version_bumped():
    src = _src("card_render_core.py")
    idx = src.index("_SKELETON_CACHE_VERSION = ")
    version = int(src[idx:].split("=", 1)[1].strip().split("\n", 1)[0])
    assert version >= 79, f"三段计数上线后骨架版本须 >=79，实际 {version}"


# ── Qt 渲染器：同口径三段计数 ──────────────────────────────────


def test_qt_renderer_counts_three_kinds(qapp):
    from plugins.qt_frontend.widgets.markdown_block_viewer import ToolSectionWidget, _slot_items

    section = ToolSectionWidget()
    blocks = [
        {"type": "think", "content": "t1", "completed": True},
        {"type": "think", "content": "t2", "completed": True},
        {"type": "tool", "name": "bash", "cn_name": "终端", "args_raw": "{}",
         "result": "ok", "success": True, "closed": True},
        {"type": "tool", "name": "bash", "cn_name": "终端", "args_raw": "{}",
         "result": "bad", "success": False, "closed": True},
    ]
    section.reconcile(_slot_items(blocks), streaming=False)
    text = section._separator._extra.text()
    assert text == "2 次思考 · 2 次操作 · 1 次失败操作", text


def test_qt_renderer_hides_zero_segments(qapp):
    from plugins.qt_frontend.widgets.markdown_block_viewer import ToolSectionWidget, _slot_items

    section = ToolSectionWidget()
    section.reconcile(
        _slot_items([
            {"type": "tool", "name": "read", "cn_name": "读取", "args_raw": "{}",
             "result": "ok", "success": True, "closed": True},
        ]),
        streaming=False,
    )
    assert section._separator._extra.text() == "1 次操作"


def test_qt_renderer_empty_hides_pill(qapp):
    from plugins.qt_frontend.widgets.markdown_block_viewer import ToolSectionWidget

    section = ToolSectionWidget()
    section.reconcile([], streaming=False)
    assert section._separator._extra.text() == ""


def test_plain_viewer_creates_section_when_first_activity_arrives(qtbot):
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer, ToolSectionWidget, _DOCK_LOG_MAX

    viewer = MarkdownBlockViewer()
    qtbot.addWidget(viewer)
    viewer.set_markdown("正文先到。")
    viewer._sync_streaming_dock(True)
    assert viewer.findChild(ToolSectionWidget) is None
    viewer.set_markdown("正文先到。\n\n<think>再检查文件</think>")
    section = viewer.findChild(ToolSectionWidget)
    assert section is not None and viewer.layout().indexOf(section) == 0
    assert section._cards_scroll.maximumHeight() == _DOCK_LOG_MAX
    assert not section._collapsed
    viewer.finish_streaming()
    assert section._collapsed
    viewer.set_markdown("只有正文。")
    assert section.isHidden()


def test_first_tool_after_finish_uses_collapsed_section(qtbot):
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer, ToolSectionWidget

    viewer = MarkdownBlockViewer()
    qtbot.addWidget(viewer)
    viewer._sync_streaming_dock(True)
    viewer.finish_streaming()
    assert viewer.findChild(ToolSectionWidget) is None
    viewer.set_markdown("正文\n\n<tool>\nname: read\nresult: ok\n</tool>")
    section = viewer.findChild(ToolSectionWidget)
    assert section is not None and section._collapsed
    assert section._separator._extra.text() == "1 次操作"


def test_native_progress_is_visible_and_retains_reading_position(qtbot):
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer, ToolProgressRow

    viewer = MarkdownBlockViewer()
    qtbot.addWidget(viewer)
    viewer.resize(640, 580)
    viewer.show()
    viewer._sync_streaming_dock(True)
    rows = [
        dict(type="tool_streaming", name="read", tool_call_id=str(i), preview=f"读取 {i}.txt 中",
             completed=False, char_count=12, add_lines=0, del_lines=0)
        for i in range(22)
    ]

    def render(count):
        viewer.set_tool_progress_blocks(rows[:count])
        viewer.set_markdown("<think>检查</think>")

    render(1)
    first = viewer.findChild(ToolProgressRow)
    qtbot.waitUntil(lambda: not first.visibleRegion().isEmpty())
    viewer.update_tool_elapsed({"0": 57})
    assert first.elapsed.isVisible() and first.elapsed.text() == "已运行 57s"
    section = viewer._tool_section
    bar = section._cards_scroll.verticalScrollBar()
    assert bar.maximum() == 0
    render(20)
    qtbot.waitUntil(lambda: bar.maximum() > 50 and bar.value() == bar.maximum())
    bar.setValue(16)
    render(21)
    previous = bar.maximum()
    render(22)
    qtbot.waitUntil(lambda: bar.maximum() > previous)
    assert bar.value() == 16
    section.toggle()
    section.toggle()
    viewer.finish_streaming(keep_dock=True)
    assert first._preview._active
    viewer.finish_streaming()
    assert not first._preview._active
    assert not section._collapsed


def test_native_tool_preview_sweeps_only_while_visible(qtbot, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.markdown_block_viewer import ToolProgressRow

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    block = dict(name="read", preview="sample.txt", char_count=12, completed=False, add_lines=0, del_lines=0)
    row = ToolProgressRow(block)
    qtbot.addWidget(row)
    row.show()
    assert row._name.graphicsEffect() is None
    assert row._name._entry.state() and row._name._entry.duration() >= 227
    assert not row._name._pause.isActive()
    label = row._preview
    assert not label._entry.state() and not row._count._entry.state()
    row.update_content({**block, "preview": "actual-path.txt", "char_count": 50})
    assert row._name._entry.state() and not label._entry.state()
    qtbot.waitUntil(lambda: bool(label._entry.state()))
    assert not row._name._entry.state() and not row._count._entry.state()
    qtbot.waitUntil(lambda: bool(row._count._entry.state()))
    assert not label._entry.state() and row._count.text() == "(50字符)"
    qtbot.waitUntil(lambda: label._sweep.currentTime() > 100)
    row.update_content({**block, "completed": True})
    assert label._sweep.state()
    row.hide()
    assert not label._sweep.state()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    row.show()
    assert not label._pause.isActive() and not label._sweep.state()


def test_collapsed_diff_builds_latest_details_on_first_open(qtbot):
    from plugins.qt_frontend.widgets.markdown_block_viewer import DiffViewWidget, ToolCardWidget, _block_key

    block = dict(type="tool", name="edit", cn_name="编辑", args_raw='{"path":"note.txt"}',
                 result="ok", diff="+first", closed=True, success=True)
    card = ToolCardWidget(block)
    qtbot.addWidget(card)
    updated = dict(block, diff="+second", success=False)
    assert _block_key(block) != _block_key(updated)
    card.update_content(updated)
    assert card.findChild(DiffViewWidget) is None
    card.toggle()
    detail = card.findChild(DiffViewWidget)
    assert detail.toPlainText() == "+second"
    card.toggle()
    card.toggle()
    assert card.findChildren(DiffViewWidget) == [detail]
