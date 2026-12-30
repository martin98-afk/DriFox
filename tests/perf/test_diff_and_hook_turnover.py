"""离线回放差异刷新、交错钩子重载、历史消息和草稿恢复，计时不设硬阈值。"""

import tracemalloc
from statistics import median
from timeit import repeat
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.perf


def _measure(name, run):
    run()
    elapsed = median(repeat(run, number=5, repeat=7)) / 5
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        start = tracemalloc.get_traced_memory()[0]
        run()
        if not tracing:
            print(name, "peak_bytes", tracemalloc.get_traced_memory()[1] - start)
    finally:
        if not tracing:
            tracemalloc.stop()
    print(name, "median_ms", round(elapsed * 1000, 4))


def test_diff_stats():
    from plugins.conversation_engine.core.conversation.activity_feed import tool_summary
    from plugins.qt_frontend.widgets.markdown_block_viewer import ToolCardWidget

    diff = "--- a/x\n+++ b/x\n" + "+新增文本\n-旧文本\n 上下文\n" * 10000
    args = ("", "", {}, {"diff": diff})
    texts = []
    label = SimpleNamespace(show=lambda: None, setText=texts.append)
    card = SimpleNamespace(_block={"diff": diff}, _diff_stats_label=label)
    assert tool_summary("tool_finished", "edit", args).endswith("+10000 −10000")
    _measure("activity", lambda: tool_summary("tool_finished", "edit", args))
    _measure("card", lambda: ToolCardWidget._update_diff_stats(card))
    assert "+10000" in texts[-1] and "-10000" in texts[-1]


def test_hook_turnover(monkeypatch):
    from plugins.conversation_engine.core.hooks.hook_manager import HookManager

    manager = HookManager.__new__(HookManager)
    monkeypatch.setattr(HookManager, "_shared_restore_snapshots", {})
    rules = [
        SimpleNamespace(skill_name="a" if i % 500 == 0 else "b", hooks=[SimpleNamespace(id=str(i))])
        for i in range(10000)
    ]
    mine = rules[::500]
    manager._hooks = {"event": rules}
    manager._skill_to_hooks = {}

    def reload_rules():
        manager._skill_to_hooks["a"] = []
        manager.unregister_skill_hooks("a")
        manager._hooks["event"].extend(mine)
        manager._restore_rule_order("a", HookManager._shared_restore_snapshots.pop("a"))

    _measure("hooks", reload_rules)
    assert manager._hooks["event"] == rules


def test_diff_refresh(qapp, qtbot):
    from plugins.qt_frontend.widgets.markdown_block_viewer import DiffViewWidget

    diff = "+新增文本\n-旧文本\n 上下文\n" * 1000
    view = DiffViewWidget(diff)
    qtbot.addWidget(view)
    view.setHtml = lambda _: pytest.fail("重复刷新不应重新排版")
    _measure("refresh", lambda: view.update_diff(diff))


def test_history_projection():
    from plugins.conversation_engine.core.conversation.message_content import (
        get_user_round_ranges,
        truncate_messages_at,
    )

    messages = [{"role": role, "content": "内容"} for _ in range(5000) for role in ("user", "assistant")]
    assert len(get_user_round_ranges(messages, consolidated=True)) == 5000
    assert truncate_messages_at(messages, 9999) == messages
    _measure("rounds", lambda: get_user_round_ranges(messages, consolidated=True))
    _measure("branch", lambda: truncate_messages_at(messages, 9999))


def test_draft_spans():
    from plugins.qt_frontend.widgets.bottom_input_area import _qt_spans

    raw = "x" * 500000 + "@abc " * 1000
    spans = [(i, i + 4, None) for i in range(500000, len(raw), 5)]
    assert list(_qt_spans(raw, spans)) == spans
    _measure("draft", lambda: list(_qt_spans(raw, spans)))
    mixed = ("界" * 16383 + "🦊") * 32 + "@助手"
    tail = [(len(mixed) - 3, len(mixed), None)]
    assert list(_qt_spans(mixed, tail)) == [(len(mixed) + 29, len(mixed) + 32, None)]
    _measure("mixed", lambda: list(_qt_spans(mixed, tail)))
