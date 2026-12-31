"""模型服务在多轮请求间的消息投递、视觉投影和结束清理。"""

import gc
import hashlib
import queue
import tracemalloc
import weakref
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from plugins.model_backend import dependencies
from plugins.model_backend.contracts.message_serializer import SerializeResult
from plugins.model_backend.contracts.model_adapter import ProtocolFlags
from plugins.model_backend.inference import model_exchange
from plugins.model_backend.inference.model_exchange import ModelExchange
from plugins.model_backend.registries.serializer_registry import SerializerRegistry
from plugins.model_backend.registries.transport_registry import TransportRegistry
from tests.core.protocol_test_helpers import FakeStreamSink


class _History(list):
    scans = 0

    def __iter__(self):
        self.scans += 1
        return super().__iter__()


def _exchange():
    worker = ModelExchange([], [], {})
    worker._live_messages = _History()
    worker._live_session_messages = worker._current_session_messages = _History()
    worker._set_api_messages_cache([])
    worker._serialize_for_api = Mock(side_effect=lambda rows: SerializeResult(messages=rows.copy()))
    return worker


def test_repeated_anonymous_hooks_append_without_scanning_history():
    worker = _exchange()
    history = worker._current_session_messages
    assert isinstance(history, _History) and isinstance(worker._live_messages, _History)
    hook = {"role": "user", "_hook_event": "PostToolUse", "content": "相同输出"}
    for _ in range(2):
        worker._append_injected_messages_transactional([hook.copy()], history)
    assert history == worker._live_messages == worker._api_messages_cache == [hook, hook]
    assert history.scans == worker._live_messages.scans == 0


def test_mixed_delivery_and_pending_turn_visit_each_distinct_history_once():
    worker = _exchange()
    history = worker._current_session_messages
    assert isinstance(history, _History) and isinstance(worker._live_messages, _History)
    assert worker._api_messages_cache is not None
    first = {"role": "user", "_turn_id": "t", "content": "预写入"}
    delivery = {"role": "user", "_delivery_id": "t", "content": "邮件"}
    hook = {"role": "user", "content": "钩子"}
    history.append(dict(first, _interject_pending=True))
    worker._live_messages.append(delivery)
    worker._api_messages_cache.append(delivery)
    turn = dict(first, _session_snapshots=["s"])
    worker._append_injected_messages_transactional([delivery, hook, turn, delivery, turn, hook], history)
    assert history == [turn, delivery, hook, hook]
    assert worker._live_messages == worker._api_messages_cache == [delivery, hook, turn, hook]
    assert history.scans == worker._live_messages.scans == 1


def test_pretool_does_not_store_session_or_request_routing_keys():
    worker = _exchange()
    worker.session_id = "s"
    worker._delivery_request_id = "r"
    hooks = queue.Queue()
    worker.tool_resources = SimpleNamespace(_backend=SimpleNamespace(_pre_tool_message_queue=hooks))
    row = {"role": "user", "content": "提醒", "_hook_event": "PreToolUse"}
    queued = dict(row, _delivery_session_id="s", _delivery_request_id="r")
    hooks.put(queued)
    worker._inject_pending_pretool_messages()
    assert hooks.unfinished_tasks == 0
    assert worker._current_session_messages == worker._api_messages_cache == [row]
    assert queued["_delivery_session_id"] == "s" and queued["_delivery_request_id"] == "r"


def test_failed_pending_commit_restores_snapshots_cache_and_preexisting_history():
    class FailingMessage(dict):
        def pop(self, key, *default):
            if key == "_interject_pending":
                raise RuntimeError("interrupted")
            return super().pop(key, *default)

    worker = _exchange()
    history = worker._current_session_messages
    first = {"role": "user", "_turn_id": "1", "_interject_pending": True, "_session_snapshots": None}
    second = {"role": "user", "_turn_id": "2", "_interject_pending": True}
    history.extend([first.copy(), FailingMessage(second)])
    batch = [dict(msg, _session_snapshots=["new"]) for msg in (first, second)]
    with pytest.raises(RuntimeError, match="interrupted"):
        worker._append_injected_messages_transactional(batch)
    assert history == [first, second]
    assert worker._live_messages == worker._api_messages_cache == []
    assert worker._state.api_cache.cache is worker._api_messages_cache


