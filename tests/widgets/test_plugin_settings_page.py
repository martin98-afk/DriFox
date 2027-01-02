# -*- coding: utf-8 -*-
"""插件设置主从页（QApplication 离屏）：列表来源、排序、筛选、搜索、详情三页签。

回归背景（2026-11-07）：插件设置页原来只列「注册了设置卡的插件」，没有
config_schema 的插件（本机 46 个插件里的 39 个）在设置里完全不可见，用户
搜不到、也看不到它们的权限与关于信息。本页数据源改为 PluginManager 全量清单。
"""

from pathlib import Path

import pytest

pytest.importorskip("PyQt5")

from PyQt5.QtWidgets import QApplication, QWidget

from plugins.extension_host.contracts.plugin_config import parse_config_schema
from plugins.extension_host.managers.plugin_manager import PluginInfo
from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
from plugins.qt_frontend.widgets.cards.settings import plugin_settings_page as page_mod


class _FakePM:
    """设置页与其主题加载器共用的插件管理器替身。"""

    def __init__(self, plugins, enabled):
        self._plugins = plugins
        self._enabled = set(enabled)

    def is_initialized(self) -> bool:
        return True

    def runtime_snapshots(self, plugins):
        snapshot = getattr(self, "runtime_snapshot", lambda name: None)
        return {p.name: snapshot(p.name) for p in plugins}

    def get_theme_paths(self):
        return [Path(__file__).resolve().parents[2] / "plugins/system-themes/themes"]

    def list_plugins(self):
        return list(self._plugins)

    def get_plugin(self, name: str):
        return next((plugin for plugin in self._plugins if plugin.name == name), None)

    def is_enabled(self, name: str) -> bool:
        return name in self._enabled


def _info(tmp_path: Path, name: str, **manifest) -> PluginInfo:
    base = {"name": name, "version": "1.0.0", "description": f"{name} 描述"}
    base.update(manifest)
    return PluginInfo(name=name, manifest=base, path=tmp_path / name, plugin_type="user")


