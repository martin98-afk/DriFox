# -*- coding: utf-8 -*-
"""system-subagent 插件：运行面板与窗口桥接

覆盖：行增删/完成折叠/历史补行/高度上报；桥接层的 manager 绑定、事件投影、
迁卡补齐、解绑。插件 ui 包按宿主同款方式（spec_from_file_location + 包搜索路径）
加载，保证相对导入路径与生产一致。
"""

import importlib
import importlib.util
import os
import sys

import pytest

pytest.importorskip("PyQt5.QtWidgets")

from PyQt5.QtCore import QObject, pyqtSignal  # noqa: E402

_PKG = "system_subagent_ui_pkg"


def _load_ui_pkg():
    root = os.path.abspath(".")
    ui_path = os.path.join(root, "plugins", "system-subagent", "ui")
    init_path = os.path.join(ui_path, "__init__.py")
    if _PKG not in sys.modules:
        spec = importlib.util.spec_from_file_location(_PKG, init_path, submodule_search_locations=[ui_path])
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[_PKG] = module
        spec.loader.exec_module(module)
    return (
        importlib.import_module(f"{_PKG}.run_panel"),
        importlib.import_module(f"{_PKG}.run_bridge"),
    )


_run_panel_mod, _run_bridge_mod = _load_ui_pkg()
SubAgentRunPanel = _run_panel_mod.SubAgentRunPanel
SubAgentRunBridge = _run_bridge_mod.SubAgentRunBridge
PANEL_ID = _run_bridge_mod.PANEL_ID


@pytest.fixture(scope="module")
def qapp():
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _drain_panel_deletions(qapp):
    from PyQt5.QtCore import QCoreApplication, QEvent

    yield
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture()
def panel(qapp):
    p = SubAgentRunPanel()
    yield p
    p.deleteLater()


# ──────────────────── 面板 ────────────────────


def test_panel_hidden_until_first_task(panel):
    assert panel.isVisible() is False
    assert panel.has_task("t1") is False

    panel.add_task("t1", "coder", "写一段代码")

    assert panel.isVisible() is True
    assert panel.has_task("t1") is True


def test_panel_add_task_idempotent(panel):
    panel.add_task("t1", "coder", "任务", model_name="gpt-4")
    panel.add_task("t1", "coder", "任务", model_name="claude")

    assert panel.task_ids() == ["t1"]


def test_panel_finish_all_collapses_but_keeps_rows(panel):
    panel.add_task("t1", "coder", "任务一")
    panel.add_task("t2", "reviewer", "任务二")

    panel.finish_task("t1", success=True)
    assert panel.is_collapsed() is False

    panel.finish_task("t2", success=False)

    assert panel.is_collapsed() is True
    assert sorted(panel.task_ids()) == ["t1", "t2"]
    assert panel.isVisible() is True


def test_panel_add_task_expands_after_completion(panel):
    panel.add_task("t1", "coder", "任务一")
    panel.finish_task("t1", success=True)
    assert panel.is_collapsed() is True

    panel.add_task("t2", "coder", "任务二")

    assert panel.is_collapsed() is False
    assert panel.task_ids() == ["t1", "t2"]


def test_panel_clear_hides_and_drops_rows(panel):
    panel.add_task("t1", "coder", "任务一")
    panel.clear()

    assert panel.task_ids() == []
    assert panel.isVisible() is False


def test_panel_show_completed_task_is_idempotent(panel):
    panel.show_completed_task("t9", "reviewer", "历史任务", tool_call_count=3, elapsed_seconds=75)
    first = panel._rows["t9"]

    panel.show_completed_task("t9", "reviewer", "历史任务")

    assert panel._rows["t9"] is first
    assert first.is_running is False
    assert first._tool_count == 3
    assert first.time_label.text() == "01:15"


# ──────────────────── 完成行 FIFO 淘汰（#20）────────────────────

def test_fifo_evicts_oldest_finished_rows(panel):
    """构造 >MAX_FINISHED_ROWS 完成行 → 最老被清理，计数封顶，清理链完整。"""
    from tests.plugins.test_system_subagent_run_panel import _run_panel_mod

    limit = _run_panel_mod.MAX_FINISHED_ROWS
    assert limit == 50, "上限常量锚定（139KB×50≈7MB 封顶口径）"

    total = limit + 5
    for i in range(total):
        panel.show_completed_task(f"t{i:03d}", "coder", f"任务{i}")

    finished_ids = panel.task_ids()
    assert len(finished_ids) == limit, f"完成行计数必须封顶 {limit}（实际 {len(finished_ids)}）"
    # 最老 5 行被淘汰、最新在册（FIFO 顺序正确）
    for i in range(5):
        assert f"t{i:03d}" not in panel._rows, f"最老行 t{i:03d} 应被淘汰"
    assert f"t{total - 1:03d}" in panel._rows, "最新行必须在册"

def test_fifo_preserves_running_rows(panel):
    """进行中行永不参与淘汰：50 完成行 + 1 进行中，再补完成行 → running 仍在。"""
    from tests.plugins.test_system_subagent_run_panel import _run_panel_mod

    limit = _run_panel_mod.MAX_FINISHED_ROWS
    panel.add_task("running-1", "coder", "还在跑")
    for i in range(limit):
        panel.show_completed_task(f"f{i:03d}", "coder", f"历史{i}")

    panel.show_completed_task(f"f{limit:03d}", "coder", "新完成")

    assert panel.has_task("running-1"), "进行中行不得被 FIFO 淘汰"
    assert len([tid for tid in panel.task_ids() if tid.startswith("f")]) == limit, (
        "完成行计数封顶"
    )

def test_finished_rows_frozen_from_tick(panel, monkeypatch):
    """完成行不再参与每秒 setText：_tick_elapsed 只触达进行中行。"""
    panel.add_task("run-1", "coder", "进行中")
    panel.show_completed_task("done-1", "coder", "已完成")

    run_row = panel._rows["run-1"]
    done_row = panel._rows["done-1"]
    run_calls, done_calls = [], []
    monkeypatch.setattr(run_row, "update_elapsed", lambda: run_calls.append(1))
    monkeypatch.setattr(done_row, "update_elapsed", lambda: done_calls.append(1))

    panel._tick_elapsed()

    assert run_calls and not done_calls, (
        "完成行必须被 _tick_elapsed 跳过（文本完成后永不变，消除每秒无效遍历）"
    )

