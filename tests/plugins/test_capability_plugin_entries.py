# -*- coding: utf-8 -*-
"""能力池 plugin.entries：侧栏条目快照口径 / 激活分派 / 固定标记读写。"""
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def isolated_app_state(tmp_path, monkeypatch):
    """app_state 隔离到 tmp_path（不读写真实缓存文件）"""
    from app.utils import app_state

    monkeypatch.setattr(app_state, "_state_file", lambda: tmp_path / "app_state.json")
    monkeypatch.setattr(app_state, "_cache", {})
    yield app_state


def _fake_env(cards=None, sidebar_items=None, windows=None, plugins=None):
    """构造 (registry, pm) 双替身；plugins: 插件名 → (is_system, overridden_by)"""
    plugins = plugins or {}
    reg = MagicMock()
    reg.get_sidebar_items.return_value = list(sidebar_items or [])
    reg.get_floating_cards.return_value = dict(cards or {})
    reg.get_window_infos.return_value = list(windows or [])

    pm = MagicMock()

    def _get(name):
        is_system, overridden = plugins.get(name, (False, ""))
        info = MagicMock()
        info.is_system = is_system
        info.overridden_by = overridden
        info.icon_config = None
        return info

    pm.get_plugin.side_effect = _get
    return reg, pm


def _sidebar_item(item_id, plugin_name, group="custom", label="", priority=0, on_click=None, metadata=None):
    from app.plugins.registries.ui_plugin_registry import SidebarItemInfo

    return SidebarItemInfo(
        plugin_name=plugin_name,
        item_id=item_id,
        label=label or item_id,
        group=group,
        priority=priority,
        on_click=on_click,
        metadata=metadata or {},
    )


def _collect(reg, pm):
    with (
        patch(
            "app.plugins.registries.ui_plugin_registry.UIPluginRegistry.get_instance",
            return_value=reg,
        ),
        patch(
            "app.plugins.managers.plugin_manager.PluginManager.get_instance",
            return_value=pm,
        ),
    ):
        from app.plugins.registries.sidebar_entries import collect_sidebar_entries

        return collect_sidebar_entries()


