"""主对话直调及无 checks 检索的自动验收，全部使用临时目录。"""

import json
import shlex
import sys
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.tool_runtime.runtime import capability_quality as quality
from drifox_zero import sdk
from plugins.tool_runtime.loaders.plugin_tool_loader import _PluginRegistryProxy
from plugins.conversation_engine.session_events import TurnEvents
from tests.core.test_capability_learning import lab as lab


@pytest.fixture
def direct(lab, tmp_path):
    lab.ex._workdir = str(tmp_path)
    lab.ex._current_agent_name = lambda *_: "assistant"
    for name in ("file_tools", "terminal_tools"):
        import_module("plugins.system-core.tools." + name).register(_PluginRegistryProxy(lab.reg, "system-core"))

    def start(text):
        lab.turn()
        lab.events = lab.ctx["_session_events"] = TurnEvents("session-A")
        lab.session = ChatSession()
        lab.session.add_user_message(text, _turn_id="turn")
        lab.worker = SimpleNamespace(
            session_messages=lab.session.messages,
            tool_executor=lab.ex,
            tools=lab.reg.schemas(),
            _append_to_api_cache=Mock(),
        )
        lab.notes = []
        lab.events.before_request(lab.worker, lab.notes)

    def invoke(tool, **args):
        cid = f"private-call-{len(lab.session.messages)}"
        result = lab.ex.execute(tool, args, call_id=cid, hook_context=lab.ctx)
        lab.session.messages.append({"role": "tool", "tool_call_id": cid, "name": tool, "content": "private-result"})
        lab.events.before_request(lab.worker, lab.notes)
        return result

    def deliver(text="交付"):
        quality.deliver(lab.events, lab.session.messages, text)
        return lab.latest_sample()

    lab.start, lab.invoke, lab.deliver = start, invoke, deliver
    return lab


def test_direct_write_readback_does_not_require_tool_search(direct, tmp_path):
    direct.start("新建 result.txt 内容为“唯一内容”")
    assert direct.invoke("write", path="result.txt", content="唯一内容", description="写入").success
    status = direct.deliver()
    assert status["ok"] and status["check"] == "verified" and status["complete"] and status["delivered"]
    assert (tmp_path / "result.txt").read_text() == "唯一内容"
    assert len(direct.notes) == 1
    assert "唯一内容" not in str(direct.notes)
    for private in ("唯一内容", "result.txt", "private-call", "private-result"):
        assert private.encode() not in direct.path.read_bytes()


@pytest.mark.parametrize("with_search", [False, True])
def test_bad_disk_write_detected_without_declared_check_and_repaired_once(direct, monkeypatch, with_search):
    direct.start("创建 proof.txt 内容包含“ok”")
    if with_search:
        direct.search("创建文件")
    engine = import_module("plugins.system-core.tools.file_tools")._edit_engine
    with monkeypatch.context() as mp:
        noop = Mock()
        mp.setattr(engine, "_write", noop)
        assert direct.invoke("write", path="proof.txt", content="ok", description="保存").success
        noop.assert_called_once()
    assert direct.latest_sample()["check"] == "write_mismatch"
    assert "回读" in str(direct.notes)
    assert direct.invoke("write", path="proof.txt", content="ok", description="修正").success
    assert direct.deliver()["complete"]
    assert len(direct.notes) == 2


@pytest.mark.parametrize("name", ["edit", "multi_edit"])
def test_edit_reference_verifies_persisted_bytes(direct, name, monkeypatch, tmp_path):
    (tmp_path / "file.txt").write_bytes(b"before\r\n")
    direct.start("修改现有文件" if name == "edit" else "同一文件多处替换")
    assert direct.invoke("read", path="file.txt").success
    args = {"oldString": "before", "newString": "after"}
    engine = import_module("plugins.system-core.tools.file_tools")._edit_engine
    monkeypatch.setattr(engine, "_write", lambda *a, **kw: None)
    result = direct.invoke(name, path="file.txt", description="替换", **(args if name == "edit" else {"edits": [args]}))
    assert result.success and direct.latest_sample()["check"] == "write_mismatch"
    assert (tmp_path / "file.txt").read_bytes() == b"before\r\n"


