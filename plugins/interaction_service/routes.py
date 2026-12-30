"""界面插件仅交付处理函数。按能力池隔离，卸载只移除本次登记。"""

from threading import RLock
from urllib.parse import unquote, urlsplit

from loguru import logger


def _web_target(url):
    if not isinstance(url, str) or not url or any(ord(char) < 32 for char in url):
        return False
    try:
        parts = urlsplit(url)
        if parts.scheme in ("https", "http"):
            return bool(parts.hostname)
        return (
            parts.scheme == "file"
            and parts.netloc.lower() in ("", "localhost")
            and parts.path.startswith("/")
            and unquote(parts.path).lower().endswith((".htm", ".html", ".xhtml"))
        )
    except ValueError:
        return False


class Route:
    def __init__(self, validate=None):
        self._validate = validate
        self._lock = RLock()
        self._handlers = {}

    def registration(self, host, ctx):
        def register(handler):
            if not ctx.plugin or ctx.scope is None or not callable(handler):
                raise ValueError("需要有归属的交互处理函数")
            key = id(ctx.registry)
            token = object()

            def remove():
                with self._lock:
                    group = self._handlers.get(key)
                    if group:
                        group.pop(token, None)
                        if not group:
                            del self._handlers[key]

            with self._lock:
                release = ctx.scope.on_dispose(remove)
                self._handlers.setdefault(key, {})[token] = (ctx, handler)
            return release

        return register

    def request(self, host, ctx):
        def invoke(target, *args, **kwargs):
            if self._validate and (args or kwargs or not self._validate(target)):
                return False
            with self._lock:
                providers = tuple(self._handlers.get(id(ctx.registry), {}).values())
            # 试载与旧版可能短暂共存。同一插件只调一次，不向多个插件广播地址或文档。
            for owner, handler in reversed(providers):
                if owner.scope.closed:
                    continue
                try:
                    if owner.check_access:
                        owner.check_access()
                except PermissionError:
                    continue
                try:
                    if self._validate:
                        return bool(handler(target, source=ctx.surface))
                    return bool(handler(target, *args, **kwargs))
                except Exception:
                    logger.exception("交互入口 {} 处理失败", owner.plugin)
                    return False
            return False

        return invoke


browser = Route(_web_target)
document = Route()
