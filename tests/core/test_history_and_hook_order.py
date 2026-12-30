"""重载、分支和轮次索引的边界行为。"""

from types import SimpleNamespace

from plugins.conversation_engine.core.conversation.message_content import get_user_round_ranges, truncate_messages_at
from plugins.conversation_engine.core.hooks.hook_manager import HookManager


def test_reload_with_deleted_and_new_entries(monkeypatch):
    def rule(owner, key):
        return SimpleNamespace(skill_name=owner, hooks=[SimpleNamespace(id=key)])

    manager = HookManager.__new__(HookManager)
    monkeypatch.setattr(HookManager, "_shared_restore_snapshots", {})
    left, right, extra = [rule("other", key) for key in ("l", "r", "x")]
    removed, kept, new = [rule("mine", key) for key in ("old", "kept", "new")]
    manager._hooks = {"a": [removed, left, kept, right], "b": [left]}
    manager._skill_to_hooks = {"mine": []}
    manager.unregister_skill_hooks("mine")
    manager._hooks["a"].extend([extra, new, kept])
    manager._hooks["b"].extend([extra, new])
    manager._restore_rule_order("mine", HookManager._shared_restore_snapshots.pop("mine"))
    assert manager._hooks == {"a": [left, kept, right, new, extra], "b": [left, new, extra]}


def test_branch_repairs_invalid_calls_even_when_id_sets_match():
    call = {"id": "ok"}
    messages = [
        {"role": "assistant", "tool_calls": [call, {}, None]},
        {"role": "tool", "tool_call_id": "ok"},
    ]
    branch = truncate_messages_at(messages, 1)
    assert branch[0]["tool_calls"] == [call]
    assert len(messages[0]["tool_calls"]) == 3
    assert branch[1] is messages[1]


def test_rounds_reset_pending_hooks_at_non_hook_messages():
    messages = [
        {"_hook_event": "SessionStart"},
        {"_hook_event": "PreUserMessage"},
        {"role": "user"},
        {"_hook_event": "Stop"},
        {"role": "assistant"},
        {"_hook_event": "PreUserMessage"},
        {"_hook_event": "SessionStart"},
        {"role": "user"},
        {"_hook_event": "Stop"},
    ]
    assert get_user_round_ranges(messages, consolidated=True) == [(1, 5), (5, 9)]
