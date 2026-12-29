"""消息卡共享 Markdown 配置。每条渲染路径仍独立持有解析器。"""

import os
import re
from pathlib import Path
from typing import Any, cast
from xml.etree.ElementTree import Element, SubElement

from markdown import Markdown
from markdown.treeprocessors import InlineProcessor, Treeprocessor
from markdown.util import HTML_PLACEHOLDER_RE, AtomicString, code_escape

# 只适用于下方固定扩展，覆盖转义、占位符、链接、强调、HTML 和 nl2br。
_INLINE_SYNTAX = re.compile(r"[\\\x02\x03\[\x60*_<&\n]")


# 只接收独立闭合的加粗、单反引号代码和换行。遇到其他语法时整段交回原规则。
_SIMPLE_INLINE = re.compile(
    r"\n|\*\*(?!\s)(?P<strong>[^\\\x02\x03\[\x60*_<&\n]+)(?<!\s)\*\*(?!\*)"
    r"|\x60(?P<code>[^\\\x02\x03\x60\n]+)\x60(?!\x60)"
)


def _simple_paragraph(text: str) -> Element | None:
    """一次构造长段落的行内节点，避免每个占位符都复制整段文字。"""
    paragraph = Element("p")
    last = None
    offset = 0
    while marker := _INLINE_SYNTAX.search(text, offset):
        token = _SIMPLE_INLINE.match(text, marker.start())
        if token is None:
            return None
        before = text[offset : token.start()]
        # Markdown 的硬换行比 nl2br 先匹配，恰好吃掉换行前的两个空格。
        if token.lastgroup is None and before.endswith("  "):
            before = before[:-2]
        if last is None:
            paragraph.text = before
        else:
            last.tail = before
        last = SubElement(paragraph, token.lastgroup or "br")
        if token.lastgroup == "strong":
            last.text = token["strong"]
        elif token.lastgroup == "code":
            last.text = AtomicString(code_escape(token["code"].strip()))
        offset = token.end()
    if last is None:
        return None
    last.tail = text[offset:]
    return paragraph


class _CardInline(InlineProcessor):
    """原生解析器按下标反复取规则。仅在这次转换内使用同序规则，避免重复查询注册表。"""

    def __init__(self, md: Markdown):
        super().__init__(md)
        self._rules = tuple(md.inlinePatterns)

    def run(self, tree, ancestors=None):
        registry = self.inlinePatterns
        if tuple(registry) != self._rules:
            return super().run(tree, ancestors)
        # 行内处理器也会遍历子节点的 tail。等常规处理完成后再挂入已解析的段落。
        prepared = []
        for node in tree.iter("p"):
            text = node.text
            if type(text) is str and len(text) >= 512 and not len(node) and "\n" in text:
                paragraph = _simple_paragraph(text)
                if paragraph is not None:
                    prepared.append((node, paragraph))
                    node.text = None
        # 固定规则的 InlineProcessor 只读取长度和整数下标。保留 md.inlinePatterns
        # 注册表，插件新增或替换规则后仍完整走原解析器。
        self.inlinePatterns = cast(Any, self._rules)
        try:
            result = super().run(tree, ancestors)
        finally:
            self.inlinePatterns = registry
        for node, paragraph in prepared:
            node.text = paragraph.text
            node.extend(paragraph)
        return result


class _PlainTextNodes(Treeprocessor):
    """在块解析之后跳过不会命中行内规则的文本。"""

    def __init__(self, md: Markdown):
        super().__init__(md)
        self._rules = tuple(md.inlinePatterns)

    def run(self, root):
        # 实例上增删过规则时，普通文字也可能是插件自定义语法。
        if self.md is None or tuple(self.md.inlinePatterns) != self._rules:
            return
        labels = []
        for node in root.iter():
            text = node.text
            if type(text) is not str:
                continue
            if not _INLINE_SYNTAX.search(text) or HTML_PLACEHOLDER_RE.fullmatch(text):
                node.text = AtomicString(text)
            elif not len(node) and text.startswith("**"):
                # 列表标签与表格单元格中常见的单个加粗前缀。空白边界、嵌套和
                # 不完整标记都交给原解析器，避免影响转义和占位符的处理顺序。
                end = text.find("**", 2)
                if end > 2 and not text[2].isspace() and not text[end - 1].isspace():
                    if not _INLINE_SYNTAX.search(text, 2, end) and not _INLINE_SYNTAX.search(text, end + 2):
                        labels.append((node, text, end))

        # 遍历完成再插入子节点，HTML 转义和排版继续由 Markdown 处理。
        for node, text, end in labels:
            node.text = None
            strong = SubElement(node, "strong")
            strong.text = AtomicString(text[2:end])
            if end + 2 < len(text):
                strong.tail = AtomicString(text[end + 2 :])


class _LocalMedia(Treeprocessor):
    """只处理 Markdown 生成的本地媒体节点，代码示例和原始 HTML 不参与。"""

    def run(self, root):
        from .attachment_media import is_media, is_video

        for node in root.iter():
            if node.tag not in ("img", "a"):
                continue
            image = node.tag == "img"
            attr = "src" if image else "href"
            raw = node.get(attr, "")
            if raw.startswith("file:///"):
                url = raw
            elif os.path.isabs(raw) and not raw.startswith(("//", "\\\\")):
                # HTML 转义前按文件名编码，保留空格、&、# 和括号。
                if not (is_media(raw) if image else is_video(raw)):
                    continue
                url = Path(raw).as_uri()
                node.set(attr, url)
            else:
                continue
            if not is_video(url):
                continue
            if image:
                # 兼容模型将视频写成 ![说明](...mp4)，避免生成破图。
                label = node.get("alt") or "播放视频"
                node.tag = "a"
                node.attrib.clear()
                node.set("href", url)
                node.text = label
            node.set("class", "dfx-video-link")


def new_card_markdown() -> Markdown:
    parser = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html")
    parser.treeprocessors.register(_PlainTextNodes(parser), "drifox_plain_text", 21)
    parser.treeprocessors.register(_CardInline(parser), "inline", 20)
    parser.treeprocessors.register(_LocalMedia(parser), "drifox_local_media", -1)
    return parser