def test_fifo_order_oldest_first(panel):
    """淘汰顺序 FIFO：按完成时刻序，最早完成的先出（与插入序无关）。"""
    from tests.plugins.test_system_subagent_run_panel import _run_panel_mod

    limit = _run_panel_mod.MAX_FINISHED_ROWS
    # old-1 最早完成；running 行最先插入但未完成（不参与排序）；填充行后完成
    panel.show_completed_task("old-1", "coder", "最早完成")
    panel.add_task("slow", "coder", "还在跑")
    for i in range(limit - 1):
        panel.show_completed_task(f"b{i:03d}", "coder", f"填充{i}")
    assert panel.has_task("old-1") and panel.has_task("slow")

    # 第 51 个完成行触发淘汰：完成时刻最早的 old-1 先出
    panel.show_completed_task("new-1", "coder", "压线新行")

    assert "old-1" not in panel._rows, "完成时刻最早的行应最先被淘汰"
    assert panel.has_task("slow"), "进行中行不受 FIFO 影响"
    assert panel.has_task("new-1"), "最新完成行应在册"
    assert "b000" in panel._rows, "次早完成行应在册"


def test_panel_emits_height_on_data_change(panel):
    hits = []
    panel.heightChanged.connect(lambda: hits.append(1))

    panel.add_task("t1", "coder", "任务")
    panel.finish_task("t1", success=True)
    panel.clear()

    assert len(hits) >= 3


def test_completed_row_can_show_delivery_status(panel):
    panel.show_completed_task("t1", "coder", "任务")
    panel.set_task_delivery_status("t1", "已自动投递")
    assert panel._rows["t1"].status_hint() == "已自动投递"


# ──────────────────── 主题着色 ────────────────────


