"""把已有函数引用接到会话版本。未修改的函数没有额外调用开销。"""

from __future__ import annotations

import inspect
from functools import lru_cache, partial
from types import CodeType, FunctionType
from weakref import ref

from .. import turns


def _clone(fn, namespace):
    result = FunctionType(fn.__code__, namespace, fn.__name__, fn.__defaults__, fn.__closure__)
    result.__kwdefaults__ = fn.__kwdefaults__
    result.__qualname__ = fn.__qualname__
    result.__dict__.update(vars(fn))
    return result


@lru_cache(maxsize=32)
def _dispatcher(count, kind):
    # 只用数量生成占位闭包。赋值 __code__ 时 CPython 要求闭包大小不变。
    names = ", ".join(f"cell{i}" for i in range(count))
    namespace = {}
    prefix, result = {
        "sync": ("", "return "),
        "async": ("async ", "return await "),
        "generator": ("", "return (yield from "),
    }[kind]
    end = ")" if kind == "generator" else ""
    exec(
        f"def factory({names}):\n"
        f"    {prefix}def route(*args, **kwargs):\n"
        f"        if False: ({names})\n"
        f"        {result}dispatch(*args, **kwargs){end}\n"
        "    return route\n",
        namespace,
    )
    return namespace["factory"](*([None] * count)).__code__


def _release(namespace, key, owner, *_):
    """同时接受弱引用回收和事务回滚的参数，保留后续重绑的全局对象。"""
    if (dispatch := owner()) is not None and namespace.get(key) is dispatch:
        del namespace[key]


def preserve(fn, undo, namespace):
    """原引用仍可调用。新代码写入独立函数，每一代共享一份旧函数。"""
    if not turns.has_sessions():
        return fn
    if inspect.isasyncgenfunction(fn):
        raise ValueError("会话存续时不能安全替换异步生成器")
    if hasattr(fn, "__drifox_dispatch__"):
        impl = fn.__drifox_dispatch__
    else:
        impl = _clone(fn, fn.__globals__)
        key = f"_drifox_call_{id(impl):x}"
        if key in fn.__globals__:
            raise RuntimeError("分派名称冲突")

        def dispatch(*args, **kwargs):
            current = target()
            if current is None:
                raise ReferenceError("回调所属的会话版本已释放")
            return turns.resolve(current, current)(*args, **kwargs)

        # 只有原函数和保留它的会话拥有实现。全局分派不能让已删除的回调和闭包长期驻留。
        release = partial(_release, fn.__globals__, key, ref(dispatch))
        target = ref(impl, release)
        kind = (
            "async" if inspect.iscoroutinefunction(fn) else "generator" if inspect.isgeneratorfunction(fn) else "sync"
        )
        code = _dispatcher(len(fn.__closure__ or ()), kind).replace(co_names=(key,))
        undo.push(release)
        fn.__globals__[key] = dispatch
        undo.callback(delattr, fn, "__drifox_dispatch__")
        fn.__drifox_dispatch__ = impl
        if not hasattr(fn, "__signature__"):
            undo.callback(delattr, fn, "__signature__")
            fn.__signature__ = inspect.signature(fn)
        undo.callback(setattr, fn, "__code__", fn.__code__)
        fn.__code__ = code
    turns.remember(impl, _clone(impl, namespace), undo=undo)
    return impl


def _uses_global(code, names):
    if not names.isdisjoint(code.co_names):
        return True
    return any(isinstance(item, CodeType) and _uses_global(item, names) for item in code.co_consts)


def protect_globals(changes, undo):
    """每个模块每次发布只复制一次旧表，避免批量更新时逐函数复制整张全局表。"""
    groups = {}
    for item, _ in changes:
        names = groups.setdefault(item.module, set())
        if item.owner is item.module and (
            item.after is None or not isinstance(vars(item.module).get(item.name), FunctionType)
        ):
            names.add(item.name)
    namespaces = {module: vars(module).copy() for module in groups}
    for module, names in groups.items():
        if not names:
            continue
        namespace = namespaces[module]
        candidates = list(namespace.values())
        for obj in tuple(candidates):
            if isinstance(obj, type) and obj.__module__ == module.__name__:
                candidates.extend(vars(obj).values())
        for fn in candidates:
            if isinstance(fn, (classmethod, staticmethod)):
                fn = fn.__func__
            if isinstance(fn, property):
                candidates.extend((fn.fget, fn.fset, fn.fdel))
                continue
            if not isinstance(fn, FunctionType) or fn.__globals__ is not vars(module):
                continue
            actual = getattr(fn, "__drifox_dispatch__", fn)
            if _uses_global(actual.__code__, names):
                preserve(fn, undo, namespace)
    return namespaces
