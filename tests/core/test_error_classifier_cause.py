# -*- coding: utf-8 -*-
"""回归：分类器必须看 __cause__，否则连接类错误全归 unknown。"""
import ssl

import pytest
from openai import APIConnectionError

from plugins.conversation_engine.core.workers.error_handler.error_classifier import FailoverReason, get_error_classifier


def _classify(cause, **kwargs):
    try:
        raise APIConnectionError(request=None) from cause
    except APIConnectionError as e:
        return get_error_classifier().classify(e, **kwargs)


def test_ssl_cause_maps_to_timeout_not_unknown():
    """SSL 临时失败被包成 APIConnectionError 后仍应识别为 timeout（可重试不压缩）。"""
    result = _classify(ssl.SSLError("bad record mac"))
    assert result.reason == FailoverReason.timeout
    assert result.should_compress is False


def test_disconnect_cause_on_large_session_triggers_compression():
    """服务端断流 + 大会话 → context_overflow（压缩后重试），而不是 unknown。"""

    class _Disconnect(Exception):
        def __str__(self):
            return "Server disconnected without sending a response."

    result = _classify(_Disconnect(), approx_tokens=200000, context_length=128000, num_messages=80)
    assert result.reason == FailoverReason.context_overflow
    assert result.should_compress is True


def test_plain_connection_error_without_cause_still_classified():
    """无 cause 时行为不变：外层类型命中传输错误表。"""
    result = _classify(None)
    assert result.reason in (FailoverReason.unknown, FailoverReason.timeout)


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
