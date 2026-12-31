"""受信随包插件的局部白名单接口。"""

import ast
import gc
import sys
import weakref
from concurrent.futures import ThreadPoolExecutor
from importlib.util import resolve_name
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from drifox_zero import distribution, turns
from drifox_zero.capabilities import bootstrap
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.loaders import live_source
from drifox_zero.loaders._reload_groups import scan_imports
from tools.eol_guard import write_text_keep_eol as write
from tools.plugin_import_guard import scan

ROOT = Path(__file__).resolve().parents[2]


def test_manager_writer_requires_matching_entry_and_active_transaction(monkeypatch, tmp_path):
    from plugins.approval_backend.services.api import register as other
    from plugins.extension_host.services import api

    bootstrap.ensure_runtime()
    saved = []
    with pytest.raises(PermissionError):
        bootstrap.SystemServices("extension_host", "runtime").local_interfaces(api.register)

    def publish(services):
        with pytest.raises(PermissionError):
            services.local_interfaces(other)
        with pytest.raises(PermissionError):
            services.local_interfaces(lambda _: None)
        with monkeypatch.context() as patch:
            patch.setattr(api, "__file__", str(tmp_path / "services/api.py"))
            with pytest.raises(PermissionError):
                services.local_interfaces(api.register)
        writer = services.local_interfaces(api.register)
        saved.append(writer)
        for source in ("", ".", "..", "...other", "os", "plugins.other", "..x.y.", "..x/y", "..x..y", "..x.*", None):
            with pytest.raises(ValueError):
                writer("probe", source, "Public")
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(PermissionError):
                pool.submit(writer, "probe", "..probe", "Public").result()
        writer("probe", "..probe", Public="_hidden")

    batch = bootstrap._prepare(SimpleNamespace(register_system=publish), "extension_host", "runtime")
    with pytest.raises(PermissionError):
        saved[0]("other", "..probe", "Public")
    callback = batch.entries["service.extension_host:probe", "runtime"].turn_action
    assert callable(callback)
    with pytest.raises(ModuleNotFoundError):
        callback("Public")
    module = ModuleType("plugins.extension_host.probe")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    for value in (1, 2):
        vars(module)["_hidden"] = value
        assert callback("Public") == value
    with pytest.raises(KeyError):
        callback("_hidden")


def test_expired_module_writer_releases_the_registration_batch():
    from plugins.extension_host.services.api import register

    saved = []

    def publish(services):
        writer = services.local_interfaces(register)
        writer("probe", "..probe", "Public")
        saved.append((writer, weakref.ref(services), weakref.ref(services.batch)))

    bootstrap._prepare(SimpleNamespace(register_system=publish), "extension_host", "runtime")
    writer, owner, batch = saved[0]
    gc.collect()
    assert owner() is None and batch() is None
    with pytest.raises(PermissionError):
        writer("other", "..probe", "Public")


def test_implementation_writer_retains_port_authority():
    from plugins.approval_backend.services.api import register
    from plugins.extension_host.services.api import register as other

    bootstrap.ensure_runtime()
    saved = []

    def declare(writer):
        with pytest.raises(PermissionError):
            writer.local_interfaces(other)
        publish = writer.local_interfaces(register)
        saved.append(publish)
        with pytest.raises(PermissionError):
            publish("foreign", "..interaction.broker", "ApprovalBroker")
        register(writer)
        with pytest.raises(PermissionError):
            publish("broker_api", "..interaction.broker", "ApprovalBroker")

    module = SimpleNamespace(register_system=lambda pool: pool["permission.implementation.register"](declare))
    batch = bootstrap._prepare(module, "approval_backend", "runtime")
    callback = batch.entries["service.approval_backend:broker_api", "runtime"].turn_action
    assert callable(callback) and callback("ApprovalBroker").__name__ == "ApprovalBroker"
    with pytest.raises(PermissionError):
        saved[0]("broker_api", "..interaction.broker", "ApprovalBroker")


