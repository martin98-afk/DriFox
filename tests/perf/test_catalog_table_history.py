"""实测能力检索、Qt 原生表格更新和会话用量回填。仅比较本机中位数。"""

from statistics import median
from time import perf_counter_ns

import pytest

from tests.core.test_storage_engine_fast_paths import history as history

pytestmark = pytest.mark.perf


def _measure(label, action):
    times = []
    for index in range(13):
        start = perf_counter_ns()
        action(index)
        times.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} median_ms={median(times[2:]):.3f}")


def test_plugin_contract_lookups():
    from drifox_zero.capabilities.metadata import search

    queries = ["工具", "read", "session", "历史消息", "ui", "主题", "文件", "settings"]
    expected = [search(q) for q in queries]
    assert any(expected)
    _measure("8 searches", lambda _: [search(q) for q in queries])
    assert [search(q) for q in queries] == expected


def test_native_table_append(qapp, qtbot):
    from PyQt5.QtCore import QCoreApplication, QEvent
    from plugins.qt_frontend.widgets.markdown_block_viewer import TableBlockWidget

    header = ["参数", "默认值", "说明"]
    rows = [[f"选项 {i}", str(i), f"<b>第 {i} 行</b> 🦊"] for i in range(110)]
    table = TableBlockWidget(header, rows[:96])
    qtbot.addWidget(table)
    table.resize(660, table.sizeHint().height())
    table.show()
    qapp.processEvents()

    def append(i):
        table.update_content({"header": header, "rows": rows[: 97 + i]})
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
        assert table._grid.count() == (98 + i) * 3

    _measure("Qt table append including layout", append)


def test_usage_backfill(history):
    import tracemalloc

    from plugins.session_storage.utils import token_usage_stats as stats
    from tests.core.test_storage_engine_fast_paths import put

    engine = history._session_store
    db = engine.store._db
    messages = [
        {
            "role": "assistant",
            "model_name": f"model-{i % 3}",
            "timestamp": "2026-12-01 01:23:45",
            "content": str(i),
            "reasoning_content": "示例步骤" * 16384,
            "token_usage": {"input": 100 + i, "output": i},
        }
        for i in range(128)
    ]

    def compare(label, source):
        put(history, "stats", source)
        expected = stats._contribution(source)

        def full(_):
            assert stats._contribution(engine.get_full_session("stats")["messages"]) == expected

        def projected(_):
            assert stats._read_contribution(db, engine, "stats") == expected

        for kind, action in (("full", full), ("projected", projected)):
            _measure(f"{label} {kind}", action)
            tracemalloc.start()
            try:
                action(0)
                peak_mib = tracemalloc.get_traced_memory()[1] / 1024**2
                print(f"{label} {kind} peak_mib={peak_mib:.3f}")
            finally:
                tracemalloc.stop()

    compare("128 messages", messages)
    # 只有少量不同的长工具输出时，统计仍按实际出现次数累计。
    tools = [{"role": "tool", "content": f"{i}" + "输出" * 8192} for i in range(32)]
    compare("1088 mixed messages", [messages[0], *tools, messages[1]] * 32)
