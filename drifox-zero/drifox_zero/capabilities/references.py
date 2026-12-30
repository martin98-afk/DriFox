"""按值传数据，按不可猜测的连接内引用传操作。没有反射调用或按名反序列化。"""

from __future__ import annotations

import threading
import weakref
from concurrent.futures import Future
from dataclasses import fields, is_dataclass
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

_TAG = "$zero"


def notification(callback):
    """单向通知。调用者不需要等待监听者返回。"""

    def emit(*args, **kwargs):
        return callback(*args, **kwargs)

    setattr(emit, "__zero_notification__", True)
    return emit


def submit(operation, done, /, *args, **kwargs):
    """以调用顺序提交能力操作，完成回调收到 Future。远端结果投递回所属主循环。"""
    result = Future()
    if not isinstance(operation, RemoteCall):
        try:
            result.set_result(operation(*args, **kwargs))
        except Exception as exc:
            result.set_exception(exc)
        done(result)
        return

    def complete(reply):
        try:
            data = reply.result()
            if operation.check:
                operation.check()
            result.set_result(operation.table.decode(data, operation.check))
        except Exception as exc:
            result.set_exception(exc)
        done(result)

    try:
        if operation.check:
            operation.check()
        arguments = operation.table.encode([args, kwargs], operation.check)
        operation.table.channel.submit("invoke", complete, key=operation.key, member="", arguments=arguments)
    except Exception as exc:
        result.set_exception(exc)
        done(result)


class RemoteCall:
    def __init__(self, table, key, notify, check):
        self.table = table
        self.key = key
        self.notify = notify
        self.check = check
        self.release = weakref.finalize(self, table.release, key)

    def __call__(self, *args, **kwargs):
        if self.check:
            self.check()
        return self.table.invoke(self.key, "", args, kwargs, self.check, self.notify)


class Signal:
    def __init__(self, target, name):
        self.target = weakref.proxy(target)
        self.name = name
        self.slots = {}

    def connect(self, callback):
        stop = self.target._invoke(self.name, notification(callback))
        self.slots[callback] = stop
        return callback

    def disconnect(self, callback):
        if stop := self.slots.pop(callback, None):
            stop()


class Interface:
    _identity: str

    def __init__(self, table, key, contract, check):
        self._call = RemoteCall(table, key, False, check)
        self._methods = frozenset(contract.get("methods", ()))
        for name in contract.get("signals", ()):
            setattr(self, name, Signal(self, name))
        for name, members in contract.get("children", {}).items():
            setattr(self, name, SimpleNamespace(**{m: self._method(f"{name}.{m}") for m in members}))

    def _invoke(self, name, *args, **kwargs):
        target = self._call
        if target.check:
            target.check()
        return target.table.invoke(target.key, name, args, kwargs, target.check)

    def _method(self, name):
        return lambda *a, **kw: self._invoke(name, *a, **kw)

    def __getattr__(self, name):
        if name not in self._methods:
            raise AttributeError(name)
        return self._method(name)


