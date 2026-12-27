# -*- coding: utf-8 -*-
"""ChatBackend.deliver_internal_message: _subagent_mail 贯穿测试（真实类方法执行）。"""
import threading
from queue import Queue
from types import SimpleNamespace

from plugins.conversation_engine.core.conversation.backend import ChatBackend
from plugins.conversation_engine.core.conversation.message_merge import merge_worker_messages


def _env_payload(body="进展正文", event_id="ev-b1"):
    return (
        body,
        "SubAgentMessage",
        body,
        dict(
            kind="report",
            label="explore",
            body=body,
            prompt="查找原因",
            thread_id="th1",
            turn_id="t1",
            event_id=event_id,
        ),
    )


class _Session:
    def __init__(self, sid):
        self.session_id = sid
        self.messages = []
        self.versions = 0
        self._ts = []

    def bump_messages_version(self):
        self.versions += 1

    def _update_timestamp(self):
        self._ts.append(1)

    def add_user_message(self, content, **kw):
        self.messages.append({"role": "user", "content": content, **kw})


def _mk_backend(busy=True):
    from unittest.mock import Mock

    # 持有一个 backend 实例，__new__ 不执行复杂初始化
    b = ChatBackend.__new__(ChatBackend)
    b._internal_delivery_lock = threading.RLock()
    b._internal_delivery_pending = set()
    b._hook_message_queue = Queue()
    b._ui_session_id = "s1"
    b._session_stub = _Session("s1")
    b._service = SimpleNamespace(publish=Mock())
    b._persist_internal_delivery = lambda sess: True  # 拦截（实例 lambda 非 descriptor）

    b._session_by_id = lambda sid: b._session_stub if sid == "s1" else None
    b._internal_delivery_is_busy = lambda sid: busy  # monkey assigned instance attrs
    return b, b._session_stub, b._hook_message_queue


def test_busy_deliver_prewrites_session_and_hook_queue_and_emits_once():
    b, sess, q = _mk_backend(busy=True)
    body, hk, _, envelope = _env_payload()
    full_text = f"子代理进展 [explore] prompt (thread_id=th1, turn_id=t1)\n{body}"

    assert b.deliver_internal_message(
        full_text, event_id="ev-b1", hook_event=hk, expected_session_id="s1", subagent_mail=envelope
    ) is True

    # 1) 预写入 session 恰好一条
    assert len(sess.messages) == 1
    assert sess.messages[0]["_subagent_mail"]["body"] == "进展正文"
    assert "_turn_id" not in sess.messages[0]  # 不占用户轮次

    # 2) hook queue 也有一条带信封给模型消费
    qitem = q.get_nowait()
    assert qitem["_delivery_id"] == "ev-b1"
    assert qitem["_subagent_mail"]["body"] == "进展正文"
    assert qitem["content"].endswith("进展正文")

    # 3) UI 实时的事件发出一次且带 session_id / 信封
    b._service.publish.assert_called_once()
    sid, event_type, event = b._service.publish.call_args.args
    assert (sid, event_type) == ("s1", "subagent_mail_delivered")
    assert event["payload"]["mail"]["body"] == "进展正文"
    assert event["payload"]["delivery_id"] == "ev-b1"


def test_deliver_duplicate_against_session_writes_only_once():
    b, sess, q = _mk_backend(busy=True)
    _, _, _, envelope = _env_payload()
    assert b.deliver_internal_message("正文", event_id="dup-1", hook_event="SubAgentMessage", expected_session_id="s1", subagent_mail=envelope)
    # 第二次投递同一个 event_id（从 inbox 超时重试并发进来）
    assert b.deliver_internal_message("正文", event_id="dup-1", hook_event="SubAgentMessage", expected_session_id="s1", subagent_mail=envelope)
    assert len(sess.messages) == 1
    # hook 队列里也只有第一条
    assert q.qsize() == 1
    b._service.publish.assert_called_once()


def test_idle_deliver_persists_and_envelope_survives_merge():
    b, sess, q = _mk_backend(busy=False)
    _, _, _, envelope = _env_payload(body="空闲正文", event_id="id-66")
    ok = b.deliver_internal_message("完整文本\n空闲正文", event_id="id-66", hook_event="SubAgentMessage", expected_session_id="s1", subagent_mail=envelope)
    assert ok is True
    assert len(sess.messages) == 1 and q.qsize() == 0
    assert sess.messages[0]["_subagent_mail"]["body"] == "空闲正文"