@pytest.fixture()
def env(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    reg = PluginConfigRegistry.get_instance()
    reg.register(
        parse_config_schema(
            "voice-reply",
            {
                "title": "语音播报配置",
                "fields": [
                    {"key": "api_key", "label": "在线 Key", "type": "password", "required": True},
                    {"key": "engine", "label": "引擎", "type": "text", "default": "edge", "description": "合成语音使用的引擎"},
                ],
            },
        )
    )
    reg.register(
        parse_config_schema(
            "git-panel",
            {
                "title": "Git 提交描述生成",
                "fields": [{"key": "prompt", "label": "提示词", "type": "textarea", "default": "写清楚"}],
            },
        )
    )
    plugins = [
        _info(tmp_path, "browser", capabilities=["ui.notify", "model.config"], components={"ui": True, "mcp": True}),
        _info(tmp_path, "git-panel", components={"skills": True}),
        _info(tmp_path, "voice-reply", capabilities=["model.config"], components={"tools": True}),
    ]
    fake = _FakePM(plugins, enabled={"browser", "git-panel"})
    monkeypatch.setattr(
        "plugins.extension_host.managers.plugin_manager.PluginManager.get_instance",
        classmethod(lambda cls: fake),
    )
    yield fake
    reg.unregister_plugin("voice-reply")
    reg.unregister_plugin("git-panel")


def _pump(app, times: int = 8) -> None:
    for _ in range(times):
        app.processEvents()


def test_live_migration_preserves_existing_widgets_and_rolls_back(env, qapp):
    from drifox_zero.loaders.live_source import ReloadTransaction

    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    page._search.setText("git")
    detail = page._detail
    row = page._sidebar_layout.takeAt(0).layout()
    row.removeWidget(page._search)
    page._monitor_button.setParent(None)
    page._sidebar_layout.insertWidget(0, page._search)
    del page._monitor_button, page._monitor
    body = page._settings_body
    page.layout().removeWidget(body)
    page._panes = page_mod.QHBoxLayout()
    page._panes.addWidget(page._sidebar)
    page._panes.addWidget(page._detail_frame, 1)
    page.layout().addLayout(page._panes, 1)
    del page._settings_body
    with ReloadTransaction() as undo:
        page.refresh_live(undo=undo)
        assert page._monitor_button.text() == "运行监控"
    assert not hasattr(page, "_monitor_button")
    assert page._sidebar_layout.itemAt(0).widget() is page._search
    assert page.layout().itemAt(0).layout() is page._panes
    with ReloadTransaction() as undo:
        page.refresh_live(undo=undo)
        page.refresh_live(undo=undo)
        undo.commit()
    assert page._detail is detail and page._search.text() == "git"
    # 迁移不应对侧栏或详情设置卡换父对象，监控页返回后还原列表状态。
    assert page._panes.parentWidget() is page and page._settings_body is None
    assert page._sidebar.parentWidget() is page and page._detail_frame.parentWidget() is page
    page.show()
    page._open_monitor()
    assert page._monitor.isVisible() and not page._detail_frame.isVisible()
    assert not page.list_hidden() and not page._sidebar.isVisible()
    page.set_list_visible(False)
    page._close_monitor()
    assert page.list_hidden() and page._detail_frame.isVisible()
    page.set_list_visible(True)
    page._open_monitor()
    page._close_monitor()
    assert page._sidebar.isVisible() and page._detail is detail and page._search.text() == "git"
    assert page._sidebar_layout.itemAt(0).layout().count() == 2
    page.deleteLater()


def test_lists_all_plugins_including_without_schema(env, qapp):
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    names = [e.info.name for e in page._entries]
    assert set(names) == {"browser", "git-panel", "voice-reply"}
    # 无 config_schema 的 browser 也在列表里
    assert any(e.info.name == "browser" and not e.has_schema for e in page._entries)
    assert len(page._rows) == 3


def test_pending_required_sorts_first(env, qapp):
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    assert page._entries[0].info.name == "voice-reply"
    assert page._entries[0].state == "missing"
    assert page._entries[0].missing == ["在线 Key"]


def test_search_by_plugin_name_and_field_label(env, qapp):
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    page._search.setText("在线 Key")
    page._apply_filter()
    _pump(qapp)
    visible = [r._entry.info.name for r in page._rows if not r.isHidden()]
    assert visible == ["voice-reply"]
    # 默认筛选只看「有配置」，搜无配置插件前先切到「全部」
    page._status_combo.setCurrentIndex(page._status_combo.findData("all"))
    page._search.setText("browser")
    page._apply_filter()
    visible = [r._entry.info.name for r in page._rows if not r.isHidden()]
    assert visible == ["browser"]


def test_hidden_plugin_match_can_be_revealed_without_retyping(env, qtbot):
    page = page_mod.PluginSettingsPage()
    qtbot.addWidget(page)
    page.reload(force=True)
    page._search.setText("语音 Key")
    page._apply_filter()
    assert page.selected_plugin() == "voice-reply"
    page._type_combo.setCurrentIndex(page._type_keys.index("tools"))
    page._search.setText("browser")
    page._apply_filter()
    assert not page._visible_names and "1 个" in page._empty_text.text()
    assert page._reset.text() == "显示匹配的插件"
    assert page._result_count.text() == "显示 0 / 1 个匹配项"
    page._reset.click()
    assert page._search.text() == "browser"
    assert page._filter == "all" and page._type_filter is None
    assert page._visible_names == {"browser"} and page.selected_plugin() == "browser"
    assert not page._search_timer.isActive()


def test_runtime_filter_retry_and_reopen(env, qapp, monkeypatch):
    from types import SimpleNamespace

    browser = env._plugins[0]
    status = {
        "enabled": True,
        "state": "degraded",
        "components": {"ui": "retained", "mcp": "active"},
        "issues": {"ui": "ValueError"},
        "reason": "",
    }
    calls = []

    def retry(name):
        calls.append(name)
        status.update(state="active", components={"ui": "active", "mcp": "active"}, issues={})

    monkeypatch.setattr(env, "runtime_snapshot", lambda n: status.copy() if n == browser.name else None, raising=False)
    monkeypatch.setattr("plugins.qt_frontend.dependencies.ui_control", SimpleNamespace(retry_plugin=retry))
    page = page_mod.PluginSettingsPage()
    page.reload()
    _pump(qapp)
    combo = page._status_combo
    combo.setCurrentIndex(combo.findData("runtime"))
    assert combo.currentText() == "运行异常 1"
    assert page.selected_plugin() == browser.name
    assert "已启用" in page._detail._meta.text() and "降级" in page._detail._meta.text()
    about = page._detail._pages["about"].widget()
    text = " ".join(w.text() for w in about.findChildren(page_mod.QLabel))
    assert "旧版" in text and "ValueError" in text
    button = next(b for b in about.findChildren(page_mod.PushButton) if b.text() == "重试加载")
    button.click()
    _pump(qapp)
    assert calls == [browser.name] and combo.currentText() == "运行异常 0"
    page.select_plugin(browser.name)
    _pump(qapp)
    assert "已加载" in page._detail._meta.text() and "降级" not in page._detail._meta.text()


def test_blocked_plugin_reason_visible_and_searchable_without_switching_tabs(env, qapp, monkeypatch):
    reason = "依赖冲突。本插件需要 idna 3.19，bili-scroll 需要 idna 3.20。"
    env._plugins[1].deps_conflict_reason = reason
    status = {"enabled": True, "state": "blocked", "components": {}, "issues": {}, "reason": reason}
    monkeypatch.setattr(env, "runtime_snapshot", lambda n: status if n == "git-panel" else None, raising=False)
    page = page_mod.PluginSettingsPage()
    page.reload()
    _pump(qapp)
    page._search.setText("依赖冲突 idna")
    page._apply_filter()
    assert page.selected_plugin() == "git-panel"
    detail = page._detail
    assert detail._stack.currentWidget() == detail._pages["config"]
    assert not detail._blocked.isHidden() and reason in detail._blocked.text()
    assert "检查" in detail._blocked.text()
    page.select_plugin("voice-reply")
    assert detail._blocked.isHidden() and not detail._blocked.text()


def test_filter_pending(env, qapp):
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    page._status_combo.setCurrentIndex(page._status_combo.findData("todo"))
    visible = [r._entry.info.name for r in page._rows if not r.isHidden()]
    assert visible == ["voice-reply"]


def test_optional_empty_settings_are_not_missing_and_status_words_are_searchable(env, qtbot, monkeypatch):
    from plugins.extension_host.services import settings_ui

    original = settings_ui._status

    def status(name, schema):
        return ("unconfigured", []) if name == "git-panel" else original(name, schema)

    monkeypatch.setattr(settings_ui, "_status", status)
    page = page_mod.PluginSettingsPage()
    qtbot.addWidget(page)
    page.resize(980, 600)
    page.show()
    page.reload(force=True)
    qtbot.waitUntil(lambda: len(page._rows) == 3)
    rows = {r._entry.info.name: r for r in page._rows}
    normal, missing = rows["git-panel"], rows["voice-reply"]
    assert normal._dot.isHidden() and missing._dot.isVisible()
    assert "待配置" not in normal.toolTip() and "在线 Key" in missing.toolTip()
    assert normal._icon.x() == missing._icon.x()
    assert page._status_combo.itemText(page._status_combo.findData("todo")) == "待配置 1"
    for query, plugin in [("待配置", "voice-reply"), ("未填写", "git-panel")]:
        page._search.setText(query)
        page._apply_filter()
        assert page._visible_names == {plugin}
    normal._entry.runtime = {"state": "blocked", "reason": "缺少运行时"}
    normal.update_entry("unconfigured", [])
    page._search.setText("运行异常")
    page._apply_filter()
    assert page._visible_names == {"git-panel"}
    assert normal._dot.isVisible() and "已拦截" in normal.toolTip()


def test_filter_model_users(env, qapp):
    """「涉及模型」档按 manifest capabilities 推断：只认模型取用能力，读元数据不算"""
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    # voice-reply 声明 model.config 且有配置；browser 也声明了 model.config 但无 config_schema，
    # 必须被排除（否则筛出一堆点进去没东西可配的插件）
    assert {e.info.name: (e.uses_model, e.has_config) for e in page._entries} == {
        "browser": (True, False),
        "git-panel": (False, True),
        "voice-reply": (True, True),
    }
    page._status_combo.setCurrentIndex(page._status_combo.findData("model"))
    visible = [r._entry.info.name for r in page._rows if not r.isHidden()]
    assert visible == ["voice-reply"]
    assert page._status_combo.currentText() == "涉及模型 1"


def test_filter_keeps_detail_in_results_and_recovers_from_empty(env, qapp):
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    page.reload(force=True)
    _pump(qapp)
    assert len(page._rows) == len(page._entries)
    page._search.setText("提示词")
    page._apply_filter()
    assert page._current == "git-panel"
    page._search.setText("没有这个字段")
    page._apply_filter()
    assert page._current is None
    assert page._detail.isHidden()
    page._reset.click()
    assert page._current == "voice-reply"
    assert all(not row.isHidden() for row in page._rows)


def test_required_field_save_updates_hint_and_pending_results(env, qapp):
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    page._status_combo.setCurrentIndex(page._status_combo.findData("todo"))
    field = page._detail._form._rows["api_key"]
    field.setText("test-value")
    field.editingFinished.emit()
    _pump(qapp)
    assert page._detail._missing_hint.isHidden()
    assert page._status_combo.currentText() == "待配置 0"
    assert page._current is None
    page.reload(force=True)
    page._status_combo.setCurrentIndex(page._status_combo.findData("configured"))
    page._select("voice-reply")
    assert page._detail._form._rows["api_key"].text() == "test-value"


def test_schema_change_refreshes_without_force(env, qapp):
    """热重载改了 config_schema 字段：非 force reload 也必须重建详情表单

    回归背景（2026-12-08）：签名只含 (name, enabled, state, 组件数, uses_model)，
    热重载只加配置字段时签名不变 → 打开设置走非 force reload 被判定「无变化」
    → 详情页停在旧表单。
    """
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    assert page._current == "voice-reply"
    assert "engine" in page._detail._form._rows
    PluginConfigRegistry.get_instance().register(
        parse_config_schema(
            "voice-reply",
            {
                "title": "语音播报配置",
                "fields": [
                    {"key": "api_key", "label": "在线 Key", "type": "password", "required": True},
                    {"key": "engine", "label": "引擎", "type": "text", "default": "edge"},
                    {"key": "speed", "label": "语速", "type": "number", "default": 1},
                ],
            },
        )
    )
    page.reload(force=False)
    _pump(qapp)
    assert "speed" in page._detail._form._rows


def test_custom_card_class_change_refreshes_without_force(env, qapp, fresh_ui_registry):
    """热重载换了自定义设置卡类：非 force reload 也要重建详情页（旧类实例不残留）"""

    class _CardV1(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)

    class _CardV2(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)

    fresh_ui_registry.register_settings_card("browser", "browser-config", "浏览器自定义配置", _CardV1)
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    page._select("browser", force=True)
    _pump(qapp)
    assert page._detail._pages["config"].widget().findChild(_CardV1) is not None
    fresh_ui_registry.register_settings_card("browser", "browser-config", "浏览器自定义配置", _CardV2)
    page.reload(force=False)
    _pump(qapp)
    assert page._detail._pages["config"].widget().findChild(_CardV2) is not None


def test_plugin_panes_fill_settings_and_scroll_independently(env, qapp, qtbot, monkeypatch):
    from PyQt5.QtCore import QPoint, QPointF, Qt
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QScrollArea

    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: False))
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1100, 510)
    card.show()
    card._set_active_page("plugins")
    page = card.pluginSettingsPage
    _pump(qapp)
    listing = page._list_area
    detail = page._detail.current_scroll()
    for area in (listing, detail):
        area.widget().setMinimumHeight(1200)

    def wheel_down(area):
        viewport = area.viewport()
        pos = viewport.rect().center()
        event = QWheelEvent(
            QPointF(pos), QPointF(viewport.mapToGlobal(pos)), QPoint(), QPoint(0, -120),
            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
        )
        QApplication.sendEvent(viewport, event)

    for width, height in ((1100, 510), (1100, 310), (640, 510), (1100, 700)):
        card.resize(width, height)
        _pump(qapp)
        # 缩放后页面上下边缘都要落在设置卡视口内，滚到底也不能推走标题。
        viewport = card.scroll_area.viewport()
        assert viewport.rect().contains(page.mapTo(viewport, page.rect().topLeft()))
        assert viewport.rect().contains(page.mapTo(viewport, page.rect().bottomRight()))
        assert page.size() == card._pages_stack.contentsRect().size()
        ancestor = page.parentWidget()
        while ancestor is not None:
            if isinstance(ancestor, QScrollArea):
                assert ancestor.verticalScrollBar().maximum() == 0
            ancestor = ancestor.parentWidget()

        left = listing.verticalScrollBar()
        right = detail.verticalScrollBar()
        left.setValue(0)
        right.setValue(0)
        title_pos = card._page_title.mapTo(card, QPoint())
        wheel_down(listing)
        assert left.value() > 0 and right.value() == 0
        left_pos = left.value()
        wheel_down(detail)
        assert right.value() > 0 and left.value() == left_pos
        for area in (listing, detail):
            area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
            wheel_down(area)
        assert card._page_title.mapTo(card, QPoint()) == title_pos


