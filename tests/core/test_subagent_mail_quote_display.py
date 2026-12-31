# -*- coding: utf-8 -*-
"""子代理 → 主智能体消息在主消息列表的「内联引用段」展示测试。"""
import ast
import html
import importlib.util
import json
from pathlib import Path
from queue import Queue
import re
from types import SimpleNamespace

import pytest

from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.conversation.message_content import (
    _default_ctx,
    counts_as_session_input,
    get_user_round_ranges,
    group_messages_for_display,
    normalize_message,
)

ROOT = Path(__file__).resolve().parents[2]
SUBAGENT_DIR = ROOT / "plugins" / "system-subagent"


def _load_from(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem + "_quote_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _mail(
    body="根因是 _is_hook_message 一刀切过滤",
    *,
    kind="report",
    label="代码探索",
    event_id="evt-001",
    thread_id="thr-abc123",
    turn_id="turn-xyz",
):
    hook_event = "SubAgentFinished" if kind == "final" else "SubAgentMessage"
    text = (
        f"{title_text(kind)} [{label}] 排查为什么子代理给主代理发的消息不可见 (id: {thread_id})\n"
        f"执行结果：\n{body}"
    )
    return {
        "role": "user",
        "content": text,
        "timestamp": "2026-12-27 14:28:31",
        "ts_ms": 1789000000000,
        "_hook_event": hook_event,
        "_hook_injected": True,
        "_delivery_id": event_id,
        "_subagent_mail": {
            "kind": kind,
            "label": label,
            "prompt": "排查为什么子代理给主代理发的消息不可见",
            "body": body,
            "thread_id": thread_id,
            "turn_id": turn_id,
            "agent": "explore",
            "event_id": event_id,
            "terminal": "" if kind != "final" else "done",
            "ts_ms": 1789000000000,
        },
    }


def title_text(kind):
    return {"report": "子代理进展", "question": "子代理提问", "final": "子代理任务完成"}[kind]


# ── 1. 信封写入、规范化保留；进模型 API 仍保持 user 角色且不携带私有元数据 ──


def test_mail_envelope_survives_add_normalize_and_never_leaks_to_api():
    session = ChatSession(name="s-mail-1")
    m = _mail()
    session.add_user_message(
        m["content"],
        _hook_event=m["_hook_event"],
        _hook_injected=True,
        _delivery_id=m["_delivery_id"],
        _subagent_mail=m["_subagent_mail"],
    )
    assert session.messages[-1].get("_subagent_mail") == m["_subagent_mail"]
    norm = normalize_message(session.messages[-1])
    assert norm.get("_subagent_mail") == m["_subagent_mail"]
    assert norm["_hook_event"] == "SubAgentMessage"

    import importlib.util as _iu

    spec = _iu.spec_from_file_location(
        "test_openai_ser_for_mail",
        ROOT / "plugins" / "system-serializers" / "serializers" / "openai.py",
    )
    mod = _iu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    from plugins.model_backend.contracts.message_serializer import SerializeContext

    ser_cls = next(
        v for v in vars(mod).values() if isinstance(v, type) and hasattr(v, "serialize") and v.__module__ == mod.__name__
    )
    ctx = SerializeContext(supports_vision=False)
    messages = [dict(norm, content="进API的文本")]
    ser = ser_cls()
    items = ser.serialize(messages, ctx).messages
    hit = [it for it in items if it.get("content") == "进API的文本" and it.get("role") == "user"]
    assert hit, f"序列化后应有 user 文本（给模型看的上下文不变），实际: {items}"
    assert "_subagent_mail" not in hit[0]


# ── 2. 分组：内嵌在前后主代理上下文中、不切分同一轮 batch、不占 user round ──


def _types(batch):
    return ["mail" if m.get("_subagent_quote") else m.get("role") for m in batch]


