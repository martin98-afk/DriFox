"""真实运行时端口的增量展示、断流补齐与重试。"""

from types import SimpleNamespace

import pytest

from plugins.session_backend.core.conversation.projection import current_round
from tests.runtime_probe import runtime_port


@pytest.fixture
def port():
    connection = runtime_port([], [], {}, agent_runtime=SimpleNamespace(id="preview"))
    connection._session_events = SimpleNamespace(turn_id="turn", review=None)
    connection._runtime_audit = lambda: None
    return connection


def test_switch_session_recovers_streamed_reasoning_and_text(port):
    port._emit({"type": "reasoning", "text": "已展示的思考"})
    (message,) = current_round(port)
    assert message["reasoning_content"] == "已展示的思考"
    port._emit({"type": "delta", "text": "正文"})
    (message,) = current_round(port)
    assert message["reasoning_content"] == "已展示的思考"
    assert message["content"] == "正文"
    # 强制中断只保存正文，不把思考混入答复。
    assert port.get_interrupted_messages() == [{"role": "assistant", "content": "正文"}]


@pytest.mark.parametrize(("kind", "text"), [("delta", ""), ("reasoning", ""), ("partial", "已显示"), ("partial", "已")])
def test_retry_preserves_last_visible_output_until_replacement(port, kind, text):
    phases = []
    port.output_phase_finished.connect(phases.append, mode="direct")
    port._emit({"type": "reasoning", "text": "原思考"})
    port._emit({"type": "delta", "text": "已显示"})
    port._mark_retry()
    port._emit({"type": kind, "text": text})
    assert not phases
    assert port.get_interrupted_messages()[-1]["content"] == "已显示"
    port._emit({"type": "delta", "text": "重试成功"})
    assert phases == ["retry"]
    assert port.context_preview()[1] == {"role": "assistant", "content": "重试成功", "reasoning_content": ""}


def test_stream_snapshot_and_unsent_tail_are_exactly_once(port):
    received = []
    port.content_received.connect(received.append, mode="direct")
    chunks = ["行\r\n", "🐾", "\x00A"] * 1024
    for part in chunks:
        port._emit({"type": "delta", "text": part})
    snapshot = port.context_preview()[1]
    full = "".join(chunks) + "尾段"
    port._emit({"type": "partial", "text": full})
    port._emit({"type": "partial", "text": full})
    port._emit({"type": "partial", "text": full[:8]})
    assert snapshot["content"] == "".join(chunks)
    assert port.get_interrupted_messages()[-1]["content"] == full
    port._emit({"type": "assistant"})
    assert received == [*chunks, "尾段"]
    (message,), preview = port.context_preview()
    assert message["content"] == full
    assert preview is None
