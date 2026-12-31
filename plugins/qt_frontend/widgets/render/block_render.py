# -*- coding: utf-8 -*-
"""单 block → HTML 渲染器（纯函数，线程安全）。

对既有管线的切分方式：既有实现把「整条消息的 markdown 串」一次性跑完 8 道
预处理再 ``md.convert``；本模块改为**逐个 block** 跑同一批函数，产物按 block
切成 ``BlockRender`` 列表。所有预处理函数直接复用 ``card_render_core`` 里的
实现（纯字符串变换，无副作用），不重写语义。

线程安全：``Markdown`` 实例与 ``HtmlFormatter`` 不可跨线程共享
（``reset()`` 与 formatter 内部状态都不是线程安全的），故用线程局部实例，
与 ``card_render_core._render_markdown_to_html_worker`` 同款做法。

已知偏差（步骤 1 显式接受，步骤 4 处理）：
- 工具块仍走 ``content_to_markdown([block])`` → 协议文本 → ``_render_tool_block_content``
  的往返，保持与既有产物逐字等价；该往返会把结果截断到 300 字符
  （``message_content.py`` 的 ``result_escaped[:300]``），是存量缺陷，不在本步修。
- 思考块按消息顺序分配动画序号，定型块一并缓存其实际思考数。
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Dict, List, Sequence

from markdown.blockprocessors import BlockProcessor
from markdown.preprocessors import Preprocessor
from markdown.treeprocessors import Treeprocessor
from pygments.formatters import HtmlFormatter
from pygments.token import Name, Punctuation, Text, Whitespace

from ..card_markdown import new_card_markdown
from ..card_render_core import (
    _CHAR_COUNT_HTML,
    _extract_fenced_code,
    _extract_closed_segments,
    _extract_formulas,
    _inject_context_links,
    _inject_hook_blocks,
    _inject_numbered_think_cards,
    _inject_tag_cards,
    _inject_tool_blocks,
    _is_render_fence_lang,
    _protect_inline_svg_blocks,
    _render_think_block,
    _render_tool_block_content,
    _registered_tag_names_safe,
    _resolve_image_src,
    _restore_fenced_code,
    _sanitize_incomplete_markdown,
    _text_has_protocol_tag,
    _unwrap_code_blocks_with_context_links,
    _wrap_code_blocks_with_copy_button_web,
    number_ordered_lists,
)
from .blocks import (
    HOME_CONTENT,
    HOME_TOOL,
    KIND_CUSTOM,
    KIND_IMAGE,
    KIND_REASONING,
    KIND_TEXT,
    KIND_TOOL,
    BlockRender,
    RenderCtx,
    fingerprint,
    image_fingerprint,
    live_key,
)
from .cache import BlockCache, SegmentPrefix

# 消息级字符统计节点（流式尾部显示），不属于任何 block，由 message_render 单独拼接
CHAR_COUNT_HTML = _CHAR_COUNT_HTML

_tls = threading.local()


class _SingleLineParagraphs(BlockProcessor):
    """连续单行正文和 HTML 占位符共用一次分派，保留原行内和后处理链。"""

    # 只接受无缩进的单行，排除标题、引用、列表、分隔线和引用定义的起始字符。
    _line = re.compile(r"\n?[^\s\d#>+*\[\-_][^\n]*\Z")

    def test(self, parent, block):
        # 列表处理器已拆出每一项。单行正文直接交回原段落处理器，保留紧凑列表、
        # 松散列表和嵌套子节点的不同语义。空行与缩进代码仍走完整解析。
        if parent.tag == "li":
            return not block.startswith("\n") and self._line.match(block) is not None
        if parent is not self.parser.root or self.parser.state:
            return False
        # 原 EmptyBlockProcessor 会把段前空行补入上一个缩进代码块。
        if block.startswith("\n") and len(parent) and parent[-1].tag == "pre":
            return False
        return self._line.match(block) is not None

    def run(self, parent, blocks):
        from xml.etree.ElementTree import SubElement

        if parent.tag == "li":
            self.parser.blockprocessors["paragraph"].run(parent, blocks)
            return
        count = 0
        for block in blocks:
            if count and not self._line.match(block):
                break
            SubElement(parent, "p").text = block.removeprefix("\n")
            count += 1
        del blocks[:count]


class _SimpleBulletList(BlockProcessor):
    """顶层每项一行的紧凑列表。保留后续行内解析，复杂块交给标准列表处理器。"""

    _item = re.compile(r"^[-+*] [^\s\d#>+*\[\-_]")

    def test(self, parent, block):
        return (
            parent is self.parser.root
            and not self.parser.state
            and (not len(parent) or parent[-1].tag not in ("ol", "ul"))
            and block.startswith(("- ", "+ ", "* "))
            and "|" not in block
        )

    def run(self, parent, blocks):
        from xml.etree.ElementTree import SubElement

        lines = blocks[0].split("\n")
        # 验证完整块后才修改语法树。嵌套、续行、分隔线和引用定义必须原样回退。
        if not all(self._item.match(line) for line in lines):
            return False
        blocks.pop(0)
        listing = SubElement(parent, "ul")
        for line in lines:
            SubElement(listing, "li").text = line[2:]
        return True


class _BatchedFences(Preprocessor):
    """原生围栏处理器每替换一处都复制整篇。长文按完整围栏分批，仍共用同一份 HTML 存储。"""

    def __init__(self, processor):
        super().__init__(processor.md)
        self._processor = processor

    def run(self, lines):
        processor = self._processor
        if len(lines) < 128:
            return processor.run(lines)
        text = "\n".join(lines)
        if "```" not in text and "~~~" not in text:
            return lines
        ends = []
        for n, match in enumerate(processor.FENCED_BLOCK_RE.finditer(text), 1):
            # 属性语法可能被原解析器拒绝并从属性内部重试，不能预先划定边界。
            if match["attrs"] is not None:
                return processor.run(lines)
            if n % 32 == 0 and match.end() < len(text):
                ends.append(match.end())
        if not ends:
            return processor.run(lines)
        result = []
        start = 0
        for end in (*ends, len(text)):
            # 匹配结束于行尾。分批时去掉行间换行，由下游 join 恢复。
            result.extend(processor.run(text[start:end].split("\n")))
            start = end + 1
        return result


class _PlainBlockRun(Treeprocessor):
    """把已判定为纯文本的长段落和紧凑列表一次序列化，保留 Markdown 的 HTML 还原步骤。"""

    def run(self, root):
        if len(root) < 64 and not (len(root) == 1 and len(root[0]) >= 64):
            return
        from markdown.util import AtomicString

        # 只接收上一阶段已经标记的纯文本叶子和完整围栏占位符。遇到格式、属性、
        # 嵌套或续行，原树尚未改动，后续处理器仍能看到整篇（包括引用定义）。
        if self.md is None or root.text or root.attrib:
            return
        lines = []
        for block in root:
            if block.attrib or block.tail:
                return
            if block.tag == "p" and not len(block):
                text = block.text
                if not isinstance(text, AtomicString) or "<" in text or "&" in text:
                    return
                lines.append(f"<p>{text.replace('>', '&gt;')}</p>")
            elif block.tag == "ul" and not block.text and len(block):
                lines.append("<ul>")
                for item in block:
                    if item.tag != "li" or len(item) or item.attrib or item.tail:
                        return
                    text = item.text
                    if not isinstance(text, AtomicString) or "<" in text or "&" in text:
                        return
                    lines.append(f"<li>{text.replace('>', '&gt;')}</li>")
                lines.append("</ul>")
            else:
                return
        root.clear()
        root.text = AtomicString(self.md.htmlStash.store("\n".join(lines)))


def _thread_markdown():
    """线程局部 Markdown 实例（配置与全局实例一致）。"""
    md = getattr(_tls, "md", None)
    if md is None:
        md = new_card_markdown()
        md.parser.blockprocessors.register(_SingleLineParagraphs(md.parser), "drifox_paragraphs", 105)
        md.parser.blockprocessors.register(_SimpleBulletList(md.parser), "drifox_bullets", 104)
        # 放在 drifox_plain_text (21) 和通用行内处理器 (20) 之间。
        md.treeprocessors.register(_PlainBlockRun(md), "drifox_plain_blocks", 20.5)
        fences = md.preprocessors["fenced_code_block"]
        md.preprocessors.register(_BatchedFences(fences), "fenced_code_block", 25)
        _tls.md = md
    return md


class _BlockFormatter(HtmlFormatter):
    """普通标识符、标点与空白继承正文色，减少长回复重排时需要遍历的节点。"""

    def format_unencoded(self, tokensource, outfile):
        # 仅匹配基础类型，保留 Name.Function、Name.Class 等带专门颜色的子类型。
        plain = (Name, Punctuation, Whitespace)
        tokens = ((Text if kind in plain else kind, value) for kind, value in tokensource)
        super().format_unencoded(tokens, outfile)


def _thread_formatter():
    """令牌只输出类名，字号和深浅配色由代码容器与页面的 #hl-css 控制。"""
    if not hasattr(_tls, "fmt"):
        _tls.fmt = _BlockFormatter(noclasses=False)
    return _tls.fmt


