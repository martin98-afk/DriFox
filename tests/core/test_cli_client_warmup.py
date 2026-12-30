"""CLI 只在单次聊天有明确输入时与组件发现重叠加载 SDK。"""

import importlib
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.cli import dependencies, entry, session_client
from plugins.foundation.utils import http_client


@pytest.fixture
def cli_setup(monkeypatch):
    cfg = {"provider": "probe", "模型名称": "local"}
    settings = SimpleNamespace(
        llm_saved_providers=SimpleNamespace(value={"probe": cfg}),
        llm_selected_model=SimpleNamespace(value="probe"),
    )
    steps = []
    scheduled = []
    components = SimpleNamespace(warmup_runtime_components=lambda: steps.append("components"))
    manager = SimpleNamespace(is_initialized=lambda: True)
    client = Mock()

    def schedule(task):
        steps.append("scheduled")
        scheduled.append(task)

    monkeypatch.setattr(dependencies, "base_settings", lambda: settings)
    monkeypatch.setattr(dependencies, "extensions_manager", lambda: manager)
    monkeypatch.setattr(dependencies, "extensions_components", components)
    monkeypatch.setattr(
        dependencies, "http_client", SimpleNamespace(preload_openai_resources=lambda: steps.append("sdk"))
    )
    monkeypatch.setattr(entry, "dispatch", SimpleNamespace(tasks=SimpleNamespace(start=schedule)))
    monkeypatch.setattr(session_client, "SessionClient", client)
    return cfg, steps, scheduled, client


@pytest.mark.parametrize("auth", ["bearer", "bce", "none", None])
def test_one_shot_preloads_modules_without_freezing_model_config(cli_setup, auth):
    cfg, steps, scheduled, client = cli_setup
    cfg["认证方式"] = auth
    assert entry._init_headless_backend(prepare_request=True) is client.return_value
    assert steps == ["scheduled", "components"]
    (task,) = scheduled
    task.run()
    assert steps == ["scheduled", "components", "sdk"]
    cfg["模型名称"] = "changed"
    get_model_config = client.call_args.args[1]
    assert get_model_config()["模型名称"] == "changed"


@pytest.mark.parametrize(
    ("auth", "options"),
    [
        ("bearer", {}),
        ("anthropic", {"prepare_request": True}),
        ("custom", {"prepare_request": True}),
        ("bearer", {"prepare_request": True, "provider_override": "probe"}),
    ],
)
def test_idle_and_custom_transports_remain_lazy(cli_setup, auth, options):
    cfg, steps, scheduled, client = cli_setup
    cfg["认证方式"] = auth
    assert entry._init_headless_backend(**options) is client.return_value
    assert not scheduled
    assert steps == ["components"]


def test_preload_unavailable_does_not_prevent_chat(cli_setup, monkeypatch):
    _, steps, _, client = cli_setup
    monkeypatch.setattr(entry.dispatch.tasks, "start", Mock(side_effect=RuntimeError("busy")))
    assert entry._init_headless_backend(prepare_request=True) is client.return_value
    assert steps == ["components"]


def test_concurrent_first_import_loads_each_resource_once(monkeypatch):
    started = Event()
    release = Event()
    calls = []
    real_import = importlib.import_module

    def load(name, package=None):
        if name != "openai" and name not in http_client._OPENAI_RESOURCES_MODULES:
            return real_import(name, package)
        calls.append(name)
        started.set()
        assert release.wait(5)
        return None

    monkeypatch.setattr(http_client, "_OPENAI_RESOURCES_LOADED", False)
    monkeypatch.setattr(importlib, "import_module", load)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(http_client.preload_openai_resources)
        try:
            assert started.wait(5)
            second = pool.submit(http_client.preload_openai_resources)
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert calls == ["openai", *http_client._OPENAI_RESOURCES_MODULES]


def test_failed_sdk_import_can_be_retried(cli_setup, monkeypatch):
    _, _, scheduled, _ = cli_setup
    monkeypatch.setattr(dependencies, "http_client", http_client)
    monkeypatch.setattr(http_client, "_OPENAI_RESOURCES_LOADED", False)
    entry._init_headless_backend(prepare_request=True)
    (task,) = scheduled
    with monkeypatch.context() as patch:
        load = Mock(side_effect=ImportError("暂时不可用"))
        patch.setattr(importlib, "import_module", load)
        task.run()
        load.assert_called_once_with("openai")
    assert not http_client._OPENAI_RESOURCES_LOADED
