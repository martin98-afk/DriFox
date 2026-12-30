"""文件变更的增量收集必须与按到达顺序完整合并一致。"""

import gc
from importlib import import_module
from types import SimpleNamespace
from weakref import ref

from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.ui_helpers import build_node_preview_data, collect_tool_call_ids

controller = import_module("plugins.system-file-changes.ui.controller")


def test_call_ids_keep_order_and_bounds():
    messages = [
        {"role": "tool", "tool_call_id": "outside"},
        {"role": "assistant", "tool_calls": [{"id": "b"}, None, {"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "a"},
        {"role": "tool", "tool_call_id": ["legacy"]},
        {"role": "tool", "tool_call_id": ["legacy"]},
        {"role": "tool", "tool_call_id": "c"},
    ]
    assert collect_tool_call_ids(messages, 1, 3) == ["b", "a"]
    assert collect_tool_call_ids(messages, 1, 99) == ["b", "a", ["legacy"], "c"]
    assert collect_tool_call_ids(messages, 3, 3) == []


def test_timeline_resolves_hook_filter_once_per_refresh(monkeypatch):
    from plugins.qt_frontend import dependencies

    class Messages:
        lookups = 0

        @property
        def is_hook_message(self):
            self.lookups += 1
            return lambda m: m.get("injected", False)

    service = Messages()
    monkeypatch.setattr(dependencies, "engine_messages", service)
    messages = [
        {"role": "user", "content": "first"},
        {"role": "user", "content": "hook", "injected": True},
        {"role": "assistant", "timestamp": "2026-01-03 02:56"},
        {"role": "user", "content": "last"},
    ]
    for expected in (1, 2):
        assert build_node_preview_data(messages, str, 3) == [("fir", "02:56"), ("las", "")]
        assert service.lookups == expected


def test_changes_snapshot_when_dispatched(qtbot, monkeypatch):
    host = QWidget()
    qtbot.addWidget(host)
    host.backend = SimpleNamespace(file_recorder=True)
    host._current_session_id_for_extras = lambda: "s"
    card = QWidget(host)
    card._tool_call_order = {"a": 0}
    card.remove_inline_panel = lambda *_: None
    jobs, received = [], []
    pool = SimpleNamespace(start=lambda work, priority: jobs.append(work))
    monkeypatch.setattr(controller, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))

    def collect(recorder, sid, ids):
        received.append((sid, ids))
        return []

    monkeypatch.setattr(controller, "collect_operations_for_round", collect)
    ctl = controller.ChangesController()

    def post(**fields):
        ctl.on_card({"host": host, "card": card, "session_id": "s", **fields})

    post(tool_call_id="a")
    card._tool_call_order.update({"b": 1, "c": 2})
    post(tool_call_id="c")
    post(tool_call_id="b")
    card._tool_call_order["d"] = 3
    post(tool_call_id="outside")
    card._tool_call_order = {"new": 0}
    post(messages=[{"role": "tool", "tool_call_id": "legacy"}])
    card._tool_call_order.clear()
    post(tool_call_id="a")
    assert len(ctl.pending) == len(jobs) == 1
    jobs.pop()()
    qtbot.waitUntil(lambda: len(jobs) == 1)
    jobs.pop()()
    qtbot.waitUntil(lambda: not ctl.busy)
    assert received == [("s", ("a",)), ("s", ("a", "b", "c", "d", "outside", "new", "legacy"))]
    ctl.close()
    post(tool_call_id="late")
    assert not ctl.calls and not ctl.pending and not jobs


def test_queued_call_history_does_not_keep_card_alive(qapp):
    host = QWidget()
    host.backend = SimpleNamespace(file_recorder=True)
    card = QWidget()
    card._tool_call_order = {"a": 0}
    weak = ref(card)
    ctl = controller.ChangesController()
    ctl.busy = True
    ctl.on_card(dict(host=host, card=card, session_id="s", tool_call_id="a"))
    assert len(ctl.calls) == 1
    del card
    gc.collect()
    assert weak() is None and not ctl.calls
    ctl.busy = False
    ctl._start_next()
    assert not ctl.pending
    ctl.close()