# 此处接收完成公式和协议预处理的正文。只直出没有任何转义、占位符、
# 缩进或行内标记的段落，保留 Markdown 序列化器的段间换行和段尾空格。
_PLAIN_BLOCK_SPECIAL = re.compile(r"[\\\x02\x03\[\x60*_<>&\r\t~|]")


def _plain_block_html(source: str) -> str | None:
    if _PLAIN_BLOCK_SPECIAL.search(source):
        return None
    text = source.strip("\n")
    if not text:
        return None
    if text.startswith(("- ", "+ ")) and not source.startswith("\n"):
        lines = text.split("\n")
        if all(_SimpleBulletList._item.match(line) for line in lines):
            return "<ul>\n" + "".join(f"<li>{line[2:]}</li>\n" for line in lines) + "</ul>"
        return None
    if "\n" not in text:
        return f"<p>{text}</p>" if _SingleLineParagraphs._line.match(text) else None
    paragraphs = text.split("\n\n")
    if all(not p.startswith("\n") and _SingleLineParagraphs._line.match(p) for p in paragraphs):
        return "<p>" + "</p>\n<p>".join(paragraphs) + "</p>"
    return None


def _convert(md_text: str, ctx: RenderCtx) -> str:
    """markdown 串 → HTML（含代码块包装与图片路径解析）。"""
    if (plain := _plain_block_html(md_text)) is not None:
        return plain
    md = _thread_markdown()
    md.reset()
    html = md.convert(md_text)
    if len(md_text) >= 12000 and threading.current_thread() is not threading.main_thread():
        # 长文解析和代码块包装都是 CPU 密集步骤，在两者之间给 Qt 一次获取 GIL 的机会。
        time.sleep(0.001)
    html = _wrap_code_blocks_with_copy_button_web(
        html,
        icon_prefix=ctx.icon_prefix or None,
        font_size=ctx.code_font_size,
        formatter=_thread_formatter(),
    )
    return number_ordered_lists(_resolve_image_src(html))


