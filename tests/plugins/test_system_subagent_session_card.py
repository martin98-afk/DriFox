# -*- coding: utf-8 -*-
"""system-subagent 会话卡（右侧浮动卡）与服务门面

覆盖：卡片可离线构造并 load（迁移后 import/基类契约完好）；服务 show 的
toggle 语义（未显示才显式、已显示只刷数据）与失败降级。
"""

import importlib
import importlib.util
import os
import sys

import pytest

pytest.importorskip("PyQt5.QtWidgets")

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
        importlib.import_module(f"{_PKG}.session_card"),
        importlib.import_module(f"{_PKG}.session_service"),
    )


_session_card_mod, _session_service_mod = _load_ui_pkg()
SubAgentSessionCard = _session_card_mod.SubAgentSessionCard
SubAgentSessionService = _session_service_mod.SubAgentSessionService
CARD_ID = _session_service_mod.CARD_ID


@pytest.fixture(scope="module")
def qapp():
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def card(qapp):
    c = SubAgentSessionCard()
    yield c
    c.deleteLater()
    # 离屏测试没有持续运行的事件循环，须在 WebEngine profile 析构之前释放页面。
    from PyQt5.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_long_assignment_only_opens_on_click(card):
    description = "请核对 <build> 的长任务说明\n" * 100 + "保留这行"
    card.load("t1", "build", [], {"task_description": description, "model_name": "example/model"})
    assert not card._brief.toolTip() and not card._model_lbl.toolTip()
    assert card._full_task.isHidden()
    card._read_task.click()
    card._update_summary_bar()
    assert card._read_task.isChecked() and card._brief.isHidden()
    assert not card._full_task.isHidden() and card._full_task.text() == description
    assert not card._full_task.toolTip() and not card._model_lbl.toolTip()
    card.load("t2", "build", [], {"task_description": "追问" * 100})
    assert card._full_task.isHidden() and not card._brief.isHidden()
    assert not card._brief.toolTip()


def test_unbound_session_explains_how_to_open_a_task(card):
    assert not card._no_task.isHidden() and "任务行" in card._no_task.text()
    assert card._web_view is None
    card.load("t1", "coder", [], {"status": "running"})
    assert card._no_task.isHidden()
    card.clear()
    assert not card._no_task.isHidden()


def test_card_loads_logs_and_summary(card):
    """迁移后的卡片能接收日志与摘要（closed 信号为浮卡契约必需件）。"""
    assert card.closed is not None
    card.load(
        "t1",
        "coder",
        [{"type": "tool_call", "content": "read_file", "tool_name": "read_file"}],
        {"status": "running"},
        None,
    )
    assert card._task_id == "t1"
    assert card._agent_name == "coder"
    assert len(card._logs) == 1

def test_lazy_webview_lifecycle(card):
    """懒创建 + 隐藏硬释放：构造 None → load 建成 → hideEvent 释放 → load 重建。"""
    assert card._web_view is None  # 构造即建是旧盲区，现在必须懒
    card.load(
        "t1",
        "coder",
        [{"type": "progress", "content": "开始", "timestamp": 0}],
        {"status": "finished"},
    )
    assert card._web_view is not None  # load 懒创建
    old = card._web_view
    card.hideEvent(None)  # 互斥隐藏派发（QHideEvent 不可手工构造，签名允许 None）
    assert card._web_view is None  # 硬释放（renderer 进程随页面销毁收敛）
    card.load("t1", "coder", [], {"status": "finished"})
    assert card._web_view is not None and card._web_view is not old  # 重建为全新实例

def test_runJavaScript_guards_after_release(card):
    """释放后轮询消费点早退不崩（_check_and_update / _apply_update 路径）。"""
    card.load("t1", "coder", [], {"status": "running"})
    card._web_view = None  # 模拟释放后的轮询竞态
    card._logs_provider = lambda: {
        "found": True,
        "logs": [{"type": "progress", "content": "新日志", "timestamp": 1}],
        "summary": {"status": "running"},
    }
    card._poll_update()  # 不抛异常即守卫生效