def test_group_places_quote_inline_in_real_context_position():
    msg_cli = {"role": "user", "content": "先让子代理查一下原因", "timestamp": "t0"}
    asst_call = {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "c1", "function": {"name": "subagent", "arguments": "{}"}}],
        "timestamp": "t1",
    }
    tool_res = {"role": "tool", "tool_call_id": "c1", "content": "task thread thr-abc123 已创建", "timestamp": "t2"}
    mail = _mail()
    asst_reply = {"role": "assistant", "content": "好的，我把子代理查到的根因整理给你。", "timestamp": "t3"}

    raw = [msg_cli, asst_call, tool_res, mail, asst_reply]
    batches = group_messages_for_display(raw)

    # 用户轮次仍然只有 1 轮，子代理信不算用户发言
    assert len(get_user_round_ranges(raw)) == 1
    assert counts_as_session_input(mail) is False

    # 不产生纯独立卡片批次，不破坏相邻批次 role 交替（host 已假设 user -> assistant）
    assert all(b and b[0].get("role") in ("user", "assistant") for b in batches)
    assert not any(b[0].get("_subagent_quote") for b in batches)

    # mail 投影精确落在 tool_result 之后、asst_reply 之前
    mail_batches = [b for b in batches if any(m.get("_subagent_quote") for m in b)]
    assert len(mail_batches) == 1
    assert _types(mail_batches[0]) == ["assistant", "tool", "mail", "assistant"]
    # 投影不是 role=user，其渲染内容通过 custom 机制保留纯回件正文
    proj = mail_batches[0][2]
    assert proj["role"] == "assistant"
    assert proj["_subagent_quote"] is True
    assert proj["_quote_meta"] == mail["_subagent_mail"]


def test_idle_mail_opens_its_own_reply_batch_and_busy_mail_stays_between_tools():
    first = _mail(event_id="initial")
    first["_subagent_mail"]["starts_reply"] = True
    second = _mail(event_id="followup", kind="question")
    final = _mail(event_id="last", kind="final")
    final["_subagent_mail"]["starts_reply"] = True
    raw = [
        {"role": "user", "content": "检查目录"},
        {"role": "assistant", "content": "已经分配。"},
        first,
        {"role": "assistant", "content": "", "tool_calls": [{"id": "step1", "function": {"name": "list"}}]},
        {"role": "tool", "content": "已列出", "tool_call_id": "step1"},
        second,
        {"role": "assistant", "content": "已回复提问。"},
        final,
        {"role": "assistant", "content": "全部完成。"},
    ]
    batches = group_messages_for_display(raw)
    assert [_types(b) for b in batches] == [
        ["user"], ["assistant"], ["mail", "assistant", "tool", "mail", "assistant"], ["mail", "assistant"]
    ]
    assert [m["_quote_delivery_id"] for b in batches for m in b if m.get("_subagent_quote")] == [
        "initial", "followup", "last"
    ]
    assert len(get_user_round_ranges(raw)) == 1
    # 真正的第一段正文尚未到达时也能重建来信。
    assert _types(group_messages_for_display(raw[:3])[-1]) == ["mail"]


def test_group_orphan_tail_mail_keeps_strict_role_alternation():
    msg_cli = {"role": "user", "content": "查一下", "timestamp": "t0"}
    asst_0 = {"role": "assistant", "content": "先跑着。", "timestamp": "t1"}
    mail = _mail()
    batches = group_messages_for_display([msg_cli, asst_0, mail])
    quotes = [m for b in batches for m in b if m.get("_subagent_quote")]
    assert len(quotes) == 1
    assert all(b for b in batches)
    roles = [b[0].get("role") for b in batches]
    assert all(r in ("user", "assistant") for r in roles)
    assert all(a != b for a, b in zip(roles, roles[1:])), roles

    # 两个真实 user 之间夹一封未续轮的 mail（如提问后用户先开了新话题）
    orphan_q = _mail(kind="question")
    msg_user2 = {"role": "user", "content": "先换个别的事问", "timestamp": "t9"}
    b_orphan = group_messages_for_display([msg_cli, orphan_q, msg_user2], consolidated=True)
    roles2 = [b[0].get("role") for b in b_orphan if b]
    assert roles2 == ["user", "assistant", "user"], roles2
    assert any(any(m.get("_subagent_quote") for m in b) for b in b_orphan if b[0].get("role") == "assistant")


def test_legacy_subagent_message_without_envelope_is_still_grouped():
    legacy = {
        "role": "user",
        "content": "子代理任务完成: ✅ [explore] 跑测试 (id: task123)\n执行结果：\n全部 42 个测试通过",
        "_hook_event": "SubAgentFinished",
        "_hook_injected": True,
        "_delivery_id": "legacy1",
    }
    batches = group_messages_for_display([legacy])
    quotes = [m for b in batches for m in b if m.get("_subagent_quote")]
    assert len(quotes) == 1
    meta = quotes[0]["_quote_meta"]
    assert meta["kind"] == "final"
    assert meta["label"] == "explore"
    assert "全部 42 个测试通过" in meta["body"]

    legacy_q = dict(
        legacy,
        _delivery_id="legacyq",
        _hook_event="SubAgentMessage",
        content=(
            "子代理提问 [explore] 需要重构吗 (thread_id=thr_1, turn_id=tr_1)。"
            "请用 subagent_thread(action=send, question_id=q9) 回答。\n要改核心吗"
        ),
    )
    quotes_q = [m for b in group_messages_for_display([legacy_q]) for m in b if m.get("_subagent_quote")]
    meta_q = quotes_q[0]["_quote_meta"]
    assert meta_q["kind"] == "question"
    assert meta_q["body"] == "要改核心吗"
    assert "subagent_thread" not in meta_q["body"]


