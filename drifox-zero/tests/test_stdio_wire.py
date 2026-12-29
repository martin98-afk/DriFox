"""用真实子进程检查跨语言握手、消息边界和卸载。"""

import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from drifox_zero.loaders._stdio_service import StdioLifetime, StdioSpec, StdioWorker, encode_request
from drifox_zero.loaders.process_service import ServiceError

_CID = "service.sample:read"
_READY = """import json, sys, time
print('[0,true,["read"]]', flush=True)
"""
_ECHO = (
    _READY
    + """
for line in sys.stdin.buffer:
    seq, action, args, kwargs = json.loads(line)
    if action == "@health":
        reply = [seq, True, True]
    elif args == ["fail"]:
        reply = [seq, False, "private reason"]
    else:
        reply = [seq, True, [action, args, kwargs]]
    print(json.dumps(reply), flush=True)
"""
)


class StdioWireTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        (self.path / "services").mkdir()
        self.lifetime = StdioLifetime()
        self.addCleanup(self.lifetime.close)

    def start(self, source):
        (self.path / "services/main.py").write_bytes(source.encode())
        spec = StdioSpec.parse({"runtime": "python", "entry": "main.py"})
        worker = StdioWorker(self.path, [_CID], 4, spec, sys.executable, self.lifetime)
        self.addCleanup(worker.close)
        return worker

    def test_registration_must_exactly_match_declared_actions(self):
        for actions in ("[]", '["other"]', '["read","extra"]', '["read","read"]'):
            with self.subTest(actions=actions), self.assertRaises(ValueError):
                self.start(f"print('[0,true,{actions}]', flush=True)\n")

    def test_error_does_not_break_next_request_or_leak_details(self):
        worker = self.start(_ECHO)
        worker.call("health")
        with self.assertRaises(ServiceError) as raised:
            worker.request(encode_request(_CID, ["fail"], {}))
        self.assertNotIn("private reason", str(raised.exception))
        args = ["多行\n消息", [1, 2, None]]
        kwargs = {"other": True}
        self.assertEqual(worker.request(encode_request(_CID, args, kwargs)), ["read", args, kwargs])

    def test_invalid_reply_cannot_be_delivered(self):
        for reply in ("[2,true,1]", "[true,true,1]", "[1,1,1]", "[1,true,NaN]", "[1,true,1e999]", "{"):
            with self.subTest(reply=reply):
                worker = self.start(_READY + f"input()\nprint({reply!r}, flush=True)\n")
                with self.assertRaises(ValueError):
                    worker.request(encode_request(_CID, [], {}))

    def test_unterminated_and_oversize_lines_are_rejected(self):
        for data in ('b"[1,true,1]"', 'b" " * (4 * 1024 * 1024) + b"[1,true,1]\\n"'):
            with self.subTest(data=data):
                worker = self.start(_READY + f"input()\nsys.stdout.buffer.write({data})\n")
                with self.assertRaises((EOFError, ValueError)):
                    worker.request(encode_request(_CID, [], {}))

    def test_timeout_covers_blocked_pipe_write_and_close_reaps_process(self):
        worker = self.start(_READY + "time.sleep(30)\n")
        process = worker.process
        worker.timeout = 0.1
        with self.assertRaises(TimeoutError):
            worker.request(encode_request(_CID, ["x" * (3 * 1024 * 1024)], {}))
        worker.close()
        self.assertIsNotNone(process.poll())
        self.assertFalse(worker._thread.is_alive())

    def test_unload_interrupts_pending_read_and_blocks_new_workers(self):
        started = self.path / "started"
        worker = self.start(
            _READY + f"from pathlib import Path\ninput()\nPath({str(started)!r}).touch()\ntime.sleep(30)\n"
        )
        process = worker.process
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(worker.request, encode_request(_CID, [], {}))
            deadline = time.monotonic() + 2
            while not started.exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.005)
            self.lifetime.close()
            with self.assertRaises(EOFError):
                pending.result(timeout=2)
        process.wait(timeout=2)
        with self.assertRaises(RuntimeError):
            self.start(_ECHO)


    def test_closed_lifetime_refuses_before_creating_a_process(self):
        from unittest.mock import patch

        self.lifetime.close()
        with patch("subprocess.Popen") as popen, self.assertRaises(RuntimeError):
            self.start(_ECHO)
        popen.assert_not_called()

    def test_failed_cleanup_cannot_strand_next_reload(self):
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        from drifox_zero.loaders.process_service import Supervisor

        plugin = SimpleNamespace(path=self.path, name="sample", manifest={"service_process": {"actions": ["read"]}})
        supervisor = Supervisor(plugin)
        broken, good = Mock(), Mock()
        broken.call.side_effect = ValueError()
        broken.close.side_effect = subprocess.TimeoutExpired("worker", 1)
        try:
            with patch.object(supervisor, "_start_worker", side_effect=[broken, good]):
                supervisor.reload()
                self.assertTrue(supervisor._settled.wait(3))
                self.assertEqual(supervisor.snapshot()["error"], "ValueError")
                supervisor.reload()
                self.assertTrue(supervisor._settled.wait(3))
                self.assertEqual(supervisor.snapshot()["generation"], 2)
        finally:
            supervisor.close()
            supervisor.join()
        good.close.assert_called_once()