def test_poll_after_empty_load_rebuilds_page_when_logs_arrive(card):
    """追问新轮次刚派发时无日志 → 空态页；轮询拿到日志后必须全量重建页面。

    回归：空态页没有 window._appendLogs / #mainContent，增量追加 JS 静默失败，
    会话卡永久停在「暂无会话日志 / 任务状态：running」，只有摘要栏变成已完成。
    """
    rendered = []
    card._load_html = lambda html: rendered.append(html)
    card.load(
        "t-new",
        "explore",
        [],
        {"status": "running"},
        lambda: {"found": True, "logs": [], "summary": {"status": "running"}, "status": "running"},
    )
    assert card._empty_page is True
    assert "暂无会话日志" in rendered[-1]

    card._logs_provider = lambda: {
        "found": True,
        "logs": [{"type": "ai_response", "content": "答复内容", "timestamp": 1}],
        "summary": {"status": "finished", "result": "答复内容"},
        "status": "finished",
    }
    card._poll_update()

    assert card._empty_page is False
    assert card._last_log_count == 1
    assert "答复内容" in rendered[-1] and "暂无会话日志" not in rendered[-1]
    assert card._poll_timer is None  # 终态后停表


class _FakeWidget:
    def __init__(self, visible: bool = False):
        self.visible = visible
        self.loaded = None

    def isVisible(self):
        return self.visible

    def load(self, *args, **kwargs):
        self.loaded = (args, kwargs)
        self.visible = True


class _FakeRegistry:
    def __init__(self, widget):
        self.widget = widget
        self.calls = []

    def get_floating_card_widget(self, card_id, main_widget=None):
        return self.widget

    def toggle_floating_card(self, card_id, main_widget=None):
        self.calls.append(("toggle", card_id))

    def hide_floating_card_globally(self, card_id):
        self.calls.append(("hide", card_id))


def test_service_shows_card_when_hidden():
    widget = _FakeWidget(visible=False)
    registry = _FakeRegistry(widget)
    service = SubAgentSessionService(registry)

    assert service.show("t1", "coder", [], {"status": "running"}) is True
    assert registry.calls == [("toggle", CARD_ID)]
    assert widget.loaded is not None


def test_service_refreshes_without_toggling_visible_card():
    widget = _FakeWidget(visible=True)
    registry = _FakeRegistry(widget)
    service = SubAgentSessionService(registry)

    service.show("t1", "coder", [], {})

    assert registry.calls == []
    assert widget.loaded is not None


def test_service_returns_false_when_card_unavailable():
    registry = _FakeRegistry(None)
    service = SubAgentSessionService(registry)

    assert service.show("t1", "coder", [], {}) is False
    assert registry.calls == [("toggle", CARD_ID)]


def test_service_hide_uses_registry():
    registry = _FakeRegistry(_FakeWidget())
    SubAgentSessionService(registry).hide()

    assert registry.calls == [("hide", CARD_ID)]


def test_session_card_registered_as_workbench_tab():
    """子代理会话卡走工作台 tab（right 容器），不再以 full 覆盖对话区。"""
    init_path = os.path.join(os.path.abspath("."), "plugins", "system-subagent", "ui", "__init__.py")
    src = open(init_path, encoding="utf-8").read()
    import ast

    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and any(
            k.arg == "slot" and getattr(k.value, "value", None) == "card:floating" for k in node.keywords
        ):
            kw = {
                k.arg: getattr(k.value, "id", None) or getattr(k.value, "value", None)
                for k in node.keywords
                if k.arg in ("entry_id", "container")
            }
            assert kw.get("entry_id") in (CARD_ID, "CARD_ID")
            assert kw.get("container") == "right"
            return
    pytest.fail("未找到 card:floating 声明")


class _FakeFacade:
    """窗口服务门面桩：给出当前会话最近任务。"""

    def __init__(self, data):
        self._data = data
        self.log_calls = []

    def latest_task(self):
        return self._data

    def get_task_logs(self, task_id):
        self.log_calls.append(task_id)
        return {"found": True, "logs": [], "summary": {}}


def test_recover_loads_latest_task_of_current_session(card, monkeypatch):
    """显示时按当前会话恢复内容（同成果框语义）。"""
    facade = _FakeFacade(
        {
            "found": True,
            "task_id": "t9",
            "agent_name": "explore",
            "logs": [{"type": "progress", "content": "开始", "timestamp": 0}],
            "summary": {"status": "finished", "display_name": "研发<审阅>"},
        }
    )
    monkeypatch.setattr(_session_card_mod, "_current_facade", lambda: (facade, "sess-1"))

    card._recover_for_current_session()

    assert card._task_id == "t9"
    assert card.title_label.text() == "研发<审阅> — 会话日志"
    assert "<title>研发&lt;审阅&gt; - 会话日志</title>" in card._build_html()
    assert card._bound_session_id == "sess-1"
    assert len(card._logs) == 1


