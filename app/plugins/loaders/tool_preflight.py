"""监听线程只解析和编译工具、UI 入口。执行前由加载器复读源码并重新检查运行时权限。"""

from __future__ import annotations

import ast
import stat
import threading
import time
from pathlib import Path
from types import CodeType
from typing import NamedTuple

from loguru import logger

from app.plugins.loaders import _ast_guard

_MAX_FILES = 8
_MAX_BYTES = 256 * 1024
_MAX_AGE = 10.0


class _Prepared(NamedTuple):
    version: tuple[int, ...]
    source: str
    entry: bool | None
    analysis: _ast_guard._SourceAnalysis
    code: CodeType | None
    expires: float


_pending: dict[Path, _Prepared] = {}
_lock = threading.Lock()


def version_of(stamp) -> tuple[int, ...]:
    return stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns


def expire_pending() -> None:
    """被去重、停用或未进入加载器的候选项，静默期也能回收。"""
    with _lock:
        if _pending:
            now = time.monotonic()
            for path, item in tuple(_pending.items()):
                if item.expires < now:
                    del _pending[path]


def _prepare(path: Path, *, ui: bool = False) -> None:
    stamp = path.lstat()
    if not stat.S_ISREG(stamp.st_mode) or not 4096 <= stamp.st_size <= _MAX_BYTES:
        return
    with path.open(encoding="utf-8") as file:
        source = file.read(_MAX_BYTES + 1)
    if len(source) > _MAX_BYTES or version_of(stamp) != version_of(path.stat()):
        return
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        item = _Prepared(
            version_of(stamp),
            source,
            None,
            _ast_guard._SourceAnalysis([], False, [], True),
            None,
            time.monotonic() + _MAX_AGE,
        )
    else:
        entry = any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "register" for node in tree.body
        )
        analysis = _ast_guard.analyze_tree(tree, {"register_ui" if ui else "register"})
        # UI 使用源码自身的 future 设置，工具与 _code_cache 保持一致。
        code = compile(tree, str(path), "exec", dont_inherit=ui) if analysis.has_register else None
        item = _Prepared(version_of(stamp), source, entry, analysis, code, time.monotonic() + _MAX_AGE)
    with _lock:
        _pending.pop(path, None)
        if len(_pending) >= _MAX_FILES:
            del _pending[next(iter(_pending))]
        _pending[path] = item


def prepare_changes(events, *, ui: bool = False) -> None:
    """只为普通编辑预备，批量安装、测试文件、删除和辅助模块仍走常规加载。"""
    if len(events) > _MAX_FILES * 2:
        return
    seen = set()
    for kind, filename in events:
        path = Path(filename)
        if kind == 3 or path in seen or path.suffix != ".py":
            continue
        if ui:
            if path.name != "__init__.py" or path.parent.name != "ui":
                continue
        elif (
            path.parent.name != "tools"
            or path.name.startswith(("_", "test_"))
            or path.name.endswith("_test.py")
            or path.name == "conftest.py"
        ):
            continue
        seen.add(path)
        try:
            _prepare(path, ui=ui)
        except Exception as exc:
            logger.debug("[PluginHost] 预编译失败，加载时重新检查 {}: {}", path, exc)
        if len(seen) >= _MAX_FILES:
            break


def peek(path: Path, version: tuple[int, ...]) -> _Prepared | None:
    """发现阶段只查入口是否存在，版本戳不参与放行和字节码选择。"""
    with _lock:
        item = _pending.get(path)
        if item is not None and item.version == version and item.expires >= time.monotonic():
            return item
        return None


def take_code(path: Path, source: str) -> CodeType | None:
    """只交付一次。路径和源码须完全一致，最终放行仍由统一 AST 网关决定。"""
    with _lock:
        item = _pending.pop(path, None)
    if item is None or item.expires < time.monotonic() or item.source != source:
        return None
    if path.parent.name == "ui":
        _ast_guard.remember_analysis(source, ("register_ui",), item.analysis, live=True)
    else:
        _ast_guard.remember_analysis(source, ("register",), item.analysis)
    return item.code
