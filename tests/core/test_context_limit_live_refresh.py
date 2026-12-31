# -*- coding: utf-8 -*-
"""回归：改上下文长度后必须立即生效，不得依赖新建标签页。

2026-11-16 用户实测症状：在设置里把「上下文长度」改大，会话圆环仍显示旧预算，
只有新建标签页（新 engine → 空缓存）才刷新。四处独立缺陷，本文件逐个锁定：

1. 快照缓存键缺 budget_tokens / ratio —— 未发新消息时永久命中旧快照
2. resolve_context_limit 不读「声明_上下文长度」—— 能力弹窗里填的值不影响预算
3. _refresh_context_usage_indicator 节流 return 时无补偿 —— 配置变更被静默丢弃
4. LLM.ModelOverrides 无 valueChanged 监听 —— 其他标签页不刷新
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def _make_engine(messages=None, system_prompt="sys", budget_fn=None):
    """最小 UIEngine 装配（绕过 Qt/Backend 初始化，只留快照计算所需依赖）"""
    from plugins.session_backend.core.engines.ui.engine import UIEngine

    session = SimpleNamespace()
    session.messages = messages or [{"role": "user", "content": "你好"}]
    session.system_prompt = system_prompt
    session.compaction_state = {"active": False}
    session.compaction_cache = {}
    session._messages_version = 1
    session.session_id = "s1"

    engine = UIEngine.__new__(UIEngine)
    engine._get_model_config = lambda: {}
    engine._get_agent_manager = MagicMock(return_value=None)
    engine._current_agent = "build"
    engine._session_manager = MagicMock()
    engine._session_manager.get_current_session.return_value = session
    core = MagicMock()
    core.context_builder.get_context_budget.side_effect = budget_fn
    engine._conversation_core = core
    # 工具快照冻结：键与 _tools_snapshot_key("s1") 一致，避免触达 agent_manager
    engine._tools_snapshot = {"key": ("s1", "build", False), "tools": [], "hash": "empty"}
    engine._tools_schema_cache = {"key": None, "timestamp": 0.0, "tokens": None}
    engine._tool_resources = None
    engine._backend = None
    return engine, session


def _cfg(context_limit):
    return {
        "模型名称": "custom-model",
        "provider_name": "Custom",
        "上下文长度": context_limit,
        "最大Token": context_limit,
    }


@pytest.fixture()
def budget_from_config():
    """预算按 llm_config 实际算（走真实 resolve_context_budget）"""
    from plugins.context_pipeline.core.context.budget import resolve_context_budget

    return resolve_context_budget


# ══════════════════════════════════════════════════════════════════
# 缺陷 1：快照缓存键必须含预算
# ══════════════════════════════════════════════════════════════════
def test_budget_change_invalidates_snapshot_cache(budget_from_config):
    """同会话同消息，仅改上下文长度 → budget_tokens 必须跟着变。

    这是「新建标签页才生效」的直接根因：旧缓存键不含 budget，命中即返回旧值。
    """
    engine, session = _make_engine(budget_fn=budget_from_config)

    small = engine.get_context_usage_snapshot(session, _cfg(128000))
    large = engine.get_context_usage_snapshot(session, _cfg(1000000))

    assert small["budget_tokens"] < 200000, f"128000 窗口应小于 200000，实际 {small['budget_tokens']}"
    assert large["budget_tokens"] > 900000, f"改 1000000 后预算必须刷新，实际 {large['budget_tokens']}"


def test_budget_change_back_and_forth(budget_from_config):
    """来回改也必须每次都跟随，不能只单向失效（缓存键换值后仍可比对）"""
    engine, session = _make_engine(budget_fn=budget_from_config)

    first = engine.get_context_usage_snapshot(session, _cfg(128000))["budget_tokens"]
    engine.get_context_usage_snapshot(session, _cfg(1000000))
    back = engine.get_context_usage_snapshot(session, _cfg(128000))["budget_tokens"]

    assert back == first, f"改回原值应回到原预算 {first}，实际 {back}"


def test_runtime_preview_uses_generic_events_and_waits_for_matching_tool_results():
    from tests.runtime_probe import runtime_port

    port = runtime_port([], [], {}, session_id="s1", agent_runtime=SimpleNamespace(id="other"))
    port._emit({"type": "reasoning", "text": "正在检查"})
    port._emit({"type": "delta", "text": "这是正文"})
    assert port.context_preview() == (
        None, {"role": "assistant", "content": "这是正文", "reasoning_content": "正在检查"}
    )
    port._session_events = MagicMock(turn_id="turn", review=None)
    port._runtime_audit = lambda: None
    updates = []
    port.context_updated.connect(lambda *args: updates.append(args), mode="direct")
    port._emit({
        "type": "assistant", "calls": [{"id": "a", "name": "read", "arguments": {}}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0}, "limit": 950000,
    })
    assert not updates
    assert port.context_preview() == (None, None)
    port._calls.clear()
    port._batch["a"] = {"role": "tool", "tool_call_id": "a", "content": "结果"}
    assert port.context_preview() == (None, None)
    port._current_session_messages.append(port._batch.pop("a"))
    history, partial = port.context_preview()
    assert len(history) == 2 and partial is None
    assert history is not port._current_session_messages
    port._closed.set()
    assert port.context_preview() is None


def test_ring_preview_tracks_uncommitted_tools_and_stream_without_mutating_history(budget_from_config):
    engine, session = _make_engine(budget_fn=budget_from_config)
    config = _cfg(128000)
    initial = engine.get_context_usage_snapshot(session, config)
    history = [
        *session.messages,
        {"role": "assistant", "content": "检查", "tool_calls": [
            {"id": "read1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
        ]},
        {"role": "tool", "tool_call_id": "read1", "content": "文件内容" * 100},
    ]
    preview = MagicMock(return_value=(history, None))
    worker = SimpleNamespace(session_id=session.session_id, context_preview=preview)
    engine._conversation_executor = SimpleNamespace(_current_worker=worker)
    tools = engine.get_context_usage_snapshot(session, config)
    assert tools["used_tokens"] > initial["used_tokens"]
    assert any(row["key"] == "tool" for row in tools["breakdown"])
    previous = tools["used_tokens"]
    for size in (20, 200):
        preview.return_value = history, {"role": "assistant", "content": "流式输出" * size}
        current = engine.get_context_usage_snapshot(session, config)
        assert current["input_tokens"] == tools["used_tokens"]
        assert current["used_tokens"] > previous
        assert current["used_tokens"] == current["normal_tokens"] + current["compacted_tokens"]
        previous = current["used_tokens"]
    preview.return_value = history, None
    assert engine.get_context_usage_snapshot(session, config) == tools
    assert len(session.messages) == 1
    worker.session_id = "other"
    assert engine.get_context_usage_snapshot(session, config) == initial


def test_ring_prompt_boundary_excludes_already_counted_tool_iterations(budget_from_config):
    engine, session = _make_engine(budget_fn=budget_from_config)
    config = _cfg(128000)
    last = {"role": "assistant", "content": "最终回复", "token_usage": {"input": 6000}}
    before = list(session.messages)
    session.messages = [*before, last]
    expected = engine.get_context_usage_snapshot(session, config, 6000, 1, True)
    session.messages = [*before, {"role": "assistant", "content": "上轮" * 100}, last]
    actual = engine.get_context_usage_snapshot(session, config, 6000, 1, True)
    assert actual["used_tokens"] == expected["used_tokens"] == 6000
    assert actual["projected_tokens"] == expected["projected_tokens"] > 6000

    preview = MagicMock()
    worker = SimpleNamespace(session_id=session.session_id, context_preview=preview)
    engine._conversation_executor = SimpleNamespace(_current_worker=worker)
    projected = actual["projected_tokens"]
    for size in (20, 200):
        preview.return_value = session.messages, {"role": "assistant", "content": "流式输出" * size}
        live = engine.get_context_usage_snapshot(session, config, 6000, 1, True)
        assert live["used_tokens"] == live["input_tokens"] == 6000
        assert live["projected_tokens"] > projected
        projected = live["projected_tokens"]


def test_live_ring_coalesces_updates_and_discards_old_session_callback(monkeypatch):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow, QTimer

    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window.context_usage_ring = object()
    window._is_streaming = True
    window._displayed_session_id = "a"
    window._refresh_context_usage_indicator = MagicMock()
    pending = []
    monkeypatch.setattr(QTimer, "singleShot", lambda _, callback: pending.append(callback))
    for _ in range(50):
        window._schedule_live_context_usage()
    assert len(pending) == 1
    window._displayed_session_id = "b"
    window._schedule_live_context_usage()
    pending.pop(0)()
    window._refresh_context_usage_indicator.assert_not_called()
    pending.pop(0)()
    window._refresh_context_usage_indicator.assert_called_once_with(force=True)
    window._schedule_live_context_usage()
    window._is_streaming = False
    pending.pop()()
    window._refresh_context_usage_indicator.assert_called_once()


def test_same_config_still_hits_cache(budget_from_config):
    """同配置重复调用结果稳定（缓存命中路径不破坏一致性）"""
    engine, session = _make_engine(budget_fn=budget_from_config)
    cfg = _cfg(200000)
    a = engine.get_context_usage_snapshot(session, cfg)
    b = engine.get_context_usage_snapshot(session, cfg)
    assert a["budget_tokens"] == b["budget_tokens"]
    assert a["used_tokens"] == b["used_tokens"]


def test_cache_copy_isolation(budget_from_config):
    """命中缓存返回的 breakdown/compaction 必须是拷贝（消费方原地改不得污染缓存）"""
    engine, session = _make_engine(budget_fn=budget_from_config)
    cfg = _cfg(200000)
    first = engine.get_context_usage_snapshot(session, cfg)
    first["breakdown"].clear()
    first["compaction"]["active"] = True

    second = engine.get_context_usage_snapshot(session, cfg)
    assert second["breakdown"], "缓存内的 breakdown 被消费方清空污染"
    assert second["compaction"].get("active") is False, "缓存内的 compaction 被污染"


# ══════════════════════════════════════════════════════════════════
# 缺陷 2：预算链必须读能力声明
# ══════════════════════════════════════════════════════════════════
def test_resolve_context_limit_reads_declaration():
    """「声明_上下文长度」是模型级最高优先声明，预算链必须认它。

    UI 能力胶囊走 resolve_model_capabilities（含声明层），预算走
    resolve_context_limit——两者口径不一致时，用户在弹窗里填的值只改标签
    不改实际预算。
    """
    from plugins.model_backend.core.modelmeta.model_capabilities import resolve_context_limit

    cfg = {"模型名称": "custom-model", "provider_name": "Custom", "声明_上下文长度": 500000}
    assert resolve_context_limit(cfg) == 500000


def test_declaration_beats_explicit_saved_value():
    """声明层高于 saved_providers 的「上下文长度」（用户在弹窗显式声明的意图更强）"""
    from plugins.model_backend.core.modelmeta.model_capabilities import resolve_context_limit

    cfg = {
        "模型名称": "custom-model",
        "provider_name": "Custom",
        "上下文长度": 128000,
        "最大Token": 128000,
        "声明_上下文长度": 500000,
    }
    assert resolve_context_limit(cfg) == 500000


def test_invalid_declaration_falls_through():
    """声明值非法（非数字/非正）→ 跳过该层，不抛错，回落到普通链"""
    from plugins.model_backend.core.modelmeta.model_capabilities import resolve_context_limit

    for bad in ("abc", 0, -1):
        cfg = {"模型名称": "custom-model", "provider_name": "Custom", "上下文长度": 128000, "声明_上下文长度": bad}
        assert resolve_context_limit(cfg) == 128000, f"非法声明 {bad!r} 不应生效"


def test_declaration_flows_into_budget():
    """声明经预算链落到 budget_tokens（端到端，与圆环同源）"""
    from plugins.context_pipeline.core.context.budget import resolve_context_budget

    budget = resolve_context_budget(
        {"模型名称": "custom-model", "provider_name": "Custom", "声明_上下文长度": 500000}
    )
    assert budget > 400000, f"声明 500000 未进预算，实际 {budget}"


def test_declaration_drives_snapshot_budget(budget_from_config):
    """声明路径同样能刷新快照（与缺陷 1 的缓存放一起验证不漏）"""
    engine, session = _make_engine(budget_fn=budget_from_config)
    cfg = {"模型名称": "custom-model", "provider_name": "Custom", "声明_上下文长度": 500000}
    snap = engine.get_context_usage_snapshot(session, cfg)
    assert snap["budget_tokens"] > 400000


# ══════════════════════════════════════════════════════════════════
# 缺陷 3/4：刷新链（force 参数 + ModelOverrides 信号）
# ══════════════════════════════════════════════════════════════════
def test_refresh_accepts_force_keyword():
    """_refresh_context_usage_indicator 必须接受 force 关键字（配置变更绕过节流）"""
    import inspect

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    params = inspect.signature(OpenAIChatToolWindow._refresh_context_usage_indicator).parameters
    assert "force" in params, "缺 force 参数则配置变更无法绕过节流"
    assert params["force"].default is False, "默认必须为 False（保持原有节流行为）"


def test_force_bypasses_throttle_window():
    """force=True 在节流窗口内也必须发起刷新（节流 return 无补偿，会静默丢弃）"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    inst._is_streaming = False
    inst._worker_actually_busy = lambda: False
    inst.context_usage_ring = object()
    session = SimpleNamespace(
        session_id="s1",
        last_api_prompt_tokens=0,
        last_api_message_count=0,
        last_api_prompt_from_usage=None,
    )
    inst.session_manager = MagicMock()
    inst.session_manager.get_current_session.return_value = session
    inst.backend = MagicMock()
    inst.backend.get_context_usage_snapshot.return_value = {}
    inst._gen_thread_pool = MagicMock()
    inst._get_current_model_config = lambda: {"模型名称": "m"}
    inst._ctx_usage_ready = MagicMock()
    # QObject 子类未调 super().__init__：未设置过的属性 getattr 会抛 RuntimeError，
    # 故把 _refresh 内部读取的状态字段全部预置
    inst._ctx_usage_inflight = False
    inst._ctx_usage_pending = False
    inst._ctx_usage_gen = 0
    # 刚刷新过 → 落在 0.5s 节流窗口内
    import time

    inst._last_context_refresh_time = time.monotonic()

    inst._refresh_context_usage_indicator()  # 非 force：应被节流拦下
    assert inst._ctx_usage_inflight is False, "非 force 落在节流窗口内不应发起"

    inst._refresh_context_usage_indicator(force=True)  # force：必须越过
    assert inst._ctx_usage_inflight is True, "force=True 仍被节流拦下"
    assert inst._gen_thread_pool.start.called, "force=True 应真正投递后台计算"