def test_detail_labels_have_text_color_rule(panel):
    """模型和耗时 label 必须命中 Row 级聚合 QSS 的文字色规则

    回归：这些 label 原先没有 objectName，聚合表里的 color 规则一条都命中不了，
    深色主题下落到应用调色板默认黑字（截图里模型名/调用次数/token/耗时全黑）。
    """
    import re

    from PyQt5.QtGui import QPalette

    from plugins.qt_frontend.utils.design_tokens import Colors

    panel.add_task("t1", "coder", "任务", model_name="gpt-4")
    row = panel._rows["t1"]
    qss = row.styleSheet()
    assert "QLabel#agentDetailLabel" in qss
    assert Colors.REALTIME_TEXT_SECONDARY in qss

    # token 可能是 CSS rgba() 语法（QColor 解析不了），只比 RGB 三通道
    token = Colors.REALTIME_TEXT_SECONDARY
    m = re.search(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", token)
    expected_rgb = tuple(int(g) for g in m.groups()) if m else None

    for label in (
        row.model_label,
        row.time_label,
    ):
        assert label.objectName() == "agentDetailLabel"
        assert label.styleSheet() == ""  # 默认路径不靠单控件兜底
        got = label.palette().color(QPalette.WindowText)
        if expected_rgb is not None:
            assert (got.red(), got.green(), got.blue()) == expected_rgb
        else:
            assert got.name() == token.lower()


# ──────────────────── 桥接 ────────────────────


def test_subagent_keyboard_reverses_running_transition(qapp, monkeypatch):
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QVBoxLayout, QWidget
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    host = QWidget()
    layout = QVBoxLayout(host)
    panel = SubAgentRunPanel(host)
    layout.addWidget(panel)
    host.show()
    try:
        for i in range(3):
            panel.add_task(str(i), "build", "验证折叠")
        QTest.qWait(25)
        height = panel._scroll.height()
        QTest.keyClick(panel._collapse_btn, Qt.Key_Return)
        QTest.qWait(60)
        cap = panel._scroll.maximumHeight()
        assert 0 < cap < height
        QTest.keyClick(panel._collapse_btn, Qt.Key_Space)
        assert panel._scroll.maximumHeight() == cap
        QTest.qWait(Animations.ENTER_MS + 40)
        assert not panel.is_collapsed() and panel._scroll.maximumHeight() == 16777215
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


class _FakeExecutor(QObject):
    retry_status = pyqtSignal(str, str)
    tool_call_started = pyqtSignal(str, str, dict)
    token_usage_updated = pyqtSignal(str, int, int, int)

    def __init__(self, agent_name: str, task_description: str, llm_config=None, execution_error=""):
        super().__init__()
        self.agent_name = agent_name
        self.task_description = task_description
        self.llm_config = llm_config or {}
        self._execution_error = execution_error


class _FakeManager(QObject):
    from importlib import import_module

    _manager = import_module("plugins.system-subagent.manager").SubAgentManager
    running_snapshot = _manager.running_snapshot
    task_snapshot = _manager.task_snapshot
    task_failed = _manager.task_failed
    subscribe_task = _manager.subscribe_task

    task_started = pyqtSignal(str, str, str)
    task_finished = pyqtSignal(str, str)
    batch_finished = pyqtSignal(str, int)
    permission_requested = pyqtSignal(str, str, str, dict)

    def __init__(self):
        super().__init__()
        self.panel_events = importlib.import_module("plugins.system-subagent.manager").PanelEvents(self)
        self._task_thread_ids = {}
        self._running_tasks = {}
        self._finished_tasks = {}


class _FakeSubAgentHost:
    """假窗口宿主：按 window_id 提供管理器 + 记录动作（替代真实 SubAgentHost）。"""

    def __init__(self):
        self.windows = {}
        self.managers = {}
        self.entered = []
        self.stopped = []

    def current_session_id(self, window_id):
        return getattr(self.windows[window_id].backend, "_ui_session_id", "")

    def manager_for(self, window_id: str):
        return self.managers.get(window_id)

    def show_session(self, window_id: str, task_id: str, agent_name: str):
        self.entered.append((task_id, agent_name))

    def stop_task(self, window_id: str, task_id: str):
        self.stopped.append(task_id)


class _FakeHost(QObject):
    """最小宿主窗口：卡片查找（动作记在 subagent 宿主上，与生产同构）。"""

    def __init__(self, card, manager, window_id: str = "w1", sub=None):
        super().__init__()
        self._window_id = window_id
        self._current_assistant_card = card
        self._find_latest_assistant_card = lambda: self._current_assistant_card
        self.subagent = sub or _FakeSubAgentHost()
        self.subagent.managers[window_id] = manager
        self.subagent.windows[window_id] = self
        self.entered = self.subagent.entered
        self.stopped = self.subagent.stopped
        self.backend = None


@pytest.fixture()
def card(qapp):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    c = MessageCard(role="assistant")
    yield c
    c.deleteLater()


@pytest.fixture()
def bridge_env(fresh_registry, card):
    """registry + 假宿主 + 假 manager，注册插件面板并连桥。"""
    manager = _FakeManager()
    host = _FakeHost(card, manager)
    fresh_registry._window_main_widgets["w1"] = host
    fresh_registry.register_card_inline_panel("system-subagent", PANEL_ID, SubAgentRunPanel)

    bridge = SubAgentRunBridge(fresh_registry, host.subagent)
    bridge.start()
    yield bridge, fresh_registry, host, manager, card
    bridge.stop()
    bridge.deleteLater()
    fresh_registry._window_main_widgets.pop("w1", None)


def test_bridge_binds_manager_and_projects_task(bridge_env):
    bridge, _reg, host, manager, card = bridge_env
    executor = _FakeExecutor("coder", "写代码", {"模型名称": "gpt-4o"})
    executor.display_name = "代码审阅员"
    manager._running_tasks["t1"] = executor

    manager.task_started.emit("t1", "coder", "写代码")

    panel = card.get_inline_panel(PANEL_ID)
    assert panel is not None
    assert panel.has_task("t1") is True
    assert panel._rows["t1"].model_name == "gpt-4o"
    assert panel._rows["t1"].agent_label.text().strip() == "代码审阅员"


def test_bridge_forwards_executor_progress(bridge_env):
    bridge, _reg, host, manager, card = bridge_env
    executor = _FakeExecutor("coder", "写代码")
    manager._running_tasks["t1"] = executor
    manager.task_started.emit("t1", "coder", "写代码")
    panel = card.get_inline_panel(PANEL_ID)

    executor.tool_call_started.emit("t1", "read_file", {})
    executor.token_usage_updated.emit("t1", 100, 200, 1500)

    row = panel._rows["t1"]
    assert row._tool_count == 1
    assert "tokens" in row._context_info


def test_bridge_finishes_task_with_error_state(bridge_env):
    bridge, _reg, host, manager, card = bridge_env
    executor = _FakeExecutor("coder", "写代码")
    manager._running_tasks["t1"] = executor
    manager.task_started.emit("t1", "coder", "写代码")
    panel = card.get_inline_panel(PANEL_ID)

    # 主程序归档槽先跑：pop 出运行表并写归档表
    manager._finished_tasks["t1"] = {"error": "用户已手动中止子智能体"}
    manager._running_tasks.pop("t1")
    manager.task_finished.emit("t1", "中止")

    row = panel._rows["t1"]
    assert row.is_running is False
    assert hasattr(row, "_error_label")


def test_panel_add_task_accepts_elapsed_baseline(panel):
    """add_task 支持 elapsed_seconds 基线：迁卡新行从原起点续算不归零。"""
    import time as _time

    panel.add_task("t1", "coder", "任务", elapsed_seconds=120)
    row = panel._rows["t1"]

    elapsed = _time.time() - row._start_time
    assert 110 <= elapsed <= 140, f"迁卡新行计时必须从原起点续算，实际 {elapsed}s"
    assert "02:00" in row.time_label.text()

def test_bridge_migrates_rows_to_new_card(bridge_env, qapp):
    bridge, reg, host, manager, card = bridge_env
    manager._running_tasks["t1"] = _FakeExecutor("coder", "写代码")
    manager.task_started.emit("t1", "coder", "写代码")

    from plugins.qt_frontend.widgets.message_card import MessageCard

    new_card = MessageCard(role="assistant")
    host._current_assistant_card = new_card

    # 迁卡：下一个事件（工具调用）触发 attach → 旧卡摘除、新卡补齐
    bridge._on_tool_call("w1", "t1")

    assert card.get_inline_panel(PANEL_ID) is None
    new_panel = new_card.get_inline_panel(PANEL_ID)
    assert new_panel is not None
    assert new_panel.has_task("t1") is True
    assert new_panel._rows["t1"]._tool_count == 1
    new_card.deleteLater()

def test_bridge_migrated_row_keeps_elapsed_baseline(bridge_env, qapp):
    """运行中迁卡：新行必须从原任务起点续计时，工具数与耗时都连续。"""
    import time as _time

    bridge, reg, host, manager, card = bridge_env
    executor = _FakeExecutor("coder", "写代码")
    executor.start_time = _time.time() - 120  # 任务已跑 2 分钟
    manager._running_tasks["t1"] = executor
    manager.task_started.emit("t1", "coder", "写代码")

    from plugins.qt_frontend.widgets.message_card import MessageCard

    new_card = MessageCard(role="assistant")
    host._current_assistant_card = new_card
    bridge._on_tool_call("w1", "t1")

    row = new_card.get_inline_panel(PANEL_ID)._rows["t1"]
    elapsed = _time.time() - row._start_time
    assert 110 <= elapsed <= 145, f"迁卡后计时必须续算不归零，实际 {elapsed}s"
    new_card.deleteLater()


def test_bridge_forwards_row_actions(bridge_env):
    bridge, _reg, host, manager, card = bridge_env
    manager._running_tasks["t1"] = _FakeExecutor("coder", "写代码")
    manager.task_started.emit("t1", "coder", "写代码")
    panel = card.get_inline_panel(PANEL_ID)

    panel.enterSessionRequested.emit("t1", "coder")
    panel.stopRequested.emit("t1")

    assert host.entered == [("t1", "coder")]
    assert host.stopped == ["t1"]


def test_history_hydrated_panel_forwards_enter_session(bridge_env):
    """会话重载回填创建的面板（不经运行态投影）点「进入会话」也要转发到宿主。"""
    bridge, _reg, host, manager, card = bridge_env
    # 历史回填路径：ensure_inline_panel 直接建面板 → restore_items 补完成行
    panel = card.ensure_inline_panel(PANEL_ID, collapsed=True)
    assert panel is not None
    panel.restore_items([{"task_id": "t1", "agent_name": "coder", "description": "历史任务"}])

    panel._rows["t1"].enter_session_requested.emit("t1")

    assert host.entered == [("t1", "coder")]


def test_bridge_stop_detaches_manager(bridge_env):
    bridge, reg, host, manager, card = bridge_env
    manager._running_tasks["t1"] = _FakeExecutor("coder", "写代码")
    manager.task_started.emit("t1", "coder", "写代码")

    bridge.stop()
    manager.task_started.emit("t2", "coder", "第二个")

    assert card.get_inline_panel(PANEL_ID) is None


def test_bridge_keeps_windows_isolated(fresh_registry, qapp):
    """两个窗口各自 manager：任务行不串到对方的卡片上。"""
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card1, card2 = MessageCard(role="assistant"), MessageCard(role="assistant")
    mgr1, mgr2 = _FakeManager(), _FakeManager()
    sub = _FakeSubAgentHost()
    host1, host2 = _FakeHost(card1, mgr1, "w1", sub), _FakeHost(card2, mgr2, "w2", sub)
    fresh_registry._window_main_widgets["w1"] = host1
    fresh_registry._window_main_widgets["w2"] = host2
    fresh_registry.register_card_inline_panel("system-subagent", PANEL_ID, SubAgentRunPanel)

    bridge = SubAgentRunBridge(fresh_registry, sub)
    bridge.start()
    try:
        mgr1._running_tasks["t1"] = _FakeExecutor("coder", "窗口一")
        mgr1.task_started.emit("t1", "coder", "窗口一")
        mgr2._running_tasks["t2"] = _FakeExecutor("reviewer", "窗口二")
        mgr2.task_started.emit("t2", "reviewer", "窗口二")

        assert card1.get_inline_panel(PANEL_ID).task_ids() == ["t1"]
        assert card2.get_inline_panel(PANEL_ID).task_ids() == ["t2"]
    finally:
        bridge.stop()
        bridge.deleteLater()
        fresh_registry._window_main_widgets.clear()
        card1.deleteLater()
        card2.deleteLater()


class _FakeBackend:
    """最小 backend：只提供 UI 绑定会话 id（run_bridge 会话校验用）。"""

    def __init__(self, session_id: str):
        self._ui_session_id = session_id

    def get_current_session(self):
        from types import SimpleNamespace

        return SimpleNamespace(session_id=self._ui_session_id)


def test_bridge_reload_restores_only_the_matching_live_row(bridge_env):
    bridge, _, host, manager, card = bridge_env
    host.backend = _FakeBackend("current")
    manager._task_thread_ids = {"t1": "thread1", "t2": "thread2"}
    active = _FakeExecutor("coder", "核查来信", {"model": "demo"})
    active._task_session_id = "current"
    active.get_summary = lambda: {"tool_call_count": 3, "context_usage": "1.5K tokens"}
    active._activity_phase = "waiting_model"
    other = _FakeExecutor("writer", "后台任务")
    other._task_session_id = "other"
    manager._running_tasks.update(t1=active, t2=other)
    manager.task_started.emit("t1", "coder", "核查来信")
    bridge.stop()
    bridge.start()
    panel = card.get_inline_panel(PANEL_ID)
    assert panel is not None and panel.has_task("thread1") and not panel.has_task("thread2")
    row = panel._rows["thread1"]
    assert row.model_name == "demo" and row._tool_count == 3 and row._context_info == "1.5K tokens"
    assert bridge._tasks["t1"]["status"] == "等待模型响应"
    # 启动信号可能在补挂面板后才送到，避免重置已有行或重复订阅。
    manager.task_started.emit("t1", "coder", "核查来信")
    active.tool_call_started.emit("t1", "list", {})
    assert row._tool_count == 4 and len(panel._rows) == 1
    manager._running_tasks.pop("t1")
    manager.task_finished.emit("t1", "已完成")
    assert row._is_finished
    assert active.receivers(active.tool_call_started) == 0


def test_bridge_reload_disconnects_old_task_callbacks(bridge_env):
    bridge, _, _, manager, _ = bridge_env
    worker = _FakeExecutor("build", "复核回信")
    manager._running_tasks["t1"] = worker
    manager.task_started.emit("t1", "build", "复核回信")
    for _ in range(3):
        assert worker.receivers(worker.tool_call_started) == 1
        bridge.stop()
        assert worker.receivers(worker.tool_call_started) == 0
        assert worker.receivers(worker.token_usage_updated) == 0
        assert worker.receivers(worker.retry_status) == 0
        bridge.start()


def test_bridge_does_not_migrate_rows_across_sessions(bridge_env, qapp):
    """切到别的会话后，工具事件不得把行挂到新会话卡片，也不得摘除原会话面板。"""
    bridge, _reg, host, manager, card = bridge_env
    host.backend = _FakeBackend("sess-A")
    executor = _FakeExecutor("coder", "写代码")
    executor._task_session_id = "sess-A"
    manager._running_tasks["t1"] = executor
    manager.task_started.emit("t1", "coder", "写代码")
    assert card.get_inline_panel(PANEL_ID).has_task("t1") is True

    from plugins.qt_frontend.widgets.message_card import MessageCard

    other_card = MessageCard(role="assistant")
    host._current_assistant_card = other_card
    host.backend._ui_session_id = "sess-B"

    executor.tool_call_started.emit("t1", "read_file", {})
    bridge._on_tool_call("w1", "t1")

    assert other_card.get_inline_panel(PANEL_ID) is None, "别的会话卡片上不得出现子代理面板"
    assert card.get_inline_panel(PANEL_ID) is not None, "原会话卡片上的面板不得被摘除"
    assert card.get_inline_panel(PANEL_ID).has_task("t1") is True
    other_card.deleteLater()

def test_bridge_skips_projection_for_background_session_task(bridge_env):
    """后台会话派发的任务：窗口当前是别的会话时不挂到当前卡片上。"""
    bridge, _reg, host, manager, card = bridge_env
    host.backend = _FakeBackend("sess-B")
    executor = _FakeExecutor("coder", "后台任务")
    executor._task_session_id = "sess-A"
    manager._running_tasks["t1"] = executor
    manager.task_started.emit("t1", "coder", "后台任务")

    assert card.get_inline_panel(PANEL_ID) is None, "后台会话的子代理不得显示在当前会话卡片上"

def test_bridge_defers_finish_across_sessions_and_flushes_on_return(bridge_env, qapp):
    """跨会话完成：完成态挂起，切回任务所属会话后心跳补投影收尾。"""
    bridge, _reg, host, manager, card = bridge_env
    host.backend = _FakeBackend("sess-A")
    executor = _FakeExecutor("coder", "写代码")
    executor._task_session_id = "sess-A"
    manager._running_tasks["t1"] = executor
    manager.task_started.emit("t1", "coder", "写代码")
    panel = card.get_inline_panel(PANEL_ID)

    from plugins.qt_frontend.widgets.message_card import MessageCard

    other_card = MessageCard(role="assistant")
    host._current_assistant_card = other_card
    host.backend._ui_session_id = "sess-B"

    manager._finished_tasks["t1"] = {"error": ""}
    manager._running_tasks.pop("t1")
    manager.task_finished.emit("t1", "结果")

    assert other_card.get_inline_panel(PANEL_ID) is None
    assert panel._rows["t1"].is_running is True, "跨会话完成时原会话行暂不更新"
    assert "t1" in bridge._tasks, "完成态保留待切回补投影"

    # 切回原会话：心跳补投影把完成态补到面板
    host._current_assistant_card = card
    host.backend._ui_session_id = "sess-A"
    bridge._sync_windows()

    assert panel._rows["t1"].is_running is False
    assert "t1" not in bridge._tasks
    other_card.deleteLater()

def test_bridge_still_migrates_within_same_session(bridge_env, qapp):
    """同会话内换卡（新 assistant 卡片）仍正常迁移，会话校验不误伤。"""
    bridge, _reg, host, manager, card = bridge_env
    host.backend = _FakeBackend("sess-A")
    executor = _FakeExecutor("coder", "写代码")
    executor._task_session_id = "sess-A"
    manager._running_tasks["t1"] = executor
    manager.task_started.emit("t1", "coder", "写代码")

    from plugins.qt_frontend.widgets.message_card import MessageCard

    new_card = MessageCard(role="assistant")
    host._current_assistant_card = new_card
    bridge._on_tool_call("w1", "t1")

    assert card.get_inline_panel(PANEL_ID) is None
    assert new_card.get_inline_panel(PANEL_ID).has_task("t1") is True
    new_card.deleteLater()

# ──────────────────── 插件入口 ────────────────────



def test_register_ui_registers_panel_slot(fresh_registry):
    pkg = sys.modules[_PKG]

    from plugins.qt_frontend.capabilities.ui_entry import UIEntry

    pkg.register_ui(UIEntry(fresh_registry, "system-subagent"))
    try:
        info = fresh_registry.get_card_inline_panel(PANEL_ID)
        assert info is not None
        assert info.plugin_name == "system-subagent"
        assert info.widget_class is SubAgentRunPanel
        assert info.order == 110
    finally:
        pkg.unload_ui(fresh_registry)

    assert pkg._bridge is None


# ──────────────────── 同一子代理续聊复用行 ────────────────────


def test_panel_reopen_task_reuses_row_and_resets_state(panel):
    from PyQt5.QtWidgets import QWidget

    panel.add_task("th1", "coder", "第一轮", model_name="gpt-4o")
    row = panel._rows["th1"]
    row.increment_tool_count()
    panel.finish_task("th1", success=True)
    assert row.is_running is False
    assert panel.is_collapsed() is True

    panel.reopen_task("th1", "coder", "追问一轮", model_name="gpt-4o", current_task_id="turn2")

    assert panel.task_ids() == ["th1"]
    assert row.is_running is True
    assert row._tool_count == 0
    assert row.current_task_id == "turn2"
    assert row.desc_label.text() == "追问一轮"
    assert not row.toolTip() and not any(w.toolTip() for w in row.findChildren(QWidget))
    assert panel.is_collapsed() is False
    assert "th1" not in panel._finished_order
    assert row._stop_btn.isHidden() is False
    assert row._header_widget.layout().indexOf(row._rotating_icon) >= 0
    assert row._success_label is None


def test_panel_row_actions_use_current_turn_task_id(panel):
    panel.add_task("th1", "coder", "第一轮", current_task_id="turn1")
    panel.reopen_task("th1", "coder", "追问", current_task_id="turn2")
    entered = []
    stopped = []
    panel.enterSessionRequested.connect(lambda tid, name: entered.append((tid, name)))
    panel.stopRequested.connect(stopped.append)

    panel._rows["th1"]._on_enter_session_clicked()
    panel._rows["th1"]._on_stop_clicked()

    assert entered == [("turn2", "coder")]
    assert stopped == ["turn2"]


def test_bridge_reuses_row_for_thread_followup(bridge_env):
    bridge, _reg, host, manager, card = bridge_env
    manager._task_thread_ids = {"t1": "t1", "t2": "t1"}
    manager._running_tasks["t1"] = _FakeExecutor("coder", "写代码")
    manager.task_started.emit("t1", "coder", "写代码")
    panel = card.get_inline_panel(PANEL_ID)
    panel._rows["t1"].increment_tool_count()

    manager._finished_tasks["t1"] = {"error": ""}
    manager._running_tasks.pop("t1")
    manager.task_finished.emit("t1", "done")
    assert panel._rows["t1"].is_running is False

    executor2 = _FakeExecutor("coder", "再改一版")
    manager._running_tasks["t2"] = executor2
    manager.task_started.emit("t2", "coder", "再改一版")

    assert panel.task_ids() == ["t1"]
    row = panel._rows["t1"]
    assert row.is_running is True
    assert row.current_task_id == "t2"
    assert row.desc_label.text() == "再改一版"
    assert row._tool_count == 0

    executor2.tool_call_started.emit("t2", "edit_file", {})
    assert row._tool_count == 1

    # 行内动作按当前轮次 task_id 定位到宿主
    panel._rows["t1"]._on_enter_session_clicked()
    panel._rows["t1"]._on_stop_clicked()
    assert host.entered == [("t2", "coder")]
    assert host.stopped == ["t2"]


def test_bridge_followup_reuses_history_row(bridge_env):
    """会话回看重建的历史行（行 key = thread_id）在追问时同样复用，不新增行。"""
    bridge, _reg, host, manager, card = bridge_env
    panel = card.ensure_inline_panel(PANEL_ID, collapsed=True)
    panel.restore_items(
        [{"task_id": "th1", "current_task_id": "t1", "agent_name": "coder", "description": "历史任务"}]
    )
    assert panel._rows["th1"].current_task_id == "t1"

    manager._task_thread_ids = {"t2": "th1"}
    manager._running_tasks["t2"] = _FakeExecutor("coder", "追问一轮")
    manager.task_started.emit("t2", "coder", "追问一轮")

    assert panel.task_ids() == ["th1"]
    row = panel._rows["th1"]
    assert row.is_running is True
    assert row.current_task_id == "t2"
    assert row.desc_label.text() == "追问一轮"
    assert not row.desc_label.toolTip() and not row._header_widget.toolTip()


def test_panel_caps_height_and_scrolls_when_overflow(panel, qapp):
    """子代理栏超过最大高度后不再长高，行区内部滚动（滚轮可滚）。"""
    max_h = _run_panel_mod._MAX_PANEL_HEIGHT
    panel.resize(600, 600)
    panel.show()
    for i in range(12):
        panel.add_task(f"t{i}", "coder", f"任务{i}")
    qapp.processEvents()

    header_h = panel._header.sizeHint().height()
    spacing = panel.layout().spacing()
    assert panel._scroll.target_height() == max_h - header_h - spacing
    assert panel.sizeHint().height() <= max_h
    bar = panel._scroll.verticalScrollBar()
    assert bar.maximum() > 0, "超过最大高度后行区必须可滚动"
    bar.setValue(bar.maximum())
    assert bar.value() > 0

    # 行数回落后恢复全量展示，不再出现滚动
    for i in range(9):
        panel.remove_task(f"t{i}")
    qapp.processEvents()
    assert panel._scroll.target_height() < max_h - header_h
    assert panel._scroll.verticalScrollBar().maximum() == 0

    # 折叠后行区隐藏（不占高）
    panel._set_collapsed(True)
    assert panel._scroll.isHidden() is True


def test_panel_long_status_hint_stays_within_viewport(panel, qapp):
    """长运行状态提示不再把描述、耗时与「停止」按钮挤出可视区（回归 2026-12-24）。"""
    from PyQt5.QtWidgets import QFrame, QVBoxLayout

    host = QFrame()
    lay = QVBoxLayout(host)
    lay.setContentsMargins(12, 12, 12, 12)
    host_panel = SubAgentRunPanel(host)
    lay.addWidget(host_panel)

    long_status = "模型请求失败（RateLimitError），第 4/5 次重试，10s 后继续"
    long_desc = "正在并行深读 codefox 四块核心实现，逐条核对 DriFox 源码差异并整理借鉴清单"
    for i in range(4):
        tid = f"long_{i}"
        host_panel.add_task(tid, "explore", long_desc)
        host_panel.set_task_status(tid, long_status)

    try:
        for card_w in (1200, 800, 560, 460):
            host.resize(card_w, 1000)
            host.show()
            qapp.processEvents()
            host_panel._sync_scroll_height()
            qapp.processEvents()

            vp_w = host_panel._scroll.viewport().width()
            assert vp_w == card_w - 24, (card_w, vp_w, host_panel.width())
            assert host_panel._body_wrap.width() <= vp_w + 1
            row = host_panel._rows["long_0"]
            assert row.width() <= vp_w + 1

            # 顶栏右侧指标：映射到 host 坐标，右边缘必须在 host 内边距内
            right_limit = card_w - 12
            status_right = row.status_label.mapTo(host, row.status_label.rect().topRight()).x()
            time_right = row.time_label.mapTo(host, row.time_label.rect().topRight()).x()
            stop_right = row._stop_btn.mapTo(host, row._stop_btn.rect().topRight()).x()
            assert status_right <= right_limit, (card_w, status_right)
            assert time_right <= right_limit, (card_w, time_right)
            assert stop_right <= right_limit, (card_w, stop_right)

            # 保留原文供回读，不弹悬浮提示，不因省略丢掉错误类型
            assert row.status_label.text() == long_status
            assert not row.status_label.toolTip()
            assert row.status_hint() == long_status
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_panel_wheel_scrolls_inside_when_overflow(panel, qapp):
    """超过最大高度后，滚轮在行区内部滚动（不靠外层卡片）。"""
    from PyQt5.QtCore import QPoint, QPointF, Qt
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QApplication

    panel.resize(600, 600)
    panel.show()
    for i in range(12):
        panel.add_task(f"t{i}", "coder", f"任务{i}")
    qapp.processEvents()
    bar = panel._scroll.verticalScrollBar()
    assert bar.maximum() > 0 and bar.value() == 0

    ev = QWheelEvent(
        QPointF(20, 20),
        QPointF(20, 20),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.ScrollUpdate,
        False,
    )
    QApplication.sendEvent(panel._scroll.viewport(), ev)

    assert bar.value() > 0, "超过最大高度后滚轮应在行区内部滚动"


def test_panel_restored_history_overflow_uses_inner_scroll(panel, qapp):
    """会话回看重建的历史行展开后同样受限高（最终形态与运行态一致）。"""
    panel.resize(600, 600)
    panel.show()
    panel.restore_items(
        [{"task_id": f"h{i}", "agent_name": "coder", "description": f"历史{i}"} for i in range(12)]
    )
    qapp.processEvents()
    assert panel._scroll.isHidden() is True, "历史默认折叠"

    panel._set_collapsed(False)
    qapp.processEvents()

    max_h = _run_panel_mod._MAX_PANEL_HEIGHT
    header_h = panel._header.sizeHint().height()
    spacing = panel.layout().spacing()
    assert panel._scroll.target_height() == max_h - header_h - spacing
    assert panel.sizeHint().height() <= max_h
    assert panel._scroll.verticalScrollBar().maximum() > 0


def test_manual_fold_survives_projection_completion_and_history(panel, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
    panel.add_task("a", "审查", "检查")
    panel._collapse_btn.click()
    panel.add_task("b", "测试", "测试")
    panel.restore_items([{"task_id": "c", "success": False}])
    panel.finish_task("a")
    panel.reopen_task("a", "审查", "追问", current_task_id="turn-2")
    assert panel.is_collapsed() and panel._scroll.isHidden()
    assert not panel._needs_tick()
    assert "异常" in panel._header._extra_label.text()
    panel._collapse_btn.click()
    panel.finish_task("a")
    panel.finish_task("b")
    panel.restore_items([{"task_id": "d"}])
    assert not panel.is_collapsed()
    assert not panel._scroll.isHidden()
    panel._collapse_btn.click()
    panel.clear()
    panel.add_task("e", "审查", "新一批")
    assert not panel.is_collapsed()


def test_row_enters_session_without_resizing_and_stop_is_independent(panel, qapp):
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QSignalSpy, QTest

    panel.resize(650, 400)
    panel.add_task("a", "审查", "检查")
    panel.add_task("b", "测试", "测试")
    qapp.processEvents()
    row = panel._rows["a"]
    changes = QSignalSpy(panel.heightChanged)
    enter = QSignalSpy(panel.enterSessionRequested)
    stops = QSignalSpy(panel.stopRequested)
    QTest.mouseClick(row.desc_label, Qt.LeftButton)
    QTest.keyClick(row._header_widget, Qt.Key_Return)
    QTest.keyClick(row._header_widget, Qt.Key_Space)
    QTest.mouseClick(row._stop_btn, Qt.LeftButton)
    assert list(enter) == [["a", "审查"]] * 3 and list(stops) == [["a"]]
    assert not panel.is_collapsed() and not len(changes)
    panel.finish_task("a")
    assert row._stop_btn.isHidden()
    QTest.mouseClick(row.agent_label, Qt.LeftButton)
    assert len(enter) == 4


def test_history_actions_follow_turn(panel, monkeypatch):
    from PyQt5.QtTest import QSignalSpy

    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
    panel.restore_items([{"task_id": "old", "agent_name": "审查", "description": "检查"}])
    panel._collapse_btn.click()
    row = panel._rows["old"]
    panel.restore_items([{"task_id": "other"}])
    panel.reopen_task("old", "审查", "复查", current_task_id="followup")
    stops = QSignalSpy(panel.stopRequested)
    enters = QSignalSpy(panel.enterSessionRequested)
    row._stop_btn.click()
    row._header_widget.clicked.emit()
    assert list(stops) == [["followup"]]
    assert list(enters) == [["followup", "审查"]]
    assert not panel.is_collapsed()


@pytest.mark.parametrize("animated", [False, True])
def test_last_row_retains_scroll_and_full_description(panel, qapp, monkeypatch, animated):
    from PyQt5.QtTest import QTest

    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: animated))
    panel.resize(460, 400)
    task = "核对 🐾 窄窗口下各项任务详情和按钮的显示" * 20
    for i in range(14):
        panel.add_task(str(i), "审查", task)
    qapp.processEvents()
    bar = panel._scroll.verticalScrollBar()
    bar.setValue(bar.maximum())
    last = panel._rows["13"]
    assert last.desc_label.text() == task and not last.desc_label.toolTip()
    assert not last._header_widget.toolTip()
    assert last.geometry().bottom() < bar.value() + panel._scroll.viewport().height()
    offset = bar.value()
    panel._collapse_btn.click()
    QTest.qWait(Animations.EXIT_MS + 40 if animated else 1)
    panel._collapse_btn.click()
    QTest.qWait(Animations.ENTER_MS + 40 if animated else 30)
    assert bar.value() == offset


