"""从隔离的源码副本运行完整桌面，通过真实文件事件修改正在使用的输入框。"""

import shutil

import pytest

from tools.verify_zero_reload import verify


@pytest.mark.ui
def test_desktop_live_reload():
    result = verify()
    assert result["startup_edit"]["applied"]
    assert result["live_placeholder"]
    assert result["state_preserved"]
    assert result["reload_warning"] == "qt_frontend 热重载未生效"
    assert result["consumer"] == {
        "published": [1, 44, 1, 0],
        "rejected": [1, 44, 1, 0],
        "updated": [2, 44, 2, 1],
        "rebound": [3, 44, 3, 2],
        "withdrawn": True,
    }
    assert result["button_clicks"] == 2
    assert [s["text"] for s in result["sidebar"]] == ["新建对话", "发起新聊天", "发起新聊天", "新建对话"]
    assert [s["clicks"] for s in result["sidebar"]] == [0, 1, 2, 2]
    assert [s["name"] for s in result["settings"]] == ["original", "live", "error", "restored"]
    assert [s["styled"] for s in result["settings"]] == [False, True, True, False]
    assert [s["button"] for s in result["settings"]] == ["返回对话", "继续聊天", "继续聊天", "返回对话"]
    colors = [stage["send_color"] for stage in result["stages"]]
    assert colors[-5:] == ["#f26c34", "#f26c34", "#6a45de", "#6a45de", colors[0]]
    assert [stage["name"] for stage in result["stages"]] == [
        "original",
        "modules",
        "label",
        "row-error",
        "first",
        "syntax-error",
        "second",
        "callback-error",
        "restored",
    ]


@pytest.mark.ui
def test_desktop_and_im_continue_while_editing_qt():
    result = verify(stream=True)
    assert result["frontend_rebuilt"]
    assert 0 < result["before"] <= result["at_reload"] < result["delivered"]
    assert result["service_recovered_while_streaming"]
    assert result["parallel_versions"] and result["parallel_stored"]
    assert result["service_process_crash_contained"]
    assert result["native_worker_failures_contained"] == ["error", "crash", "hang"]
    assert result["im"] == result["delivered"]
    assert result["stored"] and result["im_stored"] and result["distinct_sessions"]
    assert result["distinct_turns"] and result["reply_metadata_preserved"]
    assert result["draft_preserved"]


@pytest.mark.ui
@pytest.mark.skipif(not shutil.which("node"), reason="跨前端续聊需要 Node.js")
def test_same_session_survives_frontend_replacement():
    result = verify(handoff=True)
    assert result["handoff"] == ["qt", "stdio", "http", "qt"]
    assert result["turns"] == 3 and result["distinct_sessions"] and result["im_stored"]


@pytest.mark.ui
def test_desktop_history_clicks_survive_reload_and_rollback():
    result = verify(history=True)
    assert result["history"] == ["startup", "updated", "rollback", "restored", "migration", "recovered"]


@pytest.mark.ui
def test_desktop_build_subagent_uses_parent_workspace():
    result = verify(subagent=True)
    assert result["agent"] == "build" and result["received"]
    assert result["steps"][:3] == ["subagent", "list", "listed"]
    assert result["steps"][-1] == "received"


@pytest.mark.ui
def test_child_report_question_and_completion_reach_parent_without_manual_polling():
    result = verify(mailbox=True)
    assert result["steps"] == [
        "dispatch", "report", "read", "idle_report", "idle_read", "question", "answer", "answered", "child_resumed", "done",
    ]
    assert result["deliveries"] == 4
    assert result["draft"] and result["same_session"] and result["reloaded"]
    assert len(result["switches"]) == 8 and result["background"] and result["order"]
    assert result["total_deliveries"] == 5 and result["turns"] == 2
    assert result["answered"] and result["opened_from_quote"] and result["between_tools"]
    assert result["deferred_service"] and result["restarted"]


@pytest.mark.ui
def test_tool_loop_applies_changed_window_and_compacts_before_followup():
    result = verify(context=True)
    assert result["steps"] == ["seed", "list", "summary", "continue"]
    assert result["summary"] and not result["old"] and result["tool"]
    assert result["changed_during_stream"]
    assert result["before"] > result["threshold"] > result["after"]
    assert result["budget"] == 522500
