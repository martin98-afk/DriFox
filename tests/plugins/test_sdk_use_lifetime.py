"""运行时服务可跟随提供方换代。调用方的组件身份、权限上限和试载边界必须保留。"""

import json
import os
import sys
from contextlib import ExitStack
from types import ModuleType
from weakref import ref

import pytest

from drifox_zero import application, distribution
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.capabilities.scope import PluginScope
from plugins.qt_frontend.loaders import webview_imports
from tools.eol_guard import write_text_keep_eol as write

CID = "service.backend:read"
NAME = "sample-reader"


@pytest.fixture
def env(tmp_path, monkeypatch):
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr(distribution, "_root", tmp_path.resolve())
    monkeypatch.setattr(application, "ensure_runtime", lambda: None)
    root = tmp_path.resolve() / "plugins" / NAME
    manifest = root / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, json.dumps({"name": NAME, "capabilities": [CID]}))
    reg.register(CID, lambda _: lambda: 1, surface="runtime")

    def load(**markers):
        module = ModuleType("sample_reader_ui")
        module.__file__ = str(root / "ui/read.py")
        monkeypatch.setitem(sys.modules, module.__name__, module)
        module.__dict__.update(markers)
        source = f"from drifox_zero.sdk import use\ndef read(): return use({CID!r})"
        exec(compile(source, module.__file__, "exec"), vars(module))
        return module

    yield reg, manifest, load
    reg.clear()


@pytest.mark.parametrize("kind", ["tool", "runtime"])
def test_scoped_link_follows_provider_but_never_a_new_caller(env, kind):
    reg, _, load = env
    if kind == "tool":
        scope = reg.scope_for(NAME, "tool")
        module = load(__drifox_tool_scope__=ref(scope))
    else:
        scope = PluginScope(NAME, "services")
        module = load(__drifox_runtime_scope__=scope)
    link, dormant = module.read(), module.read()
    assert link() == 1
    reg.register(CID, lambda _: lambda: 2, surface="runtime")
    assert link() == 2
    reg.release_plugin(NAME)
    assert scope.closed
    assert load(__drifox_runtime_scope__=PluginScope(NAME, "services")).read()() == 2
    for lookup in (link, dormant, module.read):
        with pytest.raises(PermissionError):
            lookup()


def test_failed_tool_candidate_and_regrant_do_not_revive_handles(env, monkeypatch):
    reg, _, load = env
    scope = reg.scope_for(NAME, "tool")
    module = load(__drifox_tool_scope__=ref(scope))
    original = module.read()
    with ExitStack() as cleanup, reg.stage_reload(NAME, cleanup, surface="tool"):
        trial = reg.scope_for(NAME, "tool")
        candidate = load(__drifox_tool_scope__=ref(trial)).read()
        assert candidate() == original() == 1
    with pytest.raises(PermissionError):
        candidate()
    assert original() == 1
    dormant = module.read()
    grants = set()
    monkeypatch.setattr(reg, "resolve_declared", lambda _: grants)
    reg.invalidate_declared(NAME)
    grants.add(CID)
    reg.invalidate_declared(NAME)
    for link in (dormant, original):
        with pytest.raises(PermissionError):
            link()
    assert module.read()() == 1


def test_ui_module_identity_and_explicit_restore(env, monkeypatch):
    reg, _, load = env
    reg.register("service.extension_host:bind_imports", lambda _: lambda *_: None, surface="runtime")
    module = load()
    policy = webview_imports.WebViewImports("ui")
    policy.owner = NAME
    policy.root_name = module.__name__
    policy.bind(module)
    link = module.read()
    assert link() == 1
    reg.release_plugin(NAME, surface="ui")
    with pytest.raises(PermissionError):
        link()
    monkeypatch.delitem(sys.modules, module.__name__)
    webview_imports.restore_ui_package(NAME, module, {module.__name__: module})
    try:
        assert link() == 1
        load()
        for lookup in (link, module.read):
            with pytest.raises(PermissionError):
                lookup()
        with pytest.raises(PermissionError):
            load(__drifox_service_origin__=("", "ui")).read()
        with pytest.raises(PermissionError):
            load(__drifox_service_origin__=("other", "ui")).read()
    finally:
        webview_imports.retire_ui_package(NAME)


def test_batch_validates_once_per_call_and_scopes_every_link(env, monkeypatch):
    from drifox_zero.loaders._source_file import read_source

    reg, manifest, load = env
    other = "service.backend:list"
    reg.register(other, lambda _: lambda: 2, surface="runtime")
    write(manifest, json.dumps({"name": NAME, "capabilities": [CID, other]}))
    module = load(__drifox_service_origin__=(NAME, "ui"))
    exec(compile("def batch(*ids): return use(*ids)", module.__file__, "exec"), vars(module))
    reads = []

    def counted(path, *args):
        reads.append(path)
        return read_source(path, *args)

    monkeypatch.setattr(application, "read_source", counted)
    first, second = module.batch(other, CID)
    assert reads == [manifest]
    assert (first(), second()) == (2, 1)
    write(manifest, json.dumps({"name": NAME, "capabilities": [CID]}))
    with pytest.raises(PermissionError, match=other):
        module.batch(CID, other)
    load()
    for handle in (first, second):
        with pytest.raises(PermissionError):
            handle()


def test_same_size_manifest_with_original_timestamp_is_rechecked(env):
    _, manifest, load = env
    module = load(__drifox_runtime_scope__=PluginScope(NAME))
    assert module.read()() == 1
    before = manifest.stat()
    write(manifest, manifest.read_text().replace(":read", ":list"))
    os.utime(manifest, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert manifest.stat().st_size == before.st_size
    with pytest.raises(PermissionError):
        module.read()


def test_link_refuses_redirected_manifest_and_mismatched_component(env, tmp_path):
    _, manifest, load = env
    with pytest.raises(PermissionError):
        load(__drifox_runtime_scope__=PluginScope("other")).read()
    caller = load(__drifox_runtime_scope__=PluginScope(NAME))
    assert caller.read()() == 1
    other = tmp_path / "replacement.json"
    manifest.rename(other)
    try:
        manifest.symlink_to(other)
    except OSError:
        pytest.skip("当前环境不支持创建符号链接")
    with pytest.raises(PermissionError):
        caller.read()


@pytest.mark.asyncio
async def test_runtime_coroutine_does_not_start_after_caller_retirement(env):
    reg, _, load = env
    calls = []

    async def read():
        calls.append("started")

    reg.register(CID, lambda _: read, surface="runtime")
    scope = PluginScope(NAME, "services")
    pending = load(__drifox_runtime_scope__=scope).read()()
    scope.close()
    with pytest.raises(PermissionError):
        await pending
    assert not calls