class TestCollectSidebarEntries:
    def test_system_plugin_goes_resident_and_user_goes_custom(self, isolated_app_state):
        cards = {
            "sys_card": MagicMock(title="系统卡", plugin_name="sys_plugin", metadata={}),
            "user_card": MagicMock(title="用户卡", plugin_name="user_plugin", metadata={}),
        }
        reg, pm = _fake_env(cards=cards, plugins={"sys_plugin": (True, "")})
        snap = _collect(reg, pm)
        assert [e["key"] for e in snap["system"]] == ["sys_card"]
        assert [e["key"] for e in snap["custom"]] == ["user_card"]

    def test_shadow_copy_stays_resident(self, isolated_app_state):
        """用户根副本覆盖内置插件（overridden_by=system）→ 仍归常驻区"""
        cards = {"shadow_card": MagicMock(title="影子卡", plugin_name="shadow_plugin", metadata={})}
        reg, pm = _fake_env(cards=cards, plugins={"shadow_plugin": (False, "system")})
        snap = _collect(reg, pm)
        assert [e["key"] for e in snap["system"]] == ["shadow_card"]

    def test_pin_moves_entry_to_top_of_system(self, isolated_app_state):
        cards = {
            "a_sys": MagicMock(title="A卡", plugin_name="sys_plugin", metadata={}),
            "z_pin": MagicMock(title="Z卡", plugin_name="pinned_plugin", metadata={}),
        }
        reg, pm = _fake_env(cards=cards, plugins={"sys_plugin": (True, "")})
        isolated_app_state.set("pinned_plugins", ["pinned_plugin"])
        snap = _collect(reg, pm)
        assert [e["key"] for e in snap["system"]] == ["z_pin", "a_sys"]
        assert snap["pinned"] == ["pinned_plugin"]

    def test_sidebar_group_overrides_builtin_plugin(self, isolated_app_state):
        """内置插件声明 sidebar_group=custom → 收进插件扩展弹窗"""
        cards = {"tool_card": MagicMock(title="工具卡", plugin_name="sys_plugin", metadata={"sidebar_group": "custom"})}
        reg, pm = _fake_env(cards=cards, plugins={"sys_plugin": (True, "")})
        snap = _collect(reg, pm)
        assert snap["system"] == []
        assert [e["key"] for e in snap["custom"]] == ["tool_card"]

    def test_hide_sidebar_and_popout_skipped(self, isolated_app_state):
        cards = {"hidden": MagicMock(title="隐藏", plugin_name="p", metadata={"hide_sidebar": True})}
        window = MagicMock(window_id="popout:source", plugin_name="p", title="分身", metadata={}, group="")
        reg, pm = _fake_env(cards=cards, windows=[window])
        snap = _collect(reg, pm)
        assert snap["entries"] == []

    def test_sidebar_item_wins_over_card_derivation(self, isolated_app_state):
        """插件已注册独立 sidebar 项 → 其卡片不再派生第二行"""
        cards = {"dup_card": MagicMock(title="卡片", plugin_name="p", metadata={})}
        reg, pm = _fake_env(cards=cards, sidebar_items=[_sidebar_item("solo", "p", group="system")])
        snap = _collect(reg, pm)
        assert [e["key"] for e in snap["entries"]] == ["solo"]
        assert snap["entries"][0]["kind"] == "sidebar"

    def test_sidebar_badge_parsed_from_metadata(self, isolated_app_state):
        reg, pm = _fake_env(
            sidebar_items=[_sidebar_item("solo", "p", metadata={"sidebar_badge": {"text": "3", "tone": "accent"}})]
        )
        snap = _collect(reg, pm)
        badge = snap["entries"][0]["badge"]
        assert badge is not None and badge.text == "3" and badge.tone == "accent"

    def test_replaces_builtin_entry_lands_in_replacements(self, isolated_app_state):
        """声明接管内置入口的条目只占槽位：不进常驻/自定义分组，也不自引用"""
        reg, pm = _fake_env(
            sidebar_items=[
                _sidebar_item(
                    "plugin-hub",
                    "plugin-hub",
                    group="system",
                    label="插件扩展",
                    metadata={"replaces_builtin_entry": "custom_plugins"},
                )
            ],
            plugins={"plugin-hub": (True, "")},
        )
        snap = _collect(reg, pm)
        assert snap["entries"] == []
        assert snap["system"] == [] and snap["custom"] == []
        assert snap["replacements"]["custom_plugins"]["key"] == "plugin-hub"
        assert snap["replacements"]["custom_plugins"]["title"] == "插件扩展"


class TestActivateSidebarEntry:
    def test_sidebar_entry_invokes_on_click_with_context(self, isolated_app_state):
        seen = {}
        info = _sidebar_item("solo", "p", on_click=lambda ctx: seen.update(ctx))
        reg, _pm = _fake_env(sidebar_items=[info])
        with patch(
            "app.plugins.registries.ui_plugin_registry.UIPluginRegistry.get_instance",
            return_value=reg,
        ):
            from app.plugins.registries.sidebar_entries import activate_sidebar_entry

            assert activate_sidebar_entry("sidebar", "solo", {"window_id": "w1"}) is True
        assert seen["item_id"] == "solo"
        assert seen["plugin_name"] == "p"
        assert seen["window_id"] == "w1"

    def test_window_and_card_dispatch_to_toggle(self, isolated_app_state):
        reg, _pm = _fake_env()
        with patch(
            "app.plugins.registries.ui_plugin_registry.UIPluginRegistry.get_instance",
            return_value=reg,
        ):
            from app.plugins.registries.sidebar_entries import activate_sidebar_entry

            assert activate_sidebar_entry("window", "win1") is True
            assert activate_sidebar_entry("card", "card1") is True
        reg.toggle_window.assert_called_once_with("win1")
        reg.toggle_floating_card.assert_called_once_with("card1")

    def test_unknown_kind_returns_false(self, isolated_app_state):
        reg, _pm = _fake_env()
        with patch(
            "app.plugins.registries.ui_plugin_registry.UIPluginRegistry.get_instance",
            return_value=reg,
        ):
            from app.plugins.registries.sidebar_entries import activate_sidebar_entry

            assert activate_sidebar_entry("bogus", "x") is False


