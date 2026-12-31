"""轮次订阅按会话隔离，监听者不能通过改写快照影响后续投递。"""

from types import SimpleNamespace

from drifox_zero.capabilities.scope import CleanupStack

from plugins.runtime_service.services.observations import Observations


def _begin(store):
    driver = SimpleNamespace(id="test", label="Test")
    turn = store.begin(driver, dict(session_id="session", turn_id="turn", temporary=True))
    assert turn is not None
    return turn


def test_listener_cannot_stop_a_running_turn_or_change_other_snapshots():
    store = Observations(lambda *_: {})
    subscribe = store.subscription(None, SimpleNamespace(scope=None))
    first, second = [], []

    def edit(row):
        first.append(row["revision"])
        row["status"] = "completed"
        for group in ("context", "evidence", "permissions"):
            row[group].clear()

    subscribe("session", "turn", edit)
    subscribe("session", "turn", second.append)
    turn = _begin(store)
    turn.request(17)
    turn.result(True)
    turn.permission()
    turn.finish("completed")
    assert first == [0, 1, 2, 3, 4]
    assert second[0]["status"] == "running"
    assert second[0]["context"]["sends"] == 0
    assert second[1]["context"]["last_request_tokens"] == 17
    assert second[2]["evidence"]["results"] == 1
    assert second[3]["permissions"]["requested"] == 1
    second[-1]["context"].clear()
    saved = store.metrics("session", "turn")
    assert saved is not None
    saved["permissions"].clear()
    saved["evidence"].clear()
    updated = store.metrics("session", "turn")
    assert updated is not None
    assert updated["context"]["sends"] == 1
    assert updated["permissions"]["requested"] == 1
    assert updated["evidence"]["results"] == 1


def test_listener_cannot_keep_terminal_subscription_alive():
    store = Observations(lambda *_: {})
    scope = CleanupStack("reader")
    subscribe = store.subscription(None, SimpleNamespace(scope=scope))
    subscribe("session", "turn", lambda row: row.update(status="running"))
    _begin(store).finish("cancelled")
    assert not store.listeners
    assert not scope._callbacks


def test_reentrant_disconnect_skips_pending_callback_and_retains_other_session():
    store = Observations(lambda *_: {})
    subscribe = store.subscription(None, SimpleNamespace(scope=None))
    seen = []
    subscribe("session", "turn", lambda row: stop())
    stop = subscribe("session", "turn", seen.append)
    other_stop = subscribe("other", "turn", seen.append)
    turn = _begin(store)
    turn.finish("completed")
    assert seen == []
    assert store.listeners
    stop()
    other_stop()
    assert not store.listeners


def test_replaced_turn_does_not_publish_stale_counts():
    store = Observations(lambda *_: {})
    first = _begin(store)
    first.request(1)
    records = []
    subscribe = store.subscription(None, SimpleNamespace(scope=None))
    subscribe("session", "turn", records.append)
    second = _begin(store)
    first.result(False)
    first.finish("failed")
    second.finish("completed")
    second.permission()
    assert [row["status"] for row in records] == ["running", "completed"]
    assert not store.listeners


def test_reentrant_event_cannot_replace_the_snapshot_in_flight():
    store = Observations(lambda *_: {})
    turn = _begin(store)
    subscribe = store.subscription(None, SimpleNamespace(scope=None))
    records = []

    def next_event(row):
        if row["revision"] == 1:
            turn.permission()

    subscribe("session", "turn", next_event)
    subscribe("session", "turn", records.append)
    turn.request(12)
    turn.finish("completed")
    snapshots = sorted((row["revision"], row["permissions"]["requested"]) for row in records)
    assert snapshots == [(1, 0), (2, 1), (3, 1)]
