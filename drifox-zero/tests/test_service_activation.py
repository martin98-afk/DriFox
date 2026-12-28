"""用真实子进程验证服务冷启动、版本快照和空闲回收。"""

import asyncio
import json
import os
import sys
import time

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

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


class ServiceActivationTests(unittest.TestCase):
    def setUp(self):
        self.tmp_path = Path(self.enterContext(TemporaryDirectory()))

    def service(self, body=SOURCE, **options):
        tmp_path = self.tmp_path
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
        self.addCleanup(manager.close)
        ctx = manager.start()
        worker = getattr(ctx.registry._service_scopes["worker"], "worker")
        wait_for(lambda: not worker.snapshot()["pending"])
        return manager, worker, ctx["worker:read"], entry

    def test_cancelled_and_revoked_calls_never_reach_worker(self):
        manager, worker, read, _ = self.service()
        registry = manager.ctx.registry
        cid = "service.worker:read"
        policy = {cid}
        pool = registry.build_pool(plugin="consumer", host=None, surface=manager.ctx.surface, declared={cid})
        action = pool[cid]
        started = asyncio.Event()
        invoke = worker._invoke

        async def queue():
            loop = asyncio.get_running_loop()

            def observed(*args, **kwargs):
                loop.call_soon_threadsafe(started.set)
                return invoke(*args, **kwargs)

            with patch.object(worker, "_invoke", observed):
                with worker._calls:
                    cancelled = asyncio.create_task(read(1))
                    await asyncio.wait_for(started.wait(), 2)
                    cancelled.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await cancelled
                    started.clear()
                    revoked = asyncio.create_task(action(2))
                    await asyncio.wait_for(started.wait(), 2)
                    with patch.object(registry, "resolve_declared", lambda _: policy):
                        policy.clear()
                        registry.invalidate_declared("consumer")
                        policy.add(cid)
                        registry.invalidate_declared("consumer")
                with self.assertRaises(PermissionError):
                    await revoked

        asyncio.run(queue())
        assert not worker.snapshot()["starts"]
        assert not worker.snapshot()["error"]
        assert asyncio.run(read(3))[1] == 4

    def test_activation_does_not_return_internal_generation_as_cleanup(self):
        _, worker, _, _ = self.service()
        self.assertIsNone(worker.reload())
        wait_for(lambda: not worker.snapshot()["pending"])
        self.assertEqual(worker.snapshot()["generation"], 2)

    def test_max_pending_and_delivery_recheck(self):
        manager, worker, read, _ = self.service(max_pending=1)
        actions = []
        client = manager.ctx.plugin(lambda ctx: actions.append(ctx["worker:read"]), name="consumer")

        async def submit():
            # 真实进程已执行请求，结果交付前撤掉消费方。不能回滚或重放，也不能交给旧句柄。
            pid, _ = await read(0)
            image = worker._current
            original = image.request
            started = asyncio.Event()
            loop = asyncio.get_running_loop()
            import threading

            resume = threading.Event()

            def hold(data):
                result = original(data)
                loop.call_soon_threadsafe(started.set)
                assert resume.wait(3)
                return result

            with patch.object(image, "request", hold):
                pending = asyncio.create_task(actions.pop()(2))
                try:
                    await asyncio.wait_for(started.wait(), 2)
                    with self.assertRaisesRegex(ServiceError, "过多请求"):
                        await read(1)
                    client.dispose()
                finally:
                    resume.set()
                with self.assertRaises(PermissionError):
                    await pending
            assert await read(3) == [pid, 4]
            assert not worker.snapshot()["error"]

        asyncio.run(submit())

    def test_single_activation_sleep_hot_swap_and_failure_rollback(self):
        manager, worker, read, entry = self.service(idle_timeout_ms=250)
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

    def test_state_after_idle_and_update(self):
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
        manager, worker, read, entry = self.service(body, idle_timeout_ms=250)
        assert asyncio.run(read(3))[1] == 4
        wait_for(lambda: worker.snapshot()["dormant"])
        assert asyncio.run(read(3))[1] == 5
        wait_for(lambda: worker.snapshot()["dormant"])
        entry.write_bytes((body + "\n# new").encode())
        manager.reload_changed("worker")
        wait_for(lambda: not worker.snapshot()["pending"])
        assert worker.snapshot()["generation"] == 2 and worker.snapshot()["dormant"]
        assert asyncio.run(read(3))[1] == 6

    def test_restart_is_bounded_and_never_replays(self):
        _, worker, read, _ = self.service(restart_limit=1)
        first = asyncio.run(read(0))
        with self.assertRaisesRegex(ServiceError, "未重放"):
            asyncio.run(read(-1))
        assert worker.snapshot()["dormant"]
        assert asyncio.run(read(0))[0] != first[0]
        with self.assertRaisesRegex(ServiceError, "未重放"):
            asyncio.run(read(-1))
        assert not worker.snapshot()["ready"]
        with self.assertRaisesRegex(ServiceError, "不可用"):
            asyncio.run(read(0))

    @unittest.skipUnless(sys.platform == "darwin", "macOS service policy")
    def test_scoped_service_controls_before_import(self):
        tmp_path = self.tmp_path
        outside = tmp_path / "outside"
        outside.write_bytes(b"private")
        self.enterContext(patch.dict(os.environ, {"DRIFOX_TEST_SECRET": "test-value"}))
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
        _, worker, read, _ = self.service(body, sandbox="scoped")
        pid, checks = asyncio.run(read())
        assert pid != os.getpid() and all(checks), checks
        assert worker.snapshot()["sandbox"] == "scoped"

    def test_wasi_missing_backend_never_falls_back_to_host(self):
        from types import SimpleNamespace
        from drifox_zero.loaders.process_service import Supervisor

        plugin = SimpleNamespace(manifest={"service_process": {"actions": ["read"], "sandbox": "wasi"}})
        for root in ("", "relative", str(self.tmp_path), str(self.tmp_path / "missing")):
            with patch.dict(os.environ, {"DRIFOX_WASI_RUNTIME": root}), self.assertRaises(PermissionError):
                Supervisor(plugin)

    @unittest.skipUnless(os.environ.get("DRIFOX_WASI_RUNTIME"), "需要外部 WASI 运行时")
    def test_wasi_guest_readonly_no_network_or_environment(self):
        self.enterContext(patch.dict(os.environ, {"DRIFOX_TEST_SECRET": "not-for-guest"}))
        private = self.tmp_path / "private"
        private.write_bytes(b"private")
        body = """
from pathlib import Path
import os, sys
def blocked(op):
    try:
        op()
    except (OSError, ImportError, AttributeError, NotImplementedError):
        return True
    return False

checks = [
    blocked(lambda: Path(%r).read_bytes()),
    blocked(lambda: Path("../private").read_bytes()),
    blocked(lambda: Path("services/output").write_bytes(b"bad")),
    blocked(lambda: Path("services/__init__.py").write_bytes(b"bad")),
    blocked(lambda: __import__("socket").socket()),
    blocked(lambda: __import__("subprocess").run(["echo", "example"])),
    "DRIFOX_TEST_SECRET" not in os.environ,
    Path("services/__init__.py").is_file(),
]
def read(value):
    print("diagnostic")
    return [sys.platform, checks, value]
def register_services(pool):
    pool.provide("service.worker:read", read)
""" % str(private)
        manager, worker, read, entry = self.service(body, sandbox="wasi")
        platform, checks, payload = asyncio.run(read("测试" * 30000))
        assert platform == "wasi" and all(checks), checks
        assert payload == "测试" * 30000
        assert worker.snapshot()["sandbox"] == "wasi"
        entry.write_bytes((body + "\ndef __drifox_health__(): return False").encode())
        manager.reload("worker")
        wait_for(lambda: not worker.snapshot()["pending"])
        assert worker.snapshot()["error"]
        assert asyncio.run(read(10))[2] == 10
        manifest = entry.parents[1] / ".drifox-plugin/plugin.json"
        data = json.loads(manifest.read_bytes())
        del data["service_process"]["sandbox"]
        manifest.write_bytes(json.dumps(data).encode())
        with self.assertRaises(PermissionError):
            manager.reload("worker")

    @unittest.skipUnless(os.environ.get("DRIFOX_WASI_RUNTIME"), "需要外部 WASI 运行时")
    def test_wasi_timeout_and_worker_recovery(self):
        body = """
def run(value):
    if not value:
        while True:
            pass
    return value
def register_services(pool):
    pool.provide("service.worker:read", run)
"""
        _, worker, read, _ = self.service(body, sandbox="wasi", restart_limit=1, timeout_ms=2000)
        assert asyncio.run(read(7)) == 7
        with self.assertRaisesRegex(ServiceError, "未重放"):
            asyncio.run(read(0))
        assert asyncio.run(read(8)) == 8
        assert worker.snapshot()["starts"] == 2

    @unittest.skipUnless(os.environ.get("DRIFOX_WASI_RUNTIME"), "需要外部 WASI 运行时")
    def test_wasi_host_pipe_closes_during_busy_action(self):
        from drifox_zero.loaders._service_worker import encode, receive
        from drifox_zero.loaders._wasi_process import runtime_root
        from drifox_zero.loaders.process_service import _Worker

        source = """
import os
from struct import pack
def run():
    # 发送进入忙循环的标记，不再读取 stdin。
    os.write(1, pack("!I", 4) + b"true")
    while True:
        pass
def register_services(pool):
    pool.provide("service.worker:read", run)
"""
        entry = self.tmp_path / "services/__init__.py"
        entry.parent.mkdir()
        entry.write_bytes(source.encode())
        worker = _Worker(self.tmp_path, ("service.worker:read",), 5, wasi_root=runtime_root())
        self.addCleanup(worker.close)
        worker.channel.sendall(encode(["service.worker:read", [], {}]))
        self.assertIs(receive(worker.channel, time.monotonic() + 3), True)
        process = worker.process
        # 仅终止宿主存活管道，不关闭业务套接字、不调用终止进程 API。
        getattr(process, "_lifeline").close()
        process.join(3)
        self.assertFalse(process.is_alive())
        self.assertFalse(any(thread.is_alive() for thread in getattr(process, "_threads")))

    @unittest.skipUnless(os.environ.get("DRIFOX_WASI_RUNTIME"), "需要外部 WASI 运行时")
    def test_wasi_unload_interrupts_busy_guest_while_calls_lock_is_held(self):
        from drifox_zero.loaders._service_worker import encode, receive

        source = """
import os
from struct import pack
def run(n):
    if n:
        return n
    os.write(1, pack("!I", 4) + b"true")
    while True:
        pass
def register_services(pool):
    pool.provide("service.worker:read", run)
"""
        _, supervisor, read, _ = self.service(source, sandbox="wasi", timeout_ms=15000)
        self.assertEqual(asyncio.run(read(7)), 7)
        with supervisor._calls:
            worker = supervisor._current.active
            worker.channel.sendall(encode(["service.worker:read", [0], {}]))
            self.assertIs(receive(worker.channel, time.monotonic() + 3), True)
            # 业务锁阻止后台清理接管进程，验证卸载主动中止客户机。
            supervisor.close()
            worker.process._process.wait(timeout=3)
            self.assertFalse(worker.process.is_alive())
        supervisor.join()
        self.assertFalse(any(thread.is_alive() for thread in worker.process._threads))

    def test_unloaded_wasi_rejects_late_start(self):
        import io
        from drifox_zero.loaders._wasi_process import WasiLifetime

        lifetime = WasiLifetime()
        first, second, late = io.BytesIO(), io.BytesIO(), io.BytesIO()
        lifetime.attach(first)
        lifetime.attach(second)
        self.assertEqual(first.getvalue(), b"1")
        lifetime.release(first)
        lifetime.close()
        lifetime.close()
        self.assertTrue(first.closed and second.closed)
        with self.assertRaises(RuntimeError):
            lifetime.attach(late)
        self.assertTrue(late.closed)

    def test_failed_idle_export_never_discards_running_state(self):
        self.check_failed_export(True)

    def test_missing_restore_never_discards_running_state(self):
        self.check_failed_export(False)

    def check_failed_export(self, can_restore):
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
        _, worker, read, _ = self.service(body, idle_timeout_ms=250)
        pid, _ = asyncio.run(read(0))
        time.sleep(0.65)
        assert asyncio.run(read(2)) == [pid, 3]
        assert not worker.snapshot()["dormant"]

    @unittest.skipUnless(sys.platform == "darwin", "macOS service policy")
    def test_scoped_live_downgrade_rejected(self):
        manager, worker, read, entry = self.service(sandbox="scoped")
        pid, _ = asyncio.run(read(0))
        manifest = entry.parents[1] / ".drifox-plugin/plugin.json"
        data = json.loads(manifest.read_bytes())
        del data["service_process"]["sandbox"]
        manifest.write_bytes(json.dumps(data).encode())
        with self.assertRaises(PermissionError):
            manager.reload("worker")
        assert asyncio.run(read(1)) == [pid, 2]
        assert worker.snapshot()["sandbox"] == "scoped"
