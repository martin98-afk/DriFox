"""同步服务的直接绑定。慢路径保留逐次复核，稳定期只做一次可撤销的间接调用。"""

from __future__ import annotations

import inspect
import keyword
import sys
from functools import lru_cache
from types import FunctionType
from weakref import WeakSet, WeakValueDictionary, ref


@lru_cache(maxsize=128)
def _signature(names, positional):
    # 只编译转发签名。每个句柄有独立的全局字典，从不复制、解释或修改插件的函数体。
    args = list(names)
    if positional:
        args.insert(positional, "/")
    namespace = {}
    exec(f"def call({','.join(args)}): return _target({','.join(names)})", {"__builtins__": {}}, namespace)
    return namespace["call"].__code__


class _Direct:
    __slots__ = ("action", "code")

    def __init__(self, action, code):
        self.action = action
        self.code = code

    def __call__(self, *args, **kwargs):
        return self.action(*args, **kwargs)


def direct(action, *, arity: int | None = None):
    """发布可信、同步、无上下文的独立函数。其他语言运行时的可调用对象显式给出位置参数个数。"""
    if not callable(action) or any(
        test(fn)
        for test in (inspect.iscoroutinefunction, inspect.isasyncgenfunction, inspect.isgeneratorfunction)
        for fn in (action, type(action).__call__)
    ):
        raise TypeError("direct 仅接受同步函数")
    if type(action) is FunctionType:
        code = action.__code__
        if (
            code.co_flags & (inspect.CO_VARARGS | inspect.CO_VARKEYWORDS)
            or code.co_kwonlyargcount
            or action.__defaults__
        ):
            raise TypeError("direct 需要固定参数签名，带默认值或可变参数的服务请直接 provide")
        if arity is not None and arity != code.co_argcount:
            raise ValueError("参数数量不匹配")
        names = code.co_varnames[: code.co_argcount]
        if any(not name.isidentifier() or keyword.iskeyword(name) or name == "_target" for name in names):
            raise ValueError("direct 参数名不合法或与转发签名冲突")
        positional = code.co_posonlyargcount
    else:
        if type(arity) is not int or not 0 <= arity <= 64:
            raise ValueError("外部函数需要显式指定 0 到 64 的 arity")
        names = tuple(f"a{i}" for i in range(arity))
        positional = arity
    return _Direct(action, _signature(names, positional))


def eligible(action):
    """无需显式声明的封闭数据源。没有参数、自由变量、外部名字或嵌套代码，无法读取调用上下文。"""
    if type(action) is _Direct:
        return True
    if type(action) is not FunctionType:
        return False
    code = action.__code__
    return not (
        code.co_argcount
        or code.co_kwonlyargcount
        or code.co_freevars
        or code.co_names
        or code.co_flags
        & (
            inspect.CO_VARARGS
            | inspect.CO_VARKEYWORDS
            | inspect.CO_GENERATOR
            | inspect.CO_COROUTINE
            | inspect.CO_ASYNC_GENERATOR
        )
        or any(type(c) is type(code) for c in code.co_consts)
        or vars(action)
    )


def revoke(handles):
    """在生命周期写入边界调用。旧句柄永久转回普通代理，绝不重新指向下一代。"""
    if handles:
        for handle in tuple(handles):
            namespace = handle.__globals__
            namespace["_target"] = namespace["_checked"]


def _watch(owner):
    group = owner._direct_calls
    if group is None:
        group = owner._direct_calls = WeakSet()
    return group


def _scopes(scope):
    while scope is not None:
        yield _watch(scope)
        scope = getattr(scope, "parent", None)


def _subscriptions(registry, key, source):
    """记录整个依赖闭包。可选项暂缺时也订阅该 ID，首次发布即使旧句柄失效。"""
    if registry._direct_calls is None:
        registry._direct_calls = WeakValueDictionary()
    listeners = registry._direct_calls
    pending = [(key, source)]
    seen = set()
    while pending:
        key, publication = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        group = listeners.get(key)
        if group is None:
            listeners[key] = group = WeakSet()
        yield group
        if publication is None:
            continue
        yield _watch(publication.grant)
        yield from _scopes(publication.scope)
        for cid, binding in publication.dependencies:
            child = binding.publication() if binding is not None and binding.publication is not None else None
            pending.append(((cid, publication.surface), child))


def _handle(code, target, checked, groups, source):
    namespace = {
        "__builtins__": {},
        "_target": target,
        "_checked": checked,
        "_groups": groups,
        "_direct_token": _Direct,
    }
    call = FunctionType(code.replace(), namespace)
    weak = ref(call)

    def retire(_):
        if (handle := weak()) is not None:
            revoke((handle,))

    namespace["_source"] = ref(source, retire)
    for group in groups:
        group.add(call)
    return call


def bind(pool, cid, entry, checked, check):
    """注册表锁内绑定已通过授权的本代操作。试载和会话快照保留完整调度。"""
    from .. import turns

    registry, consumer = pool._registry, pool._scope
    key = cid, pool._surface
    source = entry.publication()
    if (
        source is None
        or source.trial_entries is not None
        or registry._entries.get(key) is not entry
        or not source._live()
        or pool._surface == "runtime"
        or turns.has_sessions()
        or not getattr(sys, "_is_gil_enabled", lambda: False)()
    ):
        return checked
    action = source.actions.get(cid)
    if type(action) is not _Direct:
        if not eligible(action):
            return checked
        action = direct(action)
    groups = (_watch(pool._grant), *_scopes(consumer), *_subscriptions(registry, key, source))
    call = _handle(action.code, action.action, checked, groups, source)
    # 构造函数触发的审计钩子、并发作用域释放都不能绕过最后的代际核对。
    check(deferred=True)
    return call


def inject(inner, checked, scope):
    """注入子作用域有独立的句柄。子作用域停止时不影响同代的其他消费者。"""
    if type(inner) is not FunctionType or inner.__globals__.get("_direct_token") is not _Direct:
        return checked
    namespace = inner.__globals__
    source = namespace["_source"]()
    if source is None or namespace["_target"] is namespace["_checked"]:
        return checked
    groups = (*namespace["_groups"], *_scopes(scope))
    call = _handle(inner.__code__, namespace["_target"], checked, groups, source)
    if scope.closed or namespace["_target"] is namespace["_checked"]:
        revoke((call,))
    return call
