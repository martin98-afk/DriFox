# -*- coding: utf-8 -*-
"""回归测试：插话路径丢失命令/技能提示词注入（_pending_command/_pending_skill）

背景：
- `/cmd` 与 `/skill` 的提示词不直接改写用户消息，而是由 main_widget 写入
  session.metadata["_pending_command"/"_pending_skill"]，再由 PreUserMessage
  的 inject_command_prompt hook 读取并注入（engine.py PreSendWorker 负责 pop）。
- 繁忙插话经 _hook_message_queue 直通车，不经过 PreSendWorker：
  model_exchange._trigger_interject_user_hooks 的 pre_ctx 从未读取 pending，
  于是 hook 输出为空（命令提示词不注入），且 metadata 里的 pending 残留下来，
  污染下一轮正常发送（把上一条命令的提示词注进无关提问）。
- 修复：延迟派发之前冻结每条请求的提示词，_interject_entry 只携带本条请求的
  _interject_pending_ctx；worker 并入 PreUserMessage ctx 后剥净传输键。
"""

import inspect
import queue
from types import SimpleNamespace

import plugins.qt_frontend.main_widget as mw
from plugins.model_backend.inference.model_exchange import ModelExchange


class _FakeHookManager:
    """记录触发调用的 hook manager 桩，按事件名返回预置输出。"""

    def __init__(self, outputs=None):
        self.outputs = outputs or {}
        self.calls = []  # (event_name, context, current_message)

    def trigger_event(
        self, event_name, context=None, current_message="", trigger_async=False, skip_finished_callback=False
    ):
        self.calls.append((event_name, dict(context or {}), current_message))
        return [
            SimpleNamespace(success=True, output=out, add_to_context=True, status_message="")
            for out in self.outputs.get(event_name, [])
        ]


def _make_backend(hook_mgr, session=None):
    session = session or SimpleNamespace(session_id="sess-1", is_temp=False, metadata={})
    return SimpleNamespace(
        hook_manager=hook_mgr,
        tool_resources=SimpleNamespace(get_workdir=lambda: "/tmp/proj"),
        get_current_session=lambda: session,
        _build_worktree_context_dict=lambda: {"worktree_hint": "w"},
    )


def _make_worker(backend):
    worker = ModelExchange.__new__(ModelExchange)
    worker.session_id = None
    worker._current_session_messages = []
    worker.tool_resources = SimpleNamespace(_backend=backend)
    worker.appended = []
    worker._append_to_api_cache = lambda msgs: worker.appended.extend(msgs)
    worker._emit_with_callback = lambda *a, **k: None
    worker.queued_user_injected = SimpleNamespace(emit=lambda *a: None)
    return worker


def _consume(worker):
    worker._inject_pending_hook_messages(session_messages_target=None, include_team_mail=False)


# ============ 源码契约：插话入队时把 pending 挂到消息上 ============


def test_interject_entry_carries_pending_ctx():
    """入队时只使用已冻结的提示词，不能消费后来出现的草稿。"""
    session = SimpleNamespace(session_id="session-a", metadata={"_pending_skill": {"name": "later"}})
    sent = []
    widget = SimpleNamespace(
        session_manager=SimpleNamespace(get_current_session=lambda: session),
        _interjection_target=lambda session: "run",
        backend=SimpleNamespace(queue_hook=lambda msg: sent.append(msg) or True),
        _get_session_model_config=lambda _: {}, _commit_message_change=lambda: None,
    )
    prompt = {"command": {"command_name": "review", "prompt_text": "review body"}}
    assert mw.OpenAIChatToolWindow._interject_entry(widget, {"text": "/review", "turn_prompt": prompt})
    assert sent[0]["_interject_pending_ctx"] == {"pending_command": prompt["command"]}
    assert session.metadata["_pending_skill"] == {"name": "later"}
    assert mw.OpenAIChatToolWindow._interject_entry(widget, {"text": "ordinary"})
    assert "_interject_pending_ctx" not in sent[1]


# ============ 行为：worker 消费插话时把 pending 并入 PreUserMessage ctx ============


def test_interject_pending_command_reaches_pre_user_hook():
    """核心：插话消息携带的 pending_command 必须进入 PreUserMessage 的 ctx"""
    hook_mgr = _FakeHookManager(outputs={"PreUserMessage": ["cmd-inject"]})
    backend = _make_backend(hook_mgr)
    worker = _make_worker(backend)

    hook_q = queue.Queue()
    hook_q.put(
        {
            "role": "user",
            "content": "/review 全部",
            "_interject": True,
            "_interject_text": "/review 全部",
            "_interject_pending_ctx": {
                "pending_command": {"prompt_text": "REVIEW PROMPT", "command_name": "review", "remainder": "全部"}
            },
        }
    )
    backend._hook_message_queue = hook_q

    _consume(worker)

    pre_ctx = next(ctx for name, ctx, _ in hook_mgr.calls if name == "PreUserMessage")
    pending = pre_ctx.get("pending_command") or {}
    assert pending.get("prompt_text") == "REVIEW PROMPT", f"pending_command 未进 PreUserMessage ctx: {pre_ctx}"
    assert pending.get("command_name") == "review"

    # hook 输出仍注入在插话消息之前，插话消息本身干净
    contents = [m.get("content") for m in worker.appended]
    assert any("cmd-inject" in (c or "") for c in contents), f"命令提示词未注入: {contents}"
    assert contents[-1] == "/review 全部"


def test_interject_pending_skill_reaches_pre_user_hook():
    """技能路径同理：pending_skill 进 PreUserMessage ctx"""
    hook_mgr = _FakeHookManager()
    backend = _make_backend(hook_mgr)
    worker = _make_worker(backend)

    hook_q = queue.Queue()
    hook_q.put(
        {
            "role": "user",
            "content": "/drifox-dev 修这个",
            "_interject": True,
            "_interject_text": "/drifox-dev 修这个",
            "_interject_pending_ctx": {
                "pending_skill": {
                    "name": "drifox-dev",
                    "content": "SKILL BODY",
                    "workspace": "/ws",
                    "remainder": "修这个",
                }
            },
        }
    )
    backend._hook_message_queue = hook_q

    _consume(worker)

    pre_ctx = next(ctx for name, ctx, _ in hook_mgr.calls if name == "PreUserMessage")
    skill = pre_ctx.get("pending_skill") or {}
    assert skill.get("name") == "drifox-dev"
    assert skill.get("content") == "SKILL BODY"


def test_interject_pending_ctx_key_not_leaked():
    """传输键 _interject_pending_ctx 注入前剥净，落库是干净 user 消息"""
    hook_mgr = _FakeHookManager()
    backend = _make_backend(hook_mgr)
    worker = _make_worker(backend)

    hook_q = queue.Queue()
    hook_q.put(
        {
            "role": "user",
            "content": "插话",
            "_interject": True,
            "_interject_text": "插话",
            "_interject_pending_ctx": {"pending_command": {"prompt_text": "X", "command_name": "x"}},
        }
    )
    backend._hook_message_queue = hook_q

    _consume(worker)

    injected_user = [m for m in worker.appended if m.get("role") == "user" and m.get("content") == "插话"]
    assert len(injected_user) == 1
    assert not any(k.startswith("_interject") for k in injected_user[0]), f"传输键残留: {list(injected_user[0])}"
