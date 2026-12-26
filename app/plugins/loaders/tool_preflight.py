"""监听线程预编译工具入口和 UI 源文件。加载器复读源码，按当前权限检查入口。"""

from __future__ import annotations

import ast
import marshal
import stat
import sys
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
_compiler = threading.local()


def _compile_bytes(raw, filename, optimize):
    # 传给独立解释器的函数不引用宿主全局变量。只编译源码，不执行或导入插件。
    import marshal

    try:
        return marshal.dumps(compile(raw, filename, "exec", dont_inherit=True, optimize=optimize))
    except SyntaxError:
        # 自定义源码编码可能只在宿主解释器注册。交回原加载路径获取准确诊断。
        return None


def close_compiler() -> None:
    """仅由创建解释器的监听线程调用，空闲或停止监听时释放。"""
    instance = getattr(_compiler, "instance", None)
    if instance is not None:
        _compiler.instance = None
        try:
            instance.close()
        except Exception as exc:
            logger.debug("[PluginHost] 关闭预编译解释器失败: {}", exc)


def _compile_child(raw: bytes, filename: str) -> CodeType:
    # 大模块 compile 在普通后台线程中仍长时间持有 GIL。仅在开发时按需创建，
    # 打包环境、不可用的运行时及小文件均使用原编译路径。
    if (
        len(raw) >= 32 * 1024
        and not getattr(sys, "frozen", False)
        and not getattr(_compiler, "disabled", False)
        and threading.current_thread() is not threading.main_thread()
    ):
        try:
            from concurrent import interpreters

            if getattr(_compiler, "instance", None) is None:
                _compiler.instance = interpreters.create()
            _compiler.expires = time.monotonic() + _MAX_AGE
            # 只接收当前解释器现场生成的字节码，不读文件或外部缓存。
            payload = _compiler.instance.call(_compile_bytes, raw, filename, sys.flags.optimize)
            if payload is not None:
                return marshal.loads(payload)
        except Exception as exc:
            close_compiler()
            _compiler.disabled = True
            logger.debug("[PluginHost] 独立编译不可用，回到监听线程: {}", exc)
    return compile(raw, filename, "exec", dont_inherit=True)


class _Prepared(NamedTuple):
    version: tuple[int, ...]
    source: str
    entry: bool | None
    analysis: _ast_guard._SourceAnalysis
    code: CodeType | None
    expires: float


class _PreparedChild(NamedTuple):
    source: bytes
    code: CodeType | SyntaxError
    expires: float


_pending: dict[Path, _Prepared | _PreparedChild] = {}
_lock = threading.Lock()


def version_of(stamp) -> tuple[int, ...]:
    return stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns


def expire_pending() -> None:
    """被去重、停用或未进入加载器的候选项，静默期也能回收。"""
    if getattr(_compiler, "instance", None) is not None and time.monotonic() >= _compiler.expires:
        close_compiler()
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
        analysis = _ast_guard.analyze_tree(tree, {"register_ui" if ui else "register"}, source)
        # UI 使用源码自身的 future 设置，工具与 _code_cache 保持一致。
        code = compile(tree, str(path), "exec", dont_inherit=ui) if analysis.has_register else None
        item = _Prepared(version_of(stamp), source, entry, analysis, code, time.monotonic() + _MAX_AGE)
    _remember(path, item)


def _remember(path: Path, item: _Prepared | _PreparedChild) -> None:
    with _lock:
        _pending.pop(path, None)
        if len(_pending) >= _MAX_FILES:
            del _pending[next(iter(_pending))]
        _pending[path] = item


def _prepare_child(path: Path, root: Path) -> None:
    """子模块按 SourceFileLoader 的原始字节编译，既不导入，也不把它当作入口授权。"""
    stamp = path.lstat()
    if not stat.S_ISREG(stamp.st_mode) or stamp.st_size > _MAX_BYTES:
        return
    if not path.resolve().is_relative_to(root.resolve()):
        return
    with path.open("rb") as file:
        raw = file.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES or version_of(stamp) != version_of(path.stat()):
        return
    try:
        code = _compile_child(raw, str(path))
    except SyntaxError as exc:
        # 保留原异常类型、源码行和定位信息，不持有监听线程的异常栈。
        code = type(exc)(*exc.args)
    _remember(path, _PreparedChild(raw, code, time.monotonic() + _MAX_AGE))


def take_child_code(path: Path, source: bytes) -> CodeType | None:
    """加载器复读源码，避免同尺寸快速改写或恢复时间戳时执行旧代码。"""
    with _lock:
        item = _pending.get(path)
        if not isinstance(item, _PreparedChild):
            return None
        del _pending[path]
    if item.expires < time.monotonic() or item.source != source:
        return None
    if isinstance(item.code, SyntaxError):
        raise item.code
    return item.code


def prepare_changes(events, *, ui: bool = False, ui_root: Path | None = None) -> None:
    """批量安装、删除和不属于当前 UI 目录的辅助文件走常规加载。"""
    if len(events) > _MAX_FILES * 2:
        return
    seen = set()
    for kind, filename in events:
        path = Path(filename)
        if kind == 3 or path in seen or path.suffix != ".py":
            continue
        child = False
        if ui:
            if ui_root is not None:
                if not path.is_relative_to(ui_root) or ".." in path.parts:
                    continue
                child = path != ui_root / "__init__.py"
            elif path.name != "__init__.py" or path.parent.name != "ui":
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
            if child and ui_root is not None:
                _prepare_child(path, ui_root)
            else:
                _prepare(path, ui=ui)
        except Exception as exc:
            logger.debug("[PluginHost] 预编译失败，加载时重新检查 {}: {}", path, exc)
        if len(seen) >= _MAX_FILES:
            break


def peek(path: Path, version: tuple[int, ...]) -> _Prepared | None:
    """发现阶段只查入口是否存在，版本戳不参与放行和字节码选择。"""
    with _lock:
        item = _pending.get(path)
        if isinstance(item, _Prepared) and item.version == version and item.expires >= time.monotonic():
            return item
        return None


def take_code(path: Path, source: str) -> CodeType | None:
    """只交付一次。路径和源码须完全一致，最终放行仍由统一 AST 网关决定。"""
    with _lock:
        item = _pending.pop(path, None)
    if not isinstance(item, _Prepared) or item.expires < time.monotonic() or item.source != source:
        return None
    if path.parent.name == "ui":
        _ast_guard.remember_analysis(source, ("register_ui",), item.analysis, live=True)
    else:
        _ast_guard.remember_analysis(source, ("register",), item.analysis)
    return item.code
