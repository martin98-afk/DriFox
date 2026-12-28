"""真实 spawn 子进程。退出、阻塞和原生扩展仅在隔离进程中执行。"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import unittest
from pathlib import Path

from drifox_zero import PluginManager
from drifox_zero.loaders.process_service import ServiceError

SOURCE = """
import os, time
def read(n):
    if n == -1: os._exit(37)
    if n == -2: time.sleep(20)
    if n == -3: raise ValueError()
    return [os.getpid(), n + 1]

def register_services(pool):
    pool.provide("service.worker:read", read)
"""


class SnapshotTests(unittest.TestCase):
    def test_wasi_snapshot_rejects_multiply_linked_data_before_copy(self):
        from drifox_zero.loaders._service_image import ServiceImage
        from drifox_zero.loaders.process_service import snapshot_files

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "sample"
            entry = root / "services/__init__.py"
            entry.parent.mkdir(parents=True)
            entry.touch()
            data = Path(folder) / "outside"
            data.write_bytes(b"test")
            linked = entry.parent / "data.bin"
            try:
                linked.hardlink_to(data)
            except OSError:
                self.skipTest("当前文件系统不支持硬链接")
            self.assertEqual(dict(snapshot_files(root))[linked], b"test")
            with self.assertRaises(PermissionError):
                list(snapshot_files(root, private=True))
            with self.assertRaises(PermissionError):
                ServiceImage(root, (), 1, "wasi")
            linked.unlink()
            self.assertEqual(list(snapshot_files(root, private=True)), [(entry, b"")])

    def test_relative_root_keeps_paths_and_never_follows_plugin_links(self):
        from contextlib import chdir

        from drifox_zero.loaders.process_service import snapshot_files

        with tempfile.TemporaryDirectory() as folder, chdir(folder):
            root = Path(".drifox/plugins/demo")
            entry = root / "services/__init__.py"
            entry.parent.mkdir(parents=True)
            entry.touch()
            self.assertEqual(list(snapshot_files(root)), [(entry, b"")])
            alias = root.parent / "alias"
            for path, target, plugin, component in (
                (alias, root, alias, "services"),
                (root / "ui", entry.parent, root, "ui"),
                (entry.parent / "copy.py", entry, root, "services"),
            ):
                with self.subTest(path=path):
                    try:
                        path.symlink_to(target.resolve(), target_is_directory=target.is_dir())
                    except OSError:
                        self.skipTest("当前平台无法创建测试链接")
                    with self.assertRaises(PermissionError):
                        list(snapshot_files(plugin, component))
                    path.unlink()


class ProcessTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.entry = root / "worker/services/__init__.py"
        self.entry.parent.mkdir(parents=True)
        self.manifest = root / "worker/.drifox-plugin/plugin.json"
        self.manifest.parent.mkdir()
        self.options = dict(
            name="worker",
            capabilities=["service.worker:read"],
            service_process=dict(actions=["read"], timeout_ms=1500, health_interval_ms=250),
        )
        self.manifest.write_bytes(json.dumps(self.options).encode())
        self.entry.write_bytes(SOURCE.encode())
        self.manager = PluginManager(root)
        self.addCleanup(self.manager.close)
        self.ctx = self.manager.start()
        self.read = self.ctx["worker:read"]
        self.worker = getattr(self.ctx.registry._service_scopes["worker"], "worker")

    def wait(self):
        start = time.monotonic()
        while self.worker.snapshot()["pending"]:
            self.assertLess(time.monotonic() - start, 8)
            time.sleep(0.01)
        return self.worker.snapshot()

    def save(self, source):
        self.entry.write_bytes(source.encode())
        self.assertEqual(self.manager.reload_changed("worker"), ("worker",))
        return self.wait()

    def test_three_stateless_workers_keep_session_identity_and_retire(self):
        from drifox_zero import turns

        first = turns.Version()
        original = first.run(asyncio.run, self.read(3))
        self.save(SOURCE.replace("n + 1", "n + 2"))
        second = turns.Version()
        middle = second.run(asyncio.run, self.read(3))
        self.save(SOURCE.replace("n + 1", "n + 3"))
        new = asyncio.run(self.read(3))
        self.assertEqual([original[1], middle[1], new[1]], [4, 5, 6])
        self.assertEqual(len({original[0], middle[0], new[0]}), 3)
        self.assertEqual(first.run(asyncio.run, self.read(3)), original)
        self.assertEqual(second.run(asyncio.run, self.read(3)), middle)
        worker, = self.worker._retained
        del first
        # 退役线程自己负责 join。并发 join 同一进程会争用 waitpid，先确认快照已由该线程释放。
        deadline = time.monotonic() + 3
        while Path(worker.temp.name).exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(Path(worker.temp.name).exists())
        self.assertFalse(worker.process.is_alive())
        self.assertEqual(asyncio.run(self.read(3)), new)

    def test_crash_timeout_health_and_retry(self):
        pid, value = asyncio.run(self.read(3))
        self.assertNotEqual(pid, os.getpid())
        self.assertEqual(value, 4)
        self.assertNotIn("_isolated_services", sys.modules)
        self.assertEqual(self.save(SOURCE + "\ndef __drifox_health__(): return False")["error"], "ServiceError")
        self.assertEqual(self.save("import os; os._exit(1)")["generation"], 1)
        self.assertEqual(asyncio.run(self.read(4)), [pid, 5])
        for failure in (-1, -2):
            self.assertFalse(self.save(SOURCE.replace("n + 1", f"n + {abs(failure) + 4}"))["error"])
            with self.assertRaises(ServiceError):
                asyncio.run(self.read(-3))
            self.assertNotEqual(asyncio.run(self.read(4))[0], pid)
            with self.assertRaisesRegex(ServiceError, "未重放"):
                asyncio.run(self.read(failure))
            self.assertEqual(asyncio.run(self.read(4)), [pid, 5])
            self.assertEqual(self.worker.snapshot()["generation"], 1)

    def test_newest_save_wins_and_slow_prepare_does_not_hold_callers(self):
        old = asyncio.run(self.read(1))
        marker = self.entry.parents[2] / "started"
        self.entry.write_bytes((SOURCE + f"""
