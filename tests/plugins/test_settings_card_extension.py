# -*- coding: utf-8 -*-
"""D5: 设置卡片扩展点（registry + LLMSettingsCard 消费）

不变量：
- 注册 settings card → get_settings_cards() 返回
- rebuild_plugin_cards：实例化 widget_class 加入分区；无注册时分区隐藏（行为零变化）
- 重建幂等：重复调用不产生重复卡片
"""

import pytest
from PyQt5.QtWidgets import QLabel, QVBoxLayout, QWidget

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry



def _vis_spy(w):
    """记录 setVisible 调用（桩无窗口层级，isVisible 恒 False 不可断言）"""
    orig = w.setVisible
    w._vis_calls = []

    def _setVisible(v):
        w._vis_calls.append(v)
        orig(v)

    w.setVisible = _setVisible
    return w

@pytest.fixture()
def settings_card(qtbot):
    """轻量设置卡骨架：插件分区可见性 spy + 假插件页（避免构造完整 LLMSettingsCard）

    2026-11-07 起插件页改为 PluginSettingsPage（主从结构），rebuild_plugin_cards
    不再实例化各插件设置卡，改为刷新页面；自定义设置卡在页面详情里实例化，
    由 tests/widgets/test_plugin_settings_page.py 覆盖。
    """
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    class _FakePage:
        def __init__(self):
            self.reloads = 0
            self.last_force = None

        def reload(self, force=False):
            self.reloads += 1
            self.last_force = force

    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card._plugin_cards_widget = _vis_spy(QWidget())
    card._plugin_cards_widget.setLayout(QVBoxLayout())
    card._tab_buttons = {"plugins": _vis_spy(QLabel("插件设置"))}
    card._nav_buttons = card._tab_buttons
    card._plugin_cards_built = True
    card._page_ready = set()
    card.pluginSettingsPage = _FakePage()
    card._sync_plugin_tabs = lambda: None
    card._has_plugins = True
    card._sync_plugin_nav_visibility = lambda: _apply_visibility(card)
    qtbot.addWidget(card._plugin_cards_widget)
    qtbot.addWidget(card._tab_buttons["plugins"])
    return card


def _apply_visibility(card):
    """按 card._has_plugins 同步可见性，语义与真实实现一致"""
    card._plugin_cards_widget.setVisible(card._has_plugins)
    card._tab_buttons["plugins"].setVisible(card._has_plugins)
    return card._has_plugins


def test_registry_settings_cards(fresh_registry):
    class _FakeCard:
        pass

    fresh_registry.register_settings_card("demo", "card-1", "插件设置卡", _FakeCard)
    cards = fresh_registry.get_settings_cards()
    assert len(cards) == 1
    assert cards[0].card_id == "card-1" and cards[0].widget_class is _FakeCard


def test_rebuild_refreshes_plugin_page(qtbot, settings_card, fresh_registry):
    """有插件 → 刷新插件页 + 分区与导航项收到显示指令"""
    settings_card.rebuild_plugin_cards(force=True)
    assert settings_card.pluginSettingsPage.reloads == 1
    assert settings_card.pluginSettingsPage.last_force is True
    assert settings_card._plugin_cards_widget._vis_calls[-1] is True
    assert settings_card._tab_buttons["plugins"]._vis_calls[-1] is True


def test_rebuild_hidden_when_no_plugins(qtbot, settings_card, fresh_registry):
    """无插件 → 分区与导航项均隐藏，且不触发页面刷新"""
    settings_card._has_plugins = False
    settings_card._plugin_cards_widget.setVisible(True)
    settings_card._tab_buttons["plugins"].setVisible(True)
    settings_card.rebuild_plugin_cards(force=True)
    assert settings_card.pluginSettingsPage.reloads == 0
    assert settings_card._plugin_cards_widget._vis_calls[-1] is False
    assert settings_card._tab_buttons["plugins"]._vis_calls[-1] is False


def test_rebuild_idempotent(qtbot, settings_card, fresh_registry):
    """重复调用不重复刷新副作用；插件清空后分区隐藏"""
    settings_card.rebuild_plugin_cards(force=True)
    settings_card.rebuild_plugin_cards(force=True)
    assert settings_card.pluginSettingsPage.reloads == 2

    settings_card._has_plugins = False
    settings_card.rebuild_plugin_cards(force=True)
    assert settings_card._plugin_cards_widget._vis_calls[-1] is False
    assert settings_card._tab_buttons["plugins"]._vis_calls[-1] is False


