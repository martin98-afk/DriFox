# -*- coding: utf-8 -*-
"""回归：阅读位置的消息 key 在流式增量更新下保持稳定。

后台运行中的会话在回前台时，流式 assistant 消息的内容与 ts_ms 持续变化；
key 若包含 ts_ms / 内容 hash 会失配 → 阅读位置不恢复。
"""

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


def test_key_stable_when_stream_content_and_ts_ms_change():
    key = OpenAIChatToolWindow._reading_message_key
    before = {"role": "assistant", "content": "第一段", "timestamp": "2026-12-22 10:00:00", "ts_ms": 1000}
    after = {"role": "assistant", "content": "第一段\n第二段", "timestamp": "2026-12-22 10:00:00", "ts_ms": 5000}
    assert key(before) == key(after)


def test_key_differs_for_different_messages():
    key = OpenAIChatToolWindow._reading_message_key
    a = {"role": "assistant", "content": "x", "timestamp": "2026-12-22 10:00:00"}
    b = {"role": "assistant", "content": "x", "timestamp": "2026-12-22 10:00:01"}
    c = {"role": "user", "content": "x", "timestamp": "2026-12-22 10:00:00"}
    assert key(a) != key(b)
    assert key(a) != key(c)


def test_key_falls_back_to_ts_ms_then_content_hash():
    key = OpenAIChatToolWindow._reading_message_key
    assert key({"role": "user", "content": "旧消息", "ts_ms": 1234}) == ("user", 1234)
    legacy = {"role": "user", "content": "老数据无时间戳"}
    assert key(legacy) == ("user", hash("老数据无时间戳"))
