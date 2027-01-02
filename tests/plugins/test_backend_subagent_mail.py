# -*- coding: utf-8 -*-
"""ChatBackend.deliver_internal_message: _subagent_mail 贯穿测试（真实类方法执行）。"""

import threading
from queue import Queue
from types import SimpleNamespace

import pytest

from plugins.session_backend.core.conversation.backend import ChatBackend
from plugins.session_backend.core.conversation.message_merge import merge_worker_messages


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

    assert (
        b.deliver_internal_message(
            full_text, event_id="ev-b1", hook_event=hk, expected_session_id="s1", subagent_mail=envelope
        )
        is True
    )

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


@pytest.mark.parametrize("busy", [False, True])
def test_outstanding_legacy_result_is_clean_before_wakeup_or_queue(busy):
    backend, session, queue = _mk_backend(busy=busy)
    raw = "<think>测试专用思考</think>\n\n检查通过"
    mail = dict(kind="final", label="build", body=raw, event_id="e1", turn_id="t1")
    assert backend.deliver_internal_message(
        f"子代理任务完成 [build] (id: t1)\n{raw}",
        event_id="e1",
        hook_event="SubAgentFinished",
        expected_session_id="s1",
        subagent_mail=mail,
    )
    for item in [*session.messages, *([queue.get_nowait()] if busy else [])]:
        assert item["_subagent_mail"]["body"] == "检查通过"
        assert item["content"] == "子代理任务完成 [build] (id: t1)\n检查通过"
    assert mail["body"] == raw
    assert backend._service.publish.call_args.args[2]["payload"]["mail"]["body"] == "检查通过"


def test_deliver_duplicate_against_session_writes_only_once():
    b, sess, q = _mk_backend(busy=True)
    _, _, _, envelope = _env_payload()
    assert b.deliver_internal_message(
        "正文", event_id="dup-1", hook_event="SubAgentMessage", expected_session_id="s1", subagent_mail=envelope
    )
    # 第二次投递同一个 event_id（从 inbox 超时重试并发进来）
    assert b.deliver_internal_message(
        "正文", event_id="dup-1", hook_event="SubAgentMessage", expected_session_id="s1", subagent_mail=envelope
    )
    assert len(sess.messages) == 1
    # hook 队列里也只有第一条
    assert q.qsize() == 1
    b._service.publish.assert_called_once()


def test_idle_deliver_persists_and_envelope_survives_merge():
    b, sess, q = _mk_backend(busy=False)
    _, _, _, envelope = _env_payload(body="空闲正文", event_id="id-66")
    ok = b.deliver_internal_message(
        "完整文本\n空闲正文",
        event_id="id-66",
        hook_event="SubAgentMessage",
        expected_session_id="s1",
        subagent_mail=envelope,
    )
    assert ok is True
    assert len(sess.messages) == 1 and q.qsize() == 0
    assert sess.messages[0]["_subagent_mail"]["body"] == "空闲正文"


def test_busy_mail_waits_for_model_boundary_even_if_session_is_reopened():
    from plugins.session_backend.core.conversation.message_content import group_messages_for_display

    b, sess, q = _mk_backend()
    body, hk, _, mail = _env_payload()
    previous = [{"role": "user", "content": "开始"}, {"role": "assistant", "content": "正在检查"}]
    sess.messages = list(previous)
    assert b.deliver_internal_message(body, event_id="e1", hook_event=hk, expected_session_id="s1", subagent_mail=mail)
    event = b._service.publish.call_args.args[2]["payload"]
    assert event["pending"]
    assert event["version"] == 1 and event["placement"] == "pending"
    assert sess.messages[-1]["_subagent_mail"]["pending"]
    assert not any(m.get("_subagent_quote") for batch in group_messages_for_display(sess.messages) for m in batch)
    consumed = q.get_nowait()
    assert not consumed["_subagent_mail"].get("pending")
    assert consumed["_subagent_mail"]["event_id"] == "e1"
    before = {"role": "assistant", "content": "请等待"}
    after = {"role": "assistant", "content": "已读"}
    merged = merge_worker_messages([*previous, before, consumed, after], sess.messages)
    batch = group_messages_for_display(merged)[-1]
    assert [m.get("_quote_delivery_id") or m["content"] for m in batch][-3:] == ["请等待", "e1", "已读"]


