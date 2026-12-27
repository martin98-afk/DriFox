# -*- coding: utf-8 -*-
"""活动会话条 × 真实 TabPanel（offscreen）冒烟：API 对齐验证。

活动条控制器调用的是 TabPanel 的真实 add_tab / update_tab_* / remove_tab /
set_active_index；本文件确保这些调用在真实控件上生效（不只是替身）。
"""
from __future__ import annotations

from plugins.conversation_engine.core.conversation.activity import ActivityRow, ActivityState
from plugins.qt_frontend.widgets.activity_strip import ActivityStrip


def _row(sid: str, state: ActivityState, title: str = "会话") -> ActivityRow:
    return ActivityRow(session_id=sid, state=state, title=title)


def test_strip_drives_real_tab_panel(qapp):
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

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


def test_hover_payload_project_follows_activity_row(qapp, monkeypatch):
    """单窗口多会话：hover 项目名按活动条会话读 row.project，不按窗口下标取。

    单窗口化后 panel._items（活动会话）与 host._windows（唯一视图，len=1）
    不再一一对应；旧口径 windows[idx] 在 idx≥1 时越界取空 → 全部回退
    「未归属项目」。
    """
    from types import SimpleNamespace

    from plugins.conversation_engine.core.conversation import service as service_mod
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    strip = ActivityStrip(panel)
    win = SimpleNamespace(_current_project="窗口当前项目", _current_workdir={})
    host = SimpleNamespace(_activity_strip=strip, _windows=[win], get_current_window=lambda: win)
    monkeypatch.setattr(panel, "_resolve_tab_host", lambda: host)
    rows = {
        "s1": SimpleNamespace(project="DriFox"),
        "s2": SimpleNamespace(project="DriFox-Servo"),
    }
    monkeypatch.setattr(
        service_mod.ConversationService,
        "get_instance",
        classmethod(lambda cls: SimpleNamespace(activity=lambda sid: rows.get(sid))),
    )

    strip.apply("s1", _row("s1", ActivityState.RUNNING, "一号"))
    strip.apply("s2", _row("s2", ActivityState.WAITING_ANSWER, "二号"))

    assert [item._hover_payload()["project"] for item in panel._items] == [
        "DriFox",
        "DriFox-Servo",
    ]


def test_real_panel_background_finish_keeps_unread_ring_until_read(qapp):
    """后台流式结束：行不消失、项目 icon 未读蓝环；切到该会话（已读）才移除。"""
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    strip = ActivityStrip(panel)
    strip.set_active_session("current")
    row = ActivityRow(
        session_id="s1", state=ActivityState.RUNNING, title="后台对话", project="DriFox"
    )
    strip.apply("s1", row)
    strip.apply("s1", None)

    assert len(panel._items) == 1
    item = panel._items[0]
    assert item._unread is True
    assert item._ring_spec()[0] == "unread"
    assert item._icon_widget._ring_state == "unread"
    assert panel._unread_count == 1

    # 真实绘制：项目 icon 外环确有蓝色像素（不是只有状态字段）
    img = item._icon_widget.grab().toImage()
    blue_px = 0
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if c.alpha() > 0 and c.blue() > c.red() + 20 and c.blue() > c.green() + 20:
                blue_px += 1
    assert blue_px > 0, "未读环必须画出蓝色像素"

    strip.set_active_session("s1")
    assert len(panel._items) == 0
    assert panel._unread_count == 0