def _prepare_text(md_text: str, ctx: RenderCtx, completed: bool, flip_offset: int = 0) -> tuple[str, int]:
    """8 道预处理（作用域限定在单个 text block 内）。

    顺序与 ``_render_markdown_to_html_cached_impl`` 严格一致：sanitize →
    inline svg 保护 → 公式提取 → 代码块解包 → 上下文链接 → fence 哨兵 →
    think / tool / hook / tag 注入 → fence 还原。任何一步换位置都会改变产物。
    """
    safe_md = _sanitize_incomplete_markdown(md_text, final=ctx.compact and not ctx.streaming)
    safe_md = _protect_inline_svg_blocks(safe_md)
    safe_md = _extract_formulas(safe_md)
    safe_md = _unwrap_code_blocks_with_context_links(safe_md)
    safe_md = _inject_context_links(safe_md)
    # 注入器只识别 <...>。没有标签时无需拆出每段代码再原样拼回。
    if "<" not in safe_md:
        return safe_md, 0
    fences, safe_md = _extract_fenced_code(safe_md)
    safe_md, think_count = _inject_numbered_think_cards(safe_md, completed, ctx.compact, flip_offset)
    safe_md = _inject_tool_blocks(
        safe_md,
        completed,
        compact=ctx.compact,
        heavy_caps=ctx.heavy_caps,
        suppress=ctx.tool_fingerprints or None,
        lazy_body=ctx.lazy_body,
    )
    safe_md = _inject_hook_blocks(safe_md, completed)
    safe_md = _inject_tag_cards(safe_md, completed, compact=ctx.compact)
    return _restore_fenced_code(safe_md, fences), think_count


def _render_text_block(text: str, ctx: RenderCtx, completed: bool, flip_offset: int) -> tuple[str, int]:
    """文本块渲染，返回 (html, 本块消耗的 think 序号数)。"""
    processed, count = _prepare_text(text, ctx, completed, flip_offset)
    return _convert(processed, ctx), count


def _render_reasoning_block(block: Dict[str, Any], ctx: RenderCtx, completed: bool, flip_offset: int) -> str:
    """思考块直出（不经协议文本往返）。"""
    content = str(block.get("content", "") or "")
    if not content.strip():
        return ""
    # 分组模式完成态仍走 think-compact 短预览（浅色 + 采样截断）：裸 div 全文
    # 铺开会破坏「浅色限高流式 → 结束收成短预览」的整体观感，且无 CSS 样式。
    return _render_think_block(content, completed=completed, compact=ctx.compact, flip_idx=flip_offset)


def _render_tool_block(block: Dict[str, Any], ctx: RenderCtx) -> str:
    """工具块渲染。

    走 ``content_to_markdown([block])`` → 协议文本 → ``_render_tool_block_content``
    的往返，与既有 ``_build_incremental_md`` 的产物逐字一致（步骤 1 要求等价）。
    """
    from ...messages import content_to_markdown

    view = block.get("_result_view")
    if view is not None:
        from ..render_helpers import _render_inline_tool

        return _render_inline_tool(block["name"], block["arguments"], block["success"], block.get("tool_call_id"), view)
    proto = content_to_markdown([block])
    if not proto.strip():
        return ""
    # perf: 流式消息 bypass lru：content 递增场景 key 永不命中，直算免白付
    # 40KB 级 hash；定型消息（streaming=False）照常走缓存（#6 实测 23.9x）
    _tool_fn = _render_tool_block_content if not ctx.streaming else _render_tool_block_content.__wrapped__
    # 正文块不懒化：lazy_body 的前提是「用户看不见」（折叠区/历史卡才成立）。
    # keep_in_content 的工具块归正文（_tool_home），构造出来立刻可见，懒化会让
    # body 永远等不到「展开工具区」的那次注入，只剩标题行。
    lazy_body = ctx.lazy_body and _tool_home(block, ctx) != HOME_CONTENT
    return _tool_fn(
        proto.strip(),
        compact=ctx.compact,
        heavy_caps=ctx.heavy_caps,
        lazy_body=lazy_body,
    )


def _render_image_block(block: Dict[str, Any], ctx: RenderCtx) -> str:
    """图片块：转成 markdown 图片引用后走文本管线（与既有行为一致）。"""
    from ...messages import content_to_markdown

    md_ref = content_to_markdown([block])
    if not md_ref.strip():
        return ""
    processed, _ = _prepare_text(md_ref, ctx, True)
    return _convert(processed, ctx)


def _render_custom_block(block: Dict[str, Any]) -> str:
    """自定义块：插件渲染器已产出 HTML，直接使用（不再经 md.convert）。"""
    from ...messages import content_to_markdown

    return content_to_markdown([block])


