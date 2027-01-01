"""桌面首窗的预编译等待必须可中断且有超时。"""

import threading
from types import SimpleNamespace

import pytest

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
    monkeypatch.setattr(tool_preflight, "warm_frozen_compiler", lambda *, startup: None)
    monkeypatch.setattr(tool_preflight, "prepare_startup", lambda paths, *, runtime: None)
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


def _runtime_boot(monkeypatch, tmp_path, pm, prepare, load):
    from unittest.mock import Mock

    from drifox_zero.loaders import service_loader
    from plugins.extension_host import dependencies
    from plugins.extension_host.loaders import runtime_component_loader
    from plugins.extension_host.managers.plugin_manager import PluginManager

    monkeypatch.setattr(PluginManager, "get_instance", lambda: pm)
    monkeypatch.setitem(vars(dependencies), "base_paths", SimpleNamespace(get_app_data_dir=lambda: tmp_path))
    provider = SimpleNamespace(is_ready=lambda: True)
    monkeypatch.setitem(
        vars(dependencies),
        "provider_registry",
        SimpleNamespace(ProviderRegistry=SimpleNamespace(get_instance=lambda: provider)),
    )
    monkeypatch.setattr(tool_preflight, "prepare_startup", prepare)
    monkeypatch.setattr(service_loader, "start_services", load)
    monkeypatch.setattr(runtime_component_loader, "warmup_host_components", lambda: {})
    runtime = Mock(_agent_manager=None, _stopped_registry=None)
    list(host.PluginHostService._startup_steps(runtime, eager=True))
    return runtime


def test_runtime_compiler_overlaps_discovery_but_waits_for_selected_components(monkeypatch, tmp_path):
    started = threading.Event()
    finished = threading.Event()
    prepared = []
    order = []

    def scan(path):
        assert path == tmp_path
        order.append(started.wait(2) and not finished.is_set())

    def prepare(directories, *, runtime=()):
        prepared.append((directories, runtime))
        finished.set()

    def plugin(name, blocked=False):
        return SimpleNamespace(
            name=name,
            path=tmp_path / name,
            load_blocked=blocked,
            has_component=lambda key: key in {"context_tiers", "serializers", "services"},
        )

    pm = SimpleNamespace(
        initialize=scan,
        is_initialized=lambda: False,
        list_plugins=lambda: [],
        get_enabled_plugins=lambda: [plugin("x", True), plugin("y")],
        is_component_enabled=lambda _name, key: key != "serializers",
    )
    monkeypatch.setattr(tool_preflight, "warm_frozen_compiler", lambda *, startup: started.set() if startup else None)
    runtime = _runtime_boot(monkeypatch, tmp_path, pm, prepare, lambda pm: finished.wait(2))
    assert order == [True]
    assert prepared == [((tmp_path / "y",), (tmp_path / "y" / "context_tiers",))]
    runtime._notify_runtime_ready.assert_called_once_with()


@pytest.mark.parametrize("fail", [False, True])
def test_runtime_compiler_releases_unclaimed_and_late_results(monkeypatch, tmp_path, fail):
    from tools.eol_guard import write_text_keep_eol as write

    monkeypatch.setattr(tool_preflight, "_pending", {})
    monkeypatch.setattr(tool_preflight, "warm_frozen_compiler", lambda *, startup: None)
    early, late = tmp_path / "early.py", tmp_path / "late.py"
    for path in (early, late):
        write(path, "value = 1")
    first = threading.Event()
    resume = threading.Event()
    finished = threading.Event()

    def prepare(directories, *, runtime=()):
        try:
            tool_preflight._prepare_child(early, tmp_path)
            first.set()
            resume.wait(5)
            tool_preflight._prepare_child(late, tmp_path)
        finally:
            finished.set()

    def load(pm):
        assert first.wait(3)
        assert early in tool_preflight._pending
        if fail:
            raise RuntimeError("服务启动失败")

    pm = SimpleNamespace(
        initialize=lambda path: None,
        is_initialized=lambda: False,
        get_enabled_plugins=lambda: [],
        list_plugins=lambda: [],
    )
    try:
        if fail:
            with pytest.raises(RuntimeError, match="服务启动失败"):
                _runtime_boot(monkeypatch, tmp_path, pm, prepare, load)
        else:
            _runtime_boot(monkeypatch, tmp_path, pm, prepare, load)
        assert not finished.is_set()
    finally:
        resume.set()
        assert finished.wait(3)
    assert not tool_preflight._pending


def test_runtime_boot_survives_unavailable_prediction_metadata(monkeypatch, tmp_path):
    plugin = SimpleNamespace(
        name="active", path=tmp_path / "active", load_blocked=False, has_component=lambda key: True
    )

    def unavailable(name, component):
        raise OSError("暂时无法读取预编译信息")

    ready = threading.Event()
    calls = []

    def prepare(directories, *, runtime=()):
        calls.append((directories, runtime))
        ready.set()

    pm = SimpleNamespace(
        initialize=lambda path: None,
        is_initialized=lambda: False,
        get_enabled_plugins=lambda: [plugin],
        list_plugins=lambda: [plugin],
        is_component_enabled=unavailable,
    )
    monkeypatch.setattr(tool_preflight, "warm_frozen_compiler", lambda *, startup: None)
    runtime = _runtime_boot(monkeypatch, tmp_path, pm, prepare, lambda pm: ready.wait(2))
    assert ready.wait(3)
    assert calls == [((plugin.path,), ())]
    runtime._notify_runtime_ready.assert_called_once_with()


def test_runtime_predictions_recheck_source_and_respect_budget(monkeypatch, tmp_path):
    from tools.eol_guard import write_text_keep_eol as write

    monkeypatch.setattr(tool_preflight, "_pending", {})
    monkeypatch.setattr(tool_preflight, "_MAX_BATCH_FILES", 2)
    root = tmp_path / "context_tiers"
    root.mkdir()
    content = "def register(pool):\n    return 'old'\n#" + "x" * 5000
    for name in ("_helper", "first", "second", "third"):
        write(root / f"{name}.py", content)
    tool_preflight.prepare_startup((), runtime=(root,))
    first, second = root / "first.py", root / "second.py"
    assert set(tool_preflight._pending) == {first, second}
    assert tool_preflight.take_code(first, content) is not None
    assert tool_preflight.take_code(first, content) is None
    changed = content.replace("old", "new")
    write(second, changed)
    assert tool_preflight.take_code(second, changed) is None
    assert not tool_preflight._pending
