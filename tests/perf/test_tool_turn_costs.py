"""长回合的差异收集、时间线、工具目录开销。对照与当前实现读取同一份输入。"""

import copy
import hashlib
import json
import tracemalloc
from importlib import import_module
from statistics import median
from time import perf_counter
from types import SimpleNamespace

import pytest
from PyQt5.QtWidgets import QWidget

from plugins.conversation_engine.core.engines.ui.engine import _copy_tools, _tools_schema_hash
from plugins.qt_frontend.widgets.ui_helpers import build_node_preview_data, collect_tool_call_ids

pytestmark = pytest.mark.perf


def _elapsed(run):
    times = []
    for _ in range(6):
        start = perf_counter()
        run()
        times.append((perf_counter() - start) * 1000)
    return median(times[1:])


def _peak(run):
    tracemalloc.start()
    try:
        run()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_catalog_transfer():
    tools = [
        {
            "type": "function",
            "function": {
                "name": f"tool_{i}",
                "description": ("💡" if not i else "") + "测试 " * 45,
                "parameters": {
                    "type": "object",
                    "properties": {f"field_{j}": {"type": "string", "description": "info" * 10} for j in range(8)},
                },
            },
        }
        for i in range(2000)
    ]

    def complete():
        data = json.dumps(tools, sort_keys=True, ensure_ascii=False)
        return hashlib.md5(data.encode("utf-8")).hexdigest()[:8]

    assert complete() == _tools_schema_hash(tools)
    assert _copy_tools(tools) == tools
    if tracemalloc.is_tracing():
        pytest.skip("需要独立的 tracemalloc 峰值计数器")
    old, new = _peak(complete), _peak(lambda: _tools_schema_hash(tools))
    print(f"目录指纹峰值 {old / 1e6:.3f} → {new / 1e6:.3f} MB")
    print(f"目录深拷贝 {_elapsed(lambda: copy.deepcopy(tools)):.3f} → {_elapsed(lambda: _copy_tools(tools)):.3f} ms")
    assert new < old // 4


def test_replay_tool_ids_and_nodes():
    ids = [str(i) for i in range(4000)]
    messages: list[dict] = [
        m
        for key in ids
        for m in ({"role": "assistant", "tool_calls": [{"id": key}]}, {"role": "tool", "tool_call_id": key})
    ]
    nodes = [m for key in ids for m in ({"role": "user", "content": key}, {"role": "assistant"})]

    def linear_lookup():
        found = []
        for m in messages:
            key = m["tool_calls"][0]["id"] if m["role"] == "assistant" else m["tool_call_id"]
            if key not in found:
                found.append(key)
        return found

    def indexed():
        return collect_tool_call_ids(messages, 0, len(messages))

    assert indexed() == linear_lookup() == ids
    assert len(build_node_preview_data(nodes)) == len(ids)
    print(f"回放 ID 去重 {_elapsed(linear_lookup):.3f} → {_elapsed(indexed):.3f} ms")
    print(f"时间线 {_elapsed(lambda: build_node_preview_data(nodes)):.3f} ms")


def test_busy_change_collector(qtbot):
    controller = import_module("plugins.system-file-changes.ui.controller")
    host = QWidget()
    qtbot.addWidget(host)
    host.backend = SimpleNamespace(file_recorder=True)
    card = QWidget(host)
    keys = [str(i) for i in range(2000)]

    def previous():
        order, calls = {}, {}
        snapshot = ()
        for i, key in enumerate(keys):
            order[key] = i
            ids = list(order)
            ids.append(key)
            calls.update(dict.fromkeys(list(dict.fromkeys(ids))))
            snapshot = tuple(calls)
        return snapshot

    def current():
        ctl = controller.ChangesController()
        ctl.busy = True
        card._tool_call_order = {}
        for i, key in enumerate(keys):
            card._tool_call_order[key] = i
            ctl.on_card(dict(host=host, card=card, session_id="s", tool_call_id=key))
        assert len(ctl.pending) == 1
        snapshot = tuple(ctl.calls[card].ids)
        ctl.close()
        return snapshot

    assert previous() == current() == tuple(keys)
    print(f"变更收集排队 {_elapsed(previous):.3f} → {_elapsed(current):.3f} ms")
