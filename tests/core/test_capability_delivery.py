"""只替换模型传输，覆盖主动搜索、中转、执行、流式交付及落库。"""

import json
from copy import deepcopy
from importlib import import_module
from types import SimpleNamespace

import pytest

from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.tool_backend.runtime.capability_delivery import DeliveryReview, action_request
from plugins.model_backend.registries.model_adapter_registry import ModelAdapterRegistry
from plugins.model_backend.registries.serializer_registry import SerializerRegistry
from drifox_zero import sdk
from plugins.tool_backend.loaders.plugin_tool_loader import _PluginRegistryProxy
from plugins.session_events.session_events import TurnEvents
from tests.core.tool_discovery_fixtures import _ssh, _worker
from tests.core.tool_discovery_fixtures import lab as lab

TASK = "查询辰砂仓的实时余量"
TARGET = "vendor_z81"
EXEC = ("tool_execute", {"tool_name": TARGET})
SEARCH = ("tool_search", {"tool_names": [TARGET]})


@pytest.fixture
def run(lab, monkeypatch, tmp_path, qapp):
    for cls, module in (
        (SerializerRegistry, "system-serializers.serializers.openai"),
        (ModelAdapterRegistry, "system-model-adapters.model_adapters.openai_family"),
    ):
        registry = cls()
        import_module("plugins." + module).register({"model.serializer.register": registry.register, "model.adapter.register": registry.register})
        monkeypatch.setattr(cls, "get_instance", staticmethod(lambda reg=registry: reg))
    lab.ex._workdir = str(tmp_path)
    for i in range(60):
        lab.add(f"aaa_{i}", "查询其他项目")
    lab.add(TARGET, "查询辰砂仓的余量")
    lab.setting.value = False

    def execute(sequence, task=TASK, history=None):
        prepared, _ = _worker(lab, task)
        session = ChatSession(messages=prepared.session_messages)
        session.session_id = "session-A"
        if history is not None:
            session.set_messages(deepcopy(history))
            session.add_user_message(task, _turn_id="next")
        from tests.runtime_probe import drive, model_probe
        worker = model_probe(
            messages=session.get_context_messages(),
            session_messages=session.get_context_messages(),
            session_id=session.session_id,
            tool_resources=lab.ex,
            tools=prepared.tools,
            llm_config={"模型名称": "gpt-4", "context_limit": 8192},
        )
        before = json.dumps(worker.tools)
        assert TARGET not in before
        requests, streamed, errors, final = [], [], [], []
        last_request, serialized = [], []

        def model(messages, **kwargs):
            requests.append(str(messages))
            last_request[:] = deepcopy(messages)
            # 会话模型在投影完成后按本次完整消息序列化，预构建缓存可能为空或仅含插话。
            assert kwargs["use_cache"] is False
            serialized[:] = deepcopy(worker._serialize_for_api(messages).messages)
            item = sequence[len(requests) - 1]
            if isinstance(item, str):
                worker._response_chunks.append(item)
                worker._response_content_blocks.append({"type": "text", "text": item})
                worker._emit_with_callback("content_received", worker.content_received, item)
                return False, False
            for i, (name, args) in enumerate(item if isinstance(item, list) else [item]):
                worker._current_tool_calls[str(i)] = {
                    "id": f"c{len(requests)}_{i}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            return True, False

        monkeypatch.setattr(worker, "_make_api_call", model)
        activity = []
        worker._owner.context_activity.connect(activity.append, mode="direct")
        worker._owner.finished_with_messages.connect(session.set_messages, mode="direct")
        worker._owner.finished_with_content.connect(final.append, mode="direct")
        worker._owner.content_received.connect(streamed.append, mode="direct")
        worker._owner.error_occurred.connect(errors.append, mode="direct")
        drive(worker)
        assert not errors and len(final) == 1, errors
        assert "_turn_steering" not in str(requests) and "<internal_context" not in str(requests)
        assert "".join(streamed) == session.messages[-1]["content"] == final[0]
        assert "capability-delivery" not in str(session.messages)
        assert before == json.dumps(worker.tools)
        saved = [m.get("content") for m in session.messages if m.get("role") == "assistant"]
        return SimpleNamespace(
            requests=requests,
            last_request=last_request,
            serialized=serialized,
            history=session.get_context_messages(),
            answer=final[0],
            saved=str(saved),
            activity=activity,
            stored_activity=session.messages[-1].get("_context_activity", []),
        )

    return execute


@pytest.mark.parametrize("management", [True, False])
def test_only_search_discloses_target_and_only_execute_invokes_it(lab, run, management):
    lab.setting.value = management
    result = run([SEARCH, EXEC, "实际值"])
    assert TARGET not in result.requests[0] and TARGET in result.requests[1]
    assert len(result.requests) == 3 and result.answer == "实际值" and lab.calls == [TARGET]


def test_no_recommendation_or_retry_for_false_success(lab, run):
    _ssh(lab)
    lab.setting.value = True
    result = run(["已连接 110"], "连接下110服务器")
    assert "ssh_connect" not in result.requests[0] and "已连接 110" not in result.saved
    assert "无法确认" in result.answer and not lab.calls


def test_search_alone_is_not_execution(lab, run):
    result = run([SEARCH, "26"])
    assert len(result.requests) == 2 and "无法确认" in result.answer and not lab.calls


def test_explicit_ssh_lookup_and_dispatch(lab, run):
    _ssh(lab)
    result = run([
        ("tool_search", {"tool_names": ["ssh_list_connections", "ssh_connect"]}),
        ("tool_execute", {"tool_name": "ssh_list_connections"}),
        ("tool_execute", {"tool_name": "ssh_connect", "arguments": {"name": "110"}}),
        "完成",
    ], "连接下110服务器")
    assert "ssh_connect" not in result.requests[0]
    assert [m["content"] for m in result.history if m["role"] == "tool"][1:] == ["110", "已连接 110"]
    assert not lab.calls


@pytest.fixture
def handoff(lab):
    proxy = _PluginRegistryProxy(lab.reg, "system-handoff")
    import_module("plugins.system-handoff.tools.update_handoff").register(proxy)
    assert lab.reg.get("update_handoff")


@pytest.mark.parametrize("task", ["更新drifox servo host v1.0.0到本地", "Update the local Servo host to v1.0.0"])
def test_update_without_handoff_keeps_verified_summary(lab, run, handoff, task):
    lab.add("edit", "编辑文件")
    lab.add("bash", "执行终端命令")
    draft = "已更新到 v1.0.0，渲染验证通过。"
    result = run([("edit", {}), ("bash", {}), draft], task)
    assert result.answer == draft
    assert "update_handoff" not in result.requests[0]
    assert lab.calls == ["edit", "bash"]


def test_handoff_is_not_preselected_for_direct_edit(lab, run, handoff):
    lab.add("edit", "编辑文件")
    draft = "已更新交接文档的未完成事项，保留了原有进度。"
    result = run([("edit", {}), draft], "请更新交接文档")
    assert "update_handoff" not in result.requests[0]
    assert result.answer == draft and lab.calls == ["edit"]


@pytest.mark.parametrize("draft", [
    "已更新配置文件，最大并发数改为 5。",
    "已修改配置，并成功运行全部测试。",
    "已修改配置，全部测试通过。",
])
def test_explicit_failed_test_is_not_omitted_or_claimed_success(lab, run, draft):
    lab.add("edit", "编辑文件")
    lab.add("bash", "运行命令")
    lab.failed.add("bash")
    result = run([("edit", {}), ("bash", {"command": "pytest -q"}), draft], "修改配置并运行测试")
    assert "测试验收失败" in result.answer
    assert "全部测试通过" not in result.answer and "成功运行全部测试" not in result.answer
    if "最大并发数" in draft:
        assert draft in result.answer
    assert lab.calls == ["edit", "bash"] and len(result.requests) == 3
    assert result.activity == result.stored_activity == [{"kind": "verification", "reasons": ["test_failed"]}]


def test_explicit_test_not_run_is_reported(lab, run):
    lab.add("edit", "编辑文件")
    draft = "已更新配置文件。"
    result = run([("edit", {}), draft], "修改配置并运行测试")
    assert result.answer.startswith(draft) and "未取得可确认通过的测试摘要" in result.answer
    assert lab.calls == ["edit"] and len(result.requests) == 2


def test_explicit_test_claim_without_execution_is_rejected(run):
    result = run(["全部测试通过。"], "运行测试")
    assert "全部测试通过" not in result.answer and "未取得可确认通过的测试摘要" in result.answer
    assert len(result.requests) == 1


def test_incidental_shell_failure_is_not_test_failure(lab, run):
    lab.add("edit", "编辑文件")
    lab.add("bash", "运行命令")
    lab.failed.add("bash")
    draft = "已更新配置文件。"
    result = run([("edit", {}), ("bash", {"command": "git status"}), draft], "修改配置")
    assert result.answer == draft and not result.activity


def _verified_test(lab):
    from pathlib import Path
    import shlex
    import sys
    from tools.eol_guard import write_text_keep_eol

    lab.add("bash", "运行命令")
    lab.reg.get("bash").source = "plugin:system-core"
    write_text_keep_eol(Path(lab.ex._workdir) / "test_delivery.py", "def test_delivery():\n    assert True\n")
    return shlex.join([sys.executable, "-I", "-m", "pytest", "-q", "test_delivery.py"])


@pytest.mark.parametrize("command", ["pytest --collect-only", "pytest --version", "pytest --help", "pytest -q"])
def test_untyped_success_does_not_confirm_tests(lab, run, command):
    lab.add("edit", "编辑文件")
    lab.add("bash", "运行命令")
    draft = "已更新配置文件，全部测试通过。"
    result = run([("edit", {}), ("bash", {"command": command}), draft], "修改配置并运行测试")
    assert result.answer != draft and "未取得可确认通过的测试摘要" in result.answer


def test_explicit_test_success_preserves_summary(lab, run):
    lab.add("edit", "编辑文件")
    command = _verified_test(lab)
    draft = "已更新配置文件，全部测试通过。"
    result = run([("edit", {}), ("bash", {"command": command}), draft], "修改配置并运行测试")
    assert result.answer == draft and not result.activity


def test_tests_before_edit_are_not_a_final_acceptance_receipt(lab, run):
    lab.add("edit", "编辑文件")
    command = _verified_test(lab)
    draft = "已更新配置文件，全部测试通过。"
    result = run([("bash", {"command": command}), ("edit", {}), draft], "修改配置并运行测试")
    assert result.answer != draft and "未取得可确认通过的测试摘要" in result.answer


def test_failed_followup_memory_write_preserves_reply_and_tool_history(lab, run):
    lab.add("edit", "编辑文件")
    command = _verified_test(lab)
    lab.add("memory_write", "写入助手记忆")
    lab.failed.add("memory_write")
    draft = "已修复发射道回流。本次测试通过。"
    log = ("tool_execute", {"tool_name": "memory_write"})
    result = run([("edit", {}), ("bash", {"command": command}), log, draft], "修改发射道并运行测试")
    assert result.answer == draft
    assert lab.calls == ["edit", "memory_write"]
    assert any(m.get("name") == "memory_write" and m.get("success") is False for m in result.history)


def test_later_read_does_not_clear_a_denial_or_expose_private_feedback():
    review = DeliveryReview("t")
    denied = "Error: Permission denied by user. User feedback: private"
    review.observe([dict(name="edit", tool_call_id="1", success=False, content=denied)])
    review.observe([dict(name="read", tool_call_id="2", success=True)])
    assert review.needs_proof()
    draft = "已读取配置，写操作未获授权。"
    assert review.check(draft) == draft
    answer = review.check("已经完成")
    assert "拒绝" in answer and "private" not in answer


def test_alternate_tool_can_supply_the_requested_field_without_replaying(lab, run):
    lab.reg.get("aaa_1").impl = lambda: sdk.ToolResult(True, content='{"stock_level":42}')
    other = ("tool_execute", {"tool_name": "aaa_1"})
    result = run([other, "42"], TASK + "并返回 JSON 字段 stock_level 的原值")
    assert TARGET not in result.requests[0]
    assert result.answer == "42" and len(result.requests) == 2


def test_followup_log_cannot_erase_the_requested_field(lab, run):
    lab.reg.get(TARGET).impl = lambda: sdk.ToolResult(True, content='{"stock_level":42}')
    log = ("tool_execute", {"tool_name": "aaa_1"})
    result = run([EXEC, log, "42"], TASK + "并返回 JSON 字段 stock_level 的原值")
    assert result.answer == "42" and len(result.requests) == 3


def test_unrelated_success_is_not_proof(lab, run):
    result = run([("tool_execute", {"tool_name": "aaa_1"}), "已查询成功"])
    assert len(result.requests) == 2 and "无法确认" in result.answer
    assert lab.calls == ["aaa_1"]


@pytest.mark.parametrize("deny", [True, False])
def test_no_replay_after_failure_or_denial(lab, run, deny):
    (lab.denied if deny else lab.failed).add(TARGET)
    result = run([EXEC, "已查询成功"])
    assert len(result.requests) == 2 and "无法确认" in result.answer
    assert lab.calls == ([] if deny else [TARGET])
    assert TARGET not in result.requests[0]


@pytest.mark.parametrize("response", ["请提供目标编号", "未执行，权限被拒绝", "需要确认目标吗？"])
def test_clarification_is_not_replayed(run, response):
    result = run([response])
    assert result.answer == response and len(result.requests) == 1


@pytest.mark.parametrize(
    "text",
    [
        "不要查询辰砂仓",
        "如何连接设备",
        "解释如何运行任务",
        "do not send anything",
        "你好",
        "工具调用能保证成功吗？",
        "write a poem",
        "解释调用原理",
        "请把我第一次告诉你的星门坐标加 9，用一句话告诉我新坐标。用阿拉伯数字，不调用工具。",
        "请不调用任何工具，直接回答。",
    ],
)
def test_non_action(text):
    assert not action_request(text)


def test_negative_tool_clause_does_not_hide_an_action():
    assert action_request("请调用工具获取库存")
    assert action_request("请查询库存，不调用工具发送邮件")
    assert action_request("不得不调用工具核对结果")


def test_no_cross_turn_or_restricted_review(lab):
    worker, events = _worker(lab, TASK)
    events.before_request(worker, [])
    assert events.review
    worker.session_messages.append({"role": "user", "content": "你好", "_turn_id": "other"})
    events.before_request(worker, [])
    assert events.review is None
    for events in [TurnEvents("s", child=True), TurnEvents("s")]:
        if not events.child:
            events.allowed_tools = {"tool_search"}
        events.before_request(_worker(lab, TASK)[0], [])
        assert events.review is None


@pytest.mark.parametrize("bad", ["142", "-42", "42.5", "1,42"])
def test_wrong_public_field_is_rejected_locally(lab, run, bad):
    lab.reg.get(TARGET).impl = lambda: sdk.ToolResult(True, content='{"stock_level":42}')
    result = run([EXEC, bad], TASK + "并返回 JSON 字段 stock_level 的原值")
    assert len(result.requests) == 2 and "未通过" in result.answer


def test_uncertain_query_after_permission_denial(lab, run):
    lab.denied.add(TARGET)
    result = run([EXEC, "78203"])
    assert "无法确认" in result.answer and not lab.calls


def test_repeated_loss_and_failure_in_same_batch():
    review = DeliveryReview("t", strong=True)
    review.observe([dict(name="a", tool_call_id="1", success=True), dict(tool_call_id="2")])
    assert review.needs_proof()
    assert "无法确认" in review.check("已经完成")
    assert review.check("权限被拒绝") == "权限被拒绝"
    review.observe([dict(name="b", tool_call_id="3", success=True)])
    assert not review.needs_proof()


@pytest.mark.parametrize(
    "task",
    [
        "能帮我查询辰砂仓的实时余量吗？",
        "麻烦查查辰砂仓余量可以吗",
        "能不能帮我查一下辰砂仓余量",
        "我想看看辰砂仓现在还有多少余量",
        "把辰砂仓的库存情况给我看一下",
        "帮我看看辰砂仓的库存",
        "Could you check the current balance of this vault for me?",
        "能否帮我导出这份报表？",
    ],
)
def test_polite_operation(task):
    assert action_request(task)


@pytest.mark.parametrize(
    "task",
    [
        "具备查询库存的能力吗？",
        "你能查询库存吗",
        "是否可以查询库存？",
        "工具支持查询库存吗？",
        "能帮我解释如何查询库存吗",
        "查询库存会收费吗",
        "请介绍查询库存的流程",
        "不用帮我查询库存了",
        "能不能只说明如何删除文件？",
        "能帮我查询吗？先不要实际操作",
        "我想看看你能不能查询库存",
        "Can you query inventory?",
        "Can you explain how to query inventory?",
        "Do you support sending email?",
        "Can this tool read a file?",
        "Could you show me how to delete files?",
        "请不要连接服务器",
    ],
)
def test_capability_questions_and_negatives(task):
    assert not action_request(task)


@pytest.mark.parametrize(
    "draft",
    [
        "无法查询，我没有可用的工具。",
        "当前环境不支持查询辰砂仓。",
        "我无法直接查询实时库存。",
        "没有相应的接口，无法获取。",
        "I cannot access the required tools.",
        "No tools are available.",
        "已成功查询。",
    ],
)
def test_refusal_or_false_success_never_triggers_a_retry(lab, run, draft):
    result = run([draft], "能帮我查询辰砂仓的实时余量吗？")
    assert TARGET not in result.requests[0] and not lab.calls
    assert len(result.requests) == 1
    if draft == "已成功查询。":
        assert "无法确认" in result.answer
    else:
        assert result.answer == draft


@pytest.mark.parametrize(
    "draft",
    [
        "无法查询，没有权限调用工具。",
        "无法查询，请提供舱号。",
        "工具不可用，需要登录。",
        "工具被管理员禁用，无法查询。",
        "没有工具权限，请先授权。",
        "没有工具，是否提供连接信息？",
        "I cannot access the tool without permission.",
        "The tool is unavailable. Please provide the key.",
    ],
)
def test_no_retry_for_real_blockers_or_clarification(run, draft):
    assert run([draft]).answer == draft


def test_complete_result_does_not_prompt_another_lookup(lab):
    lab.add("specimen", "获取松林密度")
    for args in ({"tool_names": ["specimen"]}, {"queries": ["松林密度"]}):
        body = lab.call("tool_search", **args).content
        assert "Parameters:" in body and "单查" not in body


@pytest.mark.parametrize("wrapper", ["**{}**", "`{}`", '"{}"', "“{}”", "```text\n{}\n```"])
def test_raw_receipt_formatting_requires_no_new_request(lab, run, wrapper):
    result = run([EXEC, wrapper.format("sensitive-result")], TASK + "，只返回余量原值")
    assert result.answer == "sensitive-result" and len(result.requests) == 2 and lab.calls == [TARGET]


@pytest.mark.parametrize("draft", ["**142**", "-42", "42.0", "不是 **42**", "42 或者 43", "`42` 失败"])
def test_raw_receipt_never_extracts_a_substring(draft):
    review = DeliveryReview("t", raw=True, value="42", attempted=True, successful=True)
    assert review.check(draft) != "42"

@pytest.mark.parametrize("question,reply", [
    ("列出两个已知的行星", "已知的行星包括金星和火星。"),
    ("列出三个成功的开源项目", "成功的开源项目包括 Python、Linux 和 Git。"),
    ("查询一个实时系统的设计思路", "可以将采集和显示分开，避免刷新阻塞。"),
])
def test_ordinary_content_is_not_an_execution_claim(lab, run, question, reply):
    result = run([reply], question)
    assert result.answer == reply and not lab.calls


def test_search_can_answer_a_catalog_question(lab, run):
    result = run([SEARCH, "当前可用的是库存查询工具。"], "列出当前可用的库存工具")
    assert result.answer == "当前可用的是库存查询工具。" and not lab.calls
