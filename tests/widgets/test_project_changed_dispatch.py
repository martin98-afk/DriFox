# -*- coding: utf-8 -*-
"""项目切换联动（EV_PROJECT_CHANGED 派发助手）测试"""

from plugins.qt_frontend.utils.project_changed import dispatch_project_changed, is_active_window


class _Sensitive:
    """实现了可选协议的卡片"""

    def __init__(self):
        self.calls = []

    def on_project_changed(self, project: str = "", workdir: str = "", window_id: str = "") -> None:
        self.calls.append((project, workdir, window_id))


class _Insensitive:
    """未实现可选协议的卡片"""


class _Boom:
    def on_project_changed(self, project: str = "", workdir: str = "", window_id: str = "") -> None:
        raise ValueError("boom")


def test_dispatch_calls_sensitive_widget():
    widget = _Sensitive()
    assert dispatch_project_changed(widget, project="项目A", workdir="D:/a", window_id="win_1") is True
    assert widget.calls == [("项目A", "D:/a", "win_1")]


def test_dispatch_skips_widget_without_protocol():
    assert dispatch_project_changed(_Insensitive(), project="项目A") is False


def test_dispatch_isolates_exception():
    """单卡异常不得向上冒泡（否则一个插件炸掉整条广播）"""
    assert dispatch_project_changed(_Boom(), project="项目A") is False


def test_is_active_window_passes_through_without_tab_manager(monkeypatch):
    import plugins.qt_frontend.widgets.tab_manager_window as tmw

    monkeypatch.setattr(tmw.TabManagerWindow, "get_instance", staticmethod(lambda: None))
    assert is_active_window("win_x") is True


def test_is_active_window_filters_background_window(monkeypatch):
    import plugins.qt_frontend.widgets.tab_manager_window as tmw

    class _Win:
        _window_id = "win_active"

    class _TM:
        @staticmethod
        def get_current_window():
            return _Win()

    monkeypatch.setattr(tmw.TabManagerWindow, "get_instance", staticmethod(lambda: _TM()))
    assert is_active_window("win_active") is True
    assert is_active_window("win_other") is False
    assert is_active_window("") is True  # 空 window_id 放行


def test_publish_project_changed_dedupes(monkeypatch):
    """同 (project, workdir) 重复同步只发一次；变化即发"""
    from plugins.foundation.infra import ui_event_bus as bus_mod
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    published = []

    class _Bus:
        def publish(self, event, **payload):
            published.append((event, payload))

    monkeypatch.setattr(bus_mod.UIEventBus, "get_instance", staticmethod(lambda: _Bus()))

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)  # 不跑 __init__，避免真实控件
    win._window_id = "win_1"
    win._last_project_ctx = None

    OpenAIChatToolWindow._publish_project_changed(win, "项目A", "D:/a")
    OpenAIChatToolWindow._publish_project_changed(win, "项目A", "D:/a")  # 去重
    OpenAIChatToolWindow._publish_project_changed(win, "项目B", "D:/b")  # 变化

    assert [p[1]["project"] for p in published] == ["项目A", "项目B"]
    assert published[0][0] == bus_mod.EV_PROJECT_CHANGED
    assert published[0][1]["workdir"] == "D:/a"
    assert published[0][1]["window_id"] == "win_1"


def test_workbench_panel_dispatches_current_page(qapp, monkeypatch):
    """面板只对当前页派发；非当前页由切页 refresh_data 补刷"""
    import plugins.qt_frontend.widgets.workbench_panel as wbp

    panel = wbp.WorkbenchPanel.__new__(wbp.WorkbenchPanel)
    wbp.QWidget.__init__(panel)  # 保留有效 Qt 对象，只省略工作台的业务初始化
    calls = []

    class _Page:
        def on_project_changed(self, project="", workdir="", window_id=""):
            calls.append(("page", project))

    class _Stack:
        @staticmethod
        def currentWidget():
            return _Page()

    panel._stack = _Stack()
    monkeypatch.setattr("plugins.qt_frontend.utils.project_changed.is_active_window", lambda _wid: True)

    wbp.WorkbenchPanel._on_project_changed_event(
        panel, {"project": "项目B", "workdir": "D:/b", "window_id": "w1"}
    )
    assert calls == [("page", "项目B")]


