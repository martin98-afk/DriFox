# -*- coding: utf-8 -*-
"""任务列表面板插件化回归：会话投影桥（TodoBridge）的会话隔离语义。

覆盖：
1. 工具结果带 todos → 挂到事件所属会话的卡片并更新面板；空列表 → 摘除
2. 同会话内迁卡：旧卡摘除、新卡接管
3. 跨会话隔离：B 会话的投影不会摘 A 会话卡片上的面板
4. 历史恢复（on_restored）：只有当前会话最新 assistant 卡片承载待办
5. 切会话投影（project_current）：按会话读窗口内存状态；已切走则丢弃迟到事件
"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

PLUGIN_UI = Path(__file__).resolve().parents[2] / "plugins" / "system-core" / "ui"


def _load_bridge():
    path = PLUGIN_UI / "todo_bridge.py"
    spec = importlib.util.spec_from_file_location("_test_system_core_todo_bridge", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakePanel:
    def __init__(self):
        self.updated = []

    def update_todos(self, todos):
        self.updated.append(list(todos))


class _FakeCard:
    def __init__(self, name="card"):
        self.name = name
        self.ensured = []
        self.removed = []
        self.panels = {}

    def ensure_inline_panel(self, panel_id):
        self.ensured.append(panel_id)
        panel = self.panels.get(panel_id)
        if panel is None:
            panel = _FakePanel()
            self.panels[panel_id] = panel
        return panel

    def remove_inline_panel(self, panel_id):
        self.removed.append(panel_id)
        self.panels.pop(panel_id, None)


class _FakeExecutor:
    def __init__(self):
        self.state = {}

    def window_state_get(self, key, default=None):
        return self.state.get(key, default)


class _FakeHost:
    def __init__(self, window_id="win-1", session_id="s1"):
        self._window_id = window_id
        self._current_session_id = session_id
        self._current_assistant_card = None
        self._cards = []
        self.executor = _FakeExecutor()
        self.backend = SimpleNamespace(tool_resources=self.executor)

    def _find_latest_assistant_card(self):
        return self._cards[-1] if self._cards else None


def _todos(content):
    return [{"content": content, "status": "pending", "priority": "medium"}]


def test_tool_result_projects_todos_and_clears_on_empty():
    mod = _load_bridge()
    bridge = mod.TodoBridge()
    host = _FakeHost()
    card = _FakeCard()
    host._current_assistant_card = card

    bridge.on_tool_result(
        {"host": host, "card": card, "session_id": "s1", "result": SimpleNamespace(todos=_todos("a"))}
    )
    assert card.ensured == ["todo"]
    assert card.panels["todo"].updated[-1] == _todos("a")

    # 非 todos 工具结果不触发任何面板动作
    bridge.on_tool_result({"host": host, "card": card, "session_id": "s1", "result": SimpleNamespace(todos=None)})
    assert len(card.panels["todo"].updated) == 1

    # todos=[] → 摘掉该会话面板
    bridge.on_tool_result(
        {"host": host, "card": card, "session_id": "s1", "result": SimpleNamespace(todos=[])}
    )
    assert card.removed == ["todo"]


def test_same_session_migrates_to_latest_card():
    mod = _load_bridge()
    bridge = mod.TodoBridge()
    host = _FakeHost()
    first, second = _FakeCard("first"), _FakeCard("second")

    bridge.on_tool_result(
        {"host": host, "card": first, "session_id": "s1", "result": SimpleNamespace(todos=_todos("a"))}
    )
    bridge.on_tool_result(
        {"host": host, "card": second, "session_id": "s1", "result": SimpleNamespace(todos=_todos("b"))}
    )
    assert first.removed == ["todo"]
    assert second.ensured == ["todo"]
    assert second.panels["todo"].updated[-1] == _todos("b")


def test_sessions_do_not_remove_each_others_panels():
    mod = _load_bridge()
    bridge = mod.TodoBridge()
    host = _FakeHost()
    card_a, card_b = _FakeCard("a"), _FakeCard("b")

    bridge.on_tool_result(
        {"host": host, "card": card_a, "session_id": "sA", "result": SimpleNamespace(todos=_todos("A"))}
    )
    bridge.on_tool_result(
        {"host": host, "card": card_b, "session_id": "sB", "result": SimpleNamespace(todos=_todos("B"))}
    )
    assert card_a.removed == [], "B 会话投影不得摘掉 A 会话卡片上的任务面板"
    assert card_a.panels["todo"].updated[-1] == _todos("A")
    assert card_b.panels["todo"].updated[-1] == _todos("B")

    # 后台 B 会话清空自己的待办 → 不影响 A 的目标卡
    bridge.on_tool_result(
        {"host": host, "card": card_b, "session_id": "sB", "result": SimpleNamespace(todos=[])}
    )
    assert card_b.removed == ["todo"]
    assert card_a.removed == []


def test_restored_projects_only_on_latest_card_from_session_state():
    mod = _load_bridge()
    bridge = mod.TodoBridge()
    host = _FakeHost(session_id="s1")
    host.executor.state["todo:s1"] = _todos("mem")
    old_card, latest = _FakeCard("old"), _FakeCard("latest")
    host._cards = [old_card, latest]

    bridge.on_restored({"host": host, "card": old_card, "session_id": "s1"})
    assert old_card.ensured == [], "历史旧卡不应挂当前待办面板"

    bridge.on_restored({"host": host, "card": latest, "session_id": "s1"})
    assert latest.ensured == ["todo"]
    assert latest.panels["todo"].updated[-1] == _todos("mem")


def test_restored_without_session_todos_does_nothing():
    mod = _load_bridge()
    bridge = mod.TodoBridge()
    host = _FakeHost(session_id="s1")
    card = _FakeCard()
    host._cards = [card]
    bridge.on_restored({"host": host, "card": card, "session_id": "s1"})
    assert card.ensured == []


def test_project_current_reads_window_state_per_session(monkeypatch):
    mod = _load_bridge()
    host = _FakeHost("win-1", "s1")
    host.executor.state["todo:s1"] = _todos("s1-todo")
    card = _FakeCard()
    host._current_assistant_card = card
    monkeypatch.setattr(mod, "_find_host", lambda wid: host)

    bridge = mod.TodoBridge()
    bridge.project_current("win-1", "s1")
    assert card.ensured == ["todo"]
    assert card.panels["todo"].updated[-1] == _todos("s1-todo")

    # 迟到的切会话事件：窗口已切到别的会话 → 不得把旧会话待办挂到新会话卡
    host._current_session_id = "s2"
    card2 = _FakeCard()
    host._current_assistant_card = card2
    bridge.project_current("win-1", "s1")
    assert card2.ensured == []


def test_async_todo_projection_deduplicates_and_rejects_late_reply(monkeypatch):
    mod = _load_bridge()
    host = _FakeHost("win-1", "s1")
    host._current_assistant_card = card = _FakeCard()
    pending = []
    host.backend = SimpleNamespace(query_session_todos=lambda sid, done: pending.append((sid, done)))
    monkeypatch.setattr(mod, "_find_host", lambda wid: host)
    bridge = mod.TodoBridge()
    bridge.project_current("win-1", "s1")
    bridge.project_current("win-1", "s1")
    assert [sid for sid, _ in pending] == ["s1"]
    assert not card.ensured
    host._current_session_id = "s2"
    host._current_assistant_card = other = _FakeCard()
    pending[0][1](_todos("old"), None)
    assert not other.ensured
    bridge.project_current("win-1", "s2")
    pending[1][1](_todos("current"), None)
    assert other.panels["todo"].updated[-1] == _todos("current")