def test_recover_skips_when_same_session_already_bound(card, monkeypatch):
    """已绑定同一会话的任务时不重复灌数据。"""
    card.load("t1", "coder", [], {})
    card._bound_session_id = "sess-1"
    facade = _FakeFacade({"found": True, "task_id": "t9", "agent_name": "x", "logs": [], "summary": {}})
    monkeypatch.setattr(_session_card_mod, "_current_facade", lambda: (facade, "sess-1"))

    card._recover_for_current_session()

    assert card._task_id == "t1"

def test_recover_rebuilds_webview_after_hard_release(card, monkeypatch):
    """守卫命中且 _web_view 已被 hideEvent 硬释放：重建并重渲染（二次显示空白回归）。

    触发路径：卡片同会话恢复过一次（_bound_session_id 已赋）→ 打开另一系统卡
    互斥隐藏（hideEvent deleteLater WebView）→ 再点开。守卫命中只跳过数据重灌，
    不得跳过 WebView 重建，否则摘要栏在、日志区永久空白。
    """
    card.load(
        "t1",
        "coder",
        [{"type": "progress", "content": "开始", "timestamp": 0}],
        {"status": "finished"},
    )
    card._bound_session_id = "sess-1"
    card.hideEvent(None)  # 互斥隐藏：硬释放 WebView（QHideEvent 不可手工构造，签名允许 None）
    assert card._web_view is None

    facade = _FakeFacade({"found": True, "task_id": "t9", "agent_name": "x", "logs": [], "summary": {}})
    monkeypatch.setattr(_session_card_mod, "_current_facade", lambda: (facade, "sess-1"))
    card._recover_for_current_session()

    # 守卫命中：不重灌数据（仍绑定原任务）
    assert card._task_id == "t1"
    # 但 WebView 必须重建且渲染链已执行（_render_logs 灌回原日志）
    assert card._web_view is not None
    assert "开始" in card._build_html(), "守卫命中分支应触发 _render_logs 重灌日志区"

    # _web_view 存活时再次恢复：不重复创建（不闪屏不重载）
    kept = card._web_view
    card._recover_for_current_session()
    assert card._web_view is kept


def test_recover_noop_without_facade(card, monkeypatch):
    monkeypatch.setattr(_session_card_mod, "_current_facade", lambda: (None, ""))

    card._recover_for_current_session()

    assert card._task_id == ""

def test_result_is_failure_distinguishes_states():
    """失败判定：error 非空 / 失败终态 / 历史「执行出错:」正文都算失败。"""
    f = _session_card_mod._result_is_failure
    assert f("", "Task stalled: no log activity", "stalled") is True
    assert f("完成", "SubAgent execution error: boom", "error") is True
    # 修复前的伪成功数据：DB 状态 finished、error 为空，正文是异常字符串
    assert f("执行出错: The read operation timed out", "", "finished") is True
    assert f("正常结果", "", "finished") is False
    assert f("", "", "running") is False


def test_thread_history_is_merged_with_follow_up_logs(card):
    """追问生成新 turn 后，卡片仍显示同一 thread 的前序日志。"""
    from types import SimpleNamespace

    history_pages = [
        [
            {
                "seq": 1,
                "kind": "ai_response",
                "payload": {"type": "ai_response", "content": "第一轮", "timestamp": 1},
            },
            {
                "seq": 2,
                "kind": "status",
                "payload": "finished",
            },
            {
                "seq": 3,
                "kind": "ai_response",
                "payload": {"type": "ai_response", "content": "第二轮", "timestamp": 2},
            },
        ],
        [],
    ]

    def history(*_args):
        return history_pages.pop(0)

    facade = SimpleNamespace(thread_store=SimpleNamespace(history=history))
    merged = card._merge_thread_logs(
        facade,
        "session-1",
        "thread-1",
        [{"type": "ai_response", "content": "第二轮", "timestamp": 2}],
    )

    assert [item["content"] for item in merged] == ["第一轮", "第二轮"]