def test_bridge_migrates_user_disclosures_with_running_tasks(bridge_env):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    bridge, _, host, manager, card = bridge_env
    for tid in ("a", "b"):
        manager._running_tasks[tid] = _FakeExecutor("coder", tid)
        manager.task_started.emit(tid, "coder", tid)
    panel = card.get_inline_panel(PANEL_ID)
    panel._collapse_btn.click()
    new_card = MessageCard(role="assistant")
    host._current_assistant_card = new_card
    try:
        bridge._on_tool_call("w1", "a")
        bridge._on_tool_call("w1", "b")
        new_panel = new_card.get_inline_panel(PANEL_ID)
        assert new_panel.is_collapsed()
        new_panel._collapse_btn.click()
        assert set(new_panel.task_ids()) == {"a", "b"} and not new_panel.is_collapsed()
    finally:
        new_card.deleteLater()


def test_real_card_returns_to_summary_height_after_disclosure(bridge_env, qapp, monkeypatch):
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
    _, _, _, manager, card = bridge_env
    host = QWidget()
    layout = QVBoxLayout(host)
    layout.addWidget(card)
    layout.addStretch(1)
    host.resize(640, 720)
    host.show()
    try:
        manager._running_tasks["a"] = _FakeExecutor("coder", "检查详情")
        manager.task_started.emit("a", "coder", "检查详情")
        panel = card.get_inline_panel(PANEL_ID)
        QTest.qWait(20)
        listing = card.height()
        panel._collapse_btn.click()
        QTest.qWait(20)
        summary = card.height()
        assert summary < listing
        panel._collapse_btn.click()
        QTest.qWait(20)
        assert card.height() == listing
        panel._collapse_btn.click()
        QTest.qWait(20)
        assert card.height() == summary
    finally:
        card.setParent(None)
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_task_columns_and_compact_retry(panel, qapp):
    """窄栏保留任务内容，重试优先；展开后计时与相邻行仍对齐。"""
    panel.resize(300, 360)
    panel.add_task("a", "代码审阅员", "检查变更", model_name="deepseek-v4-pro")
    panel.add_task("b", "测试", "执行测试")
    panel.set_task_status("a", "读取源码")
    panel.set_task_context("a", "12.5K tokens")
    qapp.processEvents()
    a, b = panel._rows.values()
    assert a.desc_label.isVisible() and a.desc_label.x() == b.desc_label.x()
    assert panel._total.text() == "2"
    panel.set_task_status("a", "服务不可用，正在重试")
    assert a.status_label.isVisible() and a.desc_label.isVisible()
    assert not a.model_label.isVisible()
    assert "12.5K tokens" in a._header_widget.accessibleDescription()
    panel.set_task_status("a", "读取源码")
    panel.add_tool_call("a")
    assert "1 次工具调用" in a._header_widget.accessibleDescription()
    assert a._stop_btn.accessibleName()
    panel.resize(800, 360)
    qapp.processEvents()
    assert a.model_label.isVisible() and a.status_label.isVisible()
    assert a.time_label.geometry().right() == b.time_label.geometry().right()
    assert a._stop_btn.x() == b._stop_btn.x()