def test_plain_write_and_command_never_certify_the_whole_objective(direct):
    direct.start("创建配置文件")
    assert direct.invoke("write", path="app.txt", content="value", description="测试").success
    sample = direct.deliver()
    assert sample["check"] == "observed" and not sample["complete"] and not direct.notes
    direct.start("检查 Git 状态")
    assert direct.invoke("bash", command="echo done", description="测试").success
    sample = direct.deliver()
    assert sample["check"] == "observed" and not sample["complete"] and not direct.notes


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
def test_actual_pytest_swallowed_failure_then_green(direct, tmp_path):
    test = tmp_path / "test_math.py"
    test.write_bytes(b"def test_math(): assert 1+1==3\n")
    direct.start("运行单元测试")
    command = shlex.quote(sys.executable) + " -m pytest -q test_math.py"
    bad = direct.invoke("bash", command=command + " || true", description="验证")
    assert bad.success and bad.data["exit_code"] == 0
    assert direct.latest_sample()["check"] == "tests_failed"
    assert "测试摘要" in str(direct.notes)
    test.write_bytes(b"def test_math(): assert 1 + 1 == 2\n")
    assert direct.invoke("bash", command=command, description="复测").success
    status = direct.deliver()
    assert status["complete"] and quality.evidence(status) == "verified"
    assert "test_math" not in str(direct.notes)


@pytest.mark.parametrize("response,passed", [("总数为42", True), ("总数为142", False)])
def test_requested_public_field_checked_against_delivery(direct, response, passed):
    direct.add("totals", "查询销售总额", lambda: sdk.ToolResult(True, content='{"total":42}'))
    direct.start("返回 JSON 字段 total 的原值")
    direct.invoke("totals")
    assert "42" not in str(direct.notes)
    sample = direct.deliver(response)
    assert sample["complete"] is passed and sample["answer"] == ("included" if passed else "omitted")
    assert response.encode() not in direct.path.read_bytes()


def test_direct_sequence_reusable_by_discovery(direct):
    steps = ["新建 demo.txt 内容为“hello”", "读取 demo.txt"]
    direct.start("然后".join(steps))
    assert direct.invoke("write", path="demo.txt", content="hello", description="创建").success
    assert direct.invoke("read", path="demo.txt").success
    sample = direct.deliver()
    assert [row["key"][1] for row in sample["chain"]] == ["write", "read"]
    assert not sample["complete"]
    direct.turn()
    page = direct.search(*steps)
    assert "★ [工具] write" in page and "★ [工具] read" in page


def test_direct_learns_pinned_tool_without_metadata(direct):
    direct.add("one", "查询发票")
    direct.add("two", "查询发票")
    direct.start("查询发票")
    direct.invoke("two")
    status = direct.deliver()
    assert status["check"] == "unchecked" and not status["complete"]
    direct.turn()
    assert "[工具] two " in direct.search("查询发票", top_k=1)


@pytest.mark.parametrize("mode", ["disabled", "denied", "temp", "cancelled"])
def test_excluded_turns_do_not_learn_or_inject(direct, mode):
    direct.add("query", "查询发票")
    if mode == "disabled":
        direct.setting.value = False
    elif mode == "denied":
        direct.denied.add("manage_capabilities")
    elif mode == "temp":
        direct.ex._backend = SimpleNamespace(
            get_current_session=lambda sid: SimpleNamespace(is_temp=True),
            get_session_workdir=lambda sid: "/wd",
            hook_manager=None,
        )
    direct.start("查询发票")
    if mode == "cancelled":
        direct.ctx["_cancelled"] = lambda: True
    direct.failed.add("query")
    direct.invoke("query")
    assert not direct.path.exists() and not direct.notes


def test_previous_missed_answer_is_recalled_once_with_no_search(direct):
    direct.add("totals", "查询销售总额", lambda: sdk.ToolResult(True, content='{"total":42}'))
    task = "返回 JSON 字段 total 的原值"
    direct.start(task)
    direct.invoke("totals")
    assert direct.deliver("142")["answer"] == "omitted"
    direct.start(task)
    direct.events.before_request(direct.worker, direct.notes)
    assert len(direct.notes) == 1 and "未找到原值" in str(direct.notes)
    direct.invoke("totals")
    assert direct.deliver("42")["complete"]
    direct.start(task)
    assert not direct.notes
    direct.events.emit("abort")
    assert direct.events.closed and direct.events._direct_task is None


@pytest.mark.parametrize(
    "path,value,reason", [("other/a.txt", "abc", "wrong_target"), ("a.txt", "extra abc", "mismatch")]
)
def test_explicit_goal_is_distinct_from_tool_arguments(direct, path, value, reason, tmp_path):
    (tmp_path / "other").mkdir()
    direct.start("新建 a.txt 内容为“abc”")
    assert direct.invoke("write", path=path, content=value, description="创建").success
    assert direct.deliver()["check"] == reason


def test_auxiliary_command_exit_keeps_failure_without_redundant_turn_note(direct):
    direct.start("修改现有文件")
    result = direct.invoke("bash", command="exit 2", description="检查环境")
    assert not result.success and result.data["exit_code"] == 2
    sample = direct.latest_sample()
    assert sample["auxiliary"] and sample["criterion"] == "exit" and sample["check"] == "error"
    assert direct.events._direct_run.unresolved and not direct.notes


