"""同批调度、取消与工具参数的端到端回归。"""

from importlib import import_module

import pytest


@pytest.fixture
def scheduler(monkeypatch):
    s = import_module("plugins.system-timer.ui.scheduler").TimerScheduler()
    s._session_busy = lambda *_: False
    s._find_window = lambda *_: "window"
    tool = import_module("plugins.system-timer.tools.timer_tasks")
    monkeypatch.setattr(tool, "_resolve_scheduler", lambda: s)
    return s


def _invoke(ctx=None, **args):
    tool = import_module("plugins.system-timer.tools.timer_tasks")
    return tool._timer_impl({"session_id": "s"} if ctx is None else ctx, **args)


@pytest.mark.parametrize("event", [True, False])
@pytest.mark.parametrize("during_lookup", [True, False])
def test_session_removal_during_dispatch(scheduler, event, during_lookup):
    sent = []

    def remove_session():
        scheduler._on_event("session_removed", "w", "s", {})

    def send(text, *args, **kwargs):
        sent.append(text)
        remove_session()
        return True

    def lookup(*args):
        remove_session()
        return "w"

    scheduler._send = send
    if during_lookup:
        scheduler._find_window = lookup
    for prompt in ("first", "second"):
        if event:
            scheduler.add_event_task("s", prompt, "stream_finished", "session", "s")
        else:
            scheduler.add_task("s", prompt, delay_seconds=1)
    if event:
        scheduler._on_event("stream_finished", "w", "s", {})
    else:
        scheduler.tick(max(t["fire_at"] for t in scheduler._tasks.values()))
    if during_lookup:
        assert not sent
    else:
        assert len(sent) == 1 and sent[0].endswith("first")
    assert scheduler.list_tasks() == []


def test_status_error_isolated_and_retried(scheduler):
    sent = []

    def busy(sid, wid):
        if sid == "a":
            raise RuntimeError("window closed")
        return False

    def send(text, wid, session_id, mode):
        sent.append(session_id)
        return True

    scheduler._session_busy = busy
    scheduler._send = send
    for sid in ("a", "b"):
        scheduler.add_task(sid, "prompt", delay_seconds=1)
    now = max(t["fire_at"] for t in scheduler._tasks.values())
    scheduler.tick(now)
    assert sent == ["b"]
    scheduler._session_busy = lambda *_: False
    scheduler.tick(now + 1)
    assert sent == ["b", "a"]
    assert scheduler.list_tasks() == []


@pytest.mark.parametrize("delivered", [True, False])
def test_overdue_interval_fires_at_most_once_then_resumes(scheduler, delivered):
    sent = []

    def send(text, *args, **kwargs):
        sent.append(text)
        return delivered

    scheduler._send = send
    task = scheduler.add_task("s", "prompt", interval_minutes=1)
    first = scheduler._tasks[task["id"]]["fire_at"]
    scheduler.tick(first + 610)
    scheduler.tick(first + 611)
    assert len(sent) == 1
    next_due = first + (660 if delivered else 670)
    assert scheduler._tasks[task["id"]]["fire_at"] == pytest.approx(next_due, rel=0, abs=1e-6)
    scheduler.tick(next_due)
    assert len(sent) == 2


def test_false_string_does_not_cancel_unrelated_task(scheduler):
    task = scheduler.add_task("s", "first", delay_seconds=1)
    scheduler.add_task("s", "other", delay_seconds=2)
    assert _invoke(action="cancel", task_id=task["id"], all="false").success
    assert [t["prompt"] for t in scheduler.list_tasks()] == ["other"]


def test_false_string_does_not_enable_repeat(scheduler):
    assert _invoke(action="create", prompt="p", trigger="event", event="stream_started", repeat="false").success
    assert scheduler.list_tasks()[0]["repeat"] is False


@pytest.mark.parametrize("action", ["list", "cancel"])
def test_missing_session_rejected(scheduler, action):
    task = scheduler.add_task("s", "keep", delay_seconds=1)
    assert not _invoke({}, action=action, task_id=task["id"]).success
    assert len(scheduler.list_tasks()) == 1


@pytest.mark.parametrize(
    "args", [{"max_fires": 0}, {"cooldown_seconds": -1}, {"repeat": "nope"}, {"cooldown_seconds": 10**400}]
)
def test_invalid_event_options_rejected(scheduler, args):
    assert not _invoke(action="create", prompt="p", trigger="event", event="stream_started", **args).success
    assert not scheduler.list_tasks()


@pytest.mark.parametrize("args", [{"delay_seconds": 10**400}, {"interval_minutes": 10**307}])
def test_unrepresentable_time_rejected(scheduler, args):
    assert not _invoke(action="create", prompt="p", **args).success
    assert not scheduler.list_tasks()


@pytest.mark.parametrize("value", [True, "bogus", 1])
def test_ambiguous_cancel_does_not_remove_anything(scheduler, value):
    task = scheduler.add_task("s", "first", delay_seconds=1)
    scheduler.add_task("s", "second", delay_seconds=2)
    assert not _invoke(action="cancel", task_id=task["id"], all=value).success
    assert len(scheduler.list_tasks()) == 2


def test_cooldown_includes_first_event_at_zero(scheduler, monkeypatch):
    from types import SimpleNamespace

    module = import_module("plugins.system-timer.ui.scheduler")
    clock = iter((0, 0, 1, 5))
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    scheduler._send = lambda *a, **kw: True
    task = scheduler.add_event_task("s", "prompt", "stream_finished", "session", "s", repeat=True)
    for expected in [1, 1, 2]:
        scheduler._on_event("stream_finished", "w", "s", {})
        assert scheduler._tasks[task["id"]]["fires"] == expected


def test_initial_refresh_failure_retries_without_duplicate_subscription(qapp, scheduler):
    calls = []

    def refresh():
        calls.append("refresh")
        if calls.count("refresh") == 1:
            raise RuntimeError("window being replaced")

    def subscribe(callback):
        calls.append("subscribe")
        return {"refresh": refresh, "close": lambda: calls.append("close")}

    scheduler._lifecycle = lambda: {"subscribe": subscribe}
    try:
        scheduler.start()
        scheduler.tick()
    finally:
        scheduler.stop()
    assert calls == ["subscribe", "refresh", "refresh", "close"]


def test_stop_clears_tasks_even_if_subscription_close_raises(scheduler):
    def close():
        raise RuntimeError("window closed")

    scheduler._subscription = {"close": close}
    scheduler.add_task("s", "p", delay_seconds=1)
    scheduler.stop()
    scheduler.stop()
    assert scheduler._subscription is None and not scheduler.list_tasks()


def test_short_id_collision_does_not_replace_an_existing_task(scheduler, monkeypatch):
    from types import SimpleNamespace

    module = import_module("plugins.system-timer.ui.scheduler")
    ids = iter(("00000000a", "00000000b", "11111111a"))
    monkeypatch.setattr(module, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=next(ids))))
    first = scheduler.add_task("s", "p", delay_seconds=1)
    second = scheduler.add_event_task("other", "q", "stream_started", "session", "other")
    assert first["id"] != second["id"]
    assert scheduler.cancel(task_id=first["id"], session_id="s") == 1
    assert scheduler.list_tasks() == [second]