def test_model_overrides_signal_wired():
    """LLM.ModelOverrides 必须注册 valueChanged 监听（多窗口同步的前提）"""
    import inspect

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    # 注册点在 setup_ui（与 llm_saved_providers 同批），不在 __init__
    src = inspect.getsource(OpenAIChatToolWindow.setup_ui)
    assert "llm_model_overrides.valueChanged" in src, "ModelOverrides 变更未接监听"
    assert "_on_model_overrides_changed" in src, "监听未挂回调"


def test_overrides_callback_refreshes_ring_with_force():
    """回调必须以 force=True 刷圆环（否则落在 0.5s 窗口内的刷新被丢掉）"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    calls = []
    inst._refresh_context_usage_indicator = lambda force=False: calls.append(force)
    inst._card_manager = None
    inst._is_destroyed = False

    inst._on_model_overrides_changed({})

    assert calls == [True], f"应以 force=True 刷新圆环，实际 {calls}"


def test_overrides_callback_skips_destroyed_window():
    """已销毁窗口不刷新（防访问悬空 C++ 对象）"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    calls = []
    inst._refresh_context_usage_indicator = lambda force=False: calls.append(force)
    inst._is_destroyed = True

    inst._on_model_overrides_changed({})

    assert calls == [], "已销毁窗口不应刷新"


