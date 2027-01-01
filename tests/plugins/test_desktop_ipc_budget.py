"""桌面收件箱、公平调度与慢调用诊断。只替换调度 API，不改 pytest 进程的优先级。"""

import sys
from collections import deque
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from drifox_zero import turns
from plugins.backend_host import desktop_ipc


def test_inbox_yields_between_deliveries_and_keeps_each_turn():
    events = deque()
    inbox = desktop_ipc.DesktopInbox(events.append)
    seen = []
    first, second = turns.Version(), turns.Version()
    for i in range(1000):
        version = first if i % 2 == 0 else second
        version.run(inbox.post, lambda index=i: seen.append((index, turns.current())))
    assert len(events) == 1
    events.append(lambda: seen.append("input"))
    events.popleft()()
    events.popleft()()
    assert seen == [(0, first), "input"]
    while events:
        assert len(events) == 1
        events.popleft()()
    assert seen[2:] == [(i, first if i % 2 == 0 else second) for i in range(1, 1000)]


def test_nested_loop_exception_and_close_do_not_strand_or_resurrect_notifications():
    events = deque()
    inbox = desktop_ipc.DesktopInbox(events.append)
    calls = []

    def nested():
        events.popleft()()
        raise ValueError("first")

    inbox.post(nested)
    inbox.post(lambda: calls.append("second"))
    inbox.post(lambda: calls.append("late"))
    with pytest.raises(ValueError):
        events.popleft()()
    assert calls == ["second"]
    inbox.close()
    inbox.post(lambda: calls.append("closed"))
    events.popleft()()
    assert not events and calls == ["second"]


def test_audit_limits_warnings_and_omits_arguments(monkeypatch):
    from loguru import logger

    now = [0]
    monkeypatch.setattr(desktop_ipc, "time", SimpleNamespace(monotonic=lambda: now[0]))
    warning = Mock()
    monkeypatch.setattr(logger, "warning", warning)
    audit = desktop_ipc.DesktopCallAudit()
    for _ in range(15):
        audit("invoke", 0.0001)
    warning.assert_not_called()
    audit("invoke", 0.001)
    audit("private operation", 0.020)
    assert warning.call_count == 1
    now[0] = 6
    audit("private operation", 0.050)
    assert warning.call_count == 2
    assert "private operation" not in repr(warning.call_args)
    assert audit.count == 1 and audit.slow == 2 and audit.peak_ms == 50


@pytest.mark.parametrize(
    "platform,priority,cores,reserve",
    [
        ("linux", 0, 3, 0),
        ("linux", 10, 4, 1),
        ("linux", 0, 14, 2),
        ("darwin", 0, 12, 0),
    ],
)
def test_only_lower_worker_priority_within_allowed_cpu_set(monkeypatch, platform, priority, cores, reserve):
    allowed = list(range(3, 3 + cores * 2, 2))
    api = SimpleNamespace(
        environ={},
        PRIO_PROCESS=0,
        getpriority=lambda *_: priority,
        setpriority=Mock(),
        sched_getaffinity=lambda pid: set(allowed),
        sched_setaffinity=Mock(),
    )
    monkeypatch.setattr(main, "os", api)
    monkeypatch.setattr(main, "sys", SimpleNamespace(platform=platform))
    main._schedule_backend()
    if priority < 5:
        api.setpriority.assert_called_once_with(0, 0, 5)
    else:
        api.setpriority.assert_not_called()
    if reserve:
        api.sched_setaffinity.assert_called_once_with(0, allowed[:-reserve])
    else:
        api.sched_setaffinity.assert_not_called()
    api.environ["DRIFOX_BACKEND_SCHEDULING"] = "0"
    api.setpriority.reset_mock()
    api.sched_setaffinity.reset_mock()
    main._schedule_backend()
    api.setpriority.assert_not_called()
    api.sched_setaffinity.assert_not_called()


def test_windows_worker_below_normal_and_denied_adjustment(monkeypatch):
    worker = Mock()
    worker.nice.return_value = 32
    worker.cpu_affinity.return_value = [1, 3, 5, 7]
    api = SimpleNamespace(
        Process=lambda: worker, NORMAL_PRIORITY_CLASS=32, BELOW_NORMAL_PRIORITY_CLASS=16384, Error=OSError
    )
    monkeypatch.setitem(sys.modules, "psutil", api)
    monkeypatch.setattr(main, "os", SimpleNamespace(environ={}, cpu_count=lambda: 8))
    monkeypatch.setattr(main, "sys", SimpleNamespace(platform="win32"))
    main._schedule_backend()
    worker.nice.assert_called_with(16384)
    worker.cpu_affinity.assert_called_with([1, 3, 5])
    worker.nice.side_effect = PermissionError()
    worker.cpu_affinity.side_effect = PermissionError()
    main._schedule_backend()
    worker.cpu_affinity.reset_mock()
    main.os.cpu_count = lambda: 128
    main._schedule_backend()
    worker.cpu_affinity.assert_not_called()
