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
    def __init__(self):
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

    def _provider(self, ctx):
        with self._lock:
            providers = tuple(self._handlers.get(id(ctx.registry), {}).items())
        for token, (owner, handler) in reversed(providers):
            if owner.scope.closed:
                continue
            try:
                if owner.check_access:
                    owner.check_access()
            except PermissionError:
                continue
            return token, handler
        return None, None


class BrowserRoute(Route):
    def request(self, host, ctx):
        def invoke(target, *args, **kwargs):
            if args or kwargs or not _web_target(target):
                return False
            _, handler = self._provider(ctx)
            try:
                return bool(handler and handler(target, source=ctx.surface))
            except Exception:
                logger.exception("打开网页失败")
                return False

        return invoke


class DocumentRoute(Route):
    """只传递纯文本和标识。迟到的正文只能交给接受原请求的同一代提供者。"""

    def request(self, host, ctx):
        pending = {}

        def invoke(payload, *args, **kwargs):
            if args or kwargs or type(payload) is not dict:
                return False
            if any(type(k) is not str or type(v) is not str for k, v in payload.items()):
                return False
            request = payload.copy()
            op = request.get("op")
            key = request.get("id")
            if not key or len(key) > 128 or "content" not in request:
                return False
            token, handler = self._provider(ctx)
            if handler is None:
                return False
            if op == "open":
                if request.keys() - {"op", "id", "title", "content", "content_type", "session_id", "status"}:
                    return False
                if "title" not in request or request.get("content_type") != "text/plain":
                    return False
            elif op == "update":
                if request.keys() != {"op", "id", "content"} or pending.pop(key, None) is not token:
                    return False
            else:
                return False
            try:
                handled = bool(handler(request))
            except Exception:
                logger.exception("文档预览失败")
                return False
            if op == "open" and handled:
                # 不保留正文、控件或插件实例。限制无后续更新的请求占用。
                if len(pending) >= 64:
                    pending.pop(next(iter(pending)))
                pending[key] = token
            return handled

        return invoke


browser = BrowserRoute()
document = DocumentRoute()
