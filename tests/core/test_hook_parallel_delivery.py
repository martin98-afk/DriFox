"""并发 Hook 投递和主线程等待的行为回归。全部任务在本地替身中完成。"""

import threading
import weakref
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from plugins.hook_dispatch.core.hooks import hook_manager as hm


@pytest.fixture
def manager(monkeypatch):
    for name in (
        "_shared_hooks",
        "_shared_registered_functions",
        "_shared_function_owners",
        "_shared_cwd_resolve_cache",
    ):
        monkeypatch.setattr(hm.HookManager, name, {})
    instance = hm.HookManager(thread_pool=SimpleNamespace(start=lambda worker: worker.run()))
    monkeypatch.setattr(instance, "_disabled_component_keys", lambda: None)
    return instance


def test_parallel_ui_wait_wakes_once_and_preserves_order(manager, monkeypatch):
    first, second, immediate = Future(), Future(), Future()
    immediate.set_result(hm.HookExecutionResult(True, "immediate"))
    calls, posts = [], []

    def wait_for(ready, timeout_ms):
        calls.append(timeout_ms)
        assert not ready()
        second.set_exception(ValueError("failed"))
        assert not ready() and not posts
        first.set_result(hm.HookExecutionResult(True, "first"))
        assert len(posts) == 1
        posts.pop()()
        return ready()

    monkeypatch.setattr(
        hm, "dispatch", SimpleNamespace(is_owner_thread=lambda: True, post=posts.append, wait_for=wait_for)
    )
    results = [None] * 3
    manager._collect_futures({first: 0, second: 1, immediate: 2}, results)

    assert calls == [300_000] and not posts
    assert [(r.success, r.output) for r in results] == [(True, "first"), (False, "failed"), (True, "immediate")]

    # 全部已完成时不再唤醒主线程。
    manager._collect_futures({immediate: 0}, [None])
    assert calls == [300_000] and not posts