def test_message_blocks_do_not_repeat_logged_result(card):
    """日志已经包含最终回复时，不再把摘要结果追加一遍。"""
    card._logs = [{"type": "ai_response", "content": "最终回复", "timestamp": 1}]
    card._summary = {"status": "finished", "result": "最终回复"}

    blocks = card._logs_to_message_blocks()

    assert [block["text"] for block in blocks if block["type"] == "text"] == ["最终回复"]
    assert all("执行结果" not in block.get("text", "") for block in blocks)


def test_polling_starts_even_when_summary_lacks_status(card):
    """summary 缺 status（运行中分支）也要启动轮询，否则卡片停在「已完成」不刷新。"""
    card.load(
        "t1",
        "coder",
        [],
        {"tool_call_count": 0, "elapsed_seconds": 0},
        lambda: {"found": True, "logs": [], "summary": {}, "status": "running"},
    )

    assert card._poll_timer is not None


def test_recover_merges_top_level_status_into_summary(card, monkeypatch):
    """恢复时顶层 status 并入 summary，卡片按运行中状态启动轮询。"""
    facade = _FakeFacade(
        {
            "found": True,
            "task_id": "t9",
            "agent_name": "explore",
            "logs": [],
            "summary": {"tool_call_count": 0},
            "status": "running",
        }
    )
    monkeypatch.setattr(_session_card_mod, "_current_facade", lambda: (facade, "sess-1"))

    card._recover_for_current_session()

    assert card._summary.get("status") == "running"
    assert card._poll_timer is not None


def test_message_blocks_merge_tool_call_with_result(card):
    """tool_call 与随后的 tool_result 合并成一个工具块，不再多出空框。"""
    card._logs = [
        {"type": "tool_call", "content": "read", "args": {"file_path": "/tmp/a.py"}, "timestamp": 1},
        {"type": "tool_result", "content": "read", "result": "file body", "success": True, "timestamp": 2},
        {"type": "tool_call", "content": "bash", "args": {"command": "ls"}, "timestamp": 3},
    ]
    card._summary = {"status": "running"}

    tools = [block for block in card._logs_to_message_blocks() if block["type"] == "tool_result"]

    assert len(tools) == 2
    assert tools[0]["arguments"] == {"file_path": "/tmp/a.py"}
    assert tools[0]["result"] == "file body"
    assert tools[1]["name"] == "bash"
    assert tools[1]["result"] == ""

def test_build_html_renders_failure_when_result_is_error_string(card):
    """历史伪成功数据在会话卡不再显示 ✅（截图场景回归）。"""
    card.load(
        "t1",
        "code-reviewer",
        [],
        {"status": "finished", "result": "执行出错: The read operation timed out", "error": ""},
    )
    html = card._build_html()
    assert "❌ 执行失败" in html
    assert "✅ 执行结果" not in html
    assert "#F44336" in html

def test_build_html_renders_success_for_normal_result(card):
    """正常结果仍走绿色成功态（防矫枉过正）。"""
    card.load("t2", "explore", [], {"status": "finished", "result": "一切正常", "error": ""})
    html = card._build_html()
    assert "✅ 执行结果" in html
    assert "❌ 执行失败" not in html


def test_thread_card_sends_to_current_thread_and_rejects_session_switch(card, monkeypatch):
    from types import SimpleNamespace

    calls = []

    def control(session, action, thread, **kwargs):
        calls.append((session, action, thread, kwargs))
        return {"queued": True}

    facade = SimpleNamespace(
        thread_store=SimpleNamespace(find_turn=lambda *args: {"thread_id": "thread"}), control_thread=control
    )
    monkeypatch.setattr(_session_card_mod, "_current_facade", lambda: (facade, "session"))
    card.load("turn", "explore", [], {"status": "paused"})
    assert not card._thread_controls.isHidden()
    card._message.setText("check caller")
    card._message.returnPressed.emit()
    assert calls == [("session", "send", "thread", {"message": "check caller"})]
    assert not card._message.text()
    monkeypatch.setattr(_session_card_mod, "_current_facade", lambda: (facade, "other"))
    card._message.setText("new message")
    card._message.returnPressed.emit()
    assert len(calls) == 1
    assert card._message.text() == "new message"


