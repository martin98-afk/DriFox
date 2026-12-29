"""桌面首窗的预编译等待必须可中断且有超时。"""

from types import SimpleNamespace

from plugins.extension_host import host


def test_compiler_can_finish_between_gui_ticks():
    worker = SimpleNamespace(is_alive=lambda: True)
    steps = host._yield_for_tool_compiler(worker)
    assert next(steps) == 4
    worker.is_alive = lambda: False
    assert list(steps) == []
    assert list(host._yield_for_tool_compiler(worker)) == []


def test_stalled_compiler_falls_back_without_join(monkeypatch):
    times = iter((0.0, 0.1, 0.6, 0.76))
    monkeypatch.setattr(host, "time", SimpleNamespace(monotonic=times.__next__))
    worker = SimpleNamespace(is_alive=lambda: True)
    assert list(host._yield_for_tool_compiler(worker)) == [4, 4]
