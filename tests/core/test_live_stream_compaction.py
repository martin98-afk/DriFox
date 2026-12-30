"""会话流的内存收敛与跨代码代快照。"""

from plugins.conversation_engine.core.conversation.runtime import SessionStream


def test_stream_boundary_handoff_and_reuse():
    live = SessionStream()
    expected = {"text": "", "reasoning": ""}
    for i in range(520):
        key = "reasoning" if i % 2 else "text"
        text = f"片段{i}🦊"
        live.append(key, text)
        expected[key] += text
        if i in (251, 254, 255, 256, 511, 519):
            assert live.validate_live()
            before = live.dump_live()
            assert before == expected
            restored = SessionStream.restore_live(1, before)
            restored.append("text", "继续")
            assert restored.snapshot() == {**expected, "text": expected["text"] + "继续"}
            assert live.snapshot() == expected
    live.clear()
    assert live.snapshot() == {}
    live.append("reasoning", "")
    assert live.snapshot() == {"reasoning": ""}


def test_stream_keeps_large_fragments_separate():
    live = SessionStream()
    large = "a" * 100000
    live.append("text", large)
    for _ in range(127):
        live.append("text", "🦊")
    assert live._packed["text"][0] is large
    for _ in range(128):
        live.append("text", "中")
    assert live.snapshot()["text"] == large + "🦊" * 127 + "中" * 128
    live.clear()
    assert not live._packed