def test_workbench_panel_skips_background_window(qapp, monkeypatch):
    """非活跃窗口的变更不派发（切回该窗口时由显示路径补刷）"""
    import plugins.qt_frontend.widgets.workbench_panel as wbp

    panel = wbp.WorkbenchPanel.__new__(wbp.WorkbenchPanel)
    wbp.QWidget.__init__(panel)  # 保留有效 Qt 对象，只省略工作台的业务初始化
    calls = []

    class _Page:
        def on_project_changed(self, project="", workdir="", window_id=""):
            calls.append(project)

    class _Stack:
        @staticmethod
        def currentWidget():
            return _Page()

    panel._stack = _Stack()
    monkeypatch.setattr("plugins.qt_frontend.utils.project_changed.is_active_window", lambda _wid: False)

    wbp.WorkbenchPanel._on_project_changed_event(panel, {"project": "项目B", "window_id": "w2"})
    assert calls == []


def test_workbench_panel_ignores_queued_event_after_destruction(qapp, monkeypatch):
    """销毁后队列里残留的事件不能触碰原来的页面栈。"""
    from PyQt5 import sip

    import plugins.qt_frontend.widgets.workbench_panel as wbp

    panel = wbp.WorkbenchPanel.__new__(wbp.WorkbenchPanel)
    wbp.QWidget.__init__(panel)
    monkeypatch.setattr(wbp.project_changed, "is_active_window", lambda _wid: True)
    sip.delete(panel)
    assert sip.isdeleted(panel)
    panel._on_project_changed_event({"project": "项目B", "window_id": "w1"})


def test_registry_dispatches_only_visible_cards(monkeypatch):
    """可见且实现协议的卡片被调；隐藏卡片跳过"""
    import plugins.qt_frontend.ui_plugin_registry as reg_mod

    reg = reg_mod.UIPluginRegistry.__new__(reg_mod.UIPluginRegistry)
    calls = []

    class _Widget:
        def __init__(self, name, visible, sensitive=True):
            self.name = name
            self._visible = visible
            self._sensitive = sensitive

        def isVisible(self):  # noqa: N802 (Qt 命名)
            return self._visible

        def on_project_changed(self, project="", workdir="", window_id=""):
            if not self._sensitive:
                raise AssertionError("未实现协议的卡片不应被调用")
            calls.append((self.name, project))

    reg._floating_cards = {}  # __new__ 跳过了注册表初始化，本例仅覆盖普通浮动卡。
    reg._card_widget_instances = {
        "win_a": {
            "visible_ok": _Widget("visible_ok", True),
            "hidden": _Widget("hidden", False),
        }
    }
    monkeypatch.setattr("plugins.qt_frontend.utils.project_changed.is_active_window", lambda _wid: True)

    reg_mod.UIPluginRegistry._on_project_changed_event(
        reg, {"project": "项目C", "workdir": "D:/c", "window_id": "win_a"}
    )
    assert calls == [("visible_ok", "项目C")]


def test_registry_skips_background_window(monkeypatch):
    """非活跃窗口不派发"""
    import plugins.qt_frontend.ui_plugin_registry as reg_mod

    reg = reg_mod.UIPluginRegistry.__new__(reg_mod.UIPluginRegistry)
    calls = []

    class _Widget:
        @staticmethod
        def isVisible():  # noqa: N802 (Qt 命名)
            return True

        @staticmethod
        def on_project_changed(project="", workdir="", window_id=""):
            calls.append(project)

    reg._card_widget_instances = {"win_b": {"card": _Widget()}}
    monkeypatch.setattr("plugins.qt_frontend.utils.project_changed.is_active_window", lambda _wid: False)

    reg_mod.UIPluginRegistry._on_project_changed_event(reg, {"project": "项目D", "window_id": "win_b"})
    assert calls == []