def test_repeated_stream_marker_keeps_one_tool_pair_and_concatenates_surrounding_chunks():
    worker = ModelExchange([], [], {"模型名称": "gpt-4o", "config_id": "cfg"})
    worker._last_llm_elapsed_ms, worker._last_ttft_ms = 25.2, 3.4
    marker = {"type": "tool_call_marker", "tool_call_id": "one"}
    worker._response_content_blocks = [
        {"type": "text", "text": "查"},
        {"type": "text", "text": "看"},
        marker,
        {"type": "text", "text": "完"},
        marker.copy(),
        {"type": "text", "text": "成"},
    ]
    rows = worker._build_response_message_sequence(
        [{"tool_call_id": name, "name": "read", "content": name} for name in ("one", "two")]
    )
    assert [row["role"] for row in rows] == ["assistant", "tool", "assistant", "tool", "assistant"]
    assert rows[0]["content"] == "查看" and rows[-1]["content"] == "完成"
    for index, name in [(0, "one"), (2, "two")]:
        call, result = rows[index : index + 2]
        assert call["tool_calls"][0]["id"] == result["tool_call_id"] == name
        assert (call["elapsed_ms"], call["ttft_ms"], call["config_id"]) == (25.2, 3.4, "cfg")


@pytest.mark.parametrize("flushed", ["", "前段", "前段后段"])
def test_interrupted_snapshot_keeps_unflushed_chunks_once(flushed):
    worker = ModelExchange([], [], {})
    worker._response_chunks.extend(["前段", "后段"])
    worker._chunks_total_len = 4
    if flushed:
        worker._response_content_blocks.append({"type": "text", "text": flushed})
    assert worker.get_interrupted_messages()[-1]["content"] == "前段后段"


def test_unflushed_tail_after_tool_keeps_text_on_its_own_side_of_the_call():
    worker = ModelExchange([], [], {})
    worker._response_chunks.extend(["调用前", "调用后"])
    worker._chunks_total_len = 6
    worker._response_content_blocks = [
        {"type": "text", "text": "调用前"},
        {"type": "tool_call_marker", "tool_call_id": "read-1"},
        {"type": "text", "text": "调用"},
    ]
    rows = worker._build_response_message_sequence([{"tool_call_id": "read-1", "name": "read", "content": "结果"}])
    assert [row["content"] for row in rows] == ["调用前", "结果", "调用后"]


def test_projected_images_do_not_use_the_text_only_cache_flag(monkeypatch):
    worker = _exchange()
    ref = {"type": "image_ref", "image_ref": {"file": "a.png"}}
    payload = [{"role": "user", "content": [ref]}]
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,eA=="}}

    def revive(messages, *, max_total_bytes):
        assert max_total_bytes == 1024
        messages[0]["content"][0] = image
        return messages

    files = SimpleNamespace(SEND_IMAGE_TOTAL_BUDGET_BYTES=1024, revive_vision_image_refs=revive)
    monkeypatch.setattr(dependencies, "session_files", files)
    assert worker._materialize_for_send(payload)[0]["content"] == [image]
    assert payload[0]["content"] == [ref]
    assert worker._api_cache_has_vision_refs is False


def test_text_projection_does_not_change_unknown_cache_flag():
    worker = _exchange()
    worker._set_api_messages_cache([{"role": "user", "content": [{"type": "image_ref"}]}])
    worker._clear_pending_response_state()
    projected = [{"role": "user", "content": "纯文本"}]
    assert worker._materialize_for_send(projected) is projected
    assert worker._api_cache_has_vision_refs is not False