class References:
    def __init__(self, channel):
        self.channel = channel
        self.entries = {}
        self.identities = {}
        self.proxies = weakref.WeakValueDictionary()
        self.lock = threading.RLock()

    def release(self, key):
        if not self.channel.closed.is_set():
            try:
                self.channel.send(op="drop", data={"key": key})
            except OSError:
                pass

    def _identity(self, obj):
        # UI 重载会先释放旧引用再取新引用。底层对象仍存活时保留同一个标识。
        index = id(obj)

        def forget(ref):
            with self.lock:
                entry = self.identities.get(index)
                if entry and entry[2] is ref:
                    del self.identities[index]

        entry = self.identities.get(index)
        if entry is None or (entry[2] is not None and entry[2]() is not obj):
            try:
                ref = weakref.ref(obj, forget)
            except TypeError:
                ref = None
            self.identities[index] = entry = (uuid4().hex, set(), ref)
        return entry

    def drop(self, key):
        with self.lock:
            entry = self.entries.pop(key, None)
            if entry is not None and entry[2]:
                identity = self.identities[id(entry[0])]
                identity[1].discard(key)
                if not identity[1] and identity[2] is None:
                    del self.identities[id(entry[0])]

    def discard(self, check):
        with self.lock:
            for key, entry in tuple(self.entries.items()):
                if entry[1] is check:
                    self.drop(key)

    def clear(self):
        with self.lock:
            self.entries.clear()
            self.identities.clear()

    def invoke(self, key, member, args, kwargs, check, notify=False):
        data = dict(key=key, member=member, arguments=self.encode([args, kwargs], check))
        if notify:
            self.channel.send(op="invoke", data=data)
            return
        return self.decode(self.channel.call("invoke", **data), check)

    def execute(self, key, member, arguments):
        with self.lock:
            target, check, interface, result = self.entries[key]
        if check:
            check()
        decoded = self.decode(arguments, check)
        if not isinstance(decoded, list) or len(decoded) != 2:
            raise TypeError("无效的调用参数")
        args, kwargs = decoded
        if not isinstance(args, (list, tuple)) or not isinstance(kwargs, dict):
            raise TypeError("调用参数需要位置参数列表和关键字字典")
        if interface:
            if member in interface.get("signals", ()):
                signal = getattr(target, member)
                (callback,) = args
                signal.connect(callback)

                def disconnect():
                    signal.disconnect(callback)

                scope = getattr(check, "scope", None)
                stop = scope.on_dispose(disconnect) if scope is not None else disconnect
                return self.encode(stop, check)
            if member in interface.get("methods", ()):
                target = getattr(target, member)
            else:
                child, _, method = member.partition(".")
                if method not in interface.get("children", {}).get(child, ()):
                    raise PermissionError("未导出的接口操作")
                target = getattr(getattr(target, child), method)
        elif member:
            raise PermissionError("引用不是接口")
        if not all(isinstance(k, str) for k in kwargs):
            raise TypeError("关键字参数必须使用字符串键")
        value = target(*args, **cast(dict[str, object], kwargs))
        return self.encode(value, check, interface=result)

    def encode(self, value, check=None, *, interface=None, result=None):
        staged = {}
        interfaces = []

        def pack(obj, api=None, returns=None):
            if obj is None:
                return None
            if api or callable(obj) and not isinstance(obj, type):
                key = uuid4().hex
                staged[key] = obj, check, api, returns
                ref = {
                    _TAG: "ref",
                    "key": key,
                    "interface": api,
                    "notify": bool(getattr(obj, "__zero_notification__", False)),
                }
                if api:
                    interfaces.append((obj, ref))
                return ref
            if isinstance(obj, (str, int, float, bool)):
                return obj
            if isinstance(obj, Enum):
                return pack(obj.value)
            if isinstance(obj, Path):
                return str(obj)
            if isinstance(obj, dict):
                if _TAG in obj or any(not isinstance(k, str) for k in obj):
                    return {_TAG: "pairs", "values": [[pack(k), pack(v)] for k, v in obj.items()]}
                return {k: pack(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [pack(v) for v in obj]
            if isinstance(obj, (tuple, set, frozenset)):
                return {_TAG: "tuple" if isinstance(obj, tuple) else "set", "values": [pack(v) for v in obj]}
            if is_dataclass(obj) and not isinstance(obj, type):
                return {f.name: pack(getattr(obj, f.name)) for f in fields(obj) if not f.name.startswith("_")}
            raise TypeError(f"未声明的数据类型 {type(obj).__name__}")

        payload = pack(value, interface, result)
        if staged:
            with self.lock:
                # 不借用对象相等性。即使两个对象的值相等，调用也应到达各自实例。
                for obj, ref in interfaces:
                    token, handles, _ = self._identity(obj)
                    handles.add(ref["key"])
                    ref["identity"] = token
                self.entries.update(staged)
        return payload

    def decode(self, value, check=None):
        def unpack(obj):
            if isinstance(obj, list):
                return [unpack(v) for v in obj]
            if not isinstance(obj, dict):
                return obj
            tag = obj.get(_TAG)
            if tag == "ref":
                if api := obj.get("interface"):
                    token = (obj["identity"], check)
                    if proxy := self.proxies.get(token):
                        self.release(obj["key"])
                        return proxy
                    self.proxies[token] = proxy = Interface(self, obj["key"], api, check)
                    proxy._identity = obj["identity"]
                    return proxy
                return RemoteCall(self, obj["key"], obj["notify"], check)
            if tag == "pairs":
                return {unpack(k): unpack(v) for k, v in obj["values"]}
            if tag in ("tuple", "set"):
                return (tuple if tag == "tuple" else set)(unpack(v) for v in obj["values"])
            return {k: unpack(v) for k, v in obj.items()}

        return unpack(value)
