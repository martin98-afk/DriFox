"""通过实际解释器验证随包源码预处理、旧方法绑定和回退。"""

import ast
import gc
import os
import sys
import traceback
import types
from concurrent.futures import ThreadPoolExecutor, wait

import pytest

from drifox_zero.loaders import live_source
from drifox_zero.loaders._source_file import read_source
from plugins.extension_host.loaders import source_preflight, tool_preflight
from tools.eol_guard import write_text_keep_eol


def test_isolated_preflight_does_not_run_module_and_rechecks_at_commit(tmp_path, monkeypatch):
    folder = tmp_path.resolve() / "plugins" / "sample"
    folder.mkdir(parents=True)
    file = folder / "panel.py"
    source = (
        "class Panel:\n"
        "    @property\n"
        "    def title(self):\n"
        "        return '初版'\n"
        "    def keep(self): return 'unchanged'\n"
        "# padding\n" + "# test\n" * 20000
    )
    write_text_keep_eol(file, source)
    module = types.ModuleType("plugins.sample.panel")
    module.__file__ = str(file)
    exec(compile(source, str(file), "exec"), vars(module))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(live_source, "trusted_path", lambda directory: directory == folder)
    info = {"system_services": {}, "reload_paths": {"panel.py": ["services"]}}
    monkeypatch.setattr(live_source, "bundled", lambda: {"sample": info})
    for key in ("_sources", "_prepared", "_receipts", "_retry"):
        monkeypatch.setattr(live_source, key, {})
    live_source.track("sample", folder)
    instance = module.Panel()
    kept = instance.keep.__func__.__code__
    collect = gc.isenabled()

    def prepare():
        live_source.prepare_changes("sample", folder, [file], analyze=source_preflight.analyze)
        assert getattr(tool_preflight._compiler, "instance", None) is not None

    def commit():
        live_source.refresh("sample", folder, [file], lambda: pytest.fail("republished services"))
        return live_source.reload_status("sample")

    with ThreadPoolExecutor(1) as worker:
        try:
            write_text_keep_eol(file, source.replace("初版", "改版"))
            worker.submit(prepare).result()
            assert instance.title == "初版" and gc.isenabled() == collect
            assert len(live_source._prepared[file].codes) == 1
            assert commit()["prepared"] == 1
            assert instance.title == "改版" and instance.keep.__func__.__code__ is kept
            write_text_keep_eol(file, source.replace("class Panel:", "class Panel(list):"))
            worker.submit(prepare).result()
            with monkeypatch.context() as patch:
                patch.setattr(live_source, "_analyze", lambda *_: pytest.fail("主线程重复解析结构变化"))
                with pytest.raises(ValueError, match="继承"):
                    commit()
            receipt = live_source.reload_status("sample")
            assert receipt["reason"] == "incompatible_structure" and receipt["file"] == "panel.py"
            assert receipt["reason_detail"] == "definition_changed"
            assert receipt["prepared"] == 1 and instance.title == "改版"
            write_text_keep_eol(file, source + "\nif (")
            worker.submit(prepare).result()
            with pytest.raises(SyntaxError):
                commit()
            receipt = live_source.reload_status("sample")
            assert receipt["prepared"] == 1 and receipt["state"] == "retained" and instance.title == "改版"
            write_text_keep_eol(file, source.replace("初版", "中间"))
            worker.submit(prepare).result()
            write_text_keep_eol(file, source.replace("初版", "末版"))
            assert commit()["prepared"] == 0
            assert instance.title == "末版" and not live_source._retry
        finally:
            worker.submit(tool_preflight.close_compiler).result()


