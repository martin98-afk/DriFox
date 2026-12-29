"""大模块的语法比较与编译复用监听器的独立编译器，避免长时间占用 Qt 的 GIL。"""

from __future__ import annotations

import ast
import time
from pathlib import Path

from drifox_zero.loaders import live_source

from .tool_preflight import _compile_child, _isolated, warm_frozen_compiler


def _analyze_in_worker(engine, filename, module_name, source, old, optimize):
    """解释器只导入随包引擎。传递本进程生成的代码对象和变更节点，不导入目标插件。"""
    import ast
    import gc
    import marshal
    import sys
    from pathlib import Path

    if sys.flags.optimize != optimize:
        return None
    if getattr(sys, "frozen", False):
        from drifox_zero.loaders import live_source
    else:
        sys.path.insert(0, engine)
        try:
            from drifox_zero.loaders import live_source
        finally:
            sys.path.pop(0)

    def pack(value):
        if isinstance(value, ast.AST):
            return type(value).__name__, {key: pack(item) for key, item in vars(value).items()}
        if isinstance(value, list):
            return [pack(item) for item in value]
        return value

    # 仅在独立编译器中合并大批临时 AST 的循环回收。禁止改变宿主的 GC 设置。
    collect = gc.isenabled() and sys.implementation.name == "cpython" and max(len(source), len(old)) >= 128 * 1024
    if collect:
        gc.disable()
    try:
        # 只在此解释器内保留一份语法树。传回宿主的变更节点经序列化，与缓存对象完全分离。
        plan = live_source._analyze(Path(filename), module_name, b"", source, old, tree_cache=live_source._worker_trees)
        edits = [(item.parents, item.name, pack(item.before), pack(item.after)) for item in plan.edits]
        return marshal.dumps(
            (plan.snapshot, edits, plan.codes, plan.rejection, plan.rejection_detail, plan.rejection_line)
        )
    except SyntaxError as exc:
        # 自定义编码可能仅宿主支持，交给原加载路径处理。其它错误只传位置。
        if exc.lineno and exc.lineno > 0 and exc.filename == filename:
            return marshal.dumps(("syntax", exc.lineno, exc.offset))
        return marshal.dumps(())
    except ValueError, ImportError, RecursionError:
        return marshal.dumps(())
    finally:
        if collect:
            gc.enable()
            gc.collect()


def _imports_in_worker(engine, source, package):
    """分组也要解析完整源码，放在独立解释器中避免监听线程持有宿主 GIL。"""
    import marshal
    import sys

    if getattr(sys, "frozen", False):
        from drifox_zero.loaders import _reload_groups
    else:
        sys.path.insert(0, engine)
        try:
            from drifox_zero.loaders import _reload_groups
        finally:
            sys.path.pop(0)
    try:
        return marshal.dumps(_reload_groups.scan_imports(source, package))
    except ValueError, ImportError:
        # 无法证明边界时，宿主仍按整批原子提交。语法异常留给宿主核对编码。
        return marshal.dumps(False)
    except SyntaxError, RecursionError:
        return None


def scan_imports(source, package):
    from drifox_zero.loaders import _reload_groups

    names = _isolated(
        len(source),
        _imports_in_worker,
        str(Path(live_source.__file__).resolve().parents[2]),
        source,
        package,
    )
    if names is None:
        return _reload_groups.scan_imports(source, package)
    if names is False:
        raise ValueError("无法确认导入的边界")
    return names


def _unpack(value):
    if isinstance(value, tuple):
        name, fields = value
        node = getattr(ast, name)
        if not isinstance(node, type) or not issubclass(node, ast.AST):
            raise ValueError("未知的语法节点")
        return node(**{key: _unpack(item) for key, item in fields.items()})
    if isinstance(value, list):
        return [_unpack(item) for item in value]
    return value