def test_vision_feedback_shared_with_owner_is_recorded_once_and_serialized_only_at_send(monkeypatch):
    monkeypatch.setattr(model_exchange, "resolve_model_capabilities", lambda cfg: {"supports_vision": True})
    monkeypatch.setattr(dependencies, "session_files", SimpleNamespace(persist_vision_image_blocks_impl=Mock()))
    from tests.runtime_probe import model_probe

    request = [{"role": "user", "content": "请看图片"}]
    config = {"模型名称": "gpt-4o", "API_URL": "http://127.0.0.1:0/v1"}
    client = model_probe(request, request.copy(), config, session_id="test")
    client._owner._session_events = SimpleNamespace(before_request=Mock(return_value=""))
    history = client._owner._current_session_messages
    client._serialize_for_api = Mock(side_effect=lambda rows: SimpleNamespace(messages=rows.copy()))
    result = {"name": "read", "success": True, "image_data": {"mime": "image/png", "data": "eA=="}}
    client.observe_results([result])
    assert len(history) == 2 and history[-1]["_hook_event"] == "vision_inject"
    assert client._feedback == [history[-1]]
    client._serialize_for_api.assert_not_called()
    prepared = client.prepare(request, [])
    assert prepared == [*request, dict(history[-1], _turn_steering=True)]
    client._serialize_for_api.assert_not_called()
    assert client._api_messages_cache is None

    # 从投影后的完整请求按需序列化，检查实际交给传输器的内容，不预热旧缓存。
    transport = SimpleNamespace(id="openai_chat", supports_streaming=True, create_stream=Mock(return_value=iter(())))
    client._chat_transport = transport
    # 注入点失效时也不能回退到真实提供商。
    monkeypatch.setattr(TransportRegistry, "get_instance", staticmethod(TransportRegistry))
    client._stream_sink_override = FakeStreamSink((False, False))
    assert client._make_api_call(prepared, use_cache=False) == (False, False)
    client._serialize_for_api.assert_called_once_with(prepared)
    assert transport.create_stream.call_args.kwargs["api_messages"] == prepared
    assert client._api_messages_cache is None


def test_cleanup_releases_all_history_references_without_mutating_owner_data():
    history = [{"role": "user", "content": "主会话消息"}]
    cache = {"state": {"summary": "上下文"}}
    worker = ModelExchange(history, history, {}, initial_compaction_cache=cache)
    worker._live_messages = worker._live_session_messages = worker._current_session_messages = history
    worker._last_compaction_state = cache["state"]
    worker._set_api_messages_cache(history.copy())
    worker.cleanup()
    worker.cleanup()
    assert history == [{"role": "user", "content": "主会话消息"}]
    assert cache == {"state": {"summary": "上下文"}}
    assert not worker._live_messages and not worker._live_session_messages
    assert worker._state.initial_messages == worker._state.initial_session_messages == []
    assert worker._state.session.current_messages is worker._current_session_messages
    assert not worker._current_session_messages and not worker._compaction_cache
    assert "summary" not in worker._state.compaction.last_state
    assert worker._api_messages_cache is None


def test_memory_trace_accepts_standard_frames_and_releases_snapshot(monkeypatch, tmp_path):
    worker = _exchange()
    worker._mem_trace_enabled = True
    worker._mem_trace_snapshot = Mock()
    frame = SimpleNamespace(filename="test.py", lineno=12)
    stat = SimpleNamespace(traceback=[frame], size_diff=12 * 1024**2, size=20 * 1024**2, count_diff=2)
    snapshot = Mock()
    snapshot.compare_to.return_value = [stat]
    monkeypatch.setattr(tracemalloc, "is_tracing", lambda: True)
    monkeypatch.setattr(tracemalloc, "take_snapshot", lambda: snapshot)
    monkeypatch.setattr(model_exchange, "_get_log_dir_path", lambda name: tmp_path / name)
    worker._mem_take_trace()
    assert worker._mem_trace_snapshot is snapshot
    assert "test.py:12" in (tmp_path / "mem_trace.log").read_text()
    worker.cleanup()
    assert worker._mem_trace_snapshot is None


def test_cancel_remains_effective_after_cleanup():
    worker = _exchange()
    worker.cancel()
    worker.cleanup()
    worker._clear_pending_response_state()
    assert worker._is_cancelled and worker._tool_execution_cancelled
    assert worker._state.is_cancelled and worker._state.tool_call.execution_cancelled