def test_local_interfaces_are_literal_and_visible_in_the_dependency_graph():
    for path in (ROOT / "plugins").glob("*/services/api.py"):
        source = path.read_bytes()
        package = ".".join(path.relative_to(ROOT).parts[:-1])
        dependencies = scan_imports(source, package)
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Attribute) and node.func.attr == "local_interfaces":
                assert ast.unparse(node) == "services.local_interfaces(register)"
            if not isinstance(node.func, ast.Name) or node.func.id != "publish_module":
                continue
            for value in [*node.args, *(kw.value for kw in node.keywords)]:
                assert isinstance(value, ast.Constant) and isinstance(value.value, str), path
            target = resolve_name(ast.literal_eval(node.args[1]), package)
            assert target in dependencies, path
            file = ROOT.joinpath(*target.split("."))
            file = file / "__init__.py" if file.is_dir() else file.with_suffix(".py")
            assert file.resolve(strict=True).is_relative_to(path.parents[1]), target


def test_scanners_follow_writer_aliases_and_preserve_relative_imports(tmp_path):
    source = (
        "expose = services.local_interfaces(register)\n"
        "expose('one', '..interaction.broker', 'Broker')\n"
        "expose('two', '.config', 'Settings')\n"
    )
    api = tmp_path / "plugins/demo/services/api.py"
    api.parent.mkdir(parents=True)
    write(api, source)
    package = "plugins.demo.services"
    assert scan_imports(source, package) == scan_imports(
        "from ..interaction import broker\nfrom . import config", package
    )
    report = scan(tmp_path)
    assert not report.errors and not report.violations


@pytest.mark.parametrize("source", ["'os'", "'...another_plugin.x'", "variable", "'..x.'"])
def test_scanners_reject_non_local_or_uncertain_declarations(tmp_path, source):
    api = tmp_path / "plugins/demo/services/api.py"
    api.parent.mkdir(parents=True)
    code = f"expose = services.local_interfaces(register)\nexpose('probe', {source}, 'Public')"
    write(api, code)
    with pytest.raises(ValueError):
        scan_imports(code, "plugins.demo.services")
    assert scan(tmp_path).errors


def test_reload_keeps_pinned_interfaces_and_rolls_back_invalid_paths(tmp_path, monkeypatch):
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(bootstrap, "_READY", {})
    for key in ("_sources", "_prepared", "_receipts", "_retry"):
        monkeypatch.setattr(live_source, key, {})
    bootstrap.ensure_runtime()

    owner = "approval_backend"
    folder = tmp_path.resolve() / "plugins" / owner
    for relative in (".drifox-plugin/plugin.json", "services/__init__.py", "services/api.py"):
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        write(target, (ROOT / "plugins" / owner / relative).read_text(encoding="utf-8"))
    api = folder / "services/api.py"
    source = api.read_text(encoding="utf-8")
    module = ModuleType(f"plugins.{owner}.services.api")
    module.__file__ = str(api)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec(compile(source, str(api), "exec"), vars(module))
    monkeypatch.setattr(distribution, "_root", tmp_path.resolve())
    live_source.track(owner, folder)

    def read(member):
        cid = "service.approval_backend:broker_api"
        return reg.build_pool(host=None, plugin="permission_service", surface="runtime", declared={cid})[cid](member)

    def save(text):
        write(api, text)
        live_source.prepare_changes(owner, folder, {api})
        return live_source.refresh(owner, folder, {api})

    try:
        assert bootstrap.reload_system(owner)
        assert read("ApprovalBroker").__name__ == "ApprovalBroker"
        before = turns.Version()
        changed = source.replace('"ApprovalBroker"', '"ApprovalBroker", "ApprovalRequest"')
        assert save(changed)
        assert read("ApprovalRequest").__name__ == "ApprovalRequest"
        with pytest.raises(KeyError):
            before.run(read, "ApprovalRequest")
        during = turns.Version()
        with pytest.raises(ValueError):
            save(changed.replace("..interaction.broker", "...other.private"))
        assert read("ApprovalRequest").__name__ == "ApprovalRequest"
        assert save(source)
        with pytest.raises(KeyError):
            read("ApprovalRequest")
        assert during.run(read, "ApprovalRequest").__name__ == "ApprovalRequest"
        assert bootstrap.reload_system(owner, enabled=False)
        with pytest.raises((LookupError, PermissionError)):
            during.run(read, "ApprovalRequest")
    finally:
        reg.clear()