@pytest.mark.parametrize("change", ["usage", "checkpoint", "history", "session", "force"])
def test_ring_rejects_obsolete_snapshot(change, monkeypatch):
    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow, QTimer

    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window._is_destroyed = window._is_streaming = False
    window._worker_actually_busy = lambda: False
    window._current_assistant_card = None
    window.context_usage_ring = MagicMock()
    window.session_manager = MagicMock()
    session = ChatSession()
    window.session_manager.get_current_session.return_value = session
    window._get_current_model_config = lambda: {"模型名称": "m"}
    window.backend = window._gen_thread_pool = MagicMock()
    window._ctx_usage_inflight = window._ctx_usage_pending = False
    window._ctx_usage_gen = window._last_context_refresh_time = 0
    pending = []
    monkeypatch.setattr(QTimer, "singleShot", lambda _, callback: pending.append(callback))
    window._refresh_context_usage_indicator()
    if change == "usage":
        session.last_api_prompt_tokens = 500
    elif change == "checkpoint":
        session.install_context_checkpoint({"active": True})
    elif change == "history":
        session.add_user_message("more")
    elif change == "session":
        window.session_manager.get_current_session.return_value = ChatSession()
    else:
        window._refresh_context_usage_indicator(force=True)
    window._on_ctx_usage_ready(1, session.session_id, {"used_tokens": 9000}, "")
    window.context_usage_ring.set_usage.assert_not_called()
    assert len(pending) == 1
    pending.pop()()
    current = window.session_manager.get_current_session()
    window._on_ctx_usage_ready(window._ctx_usage_gen, current.session_id, {"used_tokens": 500}, "")
    assert window.context_usage_ring.set_usage.call_args.args[1] == 500


