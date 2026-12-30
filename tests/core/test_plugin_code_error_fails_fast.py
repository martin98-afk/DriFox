# -*- coding: utf-8 -*-
"""G3 回归：插件编程错误快速失败（不再与网络错误混入重试/文案链路）。

背景：
- transport/sink 插件抛 NameError/AttributeError/TypeError 等是插件代码 bug，
  重试永远不会自愈（每次同炸）。
- 修复前：编程错误落入通用「未知异常」路径，用户只看到裸 traceback（请求失败!），
  与网络故障无法区分。
- 修复后：_make_api_call 识别编程错误立即终止重试（不进 15 次退避），
  _handle_error 归因文案明确指向协议插件代码。
"""

import httpx
import pytest

from plugins.conversation_engine.core.workers.model_exchange import ModelExchange
from tests.core.protocol_test_helpers import FakeChatTransport, FakeStreamSink


class _SignalStub:
    def __init__(self):
        self.emitted = []

    def emit(self, *args, **kwargs):
        self.emitted.append(args)


class _FakeClient:
    """按预设异常序列抛错，之后成功；记录 create 调用次数。"""

    def __init__(self, errors):
        self._errors = list(errors)
        self.calls = 0

    @property
    def chat(self):
        return self

    @property
    def completions(self):
        return self

    def create(self, **kwargs):
        self.calls += 1
        if self._errors:
            raise self._errors.pop(0)
        return "ok"


def _make_worker(fake_client, monkeypatch):
    """初始化真实 worker，直接注入假传输器，避免插件加载顺序触发真实请求。"""
    from types import SimpleNamespace

    cfg = {"API_KEY": "k", "API_URL": "https://api.example/v1", "模型名称": "gpt-4o"}
    worker = ModelExchange(messages=[], session_messages=[], llm_config=cfg)
    worker.retry_resolved = _SignalStub()
    worker.retry_status = _SignalStub()
    worker._http_client = None
    fake_transport = FakeChatTransport(fake_client)
    worker._chat_transport = fake_transport

    # 未指定的协议标记按关闭处理。
    class _FlagsStub:
        extra = {"transport": fake_transport}
        serializer_id = "openai"

        def __getattr__(self, name):
            return None

    monkeypatch.setattr(worker, "_adapter_flags", lambda: _FlagsStub())
    # 序列化入口直通：messages 已是 API 形状（测试不验证序列化），绕开真 serializer
    monkeypatch.setattr(
        worker,
        "_serialize_for_api",
        lambda messages, supports_vision=True: SimpleNamespace(messages=list(messages)),
    )
    monkeypatch.setattr(
        worker,
        "_get_stream_sink",
        lambda transport=None: FakeStreamSink(result=(True, True)),
    )
    # 加速：任何退避等待不真睡
    monkeypatch.setattr("plugins.conversation_engine.core.workers.model_exchange.time.sleep", lambda s: None)
    return worker, fake_transport


def test_plugin_code_error_fails_fast_no_retry(monkeypatch):
    """NameError（插件代码 bug）→ 立即抛出，create 仅调用 1 次、零重试信号。"""
    client = _FakeClient([NameError("name 'top_level' is not defined")])
    worker, _ = _make_worker(client, monkeypatch)
    with pytest.raises(NameError):
        worker._make_api_call([{"role": "user", "content": "hi"}])
    assert client.calls == 1, f"编程错误应快速失败（调用 1 次），实际 {client.calls} 次"
    assert worker.retry_status.emitted == [], "编程错误不应产生任何重试状态信号"


def test_plugin_code_error_types_all_fail_fast(monkeypatch):
    """编程错误闭集逐一验证：AttributeError/TypeError/KeyError/ImportError 同样快速失败。"""
    for err in (
        AttributeError("x"),
        TypeError("x"),
        KeyError("x"),
        ImportError("x"),
        NotImplementedError("x"),
    ):
        client = _FakeClient([err])
        worker, _ = _make_worker(client, monkeypatch)
        with pytest.raises(type(err)):
            worker._make_api_call([{"role": "user", "content": "hi"}])
        assert client.calls == 1, f"{type(err).__name__} 应快速失败"