def _route_parent(monkeypatch, backend):
    from plugins.session_backend.capabilities import ui_core

    host = SimpleNamespace(backend=backend, _window_id="w")
    monkeypatch.setattr(ui_core, "_live_session", lambda *_: host)
    send = ui_core._session_control(host)["send"]
    body, hk, _, mail = _env_payload()
    return lambda: send(body, mode="queue", expected_session_id="s1", event_id="e1", hook_event=hk, subagent_mail=mail)


def test_idle_parent_wakeup_is_idempotent_and_retries_rejected_start(monkeypatch):
    from unittest.mock import Mock

    b, sess, q = _mk_backend(False)
    b.get_current_session = lambda sid: sess
    b.send_to_session = Mock(side_effect=[None, "r1"])
    deliver = _route_parent(monkeypatch, b)
    assert not deliver()
    assert not sess.messages or sess.messages[-1]["_subagent_mail"].get("pending")
    assert deliver()
    assert deliver()
    assert b.send_to_session.call_count == 2
    assert len(sess.messages) == 1 and sess.messages[0]["_subagent_mail"]["starts_reply"]
    assert not sess.messages[0]["_subagent_mail"].get("pending")
    assert q.empty()


def test_mail_between_worker_last_drain_and_release_starts_once(monkeypatch):
    from unittest.mock import Mock

    b, sess, q = _mk_backend()
    b.get_current_session = lambda sid: sess
    b.send_to_session = Mock(return_value="r1")
    deliver = _route_parent(monkeypatch, b)
    assert deliver()
    assert not q.empty() and b.send_to_session.call_count == 0
    # worker 最后一次排空在来信之前，随后带回了新的正文。
    sess.messages = merge_worker_messages([{"role": "assistant", "content": "第一条回复"}], sess.messages)
    b._internal_delivery_is_busy = lambda sid: False
    assert deliver() and deliver()
    assert b.send_to_session.call_count == 1
    assert q.empty() and q.unfinished_tasks == 0
    assert len(sess.messages) == 2 and sess.messages[-1]["_subagent_mail"]["starts_reply"]


def test_owner_can_resume_evicted_parent_without_taking_over_other_windows(monkeypatch):
    from unittest.mock import Mock

    b, sess, q = _mk_backend(False)
    b._session_by_id = lambda _: None
    b._owned_session_ids = {"s1"}
    b._session_runners = {}
    b.ensure_session_runner = Mock(return_value=SimpleNamespace(session=sess))
    b.get_current_session = lambda sid: sess
    b.send_to_session = Mock(return_value="r1")
    deliver = _route_parent(monkeypatch, b)
    assert deliver()
    assert sess.messages[0]["_delivery_id"] == "e1"
    assert b.send_to_session.call_count == 1
    b._service.runner_of = lambda _: SimpleNamespace(session=sess)
    assert not b.owns_session("s1")


def test_answer_receipt_replaces_only_its_quote_and_survives_old_worker_snapshot():
    from copy import deepcopy

    from plugins.session_backend.core.conversation.subagent_quote import public_delivery

    b, sess, _ = _mk_backend(False)
    body, hk, _, mail = _env_payload()
    for key in ("q1", "q2"):
        assert b.deliver_internal_message(
            body, expected_session_id="s1", event_id=key, hook_event=hk, subagent_mail={**mail, "kind": "question"}
        )
    old = deepcopy(sess.messages)
    b.mark_mail_answered("other", "q1")
    b.mark_mail_answered("s1", "q1")
    b.mark_mail_answered("s1", "q1")
    merged = merge_worker_messages(old, sess.messages)
    assert len(merged) == 2 and b._service.publish.call_count == 3
    assert not old[0]["_subagent_mail"].get("answered")
    assert public_delivery(merged[0])["mail"]["answered"]
    assert not public_delivery(merged[1])["mail"].get("answered")
    assert b._service.publish.call_args.args[1] == "subagent_mail_updated"


