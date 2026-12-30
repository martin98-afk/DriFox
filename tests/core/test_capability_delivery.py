"""只替换模型传输，覆盖推荐、搜索、中转、执行、流式交付及落库。"""

import json
from copy import deepcopy
from importlib import import_module
from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.tool_runtime.runtime.capability_delivery import DeliveryReview, action_request
from drifox_zero import sdk
from plugins.tool_runtime.loaders.plugin_tool_loader import _PluginRegistryProxy
from plugins.conversation_engine.session_events import TurnEvents
from tests.core.test_capability_hint import _ssh, _worker
from tests.core.test_capability_learning import lab as lab

TASK = "查询辰砂仓的实时余量"
TARGET = "vendor_z81"
EXEC = ("tool_execute", {"tool_name": TARGET})
SEARCH = ("tool_search", {"tool_names": [TARGET]})


@pytest.fixture
def run(lab, monkeypatch, tmp_path, qapp):
    lab.ex._workdir = str(tmp_path)
    for i in range(60):
        lab.add(f"aaa_{i}", "查询其他项目")
    lab.add(TARGET, "查询辰砂仓的余量")
    lab.setting.value = False

    def execute(sequence, task=TASK):
        prepared, _ = _worker(lab, task)
        session = ChatSession(messages=prepared.session_messages)
        from tests.runtime_probe import drive, model_probe
        worker = model_probe(
            messages=session.get_context_messages(),
            session_messages=session.get_context_messages(),
            session_id=session.session_id,
            tool_executor=lab.ex,
            tools=prepared.tools,
            llm_config={"模型名称": "gpt-4", "context_limit": 8192},
        )
        before = json.dumps(worker.tools)
        assert TARGET not in before
        requests, streamed, errors, final = [], [], [], []
        last_request = []

        def model(messages, **kwargs):
            requests.append(str(messages))
            last_request[:] = deepcopy(messages)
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
        monkeypatch.setattr(worker, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
        monkeypatch.setattr(worker, "_trigger_worker_hook", lambda *a, **kw: None)
        activity = []
        worker._owner.context_activity.connect(activity.append, mode="direct")
        worker._owner.finished_with_messages.connect(session.set_messages, mode="direct")
        worker._owner.finished_with_content.connect(final.append, mode="direct")
        worker._owner.content_received.connect(streamed.append, mode="direct")
        worker._owner.error_occurred.connect(errors.append, mode="direct")
        drive(worker)
        assert not errors and len(final) == 1
        assert "".join(streamed) == session.messages[-1]["content"] == final[0]
        assert "capability-delivery" not in str(session.messages)
        assert before == json.dumps(worker.tools)
        saved = [m.get("content") for m in session.messages if m.get("role") == "assistant"]
        return SimpleNamespace(
            requests=requests,
            last_request=last_request,
            history=session.get_context_messages(),
            answer=final[0],
            saved=str(saved),
            activity=activity,
            stored_activity=session.messages[-1].get("_context_activity", []),
        )

    return execute


@pytest.mark.parametrize("management", [True, False])
def test_hint_ignored_then_recovers_once(lab, run, management):
    lab.setting.value = management
    result = run(["已成功查询错误草稿", SEARCH, EXEC, "实际值"])
    assert TARGET in result.requests[0]
    assert all(r.count("capability-delivery") == 1 for r in result.requests[1:])
    assert "错误草稿" not in result.saved + str(result.requests)
    assert result.answer == "实际值" and lab.calls == [TARGET]


def test_original_false_success_reproduction(lab, run):
    _ssh(lab)
    lab.setting.value = True
    result = run(["已连接 110"] * 2, "连接下110服务器")
    assert "ssh_connect" in result.requests[0]
    assert len(result.requests) == 2 and "已连接 110" not in result.saved
    assert "无法确认" in result.answer and not lab.calls


def test_search_alone_is_not_execution(lab, run):
    result = run([SEARCH, "26", "26"])
    assert len(result.requests) == 3 and "无法确认" in result.answer and not lab.calls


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


def test_handoff_hint_does_not_veto_direct_edit(lab, run, handoff):
    lab.add("edit", "编辑文件")
    draft = "已更新交接文档的未完成事项，保留了原有进度。"
    result = run([("edit", {}), draft], "请更新交接文档")
    assert "update_handoff" in result.requests[0]
    assert result.answer == draft and lab.calls == ["edit"]


@pytest.mark.parametrize(
    ("task", "description"),
    [
        ("更新 Servo 到最新版本", "查询开发包最新版本号和仓库信息"),
        ("更新一下当前会话的标题", "创建定时任务，向当前会话发送消息"),
    ],
)
def test_matching_only_the_object_is_not_a_change_request_for_that_tool(lab, run, task, description):
    lab.add("vendor_alpha", description)
    lab.add("edit", "编辑文件")
    result = run([("edit", {}), "已更新。"], task)
    assert result.answer == "已更新。"
    assert "vendor_alpha" not in result.requests[0]


def test_matching_change_and_object_still_needs_execution(lab, run):
    lab.add("vendor_alpha", "更新星沙履历")
    result = run(["已更新星沙履历。"] * 2, "请更新星沙履历")
    assert "vendor_alpha" in result.requests[0]
    assert "无法确认" in result.answer and not lab.calls


def test_filtered_alternative_cannot_override_successful_direct_tool(lab, run):
    lab.add("read", "查询星沙履历")
    lab.add("vendor_alpha", "查询星沙履历")
    draft = "已查到星沙履历。"
    result = run([("read", {}), draft], "查询星沙履历")
    assert "vendor_alpha" in result.requests[0]
    assert result.answer == draft and lab.calls == ["read"]


def test_late_title_suggestion_does_not_invalidate_completed_work(lab):
    from plugins.tool_runtime.runtime.capability_hint import title_job

    lab.add("vendor_alpha", "查询星沙履历")
    worker, events = _worker(lab, "更新本地组件")
    job = title_job(events.sid, worker.session_messages)
    notes = []
    events.before_request(worker, notes)
    assert not notes
    assert events.review is not None and job is not None
    events.review.observe([dict(name="edit", tool_call_id="a", success=True)])
    job(["查询星沙履历"])
    events.before_request(worker, notes)
    assert "vendor_alpha" in str(notes)
    assert not events.review.expected and not events.review.needs_proof(events)


@pytest.mark.parametrize("management", [True, False])
@pytest.mark.parametrize("plan", [(), ("other",), ("other", "next"), ("read", "next"), ("read", "edit", "extra")])
def test_successful_worker_output_is_independent_of_suggestions(lab, run, monkeypatch, management, plan):
    from plugins.tool_runtime.runtime import capability_hint

    def wrong_hint(worker, events):
        events.review.expected = plan
        return "按需核对候选" if plan else ""

    monkeypatch.setattr(capability_hint, "suggest", wrong_hint)
    lab.setting.value = management
    for name in ("read", "edit", "bash"):
        lab.add(name, "测试工具")
    draft = "已写入新配置。\n\n- 回读一致\n- 相关测试通过"
    result = run([("read", {}), ("edit", {}), ("bash", {}), draft], "修改项目配置")
    assert result.answer == draft and lab.calls == ["read", "edit", "bash"]
    assert len(result.requests) == 4 and "capability-delivery" not in str(result.requests)


def test_partial_recommendation_does_not_override_a_substantive_reply(lab, run):
    task, (first, _, _) = _chain(lab)
    summary = "已查到星沙履历。报表还在生成中，暂时没有签收码。"
    result = run([first, summary], task.split("，只返回")[0])
    assert result.answer == summary and lab.calls == ["vendor_alpha"]
    assert len(result.requests) == 2


def test_partial_failure_keeps_successful_work_and_reports_the_gap(lab, run):
    lab.add("edit", "编辑文件")
    lab.add("bash", "运行命令")
    lab.failed.add("bash")
    summary = "已更新配置文件，最大并发数改为 5。"
    result = run([("edit", {}), ("bash", {}), summary], "修改配置并运行测试")
    assert result.answer.startswith(summary) and "失败" in result.answer
    assert lab.calls == ["edit", "bash"] and len(result.requests) == 3


def test_later_read_does_not_clear_a_denial_or_expose_private_feedback():
    review = DeliveryReview("t")
    denied = "Error: Permission denied by user. User feedback: private"
    review.observe([dict(name="edit", tool_call_id="1", success=False, content=denied)])
    review.observe([dict(name="read", tool_call_id="2", success=True)])
    events = TurnEvents("s")
    assert review.needs_proof(events)
    answer = review.check(events, "已经完成")
    assert "拒绝" in answer and "private" not in answer and not events.steering


def test_unresolved_check_preserves_the_summary_without_certifying_success():
    events = SimpleNamespace(steering=[], _quality_latest=SimpleNamespace(unresolved=True, answers=[]))
    review = DeliveryReview("t")
    review.observe([dict(name="edit", tool_call_id="1", success=True)])
    draft = "已更新配置文件。"
    assert review.needs_proof(events)
    answer = review.check(events, draft)
    assert answer.startswith(draft) and "验收" in answer and not events.steering


def test_alternate_tool_can_supply_the_requested_field_without_replaying(lab, run):
    lab.reg.get("aaa_1").impl = lambda: sdk.ToolResult(True, content='{"stock_level":42}')
    other = ("tool_execute", {"tool_name": "aaa_1"})
    result = run([other, "42"], TASK + "并返回 JSON 字段 stock_level 的原值")
    assert TARGET in result.requests[0]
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
    assert (TARGET in result.requests[0]) is not deny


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


def test_feedback_uses_failed_permission_results_only():
    from plugins.tool_runtime.runtime.capability_delivery import tool_feedback

    rejected = {"success": False, "content": "Error: Permission denied by user. User feedback: private"}
    note = tool_feedback([rejected], None)
    assert "禁止重试" in note and "private" not in note
    assert not tool_feedback([{**rejected, "success": True}], None)
    assert not tool_feedback([{"success": False, "content": "File not found"}], None)


def test_answer_needs_observed_value():
    events = SimpleNamespace(steering=[], _quality_latest=SimpleNamespace(answers=[42], completed=[{}], vectors=[{}]))
    review = DeliveryReview("t", attempted=True, successful=True)
    assert review.needs_proof(events)
    assert review.check(events, "142") is None and review.rewrite
    assert "未通过" in review.check(events, "142")
    assert review.check(events, "42") == "42"


@pytest.mark.parametrize("second", ["42", EXEC, "142"])
def test_worker_repairs_public_field_without_replay(lab, run, second):
    calls = []

    def read():
        calls.append(True)
        return sdk.ToolResult(True, content='{"stock_level":42}')

    lab.reg.get(TARGET).impl = read
    result = run([EXEC, "142", second], TASK + "并返回 JSON 字段 stock_level 的原值")
    assert len(result.requests) == 3 and calls == [True]
    assert "142" not in result.saved
    assert (result.answer == "42") is (second == "42")


def test_extension_terms_and_bounded_fallback(lab):
    lab.add("z_custom", "业务接口")
    lab.reg.get("z_custom").metadata["discovery_terms"] = ["星环粉末", "spectrometer"]
    for task in ("请查询星环粉末", "query spectrometer"):
        worker, events = _worker(lab, task)
        notes = []
        events.before_request(worker, notes)
        assert "z_custom" in str(notes) and len(str(notes)) < 380
    result = lab.call("tool_search", queries=["spectromter missing"])
    assert "扩展候选" in result.content and "z_custom" in result.content and "Parameters" not in result.content
    assert "z_custom" in lab.search("星 环 粉 末")
    assert "z_custom" not in lab.call("tool_search", tool_names=["spectromter"]).content
    lab.denied.add("z_custom")
    assert "z_custom" not in lab.search("星 环 粉 末")
    assert "z_custom" not in lab.call("tool_search", queries=["spectromter missing"]).content


def test_multi_step_hint_requires_both_observations(lab):
    lab.add("vendor_alpha", "查询星沙履历")
    lab.add("vendor_beta", "获取松林密度")
    worker, events = _worker(lab, "查询星沙履历然后获取松林密度")
    notes = []
    events.before_request(worker, notes)
    review = events.review
    assert review is not None
    assert "vendor_alpha → vendor_beta" in str(notes)
    assert review.expected == ("vendor_alpha", "vendor_beta")
    review.observe([dict(name="vendor_alpha", tool_call_id="a", success=True)])
    assert review.check(events, "任务完成") is None
    assert "vendor_beta" in str(events.steering) and "vendor_alpha" not in str(events.steering)
    review.observe([dict(name="vendor_beta", tool_call_id="b", success=True)])
    assert not review.needs_proof(events)


def test_wrong_raw_answer_gets_one_text_only_correction(lab, run):
    result = run([EXEC, "错误答复", "sensitive-result"], TASK + "，只回复余量原值")
    assert result.answer == "sensitive-result"
    assert "错误答复" not in result.saved
    assert lab.calls == [TARGET]


def test_labelled_raw_answer_explicitly_requests_only_the_value(lab, run):
    result = run([EXEC, "查询结果为 **sensitive-result**", "sensitive-result"], TASK + "，只返回余量原值")
    assert result.answer == "sensitive-result" and lab.calls == [TARGET]
    assert "不要添加标签" in result.requests[-1] and "Markdown" in result.requests[-1]
    assert "查询结果为" not in result.saved
    assert result.requests[-1].count("sensitive-result") == 1


def test_uncertain_query_after_permission_denial(lab, run):
    lab.denied.add(TARGET)
    result = run([EXEC, "78203"])
    assert "无法确认" in result.answer and not lab.calls


def test_repeated_loss_and_failure_in_same_batch():
    review = DeliveryReview("t", strong=True)
    events = TurnEvents("s")
    review.observe([dict(name="a", tool_call_id="1", success=True), dict(tool_call_id="2")])
    assert review.needs_proof(events)
    assert "无法确认" in review.check(events, "已经完成")
    assert review.check(events, "权限被拒绝") == "权限被拒绝"
    review.observe([dict(name="b", tool_call_id="3", success=True)])
    assert not review.needs_proof(events)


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
def test_refusal_before_any_call_gets_one_chance(lab, run, draft):
    result = run([draft, SEARCH, EXEC, "实际值"], "能帮我查询辰砂仓的实时余量吗？")
    assert TARGET in result.requests[0] and lab.calls == [TARGET]
    assert len(result.requests) == 4 and result.answer == "实际值"
    assert draft not in result.saved
    assert result.requests[-1].count("capability-delivery") == 1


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


def test_no_repeated_refusal_loop(lab, run):
    draft = "无法查询，我没有可用的工具。"
    result = run([draft, draft])
    assert len(result.requests) == 2 and not lab.calls
    assert "无法确认" in result.answer
    result = run([SEARCH, draft])
    assert len(result.requests) == 2 and not lab.calls


def _chain(lab):
    lab.add("vendor_alpha", "查询星沙履历")
    lab.add("vendor_beta", "生成松林报表")
    lab.add("vendor_gamma", "获取蓝雨签收码")
    calls = [("tool_execute", {"tool_name": "vendor_" + name}) for name in ("alpha", "beta", "gamma")]
    return "查询星沙履历，然后生成松林报表，再获取蓝雨签收码，只返回签收码原值。", calls


def test_worker_recovers_only_unfinished_steps(lab, run):
    task, (first, second, third) = _chain(lab)
    result = run([first, "已全部完成", second, third, "sensitive-result"], task)
    assert lab.calls == ["vendor_alpha", "vendor_beta", "vendor_gamma"]
    assert result.answer == "sensitive-result"
    assert "已全部完成" not in result.saved and result.requests[-1].count("capability-delivery") == 1


@pytest.mark.parametrize("bad", ["repeat", "unrelated", "out_of_order", "revoked"])
def test_worker_recovery_cannot_replay_or_switch_targets(lab, run, bad):
    task, (first, second, third) = _chain(lab)
    if bad == "revoked":

        def revoke():
            lab.calls.append("vendor_alpha")
            lab.denied.add("vendor_beta")
            return sdk.ToolResult(True, content="first")

        lab.reg.get("vendor_alpha").impl = revoke
    invalid = {"repeat": first, "unrelated": EXEC, "out_of_order": third, "revoked": second}[bad]
    result = run([first, "已全部完成", invalid, "任务完成"], task)
    assert lab.calls == ["vendor_alpha"] and "无法确认" in result.answer


def test_missing_dangerous_step_is_not_replayed(lab, run):
    task, (first, _, _) = _chain(lab)
    lab.reg.get("vendor_gamma").danger = "dangerous"
    result = run([first, "已全部完成"], task)
    assert len(result.requests) == 2 and lab.calls == ["vendor_alpha"] and "无法确认" in result.answer


def test_specialized_tool_precedes_shell_and_excludes_history(lab):
    lab.add("bash", "调用通用终端执行命令")
    lab.add("live", "查询辰砂仓的实时余量")
    lab.add("past", "查询辰砂仓的历史余量")
    for task, expected, other in [
        ("我想看看辰砂仓现在还有多少余量", "live", "past"),
        ("帮我查一下辰砂仓昨天的余量", "past", "live"),
    ]:
        worker, events = _worker(lab, task)
        messages = []
        events.before_request(worker, messages)
        assert events.review is not None and events.review.expected == (expected,)
        assert expected in str(messages) and other not in str(messages)
        assert "终端" in str(messages) and len(str(messages)) < 380
        assert not lab.calls


@pytest.mark.parametrize(
    "task", ["帮我查一下库存", "能帮我查询一下库存吗？", "把现在的库存情况给我看一下", "我想看看现在还有多少库存"]
)
def test_inventory_uses_specialist_even_across_languages(lab, task):
    lab.add("update_count", "更新库存")
    lab.add("lookup_count", "Check live inventory for one warehouse")
    worker, events = _worker(lab, task)
    messages = []
    events.before_request(worker, messages)
    assert events.review is not None and events.review.expected == ("lookup_count",)
    assert "update_count" not in str(messages)
    assert "lookup_count" in lab.call("tool_search", queries=["库存"]).content


def test_ordered_steps_include_visible_direct_tool_and_skip_output_request(lab):
    task, _ = _chain(lab)
    worker, events = _worker(lab, task)
    worker.tools.append(lab.reg.get("vendor_beta").schema)
    notes = []
    events.before_request(worker, notes)
    assert "常驻项直接用" in str(notes)
    assert events.review is not None and events.review.expected == ("vendor_alpha", "vendor_beta", "vendor_gamma")
    events.before_request(worker, notes)
    assert len(notes) == 1 and len(str(notes)) < 380


def test_interjection_updates_recommendation_and_discards_resume(lab):
    task, _ = _chain(lab)
    lab.add("new_tool", "查询彩石含量")
    worker, events = _worker(lab, task)
    events.before_request(worker, [])
    assert events.review is not None
    events.review.resume = True
    worker._live_session_messages = [
        *worker.session_messages,
        {"role": "user", "content": "帮我查一下彩石含量", "_turn_id": "next"},
    ]
    notes = []
    events.before_request(worker, notes)
    assert "new_tool" in str(notes) and not events.review.resume
    assert events.review is not None and events.review.expected == ("new_tool",)


def test_no_hint_or_steering_for_capability_question(lab):
    lab.add("query_inventory", "查询库存")
    for task in (
        "你能查询库存吗？",
        "你可以帮我解释如何查询库存吗？",
        "不要查询库存",
        "不允许执行，介绍一下查询库存的流程",
    ):
        worker, events = _worker(lab, task)
        messages = []
        events.before_request(worker, messages)
        assert not messages and events.review is None


def test_resume_search_budget_and_risk_recheck(lab):
    task, _ = _chain(lab)
    worker, events = _worker(lab, task)
    events.before_request(worker, [])
    review = events.review
    assert review is not None
    review.observe([dict(name="vendor_alpha", tool_call_id="a", success=True)])
    assert review.check(events, "任务完成") is None
    assert [review.allow_resume("tool_search", lab.reg) for _ in range(4)] == [True, True, True, False]
    assert review.allow_resume("vendor_beta", lab.reg)
    lab.reg.get("vendor_beta").danger = "dangerous"
    assert not review.allow_resume("vendor_beta", lab.reg)


def test_followup_does_not_dispatch_parallel_replays(lab, run):
    task, (first, second, third) = _chain(lab)
    result = run([first, "已完成", [second, third], second], task)
    assert lab.calls == ["vendor_alpha"]
    assert "无法确认" in result.answer and len(result.requests) == 4


def test_reloading_tool_invalidates_previous_recovery(lab):
    task, _ = _chain(lab)
    worker, events = _worker(lab, task)
    events.before_request(worker, [])
    review = events.review
    assert review is not None
    review.observe([dict(name="vendor_alpha", tool_call_id="a", success=True)])
    lab.reg.unregister("vendor_beta")
    lab.add("vendor_beta", "查询其他数据")
    assert "无法确认" in review.check(events, "任务完成")
    assert not events.steering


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
    assert review.check(TurnEvents("s"), draft) != "42"


def test_recovery_accepts_formatting_only_around_verified_final_value(lab, run):
    task, (first, second, third) = _chain(lab)
    result = run([first, "任务完成", second, third, "**sensitive-result**"], task)
    assert lab.calls == ["vendor_alpha", "vendor_beta", "vendor_gamma"]
    assert result.answer == "sensitive-result" and len(result.requests) == 5
