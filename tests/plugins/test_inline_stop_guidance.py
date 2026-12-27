"""收尾提示合并到本轮工具结果，团队成员仍有补报机会。"""

import json
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path

guidance = import_module("plugins.system-hooks.hooks.stop_guidance")


def test_first_write_only_even_with_concurrent_tools():
    ctx = {"session_id": "test-inline-stop-A", "tool_name": "Edit"}
    guidance.reset_round("PreUserMessage", ctx)
    with ThreadPoolExecutor(max_workers=4) as pool:
        notes = list(pool.map(lambda _: guidance.record_write("PreToolUse", ctx), range(8)))
    assert sum("验证" in note for note in notes) == 1
    assert sum("命令受限就停止尝试" in note for note in notes) == 1
    assert guidance.hook("Stop", {**ctx, "last_assistant_message": "正文" * 100}) == ""
    guidance.reset_round("PreUserMessage", ctx)
    assert guidance.record_write("PreToolUse", ctx)
    guidance.reset_round("PreUserMessage", ctx)


def test_quiet_reads_and_team_followup(monkeypatch):
    ctx = {"session_id": "test-inline-stop-B", "tool_name": "Bash"}
    assert not guidance.record_write("PreToolUse", {**ctx, "command": "git status && ls"})
    assert not guidance.record_write("PreToolUse", {**ctx, "current_role": "subagent", "command": "make"})
    assert guidance.record_write("PreToolUse", {**ctx, "command": "make"})
    guidance.reset_round("PreUserMessage", ctx)
    team = {"is_team_member": True}
    tools = set()
    monkeypatch.setattr("drifox_zero.sdk.caps_for", lambda cap: lambda: {"has": tools.__contains__})
    assert not guidance.hook("Stop", team)
    tools.update({"team_task", "team_send_message"})
    assert "team_task" in guidance.hook("Stop", team)
    assert not guidance.hook("Stop", {**team, "reason": "cancelled"})
    assert not guidance.hook("Stop", {**team, "stop_hook_active": True})
    assert not guidance.hook("Stop", {**team, "is_team_leader": True})


def test_manifest_delivers_guidance_without_disabling_safety():
    hooks = json.loads(Path(guidance.__file__).with_name("hooks.json").read_text())["hooks"]
    pre = {h["id"]: h for group in hooks["PreToolUse"] for h in group["hooks"]}
    assert pre["builtin_record_write"]["add_output_to_context"]
    assert pre["builtin_safety_guard"]["function"] == ".safety_guard:hook"
