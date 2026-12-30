# -*- coding: utf-8 -*-
"""
回归测试：流式响应截断（finish_reason='length' / content_filter / 空响应）不得静默当正常完成

背景：
- ChatWorker._process_response 流式循环从不检查 chunk.choices[0].finish_reason。
- 当服务端因 max_tokens 截断（finish_reason='length'）、内容过滤（'content_filter'）
  或异常提前结束流时，代码把不完整的响应当「正常完成」→ 无报错、无重试、无提示，
  UI 显示"完成"但回复只有前半截 → 用户感知「莫名其妙中断」（工具调用迭代中
  输出 token 消耗大，最易触达截断）。
- 修复：流结束后校验 finish_reason，截断/过滤/空响应抛 StreamInterruptedError，
  由 _handle_error 给出明确提示（partial 内容仍保留）。

本测试验证：
1. finish_reason='length' → 抛出 StreamInterruptedError（而非静默返回正常完成）
2. finish_reason='content_filter' → 抛出 StreamInterruptedError
3. 空响应（finish_reason='stop' 但无任何内容/reasoning/tool_calls）→ 抛出
4. 正常完成（'stop' 有内容）→ 不抛，正常返回
5. 正常工具调用结束（'tool_calls'）→ 不抛
"""

import importlib.util
import sys
from pathlib import Path

# 仓库根目录
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# transport 重构（2026-09 协议插件化）后，w._http_client 不再被 _make_api_call 读取：
# 请求发出与响应归一下沉到 system-transports，流式状态机（含 finish_reason 校验）
# 下沉到 system-stream-sinks。本文件的验证对象正是真 sink 的截断/空响应校验，
# 故注入「真 transport（chunks→StreamEvent 归一）+ 真 sink」，client 仍用 FakeClient。
# sink 经 _stream_sink_override 直注（官方测试注入点，不经注册表，见
# _get_stream_sink；registry 注入会被 session 级 warmup 顺序干扰，见
# test_retry_queue_full_503 头注）。
_TRANSPORT_PATH = _REPO_ROOT / "plugins" / "system-transports" / "transports" / "openai_chat.py"
_SINK_PATH = _REPO_ROOT / "plugins" / "system-stream-sinks" / "stream_sinks" / "openai_chat.py"


def _load_plugin_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _install_real_channel(w):
    """向 worker 注入真 transport（registry 临时注册）+ 真 sink（override）。

    client 仍为 w._http_client（FakeClient）；返回 restore 闭包，用例 finally 调用。
    """
    from tests.core.protocol_test_helpers import TemporaryChannel

    transport_mod = _load_plugin_module("_t_openai_chat_finish_reason", _TRANSPORT_PATH)
    sink_mod = _load_plugin_module("_s_openai_chat_finish_reason", _SINK_PATH)
    transport = transport_mod.OpenAIChatTransport()
    transport.set_client_factory(lambda: w._http_client)
    channel = TemporaryChannel(transport)
    w._stream_sink_override = sink_mod.OpenAIChatStreamSink()

    def _restore():
        channel.restore()
        w._stream_sink_override = None

    return _restore


class FakeDelta:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls


class FakeChoice:
    def __init__(self, delta, finish_reason=None):
        self.delta = delta
        self.finish_reason = finish_reason


class FakeChunk:
    def __init__(self, choices, usage=None):
        self.choices = choices
        self.usage = usage


class FakeResp:
    """可迭代的流式响应"""

    def __init__(self, chunks):
        self._chunks = list(chunks)

    def __iter__(self):
        return iter(self._chunks)


class FakeClient:
    def __init__(self, resp):
        self.calls = 0
        self.resp = resp
        self.chat = type("Chat", (), {"completions": self})()

    def create(self, **kwargs):
        self.calls += 1
        return self.resp


def _make_worker():
    from plugins.conversation_engine.core.workers.model_exchange import ModelExchange

    w = ModelExchange(
        messages=[],
        session_messages=[],
        llm_config={
            "模型名称": "gpt-4",
            "API_KEY": "test-key",
            "API_URL": "https://api.openai.com/v1",
            "温度": 0,
            "思考模式": "off",
        },
    )
    w._api_messages_cache = None
    return w


def pytest_raises(exc):
    """轻量 pytest.raises 替代（避免依赖 pytest 安装）"""
    from contextlib import contextmanager

    @contextmanager
    def _ctx():
        try:
            yield
        except exc:
            return
        except Exception as e:
            raise AssertionError(f"期望抛出 {exc.__name__}，实际 {type(e).__name__}: {e}")
        raise AssertionError(f"期望抛出 {exc.__name__}，但未抛出")

    return _ctx()