from pathlib import Path
Path({str(marker)!r}).touch()
time.sleep(0.5)
""").encode())
        self.manager.reload_changed("worker")
        deadline = time.monotonic() + 5
        while not marker.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.assertEqual(asyncio.run(self.read(1)), old)
        self.assertTrue(self.worker.snapshot()["pending"])
        self.assertEqual(self.save(SOURCE.replace("n + 1", "n + 8"))["generation"], 3)
        self.assertEqual(asyncio.run(self.read(1))[1], 9)

    def test_post_publish_health_rollback_without_caller(self):
        original = asyncio.run(self.read(1))
        status = self.save(
            SOURCE
            + """
checks = 0
def __drifox_health__():
    global checks
    checks += 1
    return checks == 1
"""
        )
        self.assertEqual(status["generation"], 2)
        deadline = time.monotonic() + 3
        while self.worker.snapshot()["generation"] != 1:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.assertEqual(asyncio.run(self.read(1)), original)

    def test_migration_and_refusal_to_downgrade(self):
        self.wait()
        body = (
            SOURCE
            + """
LIVE_SCHEMA = 1
def dump_live(): return [17]
def restore_live(v, payload):
    global count
    count = payload[0] + v
    return True
"""
        )
        self.save(body)
        self.assertFalse(self.save(body.replace("n + 1", "n + count"))["error"])
        self.assertEqual(asyncio.run(self.read(3))[1], 21)
        self.assertTrue(self.save(body.replace("return True", "return False"))["error"])
        self.assertEqual(asyncio.run(self.read(3))[1], 21)
        del self.options["service_process"]
        self.manifest.write_bytes(json.dumps(self.options).encode())
        with self.assertRaises(PermissionError):
            self.manager.reload_changed("worker")

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("clang"), "macOS clang")
    def test_native_extension_rebuilt_in_place(self):
        self.wait()
        library = self.entry.parent / ("native" + sysconfig.get_config_var("EXT_SUFFIX"))
        body = SOURCE.replace("import os, time", "import os, time\nfrom . import native")
        self.entry.write_bytes(body.replace("n + 1", "n + native.value()").encode())
        pids = set()
        for value in (8, 9):
            c = """
#include <Python.h>
static PyObject *value(PyObject *self, PyObject *args){return PyLong_FromLong(VALUE);}
static PyMethodDef methods[] = {{"value",value,METH_NOARGS,NULL},{NULL}};
static struct PyModuleDef def = {PyModuleDef_HEAD_INIT,"native",NULL,-1,methods};
PyMODINIT_FUNC PyInit_native(void){return PyModule_Create(&def);}
"""
            subprocess.run(
                [
                    "clang",
                    "-x",
                    "c",
                    "-",
                    "-bundle",
                    "-undefined",
                    "dynamic_lookup",
                    "-I" + sysconfig.get_path("include"),
                    f"-DVALUE={value}",
                    "-o",
                    str(library),
                ],
                input=c.encode(),
                check=True,
            )
            self.assertEqual(self.manager.reload_changed("worker"), ("worker",))
            self.assertFalse(self.wait()["error"])
            pid, result = asyncio.run(self.read(10))
            self.assertEqual(result, value + 10)
            pids.add(pid)
        self.assertEqual(len(pids), 2)
        self.assertNotIn(os.getpid(), pids)
        self.assertNotIn("_isolated_services.native", sys.modules)