class TestPluginEntriesProvider:
    def test_api_surface(self, isolated_app_state):
        from app.plugins.capabilities.providers.ui_core import _plugin_entries

        api = _plugin_entries(host=MagicMock(_window_id="w1"))()
        assert set(api) == {
            "entries",
            "grouped",
            "activate",
            "move",
            "begin_drag",
            "popout",
            "icon_path",
            "pinned",
            "set_pinned",
        }

    def test_drag_requires_pressed_left_button(self, isolated_app_state):
        from PyQt5.QtCore import Qt

        from app.plugins.capabilities.providers.ui_core import _plugin_entries

        api = _plugin_entries(host=MagicMock(_window_id="w1"))()
        with patch("PyQt5.QtWidgets.QApplication.mouseButtons", return_value=Qt.MouseButton.NoButton):
            assert api["begin_drag"]("card", "preview") is False

    def test_popout_uses_explicit_open_and_rejects_non_window_entries(self, isolated_app_state):
        from app.plugins.capabilities.providers.ui_core import _plugin_entries

        reg, _pm = _fake_env()
        with patch("app.plugins.registries.ui_plugin_registry.UIPluginRegistry.get_instance", return_value=reg):
            popout = _plugin_entries(host=MagicMock(_window_id="w1"))()["popout"]
            assert popout("card", "preview") is True
            assert popout("window", "preview") is True
            assert popout("sidebar", "preview") is False
            assert popout("card", "") is False
        reg.popout_card.assert_called_once_with("preview")
        reg.open_window.assert_called_once_with("preview")
        reg.toggle_window.assert_not_called()

    def test_move_only_applies_to_bound_pages(self, isolated_app_state, fresh_registry):
        from app.plugins.capabilities.providers.ui_core import _plugin_entries

        reg = fresh_registry
        reg.register_floating_card("editor", "editor:card", object, "left")
        reg.register_sidebar_item("actions", "solo", "动作", on_click=MagicMock())
        reg.register_sidebar_item("actions", "foreign", "其他插件", card_id="editor:card")
        with patch.object(reg, "move_and_reveal_card", return_value=True) as move:
            api = _plugin_entries(host=MagicMock(_window_id="w1"))()
            assert api["move"]("sidebar", "solo", "left") is False
            assert api["move"]("sidebar", "foreign", "left") is False
            assert api["move"]("card", "editor:card", "left") is True
            move.assert_called_once_with("editor:card", "left")

    def test_move_shows_previously_hidden_card(self, isolated_app_state, fresh_registry):
        """已隐藏的卡片只打开一次，目标位置无效时不打开。"""
        from app.plugins.capabilities.providers.ui_core import _plugin_entries

        reg = fresh_registry
        reg.register_floating_card("editor", "editor:card", object, "left")
        host = MagicMock(_window_id="global")
        host._card_manager.is_card_visible.return_value = False
        with (
            patch.object(reg, "_resolve_global_host", return_value=host),
            patch.object(reg, "_show_floating_card") as show,
        ):
            api = _plugin_entries(host=host)()
            assert api["move"]("card", "editor:card", "left") is True
            assert api["move"]("card", "editor:card", "not-a-position") is False
            show.assert_called_once_with("editor:card", main_widget=host)

    def test_set_pinned_writes_state_and_refreshes_sidebar(self, isolated_app_state):
        from app.plugins.capabilities.providers.ui_core import _plugin_entries

        reg, _pm = _fake_env()
        with patch(
            "app.plugins.registries.ui_plugin_registry.UIPluginRegistry.get_instance",
            return_value=reg,
        ):
            api = _plugin_entries(host=MagicMock(_window_id="w1"))()
            assert api["set_pinned"]("my_plugin", True) == ["my_plugin"]
            assert api["pinned"]() == ["my_plugin"]
            assert api["set_pinned"]("my_plugin", False) == []
        assert reg.refresh_sidebar_launcher.call_count == 2

    def test_activate_carries_host_window_context(self, isolated_app_state):
        from app.plugins.capabilities.providers.ui_core import _plugin_entries

        seen = {}
        info = _sidebar_item("solo", "p", on_click=lambda ctx: seen.update(ctx))
        reg, _pm = _fake_env(sidebar_items=[info])
        with patch(
            "app.plugins.registries.ui_plugin_registry.UIPluginRegistry.get_instance",
            return_value=reg,
        ):
            api = _plugin_entries(host=MagicMock(_window_id="w9"))()
            assert api["activate"]("sidebar", "solo") is True
        assert seen["window_id"] == "w9"
        assert seen["main_widget"] is not None
