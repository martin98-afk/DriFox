"""从真实主窗口继承链定位测试目标，避免依赖文件名、行号或方法排列顺序。"""

import ast
import inspect
import sys
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from types import ModuleType


def _implementation(name: str):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    method = inspect.getattr_static(OpenAIChatToolWindow, name)
    if isinstance(method, (classmethod, staticmethod)):
        method = method.__func__
    elif isinstance(method, property):
        method = method.fget
    if not callable(method):
        raise TypeError(f"OpenAIChatToolWindow.{name} 不是可调用的方法或可读属性")
    return inspect.unwrap(method)


def method_module(name: str) -> ModuleType:
    """替换方法解析时使用的依赖，例如窗口管理器或对话框。"""
    return sys.modules[_implementation(name).__module__]


def method_path(name: str) -> Path:
    return Path(inspect.getfile(_implementation(name)))


def method_source(name: str) -> str:
    return inspect.getsource(_implementation(name))


@lru_cache(maxsize=24)
def _methods(path: Path, mtime_ns: int) -> dict[tuple[int, str], ast.FunctionDef]:
    tree = ast.parse(path.read_bytes(), filename=str(path))
    return {
        (node.decorator_list[0].lineno if node.decorator_list else node.lineno, node.name): node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
    }


def method_node(name: str) -> ast.FunctionDef:
    """保留真实源码行号，返回独立副本，防止一次测试的 AST 改动泄漏到下一次。"""
    method = _implementation(name)
    path = Path(inspect.getfile(method))
    return deepcopy(_methods(path, path.stat().st_mtime_ns)[method.__code__.co_firstlineno, method.__name__])


def window_classes() -> tuple[type, ...]:
    """真实窗口及其业务混入，排除 ToolWindow 和 Qt 框架基类。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow, ToolWindow

    return tuple(cls for cls in OpenAIChatToolWindow.__mro__ if cls not in ToolWindow.__mro__)


def window_paths() -> tuple[Path, ...]:
    """按继承顺序取实际定义文件，同一模块只读一次。"""
    return tuple(dict.fromkeys(Path(inspect.getfile(cls)) for cls in window_classes()))