def test_unsent_followup_belongs_to_turn_and_session(card, monkeypatch, qtbot):
    from types import SimpleNamespace

    from PyQt5.QtCore import Qt

    session = "parent"
    calls = []

    def control(sid, action, thread, **kwargs):
        calls.append((sid, action, thread, kwargs))
        return {"task_ids": ["new"], "turn_id": "new"}

    def load(turn, name="coder"):
        card.load(turn, name, [], {"status": "finished"})

    facade = SimpleNamespace(
        thread_store=SimpleNamespace(find_turn=lambda *args: {"thread_id": "thread"}),
        control_thread=control,
        show_session=load,
    )
    monkeypatch.setattr(_session_card_mod, "_current_facade", lambda: (facade, session))
    load("first")
    card.resize(460, 450)
    card.show()
    qtbot.keyClicks(card._message, "review patch")
    load("second")
    assert not card._message.text()
    card._action.setCurrentIndex(card._action.findData("fork"))
    qtbot.keyClicks(card._message, "new plan")
    # 临时查看非文本操作，回来后不得把分叉草稿改为对原任务的追问。
    card._action.setCurrentIndex(card._action.findData("retry"))
    load("first")
    assert card._message.text() == "review patch"
    assert card._action.currentData() == "send"
    session = "another"
    load("first")
    assert not card._message.text()
    session = "parent"
    load("first")
    qtbot.keyClick(card._message, Qt.Key_Return)
    assert calls == [("parent", "send", "thread", {"message": "review patch"})]
    assert card._task_id == "new" and not card._message.text()
    load("first")
    assert not card._message.text()
    load("second")
    assert card._action.currentData() == "fork" and card._message.text() == "new plan"


def test_card_theme_controls_and_targeted_reply(card, monkeypatch):
    from types import SimpleNamespace
    from plugins.qt_frontend.qt import ComboBox, LineEdit, PrimaryPushButton, Theme, setTheme, qconfig

    previous = qconfig.theme
    try:
        for theme in (Theme.LIGHT, Theme.DARK):
            setTheme(theme)
            assert isinstance(card._action, ComboBox) and isinstance(card._message, LineEdit)
            assert card._thread_controls.findChild(PrimaryPushButton).text() == "执行"
            assert card._action.itemText(card._action.findData("answer")) == "答复问题"
    finally:
        setTheme(previous)

    calls = []

    def control(session, action, thread, **arguments):
        calls.append((session, action, thread, arguments))
        if action == "status":
            return {"questions": [{"event_id": "q1", "body": "哪个目录？"}, {"event_id": "q2", "body": "哪个文件？"}]}
        return {"answered": arguments["question_id"]}

    facade = SimpleNamespace(
        control_thread=control, thread_store=SimpleNamespace(find_turn=lambda *a: {"thread_id": "thread"})
    )
    monkeypatch.setattr(_session_card_mod, "_current_facade", lambda: (facade, "parent"))
    monkeypatch.setattr(
        _session_card_mod.QInputDialog, "getItem", lambda _w, _title, _label, items, *args: (items[1], True)
    )
    card.load("turn", "explore", [], {"status": "running"})
    card._action.setCurrentIndex(card._action.findData("answer"))
    card._message.setText("main.py")
    card._thread_controls.findChild(PrimaryPushButton).click()
    assert calls[-1] == ("parent", "send", "thread", {"turn_id": "turn", "question_id": "q2", "message": "main.py"})
    assert not card._message.text()


def test_followup_turns_keep_repeated_content_and_split_tool_pairs(card):
    from types import SimpleNamespace

    turns = [
        {"turn_id": "t1", "prompt": "查看目录", "status": "finished"},
        {"turn_id": "t2", "prompt": "再看一次", "status": "running"},
    ]
    text = {"type": "ai_response", "content": "相同", "timestamp": 1}
    events = [
        {"seq": 1, "turn_id": "t1", "kind": "ai_response", "payload": text},
        {"seq": 2, "turn_id": "t1", "kind": "tool_call", "payload": {"type": "tool_call", "content": "list"}},
        {"seq": 3, "turn_id": "t2", "kind": "tool_result",
         "payload": {"type": "tool_result", "content": "list", "result": "ok"}},
        {"seq": 4, "turn_id": "t2", "kind": "ai_response", "payload": text},
        {"seq": 5, "turn_id": "t2", "kind": "input", "payload": "补充路径"},
    ]
    store = SimpleNamespace(history=lambda *_: events, turn_headers=lambda *_: turns)
    card._task_id = "t2"
    card._summary = {"result": "相同"}
    card._logs = card._merge_thread_logs(SimpleNamespace(thread_store=store), "s", "th", [text])
    blocks = card._logs_to_message_blocks()
    headers = [m["data"] for m in blocks if m.get("custom_type") == "subagent_turn"]
    assert [(h["number"], h["prompt"], h["status"]) for h in headers] == [
        (1, "查看目录", "finished"), (2, "再看一次", "running")
    ]
    assert [b["type"] for b in blocks[:6]] == ["custom", "text", "tool_result", "custom", "tool_result", "text"]
    assert blocks[2]["result"] == "" and blocks[4]["result"] == "ok"
    assert sum(b.get("text") == "相同" for b in blocks) == 2
    assert "补充路径" in str(blocks[-1])
    assert text == {"type": "ai_response", "content": "相同", "timestamp": 1}


