# -*- coding: utf-8 -*-
"""回归：client 复用不得让 401 自愈换的新凭据失效。

bearer 认证的 Authorization 头在 OpenAI client 构造时固化，
_build_auth_headers 只覆盖 bce 模式。若复用 client 而不比对 API_KEY，
401 自愈换 key 后仍拿旧 key 重试（修复前每轮重建 client 偶然掩盖了这点）。
"""
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _make_worker(qapp, api_key):
    from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker

    return OpenAIChatWorker(
        messages=[{"role": "user", "content": "hi"}],
        session_messages=[],
        llm_config={"API_URL": "https://api.deepseek.com", "API_KEY": api_key, "模型名称": "deepseek-chat"},
        tools=[],
    )


def test_client_reused_when_key_unchanged(qapp):
    """key 不变时复用同一 client（连接池不重建）。"""
    w = _make_worker(qapp, "KEY-A")
    try:
        c1 = w._get_http_client()
        c2 = w._get_http_client()
        assert c1 is c2
        assert c1.api_key == "KEY-A"
    finally:
        w._close_http_client()


def test_client_rebuilt_when_key_rotated(qapp):
    """401 自愈换 key 后必须重建 client，否则仍用旧凭据。"""
    w = _make_worker(qapp, "OLD-KEY")
    try:
        c1 = w._get_http_client()
        assert c1.api_key == "OLD-KEY"

        w.llm_config["API_KEY"] = "NEW-KEY"  # 模拟 auth_error_hook 换凭据
        c2 = w._get_http_client()

        assert c2 is not c1, "凭据变更后必须重建 client"
        assert c2.api_key == "NEW-KEY", "新请求必须用新凭据"
    finally:
        w._close_http_client()


def test_client_rebuilt_when_base_url_changed(qapp):
    """端点变更必须重建 client：base_url 在构造时固化，沿用会打旧地址。"""
    w = _make_worker(qapp, "SAME-KEY")
    try:
        c1 = w._get_http_client()
        w.llm_config["API_URL"] = "https://api.siliconflow.cn/v1"
        c2 = w._get_http_client()

        assert c2 is not c1, "端点变更后必须重建 client"
        assert "siliconflow" in str(c2.base_url)
    finally:
        w._close_http_client()


def test_two_workers_do_not_share_client(qapp):
    """每轮对话新建 worker，client 必须各自独立（不串端点/凭据）。"""
    wa = _make_worker(qapp, "KEY-A")
    wb = _make_worker(qapp, "KEY-B")
    try:
        ca, cb = wa._get_http_client(), wb._get_http_client()
        assert ca is not cb
        assert ca.api_key == "KEY-A" and cb.api_key == "KEY-B"
    finally:
        wa._close_http_client()
        wb._close_http_client()


def test_state_sync_does_not_drop_client(qapp):
    """状态清理不得把 client 清空（否则每轮工具迭代重建连接池）。"""
    w = _make_worker(qapp, "KEY-A")
    try:
        c1 = w._get_http_client()
        for _ in range(3):
            w._clear_pending_response_state()
            assert w._get_http_client() is c1
    finally:
        w._close_http_client()


def test_accumulated_tokens_survives_state_sync(qapp):
    """token 累计由 sink 在实例侧推进，不得被 state 回读清零。"""
    w = _make_worker(qapp, "KEY-A")
    try:
        w._accumulated_tokens = 12345
        w._clear_pending_response_state()
        assert w._accumulated_tokens == 12345
    finally:
        w._close_http_client()


def test_native_pool_is_bound_to_worker_credentials_and_protocol(qapp):
    import httpx

    w = _make_worker(qapp, "KEY-A")
    try:
        sdk = w._get_http_client()
        first = w._get_http_client(native=True)
        assert sdk.is_closed() and isinstance(first, httpx.Client)
        w._clear_pending_response_state()
        assert w._get_http_client(native=True) is first and not first.is_closed
        w.llm_config["API_KEY"] = "KEY-B"
        second = w._get_http_client(native=True)
        assert first.is_closed and not second.is_closed
        w.llm_config["API_URL"] = "https://example.invalid"
        third = w._get_http_client(native=True)
        assert second.is_closed and not third.is_closed
        other = w._get_http_client()
        assert third.is_closed and other.api_key == "KEY-B"
    finally:
        w._close_http_client()
    assert other.is_closed()


def test_native_pool_released_at_worker_shutdown(qapp):
    w = _make_worker(qapp, "KEY-A")
    pool = w._get_http_client(native=True)
    w._close_http_client()
    w._close_http_client()
    assert pool.is_closed and w._http_client is None
