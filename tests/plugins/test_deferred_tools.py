"""未增加清单字段的真实工具注册、调用和回收。"""

import ast
import inspect
import marshal
from pathlib import Path
import sys
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import CodeType
from typing import Any

import pytest

from plugins.extension_host.loaders import tool_preflight as prep
from plugins.extension_host.loaders._tool_split import split
from plugins.tool_runtime.loaders import plugin_tool_loader as loader
from plugins.tool_runtime.loaders import _deferred_tools as lazy
from tools.eol_guard import write_text_keep_eol as write

SOURCE = """
calls = []
def default():
    calls.append("default")
    return "one"

def action(tool_ctx, /, arg=default(), *args, extra="!", **kwargs):
    "documentation"
    if tool_ctx:
        tool_ctx[0].set()
        tool_ctx[1].wait(4)
    calls.append(arg)
    return (arg, args, extra, kwargs)

def preview(args):
    return "preview"

def register(registry):
    registry.register("probe", {"description": "test", "parameters": {"type": "object", "properties": {}}},
                      impl=action, preview=preview, danger="dangerous", aliases=["legacy"])
"""


@pytest.fixture
def entry(tmp_path, monkeypatch):
    folder = tmp_path / "plain-tools"
    tools = folder / "tools"
    tools.mkdir(parents=True)
    path = tools / "probe.py"
    write(path, SOURCE)
    monkeypatch.setattr(prep, "_pending", {})
    try:
        yield path
    finally:
        loader._purge_tool_modules(folder.name)


def prepare(path):
    with ThreadPoolExecutor(1) as worker:
        worker.submit(prep.prepare_startup, (path.parent.parent,)).result(timeout=10)


def test_no_manifest_auto_split_and_release_in_flight(entry):
    prepare(entry)
    assert "_plugin_tool_plain-tools_probe" not in sys.modules
    registry = loader.ToolRegistry()
    assert loader._run_register(registry, "plain-tools", entry, entry.parents[2], {}) == {"probe"}
    tool = registry.get("probe")
    assert tool and tool.impl and tool.danger == "dangerous" and "legacy" in tool.aliases
    namespace = tool.impl.__globals__
    body = namespace["__drifox_demand__"]
    assert namespace["calls"] == ["default"]
    assert namespace["preview"]({}) == "preview"
    assert body.snapshot() == (1, 0)
    assert str(inspect.signature(tool.impl)) == "(tool_ctx, /, arg='one', *args, extra='!', **kwargs)"
    assert tool.impl.__doc__ == "documentation"
    write(entry, SOURCE.replace("one", "two"))
    started, release = Event(), Event()
    with ThreadPoolExecutor(4) as worker:
        future = worker.submit(tool.impl, (started, release))
        try:
            assert started.wait(3)
            assert body.snapshot() == (1, 1)
            assert not body.expire(time.monotonic())
            old = weakref.ref(body("action"))
            assert body.expire(float("inf"))
            assert body.snapshot() == (1, 0)
            assert tool.impl(None, 3, 5, extra="?", kw=1) == (3, (5,), "?", {"kw": 1})
            assert body("action") is not old()
        finally:
            release.set()
        assert future.result() == ("one", (), "!", {})
        body.expire(float("inf"))
        functions = list(worker.map(body, ["action"] * 20))
        assert all(fn is functions[0] for fn in functions)
    assert old() is None
    assert namespace["calls"] == ["default", 3, "one"]


def test_prepared_tool_never_accepts_changed_source_or_stale_guard(entry):
    prepare(entry)
    revised = SOURCE.replace("one", "two")
    write(entry, revised)
    assert prep.take_tool_code(entry, revised) is None
    prepare(entry)
    code = prep.take_code(entry, revised)
    assert isinstance(code, CodeType)
    namespace = {}
    exec(code, namespace)
    assert namespace["action"](None)[0] == "two"
    write(entry, "import sys\nsys.modules['other_plugin'] = None\n" + SOURCE)
    prepare(entry)
    with pytest.raises(ImportError):
        loader._load_module("plain-tools", entry, strict=True)
    assert "other_plugin" not in sys.modules


@pytest.mark.parametrize(
    "handler",
    [
        "async def action(): return 1",
        "def action(): yield 1",
        "@staticmethod\ndef action(): return 1",
        "action = lambda: 1",
        "def action(): return 1\ndef action(): return 2",
    ],
)
def test_dynamic_and_nonordinary_implementations_are_unchanged(handler):
    source = handler + "\ndef register(r): r.register('tool', {}, impl=action)"
    tree = ast.parse(source)
    code = compile(tree, "demo.py", "exec")
    assert split(tree, code) is code


