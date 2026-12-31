"""工作线程的快照合并不能漏掉重复消息、交错回执或较新的流式占位。"""

import pytest

from plugins.session_backend.core.conversation import message_merge as merge


def test_merge_keeps_duplicate_order_and_skips_tool_payloads(monkeypatch):
    first = {"role": "assistant", "content": "一样"}
    second = first.copy()
    tool = {"role": "tool", "content": "x" * 32768, "tool_call_id": "read"}
    session = [dict(first, elapsed=4), tool.copy(), dict(second, elapsed=6, _identity={"name": "乙"})]
    original = merge.worker_message_fingerprint

    def track(message):
        assert message["role"] != "tool"
        return original(message)

    monkeypatch.setattr(merge, "worker_message_fingerprint", track)
    result = merge.merge_worker_messages([first, tool, second], session)
    assert result == session
    assert result[1] is tool
    assert "elapsed" not in first and "_identity" not in second


def test_user_display_identity_does_not_duplicate_a_legacy_turn():
    plain = {"role": "user", "content": "再试一次"}
    stamped = dict(plain, _identity={"name": "用户"})
    answer = {"role": "assistant", "content": "完成"}
    assert merge.merge_worker_messages([stamped, answer], [plain]) == [stamped, answer]
    assert merge.merge_worker_messages([plain, answer], [stamped, plain]) == [stamped, answer, plain]
    assert "_identity" not in plain


def test_confirmed_interjection_keeps_local_identity_without_pending_state():
    confirmed = {"role": "user", "_turn_id": "step-2", "content": "继续"}
    pending = dict(confirmed, _identity={"name": "乙"}, _interject_pending=True)
    result = merge.merge_worker_messages([confirmed], [pending])
    assert result == [dict(confirmed, _identity={"name": "乙"})]
    assert "_identity" not in confirmed


def test_non_json_metadata_still_matches_by_repr():
    legacy = {"role": "user", "content": "导入", "params": {"raw": b"data"}}
    assert isinstance(merge.worker_message_fingerprint(legacy), str)
    assert merge.merge_worker_messages([legacy], [legacy.copy(), legacy.copy()]) == [legacy, legacy]


def test_unusual_partial_uses_normal_matching_and_timestamp_rules():
    partial = {"role": "tool", "_partial": True, "ts_ms": 101}
    incoming = [partial, *[{"role": "system", "ts_ms": i} for i in range(8)]]
    assert merge.merge_worker_messages(incoming, [partial.copy()]) == incoming
    newer = dict(partial, ts_ms=102)
    assert merge.merge_worker_messages(incoming, [newer]) == [*incoming, newer]


def test_last_delivery_id_keeps_receipt_even_on_non_chat_role():
    record = {"role": "tool", "_delivery_id": "d", "_subagent_mail": {"answered": False}}
    receipt = dict(record, _subagent_mail={"answered": True})
    result = merge.merge_worker_messages([record, record.copy()], [receipt])
    assert result == [record, receipt]
    assert record["_subagent_mail"] == {"answered": False}


@pytest.mark.parametrize(
    ("tail", "keep"),
    [
        ([], True),
        ([{"role": "assistant", "content": "已答复"}], False),
        ([{"role": "assistant"}, {"role": "user", "_hook_injected": True}], False),
        ([{"role": "assistant"}, {"role": "user", "content": "追问"}], True),
        ([{"role": "assistant"}, {"role": "user", "_hook_event": "TeamMail", "content": "<team-mail-hook>"}], True),
    ],
)
def test_only_newer_partial_survives_without_reply(tail, keep):
    incoming = [{"role": "user", "content": "问", "ts_ms": 8}, *tail]
    partial = {"role": "assistant", "content": "未完", "_partial": True, "ts_ms": 9}
    current = [dict(partial, ts_ms=7), partial]
    expected = [*incoming, partial] if keep else incoming
    assert merge.merge_worker_messages(incoming, current) == expected


def test_reordered_duplicate_slots_keep_first_unconsumed_metadata():
    repeat = {"role": "assistant", "content": "重复"}
    other = {"role": "assistant", "content": "提前匹配"}
    incoming = [repeat.copy() for _ in range(3)] + [other, repeat]
    current = [other, *(dict(repeat, elapsed=i) for i in range(4))]
    result = merge.merge_worker_messages(incoming, current)
    assert [msg.get("elapsed") for msg in result] == [0, 1, 2, None, 3]
    assert all("elapsed" not in msg for msg in incoming)