def test_inline_task_stays_readable_beside_workbench(qtbot, qapp):
    row = _run_panel_mod.AgentTaskRow(
        "build", "build", "实现音效引擎并写入代码文件", "deepseek-v4.1-flash", inline=True
    )
    qtbot.addWidget(row)
    row.set_status_hint("正在输出")
    row.resize(438, 36)
    row.show()
    unit = row.desc_label.fontMetrics().horizontalAdvance("字")
    assert row.desc_label.width() >= 7 * unit
    assert row.model_name in row._header_widget.accessibleDescription()
    assert row.time_label.isVisible() and row._stop_btn.isVisible()
    row.set_context_info("123.4k / 256k tokens")
    row.set_status_hint("模型请求失败，正在重试")
    for width in range(438, 821, 12):
        row.resize(width, 36)
        qapp.processEvents()
        assert row.desc_label.width() >= 4 * unit and row.status_label.isVisible(), width
    assert row.model_label.isVisible()
    assert row.desc_label.width() >= 8 * unit
    assert row.model_label.geometry().right() < row.status_label.x()


def test_idle_bridge_does_not_read_remote_sessions(bridge_env, monkeypatch):
    bridge, _, widget, _, _ = bridge_env
    reads = []
    monkeypatch.setattr(widget.subagent, "current_session_id", reads.append)
    for _ in range(50):
        bridge._sync_windows()
    assert reads == []
    bridge._tasks.update({str(i): {"window_id": "w1", "session_id": "background"} for i in range(25)})
    bridge._flush_window_tasks()
    assert reads == ["w1"]