def test_worker_reuses_only_exact_recent_baseline_and_never_shares_host_nodes(tmp_path, monkeypatch):
    path = tmp_path / "panel.py"
    cache = {}
    module = "plugins.sample.panel"
    original = b"def read(): return 1\n"
    one = original.replace(b"1", b"2")
    two = original.replace(b"1", b"3")
    seen = []
    parse = ast.parse

    def counted(source, *args, **kwargs):
        seen.append(source)
        return parse(source, *args, **kwargs)

    monkeypatch.setattr(ast, "parse", counted)
    live_source._analyze(path, module, b"", one, original, tree_cache=cache)
    seen.clear()
    plan = live_source._analyze(path, module, b"", two, one, tree_cache=cache)
    assert seen == [two] and len(cache) == 1
    before = plan.edits[0].before
    assert isinstance(before, ast.FunctionDef)
    statement = before.body[0]
    assert isinstance(statement, ast.Return) and isinstance(statement.value, ast.Constant)
    assert statement.value.value == 2
    # 上一候选未被提交。下一次必须从原始基线比较，不能把试载当成已发布。
    seen.clear()
    live_source._analyze(path, module, b"", one, original, tree_cache=cache)
    assert seen == [one, original]
    cache[path, one] = (0, cache[path, one][1])
    seen.clear()
    live_source._analyze(path, module, b"", two, one, tree_cache=cache)
    assert seen == [two, one]
    host = live_source._analyze(path, module, b"", two, one)
    assert host.edits[0].after is not cache[path, two][1].body[0]
    large = one + b"#" * (256 * 1024)
    live_source._analyze(path, module, b"", large, two, tree_cache=cache)
    assert not cache


def test_definition_shortcut_respects_source_encoding_and_decorators(tmp_path):
    path = tmp_path / "panel.py"
    old = b"# coding: latin-1\r\n@first\r\ndef read(): return '\xc3\xa9'\r\n"
    for new in (old.replace(b"first", b"other"), old.replace(b"latin-1", b"utf-8")):
        result = live_source._analyze(path, "plugins.sample.panel", b"", new, old)
        assert len(result.edits) == 1
        edit = result.edits[0]
        assert edit.before is not None and edit.after is not None
        assert edit.name == "read" and not ast.compare(edit.before, edit.after)


def test_frozen_fallback_never_executes_initializers(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    old = b"raise RuntimeError('must not execute')\ndef read(): return 1\n" + b"# test\n" * 8000
    new = old.replace(b"return 1", b"return 2")
    plan = source_preflight.analyze(tmp_path / "panel.py", "plugins.sample.panel", b"", new, old)
    assert plan is not None and len(plan.edits) == 1 and plan.edits[0].name == "read"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="平台不支持 FIFO")
def test_special_file_is_rejected_before_opening(tmp_path, monkeypatch):
    path = tmp_path / "panel.py"
    os.mkfifo(path)
    with monkeypatch.context() as scoped:
        scoped.setattr(os, "open", lambda *args: pytest.fail("opened a pipe on the reload thread"))
        with pytest.raises(PermissionError):
            read_source(path)


def test_same_directory_link_cannot_redirect_a_prepared_edit(tmp_path, monkeypatch):
    folder = tmp_path.resolve() / "sample"
    folder.mkdir()
    target, sibling = folder / "target.py", folder / "sibling.py"
    for path in (target, sibling):
        write_text_keep_eol(path, "value = 1")
    monkeypatch.setattr(live_source, "trusted_path", lambda directory: directory == folder)
    info = {"system_services": {}, "reload_paths": {"target.py": [], "sibling.py": []}}
    monkeypatch.setattr(live_source, "bundled", lambda: {"sample": info})
    for key in ("_sources", "_prepared", "_receipts", "_retry"):
        monkeypatch.setattr(live_source, key, {})
    live_source.track("sample", folder)
    write_text_keep_eol(target, "value = 2")
    live_source.prepare_changes("sample", folder, [target])
    assert target in live_source._prepared
    target.unlink()
    try:
        target.symlink_to(sibling)
    except OSError:
        pytest.skip("当前环境不支持创建符号链接")
    write_text_keep_eol(sibling, "value = 3")
    before = live_source._sources.copy()
    with pytest.raises(PermissionError):
        live_source.refresh("sample", folder, [target], lambda: pytest.fail("unexpected reload"))
    assert live_source._sources == before
    target.unlink()
    write_text_keep_eol(target, "value = 4")
    assert live_source.refresh("sample", folder, [target], lambda: False)
    assert live_source._sources[sibling] is before[sibling] and not live_source._retry


