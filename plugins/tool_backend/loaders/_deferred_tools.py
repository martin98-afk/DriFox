"""登记与执行分离。只持有宿主编译器在当前进程会话生成的函数体。"""

import marshal
import threading
import time
import weakref
import zlib
from functools import lru_cache, update_wrapper
from types import FunctionType, MappingProxyType, ModuleType

_IDLE_SECONDS = 60.0
_lock = threading.Lock()
_pending = weakref.WeakSet()
_timer = None


def _track(item):
    with _lock:
        _pending.add(item)
        if _timer is None:
            _schedule(_IDLE_SECONDS)


def _schedule(delay):
    global _timer
    _timer = threading.Timer(delay, _sweep)
    _timer.name = "tool-body-release"
    _timer.daemon = True
    try:
        _timer.start()
    except RuntimeError:
        # 解释器关闭或无法再创建线程时，回收任务不能中断工具调用。
        _timer = None
        # 下一次使用时重试，不能在全局锁内析构业务资源。
        _pending.clear()


def _sweep():
    global _timer
    # 先摘下本批。并发访问可以续期，释放模型等耗时操作不持有调度锁。
    with _lock:
        batch = tuple(_pending)
        _pending.clear()
    now = time.monotonic()
    keep = [item for item in batch if not item.expire(now)]
    with _lock:
        _timer = None
        _pending.update(keep)
        # 卸载插件时弱引用可随时失效，包括判空和遍历之间。
        deadline = min((x._deadline for x in _pending), default=None)
        if deadline is not None:
            _schedule(max(0.01, deadline - time.monotonic()))


class _Build:
    """每个缓存键独立构建。切换版本或清理缓存时不用等待旧任务。"""

    def __init__(self, *args, **kwargs):
        self._lock = threading.RLock()

    def resolve(self, factory, args, kwargs):
        with self._lock:
            if not hasattr(self, "value"):
                self.value = factory(*args, **kwargs)
            return self.value


class IdleCache:
    """单版本资源缓存。空闲时切换到空缓存，已有查询和后台构建继续持有旧资源。"""

    def __init__(self, factory):
        self._factory = factory
        self._cached = lru_cache(maxsize=1)(_Build)
        self._current = None
        self._lock = threading.Lock()
        self._deadline = 0.0
        update_wrapper(self, factory)

    def __call__(self, *args, **kwargs):
        with self._lock:
            # 先缓存构建任务。直接用 lru_cache 包装工厂时，并发未命中会各自加载一份模型。
            old = self._current
            job = self._current = self._cached(*args, **kwargs)
        del old  # 在锁外释放上一版资源
        try:
            return job.resolve(self._factory, args, kwargs)
        finally:
            # 失败不会写入 value，下一次可重试。失败的参数也必须能在空闲后释放。
            with self._lock:
                current = job is self._current
                if current:
                    self._deadline = time.monotonic() + _IDLE_SECONDS
            if current:
                _track(self)

    def cache_info(self):
        return self._cached.cache_info()

    def cache_clear(self):
        self.expire(float("inf"))

    def expire(self, now):
        with self._lock:
            if self._deadline > now:
                return False
            old = self._cached
            self._cached = lru_cache(maxsize=1)(_Build)
            self._current = None
            self._deadline = 0.0
        del old
        return True


class DeferredTools:
    """每代独立的实现缓存。回收仅丢弃缓存引用，正在调用的帧继续持有自己的实现。"""

    def __init__(self, namespace, payloads):
        self._namespace = namespace
        parts = payloads.copy()
        self._imports = parts.pop("<module>", None)
        self._module = None
        self._payloads = MappingProxyType(parts)
        self._loaded = {}
        self._lock = threading.Lock()
        self._deadline = 0.0

    def __call__(self, name):
        # 导入期间不持锁。仅执行宿主从同一份已校验源码提取的静态标准库导入。
        module = self._module
        if self._imports is not None and module is None:
            module = ModuleType(self._namespace.get("__name__", "tool"))
            vars(module).update(self._namespace)
            exec(marshal.loads(zlib.decompress(self._imports)), vars(module))
        with self._lock:
            if self._module is None:
                self._module = module
            if self._module is not None and "__drifox_tool_scope__" in self._namespace:
                # 独立热更保留未改动的入口，但宿主会重绑其工具作用域。禁止沿用旧池。
                vars(self._module)["__drifox_tool_scope__"] = self._namespace["__drifox_tool_scope__"]
            first = not self._loaded
            fn = self._loaded.get(name)
            if fn is None:
                # 不访问文件系统，旧回合只能展开注册时校验的函数体。
                code = marshal.loads(zlib.decompress(self._payloads[name]))
                fn = FunctionType(code, vars(self._module) if self._module is not None else self._namespace)
                self._loaded[name] = fn
            self._deadline = time.monotonic() + _IDLE_SECONDS
        if first or _timer is None:
            _track(self)
        return fn

    def expire(self, now):
        with self._lock:
            if self._deadline > now:
                return False
            self._loaded.clear()
            self._module = None
            return True

    def module_state(self):
        with self._lock:
            return self._imports is not None, self._module is not None

    def snapshot(self):
        with self._lock:
            return len(self._payloads), len(self._loaded)