def test_window_binding_tracks_retirement_and_service_replacement(fresh_registry, monkeypatch, qapp):
    from unittest.mock import Mock

    services = importlib.import_module("plugins.system-subagent.services")
    ui = importlib.import_module(f"{_PKG}.host")

    class Manager(_FakeManager):
        retired = pyqtSignal()

    first, second, third = Manager(), Manager(), Manager()
    widget = QObject()
    fresh_registry._window_main_widgets["w1"] = widget
    owner = ui.SubAgentHost(fresh_registry)
    key = "service.system-subagent:runtime"
    get = Mock(return_value=first)
    pool = {key: get}
    monkeypatch.setattr(owner, "_build_pool", lambda host: pool)
    try:
        owner._sync_windows()
        assert owner.manager_for("w1") is first
        get.reset_mock()
        for _ in range(120):
            owner._sync_windows()
        get.assert_not_called()

        # 父会话关闭后窗口对象仍在，下一拍须取得同一窗口的新连接。
        lifetime = services.Managers(pool, Mock())
        lifetime.delivery = Mock()
        lifetime.burst = Mock()
        lifetime.active = {"w1": (first, Mock())}
        first.cancel_all = Mock()
        get.return_value = second
        lifetime.drop("w1")
        lifetime.delivery.stop.assert_called_once()
        lifetime.burst.stop.assert_called_once()
        owner._sync_windows()
        assert owner.manager_for("w1") is second
        assert first.receivers(first.retired) == 0
        assert first.receivers(first.batch_finished) == 0

        # 已撤销的插件可能无法再发信号。能力换代时也必须解绑。
        pool[key] = Mock(return_value=third)
        owner._sync_windows()
        assert owner.manager_for("w1") is third
        assert second.receivers(second.retired) == 0
        pool.clear()
        owner._sync_windows()
        assert owner.manager_for("w1") is None
        assert third.receivers(third.retired) == 0
    finally:
        owner.stop()
        owner.deleteLater()
        fresh_registry._window_main_widgets.clear()
        widget.deleteLater()