def test_replacement_during_read_rejects_mixed_revision(tmp_path, monkeypatch):
    from pathlib import Path

    path = tmp_path / "panel.py"
    replacement = tmp_path / "next.py"
    write_text_keep_eol(path, "value = 1")
    write_text_keep_eol(replacement, "value = 2")
    original = Path.lstat
    reads = 0

    def replace_before_verification(current):
        nonlocal reads
        if current == path:
            reads += 1
            if reads == 2:
                # 在 Windows 上不依赖系统是否允许改名正在读取的文件。
                return original(replacement)
        return original(current)

    monkeypatch.setattr(Path, "lstat", replace_before_verification)
    with pytest.raises(OSError, match="仍在保存"):
        read_source(path)
    assert reads == 2


@pytest.mark.skipif(sys.platform != "darwin" or getattr(sys, "frozen", False), reason="macOS 源码启动")
def test_macos_compiler_does_not_reload_desktop_entry_or_leave_helper(tmp_path):
    """后台只编译源码，不能重新执行启动脚本或留下资源跟踪进程。"""
    import subprocess

    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    entry = tmp_path / "隔离启动.py"
    write_text_keep_eol(entry, """
import marshal, os, sys
from pathlib import Path
import psutil

if __name__ != '__main__':
    Path('loaded-twice').touch()
else:
    sys.path.insert(0, sys.argv[1])
    from plugins.extension_host.loaders import tool_preflight as prep
    me = psutil.Process()
    initial = {p.pid for p in me.children()}
    compiler = prep._FrozenCompiler()
    try:
        assert compiler.process.pid != os.getpid()
        data = compiler.call(prep._compile_bytes, b"sentinel = 1", "fixture.py", sys.flags.optimize)
        assert marshal.loads(data).co_filename == "fixture.py"
    finally:
        compiler.close()
    assert not Path('loaded-twice').exists()
    assert not [p.name() for p in me.children() if p.pid not in initial]
""")
    subprocess.run([sys.executable, str(entry), root], cwd=tmp_path, check=True, timeout=15)
    assert not (tmp_path / "loaded-twice").exists()


def test_process_preflight_stays_out_of_watchdog_frames(tmp_path, monkeypatch):
    """与看门狗同时抓栈时，宿主只能看到预处理请求，不能持有编译器的 Python 帧。"""
    from concurrent import interpreters

    if sys.platform not in ("win32", "darwin"):
        monkeypatch.setattr(tool_preflight, "_use_process", lambda: True)
    assert tool_preflight._use_process()
    monkeypatch.setattr(interpreters, "create", lambda: pytest.fail("预处理不应创建子解释器"))
    path = tmp_path / "panel.py"
    source = b"def value(): return 1\n" + b"# test\n" * 8000

    def prepare():
        try:
            plan = source_preflight.analyze(path, "plugins.sample.panel", b"", source.replace(b"1", b"2"), source)
            process = tool_preflight._compiler.instance.process
            assert process.pid != os.getpid() and process.is_alive()
            assert plan is not None and len(plan.edits) == 1
            return process
        finally:
            tool_preflight.close_compiler()

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(prepare)
        while not future.done():
            for frame in sys._current_frames().values():
                assert all(f.f_code.co_name != "_analyze_in_worker" for f, _ in traceback.walk_stack(frame))
            wait([future], timeout=0.01)
        assert not future.result().is_alive()


def test_compiler_exit_falls_back_to_latest_source(tmp_path, monkeypatch):
    """后台编译进程意外退出时，同一次保存就能得到本地分析结果，后续保存仍可处理。"""
    monkeypatch.setattr(tool_preflight, "_use_process", lambda: True)
    path = tmp_path / "panel.py"
    source = b"def value(): return 1\n" + b"# test\n" * 8000

    def prepare(version):
        edited = source.replace(b"1", version)
        plan = source_preflight.analyze(path, "plugins.sample.panel", b"", edited, source)
        assert plan is not None and plan.source == edited
        after = plan.edits[0].after
        assert after is not None and ast.compare(after, ast.parse(edited).body[0])
        return tool_preflight._compiler.instance

    with ThreadPoolExecutor(1) as pool:
        try:
            compiler = pool.submit(prepare, b"2").result(timeout=10)
            compiler.process.terminate()
            compiler.process.join(3)
            assert not compiler.process.is_alive()
            assert pool.submit(prepare, b"3").result(timeout=10) is None
            assert compiler.pipe.closed
            assert pool.submit(prepare, b"4").result(timeout=10) is None
        finally:
            pool.submit(tool_preflight.close_compiler).result(timeout=5)