def _tool_home(block: Dict[str, Any], ctx: RenderCtx) -> str:
    """工具块归属容器。

    简洁模式下工具/思考块进「工具与思考」折叠区；编辑类等
    ``keep_in_content`` 工具始终留在正文（与 ``_keep_in_content_tools`` 同源）。
    """
    if not ctx.compact:
        return HOME_CONTENT
    from ..render_helpers import _keep_in_content_tools

    name = str(block.get("name", "") or "")
    if name and name in _keep_in_content_tools():
        return HOME_CONTENT
    return HOME_TOOL


def _reasoning_home(ctx: RenderCtx) -> str:
    return HOME_TOOL if ctx.compact else HOME_CONTENT


def block_key(block: Dict[str, Any], ctx: RenderCtx, completed: bool) -> tuple[str, str]:
    """(kind, key) —— 只算指纹不渲染，供缓存查表用。

    与 ``render_block`` 内联计算的 key 必须逐字一致，否则缓存永不命中（漏改
    一处即静默退化为每次全渲）。两侧共用本函数，不各写一份。

    perf: key 指纹驻留在块 dict 的 ``_bk`` 上（(key, completed, sig) 三元组），
    失据未变时直返驻留值，跳过全 content 的 sha1 重算（长会话每批 render_
    blocks 都要对每个定型块查 key）。key 语义与逐字重算完全一致。
    """
    # perf: custom 块的 data 是可变 dict（就地修改不换引用），无廉价失效判据，
    # 不驻留照旧直算；其余类型 sig 均严格覆盖全部指纹输入。
    btype = block.get("type")
    if btype == "context_activity":
        return "context_activity", fingerprint("context_activity", repr(block.get("event")), ctx.compact)
    if btype == "custom":
        return _block_key_uncached(block, ctx, completed)

    if view := block.get("_result_view"):
        sig = (id(view), ctx.compact, block.get("tool_call_id"), block.get("success"))
        cached = block.get("_view_key")
        if cached is None or cached[0] != sig or cached[1] is not view:
            key = fingerprint("result_view", *sig[1:], block["name"], str(block.get("arguments")), str(view))
            block["_view_key"] = (sig, view, key)
        return KIND_TOOL, block["_view_key"][2]
    if btype == "tool_result" and not block.get("tool_call_id"):
        # 旧会话可能缺调用 ID。以实际显示的协议内容区分结果，也识别就地编辑的参数。
        from ...messages import content_to_markdown

        return KIND_TOOL, fingerprint("tool", content_to_markdown([block]), ctx.compact)

    cached = block.get("_bk")
    if btype == "text" and cached is not None and cached[1] == completed:
        # 固定正文仍是同一个字符串时，不再逐帧搜索 <tool>。None 表示已确认没有标记。
        prior = cached[2]
        if (
            isinstance(prior, tuple)
            and len(prior) == 4
            and prior[1] is block.get("text")
            and prior[3] == ctx.compact
            and (prior[2] is None or prior[2] == ctx.tool_signature)
        ):
            return cached[0]
    sig = _bk_sig(block, ctx)
    if cached is not None and cached[1] == completed and cached[2] == sig:
        return cached[0]
    key = _block_key_uncached(block, ctx, completed)
    # sig 持字符串本体引用：旧串被 _bk 钉住不销毁 → id 不会被新串复用，
    # 等长替换也必然失效，不会漏判。
    block["_bk"] = (key, completed, sig)
    return key


def _bk_sig(block: Dict[str, Any], ctx: RenderCtx) -> tuple:
    """驻留失据快照：与 key 的全部指纹输入一一对应。

    字符串字段按 ``(id, 本体)`` 判据：str 不可变，内容变更必换新对象；本体
    引用被 ``_bk`` 持有 → 旧串存活期间 id 不可能被复用，id 相同即同对象即同
    内容。取值口径与 ``_block_key_uncached`` 逐分支一致（该归一 ``or ""`` 的
    同样归一，该原样透传 ``None`` 的同样透传）。compact 单独入 sig：简洁
    模式是运行时可切换的全局配置（``ui_compact_tool_area``），viewer 复用时
    块 dict 不重建，驻留必须跟着失效。
    """
    btype = block.get("type")

    if btype == "reasoning":
        content = str(block.get("content", "") or "")
        if block.get("_pend") is not None:
            # [E6] 流式活动块：内容仍在 "_pend" 增长，sig 去内容本体（len+compact），
            # 避免 _bk 驻留每批重挂全文引用、_block_key_uncached 重算全文 sha1。
            # 固化后 "_pend" 被 pop → 判据自动失效 → 切回全文指纹。
            return (len(content), ctx.compact)
        return (id(content), content, ctx.compact)

    if btype == "tool_streaming":
        tcid = block.get("tool_call_id", "")
        name = block.get("name", "")
        preview = block.get("preview", "")
        return (
            id(tcid),
            tcid,
            id(name),
            name,
            id(preview),
            preview,
            bool(block.get("completed", False)),
            int(block.get("char_count", 0) or 0),
            int(block.get("add_lines", 0) or 0),
            int(block.get("del_lines", 0) or 0),
            ctx.compact,
        )

    if btype == "tool_result":
        tcid = block.get("tool_call_id", "")
        name = block.get("name", "")
        return (
            id(tcid),
            tcid,
            id(name),
            name,
            bool(block.get("success", True)),
            ctx.compact,
        )

    if btype in ("image_url", "input_image", "image"):
        # 常见图片块是 {"url": data_uri, "detail": ...}。逐帧 str(dict) 会拷贝整张
        # 图且每次得到新对象。仅对短的纯字符串映射保留有序快照，原地修改仍失效。
        image = block.get("image_url", "")
        if type(image) is dict and len(image) <= 8:
            items = tuple(image.items())
            if all(type(k) is str and type(v) is str for k, v in items):
                return ("image_url", items, ctx.compact)
        u = str(image) or str(block.get("image", ""))
        return (id(u), u, ctx.compact)

    # text 与未知类型统一按文本处理（与 ensure_content_blocks 的兜底语义一致）
    text = str(block.get("text", "") or "")
    # 无工具时不扫描正文。首个结果出现后仅含协议标记的块继续跟踪工具集合。
    signature = ctx.tool_signature if not ctx.tool_fingerprints or "<tool>" in text else None
    return (id(text), text, signature, ctx.compact)


