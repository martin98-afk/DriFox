"""消息卡共享 Markdown 配置。每条渲染路径仍独立持有解析器。"""

import os
import re
from pathlib import Path
from typing import Any, cast
from xml.etree.ElementTree import Element, SubElement

from markdown import Markdown
from markdown.treeprocessors import InlineProcessor, Treeprocessor
from markdown.util import HTML_PLACEHOLDER_RE, AtomicString

# 只适用于下方固定扩展，覆盖转义、占位符、链接、强调、HTML 和 nl2br。
_INLINE_SYNTAX = re.compile(r"[\\\x02\x03\[\x60*_<&\n]")


# 只生成独立闭合的加粗、单反引号代码、简单链接、图片和换行。遇到其他语法时整段交回原规则。
_SIMPLE_INLINE = re.compile(
    r"\n|\*\*(?!\s)(?P<strong>[^\\\x02\x03\[\x60*_<&\n]+)(?<!\s)\*\*(?!\*)"
    r"|\x60(?P<code>[^\\\x02\x03\x60\n]+)\x60(?!\x60)"
    r"""|(?P<link>\[[^\\\x02\x03\[\]\x60*_<&\n]*\]\([^\\\x02\x03\[\]\x60<>"'()\s]+\))"""
)


# 仅匹配尚未写完的普通标签或地址。可能含行内语法、转义或括号嵌套时仍走完整解析。
_PARTIAL_LINK = re.compile(r"\[[^\\\x02\x03\[\]\x60*_<&\n]*(?:\](?:\([^\\\x02\x03\[\]\x60*<;\n()]*)?)?")
# 普通查询串的 & 不构成实体（上面已排除分号），仅放行单词内部的单个下划线。
_POSSIBLE_EMPHASIS = re.compile(r"(?<!\w)_|_(?!\w)|__")


def _simple_paragraph(text: str, rules, has_references: bool) -> Element | None:
    """一次构造长段落的行内节点，避免每个占位符都复制整段文字。"""
    paragraph = Element("p")
    last = None
    offset = 0
    while marker := _INLINE_SYNTAX.search(text, offset):
        token = _SIMPLE_INLINE.match(text, marker.start())
        if token is None:
            # 流式末尾刚写到开头标记时，前面完整的节点不必全部交给通用解析器重算。
            # 后文只允许普通文字，不能有第二个标记、转义或其他行内语法。
            start = marker.start()
            if last is not None and text[start] in "*`":
                end = start + (2 if text.startswith("**", start) else 1)
                if not _INLINE_SYNTAX.search(text, end):
                    break
            # [标签] 也可能引用文末定义。仅无引用定义时才把未闭合尾部当成字面量。
            if (
                last is not None
                and not has_references
                and text[start] == "["
                and _PARTIAL_LINK.fullmatch(text, start)
                and not _POSSIBLE_EMPHASIS.search(text, start)
            ):
                break
            return None
        start = token.start()
        kind = token.lastgroup
        if kind == "link" and start > offset and text[start - 1] == "!":
            start -= 1
            kind = "image"
        before = text[offset:start]
        # Markdown 的硬换行比 nl2br 先匹配，恰好吃掉换行前的两个空格。
        if token.lastgroup is None and before.endswith("  "):
            before = before[:-2]
        if last is None:
            paragraph.text = before
        else:
            last.tail = before
        if kind in rules:
            # 这里只筛选简单边界，实际匹配、空白与转义仍由原规则处理。
            rule = rules[kind]
            match = rule.getCompiledRegExp().match(text, start)
            if match is None:
                return None
            last, begin, end = rule.handleMatch(match, text)
            if last is None or begin != start or end != token.end():
                return None
            paragraph.append(last)
        else:
            last = SubElement(paragraph, token.lastgroup or "br")
            if token.lastgroup == "strong":
                last.text = token["strong"]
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
        # 原版链接处理器读取这一轮的占位符表，首段处理发生在父类初始化该表之前。
        self.stashed_nodes = {}
        rules = {"code": registry["backtick"], "link": registry["link"], "image": registry["image_link"]}
        has_references = bool(getattr(self.md, "references", None))
        # 一行里反复交替加粗和代码时，通用强调规则会从每个星号扫到段尾。
        # 列表项和表格单元格同样只处理没有子节点的纯文本叶子。
        for node in tree.iter():
            if node.tag not in ("p", "li", "td", "th") or len(node):
                continue
            text = node.text
            if type(text) is not str or ("`" not in text and "**" not in text and "\n" not in text and "[" not in text):
                continue
            paragraph = _simple_paragraph(text, rules, has_references)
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


class _CardMarkdown(Markdown):
    """缓存解析规则，不让主线程和每个渲染线程各保留最后一篇文档。"""

    def convert(self, source: str) -> str:
        try:
            return super().convert(source)
        finally:
            # 后处理器仍需 HTML 占位符，只能在转换彻底结束后释放。
            self.lines = []
            cast(Any, self.parser).root = None
            self.htmlStash.reset()
            self.references = {}
            if "inline" in self.treeprocessors:
                inline = self.treeprocessors["inline"]
                if isinstance(inline, _CardInline):
                    inline.parent_map = {}
                    inline.stashed_nodes = {}


def new_card_markdown() -> Markdown:
    # 卡片语法固定。直接实例化内置扩展，避免首次回复在界面线程枚举所有已安装包。
    from markdown.extensions.fenced_code import FencedCodeExtension
    from markdown.extensions.nl2br import Nl2BrExtension
    from markdown.extensions.tables import TableExtension

    parser = _CardMarkdown(extensions=[FencedCodeExtension(), Nl2BrExtension(), TableExtension()], output_format="html")
    parser.treeprocessors.register(_PlainTextNodes(parser), "drifox_plain_text", 21)
    parser.treeprocessors.register(_CardInline(parser), "inline", 20)
    parser.treeprocessors.register(_LocalMedia(parser), "drifox_local_media", -1)
    return parser
