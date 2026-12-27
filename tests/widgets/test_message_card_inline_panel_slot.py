# -*- coding: utf-8 -*-
"""MessageCard 通用内嵌面板槽位（ensure / remove / 高度锚定）

覆盖：未注册返回 None / 注册后创建并挂进气泡布局 / 幂等 / 移除 / 高度变化上报 /
插件卸载（registry.detach）链路。真实 MessageCard 构造，起 QApplication 后运行。
"""

import pytest

pytest.importorskip("PyQt5.QtWidgets")

from PyQt5.QtCore import pyqtSignal  # noqa: E402
from PyQt5.QtWidgets import QWidget  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def registry(monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    reg = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", reg)
    monkeypatch.setattr(UIPluginRegistry, "get_instance", classmethod(lambda cls: reg))
    return reg


class _DemoPanel(QWidget):
    """最小内嵌面板：带 heightChanged 信号 + 可控高度。"""

    heightChanged = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fixed_h = 40

    def sizeHint(self):
        from PyQt5.QtCore import QSize

        return QSize(100, self._fixed_h)

    def set_demo_height(self, h):
        self._fixed_h = h
        self.heightChanged.emit()


@pytest.fixture()
def card(qapp):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    c = MessageCard(role="assistant", animate_entry=False)
    yield c
    c.deleteLater()


def test_missing_registration_returns_none(card, registry):
    assert card.ensure_inline_panel("nope") is None
    assert card.get_inline_panel("nope") is None


def test_ensure_creates_and_mounts(card, registry):
    registry.register_card_inline_panel("demo", "panel", _DemoPanel)

    panel = card.ensure_inline_panel("panel")

    assert isinstance(panel, _DemoPanel)
    assert card.get_inline_panel("panel") is panel
    lay = card._assistant_bubble.layout()
    assert lay.indexOf(panel) >= 0


def test_open_reply_preserves_panel_through_status_changes(card, registry):
    registry.register_card_inline_panel("demo", "panel", _DemoPanel)
    panel = card.ensure_inline_panel("panel")
    bubble = card._assistant_bubble
    assert bubble._color.alpha() == bubble._border_color.alpha() == 0

    card._on_webengine_context_lost()
    assert bubble._border_color.alpha() > 0
    card._on_webengine_context_restored()
    assert bubble._color.alpha() == bubble._border_color.alpha() == 0
    assert bubble.layout().indexOf(panel) > bubble.layout().indexOf(card._viewer_container)


def test_open_reply_keeps_custom_panels_on_theme_refresh(card, registry):
    registry.register_card_inline_panel("demo", "plain", _DemoPanel)
    panel = card.ensure_inline_panel("plain")
    card.refresh_theme()
    assert card.get_inline_panel("plain") is panel
    assert card.ensure_inline_panel("plain") is panel
    assert card._assistant_bubble._color.alpha() == 0


def test_open_reply_header_keeps_summary_beside_title(qtbot):
    from plugins.qt_frontend.widgets.inline_disclosure import InlinePanelHeader

    header = InlinePanelHeader("任务列表", "todo")
    qtbot.addWidget(header)
    header.set_extra("2/3 已完成")
    header.resize(720, header.sizeHint().height())
    header.show()
    assert header._extra_label.x() == header._title_label.geometry().right() + 1 + header.layout().spacing()
    assert header.disclosure.x() > header.width() - 50
    assert header.disclosure.accessibleDescription() == "2/3 已完成"
    header.set_extra("")
    assert not header.disclosure.accessibleDescription()


def test_header_click_on_rich_summary_toggles(qtbot):
    """富文本摘要 QLabel 不能吞掉点击；点摘要与点标题一样切换折叠。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest

    from plugins.qt_frontend.widgets.inline_disclosure import InlinePanelSection

    class _RichSummary(QWidget):
        heightChanged = pyqtSignal()
        summaryChanged = pyqtSignal()

        def panel_summary(self):
            return {
                "html": "1 个文件&nbsp;&nbsp; <span style='color: #217348'>+48</span>",
                "description": "1 个文件，新增 48 行，删除 0 行",
            }

    host = QWidget()
    qtbot.addWidget(host)
    section = InlinePanelSection(_RichSummary(host), "更改", "差异对比", collapsed=False, parent=host)
    host.resize(480, 160)
    host.show()
    QTest.mouseClick(section.header._extra_label, Qt.LeftButton)
    assert section.collapsed
    assert section.header._extra_label.toolTip() == "1 个文件，新增 48 行，删除 0 行"
    QTest.mouseClick(section.header._extra_label, Qt.LeftButton)
    assert not section.collapsed


def test_ensure_is_idempotent(card, registry):
    registry.register_card_inline_panel("demo", "panel", _DemoPanel)

    first = card.ensure_inline_panel("panel")
    second = card.ensure_inline_panel("panel")

    assert first is second
    lay = card._assistant_bubble.layout()
    assert sum(1 for i in range(lay.count()) if lay.itemAt(i).widget() is first) == 1


def test_remove_inline_panel_unmounts(card, registry):
    registry.register_card_inline_panel("demo", "panel", _DemoPanel)
    panel = card.ensure_inline_panel("panel")
    lay = card._assistant_bubble.layout()

    card.remove_inline_panel("panel")

    assert card.get_inline_panel("panel") is None
    assert lay.indexOf(panel) < 0


def test_height_change_reports_anchor_delta(card):
    """记账逻辑：可见面板按实际占高差累加 _last_height_delta（不依赖真实显示链）。"""

    class _VisiblePanel:
        def __init__(self, h):
            self._h = h

        def isVisible(self):
            return True

        def sizeHint(self):
            return self

        def height(self):
            return self._h

    fake = _VisiblePanel(40)
    card._inline_panels["panel"] = fake
    card._on_inline_panel_height_changed("panel")  # 基线
    card._last_height_delta = 0

    fake._h = 90
    card._on_inline_panel_height_changed("panel")

    assert card._last_height_delta == 50


def test_hidden_panel_reports_zero(card):
    """隐藏面板不记账（高度未参与布局，不应触发外层锚定补偿）。"""

    class _HiddenPanel:
        def isVisible(self):
            return False

        def sizeHint(self):
            return self

        def height(self):
            return 120

    card._inline_panels["panel"] = _HiddenPanel()
    card._last_height_delta = 0

    card._on_inline_panel_height_changed("panel")

    assert card._last_height_delta == 0


def test_detach_from_registry_removes_from_card(card, registry):
    registry.register_card_inline_panel("demo", "panel", _DemoPanel)
    host = type("_Host", (), {})()
    host._current_assistant_card = card
    host._find_latest_assistant_card = lambda: card

    assert registry.attach_card_inline_panel("panel", main_widget=host) is not None
    registry.detach_card_inline_panel("panel")

    assert card.get_inline_panel("panel") is None


def test_hydrate_restores_history_on_real_card(card, registry):
    """真实卡片：会话重载回填把 loader 返回的条目灌进面板并挂到气泡布局。"""

    class _RestorePanel(_DemoPanel):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.items = []

        def restore_items(self, items):
            self.items.extend(items)

    registry.register_card_inline_panel(
        "demo",
        "panel",
        _RestorePanel,
        history_loader=lambda batch, host: [{"task_id": "t1"}] if batch else [],
    )

    registry.hydrate_inline_panels(card, [{"role": "tool", "name": "subagent_para"}])

    panel = card.get_inline_panel("panel")
    assert isinstance(panel, _RestorePanel)
    assert panel.items == [{"task_id": "t1"}]
    assert card._assistant_bubble.layout().indexOf(panel) >= 0


def test_hydrate_empty_batch_leaves_card_clean(card, registry):
    """loader 返回空：不创建空面板（历史卡不应凭空多出一块空白区）。"""
    registry.register_card_inline_panel("demo", "panel", _DemoPanel, history_loader=lambda batch, host: [])

    registry.hydrate_inline_panels(card, [])

    assert card.get_inline_panel("panel") is None


def test_panels_stay_ordered_on_late_arrival_and_reattach(card, registry):
    for name, order in (("todo", 10), ("review", 110), ("changes", 30), ("extra", 30), ("artifacts", 20)):
        registry.register_card_inline_panel(name, name, _DemoPanel, order=order)
    panels = {key: card.ensure_inline_panel(key) for key in ("review", "extra", "changes", "artifacts", "todo")}
    layout = card._assistant_bubble.layout()
    expected = [
        card._viewer_container,
        panels["todo"],
        panels["artifacts"],
        panels["changes"],
        panels["extra"],
        panels["review"],
    ]
    assert [layout.itemAt(i).widget() for i in range(layout.count())] == expected
    layout.removeWidget(panels["changes"])
    layout.removeWidget(panels["todo"])
    assert card.ensure_inline_panel("changes") is panels["changes"]
    assert card.ensure_inline_panel("todo") is panels["todo"]
    assert [layout.itemAt(i).widget() for i in range(layout.count())] == expected


def test_registered_title_wraps_plain_qt_content(card, registry):
    from PyQt5.QtWidgets import QLabel

    class Report(QLabel):
        summaryChanged = pyqtSignal()

        def panel_summary(self):
            return self.text()

        def restore_items(self, items):
            self.setText(str(len(items)))
            self.summaryChanged.emit()

    registry.register_card_inline_panel(
        "demo", "report", Report, title="报告", history_loader=lambda batch, host: batch,
    )
    registry.hydrate_inline_panels(card, ["first", "second"])
    content = card.get_inline_panel("report")
    assert isinstance(content, Report)
    section = content.parentWidget()
    assert section.header._title_label.text() == "报告"
    assert section.header._icon_label.isHidden()
    assert section.header._extra_label.text() == "2"
    assert section.collapsed and content.isHidden()
    section.header.disclosure.click()
    registry.hydrate_inline_panels(card, ["updated"])
    assert card.ensure_inline_panel("report") is content
    assert section.header._extra_label.text() == "1"
    assert not section.collapsed and not content.isHidden()
    section.refresh_style()
    layout = card._assistant_bubble.layout()
    assert layout.indexOf(section) >= 0
    card.remove_inline_panel("report")
    assert layout.indexOf(section) == -1 and card.get_inline_panel("report") is None


def test_reply_panel_choice_survives_reload_and_late_artifacts(registry, qtbot, tmp_path, monkeypatch):
    from importlib import import_module

    from plugins.foundation.utils import app_state
    from plugins.qt_frontend.widgets.message_card import MessageCard

    monkeypatch.setattr(app_state, "_cache", None)
    monkeypatch.setattr(app_state, "_state_file", lambda: tmp_path / "view.json")
    registry.register_card_inline_panel(
        "core", "todo", import_module("plugins.system-core.ui.todo_panel").InlineTodoPanel, order=10
    )
    registry.register_card_inline_panel(
        "outputs",
        "artifacts",
        import_module("plugins.artifacts-manager.ui.artifact_panel").InlineArtifactPanel,
        order=20,
    )
    registry.register_card_inline_panel(
        "agents", "agents", import_module("plugins.system-subagent.ui.run_panel").SubAgentRunPanel, order=110
    )

    def fresh_card():
        # 强制从磁盘读取，按运行时可能出现的逆序挂载。
        monkeypatch.setattr(app_state, "_cache", None)
        card = MessageCard(role="assistant", animate_entry=False)
        qtbot.addWidget(card)
        card.ensure_inline_panel("agents").add_task("id", "build", "构建")
        card.ensure_inline_panel("todo").update_todos([dict(status="pending", content="构建")])
        return card

    def add_output(card):
        panel = card.ensure_inline_panel("artifacts")
        panel.update_items([{"path": str(tmp_path / "build.html")}])
        return panel

    first = fresh_card()
    group = first._reply_panels
    assert group.active == "agents"
    add_output(first)
    group.tabs["artifacts"].click()
    assert group.active == "artifacts"
    second = fresh_card()
    group = second._reply_panels
    assert group.active == "agents"
    output = add_output(second)
    assert group.active == "artifacts"
    assert output._header.isHidden() and not output._list_wrap.isHidden()
    group.flatten.click()
    third = fresh_card()
    group = third._reply_panels
    assert group.flat and all(not page.isHidden() for page in group.pages.values())
    add_output(third)
    group.fold.click()
    fourth = fresh_card()
    group = fourth._reply_panels
    assert not group.flat and not group.active
    group.fold.click()
    assert group.flat
    add_output(fourth)
    group.flatten.click()
    assert not group.flat and group.active == "artifacts"
    fourth.remove_inline_panel("artifacts")
    assert group.active == "agents"
    add_output(fourth)
    assert group.active == "artifacts"
    group.tabs["artifacts"].click()
    assert fresh_card()._reply_panels.active is None


def test_reply_motion_resumes_from_current_frame(card, registry, qtbot, monkeypatch, tmp_path):
    from PyQt5.QtWidgets import QWIDGETSIZE_MAX

    from plugins.foundation.utils import app_state
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    monkeypatch.setattr(app_state, "_cache", {})
    monkeypatch.setattr(app_state, "_state_file", lambda: tmp_path / "view.json")

    class Report(_DemoPanel):
        def inline_tab(self):
            return dict(title="报告", count="1", icon="Search", summary="报告")

    for key in ("alpha", "beta"):
        registry.register_card_inline_panel("demo", key, Report, title="报告")
        card.ensure_inline_panel(key)
    card.resize(600, 540)
    card.show()
    group = card._reply_panels
    qtbot.waitUntil(group.isVisible)
    motion = group._motion
    a, b = group.pages.values()

    def advance(fraction):
        motion.setCurrentTime(round(motion.duration() * fraction))
        group.layout().activate()

    group.tabs["alpha"].click()
    advance(0.25)
    assert 0 < a.height() < a.sizeHint().height()
    alpha, beta = group.tabs.values()
    assert 0 < alpha._selection == group.fold._progress < 1 and beta._selection == 0
    midway = a.height(), group.fold._progress
    assert 0 < midway[1] < 1
    group.fold.click()
    assert (a.height(), group.fold._progress) == midway
    assert alpha._selection == midway[1]
    advance(0.25)
    assert 0 < a.height() < midway[0]
    group.fold.click()
    advance(1)
    qtbot.waitUntil(lambda: a.height() == a.sizeHint().height(), timeout=500)
    assert a.isVisible() and a.maximumHeight() == QWIDGETSIZE_MAX and group.fold._progress == 1

    group.tabs["beta"].click()
    advance(0.25)
    assert a.isVisible() and b.isVisible() and 0 < a.height() < a.sizeHint().height()
    assert 0 < beta._selection < alpha._selection < 1
    assert alpha._selection + beta._selection == pytest.approx(1)
    assert abs(a.height() + b.height() - a.sizeHint().height()) <= 1
    assert group.panel("alpha").height() == group.panel("beta").height() == 40
    assert group.panel("alpha").y() < 0
    elapsed = motion.currentTime()
    card.get_inline_panel("beta").set_demo_height(110)
    assert motion.currentTime() == elapsed
    advance(1)
    assert a.isHidden() and b.isVisible() and b.maximumHeight() == QWIDGETSIZE_MAX

    group.flatten.click()
    advance(0.25)
    assert 0 < a.height() < a.sizeHint().height()
    card.remove_inline_panel("alpha")
    advance(1)
    assert not group.flat and group.active == "beta" and b.isVisible()
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
    group.fold.click()
    assert b.isHidden() and not group._heights and group.fold._progress == 0
    assert beta._selection == 0
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    beta.click()
    advance(0.25)
    group.hide()
    assert not group._heights and beta._selection == 1 and not motion.state()
    group.show()
    assert b.isVisible() and b.maximumHeight() == QWIDGETSIZE_MAX