def test_settings_search_opens_matching_page(env, qapp):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    for query, target in (
        ("界面字体", "appearance"),
        ("对话字体", "appearance"),
        ("回车", "common"),
        ("发送", "common"),
        ("ENTER 排队", "common"),
        ("消息队列", "common"),
        ("缓存", "provider"),
        ("刷新 模型缓存", "provider"),
    ):
        card._nav_search.setText(query)
        assert not card._nav_buttons[target].isHidden(), query
    card._nav_search.setText("提示音")
    assert [key for key, btn in card._nav_buttons.items() if not btn.isHidden()] == ["common"]
    card._nav_search.returnPressed.emit()
    assert card._current_tab == "common"
    assert card._page_title.text() == "通用"
    card._refresh_appearance_from_config()
    for key in ("provider", "common"):
        card._set_active_page(key)
        qapp.processEvents()
        for tab in ("provider", "common"):
            button = card._nav_buttons[tab]
            button.ensurePolished()
            assert button.font().bold() == (tab == key)
    card._nav_search.setText("不存在的设置")
    assert not card._nav_empty.isHidden()
    card._nav_search.clear()
    assert not card._nav_buttons["plugins"].isHidden()


@pytest.mark.parametrize("by_keyboard", [True, False])
def test_settings_search_routes_to_matching_plugin(env, qtbot, fresh_ui_registry, by_keyboard):
    from PyQt5.QtCore import Qt

    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    fresh_ui_registry.register_settings_card("browser", "browser-config", "浏览器自定义配置", QWidget)
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card._nav_search.setText("浏览器 自定义")
    assert card.pluginSettingsPage is None
    if by_keyboard:
        qtbot.keyClick(card._nav_search, Qt.Key_Return)
    else:
        card._nav_buttons["plugins"].click()
    assert card.showing_plugin_settings("browser")
    assert card._nav_frame.isHidden()
    assert card.__dict__.get("_nav_anim") is None


@pytest.mark.parametrize(
    ("query", "expected"), [("语音 Key", "voice-reply"), ("git-panel", "git-panel"), ("browser", "browser")]
)
def test_settings_search_finds_plugin_names_and_fields(env, qtbot, query, expected):
    from PyQt5.QtCore import Qt

    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card._nav_search.setText(query)
    assert card.pluginSettingsPage is None
    assert card._nav_match == "plugins"
    qtbot.keyClick(card._nav_search, Qt.Key_Return)
    assert card.showing_plugin_settings(expected)


def test_settings_search_uses_public_plugin_keywords_in_both_lists(env, qtbot):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    for plugin in env.list_plugins():
        if plugin.name in {"browser", "git-panel"}:
            plugin.manifest["keywords"] = ["团队协作", "页面助手" if plugin.name == "browser" else "项目助手"]
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card._nav_search.setText("页面助手")
    assert card._nav_plugin_matches == {"browser"}
    card._nav_search.setText("团队协作")
    assert card._nav_plugin_matches == {"browser", "git-panel"}
    card._nav_buttons["plugins"].click()
    assert card.pluginSettingsPage._visible_names == {"browser", "git-panel"}


def test_settings_search_reuses_fields_until_reload(env, qtbot, fresh_ui_registry, monkeypatch):
    from plugins.extension_host.contracts.plugin_config import PluginConfigSchema
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    registry = PluginConfigRegistry.get_instance()
    reads = []
    fields = PluginConfigSchema.form_fields.fget

    def counted(schema):
        reads.append(schema.plugin_name)
        return fields(schema)

    monkeypatch.setattr(PluginConfigSchema, "form_fields", property(counted))
    for query in ("引", "引擎", "语音 引擎"):
        card._nav_search.setText(query)
        assert card._nav_plugin_matches == {"voice-reply"}
    assert reads.count("voice-reply") == 1
    assert card.pluginSettingsPage is None

    registry.register(
        parse_config_schema(
            "voice-reply",
            {
                "title": "音频",
                "fields": [{"key": "speed", "label": "朗读速度", "type": "number"}],
            },
        )
    )
    fresh_ui_registry.register_settings_card("browser", "new", "页面录制", QWidget)
    card.rebuild_plugin_cards()
    assert not card._nav_plugin_matches
    card._nav_search.setText("朗读速度")
    assert card._nav_plugin_matches == {"voice-reply"}
    card._nav_search.setText("页面录制")
    assert card._nav_plugin_matches == {"browser"}
    assert reads.count("voice-reply") == 2
    assert card.pluginSettingsPage is None


def test_settings_search_transfers_ambiguous_plugin_query(env, qtbot, fresh_ui_registry):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    for plugin in ("browser", "git-panel"):
        fresh_ui_registry.register_settings_card(plugin, plugin + "-config", "批量导出", QWidget)
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card._nav_search.setText("批量导出")
    assert card.pluginSettingsPage is None
    card._nav_buttons["plugins"].click()
    page = card.pluginSettingsPage
    assert page._search.text() == "批量导出"
    assert page._visible_names == {"browser", "git-panel"}