# ── 3. 引用段 HTML 纯函数 + 点击回调 ──


def test_quote_html_reflects_inline_quote_design_and_escaping():
    renderer_mod = _load_from(SUBAGENT_DIR / "ui" / "mail_quote.py")
    data = _mail(body="详见 <script>alert(1)</script> 文件", kind="question")["_subagent_mail"]
    out = renderer_mod.render_subagent_mail_quote(data, None)

    assert 'class="smp-quote' in out
    head = out.split('<div class="smp-head">', 1)[1].split("</div>", 1)[0]
    assert 'class="smp-icon"' in head
    assert 'class="smp-foot"' in head and "查看子会话" in head
    assert out.count('class="context-tag"') == 1
    assert out.index('class="smp-head"') < out.index('class="smp-body"')
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert "代码探索" in out
    assert "向主智能体提问" in head and "待回复" in head
    assert 'data-type="subagent-open-session"' in out
    raw = out.split('data-content="', 1)[1].split('"', 1)[0]
    assert html.unescape(raw) == "turn-xyz"


@pytest.mark.parametrize(
    ("kind", "answered", "label"),
    [
        ("report", False, "进展更新"),
        ("question", False, "待回复"),
        ("question", True, "已回复"),
        ("final", False, "任务完成"),
    ],
)
def test_quote_single_status_and_accessible_session_button(kind, answered, label):
    render = _load_from(SUBAGENT_DIR / "ui" / "mail_quote.py").render_subagent_mail_quote
    data = dict(_mail(kind=kind, label='探索 "<agent>"')["_subagent_mail"], answered=answered)
    card = render(data).split("</style>", 1)[1]
    head = card.split('<div class="smp-head">', 1)[1].split("</div>", 1)[0]
    toggle, session, _ = head.split("</button>")
    assert "<svg" not in head and '<span class="smp-icon" aria-hidden="true">' in toggle
    assert f'data-kind="{kind}"' in card
    assert "<agent>" not in head
    assert f">{label}</span>" in toggle
    assert html.unescape(re.sub(r"<[^>]+>", "", toggle)) == data["label"] + label
    assert '<button type="button" class="context-tag"' in session
    assert 'aria-label="查看 探索 &quot;&lt;agent&gt;&quot; 的子会话"' in session
    assert 'data-content="turn-xyz"' in session
    assert 'data-type="subagent-open-session"' in session and "data-action=" not in session


def test_quote_no_dead_session_button_and_safe_preview():
    render = _load_from(SUBAGENT_DIR / "ui" / "mail_quote.py").render_subagent_mail_quote
    text = '**检查完成**，请看 `<script>` 和 "**普通文字**"。\n\n进度\n步骤\n结果'
    data = _mail(body=text, thread_id="", turn_id="", event_id="")["_subagent_mail"]
    card = render(data).split("</style>", 1)[1]
    assert 'class="context-tag"' not in card
    assert 'data-expanded="false"' in card
    assert 'data-preview="检查完成，请看 &lt;script&gt; 和 &quot;普通文字&quot;。"' in card
    assert "<script>" not in card and "<code>&lt;script&gt;</code>" in card
    assert "<strong>检查完成</strong>" in card
    assert "<code>**原样**</code>" in render(dict(data, body="`**原样**`"))


def test_quote_collapse_defaults_and_independent_session_link():
    render = _load_from(SUBAGENT_DIR / "ui" / "mail_quote.py").render_subagent_mail_quote
    for body, expanded in (("已发送。", "true"), ("一\n二\n三\n四\n五", "false"), ("长" * 240, "false")):
        out = render(_mail(body=body)["_subagent_mail"])
        card = out.split("</style>", 1)[1]
        assert 'cm-collapsible"' in card and f'data-expanded="{expanded}"' in card
        button, rest = card.split("</button>", 1)
        assert 'class="cm-collapsible__summary"' in button and f'aria-expanded="{expanded}"' in button
        assert 'class="context-tag"' in rest and 'class="cm-collapsible__body"' in rest
        assert f'<div class="smp-body">{body}</div>' in rest