@pytest.mark.parametrize("live_usage", [True, False])
def test_new_session_resets_cache_and_keeps_initial_snapshot(qtbot, budget_from_config, live_usage):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.context_usage_ring import ContextUsageRing

    engine, session = _make_engine(system_prompt="system prompt " * 300, budget_fn=budget_from_config)
    session.messages = []
    ring = ContextUsageRing()
    qtbot.addWidget(ring)
    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window.context_usage_ring = ring
    window._is_destroyed = window._is_streaming = False
    window._worker_actually_busy = lambda: False
    window._current_assistant_card = None
    window.session_manager = engine._session_manager
    window._get_current_model_config = lambda: _cfg(128000)
    window.backend = MagicMock()
    window.backend.worker_state.return_value = None
    window.backend.get_last_cache_stats.return_value = None
    window._gen_thread_pool = MagicMock()
    window._ctx_usage_inflight = window._ctx_usage_pending = False
    window._ctx_usage_gen = window._last_context_refresh_time = 0

    window.session_manager.get_current_session.return_value = SimpleNamespace(session_id="old")
    window._refresh_context_usage_indicator()
    window._on_ctx_usage_ready(1, "old", {"used_tokens": 8000, "budget_tokens": 10000, "percent": 80}, "")
    if live_usage:
        window._ctx_usage_session_id = "old"  # 上一轮还收到了实时 API 用量
    ring.set_cache_stats(hit_rate=0.86, requests=2)
    ring._show_tooltip()
    qtbot.addWidget(ring._tooltip)
    assert ring._tooltip._cache_row.isVisible()

    window.session_manager.get_current_session.return_value = session
    window._refresh_context_usage_indicator()
    assert ring._empty() and not ring._tooltip._cache_row.isVisible()
    assert window._gen_thread_pool.start.call_count == 2
    snapshot = engine.get_context_usage_snapshot(session, _cfg(128000))
    window._on_ctx_usage_ready(window._ctx_usage_gen, session.session_id, snapshot, "")
    window._refresh_context_usage_indicator(force=True)
    assert ring._used_tokens == snapshot["used_tokens"] > 0
    assert ring._budget_tokens == snapshot["budget_tokens"] > 0
    assert not ring._tooltip._cache_row.isVisible()


