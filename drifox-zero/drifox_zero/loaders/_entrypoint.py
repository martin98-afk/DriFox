"""将插件加载阶段的退出请求交给现有试载和回滚流程，保留主程序的中断语义。"""

import inspect
from collections.abc import Callable
from types import CodeType, ModuleType
from typing import Any


def execute_entry(code: CodeType, module: ModuleType) -> None:
    try:
        exec(code, module.__dict__)
    except SystemExit as exc:
        raise RuntimeError(f"插件 {module.__name__} 在导入时请求退出") from exc


def call_entry(callback: Callable[[Any], object], registry: Any) -> None:
    try:
        result = callback(registry)
    except SystemExit as exc:
        raise RuntimeError("插件注册或卸载时请求退出") from exc
    # 包装器、装饰器可能把异步入口或生成器伪装成普通函数，函数体未执行不能发布。
    if inspect.iscoroutine(result) or inspect.isgenerator(result):
        result.close()
        raise TypeError("插件注册和卸载入口必须同步执行")
    if inspect.isasyncgen(result) or inspect.isawaitable(result):
        raise TypeError("插件注册和卸载入口必须同步执行")
