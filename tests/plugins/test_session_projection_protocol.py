from plugins.qt_frontend.dependencies import session_projection, window_actions


def test_truncation_rejects_old_worker_even_after_finalize():
    old = [{"role": "user", "content": "old"}]
    new = [{"role": "user", "content": [{"type": "text", "text": "new"}]}]
    for guarded in (False, True):
        options = dict(guarded=guarded, resubmitted=True, text="new")
        assert not session_projection.accepts_snapshot(old, new, **options)
        assert not session_projection.accepts_snapshot(old + new, new, **options)
        assert session_projection.accepts_snapshot(new, new, **options)
    assert not session_projection.accepts_snapshot(old, [], guarded=True, resubmitted=False, text=None)


def test_followup_and_receipt_match_original_session():
    entries = [{"session_id": sid, "id": "one"} for sid in ("a", "b")]
    options = dict(streaming=False, running=lambda _: False)
    assert window_actions.followup("b", "a", entries, **options) == "background"
    assert window_actions.receipt("b", {"request_id": "one", "followup_accepted": False}, entries)
    assert not window_actions.followup("b", "a", entries, **options)
    assert window_actions.followup("a", "a", entries, **options) == "visible"
    assert window_actions.receipt("a", {"request_id": "one", "followup_accepted": True}, entries)
    assert entries == [{"session_id": "b", "id": "one", "state": "failed"}]
    assert window_actions.followup("a", "a", entries, **options) == "notify"
    assert not window_actions.finished(3, {"seq": 4})
    assert not window_actions.finished(3, {"seq": 3, "queued": 1})