def test_network_error_still_retries_regression(monkeypatch):
    """回归锚：网络类错误（httpx.ConnectError ⊂ NetworkError）仍走既有重试并成功。

    说明：说明书原文用内置 ConnectionError 做锚，但 worker 的重试判定基于
    httpx/httpcore 异常体系（内置 ConnectionError 不在其中，本就不重试），
    故用 httpx.ConnectError 才是「网络错误仍重试」语义的真实锚点。
    """
    client = _FakeClient([httpx.ConnectError("connection refused")])
    worker, _ = _make_worker(client, monkeypatch)
    result = worker._make_api_call([{"role": "user", "content": "hi"}])
    assert client.calls == 2, "网络错误应重试 1 次后成功"
    assert result == (True, True)
    assert worker.retry_status.emitted and worker.retry_status.emitted[0][0] == "ConnectionError"


# ── [T16-B1] openai 异常类惰性加载：except 合并后的语义等价性锚 ──


def _make_bad_request(message: str) -> "BadRequestError":
    """构造带 httpx response 的 BadRequestError（openai v1 APIStatusError 签名）。"""
    from openai import BadRequestError

    return BadRequestError(
        message,
        response=httpx.Response(400, request=httpx.Request("POST", "https://api.example/v1/chat/completions")),
        body=None,
    )


def test_bad_request_2013_auto_fix(monkeypatch):
    """2013 tool result 顺序错误 → _fix_tool_result_order 被调一次并重试成功。

    守卫迁移（原 except BadRequestError 独立子句 → except Exception 内
    isinstance 守卫）后语义锚：修复命中即 continue 重试，行为不变。
    """
    client = _FakeClient([_make_bad_request("Error code: 400 - {'code': '2013', 'message': 'tool call result does not follow tool call'}")])
    worker, _ = _make_worker(client, monkeypatch)

    fixed_called = {"n": 0}

    def _fake_fix(api_messages):
        fixed_called["n"] += 1
        return list(api_messages), True

    monkeypatch.setattr(worker, "_fix_tool_result_order", _fake_fix)

    result = worker._make_api_call([{"role": "user", "content": "hi"}])
    assert fixed_called["n"] == 1, "2013 修复函数应被恰好调用一次"
    assert result == (True, True)
    assert client.calls == 2, "2013 修复后应立即重试（共 2 次调用）"


def test_bad_request_other_still_raises(monkeypatch):
    """非 2013 BadRequestError：不可修复 → 块尾保持原 raise，不进重试循环。"""
    client = _FakeClient([_make_bad_request("Error code: 400 - invalid api key format")])
    worker, _ = _make_worker(client, monkeypatch)
    with pytest.raises(Exception) as ei:
        worker._make_api_call([{"role": "user", "content": "hi"}])
    assert client.calls == 1, "非 2013 BadRequestError 不应触发修复重试"
    assert not isinstance(ei.value, (httpx.HTTPError,)), "应原样抛出 BadRequestError 本体"


def test_handle_error_uses_lazy_registry(monkeypatch):
    """_handle_error 经 _get_openai_errors() 字典完成异常分派（惰性加载一致性）。"""
    worker, _ = _make_worker(_FakeClient([]), monkeypatch)
    worker.error_occurred = _SignalStub()
    worker._emit_with_callback = lambda _name, signal, msg: signal.emit(msg)

    worker._handle_error(_make_bad_request("Error code: 400 - invalid api key"))
    assert worker.error_occurred.emitted, "BadRequestError 文案应经字典分派发出"


def test_sdk_initialization_failure_still_notifies_session(monkeypatch):
    """SDK 连异常类也无法导入时，独立会话必须收到一次结束通知。"""
    from plugins.conversation_engine.core.workers import model_exchange

    def broken_sdk():
        raise ValueError("private diagnostic")

    worker, _ = _make_worker(_FakeClient([]), monkeypatch)
    monkeypatch.setattr(model_exchange, "_get_openai_errors", broken_sdk)
    notices = []
    worker._emit_with_callback = lambda name, signal, message: notices.append((name, message))
    worker._handle_error(ValueError("private diagnostic"))
    assert len(notices) == 1
    name, message = notices[0]
    assert name == "error_occurred"
    assert "模型客户端初始化失败" in message
    assert "private diagnostic" not in message