def test_automatic_expiry_releases_only_code(monkeypatch):
    tree = ast.parse(SOURCE)
    code, payloads = split(tree, compile(tree, "demo.py", "exec"))
    namespace = {}
    body = lazy.DeferredTools(namespace, payloads)
    namespace["__drifox_demand__"] = body
    exec(code, namespace)
    jobs = []
    monkeypatch.setattr(lazy, "_pending", weakref.WeakSet())
    monkeypatch.setattr(lazy, "_timer", None)
    monkeypatch.setattr(lazy, "_schedule", jobs.append)
    namespace["action"](None)
    assert jobs == [lazy._IDLE_SECONDS]
    monkeypatch.setattr(lazy, "time", type("Clock", (), {"monotonic": lambda: float("inf")}))
    lazy._sweep()
    assert body.snapshot() == (1, 0) and not lazy._pending
    assert namespace["action"](None)[0] == "one"
    assert namespace["calls"] == ["default", "one", "one"]


def test_real_plugins_keep_danger_and_recheck_before_effects(tmp_path, monkeypatch):
    from drifox_zero import sdk

    root = Path(__file__).resolve().parents[2] / "plugins/system-core/tools"
    calls = []

    def deny_write(workdir, path):
        calls.append(path)
        raise PermissionError("test write denied")

    def block(command):
        calls.append(command)
        return "block"

    monkeypatch.setattr(sdk, "check_restricted_write", deny_write)
    monkeypatch.setattr(sdk, "classify_command", block)
    monkeypatch.setattr(sdk, "run_safe", lambda *a, **k: pytest.fail("unexpected process"))
    monkeypatch.setattr(sdk, "run_with_shell", lambda *a, **k: pytest.fail("unexpected shell"))
    for filename, name, args in (
        ("file_tools.py", "write", {"path": "example.txt", "content": "text"}),
        ("terminal_tools.py", "bash", {"command": "echo probe"}),
    ):
        path = root / filename
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        original = compile(tree, str(path), "exec")
        code, payloads = split(tree, original)
        namespace: dict[str, Any] = {"__file__": str(path), "__name__": "probe"}
        body = lazy.DeferredTools(namespace, payloads)
        namespace["__drifox_demand__"] = body
        exec(code, namespace)
        registry = loader.ToolRegistry()
        namespace["register"](loader._PluginRegistryProxy(registry, "system-core"))
        tool = registry.get(name)
        assert tool and tool.impl and tool.danger != "safe"
        assert not body.snapshot()[1]
        for _ in range(2):
            result = tool.impl({"workdir": tmp_path}, **args)
            assert not result.success
            assert body.expire(float("inf"))
    target = tmp_path / "example.txt"
    assert not target.exists()
    assert calls == [target, target, "echo probe", "echo probe"]


def test_cache_reload_rejects_old_code_and_preserves_no_manifest_mode(entry):
    prepare(entry)
    old = loader._load_module("plain-tools", entry, strict=True)
    assert old is not None
    newer = SOURCE.replace("one", "two")
    write(entry, newer)
    fresh = loader._load_module("plain-tools", entry, strict=True)
    assert fresh is not None and fresh.__drifox_demand__.snapshot() == (1, 0)
    assert old.action(None)[0] == "one"
    assert fresh.action(None)[0] == "two"
    old.__drifox_demand__.expire(float("inf"))
    assert old.action(None)[0] == "one"


def test_packaged_analyzer_delivers_inert_split_without_importing_plugin(entry):
    source = "if globals(): raise RuntimeError('must not execute during preparation')\n" + SOURCE
    payload = prep._entry_data(source, str(entry), False, 0, ":bundled:", ":bundled:")
    assert isinstance(payload, bytes)
    present, _, (code, parts) = marshal.loads(payload)
    assert present and isinstance(code, CodeType) and set(parts) == {"action"}
    assert "_plugin_tool_plain-tools_probe" not in sys.modules


MODULE_SOURCE = """
import json as codec
import math
from pathlib import Path

def _shared():
    return math.floor(1.7)

def _format(values):
    return [codec.dumps(value) for value in values]

def preview(args):
    return _shared()

def action(tool_ctx, path: Path = Path("root")):
    if tool_ctx:
        tool_ctx[0].set()
        tool_ctx[1].wait(4)
    return _format([_shared(), str(path)]), codec.__name__

def register(registry):
    registry.register("probe", {}, impl=action, preview=preview, danger="safe")
"""