def test_rebuild_exception_safe(qtbot, settings_card, fresh_registry):
    """页面刷新抛异常 → 不向上传播（设置卡其他分区不受影响）"""
    def _boom(force=False):
        raise RuntimeError("boom")

    settings_card.pluginSettingsPage.reload = _boom
    settings_card.rebuild_plugin_cards(force=True)  # 不应抛异常
    assert settings_card._plugin_cards_widget._vis_calls[-1] is True


class _TimerSpy:
    def __init__(self):
        self.started = False

    def start(self):
        self.started = True


def test_hidden_hot_reload_marks_pending(qtbot, settings_card):
    """热重载时面板不可见：事件置脏，下次打开升级为强制重建

    回归背景（2026-12-08）：原实现不可见直接 return，事件丢失；下次打开设置
    走非 force reload，清单签名不变（插件设置卡实现/config_schema 不在签名里）
    → 插件设置停在旧内容。
    """
    settings_card.isVisible = lambda: False
    settings_card._on_plugin_changed({"ui": True})
    assert settings_card._plugin_refresh_pending is True
    settings_card.rebuild_plugin_cards()
    assert settings_card.pluginSettingsPage.last_force is True
    assert settings_card._plugin_refresh_pending is False


def test_visible_hot_reload_keeps_pending_clear(qtbot, settings_card):
    """面板可见时走 350ms 去抖，不置脏（避免每次打开都全量重建）"""
    settings_card.isVisible = lambda: True
    settings_card._hot_reload_timer = _TimerSpy()
    settings_card._on_plugin_changed({"ui": True})
    assert settings_card._plugin_refresh_pending is False
    assert settings_card._hot_reload_timer.started is True


def test_debounced_refresh_hidden_marks_pending(qtbot, settings_card):
    """去抖窗口内面板被关掉：同样置脏，不丢事件"""
    settings_card.isVisible = lambda: False
    settings_card._refresh_after_hot_reload()
    assert settings_card._plugin_refresh_pending is True


# ---------- Phase E：section 分区 ----------


class TestSettingsCardSection:
    def test_default_section_plugins(self, fresh_registry):
        class _Card:
            pass

        fresh_registry.register_settings_card("demo", "c1", "T", _Card)
        assert fresh_registry.get_settings_cards()[0].section == "plugins"
        assert fresh_registry.get_region_entries("settings:plugins")

    def test_section_routes_to_region(self, fresh_registry):
        class _Card:
            pass

        fresh_registry.register_settings_card("demo", "c2", "T", _Card, section="appearance")
        assert fresh_registry.get_region_entries("settings:appearance")
        assert not fresh_registry.get_region_entries("settings:plugins")
        # get_settings_cards 返回全量合集（兼容旧消费端）
        assert [c.card_id for c in fresh_registry.get_settings_cards()] == ["c2"]

    def test_invalid_section_rejected(self, fresh_registry):
        class _Card:
            pass

        with pytest.raises(ValueError, match="section"):
            fresh_registry.register_settings_card("demo", "c3", "T", _Card, section="nowhere")


# ---------- 设置大 tab（register_settings_tab）----------

class _FakePage(QWidget):
    """widget_class 契约桩：签名接受 parent（__new__ 桩非有效 QObject，不真正挂载）"""

    def __init__(self, parent=None):
        super().__init__(None)


def _make_sync_stub_card(qtbot):
    """设置大 tab 同步路径的 __new__ 桩：手工预置 sync 依赖的全部属性"""
    from PyQt5.QtWidgets import QFrame, QStackedWidget, QToolButton, QVBoxLayout

    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card._plugin_tab_infos = {}
    card._plugin_tab_pages = {}
    card._current_tab = "plugins"
    card._page_ready = set()
    card._nav_buttons = {}
    card._pages_stack = QStackedWidget()
    qtbot.addWidget(card._pages_stack)
    card._page_widgets = {}
    card._page_layouts = {}
    card._nav_frame = QFrame()
    qtbot.addWidget(card._nav_frame)
    body_layout = QVBoxLayout()
    anchor = QToolButton()
    qtbot.addWidget(anchor)
    body_layout.addWidget(anchor)
    card._nav_buttons["plugins"] = anchor
    card._nav_body_layout = body_layout
    plugins_page = QWidget()
    card._pages_stack.addWidget(plugins_page)  # 桩基线：plugins 页已在 stack（count 基线 1）

    def _fake_make_page():
        inner = QWidget()
        qtbot.addWidget(inner)
        inner_lay = QVBoxLayout(inner)
        page = QWidget()
        qtbot.addWidget(page)
        QVBoxLayout(page).addWidget(inner)
        return page, inner_lay

    card._make_page = _fake_make_page
    return card


