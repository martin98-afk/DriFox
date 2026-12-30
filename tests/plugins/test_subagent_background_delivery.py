# -*- coding: utf-8 -*-
"""并发会话：收件箱投递驱动覆盖后台会话（P0 回归）

背景：deliver_parent_events 只轮询窗口当前会话的收件箱；窗口切走后，原会话的
子代理 final 事件永久滞留（thread_store 存在时 _on_executor_finished 不走直投）。
"""
from __future__ import annotations

import importlib.util
import time
from pathlib import Path
from types import SimpleNamespace

_MANAGER_PATH = Path(__file__).resolve().parents[2] / "plugins" / "system-subagent" / "manager.py"
_spec = importlib.util.spec_from_file_location("test_bg_delivery_manager", _MANAGER_PATH)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
SubAgentManager = _mod.SubAgentManager


class _Store:
    def __init__(self, pending_sids):
        self._pending_sids = list(pending_sids)
        self.acked = []
        self.claimed = []

    def pending_session_ids(self):
        return list(self._pending_sids)

    def deliveries(self, sid):
        if sid != "sess-bg":
            return []
        return [
            {
                "event_id": "ev-bg",
                "kind": "final",
                "agent": "explore",
                "prompt": "后台任务",
                "thread_id": "th1",
                "turn_id": "tu1",
                "body": "结果正文",
                "terminal": "",
                "created_ts": int(time.time()),
            }
        ]

    def acknowledge(self, key):
        self.acked.append(key)

    def hold_live(self, key):
        pass

    def claim(self, key):
        self.claimed.append(key)
        return True

    def release(self, key):
        pass

    def extend_lease(self, key, **kw):
        pass


def _make_manager(store):
    mgr = SubAgentManager(agent_manager=None, tool_resources=None, get_llm_config=lambda: {})
    mgr._current_session = lambda: SimpleNamespace(session_id="sess-cur", messages=[])
    mgr._session_storage = lambda: {}
    mgr._engine_busy_getter = lambda sid="": False
    mgr.thread_store = store
    return mgr


def test_deliver_parent_events_covers_background_session():
    store = _Store(["sess-bg"])
    mgr = _make_manager(store)
    sent = []
    mgr.set_session_send(lambda text, **kw: (sent.append(kw), True)[1])
    mgr._preset_label = lambda agent_id: "E"

    mgr.deliver_parent_events()

    assert sent, "后台会话的收件箱事件必须被投递（不能只看窗口当前会话）"
    assert sent[0]["expected_session_id"] == "sess-bg"
    assert sent[0]["event_id"] == "ev-bg"
    assert store.acked == []


def test_store_without_pending_session_ids_falls_back_to_current_only():
    class _OldStore(_Store):
        def __init__(self):
            super().__init__([])
            self.calls = []

        def pending_session_ids(self):
            raise AttributeError("not supported")

        def deliveries(self, sid):
            self.calls.append(sid)
            return []

    store = _OldStore()
    mgr = _make_manager(store)
    mgr.deliver_parent_events()
    assert "sess-cur" in store.calls