def test_hide_during_plugin_navigation_finishes_layout(env, qtbot, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.show()
    card._set_active_page("plugins")
    anim = card._nav_anim
    assert anim.state() == anim.Running
    card.hide()
    assert anim.state() == anim.Stopped
    assert card._nav_frame.isHidden()
    assert card._nav_frame.maximumWidth() == card._nav_full_width
    card.show()
    card._exit_fullwidth_mode()
    qtbot.waitUntil(lambda: anim.state() == anim.Stopped)
    assert card._nav_frame.isVisible() and card._nav_frame.width() == card._nav_full_width


def test_type_combo_filters_by_component(env, qapp):
    """类型下拉按组件能力过滤，并与状态 chips 叠加（AND）；「已停用」档已移除"""
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    assert page._status_combo.findData("off") == -1
    # 档位只列清单实际出现的组件，按 COMPONENT_ORDER 排列：skills < mcp < ui < tools
    assert page._type_keys == [None, "skills", "mcp", "ui", "tools"]
    # 选「工具」→ 只剩 voice-reply（默认「有配置」chip 下三者都有配置）
    page._type_combo.setCurrentIndex(page._type_keys.index("tools"))
    visible = [r._entry.info.name for r in page._rows if not r.isHidden()]
    assert visible == ["voice-reply"]
    # 切「全部」chip + 「界面扩展」→ 无配置的 browser 也能被类型筛出
    page._status_combo.setCurrentIndex(page._status_combo.findData("all"))
    page._type_combo.setCurrentIndex(page._type_keys.index("ui"))
    visible = [r._entry.info.name for r in page._rows if not r.isHidden()]
    assert visible == ["browser"]
    # 回「全部类型」恢复全量
    page._type_combo.setCurrentIndex(0)
    visible = {r._entry.info.name for r in page._rows if not r.isHidden()}
    assert visible == {"browser", "git-panel", "voice-reply"}


def test_detail_shows_config_form_for_schema_plugin(env, qapp):
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    page._select("voice-reply", force=True)
    _pump(qapp)
    detail = page._detail
    assert detail._form is not None
    assert detail._form._rows["api_key"] is not None
    # 必填缺失在配置页顶部提示
    from plugins.qt_frontend.qt import CaptionLabel

    texts = [w.text() for w in detail._pages["config"].widget().findChildren(CaptionLabel)]
    assert any("在线 Key" in t for t in texts)


def test_permission_summary_distinguishes_service_group_and_unknown():
    level, summary = page_mod._permission_description("service.demo:query")
    assert level == "high" and "demo" in summary
    assert page_mod._permission_description("not.registered")[0] == "unknown"
    assert page_mod._permission_description("no_such_group.*")[0] == "unknown"
    assert page_mod._permission_description("*")[0] == "high"


def test_detail_without_schema_has_permissions_and_about(env, qapp):
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    page._select("browser", force=True)
    _pump(qapp)
    detail = page._detail
    assert detail._form is None  # 无 schema 不建表单
    config_body = detail._pages["config"].widget()
    assert config_body is not None
    perms_body = detail._pages["perms"].widget()
    assert perms_body is not None
    about_body = detail._pages["about"].widget()
    assert about_body is not None
    # 权限页渲染能力 id（browser 声明 ui.notify）
    labels = perms_body.findChildren(page_mod.CaptionLabel, "permCap")
    assert "ui.notify" in [w.text() for w in labels]
    descriptions = perms_body.findChildren(page_mod.BodyLabel, "permSummary")
    assert any(w.text() == "在应用内显示通知" and w.toolTip() for w in descriptions)


@pytest.fixture()
def fresh_ui_registry(monkeypatch):
    """每用例独立 UIPluginRegistry（防单例状态污染）"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    reg = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", reg)
    monkeypatch.setattr(UIPluginRegistry, "get_instance", classmethod(lambda cls: reg))
    return reg


def test_detail_renders_plugin_custom_settings_card(env, qapp, fresh_ui_registry, tmp_path):
    """插件自带设置卡（register_settings_card 非自动卡）在详情页配置 tab 实例化

    回归：git-panel / voice-reply 这类插件用自定义卡覆盖自动表单；插件页改主从后
    必须继续渲染它们，否则自定义配置入口丢失。
    """
    built = {}

    class _CustomCard(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            built["parent"] = parent

    fresh_ui_registry.register_settings_card("browser", "browser-config", "浏览器自定义配置", _CustomCard)
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    entry = next(e for e in page._entries if e.info.name == "browser")
    assert [c.card_id for c in entry.custom_cards] == ["browser-config"]

    page._select("browser", force=True)
    _pump(qapp)
    assert "parent" in built  # widget_class 被实例化
    config_body = page._detail._pages["config"].widget()
    assert config_body.findChild(_CustomCard) is not None


def test_open_custom_settings_pages_follow_theme_without_losing_input(env, qtbot, fresh_ui_registry, monkeypatch):
    from importlib import import_module

    from PyQt5.QtWidgets import QLineEdit

    from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    class SettingsEditor(QLineEdit):
        def refresh_style(self):
            self.setStyleSheet(f"color: {page_mod.Colors.TEXT_PRIMARY};")

    gateway = import_module("plugins.system-im.ui.settings_card").ImGatewaySettingsCard
    fresh_ui_registry.register_settings_tab("browser", "editor", "编辑器", SettingsEditor)
    fresh_ui_registry.register_settings_card("browser", "gateway", "网关", gateway)
    settings = LLMSettingsCard()
    qtbot.addWidget(settings)
    settings.show()
    settings._set_active_page("tab:browser:editor")
    editor = settings._plugin_tab_pages["tab:browser:editor"]
    editor.setText("正在编辑")

    settings._set_active_page("plugins")
    page = settings.pluginSettingsPage
    page._select("browser")
    card = page._detail.findChild(gateway)
    assert card is not None and card.isVisible()
    monkeypatch.setattr(page_mod.Colors, "refresh", lambda: None)
    monkeypatch.setattr(page_mod.Colors, "TEXT_MUTED", "#234567")
    monkeypatch.setattr(page_mod.Colors, "TEXT_PRIMARY", "#123456")
    monkeypatch.setattr(ThemeRefreshCoordinator, "get_appearance_epoch", lambda: 91234)
    settings.refresh_style()
    assert "#234567" in card._empty_label.styleSheet()
    assert page._current == "browser"
    settings._set_active_page("tab:browser:editor")
    assert "#123456" in editor.styleSheet()
    assert editor.text() == "正在编辑"


def test_detail_shows_system_card_frame_custom_card(env, qapp, fresh_ui_registry):
    """SystemCardFrame 派生卡在详情页必须可见。

    ``BaseSettingsCard`` 构造时 ``setVisible(False)``（平时由 CardManager 管
    显隐），详情页内嵌没有 CardManager；宿主不显式 show 就会整页空白
    （system-im 设置卡实测踩到）。
    """
    from plugins.qt_frontend.widgets.cards.settings.base_settings_card import BaseSettingsCard

    class _FrameCard(BaseSettingsCard):
        def __init__(self, parent=None):
            super().__init__("测试卡", "", parent=parent)
            self.set_height_mode("content")

    fresh_ui_registry.register_settings_card("browser", "browser-frame-card", "自定义卡", _FrameCard)
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    page._select("browser", force=True)
    _pump(qapp)
    config_body = page._detail._pages["config"].widget()
    card = config_body.findChild(_FrameCard)
    assert card is not None
    assert not card.isHidden(), "SystemCardFrame 派生卡在详情页被显式隐藏 → 配置页空白"


def test_auto_config_card_not_rendered_twice(env, qapp, fresh_ui_registry):
    """config_schema 自动卡（metadata.auto_config_card）不进 custom_cards

    自动卡由 PluginConfigForm 渲染；若也当自定义卡实例化，会出现两份同样的配置面。
    """
    from plugins.qt_frontend.widgets.cards.settings.plugin_config_card import make_card_class

    fresh_ui_registry.register_settings_card(
        "voice-reply",
        "voice-reply-config",
        "语音播报配置",
        make_card_class("voice-reply"),
        metadata={"auto_config_card": True},
    )
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    entry = next(e for e in page._entries if e.info.name == "voice-reply")
    assert entry.custom_cards == []
    assert entry.has_schema is True


def test_segments_follow_plugin_capabilities(env, qapp, tmp_path):
    """页签按实际能力出现：无配置无权限只留关于；无配置有权限不留配置页"""
    env._plugins.append(_info(tmp_path, "plain-plugin"))  # 无 schema、无 capabilities
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)

    page._select("plain-plugin", force=True)
    _pump(qapp)
    assert set(page._detail._seg.items.keys()) == {"about"}

    page._select("git-panel", force=True)  # 有 config_schema、无 capabilities
    _pump(qapp)
    assert set(page._detail._seg.items.keys()) == {"config", "about"}

    page._select("browser", force=True)  # 无 config_schema、有 capabilities
    _pump(qapp)
    assert set(page._detail._seg.items.keys()) == {"perms", "about"}

    page._select("voice-reply", force=True)  # 有 config_schema、有 capabilities
    _pump(qapp)
    assert set(page._detail._seg.items.keys()) == {"config", "perms", "about"}


def test_row_and_detail_font_scaled(env, qapp):
    """列表名与详情标题在全局字号基础上有层级偏移（样式表生效，未被异常吞掉）"""
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    row = page._rows[0]
    assert "font-size" in row._name.styleSheet()
    page._select("voice-reply", force=True)
    _pump(qapp)
    assert "font-size" in page._detail._title.styleSheet()
    assert "font-size" in page._detail._meta.styleSheet()


def test_about_page_sections(env, qapp):
    """关于页按分组组织：描述独立成段 + 四组标题 + 目录可复制按钮"""
    from plugins.qt_frontend.qt import PushButton

    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    page._select("browser", force=True)
    _pump(qapp)
    about = page._detail._pages["about"].widget()
    titles = [w.text() for w in about.findChildren(page_mod._SectionTitle)]
    assert titles == ["基本信息", "兼容性", "本地位置"]
    buttons = [b.text() for b in about.findChildren(PushButton)]
    assert "复制路径" in buttons and "打开插件目录" in buttons


def test_theme_colors_applied(env, qapp):
    """页面文字颜色走主题色（qfluentwidgets 默认黑白不跟自定义主题）"""
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    page._select("voice-reply", force=True)
    _pump(qapp)
    detail = page._detail
    assert "color" in detail._title.styleSheet()
    assert "color" in detail._meta.styleSheet()
    # 说明文字同时保留 color 与更小字号
    hints = [w for w in detail.findChildren(page_mod.CaptionLabel) if w.objectName() == "configHint"]
    assert hints, "配置页应有说明文字"
    css = hints[0].styleSheet()
    assert "color" in css and "font-size" in css


def test_list_row_theme_colors_applied(env, qapp):
    """列表行文字也走主题色（分帧建行完成后统一补刷，深色模式不再黑字）"""
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    assert page._rows, "应已建出列表行"
    for row in page._rows:
        assert "color" in row._name.styleSheet()


def test_row_font_follows_refresh(env, qapp):
    """refresh_style 后列表行/详情标题/说明文字字号串重写（字号变更链路）"""
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    page._select("voice-reply", force=True)
    _pump(qapp)
    page.refresh_style()
    for row in page._rows:
        assert "font-size" in row._name.styleSheet()
    assert "font-size" in page._detail._title.styleSheet()
    assert "font-size" in page._detail._meta.styleSheet()
    hints = [w for w in page._detail.findChildren(page_mod.CaptionLabel) if w.objectName() == "configHint"]
    if hints:
        assert "font-size" in hints[0].styleSheet()


def test_single_line_row_structure(env, qapp):
    """列表行为单行结构：圆点+图标+名称，无副标题（对齐服务商列表样式）"""
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    row = page._rows[0]
    assert not hasattr(row, "_sub"), "副标题已移除"
    assert row._dot.x() < row._icon.x() < row._name.x(), "圆点应在图标前、图标在名称前"


def test_row_reuses_icon_until_source_or_plugin_changes(env, qapp, qtbot, monkeypatch, tmp_path):
    from PyQt5.QtGui import QColor, QPixmap

    paths = {"light": "day.svg", "dark": "night.svg"}
    info = _info(tmp_path, "day-night", icon=paths)
    info.path.mkdir()
    for filename in paths.values():
        (info.path / filename).touch()
    env._plugins.append(info)
    calls = []
    dark = False

    def load(info, size):
        if info.name != "day-night" or size != 24:
            return None
        calls.append(dark)
        pix = QPixmap(size, size)
        pix.fill(QColor("#7799aa" if dark else "#112233"))
        return pix

    monkeypatch.setattr(page_mod, "_plugin_icon", load)
    monkeypatch.setattr(page_mod, "isDarkTheme", lambda: dark)
    page = page_mod.PluginSettingsPage()
    qtbot.addWidget(page)
    page.reload()
    _pump(qapp)
    row = next(r for r in page._rows if r._entry.info.name == info.name)
    assert calls == [False]
    page.refresh_style()
    assert calls == [False]
    dark = True
    page.refresh_style()
    assert calls == [False, True]
    pix = row._icon.pixmap()
    assert pix is not None and pix.toImage().pixelColor(0, 0).name() == "#7799aa"
    # 强制刷新即使路径未变也要重读，保留原行和焦点。
    page.reload(force=True)
    _pump(qapp)
    assert row in page._rows and calls == [False, True, True]


def test_icons_refresh_on_theme_toggle(env, qapp, monkeypatch):
    """主题深浅切换后列表行与详情页图标按对应侧重解码"""
    from PyQt5.QtGui import QColor, QPixmap

    state = {"dark": False}

    def fake_icon(info, size):
        pix = QPixmap(8, 8)
        pix.fill(QColor("#ff0000") if not state["dark"] else QColor("#00ff00"))
        return pix

    monkeypatch.setattr(page_mod, "_plugin_icon", fake_icon)
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    page._select("browser", force=True)
    _pump(qapp)

    def _pix_color(label):
        img = label.pixmap().toImage()
        return img.pixelColor(0, 0).name()

    assert _pix_color(page._rows[0]._icon) == "#ff0000"
    assert _pix_color(page._detail._icon) == "#ff0000"

    state["dark"] = True
    page.refresh_style()
    assert _pix_color(page._rows[0]._icon) == "#00ff00"
    assert _pix_color(page._detail._icon) == "#00ff00"


def test_detail_frame_bg_refreshes_on_theme_toggle(env, qapp, monkeypatch):
    """主题切换后详情面板背景/边框重读 Colors token（不再停留在旧主题色）"""
    page = page_mod.PluginSettingsPage()
    page.reload(force=True)
    _pump(qapp)
    old_css = page._detail_frame.styleSheet()
    monkeypatch.setattr(page_mod.Colors, "CARD_BG", "rgba(9, 8, 7, {alpha})")
    monkeypatch.setattr(page_mod.Colors, "DIVIDER_COLOR", "#010203")
    page.refresh_style()
    new_css = page._detail_frame.styleSheet()
    assert new_css != old_css
    assert "rgba(9, 8, 7, 140)" in new_css and "#010203" in new_css


def test_form_recolors_in_place_and_preserves_plugin_styles(env, qtbot, monkeypatch):
    page = page_mod.PluginSettingsPage()
    qtbot.addWidget(page)
    page.reload(force=True)
    page._select("voice-reply")
    form = page._detail._form
    assert not page._list_area.widget().autoFillBackground()
    assert not page._detail.current_scroll().widget().autoFillBackground()
    editor = form._rows["engine"]
    editor.setText("未保存的输入")
    password = form._rows["api_key"]
    custom = "QLineEdit { color: #123456; }"
    password.setStyleSheet(custom)
    # 同一深浅模式下更换配色，不触发 themeChanged。
    monkeypatch.setattr(page_mod.Colors, "INPUT_FOCUS_BORDER", "#dc6843")
    page.refresh_style()
    assert page._detail._form is form
    assert editor.text() == "未保存的输入"
    for field in (editor, page._search, page._status_combo, page._type_combo):
        assert "#dc6843" in field.styleSheet()
    assert password.styleSheet() == custom


def test_context_model_first_and_searchable_collapsed_groups(env, qapp, tmp_path, monkeypatch):
    import json

    from PyQt5.QtWidgets import QSpinBox

    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
    from plugins.qt_frontend.widgets.cards.settings.model_picker import ModelPickerRow

    name = "system-context"
    manifest = json.loads((Path(__file__).parents[2] / "plugins" / name / ".drifox-plugin/plugin.json").read_text())
    registry = PluginConfigRegistry()
    schema = parse_config_schema(name, manifest["config_schema"])
    assert schema is not None
    registry.register(schema)
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", staticmethod(lambda: registry))
    monkeypatch.setattr(PluginConfigStore, "_path", lambda self, plugin: tmp_path / plugin / "config.json")
    monkeypatch.setattr(page_mod.PluginConfigForm, "_load_model_tree", lambda self: [("本地", [("small", True)])])
    env._plugins = [PluginInfo(name=name, manifest=manifest, path=tmp_path / name, plugin_type="system")]
    env._enabled.add(name)
    store = PluginConfigStore()
    assert page_mod.evaluate_config_status(name) == ("ok", [])
    assert store.set_values(name, {"context_pipeline_layout": "saved-layout", "codex_summary_tokens": 3072})
    page = page_mod.PluginSettingsPage()
    page.resize(1024, 600)
    page.reload(force=True)
    page.show()
    _pump(qapp)
    form = page._detail._form
    assert form is not None
    assert [key for key, control in form._rows.items() if control.isVisible()] == [
        "codex_summary_model",
        "codex_summary_backup_model",
        "codex_model_summary",
    ]
    picker = form._rows["codex_summary_model"]
    backup = form._rows["codex_summary_backup_model"]
    assert isinstance(picker, ModelPickerRow) and isinstance(backup, ModelPickerRow)
    assert not picker.model_combo.isVisible() and not backup.model_combo.isVisible()
    picker.provider_combo.setCurrentIndex(1)
    _pump(qapp)
    assert picker.model_combo.isVisible() and picker.currentData() == "本地:small"
    picker.provider_combo.setCurrentIndex(0)
    _pump(qapp)
    assert not picker.model_combo.isVisible() and picker.currentData() == ""
    first = form._layout.itemAt(0)
    block = first.widget() if first else None
    assert block is not None and block.isAncestorOf(picker)
    assert "context_pipeline_layout" not in form._rows
    assert not page._entries[0].matches("context_pipeline_layout")
    assert not form.matches("context_pipeline_layout")

    def search(keyword):
        page._search.setText(keyword)
        page._apply_filter()
        _pump(qapp)

    form._groups["压缩时机与窗口"][0].click()
    search("摘要上限")
    tokens = form._rows["codex_summary_tokens"]
    assert isinstance(tokens, QSpinBox) and tokens.isVisible() and tokens.value() == 3072
    assert not form._rows["single_result_threshold"].isVisible()
    tokens.setValue(4096)
    search("工具结果处理")
    assert not tokens.isVisible() and form._rows["single_result_threshold"].isVisible()
    search("")
    assert form._rows["codex_effective_percent"].isVisible()
    assert not form._rows["single_result_threshold"].isVisible()
    assert int(store.get(name, "codex_summary_tokens")) == 4096
    assert store.get(name, "context_pipeline_layout") == "saved-layout"
    page.close()


def test_save_reorders_existing_rows_during_batch_and_afterwards(env, qapp, tmp_path, qtbot):
    env._plugins.extend(_info(tmp_path, f"extra-{i}") for i in range(10))
    page = page_mod.PluginSettingsPage()
    qtbot.addWidget(page)
    page.resize(960, 600)
    page.show()
    page.reload(force=True)
    page._append_rows()
    original_rows = {row._entry.info.name: row for row in page._rows}
    field = page._detail._form._rows["api_key"]
    field.setFocus()
    entry = page._entries[0]
    entry.state = "ok"
    page.refresh_entry_state(entry)
    assert page._rows and field is page._detail._form._rows["api_key"]
    _pump(qapp)
    assert all(original_rows.get(row._entry.info.name, row) is row for row in page._rows)
    assert [row._entry for row in page._rows] == page._entries
    assert field.hasFocus()
    before = set(page._rows)
    entry.state = "missing"
    page.refresh_entry_state(entry)
    assert set(page._rows) == before and not page._row_timer.isActive()
    assert page._rows[0]._entry is entry
    assert [page._list_layout.itemAt(i).widget() for i in range(len(page._rows))] == page._rows


def test_filter_reset_only_selects_once_and_cancels_pending_search(env, qtbot, monkeypatch):
    page = page_mod.PluginSettingsPage()
    qtbot.addWidget(page)
    page.reload()
    page._type_combo.setCurrentIndex(page._type_keys.index("tools"))
    page._search.setText("not-a-plugin")
    calls = []
    original = page._apply_filter

    def counted():
        calls.append(True)
        original()

    monkeypatch.setattr(page, "_apply_filter", counted)
    page._reset_filters()
    assert len(calls) == 1 and not page._search_timer.isActive()
    assert page._filter == "all" and page._type_filter is None and not page._keyword


def test_selected_row_follows_layout_and_respects_motion(env, qtbot, qapp, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    page = page_mod.PluginSettingsPage()
    qtbot.addWidget(page)
    page.resize(980, 600)
    page.show()
    page.reload()
    _pump(qapp)
    mark = page._selection
    assert mark.indicator.isVisible() and mark.indicator.geometry() == page._rows[0].geometry()
    page._select("git-panel")
    assert mark.running
    page._select("voice-reply")
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    page._select("git-panel")
    assert not mark.running and mark.indicator.geometry() == page._rows[1].geometry()
    page._search.setText("not-a-plugin")
    page._apply_filter()
    _pump(qapp)
    assert mark.indicator.isHidden()


def test_keyboard_navigation_skips_hidden_plugins(env, qapp, qtbot):
    from PyQt5.QtCore import Qt

    page = page_mod.PluginSettingsPage()
    qtbot.addWidget(page)
    page.resize(900, 560)
    page.reload()
    page.show()
    _pump(qapp)
    first, second, hidden = page._rows
    assert hidden.isHidden()
    first.setFocus()
    qtbot.keyClick(first, Qt.Key_Down)
    assert second.hasFocus() and page._current == second._entry.info.name
    qtbot.keyClick(second, Qt.Key_Down)
    assert second.hasFocus() and page._current == second._entry.info.name
    qtbot.keyClick(second, Qt.Key_Home)
    assert first.hasFocus() and page._current == first._entry.info.name


def test_late_save_cannot_modify_a_reloaded_plugin(env, qapp, qtbot):
    page = page_mod.PluginSettingsPage()
    qtbot.addWidget(page)
    page.reload()
    first = page._entries[0]
    page.reload(force=True)
    _pump(qapp)
    first.state = "ok"
    page.refresh_entry_state(first)
    assert page._rows[0]._entry is not first
    assert page._rows[0]._entry.state == "missing"


def test_plugin_link_reveals_late_row_and_selects_section(env, qapp, tmp_path):
    """默认筛选/搜索冲突、长列表异步挂载、重复跳转与错误目标。"""
    env._plugins.extend(_info(tmp_path, f"z{i:02}") for i in range(50))
    page = page_mod.PluginSettingsPage()
    page.resize(900, 410)
    page.show()
    try:
        page.reload(force=True)
        page._search.setText("不存在的筛选")
        assert page.select_plugin("z49")
        assert page.selected_plugin() == "z49"
        assert not page._search.text()
        assert page._detail.current_scroll() is page._detail._pages["about"]
        _pump(qapp, times=40)
        target = next(row for row in page._rows if row._entry.info.name == "z49")
        assert not target.visibleRegion().isEmpty()
        assert page.select_plugin("browser", "perms")
        assert page._detail.current_scroll() is page._detail._pages["perms"]
        assert not page.select_plugin("browser", "config")
        assert not page.select_plugin("unknown")
        assert page.selected_plugin() == "browser"
        assert page.select_plugin("voice-reply", "config")
        assert page._detail.current_scroll() is page._detail._pages["config"]
        original = page._detail._form
        assert original is not None
        assert page.select_plugin("voice-reply", "about")
        assert page._detail.current_scroll() is page._detail._pages["about"]
        assert page.select_plugin("voice-reply")
        assert page._detail._form is original
        assert page._detail.current_scroll() is page._detail._pages["config"]
    finally:
        page.close()
        page.deleteLater()


def test_settings_capability_routes_bound_plugin(env, qapp, monkeypatch, tmp_path):
    """同一插件有多个独立页，也能显式跳回设置列表的小页签。"""
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.cards import global_card_controller as controllers
    from plugins.qt_frontend.widgets.cards.card_container import TopCardContainer
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    monkeypatch.setattr(env, "get_plugin", lambda name: next((p for p in env._plugins if p.name == name), None), raising=False)
    ensure_registered("ui")
    caps = {"ui.settings.open", "ui.settings.close"}

    def pool(name):
        return CapabilityRegistry.get_instance().build_pool(surface="ui", host=None, plugin=name, declared=caps)

    own, other = pool("voice-reply"), pool("browser")
    shell = QWidget()
    top = TopCardContainer()
    top.setParent(shell)
    controller = controllers.GlobalCardController(shell, top)
    # 控制器归属当前主窗口，测试外壳也必须是当前实例，才能走真实的跳转检查。
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    monkeypatch.setattr(TabManagerWindow, "get_instance", staticmethod(lambda: shell))
    monkeypatch.setattr(controllers, "_controller", controller)
    settings = LLMSettingsCard()
    controller._settings_popup = settings
    monkeypatch.setattr(controller, "open_settings", settings.show)
    monkeypatch.setattr(controller._card_manager, "is_card_visible", lambda *args: settings.isVisible())
    settings.closed.connect(settings.hide)
    try:
        settings.set_fullwindow_mode(True)
        settings.resize(1050, 718)
        settings._nav_search.setText("隐藏所有页")
        registry.register_settings_tab("voice-reply", "first", "语音", QWidget, priority=5)
        registry.register_settings_tab("voice-reply", "second", "偏好", QWidget, priority=10)
        registry.register_settings_tab("browser", "private", "另一个插件", QWidget)
        jump = own["ui.settings.open"]
        assert jump()
        assert settings._current_tab == "tab:voice-reply:second"
        assert not settings._nav_search.text()
        assert not settings._plugin_cards_built
        assert jump(tab="first")
        assert settings._current_tab == "tab:voice-reply:first"
        first_key = "tab:voice-reply:first"
        old = settings._plugin_tab_pages[first_key]

        class ReloadedPage(QWidget):
            pass

        registry.register_settings_tab("voice-reply", "first", "语音新版", ReloadedPage, priority=6)
        assert jump(tab="first")
        assert settings._plugin_tab_pages[first_key] is not old
        assert isinstance(settings._plugin_tab_pages[first_key], ReloadedPage)
        assert not jump(tab="private")
        assert not jump(tab="tab:browser:private")
        assert not jump(tab="first", section="config")
        assert not jump(section="unknown")
        assert not other["ui.settings.close"]()
        assert settings._current_tab == "tab:voice-reply:first"
        assert jump(section="config")
        assert settings._current_tab == "plugins"
        page = settings.pluginSettingsPage
        assert page.selected_plugin() == "voice-reply"
        assert page._detail.current_scroll() is page._detail._pages["config"]
        assert other["ui.settings.open"](section="perms")
        assert page.selected_plugin() == "browser"
        assert page._detail.current_scroll() is page._detail._pages["perms"]
        assert not own["ui.settings.close"]()
        assert other["ui.settings.close"]()
        assert not settings.isVisible()
        assert not other["ui.settings.close"]()
        assert pool("git-panel")["ui.settings.open"]()
        assert page.selected_plugin() == "git-panel"
        assert page._detail.current_scroll() is page._detail._pages["config"]
        assert not pool("missing")["ui.settings.open"]()
        assert page.selected_plugin() == "git-panel"
    finally:
        settings.close()
        settings.deleteLater()
        shell.deleteLater()
        _pump(qapp)


def test_same_order_reload_reuses_rows_and_replaces_content(env, qapp, qtbot, monkeypatch, tmp_path):
    from PyQt5.QtGui import QColor, QPixmap

    def icon(info, size):
        if color := env.get_plugin(info.name).manifest.get("test_color"):
            pix = QPixmap(size, size)
            pix.fill(QColor(color))
            return pix
        return None

    monkeypatch.setattr(page_mod, "_plugin_icon", icon)
    env._plugins.extend(_info(tmp_path, f"z{i}", test_color="#ff0000") for i in range(8))
    page = page_mod.PluginSettingsPage()
    qtbot.addWidget(page)
    page.resize(980, 600)
    page.reload()
    page.show()
    assert page.select_plugin("z6")
    _pump(qapp)
    old = page._rows.copy()
    row = old[-2]
    assert row._entry.info.name == "z6"
    pixmap = row._icon.pixmap()
    assert pixmap is not None and pixmap.toImage().pixelColor(0, 0).name() == "#ff0000"
    row.setFocus()
    entry = row._entry
    env._plugins[-2] = _info(tmp_path, "z6", display_name="新标题", version="2", test_color="#00ff00")
    env._enabled.add("z6")
    page.reload()
    page._append_rows()
    page.reload(force=True)
    _pump(qapp)
    assert page._rows == old and row.hasFocus()
    assert page.selected_plugin() == "z6" and page._detail._entry is row._entry
    assert row._entry is not entry and row._entry is page._entries[-2]
    assert row.accessibleName() == row._name.text() == "新标题"
    assert row.accessibleDescription() == "已启用" and row._dot.isHidden()
    assert row.toolTip() == "新标题 · 已启用"
    pixmap = row._icon.pixmap()
    assert pixmap is not None and pixmap.toImage().pixelColor(0, 0).name() == "#00ff00"
    assert not page._row_timer.isActive()

    # 刷图标时插件卸载，停止使用旧批次，重建后行序、筛选和选中项仍然一致。
    page.reload(force=True)
    page._append_rows()
    env._plugins.pop()
    page.reload()
    _pump(qapp)
    assert len(page._rows) == len(page._entries) == len(old) - 1
    assert all(r._entry is e for r, e in zip(page._rows, page._entries, strict=True))
    assert page.selected_plugin() == "z6"
    page._search.setText("新标题")
    page._apply_filter()
    assert [r._entry.info.name for r in page._rows if not r.isHidden()] == ["z6"]


def test_global_search_routes_nested_cards_by_path_without_running_actions(env, fresh_ui_registry, qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QPushButton, QScrollArea, QTabWidget, QVBoxLayout

    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    created = []
    clicked = []

    class DeepCard(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            created.append(self)
            self.tabs = QTabWidget(self)
            QVBoxLayout(self).addWidget(self.tabs)
            self.tabs.addTab(QWidget(), "普通")
            self.container = QScrollArea()
            self.container.setWidgetResizable(True)
            self.container.setFixedHeight(170)
            self.tabs.addTab(self.container, "高级")
            self.body = QWidget()
            layout = QVBoxLayout(self.body)
            self.body.setMinimumHeight(1400)
            self.body.hide()
            layout.addStretch(1)
            self.button = QPushButton("试连", self.body)
            self.button.setObjectName("probe")
            self.button.clicked.connect(lambda: clicked.append(True))
            layout.addWidget(self.button)
            self.container.setWidget(self.body)

        def setExpand(self, opened):
            self.body.setVisible(opened)

    for name in ("browser", "git-panel"):
        fresh_ui_registry.register_settings_card(
            name,
            name + "-net",
            "网络工具",
            DeepCard,
            metadata={
                "search_items": [{"key": "probe", "path": ["路由", "高级", "转发", "试连"], "keywords": ["测试连接"]}]
            },
        )
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.set_fullwindow_mode(True)
    card.resize(1050, 620)
    card.show()
    search = card._nav_search
    search.setText("高级 测试连接")
    qtbot.waitUntil(lambda: card._search_results is not None)
    view = card._search_results
    items = view.model().items
    assert len(items) == 2 and created == []
    assert card.pluginSettingsPage is None
    target = next(i for i, item in enumerate(items) if item.plugin == "browser")
    index = view.model().index(target)
    assert index.data() == "插件设置 › browser › 配置 › 网络工具 › 路由 › 高级 › 转发 › 试连"
    qtbot.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(index).center())
    page = card.pluginSettingsPage
    assert page.selected_plugin() == "browser"
    chosen = page._detail._search_cards["browser-net"]
    qtbot.waitUntil(lambda: not chosen.button.visibleRegion().isEmpty())
    assert created == [chosen]
    assert chosen.tabs.currentIndex() == 1
    assert chosen.container.verticalScrollBar().value() > 0
    assert chosen.button.findChild(QWidget, "settingSearchHighlight") is not None
    assert search.text() == "高级 测试连接"
    assert card._current_result().plugin == "browser"
    qtbot.keyClick(search, Qt.Key_Down)
    qtbot.keyClick(search, Qt.Key_Return)
    assert page.selected_plugin() == "git-panel"
    assert not clicked


def test_global_search_separates_hidden_fields_and_lazy_tab_routes(env, fresh_ui_registry, qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QLineEdit, QVBoxLayout

    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    calls = []

    class Page(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.edit = QLineEdit("do-not-index-42", self)
            QVBoxLayout(self).addWidget(self.edit)
            calls.append("init")

        def reveal_setting(self, key):
            calls.append(key)
            return self.edit

    def entries():
        calls.append("entries")
        return [{"key": "advanced", "path": ["传输", "HTTP", "出站", "超时"]}]

    fresh_ui_registry.register_settings_tab("browser", "http", "连接", Page, metadata={"search_items": entries})
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1020, 600)
    card.show()
    for word in ("出", "出站", "连接 超时"):
        card._nav_search.setText(word)
        assert card._current_result().key == "advanced"
    assert calls == ["entries"]
    qtbot.keyClick(card._nav_search, Qt.Key_Return)
    qtbot.waitUntil(lambda: "advanced" in calls)
    panel = card._plugin_tab_pages["tab:browser:http"]
    assert panel.edit.findChild(QWidget, "settingSearchHighlight") is not None
    assert panel.edit.text() == "do-not-index-42"
    card._nav_search.setText("do-not-index-42")
    assert card._current_result() is None
    fresh_ui_registry.unload_plugin("browser")
    card.rebuild_plugin_cards()
    card._nav_search.setText("出站")
    assert card._current_result() is None


def test_global_search_expands_only_target_group_and_excludes_internal_data(env, qtbot, tmp_path, monkeypatch):
    import json

    from PyQt5.QtCore import Qt

    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    name = "system-context"
    manifest = json.loads((Path(__file__).parents[2] / "plugins" / name / ".drifox-plugin/plugin.json").read_text())
    registry = PluginConfigRegistry()
    registry.register(parse_config_schema(name, manifest["config_schema"]))
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", staticmethod(lambda: registry))
    monkeypatch.setattr(PluginConfigStore, "_path", lambda self, plugin: tmp_path / plugin / "config.json")
    monkeypatch.setattr(page_mod.PluginConfigForm, "_load_model_tree", lambda self: [])
    env._plugins = [PluginInfo(name=name, manifest=manifest, path=tmp_path / name, plugin_type="system")]
    env._enabled.add(name)

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.set_fullwindow_mode(True)
    card.resize(1050, 620)
    card.show()
    search = card._nav_search
    search.setText("context_pipeline_layout")
    assert card._current_result() is None
    search.setText("预算触发 自动压缩线")
    assert card._current_result().key == "system-context::codex_auto_compact_limit"
    search.setText("工具结果处理 命令失败")
    assert card.pluginSettingsPage is None
    assert card._current_result().path == (
        "插件设置",
        "上下文管理",
        "配置",
        "工具结果处理",
        "命令失败日志落盘阈值（字符）",
    )
    qtbot.keyClick(search, Qt.Key_Return)
    form = card.pluginSettingsPage._detail._form
    control = form._rows["command_error_threshold"]
    qtbot.waitUntil(lambda: not control.visibleRegion().isEmpty())
    assert control.findChild(QWidget, "settingSearchHighlight") is not None
    assert [name for name, (button, _) in form._groups.items() if button.isChecked()] == ["工具结果处理"]
    assert form._groups["摘要与原文保留"][0].isVisible()
    form._groups["摘要与原文保留"][0].click()
    search.setText("摘要上限")
    qtbot.keyClick(search, Qt.Key_Return)
    qtbot.keyClick(search, Qt.Key_Escape)
    assert form._groups["摘要与原文保留"][0].isChecked()
    assert not search.text()


def test_global_search_legacy_card_uses_unique_static_label(env, fresh_ui_registry, qtbot):
    from PyQt5.QtWidgets import QHBoxLayout, QLabel, QTextEdit

    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    class Legacy(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.edit = QTextEdit(self)
            self.edit.setPlainText("user-text-815")
            layout = QHBoxLayout(self)
            layout.addWidget(QLabel("生成提示词", self))
            layout.addWidget(self.edit)

    registry = PluginConfigRegistry.get_instance()
    registry.register(
        parse_config_schema(
            "git-panel",
            {
                "title": "Git 提交描述生成",
                "fields": [{"key": "prompt", "label": "提交描述生成提示词", "type": "textarea"}],
            },
        )
    )
    fresh_ui_registry.register_settings_card("git-panel", "git", "提交描述", Legacy)
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.show()
    card._nav_search.setText("提交描述生成提示词")
    card._open_nav_match()
    panel = card.pluginSettingsPage._detail._search_cards["git"]
    assert panel.edit.findChild(QWidget, "settingSearchHighlight") is not None
    card._nav_search.setText("user-text-815")
    assert card._current_result() is None


def test_global_search_subagent_click_with_older_loaded_choice_list(
    env, fresh_ui_registry, qtbot, monkeypatch, tmp_path
):
    """热重载期间旧版 choice_list 已在内存，第一次搜索才加载结果列表。"""
    import importlib.util
    import sys

    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QCheckBox, QVBoxLayout

    from plugins.qt_frontend.widgets import choice_list
    from plugins.qt_frontend.widgets.cards.settings import setting_results
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    class Profiles(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.switch = QCheckBox("按任务难度分级", self)
            self.switch.setObjectName("tiered_models")
            QVBoxLayout(self).addWidget(self.switch)

    name = "system-subagent"
    env._plugins.append(_info(tmp_path, name, display_name="子代理"))
    env._enabled.add(name)
    fresh_ui_registry.register_settings_card(
        name,
        "profiles",
        "模型档案",
        Profiles,
        metadata={"search_items": [{"key": "tiered_models", "path": ["按任务难度分级"]}]},
    )
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.set_fullwindow_mode(True)
    card.resize(1100, 800)
    card.show()
    card._set_active_page("personal")

    spec = importlib.util.spec_from_file_location(setting_results.__name__, setting_results.__file__)
    module = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as patch:
        patch.delattr(choice_list, "ChoiceMarkMixin", raising=False)
        patch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        card._nav_search.setText("子代理")
        qtbot.waitUntil(lambda: card._search_results is not None and card._search_results.isVisible())
        view = card._search_results
        assert card._current_tab == "personal"
        assert view.model().items[0].plugin == name
        first = view.model().index(0, 0)
        qtbot.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(first).center())
        assert card.showing_plugin_settings(name)
        row = next(i for i, item in enumerate(view.model().items) if item.key == "tiered_models")
        idx = view.model().index(row, 0)
        qtbot.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(idx).center())
        switch = card.pluginSettingsPage._detail._search_cards["profiles"].switch
        assert switch.findChild(QWidget, "settingSearchHighlight") is not None
        assert not switch.isChecked()
        assert card._nav_search.text() == "子代理"

        card._refresh_after_hot_reload()
        restored = card.pluginSettingsPage._detail._search_cards["profiles"].switch
        assert restored is not switch
        assert restored.findChild(QWidget, "settingSearchHighlight") is not None
        assert not restored.isChecked()


def test_search_reuses_metadata_but_reloads_after_schema_change(env, qtbot, monkeypatch):
    page = page_mod.PluginSettingsPage()
    qtbot.addWidget(page)
    page.reload(force=True)
    entries = {e.info.name: e for e in page._entries}
    entry = entries["voice-reply"]
    build = page_mod.PluginEntry._build_search_text
    calls = []

    def count(self):
        calls.append(self.info.name)
        return build(self)

    monkeypatch.setattr(page_mod.PluginEntry, "_build_search_text", count)
    assert entry.matches("语音")
    assert entry.matches("语音 key")
    assert not entry.matches("新标题")
    assert calls == ["voice-reply"]
    registry = PluginConfigRegistry.get_instance()
    old = registry.get("voice-reply")
    try:
        changed = parse_config_schema("voice-reply", {"title": "新标题", "fields": [{"key": "other", "type": "text"}]})
        assert changed is not None
        registry.register(changed)
        page.reload()
        replaced = next(e for e in page._entries if e.info.name == "voice-reply")
        assert replaced is not entry and replaced.matches("新标题")
        assert not replaced.matches("api_key")
    finally:
        registry.register(old)
