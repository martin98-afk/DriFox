"""按条数和字符串字节数共同淘汰渲染结果，供主线程与后台渲染共用。"""

from collections import OrderedDict
from collections.abc import Callable
from functools import wraps
from sys import getsizeof
from threading import Lock
from typing import NamedTuple, Protocol, cast


class _CacheInfo(NamedTuple):
    hits: int
    misses: int
    maxsize: int
    currsize: int


class _CachedRender[**P](Protocol):
    __wrapped__: Callable[P, str]

    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> str: ...
    def cache_clear(self) -> None: ...
    def cache_info(self) -> _CacheInfo: ...


def render_cache(*, maxsize: int, max_bytes: int):
    """仅对字符串参数和 HTML 计费，格式化器、主题号等小对象由条数上限约束。"""

    def decorate[**P](render: Callable[P, str]) -> _CachedRender[P]:
        entries: OrderedDict[tuple, tuple[str, int]] = OrderedDict()
        lock = Lock()
        kw_marker = object()
        hits = misses = used = generation = 0

        @wraps(render)
        def cached(*args: P.args, **kwargs: P.kwargs) -> str:
            nonlocal hits, misses, used
            key = (*args, kw_marker, *kwargs.items()) if kwargs else args
            # 3.14 的元组会缓存哈希。长文本和格式化器的首次哈希在锁外完成。
            hash(key)
            with lock:
                entry = entries.get(key)
                if entry is not None:
                    hits += 1
                    entries.move_to_end(key)
                    return entry[0]
                misses += 1
                started = generation

            # 不在锁内调用插件或高亮器。清理期间完成的旧任务不能重新填满缓存。
            result = render(*args, **kwargs)
            size = getsizeof(result)
            for arg in (*args, *kwargs.values()) if kwargs else args:
                if isinstance(arg, str):
                    size += getsizeof(arg)
            if maxsize > 0 and size <= max_bytes:
                # 键可以包含插件格式化器，离开临界区后再释放其最后一个引用。
                retired = []
                with lock:
                    if started == generation and key not in entries:
                        entries[key] = (result, size)
                        used += size
                        while len(entries) > maxsize or used > max_bytes:
                            item = entries.popitem(last=False)
                            used -= item[1][1]
                            retired.append(item)
            return result

        def cache_clear() -> None:
            nonlocal entries, hits, misses, used, generation
            with lock:
                generation += 1
                old, entries = entries, OrderedDict()
                hits = misses = used = 0
            old.clear()

        def cache_info() -> _CacheInfo:
            with lock:
                return _CacheInfo(hits, misses, maxsize, len(entries))

        wrapper = cast(_CachedRender[P], cached)
        wrapper.cache_clear = cache_clear
        wrapper.cache_info = cache_info
        return wrapper

    return decorate