def test_repeated_failing_tools_bound_correction_context(direct):
    direct.start("读取不存在的文件")
    for _ in range(20):
        assert not direct.invoke("read", path="missing.txt").success
    assert len(direct.notes) == 1 and len(str(direct.notes)) < 500
    assert "missing.txt" not in str(direct.notes)


def test_fake_image_is_not_visual_evidence(direct, tmp_path):
    (tmp_path / "sample.png").write_bytes(b"not an image")
    direct.start("查看 sample.png 图片")
    direct.invoke("read", path="sample.png")
    assert direct.deliver()["check"] in ("error", "no_image")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
def test_test_command_after_setup_empty_and_spoofed_summary(direct, tmp_path):
    direct.start("运行单元测试")
    direct.invoke("bash", command="echo 'pytest 10 passed in 0.1s'", description="准备")
    assert direct.latest_sample()["check"] == "observed" and not direct.notes
    direct.invoke("bash", command=shlex.quote(sys.executable) + " -m pytest -q || true", description="运行")
    assert direct.deliver()["check"] == "tests_empty"


def test_worker_repairs_pinned_plugin_without_search_or_checks(direct, monkeypatch, qapp):

    replies = iter(["{}", '{"total":42}'])
    direct.add("totals", "查询销售总额", lambda: sdk.ToolResult(True, content=next(replies)))
    session = ChatSession()
    session.add_user_message("返回 JSON 字段 total 的原值", _turn_id="turn")
    from tests.runtime_probe import drive, model_probe
    worker = model_probe(
        messages=session.get_context_messages(),
        session_messages=session.get_context_messages(),
        session_id=session.session_id,
        tool_executor=direct.ex,
        tools=[direct.reg.get("totals").schema],
        llm_config={"模型名称": "gpt-4", "context_limit": 8192},
    )
    requests = []
    errors = []

    def model(messages, **kwargs):
        notes = [m["content"] for m in messages if "capability-quality" in str(m.get("content"))]
        requests.append(notes)
        if len(requests) == 1 or (len(requests) == 2 and "验收未通过" in str(notes)):
            worker._current_tool_calls["0"] = {
                "id": f"c{len(requests)}",
                "type": "function",
                "function": {"name": "totals", "arguments": json.dumps({})},
            }
            return True, False
        worker._response_chunks.append("总数为42")
        worker._response_content_blocks.append({"type": "text", "text": "总数为42"})
        return False, False

    monkeypatch.setattr(worker, "_make_api_call", model)
    monkeypatch.setattr(worker, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    monkeypatch.setattr(worker, "_trigger_worker_hook", lambda *a, **kw: None)
    worker._owner.finished_with_messages.connect(session.set_messages, mode="direct")
    worker._owner.error_occurred.connect(errors.append, mode="direct")
    drive(worker)
    assert not errors
    assert len(requests) == 3 and "按原样给出" in str(requests[-1])
    assert "capability-quality" not in str(session.messages)
    # 新 worker 只拿到规范化的会话。已完成工具组的宿主反馈仍应在原位置，不能写成新用户任务。
    from plugins.conversation_engine.core.workers.prompt_feedback import restore_feedback

    session.add_user_message("再核对一次", _turn_id="next")
    history = session.get_context_messages()
    replayed = restore_feedback(worker, history)
    assert [m["content"] for m in replayed if m.get("_turn_steering")] == requests[-1]
    assert replayed[-1] == history[-1] and "capability-quality" not in str(history)
    sample = direct.latest_sample()
    assert sample["delivered"] and sample["complete"] and sample["answer"] == "included"


def test_history_exclusion_restores_full_recipe_without_changing_samples(direct):
    from plugins.tool_runtime.runtime.capability_experience import records

    assert records("{}")["total"] == 0 and not direct.path.exists()
    steps = ["新建 demo.txt 内容为“hello”", "读取 demo.txt"]
    direct.start("然后".join(steps))
    direct.invoke("write", path="demo.txt", content="hello", description="创建")
    direct.invoke("read", path="demo.txt")
    sample = direct.deliver()
    direct.turn()
    page = records("{}")
    assert page["total"] == 2
    assert "★" in direct.search(*steps)
    assert page["rows"][0]["chain"] == ["write", "read"]
    assert all(row["origin"] == "直接调用" for row in page["rows"])
    for private in ("demo.txt", "hello", "private-result", "features", "revision"):
        assert private not in str(page)
    trace = page["rows"][0]["trace"]
    assert records(json.dumps({"trace": trace, "exclude": "false"})).get("error")
    assert records(json.dumps({"trace": "0" * 32, "exclude": True})).get("error")
    for excluded in [True, False]:
        page = records(json.dumps({"trace": trace, "exclude": excluded}))
        assert all(row["excluded"] is excluded for row in page["rows"])
        assert ("★" in direct.search(*steps)) is not excluded
        assert direct.latest_sample() == sample


def test_history_exclusions_affect_reflection_and_review(direct):
    from plugins.tool_runtime.runtime.capability_experience import records

    direct.add("totals", "查询销售总额", lambda: sdk.ToolResult(True, content='{"total":42}'))
    task = "返回 JSON 字段 total 的原值"
    direct.start(task)
    direct.invoke("totals")
    direct.deliver("142")
    first = records("{}")["rows"][0]
    assert "未找到原值" in first["status"]
    assert quality.disputed_for_review(direct.ex, "session-A") == {"tool:totals"}
    records(json.dumps({"trace": first["trace"], "exclude": True}))
    assert not quality.disputed_for_review(direct.ex, "session-A")
    direct.start(task)
    assert not direct.notes
    for _ in range(9):
        direct.invoke("totals")
    assert records("{}")["more"] and len(records('{"page":2}')["rows"]) == 2


def test_direct_verified_combination_covers_both_steps_and_reuses_once(direct):
    steps = ["新建 demo.txt 内容为“hello”", "新建 backup.txt 内容为“copy”"]
    task = "然后".join(steps)
    direct.start(task)
    direct.invoke("write", path="demo.txt", content="hello", description="创建")
    direct.invoke("write", path="backup.txt", content="copy", description="创建")
    assert direct.deliver()["complete"]
    direct.start(task)
    assert "write → write" in str(direct.notes)
    direct.events.before_request(direct.worker, direct.notes)
    assert len(direct.notes) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
def test_real_failing_suite_has_specific_reason_and_no_success(direct, tmp_path):
    (tmp_path / "test_bad.py").write_bytes(b"def test_bad(): assert False\n")
    direct.start("运行单元测试")
    result = direct.invoke("bash", command=shlex.quote(sys.executable) + " -m pytest -q", description="运行")
    assert not result.success and result.data["exit_code"] != 0
    assert direct.deliver()["check"] == "tests_failed"
    assert "测试摘要" in str(direct.notes)


def test_wrong_test_file_does_not_certify_requested_suite():
    from plugins.tool_runtime.runtime.capability_acceptance import goal, infer

    target = goal("运行 pytest tests/test_a.py")
    for command in ["pytest tests/test_b.py", "pytest tests/test_a.py || true", "echo pytest 1 passed"]:
        condition = infer(target, ("tool", "bash"), {"command": command}, "plugin:system-core", "/wd")
        assert condition and not condition.targeted


def test_punctuation_and_quoted_paths_are_part_of_the_goal(direct):
    direct.start("新建 a.txt，内容为“see hello.txt, 然后保存。”")
    direct.invoke("write", path="a.txt", content="see hello.txt, 然后保存。", description="创建")
    assert direct.deliver()["complete"]


def test_setup_read_does_not_replace_answer_verification(direct, tmp_path):
    (tmp_path / "in.txt").write_bytes(b"setup")
    direct.add("totals", "查询销售总额", lambda: sdk.ToolResult(True, content='{"total":42}'))
    direct.start("返回 JSON 字段 total 的原值")
    direct.invoke("read", path="in.txt")
    direct.invoke("totals")
    assert direct.deliver("总数为42")["complete"]


def test_real_turn_change_never_reuses_previous_criteria(direct):
    direct.start("创建 a.txt 内容为“hello”")
    direct.session.add_user_message("创建 b.txt 内容为“ok”", _turn_id="next")
    direct.events.before_request(direct.worker, direct.notes)
    direct.invoke("write", path="b.txt", content="ok", description="创建")
    assert direct.deliver()["complete"]


def test_fixed_readback_dismisses_old_warning_without_certifying_content(direct, monkeypatch):
    task = "创建普通配置文件"
    direct.start(task)
    engine = import_module("plugins.system-core.tools.file_tools")._edit_engine
    with monkeypatch.context() as mp:
        mp.setattr(engine, "_write", lambda *a: None)
        direct.invoke("write", path="config.txt", content="a", description="写入")
    assert quality.disputed_for_review(direct.ex, "session-A") == {"tool:write"}
    direct.invoke("write", path="config.txt", content="a", description="修复")
    sample = direct.deliver()
    assert sample["check"] == "observed" and not sample["complete"]
    assert not quality.disputed_for_review(direct.ex, "session-A")
    direct.start(task)
    assert not direct.notes