def test_packaged_analyzer_spawns_without_executing_module(tmp_path):
    import marshal
    from pathlib import Path

    marker = tmp_path / "ran"
    old = f"open({str(marker)!r}, 'x').close()\ndef read(): return 1\n".encode()
    compiler = tool_preflight._FrozenCompiler()
    try:
        payload = compiler.call(
            source_preflight._analyze_in_worker,
            str(Path(live_source.__file__).resolve().parents[2]),
            str(tmp_path / "sample.py"),
            "plugins.sample.panel",
            old.replace(b"return 1", b"return 2"),
            old,
            sys.flags.optimize,
        )
        assert payload and marshal.loads(payload)
        entry = old.decode() + "def register(registry): pass"
        payload = compiler.call(tool_preflight._entry_data, entry, str(tmp_path / "entry.py"), False, 0, ":bundled:")
        assert payload is not None
        present, _, code = marshal.loads(payload)
        assert present and "register" in code.co_names
        assert not marker.exists()
    finally:
        compiler.close()
    assert not compiler.process.is_alive()


def test_import_scan_isolated_and_fallback_agree(tmp_path, monkeypatch):
    from drifox_zero.loaders import _reload_groups

    marker = tmp_path / "ran"
    source = f"open({str(marker)!r}, 'x').close()\nfrom . import sibling\n".encode() + b"# test\n" * 8000
    package = "plugins.sample.widgets"
    expected = _reload_groups.scan_imports(source, package)
    assert source_preflight.scan_imports(source, package) == expected

    def unexpected(*args):
        pytest.fail("大文件不应在宿主解释器解析导入")

    monkeypatch.setattr(_reload_groups, "scan_imports", unexpected)
    with ThreadPoolExecutor(1) as pool:
        try:
            assert pool.submit(source_preflight.scan_imports, source, package).result() == expected
            with pytest.raises(ValueError):
                pool.submit(source_preflight.scan_imports, source + b"__import__('sys')\n", package).result()
        finally:
            pool.submit(tool_preflight.close_compiler).result()
    assert not marker.exists()


def test_analyzer_exits_cleanly_when_parent_closes_between_requests():
    from unittest.mock import MagicMock

    pipe = MagicMock()
    pipe.poll.side_effect = BrokenPipeError
    tool_preflight._analyzer(pipe)
    pipe.recv_bytes.assert_not_called()
    pipe.__exit__.assert_called_once_with(None, None, None)


def test_packaged_compiler_warmup_and_idle_release(monkeypatch):
    from types import SimpleNamespace

    events = []
    compiler = SimpleNamespace(close=lambda: events.append("closed"))
    monkeypatch.setattr(tool_preflight, "_FrozenCompiler", lambda: events.append("created") or compiler)
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    def simulate():
        tool_preflight.warm_frozen_compiler()
        tool_preflight.warm_frozen_compiler()
        assert tool_preflight._compiler.instance is compiler
        tool_preflight._compiler.expires = 0
        tool_preflight.expire_pending()
        assert tool_preflight._compiler.instance is None

    with ThreadPoolExecutor(1) as pool:
        pool.submit(simulate).result(timeout=3)
    assert events == ["created", "closed"]


def test_package_compilation_revalidates_source_of_same_size(tmp_path):
    import importlib.util
    from importlib.machinery import SourceFileLoader

    from build import precompile_host_plugins

    plugin = tmp_path / "plugins/host"
    manifest = plugin / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, "{}")
    module = plugin / "services/__init__.py"
    module.parent.mkdir()
    write_text_keep_eol(module, "value = 1")
    stat = module.stat()
    assert precompile_host_plugins(plugin.parent) == 1
    assert os.path.isfile(importlib.util.cache_from_source(str(module), optimization=""))
    write_text_keep_eol(module, "value = 2")
    os.utime(module, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    namespace = {}
    code = SourceFileLoader("sample", str(module)).get_code("sample")
    assert code is not None
    exec(code, namespace)
    assert namespace["value"] == 2
