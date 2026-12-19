# -*- coding: utf-8 -*-
"""活动会话条 × 真实 TabPanel（offscreen）冒烟：API 对齐验证。

活动条控制器调用的是 TabPanel 的真实 add_tab / update_tab_* / remove_tab /
set_active_index；本文件确保这些调用在真实控件上生效（不只是替身）。
"""
from __future__ import annotations

from app.core.conversation.activity import ActivityRow, ActivityState
from app.widgets.activity_strip import ActivityStrip


def _row(sid: str, state: ActivityState, title: str = "会话") -> ActivityRow:
    return ActivityRow(session_id=sid, state=state, title=title)


def test_strip_drives_real_tab_panel(qapp):
    from app.widgets.tab_panel import TabPanel

    panel = TabPanel()
    activated: list[str] = []
    strip = ActivityStrip(panel, on_activate=activated.append)

    strip.apply("s1", _row("s1", ActivityState.RUNNING, "语音入口"))
    assert len(panel._items) == 1
    assert panel._items[0]._title == "语音入口"
    assert panel._items[0]._streaming is True

    strip.apply("s1", _row("s1", ActivityState.WAITING_ANSWER, "语音入口"))
    assert panel._items[0]._question is True
    assert panel._items[0]._streaming is False

    strip.apply("s1", _row("s1", ActivityState.ERROR, "语音入口"))
    assert panel._items[0]._stream_error is True

    assert strip.activate_index(0) == "s1"
    assert activated == ["s1"]

    strip.apply("s1", None)
    assert len(panel._items) == 0
