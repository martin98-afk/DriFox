"""长工具链历史只处理追加部分，首屏仍交付完整的卡片。"""

from copy import deepcopy

from PyQt5.QtWidgets import QLabel

from plugins.qt_frontend.contracts import tool_result_view
from plugins.qt_frontend.contracts.message_layout import OutputMode
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.ui_helpers import render_batch_to_assistant_card


def test_lazy_mixed_history_prepares_each_result_once(qtbot, monkeypatch):
    frames = []

    class View(QLabel):
        def render_message(self, snapshot):
            frames.append(snapshot)

    card = MessageCard(role="assistant")
    qtbot.addWidget(card)
    card._output_mode = OutputMode("test", "测试", "", view_factory=View)
    monkeypatch.setattr(card, "_is_effectively_visible", lambda: True)
    calls = []
    prepare = tool_result_view.prepare_result_view

    def track(block, host):
        if block.get("type") == "tool_result":
            calls.append(block["tool_call_id"])
        prepare(block, host)

    monkeypatch.setattr(tool_result_view, "prepare_result_view", track)
    batch = []
    for i in range(12):
        batch.extend(
            [
                {
                    "role": "assistant",
                    "reasoning_content": f"分析 {i}",
                    "content": [{"type": "text", "text": f"说明 {i}"}],
                    "_output_phase": "process",
                },
                {"role": "tool", "name": "read", "tool_call_id": str(i), "content": f"结果 {i}"},
            ]
        )
    batch.append(
        {
            "role": "assistant",
            "content": [
                {"type": "tool_result", "name": "read", "tool_call_id": "last", "result": "补充"},
                {"type": "text", "text": "结论", "_pend": ["不应导入"]},
            ],
            "_output_phase": "final",
        }
    )
    original = deepcopy(batch)
    render_batch_to_assistant_card(card, batch, immediate_render=False)
    assert batch == original
    assert card.viewer is None and card._pending_content is card._content_data
    card.ensure_rendered()
    assert frames[-1]["history"] and not frames[-1]["streaming"]
    blocks = frames[-1]["blocks"]
    assert [b["type"] for b in blocks] == ["reasoning", "text", "tool_result"] * 12 + ["tool_result", "text"]
    assert [b["content"] for b in blocks[::3][:12]] == [f"分析 {i}" for i in range(12)]
    assert blocks[-1]["phase"] == "final" and blocks[-1]["text"] == "结论"
    assert calls == [str(i) for i in range(12)] + ["last"]


def test_lazy_reasoning_only_reaches_first_mount(qtbot, monkeypatch):
    frames = []

    class View(QLabel):
        def render_message(self, snapshot):
            frames.append(snapshot)

    card = MessageCard(role="assistant")
    qtbot.addWidget(card)
    card._output_mode = OutputMode("test", "测试", "", view_factory=View)
    monkeypatch.setattr(card, "_is_effectively_visible", lambda: True)
    render_batch_to_assistant_card(
        card, [{"role": "assistant", "reasoning_content": "检查过程", "content": ""}], immediate_render=False
    )
    card.ensure_rendered()
    assert frames[-1]["history"] and not frames[-1]["streaming"]
    reasoning = [b for b in frames[-1]["blocks"] if b["type"] == "reasoning"]
    assert reasoning and reasoning[0]["content"] == "检查过程"


def test_lazy_plain_history_avoids_rescanning_earlier_blocks(qtbot):
    card = MessageCard(role="assistant")
    qtbot.addWidget(card)
    visits = 0

    class Blocks(list):
        def __iter__(self):
            nonlocal visits
            for block in super().__iter__():
                visits += 1
                yield block

    card._content_data = Blocks()
    batch = [
        {"role": "assistant", "reasoning_content": str(i), "content": f"内容 {i}", "_output_phase": "process"}
        for i in range(80)
    ]
    batch.extend(
        [
            {"role": "assistant", "content": "继续", "_output_phase": "process"},
            {"role": "assistant", "content": "总结", "_output_phase": "final"},
        ]
    )
    render_batch_to_assistant_card(card, batch, immediate_render=False)
    assert card._content_data[-2]["text"] == "内容 79继续"
    assert card._content_data[-1]["text"] == "总结"
    assert visits <= 2 * len(card._content_data)