def analyze(path, module_name, previous, source, old):
    import sys

    if path.name == "__init__.py" and module_name.split(".")[2:] == ["services"]:
        warm_frozen_compiler()
        return live_source._prepare_entry(path, previous, source, _compile_child)
    result = _isolated(
        max(len(source), len(old)),
        _analyze_in_worker,
        str(Path(live_source.__file__).resolve().parents[2]),
        str(path),
        module_name,
        source,
        old,
        sys.flags.optimize,
    )
    if result is None:
        return live_source._analyze(path, module_name, previous, source, old)
    if not result:
        return None
    if result[0] == "syntax":
        raise SyntaxError("源码语法错误", (str(path), result[1], result[2], None))
    snapshot, edits, codes, rejection, rejection_detail, rejection_line = result

    def statement(value):
        node = _unpack(value)
        if node is not None and not isinstance(node, ast.stmt):
            raise ValueError("无效的语法变更")
        return node

    changes = tuple(live_source._Edit(parents, name, statement(a), statement(b)) for parents, name, a, b in edits)
    return live_source._Prepared(
        previous,
        source,
        snapshot,
        changes,
        codes,
        time.monotonic() + 10,
        rejection=rejection,
        rejection_detail=rejection_detail,
        rejection_line=rejection_line,
    )


def _service_in_worker(engine, source, filename, optimize):
    import marshal
    import sys

    sys.path.insert(0, engine)
    try:
        from drifox_zero.loaders import _service_code
    finally:
        sys.path.pop(0)
    return marshal.dumps(_service_code.analyze(source, filename, optimize))


def _compile_service(source, filename, optimize):
    from drifox_zero.loaders import _service_code

    result = _isolated(
        len(source),
        _service_in_worker,
        str(Path(_service_code.__file__).resolve().parents[2]),
        source,
        filename,
        optimize,
    )
    return result if result is not None else _service_code.analyze(source, filename, optimize)


def prepare_service_files(root, changed, active=None):
    """优先准备事件指向的源码，剩余名额给上一代实际加载的文件。"""
    from importlib.util import decode_source

    from drifox_zero.loaders import _service_code
    from drifox_zero.loaders._source_file import read_source

    # 长时间未编辑时缓存可能已过期。剩余名额给上代实际导入的文件，不遍历整包。
    pending = sorted(changed)
    if active and len(pending) < 8:
        from itertools import islice

        pending.extend(islice((path for path in active if path not in changed), 8 - len(pending)))
    identical = set()
    remaining = 2 * 1024 * 1024
    for path in pending[: _service_code.MAX_BATCH_FILES]:
        if path.suffix != ".py" or not path.is_relative_to(root) or ".." in path.parts:
            continue
        try:
            limit = min(remaining, _service_code.MAX_BYTES)
            if path.is_symlink() or path.resolve() != path or path.stat().st_size > limit:
                continue
            raw = read_source(path, limit + 1)
            if len(raw) > limit:
                continue
            remaining -= len(raw)
            if active and active.get(path) == _service_code.revision(raw):
                identical.add(path)
            if len(raw) >= 4096:
                _service_code.prepare(path, decode_source(raw), compiler=_compile_service)
        except OSError, SyntaxError, UnicodeError, LookupError, ValueError:
            # 文件可能尚未写完，正式加载时按当时的字节给出诊断。
            continue
    return identical


def prepare_services(plugin, events) -> bool:
    """只在已发布文件原样保存、无重试且清单仍有效时允许消重。"""
    from drifox_zero.loaders import _service_code, service_loader

    if plugin is None or "service_process" in plugin.manifest or len(events) > _service_code.MAX_BATCH_FILES:
        return False
    active = service_loader.active_sources(plugin)
    changed = {Path(filename) for kind, filename in events if kind != 3}
    identical = prepare_service_files(plugin.path.resolve() / "services", changed, active)
    return bool(
        active
        and changed
        and changed <= identical
        and active.keys() <= identical
        and not plugin.manifest.get("module_prefixes")
        and not plugin.manifest.get("reload_paths")
        and plugin.manifest_matches_disk()
        and plugin.runtime.snapshot(plugin, not plugin.disabled_by_user, frozenset())["state"] == "active"
        and service_loader.active_sources(plugin) is active
    )
