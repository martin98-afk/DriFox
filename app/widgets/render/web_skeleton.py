"""WebView 公用页面脚本，生命周期随模板缓存和使用它的页面。"""

from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory


class WebSkeleton:
    def __init__(self, html: str):
        self.inline_html = html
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
            path.write_bytes(html[start + len("<script>") : end].encode("utf-8"))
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
