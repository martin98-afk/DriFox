"""监听线程的资源上限、模块所有权和失败回滚。"""

import sys
from types import ModuleType, SimpleNamespace

import pytest

from plugins.tool_runtime.loaders import plugin_tool_loader as loader
from plugins.extension_host.loaders import tool_preflight as prep
from tools.eol_guard import write_text_keep_eol as write

ENTRY = "def register(registry): pass\n" + "# padding\n" * 500


@pytest.fixture
def entries(tmp_path, monkeypatch):
    folder = tmp_path / "tools"
    folder.mkdir()
    monkeypatch.setattr(prep, "_pending", {})
    paths = [folder / f"entry_{i}.py" for i in range(10)]
    for path in paths:
        write(path, ENTRY)
    return paths


def test_preparation_is_bounded_one_shot_and_expires_while_idle(entries, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(prep, "time", SimpleNamespace(monotonic=lambda: now[0]))
    for path in entries:
        prep.prepare_changes([(2, str(path))])
    assert list(prep._pending) == entries[-8:]
    assert prep.take_code(entries[-1], ENTRY)
    assert prep.take_code(entries[-1], ENTRY) is None
    now[0] = 11.0
    assert prep.take_code(entries[-2], ENTRY) is None
    prep.expire_pending()
    assert not prep._pending


def test_batch_delete_and_size_limits_bypass_preparation(entries):
    prep.prepare_changes([(2, str(entries[0]))] * 17)
    assert not prep._pending
    write(entries[0], "def register(r): pass\n")
    write(entries[1], ENTRY + "#" * (256 * 1024))
    prep.prepare_changes([(2, str(entries[0])), (2, str(entries[1])), (3, str(entries[2]))])
    assert not prep._pending


def test_module_key_collision_and_foreign_replacement(entries):
    left, right = "prepare-owner", "prepare-owner_entry"
    peer = entries[0].parent / "0.py"
    write(peer, ENTRY)
    try:
        first = loader._load_module(left, entries[0], strict=True)
        second = loader._load_module(right, peer, strict=True)
        assert first is not None and second is not None
        assert first.__name__ != second.__name__
        assert sys.modules[first.__name__] is first
        external = ModuleType(second.__name__)
        sys.modules[second.__name__] = external
        try:
            assert loader._purge_tool_modules(right) == 0
            assert sys.modules[second.__name__] is external
        finally:
            sys.modules.pop(second.__name__, None)
        assert loader._purge_tool_modules(left) == 1
    finally:
        loader._purge_tool_modules(left)
        loader._purge_tool_modules(right)


def test_failed_module_exec_restores_previous_object(entries):
    plugin = "prepare-rollback"
    path = entries[0]
    try:
        original = loader._load_module(plugin, path, strict=True)
        assert original is not None
        write(path, ENTRY + "raise RuntimeError('failed')\n")
        with pytest.raises(RuntimeError):
            loader._load_module(plugin, path, strict=True)
        assert sys.modules.get(original.__name__) is original
    finally:
        loader._purge_tool_modules(plugin)


@pytest.mark.parametrize("ui", [False, True])
def test_large_entry_isolated_analysis_matches_host_and_checks_current_policy(entries, ui):
    from concurrent.futures import ThreadPoolExecutor

    from drifox_zero.loaders import _ast_guard as guard

    path = entries[0]
    entry = "register_ui" if ui else "register"
    if ui:
        path = path.parent.parent / "ui" / "__init__.py"
        path.parent.mkdir()
    prefix = "import sys, socket\nsys.modules['temporary_example'] = None\n"
    source = prefix + f"def {entry}(registry: int): pass\n" + "# filler\n" * 4300

    def prepare(text):
        write(path, text)
        prep.prepare_changes([(2, str(path))], ui=ui)
        return getattr(prep._compiler, "instance", None)

    with ThreadPoolExecutor(max_workers=1) as worker:
        try:
            instance = worker.submit(prepare, source).result(timeout=5)
            assert instance is not None
            assert "temporary_example" not in sys.modules
            if isinstance(instance, prep._ProcessCompiler):
                # 独立进程只接收固定的编译入口，不能发送任意探针执行。
                with pytest.raises(ValueError, match="未知的预处理入口"):
                    instance.call(_imported_host_ui)
            else:
                assert not instance.call(_imported_host_ui)
            code = prep.take_code(path, source)
            assert code is not None and code.co_filename == str(path)
            assert not guard.guard_plugin_module(source, path, entry_names=(entry,))
            assert guard.guard_plugin_module(
                source, path, entry_names=(entry,), allowed_sys_modules=["temporary_example"]
            )
            # 更换策略后仍要重新裁决，不能缓存一次允许的结论。
            assert not guard.guard_plugin_module(source, path, entry_names=(entry,))
            clean = source.removeprefix(prefix)
            assert worker.submit(prepare, clean).result(timeout=5) is instance
            result = {}
            clean_code = prep.take_code(path, clean)
            assert clean_code is not None
            exec(clean_code, result)
            assert result[entry].__annotations__["registry"] == (int if ui else "int")
            worker.submit(prepare, clean).result(timeout=5)
            assert prep.take_code(path, clean.replace("filler", "change")) is None
            compile_error = clean + "\nreturn 1"
            assert worker.submit(prepare, compile_error).result(timeout=5) is instance
            assert prep.take_code(path, compile_error) is None
            invalid = clean + "\ndef broken(:"
            assert worker.submit(prepare, invalid).result(timeout=5) is instance
            assert prep.take_code(path, invalid) is None
            assert not guard.guard_plugin_module(invalid, path, entry_names=(entry,))
        finally:
            worker.submit(prep.close_compiler).result(timeout=5)


def _imported_host_ui():
    import sys

    return "app" in sys.modules or "PyQt5" in sys.modules or "loguru" in sys.modules


@pytest.mark.parametrize("frozen", [False, True])
def test_large_entry_falls_back_to_host_analysis_without_losing_checks(entries, monkeypatch, frozen):
    from concurrent import interpreters
    from concurrent.futures import ThreadPoolExecutor

    from drifox_zero.loaders import _ast_guard as guard

    attempts = []

    def unavailable():
        attempts.append(1)
        raise RuntimeError("interpreter unavailable")

    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(interpreters, "create", unavailable)
    monkeypatch.setattr(prep, "_ProcessCompiler", unavailable)
    path = entries[0]
    with ThreadPoolExecutor(max_workers=1) as worker:
        for i in range(2):
            source = f"import sys\nsys.modules['temporary_example'] = {i}\n" + ENTRY + "#" + "x" * 33000
            write(path, source)
            worker.submit(prep.prepare_changes, [(2, str(path))]).result(timeout=5)
            assert prep.take_code(path, source) is not None
            assert not guard.guard_plugin_module(source, path)
    assert attempts == ([] if frozen else [1])


def test_discovery_and_tool_loader_reject_non_regular_entries(entries, monkeypatch):
    import os

    from plugins.extension_host.managers.plugin_manager import _tool_status

    path = entries[0]
    for entry in entries:
        entry.unlink()
    if hasattr(os, "mkfifo"):
        os.mkfifo(path)
    else:
        try:
            write(path.parent.parent / "other.py", ENTRY)
            path.symlink_to(path.parent.parent / "other.py")
        except OSError:
            pytest.skip("当前环境不支持创建符号链接")
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", lambda *args: pytest.fail("不应打开异常入口"))
        patch.setattr(type(path), "read_text", lambda *args, **kw: pytest.fail("不应读取异常入口"))
        assert _tool_status(path.parent) is None
        with pytest.raises(PermissionError):
            loader._load_module("invalid-entry", path, strict=True)
