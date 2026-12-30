"""诊断采样不展开源码，也不能让已返回的工作线程栈存活到下次采样。"""

import sys
import threading
import traceback
import weakref

from plugins.foundation.infra.telemetry.startup import _thread_depths


def test_only_depths_escape_sampling(monkeypatch):
    class Payload:
        pass

    ready, finish = threading.Event(), threading.Event()
    refs = []

    def worker():
        payload = Payload()
        refs.append(weakref.ref(payload))
        ready.set()
        finish.wait(5)

    thread = threading.Thread(target=worker, name="depth-probe")
    thread.start()
    try:
        assert ready.wait(5)
        monkeypatch.setattr(sys, "tracebacklimit", 3, raising=False)

        def unexpected(*args, **kwargs):
            raise AssertionError("仅统计深度时不应构造带源码的摘要")

        monkeypatch.setattr(traceback, "extract_stack", unexpected)
        count, depths = _thread_depths()
        assert count >= 2 and depths["depth-probe"] == 3
        assert depths[threading.current_thread().name] == 3
    finally:
        finish.set()
        thread.join(5)
    assert refs[0]() is None
