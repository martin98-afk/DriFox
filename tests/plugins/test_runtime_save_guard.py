"""运行时重载只复用源码分析和编译结果。试载过期不能替换原注册及作用域。"""

import os
import sys
from pathlib import Path

import pytest

from plugins.runtime_bridge.registries.loop_policy_registry import LoopPolicyRegistry
from plugins.extension_host.loaders import runtime_component_loader as runtime
from plugins.extension_host.loaders import tool_preflight
from tools.eol_guard import write_text_keep_eol as write

_NAME = "save-guard"
_COMPONENT = "loop_policies"


def _source(version):
    return (
        f"class Policy:\n    id = 'policy'\n    version = {version}\n"
        "def register(registry): registry.register(Policy())\n" + "# padding\n" * 500
    )


@pytest.fixture
def loaded(plugin_reload_host, monkeypatch):
    pm, host = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR / _NAME
    entry = root / _COMPONENT / "main.py"
    manifest = root / ".drifox-plugin/plugin.json"
    for path in (entry, manifest):
        path.parent.mkdir(parents=True)
    write(manifest, '{"name":"save-guard","capabilities":[]}')
    write(entry, _source(1))
    registry = LoopPolicyRegistry()
    loader = runtime.RuntimeComponentLoader(_COMPONENT, registry)
    watcher = runtime._RuntimeWatcher(loader, _COMPONENT)
    monkeypatch.setattr(runtime, "_plugin_roots", lambda: [pm._SYSTEM_PLUGIN_DIR])
    monkeypatch.setattr(runtime, "ensure_runtime_watcher", lambda component: watcher)
    monkeypatch.setattr(tool_preflight, "_pending", {})
    monkeypatch.setattr(runtime, "_recent_code", runtime.OrderedDict())
    assert host._do_single_reload(_NAME, _COMPONENT)[_COMPONENT]
    try:
        yield entry, manifest, registry, loader
    finally:
        loader.unload_plugin(_NAME)


def _prepare(path: Path):
    tool_preflight.prepare_runtime(path.parent.parent, {_COMPONENT}, {_COMPONENT: [(2, str(path))]})
    assert path in tool_preflight._pending


def test_prepared_and_cached_code_are_content_bound(loaded, monkeypatch):
    entry, _, reg, loader = loaded
    original = reg.policies()["policy"]
    write(entry, _source(2))
    _prepare(entry)
    with monkeypatch.context() as patch:
        patch.setattr(runtime, "compile", lambda *_: pytest.fail("主线程重复编译"), raising=False)
        assert loader.reload_plugin(_NAME)
        assert entry not in tool_preflight._pending
        v2 = reg.policies()["policy"]
        assert v2 is not original and v2.version == 2
        assert loader.reload_plugin(_NAME)
        assert reg.policies()["policy"] is not v2
    write(entry, _source(3))
    _prepare(entry)
    stamp = entry.stat()
    write(entry, _source(4))
    os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert loader.reload_plugin(_NAME)
    assert reg.policies()["policy"].version == 4


def test_preparation_does_not_authorize_module_writes(loaded):
    entry, _, reg, loader = loaded
    old = reg.policies()["policy"]
    write(entry, "import sys\nsys.modules['foreign_save_guard'] = None\n" + _source(2))
    _prepare(entry)
    assert "foreign_save_guard" not in sys.modules
    assert not loader.reload_plugin(_NAME)
    assert "foreign_save_guard" not in sys.modules
    assert reg.policies()["policy"] is old


@pytest.mark.parametrize("event", ["rewrite", "add", "remove", "manifest", "link"])
def test_stale_group_rolls_back_after_register(loaded, monkeypatch, event):
    entry, manifest, reg, loader = loaded
    old = reg.policies()["policy"]
    key = old.__module__
    module = sys.modules[key]
    write(entry, _source(2))
    _prepare(entry)
    register = LoopPolicyRegistry.register

    def change(self, *args, **kwargs):
        register(self, *args, **kwargs)
        if event == "rewrite":
            write(entry, _source(3))
        elif event == "add":
            write(entry.with_name("new.py"), _source(3))
        elif event == "remove":
            entry.unlink()
        elif event == "manifest":
            write(manifest, '{"name":"save-guard","capabilities":["session.read"]}')
        else:
            target = entry.rename(entry.with_suffix(".txt"))
            try:
                entry.symlink_to(target)
            except OSError:
                pytest.skip("当前环境不支持文件链接")

    with monkeypatch.context() as patch:
        patch.setattr(LoopPolicyRegistry, "register", change)
        assert not loader.reload_plugin(_NAME)
    assert reg.policies()["policy"] is old and sys.modules[key] is module
    assert not module.__drifox_runtime_scope__.closed
    if event == "rewrite":
        assert loader.reload_plugin(_NAME)
        assert reg.policies()["policy"].version == 3 and module.__drifox_runtime_scope__.closed


def test_changed_manifest_rejected_before_registration(loaded, monkeypatch):
    entry, manifest, reg, loader = loaded
    write(entry, _source(2))
    _prepare(entry)
    write(manifest, '{"name":"save-guard","capabilities":["session.read"]}')
    monkeypatch.setattr(runtime, "execute_entry", lambda *_: pytest.fail("执行了已失效清单下的入口"))
    assert not loader.reload_plugin(_NAME)
    assert reg.policies()["policy"].version == 1
