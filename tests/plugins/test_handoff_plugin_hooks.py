# -*- coding: utf-8 -*-
"""交接仅由本次创建的目标领取，触发标记按来源会话隔离。"""

import importlib.util
import json
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def _load_hook(filename: str):
    p = _ROOT / "plugins" / "system-handoff" / "hooks" / filename
    spec = importlib.util.spec_from_file_location(f"handoff_hook_{filename[:-3]}", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _pending_file(tmp_path: Path) -> Path:
    return tmp_path / "plugin_data" / "system-handoff" / "pending.json"


def _write_pending(tmp_path: Path, payload: dict) -> Path:
    p = _pending_file(tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return p


class _KV:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def __getitem__(self, key):
        if key == "get":
            return self.data.get
        if key == "set":
            return lambda k, v: self.data.__setitem__(k, v)
        if key == "delete":
            return self.data.pop
        raise KeyError(key)


def _handoff_context():
    return {
        "session_id": "target",
        "handoff": {"target_session_id": "target", "source_session_id": "s1", "content": "## 任务目标\nX"},
    }


def test_inject_only_for_matching_target(tmp_path, monkeypatch):
    mod = _load_hook("inject_handoff.py")
    monkeypatch.setattr(mod, "_data_dir", lambda: tmp_path)
    ctx = _handoff_context()
    assert not mod.hook("SessionStart", dict(ctx, session_id="unrelated"))
    assert not mod.hook("SessionStart", {"session_id": "target"})
    result = mod.hook("SessionStart", ctx)
    assert mod._DOC_START + ctx["handoff"]["content"] + mod._DOC_END in result
    assert "源会话 ID：s1" in result.split(mod._DOC_END, 1)[1]


def test_legacy_shared_pending_never_injected(tmp_path, monkeypatch):
    mod = _load_hook("inject_handoff.py")
    monkeypatch.setattr(mod, "_data_dir", lambda: tmp_path)
    _write_pending(tmp_path, {"source_session_id": "s1", "content": "private"})
    assert not mod.hook("SessionStart", {"session_id": "other"})


def _caps_with_data_dir(tmp_path, sent, kv=None):
    """caps mock：storage.data_dir → tmp_path；session.send 记账；state.kv 可选"""
    import drifox_zero.sdk as sdk

    def _caps(cap):
        if cap == "storage.data_dir":
            return lambda: str(tmp_path)
        if cap == "session.send":
            return lambda *a, **kw: (sent.append((a, kw)), True)[1]
        if cap == "state.kv":
            return kv
        return None

    return sdk, _caps


def _active_file(tmp_path: Path, key: str) -> Path:
    return tmp_path / "plugin_data" / "system-handoff" / "active" / f"{key}.json"


def test_threshold_uses_plugin_capability(monkeypatch, tmp_path):
    mod = _load_hook("auto_compact_trigger.py")
    sent = []
    sdk, resolve = _caps_with_data_dir(tmp_path, sent)

    def caps(name):
        if name == "plugin.config.read":
            return lambda key, default: 90 if key == "handoff_threshold_percent" else default
        return resolve(name)

    monkeypatch.setattr(sdk, "caps_for", caps)
    ctx = {"token_count": 80, "token_limit": 100, "session_id": "s1", "window_id": "w1"}
    assert not mod.hook("PostToolUse", ctx)
    assert not sent
    assert not mod.hook("PostToolUse", dict(ctx, token_count=91))
    assert len(sent) == 1


def test_trigger_skips_when_active(monkeypatch, tmp_path):
    """同一会话已有新鲜标记 → 不重复触发（标记按会话键落文件，不再用窗口级 kv）"""
    mod = _load_hook("auto_compact_trigger.py")
    sent = []
    sdk, caps = _caps_with_data_dir(tmp_path, sent)
    monkeypatch.setattr(sdk, "caps_for", caps)

    ctx = {"token_count": 95, "token_limit": 100, "session_id": "s1", "window_id": "w1"}
    assert not mod.hook("PostToolUse", ctx)
    assert len(sent) == 1
    assert not mod.hook("PostToolUse", ctx)
    assert len(sent) == 1
    assert _active_file(tmp_path, "s1").is_file()


def test_trigger_marker_is_per_session(monkeypatch, tmp_path):
    """标记按会话隔离：A 会话触发不抑制 B 会话"""
    mod = _load_hook("auto_compact_trigger.py")
    sent = []
    sdk, caps = _caps_with_data_dir(tmp_path, sent)
    monkeypatch.setattr(sdk, "caps_for", caps)

    assert not mod.hook("PostToolUse", {"token_count": 95, "token_limit": 100, "session_id": "s1", "window_id": "w1"})
    assert not mod.hook("PostToolUse", {"token_count": 95, "token_limit": 100, "session_id": "s2", "window_id": "w2"})
    assert len(sent) == 2


def test_trigger_enqueues_when_over_threshold(monkeypatch, tmp_path):
    mod = _load_hook("auto_compact_trigger.py")
    sent = []
    sdk, caps = _caps_with_data_dir(tmp_path, sent)
    monkeypatch.setattr(sdk, "caps_for", caps)

    out = mod.hook(
        "PostToolUse",
        {"token_count": 95, "token_limit": 100, "session_id": "s1", "window_id": "w1"},
    )
    assert not out and len(sent) == 1
    assert "上下文交接" in sent[0][0][0]
    assert sent[0][1]["mode"] == "hook"
    assert sent[0][1]["expected_session_id"] == "s1"
    assert sent[0][1].get("ephemeral") is True
    # 定向到本会话所属窗口；不带就落到活跃窗口（串窗根因）
    assert sent[0][1].get("window_id") == "w1"


def test_trigger_skips_subagent(monkeypatch, tmp_path):
    """子智能体不参与交接：没有自己的会话，触发只会污染父会话文档"""
    mod = _load_hook("auto_compact_trigger.py")
    sent = []
    sdk, caps = _caps_with_data_dir(tmp_path, sent)
    monkeypatch.setattr(sdk, "caps_for", caps)

    ctx = {"token_count": 90, "token_limit": 100, "session_id": "s1", "window_id": "w1"}
    assert mod.hook("PostToolUse", {**ctx, "current_role": "subagent"}) == ""
    assert mod.hook("PostToolUse", {**ctx, "is_subagent_call": True}) == ""
    assert sent == []


def test_trigger_under_threshold_noop(monkeypatch, tmp_path):
    mod = _load_hook("auto_compact_trigger.py")
    sent = []
    sdk, caps = _caps_with_data_dir(tmp_path, sent)
    monkeypatch.setattr(sdk, "caps_for", caps)
    assert mod.hook("PostToolUse", {"token_count": 10, "token_limit": 100, "session_id": "s1"}) == ""
    assert sent == []
    assert not _active_file(tmp_path, "s1").exists()


def test_inject_clears_active_marker_by_source_session(tmp_path, monkeypatch):
    """注入端按 source_session_id 清掉对应会话的 active 文件（只清自己那一个）"""
    mod = _load_hook("inject_handoff.py")
    mine = _active_file(tmp_path, "s1")
    other = _active_file(tmp_path, "s2")
    for f in (mine, other):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"ts": time.time()}), encoding="utf-8")

    import drifox_zero.sdk as sdk

    def _caps(cap):
        if cap == "storage.data_dir":
            return lambda: str(tmp_path)
        return None

    monkeypatch.setattr(sdk, "caps_for", _caps)
    assert "## 任务目标" in mod.hook("SessionStart", _handoff_context())
    assert not mine.exists(), "源会话的防重入标记随注入消费清掉"
    assert other.exists(), "别的会话的标记不能被误清"