class TestSettingsTabRegistry:
    def test_register_and_get(self, fresh_registry):
        fresh_registry.register_settings_tab("demo", "adv", "高级配置", _FakePage)
        tabs = fresh_registry.get_settings_tabs()
        assert len(tabs) == 1
        assert tabs[0].plugin_name == "demo" and tabs[0].tab_id == "adv"
        assert tabs[0].widget_class is _FakePage

    def test_tab_id_namespaced_per_plugin(self, fresh_registry):
        """同 tab_id 不同插件互不覆盖（key = {plugin_name}:{tab_id}）"""
        fresh_registry.register_settings_tab("a", "adv", "A", _FakePage)
        fresh_registry.register_settings_tab("b", "adv", "B", _FakePage)
        assert len(fresh_registry.get_settings_tabs()) == 2

    def test_priority_override_and_sort(self, fresh_registry):
        fresh_registry.register_settings_tab("demo", "adv", "低", _FakePage, priority=0)
        fresh_registry.register_settings_tab("demo", "adv", "高", _FakePage, priority=5)
        fresh_registry.register_settings_tab("demo", "other", "中", _FakePage, priority=2)
        tabs = fresh_registry.get_settings_tabs()
        # 同 key 高优先级覆盖；排序降序
        assert [t.title for t in tabs] == ["高", "中"]

    def test_invalid_tab_id_rejected(self, fresh_registry):
        with pytest.raises(ValueError):
            fresh_registry.register_settings_tab("demo", "", "T", _FakePage)
        with pytest.raises(ValueError):
            fresh_registry.register_settings_tab("demo", "a:b", "T", _FakePage)

    def test_unload_cleans_tabs(self, fresh_registry):
        fresh_registry.register_settings_tab("demo", "adv", "T", _FakePage)
        fresh_registry.unload_plugin("demo")
        assert fresh_registry.get_settings_tabs() == []