def _block_key_uncached(block: Dict[str, Any], ctx: RenderCtx, completed: bool) -> tuple[str, str]:
    """逐字重算 (kind, key)（block_key 的驻留未命中路径）。"""
    btype = block.get("type")

    if btype == "reasoning":
        content = str(block.get("content", "") or "")
        if block.get("_pend") is not None:
            # [E6] 流式活动块：指纹用 len 替代全文（与 _bk_sig 活动分支口径一致），
            # 跳过整段 sha1；key 变化仅由长度推进，定型后切回全文指纹。
            return KIND_REASONING, fingerprint("reasoning", len(content), completed, ctx.compact)
        return KIND_REASONING, fingerprint("reasoning", content, completed, ctx.compact)

    if btype == "tool_streaming":
        # 运行框（工具参数接收中 / 执行中）：身份用 tool_call_id，但内容（preview /
        # 进度徽标）会变，故把变化维度折进 key —— 变化时替换节点，稳定时不发补丁。
        return KIND_TOOL, fingerprint(
            "tool_streaming",
            block.get("tool_call_id", ""),
            block.get("name", ""),
            block.get("preview", ""),
            int(block.get("char_count", 0) or 0),
            bool(block.get("completed", False)),
            int(block.get("add_lines", 0) or 0),
            int(block.get("del_lines", 0) or 0),
            ctx.compact,
        )

    if btype == "tool_result":
        return KIND_TOOL, fingerprint(
            "tool",
            block.get("tool_call_id", ""),
            block.get("name", ""),
            bool(block.get("success", True)),
            ctx.compact,
        )

    if btype in ("image_url", "input_image", "image"):
        image = block.get("image_url", "")
        if type(image) is dict:
            return KIND_IMAGE, image_fingerprint(image, ctx.compact)
        return KIND_IMAGE, fingerprint("image", str(image) or str(block.get("image", "")), ctx.compact)

    if btype == "custom":
        return KIND_CUSTOM, fingerprint("custom", block.get("custom_type", ""), repr(block.get("data")), ctx.compact)

    # text 与未知类型统一按文本处理（与 ensure_content_blocks 的兜底语义一致）
    text = str(block.get("text", "") or "")
    # 协议段占位框抑制集合（ctx.tool_fingerprints）只影响含 <tool> 的 text 块。
    # 把已完成工具集合折进该块的 key：指纹变化时 diff 只替换这些块，其余节点
    # （含用户展开/折叠的工具与思考框）一律不动。此前指纹是 _v2_ctx_sig 的一个
    # 维度，每完成一个工具就整页重建一次 → 流式中用户展开的折叠框反复被销毁，
    # 表现为「自己合上」「展开的不是原来那个」（2026-10-30 用户实测）。
    if ctx.tool_fingerprints and "<tool>" in text:
        return KIND_TEXT, fingerprint("text", text, completed, ctx.compact, ctx.tool_signature)
    return KIND_TEXT, fingerprint("text", text, completed, ctx.compact)