def test_legacy_manager_without_retirement_still_rebinds(fresh_registry, monkeypatch, qapp):
    ui = importlib.import_module(f"{_PKG}.host")
    widget = QObject()
    fresh_registry._window_main_widgets["w1"] = widget
    owner = ui.SubAgentHost(fresh_registry)
    manager = _FakeManager()
    pool = {"service.system-subagent:runtime": lambda window_id: manager}
    monkeypatch.setattr(owner, "_build_pool", lambda host: pool)
    try:
        owner._sync_windows()
        assert owner.manager_for("w1") is manager
        manager = _FakeManager()
        owner._sync_windows()
        assert owner.manager_for("w1") is manager
    finally:
        owner.stop()
        owner.deleteLater()
        fresh_registry._window_main_widgets.clear()
        widget.deleteLater()


@pytest.mark.parametrize("broken", ["registry", "window"])
def test_failed_window_probe_preserves_other_bindings_and_pending_rows(fresh_registry, monkeypatch, qapp, broken):
    ui = importlib.import_module(f"{_PKG}.host")
    windows = fresh_registry._window_main_widgets
    windows.update({"w1": QObject(), "w2": QObject()})
    managers = {key: _FakeManager() for key in windows}
    owner = ui.SubAgentHost(fresh_registry)
    bridge = SubAgentRunBridge(fresh_registry, owner)
    pool = {"service.system-subagent:runtime": managers.get}
    monkeypatch.setattr(owner, "_build_pool", lambda host: pool)

    def fail(*args):
        raise RuntimeError("暂时不可用")

    try:
        owner._sync_windows()
        bridge._sync_windows()
        old = bridge._bindings["w2"]
        bridge._tasks["pending"] = {"window_id": "w2", "session_id": "background"}
        with monkeypatch.context() as patch:
            if broken == "registry":
                patch.setattr(fresh_registry, "chat_window_snapshot", fail)
            else:
                get = owner.manager_for
                pool["service.system-subagent:runtime"] = lambda wid: fail() if wid == "w1" else managers[wid]
                patch.setattr(owner, "manager_for", lambda wid: fail() if wid == "w1" else get(wid))
            owner._sync_windows()
            bridge._sync_windows()
            assert owner.manager_for("w2") is managers["w2"]
            assert bridge._bindings["w2"] is old
            assert "pending" in bridge._tasks
        windows.pop("w2").deleteLater()
        owner._sync_windows()
        bridge._sync_windows()
        assert "w2" not in bridge._bindings and "pending" not in bridge._tasks
    finally:
        bridge.stop()
        owner.stop()
        bridge.deleteLater()
        owner.deleteLater()
        for widget in windows.values():
            widget.deleteLater()
        windows.clear()