def test_ephemeral_model_history_and_stop_snapshot_are_not_retained_by_a_thread_cache():
    class Body(str):
        pass

    body = Body("一次性正文")
    reference = weakref.ref(body)
    history = [{"role": "user", "content": body}]
    worker = ModelExchange([], history, {})
    snapshot = worker.get_interrupted_messages()
    assert snapshot == worker.session_messages == [{"role": "user", "content": body, "params": {}}]
    del history, snapshot, body
    worker.cleanup()
    gc.collect()
    assert reference() is None


@pytest.fixture
def saved_picture(tmp_path, monkeypatch):
    registry = SerializerRegistry()
    registry.register(import_module("plugins.system-serializers.serializers.openai").OpenAIChatSerializer())
    monkeypatch.setattr(SerializerRegistry, "get_instance", staticmethod(lambda: registry))
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    path = tmp_path / "screenshots" / "persisted" / "test" / (hashlib.sha1(b"img").hexdigest()[:16] + ".png")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"img")
    ref = {"type": "image_ref", "image_ref": {"file": path.name, "session_id": "test", "meta": "image/png;base64"}}
    return [{"role": "user", "content": [ref]}]


def test_built_in_chat_preserves_refs_until_send(monkeypatch, saved_picture):
    from plugins.storage_backend.store import session_repository

    worker = ModelExchange(saved_picture, [], {}, session_id="test")
    worker._adapter_flags = ProtocolFlags
    revive = Mock(wraps=session_repository.revive_vision_image_refs)
    monkeypatch.setattr(session_repository, "revive_vision_image_refs", revive)
    cache = worker._build_api_messages_cache()
    revive.assert_not_called()
    assert cache == saved_picture
    payload = worker._materialize_for_send(cache)
    assert payload[0]["content"][0]["image_url"]["url"] == "data:image/png;base64,aW1n"
    assert cache[0]["content"][0]["type"] == saved_picture[0]["content"][0]["type"] == "image_ref"
    revive.assert_called_once()


def test_unbound_chat_keeps_inline_picture_without_a_session_to_revoke_to(saved_picture):
    worker = ModelExchange(saved_picture, [], {})
    worker._adapter_flags = ProtocolFlags
    cache = worker._build_api_messages_cache()
    assert cache[0]["content"][0]["image_url"]["url"] == "data:image/png;base64,aW1n"


@pytest.mark.parametrize(
    "base", [object, import_module("plugins.system-serializers.serializers.openai").OpenAIChatSerializer]
)
def test_serializer_overriding_openai_id_still_receives_materialized_images(saved_picture, base):
    class ThirdParty(base):
        id = "openai"

        def serialize(self, messages, ctx):
            assert messages[0]["content"][0]["image_url"]["url"] == "data:image/png;base64,aW1n"
            return SerializeResult(messages=messages)

    SerializerRegistry.get_instance().register(ThirdParty())
    worker = ModelExchange(saved_picture, [], {}, session_id="test")
    worker._adapter_flags = ProtocolFlags
    assert worker._build_api_messages_cache()[0]["content"][0]["type"] == "image_ref"


@pytest.mark.parametrize("adapter_responses", [False, True])
def test_responses_wire_includes_saved_picture_with_explicit_or_adapter_route(
    monkeypatch, saved_picture, adapter_responses
):
    transport = import_module("plugins.system-transports.transports.openai_responses").OpenAIResponsesTransport()
    transports = TransportRegistry()
    transports.register(transport)
    monkeypatch.setattr(TransportRegistry, "get_instance", staticmethod(lambda: transports))
    cfg = {"模型名称": "gpt-4o", "声明_支持图像": True}
    if not adapter_responses:
        cfg["协议入口"] = "responses"
    worker = ModelExchange(saved_picture, [], cfg, session_id="test")
    worker._adapter_flags = lambda: ProtocolFlags(use_responses_api=adapter_responses)
    worker._stream_sink_override = FakeStreamSink((False, False))
    client = MagicMock()
    worker._get_http_client = lambda **kwargs: client

    assert worker._make_api_call(saved_picture) == (False, False)
    inputs = client.responses.create.call_args.kwargs["input"]
    parts = [part for item in inputs for part in item["content"] if part["type"] == "input_image"]
    assert parts == [{"type": "input_image", "image_url": "data:image/png;base64,aW1n"}]
    assert saved_picture[0]["content"][0]["type"] == "image_ref"