def render_block(block: Dict[str, Any], ctx: RenderCtx, completed: bool, flip_offset: int = 0) -> BlockRender:
    """单个 block → BlockRender。

    Args:
        block: 标准内容块（``ensure_content_blocks`` 的产物）。
        ctx: 渲染上下文。
        completed: 本块是否已定型（流式期间最后一个活动块为 False）。
        flip_offset: 本块之前已出现的 think 块数量（消息级序号起点）。
    """
    btype = block.get("type")
    kind, key = block_key(block, ctx, completed)

    if btype == "context_activity":
        from .context_activity import render_activity

        return BlockRender(kind=kind, key=key, html=render_activity(block.get("event")), home=_reasoning_home(ctx))

    if btype == "reasoning":
        html = _render_reasoning_block(block, ctx, completed, flip_offset)
        if html and flip_offset:
            key = f"{key}@{flip_offset}"
        return BlockRender(kind=kind, key=key, html=html, home=_reasoning_home(ctx), think_count=int(bool(html)))

    if btype == "tool_result":
        html = _render_tool_block(block, ctx)
        return BlockRender(kind=kind, key=key, html=html, home=_tool_home(block, ctx))

    if btype == "tool_streaming":
        from ..card_render_core import _render_tool_streaming_block

        html = _render_tool_streaming_block(
            tool_call_id=str(block.get("tool_call_id", "") or ""),
            tool_name=str(block.get("name", "") or ""),
            preview=str(block.get("preview", "") or ""),
            char_count=int(block.get("char_count", 0) or 0),
            completed=bool(block.get("completed", False)),
            add_lines=int(block.get("add_lines", 0) or 0),
            del_lines=int(block.get("del_lines", 0) or 0),
        )
        return BlockRender(kind=kind, key=key, html=html, home=_tool_home(block, ctx))

    if btype in ("image_url", "input_image", "image"):
        html = _render_image_block(block, ctx)
        return BlockRender(kind=kind, key=key, html=html, home=HOME_CONTENT)

    if btype == "custom":
        html = _render_custom_block(block)
        return BlockRender(kind=kind, key=key, html=html, home=HOME_CONTENT)

    # text 与未知类型
    text = str(block.get("text", "") or "")
    if not text:
        return BlockRender(kind=kind, key=key, html="", home=HOME_CONTENT)
    html, count = _render_text_block(text, ctx, completed, flip_offset)
    if count and flip_offset:
        key = f"{key}@{flip_offset}"
    return BlockRender(kind=kind, key=key, html=html, home=HOME_CONTENT, think_count=count)


# 长纯段落活动块的拆分门槛：低于此长度整块渲染只要 1~2ms，拆了反而增加
# 节点数与 patch 数量。
_SPLIT_MIN_CHARS = 1500
# 前缀只作增量扫描索引。超过任一上限仍按原规则渲染余下全文。
_PREFIX_MAX_CHARS = 256 * 1024
_PREFIX_MAX_KEYS = 4096
# 相邻同类块级元素必须合并后再渲染：``- a\n\n- b`` 整串渲染是同一个 loose
# list（还是一个 <ul>），拆成两段各自渲染会变成两个 <ul>（间距翻倍、有序编号
# 重置）。只在相邻且同类时合并，其余按段独立渲染与整串等价。
_MERGEABLE_KINDS = ("list", "quote")
_LIST_LINE_RE = re.compile(r"^[ \t]{0,3}(?:[-*+]|\d{1,9}[.)])[ \t]", re.MULTILINE)
_QUOTE_LINE_RE = re.compile(r"^[ \t]{0,3}>", re.MULTILINE)


def _block_kind(seg: str) -> str:
    """段首块级元素类别（仅用于判断相邻段是否必须合并）。"""
    if _LIST_LINE_RE.search(seg):
        return "list"
    if _QUOTE_LINE_RE.search(seg):
        return "quote"
    return ""


def _locate_segments(text: str, segs: Sequence[str], cursor: int = 0) -> List[tuple[int, int]]:
    """把切出的段映射回原文区间（顺序扫描，O(n)）。

    起点必须来自游标而不是全文 ``find``：段内容可能重复（长回答里常见同句
    成段），回查会命中文中另一处同文段 → key 与 DOM 位置错位，实测出现过
    同一段落被渲染两次。
    """
    spans: List[tuple[int, int]] = []
    for seg in segs:
        if text.startswith(seg, cursor):
            start = cursor
        else:
            start = text.find(seg, cursor)
            if start < 0:
                start = cursor
        spans.append((start, start + len(seg)))
        cursor = start + len(seg)
    return spans


def _merge_adjacent_spans(text: str, spans: Sequence[tuple[int, int]]) -> List[tuple[int, int]]:
    """合并相邻同类（列表 / 引用）段区间，保住单个 <ul>/<ol>/<blockquote>。

    合并后取原文连续切片，不用 ``\\n\\n`` 重新拼接：段间可能是多个空行，
    拼接产物不再是原文子串，后续回查必然错位。
    """
    out: List[tuple[int, int]] = []
    prev_kind = ""
    for start, end in spans:
        kind = _block_kind(text[start:end])
        if out and kind and kind == prev_kind and kind in _MERGEABLE_KINDS:
            out[-1] = (out[-1][0], end)
        else:
            out.append((start, end))
        prev_kind = kind
    return out


_CHART_FENCE_LANG_RE = re.compile(r"^[ \t]*(?:`{3,}|~{3,})[ \t]*([\w+.-]+)", re.MULTILINE)


# 拆段安全判据用固定白名单，不查插件注册表：注册表在插件未加载/卸载后为空，
# 同一段文本会时而拆时而整块，行为不可预测。非行内白名单标签（<ask> / <mood> /
# <svg> / <div> 等）一律视为依赖整段上下文，退回整块渲染。
_TAG_NAME_RE = re.compile(r"</?([a-zA-Z][a-zA-Z0-9_-]{0,15})")
_INLINE_SAFE_TAGS = frozenset(
    {
        "br",
        "sub",
        "sup",
        "span",
        "u",
        "b",
        "i",
        "em",
        "strong",
        "code",
        "kbd",
        "mark",
        "small",
        "del",
        "ins",
        "a",
    }
)


def _has_block_level_tag(text: str) -> bool:
    """文本是否含行内白名单以外的标签（插件 tag / inline SVG / 裸 HTML 块）。"""
    for match in _TAG_NAME_RE.finditer(text):
        if match.group(1).lower() not in _INLINE_SAFE_TAGS:
            return True
    return False


