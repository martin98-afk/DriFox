"""大模块的语法比较与编译复用监听器的独立解释器，避免长时间占用 Qt 的 GIL。"""

from __future__ import annotations

import ast
import time
from pathlib import Path

from drifox_zero.loaders import live_source

from .tool_preflight import _compile_child, _isolated


def _analyze_in_worker(engine, filename, module_name, source, old, optimize):
    """解释器只导入随包引擎。传递本进程生成的代码对象和变更节点，不导入目标插件。"""
    import ast
    import gc
    import marshal
    import sys
    from pathlib import Path

    if sys.flags.optimize != optimize:
        return None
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

    # 仅在独立解释器中合并大批临时 AST 的循环回收。禁止改变宿主的 GC 设置。
    collect = gc.isenabled() and sys.implementation.name == "cpython" and max(len(source), len(old)) >= 128 * 1024
    if collect:
        gc.disable()
    try:
        # 只在此解释器内保留一份语法树。传回宿主的变更节点经序列化，与缓存对象完全分离。
        plan = live_source._analyze(Path(filename), module_name, b"", source, old, tree_cache=live_source._worker_trees)
        edits = [(item.parents, item.name, pack(item.before), pack(item.after)) for item in plan.edits]
        return marshal.dumps((plan.snapshot, edits, plan.codes, plan.rejection))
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
    snapshot, edits, codes, rejection = result
    changes = tuple(live_source._Edit(parents, name, _unpack(a), _unpack(b)) for parents, name, a, b in edits)
    return live_source._Prepared(previous, source, snapshot, changes, codes, time.monotonic() + 10, rejection=rejection)
