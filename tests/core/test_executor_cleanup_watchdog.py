"""交互式执行器释放不等待网络，丢失结束通知后仍能回收。"""

import threading
from types import SimpleNamespace
from unittest.mock import Mock
from weakref import ref

import pytest

from plugins.conversation_engine.core.conversation import executor
from plugins.conversation_engine.core.conversation.config import ConversationConfig, PermissionStrategy


@pytest.fixture
def clock(monkeypatch):
    # 模拟仍在运行的 Timer 回调，复现 is_alive 在回调返回前恒为真的场景。
    state = SimpleNamespace(now=0.0, current=threading.main_thread(), timers=[])

    class Timer:
        def __init__(self, interval, callback):
            self.interval = interval
            self.callback = callback
            self.active = False
            state.timers.append(self)

        def start(self):
            self.active = True

        def is_alive(self):
            return self.active

        def cancel(self):
            self.active = False

        def fire(self):
            state.now += self.interval
            state.current = self
            try:
                self.callback()
            finally:
                self.active = False
                state.current = threading.main_thread()

    monkeypatch.setattr(
        executor,
        "threading",
        SimpleNamespace(
            Timer=Timer, current_thread=lambda: state.current, main_thread=threading.main_thread, Lock=threading.Lock
        ),
    )
    monkeypatch.setattr(executor, "time", SimpleNamespace(monotonic=lambda: state.now))
    return state


def _worker():
    worker = Mock()
    worker._executor_cleaned = False
    worker.isRunning.return_value = True
    return worker


def test_interactive_cleanup_returns_before_exit_and_retires_timer(clock):
    run = executor.ConversationExecutor(Mock(), ConversationConfig(PermissionStrategy.INTERACTIVE), None, None)
    worker = run._current_worker = _worker()
    run.cleanup()
    worker.wait.assert_not_called()
    worker.cancel.assert_called_once()
    worker.requestInterruption.assert_called_once()
    worker.cleanup.assert_not_called()
    assert run.get_current_worker() is None
    assert len(clock.timers) == 1
    worker.isRunning.return_value = False
    finished = worker.finished.connect.call_args.args[0]
    finished()
    finished()
    worker.cleanup.assert_called_once()
    assert run._watchdog_timer is None and not clock.timers[0].active
    assert not run._pending_cleanup_workers


def test_watchdog_rearms_interrupts_once_and_reaps_silent_exit(clock):
    run = executor.ConversationExecutor(Mock(), ConversationConfig(), None, None)
    busy, silent = _worker(), _worker()
    for worker in (busy, busy, silent):
        run._schedule_deferred_cleanup(worker)
    assert len(clock.timers) == 1
    silent.isRunning.return_value = False
    clock.timers[0].fire()
    silent.cleanup.assert_called_once()
    busy.requestInterruption.assert_not_called()
    assert len(clock.timers) == 2
    clock.timers[1].fire()
    clock.timers[2].fire()
    busy.requestInterruption.assert_called_once()
    busy.cleanup.assert_not_called()
    busy.isRunning.return_value = False
    clock.timers[3].fire()
    busy.finished.connect.call_args.args[0]()
    busy.cleanup.assert_called_once()
    assert not run._pending_cleanup_workers and run._watchdog_timer is None


def test_cancelled_timer_cannot_steal_next_worker(clock):
    run = executor.ConversationExecutor(Mock(), ConversationConfig(), None, None)
    old, new = _worker(), _worker()
    run._schedule_deferred_cleanup(old)
    old.isRunning.return_value = False
    old.finished.connect.call_args.args[0]()
    run._schedule_deferred_cleanup(new)
    clock.timers[0].fire()
    assert run._watchdog_timer is clock.timers[1]
    new.isRunning.return_value = False
    clock.timers[1].fire()
    new.cleanup.assert_called_once()


def test_noninteractive_cleanup_preserves_wait_budget(clock):
    run = executor.ConversationExecutor(Mock(), ConversationConfig(), None, None)
    worker = run._current_worker = _worker()

    def exit_after_wait(timeout):
        worker.isRunning.return_value = False
        return True

    worker.wait.side_effect = exit_after_wait
    run.cleanup()
    worker.wait.assert_called_once_with(1500)
    worker.cleanup.assert_called_once()
    assert not clock.timers


@pytest.mark.parametrize("deferred", [False, True])
def test_queued_signals_do_not_retain_finished_worker(clock, deferred, monkeypatch):
    """模拟排队中的通知仍然持有回调。收尾后它们不应保留工作线程或污染下一轮。"""
    from plugins.foundation.infra.dispatch import Event

    class Worker:
        finished = Event()
        context_checkpoint = Event()

        def __init__(self, **kwargs):
            self.running = False

        def start(self):
            self.running = True

        def isRunning(self):
            return self.running

        def cleanup(self):
            assert not self.running

    core = Mock()
    session = core.session_manager.get_current_session.return_value
    monkeypatch.setattr("plugins.conversation_engine.core.conversation.runtime_connection.RuntimeConnection", Worker)
    run = executor.ConversationExecutor(core, ConversationConfig(), None, None)
    assert run.execute([], {}, [])
    worker = run.get_current_worker()
    assert worker is not None
    finished = worker.finished
    checkpoint = worker.context_checkpoint
    checkpoint.emit("有效")
    if deferred:
        run._schedule_deferred_cleanup(worker)
    worker.running = False
    finished.emit()
    assert worker._executor_cleaned and run.get_current_worker() is None
    prior = ref(worker)
    del worker
    assert prior() is None
    checkpoint.emit("迟到")
    session.install_context_checkpoint.assert_called_once_with("有效")
    assert run.execute([], {}, [])
    current = run.get_current_worker()
    assert current is not None
    finished.emit()
    assert run.get_current_worker() is current
    current.running = False
    current.finished.emit()
