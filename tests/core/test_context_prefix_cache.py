"""入库、会话重载和发送投影之间的缓存前缀契约。"""
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier

import orjson
import pytest

from plugins.context_pipeline.core.context.budget import check_request_budget
from plugins.context_pipeline.core.context.pipeline import ContextPipeline
from plugins.session_backend.core.conversation.message_content import consolidate_messages
from plugins.tool_backend.execution import tool_result_persister
from plugins.context_pipeline.contracts.context_policy import CACHE_INVALIDATE, STAGE_SEND, TierOutcome
from plugins.model_backend.contracts.message_serializer import SerializeContext
from plugins.model_backend.contracts.model_adapter import ProtocolFlags
from plugins.context_pipeline.registries.context_policy_registry import ContextPolicyRegistry


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    registry = ContextPolicyRegistry()
    from plugins.context_pipeline.registries.context_policy_registry import PipelineLayout

    # 长结果整条落盘是可选步骤，本组用例显式启用。
    registry._layout = PipelineLayout(order=("tool_normalize", "tool_offload", "tool_result_shape", "codex_tool_output"))
    for tier in ("tool_normalize", "tool_offload", "tool_shape", "codex_tool_output"):
        module = import_module(f"plugins.system-context.context_tiers.{tier}")
        module.register({"context.tier.register": registry.register, "context.budget.register": registry.register})
    return ContextPipeline(registry)


def tool_message(content):
    return {"role": "tool", "tool_call_id": "call_1", "name": "log", "content": content}


def test_short_batch_offloads_in_the_correct_session(pipeline, tmp_path):
    barrier = Barrier(2)

    def ingest(sid):
        content = (sid + " log line\n") * 7000
        original = tool_message(content)
        barrier.wait()
        result = pipeline.ingest_tool_results([original], {"context_limit": 256000}, sid)[0]
        assert original["content"] == content
        folder = tmp_path / "projects" / sid / "tool-results"
        path, = folder.glob("*.txt")
        assert path.read_text(encoding="utf8") == content
        assert str(path) in result["content"]
        assert pipeline.ingest_tool_results([original], {}, sid)[0]["content"] == result["content"]
        assert list(folder.glob("*.txt")) == [path]

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(ingest, ["parent", "subagent-child"]))


@pytest.mark.parametrize("responses", [False, True], ids=["chat", "responses"])
def test_appending_after_reload_preserves_wire_prefix(pipeline, monkeypatch, responses):
    shape = import_module("plugins.system-context.context_tiers.tool_shape")
    monkeypatch.setattr(shape, "cfg_int", lambda *args: 20000)
    serializer = import_module("plugins.system-serializers.serializers.openai").OpenAIChatSerializer()
    ctx = SerializeContext(flags=ProtocolFlags(use_responses_api=responses))
    config = {"context_limit": 128000}
    call = {"id": "call_1", "type": "function", "function": {"name": "log", "arguments": "{}"}}
    text = orjson.dumps({"message": "abc" * 1500}).decode()
    batch = pipeline.ingest_tool_results([tool_message(text)], config, "parent")
    first = [
        {"role": "system", "content": "固定指令"},
        {"role": "user", "content": "查看日志"},
        {"role": "assistant", "tool_calls": [call]},
        *batch,
    ]
    original = serializer.serialize(first, ctx)
    # 跨越原阈值、收紧 JSON 骨架化参数，同时模拟会话从磁盘载入。
    monkeypatch.setattr(shape, "cfg_int", lambda *args: 1000)
    history = list(consolidate_messages(orjson.loads(orjson.dumps(first))))
    history.extend([{"role": "assistant", "content": "完成"}, {"role": "user", "content": "继续" * 12000}])
    for project in (pipeline.project_for_ui, pipeline.project_for_send):
        projected = project(history, {"context_limit": 8000}).messages
        assert projected[3]["content"] == text
        replay = serializer.serialize(projected, ctx)
        prefix = original.input_items if responses else original.messages
        replay_items = replay.input_items if responses else replay.messages
        assert len(prefix) == (3 if responses else 4)
        assert len(replay_items) == len(prefix) + 2
        assert orjson.dumps(replay_items[:len(prefix)]) == orjson.dumps(prefix)
        assert replay.instructions == original.instructions
        assert b"_context_ingested" not in orjson.dumps(replay_items)


def test_budget_check_counts_tools_and_leaves_payload_intact(monkeypatch):
    from plugins.context_pipeline.core.context import budget

    warnings = []
    # 独立于插件能力审计的日志，仍验证预算模块自身的全部警告。
    from unittest.mock import Mock

    monkeypatch.setattr(budget, "logger", Mock(warning=warnings.append))
    config = {"context_limit": 4096, "max_output_tokens": 2048}
    msgs = [{"role": "system", "content": "system"}, {"role": "user", "content": "hello"}]
    tools = [{"type": "function", "function": {"name": "log", "description": "example " * 5000}}]
    original = orjson.dumps([msgs, tools])
    check_request_budget(msgs, [], config)
    assert not warnings
    check_request_budget(msgs, tools, config)
    assert len(warnings) == 1
    assert orjson.dumps([msgs, tools]) == original


