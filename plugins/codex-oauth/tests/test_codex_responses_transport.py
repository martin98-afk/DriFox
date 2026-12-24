import importlib.util
from pathlib import Path


PLUGIN_DIR = Path(__file__).resolve().parents[1]
MODULE_PATH = PLUGIN_DIR / "transports" / "codex_responses.py"
SPEC = importlib.util.spec_from_file_location("codex_oauth_transport_test", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_codex_request_uses_non_storing_stream_and_codex_headers():
    kwargs = MODULE.CodexResponsesTransport.build_request_kwargs(
        {
            "模型名称": "gpt-6.1-sol",
            "思考模式": True,
            "思考等级": "high",
            "最大输出": 1234,
        },
        [{"type": "message", "role": "user", "content": []}],
        "instructions",
        None,
        {
            "Authorization": "Bearer test-access-token",
            "ChatGPT-Account-Id": "test-account",
            "originator": "codex_cli_rs",
        },
        lambda model, requested: min(requested, 1000),
    )

    assert kwargs["model"] == "gpt-6.1-sol"
    assert kwargs["stream"] is True
    assert kwargs["store"] is False
    assert kwargs["max_output_tokens"] == 1000
    assert kwargs["reasoning"]["summary"] == "auto"
    assert kwargs["extra_headers"]["Authorization"] == "Bearer test-access-token"


def test_codex_response_events_normalize_text_tool_usage_and_finish():
    events = [
        {"type": "response.output_text.delta", "delta": "hello"},
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {"type": "function_call", "id": "item-1", "call_id": "call-1", "name": "read_file"},
        },
        {"type": "response.function_call_arguments.delta", "item_id": "item-1", "delta": "{}"},
        {
            "type": "response.output_item.done",
            "item": {"type": "function_call", "id": "item-1", "call_id": "call-1", "name": "read_file", "arguments": "{}"},
        },
        {
            "type": "response.completed",
            "response": {"usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}},
        },
    ]

    normalized = list(MODULE.CodexResponsesTransport.to_events(events))

    assert [event.type for event in normalized] == [
        "content_delta",
        "tool_call_begin",
        "tool_args_delta",
        "tool_call_done",
        "usage",
        "finish",
    ]
    assert normalized[-2].usage == {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
    assert normalized[-1].finish_reason == "stop"


def test_register_exposes_codex_transport_id():
    registered = []
    MODULE.register(type("Registry", (), {"register": lambda self, transport: registered.append(transport)})())

    assert len(registered) == 1
    assert registered[0].id == "codex_responses"
    assert registered[0].supports_streaming is True