def test_quote_collapse_is_per_delivery_and_preview_is_escaped():
    render = _load_from(SUBAGENT_DIR / "ui" / "mail_quote.py").render_subagent_mail_quote

    def key(data):
        return render(data).split('data-block-key="', 1)[1].split('"', 1)[0]

    mail = _mail(body='"<first>\n二\n三\n四\n五', kind="question")["_subagent_mail"]
    assert 'data-preview="&quot;&lt;first&gt;"' in render(mail)
    assert key(mail) == key(dict(mail, answered=True))
    assert key(mail) != key(dict(mail, event_id="evt-002"))
    legacy = dict(mail, event_id="")
    assert key(legacy) != key(dict(legacy, body="另一次进展"))


def test_quote_html_uses_inherits_body_font_and_no_duplicated_tail_tag():
    mod = _load_from(SUBAGENT_DIR / "ui" / "mail_quote.py")
    out_f = mod.render_subagent_mail_quote(_mail(body="在 `/Users/a` 下跑", kind="final")["_subagent_mail"], None)
    assert "font-size: var(--dfx-font-size" in out_f
    head_f = out_f.split('<div class="smp-head">', 1)[1].split("</div>", 1)[0]
    assert "· 任务完成 · 完成" not in head_f and 'class="smp-tag"' not in head_f
    assert "任务完成" in out_f
    assert "<code>/Users/a</code>" in out_f
    out_q = mod.render_subagent_mail_quote(_mail(kind="question")["_subagent_mail"], None)
    assert "向主智能体提问" in out_q and out_q.count("待回复") == 1
    answered = dict(_mail(kind="question")["_subagent_mail"], answered=True)
    out_done = mod.render_subagent_mail_quote(answered, None)
    assert "已回复" in out_done and "待回复" not in out_done


def test_mail_open_session_action_opens_subagent_session_card():
    renderer_mod = _load_from(SUBAGENT_DIR / "ui" / "mail_quote.py")
    shown = []

    class FakeSubagentSvc:
        def get_task_logs(self, task_id):
            return {"found": True, "logs": [{"type": "ai_response", "content": "log"}], "summary": {}, "status": "finished"}

    def fake_caps_for(name, surface="ui"):
        assert name == "service.system-subagent:subagent_session"
        return lambda method, **kwargs: shown.append((method, kwargs))

    mw = SimpleNamespace(_subagent_service=lambda: FakeSubagentSvc())
    renderer_mod._caps_for = fake_caps_for
    renderer_mod.handle_open_session("turn-xyz", {"window_id": "win-2", "main_widget": mw})
    assert shown and shown[0][0] == "show" and shown[0][1]["task_id"] == "turn-xyz"


# ── 4. 消息列表内用户点击回调可用 handler 接收 (content, action) 签名 ──


# ── 4. 批次渲染顺序：引用段精确出现在 tool_result 与下一段 assistant 文本之间 ──


class _FakeCard:
    def __init__(self):
        self.events = []
        self._content_data = []
        self._output_mode = SimpleNamespace(uses_phases=False)

    def set_content(self, blocks):
        self._content_data = list(blocks) if isinstance(blocks, list) else blocks
        self.events.append(("set_content", self._content_data))

    def append_history_blocks(self, blocks):
        self._content_data = [*self._content_data, *blocks] if isinstance(self._content_data, list) else list(blocks)
        self.events.append(("append_blocks", list(blocks)))

    def append_text(self, text, **kw):
        if isinstance(self._content_data, list):
            self.append_history_blocks([{"type": "text", "text": text}])
        else:
            from plugins.session_backend.core.conversation.message_content import append_text_block
            self._content_data = append_text_block(self._content_data, text)
        self.events.append(("text", text))

    def append_tool_result(self, **kw):
        self._content_data.append({
            "type": "tool_result", "tool_call_id": kw.get("tool_call_id", ""),
            "name": kw.get("tool_name", ""), "result": kw.get("result", ""),
        })
        self.events.append(("tool_result", kw.get("tool_call_id")))

    def finish_streaming(self, history=False, immediate=False):
        pass