def test_private_module_shared_helpers_and_expiry_in_flight(entry):
    write(entry, MODULE_SOURCE)
    prepare(entry)
    old = loader._load_module("plain-tools", entry, strict=True)
    assert old is not None
    demand = old.__drifox_demand__
    assert demand.module_state() == (True, False)
    assert not hasattr(old, "codec") and old.math and old.Path
    assert old.preview({}) == 1 and demand.snapshot() == (2, 0)
    assert inspect.signature(old.action, eval_str=True).parameters["path"].annotation is Path
    write(entry, MODULE_SOURCE.replace('Path("root")', 'Path("new")'))
    new = loader._load_module("plain-tools", entry, strict=True)
    assert new is not None
    start, stop = Event(), Event()
    with ThreadPoolExecutor(4) as worker:
        work = worker.submit(old.action, (start, stop))
        try:
            assert start.wait(2)
            fn = demand("action")
            assert fn.__globals__ is not vars(old)
            assert fn.__globals__["codec"] is sys.modules["json"]
            assert demand.expire(float("inf"))
            assert demand.module_state() == (True, False)
            assert new.action(None) == (["1", '"new"'], "json")
        finally:
            stop.set()
        assert work.result() == (["1", '"root"'], "json")
        assert old.action(None) == work.result()
        assert demand("action") is not fn
        assert demand("action").__globals__ is demand("_format").__globals__
        assert not hasattr(old, "codec")
        demand.expire(float("inf"))
        results = list(worker.map(demand, ["action"] * 32))
        assert all(item is results[0] for item in results)
        # 仅兄弟入口改动，加载器保留本模块且重绑作用域。
        replacement = object()
        vars(old)["__drifox_tool_scope__"] = replacement
        assert demand("action").__globals__["__drifox_tool_scope__"] is replacement


@pytest.mark.parametrize(
    "extra",
    [
        "def dynamic(): return globals()",
        "def update():\n    global value\n    value = 2",
        "codec = None",
        "class Holder: pass",
        "if True: state = []",
        "def hook(): return vars()",
        "def inspect_module(): return action.__globals__",
        "def also_uses_codec(): return _format([])",
        "def decorated(): return 1\ndecorated = staticmethod(decorated)",
    ],
)
def test_unknown_or_shared_module_uses_ordinary_namespace(extra):
    tree = ast.parse(MODULE_SOURCE + extra)
    _, parts = split(tree, compile(tree, "demo.py", "exec"))
    assert "<module>" not in parts


def test_prepared_private_helper_is_single_use_and_rechecked(entry, monkeypatch):
    helper = entry.with_name("_helper.py")
    write(helper, "value = 1\n" + "# padding\n" * 4000)
    write(entry, SOURCE + "\ndef helper(): return __loader__.source_to_code, '_helper.py'")
    prepare(entry)
    module = loader._load_module("plain-tools", entry, strict=True)
    assert module is not None
    compiler, _ = module.helper()
    prepared = prep._pending[helper].code
    raw = helper.read_bytes()
    assert compiler(raw, str(helper)) is prepared
    assert helper not in prep._pending
    prep.prepare_changes([(2, str(helper))])
    changed = raw.replace(b"value = 1", b"value = 2")
    code = compiler(changed, str(helper))
    namespace = {}
    exec(code, namespace)
    assert namespace["value"] == 2 and helper not in prep._pending


def test_idle_business_resource_in_use_and_invalidated_during_load(monkeypatch):
    from plugins.tool_runtime.toolkit import capability_embeddings as vectors
    from plugins.tool_runtime.toolkit.capability_index import CapabilityIndex

    class Encoder:
        def __init__(self, path):
            self.buffer = bytearray(1024 * 1024)

    monkeypatch.setattr(vectors, "_Encoder", Encoder)
    vectors._load.cache_clear()
    first = vectors._load("local")
    ref = weakref.ref(first)
    assert vectors._load("local") is first
    assert not vectors._load.expire(time.monotonic())
    assert vectors._load.expire(float("inf")) and ref() is first
    assert vectors._load("local") is not first
    vectors._load.cache_clear()
    del first
    assert ref() is None

    for cache, args in ((CapabilityIndex.local, (tuple, 1)), (CapabilityIndex.dynamic, ((),))):
        index = cache(*args)
        assert cache(*args) is index
        cache.expire(float("inf"))
        assert cache.cache_info().currsize == 0
        assert cache(*args) is not index
        cache.cache_clear()

    start, stop = Event(), Event()

    @lazy.IdleCache
    def load():
        start.set()
        stop.wait(3)
        return object()

    with ThreadPoolExecutor(1) as worker:
        job = worker.submit(load)
        try:
            assert start.wait(2)
            load.cache_clear()
        finally:
            stop.set()
        assert job.result() is not load()
    assert load.cache_info().currsize == 1
