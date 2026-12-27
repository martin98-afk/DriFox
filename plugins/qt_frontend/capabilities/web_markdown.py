"""整窗网页共用的 Markdown。模型输出只允许正文标签，工具数据不经过 HTML 插值。"""

import base64
import html
import re
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit


_TAGS = frozenset(
    "p br h1 h2 h3 h4 h5 h6 blockquote ol ul li hr em strong del pre code table thead tbody tr th td a sup sub dl dt dd abbr kbd mark s details summary".split()
)


def _url(value):
    try:
        link = urlsplit(value)
        return link.scheme in ("https", "http") and bool(link.hostname)
    except ValueError:
        return False


class _Clean(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.pre = None
        self.lang = ""

    def handle_starttag(self, tag, attrs):
        values = {k: v for k, v in attrs if v is not None}
        if tag == "img":
            alt = html.escape(values.get("alt", "图片"))
            src = values.get("src", "")
            if _url(src):
                self.parts.append(
                    f'<button type="button" data-load-image="{html.escape(src)}">查看图片 · {alt}</button>'
                )
            else:
                self.parts.append(alt)
            return
        if tag not in _TAGS:
            return
        if tag == "pre":
            self.pre = []
            return
        if tag == "code" and self.pre is not None:
            self.lang = values.get("class", "").removeprefix("language-")
            return
        extra = ""
        if tag == "a":
            href = values.get("href", "")
            if _url(href):
                extra = f' href="{html.escape(href)}" target="_blank" rel="noopener noreferrer"'
            elif href.startswith("#fn"):
                extra = f' data-foot="{html.escape(href[1:])}"'
        if tag in ("sup", "li") and values.get("id", "").startswith("fn"):
            extra = f' data-note="{html.escape(values["id"])}"'
        if tag in ("td", "th"):
            if alignment := re.fullmatch(r"text-align:\s*(left|right|center);?", values.get("style", "")):
                extra = f' style="text-align:{alignment[1]}"'
        if tag == "ol" and values.get("start", "").isdecimal():
            extra = f' start="{values["start"]}"'
        if tag == "abbr":
            extra = f' title="{html.escape(values.get("title", ""))}"'
        self.parts.append(f"<{tag}{extra}>")

    def handle_endtag(self, tag):
        if tag == "pre" and self.pre is not None:
            self.parts.append(_code(self.lang, "".join(self.pre)))
            self.pre = None
            self.lang = ""
        elif tag in _TAGS and tag not in ("br", "hr") and self.pre is None:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if self.pre is None:
            self.parts.append(html.escape(data))
        else:
            self.pre.append(data)


def _code(language, source):
    from pygments import highlight
    from pygments.lexers import get_lexer_by_name
    from pygments.util import ClassNotFound

    from ..utils.inline_highlight import inline_formatter

    formatted = None
    if language and len(source) < 50000:
        try:
            lexer = get_lexer_by_name(language, stripnl=False, ensurenl=False)
            formatted = highlight(source, lexer, inline_formatter("monokai"))
        except ClassNotFound, ValueError:
            pass
    if formatted is None:
        formatted = html.escape(source)
    return (
        '<section class="df-code"><header>'
        + html.escape(language or "text")
        + '<button type="button" data-copy-code>复制代码</button></header><pre><code>'
        + formatted
        + "</code></pre></section>"
    )


@lru_cache(maxsize=1)
def _parser():
    from markdown import Markdown
    from markdown.inlinepatterns import SimpleTagInlineProcessor

    parser = Markdown(
        extensions=["fenced_code", "tables", "nl2br", "sane_lists", "footnotes", "def_list", "abbr"],
        output_format="html",
    )
    parser.preprocessors.deregister("html_block")
    parser.inlinePatterns.deregister("html")
    parser.inlinePatterns.register(SimpleTagInlineProcessor(r"(~~)(.+?)~~", "del"), "strikethrough", 75)
    return parser


def markdown_html(text):
    """每个文档独立清理脚注、引用和围栏状态。"""
    try:
        parser = _parser()
        content = parser.reset().convert(text)
        cleaner = _Clean()
        cleaner.feed(content)
        cleaner.close()
        return "".join(cleaner.parts)
    except ImportError, ValueError, RecursionError, IndexError:
        return "<pre>" + html.escape(text) + "</pre>"


@lru_cache(maxsize=1)
def math_assets():
    """以页面内资源提供公式，不访问 CDN。"""
    root = Path(__file__).resolve().parents[1] / "resources/web/vendor/katex"
    css = (root / "katex.min.css").read_text(encoding="utf-8")

    def embed(match):
        data = base64.b64encode((root / "fonts" / match[1]).read_bytes()).decode()
        return f"url(data:font/woff2;base64,{data}) format('woff2');"

    css = re.sub(r"url\(fonts/([\w-]+\.woff2)\) format\([^;]+;", embed, css)
    return "<style>" + css + "</style><script>" + (root / "katex.min.js").read_text(encoding="utf-8") + "</script>"