def test_local_usage_waits_for_calibrated_snapshot(monkeypatch):
    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow, QTimer

    session = ChatSession()
    window = MagicMock(
        _is_destroyed=False,
        session_manager=SimpleNamespace(get_current_session=lambda: session),
        context_usage_ring=MagicMock(),
        _refresh_context_usage_indicator=MagicMock(),
    )
    monkeypatch.setattr(QTimer, "singleShot", lambda _, callback: callback())
    session.record_prompt_usage(3100, True)
    OpenAIChatToolWindow._on_context_updated(window, 3200, 5000, False)
    window.context_usage_ring.set_usage.assert_not_called()
    window._refresh_context_usage_indicator.assert_called_once()
    assert session.last_api_prompt_tokens == 3100 and session.last_api_prompt_from_usage is True


def test_empty_snapshot_does_not_paint_zero_and_retries(monkeypatch):
    """切到被回收的会话：engine 未就绪返回空快照 → 不得画 0%，补刷等引擎就绪。"""
    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow, QTimer

    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window._is_destroyed = window._is_streaming = False
    window._worker_actually_busy = lambda: False
    window._current_assistant_card = None
    window.context_usage_ring = MagicMock()
    window.session_manager = MagicMock()
    session = ChatSession()
    window.session_manager.get_current_session.return_value = session
    window._get_current_model_config = lambda: {"模型名称": "m"}
    window.backend = window._gen_thread_pool = MagicMock()
    window._ctx_usage_inflight = window._ctx_usage_pending = False
    window._ctx_usage_gen = window._last_context_refresh_time = 0
    pending = []
    monkeypatch.setattr(QTimer, "singleShot", lambda _, callback: pending.append(callback))

    window._refresh_context_usage_indicator()
    window._on_ctx_usage_ready(1, session.session_id, {}, "")
    window.context_usage_ring.set_usage.assert_not_called()
    assert len(pending) == 1, "空快照必须补刷"
    pending.pop()()

    window._on_ctx_usage_ready(
        window._ctx_usage_gen, session.session_id, {"used_tokens": 1200, "budget_tokens": 100000}, ""
    )
    assert window.context_usage_ring.set_usage.call_args.args[1] == 1200


def test_empty_snapshot_retry_is_bounded(monkeypatch):
    """engine 始终不就绪时空快照补刷必须限次，防无限 singleShot 循环。"""
    from plugins.session_backend.core.conversation.chat_session import ChatSession
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow, QTimer

    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window._is_destroyed = False
    window._current_assistant_card = None
    window.context_usage_ring = MagicMock()
    window.session_manager = MagicMock()
    session = ChatSession()
    window.session_manager.get_current_session.return_value = session
    window._ctx_usage_inflight = window._ctx_usage_pending = False
    window._ctx_usage_gen = 1
    window._ctx_usage_revision = window._context_usage_revision(session)
    pending = []
    monkeypatch.setattr(QTimer, "singleShot", lambda _, callback: pending.append(callback))

    for _ in range(5):
        window._on_ctx_usage_ready(1, session.session_id, {}, "")

    assert len(pending) == 3, "空快照补刷必须限次"
    window.context_usage_ring.set_usage.assert_not_called()