@pytest.mark.parametrize("reason", ["cancel", "policy", "quota"])
def test_idle_retry_respects_explicit_stop_until_next_send(monkeypatch, reason):
    from unittest.mock import Mock

    from plugins.runtime_bridge.contracts.loop_policy import LoopDecision
    from plugins.model_backend.inference.model_exchange import ModelExchange
    from plugins.foundation.infra.dispatch import Worker

    b, sess, q = _mk_backend()
    b.get_current_session = lambda sid: sess
    b.send_to_session = Mock(return_value="unexpected")
    deliver = _route_parent(monkeypatch, b)
    assert deliver()
    foreign = {"_delivery_id": "e2", "_delivery_session_id": "s2", "_subagent_mail": {"kind": "report"}}
    q.put(dict(foreign))
    from plugins.runtime_bridge.execution.rounds import RuntimeRounds

    class Probe(RuntimeRounds, ModelExchange):
        pass

    worker = Probe.__new__(Probe)
    Worker.__init__(worker)
    worker.tool_resources = SimpleNamespace(_backend=b)
    worker.session_id = "s1"
    worker._is_cancelled = reason == "cancel"
    worker._loop_round_count = 1
    worker.llm_config = {}
    worker._loop_policy_obj = SimpleNamespace(
        max_rounds=lambda _: 1 if reason == "quota" else None,
        should_continue=lambda _: LoopDecision.STOP,
    )
    assert not worker._drain_pending_hooks_before_exit(worker, [])
    b._internal_delivery_is_busy = lambda sid: False
    assert deliver() and deliver()
    b.send_to_session.assert_not_called()
    assert sess.messages[-1]["_subagent_mail"]["pending"]
    assert q.qsize() == 2

    # 下一次真实发送才读取，不把排队状态写进模型上下文。
    worker._is_cancelled = False
    worker._api_messages_cache = []
    worker._append_to_api_cache = Mock()
    messages = []
    worker._inject_pending_hook_messages(messages, include_team_mail=False)
    assert [m["_delivery_id"] for m in messages] == ["e1"]
    assert not messages[0]["_subagent_mail"].get("pending")
    assert not messages[0].get("_defer_until_send")
    assert q.get_nowait() == foreign
    q.task_done()
    assert q.unfinished_tasks == 0


def test_rejected_wakeup_cannot_leave_a_false_receipt_after_restart(monkeypatch):
    from copy import deepcopy
    from unittest.mock import Mock

    b, session, _ = _mk_backend(False)
    b.get_current_session = lambda _: session
    saved = []

    def store_once(current):
        if saved:
            return False  # 首次保存后磁盘不可用，即使回滚也无法再写。
        saved.extend(deepcopy(current.messages))
        return True

    b._persist_internal_delivery = store_once
    b.send_to_session = Mock(return_value=None)
    assert not _route_parent(monkeypatch, b)()
    assert len(saved) == 1 and saved[0]["_subagent_mail"]["pending"]

    # 只从已保存的数据启动。旧进程没有消费成功，主智能体仍应收到一次。
    restarted, restored, queue = _mk_backend(False)
    restored.messages = list(saved)
    restarted.get_current_session = lambda _: restored
    restarted.send_to_session = Mock(return_value="started")
    deliver = _route_parent(monkeypatch, restarted)
    assert deliver() and deliver()
    assert restarted.send_to_session.call_count == 1 and queue.empty()
    assert len(restored.messages) == 1 and not restored.messages[0]["_subagent_mail"].get("pending")
    assert saved[0]["_subagent_mail"]["pending"]


def test_busy_unwritten_placeholder_survives_until_worker_or_idle_handoff(monkeypatch):
    from unittest.mock import Mock

    b, session, queue = _mk_backend(True)
    b.get_current_session = lambda _: session
    b._persist_internal_delivery = lambda _: False
    b.send_to_session = Mock(return_value="started")
    deliver = _route_parent(monkeypatch, b)
    assert deliver() and queue.qsize() == 1
    assert len(session.messages) == 1 and session.messages[0]["_subagent_mail"]["pending"]
    assert not b.persist_mail_receipt("s1", "e1")
    b._internal_delivery_is_busy = lambda _: False
    b._persist_internal_delivery = Mock(return_value=True)
    assert not b.persist_mail_receipt("s1", "e1")
    assert deliver() and queue.empty()
    assert not b.persist_mail_receipt("s1", "other")
    assert not b.persist_mail_receipt("other", "e1")
    assert b.persist_mail_receipt("s1", "e1")
    assert b.send_to_session.call_count == 1 and len(session.messages) == 1


def test_receipt_io_error_after_accept_does_not_hide_delivery_or_send_again(monkeypatch):
    from unittest.mock import Mock

    b, session, _ = _mk_backend(False)
    b.get_current_session = lambda _: session
    b.send_to_session = Mock(return_value="started")
    b._persist_internal_delivery = Mock(side_effect=[True, OSError("写盘失败"), True])
    deliver = _route_parent(monkeypatch, b)
    assert deliver()
    assert b._service.publish.call_count == 1
    assert b.persist_mail_receipt("s1", "e1")
    assert b.send_to_session.call_count == 1 and len(session.messages) == 1


