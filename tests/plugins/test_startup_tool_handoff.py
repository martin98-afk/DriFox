"""桌面首窗的预编译等待必须可中断且有超时。"""

import threading
from types import SimpleNamespace

from plugins.extension_host import host
from plugins.extension_host.loaders import tool_preflight


def test_compiler_can_finish_between_gui_ticks():
    ready = threading.Event()
    steps = host._yield_for_tool_compiler(ready)
    assert next(steps) == 4
    ready.set()
    assert list(steps) == []
    assert list(host._yield_for_tool_compiler(ready)) == []


def test_stalled_compiler_falls_back_without_join(monkeypatch):
    times = iter((0.0, 0.1, 0.2, 0.26))
    monkeypatch.setattr(host, "time", SimpleNamespace(monotonic=times.__next__))
    ready = threading.Event()
    assert list(host._yield_for_tool_compiler(ready)) == [4, 4]


def test_handoff_does_not_wait_for_compiler_process_teardown(monkeypatch):
    ready = threading.Event()
    on_close = []
    monkeypatch.setattr(tool_preflight, "close_compiler", lambda: on_close.append(ready.is_set()))
    tool_preflight.prepare_startup((), ready)
    assert on_close == [True]


def test_discovery_only_publishes_enabled_unblocked_paths_after_scan(monkeypatch, tmp_path):
    started = threading.Event()
    finished = threading.Event()
    prepared = []

    def scan(path, *, background):
        assert background and path == tmp_path
        yield 4

    def prepare(directories, ready):
        prepared.extend(directories)
        ready.set()
        finished.set()

    def plugins():
        return [
            SimpleNamespace(path=tmp_path / "x", load_blocked=True),
            SimpleNamespace(path=tmp_path / "y", load_blocked=False),
        ]

    pm = SimpleNamespace(initialize_steps=scan, get_enabled_plugins=plugins)
    monkeypatch.setattr(tool_preflight, "warm_frozen_compiler", lambda *, startup: started.set() if startup else None)
    monkeypatch.setattr(tool_preflight, "prepare_startup", prepare)
    for cancel in (True, False):
        started.clear()
        finished.clear()
        steps = host._discover_with_tool_preparation(pm, tmp_path)
        assert next(steps) == 4
        try:
            assert started.wait(5)
            assert not finished.is_set()
            if not cancel:
                assert list(steps) == []
        finally:
            steps.close()
        assert finished.wait(5)
        assert prepared == ([] if cancel else [tmp_path / "y"])


def test_backend_ready_waits_for_provider_registration(monkeypatch, tmp_path):
    """模型路由可在就绪回调里立即查表，不能观察到还在构造的注册表。"""
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import Mock

    from drifox_zero.loaders import service_loader
    from plugins.extension_host import dependencies
    from plugins.extension_host.loaders import runtime_component_loader
    from plugins.extension_host.managers.plugin_manager import PluginManager

    entered, finish, registered, announced = (threading.Event() for _ in range(4))
    observed = []

    def load():
        entered.set()
        if finish.wait(5):
            registered.set()

    def ready():
        observed.append(registered.is_set())
        announced.set()

    pm = Mock()
    pm.get_enabled_plugins.return_value = []
    pm.list_plugins.return_value = []
    monkeypatch.setattr(PluginManager, "get_instance", lambda: pm)
    monkeypatch.setitem(vars(dependencies), "base_paths", SimpleNamespace(get_app_data_dir=lambda: tmp_path))
    provider = SimpleNamespace(ensure_loaded=load, is_ready=registered.is_set)
    monkeypatch.setitem(
        vars(dependencies),
        "provider_registry",
        SimpleNamespace(ProviderRegistry=SimpleNamespace(get_instance=lambda: provider)),
    )
    monkeypatch.setattr(tool_preflight, "prepare_startup", lambda paths: None)
    monkeypatch.setattr(service_loader, "start_services", lambda pm: None)
    monkeypatch.setattr(runtime_component_loader, "warmup_host_components", lambda: None)
    runtime = Mock(_agent_manager=None, _stopped_registry=None, _notify_runtime_ready=ready)
    with ThreadPoolExecutor(max_workers=1) as pool:
        boot = pool.submit(lambda: list(host.PluginHostService._startup_steps(runtime, eager=True)))
        try:
            assert entered.wait(2)
            assert not announced.wait(0.05)
        finally:
            finish.set()
            boot.result(3)
    assert observed == [True]
