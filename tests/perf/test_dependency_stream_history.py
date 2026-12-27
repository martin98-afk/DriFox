"""长依赖链、逐包扫描和历史请求组装。固定输入，同机比较中位数。"""

from importlib import import_module
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

import pytest

from drifox_zero import plugin_deps
from plugins.conversation_engine.contracts.message_serializer import SerializeContext
from plugins.conversation_engine.contracts.model_adapter import ProtocolFlags
from plugins.qt_frontend.widgets import stream_scan

pytestmark = pytest.mark.perf


def _measure(label, run):
    expected = run()
    elapsed = []
    for _ in range(9):
        start = perf_counter_ns()
        result = run()
        elapsed.append((perf_counter_ns() - start) / 1e6)
        assert result == expected
    print(f"{label} median_ms={median(elapsed):.3f}")
    return expected


def _plugins(kind, size=800):
    plugins = {}
    for i in range(size):
        target = i - 1 if kind == "cycle" and i == size - 1 else i + 1
        deps = {} if kind == "independent" else {f"p{target}": "*"}
        manifest = {"dependencies": {"plugins": deps}}
        plugins[f"p{i}"] = SimpleNamespace(name=f"p{i}", version="1.0", manifest=manifest)
    return plugins


@pytest.mark.parametrize("kind", ["independent", "missing", "cycle"])
def test_dependency_gate(kind):
    plugins = _plugins(kind)
    reasons = _measure(kind, lambda: plugin_deps.evaluate(plugins))
    assert len(reasons) == (0 if kind == "independent" else len(plugins))
    if kind == "cycle":
        assert sum("循环依赖" in reason for reason in reasons.values()) == 2


def _chunks(kind):
    unit = {
        "plain": "长消息正文中混排 English，数字 123 与标点符号。",
        "paragraphs": "观察每段文字输出。" * 8 + "\n\n",
        "mixed": "正文" * 36 + "\n\n```py\nprint('ok')\n```\n\n<think>测试</think>\n\n",
        "code": "```python\n" + "print(123)\n" * 9000,
    }[kind]
    text = (unit * (1 + 96000 // len(unit)))[:96000]
    return [text[i : i + 160] for i in range(0, len(text), 160)]


def _replay(scanner, chunks):
    state = scanner.initial()
    text = ""
    cuts = []
    for chunk in chunks:
        text += chunk
        state = state.advance(text)
        cuts.append((state.tail_cut, state.svg_cut, state.slice_to, state.chart_fence, state.tags, state.prose))
    return cuts


@pytest.mark.parametrize("kind", ["plain", "paragraphs", "mixed", "code"])
def test_stream_scan(qapp, kind):
    chunks = _chunks(kind)
    cuts = _measure(kind, lambda: _replay(stream_scan.StreamScan, chunks))
    assert len(cuts) == 600
    assert cuts[-1] == _replay(stream_scan.StreamScan, ["".join(chunks)])[-1]


def _history(blocks):
    messages = []
    for i in range(400):
        call = {"id": str(i), "type": "function", "function": {"name": "read", "arguments": "{}"}}
        messages.extend(
            [
                {"role": "user", "content": f"请总结以下信息{i}", "_turn_id": str(i)},
                {"role": "assistant", "content": "正在读取", "tool_calls": [call]},
                {
                    "role": "tool",
                    "content": "数据 " * 200,
                    "tool_call_id": str(i),
                    "name": "read",
                    "_context_ingested": True,
                },
                {"role": "assistant", "content": "**分析** 结果有以下几种情况。" * 40},
            ]
        )
    if blocks:
        for i, message in enumerate(messages):
            message["content"] = [{"type": "text", "text": f"记录{i} 第{j}段"} for j in range(12)]
    return messages


@pytest.mark.parametrize("blocks", [False, True])
@pytest.mark.parametrize("responses", [False, True])
def test_request_history(blocks, responses):
    serializer = import_module("plugins.system-serializers.serializers.openai").OpenAIChatSerializer()
    ctx = SerializeContext(flags=ProtocolFlags(use_responses_api=responses))
    history = _history(blocks)
    result = _measure(f"{blocks=} {responses=}", lambda: serializer.serialize(history, ctx))
    if responses:
        assert len(result.input_items) == 2000
    else:
        assert len(result.messages) == 1600