@pytest.mark.parametrize("fails", [False, True])
def test_timeout_cancels_queued_hooks_and_discards_running_hook_result(manager, monkeypatch, fails):
    started, release = threading.Event(), threading.Event()
    calls, posts, finished, decisions = [], [], [], []
    manager.set_on_finished_callback(lambda *args: finished.append(args))
    manager.set_on_decision_callback(lambda *args: decisions.append(args))

    def command(cmd, *_args, **_kwargs):
        calls.append(cmd)
        started.set()
        assert release.wait(5)
        if fails:
            raise RuntimeError("late failure")
        return '{"decision":"block","output":"late"}', True, 0

    def wait_for(_ready, timeout_ms):
        assert started.wait(2)
        return False

    monkeypatch.setattr(hm.HookWorker, "_run_command_sync", staticmethod(command))
    monkeypatch.setattr(
        hm, "dispatch", SimpleNamespace(is_owner_thread=lambda: True, post=posts.append, wait_for=wait_for)
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(hm, "_PARALLEL_EXECUTOR", pool)
        try:
            results = manager._execute_hooks_parallel(
                [hm.Hook(command="running"), hm.Hook(command="queued")], {"event_name": "PostToolUse"}
            )
        finally:
            release.set()

    assert calls == ["running"]
    assert all(not result.success and "timed out" in result.output for result in results)
    assert not finished and not decisions and not posts


@pytest.mark.parametrize("count", [1, 2])
def test_saturated_plugin_changed_workers_never_wait_on_their_own_pool(manager, monkeypatch, count):
    """单工作线程即可复现所有广播线程都在等待同一线程池的情况。"""
    monkeypatch.setattr(hm, "_PARALLEL_MAX_WORKERS", 1)
    monkeypatch.setattr(hm, "_PARALLEL_EXECUTOR", None)
    manager._hooks["PluginChanged"] = [
        hm.HookMatchRule(matcher=None, hooks=[hm.Hook(type="http", id=str(i)) for i in range(count)])
    ]
    calls = []

    def local_hook(hook, context, **kwargs):
        assert not kwargs["trigger_async"]
        assert "visited" not in context
        context["visited"] = True
        calls.append(hook.id)
        return hm.HookExecutionResult(True, hook.id)

    monkeypatch.setattr(manager, "_execute_hook", local_hook)
    with hm._get_parallel_executor() as pool:
        # 相同执行器只有一个工作线程，直接阻止嵌套提交，回归时不会真的挂死测试进程。
        submit = pool.submit
        monkeypatch.setattr(pool, "submit", lambda *_args, **_kwargs: pytest.fail("等待了广播自身占用的线程池"))
        results = submit(manager.trigger_event, "PluginChanged", {"action": "enabled"}).result(timeout=2)

    assert calls == [str(i) for i in range(count)]
    assert [r.output for r in results] == calls


def test_fast_background_hook_reports_start_before_end(manager):
    states = []
    manager.set_on_status_callback(lambda event, status, active: states.append(active))
    hook = hm.Hook(type="python", function="missing", add_output_to_context=False, statusMessage="执行中")

    manager._execute_hook(hook, {"event_name": "SessionStart"}, trigger_async=True)

    assert states == [True, False]


def test_rejected_background_hook_leaves_no_active_status(manager):
    states = []
    manager.set_on_status_callback(lambda event, status, active: states.append(active))

    def reject(_worker):
        raise RuntimeError("pool closed")

    manager._thread_pool = SimpleNamespace(start=reject)
    with pytest.raises(RuntimeError, match="pool closed"):
        manager._execute_hook(hm.Hook(statusMessage="执行中"), {"event_name": "SessionStart"}, trigger_async=True)
    assert states == [True, False]


def test_async_python_hook_resolves_registered_function_at_execution(manager):
    calls, queued = [], []
    manager._thread_pool = SimpleNamespace(start=queued.append)
    manager.register_function("observe", lambda **kwargs: calls.append(kwargs), owner="test")
    hook = hm.Hook(type="python", function="observe?key=value", add_output_to_context=False)
    manager._hooks["PostToolUse"] = [hm.HookMatchRule(matcher=None, hooks=[hook])]

    manager.trigger_event("PostToolUse", {"session_id": "one"})
    manager.trigger_event("PostToolUse", {"session_id": "two"})
    assert not calls
    queued[0].run()
    manager.unregister_functions_by_owner("test")
    queued[1].run()

    assert [(c["event"], c["context"]["session_id"], c["key"]) for c in calls] == [("PostToolUse", "one", "value")]


def test_status_handler_finishing_after_timeout_does_not_enqueue_output(manager, monkeypatch):
    monkeypatch.setattr(hm.HookWorker, "_run_command_sync", staticmethod(lambda *a, **kw: ("late", True, 0)))
    expired = threading.Event()
    calls = []

    def status(_event, _message, active):
        if not active:
            expired.set()

    manager.set_on_status_callback(status)
    manager.set_on_finished_callback(lambda *args: calls.append(args))
    manager._execute_hook(
        hm.Hook(command="local", statusMessage="执行中"),
        {"event_name": "PostToolUse"},
        trigger_async=False,
        expired=expired,
    )
    assert not calls


def test_task_starting_after_expiry_does_no_work(manager):
    expired = threading.Event()
    calls = []
    manager.register_function("observe", lambda **kwargs: calls.append(kwargs))
    expired.set()
    result = manager._execute_hook(
        hm.Hook(type="python", function="observe"),
        {"event_name": "PostToolUse"},
        trigger_async=False,
        expired=expired,
    )
    assert not calls
    assert not result.success and "timed out" in result.output


def test_background_wait_is_safe_if_future_was_cancelled_before_collection(manager):
    cancelled, completed = Future(), Future()
    cancelled.cancel()
    completed.set_result(hm.HookExecutionResult(True, "ok"))
    results = [None, None]
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(manager._collect_futures, {cancelled: 0, completed: 1}, results)
        try:
            task.result(timeout=2)
        finally:
            # 旧实现阻塞在 wait()，模拟执行器取走任务，保证回归失败时也能正常退出。
            cancelled.set_running_or_notify_cancel()
    assert not results[0].success and results[1].output == "ok"


def test_running_future_does_not_retain_completed_sibling_after_timeout(manager, monkeypatch):
    running = Future()
    running.set_running_or_notify_cancel()
    sibling = Future()
    reference = weakref.ref(sibling)
    posts = []

    def wait_for(_ready, _timeout_ms):
        sibling.set_result(hm.HookExecutionResult(True, "finished"))
        return False

    monkeypatch.setattr(
        hm, "dispatch", SimpleNamespace(is_owner_thread=lambda: True, post=posts.append, wait_for=wait_for)
    )
    results = [None, None]
    manager._collect_futures({running: 0, sibling: 1}, results)
    assert not results[0].success and results[1].output == "finished"
    del sibling
    assert reference() is None
    running.set_result(hm.HookExecutionResult(True, "late"))
    assert not posts
