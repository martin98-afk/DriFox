"""启动延迟任务只在截止时间或依赖状态改变时唤醒。"""

import gc
import weakref
from types import SimpleNamespace

import pytest

from plugins.foundation.infra import deferred_task_queue as tasks
from plugins.foundation.infra import dispatch


@pytest.fixture
def clock(monkeypatch):
    pending = []
    now = 0

    def schedule(delay, callback):
        handle = dispatch.Deadline(callback)
        pending.append((now + delay, handle))
        return handle

    def step():
        nonlocal now
        while pending:
            due, handle = pending.pop(0)
            if handle.active:
                now = due
                handle()
                return due
        return None

    monkeypatch.setattr(tasks, "time", SimpleNamespace(monotonic=lambda: now / 1000))
    monkeypatch.setattr(dispatch, "call_later", schedule)
    return step


def test_sleeps_until_deadline_but_accepts_earlier_work(clock):
    queue = tasks.DeferredTaskQueue()
    ran = []
    queue.register("late", lambda: ran.append("late"), delay_ms=2000)
    queue.start()
    assert clock() == 0
    queue.register("new", lambda: ran.append("new"), priority="critical")
    assert clock() == 0
    assert ran == ["new"]
    assert clock() == 2000
    assert ran == ["new", "late"]
    assert clock() == 2000
    assert clock() is None
    assert queue._finished


def test_only_held_tasks_sleep_until_resume_or_cancel(clock):
    queue = tasks.DeferredTaskQueue()
    ran = []
    queue.register("hold", lambda: ran.append("hold"))
    queue.register("after", lambda: ran.append("after"))
    queue.register("other", lambda: ran.append("other"))
    queue.add_order_constraint("hold", "after")
    queue.pause(only={"hold", "other"})
    queue.start()
    assert clock() == 0
    assert clock() is None
    assert not ran
    queue.cancel("hold")
    assert clock() == 0
    assert ran == ["after"]
    assert clock() == 0
    assert clock() is None
    queue.resume()
    assert clock() == 0
    assert ran == ["after", "other"]


def test_pause_inside_critical_callback_and_before_start(clock):
    queue = tasks.DeferredTaskQueue()
    ran = []
    queue.register("first", queue.pause, priority="critical")
    queue.register("second", lambda: ran.append(2), priority="critical")
    queue.pause()
    queue.resume()
    assert clock() is None
    queue.start()
    assert clock() == 0
    assert not ran
    assert clock() is None
    queue.resume()
    assert clock() == 0
    assert ran == [2]


def test_stale_async_completion_cannot_finish_replacement(clock, monkeypatch):
    jobs = []

    def thread(**kwargs):
        return SimpleNamespace(start=lambda: jobs.append(kwargs))

    monkeypatch.setattr(tasks, "threading", SimpleNamespace(Thread=thread))
    monkeypatch.setattr(tasks.time, "perf_counter", lambda: 0.0, raising=False)
    queue = tasks.DeferredTaskQueue()
    ran = []
    queue.register_async("init", lambda: ran.append("old"))
    queue.register("after", lambda: ran.append("after"))
    queue.add_order_constraint("init", "after")
    queue.start()
    assert clock() == 0
    queue.cancel("init")
    queue.register_async("init", lambda: ran.append("new"))
    assert clock() == 0
    assert clock() == 0
    for job in jobs:
        job["target"](*job["args"])
        if job is jobs[0]:
            assert not queue._tasks["init"].ran
            assert clock() is None
    assert clock() == 0
    assert ran == ["old", "new", "after"]


def test_completed_and_stopped_tasks_release_captures(clock):
    class Window:
        def initialize(self):
            pass

    queue = tasks.DeferredTaskQueue()
    current, later = Window(), Window()
    first, second = weakref.ref(current), weakref.ref(later)
    queue.register("now", current.initialize, priority="critical")
    queue.register("later", later.initialize, delay_ms=10000)
    del current, later
    queue.start()
    assert clock() == 0
    gc.collect()
    assert first() is None
    assert second() is not None
    queue.stop()
    gc.collect()
    assert second() is None
    assert clock() is None


def test_thread_start_failure_does_not_strand_dependents(clock, monkeypatch):
    def fail():
        raise RuntimeError("thread unavailable")

    monkeypatch.setattr(tasks, "threading", SimpleNamespace(Thread=lambda **_: SimpleNamespace(start=fail)))
    queue = tasks.DeferredTaskQueue()
    ran = []
    queue.register_async("init", lambda: ran.append("init"))
    queue.register("after", lambda: ran.append("after"))
    queue.add_order_constraint("init", "after")
    queue.start()
    assert clock() == 0
    assert clock() == 0
    assert ran == ["after"]


def test_replaced_barrier_still_waits_for_new_dependency(clock):
    queue = tasks.DeferredTaskQueue()
    ran = []

    def replace():
        queue.cancel("gate")
        queue.register("gate", lambda: ran.append("gate"), priority="critical").set_barrier("gate")
        queue.register("dependency", lambda: ran.append("dependency"), priority="critical", delay_ms=1000)

    queue.register("gate", replace, priority="critical").set_barrier("gate")
    queue.start()
    assert clock() == 0
    assert not ran
    assert clock() == 1000
    assert ran == ["dependency", "gate"]
    assert clock() is None


def test_invalid_priority_cannot_spin_the_event_loop(clock):
    queue = tasks.DeferredTaskQueue()
    queue.start()
    with pytest.raises(ValueError):
        queue.register("bad", lambda: None, priority="other")
    assert clock() == 0
    assert clock() is None


def test_receipt_task_waits_for_worker_and_ignores_stale_completion(clock):
    queue = tasks.DeferredTaskQueue()
    callbacks, ran = [], []
    queue.register_submission("worker", callbacks.append)
    queue.register("next", lambda: ran.append("next"), priority="critical")
    queue.add_order_constraint("worker", "next")
    queue.start()
    assert clock() == 0
    assert not ran and len(callbacks) == 1
    assert clock() is None
    queue.cancel("worker")
    queue.register_submission("worker", callbacks.append)
    assert clock() == 0 and len(callbacks) == 2
    callbacks[0](None, None)
    assert clock() is None and not ran
    callbacks[1](None, None)
    assert clock() == 0 and ran == ["next"]