def _has_render_fence(text: str) -> bool:
    """文本是否含渲染型 fence（图表/卡片）。

    这类 fence 的产物依赖围栏闭合与整串上下文（骨架占位、vault key、插件
    render_func）；拆段后同一围栏可能被拆到两个块里各渲染一次，实测会丢掉
    围栏标记（图表回退成生肉文本）。
    """
    if "```" not in text and "~~~" not in text:
        return False
    checked = set()
    for match in _CHART_FENCE_LANG_RE.finditer(text):
        lang = match.group(1)
        if lang in checked:
            continue
        if _is_render_fence_lang(lang):
            return True
        checked.add(lang)
    return False


def _safe_to_split(text: str) -> bool:
    """长文本能否按空行安全拆段。

    fence / 协议标签的配对由 ``_extract_closed_segments`` 保证（未闭合的留在
    尾部）；列表与引用跨空行拆碎的风险由 ``_merge_adjacent_spans`` 处理。

    插件注册 tag（``<ask>`` / ``<mood>`` 等）与 inline SVG 例外：它们的注入
    依赖整段上下文（同串多 tag 合并、SVG 整块保护），拆段后每个段各自注入
    一次 → 用户可见内容重复（真实语料实测过）。这类长文本退回整块渲染。
    """
    if len(text) < _SPLIT_MIN_CHARS:
        return False
    if _has_render_fence(text):
        return False
    if _has_block_level_tag(text):
        return False
    return True


def _split_protocol_text(
    text: str,
    ctx: RenderCtx,
    flip_offset: int,
    cache=None,
    previous: Sequence[BlockRender] = (),
    first: int = 0,
) -> List[BlockRender]:
    """把活动 text 块拆成「稳定段 + 活动尾」。

    不这么做的代价：该块只能整块渲染，key 含全文指纹 → 每个 chunk 批次
    ``patchBlocks(base=0, delete=1)`` 删掉整块重建，上方早已输出完的正文跟着
    重排/重绘（用户可见「消息已经输出到下面，上面的内容还在刷新」）。

    拆分口径复用 ``_extract_closed_segments``（只按空行切、fence/协议配对
    校验），已闭合段各自成稳定块；剩余尾部（可能含未闭合协议）单独成块，
    key 随内容变、只替换这一个尾部节点。上方段在后续批次 identity 不变。

    两条触发路径共用本函数：
    - 含 think/tool 协议标签（协议泄漏与整块重建两重风险）；
    - 长纯段落文本（见 ``_safe_to_split``）：不拆则每批把已定型前缀重跑一遍
      markdown 全量解析，实测 96k 文本末批 128ms、2400 批累计 61s（O(n²)）。

    Returns:
        拆分后的 BlockRender 列表；无闭合段时返回空列表（调用方退回整块）。
    """
    initial_offset = flip_offset
    base = 0
    out: List[BlockRender] = []
    prefix = cache.prefix if isinstance(cache, BlockCache) else None
    tags = tuple(_registered_tag_names_safe()) if "<" in text else ()
    if (
        isinstance(cache, BlockCache)
        and prefix is not None
        and prefix.compact == ctx.compact
        and prefix.offset == flip_offset
        and prefix.tags == tags
        and text.startswith(prefix.text)
    ):
        out = cache.resume(prefix, previous, first)
        if out:
            base = len(prefix.text)
            flip_offset = prefix.next_offset

    if not out and prefix is not None and isinstance(cache, BlockCache):
        cache.clear_prefix()
    stable_len, segs = _extract_closed_segments(text, start=base)
    if not stable_len:
        return []
    spans = _merge_adjacent_spans(text, _locate_segments(text, segs, base))
    # 列表与引用还有可能合并到下一段，保留上次安全切点。只缓存有限长度的原文。
    remember = (
        isinstance(cache, BlockCache)
        and bool(spans)
        and stable_len <= _PREFIX_MAX_CHARS
        and len(out) + len(spans) <= _PREFIX_MAX_KEYS
        and spans[-1][1] + 2 == stable_len
        and _block_kind(segs[-1]) not in _MERGEABLE_KINDS
    )
    keys: list[str] = []
    for start, end in spans:
        seg = text[start:end]
        # 段内容可能重复（同类句子成段），key 必须带绝对起点：
        # 同内容不同位置是不同 DOM 节点，key 相同会让 diff 的前后缀匹配错位、
        # data-block-key 重复 → 后续 patch 定位到错误的节点。
        key = fingerprint("text-seg", start, seg, ctx.compact)
        # flip 序号不同时产物不同（data-flip-key），缓存必须带上 offset
        cache_key = f"{key}@{flip_offset}" if flip_offset and "<think>" in seg else key
        if remember:
            keys.append(cache_key)
        cached = cache.get(cache_key) if cache is not None else None
        if cached is not None:
            item = cached
        else:
            html, count = _render_text_block(seg, ctx, True, flip_offset)
            item = BlockRender(
                kind=KIND_TEXT,
                key=cache_key if count else key,
                html=html,
                home=HOME_CONTENT,
                think_count=count,
            )
            if cache is not None:
                cache.put(cache_key, item)
        out.append(item)
        flip_offset += item.think_count
    if keys and isinstance(cache, BlockCache):
        prior_keys = prefix.keys if base and prefix is not None else ()
        cache.prefix = SegmentPrefix(
            text[:stable_len], ctx.compact, tags, initial_offset, prior_keys + tuple(keys), flip_offset
        )
    tail = text[stable_len:]
    if tail:
        html, count = _render_text_block(tail, ctx, False, flip_offset)
        # 原文相同时，工具结束会移除接收提示，前置思考块变动会改变折叠编号。
        key = fingerprint("text-tail", tail, ctx.compact, ctx.tool_signature if "<tool>" in tail else "")
        out.append(
            BlockRender(
                kind=KIND_TEXT,
                key=f"{key}@{flip_offset}" if count and flip_offset else key,
                html=html,
                home=HOME_CONTENT,
                think_count=count,
            )
        )
    return out


