"""WebView 公用页面脚本，生命周期随模板缓存和使用它的页面。"""

import re
import sys
from compression import zstd
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory


def _split_head(html: str) -> tuple[bytes, bytes, bool]:
    """保持原导航的插入位置，模板只扫描、编码一次。"""
    head = re.search(r"<head\b[^>]*>", html, re.IGNORECASE)
    if head:
        pos = head.end()
    else:
        prefix = re.match(r"\s*(?:<!doctype\s+html[^>]*>\s*)?(?:<html\b[^>]*>\s*)?", html, re.IGNORECASE)
        assert prefix is not None
        pos = prefix.end()
    return html[:pos].encode("utf-8"), html[pos:].encode("utf-8"), head is not None


def navigation_html(html: str | WebSkeleton, script: str) -> bytes:
    """每次导航只拼入该视图的独立脚本，不缓存地址、标记或几何版本。"""
    before, after, has_head = html._parts if isinstance(html, WebSkeleton) else _split_head(html)
    if not has_head:
        script = "<head>" + script + "</head>"
    return b"".join((before, script.encode("utf-8"), after))


class WebSkeleton:
    def __init__(self, html: str):
        self._fallback_script: bytes | None = None
        self._script_start = self._tag_end = 0
        self._compressed = False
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
            self._parts = _split_head(html)
            return
        self._directory = directory
        self.script_url = path.as_uri()
        tag = (
            f'<script charset="utf-8" src="{escape(self.script_url, quote=True)}" '
            """onerror="console.log('pywebview_script_failed:'+this.src)">"""
        )
        self._parts = _split_head(html[:start] + tag + html[end:])
        self._script_start = start
        self._tag_end = start + len(tag)
        # JS 正常从外部文件读取。仅加载失败才需要展开内联副本。
        if len(script) >= 32 * 1024:
            packed = zstd.compress(script, 1)
            if len(packed) < len(script):
                script = packed
                self._compressed = True
        self._fallback_script = script

    @property
    def page_html(self) -> str:
        before, after, _ = self._parts
        return (before + after).decode("utf-8")

    @property
    def payload_bytes(self) -> int:
        """计量常驻的 UTF-8 页面与回退脚本，不为统计还原整页。"""
        before, after, _ = self._parts
        return sys.getsizeof(before) + sys.getsizeof(after) + sys.getsizeof(self._fallback_script)

    @property
    def inline_html(self) -> str:
        # 网页正常使用外部脚本；仅在浏览器加载失败时重建完整的内联模板。
        page = self.page_html
        script = self._fallback_script
        if script is None:
            return page
        if self._compressed:
            script = zstd.decompress(script)
        return "".join(
            (
                page[: self._script_start],
                "<script>",
                script.decode("utf-8"),
                page[self._tag_end :],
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
