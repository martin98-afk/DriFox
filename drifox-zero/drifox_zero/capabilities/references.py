"""按值传数据，按不可猜测的连接内引用传操作。没有反射调用或按名反序列化。"""

from __future__ import annotations

import threading
import weakref
from dataclasses import fields, is_dataclass
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

_TAG = "$zero"


def notification(callback):
    """单向通知。调用者不需要等待监听者返回。"""
    def emit(*args, **kwargs):
        return callback(*args, **kwargs)

    emit.__zero_notification__ = True
    return emit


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
        self.identities = weakref.WeakKeyDictionary()
        self.proxies = weakref.WeakValueDictionary()
        self.lock = threading.RLock()

    def release(self, key):
        if not self.channel.closed.is_set():
            try:
                self.channel.send(op="drop", data={"key": key})
            except OSError:
                pass

    def drop(self, key):
        with self.lock:
            self.entries.pop(key, None)

    def discard(self, check):
        with self.lock:
            for key, entry in tuple(self.entries.items()):
                if entry[1] is check:
                    self.entries.pop(key, None)

    def clear(self):
        with self.lock:
            self.entries.clear()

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
        args, kwargs = self.decode(arguments, check)
        if interface:
            if member in interface.get("signals", ()):
                signal = getattr(target, member)
                callback, = args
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
        value = target(*args, **kwargs)
        return self.encode(value, check, interface=result)

    def encode(self, value, check=None, *, interface=None, result=None):
        staged = {}
        def pack(obj, api=None, returns=None):
            if obj is None:
                return None
            if api or callable(obj) and not isinstance(obj, type):
                key = uuid4().hex
                staged[key] = obj, check, api, returns
                identity = self.identities.setdefault(obj, uuid4().hex) if api else None
                return {_TAG: "ref", "key": key, "identity":identity, "interface": api, "notify": bool(getattr(obj, "__zero_notification__", False))}
            if isinstance(obj, (str, int, float, bool)):
                return obj
            if isinstance(obj, Enum):
                return pack(obj.value)
            if isinstance(obj, Path):
                return str(obj)
            if isinstance(obj, dict):
                if _TAG in obj or any(not isinstance(k, str) for k in obj):
                    return {_TAG: "pairs", "values": [[pack(k), pack(v)] for k, v in obj.items()]}
                return {k: pack(v) for k,v in obj.items()}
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
                    token = (obj["identity"],check)
                    if proxy := self.proxies.get(token):
                        self.release(obj["key"])
                        return proxy
                    self.proxies[token] = proxy = Interface(self, obj["key"], api, check)
                    proxy._identity = obj["identity"]
                    return proxy
                return RemoteCall(self, obj["key"], obj["notify"], check)
            if tag == "pairs":
                return {unpack(k): unpack(v) for k,v in obj["values"]}
            if tag in ("tuple", "set"):
                return (tuple if tag == "tuple" else set)(unpack(v) for v in obj["values"])
            return {k: unpack(v) for k,v in obj.items()}

        return unpack(value)
