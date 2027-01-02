# -*- coding: utf-8 -*-
"""统一会话 UI 接入（P2b）真窗流程回归。

真实 Qt 主窗口（TabManagerWindow + OpenAIChatToolWindow + 活动条）上验证：
  - 当前会话发送经统一服务派发到该会话 runner 引擎（活动表 RUNNING）；
  - 切走会话不停止旧会话流（UI 转无头，UI 回调不再触发，活动表保持 RUNNING）；
  - 后台流结束无头落盘（历史库写入）+ 活动表移除，切回可见最终消息；
  - 切回运行中会话：UI 回调恢复 + 流式卡片/按钮/哨兵重建。

模型/worker 用可控假引擎替代（真实 UI 回调链、真实会话切换与历史读写不变）。
运行： ``python -m pytest tests/ui/test_unified_session_flow.py -v``
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


class _DummyExecutor:
    def take_stopped_worker(self):
        return None

    def finalize_stopped_worker(self, worker, timeout_ms=None):
        return []


class _FakeEngine:
    """最小会话引擎：可控事件源（真实 UI 回调挂在它上面）。"""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.callbacks: dict = {}
        self.sent: list = []
        self.stop_calls: list = []
        self.cleaned = False
        self._streaming = False
        self.agent = ""

    @property
    def is_streaming(self) -> bool:
        return self._streaming

    def set_callback(self, name, cb):
        self.callbacks[name] = cb

    def clear_callbacks(self):
        self.callbacks.clear()

    def send_message(self, text, **kwargs):
        if self._streaming:
            return False
        self.sent.append((text, dict(kwargs)))
        self._streaming = True
        self.emit("stream_started")
        return True

    def stop(self, timeout_ms=None):
        self.stop_calls.append(timeout_ms)
        self._streaming = False
        return []

    def cleanup(self):
        self.cleaned = True
        self._streaming = False

    def cleanup_worker(self):
        return None

    def get_current_worker(self):
        return None

    def cancel_streaming(self):
        self._streaming = False

    def finalize_stop(self, timeout_ms=None):
        self._streaming = False
        return []

    def get_last_cache_stats(self):
        return None

    def set_streaming(self, value):
        return None

    def _invalidate_session_system_prompt_cache(self):
        return None

    @property
    def conversation_executor(self):
        return _DummyExecutor()

    def set_current_agent(self, name):
        self.agent = name

    def switch_agent(self, name):
        self.agent = name

    def approve_tool_permission(self, *a, **k):
        return None

    def deny_tool_permission(self, *a, **k):
        return None

    def provide_question_answer(self, answer):
        return None

    def get_context_usage(self):
        return (0, 0)

    def get_context_usage_snapshot(self, *a, **k):
        return {}

    def emit(self, name, *args):
        if name in ("stream_finished", "error"):
            self._streaming = False
        cb = self.callbacks.get(name)
        if cb is not None:
            return cb(*args)
        return None

    _emit = emit


def _wait_idle_init(mw, qtbot) -> None:
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)


@pytest.fixture()
def flow(ui_app, qtbot):
    from plugins.session_backend.core.conversation.service import ConversationService

    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    _wait_idle_init(mw, qtbot)
    # 只有测试在引擎内部替换假执行器。Qt 客户端没有后端对象访问入口。
    from plugins.session_backend.services.clients import by_scope

    backend = by_scope(mw._window_id).backend
    assert backend is not mw.backend
    svc = ConversationService.get_instance()

    # 换假引擎工厂：清掉初始化期建的真实 runner 与服务绑定
    for sid in list(getattr(backend, "_session_runners", {})):
        try:
            svc.forget_session(sid)
        except Exception:
            pass
    backend._session_runners.clear()
    sub = getattr(backend, "_ui_subscription", None)
    if sub is not None:
        try:
            sub.unsubscribe()
        except Exception:
            pass
        backend._ui_subscription = None
    backend._ui_session_id = ""
    backend._chat_engine = None
    engines: dict[str, _FakeEngine] = {}

    def factory(session):
        eng = _FakeEngine(session.session_id)
        engines[session.session_id] = eng
        return eng

    backend._session_engine_factory = factory
    seeded: set = set()
    history_sids: set = set()
    orig_session = mw.session_manager.get_current_session()
    yield {
        "tm": tm,
        "mw": mw,
        "backend": backend,
        "svc": svc,
        "engines": engines,
        "qtbot": qtbot,
        "seeded": seeded,
        "history_sids": history_sids,
    }
    # teardown：清理测试留下的会话/运行态，避免污染同进程后续 UI 测试（欢迎卡最近会话列表等）
    try:
        for sid in list(getattr(backend, "_session_runners", {})):
            try:
                svc.forget_session(sid)
            except Exception:
                pass
        backend._session_runners.clear()
        sub2 = getattr(backend, "_ui_subscription", None)
        if sub2 is not None:
            try:
                sub2.unsubscribe()
            except Exception:
                pass
        backend._ui_subscription = None
        backend._ui_session_id = ""
        backend._chat_engine = None
        for sid in list(history_sids | seeded):
            try:
                mw.history_manager.delete_history_by_id(sid, missing_ok=True)
            except Exception:
                pass
        for sid in list(seeded):
            try:
                backend.session_manager.sessions = [
                    s for s in backend.session_manager.sessions if getattr(s, "session_id", "") != sid
                ]
            except Exception:
                pass
        if orig_session is not None:
            try:
                mw.session_manager.set_current_session(orig_session)
                mw._current_session_id = orig_session.session_id
            except Exception:
                pass
        mw._is_streaming = False
        mw._session_switched = False
        mw._reset_bottom_follow()
        mw._dismiss_pending_overlay_cards()
    except Exception:
        pass
    backend._session_engine_factory = None


def _seed_session(mw, sid: str, title: str, messages: list) -> None:
    """把会话写入隔离历史库 + SessionManager，供 _switch_to_session_by_id 读取。"""
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    from plugins.session_backend.services.clients import by_scope

    sm = by_scope(mw._window_id).session_manager
    sess = ChatSession(name=title)
    sess.session_id = sid
    sess.messages = messages
    sm.sessions.append(sess)
    mw.history_manager.save_session(messages=messages, title=title, session_id=sid, project="UI测试项目")
    mw.history_manager.flush()



def test_remote_history_mutation_rebuilds_current_qt_view(flow):
    """远端删一轮后 Qt 实际卡片和持久化历史一起更新，输入草稿不丢。"""
    from plugins.session_backend.capabilities.chat_projection import message_version
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.capabilities import bootstrap

    mw, qtbot, backend = flow["mw"], flow["qtbot"], flow["backend"]
    bootstrap.ensure_registered("ui")
    pool = CapabilityRegistry.get_instance().build_pool(
        plugin="remote-message-test", host=mw, surface="ui", declared={"session.message_action"}
    )
    edit_round = pool["session.message_action"]
    sid = "remote-history-view"
    flow["seeded"].add(sid)
    flow["history_sids"].add(sid)
    _seed_session(mw, sid, "远程消息测试", [
        {"role": "user", "content": "first-remote"},
        {"role": "assistant", "content": "reply-first"},
        {"role": "user", "content": "second-remote"},
        {"role": "assistant", "content": "reply-second"},
    ])
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: mw._current_session_id == sid and len(mw._message_batch) >= 4, timeout=10000)
    session = backend.get_current_session(sid)
    assert session is not None
    mw.input_area.setPlainText("桌面未发送草稿")
    assert edit_round(mw._window_id, sid, "delete", 0, message_version(session))["ok"]

    def contents():
        return [m.get("content") for batch in mw._message_batch for m in batch]

    qtbot.waitUntil(lambda: "second-remote" in contents() and "first-remote" not in contents(), timeout=10000)
    assert mw._current_session_id == sid
    assert edit_round(mw._window_id, sid, "undo", 0, message_version(session))["ok"]
    qtbot.waitUntil(lambda: "second-remote" not in contents(), timeout=10000)
    assert mw._current_session_id == sid
    assert mw.input_area.toPlainText() == "桌面未发送草稿"


@pytest.mark.parametrize("entry", ["startup", "startup_early", "project", "new_chat"])
def test_first_send_preserves_draft_workbench(flow, monkeypatch, entry):
    """首发保留新建页的插件页、动态页签和选中项，切走后仅本会话能恢复。"""
    from PyQt5.QtWidgets import QLabel

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    tm, mw, qtbot = flow["tm"], flow["mw"], flow["qtbot"]
    tm.resize(1500, 800)
    panel = tm.workbench_panel
    registry = UIPluginRegistry.get_instance()
    plugin = "test-draft-workbench"
    page_id = "draft-files"
    preview_id = registry._plugin_tab_key(plugin, "preview")
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    if entry in ("startup", "startup_early"):
        # ui_app 默认直接登记窗口。还原 main.py 先挂草稿、再延迟建会话的顺序。
        monkeypatch.setattr(tm, "_windows", [])
        monkeypatch.setattr(tm, "_window_to_index", {})
        tm.adopt_draft_window(mw)
        if entry == "startup":
            mw._create_new_session(defer_session_start_hook=True)
    elif entry == "project":
        mw._on_project_selected("工作台测试项目")
    else:
        _seed_session(mw, "wb-previous", "已有对话", [{"role": "user", "content": "之前的问题"}])
        flow["seeded"].add("wb-previous")
        assert tm._bind_session("wb-previous") is mw
        assert tm.enter_new_chat() is mw
    registry.register_workbench_tab(plugin, page_id, "文件", QLabel)
    try:
        tm.set_workbench_visible(True, animate=False, auto=False)
        assert tm.open_workbench_tab(page_id)
        files = panel._plugin_widgets[page_id]
        preview = QLabel("预览内容")
        assert registry.open_workbench_plugin_tab(plugin, "preview", "预览", preview)
        assert panel.current_tab_id() == preview_id
        before = list(panel._tab_order)
        if entry == "startup_early":
            mw._create_new_session(defer_session_start_hook=True)
        sid = tm._current_view_session_id()
        flow["seeded"].add(sid)
        mw._on_send_clicked("保留工作台")
        qtbot.waitUntil(lambda: bool(flow["engines"][sid].sent))
        assert tm.is_workbench_visible()
        assert panel._tab_order == before
        assert panel.current_tab_id() == preview_id
        assert panel._plugin_widgets[page_id] is files
        qtbot.waitUntil(lambda: panel._stack.currentWidget() is preview and preview.isVisible())
        assert panel._scope == registry._resolve_tab_scope() == sid
        assert not tm.collapse_workbench_if_auto()

        assert tm.enter_new_chat() is mw
        flow["seeded"].add(tm._current_view_session_id())
        assert not tm.is_workbench_visible()
        assert page_id not in panel._tab_order and not panel.has_card_tab(preview_id)
        assert tm.activate_session_window(sid)
        qtbot.waitUntil(lambda: panel.current_tab_id() == preview_id)
        assert tm.is_workbench_visible()
        assert page_id in panel._tab_order
        assert panel._stack.currentWidget() is preview
    finally:
        registry.close_workbench_plugin_tab(plugin, "preview")
        registry.unregister_workbench_tabs(plugin)
        tm.set_workbench_visible(False, animate=False)
        if tm._draft_window is mw:
            tm.promote_draft(mw)


@pytest.mark.parametrize("tools", [0, 69])
def test_desktop_observes_detached_background_turn(flow, tools):
    """微信等后台通道有自己的执行器。桌面打开同一历史只能旁听，不能接管执行。"""
    from types import SimpleNamespace

    from plugins.qt_frontend.main_widget import _card_round_snapshot_texts
    from plugins.session_backend.core.conversation.backend import ChatBackend
    from plugins.session_backend.core.conversation.chat_session import ChatSession, SessionManager

    mw, qtbot, svc = flow["mw"], flow["qtbot"], flow["svc"]
    sender = ChatBackend()
    sender._session_manager = SessionManager()
    sender._session_engine_factory = lambda session: _FakeEngine(session.session_id)
    sender.bind_service()
    session = ChatSession(name="后台通道")
    sid = session.session_id
    session.metadata["background_owner"] = ["system-im", "test-route"]
    session.messages = [{"role": "user", "content": "im ok"} for _ in range(2)]
    flow["history_sids"].add(sid)
    mw.history_manager.save_session(
        messages=session.messages, title="后台通道", session_id=sid, project="默认项目", metadata=dict(session.metadata)
    )
    mw.history_manager.flush()
    try:
        assert sender.send_to_session(sid, "新问题", session=session)
        owner = sender.session_runner(sid)
        engine = owner.engine
        session.add_user_message("新问题")
        engine.emit("user_added", session)
        # 长任务会超过桌面的历史分批加载阈值。磁盘快照仍然只有前两条，没有新提问或工具。
        for i in range(tools):
            cid = f"read-{i}"
            call = {"id": cid, "type": "function", "function": {"name": "read", "arguments": "{}"}}
            session.messages.extend([
                {"role": "assistant", "content": "", "tool_calls": [call]},
                {"role": "tool", "tool_call_id": cid, "name": "read", "content": "结果", "success": True},
            ])
        worker = SimpleNamespace(_current_session_messages=list(session.messages), _partial="已有内容")
        engine.get_current_worker = lambda: worker
        engine.emit("content_received", "已有内容")
        mw._switch_to_session_by_id(sid)
        qtbot.wait(100)
        assert svc.runner_of(sid) is owner
        assert mw._is_streaming
        assert any(m.get("content") == "新问题" for m in mw.session_manager.get_current_session().messages)

        def visible_reply():
            return _card_round_snapshot_texts(mw._current_assistant_card)[0]

        assert visible_reply() == "已有内容"
        assert _block_types(mw._current_assistant_card).count("tool_result") == tools
        qtbot.waitUntil(mw._current_assistant_card.isVisible, timeout=2000)
        engine.get_current_worker = lambda: None
        engine.emit("content_received", "后续正文")
        qtbot.waitUntil(lambda: "后续正文" in visible_reply(), timeout=2000)
        final = [*session.messages[:-1], dict(role="assistant", content="已有内容后续正文")]
        engine.emit("messages_updated", final)
        engine.emit("stream_finished", "已有内容后续正文")
        qtbot.waitUntil(lambda: not mw._is_streaming, timeout=2000)
        assert mw.session_manager.get_current_session().messages[-1]["content"] == "已有内容后续正文"
        assert not engine.stop_calls
        assert visible_reply() == "已有内容后续正文"

        # 窗口已打开，下一轮从后台发起。引擎可能先通知开始，再写入用户提问。
        previous = mw._current_assistant_card
        assert sender.send_to_session(sid, "第二问", session=session)
        session.add_user_message("第二问")
        engine.emit("user_added", session)
        qtbot.waitUntil(lambda: mw._is_streaming and mw._current_assistant_card is not previous, timeout=2000)
        assert any(b and b[0].get("content") == "第二问" for b in mw._message_batch)
        assert "已有内容" not in visible_reply()
        call = {"id": "t1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
        batch = [
            *session.messages,
            {"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "t1", "name": "read", "arguments": {}, "content": "结果", "success": True},
        ]
        engine.emit("messages_updated", batch)
        qtbot.waitUntil(lambda: _block_types(mw._current_assistant_card).count("tool_result") == 1, timeout=2000)
        engine.emit("content_received", "本轮回复")
        engine.emit("messages_updated", [*batch, dict(role="assistant", content="本轮回复")])
        engine.emit("stream_finished", "本轮回复")
        qtbot.waitUntil(lambda: not mw._is_streaming, timeout=2000)
        assert visible_reply() == "本轮回复"
        assert _block_types(mw._current_assistant_card).count("tool_result") == 1
        assert svc.runner_of(sid) is owner

        assert sender.send_to_session(sid, "停止测试", session=session)
        session.add_user_message("停止测试")
        engine.emit("user_added", session)
        qtbot.waitUntil(lambda: mw._is_streaming, timeout=2000)
        mw._on_stop_clicked()
        qtbot.waitUntil(lambda: not mw._is_streaming, timeout=2000)
        assert len(engine.stop_calls) == 1
        assert not svc.snapshot(sid)["running"]
    finally:
        svc.forget_session(sid)
        sender.cleanup()


def test_switch_away_keeps_background_stream_and_switch_back_restores_ui(flow):
    from plugins.session_events.activity import ActivityState

    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    # 会话 A：当前会话，绑定 fake 引擎
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend.bind_ui_session(sid_a, sa) is not None or backend._ui_session_id == sid_a
    assert sid_a in engines

    # 发送到 A（经统一服务 → 该会话 runner 引擎；真实 UI 回调触发 _on_stream_started）
    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    assert engine_a.sent and engine_a.sent[0][0] == "hi"
    row = svc.activity(sid_a)
    assert row is not None and row.state is ActivityState.RUNNING
    assert mw._is_streaming is True
    # 模拟发送后 session.messages 末尾为用户消息（worker 预处理写入）
    sa.messages.append({"role": "user", "content": "hi"})

    # 会话 B：写入历史 + SessionManager，经真实入口切会话
    _seed_session(
        mw, "ui-flow-b", "会话B", [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}]
    )
    flow["seeded"].add("ui-flow-b")
    mw._switch_to_session_by_id("ui-flow-b")
    qtbot.wait(80)

    assert backend._ui_session_id == "ui-flow-b"
    assert mw._is_streaming is False  # 窗口展示状态已复位
    assert engine_a.is_streaming is True  # 后台会话不停流
    assert not engine_a.stop_calls
    assert svc.activity(sid_a) is not None and svc.activity(sid_a).state is ActivityState.RUNNING
    # 切走后 A 的 chunk 无头：UI 回调不再被调用（不进入流式展示）
    engine_a.emit("content_received", "后台片段")
    assert mw._is_streaming is False

    # 切回运行中的 A：UI 回调恢复 + 流式卡片/按钮重建
    mw._switch_to_session_by_id(sid_a)
    qtbot.wait(80)
    assert backend._ui_session_id == sid_a
    assert mw._is_streaming is True
    assert mw._session_switched is False
    assert mw._current_assistant_card is not None
    # 切回后引擎事件重新驱动 UI（content_received 进入当前助手卡）
    engine_a.emit("content_received", "继续输出")

    # 流结束：活动表移除 + UI 收尾
    engine_a.emit("stream_finished", "done")
    qtbot.wait(120)
    assert svc.activity(sid_a) is None
    assert mw._is_streaming is False


def test_switch_model_after_reopening_session_changes_next_request(flow, monkeypatch):
    mw, qtbot = flow["mw"], flow["qtbot"]
    configs = {
        "old-provider": {"provider_name": "Old", "模型名称": "old-model", "API_URL": "https://old.invalid"},
        "new-provider": {"provider_name": "New", "模型名称": "new-model", "API_URL": "https://new.invalid"},
    }
    monkeypatch.setattr(mw, "_valid_configs", configs)
    monkeypatch.setattr(mw, "_load_model_configs", lambda *args, **kwargs: None)
    monkeypatch.setattr(mw, "_update_balance_display", lambda: None)
    monkeypatch.setattr(mw.cfg, "set", lambda *args, **kwargs: None)

    manager = mw.session_manager
    original = manager.create_new_session()
    sid = original.session_id
    flow["seeded"].add(sid)
    original.metadata["model"] = {"config_id": "old-provider", "model_name": "old-model"}
    original.messages = [{"role": "user", "content": "已有对话"}]
    mw.history_manager.save_session(
        messages=original.messages, title="模型切换", session_id=sid, metadata=original.metadata
    )
    mw.history_manager.flush()

    # 前端按会话 ID 复用镜像。切到草稿再打开历史，检查模型修改能传入下一次请求。
    draft = manager.create_new_session()
    flow["seeded"].add(draft.session_id)
    mw._switch_to_session_by_id(sid)
    assert manager.get_current_session() is original
    assert original.session_id == sid and original.messages[0]["content"] == "已有对话"
    mw._on_model_selected_from_popup("new-provider", "new-model")
    mw._on_send_clicked("换模型后继续")
    engine = flow["engines"][sid]
    qtbot.waitUntil(lambda: bool(engine.sent))

    request = engine.sent[-1][1]["_llm_config"]
    assert (request["config_id"], request["模型名称"], request["API_URL"]) == (
        "new-provider",
        "new-model",
        "https://new.invalid",
    )
    assert [s for s in manager.get_all_sessions() if s.session_id == sid] == [manager.get_current_session()]


def test_background_stream_finish_persists_and_visible_after_switch_back(runtime_stats_ui, flow):
    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [
        {"role": "user", "content": "问题 A"},
        {"role": "assistant", "content": "回答 A", "elapsed": 12.5, "_identity": {"name": "前一轮助手"}},
    ]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(60)
    assert backend.bind_ui_session(sid_a, sa) is not None or backend._ui_session_id == sid_a

    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    sa.messages.append({"role": "user", "content": "hi"})

    _seed_session(
        mw, "ui-flow-b2", "会话B2", [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}]
    )
    flow["seeded"].add("ui-flow-b2")
    mw._switch_to_session_by_id("ui-flow-b2")
    qtbot.wait(80)
    assert backend._ui_session_id == "ui-flow-b2"

    # 后台会话落盘（无头）：worker 快照合并 + 持久化
    worker_snapshot = [
        {"role": "user", "content": "问题 A"},
        {"role": "assistant", "content": "回答 A"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "最终回答"},
    ]
    engine_a.emit("messages_updated", worker_snapshot)
    engine_a.emit("stream_finished", "最终回答")
    qtbot.wait(120)

    assert svc.activity(sid_a) is None
    record = mw.history_manager.get_session_by_session_id(sid_a, cache_messages=False)
    assert record is not None
    replies = {m.get("content"): m for m in record["messages"] if m.get("role") == "assistant"}
    assert replies["回答 A"]["elapsed"] == 12.5
    assert replies["最终回答"]["elapsed"] >= 0

    # 切回 A（已完成）：展示来自历史库的最新消息
    mw._switch_to_session_by_id(sid_a)
    qtbot.wait(80)
    cur = mw.session_manager.get_current_session()
    assert cur is not None and cur.session_id == sid_a
    assert "最终回答" in [m.get("content") for m in cur.messages]
    assert mw._is_streaming is False
    from plugins.qt_frontend.widgets.message_card import _format_elapsed

    reply_batches = [i for i, batch in enumerate(mw._message_batch) if batch and batch[0]["role"] == "assistant"]
    assert len(reply_batches) == 2
    for batch_idx, reply in zip(reply_batches, (replies["回答 A"], replies["最终回答"]), strict=True):
        if mw._batch_cards[batch_idx] is None:
            assert mw._restore_batch_ui(batch_idx)
        card = next(card for card in mw._batch_cards[batch_idx] if card.role == "assistant")
        label = card._footer_stat_labels["runtime-elapsed"]
        assert label is not None and not label.isHidden()
        assert label.text() == _format_elapsed(reply["elapsed"])


def test_background_and_foreground_streams_run_concurrently(flow):
    """并发对话：A 后台流与 B 前台流同时运行、事件互相隔离、先完成后切回。"""
    from plugins.session_events.activity import ActivityState

    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(60)
    assert backend.bind_ui_session(sid_a, sa) is not None or backend._ui_session_id == sid_a

    # A 开始流式，然后切走（A 转后台继续跑）
    assert backend.send_message_to_engine("hi-A") is True
    engine_a = engines[sid_a]
    _seed_session(
        mw, "ui-flow-b", "会话B", [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}]
    )
    flow["seeded"].add("ui-flow-b")
    mw._switch_to_session_by_id("ui-flow-b")
    qtbot.wait(80)
    assert backend._ui_session_id == "ui-flow-b"
    assert engine_a.is_streaming is True

    # B 前台发送：两条流并行（各自引擎、各自活动行）
    assert backend.send_message_to_engine("hi-B") is True
    engine_b = engines["ui-flow-b"]
    assert engine_b.sent and engine_b.sent[0][0] == "hi-B"
    assert engine_a.is_streaming is True and engine_b.is_streaming is True
    assert svc.activity(sid_a) is not None and svc.activity(sid_a).state is ActivityState.RUNNING
    assert svc.activity("ui-flow-b") is not None and svc.activity("ui-flow-b").state is ActivityState.RUNNING
    assert mw._is_streaming is True

    # 事件隔离：各自订阅者只收自己会话的 chunk
    got_a: list = []
    got_b: list = []
    svc.subscribe(sid_a, lambda sid, e: got_a.append(e["type"]))
    svc.subscribe("ui-flow-b", lambda sid, e: got_b.append(e["type"]))
    engine_a.emit("content_received", "A-chunk")
    engine_b.emit("content_received", "B-chunk")
    assert got_a == ["stream_chunk"] and got_b == ["stream_chunk"]

    # 前台 B 先结束：A 后台流不受影响
    engine_b.emit("stream_finished", "B done")
    qtbot.wait(80)
    assert svc.activity("ui-flow-b") is None
    assert svc.activity(sid_a) is not None and svc.activity(sid_a).state is ActivityState.RUNNING
    assert engine_a.is_streaming is True
    assert mw._is_streaming is False

    # 切回仍在流式的 A：流式 UI 恢复；收尾后活动表清空
    mw._switch_to_session_by_id(sid_a)
    qtbot.wait(80)
    assert mw._is_streaming is True
    engine_a.emit("stream_finished", "A done")
    qtbot.wait(100)
    assert svc.activity(sid_a) is None
    assert svc.list_active() == []
    assert mw._is_streaming is False


def test_parallel_limit_queues_and_auto_dispatches(flow):
    """并行槽满：前台 B 发送排队；A 结束后服务自动派发 B（stream_started 驱动 UI 进流式）。"""
    from plugins.session_events.activity import ActivityState

    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    old_limit = svc.policy.max_parallel_runs
    svc.policy.max_parallel_runs = 1
    try:
        sa = mw.session_manager.get_current_session()
        sid_a = sa.session_id
        flow["history_sids"].add(sid_a)
        sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
        mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
        mw.history_manager.flush()
        mw._display_current_session()
        qtbot.wait(60)
        assert backend.bind_ui_session(sid_a, sa) is not None or backend._ui_session_id == sid_a

        assert backend.send_message_to_engine("hi-A") is True
        engine_a = engines[sid_a]
        _seed_session(
            mw, "ui-flow-b", "会话B", [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}]
        )
        flow["seeded"].add("ui-flow-b")
        mw._switch_to_session_by_id("ui-flow-b")
        qtbot.wait(80)
        assert backend._ui_session_id == "ui-flow-b"

        # B 前台发送：并行槽被 A 占满 → B 排队（尚未启动）
        assert backend.send_message_to_engine("hi-B") is True
        engine_b = engines["ui-flow-b"]
        assert engine_b.sent == []
        assert svc.snapshot("ui-flow-b")["queued"] == 1
        assert svc.activity("ui-flow-b") is None
        assert mw._is_streaming is False
        assert svc.activity(sid_a) is not None and svc.activity(sid_a).state is ActivityState.RUNNING

        # A 后台结束 → 槽空出 → 服务自动派发 B，stream_started 驱动 UI 进入流式
        engine_a.emit("stream_finished", "A done")
        qtbot.wait(100)
        assert engine_b.sent == [("hi-B", {})]
        assert svc.activity("ui-flow-b") is not None and svc.activity("ui-flow-b").state is ActivityState.RUNNING
        assert mw._is_streaming is True

        engine_b.emit("stream_finished", "B done")
        qtbot.wait(100)
        assert svc.activity("ui-flow-b") is None
        assert mw._is_streaming is False
    finally:
        svc.policy.max_parallel_runs = old_limit


@pytest.mark.parametrize("streaming", [False, True])
def test_project_switch_from_conversation_has_immediate_home(flow, monkeypatch, streaming):
    """已有对话切到其他项目，当帧提供首页，后台流继续收消息。"""
    mw, tm, qtbot = flow["mw"], flow["tm"], flow["qtbot"]
    origin = mw._current_project
    monkeypatch.setattr(type(mw), "_WELCOME_STARTUP_MERGE_S", 0)
    monkeypatch.setattr(mw, "_first_run_enabled", False)
    sid = "switch-project-source"
    _seed_session(mw, sid, "切换前", [{"role": "user", "content": "旧项目的问题"}])
    flow["seeded"].add(sid)
    assert tm._bind_session(sid) is mw
    qtbot.waitUntil(lambda: mw.input_area.updatesEnabled() and not mw._welcome_layout_active)
    if streaming:
        assert mw.backend.send_message_to_engine("继续回答")
        assert mw._is_streaming

    try:
        tm._on_new_session_in_workspace("切换后", "")
        flow["history_sids"].add(mw._current_session_id)
        assert mw._current_project == "切换后" and mw._current_session_id != sid
        assert mw.input_area.updatesEnabled() and mw._welcome_footer.showing_home
        assert mw._welcome_card_cache[mw._window_id].viewer.isVisible()
        if streaming:
            engine = flow["engines"][sid]
            assert engine.is_streaming and not engine.stop_calls
            engine.emit("content_received", "继续输出")
            engine.emit("stream_finished", "已完成")
            qtbot.waitUntil(lambda: flow["svc"].activity(sid) is None)
            assert mw._welcome_footer.showing_home
    finally:
        mw._on_project_selected(origin)


def test_new_chat_while_streaming_keeps_stream_uninterrupted(flow):
    """流式中点「新建会话」（真实入口 tm.enter_new_chat）：旧会话转后台继续流，
    不得 stop_streaming 打断；新会话绑定 UI 且窗口状态复位为空闲。"""
    from plugins.session_events.activity import ActivityState

    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend.bind_ui_session(sid_a, sa) is not None or backend._ui_session_id == sid_a

    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    assert mw._is_streaming is True
    sa.messages.append({"role": "user", "content": "hi"})
    row = svc.activity(sid_a)
    assert row is not None and row.state is ActivityState.RUNNING

    # 真实用户入口：流式输出中新建会话
    tm.enter_new_chat()
    qtbot.wait(80)

    assert not engine_a.stop_calls, "新建会话不得停止并发会话的流"
    assert engine_a.is_streaming is True, "旧会话应转后台继续流"
    row = svc.activity(sid_a)
    assert row is not None and row.state is ActivityState.RUNNING, "活动表应保留旧会话 RUNNING 行"

    new_sess = mw.session_manager.get_current_session()
    assert new_sess is not None and new_sess.session_id != sid_a
    flow["history_sids"].add(new_sess.session_id)
    assert backend._ui_session_id == new_sess.session_id
    assert mw._is_streaming is False, "新会话窗口展示状态应为空闲"
    assert mw._ai_state == "idle"

    # 旧会话后台继续流：无头收尾后活动表移除
    engine_a.emit("content_received", "后台片段")
    engine_a.emit("stream_finished", "A done")
    qtbot.wait(120)
    assert svc.activity(sid_a) is None
    assert mw._is_streaming is False


@pytest.mark.parametrize("action", ["clear", "undo"])
def test_new_chat_after_clear_and_resend_keeps_stream(flow, monkeypatch, action):
    """原会话清空到没有历史记录后重发，新建再切回应继续同一轮。"""
    tm, mw, qtbot = flow["tm"], flow["mw"], flow["qtbot"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    session = mw.session_manager.get_current_session()
    sid = session.session_id
    flow["history_sids"].add(sid)
    session.messages = [{"role": "user", "content": "旧问题"}]
    mw.history_manager.save_session(messages=session.messages, session_id=sid, title="清空前")
    mw.history_manager.flush()
    mw._display_current_session()
    if action == "undo":
        card = next(card for batch in mw._batch_cards for card in batch or [] if card.role == "user")
        mw._undo_from_message(card)
    else:
        mw._on_clear_shortcut()
    assert mw.backend.selected_session_id == sid
    assert mw.history_manager.find_index_by_session_id(sid) is None

    mw._on_send_clicked("重新提问")
    qtbot.waitUntil(lambda: bool(flow["engines"][sid].sent))
    engine = flow["engines"][sid]
    session.messages.append({"role": "user", "content": "重新提问"})
    engine.emit("messages_updated", list(session.messages))
    assert mw._is_streaming and mw.backend.is_session_pinned(sid)
    assert mw._current_session_id == sid
    if action == "clear":
        # 即使 UI 缓存过期，也必须保护后端实际绑定的运行中会话。
        mw._current_session_id = "stale-session"

    assert tm.enter_new_chat() is mw
    flow["history_sids"].add(mw._current_session_id)
    assert not engine.stop_calls
    assert engine.is_streaming
    assert mw._current_session_id != sid and not mw._is_streaming
    mw._switch_to_session_by_id(sid)
    assert mw._current_session_id == sid and mw._is_streaming
    assert flow["engines"][sid] is engine
    engine.emit("content_received", "继续输出")
    qtbot.waitUntil(lambda: "继续输出" in mw._current_assistant_card.get_plain_text())
    engine.emit("stream_finished", "继续输出")
    qtbot.waitUntil(lambda: not mw._is_streaming)


@pytest.mark.parametrize("stored,new_draft", [(False, False), (False, True), (True, False)])
def test_send_error_before_receipt_keeps_unstored_draft(flow, monkeypatch, tmp_path, stored, new_draft):
    """预处理先报告错误再返回拒绝时，只恢复尚未入库、没有被用户继续编辑的输入。"""
    mw, qtbot = flow["mw"], flow["qtbot"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    sent, notices = [], []
    from plugins.qt_frontend.main_widget import InfoBar

    monkeypatch.setattr(InfoBar, "warning", lambda title, detail, **kw: notices.append(detail))
    attachment = tmp_path / "资料.txt"
    attachment.touch()
    mw.input_area.setPlainText("请保留这条问题")
    mw._on_files_dropped([str(attachment)])
    original = mw.input_area.toPlainText()

    def refuse(text, **kwargs):
        sent.append(text)
        if stored:
            session = flow["backend"].session_runner(sid).session
            session.add_user_message(text, _turn_id=kwargs["_turn_id"])
            engine.emit("messages_updated", list(session.messages))
        if new_draft:
            mw.input_area.setPlainText("后续草稿")
        engine.emit("error", "消息预处理失败，未能启动")
        return False

    monkeypatch.setattr(engine, "send_message", refuse)
    mw._on_send_clicked()
    qtbot.waitUntil(lambda: bool(sent) and not mw._is_streaming)
    qtbot.waitUntil(lambda: mw.__dict__.get("_submitting_reply_token") is None)
    qtbot.wait(80)
    assert len(sent) == 1
    assert mw.input_area.toPlainText() == ("后续草稿" if new_draft else "" if stored else original)
    expected = [] if new_draft or stored else [str(attachment)]
    assert mw._attachments == mw.input_area.inline_file_paths() == expected
    assert mw._current_session_id == sid
    if not stored:
        assert mw._current_assistant_card is None
        assert any("消息预处理失败" in text for text in notices)


def _start_first_turn(flow, monkeypatch):
    """模拟引擎已接单、首问尚未回传的窗口期。"""
    mw = flow["mw"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    mw._create_new_session(force_in_place=True)
    session = mw.session_manager.get_current_session()
    sid = session.session_id
    flow["history_sids"].add(sid)
    mw._on_send_clicked("第一问")
    flow["qtbot"].waitUntil(lambda: bool(flow["engines"][sid].sent))
    assert mw._is_streaming and mw.backend.is_session_pinned(sid)
    return session, flow["engines"][sid]


@pytest.mark.parametrize("target", ["new", "history", "project", "cancel"])
def test_navigation_before_dispatch_preserves_send(flow, monkeypatch, target):
    mw, tm, qtbot = flow["mw"], flow["tm"], flow["qtbot"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    other = "ui-dispatch-history"
    _seed_session(mw, other, "旧会话", [{"role": "user", "content": "之前的问题"}])
    flow["seeded"].add(other)
    mw._on_send_clicked("先发送，再新建")
    assert mw._deferred_send_pending
    tm.enter_new_chat()
    if target == "history":
        tm._on_activity_strip_activated(other)
    elif target == "project":
        mw._on_project_selected("新工作区")
    elif target == "cancel":
        tm._on_activity_strip_activated(sid)
    engine = flow["engines"][sid]
    if target == "cancel":
        qtbot.waitUntil(lambda: bool(engine.sent))
        qtbot.wait(30)
        assert mw._current_session_id == sid
    else:
        qtbot.waitUntil(lambda: mw._current_session_id != sid)
        flow["history_sids"].add(mw._current_session_id)
        if target == "history":
            assert mw._current_session_id == other
        if target == "project":
            assert mw._current_project == "新工作区"
    assert [text for text, _ in engine.sent] == ["先发送，再新建"]
    assert engine.is_streaming and not engine.stop_calls
    engine.emit("stream_finished", "第一轮结束")


@pytest.mark.parametrize("stop", [False, True])
def test_navigation_during_image_encoding(flow, monkeypatch, tmp_path, stop):
    from threading import Event

    from PyQt5.QtGui import QImage

    mw, tm, qtbot = flow["mw"], flow["tm"], flow["qtbot"]
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    image = QImage(8, 8, QImage.Format_RGB32)
    image.fill(0)
    path = str(tmp_path / "input.png")
    assert image.save(path)
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "gpt-4o"})
    monkeypatch.setattr(mw, "_prepare_attachments", lambda text, paths, vision: (text, paths))
    entered, release = Event(), Event()
    encode = mw._encode_image_attachments_to_multimodal

    def slow_encode(**kwargs):
        entered.set()
        release.wait(5)
        return encode(**kwargs)

    monkeypatch.setattr(mw, "_encode_image_attachments_to_multimodal", slow_encode)
    try:
        mw._on_send_clicked("图片问题", attachment_paths=[path])
        qtbot.waitUntil(entered.is_set)
        tm.enter_new_chat()
        assert mw._current_session_id == sid and not engine.sent
        if stop:
            mw._on_stop_clicked()
        with qtbot.waitSignal(mw._deferred_send_ready):
            release.set()
        if stop:
            assert mw._current_session_id == sid and not engine.sent and not mw._is_streaming
        else:
            qtbot.waitUntil(lambda: mw._current_session_id != sid)
            flow["history_sids"].add(mw._current_session_id)
            assert len(engine.sent) == 1 and engine.sent[0][1]["_image_attachments"] == [path]
            assert engine.is_streaming and not engine.stop_calls
            engine.emit("stream_finished", "图片回复")
    finally:
        release.set()


def test_navigation_cleared_view_cannot_consume_other_queue(flow, monkeypatch):
    mw = flow["mw"]
    other = {"id": "q-other", "session_id": "other", "text": "后台消息", "state": "queued"}
    monkeypatch.setattr(mw, "_pending_message_queue", [other])
    monkeypatch.setattr(mw, "_current_session_id", None)
    changes = []
    monkeypatch.setattr(mw.backend, "edit_queued", lambda *args: changes.append(args) or True)
    monkeypatch.setattr(mw, "_continue_from_entry", changes.append)
    visible = mw._pending_entries_for(mw._current_session_id)
    mw._on_queue_edit_requested("q-other", "修改")
    mw._on_queue_insert_requested("q-other")
    mw._on_queue_remove_requested("q-other")
    mw._clear_pending_message_queue()
    assert not changes and not visible
    assert mw._pending_message_queue == [other] and other["text"] == "后台消息"


def test_navigation_branch_uses_bound_stream(flow, monkeypatch):
    mw = flow["mw"]
    session, engine = _start_first_turn(flow, monkeypatch)
    session.messages.append({"role": "user", "content": "第一问"})
    engine.emit("messages_updated", list(session.messages))
    mw._current_session_id = "stale-session"
    mw._session_dirty = False
    mw._create_branched_session(session.messages, "新分支")
    flow["history_sids"].add(mw._current_session_id)
    assert mw._current_session_id != session.session_id
    assert not engine.stop_calls and engine.is_streaming
    engine.emit("stream_finished", "原会话完成")


def test_navigation_vanished_history_restores_stream(flow, monkeypatch):
    """历史索引命中后记录消失，旧会话应仍能显示下一段正文。"""
    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    session.messages.append({"role": "user", "content": "第一问"})
    engine.emit("messages_updated", list(session.messages))
    other = "ui-vanished-history"
    _seed_session(mw, other, "旧会话", [{"role": "user", "content": "之前的问题"}])
    flow["seeded"].add(other)

    def vanished(*args, **kwargs):
        raise LookupError("找不到历史会话")

    monkeypatch.setattr(mw.backend, "restore_history", vanished)
    assert flow["tm"]._bind_session(other) is None
    assert mw._current_session_id == session.session_id
    assert mw._is_streaming and not mw._session_switched
    engine.emit("content_received", "继续更新")
    qtbot.waitUntil(lambda: "继续更新" in mw._current_assistant_card.get_plain_text())
    engine.emit("stream_finished", "继续更新")


def test_navigation_missing_history_keeps_current_reply(flow, monkeypatch):
    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    card = mw._current_assistant_card
    mw._load_session_from_record({"session_id": "missing-history-row"})
    qtbot.waitUntil(lambda: not mw._loading_session_id)
    assert mw.backend.selected_session_id == session.session_id
    assert mw._is_streaming and not mw._session_switched
    assert mw._current_assistant_card is card
    engine.emit("content_received", "继续更新")
    qtbot.waitUntil(lambda: "继续更新" in card.get_plain_text())
    engine.emit("stream_finished", "继续更新")


@pytest.mark.parametrize("temporary", [True, False])
def test_temporary_flag_before_first_user_added(flow, monkeypatch, temporary):
    mw = flow["mw"]
    monkeypatch.setattr(mw, "_temp_sessions", {})
    mw.set_temp_scope(temporary)
    session, engine = _start_first_turn(flow, monkeypatch)
    assert session.is_temp is temporary
    flow["tm"].enter_new_chat(temp_scope=not temporary)
    flow["history_sids"].add(mw._current_session_id)
    assert mw._current_session_id != session.session_id
    assert session.is_temp is temporary
    assert flow["backend"].session_runner(session.session_id).session.is_temp is temporary
    if temporary:
        assert session.session_id in mw._temp_sessions
    assert engine.is_streaming
    engine.emit("stream_finished", "完成")
    mw.set_temp_scope(False)


def test_delayed_cleanup_does_not_save_next_reply(flow, monkeypatch):
    mw, qtbot = flow["mw"], flow["qtbot"]
    _, engine = _start_first_turn(flow, monkeypatch)
    engine.emit("stream_finished", "第一轮结束")
    assert not mw._is_streaming
    mw._on_send_clicked("下一轮")
    assert mw._is_streaming
    saved = []
    monkeypatch.setattr(mw, "_save_current_session_to_history", lambda: saved.append(mw._current_session_id))
    qtbot.waitUntil(lambda: len(engine.sent) == 2)
    assert saved == []
    engine.emit("stream_finished", "第二轮结束")


def test_delayed_terminal_does_not_finish_next_reply(flow, monkeypatch):
    mw = flow["mw"]
    sid = mw._current_session_id
    completed = []
    monkeypatch.setattr(mw, "_on_stream_finished", completed.append)
    monkeypatch.setattr(mw.backend, "session_snapshot", lambda sid: {"running": False})
    mw._on_ui_service_event(sid, {"type": "run_finished", "request_id": "old"})
    # 新轮已提交，服务尚未回传新 request_id。
    mw._reply_token = object()
    mw._is_streaming = True
    mw._deferred_send_pending = 0
    flow["qtbot"].wait(30)
    assert not completed


def test_history_panel_switch_keeps_stream_and_row_has_project_icon(flow):
    """历史面板点另一个会话（_load_session_from_record）：旧会话不停流；
    活动行带会话项目 → 条上项目 icon 有值（折叠态窄条不再空白）。"""
    from plugins.session_events.activity import ActivityState

    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    mw.backend.edit_session(sa, "location", project="DriFox")
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(
        messages=sa.messages, title="会话A", session_id=sid_a, project="DriFox"
    )
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend.bind_ui_session(sid_a, sa) is not None or backend._ui_session_id == sid_a

    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    sa.messages.append({"role": "user", "content": "hi"})
    row = svc.activity(sid_a)
    assert row is not None and row.state is ActivityState.RUNNING
    assert row.project == "DriFox", "活动行 project 应取会话自身项目"
    assert row.title, "活动行 title 应取会话标题"
    strip = getattr(tm, "_activity_strip", None)
    assert strip is not None
    idx = strip.index_of(sid_a)
    assert idx >= 0
    item = tm._tab_panel._items[idx]
    assert item._project_initials, "活动条行缺项目 icon（折叠态窄条会变空白行）"
    assert item._project_color

    # 历史面板点开另一个会话
    _seed_session(
        mw,
        "ui-flow-h",
        "会话H",
        [{"role": "user", "content": "问题 H"}, {"role": "assistant", "content": "回答 H"}],
    )
    flow["seeded"].add("ui-flow-h")
    record = mw.history_manager.get_session_by_session_id("ui-flow-h", cache_messages=False)
    assert record
    mw._load_session_from_record(record)
    qtbot.wait(80)

    assert not engine_a.stop_calls, "历史面板切会话不得停止并发会话的流"
    assert engine_a.is_streaming is True
    row = svc.activity(sid_a)
    assert row is not None and row.state is ActivityState.RUNNING
    assert backend._ui_session_id == "ui-flow-h"
    assert mw._is_streaming is False

    engine_a.emit("stream_finished", "A done")
    qtbot.wait(120)
    assert svc.activity(sid_a) is None


def test_handoff_new_session_keeps_worktree_and_pending_queue(flow):
    """交接（handoff → _handle_action_new）：新会话继承当前工作树（不回主仓库），
    且保留用户待发（排队）消息；普通新建回主仓库且旧队列仍属于原会话。"""
    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    calls: list = []

    class _FakeWtSvc:
        def on_session_loaded(self, _mw, record):
            calls.append(dict(record or {}))

    cls = mw.__class__
    old_svc = cls.__dict__.get("_worktree_service")
    cls._worktree_service = staticmethod(lambda: _FakeWtSvc())
    try:
        old_sid = mw.session_manager.get_current_session().session_id
        queued = [{"id": "q1", "text": "排队消息", "session_id": old_sid}]
        mw._pending_message_queue = [dict(entry) for entry in queued]
        flow["history_sids"].add(old_sid)

        mw._handle_action_new({})
        qtbot.wait(80)

        new_sid = mw.session_manager.get_current_session().session_id
        flow["history_sids"].add(new_sid)
        assert new_sid != old_sid
        assert calls == [], "交接新建不得调 on_session_loaded({}) 回主仓库（应留在原工作树）"
        queued[0]["session_id"] = new_sid
        assert mw._pending_entries_for(new_sid) == queued
        assert not mw._pending_entries_for(old_sid)

        # 普通新建时待发消息留在原会话。
        calls.clear()
        mw._pending_message_queue = [dict(entry) for entry in queued]
        mw._create_new_session(close_history=True, force_in_place=True)
        qtbot.wait(60)
        flow["history_sids"].add(mw.session_manager.get_current_session().session_id)
        assert calls == [{}], "普通新建应显式回主仓库"
        assert mw._pending_message_queue == queued, "排队消息按会话归属：新建会话也不清空（旧会话后台续发）"
    finally:
        if old_svc is not None:
            cls._worktree_service = old_svc
        else:
            delattr(cls, "_worktree_service")
        mw._pending_message_queue = []


def test_handoff_action_bundle_continues_in_new_session(flow, monkeypatch):
    """交接三连（interrupt → new → send）：new 之后的继续指令必须落到新会话。

    统一会话后 action_queue 的 send 带发起时的 expected_session_id（源会话）。
    new 切到新会话后，若按源会话定向派发，继续指令会被发回源会话（后台），
    新会话空转；这里锁定 send 随 new 重定基到新会话（走当前会话发送路径）。
    """
    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    from plugins.session_backend.core.conversation.action_queue import get_action_queue

    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend._ui_session_id == sid_a
    count_before = len(engines[sid_a].sent)

    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    wid = str(mw._window_id)
    queue = get_action_queue()
    queue.clear(wid)
    try:
        # 模拟 update_handoff 在流式 tool 执行中入队：busy 守卫拦住入队观察者的立即 drain，
        # 三连动作留在队列里由本轮结束的 drain 按序执行。
        engines[sid_a]._streaming = True
        assert queue.enqueue(wid, "interrupt", {"expected_session_id": sid_a})
        assert queue.enqueue(wid, "new", {"expected_session_id": sid_a, "title": "交接延续"})
        assert queue.enqueue(wid, "send", {
            "text": "继续完成「会话A」会话的交接任务。",
            "expected_session_id": sid_a,
            "mode": "queue",
            "hook_event": "SessionSend",
            "ephemeral": False,
        })
        engines[sid_a]._streaming = False
        mw._drain_action_queue()
        qtbot.wait(200)

        new_sid = mw.session_manager.get_current_session().session_id
        flow["history_sids"].add(new_sid)
        assert new_sid != sid_a
        assert backend._ui_session_id == new_sid
        eng_new = engines.get(new_sid)
        assert eng_new is not None and eng_new.sent, "继续指令必须发到新会话引擎"
        assert "继续完成" in eng_new.sent[0][0]
        assert len(engines[sid_a].sent) == count_before, "源会话不得收到继续指令（后台继续跑）"
    finally:
        queue.clear(wid)

def test_handoff_action_bundle_from_background_session_continues_in_new_session(flow, monkeypatch):
    """后台会话（非当前前台）触发交接三连：new 不得被丢弃，继续指令落到新会话。

    统一会话后后台会话上下文超阈值触发 update_handoff → interrupt/new/send 三连
    的 expected_session_id 是源会话（不在前台）。旧逻辑 new 被 _action_session_matches
    按「不匹配当前会话」丢弃 → send 定向派发回后台源会话，原会话循环续跑、新会话
    永不出现。这里锁定：切回源会话恢复上下文后新建会话，继续指令发到新会话。
    """
    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    from plugins.session_backend.core.conversation.action_queue import get_action_queue

    # 源会话 A：当前会话，发消息进入流式
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    sa.messages.append({"role": "user", "content": "hi"})
    count_before = len(engine_a.sent)

    # 切到 B：A 转后台继续流（统一会话：切走不停流）
    _seed_session(
        mw, "ui-flow-bg-b", "会话B",
        [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}],
    )
    flow["seeded"].add("ui-flow-bg-b")
    mw._switch_to_session_by_id("ui-flow-bg-b")
    qtbot.wait(80)
    assert backend._ui_session_id == "ui-flow-bg-b"
    assert engine_a.is_streaming is True

    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    wid = str(mw._window_id)
    queue = get_action_queue()
    queue.clear(wid)
    try:
        assert queue.enqueue(wid, "interrupt", {"expected_session_id": sid_a})
        assert queue.enqueue(wid, "new", {"expected_session_id": sid_a, "title": "交接延续"})
        assert queue.enqueue(wid, "send", {
            "text": "继续完成「会话A」会话的交接任务。",
            "expected_session_id": sid_a,
            "mode": "queue",
            "hook_event": "SessionSend",
            "ephemeral": False,
        })
        mw._drain_action_queue()
        qtbot.wait(250)

        new_sid = mw.session_manager.get_current_session().session_id
        flow["history_sids"].add(new_sid)
        assert new_sid not in (sid_a, "ui-flow-bg-b"), "后台会话交接必须新建会话"
        assert backend._ui_session_id == new_sid
        eng_new = engines.get(new_sid)
        assert eng_new is not None and eng_new.sent, "继续指令必须发到新会话引擎"
        assert "继续完成" in eng_new.sent[0][0]
        assert len(engine_a.sent) == count_before, "源会话不得收到继续指令（后台循环续跑）"
        assert engine_a.is_streaming is False, "源会话应被交接 interrupt 定向停止"
    finally:
        queue.clear(wid)


def test_handoff_action_from_background_session_keeps_current_view(flow, monkeypatch, tmp_path):
    """后台会话触发 handoff：新会话留在后台继续，当前查看的会话不被切走。"""
    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    from types import SimpleNamespace

    from plugins.session_backend.core.conversation.action_queue import get_action_queue
    from tests.plugins.test_handoff_plugin_hooks import _load_hook

    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    mw.backend.edit_session(sa, "runtime", runtime_id="builtin")
    mw.backend.edit_session(sa, "location", project="UI测试项目")
    mw.backend.set_session_model(sid_a, "cfg", "ui-test-model", "test")
    mw.backend.edit_session(
        sa,
        "replace_messages",
        messages=[
            {"role": "user", "content": "问题 A"},
            {"role": "assistant", "content": "回答 A"},
        ],
    )
    mw.history_manager.save_session(
        messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目", metadata=sa.metadata
    )
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    sa.messages.append({"role": "user", "content": "hi"})

    # 切到 B：A 留在窗口内作为后台会话；A 本轮随后正常结束。
    _seed_session(
        mw, "ui-flow-bg-handoff-b", "会话B",
        [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}],
    )
    flow["seeded"].add("ui-flow-bg-handoff-b")
    mw._switch_to_session_by_id("ui-flow-bg-handoff-b")
    qtbot.wait(80)
    assert backend._ui_session_id == "ui-flow-bg-handoff-b"
    engine_a.emit("stream_finished", "A done")
    qtbot.wait(80)

    hook = _load_hook("inject_handoff.py")
    monkeypatch.setattr(hook, "_data_dir", lambda: tmp_path)

    def trigger(name, context, **kwargs):
        if name != "SessionStart":
            return []
        output = hook.hook(name, context)
        return [SimpleNamespace(success=True, output=output, status_message="")]

    monkeypatch.setattr(backend, "_hook_manager", SimpleNamespace(trigger_event=trigger))

    wid = str(mw._window_id)
    queue = get_action_queue()
    queue.clear(wid)
    try:
        assert queue.enqueue(wid, "handoff", {
            "expected_session_id": sid_a,
            "title": "交接延续",
            "content": "## 任务目标\n继续核对 HANDOFF-1",
            "text": "继续完成「会话A」会话的交接任务。",
        })
        mw._drain_action_queue()
        qtbot.wait(250)

        assert mw.session_manager.get_current_session().session_id == "ui-flow-bg-handoff-b"
        assert backend._ui_session_id == "ui-flow-bg-handoff-b", "后台交接不得把当前查看的会话切走"
        new_sids = [sid for sid in engines if sid not in (sid_a, "ui-flow-bg-handoff-b")]
        assert len(new_sids) == 1, engines.keys()
        new_sid = new_sids[0]
        flow["history_sids"].add(new_sid)
        eng_new = engines[new_sid]
        assert eng_new.sent and "继续完成" in eng_new.sent[0][0]
        assert len(engine_a.sent) == 1, "源会话不得收到继续指令"
        rec = mw.history_manager.get_session_by_session_id(new_sid, cache_messages=False)
        assert rec and rec.get("project") == "UI测试项目", rec
        assert rec.get("metadata", {}).get("model", {}).get("model_name") == "ui-test-model"
        assert rec["metadata"]["agent_runtime"] == "fox-runtime"
        handoff_msgs = [m for m in (rec.get("messages") or []) if m.get("_handoff_received")]
        assert handoff_msgs and handoff_msgs[0].get("_handoff_content", "").startswith("## 任务目标")
        mw._switch_to_session_by_id(new_sid)
        qtbot.waitUntil(lambda: mw._current_session_id == new_sid and bool(mw._message_batch))
        batches = mw._message_batch
        assert not any(m["role"] == "user" for batch in batches for m in batch)
        assert [event for batch in batches for m in batch for event in m.get("_context_activity", [])] == [
            {"kind": "handoff", "content": "## 任务目标\n继续核对 HANDOFF-1"}
        ]
    finally:
        queue.clear(wid)


def test_handoff_action_from_current_session_switches_to_new_session(flow, monkeypatch, tmp_path, ui_capture):
    """当前查看的会话触发 handoff：仍自动切到新交接会话并发送继续指令。"""
    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    from types import SimpleNamespace

    from plugins.session_backend.core.conversation.action_queue import get_action_queue
    from tests.plugins.test_handoff_plugin_hooks import _load_hook

    sa = mw.session_manager.get_current_session()
    mw.backend.edit_session(sa, "runtime", runtime_id="fox-runtime")
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    sa.originating_project = "UI测试项目"
    sa.metadata["project"] = "UI测试项目"
    mw.history_manager.save_session(
        messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目", metadata=sa.metadata
    )
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    sa.messages.append({"role": "user", "content": "hi"})
    engine_a.emit("stream_finished", "A done")
    qtbot.wait(80)

    hook = _load_hook("inject_handoff.py")
    monkeypatch.setattr(hook, "_data_dir", lambda: tmp_path)

    def trigger(name, context, **kwargs):
        if name != "SessionStart":
            return []
        output = hook.hook(name, context)
        return [SimpleNamespace(success=True, output=output, status_message="")]

    monkeypatch.setattr(backend, "_hook_manager", SimpleNamespace(trigger_event=trigger))
    wid = str(mw._window_id)
    queue = get_action_queue()
    queue.clear(wid)
    try:
        assert queue.enqueue(wid, "handoff", {
            "expected_session_id": sid_a,
            "title": "交接延续",
            "content": "## 任务目标\n前台交接",
            "text": "继续完成「会话A」会话的交接任务。",
        })
        mw._drain_action_queue()
        qtbot.wait(250)

        new_sid = mw.session_manager.get_current_session().session_id
        flow["history_sids"].add(new_sid)
        assert new_sid != sid_a
        assert backend._ui_session_id == new_sid
        assert mw.session_manager.get_current_session().metadata["agent_runtime"] == "fox-runtime"
        eng_new = engines.get(new_sid)
        assert eng_new is not None and eng_new.sent and "继续完成" in eng_new.sent[0][0]
        cards = [mw.chat_layout.itemAt(i).widget() for i in range(mw.chat_layout.count())]
        assert not any(getattr(card, "role", None) == "user" and not card.isHidden() for card in cards)
        receipt = {"kind": "handoff", "content": "## 任务目标\n前台交接"}
        activities = [block["event"] for block in mw._current_assistant_card._content_data
                      if block.get("type") == "context_activity"]
        assert activities == [receipt]
        card = mw._current_assistant_card
        selector = "details.dfx-context-activity[data-state=handoff]"
        qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready and card.viewer._run_js_sync(
            f"document.querySelector('{selector}')?.offsetHeight > 0"
        )), timeout=5000)
        assert "新会话已收到交接记录" in card.viewer._run_js_sync(
            f"document.querySelector('{selector} summary').textContent"
        )
        reply = "已收到上一会话的工作记录，接下来继续核对未完成事项。"
        eng_new.emit("content_received", reply)
        qtbot.waitUntil(lambda: bool(card.viewer._run_js_sync(f"document.body.innerText.includes('{reply}')")))
        ui_capture(mw, "handoff-preview")
        assert len(engine_a.sent) == 1, "源会话不得收到继续指令"
    finally:
        queue.clear(wid)

def test_followup_waits_for_first_dispatch(flow, monkeypatch):
    """首条还在准备附件或等钩子时，排队的第二条不能抢先启动。"""
    mw, qtbot = flow["mw"], flow["qtbot"]
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    callbacks = []
    monkeypatch.setattr(mw, "_schedule_session_send", lambda *args: callbacks.append(args[-1]))
    mw._on_send_clicked("第一条")
    assert len(callbacks) == 1 and mw._deferred_send_pending
    from plugins.qt_frontend.dependencies import base_settings

    mw.input_area.setPlainText("第二条")
    mw._on_send_clicked(inverse=base_settings().busy_enter_behavior.value != "queue")
    qtbot.waitUntil(lambda: bool(mw._pending_entries_for(sid) or engine.sent))
    assert not mw.input_area.toPlainText()
    qtbot.wait(50)
    assert not engine.sent
    callbacks.pop()()
    qtbot.waitUntil(lambda: bool(engine.sent))
    assert [text for text, _ in engine.sent] == ["第一条"]
    qtbot.waitUntil(lambda: bool(mw.backend.session_snapshot(sid)["pending_turn_ids"]))
    engine.emit("stream_finished", "第一条完成")
    qtbot.waitUntil(lambda: len(engine.sent) == 2)
    assert [text for text, _ in engine.sent] == ["第一条", "第二条"]
    engine.emit("stream_finished", "第二条完成")


def test_followup_stop_before_busy_dispatch(flow, monkeypatch):
    """点停止后，下一拍才执行的排队回调不能自行重启任务。"""
    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    mw.input_area.setPlainText("第二条")
    mw._schedule_busy_send("第二条", [], "queue", False)
    mw._on_stop_clicked()
    qtbot.wait(150)
    assert [text for text, _ in engine.sent] == ["第一问"]
    assert not mw._is_streaming and not mw.backend.session_snapshot(session.session_id)["running"]
    assert mw.input_area.toPlainText() == "第二条"


def test_followup_background_drop_can_be_removed(flow, monkeypatch):
    """后台停止后被服务退回的队列项，回到前台仍能手动移除。"""
    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    sid = session.session_id
    session.messages.append({"role": "user", "content": "第一问"})
    engine.emit("messages_updated", list(session.messages))
    mw._enqueue_pending_message("退回这条", [])
    entry = mw._pending_entries_for(sid)[0]
    qtbot.waitUntil(lambda: entry.get("state") == "queued")
    mw._create_new_session(force_in_place=True)
    flow["history_sids"].add(mw._current_session_id)
    assert mw._current_session_id != sid
    visible_sid = mw._current_session_id
    mw._on_send_clicked("前台问题")
    visible_engine = flow["engines"][visible_sid]
    qtbot.waitUntil(lambda: bool(visible_engine.sent))
    card = mw._current_assistant_card
    assert flow["svc"].drop_pending(sid) == 1
    qtbot.waitUntil(lambda: entry.get("state") == "failed")
    assert mw._is_streaming and mw._current_assistant_card is card
    visible_engine.emit("stream_finished", "前台完成")
    qtbot.waitUntil(lambda: not mw._is_streaming)
    mw._switch_to_session_by_id(sid)
    assert mw._current_session_id == sid
    qtbot.wait(50)
    assert entry in mw._pending_entries_for(sid)
    mw._on_queue_remove_requested(entry["id"])
    assert entry not in mw._pending_entries_for(sid)
    engine.emit("stream_finished", "完成")


def test_followup_parallel_slot_keeps_first_card(flow, monkeypatch):
    """全局槽位忙时，第二条属于首条的后续，不能顶替首条卡片。"""
    mw, qtbot, svc = flow["mw"], flow["qtbot"], flow["svc"]
    monkeypatch.setattr(svc.policy, "max_parallel_runs", 1)
    _, blocker = _start_first_turn(flow, monkeypatch)
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    mw._on_send_clicked("等槽位的首条")
    qtbot.waitUntil(lambda: mw._ai_state == "queued")
    first_card = mw._current_assistant_card
    mw._schedule_busy_send("等首条的第二条", [], "queue", False)
    qtbot.waitUntil(lambda: svc.snapshot(sid)["queued"] == 2)
    assert mw._current_assistant_card is first_card
    pending = svc.snapshot(sid)["pending_turn_ids"]
    assert len(pending) == 1
    mw._on_queue_insert_requested(pending[0])
    assert svc.snapshot(sid)["pending_turn_ids"] == pending
    blocker.emit("stream_finished", "释放槽位")
    qtbot.waitUntil(lambda: bool(engine.sent))
    assert [text for text, _ in engine.sent] == ["等槽位的首条"]
    engine.emit("error", "首条失败")
    qtbot.waitUntil(lambda: not svc.snapshot(sid)["queued"])
    assert [text for text, _ in engine.sent] == ["等槽位的首条"]


def test_followup_dispatch_preserves_new_draft(flow, monkeypatch):
    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    from plugins.qt_frontend.dependencies import base_settings

    mw.input_area.setPlainText("提交的内容")
    mw._on_send_clicked(inverse=base_settings().busy_enter_behavior.value != "queue")
    mw.input_area.setPlainText("刚写的新草稿")
    qtbot.waitUntil(lambda: bool(mw.backend.session_snapshot(session.session_id)["pending_turn_ids"]))
    assert mw.input_area.toPlainText() == "刚写的新草稿"
    engine.emit("stream_finished", "完成")
    qtbot.waitUntil(lambda: len(engine.sent) == 2)
    engine.emit("stream_finished", "第二条完成")


@pytest.mark.parametrize("stop", [False, True])
def test_followup_wait_for_receipt_allows_edit_and_cancel(flow, monkeypatch, stop):
    """回执到达前可以编辑、移除，拒绝或主动停止都不能让后续排队自行启动。"""
    mw, qtbot = flow["mw"], flow["qtbot"]
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    receipts = []
    monkeypatch.setattr(mw.backend, "send_message_to_engine", lambda *a, **kw: receipts.append(kw["_settled"]))
    mw._on_send_clicked("等回执")
    qtbot.waitUntil(lambda: bool(receipts))
    mw._schedule_busy_send("第二条", [], "queue", False)
    mw._schedule_busy_send("撤回", [], "queue", False)
    qtbot.waitUntil(lambda: len(mw._pending_entries_for(sid)) == 2)
    second, third = mw._pending_entries_for(sid)
    mw._on_queue_edit_requested(second["id"], "已改")
    mw._on_queue_remove_requested(third["id"])
    if stop:
        mw._on_stop_clicked()
    receipts[0](stop)
    qtbot.wait(40)
    assert not flow["engines"][sid].sent
    assert mw._pending_entries_for(sid) == [second]
    assert second["text"] == "已改" and second["state"] == "failed"
    mw._on_queue_remove_requested(second["id"])


@pytest.mark.parametrize("target", ["branch", "record", "default"])
def test_followup_direct_navigation_before_dispatch(flow, monkeypatch, target):
    """直接打开记录、创建分支和默认新建也必须先提交原会话已点击的发送。"""
    mw, tm, qtbot = flow["mw"], flow["tm"], flow["qtbot"]
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    messages = [{"role": "user", "content": "之前的问题"}, {"role": "assistant", "content": "之前的回答"}]
    other = "ui-direct-nav"
    _seed_session(mw, other, "旧会话", messages)
    flow["seeded"].add(other)
    mw._on_send_clicked("切走前的消息")
    if target == "branch":
        tm.spawn_tab(mw, branch=True, branch_messages=messages)
    elif target == "record":
        tm.spawn_tab(mw, session_record={"session_id": other})
    else:
        tm.spawn_tab(mw)
    qtbot.waitUntil(lambda: mw._current_session_id != sid)
    flow["history_sids"].add(mw._current_session_id)
    assert [text for text, _ in engine.sent] == ["切走前的消息"]
    assert engine.is_streaming and not engine.stop_calls
    if target == "record":
        assert mw._current_session_id == other
    if target == "branch":
        assert mw.session_manager.get_current_session().messages[0]["content"] == "之前的问题"
    engine.emit("stream_finished", "完成")


def test_followup_receipt_precedes_navigation_and_keeps_order(flow, monkeypatch):
    """延迟真实提交的回执，编辑后切走，再在后台依次派发，每条只发一次。"""
    mw, qtbot = flow["mw"], flow["qtbot"]
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    receipts = []
    send = mw.backend.send_message_to_engine

    def hold_receipt(text, *, _settled, **kwargs):
        return send(text, _settled=lambda *args: receipts.append((_settled, args)), **kwargs)

    monkeypatch.setattr(mw.backend, "send_message_to_engine", hold_receipt)
    mw._on_send_clicked("第一条")
    qtbot.waitUntil(lambda: bool(receipts))
    for text in ("第二条", "第三条", "不要这条"):
        mw._schedule_busy_send(text, [], "queue", False)
    qtbot.waitUntil(lambda: len(mw._pending_entries_for(sid)) == 3)
    second, third, removed = mw._pending_entries_for(sid)
    mw._on_queue_edit_requested(second["id"], "改过的第二条")
    mw._on_queue_remove_requested(removed["id"])
    flow["tm"].enter_new_chat()
    assert mw._current_session_id == sid and not flow["svc"].snapshot(sid)["pending_turn_ids"]
    settled, args = receipts.pop()
    settled(*args)
    qtbot.waitUntil(lambda: mw._current_session_id != sid)
    flow["history_sids"].add(mw._current_session_id)
    qtbot.waitUntil(lambda: flow["svc"].snapshot(sid)["pending_turn_ids"] == [second["id"], third["id"]])
    for count in (2, 3):
        engine.emit("stream_finished", "完成")
        qtbot.waitUntil(lambda: len(engine.sent) == count)
    engine.emit("stream_finished", "完成")
    qtbot.waitUntil(lambda: not mw._pending_entries_for(sid))
    assert [text for text, _ in engine.sent] == ["第一条", "改过的第二条", "第三条"]


@pytest.mark.parametrize("target", ["new", "history"])
def test_parallel_guard_queue_and_switch_same_tick(flow, monkeypatch, target):
    """正在生成时点排队，然后马上离开，后续消息只能在原会话执行一次。"""
    from plugins.qt_frontend.dependencies import base_settings

    mw, tm, qtbot = flow["mw"], flow["tm"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    sid = session.session_id
    qtbot.waitUntil(lambda: mw.__dict__.get("_submitting_reply_token") is None)
    other = "ui-queue-switch-target"
    _seed_session(mw, other, "会话B", [{"role": "user", "content": "问题B"}])
    flow["seeded"].add(other)
    mw.input_area.setPlainText("只交给A")
    mw._on_send_clicked(inverse=base_settings().busy_enter_behavior.value != "queue")
    if target == "new":
        tm.enter_new_chat()
    else:
        tm.spawn_tab(mw, session_record={"session_id": other})
    qtbot.waitUntil(lambda: mw._current_session_id != sid)
    active = mw._current_session_id
    flow["history_sids"].add(active)
    mw._on_send_clicked("只交给B")
    qtbot.waitUntil(lambda: bool(flow["engines"][active].sent))
    assert mw.backend.session_snapshot(sid)["pending_turn_ids"]
    engine.emit("stream_finished", "A完成")
    qtbot.waitUntil(lambda: len(engine.sent) == 2)
    assert [text for text, _ in engine.sent] == ["第一问", "只交给A"]
    assert [text for text, _ in flow["engines"][active].sent] == ["只交给B"]
    assert mw._is_streaming and mw._current_session_id == active
    engine.emit("stream_finished", "A续发完成")
    flow["engines"][active].emit("stream_finished", "B完成")


@pytest.mark.parametrize("late_event", ["run_finished", "run_stopped", "run_started"])
def test_parallel_guard_late_event_cannot_replace_waiting_card(flow, monkeypatch, late_event):
    """A 占满并行槽，B 的下一轮已受理，迟到的 B 旧事件不能收掉或替换新卡。"""
    mw, qtbot, svc = flow["mw"], flow["qtbot"], flow["svc"]
    monkeypatch.setattr(svc.policy, "max_parallel_runs", 1)
    _, blocker = _start_first_turn(flow, monkeypatch)
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    mw._on_send_clicked("B等待执行")
    qtbot.waitUntil(lambda: mw._ai_state == "queued")
    card = mw._current_assistant_card
    assert svc.snapshot(sid)["queued"] == 1 and not engine.sent
    mw._on_ui_service_event(sid, {"type": late_event, "request_id": "previous-B", "followup": True})
    qtbot.wait(30)
    assert mw._is_streaming and mw._ai_state == "queued" and mw._current_assistant_card is card
    blocker.emit("stream_finished", "A完成")
    qtbot.waitUntil(lambda: bool(engine.sent))
    engine.emit("content_received", "B正文")
    qtbot.waitUntil(lambda: "B正文" in card.get_plain_text())
    assert [text for text, _ in engine.sent] == ["B等待执行"]
    engine.emit("stream_finished", "B正文")


@pytest.mark.parametrize("cancel", [False, True])
def test_parallel_guard_question_listener_switch(flow, monkeypatch, cancel):
    """关闭问题的监听者立刻激活 B，A 的答案不会进入 B，也不能摘走 B 的提问卡。"""
    mw, qtbot, backend = flow["mw"], flow["qtbot"], flow["backend"]
    session, engine = _start_first_turn(flow, monkeypatch)
    sid = session.session_id
    target = "parallel-pending-question-b"
    _seed_session(mw, target, "B", [{"role": "user", "content": "问题B"}])
    flow["seeded"].add(target)
    assert backend.send_to_session(target, "继续B")
    other = flow["engines"][target]
    received_a, received_b = [], []
    monkeypatch.setattr(engine, "provide_question_answer", received_a.append)
    monkeypatch.setattr(other, "provide_question_answer", received_b.append)
    for worker, call in ((engine, "ask-A"), (other, "ask-B")):
        worker.emit("question_asked", call, [{"question": call, "options": []}])
    qtbot.waitUntil(lambda: mw._question_tool_call_id == "ask-A")
    assert backend.session_snapshot(target)["pending"]["call_id"] == "ask-B"

    def activate_other(event, data):
        if event == "closed" and data.get("session_id") == sid:
            mw.question_control_unsubscribe(activate_other)
            mw._switch_to_session_by_id(target)

    mw.question_control_subscribe(activate_other)
    try:
        if cancel:
            mw._on_question_cancelled()
        else:
            mw._on_question_answered("仅回复A")
        qtbot.waitUntil(lambda: mw._current_session_id == target)
        assert not received_b and received_a == ([""] if cancel else ["仅回复A"])
        assert mw._question_tool_call_id == "ask-B"
        assert not backend.session_snapshot(sid)["pending"]
        assert backend.session_snapshot(target)["pending"]["call_id"] == "ask-B"
    finally:
        mw.question_control_unsubscribe(activate_other)
        engine.emit("stream_finished", "A完成")
        other.emit("stream_finished", "B完成")


def test_parallel_guard_three_sessions_history_and_stop(flow, monkeypatch):
    """三会话交错输出、反复切换，停止 B 后 A/C 正文各自完整落盘。"""
    mw, qtbot, backend, svc = flow["mw"], flow["qtbot"], flow["backend"], flow["svc"]
    monkeypatch.setattr(svc.policy, "max_parallel_runs", 3)
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    ids, engines, questions = {}, {}, {}
    for key in "ABC":
        mw._create_new_session(force_in_place=True)
        sid = ids[key] = mw._current_session_id
        flow["history_sids"].add(sid)
        engine = engines[key] = flow["engines"][sid]
        mw._on_send_clicked(f"问题-{key}")
        qtbot.waitUntil(lambda: bool(engine.sent) and mw.__dict__.get("_submitting_reply_token") is None)
        source = backend.session_runner(sid).session
        source.add_user_message(f"问题-{key}", _turn_id=engine.sent[0][1]["_turn_id"])
        questions[key] = dict(source.messages[-1])
        engine.emit("user_added", source)
        engine.emit("content_received", f"{key}-开头")
    assert all(svc.snapshot(sid)["running"] for sid in ids.values())
    for i, current in enumerate("ACBACB"):
        mw._switch_to_session_by_id(ids[current])
        assert mw._current_session_id == ids[current] and mw._is_streaming
        for key, engine in engines.items():
            engine.emit("content_received", f"{key}-片段{i}")
        card = mw._current_assistant_card
        qtbot.waitUntil(lambda: f"{current}-片段{i}" in card.get_plain_text())
        assert all(f"{other}-片段" not in card.get_plain_text() for other in engines if other != current)
    mw._on_stop_clicked()
    assert not svc.snapshot(ids["B"])["running"]
    assert all(svc.snapshot(ids[key])["running"] and not engines[key].stop_calls for key in "AC")
    for key in "CA":
        text = f"{key}-开头" + "".join(f"{key}-片段{i}" for i in range(6))
        engines[key].emit("messages_updated", [questions[key], {"role": "assistant", "content": text}])
        engines[key].emit("stream_finished", text)
    qtbot.waitUntil(lambda: not any(backend.session_removal_busy(sid) for sid in ids.values()))
    for key in "AC":
        expected = [f"问题-{key}", f"{key}-开头" + "".join(f"{key}-片段{i}" for i in range(6))]
        record = mw.history_manager.get_session_by_session_id(ids[key], cache_messages=False)
        assert [msg.get("content") for msg in record["messages"]] == expected
        mw._switch_to_session_by_id(ids[key])
        assert [msg.get("content") for msg in mw.session_manager.get_current_session().messages] == expected


def test_pending_queue_is_per_session_and_background_finish_continues(flow):
    """排队消息按会话归属：切会话不丢；旧会话后台流结束自动定向续发到它自己的会话。"""
    from plugins.session_events.activity import ActivityState

    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend.bind_ui_session(sid_a, sa) is not None or backend._ui_session_id == sid_a

    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    sa.messages.append({"role": "user", "content": "hi"})
    assert svc.activity(sid_a) is not None and svc.activity(sid_a).state is ActivityState.RUNNING

    # A 流式中排队一条消息
    mw._pending_message_queue = []
    mw._enqueue_pending_message("queued-A", [], None, None)

    # 切到 B：A 的排队不丢（旧语义是切会话即清空）
    _seed_session(
        mw, "ui-flow-b", "会话B",
        [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}],
    )
    flow["seeded"].add("ui-flow-b")
    mw._switch_to_session_by_id("ui-flow-b")
    qtbot.wait(80)
    assert backend._ui_session_id == "ui-flow-b"
    assert any(e.get("text") == "queued-A" for e in mw._pending_message_queue), "切会话不得清掉旧会话的排队消息"

    # A 后台流自然结束 → 活动行移除 → 该会话排队自动定向续发到 A 自己（不发到 B）
    engine_a.emit("stream_finished", "A done")
    qtbot.wait(220)
    assert any(s[0] == "queued-A" for s in engine_a.sent), "后台会话结束后其排队消息应自动续发到该会话"
    assert not any(e.get("text") == "queued-A" for e in mw._pending_message_queue)
    engine_b = engines.get("ui-flow-b")
    if engine_b is not None:
        assert not any(s[0] == "queued-A" for s in engine_b.sent), "排队消息不得串发到当前会话 B"
    if engine_a.is_streaming:
        engine_a.emit("stream_finished", "A done again")
        qtbot.wait(120)
    mw._pending_message_queue = []

def test_new_session_hides_previous_session_queue_card(flow):
    """真窗：新建会话后队列卡按新会话过滤隐藏（旧会话排队按归属保留）。

    回归：_create_new_session 曾在 _current_session_id 更新前刷新队列卡，
    过滤用的还是旧会话 id → 新建页仍显示旧会话的排队消息；
    而点击其他会话走 _display_current_session（先更新 id 再刷新）能正确隐藏。
    """
    mw, qtbot = flow["mw"], flow["qtbot"]
    old_sid = mw._current_session_id
    mw._pending_message_queue = [
        {"id": "q-old", "text": "旧会话排队", "session_id": old_sid}
    ]
    mw._refresh_queue_card()
    card = mw._queue_message_card
    qtbot.waitUntil(lambda: card.isVisible() and card.entry_count == 1, timeout=5000)

    try:
        mw._create_new_session(close_history=True, force_in_place=True)
        qtbot.wait(80)
        new_sid = mw._current_session_id
        assert new_sid != old_sid
        qtbot.waitUntil(card.isHidden, timeout=5000)
        assert card.entry_count == 0
        assert any(e["id"] == "q-old" for e in mw._pending_message_queue), "旧会话排队条目按归属保留"
    finally:
        mw._pending_message_queue = []
        mw._refresh_queue_card()




def test_enter_new_chat_noop_on_blank_new_page(flow, monkeypatch):
    """真窗：已在空白新建页重复点「新建」短路——不换会话、不重建欢迎卡片。"""
    tm, mw = flow["tm"], flow["mw"]
    # 共享窗口可能仍在团队成员或临时会话中。通过真实入口先进入普通空白页。
    assert tm.enter_new_chat() is mw
    sa = mw.session_manager.get_current_session()
    assert not sa.messages and not mw._is_streaming and not mw._deferred_send_pending
    invalidated = []
    monkeypatch.setattr(mw, "_invalidate_welcome_card", lambda: invalidated.append(1))

    ret = tm.enter_new_chat()

    assert ret is mw
    assert mw.session_manager.get_current_session() is sa, "空白新建页重复新建不应换会话"
    assert invalidated == [], "空白新建页重复新建不应销毁/重建欢迎卡片"


def test_switch_back_streaming_card_gets_streaming_viewer_from_pool(flow):
    """切回运行中会话：池化复用的 viewer 必须按卡片流式态置回 _streaming=True。

    回归：WebViewPool 复用实例 reset_for_reuse 后 _streaming=False，
    MessageCard.ensure_rendered 只处理「非流式」分支 → 流式消息切回后
    走非流式完成态渲染（简洁模式下工具/思考区折叠）。
    """
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.webview_pool import WebViewPool

    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    pool = WebViewPool.get_instance()

    def _find_assistant_card():
        for i in range(mw.chat_layout.count()):
            w = mw.chat_layout.itemAt(i).widget()
            if isinstance(w, MessageCard) and getattr(w, "role", "") == "assistant" and w.viewer is not None:
                return w
        return None

    # 会话 A：当前会话发送后进入流式；messages 末尾保持 assistant（切回复用历史卡）
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    assert engine_a.is_streaming is True

    # 会话 B：历史会话，等卡片 viewer 创建完成后切回 A → B 的 viewer 归还池
    _seed_session(
        mw, "ui-flow-pool-b", "会话B",
        [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}],
    )
    flow["seeded"].add("ui-flow-pool-b")
    mw._switch_to_session_by_id("ui-flow-pool-b")
    qtbot.wait(80)
    qtbot.waitUntil(lambda: _find_assistant_card() is not None, timeout=8000)
    b_viewer = _find_assistant_card().viewer
    assert isinstance(b_viewer, CodeWebViewer)

    mw._switch_to_session_by_id(sid_a)
    qtbot.wait(80)
    card = mw._current_assistant_card
    assert card is not None
    qtbot.waitUntil(lambda: card.viewer is not None, timeout=8000)
    assert card._streaming is True
    assert card.viewer._streaming is True, (
        "池化 viewer 必须按卡片流式态同步，否则流式消息切回后被渲染成非流式完成态（简洁模式折叠）"
    )
    assert card.viewer._is_history is False


def test_display_session_restores_per_session_model_metadata(flow, monkeypatch):
    """模型选择按会话：切会话按 session.metadata['model'] 恢复，不沿用上一个会话的模型。"""
    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    sa = mw.session_manager.get_current_session()
    flow["history_sids"].add(sa.session_id)
    sa.metadata = dict(getattr(sa, "metadata", None) or {})
    sa.metadata["model"] = {"config_id": "cid-1", "model_name": "m-one", "provider_name": "prov-one"}
    configs = {"cid-1": {"模型名称": "m-one", "provider_name": "prov-one", "模型列表": ["m-one"]}}
    monkeypatch.setattr(mw, "_valid_configs", configs)
    monkeypatch.setattr(mw, "_current_provider_name", "cid-other")
    monkeypatch.setattr(mw, "_current_model_name", "other-model")
    mw._display_current_session()
    qtbot.wait(50)
    assert (mw._current_provider_name, mw._current_model_name) == ("cid-1", "m-one"), (
        "切会话应按该会话元数据恢复模型，不得沿用上一个会话的模型"
    )


def _block_types(card) -> list:
    return [b.get("type") for b in (getattr(card, "_content_data", None) or []) if isinstance(b, dict)]


def test_long_tool_footer_replaces_stale_generation_speed(runtime_stats_ui, flow, monkeypatch):
    """上一段思考结束后，运行中的长命令应保持可见，完成后恢复正常流速。"""
    _, engine = _start_first_turn(flow, monkeypatch)
    mw, qtbot = flow["mw"], flow["qtbot"]
    engine.emit("reasoning_content_received", "先跑一次测试")
    args = {"description": "运行核心测试", "command": "pytest tests/core | tail -5"}
    engine.emit("tool_call_started", "slow", "bash", args, "turn")
    qtbot.waitUntil(lambda: "slow" in mw._tool_card_map, timeout=3000)
    card = mw._current_assistant_card
    label = card._footer_stat_labels["runtime-insights"]
    qtbot.waitUntil(lambda: label.text().startswith("工具 "), timeout=4000)
    assert label.isVisible() and all(x not in label.text() for x in ("t/s", "tail", "运行核心测试"))
    before = label.text()
    qtbot.waitUntil(lambda: label.text() != before, timeout=2000)
    assert label.text().startswith("工具 ")
    engine.emit("tool_result_received", "slow", "bash", args, {"success": True, "content": "ok"})
    engine.emit("content_received", "测试完成")
    qtbot.waitUntil(lambda: not label.text().startswith("工具 "), timeout=2200)
    engine.emit("stream_finished", "测试完成")
    qtbot.waitUntil(lambda: not mw._is_streaming)


def test_switch_back_during_parallel_tools_restores_wait_and_results(runtime_stats_ui, flow, monkeypatch):
    import time
    from types import SimpleNamespace

    from tests.runtime_probe import runtime_port

    session, engine = _start_first_turn(flow, monkeypatch)
    mw, qtbot = flow["mw"], flow["qtbot"]
    sid = session.session_id
    session.messages = [{"role": "user", "content": "第一问"}]
    mw.history_manager.save_session(messages=session.messages, title="执行中", session_id=sid, project="UI测试项目")
    mw.history_manager.flush()
    other = "ui-live-tools-b"
    _seed_session(mw, other, "会话B", [{"role": "user", "content": "问题 B"}])
    flow["seeded"].add(other)
    mw._switch_to_session_by_id(other)
    qtbot.waitUntil(lambda: mw._current_session_id == other)

    port = runtime_port([], session.messages, {}, agent_runtime=SimpleNamespace(id="parallel"), session_id=sid)
    port._session_events = SimpleNamespace(turn_id="turn", review=None, evidence=None, readback_only=False)
    port._runtime_audit = lambda: None
    engine.get_current_worker = lambda: port
    args = {"description": "运行核心测试"}
    calls = [{"id": key, "name": "bash", "arguments": args} for key in ("slow", "fast")]
    port._emit({"type": "assistant", "calls": calls, "reasoning": "检查测试"})
    port._progress.start("slow")
    port._progress._tool_phase_marks["slow"]["t0"] = time.monotonic() - 57
    port._emit({"type": "result", "id": "fast", "ok": True, "text": "83"})
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: mw._current_session_id == sid and mw._current_assistant_card is not None)
    card = mw._current_assistant_card

    def tools():
        return [(b["tool_call_id"], b["type"]) for b in card._content_data if b.get("tool_call_id")]

    assert tools() == [("slow", "tool_streaming"), ("fast", "tool_result")]
    assert mw._tool_card_map["slow"] is card
    assert card._footer_stat_context(streaming=True)["running_tool_s"] >= 57
    label = card._footer_stat_labels["runtime-insights"]
    assert label.text().startswith("工具 ") and "t/s" not in label.text()
    # 再次切走时已有完整运行行。无论命中驻留卡还是重新构建，都要沿用后端计时。
    start = card._footer_running_tools["slow"][0]
    mw._switch_to_session_by_id(other)
    qtbot.waitUntil(lambda: mw._current_session_id == other)
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: mw._current_session_id == sid and mw._current_assistant_card is not None)
    card = mw._current_assistant_card
    assert card._footer_running_tools["slow"][0] == start
    assert tools() == [("slow", "tool_streaming"), ("fast", "tool_result")]
    engine.emit("tool_result_received", "fast", "bash", args, {"success": True, "content": "83"})
    port._emit({"type": "result", "id": "slow", "ok": False, "text": "timeout"})
    engine.emit("tool_result_received", "slow", "bash", args, {"success": False, "error": "timeout"})
    qtbot.waitUntil(lambda: "slow" in card._finished_streaming_ids)
    assert tools() == [("slow", "tool_result"), ("fast", "tool_result")]
    assert not card._footer_running_tools
    engine.emit("stream_finished", "完成")
    qtbot.waitUntil(lambda: not mw._is_streaming)


def test_switch_back_streaming_keeps_tool_and_thinking_blocks(flow):
    """切回后台流式会话：中间折叠的工具与思考完成框必须完整保留。"""
    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend.bind_ui_session(sid_a, sa) is not None or backend._ui_session_id == sid_a

    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    sa.messages.append({"role": "user", "content": "hi"})

    _seed_session(
        mw, "ui-flow-blocks-b", "会话B",
        [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}],
    )
    flow["seeded"].add("ui-flow-blocks-b")
    mw._switch_to_session_by_id("ui-flow-blocks-b")
    qtbot.wait(80)
    assert backend._ui_session_id == "ui-flow-blocks-b"

    # 后台 A：两轮工具调用（含思考）+ 当前正文
    round_messages = [
        {"role": "user", "content": "问题 A"},
        {"role": "assistant", "content": "回答 A"},
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "先查一下",
            "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "bash", "arguments": "{\"cmd\": \"ls\"}"}}],
        },
        {"role": "tool", "tool_call_id": "t1", "name": "bash", "arguments": {"cmd": "ls"}, "content": "file1.txt", "success": True},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "再想想",
            "tool_calls": [{"id": "t2", "type": "function", "function": {"name": "read", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "t2", "name": "read", "arguments": {}, "content": "content2", "success": True},
    ]
    engine_a.emit("messages_updated", round_messages)
    engine_a.emit("content_received", "最终正文")
    qtbot.wait(80)

    # 切回 A
    mw._switch_to_session_by_id(sid_a)
    qtbot.wait(120)
    card = mw._current_assistant_card
    assert card is not None
    types = _block_types(card)
    assert types.count("tool_result") == 2, f"工具完成框丢失: {types}"
    assert types.count("reasoning") >= 2, f"思考完成框丢失: {types}"


def test_switch_back_uses_worker_copy_when_messages_updated_still_queued(flow):
    """切回瞬间 messages_updated 还在队列里未合并进 session.messages：
    必须从 worker 会话副本补齐最新工具轮次（间歇性丢失的竞态窗口）。"""
    from types import SimpleNamespace

    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend.bind_ui_session(sid_a, sa) is not None or backend._ui_session_id == sid_a

    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    sa.messages.append({"role": "user", "content": "hi"})

    _seed_session(
        mw, "ui-flow-queued-b", "会话B",
        [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}],
    )
    flow["seeded"].add("ui-flow-queued-b")
    mw._switch_to_session_by_id("ui-flow-queued-b")
    qtbot.wait(80)
    assert backend._ui_session_id == "ui-flow-queued-b"

    # 后台 worker 已推进两轮工具调用，但 messages_updated 信号尚未被 UI 线程处理
    round_messages = [
        {"role": "user", "content": "问题 A"},
        {"role": "assistant", "content": "回答 A"},
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "先查一下",
            "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "bash", "arguments": "{\"cmd\": \"ls\"}"}}],
        },
        {"role": "tool", "tool_call_id": "t1", "name": "bash", "arguments": {"cmd": "ls"}, "content": "file1.txt", "success": True},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "再想想",
            "tool_calls": [{"id": "t2", "type": "function", "function": {"name": "read", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "t2", "name": "read", "arguments": {}, "content": "content2", "success": True},
    ]
    worker = SimpleNamespace(
        _current_session_messages=round_messages,
        _response_content_blocks=[{"type": "text", "text": "最终正文"}],
        _get_reasoning_content=lambda: "当前思考",
        message_turn_id="active-card",
        model_name="active-model",
        model_config_id="active-config",
    )
    engine_a.get_current_worker = lambda: worker

    # 切回 A：session.messages 仍停在 user "hi"（信号未合并）
    mw._switch_to_session_by_id(sid_a)
    qtbot.wait(120)
    card = mw._current_assistant_card
    assert card is not None
    assert card._turn_id == "active-card" and card.model_name == "active-model"
    types = _block_types(card)
    assert types.count("tool_result") == 2, f"队列窗口工具完成框丢失: {types}"
    assert types.count("reasoning") >= 2, f"队列窗口思考完成框丢失: {types}"


def test_switch_to_session_syncs_project_workdir(flow, tmp_path):
    """跨项目切会话（_switch_to_session_by_id）：工作目录必须跟随会话所属项目。

    回归：该路径缺 _sync_working_directory —— 窗口 _current_project 已切到会话
    项目，但 tool_resources._workdir 仍停在上一个会话项目的目录；前台会话
    get_session_workdir 直接取 executor._workdir，导致上下文 project_root /
    工具 cwd 串到旧项目，发消息时 metadata["workdir"] 也被写成旧项目目录。
    """
    tm, mw, backend, svc, engines, qtbot = (
        flow["tm"], flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"]
    )
    import os

    from plugins.session_backend.core.conversation.chat_session import ChatSession

    dir_a = tmp_path / "proj_a"
    dir_b = tmp_path / "proj_b"
    dir_a.mkdir()
    dir_b.mkdir()
    proj_a, proj_b = "UI测试项目A", "UI测试项目B"
    mm = backend.memory_manager
    old_project = mw._current_project
    old_workdirs = dict(mw._current_workdir)
    old_key = getattr(mw, "_last_synced_wd_key", None)
    old_wd = backend.tool_resources.get_workdir()
    try:
        mm.set_working_directory(proj_a, str(dir_a))
        mm.set_working_directory(proj_b, str(dir_b))
        # 当前窗口在项目 A
        mw._current_project = proj_a
        backend._current_project = proj_a
        mw._current_workdir[proj_a] = str(dir_a)
        mw._last_synced_wd_key = None
        mw._sync_working_directory()
        assert backend.tool_resources.get_workdir() == str(dir_a)

        # 项目 B 的历史会话
        sid_b = "ui-flow-proj-b"
        sess = ChatSession(name="会话B")
        sess.session_id = sid_b
        sess.messages = [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}]
        backend.session_manager.sessions.append(sess)
        flow["seeded"].add(sid_b)
        flow["history_sids"].add(sid_b)
        mw.history_manager.save_session(
            messages=sess.messages, title="会话B", session_id=sid_b, project=proj_b
        )
        mw.history_manager.flush()

        mw._switch_to_session_by_id(sid_b)
        qtbot.wait(80)

        def _norm(p):
            return os.path.normcase(os.path.normpath(str(p)))

        assert mw._current_project == proj_b
        assert _norm(backend.tool_resources.get_workdir()) == _norm(dir_b), (
            "切会话后 executor workdir 必须跟随会话项目"
        )
        assert _norm(backend.get_session_workdir(sid_b)) == _norm(dir_b)
        assert _norm(mw._get_current_workdir()) == _norm(dir_b)
    finally:
        from plugins.foundation.utils.app_state import set as _state_set

        mw._current_project = old_project
        backend._current_project = old_project
        _state_set("current_project", old_project)
        mw._current_workdir.clear()
        mw._current_workdir.update(old_workdirs)
        mw._last_synced_wd_key = old_key
        try:
            backend.tool_resources.set_workdir(old_wd)
        except Exception:
            pass
        try:
            mm.clear_working_directory(proj_a)
            mm.clear_working_directory(proj_b)
        except Exception:
            pass


def _queue_from_input(mw, text):
    from plugins.qt_frontend.dependencies import base_settings

    mw.input_area.setPlainText(text)
    inverse = base_settings().busy_enter_behavior.value != "queue"
    mw.input_area._on_enter_send(inverse=inverse)
    return inverse


def test_busy_enter_only_submits_each_draft_once(flow, monkeypatch):
    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    sid = session.session_id
    inverse = _queue_from_input(mw, "相同内容")
    mw.input_area._on_enter_send(inverse=inverse)
    qtbot.waitUntil(lambda: not mw.input_area.toPlainText())
    qtbot.waitUntil(lambda: bool(mw.backend.session_snapshot(sid)["pending_turn_ids"]))
    assert len(mw._pending_entries_for(sid)) == 1
    # 清空后再次输入同样的文字是一次独立发送。
    _queue_from_input(mw, "相同内容")
    qtbot.waitUntil(lambda: len(mw.backend.session_snapshot(sid)["pending_turn_ids"]) == 2)
    for count in (2, 3):
        engine.emit("stream_finished", "完成")
        qtbot.waitUntil(lambda: len(engine.sent) == count)
    assert [text for text, _ in engine.sent] == ["第一问", "相同内容", "相同内容"]
    engine.emit("stream_finished", "完成")


@pytest.mark.parametrize("new_draft", ["", "下一条草稿"])
def test_busy_enter_finish_before_dispatch(flow, monkeypatch, new_draft):
    mw, qtbot = flow["mw"], flow["qtbot"]
    _, engine = _start_first_turn(flow, monkeypatch)
    _queue_from_input(mw, "已发内容")
    if new_draft:
        mw.input_area.setPlainText(new_draft)
    engine.emit("stream_finished", "首轮完成")
    qtbot.waitUntil(lambda: len(engine.sent) == 2)
    assert engine.sent[-1][0] == "已发内容"
    assert mw.input_area.toPlainText() == new_draft
    engine.emit("stream_finished", "完成")


@pytest.mark.parametrize("stored", [False, True])
@pytest.mark.parametrize("background", [False, True])
def test_queue_rejection_retains_only_unstored_edit(flow, monkeypatch, stored, background):
    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    sid = session.session_id
    _queue_from_input(mw, "原文")
    qtbot.waitUntil(lambda: bool(mw.backend.session_snapshot(sid)["pending_turn_ids"]))
    entry = mw._pending_entries_for(sid)[0]
    mw._on_queue_edit_requested(entry["id"], "编辑后")
    if background:
        mw._create_new_session(force_in_place=True)
        flow["history_sids"].add(mw._current_session_id)
        assert mw._current_session_id != sid
    mw.input_area.setPlainText("新草稿")
    received = []

    def refuse(text, **kwargs):
        received.append(text)
        if stored:
            flow["backend"].session_runner(sid).session.add_user_message(text, _turn_id=kwargs["_turn_id"])
        return False

    monkeypatch.setattr(engine, "send_message", refuse)
    engine.emit("stream_finished", "首轮完成")
    qtbot.waitUntil(lambda: bool(received) and not mw._is_streaming)
    qtbot.waitUntil(lambda: entry not in mw._pending_entries_for(sid) or entry.get("state") == "failed")
    if background:
        assert mw._current_session_id != sid
        assert not mw._pending_entries_for(mw._current_session_id)
    assert received == ["编辑后"]
    assert mw.input_area.toPlainText() == "新草稿"
    assert [(e["text"], e["state"]) for e in mw._pending_entries_for(sid)] == (
        [] if stored else [("编辑后", "failed")]
    )
    if not stored:
        if background:
            mw._switch_to_session_by_id(sid)
        mw._on_queue_remove_requested(entry["id"])
        assert not mw._pending_entries_for(sid)


def test_manual_interaction_client_delivery(flow, monkeypatch):
    """真实窗口和后端，只有模型引擎为本地合成事件源。"""
    from plugins.qt_frontend.capabilities import ui_core
    from plugins.qt_frontend.capabilities.active_session import session_approval

    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    sid = session.session_id
    received = []
    monkeypatch.setattr(engine, "provide_question_answer", received.append)
    try:
        engine.emit("question_asked", "ask", [{"question": "测试", "options": []}])
        qtbot.waitUntil(lambda: mw._question_tool_call_id == "ask")
        control = ui_core._question_control(mw, None)
        approval = session_approval(mw, None)
        request = approval("pending", session_id=sid)
        assert request["call_id"] == "ask"
        target = dict(session_id=sid, call_id="ask", request_id=request["request_id"])
        assert control["snapshot"](session_id=sid)["request_id"] == target["request_id"]
        with pytest.raises(PermissionError):
            approval("respond", **dict(target, session_id="unrelated"), decision="answer", text="误投")
        for field in target:
            assert not control["answer"]("过期", **dict(target, **{field: "expired"}))
        assert not control["answer"]("过期", **target, interaction_seq=-1)
        assert not received
        assert approval("respond", **target, decision="answer", text="人工回复")["accepted"]
        assert not control["answer"]("重复", **target)
        assert received == ["人工回复"]
        qtbot.waitUntil(lambda: not mw._question_tool_call_id)
    finally:
        engine.emit("stream_finished", "完成")


@pytest.mark.parametrize("confirm", [False, True])
def test_manual_permission_requires_confirmation(flow, monkeypatch, confirm):
    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QApplication, QMessageBox
    from plugins.approval_backend import review
    from plugins.qt_frontend.capabilities import ui_core
    from plugins.qt_frontend.capabilities.active_session import session_approval

    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    sid = session.session_id
    delivered = []
    from types import SimpleNamespace

    monkeypatch.setattr(review, "sandbox", SimpleNamespace(read_approval_policy=lambda: dict(mode="manual", timeout_sec=0)))
    monkeypatch.setattr(engine, "decide_tool_permission", lambda *args: delivered.append(args), raising=False)
    try:
        engine.emit("permission_approval_requested", "edit-test", "edit", {"path": "synthetic.txt"})
        qtbot.waitUntil(lambda: getattr(mw, "_manual_permission_id", "") == "edit-test")
        approval = session_approval(mw, None)
        control = ui_core._permission_control(mw)
        request = control["snapshot"](mw._window_id, sid, "edit-test")
        target = dict(session_id=sid, call_id="edit-test", request_id=request["request_id"])
        assert approval("pending", session_id=sid)["tool_name"] == "edit"
        assert not control["answer"](mw._window_id, sid, "edit-test", "allow", request_id="old")
        qtbot.waitUntil(lambda: mw._permission_floating_widget._allow_btn.isEnabled())
        import time

        since = flow["backend"].approval_state(sid, "edit-test")["since"]
        qtbot.waitUntil(lambda: time.monotonic() - since >= 0.5)
        confirmations = []

        def choose():
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, QMessageBox):
                confirmations.append(dialog.defaultButton() == dialog.button(QMessageBox.No))
                dialog.button(QMessageBox.Yes if confirm else QMessageBox.No).click()

        QTimer.singleShot(0, choose)
        assert approval("respond", **target, decision="allow")["accepted"] is confirm
        assert confirmations == [True]
        if confirm:
            assert delivered == [("edit-test", "allow", "", "")]
        else:
            assert not delivered
            assert approval("respond", **target, decision="deny", text="人工拒绝")["accepted"]
            assert delivered == [("edit-test", "deny", "", "人工拒绝")]
        assert not approval("respond", **target, decision="allow")["accepted"]
        qtbot.waitUntil(lambda: not mw._pending_permission_id)
    finally:
        engine.emit("stream_finished", "完成")