def test_history_rows_measure_once_and_duplicates_are_free(panel, monkeypatch):
    from unittest.mock import Mock

    # 首次 show/resize 也会报告高度，单独统计数据路径的批量提交。
    sync = Mock(wraps=panel._sync_completed_rows)
    monkeypatch.setattr(panel, "_sync_completed_rows", sync)
    rows = [{"task_id": str(i)} for i in range(10)]
    panel.restore_items(rows)
    panel.restore_items(rows)
    sync.assert_called_once_with()
    assert len(panel.task_ids()) == 10


def test_bridge_projection_yields_and_rechecks_session(bridge_env, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    bridge, _, host, _, _ = bridge_env
    host._current_session_id = "s"
    clock = iter([0.0, 0.006, 0.010])
    monkeypatch.setattr(_run_bridge_mod, "time", SimpleNamespace(perf_counter=lambda: next(clock)))
    project = Mock()
    monkeypatch.setattr(bridge, "_panel_or_project", project)
    bridge._tasks = {key: {"window_id": "w1", "session_id": "s"} for key in ("first", "second")}
    bridge._flush_window_tasks()
    project.assert_called_once_with("w1", "first")
    assert bridge._projection_timer.isActive()
    host._current_session_id = "other"
    bridge._projection_timer.stop()
    bridge._resume_projection()
    assert not bridge._projection_tail
    project.assert_called_once()


def test_remote_host_lookup_does_not_block_qt(fresh_registry, monkeypatch, qtbot):
    from threading import Event, current_thread, main_thread

    ui = importlib.import_module(f'{_PKG}.host')
    widget = QObject()
    fresh_registry._window_main_widgets['w1'] = widget
    owner = ui.SubAgentHost(fresh_registry)
    manager = _FakeManager()
    release = Event()
    threads = []

    def lookup(wid):
        threads.append(current_thread())
        assert release.wait(0.5)
        return manager

    monkeypatch.setattr(ui, '_remote_runtime', lambda: True, raising=False)
    monkeypatch.setattr(owner, '_build_pool', lambda host: {'service.system-subagent:runtime': lookup})
    try:
        owner._sync_windows()
        assert 'w1' not in owner._bindings
        release.set()
        qtbot.waitUntil(lambda: 'w1' in owner._bindings)
        assert threads and all(t is not main_thread() for t in threads)
    finally:
        release.set()
        owner.stop()


def test_stock_bridge_prefers_worker_presentation_dto(bridge_env):
    bridge, _, _, _, _ = bridge_env
    bridge._on_task_started("w1", "task", {
        "session": "legacy-session", "thread": "legacy-thread", "agent": "legacy",
        "presentation": {
            "task_id": "task", "thread_id": "thread", "session_id": "session",
            "agent_name": "build", "description": "inspect", "model_name": "model",
            "phase": "running_tools", "phase_detail": "checking", "tool_count": 2,
            "context": "20K tokens", "started_at": 1.0,
        },
    }, restore=True)
    row = bridge._tasks["task"]
    assert row["session_id"] == "session"
    assert row["row_key"] == "thread" and row["agent_name"] == "build"
    assert row["model_name"] == "model" and row["tool_count"] == 2
    assert row["status"] == "checking" and row["context"] == "20K tokens"
    assert row["started_at"] == 1.0


def test_stock_stop_prefers_scoped_worker_action(fresh_registry, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    ui = importlib.import_module(f"{_PKG}.host")
    owner = ui.SubAgentHost(fresh_registry)
    manager = SimpleNamespace(
        presentation=Mock(return_value={
            "accepted": True, "task": {"agent_name": "build", "description": "task"},
        }),
        stop_task=Mock(),
    )
    owner._bindings["w1"] = SimpleNamespace(
        manager=manager, main_widget=SimpleNamespace(_current_session_id="bound-session"),
    )
    notify = Mock()
    monkeypatch.setattr(ui, "_notify", notify)
    # No synchronous session identity request on the normal already-bound view path.
    monkeypatch.setattr(owner, "current_session_id", Mock(side_effect=AssertionError("identity queried")))
    try:
        owner.stop_task("w1", "task")
        manager.presentation.assert_called_once_with("stop", "bound-session", "task")
        manager.stop_task.assert_not_called()
        notify.assert_called_once()
    finally:
        owner._bindings.clear()
        owner.deleteLater()