def test_length_truncation_raises(monkeypatch):
    """finish_reason='length'（max_tokens 截断）→ 必须抛 StreamInterruptedError"""
    from plugins.conversation_engine.core.workers.model_exchange import StreamInterruptedError

    resp = FakeResp(
        [
            FakeChunk([FakeChoice(FakeDelta("你好，这是一段"), None)]),
            FakeChunk([FakeChoice(FakeDelta("很长的回复内容"), None)]),
            FakeChunk([FakeChoice(FakeDelta(None), "length")]),
        ]
    )
    w = _make_worker()
    w._http_client = FakeClient(resp)
    restore = _install_real_channel(w)

    try:
        with pytest_raises(StreamInterruptedError):
            w._make_api_call([{"role": "user", "content": "hi"}], use_cache=False)
    finally:
        restore()
    print("  ✓ length 截断抛出 StreamInterruptedError")


def test_content_filter_raises(monkeypatch):
    """finish_reason='content_filter' → 必须抛 StreamInterruptedError"""
    from plugins.conversation_engine.core.workers.model_exchange import StreamInterruptedError

    resp = FakeResp(
        [
            FakeChunk([FakeChoice(FakeDelta("部分内容"), None)]),
            FakeChunk([FakeChoice(FakeDelta(None), "content_filter")]),
        ]
    )
    w = _make_worker()
    w._http_client = FakeClient(resp)
    restore = _install_real_channel(w)

    try:
        with pytest_raises(StreamInterruptedError):
            w._make_api_call([{"role": "user", "content": "hi"}], use_cache=False)
    finally:
        restore()
    print("  ✓ content_filter 抛出 StreamInterruptedError")


def test_empty_response_raises(monkeypatch):
    """空响应（stop 但无内容/reasoning/tool_calls）→ 必须抛 StreamInterruptedError"""
    from plugins.conversation_engine.core.workers.model_exchange import StreamInterruptedError

    resp = FakeResp(
        [
            FakeChunk([FakeChoice(FakeDelta(None), "stop")]),
        ]
    )
    w = _make_worker()
    w._http_client = FakeClient(resp)
    restore = _install_real_channel(w)

    try:
        with pytest_raises(StreamInterruptedError):
            w._make_api_call([{"role": "user", "content": "hi"}], use_cache=False)
    finally:
        restore()
    print("  ✓ 空响应抛出 StreamInterruptedError")


def test_normal_stop_ok(monkeypatch):
    """正常完成（stop + 有内容）→ 不抛，返回 (False, _)"""
    resp = FakeResp(
        [
            FakeChunk([FakeChoice(FakeDelta("完整的回复内容"), None)]),
            FakeChunk([FakeChoice(FakeDelta(None), "stop")]),
        ]
    )
    w = _make_worker()
    w._http_client = FakeClient(resp)
    restore = _install_real_channel(w)

    try:
        result = w._make_api_call([{"role": "user", "content": "hi"}], use_cache=False)
    finally:
        restore()
    assert result[0] is False, f"正常完成应无工具调用，实际 tool_calls_found={result[0]}"
    print("  ✓ 正常 stop 完成不抛异常")


def test_tool_calls_finish_ok(monkeypatch):
    """工具调用结束（tool_calls）→ 不抛，返回 (True, _)"""
    resp = FakeResp(
        [
            FakeChunk(
                [
                    FakeChoice(
                        FakeDelta(
                            content=None,
                            tool_calls=[
                                type(
                                    "TC",
                                    (),
                                    {
                                        "id": "call_1",
                                        "index": 0,
                                        "type": "function",
                                        "function": type("F", (), {"name": "bash", "arguments": ""})(),
                                    },
                                )()
                            ],
                        ),
                        None,
                    )
                ]
            ),
            FakeChunk([FakeChoice(FakeDelta(None), "tool_calls")]),
        ]
    )
    w = _make_worker()
    w._http_client = FakeClient(resp)
    restore = _install_real_channel(w)

    try:
        result = w._make_api_call([{"role": "user", "content": "hi"}], use_cache=False)
    finally:
        restore()
    assert result[0] is True, f"工具调用应 tool_calls_found=True，实际 {result[0]}"
    print("  ✓ tool_calls 结束不抛异常")


def test_usage_only_response_raises(monkeypatch):
    """仅 usage chunk（choices 为空且无内容）→ 空响应，必须抛 StreamInterruptedError"""
    from plugins.conversation_engine.core.workers.model_exchange import StreamInterruptedError

    resp = FakeResp(
        [
            FakeChunk([], usage=type("U", (), {"prompt_tokens": 10, "completion_tokens": 0, "total_tokens": 10})()),
        ]
    )
    w = _make_worker()
    w._http_client = FakeClient(resp)
    restore = _install_real_channel(w)

    try:
        with pytest_raises(StreamInterruptedError):
            w._make_api_call([{"role": "user", "content": "hi"}], use_cache=False)
    finally:
        restore()
    print("  ✓ 仅 usage 空响应抛出 StreamInterruptedError")


if __name__ == "__main__":
    test_length_truncation_raises(None)
    test_content_filter_raises(None)
    test_empty_response_raises(None)
    test_normal_stop_ok(None)
    test_tool_calls_finish_ok(None)
    test_usage_only_response_raises(None)
    print("手动运行通过")
