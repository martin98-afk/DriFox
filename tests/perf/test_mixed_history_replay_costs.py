"""每次新建一张助手卡，测量从历史消息恢复到可供首次挂载的同步开销。"""

from statistics import median
from time import perf_counter_ns, thread_time_ns

import pytest

from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.ui_helpers import render_batch_to_assistant_card


def _tool_chain(count, mode):
    batch = []
    for i in range(count):
        content = f"检查文件 {i}"
        batch.append(
            {
                "role": "assistant",
                "content": [{"type": "text", "text": content}] if mode == "structured" else content,
                "reasoning_content": f"思考 {i}",
                "_output_phase": "process",
            }
        )
        batch.append(
            {
                "role": "tool",
                "name": "read",
                "arguments": {"path": "src/example.py"},
                "content": f"第{i}个结果" + "abcde\n" * 60,
                "tool_call_id": str(i),
            }
        )
        if mode == "mail" and i % 5 == 4:
            # 与会话展示层投影一致，每五次工具调用收到一条子代理进展。
            batch.append(
                {
                    "role": "assistant",
                    "_subagent_quote": True,
                    "_quote_meta": {"body": f"第{i // 5 + 1}组完成", "event_id": f"mail-{i}"},
                }
            )
    batch.append({"role": "assistant", "content": "完成", "_output_phase": "final"})
    return batch


@pytest.mark.perf
@pytest.mark.parametrize(("mode", "count"), [("plain", 240), ("structured", 240), ("mail", 250)])
def test_mixed_history_replay(qapp, qtbot, mode, count):
    batch = _tool_chain(count, mode)
    blocks = 3 * count + 1 + (count // 5 if mode == "mail" else 0)
    wall, cpu = [], []
    for _ in range(12):
        card = MessageCard(role="assistant")
        qtbot.addWidget(card)
        qapp.processEvents()
        start = perf_counter_ns()
        thread_start = thread_time_ns()
        render_batch_to_assistant_card(card, batch, immediate_render=False)
        cpu.append((thread_time_ns() - thread_start) / 1e6)
        wall.append((perf_counter_ns() - start) / 1e6)
        assert card.viewer is None and card._pending_content is card._content_data
        assert len(card._content_data) == blocks and card._content_data[-1]["text"] == "完成"
        assert len(card._finished_streaming_ids) == count
        card.close()
    print(f"{count} 组混合历史 {mode} 同步耗时中位 {median(wall[1:]):.3f} ms 主线程 CPU 中位 {median(cpu[1:]):.3f} ms")