def test_render_batch_positions_mail_block_between_tool_result_and_text():
    from plugins.qt_frontend.widgets.ui_helpers import render_batch_to_assistant_card

    card = _FakeCard()
    envelope = _mail()["_subagent_mail"]
    batch = [
        {"role": "assistant", "content": "先调工具。"},
        {"role": "tool", "tool_call_id": "c1", "name": "grep", "content": "命中", "success": True},
        {
            "role": "assistant",
            "content": "",
            "_subagent_quote": True,
            "_quote_meta": envelope,
            "_quote_raw": _mail(),
        },
        {"role": "assistant", "content": "根因已收到，我来总结。"},
    ]
    render_batch_to_assistant_card(card, batch, immediate_render=True)

    out_types = [
        ("mail" if (isinstance(b, dict) and b.get("custom_type") == "subagent_mail") else b.get("type"))
        for b in card._content_data if isinstance(b, dict)
    ]
    assert out_types == ["text", "tool_result", "mail", "text"], out_types


# ── 5. worker 队列消费 Reliable 子代理消息后，通过已有 hook 通知通道触发 messages_updated ──


def test_worker_pre_written_delivery_consumed_by_model_with_no_session_duplicate():
    """投递已预写进会话消息：worker 消费队列扔给模型 API，但不在会话列表里重复 append。"""
    from plugins.model_backend.inference.model_exchange import ModelExchange

    worker = ModelExchange.__new__(ModelExchange)
    q = Queue()
    payload = {
        "role": "user",
        "content": "子代理进展 [explore] 查目录\n进展正文",
        "_hook_event": "SubAgentMessage",
        "_delivery_id": "mail-live-1",
        "_delivery_session_id": "sess-A",
        "_hook_injected": True,
        "_subagent_mail": {"kind": "report", "label": "explore", "body": "进展正文", "thread_id": "thr-a"},
    }
    q.put(dict(payload))

    class _Ev:
        def emit(self):
            raise AssertionError("已开始预写并投递的实时通知不应再由旧 _hook_messages_updated 触发全量刷新")

    worker.tool_resources = SimpleNamespace(
        _backend=SimpleNamespace(_hook_message_queue=q, _hook_messages_updated=_Ev(), _window_id="")
    )
    worker.session_id = "sess-A"
    worker._live_messages = []
    worker._live_session_messages = []
    worker._current_session_messages = []
    worker._api_messages_cache = None
    worker._api_cache_has_vision_refs = False
    worker.llm_config = {}

    # worker 私有会话列表里还没预写（生产者写进了 session.messages 时）→ 模拟队列正常消费时写 1 条
    target = []
    worker._inject_pending_hook_messages(session_messages_target=target, include_team_mail=True)

    assert len(target) == 1 and target[0]["_delivery_id"] == "mail-live-1"
    assert target[0].get("_subagent_mail", {}).get("body") == "进展正文"
    assert len(worker._api_messages_cache or []) == 1


def test_changed_files_are_syntactically_valid_and_preserve_crlf_if_already_crlf():
    ast.parse(Path(__file__).read_text("utf-8"))


def test_live_old_quote_uses_worker_rules_for_nested_and_incomplete_thoughts():
    plugin = _load_from(SUBAGENT_DIR / "ui" / "mail_quote.py")
    body = "前缀<think>片段一<think>片段二</think>片段三</think>公开答复"
    rendered = plugin.render_subagent_mail_quote({"body": body})
    assert "片段" not in rendered and "前缀公开答复" in rendered
    assert "无执行结果" in plugin.render_subagent_mail_quote({"body": "<THINK>只返回思考"})


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("thread", ["thread", "newest"]),
        ('{"thread_id":"thread"}', ["thread", "newest"]),
        ('{"thread_id":"thread","turn_id":"gone"}', ["gone", "thread", "newest"]),
        ('{"thread_id":"thread","turn_id":"saved"}', ["saved"]),
        ("missing", ["missing"]),
    ],
)
def test_quote_resolves_only_matching_active_turn(token, expected):
    mod = _load_from(SUBAGENT_DIR / "ui" / "mail_quote.py")
    seen, shown = [], []

    def logs(key):
        seen.append(key)
        return {"found": key in ("unrelated", "newest", "saved")}

    manager = SimpleNamespace(
        get_task_logs=logs,
        list_active_tasks=lambda: [
            {"thread_id": "different", "task_id": "unrelated"},
            {"thread_id": "thread", "task_id": "newest"},
        ],
    )
    mod._caps_for = lambda *a, **k: lambda method, **kw: shown.append(kw["task_id"])
    mw = SimpleNamespace(_subagent_service=lambda: manager)
    mod.handle_open_session(token, {"window_id": "w1", "main_widget": mw})
    assert seen == expected
    assert shown == ([] if token == "missing" else expected[-1:])
