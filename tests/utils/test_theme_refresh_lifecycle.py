"""主题刷新目标生命周期、深浅模式同步及消息卡派生色。"""

import weakref
from types import SimpleNamespace

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils import theme_mode
from plugins.qt_frontend.utils.theme_manager import ThemeManager


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.setattr(ThemeManager, "_instance", None)
    return ThemeManager()


class _Target(QWidget):
    calls = 0

    def refresh_theme(self):
        self.calls += 1


def test_expired_targets_release_registration_before_any_theme_change(manager, qapp):
    kept = _Target()
    manager.register_refresh_target(kept)
    manager.register_refresh_target(kept)
    for _ in range(300):
        target = _Target()
        manager.register_refresh_target(target)
        ref = weakref.ref(target)
        del target
        assert ref() is None
    assert len(manager._refresh_targets) == 1
    manager.refresh_registered_targets()
    assert kept.calls == 1
    manager.unregister_refresh_target(kept)
    manager.unregister_refresh_target(kept)
    assert not manager._refresh_targets


def test_deleted_qt_object_is_pruned_even_if_python_wrapper_survives(manager, qapp):
    target = _Target()
    manager.register_refresh_target(target)
    target.deleteLater()
    QCoreApplication.sendPostedEvents(target, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(target)
    manager.refresh_registered_targets()
    assert target.calls == 0
    assert not manager._refresh_targets


def test_dispatch_respects_unsubscribe_new_targets_and_identity(manager):
    calls = []

    class Target:
        def __init__(self, name):
            self.name = name

        def __eq__(self, other):
            return True

        def refresh_theme(self):
            calls.append(self.name)
            if self is first:
                manager.unregister_refresh_target(removed)
                manager.register_refresh_target(added)

    first, removed, last, added = map(Target, ("first", "removed", "last", "added"))
    for target in (first, removed, last, first):
        manager.register_refresh_target(target)
    manager.refresh_registered_targets()
    assert calls == ["first", "last"]
    manager.refresh_registered_targets(exclude=(last,))
    assert calls == ["first", "last", "first", "added"]


def test_hidden_target_without_host_refreshes_immediately(manager):
    class Detached:
        _theme_needs_refresh = True
        calls = 0

        def isVisible(self):
            return False

        def window(self):
            return None

        def refresh_theme(self):
            self.calls += 1

    tab = Detached()
    manager.register_refresh_target(tab)
    manager.refresh_registered_targets()
    assert tab.calls == 1
    assert not tab._theme_needs_refresh


def test_hidden_tab_with_pending_full_refresh_stays_pending(manager, qtbot):
    top = QWidget()
    qtbot.addWidget(top)
    tab = _Target(top)
    tab._theme_needs_refresh = True
    tab.hide()
    top.show()
    manager.register_refresh_target(tab)
    manager.refresh_registered_targets()
    assert tab.calls == 0
    assert tab._theme_needs_refresh and tab._theme_needs_refresh_scope is None
    tab.show()
    manager.refresh_registered_targets()
    assert tab.calls == 1
    assert not tab._theme_needs_refresh


@pytest.mark.parametrize("color,light", [("#012", True), ("123456", True), ("nothex", False), (None, False)])
def test_infer_mode_handles_short_hex_and_incomplete_user_colors(manager, monkeypatch, color, light):
    monkeypatch.setattr(manager, "get_theme", lambda _: {"colors": {"text_primary": color}})
    assert manager.is_light_theme("custom") is light


@pytest.mark.parametrize("accent,rgb", [("#2563eb", "37, 99, 235"), ("#abc", "170, 187, 204"), ("?", "100, 198, 255")])
def test_refresh_accent_matches_initial_message_and_chart(monkeypatch, qapp, accent, rgb):
    from plugins.qt_frontend.utils import design_tokens
    from plugins.qt_frontend.utils.theme_manager import _card_palette
    from plugins.qt_frontend.utils.theme_refresh import _build_css_var_js
    from plugins.qt_frontend.widgets.card_render_core import _accent_rgba
    from plugins.qt_frontend.widgets.cards.settings.chart_viewer_card import _svg_theme_css_vars

    theme = _card_palette({"accent": accent})
    monkeypatch.setattr(design_tokens, "current_theme", lambda: theme)
    js = _build_css_var_js(theme, is_light=True)
    css = _svg_theme_css_vars(is_dark=False)
    for token, alpha in (("--accent-glow", 0.1), ("--accent-border-weak", 0.22)):
        expected = f"rgba({rgb}, {alpha})"
        assert _accent_rgba(accent, alpha) == expected
        assert f"{token}: {expected}" in css
        assert f"setProperty('{token}','{expected}')" in js


def test_single_change_publishes_one_consistent_theme_identity(manager, monkeypatch):
    from plugins.qt_frontend import dependencies
    from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator

    choices = iter(("night", "day", "dusk"))
    events = []
    observed = []
    monkeypatch.setattr(manager, "get_current_theme_id", lambda: next(choices))
    monkeypatch.setattr(manager, "get_theme", lambda key: {"name": key.title(), "mode": "dark"})
    monkeypatch.setattr(ThemeRefreshCoordinator, "should_skip", observed.append)
    monkeypatch.setattr(ThemeRefreshCoordinator, "bump_appearance_epoch", lambda: None)
    monkeypatch.setattr(dependencies, "event_bus", lambda: SimpleNamespace(publish=lambda _, **kw: events.append(kw)))
    manager.on_theme_changed()
    assert observed == ["night"]
    assert events == [{"theme_id": "night", "theme_name": "Night", "is_dark": True}]


def test_css_rebuild_during_theme_change_cannot_retain_an_obsolete_script(monkeypatch):
    from plugins.qt_frontend.utils import theme_refresh

    class Coordinator(theme_refresh.ThemeRefreshCoordinator):
        pass

    class Script(str):
        pass

    def build(theme, is_light):
        if not is_light:
            Coordinator.on_theme_changed("light")
            Coordinator.get_or_build_js({}, True)
        return Script("light" if is_light else "dark")

    monkeypatch.setattr(theme_refresh, "_build_css_var_js", build)
    Coordinator.on_theme_changed("dark")
    old = Coordinator.get_or_build_js({}, False)
    assert old == "dark"
    ref = weakref.ref(old)
    del old
    assert ref() is None
    assert Coordinator.get_or_build_js({}, True) == "light"


def test_manual_mode_does_not_probe_and_auto_rechecks_against_applied_mode(qapp, monkeypatch):
    cfg = SimpleNamespace(ui_theme_mode=SimpleNamespace(value="dark"), ui_light_mode=SimpleNamespace(value=False))
    probes, refreshed = [], []
    monkeypatch.setattr(theme_mode, "_watcher", None)
    monkeypatch.setattr(theme_mode, "_settings", lambda: cfg)
    monkeypatch.setattr(theme_mode, "apply_light", lambda value: setattr(cfg.ui_light_mode, "value", value))
    monkeypatch.setattr(theme_mode, "broadcast_theme_refresh", lambda: refreshed.append(cfg.ui_light_mode.value))
    monkeypatch.setattr(theme_mode.system_theme, "system_prefers_light", lambda: probes.append(True) or True)
    try:
        theme_mode.sync_watcher()
        assert probes == []
        # 系统偏好在首次探测失败后恢复，不得在启动轮询时吞掉新结果。
        cfg.ui_theme_mode.value = "auto"
        theme_mode.sync_watcher()
        watcher = theme_mode._watcher
        assert watcher is not None and watcher._timer.isActive()
        watcher._poll()
        watcher._poll()
        assert refreshed == [True]
        cfg.ui_theme_mode.value = "dark"
        theme_mode.sync_watcher()
        assert not watcher._timer.isActive()
    finally:
        if theme_mode._watcher is not None:
            theme_mode._watcher.set_active(False)
            theme_mode._watcher.deleteLater()