class TestSettingsTabSync:
    def test_sync_adds_nav_without_scroll_area(self, qtbot, fresh_registry):
        card = _make_sync_stub_card(qtbot)
        fresh_registry.register_settings_tab("demo", "adv", "高级", _FakePage)
        card._sync_plugin_tabs()
        key = "tab:demo:adv"
        assert key in card._nav_buttons
        assert key not in card._page_widgets
        assert card._pages_stack.count() == 1
        assert card._plugin_tab_pages == {}
        # 按钮插在「插件」锚点之后
        layout = card._nav_body_layout
        assert layout.indexOf(card._nav_buttons[key]) == layout.indexOf(card._nav_buttons["plugins"]) + 1

    def test_lazy_build_on_first_enter(self, qtbot, fresh_registry):
        card = _make_sync_stub_card(qtbot)
        fresh_registry.register_settings_tab("demo", "adv", "高级", _FakePage)
        card._sync_plugin_tabs()
        card._ensure_page_ready("tab:demo:adv")
        assert "tab:demo:adv" in card._plugin_tab_pages
        assert card._page_layouts["tab:demo:adv"].count() == 2  # widget + stretch
        # 就绪标记已置位（第二次进入不再重建）
        assert "tab:demo:adv" in card._page_ready

    def test_sync_removes_and_falls_back_to_plugins(self, qtbot, fresh_registry):
        card = _make_sync_stub_card(qtbot)
        fresh_registry.register_settings_tab("demo", "adv", "高级", _FakePage)
        card._sync_plugin_tabs()
        key = "tab:demo:adv"
        card._ensure_page_ready(key)
        card._current_tab = key  # 模拟用户停留在该页
        fresh_registry.unload_plugin("demo")
        card._sync_plugin_tabs()
        assert key not in card._nav_buttons
        assert key not in card._page_widgets
        assert card._current_tab == "plugins"
        assert card._pages_stack.count() == 1
        assert key not in card._page_ready
        card._ensure_page_ready(key)  # 已排入队列的预热晚于卸载
        assert key not in card._page_widgets

    def test_sync_idempotent(self, qtbot, fresh_registry):
        card = _make_sync_stub_card(qtbot)
        fresh_registry.register_settings_tab("demo", "adv", "高级", _FakePage)
        card._sync_plugin_tabs()
        card._sync_plugin_tabs()
        assert card._pages_stack.count() == 1
        assert len(card._nav_buttons) == 2
        key = "tab:demo:adv"
        card._ensure_page_ready(key)
        page = card._page_widgets[key]
        card._ensure_page_ready(key)
        assert card._pages_stack.count() == 2
        assert card._page_widgets[key] is page

    def test_tab_icon_falls_back_to_plugin_manifest_icon(self, qtbot, monkeypatch, tmp_path, fresh_registry):
        """未显式传 icon 时用所属插件 manifest 图标，而非默认应用图标"""
        from PyQt5.QtCore import Qt
        from PyQt5.QtGui import QIcon, QPixmap

        from plugins.extension_host.managers.plugin_manager import PluginManager

        png = tmp_path / "plugin_icon.png"
        pix = QPixmap(18, 18)
        pix.fill(Qt.red)
        assert pix.save(str(png))

        class _Plugin:
            icon_config = {"light": png, "dark": png}

        class _PM:
            def is_initialized(self):
                return True

            def get_plugin(self, name):
                return _Plugin() if name == "demo" else None

        monkeypatch.setattr(PluginManager, "get_instance", classmethod(lambda cls: _PM()))
        card = _make_sync_stub_card(qtbot)
        fresh_registry.register_settings_tab("demo", "adv", "高级", _FakePage)
        card._sync_plugin_tabs()
        btn = card._nav_buttons["tab:demo:adv"]
        expected = QIcon(str(png)).pixmap(18, 18).toImage()
        assert btn.icon().pixmap(18, 18).toImage() == expected

    def test_tab_icon_explicit_icon_takes_precedence(self, qtbot, monkeypatch, tmp_path, fresh_registry):
        """显式传 icon 时不被插件 manifest 图标覆盖"""
        from PyQt5.QtCore import Qt
        from PyQt5.QtGui import QIcon, QPixmap

        from plugins.extension_host.managers.plugin_manager import PluginManager

        png = tmp_path / "plugin_icon.png"
        pix = QPixmap(18, 18)
        pix.fill(Qt.red)
        assert pix.save(str(png))

        class _Plugin:
            icon_config = {"light": png, "dark": png}

        class _PM:
            def is_initialized(self):
                return True

            def get_plugin(self, name):
                return _Plugin()

        monkeypatch.setattr(PluginManager, "get_instance", classmethod(lambda cls: _PM()))
        card = _make_sync_stub_card(qtbot)
        fresh_registry.register_settings_tab("demo", "adv", "高级", _FakePage, icon="copy")
        card._sync_plugin_tabs()
        btn = card._nav_buttons["tab:demo:adv"]
        expected = QIcon(str(png)).pixmap(18, 18).toImage()
        assert btn.icon().pixmap(18, 18).toImage() != expected

