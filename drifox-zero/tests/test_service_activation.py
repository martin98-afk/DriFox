"""用真实子进程验证服务冷启动、版本快照和空闲回收。"""

import asyncio
import json
import os
import sys
import time

import pytest

from drifox_zero import PluginManager, turns
from drifox_zero.loaders.process_service import ServiceError

SOURCE = """
import os, time
def read(n):
    if n == -1:
        os._exit(37)
    if n == -2:
        time.sleep(0.55)
    return [os.getpid(), n + 1]

def register_services(pool):
    pool.provide("service.worker:read", read)
"""


def wait_for(predicate):
    until = time.monotonic() + 8
    while not predicate():
        assert time.monotonic() < until
        time.sleep(0.01)


@pytest.fixture
def service(tmp_path):
    managers = []

    def start(body=SOURCE, **options):
        entry = tmp_path / "worker/services/__init__.py"
        entry.parent.mkdir(parents=True)
        entry.write_bytes(body.encode())
        manifest = tmp_path / "worker/.drifox-plugin/plugin.json"
        manifest.parent.mkdir()
        spec = dict(actions=["read"], lazy=True, **options)
        manifest.write_bytes(
            json.dumps(dict(name="worker", capabilities=["service.worker:read"], service_process=spec)).encode()
        )
        manager = PluginManager(tmp_path)
        managers.append(manager)
        ctx = manager.start()
        worker = ctx.registry._service_scopes["worker"].worker
        wait_for(lambda: not worker.snapshot()["pending"])
        return manager, worker, ctx["worker:read"], entry

    yield start
    for manager in managers:
        manager.close()


def test_single_activation_sleep_hot_swap_and_failure_rollback(service):
    manager, worker, read, entry = service(idle_timeout_ms=250)
    assert worker.snapshot()["dormant"] and not worker.snapshot()["starts"]
    first = turns.Version()

    async def batch():
        return await asyncio.gather(read(1), read(2), read(3), read(-2))

    results = first.run(asyncio.run, batch())
    assert len({pid for pid, _ in results}) == 1
    assert worker.snapshot()["starts"] == 1
    wait_for(lambda: worker.snapshot()["dormant"])
    entry.write_bytes(b"raise ValueError()")
    assert manager.reload_changed("worker")
    wait_for(lambda: not worker.snapshot()["pending"])
    assert worker.snapshot()["error"]
    assert asyncio.run(read(4))[1] == 5
    entry.write_bytes(SOURCE.replace("n + 1", "n + 2").encode())
    assert manager.reload_changed("worker")
    wait_for(lambda: not worker.snapshot()["pending"])
    assert not worker.snapshot()["error"]
    assert asyncio.run(read(4))[1] == 6
    wait_for(lambda: worker.snapshot()["dormant"])
    assert first.run(asyncio.run, read(4))[1] == 5
    assert asyncio.run(read(4))[1] == 6
    manager.close()
    wait_for(lambda: worker._current is None)


def test_state_after_idle_and_update(service):
    body = (
        SOURCE.replace("def read(n):", "count = 0\ndef read(n):\n    global count\n    count += 1").replace(
            "n + 1", "n + count"
        )
        + """
LIVE_SCHEMA = 1

def dump_live():
    return count

def restore_live(schema, saved):
    global count
    count = saved
    return True
"""
    )
    manager, worker, read, entry = service(body, idle_timeout_ms=250)
    assert asyncio.run(read(3))[1] == 4
    wait_for(lambda: worker.snapshot()["dormant"])
    assert asyncio.run(read(3))[1] == 5
    wait_for(lambda: worker.snapshot()["dormant"])
    entry.write_bytes((body + "\n# new").encode())
    manager.reload_changed("worker")
    wait_for(lambda: not worker.snapshot()["pending"])
    assert worker.snapshot()["generation"] == 2 and worker.snapshot()["dormant"]
    assert asyncio.run(read(3))[1] == 6


def test_restart_is_bounded_and_never_replays(service):
    _, worker, read, _ = service(restart_limit=1)
    first = asyncio.run(read(0))
    with pytest.raises(ServiceError, match="未重放"):
        asyncio.run(read(-1))
    assert worker.snapshot()["dormant"]
    assert asyncio.run(read(0))[0] != first[0]
    with pytest.raises(ServiceError, match="未重放"):
        asyncio.run(read(-1))
    assert not worker.snapshot()["ready"]
    with pytest.raises(ServiceError, match="不可用"):
        asyncio.run(read(0))


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS service policy")
def test_scoped_service_controls_before_import(service, tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.write_bytes(b"private")
    monkeypatch.setenv("DRIFOX_TEST_SECRET", "test-value")
    body = """
from pathlib import Path
import os, socket
def blocked(op):
    try:
        op()
    except PermissionError:
        return True
    return False

def listen():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))

checks = [blocked(lambda: Path(%r).read_bytes()), blocked(lambda: Path("output").touch()),
          blocked(listen), "DRIFOX_TEST_SECRET" not in os.environ]
def register_services(pool):
    pool.provide("service.worker:read", lambda: [os.getpid(), checks])
""" % str(outside)
    _, worker, read, _ = service(body, sandbox="scoped")
    pid, checks = asyncio.run(read())
    assert pid != os.getpid() and all(checks), checks
    assert worker.snapshot()["sandbox"] == "scoped"


@pytest.mark.parametrize("can_restore", [True, False])
def test_failed_idle_export_never_discards_running_state(service, can_restore):
    body = (
        SOURCE
        + """
LIVE_SCHEMA = 1

def dump_live():
    raise ValueError("state busy")

def restore_live(schema, saved):
    return True
"""
    )
    if not can_restore:
        body = body.replace("restore_live", "old_restore").replace('raise ValueError("state busy")', "return 42")
    _, worker, read, _ = service(body, idle_timeout_ms=250)
    pid, _ = asyncio.run(read(0))
    time.sleep(0.65)
    assert asyncio.run(read(2)) == [pid, 3]
    assert not worker.snapshot()["dormant"]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS service policy")
def test_scoped_live_downgrade_rejected(service):
    manager, worker, read, entry = service(sandbox="scoped")
    pid, _ = asyncio.run(read(0))
    manifest = entry.parents[1] / ".drifox-plugin/plugin.json"
    data = json.loads(manifest.read_bytes())
    del data["service_process"]["sandbox"]
    manifest.write_bytes(json.dumps(data).encode())
    with pytest.raises(PermissionError):
        manager.reload("worker")
    assert asyncio.run(read(1)) == [pid, 2]
    assert worker.snapshot()["sandbox"] == "scoped"
