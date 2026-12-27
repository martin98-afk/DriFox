"""使用实际三入口注册表和临时源码，验证对话期间的提交与撤销边界。"""

import inspect
import os
from functools import wraps

import pytest

from drifox_zero import distribution
from drifox_zero.capabilities import bootstrap
from drifox_zero.capabilities.pool import CapabilityDenied, provider_arity
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.loaders import live_source
from plugins.extension_host.loaders import source_preflight
from tools.eol_guard import write_text_keep_eol as write

ENGINE = "conversation_engine"
COMMAND = "service.conversation_engine:session_command"
BACKGROUND = "session.background"


@pytest.fixture
def system_entry(tmp_path, monkeypatch):
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(bootstrap, "_READY", {})
    for key in ("_sources", "_prepared", "_receipts", "_retry"):
        monkeypatch.setattr(live_source, key, {})
    bootstrap.ensure_runtime()
    bootstrap.ensure_registered("tool")
    bootstrap.ensure_registered("ui")
    root = tmp_path.resolve()
    folder = root / "plugins" / ENGINE
    for relative in (".drifox-plugin/plugin.json", "services/__init__.py"):
        path = folder / relative
        path.parent.mkdir(parents=True)
        write(path, (distribution.root() / "plugins" / ENGINE / relative).read_text(encoding="utf-8"))
    entry = folder / "services/__init__.py"
    monkeypatch.setattr(distribution, "_root", root)
    live_source.track(ENGINE, folder)
    try:
        yield reg, folder, entry, entry.read_text(encoding="utf-8")
    finally:
        reg.clear()


@pytest.mark.parametrize(
    "original, missing",
    [
        ('        services.provide("session_command", _command)', COMMAND),
        ('        services.register("session.background", background_session)', BACKGROUND),
        ('        services.provide("session_reader", _session_reader)', "service.conversation_engine:session_reader"),
    ],
)
def test_incomplete_registration_retains_all_surfaces(system_entry, original, missing):
    reg, folder, entry, body = system_entry
    prior = reg._service_modules[ENGINE]
    entries = reg._entries.copy()
    write(entry, body.replace(original, ""))
    live_source.prepare_changes(ENGINE, folder, [entry], analyze=source_preflight.analyze)
    with pytest.raises(bootstrap.ServiceContractError):
        live_source.refresh(ENGINE, folder, [entry])
    status = live_source.reload_status(ENGINE)
    assert status["symbol"] == missing and status["reason"] == "missing_service"
    assert status["prepared"] == 1 and status["generation"] == 0
    assert reg._service_modules[ENGINE] is prior and reg._entries == entries
    write(entry, body + "\n# fixed\n")
    assert live_source.refresh(ENGINE, folder, [entry])
    assert live_source.reload_status(ENGINE)["generation"] == 1
    assert reg._service_modules[ENGINE] is not prior and not live_source._retry


def test_entry_edit_preserves_only_unchanged_dependencies(system_entry):
    reg, folder, entry, body = system_entry
    calls = []
    pool = reg.build_pool(plugin="im-probe", host=None, declared={BACKGROUND}, surface="ui")

    def start(ready):
        calls.append(ready[BACKGROUND])
        return lambda: calls.append("stop")

    handle = pool.inject(BACKGROUND, start)
    old = pool[BACKGROUND]
    old_command = reg._entries[COMMAND, "runtime"]
    write(entry, body + "\n# changed\n")
    assert live_source.refresh(ENGINE, folder, [entry])
    assert reg._entries[COMMAND, "runtime"] is not old_command
    assert pool[BACKGROUND] is old and len(calls) == 1
    write(entry, body.replace('background", background_session)', 'background", lambda host: lambda: 5)'))
    assert live_source.refresh(ENGINE, folder, [entry])
    assert pool[BACKGROUND]() == 5 and len(calls) == 3 and calls[1] == "stop"
    with pytest.raises(CapabilityDenied):
        old("route")
    assert bootstrap.reload_system(ENGINE, enabled=False)
    assert calls[-1] == "stop" and handle.snapshot()["status"] == "waiting"
    assert BACKGROUND not in pool and not reg.has(COMMAND, "runtime")


def test_stale_compilation_and_resave_inside_registration(system_entry, monkeypatch):
    reg, folder, entry, body = system_entry
    previous = reg._service_modules[ENGINE]
    write(entry, body + "\nVERSION = 1\n")
    stamp = entry.stat()
    live_source.prepare_changes(ENGINE, folder, [entry], analyze=source_preflight.analyze)
    write(entry, body + "\nVERSION = 2\n")
    os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert live_source.refresh(ENGINE, folder, [entry])
    assert reg._service_modules[ENGINE] is not previous and reg._service_modules[ENGINE].VERSION == 2
    assert live_source.reload_status(ENGINE)["prepared"] == 0
    write(entry, body + "\nVERSION = 3\n")
    live_source.prepare_changes(ENGINE, folder, [entry])
    prepare = bootstrap._prepare

    def resave(module, name, surface):
        if surface == "ui":
            write(entry, body + "\nVERSION = 4\n")
        return prepare(module, name, surface)

    with monkeypatch.context() as context:
        context.setattr(bootstrap, "_prepare", resave)
        with pytest.raises(RuntimeError, match="再次保存"):
            live_source.refresh(ENGINE, folder, [entry])
    assert reg._service_modules[ENGINE].VERSION == 2
    assert live_source.refresh(ENGINE, folder, [entry])
    assert reg._service_modules[ENGINE].VERSION == 4


def test_plain_and_custom_provider_signatures():
    def plain(host, /, ctx, *, flag=True):
        return host, ctx, flag

    @wraps(plain)
    def decorated(*args, **kwargs):
        return plain(*args, **kwargs)

    def custom(*args):
        return args

    custom.__signature__ = inspect.signature(plain)
    assert provider_arity(decorated) == provider_arity(custom) == provider_arity(plain) == 2


def test_interface_factory_is_lazy_and_can_retry():
    calls = []

    def factory():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("尚未就绪")
        return {"ok": 42}.__getitem__

    context = bootstrap.SystemServices(ENGINE, "runtime")
    context.interface("lookup", factory)
    member = context.batch.entries[f"service.{ENGINE}:lookup", "runtime"].provider(None)
    assert not calls
    with pytest.raises(RuntimeError):
        member("ok")
    assert member("ok") == member("ok") == 42 and len(calls) == 2


def test_manifest_size_and_regular_file_checked_before_publication(system_entry):
    reg, folder, entry, body = system_entry
    prior = reg._service_modules[ENGINE]
    path = folder / ".drifox-plugin/plugin.json"
    write(path, path.read_text() + " " * (256 * 1024))
    write(entry, body + "\n# pending\n")
    with pytest.raises(ValueError, match="清单太大"):
        live_source.refresh(ENGINE, folder, [entry])
    path.unlink()
    path.mkdir()
    with pytest.raises(PermissionError):
        live_source.refresh(ENGINE, folder, [entry])
    assert reg._service_modules[ENGINE] is prior


def test_manual_reload_retires_even_an_identical_factory(system_entry):
    reg, folder, _, _ = system_entry
    pool = reg.build_pool(plugin="im-probe", host=None, declared={BACKGROUND}, surface="ui")
    saved = pool[BACKGROUND]
    assert live_source.refresh(ENGINE, folder, [])
    assert pool[BACKGROUND] is not saved
    with pytest.raises(CapabilityDenied):
        saved("route")
