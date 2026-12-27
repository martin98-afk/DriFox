# -*- coding: utf-8 -*-
"""子代理内联引用段端到端持久化合并与真实 MessageCard 序列测试。"""
import importlib.util
from pathlib import Path

import pytest
from PyQt5.QtWidgets import QApplication

from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.conversation_engine.core.conversation.message_content import (
    get_user_round_ranges,
    group_messages_for_display,
)
from plugins.conversation_engine.core.conversation.message_merge import merge_worker_messages

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _delivery_payload():
    return {
        "role": "user",
        "content": "子代理进展 [代码探索] 预览概要 (thread_id=thr-55, turn_id=turn-55)\n根因是 _is_hook_message 过滤",
        "_hook_event": "SubAgentMessage",
        "_delivery_id": "d-9001",
        "_hook_injected": True,
        "_subagent_mail": {
            "kind": "report",
            "label": "代码探索",
            "body": "根因是 _is_hook_message 过滤",
            "prompt": "预览概要",
            "thread_id": "thr-55",
            "turn_id": "turn-55",
            "event_id": "d-9001",
        },
    }


def test_session_merge_after_mail_delivery_has_no_duplicate_and_accurate_position():
    s = ChatSession(name="持久化合并")
    s.add_user_message("帮我查个资料", _turn_id="user-turn-1")
    worker_snapshot = list(s.messages) + [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "tc-1", "function": {"name": "subagent", "arguments": "{}"}}],
            "timestamp": "2026-12-27 15:20:01",
        },
        {
            "role": "tool",
            "tool_call_id": "tc-1",
            "name": "subagent",
            "content": "已启动子代理 thr-55",
            "timestamp": "2026-12-27 15:20:02",
        },
    ]
    s.set_messages(list(worker_snapshot), preserve_compaction=False)

    p = _delivery_payload()
    s.add_user_message(
        p["content"],
        _hook_event=p["_hook_event"],
        _delivery_id=p["_delivery_id"],
        _hook_injected=True,
        _subagent_mail=p["_subagent_mail"],
    )
    worker_after_reply = list(worker_snapshot) + [
        dict(p),
        {
            "role": "assistant",
            "content": "收到子代理回报，根因是它把 hook 消息都过滤了。",
            "timestamp": "2026-12-27 15:20:08",
        },
    ]
    merged = merge_worker_messages(worker_after_reply, list(s.messages))

    assert len([m for m in merged if m.get("_delivery_id") == "d-9001"]) == 1
    batches = group_messages_for_display(merged)
    roles_seq = ["mail" if m.get("_subagent_quote") else m["role"] for b in batches for m in b]
    assert roles_seq == ["user", "assistant", "tool", "mail", "assistant"], roles_seq
    assert len(get_user_round_ranges(merged)) == 1


def test_real_message_card_preserves_quote_order_across_live_stream(qapp, monkeypatch):
    from plugins.qt_frontend.widgets.message_card import MessageCard
    import plugins.qt_frontend.messages as desktop_messages
    from plugins.qt_frontend import ui_plugin_registry

    spec = importlib.util.spec_from_file_location(
        "mail_quote_e2e",
        ROOT / "plugins" / "system-subagent" / "ui" / "mail_quote.py",
    )
    mq = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mq)

    class R:
        def render_func(self, data, ctx):
            return mq.render_subagent_mail_quote(data, ctx)

    class FakeReg:
        def get_content_renderer(self, k):
            return R() if k == mq.CUSTOM_TYPE else None

        def get_ui_module(self, key):
            return None

    monkeypatch.setattr(ui_plugin_registry.UIPluginRegistry, "get_instance", classmethod(lambda cls: FakeReg()))

    card = MessageCard(parent=None, chat_host=None, role="assistant", show_footer=False)
    try:
        card.append_text("好的，我先让它查着。")
        meta = _delivery_payload()["_subagent_mail"]
        assert card.append_subagent_mail(meta, "d-real-1") is True
        assert card.append_subagent_mail(meta, "d-real-1") is False
        card.append_text("它回来了，根因是过滤条件一刀切。")

        types = ["mail" if b.get("custom_type") == "subagent_mail" else b.get("type") for b in card._content_data]
        assert types == ["text", "mail", "text"], types

        md = desktop_messages.content_to_markdown(card._content_data)
        assert "smp-quote" in md, f"custom renderer 产物未进入消息 markdown: {md[:300]}"
        assert "根因是 _is_hook_message 过滤" in md
        assert "它回来了，根因是过滤条件一刀切" in md
    finally:
        card.cleanup()
        card.deleteLater()


def test_history_render_after_switch_session_keeps_quote(qapp):
    """切走再切回走 render_batch_to_assistant_card：引用段精确在 tool 之后、后续正文之前。"""
    from plugins.qt_frontend.widgets import ui_helpers

    p = _delivery_payload()
    proj_batch = group_messages_for_display(
        [
            {"role": "user", "content": "问个问题"},
            {"role": "assistant", "content": "让它跑跑。"},
            {"role": "tool", "tool_call_id": "t1", "name": "subagent", "content": "ok"},
            p,
            {"role": "assistant", "content": "它答了：根因是过滤。"},
        ]
    )

    order = []

    class StubCard:
        _output_mode = type("M", (), {"uses_phases": False})()

        def append_text(self, text, **kw):
            order.append(("text", (text or "")[:8]))

        def append_reasoning(self, *a, **kw):
            pass

        def append_tool_result(self, **kw):
            order.append(("tool", kw.get("tool_name")))

        def append_history_blocks(self, blocks):
            for b in blocks:
                if b.get("custom_type") == "subagent_mail":
                    order.append(("mail", b.get("data", {}).get("body", "")[:8]))

        def update_context_activity(self, *a, **kw):
            pass

        def finish_streaming(self, **kw):
            pass

    stub = StubCard()
    for b in proj_batch:
        if b and b[0].get("role") == "assistant":
            ui_helpers.render_batch_to_assistant_card(stub, b, immediate_render=True)
    tags = [k for k, _ in order]
    assert "mail" in tags, order
    last_text = [i for i, x in enumerate(order) if x[0] == "text" and "它答了" in x[1]][0]
    mail_i = tags.index("mail")
    assert mail_i > tags.index("tool") and mail_i < last_text, order