def test_new_turn_with_no_output_and_same_result_as_previous(card):
    from types import SimpleNamespace

    turns = [
        {"turn_id": "t1", "prompt": "原任务", "status": "finished"},
        {"turn_id": "t2", "prompt": "追问", "status": "finished"},
    ]
    event = {"seq": 1, "turn_id": "t1", "kind": "ai_response", "payload": {"type": "ai_response", "content": "相同"}}
    facade = SimpleNamespace(thread_store=SimpleNamespace(history=lambda *_: [event], turn_headers=lambda *_: turns))
    card._task_id = "t2"
    card._summary = {"result": "相同", "status": "finished"}
    card._logs = card._merge_thread_logs(facade, "s", "th", [])
    blocks = card._logs_to_message_blocks()
    assert blocks[-2]["data"]["number"] == 2
    assert "相同" in blocks[-1]["text"]


def test_same_size_partial_or_terminal_update_refreshes_turn(card, monkeypatch):
    logs = [{"type": "ai_response", "content": "正在"}]
    update = {"found": True, "logs": [{"type": "ai_response", "content": "完成"}], "status": "running"}
    card.load("t1", "build", logs, {"status": "running"}, lambda: update)
    updates = []
    monkeypatch.setattr(card, "_sync_message_card", lambda: updates.append(card._logs_to_message_blocks()))
    card._poll_update()
    assert updates[-1][-1]["text"] == "完成"
    update["status"] = "finished"
    update["summary"] = {"result": "完整结论"}
    card._poll_update()
    assert "完整结论" in updates[-1][-1]["text"] and card._poll_timer is None


def test_turn_renderer_escapes_prompt_and_status():
    mod = importlib.import_module(f"{_PKG}.turn_divider")
    data = {"number": 2, "prompt": "核对 <img onerror=abc> & 项目", "status": "finished"}
    html = mod.render_turn(data)
    assert "第 2 轮" in html and "已完成" in html and "&lt;img" in html and "&amp;" in html
    assert "<img" not in html and "subagent-turn" in html
    data["status"] = 'a"><script>bad</script>'
    assert "<script>" not in mod.render_turn(data)


def test_reopen_finished_task_refreshes_turns_added_while_hidden(card, monkeypatch):
    from types import SimpleNamespace

    turns = [{"turn_id": "t1", "prompt": "初次", "status": "finished"}]
    store = SimpleNamespace(
        history=lambda *_: [], turn_headers=lambda *_: list(turns), find_turn=lambda *_: {"thread_id": "th"}
    )
    monkeypatch.setattr(_session_card_mod, "_current_facade", lambda: (SimpleNamespace(thread_store=store), "s"))
    summary = {"thread_id": "th", "status": "finished"}
    card.load("t1", "coder", [], summary, lambda: {"found": True, "logs": [], "summary": summary})
    card._bound_session_id = "s"
    card.hideEvent(None)
    turns.append({"turn_id": "t2", "prompt": "补充核对", "status": "running"})
    card._recover_for_current_session()
    blocks = card._logs_to_message_blocks()
    assert [b["data"]["number"] for b in blocks if b.get("custom_type") == "subagent_turn"] == [1, 2]
    assert card._task_id == "t1"
    card._start_polling()
    assert card._poll_timer is not None
    turns[1] = {**turns[1], "status": "finished"}
    card._poll_update()
    assert card._poll_timer is None
    assert card._logs[-1]["data"]["status"] == "finished"