def test_only_successful_tool_call_receipt_can_retry_persistence():
    from unittest.mock import Mock

    b, session, _ = _mk_backend(False)
    b._persist_internal_delivery = Mock(return_value=True)
    session.messages = [
        {"role": "tool", "tool_call_id": "read", "success": True},
        {"role": "tool", "tool_call_id": "error", "success": False},
    ]
    assert not b.persist_mail_receipt("s1", "error")
    assert not b.persist_mail_receipt("s1", "nonexistent")
    assert b.persist_mail_receipt("s1", "read")
    b._persist_internal_delivery.assert_called_once_with(session)


def _deliver_batch(backend, keys):
    def entry(key):
        text = f"问题 {key}"
        return dict(text=text, event_id=key, hook_event="SubAgentMessage",
                    subagent_mail=dict(kind="question", body=text, event_id=key))

    return backend.deliver_internal_message(
        **entry(keys[0]), expected_session_id="s1", reply_options={},
        subagent_batch=[entry(key) for key in keys[1:]],
    )


def test_idle_burst_opens_one_reply_and_retries_only_unread_mail():
    from copy import deepcopy
    from unittest.mock import Mock

    from plugins.session_backend.core.conversation.message_content import group_messages_for_display

    b, session, queue = _mk_backend(False)
    snapshots = []
    b._persist_internal_delivery = lambda s: snapshots.append(deepcopy(s.messages)) or True
    b.send_to_session = Mock(side_effect=[None, "r1", "r2"])
    keys = [f"q{i}" for i in range(10)]
    assert not _deliver_batch(b, keys)
    assert all(m["_subagent_mail"]["pending"] for m in session.messages)
    assert not b._service.publish.called
    snapshots.clear()
    assert _deliver_batch(b, keys)
    assert len(snapshots) == 2
    assert all(m["_subagent_mail"]["pending"] for m in snapshots[0])
    assert not any(m["_subagent_mail"].get("pending") for m in snapshots[1])
    assert b.send_to_session.call_count == 2 and b.send_to_session.call_args.kwargs["_delivery_id"] == keys[0]
    assert b._service.publish.call_count == 10 and queue.empty()
    batches = group_messages_for_display([*session.messages, {"role": "assistant", "content": "答复"}])
    assert len(batches) == 1
    assert [m["_quote_delivery_id"] for m in batches[0][:-1]] == keys
    assert _deliver_batch(b, [*keys, "new"])
    assert b.send_to_session.call_args.kwargs["_delivery_id"] == "new"
    assert session.messages[-1]["_subagent_mail"]["starts_reply"]
    assert len(session.messages) == 11


def test_busy_burst_prewrites_once_and_leaves_stopped_mail_queued():
    from unittest.mock import Mock

    b, session, queue = _mk_backend(True)
    b._persist_internal_delivery = Mock(return_value=True)
    b.send_to_session = Mock(return_value="started")
    keys = ["first", "stopped", "last"]
    assert _deliver_batch(b, keys) and _deliver_batch(b, keys)
    b._persist_internal_delivery.assert_called_once()
    b.send_to_session.assert_not_called()
    assert [m["_delivery_id"] for m in queue.queue] == keys
    queue.queue[1]["_defer_until_send"] = True
    b._internal_delivery_is_busy = lambda sid: False
    assert _deliver_batch(b, keys)
    assert queue.qsize() == queue.unfinished_tasks == 1
    assert queue.queue[0]["_delivery_id"] == "stopped"
    assert session.messages[0]["_subagent_mail"]["pending"]
    assert [m["_delivery_id"] for m in session.messages[1:]] == ["first", "last"]
    b.send_to_session.assert_called_once()


def test_burst_invalid_or_failed_prewrite_never_starts_parent():
    from unittest.mock import Mock

    b, session, _ = _mk_backend(False)
    b.send_to_session = Mock(return_value="unexpected")
    assert not _deliver_batch(b, ["q", "q"])
    b._persist_internal_delivery = lambda s: False
    assert not _deliver_batch(b, ["q", "r"])
    assert not session.messages
    b.send_to_session.assert_not_called()