@pytest.mark.parametrize("responses", [False, True], ids=["chat", "responses"])
def test_legacy_json_keeps_first_sent_representation(pipeline, responses):
    # 老版本在工具续轮直接序列化此段，重放时不能追补 JSON 骨架化。
    serializer = import_module("plugins.system-serializers.serializers.openai").OpenAIChatSerializer()
    ctx = SerializeContext(flags=ProtocolFlags(use_responses_api=responses))
    msg = tool_message(orjson.dumps({"result": "abcdefgh" * 1500}).decode())
    expected = serializer.serialize([msg], ctx)
    for tail in ("hi", "long " * 50000):
        projected = pipeline.project_for_send([msg, {"role": "user", "content": tail}], {})
        actual = serializer.serialize(projected.messages[:1], ctx)
        assert orjson.dumps(actual.messages) == orjson.dumps(expected.messages)
        assert orjson.dumps(actual.input_items) == orjson.dumps(expected.input_items)


def test_failed_command_offloads_and_remains_actionable(pipeline, tmp_path):
    terminal = import_module("plugins.system-core.tools.terminal_tools")
    content = "[Error] Command exited with code 7:\n" + "step complete\n" * 420
    content += "E   AssertionError: expected 2 got 3\n" + "more output\n" * 50 + "FAILED test_total"
    raw = {**tool_message(content), "name": "bash", "success": False}
    item = pipeline.ingest_tool_results([raw], {}, "failed-shell")[0]
    path, = (tmp_path / "projects" / "failed-shell" / "tool-results").glob("*.txt")
    assert path.read_text(encoding="utf-8") == content
    assert item["success"] is False and str(path) in item["content"]
    assert "AssertionError: expected 2 got 3" in item["content"] and "FAILED test_total" in item["content"]
    assert "exit 7," in terminal._summarize_bash("bash", {}, item["content"])
    assert pipeline.ingest_tool_results([raw], {}, "failed-shell")[0]["content"] == item["content"]


def test_shell_process_status_beats_command_output(tmp_path):
    import sys
    terminal = import_module("plugins.system-core.tools.terminal_tools")
    ctx = {"workdir": str(tmp_path)}
    for code in (0, 7):
        script = tmp_path / "run.py"
        script.write_bytes(f'print(\'{{"exit_code": 42}}\')\nraise SystemExit({code})\n'.encode())
        result = terminal._bash_impl(ctx, command=f'"{sys.executable}" "{script}"')
        assert result.success == (code == 0) and result.data == {"exit_code": code}
        assert f"exit {code}," in terminal._summarize_bash("bash", {}, str(result))

class _LossySendTier:
    """防腐样件：stages=send 且 cache_impact=invalidate 的有损层。

    P0-1 后真实链里已无 send 阶段改写历史的层，这类回归再没有用例能抓。
    本样件只用于验证「若有人把有损层加回 send，前缀字节变化必须被检出」。
    """

    id = "stub_lossy_send"
    label = "测试用有损 send 层"
    order = 1
    stages = frozenset({STAGE_SEND})
    cache_impact = CACHE_INVALIDATE
    per_message = False

    def should_apply(self, view):
        return True

    def apply(self, view):
        msgs = list(view.messages)
        if msgs:
            msgs[0] = {**msgs[0], "content": "REWRITTEN-BY-LOSSY-TIER"}
        return TierOutcome(messages=msgs, saved_tokens=0, note="stub lossy")

def test_lossy_send_tier_prefix_change_is_detectable():
    """有损 send 层生效 → 序列化前缀字节必然变化（防止 ALL_STAGES 回归无人发现）"""
    registry = ContextPolicyRegistry()
    registry.register(_LossySendTier())
    pipeline = ContextPipeline(registry)
    serializer = import_module("plugins.system-serializers.serializers.openai").OpenAIChatSerializer()
    ctx = SerializeContext(flags=ProtocolFlags())
    history = [
        {"role": "system", "content": "固定指令"},
        {"role": "user", "content": "长上下文" * 4000},  # 超 budget，_allow 放行有损层
    ]
    before = serializer.serialize(history, ctx)
    projected = pipeline.project_for_send(history, {"context_limit": 8000}).messages
    after = serializer.serialize(projected, ctx)
    assert projected[0]["content"] == "REWRITTEN-BY-LOSSY-TIER"
    assert orjson.dumps(after.messages) != orjson.dumps(before.messages), (
        "有损层改写历史后前缀必须变化，否则该回归无法被检出"
    )
