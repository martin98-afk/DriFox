# -*- coding: utf-8 -*-
"""子代理 inbox 投递携带 _subagent_mail 信封、并打通队列实时通知的测试。"""
import importlib.util
from pathlib import Path
from queue import Queue

ROOT = Path(__file__).resolve().parents[2]
SUBAGENT_DIR = ROOT / "plugins" / "system-subagent"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_build_mail_envelope_helper_for_report_and_question():
    mgr = _load("manager_for_envelope", SUBAGENT_DIR / "manager.py")
    rec = {
        "event_id": "evt-123",
        "kind": "report",
        "body": "进展正文",
        "agent": "explore",
        "prompt": "排查投递",
        "thread_id": "thr-9",
        "turn_id": "t-9",
        "terminal": "",
    }
    env, text, hook_event = mgr.build_subagent_inbox_delivery(rec, label="代码探索")
    assert hook_event == "SubAgentMessage"
    assert env["kind"] == "report"
    assert env["body"] == "进展正文"
    assert env["label"] == "代码探索"
    assert env["thread_id"] == "thr-9"
    assert env["event_id"] == "evt-123"
    assert "进展正文" in text and "SubAgentMessage" not in text

    rec_q = dict(rec, kind="question", body="要不要改?", label="explore")
    env_q, text_q, hk_q = mgr.build_subagent_inbox_delivery(rec_q, label="explore")
    assert env_q["kind"] == "question"
    assert hk_q == "SubAgentMessage"
    assert "subagent_thread" in text_q  # 给模型看的回答指引保留


def test_inject_subagent_result_attaches_final_envelope():
    mod = _load("tools_for_env", SUBAGENT_DIR / "tools/subagent_tools.py")
    captured = {}

    def fake_send(text, **kwargs):
        captured["text"] = text
        captured["kwargs"] = kwargs
        return True

    ok = mod._inject_subagent_result(
        fake_send,
        task_id="task-final-1",
        result="全部完成",
        success=True,
        agent_name="代码探索",
        task_description="修复空指针",
        mode="queue",
    )
    assert ok is True
    env = captured["kwargs"].get("subagent_mail")
    assert isinstance(env, dict), captured["kwargs"]
    assert env["kind"] == "final"
    assert env["body"] == "全部完成"
    assert env["label"] == "代码探索"


def test_session_control_send_passes_subagent_mail_into_backend_delivery(monkeypatch):
    from plugins.conversation_engine.capabilities import ui_core
    from plugins.conversation_engine.core.conversation.backend import ChatBackend

    captured = {}

    class FakeBackend:
        deliver_internal_message = ChatBackend.deliver_internal_message
        _internal_delivery_is_busy = lambda self, sid: True  # 流式忙态，只进 hook 队列
        _hook_message_queue = None

        def __init__(self):
            self._hook_message_queue = Queue()

        def get_current_session(self, sid):
            return None

    # 直接测 backend.deliver_internal_message 存储 _subagent_mail 的信封能力（含流式写 hook queue）
    b_self = type("BackendState", (), {})()
    b_self._internal_delivery_lock = __import__("threading").Lock()
    b_self._internal_delivery_pending = set()
    b_self._hook_message_queue = Queue()
    b_self._ui_session_id = "sid-1"
    b_self._persist_internal_delivery = lambda s: True
    b_self._internal_delivery_is_busy = lambda sid: True

    class FakeSession:
        session_id = "sid-1"
        messages = []

        def add_user_message(self, text, **kw):
            kw2 = dict(kw, _subagent_mail=kw.get("_subagent_mail"))
            m = {"role": "user", "content": text, **{k.lstrip("_"): v for k, v in kw.items()}}
            self.messages.append(dict({"content": text}, **kw))

    import threading

    b_self._internal_delivery_lock = threading.Lock()

    sess = FakeSession()

    class FakeSelf:
        _internal_delivery_lock = threading.Lock()
        _internal_delivery_pending = set()
        _hook_message_queue = Queue()

        def _session_by_id(self, sid):
            return sess

        def _internal_delivery_is_busy(self, sid):
            return True

        def _persist_internal_delivery(self, s):
            return True

    ok = ChatBackend.deliver_internal_message(
        FakeSelf(),
        "子代理进展正文",
        event_id="ev-77",
        hook_event="SubAgentMessage",
        expected_session_id="sid-1",
        subagent_mail={"kind": "report", "body": "子代理进展正文", "label": "explore"},
    )
    assert ok is True
    q_item = FakeSelf._hook_message_queue.get_nowait()
    assert q_item["_subagent_mail"]["body"] == "子代理进展正文"
    assert q_item["_delivery_id"] == "ev-77"
