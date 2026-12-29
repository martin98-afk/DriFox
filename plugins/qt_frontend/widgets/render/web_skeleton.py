"""WebView 公用页面脚本，生命周期随模板缓存和使用它的页面。"""

import sys
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory


class WebSkeleton:
    def __init__(self, html: str):
        self._fallback_script: bytes | None = None
        self._script_start = self._tag_end = 0
        self.page_html = html
        self.script_url = ""
        self._directory = None
        # 只拆出模板自身最后的脚本。消息内容由页面就绪后的增量通道提供。
        start = html.index("<script>", html.index('<div id="content-placeholder"></div>'))
        end = html.rindex("</script>")
        directory = None
        try:
            directory = TemporaryDirectory(prefix="drifox-chat-", ignore_cleanup_errors=True)
            path = Path(directory.name) / "chat.js"
            script = html[start + len("<script>") : end].encode("utf-8")
            path.write_bytes(script)
        except OSError:
            if directory is not None:
                directory.cleanup()
            return
        self._directory = directory
        self.script_url = path.as_uri()
        tag = (
            f'<script charset="utf-8" src="{escape(self.script_url, quote=True)}" '
            """onerror="console.log('pywebview_script_failed:'+this.src)">"""
        )
        self.page_html = html[:start] + tag + html[end:]
        self._script_start = start
        self._tag_end = start + len(tag)
        self._fallback_script = script

    @property
    def payload_bytes(self) -> int:
        """只统计模板持有的页面和回退脚本，包含宽字符存储开销。"""
        return sys.getsizeof(self.page_html) + sys.getsizeof(self._fallback_script)

    @property
    def inline_html(self) -> str:
        # 网页正常使用外部脚本；仅在浏览器加载失败时重建完整的内联模板。
        if self._fallback_script is None:
            return self.page_html
        return "".join(
            (
                self.page_html[: self._script_start],
                "<script>",
                self._fallback_script.decode("utf-8"),
                self.page_html[self._tag_end :],
            )
        )


def cache_skeleton(cache, key: tuple, document: WebSkeleton, limit: int, budget: int = 8 * 1024 * 1024) -> None:
    """只在模板新建时计量，淘汰不影响在途页面持有的模板和脚本。"""
    cache.pop(key, None)
    if document.payload_bytes > budget:
        return
    cache[key] = document
    size = sum(item.payload_bytes for item in cache.values())
    while len(cache) > limit or size > budget:
        _, oldest = cache.popitem(last=False)
        size -= oldest.payload_bytes