def render_blocks(
    blocks: Sequence[Dict[str, Any]],
    ctx: RenderCtx,
    active_index: int | None = None,
    cache=None,
    live_index: int | None = None,
    live_html: str = "",
    previous: Sequence[BlockRender] = (),
) -> List[BlockRender]:
    """把一条消息的 block 列表渲染为 BlockRender 列表。

    Args:
        blocks: 标准内容块列表。
        ctx: 渲染上下文。
        active_index: 仍在流式增长的块下标（None = 全部定型）。该块的 key 会
            带上 ``completed=False``，且文本块跳过协议标签的「已完成」判定。
        cache: 可选的 ``BlockCache``。传入后已定型块直接命中，不再重算 ——
            流式期间每批只渲染一个活动块，其余零成本。**缓存必须按 viewer 独享**
            （compact / lazy_body / 主题等 ctx 差异会让 key 相同而产物不同时，
            只有同 ctx 的缓存才是安全的，key 已含 compact）。
        live_index: 流式纯文本尾态的活动块下标。命中时该块不跑 markdown，
            直接产出固定 key（``live_key``）的 ``BlockRender``，html 只用
            ``live_html``（首帧 / 重置时的全量纯文本）。identity 与内容无关 →
            后续 diff 不会重传它，DOM 由调用方的增量通道维护。
        live_html: 活动块首帧的纯文本 HTML。
    """
    split = False
    out: List[BlockRender] = []
    flip_offset = 0
    for idx, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        if live_index is not None and idx == live_index:
            # 流式活动块（text / reasoning）统一走纯文本尾态：key 与内容无关，
            # 后续 diff 不会重传它，DOM 由调用方的 live 增量通道维护。
            # reasoning 归工具区（简洁模式）保持思考卡的位置语义。
            if block.get("type") == "reasoning":
                out.append(
                    BlockRender(kind=KIND_REASONING, key=live_key(idx), html=live_html, home=_reasoning_home(ctx))
                )
            else:
                out.append(BlockRender(kind=KIND_TEXT, key=live_key(idx), html=live_html, home=HOME_CONTENT))
            continue
        completed = not (ctx.streaming and active_index == idx)
        # 含 think/tool 协议标签的活动块不能进纯文本尾态（会泄漏协议源码），
        # 但整块渲染会让上方已定型正文每批重建。先按闭合段拆成稳定块，
        # 未闭合尾部单独一块（key 随内容变，只替换尾部节点）。
        # 长纯段落同理：不拆则每批重跑全量 markdown（实测 96k 文本末批 128ms）。
        if not completed and not ctx.inline_groups and block.get("type") == "text":
            active_text = str(block.get("text") or "")
            if _text_has_protocol_tag(active_text) or _safe_to_split(active_text):
                pieces = _split_protocol_text(active_text, ctx, flip_offset, cache, previous, len(out))
                if pieces:
                    split = True
                    out.extend(pieces)
                    flip_offset += sum(p.think_count for p in pieces)
                    continue
        kind, key = block_key(block, ctx, completed)
        # 已挂载的块仍在上一批快照中，即使其 HTML 已从 LRU 淘汰也可以直接复用。
        if completed and idx < len(previous):
            prior = previous[idx]
            expected = f"{key}@{flip_offset}" if prior.think_count and flip_offset else key
            if prior.kind == kind and prior.key == expected:
                out.append(prior)
                flip_offset += prior.think_count
                continue
        # 同一调用的参数预览只会被下一版或正式结果取代。复用缓存位置，DOM 仍按内容指纹更新。
        call_id = block.get("tool_call_id") if kind == KIND_TOOL else None
        cache_key = f"call:{call_id}" if call_id else key
        if flip_offset and (
            kind == KIND_REASONING or (kind == KIND_TEXT and "<think>" in str(block.get("text") or ""))
        ):
            cache_key = f"{key}@{flip_offset}"
        cached = cache.get(cache_key, expected_key=key if call_id else None) if cache is not None else None
        if cached is not None:
            item = cached
        else:
            item = render_block(block, ctx, completed, flip_offset)
            if cache is not None and completed:
                # 只缓存已定型块：活动块每批都变，缓存它只会挤掉真正稳定的条目
                cache.put(cache_key, item)
        flip_offset += item.think_count
        out.append(item)
    if not split and isinstance(cache, BlockCache) and cache.prefix is not None:
        cache.clear_prefix()
    return out