def test_guide_only_for_primary():
    mod = _load_hook("inject_handoff_guide.py")
    assert "update_handoff" in mod.hook("BuildSystemPrompt", {"current_role": "primary"})
    assert mod.hook("BuildSystemPrompt", {"current_role": "subagent"}) == ""


def test_parallel_tools_trigger_single_handoff(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    mod = _load_hook("auto_compact_trigger.py")
    sent = []
    sdk, caps = _caps_with_data_dir(tmp_path, sent)
    monkeypatch.setattr(sdk, "caps_for", caps)
    ctx = {"token_count": 95, "token_limit": 100, "session_id": "s1", "window_id": "w1"}
    assert not mod.hook("PostToolUse", dict(ctx, session_id=""))
    assert not mod.hook("PostToolUse", dict(ctx, tool_name_native="update_handoff"))
    with ThreadPoolExecutor(max_workers=8) as pool:
        hints = list(pool.map(lambda _: mod.hook("PostToolUse", ctx), range(32)))
    assert not any(hints) and len(sent) == 1


def test_no_automatic_transfer_without_marker_storage(monkeypatch, tmp_path):
    mod = _load_hook("auto_compact_trigger.py")
    sent = []
    sdk, caps = _caps_with_data_dir(tmp_path, sent)
    monkeypatch.setattr(sdk, "caps_for", caps)
    monkeypatch.setattr(mod, "_active_dir", lambda: None)
    ctx = {"token_count": 95, "token_limit": 100, "session_id": "s1", "window_id": "w1"}
    assert not mod.hook("PostToolUse", ctx) and not sent


def test_unavailable_send_falls_back_to_inline_once(monkeypatch, tmp_path):
    mod = _load_hook("auto_compact_trigger.py")
    sent = []
    sdk, resolve = _caps_with_data_dir(tmp_path, sent)
    monkeypatch.setattr(
        sdk, "caps_for", lambda name: (lambda *a, **kw: False) if name == "session.send" else resolve(name)
    )
    ctx = {"token_count": 95, "token_limit": 100, "session_id": "s1", "window_id": "w1"}
    assert "update_handoff" in mod.hook("PostToolUse", ctx)
    assert not mod.hook("PostToolUse", ctx)
    monkeypatch.setattr(sdk, "caps_for", resolve)
    assert "update_handoff" in mod.hook("PostToolUse", dict(ctx, session_id="s2", window_id=""))
    assert not sent


def test_busy_session_receives_one_hint_without_a_followup_turn(monkeypatch, tmp_path):
    from queue import Queue
    from types import SimpleNamespace

    from plugins.conversation_engine.core.conversation import action_queue
    from plugins.conversation_engine.capabilities import tool_core

    queue = action_queue.WindowActionQueue()
    monkeypatch.setattr(action_queue, "get_action_queue", lambda: queue)
    backend = SimpleNamespace(
        _window_id="w1",
        _hook_message_queue=Queue(),
        owns_session=lambda sid: sid == "s1",
        _internal_delivery_is_busy=lambda sid: sid == "s1",
    )
    providers = {}
    tool_core.register(SimpleNamespace(register=lambda name, fn, **kw: providers.update({name: fn})))
    send = providers["session.send"](SimpleNamespace(_backend=backend))
    sdk, resolve = _caps_with_data_dir(tmp_path, [])
    monkeypatch.setattr(sdk, "caps_for", lambda name: send if name == "session.send" else resolve(name))
    hook = _load_hook("auto_compact_trigger.py").hook
    ctx = {"token_count": 95, "token_limit": 100, "session_id": "s1", "window_id": "w1"}
    assert not hook("PostToolUse", ctx)
    assert not hook("PostToolUse", ctx)
    message = backend._hook_message_queue.get_nowait()
    assert message["_delivery_session_id"] == "s1" and "update_handoff" in message["content"]
    assert backend._hook_message_queue.empty() and not queue.peek("w1")
