# -*- coding: utf-8 -*-
"""侧栏 / 标题栏行尾胶囊（metadata.sidebar_badge）

不变量：
- parse_sidebar_badge 支持文本 / 圆点 / 预设色 / 自定义色，0 与空串视为不显示
- refresh_ui_plugins 把 metadata.sidebar_badge 渲染到行尾胶囊
- 胶囊值变化只改文本，不重建行（签名短路不被徽标击穿）
"""

from unittest.mock import patch

import pytest

from plugins.qt_frontend.contracts.ui_slots import SidebarBadge, parse_sidebar_badge


@pytest.fixture()
def panel(qtbot):
    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
        from plugins.qt_frontend.widgets.tab_panel import TabPanel

        p = TabPanel()
    qtbot.addWidget(p)
    return p


# ---------- 解析 ----------
def test_parse_text_and_hidden_forms():
    """int / str 走文本；0 / 空串 / 缺省一律不显示"""
    assert parse_sidebar_badge({"sidebar_badge": 3}) == SidebarBadge(text="3")
    assert parse_sidebar_badge({"sidebar_badge": "NEW"}).text == "NEW"
    assert parse_sidebar_badge({"sidebar_badge": 0}) is None
    assert parse_sidebar_badge({"sidebar_badge": ""}) is None
    assert parse_sidebar_badge({}) is None
    assert parse_sidebar_badge(None) is None


def test_parse_dot_and_tone():
    """dot=True 只画圆点；未指定色时圆点默认 accent（灰点在浅底看不见）"""
    badge = parse_sidebar_badge({"sidebar_badge": {"dot": True}})
    assert badge is not None and badge.dot is True and badge.tone == "accent"
    badge = parse_sidebar_badge({"sidebar_badge": {"text": "5", "tone": "danger", "tooltip": "有更新"}})
    assert (badge.text, badge.tone, badge.tooltip) == ("5", "danger", "有更新")
    # 非法 tone 回落 muted，不抛
    assert parse_sidebar_badge({"sidebar_badge": {"text": "1", "tone": "bogus"}}).tone == "muted"


def test_parse_custom_colors():
    """color / bg 可覆盖 tone"""
    badge = parse_sidebar_badge({"sidebar_badge": {"dot": True, "bg": "#ff0000"}})
    assert badge.dot is True and badge.bg == "#ff0000"
    badge = parse_sidebar_badge({"sidebar_badge": {"text": "9", "color": "#00ff00", "bg": "#000000"}})
    assert (badge.color, badge.bg) == ("#00ff00", "#000000")


# ---------- 行渲染 ----------
def test_row_badge_text_and_dot(panel):
    """行胶囊：文本 / 圆点 / 移除三态"""
    from plugins.qt_frontend.widgets.tab_panel import UIPluginRow

    row = UIPluginRow("插件市场", None, panel, plugin_name="plugin-marketplace", card_id="plugin-marketplace")
    row.set_badge(SidebarBadge(text="3"))
    assert row._badge_label is not None and row._badge_label.text() == "3"
    row.set_badge(SidebarBadge(dot=True, tone="danger"))
    assert row._badge_label.text() == "" and row._badge_spec.dot is True
    row.set_badge(None)
    assert row._badge_label.isHidden()


def test_refresh_applies_metadata_badge_without_rebuild(panel, fresh_registry):
    """metadata.sidebar_badge → 行胶囊；值变化只改文本，不重建行"""
    fresh_registry.register_sidebar_item(
        "demo",
        "s1",
        "系统项",
        group="system",
        on_click=lambda ctx: None,
        metadata={"sidebar_badge": 7},
    )
    panel.refresh_ui_plugins()
    row = next(r for r in panel._system_plugin_buttons if r._card_id == "s1")
    assert row._badge_spec is not None and row._badge_spec.text == "7"

    fresh_registry.register_sidebar_item(
        "demo",
        "s1",
        "系统项",
        group="system",
        on_click=lambda ctx: None,
        metadata={"sidebar_badge": {"dot": True}},
    )
    panel.refresh_ui_plugins()
    row2 = next(r for r in panel._system_plugin_buttons if r._card_id == "s1")
    assert row2 is row, "胶囊变化不得重建行"
    assert row._badge_spec.dot is True


def test_sidebar_action_uses_latest_registration(panel, fresh_registry, monkeypatch):
    calls = []
    monkeypatch.setattr(panel, "_on_sidebar_item_clicked", lambda info: info.on_click({}))
    for label in ("old", "new"):
        fresh_registry.register_sidebar_item(
            "demo", "s1", "系统项", group="system", on_click=lambda ctx, label=label: calls.append(label)
        )
        panel.refresh_ui_plugins()
    panel._system_plugin_buttons[0].clicked.emit()
    assert calls == ["new"]


def test_reorder_add_remove_preserve_neighbouring_entries(panel, fresh_registry, monkeypatch):
    from PyQt5 import sip
    from PyQt5.QtCore import QCoreApplication, QEvent

    pinned = set()
    monkeypatch.setattr("plugins.qt_frontend.sidebar_entries.get_pinned_plugins", lambda: pinned)
    calls = []
    monkeypatch.setattr(panel, "_on_sidebar_item_clicked", lambda info: calls.append(info.item_id))
    for key in ("a", "b", "c"):
        fresh_registry.register_sidebar_item(key, key, key, group="system", on_click=lambda ctx: None)
    panel.refresh_ui_plugins()
    a, b, c = panel._system_plugin_buttons
    panel.set_collapsed(True)
    pinned.add("c")
    panel.refresh_ui_plugins()
    assert panel._system_plugin_buttons == [c, a, b]
    assert panel._system_plugin_layout.itemAt(1).widget() is panel._plugin_divider
    fresh_registry.register_sidebar_item("b", "b", "改名", group="system", on_click=lambda ctx: None)
    fresh_registry.register_sidebar_item("d", "d", "d", group="system", on_click=lambda ctx: None)
    panel.refresh_ui_plugins()
    assert panel._system_plugin_buttons[:2] == [c, a]
    assert all(row._compact for row in panel._system_plugin_buttons)
    assert next(row for row in panel._system_plugin_buttons if row._card_id == "b")._title == "改名"
    pinned.clear()
    fresh_registry.unload_plugin("a")
    panel.refresh_ui_plugins()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert sip.isdeleted(a)
    assert panel._plugin_divider is None
    assert panel._system_plugin_layout.count() == 3
    c.clicked.emit()
    assert calls == ["c"]


def test_retry_one_unavailable_row_does_not_replace_other_rows(panel, fresh_registry, monkeypatch):
    for key in ("a", "b"):
        fresh_registry.register_sidebar_item(key, key, key, group="system", on_click=lambda ctx: None)
    create = panel._create_plugin_entry

    def temporarily_missing(pm, kind, key, title, plugin_name):
        if key == "b":
            raise RuntimeError("图标尚未就绪")
        return create(pm, kind, key, title, plugin_name)

    with monkeypatch.context() as patch:
        patch.setattr(panel, "_create_plugin_entry", temporarily_missing)
        panel.refresh_ui_plugins()
    (first,) = panel._system_plugin_buttons
    panel.refresh_ui_plugins()
    assert [row._card_id for row in panel._system_plugin_buttons] == ["a", "b"]
    assert panel._system_plugin_buttons[0] is first