class TestFullwidthMode:
    """插件类页面独占全宽（2026-11-08 设计）：进插件页收起左导航，返回按钮退出

    痛点：设置导航(150~196px) + 插件列表(236px) + 详情主从并存，四栏挤压详情。
    """

    def _make_fullwidth_stub(self, qtbot, monkeypatch):
        from plugins.qt_frontend.utils.design_tokens import Animations
        from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

        # 禁动画走 setVisible 直通路径：动画模式下收起的显隐在 finished 回调，
        # 桩测试不泵动画事件，spy 断言拿不到
        monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: False))
        card = LLMSettingsCard.__new__(LLMSettingsCard)
        card._nav_frame = _vis_spy(QWidget())
        card._back_btn = _vis_spy(QWidget())
        # _set_nav_collapsed/_exit 读取的属性面：桩上缺一即抛 RuntimeError 被防御吞掉
        card._nav_full_width = 160
        card._nav_anim = None
        card._current_tab = "plugins"
        qtbot.addWidget(card._nav_frame)
        qtbot.addWidget(card._back_btn)
        return card

    def test_fullwidth_predicate(self):
        from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

        assert LLMSettingsCard._is_fullwidth_tab("plugins") is True
        assert LLMSettingsCard._is_fullwidth_tab("tab:git-panel:main") is False  # 注册 tab 保持导航可见
        assert LLMSettingsCard._is_fullwidth_tab("provider") is False
        assert LLMSettingsCard._is_fullwidth_tab("plugins_extra") is False  # 仅精确匹配

    def test_enter_plugins_hides_nav(self, qtbot, monkeypatch):
        card = self._make_fullwidth_stub(qtbot, monkeypatch)
        card._apply_fullwidth_mode("plugins")
        assert card._nav_frame._vis_calls[-1] is False
        assert card._back_btn._vis_calls[-1] is True

    def test_plugin_registered_tab_keeps_nav(self, qtbot, monkeypatch):
        """注册大 tab 不收导航、不显返回按钮（2026-11-08 用户反馈）"""
        card = self._make_fullwidth_stub(qtbot, monkeypatch)
        card._nav_frame.setVisible(True)
        card._nav_frame._vis_calls.clear()
        card._apply_fullwidth_mode("tab:demo:adv")
        assert card._nav_frame._vis_calls[-1] is True
        assert card._back_btn._vis_calls[-1] is False

    def test_normal_tab_restores_nav(self, qtbot, monkeypatch):
        card = self._make_fullwidth_stub(qtbot, monkeypatch)
        card._apply_fullwidth_mode("provider")
        assert card._nav_frame._vis_calls[-1] is True
        assert card._back_btn._vis_calls[-1] is False

    def test_exit_restores_nav(self, qtbot, monkeypatch):
        card = self._make_fullwidth_stub(qtbot, monkeypatch)
        card._apply_fullwidth_mode("plugins")
        card._exit_fullwidth_mode()
        assert card._nav_frame._vis_calls[-1] is True
        assert card._back_btn._vis_calls[-1] is False

    def test_stub_without_widgets_safe(self, qtbot):
        """__new__ 桩缺 _nav_frame/_back_btn 时收起/恢复不抛异常"""
        from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

        card = LLMSettingsCard.__new__(LLMSettingsCard)
        card._apply_fullwidth_mode("plugins")
        card._exit_fullwidth_mode()

    def test_collapse_animation_completes(self, qtbot, monkeypatch):
        """动画路径：收起后导航隐藏且宽度恢复，展开后回到正常宽

        防回归点：动画 finished 回调若丢了 setFixedWidth 恢复，导航会卡在
        maximumWidth=0，下次展开起点坏掉（宽度动画最常见的烂尾形态）。
        """
        from plugins.qt_frontend.utils.design_tokens import Animations
        from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

        monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: True))
        card = LLMSettingsCard.__new__(LLMSettingsCard)
        card._nav_frame = QWidget()
        card._nav_frame.setFixedWidth(160)
        card._nav_frame.show()  # 幂等守卫以 isVisible 判状态，无父级的桩需先 show
        card._back_btn = QWidget()
        card._nav_full_width = 160
        card._nav_anim = None
        card._current_tab = "plugins"
        qtbot.addWidget(card._nav_frame)
        qtbot.addWidget(card._back_btn)

        card._apply_fullwidth_mode("plugins")
        qtbot.wait(400)  # NORMAL_MS=200 动画 + 余量
        assert card._nav_frame.isHidden()
        assert card._nav_frame.maximumWidth() == 160

        card._exit_fullwidth_mode()
        qtbot.wait(400)
        assert not card._nav_frame.isHidden()
        assert card._nav_frame.maximumWidth() == 160

        # 幂等：已展开状态下再切普通 tab 不重放动画（宽度不被置 0）
        card._apply_fullwidth_mode("provider")
        qtbot.wait(60)
        assert not card._nav_frame.isHidden()
        assert card._nav_frame.maximumWidth() == 160

    def test_reverse_plugin_nav_from_current_width(self, qtbot, monkeypatch):
        from PyQt5.QtCore import QPropertyAnimation
        from plugins.qt_frontend.utils.design_tokens import Animations

        card = self._make_fullwidth_stub(qtbot, monkeypatch)
        monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
        nav = card._nav_frame
        nav.setFixedWidth(160)
        nav.show()
        card._set_nav_collapsed(True)
        anim = card._nav_anim
        anim.setCurrentTime(anim.duration() // 2)
        w = nav.width()
        assert 0 < w < 160
        card._set_nav_collapsed(False)
        assert nav.width() == w
        assert anim.startValue() == w
        for _ in range(5):
            card._set_nav_collapsed(True)
            card._set_nav_collapsed(False)
        assert len(nav.findChildren(QPropertyAnimation)) == 1
        card._set_nav_collapsed(False, animate=False)
        assert nav.width() == 160


if __name__ == "__main__":
    import sys

    import pytest

    sys.exit(pytest.main([__file__, "-v"]))
