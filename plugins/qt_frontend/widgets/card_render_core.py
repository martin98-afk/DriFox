# -*- coding: utf-8 -*-
"""消息卡片渲染管线（自 message_card.py 拆出，纯搬移）。

markdown → HTML、think/tool 块注入、代码高亮、sanitize、vendor 脚本管理
等模块级渲染基础设施；MessageCard 与 card_viewers 共用。
"""

import base64
import concurrent.futures
import hashlib
import os
import random
import re
import sys
import threading
from collections import OrderedDict
from functools import lru_cache
from html import escape, unescape
from typing import TYPE_CHECKING, Any, List, Optional

import orjson as json
from loguru import logger
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import TextLexer, get_lexer_by_name
from PyQt5.QtCore import QThreadPool, QUrl

from ..utils.appearance import get_font_family_css
from ..utils.design_tokens import Animations, BorderRadius, scale_font_size, scale_icon_size
from ..utils.render_cache import render_cache
from .card_markdown import new_card_markdown

if TYPE_CHECKING:
    from .render.web_skeleton import WebSkeleton

# 正文 HTML 的圆角变量串：与 design_tokens.BorderRadius 同源，
# 保证 Web 侧（消息正文）与 Qt 侧（控件）使用同一套圆角节奏。
_BORDER_RADIUS_CSS_VARS = BorderRadius.CSS_VARS


# 懒渲染占位 QSS（welcome / assistant 两条路径共用，T35 去重）：
# [PERF L1] 惰性化：原模块级 f-string 在 import 期求值，级联触发 scale_font_size /
# get_font_family_css → design_tokens → config.Settings → 主题校验器 → theme_manager
# 全量解析 70 个主题 YAML（cProfile 1.036s，无 profile 口径 350-400ms），
# 占 import main_widget 的一半——启动关键路径为一条 placeholder 颜色字符串
# 付出整个主题系统冷加载。改首次调用时求值并缓存（首帧渲染期，时机后移、
# 功能不变）。
@lru_cache(maxsize=1)
def _placeholder_qss() -> str:
    return f"color: #888888; font-size: {scale_font_size(14)}px; padding: 8px; {get_font_family_css()}"

# resize 占位幽灵框 QSS（两处共用）
_RESIZE_GHOST_QSS = """
                QFrame {
                    background: rgba(255,255,255,0.035);
                    border: 1px dashed rgba(255,255,255,0.08);
                    border-radius: 12px;
                }
                """

# 纯 Qt 块级渲染器（灰度功能，默认关闭）——**延迟导入**。
# [PERF] markdown_block_viewer 顶层会导入 pygments/qrc 资源并定义 30+ 个渲染
# 控件类，累计导入耗时约 340ms（其中模块自身顶层代码约 100ms）。而灰度开关
# qt_message_renderer 默认关闭，启动时无条件导入纯属启动开销 —— 首屏时间
# 是最贵的时间。改为首次真正需要渲染时才导入；开启灰度的实例可在启动后
# 由 main.py 的 _deferred_startup 预热，避免首张卡片渲染时抖动。
_MarkdownBlockViewerCls = None


def _get_markdown_block_viewer_cls():
    """返回 MarkdownBlockViewer 类（首次调用时导入并缓存）。"""
    global _MarkdownBlockViewerCls
    if _MarkdownBlockViewerCls is None:
        from .markdown_block_viewer import MarkdownBlockViewer

        _MarkdownBlockViewerCls = MarkdownBlockViewer
    return _MarkdownBlockViewerCls


def prewarm_markdown_block_viewer() -> None:
    """预热块级渲染器（供开启灰度的实例在启动后调用）。"""
    try:
        _get_markdown_block_viewer_cls()
    except Exception:
        pass


# Qt 的「无限制」尺寸常量（QWIDGETSIZE_MAX），message_card 内多处高度钳制共用
_QWIDGETSIZE_MAX = 16777215


def _qt_renderer_enabled() -> bool:
    """灰度开关：assistant 卡片正文用纯 Qt 块级渲染器替代 QWebEngineView。

    配置项 Settings.qt_message_renderer（默认 False）+ 环境变量 DRIFOX_QT_RENDERER
    （"1" 强制开）双通道；welcome 卡不参与灰度（JS 交互复杂）。
    """
    import os

    if os.environ.get("DRIFOX_QT_RENDERER") == "1":
        return True
    try:
        from ..dependencies import base_settings

        return bool(base_settings().qt_message_renderer.value)
    except Exception:
        return False


from .render_helpers import (
    _format_natural_preview,
    _get_tool_cn_name,
    _get_tool_icon,
    _get_tool_icon_html,
    _reg_metadata_flag,
    _render_inline_tool,
    _tool_font_css,
    _tool_title_css_var,
    get_tool_qrc_prefix,
    render_tool_block,
)

# ======== Markdown 实例 ========
_md_instance = None
ACTION_COLOR_MAP = {
    "ask": "#FF6347",
}

# ======== B3: 渲染线程池（md.convert 等纯计算移出主线程） ========
# 线程池 worker 只做纯 CPU 渲染（sanitize→inject→md.convert→wrap→resolve），
# 不触碰任何 Qt 对象；结果通过 Future 回调 + QTimer.singleShot(0) 回主线程应用。
# 独立 2 worker：与 _SHARED_TOOL_POOL（工具执行）隔离，避免互相饿死。
_RENDER_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=2,
    thread_name_prefix="md_render",
)
# 线程局部：每线程私有 Markdown 实例 + formatter。
# 不得用全局 _md_instance / _FORMATTER_CACHE / set_pygments_style 跨线程
# （Markdown.reset() 与 HtmlFormatter 均非线程安全）。
_render_tls = threading.local()

# ======== 预编译的正则表达式（提升到模块级别，避免重复编译）=======
_CODE_BLOCK_PATTERN = re.compile(r"```(\w*)\n(.*?)```", re.DOTALL)
_CODE_BLOCK_WITH_LANG_PATTERN = re.compile(r"<pre><code(?:\s+class=\"([^\"]*)\")?>(.*?)</code></pre>", re.DOTALL)
# 仅保留 jump/create/generate/view/session 的旧 markdown 链接兼容。
_CONTEXT_LINK_PATTERN = re.compile(r"\[([^\]]+)\]\((jump|create|generate|view|session)(?:\|([^)]*))?\)")
# 旧消息中的 <ask> 推荐不再展示，保留代码与协议块里的字面示例。
# 内容段两条硬约束（防误匹配吞正文，详见 _is_ask_content_valid）：
#   1. 禁止再出现 <ask>（防嵌套标签把两段之间的正文一起吃掉）
#   2. 长度封顶 _ASK_MAX_CONTENT_LEN（追问是一句话，跨段落的超长"内容"必是误匹配）
_ASK_MAX_CONTENT_LEN = 120
_ASK_CONTENT_BODY = rf"(?:(?!<ask>).){{0,{_ASK_MAX_CONTENT_LEN}}}?"
_ASK_STRIP_PATTERN = re.compile(
    rf"(?:^[ \t]*[-*+][ \t]+)?[ \t]*<ask>({_ASK_CONTENT_BODY})</ask>[ \t]*", re.MULTILINE | re.DOTALL
)
# 保护协议块中的标签示例与插件正文，动态标签由 _ask_proto_block_pattern 补充。
_ASK_STATIC_PROTO_TAGS = ("hook", "system-reminder", "plan", "mood")
_ASK_INDENTED_CODE_PATTERN = re.compile(r"^(?: {4,}|\t)[^\n]*$", re.MULTILINE)
# 流式片段可能尚未闭合围栏，保护到文本末尾。
_ASK_FENCE_PATTERN = re.compile(r"^ {0,3}(```|~~~)[^\n]*\n.*?(?:^ {0,3}\1|\Z)", re.MULTILINE | re.DOTALL)
_ASK_INLINE_CODE_PATTERN = re.compile(r"`[^`\n]{1,80}`")
# 协议块正则缓存：(标签名元组, 编译结果)。注册 tag 随插件热重载变化，元组变了才重编译。
_ASK_PROTO_CACHE = None
_CODE_BLOCK_FINAL_PATTERN = re.compile(r"```")
# 预编译常用正则
_CODE_BLOCK_REMOVE_PATTERN = re.compile(r"```[\s\S]*?```", re.DOTALL)
_MULTIPLE_SPACES_PATTERN = re.compile(r" +")
_PRE_CONTENT_PATTERN = re.compile(r"<pre[^>]*>(.*?)</pre>", re.DOTALL)
_TOOL_NAME_PATTERN = re.compile(r"^name:\s*(.+?)\s*$", re.MULTILINE)
# 未闭合 `<tool>` 是否真的是协议块：真实块由 content_to_markdown 生成，恒以
# `name:` 行起首；模型正文里的字面 `<tool>` 后面接普通句子。判据只认首个非空行。
_TOOL_PROTOCOL_HEAD_RE = re.compile(r"\n*name:\s*\S")
_TOOL_SUCCESS_PATTERN = re.compile(r"^success:\s*(.+?)\s*$", re.MULTILINE)
_TOOL_ID_PATTERN = re.compile(r"^tool_call_id:\s*(.+?)\s*$", re.MULTILINE)
# 只匹配实际字段名，避免日志内容中的“状态: running”等屏蔽结果
_TOOL_FIELD = r"(?:success|tool_call_id|diff|echarts):"
_NEXT_FIELD_PATTERN = re.compile(r"\n" + _TOOL_FIELD)
_TOOL_FIELD_PATTERN = re.compile(_TOOL_FIELD + r"\s*")

# ===== Pygments lexer/formatter 缓存（避免每个代码块每周期重建） =====
_LEXER_CACHE: dict = {}
# 防御上限：语言种类有限（<64），超限整体清空防膨胀
_LEXER_CACHE_MAX = 64
_TEXT_LEXER = TextLexer()
# formatter 含动态字号，缓存当前字号对应的实例
_FORMATTER_CACHE: dict = {"font_size": None, "formatter": None}
# Pygments 主题 CSS 缓存：style 名 → 样式块（只随主题变，与字号无关）
_PYGMENTS_CSS_CACHE: dict = {}
# 代码块高亮 CSS 的作用域根。HTML 结构是 .code-content > pre > span.k，
# 生成时带上 pre 才能同时命中 pre 自身（前景/背景）与内部 span。
_PYGMENTS_CSS_SCOPE = ".code-content pre"

# ===== 性能缓存：图标前缀和字号（避免每块代码都查主题和计算字号） =====
# ⚠️ 默认值按「深色」写（`qrc:/icons` 是白图标）；浅色主题下必须由
# `_update_icon_prefix()` 换成 `qrc:/icons_light`，**且只能经 `current_icon_prefix()`
# 读**——见其 docstring 的导入陷阱。
_ICON_PREFIX_CACHE: str = "qrc:/icons"

@lru_cache(maxsize=1)
def _code_font_size() -> int:
    """代码块字号（用户字号档位缩放，基线 13）。

    [PERF L1] 惰性化：原模块级 ``_CODE_FONT_SIZE = scale_font_size(13)`` 在
    import 期触发 config.Settings 装配 → 主题校验 → 70 主题 YAML 全量解析
    （cProfile 0.918s）。改首次调用求值；字号/主题切换链经
    ``_refresh_code_font_size()`` 失效后新值立即生效（语义等价原 global 重绑定）。
    """
    return scale_font_size(13)


def _refresh_code_font_size() -> None:
    """字号/主题切换后失效代码字号缓存并立即重算（切换后新值立即可读）。"""
    _code_font_size.cache_clear()
    _code_font_size()


def _update_icon_prefix():
    """主题切换时更新图标前缀缓存（单一来源 get_tool_qrc_prefix）"""
    global _ICON_PREFIX_CACHE
    _ICON_PREFIX_CACHE = get_tool_qrc_prefix()


def current_icon_prefix() -> str:
    """实时读取当前主题的图标前缀（唯一正确读法）。

    ⚠️ **禁止**在别的模块 `from ... import _ICON_PREFIX_CACHE`：模块级变量会被
    ``_update_icon_prefix()`` 用 `global` **重新绑定**，`from ... import` 拿到的是
    导入那一刻的旧值，且**永远不再更新**。

    真实事故（2026-10-11 用户报「代码块右上角两个按钮在浅色模式下也是白色的」）：
    ``card_viewers`` 顶部按值导入了 ``_ICON_PREFIX_CACHE``，线程池渲染快照
    （`_collect_render_snapshot`）用它当 `icon_prefix` → 无论主题怎么切，走异步
    渲染路径的卡片，代码块工具栏始终带 `qrc:/icons/导入.svg`、`qrc:/icons/复制.svg`
    （**白色**），在浅色卡片上就是两个看不见的白按钮；主线程渲染路径走的是本模块
    的函数默认值（实时读全局）所以正常 —— 两条路径产物不一致，正好解释了
    「同一份代码，有的卡片图标正常、有的发白」。

    顺带：本模块的默认值写死深色，浅色主题冷启动若首次渲染就走异步路径，也会白发；
    故快照侧会先调一次 `_update_icon_prefix()`。
    """
    return _ICON_PREFIX_CACHE


# HTML 实体解码函数（str.maketrans 只能做单字符→单字符，无法解码 &quot; 等多字符实体）
_unescape_html = unescape  # 别名，保持语义清晰


# 只预热内置语言。Pygments 首次构造会在类上编译正则，同一语言的别名共用一把初始化锁。
_LEXER_GUARDS: dict[str, threading.Lock] = {}
for _aliases in (
    "python py python3 py3",
    "javascript js",
    "typescript ts",
    "json",
    "bash sh shell zsh",
    "rust rs",
    "go golang",
    "cpp c++",
    "c",
    "csharp c# cs",
    "java",
    "sql",
    "powershell pwsh ps1",
    "css",
    "yaml",
    "php",
    "ruby rb",
):
    _LEXER_GUARDS.update(dict.fromkeys(_aliases.split(), threading.Lock()))
_lexer_warmup: concurrent.futures.Future | None = None
_lexer_warmup_guard: threading.Lock | None = None


def prewarm_history_lexer(text: str) -> None:
    """懒渲染前只看正文开头的第一个代码围栏。线程池只接收语言名，不持有消息或卡片。"""
    start = text.find("```", 0, 2048)
    if start < 0:
        return
    end = text.find("\n", start + 3, start + 24)
    if end < 0:
        return
    prewarm_lexer(text[start + 3 : end].strip())


def prewarm_lexer(language: str) -> concurrent.futures.Future | None:
    """历史和流式共用一个预热任务。只交给后台已知的内置语言。"""
    global _lexer_warmup, _lexer_warmup_guard
    language = language.lower()
    guard = _LEXER_GUARDS.get(language)
    if guard is None or language in _LEXER_CACHE:
        return None
    if _lexer_warmup is not None and not _lexer_warmup.done():
        # 只有同一语言（含别名）才需要等这次初始化，其他会话不能跟着延迟。
        return _lexer_warmup if guard is _lexer_warmup_guard else None
    # 首次 submit 可能在切换会话的主线程里等 Python 工作线程启动。
    # 预热只借空闲的 Qt 线程，繁忙时不排队，也不占用 Markdown 正文渲染池。
    pending = concurrent.futures.Future()

    def warm():
        try:
            pending.set_result(_get_lexer_cached(language))
        except Exception as exc:
            pending.set_exception(exc)

    try:
        pool = QThreadPool.globalInstance()
        if pool is not None and pool.tryStart(warm):
            _lexer_warmup_guard = guard
            _lexer_warmup = pending
            return pending
    except RuntimeError:
        pass  # 退出中，正式绘制仍能按需构造。
    return None


def _get_lexer_cached(lang: str):
    """缓存命中直接返回。尚未开始的预热任务不阻塞当前绘制。"""
    if not lang:
        return _TEXT_LEXER
    lang = lang.lower()
    if (lexer := _LEXER_CACHE.get(lang)) is not None:
        return lexer
    guard = _LEXER_GUARDS.get(lang)
    if guard is None:
        return _load_lexer(lang)
    with guard:
        return _load_lexer(lang)


def _load_lexer(lang: str):
    lex = _LEXER_CACHE.get(lang)
    if lex is None:
        try:
            lex = get_lexer_by_name(lang, stripall=False)
        except Exception:
            lex = _TEXT_LEXER
        if len(_LEXER_CACHE) >= _LEXER_CACHE_MAX:
            _LEXER_CACHE.clear()  # 防御膨胀：语言种类有限，整体清空代价可忽略
        _LEXER_CACHE[lang] = lex
    return lex


# Pygments 高亮风格切换（深色→dracula，浅色→friendly）
_current_pygments_style = "dracula"


def set_pygments_style(style_name: str):
    """设置 Pygments 高亮风格并清除缓存"""
    global _current_pygments_style
    if style_name != _current_pygments_style:
        _current_pygments_style = style_name
        _FORMATTER_CACHE["font_size"] = None  # 强制重建


def _get_formatter_cached():
    """HtmlFormatter 单例，字号或风格变化时重建

    **noclasses=False**（2026-10-30 主题切换重构）：高亮色改由 class + 主题 CSS
    决定，不再内联进 span 的 style。此前 noclasses=True 把颜色固化在 HTML 里，
    主题一变整份 HTML 就过期，只能逐卡重跑 markdown + Pygments（单卡 40~120ms）。
    改为 class 化后同一份 HTML 在深浅主题间通用，切主题只需替换一段 CSS。

    pre 上仍保留 inline 的字体/背景，但**不写 color**：前景色交给
    ``get_pygments_css()`` 生成的作用域规则，随主题切换（inline 会盖住 CSS）。
    """
    fs = scale_font_size(13)
    style = _current_pygments_style
    cache_key = (fs, style)
    if _FORMATTER_CACHE.get("cache_key") != cache_key:
        _FORMATTER_CACHE["cache_key"] = cache_key
        _FORMATTER_CACHE["font_size"] = fs
        _FORMATTER_CACHE["formatter"] = HtmlFormatter(
            style=style,
            linenos=False,
            noclasses=False,
            cssclass="code-block",
            prestyles=f"margin:0; padding:0; background:transparent; font-family: Consolas, monospace; font-size:{fs}px;",
        )
    return _FORMATTER_CACHE["formatter"]


# [R6] 块粒度高亮产物缓存：formalize / v1 重渲会对已闭合代码块整块重新 highlight
# （实测 60KB 文档 pygments 高亮 84.8ms，占整帧 92%，formalize 单次 95~110ms）。
# highlight 是纯函数（内容 + lang + formatter 决定产物），缓存 key 含 formatter
# 实例：主线程全局 _get_formatter_cached（由 style+font_size 重建）与 worker 线程
# 局部 formatter（B3）各自实例稳定，实例变即 key 变，不会旧产物假命中。
# 流式活动块内容每批增长 → key 每批变属预期 miss（活动块走尾部 4000 降级路径）；
# 收益集中在已闭合块 = formalize / v1 重渲场景，二次起直接命中。
# 高亮产物可达源码的 10~15 倍，按输入和产物的实际大小共同淘汰。
@render_cache(maxsize=128, max_bytes=4 * 1024 * 1024)
def _highlight_block_cached(code_text: str, lang: str, formatter) -> str:
    """单代码块高亮并提取 <pre> 内部 HTML（产物完整非截断）。

    供 _wrap_code_blocks_with_copy_button_web 的 replacer 调用；异常直接上抛，
    由调用侧 try/except 兜底（不缓存失败结果）。
    """
    # 流式语言名还没收全时，Markdown 补齐围栏只产生一个换行。此时没有可
    # 着色的内容，按残缺语言名查找会同步触发 Pygments 的外部插件扫描。
    lexer = _TEXT_LEXER if code_text == "\n" else _get_lexer_cached(lang)
    highlighted = highlight(code_text, lexer, formatter)
    pre_match = _PRE_CONTENT_PATTERN.search(highlighted)
    if pre_match:
        return pre_match.group(1)
    return escape(code_text)


def _keep_token_rules(css: str, scope: str) -> list[str]:
    """从 Pygments 输出里只挑 token 规则（``<scope> .k`` 一类）

    Pygments 的 ``get_style_defs`` 除 token 规则外还会输出三条会坏事的裸规则：
    ``pre { line-height: 125% }``（影响全部 pre）、``<scope> { background/color }``
    （会把代码块/diff 行的底色盖掉）、``td.linenos``/``span.linenos``（本项目不用行号列）。
    只保留 token 级规则，主题色就只作用于高亮字词，不碰容器。
    """
    keep: list[str] = []
    prefix = scope + " "
    for line in css.splitlines():
        s = line.strip()
        if not s or "{" not in s:
            continue
        selector = s.split("{", 1)[0].strip()
        if not selector.startswith(prefix):
            continue
        keep.append(s)
    return keep


def _readable_token_colors(css: str, style: str) -> str:
    """只校正内置配色的低对比度前景。每种配色生成时处理一次，同色令牌共享结果。"""
    from PyQt5.QtGui import QColor

    from ..utils.design_tokens import _contrast_ratio

    if style not in ("friendly", "dracula"):
        return css
    light = style == "friendly"
    # 代码区会透出卡片底色。用稍深的浅底、稍亮的深底为常见主题留余量。
    background = QColor("#eff1f5" if light else "#282a36")

    @lru_cache(maxsize=64)
    def readable(ink: str) -> str:
        color = QColor(ink)
        if _contrast_ratio(color, background) >= 4.5:
            return ink
        for _ in range(12):
            color = color.darker(110) if light else color.lighter(110)
            if _contrast_ratio(color, background) >= 4.5:
                break
        return color.name()

    # 不改 background-color、边框或字体样式。
    return re.sub(r"(?<=\scolor: )(#[0-9a-fA-F]{3,6})\b", lambda m: readable(m[1]), css)


def get_pygments_css(style_name: str | None = None) -> str:
    """生成当前（或指定）Pygments 风格的 CSS 规则块

    由骨架注入到 ``<style id="hl-css">``，主题切换时整段替换，因此代码块颜色
    跟随主题而 HTML 产物保持不变。

    覆盖两个作用域：通用代码块（``.code-content pre``）与工具块行内 diff
    （``.line-code``）。两者都是 Pygments token，同一套风格。

    Args:
        style_name: Pygments 风格名；None=当前风格（深色 dracula / 浅色 friendly）
    """
    style = style_name or _current_pygments_style
    cached = _PYGMENTS_CSS_CACHE.get(style)
    if cached is None:
        try:
            formatter = HtmlFormatter(style=style)
            rules = _keep_token_rules(formatter.get_style_defs(_PYGMENTS_CSS_SCOPE), _PYGMENTS_CSS_SCOPE)
            rules += _keep_token_rules(formatter.get_style_defs(".line-code"), ".line-code")
            css = _readable_token_colors("\n".join(rules), style)
        except Exception as e:  # 风格名拼错 → 降级为空块（代码块退化为无色，不崩）
            logger.warning(f"[pygments] 生成主题 CSS 失败 style={style}: {e}")
            css = ""
        cached = css
        _PYGMENTS_CSS_CACHE[style] = cached
    return cached


# ======== 滚动行为常量 ========
AUTO_SCROLL_THRESHOLD = 80  # "接近底部"判定阈值(px)：仅真接近底部才恢复自动跟随；过大会把用户阅读位置反复拉回底部

# ======== 结束态卡片高度过渡（默认开，出问题可一键关）========
# 背景：流式结束时卡片高度会从"坞态限高"收敛到自然高度（常是数百 px 的突变），
# 原来 _update_height 对大 delta 直接 snap（noContainerAnimation），外层滚动区
# 跟着瞬移 —— 页面内的位移已被 FLIP 补间，唯独 Qt 侧这一跳没动画。
# 这里在"结束态窗口"内改用既有的 _height_anim 做缓动（时长走全局 token，
# 与 JS 侧 FLIP 的 220ms 完全一致，Qt 侧与页内补间同拍收尾）。
# 关闭方式：环境变量 DRIFOX_FINISH_HEIGHT_ANIM=0，或运行时
# set_finish_height_anim_enabled(False)。
FINISH_HEIGHT_ANIM_ENABLED = os.environ.get("DRIFOX_FINISH_HEIGHT_ANIM", "1") != "0"
FINISH_HEIGHT_ANIM_MS = Animations.ENTER_MS  # 与 JS 侧 FLIP 时长 220ms 对齐
FINISH_HEIGHT_ANIM_MIN_DELTA = 16  # 小于该变化不值得动画（避免噪声抖动；16≈一行正文，60px 会放过结束态的行级收敛）
FINISH_HEIGHT_ANIM_WINDOW_S = 2.0  # 结束态窗口：只覆盖结束后的高度收敛
FINISH_HEIGHT_ANIM_MAX_USES = 2  # 窗口内最多缓动几次（归位+重排、随后折叠）

# ======== 结束态坞态折叠：上报节流 / 终渲染串行 / 高度快跟随 ========
# 现象：流式结束时工具区「瞬收」、卡片底部先冒空白再慢慢收回。
# 成因三件：
#   ① 折叠过渡与终渲染同帧派发，终渲染的渲染进程长任务（长内容实测
#      0.7~2.1s）把 200ms 的 max-height 过渡连同高度上报一起压住，任务结束
#      时过渡按时间戳直接跳到终值（无过程），上报才发出；
#   ② 那一刻内容已短了工具区高度，卡片高度还是旧值 → 底部露空白；
#   ③ Qt 侧 FINISH 态追踪 factor 0.178@50ms（τ≈255ms）追 264px 要 ~1s。
# 对策：过渡期间按 TOOL_SECTION_REPORT_MS 节流上报中间高度（与 Qt 追踪同拍），
# 终渲染延后到 DOCK_COLLAPSE_SETTLE_MS 之后派发，折叠后
# DOCK_COLLAPSE_TRACK_WINDOW_S 内用流式口径 factor 快跟随。
TOOL_SECTION_REPORT_MS = 50
DOCK_COLLAPSE_SETTLE_MS = 280  # 200ms 过渡 + 260ms 兜底上报 + 余量
DOCK_COLLAPSE_TRACK_WINDOW_S = 0.5

# ======== 流式期高度追踪（默认开，出问题可一键关）========
# 背景：流式期间卡片高度是「台阶式落地」——上报延迟（打字机节流 + Python 侧
# 防抖）之后一次性 setFixedHeight 到目标值。文字是连续出来的，卡片高度却每
# ~160ms 蹦一格：观感是"文字先顶到卡片边缘、憋一下、再整块蹦高"。
# 实现：流式激活时开一个固定节拍的追踪 tick（STREAM_HEIGHT_TICK_MS），每拍朝
# 最新目标值按比例逼近（STREAM_HEIGHT_TRACK_FACTOR）。相比一次性 QVariantAnimation
# 补间：目标值可随时更新（天然 retarget）、无 stop/start 抖动、追踪永不打断。
# 关闭方式：环境变量 DRIFOX_STREAM_HEIGHT_ANIM=0，或运行时
# set_stream_height_anim_enabled(False)。
STREAM_HEIGHT_ANIM_ENABLED = os.environ.get("DRIFOX_STREAM_HEIGHT_ANIM", "1") != "0"
# 追踪节拍（ms）。[T28/P0-2] 曾统一为 40ms（与 JS 上报、message_card 防抖
# 同拍，消除互质漂移）。[T34] 40 → 16（≈单帧）：流式正文由打字机按 rAF
# 每 ~17ms 揭示一次，容器高度却按 40ms 一格逼近 —— 文字连续长、容器跳格，
# 底部一行反复「顶到边缘 → 憋住 → 蹦一下」。16ms 让容器与 rAF 同频，二者
# 视觉上同步生长。
# [P1 步骤4] 16 → 33（30Hz）：16ms tick 每拍 setFixedHeight → Chromium 跨进程
# resize → ResizeObserver 回传 → 下一拍再 set 的回环频率减半；TRACK_FACTOR
# 同步 0.45→0.70、boost cap 0.85 保持收敛时间不变，防抖独立常量
# STREAM_HEIGHT_DEBOUNCE_MS 保持 16ms。
# [R4-A] 33 → 50（20Hz）：#14 实测单次跨进程 resize 往返 p50=2.18ms（DOM 800
# 节点负载），33ms tick = 30.3 次/s = 66ms/s 主线程同步等待，是流式卡顿主因。
# 降到 50ms 后 20 次/s = 44ms/s（主线程占用 -34%），回环频率同步下降。
# TRACK_FACTOR 0.70 → 0.84、boost cap 0.85 → 0.90 配套：拍数减少 1/1.5，按
# (1-f_new) = (1-f_old)^k（k = 50/33）反解，保持「收敛到 ±EPSILON」的**时间**
# 基本不变（实测大台阶 132ms → 150ms，+14% 可接受）。
# 回退：环境变量 DRIFOX_STREAM_HEIGHT_TICK_MS / _TRACK_FACTOR / _TRACK_MAX_FACTOR /
# _TRACK_BOOST / _FINISH_FACTOR 五个都可单独回退旧值（见各常量定义处的 env 读取），
# 组合回退才算完整回到 R4-A 之前的行为。
STREAM_HEIGHT_TICK_MS = int(os.environ.get("DRIFOX_STREAM_HEIGHT_TICK_MS", "50"))
# 流式高度上报防抖（ms）：目标值进入追踪的合并窗口。tick 降频后防抖仍保持
# 单帧 16ms，只降追踪拍频率、不增加上报滞后。
STREAM_HEIGHT_DEBOUNCE_MS = 16
# 每拍逼近比例：剩余差值的 84%。[R4-A] 0.70 → 0.84：tick 33→50 降频后单拍
# 间隔 ×1.5、拍数减少 1/1.5，按 (1-f_new)=(1-f_old)^k 反解提速，保持收敛
# 时间不变；过小（<0.3）会明显滞后，过大（>0.92）趋近 snap 失去连续生长感。
# 回退：DRIFOX_STREAM_HEIGHT_TRACK_FACTOR=0.70
STREAM_HEIGHT_TRACK_FACTOR = float(os.environ.get("DRIFOX_STREAM_HEIGHT_TRACK_FACTOR", "0.84"))
# 自适应提速：|diff| 超过 FAR_PX 的拍次 factor 加 BOOST（上限 MAX_FACTOR），
# 大台阶（代码块/表格整块落地）更快跟上，消除"文字顶边憋一拍再蹦高"；
# 小台阶维持基线（流式 0.84 / 结束态 0.178）防噪声抖动。
# [R4-A] cap 0.85 → 0.90：基线已提到 0.84，cap 需同步上移才留得出自适应空间
# （否则 cap=0.85 时 boost 只多 0.01，自适应等于失效）。
# [#20-M1] 0.06 → 0.20：FINISH 态 baseline 已从 0.12 提到 0.178，boost 需同步
# 加大才能让 FINISH 的大台阶也配套（0.178+0.20=0.378 ≈ 配套目标 0.379）。
# 对流式态无害：0.84+0.20=1.04 被 cap 0.90 挡住，仍等于 0.90。
# 回退：DRIFOX_STREAM_HEIGHT_TRACK_BOOST=0.15
STREAM_HEIGHT_TRACK_FAR_PX = 80
STREAM_HEIGHT_TRACK_BOOST = float(os.environ.get("DRIFOX_STREAM_HEIGHT_TRACK_BOOST", "0.20"))
# [R4-A/#20-M1] boost cap：与流式基线 0.84 配套（boost 把流式顶到 cap）。
# 回退：DRIFOX_STREAM_HEIGHT_TRACK_MAX_FACTOR=0.85
STREAM_HEIGHT_TRACK_MAX_FACTOR = float(os.environ.get("DRIFOX_STREAM_HEIGHT_TRACK_MAX_FACTOR", "0.90"))
# 落定阈值（px）：剩余差小于它直接对齐并停 tick，避免无限趋近。
STREAM_HEIGHT_TRACK_EPSILON = 2
# 小于该变化量直接 snap：流式尾巴上的小噪声不值得起追踪（避免常开 tick 空转）
# [T34] 8 → 2：流式期实测高度变化幅度 p50=4 / max=14 —— 也就是说**大部分**
# 变化都落在 8px 阈值之下被直接 snap 成硬跳，追踪只在偶发大台阶才生效，
# 「容器台阶式蹦高」的体感正来源于此。降到 EPSILON(=2) 后凡超过落定阈值
# 的变化一律走追踪；tick 本身在收敛后即停（EPSILON 内对齐并停拍），
# 不存在「常开空转」问题（那是 MIN_DELTA 存在的历史原因，已被 epsilon
# 停拍机制覆盖）。
STREAM_HEIGHT_ANIM_MIN_DELTA = 2
# 落后续隙（px）：目标比当前 viewer 高出这么多时**直接对齐**，不再走插值追踪。
# 背景（用户可见）：大量正文流式输出时，JS 上报本身已是 80ms 级台阶，追踪再
# 用 50ms/84% 逼近 → 卡片高度持续落后内容 1~2 拍（约 20~40px）。落后期间正文
# 底部顶在 viewer 视口边缘（被裁）或被裁后突然蹦出 = 「与气泡高度不同步 / 局部
# 空白」的体感来源。跨过一行的余隙就直接 snap，把「落后窗口」从 ~150ms 压到
# 一拍；小步增长（< 该值）仍走追踪，保持连续生长的观感。
STREAM_HEIGHT_SNAP_GAP_PX = 32
# 结束态（FINISH 窗口）追踪的逼近比例：比流式更缓——结束态的高度变化
# 与页面内 CSS 过渡（200ms）/ FLIP（220ms）同量级，追踪太快会"Qt 侧先到、
# 页面还在动"的两段感，即丝绸尾音。[T34] 0.28 → 0.12：按 τ 不变重算
# （原 0.28@40ms → τ≈121ms；16ms 拍 f'=1-0.72^(16/40)≈0.12）。
# [R4-A/#20-M1] 0.12 → 0.178：tick 33→50 后若不配套，FINISH 态收敛劣化
# 61~69%（#19 实测：200px 1056→1700ms、600px 1155→1950ms）。按同一套配套
# 公式 f_new = 1-(1-f_old)^k（k = 50/33 = 1.515）反解得 0.176，取 0.178。
# τ 口径校验：0.12@33ms → τ=258ms；0.178@50ms → τ=255ms，基本不变。
# 五档 diff 验算（15/80/200/600/2000）劣化拉到 −1%~+4%，见
# tests/widgets/test_stream_height_track_throttle.py。
FINISH_HEIGHT_TRACK_FACTOR = float(os.environ.get("DRIFOX_STREAM_HEIGHT_FINISH_FACTOR", "0.178"))


def set_stream_height_anim_enabled(enabled: bool) -> None:
    """运行时开关流式期高度追踪（灰度/回滚用）。"""
    global STREAM_HEIGHT_ANIM_ENABLED
    STREAM_HEIGHT_ANIM_ENABLED = bool(enabled)


# ─── 差量收尾（流式结束不再整页重渲染）────────────────────────────────
# 现状：finish_streaming 强制全量 → `container.innerHTML = newHtml` 整页替换，
# 稳定区（流式期间已差量渲染好的段落）被一起销毁重建 → 结束瞬间整体重排闪一下，
# 工具区坞态归位也跟着跳。差量收尾改为：稳定区 DOM 不动，只把剩余段差量上去 +
# 流式思考块就地定稿（按 data-flip-key 位置键配对替换）。
# [T35] 默认**打开**（验证见 tests/debug/finalize_probe.py）：
#   ① 稳定区 DOM 保留率 100%（纯段落 / 未闭合代码块 / think 块 / 混合）；
#   ② 五个场景的最终 DOM 文本与全量终渲染**字节级一致** —— 此前不一致的
#      根因是 _render_inline_tail 缺代码块包装，已修（见 _TAIL_CODE_WRAP_MAX_CHARS）。
# 收益：结束这一拍不再整页 innerHTML 替换，稳定段落不被销毁重建 →
# 消除每轮回答结束必然发生一次的整页重排闪烁。
# 回滚：环境变量 DRIFOX_INCREMENTAL_FINALIZE=0，无需改代码。
INCREMENTAL_FINALIZE_ENABLED = os.getenv("DRIFOX_INCREMENTAL_FINALIZE", "1") != "0"


# 结束态耗时打点（默认关）：环境变量 DRIFOX_FINISH_TIMING=1 打开，
# 用于在真机定位"结束这一拍"到底卡在 render / json.dumps / 哪一段。
FINISH_TIMING_ENABLED = os.environ.get("DRIFOX_FINISH_TIMING", "0") == "1"


def set_finish_height_anim_enabled(enabled: bool) -> None:
    """运行时开关结束态高度动画（灰度/回滚用）。"""
    global FINISH_HEIGHT_ANIM_ENABLED
    FINISH_HEIGHT_ANIM_ENABLED = bool(enabled)


# 编辑类工具/子智能体/提问类工具：无论简洁模式与否，这些工具的结果始终展示在正文中
# 子智能体和提问工具（subagent_para/question）涉及 AI 与用户的直接交互，
# 留在正文中比收到工具区更符合直觉，体验更连贯。
# 集合由 registry 派生（注册时显式声明 keep_in_content=True，不硬编码工具名）：
#   write/edit/multi_edit + subagent_para + question 等
def _edit_tools() -> frozenset:
    """编辑/子智能体/提问类工具集合（registry 派生，数据源统一）"""
    try:
        from ..dependencies import tools_registry

        return tools_registry().keep_in_content_tools()
    except Exception:
        return frozenset()


# =============================

# 欢迎页留出一行短问候，项目与操作提示由空态控件显示。
WELCOME_GREETINGS = [
    "你好，今天想聊点什么？",
    "今天想从哪里开始？",
    "有什么我可以帮你的？",
    "今天一起做点什么？",
]

# ── [X1] Qt 通道（MarkdownBlockViewer）四级渲染派发间隔 ──
# 与 card_viewers.py CodeWebViewer 的类常量同值互指（_SOFT_BOUNDARY_MERGE_MS
# 与自适应三档），Qt 侧走模块级常量；两侧数值需同步维护。
SOFT_BOUNDARY_MERGE_MS = 100
ADAPTIVE_FAST_MS = 150
ADAPTIVE_SLOW_MS = 500
ADAPTIVE_SAFETY_MS = 300


def get_markdown_instance():
    global _md_instance
    if _md_instance is None:
        _md_instance = new_card_markdown()
    return _md_instance


def _unwrap_code_blocks_with_context_links(md_text: str) -> str:
    if "](" not in md_text or "```" not in md_text:
        return md_text

    def replacer(match):
        lang_part = match.group(1) or ""
        code_content = match.group(2)
        # 只解开旧版操作链接。普通 Markdown 示例里的图片、视频仍是代码。
        if lang_part != "python" and _CONTEXT_LINK_PATTERN.search(code_content):
            return code_content
        return match.group(0)

    return _CODE_BLOCK_PATTERN.sub(replacer, md_text)


def _strip_code_blocks(text: str) -> str:
    """
    移除 markdown 代码块标记和代码内容。
    思考框内不需要代码编辑框，直接显示纯文本。
    """
    # 匹配完整的代码块，包括内容
    text = _CODE_BLOCK_REMOVE_PATTERN.sub("", text)
    # 移除剩余的反引号
    text = text.replace("`", "")
    # 将换行符替换为空格，让内容自然填充，避免多余空行
    text = text.replace("\r\n", " ").replace("\n", " ")
    # 合并多余空格
    text = _MULTIPLE_SPACES_PATTERN.sub(" ", text)
    return text.strip()


# ======== 流式图表骨架 ========
# 半截 ```echarts / ```mermaid fence 期间的占位。原先残缺内容会被包成真正的
# .echarts-container，JS 侧 JSON.parse / mermaid.parse 必然失败，只剩一个 400px
# 空洞（用户视角"图表区空一块"，且上一版视觉残留会闪）。骨架与真图等高
# （CSS min-height 300px），fence 闭合切真图时零布局跳动。
# class `chart-streaming` 供 JS `_chartReady` 识别：永不入 vault、永不 init。
_CHART_SKELETON_HTML = (
    '<div class="chart-skeleton chart-streaming">'
    '<div class="chart-skeleton__bars"><i></i><i></i><i></i><i></i><i></i></div>'
    '<div class="chart-skeleton__label">图表生成中…</div>'
    "</div>"
)

# ===== ```html fence 净化 =====
# 可视化协议（plugins/system-skills/skills/visualization）会产出 ```html 围栏的
# UI 效果稿 / 指标卡。此前分发器没有 html 分支 → 落到兜底被当源码高亮，
# 用户看到的是一堆 HTML 文本而不是渲染结果。
#
# 但直接内联 HTML = 任意 HTML 注入：卡片页面是 file:// 源且开了本地文件
# 访问，未净化的 <script> 能读本地磁盘。净化策略：
#   保留：普通标签、class/id/data-*、内联 style、<style> 样式表
#   移除：script / iframe / object / embed / applet / form / base / link / meta、
#         所有 on* 事件属性、javascript: 等危险协议、<style> 里的 @import
# 需要交互能力的场景走插件 fence 渲染器 + __drifoxBridge（受权限声明约束），
# 不走裸 html fence。
_HTML_STRIP_PAIR_PATTERN = re.compile(
    r"<\s*(script|iframe|object|embed|applet|form)\b[^>]*>.*?<\s*/\s*\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_HTML_STRIP_VOID_PATTERN = re.compile(
    r"<\s*(script|iframe|object|embed|applet|form|base|link|meta|portal)\b[^>]*>",
    re.IGNORECASE,
)
_HTML_EVENT_ATTR_PATTERN = re.compile(
    r"\son[a-z][a-z0-9_-]*\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)",
    re.IGNORECASE,
)
_HTML_JS_PROTO_PATTERN = re.compile(r"(javascript|vbscript|livescript|mocha)\s*:", re.IGNORECASE)
_HTML_DATA_HTML_PATTERN = re.compile(r"data\s*:\s*text/html", re.IGNORECASE)
_HTML_CSS_IMPORT_PATTERN = re.compile(r"@import\b[^;]*;?", re.IGNORECASE)
# 只有"真正的 HTML"才渲染：以标准 HTML 元素 / DOCTYPE / 注释开头。
# 反例：模型在 ```html 围栏里写 DriFox 协议片段（<tool>...</tool>、<think>...</think>），
# 这是协议文本而不是 UI 稿 —— 若当真实 DOM 内联，标签会被浏览器当未知元素吞掉，
# 内部字段（工具参数 JSON 等）裸露成结构化正文。回归用例见
# tests/widgets/test_message_card_diff_tail_loss.py。此类内容降级普通代码块。
_HTML_WIDGET_HEAD_PATTERN = re.compile(
    r"^\s*(?:<!doctype\b|<!--"
    r"|<(?:html|head|body|div|span|section|article|aside|header|footer|nav|main"
    r"|p|h[1-6]|ul|ol|li|table|thead|tbody|tr|td|th|figure|figcaption|dl|dt|dd"
    r"|svg|style|pre|blockquote|strong|em|a|img|button|label|details|summary|canvas)\b)",
    re.IGNORECASE,
)

# ```svg 围栏可前置 <style>/注释（visualization skill 的 svg-guide 规范要求），
# 剥掉这些前导块后仍须以 <svg 元素开头，且含闭合标签，才算完整 SVG 结构。
# 教学片段（仅提到 <svg> 字样）与流式半截（缺 </svg>）都不该被误吞。
_SVG_LEADING_STRIP_PATTERN = re.compile(
    r"^(?:\s|<!--[\s\S]*?-->|<style\b[^>]*>[\s\S]*?</style\s*>)*",
    re.IGNORECASE,
)
_SVG_CLOSE_PATTERN = re.compile(r"</svg\s*>", re.IGNORECASE)


def _sanitize_widget_html(raw_html: str, max_len: int = 200_000) -> str:
    """净化 ```html fence 内容，产出可直接内联的静态 HTML 片段。

    Args:
        raw_html: fence 原始内容（已解 HTML 实体）
        max_len: 长度上限，超限直接判空（调用方降级为普通代码块）

    Returns:
        净化后的 HTML 片段；空串表示超限或净化后无实质内容。
    """
    if not raw_html or len(raw_html) > max_len:
        return ""
    html = raw_html
    html = _HTML_STRIP_PAIR_PATTERN.sub("", html)
    html = _HTML_STRIP_VOID_PATTERN.sub("", html)
    html = _HTML_EVENT_ATTR_PATTERN.sub("", html)
    html = _HTML_JS_PROTO_PATTERN.sub("#", html)
    html = _HTML_DATA_HTML_PATTERN.sub("#", html)
    html = _HTML_CSS_IMPORT_PATTERN.sub("", html)
    html = html.strip()
    # 净化后只剩空标签骨架（内容全是可执行物）→ 判空，由调用方降级
    text_only = re.sub(r"<[^>]+>", "", html).strip()
    if not text_only and not re.search(r"<(img|svg|canvas|hr|br)\b", html, re.IGNORECASE):
        return ""
    return html


def _get_plugin_fence_renderer(lang: str):
    """查插件 fence 渲染器注册表；未注册 / 插件系统未就绪返回 None。

    在 B3 渲染线程池里调用：`UIPluginRegistry` 是进程级单例，只读的 dict.get
    在 GIL 下是原子操作，无需额外加锁。任何异常都吞掉并返回 None —— 消息渲染
    永远不能被插件拖垮（插件出错降级为普通代码块）。
    """
    if not lang:
        return None
    try:
        from ..ui_plugin_registry import UIPluginRegistry

        return UIPluginRegistry.get_instance().get_fence_renderer(lang)
    except Exception:
        return None


def _render_plugin_fence(info, code_content_raw: str) -> str:
    """调用插件 render_func 渲染 fence。

    Returns:
        渲染后的 HTML 片段（带 data-fence-renderer / data-plugin-name 标记）；
        插件抛错或返回空时返回空串 → 调用方继续走内置链/降级代码块。
    """
    try:
        code = _unescape_html(code_content_raw)
    except Exception:
        code = code_content_raw
    # P2-1：fence render 入口同口径 watchdog（超时 degrade → 连续熔断停用）
    try:
        from ..utils import ui_callback_watchdog

        html = ui_callback_watchdog.timed_ui_callback(
            info.plugin_name,
            f"fence:{info.lang}",
            info.render_func,
            code,
            {"lang": info.lang, "plugin_name": info.plugin_name},
        )
    except Exception:
        return ""
    if not isinstance(html, str) or not html.strip():
        return ""
    return (
        f'<div class="plugin-fence" data-fence-renderer="{info.lang}" '
        f'data-plugin-name="{info.plugin_name}">{html}</div>'
    )


def _plugin_fence_placeholder(info, code_content_raw: str) -> str:
    """流式半截 fence 的占位：插件自定义优先，否则用宿主通用图表骨架。

    插件的 streaming_placeholder 可以是 str，也可以是 callable(半截源码) -> str。
    """
    ph = getattr(info, "streaming_placeholder", None)
    try:
        if callable(ph):
            out = ph(code_content_raw)
            return out if isinstance(out, str) and out.strip() else _CHART_SKELETON_HTML
        if isinstance(ph, str) and ph.strip():
            return ph
    except Exception:
        pass
    return _CHART_SKELETON_HTML


def _chart_failure(message: str, source: str) -> str:
    # 已识别为图表的围栏不再落入普通代码路径；源码仍可通过复制按钮取回。
    raw = _unescape_html(source)
    payload = base64.b64encode(raw.encode('utf-8')).decode('ascii')
    return (f'<div class="chart-failure" role="note"><span>{escape(message)}</span>'
            f'<button type="button" class="code-btn" data-action="copy" data-copy="{payload}" '
            'aria-label="复制图表源码" data-tooltip="复制图表源码"><span class="ci ci-copy"></span></button></div>')


def _render_render_fence(lang: str, code_content_raw: str) -> Optional[str]:
    """渲染型 fence → 图表/卡片容器 HTML；非渲染型返回 None。

    None 的语义是「交给调用方的普通代码块处理」（高亮 + 复制按钮），不是失败。

    分发只此一份：``_wrap_code_blocks_with_copy_button_web``（常规路径）与
    ``_promote_render_fences_html``（超长 tail 降级路径）共用。两处各写一份会
    漂移，漂移后果是同一份 echarts 围栏一条路径出容器、另一条出代码块
    （用户可见「图表回退成代码」）。
    """
    # ===== 流式中的半截图表：骨架占位 =====
    # _sanitize_incomplete_markdown 把末尾未闭合的图表 fence 改标为
    # <lang>-streaming。这里必须在此之前拦截：残缺 JSON 若照常包成
    # .echarts-container，其 b64 每轮随内容增长而变化 → vault key 每轮都不同，
    # 节点被反复塞进 vault 迅速膨胀（多图白屏的次因）。骨架不入 vault、不 init。
    lang = lang.lower()
    if lang.endswith('-incomplete') and _is_render_fence_lang(lang[:-11]):
        return _chart_failure('内容未显示：输出结束时，渲染块尚未闭合。', code_content_raw)
    if lang in ("echarts-streaming", "mermaid-streaming", "html-streaming", "widget-streaming", "svg-streaming"):
        return _CHART_SKELETON_HTML
    # 插件注册的 fence 在流式期同样降级为占位：半截源码交给 render_func
    # 必然产出残缺节点，且内容每轮变化会让产物反复变更、高度抖动。
    if lang.endswith("-streaming"):
        _streaming_info = _get_plugin_fence_renderer(lang[: -len("-streaming")])
        if _streaming_info is not None:
            return _plugin_fence_placeholder(_streaming_info, code_content_raw)

    # ===== 插件 fence 渲染器（架构档）：先查注册表 =====
    # 命中 → 插件路径（产物带 data-fence-renderer 标记，供后续按需注入
    #        插件 assets）；未命中 → 走下方内置硬编码链。
    # 注册表禁止注册与内置同名的 lang，故不会影响 echarts/mermaid 行为。
    _fence_info = _get_plugin_fence_renderer(lang)
    if _fence_info is not None:
        _plugin_html = _render_plugin_fence(_fence_info, code_content_raw)
        if _plugin_html:
            return _plugin_html

    # ===== ECharts 代码块：渲染为交互式图表 =====
    if lang == "echarts":
        try:
            # 解码 HTML 实体（&quot; → " 等），确保 JSON 可解析
            json_text = _unescape_html(code_content_raw)
            if not isinstance(json.loads(json_text), dict):
                return _chart_failure('图表未显示：配置必须是 JSON 对象。', code_content_raw)
            # base64 编码防止 HTML 属性转义问题
            b64_json = base64.b64encode(json_text.encode("utf-8")).decode("ascii")
            chart_id = "echart-" + hashlib.sha1(json_text.encode("utf-8")).hexdigest()[:12]
            return f'''
                <div id="{chart_id}" class="echarts-container" data-echarts-json="{b64_json}" style="width: 100%; height: 400px; margin: 12px 0; border-radius: 10px; overflow: hidden;"></div>
                '''
        except (ValueError, TypeError, RecursionError):
            return _chart_failure('图表未显示：配置不是有效的 JSON。', code_content_raw)

    # ===== Mermaid 代码块：渲染为矢量图表 =====
    # 这里只产出占位容器，真正的 vendor（polyfill + mermaid 10.9.1）
    # 由 JS 侧首次遇到 .mermaid-block 时才动态加载，避免所有卡片都背上 3.3MB。
    if lang == "mermaid":
        try:
            mmd_text = _unescape_html(code_content_raw)
            if mmd_text.strip():
                b64_mmd = base64.b64encode(mmd_text.encode("utf-8")).decode("ascii")
                mmd_id = "mmd-" + hashlib.sha1(mmd_text.encode("utf-8")).hexdigest()[:12]
                return (
                    f'<div id="{mmd_id}" class="mermaid-block" '
                    f'data-mermaid-src="{b64_mmd}" style="margin: 12px 0;"></div>'
                )
        except Exception:
            pass
        return _chart_failure('流程图未显示：图表描述为空或无法读取。', code_content_raw)

    # ===== SVG 代码块：透传 raw HTML，浏览器直渲 =====
    # 协议上 SVG 应内联正文（visualization skill），但模型习惯性输出 ```svg 围栏，
    # 且 svg-guide 要求在 <svg> 前放一段标准 <style>。这里兜底：剥掉前导
    # style/注释/空白后以 <svg 开头且含闭合标签时按 raw HTML 透传，与正文内联
    # <svg>（markdown safe=False）走同一条渲染路径。教学片段与流式半截保持
    # 普通代码块渲染，避免误吞或撕碎后续 DOM。
    if lang == "svg":
        svg_html = _unescape_html(code_content_raw)
        head = _SVG_LEADING_STRIP_PATTERN.sub("", svg_html, count=1)
        if head.lstrip().lower().startswith("<svg") and _SVG_CLOSE_PATTERN.search(head):
            return svg_html
        return None

    # ===== HTML 代码块：净化后内联（UI 效果稿 / 指标卡）=====
    # 与 svg 同层：内容不以 "<" 开头（教学代码、配置片段等）保持普通代码块，
    # 避免把讲 HTML 语法的示例代码误吞成真实 DOM。
    if lang == "html":
        try:
            raw_widget = _unescape_html(code_content_raw)
        except Exception:
            raw_widget = code_content_raw
        if _HTML_WIDGET_HEAD_PATTERN.match(raw_widget):
            widget_html = _sanitize_widget_html(raw_widget)
            # 净化后为空（内容全是脚本 / 超长 / 无实质内容）→ 降级普通代码块，
            # 不留空洞容器
            if widget_html:
                return (
                    f'<div class="html-widget" data-fence-renderer="html" '
                    f'data-html-key="{hashlib.sha256(widget_html.encode()).hexdigest()}" '
                    f'style="margin: 12px 0;">{widget_html}</div>'
                )
        return None

    # ===== 可交互 widget 围栏：沙箱 iframe + 白名单桥 =====
    # 与 ```html 的分工：html 走 _sanitize_widget_html（脚本被剥离、纯静态），
    # widget 保留脚本并放进沙箱 iframe。内容**不**内联进主文档，只以 base64
    # 存在 data 属性里，由 JS 侧装配 —— 主文档开了 file:// 互访，脚本内联
    # 等于任意本地文件读取 + 外传，必须隔离。桥权限与插件 fence 同款。
    if lang == "widget":
        try:
            raw_widget = _unescape_html(code_content_raw)
        except Exception:
            raw_widget = code_content_raw
        if _HTML_WIDGET_HEAD_PATTERN.match(raw_widget) and len(raw_widget) <= 200_000:
            b64_widget = base64.b64encode(raw_widget.encode("utf-8")).decode("ascii")
            widget_id = "wgt-" + hashlib.sha1(raw_widget.encode("utf-8")).hexdigest()[:12]
            return (
                f'<div id="{widget_id}" class="drifox-widget" data-fence-renderer="widget" '
                f'data-widget-src="{b64_widget}" style="margin: 12px 0;"></div>'
            )
        return None

    return None


def _promote_render_fences_html(html: str) -> str:
    """只把渲染型 fence 代码块升成容器，普通代码块原样保留。

    背景：``_render_inline_tail`` 对超长 tail 跳过整页代码块包装（避免 pygments
    全量高亮的成本），但渲染型 fence 一并跳过就会把已闭合的 echarts / mermaid
    降级成 ``<pre><code>`` 代码块（用户可见「图表回退成代码」），未闭合的图表
    fence 更是直接裸露半截 JSON。此处只对渲染型 lang 做转换，成本与图表数量
    成正比，不触碰普通代码块（高亮口径与现状一致）。
    """

    def _sub(match):
        lang = (match.group(1) or "").replace("language-", "").strip()
        if not lang:
            return match.group(0)
        rendered = _render_render_fence(lang, match.group(2) or "")
        return rendered if rendered is not None else match.group(0)

    return _CODE_BLOCK_WITH_LANG_PATTERN.sub(_sub, html)


# 列表标签扫描：属性里可能带引号包裹的 '>'，逐个字符吃属性避免截断。
_LIST_TAG_RE = re.compile(r"<(/?)(ol|ul|li)((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>", re.IGNORECASE)
_OL_TAG_RE = re.compile(r"<ol\b", re.IGNORECASE)

def number_ordered_lists(html: str) -> str:
    """给有序列表的直接子项补 ``data-n``，供 CSS 画序号。

    Servo 0.8 的列表 marker 不递增：``<ol>`` 三项实测全显示「0.」，嵌套层
    也从 0 开始（``counter()`` 同样不支持）。原生 marker 在应用层无法修好，
    改为 ``list-style:none`` + ``::before{content:attr(data-n)}``，编号在这里
    生成。``<ul>`` 不受影响；``<li value>`` 按 HTML 语义重置后续编号。
    """
    if not _OL_TAG_RE.search(html):
        return html
    pieces: list[str] = []
    position = 0
    stack: list[list] = []  # [tag, 当前序号]
    for match in _LIST_TAG_RE.finditer(html):
        pieces.append(html[position:match.start()])
        closing, tag, attrs = match.group(1), match.group(2).lower(), match.group(3)
        if closing:
            if tag in ("ol", "ul") and stack:
                stack.pop()
            pieces.append(match.group(0))
        elif tag in ("ol", "ul"):
            stack.append([tag, 0])
            pieces.append(match.group(0))
        elif tag == "li" and stack and stack[-1][0] == "ol":
            explicit = re.search(r"\bvalue\s*=\s*[\"']?(\d+)", attrs, re.IGNORECASE)
            item = stack[-1]
            item[1] = int(explicit.group(1)) if explicit else item[1] + 1
            pieces.append(f'<li data-n="{item[1]}"{attrs}>')
        else:
            pieces.append(match.group(0))
        position = match.end()
    pieces.append(html[position:])
    return "".join(pieces)

# ======== 核心逻辑：保留你的原始代码块样式 ========
def _wrap_code_blocks_with_copy_button_web(
    html: str,
    icon_prefix: str | None = None,
    font_size: int | None = None,
    formatter: object = None,
) -> str:
    """包裹代码块为带复制按钮的容器。

    Args:
        html: markdown 渲染后的 HTML
        icon_prefix: 已废弃占位参数（保留签名兼容线程池快照）；图标已改 CSS mask，
                  不再写主题相关的 qrc 前缀进 HTML
        font_size: 代码字号（None=用全局代码字号缓存，主线程默认）
        formatter: Pygments formatter（None=用全局缓存 formatter，主线程默认；
                   B3 线程池 worker 必须传入线程局部 formatter，避免跨线程共享）
    """
    _font_size = font_size if font_size is not None else _code_font_size()

    def replacer(match):
        lang = (match.group(1) or "").replace("language-", "").strip()
        code_content_raw = match.group(2) or ""

        # 渲染型 fence（图表 / 卡片 / 插件）统一分发：与 _render_inline_tail
        # 的超长降级路径共用 _render_render_fence 一份实现，避免两处漂移
        # （漂移后果：同一份 echarts 围栏一条路径出容器、另一条出代码块）。
        _rendered = _render_render_fence(lang, code_content_raw)
        if _rendered is not None:
            return _rendered

        # --- 普通代码块处理 ---
        try:
            copy_text = _unescape_html(code_content_raw)
        except Exception:
            copy_text = code_content_raw

        b64_copy = base64.b64encode(copy_text.encode("utf-8")).decode("ascii")

        lines = copy_text.splitlines() or [""]
        line_count = len(lines)

        # 高亮代码（获取 <pre> 内部 HTML）
        # [R6] 单块级规模降级：超长代码块（> _TAIL_CODE_WRAP_MAX_CHARS，与尾部
        # 路径同口径）跳过 pygments 改 escape 纯文本——200 行 ≈ 5.7ms，数千行块
        # 单次即数十 ms 且逐轮重复。容器/行号/复制按钮保留，仅失高亮色，内容完整。
        try:
            if len(copy_text) > _TAIL_CODE_WRAP_MAX_CHARS:
                inner_code_html = escape(copy_text)
            else:
                _fmt = formatter if formatter is not None else _get_formatter_cached()
                inner_code_html = _highlight_block_cached(copy_text, lang, _fmt)
        except Exception:
            inner_code_html = escape(copy_text)

        # 生成行号（纯文本，每行一个数字）
        line_numbers_text = "\n".join(str(i + 1) for i in range(line_count))

        # 多代码块历史共用骨架样式，避免每段重复传输和解析整份工具栏 CSS。
        label = escape(lang) if lang else "Plain Text"
        label_class = "dfx-code-lang" if lang else "dfx-code-plain"
        return (
            f'<div class="dfx-code" style="font-size:{_font_size}px">'
            f'<div class="dfx-code-bar" data-copy="{b64_copy}"><span class="{label_class}">{label}</span>'
            f'<button type="button" class="code-btn ci-save" data-action="save_file" data-lang="{escape(lang)}" '
            'data-tooltip="保存本地文件" aria-label="保存本地文件"></button>'
            '<button type="button" class="code-btn ci-copy" data-action="copy" '
            'data-tooltip="复制代码" aria-label="复制代码"></button></div>'
            f'<div class="code-container"><div class="line-numbers">{line_numbers_text}</div>'
            f'<div class="code-content"><pre>{inner_code_html}</pre></div></div></div>'
        )

    return _CODE_BLOCK_WITH_LANG_PATTERN.sub(replacer, html)


# 表格分隔行：`|---|---|` / `| :--- | :---: |` / `---|---`（GFM 允许单横线，Python-Markdown
# 的 tables 扩展接受 set('|:- ') 内的字符）。
def _looks_like_table_separator(line: str) -> bool:
    """判定一行是否是 markdown 表格的分隔行。"""
    stripped = line.strip()
    if "-" not in stripped or "|" not in stripped:
        return False
    if not set(stripped) <= set("|:- \t"):
        return False
    return len(stripped.strip("|").split("|")) >= 2


# Python-Markdown 要求闭栏与开栏的字符及长度相同，且闭栏后只有空白。
_FENCE_MARKER_RE = re.compile(r"`{3,}|~{3,}")


# 分隔行必有前置表头。先按换行定位候选，避免为含管道符和选项的长脚本拆行。
_TABLE_DIVIDER_LINE = re.compile(r"\n[^\S\n]*+[|:-][|:\t -]*+[^\S\n]*+(?=\n|\Z)")


def _normalize_table_blocks(md_text: str) -> str:
    """给缺失空行的 markdown 表格补前后空行。

    模型经常写成「段落文字下一行直接跟表格」，中间不给空行。Python-Markdown
    的 tables 扩展只在**独立块**上生效（BlockProcessor.test 拿到的 block 必须
    以表格头行开头），GFM 规范同样要求表格不能打断段落（只有 1-6 类 HTML 块
    例外）。结果是整张表格退化成一行行带 `|` 的普通文本加 `<br>`，用户看到的
    就是「表格渲染不出来」。

    规则（保守，只填空行不删内容）：
    - 行 i 含 `|` 且行 i+1 是分隔行 → 认定 i 起是表格；若 i 前面紧贴非空行，
      插一个空行把表格从段落里切出来
    - 表格体逐行吞掉后续含 `|` 的行，遇到第一行不含 `|` 的 → 在其前插空行，
      避免正文被吞成表格行（`| 1 | 2 |` 后面直接跟「在途：#33」时，
      后者会被 tables 扩展当成缺列的行）
    - ``` / ~~~ 围栏内原样不动

    幂等：已经有空行的输入不产生任何改动。
    """
    if "|" not in md_text or "-" not in md_text:
        return md_text
    if len(md_text) >= 4096 and not _TABLE_DIVIDER_LINE.search(md_text):
        return md_text
    lines = md_text.split("\n")
    out: list = []
    fence_marker = ""
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if fence_marker:
            if line.rstrip() == fence_marker:
                fence_marker = ""
        elif opening := _FENCE_MARKER_RE.match(stripped):
            fence_marker = opening.group()
        elif (
            "|" in line
            and i + 1 < n
            and _looks_like_table_separator(lines[i + 1])
        ):
            if out and out[-1].strip():
                out.append("")
            out.append(line)
            out.append(lines[i + 1])
            i += 2
            while i < n and lines[i].strip() and "|" in lines[i]:
                out.append(lines[i])
                i += 1
            # 表格后紧跟正文（无空行）→ 补空行，防止被当作表格行吞掉
            if i < n and lines[i].strip():
                out.append("")
            continue
        out.append(line)
        i += 1
    return md_text if len(out) == n else "\n".join(out)


# 「裸井号」编号：行首（含列表/引用标记之后）1-6 个 `#` 紧跟非空白字符。
# Python-Markdown 的 ATX 标题规则不要求 `#` 后必须有空格（CommonMark 要求），
# 于是 `#56 审计…`、`#T1 完成…`、`##状态盘点` 全被判成 `<h1>`/`<h2>`：
# 字号暴涨、原始 `#` 消失、列表项里还嵌一层标题。真实语料统计行首裸井号
# 1700+ 处（`#56` 编号 1511 / `#T1` 167 / `##状态盘点` 57），是主噪源。
#
# 判据只认「`#` 后不跟空白」这一条，天然放过真标题（`# 标题`、`## 二级`）
# 与围栏内代码；转义而非删除，原文 `#` 得以保留。
_BARE_HASH_HEADER_PATTERN = re.compile(
    r"^(?P<pre>[ ]{0,3}(?:>[ ]?)*(?:(?:[-*+]|\d{1,9}[.)])[ ]+)?)(?P<hashes>#{1,6})(?=[^\s#])",
    re.MULTILINE,
)
# HTML 原样块（<style>/<script>）：内容不是 markdown，里面的行首 `#` 只可能是
# CSS ID 选择器 / JS 片段，转义会直接破坏功能 —— 插件卡片把 `<style>` 拼进
# 片段走同一条 markdown 管线，`#tu-tip {` 被转成 `\#tu-tip {` 后 CSS 解析成
# 元素名选择器（永不匹配）→ 自绘 tooltip 的 display:none/position:fixed 全失效，
# 文本以普通正文形式堆在卡片末尾（2026-11-17 用户截图：热力图 tooltip 变正文）。
_HTML_RAW_BLOCK_TAG_RE = re.compile(r"<(style|script)\b", re.IGNORECASE)


_MARKDOWN_SPECIAL = re.compile(r"[#<`~]")


def _fence_close_end(text: str, end: int, marker: str) -> int:
    """返回顶格、同长度闭栏的行末下标，未闭合返回 -1。"""
    prefix = "\n" + marker
    pos = text.find(prefix, end)
    while pos >= 0:
        tail = pos + len(prefix)
        end = text.find("\n", tail)
        if end < 0:
            end = len(text)
        if end == tail or text[tail:end].isspace():
            return end
        pos = text.find(prefix, end)
    return -1


def _markdown_scan_lines(text: str):
    """只产出围栏外的候选行和未闭合的开栏标记。闭栏只能顶格出现，整段代码无需拆行。"""
    start = 0
    while special := _MARKDOWN_SPECIAL.search(text, start):
        start = text.rfind("\n", 0, special.start()) + 1
        end = text.find("\n", special.start())
        if end < 0:
            end = len(text)
        line = text[start:end]
        opening = _FENCE_MARKER_RE.match(line.lstrip())
        if not opening:
            yield start, line, ""
            start = end + 1
            continue

        marker = opening.group()
        end = _fence_close_end(text, end, marker)
        if end < 0:
            yield start, line, marker
            return
        start = end + 1


def _escape_bare_hash_headers(md_text: str) -> str:
    """把「裸井号编号」转义成字面 `#`，避免被当成 ATX 标题。

    `#56 审计判定` → `\\#56 审计判定`（渲染成正文 `#56 审计判定`）。
    围栏（``` / ~~~）内原样不动：代码里的 `#include` 不能改。
    `<style>` / `<script>` 块内原样不动：CSS ID 选择器不能被转义（见上方注释）。
    幂等：已转义的行首是 `\\#`，不再匹配。
    """
    if "#" not in md_text:
        return md_text
    # 无围栏和原样 HTML 时，用多行匹配直接处理密集编号列表。
    if "<" not in md_text and "```" not in md_text and "~~~" not in md_text:
        return _BARE_HASH_HEADER_PATTERN.sub(lambda m: m["pre"] + "\\" + m["hashes"], md_text)
    out = []
    offset = 0
    raw_tag = ""
    for start, line, marker in _markdown_scan_lines(md_text):
        if marker:
            break
        if raw_tag:
            if f"</{raw_tag}" in line.lower():
                raw_tag = ""
            continue
        if "<" in line and (raw := _HTML_RAW_BLOCK_TAG_RE.search(line)):
            if f"</{raw.group(1).lower()}" not in line.lower():
                raw_tag = raw.group(1).lower()
                continue
        if "#" in line and (match := _BARE_HASH_HEADER_PATTERN.match(line)):
            cut = start + match.start("hashes")
            out.extend((md_text[offset:cut], "\\"))
            offset = cut
    if not out:
        return md_text
    out.append(md_text[offset:])
    return "".join(out)


def _sanitize_incomplete_markdown(md_text: str, *, final: bool = False) -> str:
    if not md_text:
        return ""
    # 裸井号编号转义：`#56 …` 会被 Python-Markdown 当成 ATX 标题（它不要求
    # `#` 后有空格），字号暴涨且 `#` 被吃掉。放在所有渲染管线（全量/差量/
    # 尾部/worker/viewer/block）的共同入口做一次。
    md_text = _escape_bare_hash_headers(md_text)
    # 表格补空行：模型常把表格紧贴在正文下一行，tables 扩展要求表格是独立块
    # （GFM 同样不允许表格打断段落），缺空行整张表退化成带 | 的普通文本。
    # 放在所有渲染管线（全量/差量/尾部/worker/viewer/block）的共同入口做一次。
    md_text = _normalize_table_blocks(md_text)
    if "```" not in md_text and "~~~" not in md_text:
        return md_text
    # 只处理 markdown 代码块的不完整情况
    # 不再删除尾随的 <，因为它可能是 HTML/工具标签的一部分
    # 行扫描判定末尾未闭合 fence（``` / ~~~，同 marker 闭合，行内标记不计数，
    # 与 _last_para_break_outside_fence 同语义）。旧 count("```")%2 看不见 ~~~
    # 围栏：未闭合 ~~~ 图表 fence 既不补闭合也不改标 → 开栏行以裸 <p> 显示、
    # 半截 HTML 直接透传（<style> 污染主文档 DOM）。
    for start, line, fence_marker in _markdown_scan_lines(md_text):
        if not fence_marker:
            continue
        # 流式中间态：末尾未闭合 fence 若是图表语言，改语言标记降级为骨架占位。
        # mermaid：半截源码必然 parse 失败，mermaid 10 失败时会向 body 追加 error
        #   bomb SVG（innerHTML 全量重建清不掉，且占位 id 随内容 hash 变化无法去重，
        #   逐轮累积成消息结尾一串「Syntax error in text」）。
        # echarts：原先只处理 mermaid，半截 JSON 会被照常包成 .echarts-container。
        #   ① JSON.parse 必然失败 → 400px 空洞；② b64 随内容逐字增长 → vault key
        #   每轮都变，未渲染节点被反复塞进 vault 快速膨胀（多图白屏次因）。
        # 两者统一改标为 <lang>-streaming，由 _wrap_code_blocks_with_copy_button_web
        # 产出等高骨架；fence 闭合后语言标记复原，自动切换为真实图表。
        # html 同样需要骨架：半截 HTML 透传会因标签未闭合破坏页面结构。
        # 插件注册的 fence 也要改标（否则半截源码会被当成品渲染）。
        opening = _CHART_FENCE_OPEN_RE.match(line.strip())
        if opening and _is_render_fence_lang(opening.group(2)):
            lang_token = opening.group(2)
            replacement = line.replace(lang_token, f"{lang_token}-{'incomplete' if final else 'streaming'}", 1)
            return "".join((md_text[:start], replacement, md_text[start + len(line) :], "\n", fence_marker))
        return md_text + ("\n" + fence_marker)
    return md_text


# 只扫描可能开始独立图表的行；代码示例内的 SVG 继续交给围栏渲染。
_SVG_STREAM_MARK = re.compile(r"^ {0,3}(?:`{3,}|~{3,}|<svg(?=[\s/>]|$)|<style(?=[\s>]|$)|<(?:s|sv|st|sty|styl)?\Z)", re.I | re.M)
# 只作早退过滤；用短字面量捕获 SVG 语言，仍由完整扫描判断围栏配对。
_SVG_WORD_RE = re.compile(r"[sS][vV][gG]")
_INLINE_SVG_PREFIX = re.compile(r"<[sS][vV][gG]")
_PARTIAL_SVG_FENCE_RE = re.compile(r" {0,3}(?:`{3,}+|~{3,}+)[^\S\n]*+(?:sv?[^\S\n]*)?\Z", re.I)
_SVG_TAG = re.compile(r"""<!--.*?(?:-->|\Z)|</?svg(?=[\s/>])(?:[^>"']|"[^"]*"|'[^']*')*>""", re.I | re.S)


_SVG_TAG_START = re.compile(r"<!--|</?svg(?=[\s/>])", re.I)
_SVG_BODY_INITIAL = (0, False, -1)


def _advance_svg_body(text: str, state: tuple, pos: int, size: int | None = None) -> tuple[int | None, tuple, int]:
    """保留嵌套深度、未闭合注释及待定标签起点，属性引号仍由全量渲染规则处理。"""
    depth, in_comment, tag_start = state
    if size is None:
        size = len(text)
    while True:
        if in_comment:
            end = text.find("-->", pos, size)
            if end < 0:
                return None, (depth, True, -1), max(pos, size - 2)
            pos = end + 3
            in_comment = False
        if tag_start < 0:
            match = _SVG_TAG_START.search(text, pos, size)
            if match is None:
                # 最长的待定前缀是 </svg，下一包的首字符决定它是否为标签。
                return None, (depth, False, -1), max(pos, size - 5)
            pos = match.start()
            if text.startswith("<!--", pos):
                in_comment = True
                pos += 4
                continue
            tag_start = pos
        # 属性可能跨越很多分块。只有又出现 > 时才需要解析整个标签。
        if text.find(">", pos, size) < 0:
            return None, (depth, False, tag_start), size
        tag = _SVG_TAG.match(text, tag_start, size)
        if tag is None:
            if text.find("<", tag_start + 1, size) < 0:
                return None, (depth, False, tag_start), size
            # 未闭合的引号可能使后续标记变成属性内容。整帧回退，保留开头供追加后复核。
            return None, (), tag_start
        if text.startswith("</", tag_start):
            depth -= 1
        elif not text.startswith("/>", tag.end() - 2):
            depth += 1
        pos = tag.end()
        if depth == 0:
            return pos, (), pos
        tag_start = -1


def _svg_block_end(text: str, start: int) -> int | None:
    depth = 0
    for tag in _SVG_TAG.finditer(text, start):
        markup = tag.group()
        if markup.startswith("<!--"):
            continue
        depth += -1 if markup.startswith("</") else int(not markup.endswith("/>"))
        if depth == 0:
            return tag.end()
    return None


def _svg_stream_prefix(text: str, state=None, *, chart_ends=None) -> str:
    """仅返回可排版的前缀。保留完整消息，等待 SVG 或 SVG 围栏闭合。

    `state` 为 `StreamScan` 时直接取增量扫描的 svg_cut（与全量结果逐项相等，
    见 tests/widgets/test_stream_scan_consistency.py）；None 保留原全量实现。
    """
    if state is not None and chart_ends is None:
        cut = int(state.svg_cut)
        return text if cut >= len(text) else text[:cut]
    if "<" not in text:
        if "```" not in text and "~~~" not in text:
            return text
        if not _SVG_WORD_RE.search(text) and not _PARTIAL_SVG_FENCE_RE.match(text, text.rfind("\n") + 1):
            return text  # 普通代码不需要再次配对全部围栏。
    pos = 0
    while match := _SVG_STREAM_MARK.search(text, pos):
        token = match.group().lstrip().lower()
        start = match.start()
        if token[0] in "`~":
            line_end = text.find("\n", match.end())
            info = text[match.end():line_end if line_end >= 0 else None].strip().lower()
            close = re.compile(r"^" + token + r"[ \t]*$", re.M)
            end = close.search(text, line_end + 1) if line_end >= 0 else None
            if end is None:
                return text[:start] if info == "svg" or (line_end < 0 and "svg".startswith(info)) else text
            pos = end.end()
            if chart_ends is not None and info == "svg":
                chart_ends.append(pos)
        elif token == "<style":
            end = re.search(r"</style\s*>", text[match.end():], re.I)
            if end is None:
                return text[:start]
            pos = match.end() + end.end()
        elif token == "<svg":
            end = _svg_block_end(text, start)
            if end is None:
                return text[:start]
            pos = end
            if chart_ends is not None and (pos == len(text) or text[pos] in "\r\n"):
                chart_ends.append(pos)
        else:
            return text[:start]
    return text


class ChartPrefix:
    """正在输出的文字块保留已完成的图表，以及未闭合 SVG 的扫描位置。"""

    def __init__(self, parts=()):
        self.parts = list(parts)
        self.tags = tuple(_registered_tag_names_safe())
        self._waiting: tuple[str, int, tuple, int] | None = None

    def remember_svg(self, text: str, cut: int, verified: int = 0) -> bool:
        """只保留确定的 SVG 开头。已有的图表边界之前不必重扫。"""
        if os.environ.get("DRIFOX_STREAM_SCAN", "1").strip().lower() in ("0", "false", "no"):
            return False
        mark = _SVG_STREAM_MARK.match(text, cut)
        if mark is None or mark.end() == len(text) or mark.group().lstrip().lower() != "<svg":
            return False
        # 从已验证边界检查，避免前面未闭合的属性引号吞入当前标签。
        from .stream_scan import _advance_svg

        _, pending, _ = _advance_svg(text, (), verified)
        if not pending or pending[:2] != ("svg", cut):
            return False
        self._waiting = (text, cut, pending[2], pending[3])
        return True

    def split(self, text: str, *, pending_only: bool = False):
        # 闭合围栏可能被下一批追加的字符重新打开。仅当后接换行或仍在末尾时复用。
        start = 0
        tags = tuple(_registered_tag_names_safe())
        if self.tags != tags:
            self.parts.clear()
            self.tags = tags
            self._waiting = None
        for part in self.parts:
            end = start + len(part)
            if not text.startswith(part, start) or (end < len(text) and text[end] != "\n"):
                self.parts.clear()
                self._waiting = None
                start = 0
                break
            start = end

        if self._waiting is not None:
            previous, cut, state, pos = self._waiting
            self._waiting = None
            if text.startswith(previous):
                _, state, pos = _advance_svg_body(text, state, pos)
                if state:
                    # 图表仍未结束，之前的正文和图表边界均未改变。
                    self._waiting = (text, cut, state, pos)
                    return self.parts, text[start:cut], len(text) - cut

        if pending_only:
            # 非共享画布只复用仍在接收的图表，完成、改写或语法不确定时重新解析全文。
            return None
        tail = text[start:]
        ends = []
        visible = _svg_stream_prefix(tail, chart_ends=ends)
        if _text_has_protocol_tag(visible):
            # 遇到工具、思考或插件标签时，将完整前缀交回原来的协议处理路径。
            self.parts.clear()
            return None
        cursor = 0
        for end in ends:
            self.parts.append(visible[cursor:end])
            cursor = end
        if len(visible) < len(tail):
            self.remember_svg(text, start + len(visible), start)
        return self.parts, visible[cursor:], len(tail) - len(visible)


def _protect_inline_svg_blocks(md_text: str) -> str:
    """把独立成段的多行内联 <svg> 包进块级 <div>，防止 markdown 撕碎 SVG 结构。

    背景：模型按 visualization 协议内联输出多行 SVG 时，Python-Markdown 会把
    <style>/<defs> 等块级子元素当段落分隔符，把 SVG 腰斩成多个 <p> 碎片，
    nl2br 还会在 SVG 行间插 <br>，浏览器无法渲染（表现为"SVG 画不出来"）。
    包一层 <div> 后 Python-Markdown 对块级容器内部原样保留，结构完整透传。

    规则：
    - 跳过 ``` 围栏内的行（围栏 SVG 由 _wrap_code_blocks_with_copy_button_web 透传）
    - 行首 <svg 开、</svg> 行闭；单行自闭合的 SVG 不动（无撕碎风险）
    - 输出结束时仍未闭合的图只显示一行提示；原始 SVG 留在消息数据中
    """
    # 只找标签前缀，不为长篇中英混排正文构造整份小写副本。
    if "<" not in md_text or not _INLINE_SVG_PREFIX.search(md_text):
        return md_text

    lines = md_text.split("\n")
    out_lines = []
    svg_line = -1
    svg_start = scan_pos = 0
    state = _SVG_BODY_INITIAL
    offset = 0
    fence_marker = ""
    for index, line in enumerate(lines):
        line_start = offset
        offset += len(line) + 1
        stripped = line.strip()
        if svg_line < 0:
            if fence_marker:
                if line.rstrip() == fence_marker:
                    fence_marker = ""
                out_lines.append(line)
                continue
            if opening := _FENCE_MARKER_RE.match(stripped):
                fence_marker = opening.group()
                out_lines.append(line)
                continue
            if re.match(r"<svg(?=[\s/>]|$)", stripped, re.I) and _svg_block_end(stripped, 0) is None:
                svg_line = index
                svg_start = scan_pos = line_start
                state = _SVG_BODY_INITIAL
                continue
            out_lines.append(line)
        elif "</svg" in stripped.lower():
            # 只读到当前候选行末，保留原先对跨行属性、残缺标签和注释的处理。
            end, state, scan_pos = _advance_svg_body(md_text, state, scan_pos, offset - 1)
            if end is None:
                if state:
                    continue
                # 引号有歧义时必须复核已经出现的内容。
                end = _svg_block_end(md_text[svg_start : offset - 1], 0)
                if end is None:
                    state, scan_pos = _SVG_BODY_INITIAL, svg_start
                    continue
            out_lines.extend(("", "<div>"))
            out_lines.extend(lines[svg_line : index + 1])
            out_lines.extend(("</div>", ""))
            svg_line = -1
    if svg_line >= 0:
        out_lines.extend(("", "SVG 图表未完整接收。", ""))
    return "\n".join(out_lines)


def _get_think_icon_html(size: int = 18) -> str:
    """生成思考过程图标的 HTML 片段

    图标走 CSS mask（``.ci-think``，颜色取 ``--text-muted``），不再拼主题相关的
    qrc 前缀进 HTML —— 同一份 HTML 在深浅主题间通用，主题切换只需换 CSS。
    """
    style = f"width:{size}px;height:{size}px;"
    return f'<span class="ci ci-think" style="{style}"></span>'


def _get_think_block_styles() -> str:
    """获取思考块的全局字体样式"""
    return f"{get_font_family_css()} font-size: {scale_font_size(13)}px;"


# Responses 思考摘要的小节标题：summary_text 首行的 `**标题**`。
# 服务端没有独立 title 字段（事件只带 delta / summary_index），ChatGPT 与
# Codex 客户端那个分段标题就是这一行加粗文本（2026-11-07 实测 OpenCode Go）。
_THINK_TITLE_RE = re.compile(r"^\s*\*\*(.+?)\*\*\s*$")


def _think_sections(content: str, *, streaming: bool = False) -> list[tuple[str, str]]:
    """识别独占一行的摘要标题，兼容旧会话中首尾相接的多段 **标题**。"""
    if not content.lstrip().startswith("**"):
        return []
    sections = []
    title = ""
    body = []
    fence = ""
    lines = content.split("\n")
    for number, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            fence = "" if fence and stripped.startswith(fence) else fence or stripped[:3]
        partial = streaming and number == len(lines) - 1
        if not fence and stripped.startswith("**") and (partial or stripped.endswith("**")):
            # 只在完整标题之间拆分四颗星，保留正文中的幂运算、行内强调和代码。
            headings = stripped[2:].split("****")
            headings[-1] = headings[-1].rstrip("*") if partial else headings[-1][:-2]
            if partial and not headings[-1]:
                headings.pop()
            if all(h.strip() and "**" not in h for h in headings):
                for heading in headings:
                    if title:
                        sections.append((title, "\n".join(body).strip()))
                    title, body = heading.strip(), []
                continue
        if not title and stripped:
            return []
        if not partial or stripped != "*":
            body.append(line)
    if title:
        sections.append((title, "\n".join(body).strip()))
    return sections


def _think_display_text(content: str, *, streaming: bool = False) -> str:
    """仅投影视图文本。首个星号、尾部未收齐的分隔符都留到后续包判定。"""
    if streaming and content.strip() in ("*", "**"):
        return ""
    sections = _think_sections(content, streaming=streaming)
    if not sections:
        return content
    return "\n".join(part for section in sections for part in section if part)


def _split_think_title(content: str) -> tuple:
    """拆出思考摘要的小节标题：返回 (title, body)。

    无标题时（chat/completions 的 reasoning_content 常见形态）title 为空、
    body 原样返回，调用方按旧逻辑走预览采样。
    """
    if not content:
        return "", ""
    head, sep, rest = content.partition("\n")
    match = _THINK_TITLE_RE.match(head)
    if not match:
        return "", content
    return match.group(1).strip(), (rest.lstrip("\n") if sep else "")


# 按句评估；英文句点后需有空白，保留文件名和版本号中的点。
_THINK_SENTENCE_BREAK = re.compile(r"(?<=[。！？])(?=[^。！？])|(?<=[!?])[^\S\n]+|(?<=\.)[^\S\n]+(?=[A-Z])|\n+")
_THINK_LIST_PREFIX = re.compile(r"^[^\S\n]*(?:[-*+]|\d{1,9}[.)])(?:[^\S\n]+|$)", re.M)
_THINK_WORD = re.compile(r"[^\W_]")
_THINK_FINDING = re.compile(
    r"根因(?:是|在|为|[：:])|原因(?:是|在于|[：:])|已(?:经)?(?:确认|定位|验证|修复)|"
    r"结论(?:是|为|[：:])|答案(?:是|为|[：:])|问题(?:出在|在于)|结果(?:显示|表明)|"
    r"\b(?:root cause|the (?:cause|answer|solution) is|confirmed that|turns out|in conclusion)\b",
    re.I,
)
_THINK_ACTION = re.compile(
    r"^(?:因此|所以|综上|最终|建议|推荐|下一步|接下来|决定|改为|采用|"
    r"(?:therefore|so|overall|next|instead|i recommend|we should)\b)",
    re.I,
)
_THINK_TENTATIVE = re.compile(
    r"^(?:如果|假如|假设|也许|可能|(?:首先|先)(?:看|分析|检查|确认)|让我|我需要先|用户(?:希望|想要)|"
    r"(?:if|maybe|perhaps|let me|i need to|the user wants)\b)",
    re.I,
)


def _think_sentence_rank(sentence: str) -> int:
    if sentence.endswith(("?", "？", ":", "：")) or _THINK_TENTATIVE.match(sentence):
        return -1
    if _THINK_FINDING.search(sentence):
        return 2
    if _THINK_ACTION.match(sentence):
        return 1
    return 0


def _get_think_preview(content: str, max_length: int = 160) -> str:
    """摘出一句原文，优先结论或发现，其次是决定或下一步。"""
    if not content or max_length <= 0:
        return ""

    best = ""
    best_rank = -2
    prose = _CODE_BLOCK_REMOVE_PATTERN.sub("\n", content) if "```" in content else content
    # 纯代码块仍可摘出一行代码，跳过围栏和语言名；列表编号不能成为单独的句子。
    if not prose.strip():
        prose = "\n".join(line for line in content.splitlines() if not line.lstrip().startswith("```"))
    for raw in _THINK_SENTENCE_BREAK.split(_THINK_LIST_PREFIX.sub("", prose)):
        sentence = " ".join(raw.split())
        if not _THINK_WORD.search(sentence):
            continue
        rank = _think_sentence_rank(sentence)
        # 多次修订时取较晚的发现或决定；无明确信号时保留首个陈述。
        if rank > best_rank or (rank == best_rank and rank > 0):
            best, best_rank = sentence, rank

    if len(best) <= max_length:
        return best
    suffix = "..."[:max_length]
    prefix = best[: max_length - len(suffix)]
    return prefix.rstrip() + suffix


TOOL_SWEEP_MS = 1000
TOOL_SWEEP_PERIOD_MS = 3000
TOOL_RESULT_APPEAR_MS = 320
TOOL_SWEEP_DELAY_MS = 600
def tool_entry_timing(text: str) -> tuple[int, int]:
    """短工具名留够辨读时间；长命令按组揭示，避免拖延到结果到达后。"""
    steps = max(1, min(40, len(text)))
    return steps, max(227, min(680, steps * 23))


TOOL_SWEEP_VIOLET = "#a36cfa"
TOOL_SWEEP_CYAN = "#00bdda"

# ★ 着色用 #RRGGBB + stroke-opacity：QtSvg（QSvgRenderer）不支持 CSS rgba() 函数——
# 解析失败后 stroke 无效，整个图标渲染成 0 像素全透明（原生 spinner 全空白）。
# WebEngine 两种写法等价；stroke-opacity 对浏览器与 QtSvg 双兼容。
# [PERF L1] 惰性化：原模块级链 _THINK_SNAKE_SIZE = scale_icon_size(12) → SVG f-string
# 在 import 期触发 config.Settings 装配 → 70 主题 YAML 全量解析（与 _CODE_FONT_SIZE
# 同构，第三触发点）。改首次调用求值并缓存；缓存语义与原「模块级冻结值」等价
#（不随字号切换更新，为既有行为，非本次变更引入）。
@lru_cache(maxsize=1)
def _think_snake_svg() -> str:
    size = scale_icon_size(12)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 24 24">'
        '<circle cx="12" cy="12" r="8" fill="none" stroke="#ffc832" stroke-opacity="0.06" stroke-width="2.5" />'
        '<circle cx="12" cy="12" r="8" fill="none" stroke="#ffc832" stroke-opacity="0.2" stroke-width="2.5"'
        ' stroke-linecap="round" stroke-dasharray="20 30" class="think-snake-arc" />'
        '<circle cx="12" cy="12" r="8" fill="none" stroke="#ffc832" stroke-opacity="0.55" stroke-width="2.5"'
        ' stroke-linecap="round" stroke-dasharray="12 38" class="think-snake-arc think-snake-body" />'
        '<circle cx="12" cy="12" r="8" fill="none" stroke="#ffc832" stroke-opacity="1" stroke-width="2.5"'
        ' stroke-linecap="round" stroke-dasharray="6 44" class="think-snake-arc think-snake-head" />'
        "</svg>"
    )


# 编辑类工具在 progress 阶段（path 尚未到达）的兜底文案：避免运行框空窗成「准备中...」
_FILE_EDIT_TOOLS_FALLBACK_TEXT = {
    "write": "写入文件",
    "edit": "编辑文件",
    "multi_edit": "批量编辑文件",
}


def _tool_preview_is_placeholder(tool_name: str, text: str, char_count: int) -> bool:
    if text == "准备中...":
        return True
    # 编辑工具不展示字符数，仍须在收到文件路径后按新文本重算揭示动画。
    if not char_count and tool_name not in _FILE_EDIT_TOOLS_FALLBACK_TEXT:
        return False
    # _path 和计数可能一起到达。已有实际路径的预览不应被当成占位文案再播一次。
    generic = _format_natural_preview(tool_name, {}) or _FILE_EDIT_TOOLS_FALLBACK_TEXT.get(tool_name)
    return bool(generic and text == generic + "中")


def _format_tool_progress_badge(char_count: int, add_lines: int = 0, del_lines: int = 0) -> str:
    """运行框进度徽标：编辑类工具显示 `+N/-M` 胶囊，其它工具显示 `(N字符)`。

    行数优先——编辑类工具的字符数对用户没有信息量（设计：
    docs/superpowers/specs/2026-09-13-tool-streaming-line-stats-design.md）。
    胶囊结构与完成框的 diff 统计完全一致（复用 `.tool-diff-stats` 系列 class）。
    返回值是**独立元素**（class 含 `tool-streaming-badge`），需与预览 span 平级放在
    块末尾：预览 span 是 `overflow:hidden + ellipsis`，徽标嵌在里面会被长文本裁掉。
    """
    if add_lines or del_lines:
        # 颜色与完成框的 diff 统计完全一致（render_helpers 里同款内联色，
        # 不依赖 .tool-diff-stats__add/__del 的 CSS —— 流式块下 CSS 优先级不可靠）
        return (
            f'<span class="tool-diff-stats tool-streaming-badge" '
            f'style="font-size: {scale_font_size(11)}px; flex: 0 0 auto; margin-left: 6px;">'
            f'<span class="tool-diff-stats__add" style="color: #39d353; font-weight: 600;">+{add_lines}</span>'
            f'<span class="tool-diff-stats__sep">/</span>'
            f'<span class="tool-diff-stats__del" style="color: #f85149; font-weight: 600;">-{del_lines}</span>'
            f"</span>"
        )
    if char_count > 0:
        label = f"({char_count}字符)"
        steps, duration = tool_entry_timing(label)
        return (
            f'<span class="tool-streaming-badge" data-tool-count="" '
            f'style="--enter-steps:{steps}; --enter-duration:{duration}ms; color: var(--text); '
            f'font-size: {scale_font_size(10)}px; flex: 0 0 auto; margin-left: 6px;">'
            f"{label}</span>"
        )
    return ""


def _render_tool_streaming_block(
    tool_call_id: str,
    tool_name: str,
    preview: str,
    char_count: int = 0,
    completed: bool = False,
    add_lines: int = 0,
    del_lines: int = 0,
) -> str:
    """渲染工具流式调用块 HTML — 无折叠 inline 卡片。

    布局：[icon] [tool_name] | [预览文本 (N字符)]

    与 _render_inline_tool 风格一致，无折叠/无 body/无可展开内容。
    工具执行完成后由 _append_tool_result_block 原地替换为 render_tool_block。

    Args:
        tool_call_id: 工具调用 ID
        tool_name: 原始工具名（如 read、mcp__playwright__browser_navigate）
        preview: 预览文本
        char_count: 已接收参数字符数（追加到预览文本后）
        completed: True=参数接收完成，隐藏参数徽标。执行结果到达后替换整行。
    """
    # MCP 工具名清理
    is_mcp = tool_name.startswith("mcp__")
    # 子智能体任务：与 render_tool_block 统一走 registry metadata 声明
    # （插件注册 metadata["subagent_task"]=True；工具已由 task 更名为 subagent_para，
    #   历史消息中的旧名 task 经 ToolNameMapper.to_native 归一化后命中）
    try:
        from ..dependencies import tools_registry
        from ..dependencies import tool_names

        _native = tool_names.ToolNameMapper.to_native(tool_name)
        _sub_reg = tools_registry().get(_native)
        is_sub_agent_task = bool(_sub_reg and _sub_reg.metadata and _sub_reg.metadata.get("subagent_task"))
    except Exception:
        is_sub_agent_task = False
    display_name = tool_name or ""
    if is_mcp:
        display_name = "__".join(display_name.split("__")[2:])
    if not display_name:
        display_name = "工具调用中"

    # 图标与颜色：与 render_tool_block 保持一致（标题色走 CSS 变量引用）
    if is_mcp:
        icon_name = "websearch"
        title_color = _tool_title_css_var("mcp")
    elif is_sub_agent_task:
        icon_name = "设置-subagent"
        title_color = _tool_title_css_var("subagent")
    else:
        icon_name = _get_tool_icon(tool_name)
        title_color = _tool_title_css_var("plain")

    icon_html = _get_tool_icon_html(icon_name, tool_name=tool_name if not is_mcp else None)
    cn_name = _get_tool_cn_name(tool_name) if not is_mcp else display_name

    # 预览文本（右侧徽标是独立兄弟节点，避免长文本 ellipsis 把徽标裁掉）
    preview_text = preview or "准备中..."
    waiting = _tool_preview_is_placeholder(tool_name, preview_text, char_count)
    # 插件的自然语言预览常自带工具名，避免标题与参数重复显示同一个动词。
    if cn_name and preview_text.startswith(cn_name + " "):
        preview_text = preview_text[len(cn_name) :].lstrip()
    preview_display = escape(preview_text)
    title_steps, title_ms = tool_entry_timing(cn_name)
    preview_steps, preview_ms = tool_entry_timing(preview_text)
    pending_params = ' data-awaiting-args=""' if waiting else ""
    # 五层裁剪共用一条时间线。紫色尾迹在后，青色前沿内嵌一束窄高光。
    sweep_layers = "".join(
        f'<span class="tool-sweep-band" aria-hidden="true" data-text="{preview_display}" '
        f'style="--start:{start}%; --end:{end}%; color:var(--sweep-{tone}); opacity:{alpha}"></span>'
        for start, end, tone, alpha in (
            (-24, 16, "violet", 0.40),
            (-17, 11, "violet", 0.85),
            (-8, 15, "cyan", 0.55),
            (-3, 11, "cyan", 0.95),
            (3, 7, "core", 1),
        )
    )
    badge_html = "" if completed else _format_tool_progress_badge(char_count, add_lines, del_lines)

    streaming_state = "false" if completed else "true"
    # 编辑/子智能体/提问类工具标记 data-keep-in-content：JS 正文分区据此保留在正文（registry 派生）
    _keep_attr = ' data-keep-in-content="true"' if tool_name in _edit_tools() else ""
    # 🐛 修复（工具完成框残留/两份/沉底）：无 tool_call_id 时合成 data-block-key。
    # 【根因】`<tool>` 协议块解析不到 tool_call_id 时（模型正文复述协议格式、
    # 输出被截断/停止、旧历史数据缺该字段），产物是 data-tool-call-id="" —— 而
    # reorganizeContent 全线用 `if (_tid)` 判定，**空串为假**：
    #   · 不登记 tool id / posMap → 过期清理分支短路 → 块永不清理
    #   · 排序 getPos 无 data-order / 无 posMap 记录 → 返回 1e9 → 恒沉底
    # 内容一变 block_key 就变（tool_name+args+result 的 sha1）→ 新块迁入工具区、
    # 旧块留在原地，渲染几次就几份，全部 data-order 相同且不再重排（真实 DOM
    # 复现见 tests/debug/unclosed_tool_completed_linger.py：结果逐版变化时
    # 工具区块数 1→2→3→4，永不回落）。
    # 【修复】按「工具名 + 预览文本 + 完成态」合成稳定身份：同内容重复渲染 key
    # 不变（可查重、可清理），内容变化 key 变化（不与新块撞身份被误删）。
    _syn_key_attr = ""
    if not tool_call_id:
        _seed = f"{tool_name}|{preview}|{streaming_state}"
        _syn_key_attr = ' data-block-key="syn-' + hashlib.sha1(_seed.encode("utf-8")).hexdigest()[:12] + '"'

    return f"""<div class="tool-block tool-streaming-block" data-tool-name="{escape(tool_name)}" data-tool-call-id="{tool_call_id}" data-streaming="{streaming_state}"{_syn_key_attr}{_keep_attr} style="margin: 4px 0; background: transparent; border: none; border-radius: 6px; box-shadow: none; display: flex; align-items: center; padding: 4px 10px; {_tool_font_css()}">
        <span style="display: inline-flex; align-items: center; gap: 6px; flex: 0 0 auto;">
            <span style="position:relative;display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;flex:0 0 auto;">
                {icon_html}
            </span>
            <span class="tool-progress-title" style="--enter-steps:{title_steps}; --enter-duration:{title_ms}ms; white-space: nowrap; flex: 0 0 auto; margin-left: 6px; color: {title_color}; font-size: {scale_font_size(13)}px; font-weight: 500; line-height: 22px;">{escape(cn_name)}</span>
        </span>
        <span class="tool-streaming-preview"{pending_params} style="--enter-steps:{preview_steps}; --enter-duration:{preview_ms}ms; flex: 0 1 auto; min-width: 0; text-align: left; font-size: {scale_font_size(11)}px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-left: 12px;">{preview_display}{sweep_layers}</span>{badge_html}
    </div>"""


def _render_think_sections(sections: list[tuple[str, str]], compact: bool, key: str, flip_attr: str) -> str:
    """多段摘要只占一行，沿用工具区的键盘操作和折叠状态恢复。"""
    kind = "think-compact" if compact else "think-block"
    rows = []
    for title, body in sections:
        detail = f'<div class="think-section-body">{escape(body)}</div>' if body else ""
        rows.append(f'<div class="think-section"><span>{escape(title)}</span>{detail}</div>')
    return (
        f'<div class="cm-collapsible {kind} think-sections" data-block-key="{key}"{flip_attr} data-expanded="false">'
        '<button type="button" class="cm-collapsible__summary" aria-expanded="false">'
        f'<span class="think-compact__icon">{_get_think_icon_html(scale_icon_size(14))}</span>'
        f'<span class="think-section-latest">{escape(sections[-1][0])}</span>'
        '<span class="think-section-expanded">思考摘要</span>'
        f'<span class="think-section-count">{len(sections)} 段</span>'
        '<span class="cm-collapsible__chevron" aria-hidden="true"></span></button>'
        f'<div class="cm-collapsible__body"><div class="think-section-list">{"".join(rows)}</div></div></div>'
    )


def _render_think_block(content: str, completed: bool = True, compact: bool = False, flip_idx: int = -1) -> str:
    # 🆕 FLIP 稳定键：流式态（.think-streaming）与完成态（.think-compact/.think-block）
    # 用的是不同 DOM 结构与不同 block-key（后者按内容哈希），导致结束态重排时
    # FLIP 无法配对 → 思考块"瞬移到顶部"没有动画。
    # 这里额外打一个**按消息内出现顺序**的位置键 data-flip-key，两种形态共用，
    # FLIP 即可把"第 N 个思考块"的位移补间成平滑动画。
    _flip_attr = f' data-flip-key="think-{flip_idx}"' if flip_idx >= 0 else ""
    if completed:
        # ── 完成态 ──
        # Responses 摘要自带小节标题（首行 **标题**）：标题进 summary 行、正文去掉该行，
        # 避免展开后重复一行带星号的标题。无标题时回到旧行为（预览采样）。
        block_key = "think-" + hashlib.sha1(f"{content}|1".encode("utf-8")).hexdigest()[:12]
        sections = _think_sections(content)
        if len(sections) > 1:
            return _render_think_sections(sections, compact, block_key, _flip_attr)
        think_title, think_body = sections[0] if sections else _split_think_title(content)

        # ── 简洁模式：纯文本行，不走折叠框（避免 save/restore 导致的消失→重现闪烁）──
        # 带标题的摘要同时显示正文摘句。
        if compact:
            title = think_title if _THINK_WORD.search(think_title) else ""
            sample = _get_think_preview(think_body)
            preview = " · ".join(part for part in (title, sample) if part) or "思考已结束"
            label = escape(sample or preview)
            if title:
                label = f"<strong>{escape(title)}</strong>" + (f" · {escape(sample)}" if sample else "")
            # 图标与文字用固定宽图标框 + margin 对齐：Qt WebEngine 5.15(Chromium 83)
            # 布局层不支持 flex gap（CSS.supports 报 true 但盒宽不变），靠 gap 撑的
            # 间距全部失效 → 思考行文字贴图标右缘，比工具行少 14px。
            _icon_box = scale_icon_size(14)
            return (
                f'<div class="think-compact" data-block-key="{block_key}"{_flip_attr}>'
                f'<span class="think-compact__icon">{_get_think_icon_html(_icon_box)}</span>'
                f'<span class="think-preview-text">{label}</span></div>'
            )

        # ── 非简洁模式：完整折叠框UI（图标标签 + 预览 + 可展开全文）──
        body_source = think_body or think_title or content
        think_icon = _get_think_icon_html()
        status_text = f'<span class="think-bulb">{think_icon}</span>'
        font_style = _get_think_block_styles()
        # 标题进 summary 行、正文在展开区完整可见，preview 用标题（无标题退回采样）。
        preview = think_title or _get_think_preview(body_source)
        preview_weight = '500' if think_title else 'normal'
        content_escaped = escape(_strip_code_blocks(body_source))
        # 预览文字单行省略：长预览不再折行撑高 summary 行（视觉升级）
        summary_right = (
            f'<span style="color: var(--text-secondary); font-weight: {preview_weight}; margin-left: 12px; '
            f'font-size: {scale_font_size(11)}px; flex: 1 1 auto; min-width: 0; '
            f'overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">'
            f"{escape(preview)}</span>"
        )
        body_html = f'<div class="think-content loading" style="white-space: normal; word-break: break-word; line-height: 1.6; {font_style}">{content_escaped}</div>'
        return f"""<div class="cm-collapsible think-block" data-block-key="{block_key}"{_flip_attr} data-expanded="false" style="margin: 4px 0;">
    <button type="button" class="cm-collapsible__summary think-block__summary" aria-expanded="false" style="{font_style}">
        <span style="white-space: nowrap;">{status_text}</span>
        {summary_right}
        <span class="cm-collapsible__chevron" aria-hidden="true" style="flex: 0 0 auto; margin-left: auto;"></span>
    </button>
    <div class="cm-collapsible__body">
        {body_html}
    </div>
</div>"""

    # 首帧及重新挂载时直接使用当前快照，HTML 中只插入转义后的文本。
    preview = escape(_think_display_text(content, streaming=True))
    return (
        f'<div class="think-streaming"{_flip_attr} data-streaming="true">'
        f'<div class="think-streaming-live"><div class="think-streaming-live-text">{preview}</div></div></div>'
    )


def _render_think_block_lightweight(content: str, completed: bool = True) -> str:
    """轻量级思考块渲染（用于超长思考内容）

    与 _render_think_block 的区别：
    1. 不执行代码块处理（_strip_code_blocks），直接转义
    2. 不生成 block_key hash（节省计算）
    """
    if completed:
        # ── 完成态：可折叠UI（图标 + 预览 + 可展开全文） ──
        sections = _think_sections(content)
        if len(sections) > 1:
            return _render_think_sections(sections, False, "think-light", "")
        think_title, think_body = sections[0] if sections else _split_think_title(content)
        body_source = think_body or think_title or content
        think_icon = _get_think_icon_html()
        status_text = f'<span class="think-bulb">{think_icon}</span>'
        content_escaped = escape(body_source)
        font_style = _get_think_block_styles()
        preview = think_title or _get_think_preview(body_source)
        preview_weight = '500' if think_title else 'normal' 
        # 预览文字单行省略：与 _render_think_block 同款（视觉升级）
        summary_right = (
            f'<span style="color: var(--text-secondary); font-weight: {preview_weight}; margin-left: 12px; '
            f'font-size: {scale_font_size(11)}px; flex: 1 1 auto; min-width: 0; '
            f'overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">'
            f"{escape(preview)}</span>"
        )
        body_html = f'<div class="think-content loading" style="white-space: normal; word-break: break-word; line-height: 1.6; {font_style}">{content_escaped}</div>'
        return f"""<div class="cm-collapsible think-block" data-block-key="think-light" data-expanded="false" style="margin: 4px 0;">
    <button type="button" class="cm-collapsible__summary think-block__summary" aria-expanded="false" style="{font_style}">
        <span style="white-space: nowrap;">{status_text}</span>
        {summary_right}
        <span class="cm-collapsible__chevron" aria-hidden="true" style="flex: 0 0 auto; margin-left: auto;"></span>
    </button>
    <div class="cm-collapsible__body">
        {body_html}
    </div>
</div>"""

    return _render_think_block(content, completed=False)


def _has_unclosed_think(text: str) -> bool:
    """检测文本中是否存在未闭合的 <think> 标签（最后一个 <think> 之后无 </think>）。"""
    if not text:
        return False
    last_open = text.rfind("<think>")
    if last_open == -1:
        return False
    last_close = text.rfind("</think>", last_open)
    return last_close == -1


def _registered_tag_names_safe() -> List[str]:
    """安全获取插件注册的块标签名列表（注册表不可用时返回空列表）。

    mood/plan 等人格块标签与 <think>/<tool> 同属流式协议标签：未闭合期间
    内容不得以正文/纯文本形态进 DOM。
    """
    try:
        from ..ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()
        # [PERF] 结果缓存：本函数在流式**每一批**被调
        # （_has_unclosed_registered_tag），每次执行 import 协议（实测 90µs）
        # + get_instance()（20µs），390KB 回复累计白烧数秒。
        # 失效判据用「注册表实例 id + 标签键元组」：标签表只在插件加载/卸载时
        # 变，键元组比较是 O(标签数)（通常 0~3 个），远低于重建成本。
        global _REGISTERED_TAG_CACHE
        keys = tuple(reg._tag_renderers.keys()) if hasattr(reg, "_tag_renderers") else ()
        sig = (id(reg), keys)
        if _REGISTERED_TAG_CACHE is not None and _REGISTERED_TAG_CACHE[0] == sig:
            return _REGISTERED_TAG_CACHE[1]
        names = list(keys)
        _REGISTERED_TAG_CACHE = (sig, names)
        return names
    except Exception:
        return []


def _has_unclosed_registered_tag(text: str) -> bool:
    """检测文本中是否存在未闭合的插件注册标签（如 <mood>，判据同 _has_unclosed_think）。

    未闭合注册 tag 的内容若以正文/纯文本形态进 DOM，全量渲染落地时会被
    _inject_tag_cards 替换为插件卡片 → 视觉上"文字先流式出现又消失"。
    """
    if not text:
        return False
    # chunk 边界可能把 <mood> 切成半截（尾部 "<mo"）：rfind 找不到 open 会误判
    # 已闭合 → 放行生肉。宽松拦（误拦代价只是该 chunk 延迟一次渲染）。
    # [PERF] 尾锚定正则只搜尾部窗口（见 _PARTIAL_TAG_TAIL_WINDOW 注释）。
    if _PARTIAL_TAG_TAIL_RE.search(text[-_PARTIAL_TAG_TAIL_WINDOW:]):
        return True
    # [PERF] 无 '<' 即无任何协议标签，早退（流式纯文本绝大多数批次走这里）：
    # 下面的 rfind 对每个标签各扫 O(n)，无标签时纯属浪费。
    if "<" not in text:
        return False
    for tag in _registered_tag_names_safe():
        last_open = text.rfind(f"<{tag}>")
        if last_open == -1:
            continue
        if text.rfind(f"</{tag}>", last_open) == -1:
            return True
    return False


# ===== 渲染型 fence 流式静默 =====
# ```echarts / ```mermaid / ```html / ```widget（及插件注册 fence lang）闭合后
# 由全量渲染分发为图表/卡片。半截 fence 的代码若以生肉形式增量注入 DOM，
# 观感是"代码流式打出来、fence 闭合后被替换消失"（与 think/mood 泄漏同族）。
# 未闭合期间静默累积，闭合后由全量渲染落地（chart-streaming 骨架/真图）。
_CHART_FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*([\w+.-]+)", re.MULTILINE)
# 先找围栏字面量，再校验它前面是否只有行首缩进，避免正则逐字符尝试行首锚点。
_CHART_FENCE_MARK_RE = re.compile(r"```|~~~")
_CHART_FENCE_LANGS = frozenset({"echarts", "mermaid", "html", "widget", "svg"})
# chunk 边界切开标记的半截尾巴：行尾 1-3 个反引号/波浪（可能正在写 fence 开标记）
# ⚠️ 本正则**禁止**直接对全文 search：`(?:^|\n)...$` 这类前缀分支 + 尾锚定，
# expression model 无法跳到串尾，只能从头逐位尝试，实测 390KB 文本 7.4ms/次；
# 而 _has_unclosed_chart_fence 在流式**每一批**都调它（22222 批 × 量级递增
# ≈ 数十秒主线程）。匹配只能命中串尾（$ 锚定），故只对尾部窗口匹配即严格等价。
# 窗口长度推导：换行(1) + 缩进(3) + 标记(3) + 标识(15) = 22，取 32 留余量。
_PARTIAL_FENCE_TAIL_RE = re.compile(r"(?:^|\n)[ \t]{0,3}[`~]{1,3}[a-zA-Z0-9]{0,15}$")
_PARTIAL_FENCE_TAIL_WINDOW = 32
# chunk 边界切开尾巴：行尾 <xx（可能正在写 <mood> 等协议标签）
# 同 _PARTIAL_FENCE_TAIL_RE：尾锚定正则全量 search 是 O(n) 逐位尝试，只搜尾部窗口。
# 窗口推导：最长匹配 `</` + 1 字母 + 11 字符 = 14，取 24 留余量。
_PARTIAL_TAG_TAIL_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9]{0,11}$")
_PARTIAL_TAG_TAIL_WINDOW = 24


def _text_has_protocol_tag(text: str) -> bool:
    """chunk 是否含协议块标签（think / tool / 插件注册 tag，开或闭）。

    用途：`CodeWebViewer._append_text_incremental` 的 chunk 级守卫。
    `MessageCard.append_text` 的守卫只看「累积后的 text block 是否**未闭合**」，
    闭合瞬间那一批（如 `取舍…\\n</plan>`）会被放行；而增量注入只清理
    `<think>`，于是这批文本以纯文本进 DOM，下一次全量渲染又把它变成折叠卡
    → 视觉上"思考/人格块内容在正文闪现后消失"（碎片级泄漏）。
    含标签的 chunk 一律不做纯文本注入，交全量/差量渲染处理；口径与
    `_render_inline_tail`（含 think 标签即返回空）一致。
    """
    if not text:
        return False
    # chunk 边界切开标签（尾部半截 `<pl` / `</pl`）：与 _has_unclosed_registered_tag
    # 同口径宽松拦截——残段注入正文同样是碎片泄漏，误拦代价只是该批延迟一拍渲染。
    if _PARTIAL_TAG_TAIL_RE.search(text[-_PARTIAL_TAG_TAIL_WINDOW:]):
        return True
    if "<" not in text:
        return False
    lowered = text.lower()
    for tag in ("think", "tool"):
        if f"<{tag}>" in lowered or f"</{tag}>" in lowered:
            return True
    for tag in _registered_tag_names_safe():
        if f"<{tag}>" in lowered or f"</{tag}>" in lowered:
            return True
    return False


def _is_render_fence_lang(lang: str) -> bool:
    """lang 是否会渲染成卡片/图表（内置集合 + 插件 fence 渲染器注册表）。"""
    if not lang:
        return False
    lang = lang.strip().lower()
    if lang in _CHART_FENCE_LANGS:
        return True
    try:
        from ..ui_plugin_registry import UIPluginRegistry

        return UIPluginRegistry.get_instance().get_fence_renderer(lang) is not None
    except Exception:
        return False


# ===== 按内容类型自动选渲染通道（R2）· 默认关闭 = 能力储备 =====
#
# ⚠️ 当前默认**关闭**：本区块是纯 Qt 渲染器补齐能力后的储备，不参与默认路径。
#
# 原理：纯 Qt 块级渲染器（MarkdownBlockViewer）单卡约 3 MB，QWebEngineView 约
# 40 MB（实测见 tests/perf/test_ui_memory_baseline.py），差约 13 倍。故可按内容
# 判定：普通对话卡走纯 Qt 省内存，只有 echarts / mermaid / 公式 / 图片 / 插件
# fence 才付 40 MB 走 WebEngine。
#
# 为什么默认关闭（终态，非临时措施）：
#   1. **用户明确否决画质妥协**——纯 Qt 渲染器与 WebEngine 的视觉还原度差距过大
#      （缺 echarts / mermaid / LaTeX / 图片 / 插件 fence / diff 内嵌高亮），
#      在画质上不能妥协，不接受靠切渲染器省内存。
#   2. `markdown_block_viewer.py:1` 自称「原型」，与 CodeWebViewer 的接口对齐度
#      未做系统验证。默认启用会把「只有灰度用户走的分支」变成「所有用户的默认
#      分支」，风险不配收益（#12 regression-guard 审查结论）。
#
# 启用条件（待满足后再评估）：
#   - MarkdownBlockViewer 补齐 echarts / mermaid / LaTeX / 图片 / 插件 fence
#   - 与 CodeWebViewer 的接口对齐度有测试覆盖
#
# 开关：环境变量 DRIFOX_RENDER_CHANNEL_AUTO=1 显式启用；未设置 / 其它值一律关闭。
_RENDER_CHANNEL_AUTO_ENV = "DRIFOX_RENDER_CHANNEL_AUTO"

_LATEX_BODY_RE = re.compile(r"[^\s$]")
_LATEX_INLINE_RE = re.compile(r"(?<!\$)\$[^\s$]+\$")


def _has_latex(text: str) -> bool:
    """只判断有无公式。未闭合时不对正文中的每一个字符重新尝试匹配闭符。"""
    bracket = text.find("\\[")
    if bracket >= 0 and text.find("\\]", bracket + 2) >= 0:
        return True
    if "$" not in text:
        return False
    # 块公式允许跨行和内部美元符。首尾双美元符之间有非空白、非美元字符即存在一组。
    first = text.find("$$")
    if first >= 0:
        last = text.rfind("$$")
        if first + 2 < last and _LATEX_BODY_RE.search(text, first + 2, last):
            return True
    return _LATEX_INLINE_RE.search(text) is not None


def _has_markdown_image(text: str) -> bool:
    """同一右方括号前的所有图片起点共享一次判定。"""
    start = text.find("![")
    while start >= 0:
        end = text.find("]", start + 2)
        if end < 0:
            return False
        if text.startswith("](", end):
            return text.find(")", end + 2) >= 0
        start = text.find("![", end + 1)
    return False


def _registered_fence_langs() -> Optional[frozenset]:
    """插件注册的 fence lang 集合；拿不到（registry 未加载/异常）返回 None。

    返回 None 是**故意**的：调用方据此走保守分支（判定为需要 WebEngine），
    不能与「空集合（确实没有注册任何插件 fence）」混淆 —— 插件 fence 是动态
    注册的，预扫时 registry 可能尚未加载完。
    """
    try:
        from ..ui_plugin_registry import UIPluginRegistry

        return frozenset(UIPluginRegistry.get_instance().get_all_fence_renderers().keys())
    except Exception:
        return None


# 渲染通道 reason 打点开关：默认 DEBUG（零噪音）；排查时设
# DRIFOX_RENDER_REASON=1 → INFO 输出，无需改全局日志级别。
_RENDER_REASON_LOG = os.environ.get("DRIFOX_RENDER_REASON", "").strip().lower() not in (
    "",
    "0",
    "false",
    "no",
)


def _log_render_reason(reason: str) -> None:
    """打一行渲染通道判定原因（只在判定走 WebEngine 时调用）。

    `DRIFOX_RENDER_REASON=1` → INFO，用于排查「为什么这张卡走了 WebEngine」；
    默认 DEBUG，不污染常规日志。
    """
    line = f"[render-channel] reason={reason}"
    if _RENDER_REASON_LOG:
        logger.info(line)
    else:
        logger.debug(line)


def _content_needs_webengine(content: Any) -> bool:
    """判定内容是否**必须**走 WebEngine（纯 Qt 渲染器渲染不了）。

    保守原则：任何不确定（拿不到插件表 / 内容不可解析 / 异常）一律返回 True，
    即走 WebEngine。宁可少省内存，绝不让本该正常显示的内容降级。

    ⚠️ 覆盖范围说明（#12 审查要求补充）：本函数经 ``content_to_text`` 取文本，
    **不含 tool_result 的结果体**。若工具结果里含 echarts JSON，本函数会漏判 ——
    但工具结果在纯 Qt 渲染器里本就不渲染图表（只走 ``_tool`` 卡片），属「本来就
    不渲染」而非降级，故不影响判定正确性。后续若纯 Qt 渲染器开始支持工具结果
    图表，需同步扩展本函数。

    Args:
        content: 待渲染内容（str，或 content blocks 列表）。

    Returns:
        True = 必须走 WebEngine；False = 纯 Qt 渲染器可胜任。
    """
    if content is None:
        _log_render_reason("invalid_type")
        return True
    if isinstance(content, list):
        # content blocks：只认得 text 块的降级判定——list 中出现任何「非 text」
        # 元素（图片/自定义/思考/工具结果/落盘图片引用，乃至未来新增类型）即保守
        # 返 True。枚举永远会漏新类型，「认不全就走 WebEngine」对未来自动保守。
        # 注：image_ref 本应由 revive_vision_image_refs 恢复成 data:image 才进渲染，
        # 原样进 content_to_markdown 会落空；此处返 True 是冗余保护而非渲染必需。
        for block in content:
            if not (isinstance(block, dict) and block.get("type") == "text"):
                _log_render_reason("nontext_block")
                return True
        try:
            from ..dependencies import engine_messages

            text = engine_messages.content_to_text(content) or ""
        except Exception:
            _log_render_reason("text_extract_error")
            return True
        if not isinstance(text, str):
            _log_render_reason("text_extract_error")
            return True
        if not text:
            # list 非空但仅取文本为空（tool_result 等块被丢弃）→ 仍有可渲染内容，
            # 保守走 WebEngine；空列表无内容可降级，与空 str 同语义走 Qt
            if content:
                _log_render_reason("empty_text")
                return True
            return False
    elif isinstance(content, str):
        text = content
    else:
        _log_render_reason("invalid_type")
        return True

    if not text:
        # 空内容没有可降级的东西（仅 str 路径能到这里）
        return False

    # 旧历史也会把思考和工具作为协议文本保存。简洁模式的分组、摘要和展开态由网页插件绘制。
    if "<think>" in text or "<tool>" in text:
        _, outside_fences = _extract_fenced_code(text)
        if "<think>" in outside_fences or "<tool>" in outside_fences:
            _log_render_reason("activity_markup")
            return True

    # 插件注册的 fence lang：拿不到表 → 保守
    plugin_langs = _registered_fence_langs()
    if plugin_langs is None:
        _log_render_reason("plugin_fence_not_ready")
        return True

    # 渲染型 fence（内置 echarts/mermaid/html/widget/svg + 插件注册）
    for m in _CHART_FENCE_OPEN_RE.finditer(text):
        lang = (m.group(2) or "").strip().lower()
        if not lang:
            continue
        if lang in _CHART_FENCE_LANGS or lang in plugin_langs:
            _log_render_reason(f"fence:{lang}")
            return True
        # 插件表可能滞后注册（热加载时序）：动态查询兜底
        try:
            if _is_render_fence_lang(lang):
                _log_render_reason(f"fence:{lang}")
                return True
        except Exception:
            _log_render_reason(f"fence:{lang}")
            return True

    # LaTeX 公式
    if _has_latex(text):
        _log_render_reason("latex")
        return True

    # markdown 正文图片
    if _has_markdown_image(text):
        _log_render_reason("image")
        return True

    return False


def _auto_render_channel_enabled() -> bool:
    """是否启用「按内容类型自动选渲染通道」。

    **默认关闭**（见本区块头部注释：用户否决画质妥协，等 MarkdownBlockViewer
    能力补齐 + 接口对齐度测试落地后再评估启用）。

    环境变量 DRIFOX_RENDER_CHANNEL_AUTO：
      "1"/"true"/"on"/"yes" → 启用
      其它 / 未设置          → 关闭，退回原「全局二值开关」行为
    """
    import os

    raw = os.environ.get(_RENDER_CHANNEL_AUTO_ENV)
    if raw is None:
        return False
    return raw.strip().lower() in ("1", "true", "on", "yes")


def _should_use_qt_renderer(content: Any, streaming: bool = False) -> bool:
    """建 viewer 前的通道决策：True = 纯 Qt 渲染器，False = WebEngine。

    ⚠️ 流式时序问题（本机制最大的风险点）：流式期间内容是**增量增长**的，
    预扫发生在流式结束前则内容不全 —— 例如 echarts fence 还没流式出来就被
    判为「不需要 WebEngine」，等 fence 到达时已选了纯 Qt 通道，图表永久降级。
    故 ``streaming=True`` 时**一律走 WebEngine**（保守），只在内容已完整的
    场景（历史会话加载 / 内容整体替换 / 流式已结束）才启用自动判定。
    代价：本轮新产生的卡片不享受省内存收益，但历史会话（占绝大多数卡片）
    享受，且绝不会有内容被错误降级。

    优先级（显式强制 > 自动判定 > 内容判定）：
      1. ``DRIFOX_QT_RENDERER=1`` 是**用户显式强制**开关，直接走纯 Qt —— 它
         优先于自动判定，否则测试 / 排障场景下这个强制开关会被内容判定覆盖。
      2. 自动通道未启用（``DRIFOX_RENDER_CHANNEL_AUTO`` 未设为 1，**默认即关闭**）
         → 退回原行为（只看 ``_qt_renderer_enabled()``），判定函数不被调用。
      3. 流式期间 → 保守走 WebEngine（内容不全，见上）。
      4. 内容需要 WebEngine → 走 WebEngine；否则纯 Qt。

    Args:
        content: 待渲染内容（str 或 content blocks 列表）。
        streaming: 卡片是否处于流式输出中。True 时强制走 WebEngine。
    """
    import os

    # ① 用户显式强制：优先于一切自动判定（DRIFOX_QT_RENDERER=1 是排障/测试开关）
    if os.environ.get("DRIFOX_QT_RENDERER") == "1":
        return True
    if not _auto_render_channel_enabled():
        return _qt_renderer_enabled()
    if streaming:
        # 内容不全，漏判风险不可接受 → 保守走 WebEngine
        _log_render_reason("streaming")
        return False
    if _content_needs_webengine(content):
        return False
    return True


class LiveFenceScan:
    """只复用换行处且所有围栏已配对的前缀。未闭合段仍从开栏之前重新判定。"""

    __slots__ = ("_closed",)

    def __init__(self):
        self._closed = ""

    def scan(self, text: str) -> tuple[int, bool]:
        if not text.startswith(self._closed):
            self._closed = ""
        offset = len(self._closed)
        if offset == len(text):
            return -1, False
        if text.find("~~~", offset) < 0 and text.find("```", offset) < 0:
            pos, inside = -1, False
        else:
            # 围栏状态只取决于含标记的行。长代码块在下一个标记到达前，
            # 不切片和正则遍历整段正文。保留最后一个标记所在的完整行供缩进、语言判定。
            limit = len(text)
            if limit - offset >= 1024:
                last = max(text.rfind("```", offset), text.rfind("~~~", offset))
                newline = text.find("\n", last)
                if newline >= 0:
                    limit = newline + 1
            pos, inside = _scan_chart_fences(text[offset:limit])
        # 必须等到整行确定。分包可能补上语言名、另一个反引号或闭合行。
        if not inside:
            if text.endswith("\n"):
                self._closed = text
            elif len(text) - offset >= 1024:
                # 分包可能始终停在半行。跳过不含围栏的尾行时，前一行仍在栏外。
                # 隔一段再更新，避免每个 token 都复制长前缀。
                end = text.rfind("\n", offset) + 1
                if end > offset and not _CHART_FENCE_MARK_RE.search(text, end):
                    self._closed = text[:end]
        return (offset + pos if pos >= 0 else -1), inside


def _has_unclosed_chart_fence(text: str, *, fences: LiveFenceScan | None = None) -> bool:
    """检测文本是否停在未闭合的渲染型 fence（图表/卡片类）内部。

    fence 开闭按行首 ``` / ~~~ 判定（与 _extract_fenced_code 同语义）。
    普通代码块（python/js 等）流式生肉显示是预期行为，不在本检测范围。
    """
    # chunk 边界可能把 fence 开标记切成半截（尾部 "```e" 或 "``"）：状态机
    # 匹配不到完整 lang 会误判闭合 → 放行生肉。宽松拦，代价同上。
    # [PERF] 只搜尾部窗口（见 _PARTIAL_FENCE_TAIL_WINDOW 注释）：该正则尾锚定，
    # 命中位置必在串尾，全量 search 与窗口 search 语义严格等价，但前者是 O(n)
    # 逐位回溯（390KB 7.4ms/次），后者 O(1)。
    partial_tail = _PARTIAL_FENCE_TAIL_RE.search(text[-_PARTIAL_FENCE_TAIL_WINDOW:])
    if partial_tail and partial_tail.group().strip() not in ("```", "~~~"):
        return True
    if "```" not in text and "~~~" not in text:
        return False
    chart_pos, inside = fences.scan(text) if fences is not None else _scan_chart_fences(text)
    # 单独三个围栏符也可能是新开栏。已经配对的闭合行则立即撤掉占位。
    return chart_pos >= 0 or (inside and partial_tail is not None)


def _matches_fence_indent(text: str, opening: int, line_start: int, start: int) -> bool:
    """允许顶格闭栏，或与开栏相同的缩进。示例中额外缩进的围栏仍属于正文。"""
    if line_start == start:
        return True
    if opening < 0:
        return False
    indent = text.rfind("\n", 0, opening) + 1
    return text[indent:opening] == text[line_start:start]


def _fence_line_marks(text: str, offset: int = 0):
    """逐行返回行首、首个围栏候选和换行位置。分别保留两种标记的下标，避免反复搜索长尾。"""
    ticks = text.find("```", offset)
    waves = text.find("~~~", offset)
    while ticks >= 0 or waves >= 0:
        pos = ticks if waves < 0 or 0 <= ticks < waves else waves
        end = text.find("\n", pos)
        yield text.rfind("\n", 0, pos) + 1, pos, end
        if end < 0:
            return
        if 0 <= ticks < end:
            ticks = text.find("```", end + 1)
        if 0 <= waves < end:
            waves = text.find("~~~", end + 1)


def _scan_chart_fences(text: str) -> tuple[int, bool]:
    """返回未闭合渲染围栏的起点，以及是否仍在任意围栏内。"""
    marker = ""
    open_pos = -1
    lang = ""
    for line_start, start, end in _fence_line_marks(text):
        if line_start != start and not text[line_start:start].isspace():
            continue
        stripped = text[start : end if end >= 0 else None].strip()
        if not marker:
            open_pos = start
            opening = _CHART_FENCE_OPEN_RE.match(stripped)
            if opening:
                marker, lang = opening.groups()
            else:
                bare = _FENCE_MARKER_RE.match(stripped)
                assert bare is not None  # 候选已由 _fence_line_marks 验证。
                marker, lang = bare.group(), ""
        elif stripped == marker and _matches_fence_indent(text, open_pos, line_start, start):
            marker = ""
    # 闭合围栏的语言不影响结果。只为最后仍打开的围栏查询一次当前插件注册表。
    chart_pos = open_pos if marker and lang and _is_render_fence_lang(lang) else -1
    return chart_pos, bool(marker)


def _contains_render_fence(text: str) -> bool:
    """文本里是否出现渲染型 fence 开栏行（```echarts / ```widget …）。

    用途：流式「全量渲染落地后回补新增文本」的守卫（见
    CodeWebViewer._push_unrendered_tail_text）——快照停在围栏之前时，extra
    可能整段是围栏源码，以纯文本回补会把源码裸露到正文。闭合行不带 lang，
    不会被 _CHART_FENCE_OPEN_RE 命中。
    """
    if not text or ("```" not in text and "~~~" not in text):
        return False
    return any(_is_render_fence_lang(m.group(2)) for m in _CHART_FENCE_OPEN_RE.finditer(text))


def _first_unclosed_chart_fence_pos(md: str) -> int:
    """第一个未闭合渲染型 fence 的开标记起始偏移（无 → -1）。

    差量 tail 行内渲染的截断基准：未闭合 fence 起点之前的正文照常行内
    渲染，fence 起点之后静默（与 _tail_before_unclosed_block 的 tag/think
    截断同语义，防 updateContentAppend 删增量节点时连带丢失正文）。
    """
    if "```" not in md and "~~~" not in md:
        return -1
    return _scan_chart_fences(md)[0]


def _last_para_break_outside_fence(md: str) -> int:
    """最后一个不在 fence 内部的 ``\n\n`` 偏移（无 → -1）。

    差量基线推进点若落进未闭合 fence 内部，后续差量切片起点就在 fence 内，
    切片内的 fence 状态机（从外判起）会把内部代码行当普通段落产出 → 图表
    源码以生肉段流入正文。stable 永不越过未闭合 fence 起点。
    """
    if "```" not in md and "~~~" not in md:
        return md.rfind("\n\n")
    marker = ""
    last = -1
    i = 0
    n = len(md)
    while i < n:
        if i == 0 or md[i - 1] == "\n":
            # 行首：判定 fence 开闭
            j = i
            while j < n and md[j] in " \t":
                j += 1
            if opening := _FENCE_MARKER_RE.match(md, j):
                if not marker:
                    marker = opening.group()
                else:
                    end = md.find("\n", opening.end())
                    if i == j and md[j : end if end >= 0 else n].rstrip() == marker:
                        marker = ""
                i = opening.end()
                continue
        if not marker and md.startswith("\n\n", i):
            last = i
            i += 2
            continue
        i += 1
    return last


# 图表 / 公式容器 id（内容指纹派生）：差量重复守卫的比对口径
_CHART_CONTAINER_ID_RE = re.compile(r'id="((?:echart|mmd|ktx)-[0-9a-zA-Z_-]+)"')

def _chart_ids_in(html: str) -> frozenset[str]:
    """提取 HTML 内图表/公式容器 id 集合（差量重复守卫用）。

    id 由内容 sha1 派生（`echart-<hash>` / `mmd-<hash>` / `ktx-<hash>` /
    `echart-tool-<hash>`），内容相同即同 id。差量产物与稳定区已渲染产物
    出现同 id 时，说明同一图表将在 DOM 里存在两份。
    """
    if not html or "id=" not in html:
        return frozenset()
    return frozenset(m.group(1) for m in _CHART_CONTAINER_ID_RE.finditer(html))

def _last_closed_fence_end(md: str) -> int:
    """最后一个**已闭合**代码 fence 的结束偏移（闭合行换行之后；无 → -1）。

    用途：差量基线推进点下限。fence 是原子块——闭合即内容定型，渲染一次
    就不该再作为"新闭合段"产出。

    为什么必须越过它：`_last_para_break_outside_fence` 为保证推进点不落进
    fence 内部，只能停在**最后一个 fence 外空行**。当 md 尾部正好是闭合
    fence（`...\\n\\n````echarts ... ``` ``，fence 后暂无空行）时，该空行在
    fence 起点之前 → 基线停在 fence 前 → 下一轮差量把**已渲染过的** fence
    当新段再产出一遍：DOM 里旧图表节点（非增量节点，append 不会移除）与新
    图表节点并存，用户可见「流式期间图表出现两遍，结束全量渲染才变一个」。
    """
    if "```" not in md and "~~~" not in md:
        return -1
    marker = ""
    last_end = -1
    i = 0
    n = len(md)
    while i < n:
        if i == 0 or md[i - 1] == "\n":
            j = i
            while j < n and md[j] in " \t":
                j += 1
            if opening := _FENCE_MARKER_RE.match(md, j):
                if not marker:
                    marker = opening.group()
                else:
                    end = md.find("\n", opening.end())
                    if i == j and md[j : end if end >= 0 else n].rstrip() == marker:
                        marker = ""
                        last_end = end + 1 if end >= 0 else n
                i = opening.end()
                continue
        i += 1
    return last_end

def _last_closed_proto_tag_end(md: str) -> int:
    """最后一个**已闭合**协议标签（``</tool>`` / ``</think>``）结束之后的偏移（无 → -1）。

    用途：差量基线推进点下限。协议块内部空行（工具 result/args 文本几乎必含）
    不得成为推进点，否则 tail 从块中间开始、永带闭合标签残片。
    """
    best = -1
    for _tag in ("</tool>", "</think>"):
        _p = md.rfind(_tag)
        if _p != -1:
            _e = _p + len(_tag)
            if _e > best:
                best = _e
    return best


def _compute_stream_stable_len(md: str) -> int:
    """全量渲染落地后的差量基线推进点（`_stable_md_len` 的新值）。

    = max(最后段落边界(代码 fence 外), 最后闭合协议标签结束)。

    🐛 为什么必须钳协议块边界（2026-10-25「长回复流式反复闪烁 + 更新失效」）：
    旧实现只取 `_last_para_break_outside_fence`，工具 result 内部空行被当段落
    边界 → stable 切进 ``<tool>`` 块中间 → tail = md[stable:] 永带 ``</tool>``
    残片 → `_perform_update` 降载分支（tail 含协议标签让位全量）每次都让位 →
    每次工具完成 ~300ms 内连发第二次 save/restore 整页替换（闪烁 + 打字机
    中断，观感即「流式更新失效 + 反复闪」）。钳到闭合标签后 tail 起点必在
    完整协议块之外，每工具完成仅保留设计内的 1 次全量。

    含未闭合协议块时返回 0（语义 = 不推进；调用点原守卫
    `_has_unclosed_think_or_tool` 的兜底等价，收敛到纯函数内聚）。
    """
    if _has_unclosed_think_or_tool(md):
        return 0
    _last_break = _last_para_break_outside_fence(md)
    _candidate = _last_break + 2 if _last_break != -1 else 0
    _proto_end = _last_closed_proto_tag_end(md)
    if _proto_end > _candidate:
        _candidate = _proto_end
    # 已闭合 fence 也是稳定区：不越过它 → 下一轮差量重复产出（图表两份）
    _fence_end = _last_closed_fence_end(md)
    return _fence_end if _fence_end > _candidate else _candidate


# ── 方案 D：data-order 统一排序 ──────────────────────────────────
# 根因（Bug B 复发的第三条路径）：JS 直接注入 #tool-content 的工具块
# （_inject_tool_streaming_html 流式块 / append_tool_result 完成块 /
# save-restore 恢复块）不在 #content-placeholder 中，reorganizeContent 的
# getPos 查不到 posMap → 返回 1e9 → 排序时恒沉底 → 折叠框内"所有思考在前、
# 所有工具在后"，与实际到达顺序不符。
# 修复：给 JS 注入的工具块设 data-order 属性。data-order = 工具调用锚点之前
# 的 think/tool 块计数 + 同锚点多工具启动序号细分 —— 与 reorganizeContent 的
# posMap（blocks 序号，不含 text 块）**同尺度**，保证 JS 注入块与 markdown
# 渲染块可以混合比较排序而不冲突。
_THINK_TOOL_TYPES = ("reasoning", "tool_result")


def _count_think_tool_prefix(content: Any, up_to: int) -> int:
    """统计 _content_data[0:up_to] 中 think/tool 块的数量（data-order 基准值）。

    与 reorganizeContent 的 posMap 语义一致：只计可迁移到"工具与思考"区的块
    （reasoning / tool_result），text 等正文块不计数。
    """
    if not isinstance(content, list):
        return 0
    count = 0
    for b in content[:up_to]:
        if isinstance(b, dict) and b.get("type") in _THINK_TOOL_TYPES:
            count += 1
    return count


def _iter_think_segments(md_text: str) -> list[tuple[int, str, bool]]:
    """按 `_inject_think_cards` 同样的切分规则，列出消息内的思考块。

    Returns:
        ``[(ordinal, content, closed)]`` —— ordinal 与 DOM 上的
        ``data-flip-key="think-{n}"`` 一致（流式态与完成态共用同一序号，见
        `_render_think_block`），closed 表示 ``</think>`` 已闭合。
    """
    out: list[tuple[int, str, bool]] = []
    i = 0
    ordinal = 0
    while i < len(md_text):
        start_idx = md_text.find("<think>", i)
        if start_idx == -1:
            break
        think_start = start_idx + len("<think>")
        next_think = md_text.find("<think>", think_start)
        search_end = next_think if next_think != -1 else len(md_text)
        end_idx = md_text.rfind("</think>", think_start, search_end)
        if end_idx != -1:
            content = md_text[think_start:end_idx]
            if content.strip():
                out.append((ordinal, content, True))
                ordinal += 1
            i = end_idx + len("</think>")
        else:
            content = md_text[think_start:search_end]
            if content.strip():
                out.append((ordinal, content, False))
                ordinal += 1
            i = search_end
    return out


def _inject_think_cards(md_text: str, completed: bool = True, compact: bool = False) -> str:
    return _inject_numbered_think_cards(md_text, completed, compact, 0)[0]


def _inject_numbered_think_cards(md_text: str, completed: bool, compact: bool, first_ordinal: int) -> tuple[str, int]:
    """注入思考框HTML。

    关键逻辑：<think> 匹配到下一个 <think> 之前的最后一个 </think>，
    避免流式输出时多个 </think> 导致内容泄露。
    """
    parts = []
    i = 0
    # 消息内思考块序号：作为 FLIP 位置键（data-flip-key），流式态与完成态共用，
    # 结束态重排时 FLIP 才能把"第 N 个思考块"的位移补间成动画。
    think_ordinal = first_ordinal
    while i < len(md_text):
        start_idx = md_text.find("<think>", i)
        if start_idx == -1:
            # 🐛 防御：无 `<think>` 开头的段（历史上被差量切碎的产物 `段2</think>`）
            # 清理孤立 </think>，避免思考内容以普通正文泄漏（<p>内容</think></p>）。
            parts.append(md_text[i:].replace("</think>", ""))
            break
        parts.append(md_text[i:start_idx])

        think_start = start_idx + len("<think>")

        # 确定搜索边界：到下一个 <think> 或文本结尾
        next_think = md_text.find("<think>", think_start)
        search_end = next_think if next_think != -1 else len(md_text)

        # 在边界内查找最后一个 </think>（处理多个 </think> 的情况）
        end_idx = md_text.rfind("</think>", think_start, search_end)

        if end_idx != -1:
            content = md_text[think_start:end_idx]
            if content.strip():
                parts.append(_render_think_block(content, completed=True, compact=compact, flip_idx=think_ordinal))
                think_ordinal += 1
            # 空思考块跳过渲染，避免页面末尾遗留空折叠框
            i = end_idx + len("</think>")
        else:
            # 未闭合：内容截取到边界处，避免吞掉后续 <think>
            content = md_text[think_start:search_end]
            if content.strip():
                # 🐛 completed=True（历史 / 已完结消息）时未闭合段必须按完成态
                # 折叠渲染：流式态产物带 data-streaming="true"，会触发
                # _updateToolSectionHeader 的「流式新工具自动展开」把历史卡
                # 刚折叠的工具区永久翻开（历史序列化截断出未闭合 <think>
                # 很常见，2026-10-29「历史卡不自动折叠」根因之一）。
                parts.append(
                    _render_think_block(content, completed=completed, compact=compact, flip_idx=think_ordinal)
                )
                think_ordinal += 1
            # 空且未闭合也跳过
            i = search_end
    return "".join(parts), think_ordinal - first_ordinal


def _render_tag_block(tag: str, content: str, completed: bool, compact: bool = False) -> str:
    """单个已注册标签 → 插件渲染器 HTML。

    渲染器缺失或失败时返回空串：内联标签通常是人格内心独白类内容
    （如 <mood>），回退原文会把本应隐藏的内容泄漏到正文，丢弃比泄漏安全。
    """
    if not content.strip():
        return ""
    try:
        from ..ui_plugin_registry import UIPluginRegistry

        info = UIPluginRegistry.get_instance().get_tag_renderer(tag)
    except Exception:
        info = None
    if info is None:
        return ""
    try:
        html = info.render_func(content, {"tag": tag, "completed": completed, "compact": compact})
        return f'<div class="plugin-tag-block" data-tag="{escape(tag)}">{html}</div>'
    except Exception as e:
        logger.warning(f"[message_card] 标签渲染器 <{tag}> 失败: {e}")
        return ""


def _inject_tag_cards(md_text: str, completed: bool = True, compact: bool = False) -> str:
    """注入插件注册的内联标签卡片（<tag>...</tag> → 插件 render_func 的 HTML）。

    标签集合来自 UIPluginRegistry 的 tag renderer 注册表（如 assistant_hub
    人格的 <mood> 内心独白）。无注册标签时零开销直通；切分策略与
    _inject_think_cards 一致：open 到「下一个 open 前的最后一个 close」，
    未闭合按流式态透传给渲染器自行降级。
    """
    try:
        from ..ui_plugin_registry import UIPluginRegistry

        tag_names = UIPluginRegistry.get_instance().get_registered_tag_names()
    except Exception:
        return md_text
    if not tag_names:
        return md_text

    # 逐标签切分：已注册标签整体替换为渲染结果，剩余文本原样保留
    result = md_text
    for tag in tag_names:
        open_tag, close_tag = f"<{tag}>", f"</{tag}>"
        if open_tag not in result and close_tag not in result:
            continue
        parts: List[str] = []
        i = 0
        while i < len(result):
            start = result.find(open_tag, i)
            if start == -1:
                # 防御：无 open 的段清理孤立 close（流式半截产物）
                parts.append(result[i:].replace(close_tag, ""))
                break
            parts.append(result[i:start])
            t0 = start + len(open_tag)
            nxt = result.find(open_tag, t0)
            search_end = nxt if nxt != -1 else len(result)
            close = result.rfind(close_tag, t0, search_end)
            if close != -1:
                parts.append(_render_tag_block(tag, result[t0:close], True, compact))
                i = close + len(close_tag)
            else:
                parts.append(_render_tag_block(tag, result[t0:search_end], False, compact))
                i = search_end
        result = "".join(parts)
    return result


# 历史渲染"重负载字段"每块上限 (result, diff, echarts)。
# 2026-09-09 内存治理：大会话卡 HTML 达 120~473KB，大头是工具块 diff/echarts。
_HISTORY_TOOL_CAPS = (800, 3000, 8000)

def find_tool_segment_by_call_id(md_text: str, tool_call_id: str) -> str | None:
    """从渲染源 markdown 中定位指定 tool_call_id 的 <tool> 协议段。

    折叠块懒注入用：折叠态 body 只留空占位（见 render_helpers.render_tool_block
    的 lazy_body），展开时用本函数找回该块的原始协议文本，重新渲染出内容注入。

    fence 内的 <tool> 是代码示例，先经哨兵摘除再扫，避免命中假块；
    tool_call_id 取段内最后一个字段行匹配（与 _render_tool_block_content 的
    "字段行取最后匹配"口径一致）。
    """
    if not md_text or not tool_call_id:
        return None
    try:
        _fences, safe_md = _extract_fenced_code(md_text)
    except Exception:
        safe_md = md_text
    i = 0
    while True:
        start = safe_md.find("<tool>", i)
        if start == -1:
            return None
        end = safe_md.find("</tool>", start + len("<tool>"))
        if end == -1:
            return None
        i = end + len("</tool>")
        # 不复制前面的大段结果。只有包含目标字面量的块才需要核对最后一个 ID 字段。
        if safe_md.find(tool_call_id, start, i) == -1:
            continue
        marker = safe_md.find("\ntool_call_id:", start, i)
        if marker == -1:
            continue
        ids = _TOOL_ID_PATTERN.findall(safe_md, marker + 1, i)
        if ids and ids[-1].strip() == tool_call_id:
            return safe_md[start:i]


def _tool_fields(content: str) -> tuple[dict[str, tuple[int, int]], bool, str | None]:
    """按行首定位字段。换行字面量让正则直接跳过大段参数、日志和 diff。"""
    positions = {}
    success = call_id = None
    pos = 0
    while True:
        candidate = _NEXT_FIELD_PATTERN.search(content, pos)
        if field := _TOOL_FIELD_PATTERN.match(content, pos):
            # 同时记录紧邻的下个字段，提取 diff 和 echarts 时不必复制并重新扫描余文。
            end = candidate.start() if candidate else len(content)
            positions[field.group().rstrip(": \t\n")] = (pos, end)
            # 空字段的值可能跨行。与各自 finditer 一样，不重复匹配已被同类字段消费的行。
            if content.startswith("success:", pos) and (success is None or pos >= success.end()):
                success = _TOOL_SUCCESS_PATTERN.match(content, pos) or success
            elif content.startswith("tool_call_id:", pos) and (call_id is None or pos >= call_id.end()):
                call_id = _TOOL_ID_PATTERN.match(content, pos) or call_id
        if candidate is None:
            break
        pos = candidate.start() + 1
    ok = success is None or success.group(1).strip().lower() == "true"
    return positions, ok, call_id.group(1).strip() if call_id else None


# 保留小工具块的重绘命中率，长结果和展开后的 HTML 共享 4 MiB。
@render_cache(maxsize=64, max_bytes=4 * 1024 * 1024)
def _render_tool_block_content(
    content: str, compact: bool = False, heavy_caps=None, lazy_body: bool = False, body_only: bool = False
) -> str:
    """
    渲染工具块内容为HTML。

    Args:
        content: 原始 tool 块标记文本
        compact: 简洁模式标志，True 则工具块默认折叠，False 默认展开
        lazy_body: 折叠态 body 只输出空占位（内容不构造，省 DOM 内存）
        body_only: 只返回 body 内部 HTML（懒注入时取展开内容用）

    解析格式：
    <tool>
    name: xxx
    args: {JSON}  <- 可能跨行，需要正确处理嵌套 JSON
    result: xxx   <- 可能跨行
    success: true
    tool_call_id: xxx
    </tool>
    """
    tool_name = ""
    content = content.strip()

    # ========== 解析 name（行首匹配保持） ==========
    name_match = _TOOL_NAME_PATTERN.search(content)
    name_end = name_match.end() if name_match else 0
    if name_match:
        tool_name = name_match.group(1).strip()

    _field_positions, tool_success, tool_call_id = _tool_fields(content)

    # ========== 解析 args（定位从 name 之后开始） ===========
    args_start = content.find("args:", name_end)
    result_search_start = 0  # 默认值
    tool_args_str = ""

    parsed_args = None
    if args_start != -1:
        brace_start = content.find("{", args_start)
        if brace_start != -1:
            # 完整参数直接解码。多行 JSON 的字符串内不能出现未转义换行，可先尝试 result 行界。
            args_end = content.find("\n", brace_start)
            if args_end == -1:
                args_end = len(content)
            candidate = content[brace_start:args_end].rstrip()
            if not candidate.endswith("}"):
                boundary = content.find("\nresult:", args_end)
                if boundary != -1:
                    args_end = boundary
                    candidate = content[brace_start:args_end].rstrip()
            if candidate.endswith("}"):
                try:
                    parsed_args = json.loads(candidate)
                    result_search_start = args_end
                except json.JSONDecodeError:
                    pass
        if brace_start != -1 and parsed_args is None:
            # 同一行混有其它字段、格式异常或尚未闭合时保留原有容错路径。
            depth = 0
            i = brace_start
            in_string = False

            while i < len(content):
                c = content[i]

                # 字符串内不计入深度
                if in_string:
                    if c == "\\":
                        i += 2
                        continue
                    elif c == '"':
                        in_string = False
                    i += 1
                    continue

                if c == '"':
                    in_string = True
                    i += 1
                    continue

                if c == "{" or c == "[":
                    depth += 1
                elif c == "}" or c == "]":
                    depth -= 1
                    if depth == 0:
                        tool_args_str = content[brace_start : i + 1]
                        result_search_start = i + 1
                        break
                i += 1

            # 如果没有找到闭合（JSON 不完整），取已接收的部分
            if not tool_args_str and brace_start >= 0:
                tool_args_str = content[brace_start:]
                result_search_start = i
        elif brace_start == -1:
            line = content[args_start:].split("\n", 1)[0]
            tool_args_str = line[args_start + 5 :].strip()
            result_search_start = args_start + len(line)
    else:
        # 没有找到 args:，尝试直接解析整个 JSON 对象（从 name 之后开始）
        brace_start = content.find("{", name_end)
        if brace_start >= 0:
            tool_args_str = content[brace_start:]

    # ── 形态短路（inline / none）：无 body、不渲染结果，result/diff/echarts 免解析 ──
    # read/glob/list 这类 render_mode="inline" 的块只出单行 header（无折叠、无 body、
    # 无结果内容），"none" 干脆不渲染。旧流程仍要先把 result / diff(几十 KB) /
    # echarts 全解析一遍才在 render_tool_block 里发现形态，这段解析纯浪费。
    try:
        from ..dependencies import tools_registry

        _render_mode_fast = tools_registry().get_render_mode(tool_name)
    except Exception:
        _render_mode_fast = ""
    if _render_mode_fast == "none":
        return ""
    if _render_mode_fast == "inline":
        if parsed_args is not None:
            _quick_args = parsed_args
        elif tool_args_str:
            try:
                _quick_args = json.loads(tool_args_str)
                if not isinstance(_quick_args, dict):
                    _quick_args = {}
            except json.JSONDecodeError:
                _quick_args = _extract_args_by_regex(tool_args_str)
        else:
            _quick_args = _extract_args_by_regex(content)
        # 预览是单行文案：参数里的换行转字面量，避免撑破单行布局
        for _k, _v in list(_quick_args.items()):
            if isinstance(_v, str):
                _quick_args[_k] = _v.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")
        return _render_inline_tool(
            tool_name=tool_name,
            tool_args=_quick_args,
            success=tool_success,
            tool_call_id=tool_call_id,
        )

    # ========== 解析 result（定位从 args JSON 闭合之后开始） ==========
    # result 终点 = 各字段最后匹配位置的最小值（须在 result 之后）；
    # 全 -1（无后续字段）时取到块尾（保留兜底）。
    _result_start = content.find("result:", result_search_start)
    _result_end = len(content)
    for _fpos, _ in _field_positions.values():
        if _fpos > _result_start:
            _result_end = min(_result_end, _fpos)
    if _result_start >= 0:
        tool_result = content[_result_start + 7 : _result_end].strip()
    else:
        tool_result = ""

    diff_content = echarts_content = ""
    if bounds := _field_positions.get("diff"):
        diff_content = content[bounds[0] + len("diff:") : bounds[1]].strip()
    if bounds := _field_positions.get("echarts"):
        echarts_content = content[bounds[0] + len("echarts:") : bounds[1]].strip()

    # ========== 解析 args JSON 为字典 ==========
    if parsed_args is not None:
        args_dict = parsed_args
    elif tool_args_str:
        # 1. 尝试完整 JSON 解析
        try:
            args_dict = json.loads(tool_args_str)
            if not isinstance(args_dict, dict):
                args_dict = {}
        except json.JSONDecodeError:
            # JSON 解析失败，可能是因为不完整，尝试智能修复
            fixed_args_str = tool_args_str.strip()
            # 如果是未闭合，尝试补全括号
            if fixed_args_str.startswith("{") and not fixed_args_str.endswith("}"):
                fixed_args_str += "}"
                try:
                    args_dict = json.loads(fixed_args_str)
                    if not isinstance(args_dict, dict):
                        args_dict = {}
                except json.JSONDecodeError:
                    # 补全后还是失败，再尝试正则提取
                    args_dict = _extract_args_by_regex(tool_args_str)
            else:
                # JSON 解析失败，尝试使用正则提取参数
                args_dict = _extract_args_by_regex(tool_args_str)
    else:
        # 没有 args，尝试从整个 content 中提取参数
        args_dict = _extract_args_by_regex(content)

    # 历史工具 diff 缺失时的 fallback（从参数重建）：仅 edit 工具的
    # operations/anchor/lines 参数结构支持重建，由注册声明 metadata["reconstruct_diff"] 驱动
    if not diff_content and _reg_metadata_flag(tool_name, "reconstruct_diff"):
        fpath = args_dict.get("file_path") or args_dict.get("path") or ""
        if fpath:
            ops = args_dict.get("operations", [])
            if ops and isinstance(ops, list):
                pseudo = [f"--- {fpath}", f"+++ {fpath}"]
                for op in ops:
                    if isinstance(op, dict):
                        t = op.get("op", "replace")
                        a = op.get("anchor", "")
                        ln = op.get("lines")
                        if t == "delete":
                            pseudo.append(f"@@ -1 +1 @@ delete at {a}")
                            pseudo.append("- <deleted>")
                        elif ln:
                            pseudo.append(f"@@ -1 +1 @@ {t} at {a}")
                            for l in ln:
                                pseudo.append(f"+{l}")
                    elif isinstance(op, str):
                        pseudo.append("@@ -1 +1 @@")
                        pseudo.append(f"+{op}")
                diff_content = "\n".join(pseudo)

    # 转义参数中的换行符（参数预览和表格不支持多行显示）
    for key in args_dict:
        if isinstance(args_dict[key], str):
            args_dict[key] = args_dict[key].replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")
    # ── 历史渲染重负载治理（heavy_caps 仅历史卡传入）──
    if heavy_caps:
        _r_cap, _d_cap, _e_cap = heavy_caps
        if _r_cap and len(tool_result) > _r_cap:
            tool_result = tool_result[:_r_cap] + " …[结果过长，已省略 " + str(len(tool_result) - _r_cap) + " 字符]"
        if _d_cap and len(diff_content) > _d_cap:
            diff_content = diff_content[:_d_cap] + " …[diff 过长，已省略 " + str(len(diff_content) - _d_cap) + " 字符]"
        if _e_cap and len(echarts_content) > _e_cap:
            echarts_content = ""
    return render_tool_block(
        tool_name,
        args_dict,
        tool_result,
        tool_success,
        collapsed=compact,
        tool_call_id=tool_call_id,
        diff=diff_content,
        echarts=echarts_content,
        lazy_body=lazy_body,
        body_only=body_only,
    )


def _find_string_end(s, start):
    """从 start 位置开始，找到字符串真正结束的位置

    规则：只有当引号后面紧跟 , 或 } 或 ] 或 : 时，才认为是字符串结束
    这避免了把字符串内容中的引号误认为是结束
    """
    i = start
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            # 转义序列，跳过下一个字符
            i += 2
        elif c == '"':
            # 检查后面是否是真正的分隔符
            next_i = i + 1
            # 跳过空白
            while next_i < n and s[next_i] in " \t\n\r":
                next_i += 1
            if next_i < n:
                next_c = s[next_i]
                # 只有后面是这些字符才是真正结束：, } ] 或 : (key后面的值结束时)
                if next_c in ",}:]":
                    return i
            i += 1
        else:
            i += 1
    return i


def _parse_json_partial(json_str: str) -> dict:
    """部分 JSON 解析 - 在 JSON 不完整时尽可能提取参数"""
    args = {}
    i = 0
    n = len(json_str)

    while i < n:
        c = json_str[i]

        # 跳过空白
        if c in " \t\n\r":
            i += 1
            continue

        # 期待 "key"
        if c != '"':
            i += 1
            continue

        # 解析 key
        key_end = _find_string_end(json_str, i + 1)
        key = json_str[i + 1 : key_end]
        i = key_end + 1

        # 跳过空白和冒号
        while i < n and json_str[i] in " \t\n\r:":
            i += 1
        if i >= n:
            break

        c = json_str[i]

        # 解析 value
        if c == '"':
            value_end = _find_string_end(json_str, i + 1)
            value = json_str[i + 1 : value_end]
            i = value_end + 1
            # 处理转义（简化处理）
            value = value.replace('\\"', '"').replace("\\\\", "\\")
            args[key] = value
        elif c == "{":
            obj_start = i
            depth = 1
            i += 1
            while i < n and depth > 0:
                ch = json_str[i]
                if ch == '"':
                    str_end = _find_string_end(json_str, i + 1)
                    i = str_end + 1
                elif ch in "{[":
                    depth += 1
                elif ch in "}]":
                    depth -= 1
                i += 1
            obj_str = json_str[obj_start:i]
            try:
                args[key] = json.loads(obj_str)
            except Exception:
                args[key] = obj_str
        elif c == "[":
            arr_start = i
            depth = 1
            i += 1
            while i < n and depth > 0:
                ch = json_str[i]
                if ch == '"':
                    str_end = _find_string_end(json_str, i + 1)
                    i = str_end + 1
                elif ch in "{[":
                    depth += 1
                elif ch in "}]":
                    depth -= 1
                i += 1
            arr_str = json_str[arr_start:i]
            try:
                args[key] = json.loads(arr_str)
            except Exception:
                args[key] = arr_str
        elif c.isdigit() or c == "-":
            num_str = c
            i += 1
            while i < n and json_str[i].isdigit() or json_str[i] in ".eE+-":
                num_str += json_str[i]
                i += 1
            try:
                args[key] = float(num_str) if "." in num_str else int(num_str)
            except Exception:
                args[key] = num_str
        elif i + 4 <= n and json_str[i : i + 4] == "true":
            args[key] = True
            i += 4
        elif i + 5 <= n and json_str[i : i + 5] == "false":
            args[key] = False
            i += 5
        elif i + 4 <= n and json_str[i : i + 4] == "null":
            args[key] = None
            i += 4
        else:
            i += 1

        # 跳过空白和逗号
        while i < n and json_str[i] in " \t\n\r,":
            i += 1

    return args


def _find_json_bounds(content: str) -> tuple:
    """找到 JSON 对象的起始和结束位置"""
    start = content.find("{")
    if start == -1:
        return -1, -1

    depth = 0
    i = start
    in_string = False
    escape_next = False

    while i < len(content):
        c = content[i]

        if escape_next:
            escape_next = False
            i += 1
            continue
        if c == "\\":
            escape_next = True
            i += 1
            continue
        if c == '"':
            in_string = not in_string
            i += 1
            continue
        if not in_string:
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return start, i + 1
        i += 1

    return start, -1


def _extract_args_by_regex(content: str) -> dict:
    """
    当 JSON 解析失败时，使用状态机解析任意参数。
    处理包含复杂代码内容的场景（代码中有引号、括号等）。
    """
    if not content:
        return {}

    # 方法1: 尝试直接解析整个内容
    content = content.strip()
    try:
        result = json.loads(content)
        if isinstance(result, dict):
            return result
    except Exception:
        pass

    # 方法2: 找到 JSON 边界，尝试解析
    start, end = _find_json_bounds(content)
    if start >= 0:
        end_pos = end if end > 0 else len(content)
        json_str = content[start:end_pos]
        try:
            result = json.loads(json_str)
            if isinstance(result, dict):
                return result
        except Exception:
            if end < 0:  # JSON 未闭合，尝试部分解析
                args = _parse_json_partial(json_str)
                if args:
                    return args

    # 方法3: 直接部分解析
    args = _parse_json_partial(content)
    return args if args else {}


def _tool_fingerprint(name: str, args: dict) -> str:
    """工具调用指纹：sha1(name + 规范化 args)。用于协议段与真实已完成工具对账去重。"""
    try:
        # orjson：option=OPT_SORT_KEYS，返回 bytes（非标准库 json 签名）
        payload = str(name or "") + "\x00" + json.dumps(
            args or {}, default=str, option=json.OPT_SORT_KEYS
        ).decode("utf-8")
    except Exception:
        return ""
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _protocol_block_fingerprint(content: str) -> str:
    """协议残段指纹：从容错解析 name/args 后算指纹；解析不出 name 返回空串。"""
    _name_m = _TOOL_NAME_PATTERN.search(content)
    if not _name_m:
        return ""
    name = _name_m.group(1).strip()
    args = {}
    _am = re.search(r"^args:\s*(\{.*)$", content, re.MULTILINE)
    if _am:
        args = _extract_args_by_regex(_am.group(1))
    return _tool_fingerprint(name, args)


def _inject_tool_blocks(
    md_text: str,
    completed: bool = True,
    compact: bool = False,
    heavy_caps=None,
    suppress: frozenset | None = None,
    lazy_body: bool = False,
) -> str:
    """注入工具块HTML，类似think块

    Args:
        suppress: 已完成工具指纹集合（_tool_fingerprint 产物）。未闭合协议段
            指纹命中时静默丢弃（模型对已完成调用的照抄，渲染出来只会与真实
            完成块重复）。仅流式渲染路径传入。
        lazy_body: 折叠态工具块 body 只留空占位，内容展开时按需注入
            （见 render_helpers.render_tool_block 的 lazy_body）。
    """
    if not md_text:
        return md_text

    parts = []
    i = 0
    while i < len(md_text):
        start_idx = md_text.find("<tool>", i)
        if start_idx == -1:
            # 🐛 防御（工具源码泄漏）：无 <tool> 开头的剩余段清理孤立 </tool>，
            # 对齐 _inject_think_cards 的孤立闭合标签清理——HTML 解析器虽会
            # 忽略孤立闭合标签，但 <p>正文</tool></p> 在嵌套解析下产生怪异结构。
            parts.append(md_text[i:].replace("</tool>", ""))
            break
        parts.append(md_text[i:start_idx])
        # 只切当前块。在每个开标签处复制整段余文会让多工具回复的重绘成本呈平方增长。
        content_start = start_idx + len("<tool>")
        end_idx = md_text.find("</tool>", content_start)
        if end_idx != -1:
            content = md_text[content_start:end_idx]
            # 🐛 协议段防重复（2026-10-25）：无 tool_call_id 字段的闭合块 = 模型
            # 正文照抄的协议文本（真实工具结果由 worker 写入 markdown，必带 id）。
            # 渲染成卡会与真实完成块内容重复，且空 id 使去重/清理判据失效、
            # 每次全量渲染累积一张（probe4 实证终态 3 块）。一律丢弃。
            # 先用字符串搜索定位候选，避免多行锚点正则逐字符扫描整段 diff。
            id_pos = content.find("tool_call_id:")
            if id_pos != -1 and _TOOL_ID_PATTERN.search(content, id_pos):
                # perf: 流式（completed=False）bypass lru：递增 content key 永不命中，
                # 直算省 40KB 级 hash 与缓存槽污染（#6 实测启用 0.692s vs 禁用 0.029s）
                _tool_fn = _render_tool_block_content if completed else _render_tool_block_content.__wrapped__
                parts.append(
                    _tool_fn(
                        content, compact=compact, heavy_caps=heavy_caps, lazy_body=lazy_body
                    )
                )
            i = end_idx + len("</tool>")
        elif not _TOOL_PROTOCOL_HEAD_RE.match(md_text, content_start):
            # 🐛 修复（字面 `<tool>` 吞掉正文，2026-10-29）：正文里提到协议标签
            # （讨论格式 / 贴日志 / 写 XML 片段）时，`<tool>` 之后既无 `</tool>`
            # 也无 `name:` 字段行——旧实现把 content 取到 md 末尾并整段丢弃
            # （终态）或转成「接收中」假框（流式），用户可见「正文从这一句起
            # 整段消失，只剩工具完成框」（实测历史消息 md 16186 字 → 渲染后
            # 正文 37 字）。此处按字面文本转义，并从中点继续扫描后续正文。
            parts.append("&lt;tool&gt;")
            i = start_idx + len("<tool>")
            continue
        else:
            # 🐛 修复（工具源码泄漏）：未闭合块此前原样保留 → md.convert 把
            # <tool> 当未知 HTML 元素（标签本身不可见），内部 name:/args:/result:
            # 字段文本裸露为正文（截图级症状：name: bash args: {...} result: ...）。
            # 未闭合来源：模型在正文中输出协议格式文本（glm 等中转把工具调用以
            # 协议文本嵌在 content 里流式返回）、max_tokens 截断、停止生成。
            # 🐛 流式中间态渲染「接收中...」占位框：worker 在中转解析下发
            # tool_calls 之前不发任何工具信号，此占位是「模型正在调用工具」的
            # 唯一运行指示（2026-10-25 用户实测：删除后运行期完全无框）。
            # 残段指纹命中 suppress（同名同参工具已完成）→ 是模型对已完成调用
            # 的照抄，静默丢弃防与真实完成块重复。终态一律丢弃：流式结束不留
            # 残段卡（旧设计的终态容错卡正是「完成框残留」的来源）。
            # fence 内示例由 _extract_fenced_code 保护，不进入本分支。
            # 🐛 防御（审查 I-1，吞正文）：范围截断到下一个 <tool> 开标签（嵌套/
            # 后续块不得混入）；剩余段递归走同一逻辑（每轮至少消费一个开标签，
            # 无死循环风险）。
            content = md_text[start_idx + len("<tool>") :]
            _next_open = content.find("<tool>")
            _rest = ""
            if _next_open != -1:
                _rest = content[_next_open:]
            if not completed and content.strip():
                _fp = _protocol_block_fingerprint(content)
                if not (suppress and _fp and _fp in suppress):
                    _name_m = _TOOL_NAME_PATTERN.search(content)
                    parts.append(
                        _render_tool_streaming_block(
                            tool_call_id="",
                            tool_name=_name_m.group(1).strip() if _name_m else "",
                            preview="接收中...",
                            completed=False,
                        )
                    )
            if _rest:
                parts.append(
                    _inject_tool_blocks(
                        _rest, completed, compact, heavy_caps, suppress, lazy_body=lazy_body
                    )
                )
            break
    return "".join(parts)


# ===== _inject_hook_blocks 预编译正则（流式时每周期调用，避免重复编译） =====
_RE_SYS_REMINDER_FULL = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
_RE_SYS_REMINDER_HALF = re.compile(r"<system-reminder>")
_RE_HOOK_TAG_FULL = re.compile(r"<([a-z0-9-]+-hook)>.*?</\1>", re.DOTALL)
_RE_HOOK_TAG_HALF = re.compile(r"<[a-z0-9-]+-hook>")
_RE_HOOK_EVENT_FULL = re.compile(r'<hook\s+event="[^"]+">.*?</hook>', re.DOTALL)
_RE_HOOK_EVENT_HALF = re.compile(r'<hook\s+event="[^"]+">')


def _inject_hook_blocks(md_text: str, completed: bool = True) -> str:
    """彻底丢弃所有 hook 输出（不再渲染折叠框）。

    历史背景：早期版本会把 hook 输出渲染成 UI 折叠框，但这种内容是 LLM 上下文
    注入，不应暴露给用户。该函数现在不再渲染任何 hook 块，只做"剥壳清空"：

    1. <system-reminder>...</system-reminder> 整段丢
    2. 半截 <system-reminder> 标签丢（流式中间态防线，仅删标签本身不吞下文）
    3. <xxx-hook>...</xxx-hook> 兜底丢
    4. 半截 <xxx-hook> 标签丢（仅删标签本身不吞下文）
    5. <hook event="Xxx">...</hook> 旧格式丢
    6. 半截 <hook event=...> 标签丢（仅删标签本身不吞下文）

    注意：半截标签不匹配后续内容（仅删标签名），避免误吞用户正文中的 <system-reminder>。
    核心 bug 修复：旧版用 .* (re.DOTALL) 会从用户正文中出现的 <system-reminder> 一路吞到末尾。

    Args:
        md_text: 原始 markdown 文本
        completed: 已废弃参数，保留仅为兼容旧调用方

    Returns:
        不含任何 hook/system-reminder 内容的 markdown 文本
    """
    if not md_text:
        return md_text

    # 1) 完整 <system-reminder>...</system-reminder> 整段丢
    md_text = _RE_SYS_REMINDER_FULL.sub("", md_text)
    # 2) 半截 <system-reminder>...</字符串末尾> 也要丢（流式中间态）
    md_text = _RE_SYS_REMINDER_HALF.sub("", md_text)

    # 3) 完整 <xxx-hook>...</xxx-hook> 整段丢（兼容早期无 system-reminder 包裹的消息）
    md_text = _RE_HOOK_TAG_FULL.sub("", md_text)
    # 4) 半截 <xxx-hook>...</末尾> 也要丢
    md_text = _RE_HOOK_TAG_HALF.sub("", md_text)

    # 5) 完整 <hook event="Xxx">...</hook> 整段丢（兼容最早旧格式）
    md_text = _RE_HOOK_EVENT_FULL.sub("", md_text)
    # 6) 半截 <hook event=...>...</末尾> 也要丢
    md_text = _RE_HOOK_EVENT_HALF.sub("", md_text)

    return md_text


# ======== KaTeX 公式提取（GitHub 规则 + CJK 收紧）========
# 设计文档：docs/superpowers/specs/2026-09-04-katex-formula-rendering-design.md
# 在 markdown 渲染前把公式源码提取为 b64 占位标签：
# - 公式不进 markdown 管线，天然免疫 _ ^ \ 的转义
# - fence / inline code 内永不提取
# - 未闭合定界符（流式半截）不命中，保持原文
_RE_KATEX_INLINE_CODE = re.compile(r"`[^`\n]+`")
_RE_KATEX_SENTINEL = re.compile("\x00(\\d+)\x00")
_RE_KATEX_DISPLAY_DOLLAR = re.compile(r"\$\$(.+?)\$\$", re.DOTALL)
_RE_KATEX_DISPLAY_BRACKET = re.compile(r"\\\[(.+?)\\\]", re.DOTALL)
_RE_KATEX_INLINE_PAREN = re.compile(r"\\\((.+?)\\\)")
# GitHub 规则：开 $ 右侧非空白/数字/$；闭 $ 左侧非空白、右侧非数字/字母
# （闭侧允许数字结尾：$E=mc^2$ 是合法公式；开侧禁数字已挡住 $100 类价格）
_RE_KATEX_INLINE_DOLLAR = re.compile(
    r"(?<![\\$])\$(?=[^\s\d$])"
    r"([^$\n]+?)"
    r"(?<=[^\s])\$(?![\d\w])"
)
_RE_KATEX_CJK = re.compile(r"[\u4e00-\u9fff]")


def _katex_placeholder(src: str, display: bool) -> str:
    """公式源码 b64 编码为占位标签；JS 侧 renderKatexBlocks 消费。"""
    b64 = base64.b64encode(src.encode("utf-8")).decode("ascii")
    if display:
        return f'<div class="katex-block katex-pending" data-katex-src="{b64}" style="margin:12px 0;"></div>'
    return f'<span class="katex-inline katex-pending" data-katex-src="{b64}"></span>'


def _katex_sub(pattern: re.Pattern, text: str, display: bool) -> str:
    """按一条定界符规则替换；内容含 CJK 时放弃该对保持原文。"""

    def _repl(m: re.Match) -> str:
        src = m.group(1)
        if not src.strip() or _RE_KATEX_CJK.search(src):
            return m.group(0)
        return _katex_placeholder(src, display)

    return pattern.sub(_repl, text)


def _extract_formulas_in_plain(seg: str) -> str:
    """非 fence 段：inline code 哨兵保护 → 四类定界符按优先级提取 → 还原。"""
    stash: list[str] = []

    def _save(m: re.Match) -> str:
        stash.append(m.group(0))
        return f"\x00{len(stash) - 1}\x00"

    seg = _RE_KATEX_INLINE_CODE.sub(_save, seg)
    # 长定界优先，防止 $$ 被两个 $ 拆食
    seg = _katex_sub(_RE_KATEX_DISPLAY_DOLLAR, seg, display=True)
    seg = _katex_sub(_RE_KATEX_DISPLAY_BRACKET, seg, display=True)
    seg = _katex_sub(_RE_KATEX_INLINE_PAREN, seg, display=False)
    seg = _katex_sub(_RE_KATEX_INLINE_DOLLAR, seg, display=False)
    return _RE_KATEX_SENTINEL.sub(lambda m: stash[int(m.group(1))], seg)


def _extract_formulas(md_text: str) -> str:
    """markdown 渲染前提取 LaTeX 公式为占位标签（GitHub 规则 + CJK 收紧）。

    - fence 状态机切段，fence 内（含流式未闭合 fence）原样保留
    - 四类定界符优先级：$$ → \\[ → \\( → $
    - 未闭合定界符不命中，原文保留（流式安全）
    """
    if "$" not in md_text and "\\(" not in md_text and "\\[" not in md_text:
        return md_text

    if "```" not in md_text and "~~~" not in md_text:
        return _extract_formulas_in_plain(md_text)
    parts = []
    cursor = copied = 0

    def replace_plain(end: int):
        nonlocal copied
        plain = md_text[cursor:end]
        rendered = _extract_formulas_in_plain(plain)
        if rendered != plain:
            parts.extend((md_text[copied:cursor], rendered))
            copied = end

    for start, end in _fence_spans(md_text, protect_protocol=False):
        if start > cursor:
            replace_plain(start - 1)
        if end < 0:
            break
        cursor = end + 1
    else:
        if cursor > len(md_text):
            # 保留旧版闭栏恰在文末时拼入的空尾段。
            return "".join((*parts, md_text[copied:], "\n"))
        replace_plain(len(md_text))
    if not parts:
        return md_text
    parts.append(md_text[copied:])
    return "".join(parts)


# 保留字面前缀便于跳过正文，同时取得完整开栏，无需对同一位置再次匹配。
_FENCE_CANDIDATE = re.compile(r"```+|~~~+")


def _fence_spans(text: str, *, protect_protocol: bool):
    """按原文下标扫描开闭栏。代码正文无需拆行，未闭合的最后一段以 -1 标记。"""
    tags = _registered_tag_names_safe() if protect_protocol else ()
    pending = set()
    think = tool = checked = cursor = 0
    while candidate := _FENCE_CANDIDATE.search(text, cursor):
        pos = candidate.start()
        start = text.rfind("\n", 0, pos) + 1
        end = text.find("\n", pos)
        if end < 0:
            end = len(text)
        cursor = end + 1
        if start != pos and not text[start:pos].isspace():
            continue
        if protect_protocol:
            # 前缀包含此前围栏内的标签。只推进上次检查以后新增的区间。
            if text.find("<", checked, start) >= 0:
                think += text.count("<think>", checked, start) - text.count("</think>", checked, start)
                tool += text.count("<tool>", checked, start) - text.count("</tool>", checked, start)
                for tag in tags:
                    opened = text.rfind(f"<{tag}>", checked, start)
                    closed = text.rfind(f"</{tag}>", checked, start)
                    if opened > closed:
                        pending.add(tag)
                    elif closed >= 0:
                        pending.discard(tag)
            checked = start
            if think > 0 or tool > 0 or pending or _PARTIAL_TAG_TAIL_RE.search(
                text[max(0, start - _PARTIAL_TAG_TAIL_WINDOW) : start]
            ):
                continue
        close = _fence_close_end(text, end, candidate.group())
        yield start, close
        if close < 0:
            return
        cursor = close + 1


def _extract_fenced_code(md_text: str) -> tuple[list[str], str]:
    """以哨兵保护完整代码块，协议块内部及未闭合围栏保持原文。"""
    if "```" not in md_text and "~~~" not in md_text:
        return [], md_text
    fences: list[str] = []
    parts: list[str] = []
    cursor = 0
    for start, end in _fence_spans(md_text, protect_protocol=True):
        if end < 0:
            break
        parts.append(md_text[cursor:start])
        parts.append(f"\x00F{len(fences)}\x00")
        fences.append(md_text[start:end])
        cursor = end
    if not fences:
        return [], md_text
    parts.append(md_text[cursor:])
    return fences, "".join(parts)


_FENCED_SENTINEL_RE = re.compile("\\x00F(\\d+)\\x00")

def _restore_fenced_code(md_text: str, fences: list[str]) -> str:
    """_extract_fenced_code 提取的 fence 原文放回（md.convert 前）。

    [R2-H6] 单趟 find 循环切 parts 一次拼回（O(n)），替代逐哨兵全文 replace
    （O(n·k)）。等价性：哨兵互不为子串（\x00F1\x00 不命中 \x00F11\x00），
    逐哨兵替换相互独立 → 产出与旧实现逐字节一致；超范围伪哨兵（无对应
    fence 下标）旧 replace 不消费，此处同样原样保留。"""
    if not fences:
        return md_text
    # perf: 逐哨兵全文 replace O(n·k) → 单趟哨兵切段一次拼回 O(n)（[R2-H6]）
    parts: list[str] = []
    pos = 0
    n_fences = len(fences)
    for m in _FENCED_SENTINEL_RE.finditer(md_text):
        idx = int(m.group(1))
        if idx < n_fences:
            parts.append(md_text[pos : m.start()])
            parts.append(fences[idx])
            pos = m.end()
    parts.append(md_text[pos:])
    return "".join(parts)


# 缓存大小阈值（KB）：超过此大小的文本不缓存，防止内存膨胀
_LRU_CACHE_SIZE_THRESHOLD = 200 * 1024  # 200KB


@render_cache(maxsize=32, max_bytes=8 * 1024 * 1024)
def _render_markdown_to_html_cached_impl(
    raw_md: str, compact: bool = False, heavy_caps=None, theme_ver: int = 0, lazy_body: bool = False
) -> str:
    """
    Markdown 转 HTML 的核心渲染函数（带 LRU 缓存）。

    theme_ver：主题版本号（ThemeRefreshCoordinator.get_version()），随 key 分桶——
    同一 markdown 在深/浅主题下各存一份渲染结果，来回切换直接命中。
    默认值 0 供直接调用（历史测试/无主题上下文场景）与 __wrapped__ 绕过分支
    保持旧签名兼容；生产路径由 _render_markdown_to_html_cached 显式传入。
    lazy_body：折叠态工具块 body 只出空占位（影响产物 → 必须进缓存 key）。
    """
    safe_md = _sanitize_incomplete_markdown(raw_md)
    safe_md = _protect_inline_svg_blocks(safe_md)
    safe_md = _extract_formulas(safe_md)  # KaTeX 公式提取（设计文档 2026-09-04）
    safe_md = _unwrap_code_blocks_with_context_links(safe_md)
    safe_md = _inject_context_links(safe_md)
    # fence 内容保护：代码块内协议标签不被 inject 抽出渲染成假卡片
    _fences, safe_md = _extract_fenced_code(safe_md)
    processed_md = _inject_think_cards(safe_md, True, compact=compact)
    processed_md = _inject_tool_blocks(
        processed_md, True, compact=compact, heavy_caps=heavy_caps, lazy_body=lazy_body
    )
    processed_md = _inject_hook_blocks(processed_md, True)
    processed_md = _inject_tag_cards(processed_md, True, compact=compact)
    processed_md = _restore_fenced_code(processed_md, _fences)

    try:
        md = get_markdown_instance()
        md.reset()
        html_content = md.convert(processed_md)
        html_content = number_ordered_lists(_wrap_code_blocks_with_copy_button_web(html_content))
        return html_content
    except Exception:
        return f"<pre>{escape(raw_md)}</pre>"


def _render_markdown_to_html_cached(
    raw_md: str, compact: bool = False, heavy_caps=None, lazy_body: bool = False
) -> str:
    """
    带内存保护的 Markdown 渲染函数。
    - 对于超过阈值的文本，跳过缓存直接渲染
    - 保持 LRU 缓存以提高重复内容的性能

    注：reasoning 已作为 <think> 块按实际顺序嵌入 raw_md（由 _build_incremental_md /
    content_to_markdown 按 _content_data 顺序生成），此处不再前置拼接——旧的
    "思考恒顶部" 正是由前置拼接 + append 恒末尾共同造成（Bug B 修复）。
    """
    # 大文本跳过缓存，防止内存膨胀 — 用 __wrapped__ 绕过 LRU，不清空缓存
    # UTF-8 每个码点占 1 到 4 字节。仅对临界区间内的非 ASCII 文本实际编码。
    length = len(raw_md)
    if length > _LRU_CACHE_SIZE_THRESHOLD or (
        length > _LRU_CACHE_SIZE_THRESHOLD // 4
        and not raw_md.isascii()
        and len(raw_md.encode("utf-8")) > _LRU_CACHE_SIZE_THRESHOLD
    ):
        return _render_markdown_to_html_cached_impl.__wrapped__(
            raw_md, compact=compact, heavy_caps=heavy_caps, lazy_body=lazy_body
        )

    # [T16] 主题版本入 key：按 (theme_ver, raw_md, compact, heavy_caps) 分桶，
    # 深浅主题各自缓存各自的渲染结果（get_version 内部有锁，线程安全）
    from ..utils.theme_refresh import ThemeRefreshCoordinator

    theme_ver = ThemeRefreshCoordinator.get_version()
    return _render_markdown_to_html_cached_impl(
        raw_md, compact=compact, heavy_caps=heavy_caps, theme_ver=theme_ver, lazy_body=lazy_body
    )


# ============================================================
# B3：渲染移出主线程 — 线程池 worker
#
# 职责：把最昂贵的「sanitize→inject→md.convert→代码块高亮→resolve 图片」整条
# markdown→HTML 管线挪到后台线程池执行，主线程只做快照采集（md 引用、主题参数）
# 与最终 DOM 应用（runJavaScript），消除 20-80ms 主线程阻塞。
#
# 线程安全要点：
# - _md_instance / set_pygments_style / _FORMATTER_CACHE 均为全局可变状态，
#   严禁跨线程使用；worker 使用 _render_tls 线程局部 Markdown 实例 + formatter。
# - 快照 md 只读不复制（>200KB 引用传递），raw_md 不可变字符串并发读安全。
# - worker 不走 lru_cache（主线程快路径保留），避免跨线程缓存污染。
# ============================================================
def _render_markdown_to_html_worker(snapshot: dict) -> str:
    """线程池 worker：渲染 markdown → HTML（纯 CPU 计算，无 Qt 交互）

    Args:
        snapshot: 主线程采集的渲染快照，字段：
            md: str                 markdown 原文（引用传递）
            streaming: bool         流式标志
            thinking_finalized: bool 思考块完成标志（流式剥离 </think> 用）
            compact: bool           简洁模式
            pygments_style: str     "friendly"/"dracula"
            icon_prefix: str        代码块图标前缀
            code_font_size: int     代码字号

    Returns:
        HTML 字符串（流式模式含字符统计 <div>）
    """
    tls = _render_tls
    # 线程局部 Markdown 实例（非全局 _md_instance，避免 reset() 跨线程竞争）
    md = getattr(tls, "md", None)
    if md is None:
        md = new_card_markdown()
        tls.md = md

    # 线程局部 formatter（style/font_size 变化时重建，非全局 _FORMATTER_CACHE）
    style = snapshot["pygments_style"]
    font_size = snapshot["code_font_size"]
    fmt_key = (style, font_size)
    if getattr(tls, "formatter_key", None) != fmt_key:
        # fix: noclasses=False 对齐主通道 _get_formatter_cached（2026-10-30 主题
        # 切换重构口径）——线程池通道此前 noclasses=True + prestyles 内联 color
        # （pre_color 即深浅主题前景色），把主题色固化进 HTML：主题切换后长卡
        # （≥6000 字符走 worker 通道）代码块保持旧配色，内联 style 压过骨架
        # #hl-css，同屏与短卡配色不一致；class 化后产物主题无关，换 CSS 即换色。
        # perf(render): 载荷实测同量级（class 化较内联 +2%~15%，span 合并行为
        # 随 formatter 口径有差异）；真实收益是主题零重渲（免 40~120ms/卡重跑），
        # 长卡走 lazy_body 折叠注入，增量对 IPC 无感知。12KB diff → 154KB 的
        # 「12.7 倍」注释指高亮产物 vs 源码，与 noclasses 口径无关。
        # font-size 是用户布局常量（非主题相关）保留内联，与主通道对称；
        # pre 主体实际被 _wrap_code_blocks_with_copy_button_web 换成项目容器，
        # prestyles 仅存在于 Pygments 原始输出。
        tls.formatter = HtmlFormatter(
            style=style,
            linenos=False,
            noclasses=False,
            cssclass="code-block",
            prestyles=(
                f"margin:0; padding:0; background:transparent; "
                f"font-family: Consolas, monospace; font-size:{font_size}px;"
            ),
        )
        tls.formatter_key = fmt_key
    formatter = tls.formatter

    raw_md = snapshot["md"]
    streaming = snapshot["streaming"]
    compact = snapshot["compact"]
    icon_prefix = snapshot["icon_prefix"]
    heavy_caps = snapshot.get("heavy_caps")  # 历史卡重负载上限（None=不限）
    lazy_body = snapshot.get("lazy_body", False)  # 折叠块 body 懒注入

    if not streaming:
        # 非流式分支（历史加载 / 流式结束调用方已切非流式）
        safe_md = _protect_inline_svg_blocks(_sanitize_incomplete_markdown(raw_md))
        safe_md = _extract_formulas(safe_md)  # KaTeX 公式提取
        safe_md = _unwrap_code_blocks_with_context_links(safe_md)
        safe_md = _inject_context_links(safe_md)
        # fence 内容保护：代码块内协议标签不被 inject 抽出渲染成假卡片
        _fences, safe_md = _extract_fenced_code(safe_md)
        processed_md = _inject_think_cards(safe_md, True, compact=compact)
        processed_md = _inject_tool_blocks(
            processed_md, True, compact=compact, heavy_caps=heavy_caps, lazy_body=lazy_body
        )
        processed_md = _inject_hook_blocks(processed_md, True)
        processed_md = _inject_tag_cards(processed_md, True, compact=compact)
        processed_md = _restore_fenced_code(processed_md, _fences)
        md.reset()
        html_content = md.convert(processed_md)
        html_content = _wrap_code_blocks_with_copy_button_web(
            html_content,
            icon_prefix=icon_prefix,
            font_size=font_size,
            formatter=formatter,
        )
        html_content = number_ordered_lists(html_content)
        html_content = _resolve_image_src(html_content)
        return html_content

    # 流式分支（与 _render_markdown_to_html 流式逻辑一致）
    streaming_md = raw_md.rstrip()
    if streaming_md.endswith("</think>") and not snapshot["thinking_finalized"]:
        # 末尾正好是 reasoning 块的闭合标签，去掉它表示该块尚未完成
        streaming_md = streaming_md[: -len("</think>")].rstrip()

    safe_md = _protect_inline_svg_blocks(_sanitize_incomplete_markdown(streaming_md))
    safe_md = _extract_formulas(safe_md)  # KaTeX 公式提取
    safe_md = _unwrap_code_blocks_with_context_links(safe_md)
    safe_md = _inject_context_links(safe_md)
    # fence 内容保护：代码块内协议标签不被 inject 抽出渲染成假卡片
    _fences, safe_md = _extract_fenced_code(safe_md)
    processed_md = _inject_think_cards(safe_md, False, compact=compact)
    processed_md = _inject_tool_blocks(
        processed_md,
        False,
        compact=compact,
        suppress=snapshot.get("tool_fingerprints"),
        lazy_body=lazy_body,
    )
    processed_md = _inject_hook_blocks(processed_md, False)
    processed_md = _inject_tag_cards(processed_md, False, compact=compact)
    processed_md = _restore_fenced_code(processed_md, _fences)

    md.reset()
    html_content = md.convert(processed_md)
    html_content = _wrap_code_blocks_with_copy_button_web(
        html_content,
        icon_prefix=icon_prefix,
        font_size=font_size,
        formatter=formatter,
    )
    html_content = number_ordered_lists(html_content)
    html_content = _resolve_image_src(html_content)
    html_content = html_content + _CHAR_COUNT_HTML
    return html_content


def _dispatch_render_done(seq: int, fut, wself) -> None:
    """Future 完成回调（worker 线程执行）：取结果 → 通过 Qt 信号回主线程

    使用 weakref 而非强引用，避免线程池 Future 永久持有 viewer 导致泄漏。
    不能在此线程调用 QTimer.singleShot（worker 线程无事件循环，事件不会投递）；
    改用 CodeWebViewer.renderDone 信号跨线程 emit（自动 QueuedConnection）。
    """
    try:
        html = fut.result()
    except Exception as _e:
        html = None
    viewer = wself()
    if viewer is None:
        return  # viewer 已被回收，丢弃结果
    try:
        viewer.renderDone.emit(seq, html)
    except RuntimeError:
        pass  # viewer C++ 对象已销毁（sip deleted），丢弃


def _dispatch_final_render_done(seq: int, fut, wself, md_len: int = 0) -> None:
    """[PERF-final-async] 终渲染通道的 Future 完成回调（worker 线程执行）。

    与 _dispatch_render_done 同构，额外透传提交时的 md 长度供落地打点
    （cleanup 会清 _markdown_text，回调时读不到原长度）。
    """
    try:
        html = fut.result()
    except Exception as _e:
        html = None
    viewer = wself()
    if viewer is None:
        return  # viewer 已被回收，丢弃结果
    try:
        viewer.renderDone.emit(seq, html)  # seq<0，_on_render_done_signal 分流终渲染
    except RuntimeError:
        pass  # viewer C++ 对象已销毁（sip deleted），丢弃


# 骨架模板按主题、字体、显示模式及插件资源缓存。视图保留当前模板引用，
# 确保条目即使从 LRU 淘汰，在途导航仍能读取其脚本。
_skeleton_cache: "OrderedDict[tuple, WebSkeleton]" = OrderedDict()
_SKELETON_CACHE_MAX = 48
# 🆕 方案 A（#33）：骨架缓存版本号——骨架 JS/DOM 结构变更时必须递增，
# 强制旧缓存失效。教训：#26 data-order 修复依赖骨架 JS 的 getPos 逻辑，
# 若进程内仍持有旧版骨架缓存与新代码混合（新代码注入 data-order + 旧骨架
# 无 data-order 分支 / 反之），JS 行为不一致可能导致消息卡片空白。
# 递增时机：任何改动 _load_skeleton 生成的 HTML/JS 结构时 +1。
# v3：reorganizeContent 的 getPos 新增 data-order 优先分支（方案 D），
# 旧骨架无此分支会导致新代码注入的 data-order 不参与排序。
# v4：reorganizeContent 新增"为 markdown 块补齐 data-order"分支（方案 D+），
# 旧骨架缺此分支会在流式完成时把思考块与工具块交错错位。
# v5：方案 E：save 阶段把流式块 data-order 暂存到 window.__pendingStreamFloors，
# reorganizeContent 的 _streamFloors 初始化时合并（修复 save 移除流式块后
# 补 data-order 缺"排前流式工具数"修正 → restore 沉底 → 坞态归位瞬间错乱）。
# v6：方案 F/G：块引用锚点 _tool_anchor_pos + save/restore 后强制 sort。
# v7（F1）：reorganizeContent 的 getPos 对运行中工具块（tool-streaming-block）
# 强制沉底（返回 1e9，不参与 data-order 比较）——旧骨架无此分支会把运行中块
# 按调用时刻快照 data-order 排到思考块上方。
# v8（2026-08-09）：updateContentAppend 第二参数升级为 tailHtml（行内渲染 HTML，
# 原 tailText 纯文本）；新增 updateTailHtml 尾部行内渲染；_append_text_incremental
# 新增 data-rendered 分支（渲染节点后新建纯文本节点）。旧骨架无 updateTailHtml /
# data-rendered 分支会导致新代码调用 ReferenceError → 尾部不渲染。
# v17（2026-08-29）：新增 Mermaid 渲染链路（_mmdEnsure / renderMermaidBlocks
# 与 .mermaid-block 样式）。旧骨架无 renderMermaidBlocks，调用点已用
# typeof 守卫，不会报错，但会静默不渲染——必须靠版本号让旧缓存失效。
# v18（2026-08-30）：修复流式正文"碎片化"——_append_text_incremental 对
# data-rendered 尾部节点改为**就地追加文本节点**（原为每 chunk 新建 <p>，
# 流式期间正文被切成一堆带段落间距的碎片行，随后又被 updateTailHtml 合并回
# 正文，观感是"文字先在最后几行冒出来再跳回正文"）；新增 data-pending-break
# 挂起分段标记（纯 \\n\\n chunk 不再堆空段落），旧骨架无 removeAttribute 清理
# 逻辑会导致标记残留 → 必须靠版本号让旧缓存失效。
# v19（2026-09-05）：① echarts 单图渲染完成 + _pumpEcharts 队列排空时补
# reportHeightDebounced（原只在 updateContent 末尾 30~50ms 定时上报，rAF 分帧
# 下多图卡片常被提前触发 → 高度偏小、底部图表被裁）；② updateTailHtml 补齐
# 图表四连；③ 新增 ```html fence（.html-widget + 工具栏 html 分支）；
# ④ 正文 <img> 补 loading=lazy / decoding=async。
# 旧骨架无上述分支 → 必须靠版本号让旧缓存失效。
# v20（2026-09-05）：① 图表主题三件套（_CHART_IS_DARK/_CHART_BG/_ICON_BASE）
# 与 mermaid themeVariables 由骨架构建期常量改为运行时可更新（window._applyChartTheme
# / window._mmdApplyTheme），refresh_theme 同步刷新；② echarts 改懒加载
# （_echartsEnsure），骨架不再常驻 1MB vendor。
# 旧骨架无上述函数 → 必须靠版本号让旧缓存失效。
# v21（2026-09-05）：正文 <img> 点击的 action 从 open_url 改为 preview_image
# （内置预览弹窗 + 滚轮缩放）。旧骨架仍发 open_url → 不会崩但走不到预览，
# 必须靠版本号让旧缓存失效。
# v22（2026-09-05）：插件 fence assets 按需注入（window.__fenceAssets /
# _ensureFenceAssets / _runFenceAssets）+ __drifoxBridge 权限桥
# （_syncFenceBridge：theme / sendPrompt / storage）。旧骨架无这些函数与映射表
# → 插件 fence 只剩静态 HTML，必须靠版本号让旧缓存失效。
# v24（2026-09-05）：桥装配时序修复 —— _syncFenceBridge 改为在发起 assets 加载
# **之前**先执行一次（原先只在 onload 回调之后）。插件脚本末尾的首帧兜底初始化
# 若先跑，会看到空桥并把未授权状态锁死在节点上（幂等标记已打，后续救不回来）。
# 旧骨架仍是旧时序 → 必须靠版本号让旧缓存失效。
# v26（2026-09-06）：① 新增内置 ```widget 围栏（沙箱 iframe + 白名单桥：
# _initWidgets / _WIDGET_PRELUDE_JS / window.__WIDGET_GRANTS / window 级 message
# 监听）；② SVG 图形节点可挂 .context-tag 走同一条点击链（_closestTag）。
# 旧骨架两样都没有 —— widget 围栏退化成普通代码块、图节点点不动 ——
# 必须靠版本号让旧缓存失效。
# v27（2026-09-08）：① 打字机揭示队列（_TYPEWRITER_JS：window._twPush/_twReset/
# _twFlush + rAF 帧级揭示）；② FLIP 位移动画与动画串行队列（_FLIP_JS：
# _flipCapture/_flipPlay/_animEnqueue）。旧骨架两者都没有 —— 流式仍是整块蹦字、
# 结束态三动画叠加跳变 —— 必须靠版本号让旧缓存失效。
# v28~v31（2026-09-14）：滚动锚点恢复（_anchorable/_anchorables/_progScroll +
# _beginDomUpdate/_endDomUpdate 事务深度）。旧骨架仍用绝对 scrollTop + 钳制恢复
# → 阅读位置漂移 —— 必须靠版本号让旧缓存失效。
# v32（2026-09-14）：reorganizeContent 过期清理支持无 tool_call_id 的工具块
# （_currentToolBlockKeys 按 data-block-key 判定）。旧骨架只认 tool-call-id，
# 空串 id 的块（未闭合 <tool> 协议文本渲染产物）永不清理 → 每轮渲染追加一份、
# 全部同 data-order 且不再重排（工具完成框残留/两份/沉底）。
# v33（2026-09-15）：新增 finalizeStreamingBlocks（差量收尾：流式思考块就地
# 定稿）。旧骨架不含该函数 → 收尾时 runJavaScript 调用未定义函数，静默失败。
# v34（2026-09-15）：reorganizeContent 快路径新增 data-order 物理单调性检查。
# restore 恒 appendChild 沉底（F1）+ append_tool_result 原地 replaceChild 转换后，
# 完成块 data-order 正确但物理滞留底部；S1（正文先于工具结束）后键集合恒同 →
# 键序列 diff 全绿且无块缺 data-order → 跳过 sort → 末轮工具完成框沉底固化。
# 物理顺序 data-order 倒序 → 强制 sort。旧骨架无此检查，必须靠版本号失效。
# v35（2026-09-29）：打字机高度上报节流 80 → 40ms（_twStep._skipReport）。
# Python 侧追踪 tick（30ms 节拍）已把高度应用连续化并封死 ResizeObserver 回环，
# 上报端收紧只减"文字已出、目标未到"的滞后。旧骨架节流常量编译在缓存 HTML 里
# → 必须靠版本号让旧缓存失效。
# v36（2026-09-29）：_setStreamingDock 增加 collapseAfter 参数——坞态归位与工具区
# 折叠同帧合并（两个 max-height 变化合成一条 220px→0 过渡曲线），消除结束态
# 「归位展开到自然高度峰值→再折叠」的往返峰（剧烈抖动主因）。旧骨架无此参数，
# 归位仍两段式 → 必须靠版本号让旧缓存失效。
# v37（2026-10-08）：任务看板迁出 WebEngine——#todo-panel/#todo-content DOM、
# .todo-item 全套 CSS、window._updateTodoList / _todoCount / _todoProgressText
# 全部删除；任务区改由卡片内原生 Qt 面板承担（plugins/system-core/ui/todo_panel.py）。
# 旧骨架仍带 todo DOM 与 JS（虽无数据源、恒隐藏），必须靠版本号让旧缓存失效。
# _SKELETON_CACHE_VERSION +1（v39）：[#12] R2 恢复工具区滚动保护链（_scrollToolContentToBottom
# + tc scroll 监听 + 意图绑定）；R1 display 空窗 scrollTop 快照保护；R3 flush 纯揭示化。
# _SKELETON_CACHE_VERSION +1（v40）：打字机 DOM 替换闸门（window._twGate/_twDrainGate）：
# updateTailHtml / updateContentAppend 挂起到缓冲降到水位再执行，消除"揭示途中被替换
# 打断 → 文字整块跳变"（实测每 ~200ms 一次、单次 4~9 字符）。旧骨架无 _twGate →
# 调用被判 undefined 走原路径（无字幕），必须靠版本号让旧缓存失效。
# _SKELETON_CACHE_VERSION +1（v41）：[T28/P0-1] 差量渲染接入 roots 作用域查询——
# updateContentAppend/updateTailHtml 八个后处理收窄到新增区间；_initEchartsIn/
# renderWidgetToolbars/_runFenceAssets/_initWidgets/_scanFenceLangs 加 roots 形参
# （null/undefined 退化全文档，全量路径兼容）。骨架 JS 结构变更必须 bump。
# _SKELETON_CACHE_VERSION +1（v42）：[T31] 打字机闸门单槽改 FIFO 队列——
# _gateFn（新覆盖旧）→ _gateQueue（按序执行全部）。单槽对 updateTailHtml 成立
# （每轮传入当前全文尾部，后者含前者），对追加语义的 updateContentAppend 不成立
# （newHtml 只含本轮新闭合段，Python 已推进 _stable_md_len）→ 被覆盖那轮段格式化
# HTML 永不落地，紧随替换又移除 [data-incremental] 节点 → 该段从屏上消失。
# 实测 40 段 × 30ms：覆盖 3 次、流式态缺 7 段 token；禁用闸门 0 覆盖 0 缺失。
# 旧骨架仍为单槽 → 必须靠版本号让旧缓存失效。
# _SKELETON_CACHE_VERSION +1（v43）：[T35] _render_inline_tail 补代码块包装 +
# [T36] 坞态正文去限高（_STREAMING_DOCK_CSS 的 max-height/overflow-y 移除、
# 工具区 220→264px）。CSS 资产变更必须 bump。
# _SKELETON_CACHE_VERSION +1（v44）：[T37] reportHeight 协议加第 5 字段
# （cp 可见文本长度，内容哨兵数据源，见 card_viewers._content_sentinel_check）。
# 旧解析器对多余字段兼容，但旧骨架永不发第 5 字段 → 哨兵失效，必须 bump。
# _SKELETON_CACHE_VERSION +1（v45）：[T38] 空正文折叠——坞态下正文无可见内容
# 时收为零高度（body.cp-blank，CSS + reportHeight 维护 + 复用复位）。
# _SKELETON_CACHE_VERSION +1（v46）：[MEM-2] body 的 max-height 改走
# CSS 变量 --dfx-body-max-h（Python 下发 = widget 高度上限），并注入
# _BODY_HEIGHT_CAP_JS（window._dfxSetBodyMaxH）。CSS + JS 双资产变更，必须 bump。
# _SKELETON_CACHE_VERSION +1（v47）：移除预览文字打字机（_PREVIEW_TYPEWRITER_JS：
# window._pt/_ptType/_ptPlay + 全部 [data-dfx-preview] 标记 + 三处渲染路径调用）。
# 预览/思考预览行改为渲染落地即全显，不再逐字。旧骨架仍带 _pt 资产与调用必须失效。
# _SKELETON_CACHE_VERSION +1（v50）：工具块 body 懒注入通道——新增
# window._requestToolBodyFor / _requestLazyToolBodiesIn / _fillToolBody，
# summary 点击分支与 _toggleToolSection 展开、restoreCollapsibleStates 接入。
# 不可见工具块 body 只留空占位（render_tool_block 的 lazy_body），旧骨架无注入
# 函数 → 占位块展开后永久空白，必须靠版本号让旧缓存失效。
# _SKELETON_CACHE_VERSION +1（v51）：块级补丁通道——新增 window.patchBlocks /
# _blockNodes / _applyBlockMeta（plugins/qt_frontend/widgets/render 的接线前置）。旧骨架缺
# patchBlocks → 新渲染路径调用时 JS 报错、卡片停在流式形态，必须失效缓存。
# _SKELETON_CACHE_VERSION +1（v52）：patchBlocks 删除段接图表 dispose +
# 折叠态恢复；新增 window._v2AfterPatch（v2 渲染通道收尾：运行框去重 /
# 工具区显隐 / 内部滚底）。旧骨架无这些函数 → v2 收尾静默失效。
# _SKELETON_CACHE_VERSION +1（v53）：B5.2 流式纯文本尾态——新增
# window._v2LiveNode / _v2LiveAppend 与 .v2-live-text 样式。旧骨架缺追加
# 函数 → 活动块增量静默丢弃（只显示首帧纯文本），必须失效缓存。
# _SKELETON_CACHE_VERSION +1（v54）：[T43] _v2AfterPatch 非流式收尾补卡内 body
# 滚底（跟随态）——旧骨架 v2 通道无此逻辑，历史会话超长卡片首帧停在最上面。
# _SKELETON_CACHE_VERSION +1（v55）：v2 通道「正式块」判据改 data-block-wrapper
# （原按 data-block-key 判定，而 JS 注入的完成框也带该属性 → 去重不生效、splice
# 索引把它算进块序列）。旧骨架里流式结束后编辑类工具完成框沉底残留两份。
# _SKELETON_CACHE_VERSION +1（v56）：v2 通道滚动位置保全（_v2ScrollSave /
# _v2ScrollRestore——force_full 清空容器后还原正文/工具区/body 的阅读位置）、
# 折叠态改用稳定身份键（_collapseKeyOf：data-flip-key / data-tool-call-id 优先，
# 内容指纹回退）、patchBlocks 新节点注入前冻结折叠框 transition。旧骨架缺这些
# 函数 → 流式中用户上滚被弹回顶部、已展开的折叠框重放展开动画。
# _SKELETON_CACHE_VERSION +1（v57）：滚轮「内层可滚」判据补 #content-placeholder
# （reportHeight 第 6 字段 + _BODY_GEOM_READ_JS 两处）。坞态下正文 600px 限高
# 内滚，它才是唯一可滚容器；漏掉它 → Python 判「卡内无人消费」→ 点击正文后
# 滚轮全交外层（「点击后优先滚 HTML 内部」失效）。旧骨架 ins 恒 0，必须失效缓存。
# _SKELETON_CACHE_VERSION +1（v58）：折叠态身份键优先级改为 tool-call-id 优先
# （工具块真身份），flip-key 次之。v57 的 flip-key 优先会让工具卡在 think 序号
# 重排后错配到别的块（用户实测「展开的不是原来那个」）。
# _SKELETON_CACHE_VERSION +1（v59）：v2 局部 patch 的滚动锚点保持
# （_v2ScrollHost / _v2AnchorCapture / _v2AnchorRestore）——替换块在视口上方且
# 高度变化时补偿阅读位置；只在容器所属视口已离开底部时介入。旧骨架缺这些函数
# → 流式中展开/折叠块后正文位置漂移。
# _SKELETON_CACHE_VERSION +1（v60）：[T44] 坞态不再沉底——移除 body.streaming-dock
# 的 flex/order 调换与正文 600px 限高内滚（工具区始终在上、正文自然高度在下），
# _setStreamingDock 只剩「工具区限高 264px」+「归位同帧折叠」+ 高度报告。
# 旧骨架仍把工具区沉到底部、正文限矮，必须靠版本号让旧缓存失效。
# _SKELETON_CACHE_VERSION +1（v61）：#tool-section 加圆角细边框围栏
# （border var(--border) + radius 8 + padding 2x8），简洁模式下工具/思考区与正文
# 视觉分区。旧骨架无边框，必须失效缓存。
# _SKELETON_CACHE_VERSION +1（v62）：[T45] 围栏改「左对齐进程条」——v61 的外框与
# 标题左右横线造成卡中卡双圆角 + 标题居中破阅读轴；改为去外框、标题左对齐正文轴、
# 计数独立 pill（.ts-count）、#tool-content 左侧 1.5px 竖线缩进。旧骨架的标题
# textContent 仍拼「· N 项」，须失效缓存避免新旧结构混用。
# _SKELETON_CACHE_VERSION +1（v64）：_updateToolSectionHeader 的自动展开加
# window._streamingActive 守卫——流式结束的终渲染会再跑一次该函数，DOM 里残留的
# data-streaming="true"（注入运行框未转型 / 思考块未正式化）会把同帧折叠好的工具区
# 重新顶开；[T44] 工具区在正文上方，一收一放 = 正文上下抖动。旧骨架无守卫，须失效缓存。
# _SKELETON_CACHE_VERSION +1（v65）：_fillToolBody 空 html 分支清 lazyBody——
# Python 反查源不可用时（cleanup 清 _markdown_text 后的窗口）回空 html，旧逻辑
# 留着 lazyBody 无限重试空请求（请求→空→return，2s 兜底被 lazyLoading 删除杀死）
# → 完成框点击永远展不开。清标记后下次点击走普通展开路径。旧骨架无此行为。
# _SKELETON_CACHE_VERSION +1（v66）：_v2AfterPatch 紧凑模式搬移改「身份复用」——
# 原实现每批把工具区搬入节点全删再从正文重放（活动块 live 尾态期间正文无协议卡 →
# 工具区清空、正式化后又搬回），完成框/思考卡每批一删一加 → 内容与高度抖动、
# 外层滚动条乱跳。旧骨架每批重建，必须失效缓存。
# _SKELETON_CACHE_VERSION +1（v67）：同身份搬移改「保壳换瓤」——v66 用 replaceChild
# 换思考块，节点身份虽按 flip-key 复用但整块被替换，折叠态/展开 body 每批丢失，
# 用户展开思考/工具卡后仍每批闪一次（2026-10-30 复测）。旧骨架须失效缓存。
# _SKELETON_CACHE_VERSION +1（v68）：patchBlocks 删除段捕获折叠态 + 已加载 body，
# 插入后按稳定身份（flip-key / tool-call-id）回填并清 lazy-body——流式思考块 key
# 含内容指纹、内容每涨一批就整块替换，新节点带默认折叠态与空 body，restore 走
# 懒注入重请求（body 先清空再回灌），表现为展开的卡每批「折叠→展开」一次。
# _SKELETON_CACHE_VERSION +1（v69）：折叠态/body 携带抽成 _carryCollapseState /
# _restoreCarriedCollapse，patchBlocks 与 force_full 整页清空共用——后者清空两个
# 容器后重建，新节点同样丢展开态与 body。旧骨架无这对函数，须失效缓存。
# _SKELETON_CACHE_VERSION +1（v70）：patchBlocks 插入锚点与搬移插入点改「按存活
# wrapper 定位」——工具区末尾挂着 JS 注入的运行框（非 wrapper），原 append 兜底会把
# 新块/搬入卡排到运行框之后，运行框看起来「跑到思考上面」，下一批又移回 = 位置跳。
# _SKELETON_CACHE_VERSION +1（v72）：v2 流式帧级揭示——新增 window._v2tw 队列
# （_v2LiveStep rAF 指数追赶 / _v2LiveFlush / _v2LiveDrop / _v2LiveAppendNow）与
# 前缀切片结算 _v2LiveSplit + .v2-live-part 样式。旧骨架只在批边界整段 append
# （文字一块块蹦）、且无切片通道。缺这些函数 → 新调用全部静默失效。
# _SKELETON_CACHE_VERSION +1（v73）：_v2LiveSplit 插入切片段后就地初始化图表/
# 公式/插件 fence（与 patchBlocks / updateTailHtml 同款五连）。缺它时切片段里的
# echarts 容器插进 DOM 却没人 init，一直空白到下一次整块正式化（图表区空一块）。
# _SKELETON_CACHE_VERSION +1（v74）：字体族/等宽族改走 :root CSS 变量
# （--dfx-font-family / --dfx-font-mono / --dfx-font-size），供 CodeWebViewer.refresh_font
# 运行时注入。旧骨架把字体值写死在 <style> 里且池化复用保留骨架 → 切字体后
# 已存在的卡片永远不跟随（"要重建几次会话才刷出来"）。
# _SKELETON_CACHE_VERSION +1（v75）：思考 v2 尾态加限高窗口
# （#content-placeholder/#tool-content 的 .v2-live-text.think-compact max-height:96px
# + 顶部渐隐，_v2LiveAppendNow / _v2LiveSplit 追加后滚底，_v2AfterPatch 首帧滚底，
# _v2LiveSplit 新增 reasoning 参数保持 think-compact 类）。旧骨架无此规则 →
# 长思考切标签页返回后整段全高显示（2026-11-02 用户实测）。
# _SKELETON_CACHE_VERSION +1（v76）：v2 揭示追加复用尾部文本节点
# （_v2LiveAppendNow 的 `lastChild.appendData` 替代每帧 createTextNode）。
# 旧骨架逐帧新建文本节点，长回答下同一 live 容器积累上千兄弟节点，
# Chromium 每次重排/选择都要线性遍历，是流式掉帧的一分子。
# _SKELETON_CACHE_VERSION +1（v77）：ECharts vendor 加载失败兜底——
# _echLoadScript 的 onerror 清 _echLibLoading/_echLibQueue、给容器打失败标记，
# _echartsEnsure 加 _echLibFailed 熔断。旧骨架 CDN 断时容器永久停在 400px 空框。
# _SKELETON_CACHE_VERSION +1（v78）：图标 mask 改内联 data URI——
# `.ci-save/.ci-copy/.ci-max/.ci-think` 原写 qrc: 路径，WebEngine 对该 scheme
# 做 CORS 拦截（只放行 http/data/chrome/https），取图失败 → 遮罩全透明，
# 代码块右上角两个按钮只剩空白热区。改由 `_code_icon_mask_css` 从 qrc 读字节
# 内联为 data:image/svg+xml，颜色仍由 --text-muted 控制。
# _SKELETON_CACHE_VERSION +1（v79）：「工具与思考」头部计数拆分——
# 单一「N 项」改为「N 次思考 · N 次操作 · N 次失败操作」三段（0 值段隐藏），
# 失败数按工具块根节点 data-tool-success="false" 统计（render_helpers 渲染时打标）。
# 旧骨架仍是合并计数，须失效缓存。
# _SKELETON_CACHE_VERSION +1（v80）：工具完成框里的文件地址可点——render_helpers
# 给路径打 data-open-path（折叠头右侧整段路径 / inline 卡预览里的路径片段），
# 骨架 click 委托在 .cm-collapsible__summary 之前抢断，转
# `pywebview_action:open_file:<encodeURIComponent(path)>` 交宿主按 workdir 打开。
# 旧骨架没有该委托，须失效缓存。
# _SKELETON_CACHE_VERSION +1（v81）：路径链接去掉常驻虚下划线——密集工具卡里
# 点线是视觉噪音；改默认无装饰、hover 变主题强调色（--accent）+ 实线下划线，
# cursor 仍为 pointer。
# +1（v82）：renderWidgetToolbars 穿透 <div data-block-wrapper>，v2 通道下
# svg / .html-widget 右上角工具栏不再漏挂；旧骨架缓存须失效。
# +1（v83）：内嵌 echarts 的 ResizeObserver resize 合并到 rAF 一帧一次
# （card_viewers._initOneEcharts JS 变更）；旧骨架缓存须失效。
# +1（v84）：[UX] 连续 resize 冻结——html.dfx-resizing 冻结页内过渡/动画并把
# iframe/svg/canvas 隔离出主重排；window._dfxSetResizing / _dfxApplyWidgetH
# （```widget iframe 高度 4px 死区 + resize 期延迟应用）/ _dfxRestoreFade
# （占位恢复淡入）。CSS + JS 双资产变更，旧骨架缓存须失效。
# +1（v85）：[UX] 摘除思考块头部轮播提示（16 条假进度文案 3.5s 轮换 + 
# think-streaming-tip 脉冲渐变动画 + MutationObserver 启停）——live 区已实时
# 滚动真实思考文字，轮播为装饰性噪音；.think-streaming-live:empty::before 
# 占位保留（首文字 flush 前的空窗提示）。CSS + JS 双资产变更，旧骨架缓存须失效。
# +1（v86）：[PERF] 蛇形思考动画重构——arc 列表缓存化（rAF 帧内不再全文档
# querySelectorAll，由 MutationObserver 驱动重查 + 失联过滤）+ prefers-reduced-motion
# 豁免（matchMedia 命中时置静态相位 0 并停 rAF）；差量渲染路径补 think-content
# loading 清理（对齐全量，消除折叠块 shimmer 滞留）；删死代码 _streamingPulse
# keyframes；reduced-motion 列表补 think-shimmer 两处覆盖。
# CSS + JS 双资产变更，旧骨架缓存须失效。
# +1（v87）：流式卡内跟随标志复位链加固——下滚输入记录方向并连续数帧检测
# 贴底解封（_dfxReleaseFollowOnDown / body 版）、scroll 置位只认上滚方向、
# 自动置底前按几何自愈、内层标志翻转即时上报、复用清理复位容器 expando。
# 修「已滚到底但流式不再自动跟随」（内容在 scroll 事件派发前增长导致 atBottom
# 判定失真，标志被误置为上滚阅读后永久卡住）。JS 资产变更，旧骨架缓存须失效。
# v88：简洁阅读样式和图表状态变更，池化前的旧骨架不可复用。
# v89：简洁正文揭示加入视口反馈，换行后按真实布局上报。
# v90：工具完成框头部与运行行同边距（图标右侧 6px 间距、行高 22px、左右 10px），
# 流式块→完成块替换时标题不再左移/下移；参数行与结果区分隔线降为弱对比，
# 折叠框内不再出现硬表格线叠围栏；完成块可点标题补 hover 浅底。CSS 资产变更，
# 旧骨架缓存须失效。
# v91：流式期折叠工具栏相对已落地的 WebView 视口对齐。
# v92：向 Qt 同步底部工具区的实际显隐，用于流式表面限高。
# v93：恢复图表占位柱条和扫光；长正文不按聊天区一屏截高。
# v94：简洁模式的原位分组按钮与有序块布局。
# v95：展示方式按消息绑定，摘要样式由系统插件提供。
# v96：摘要文字独立于失败计数，鼠标和键盘焦点分离。
# v97：简洁摘要的内容高度过渡与中途反向。
# v98：分组内容共享流式滚动窗口，完成后按自然高度展开。
# v99：分组模式无旧工具页脚，不以延迟到达的 Qt 视口高度限制正文。
# v100：已完成分组的标题带动作图标和右侧箭头。
# v102：分组流式工具栏的跟随态加固——程序置底改深度令牌识别（_followGroupTail /
# _progDepth，替代 _lastFollowTop 等值比较），scroll 判定容差 4px→24px，新一轮
# 流式重置 _followTail，搬移/重排后补一次置底。修「没动滚轮，工具栏自己就不置底」。
# v103：简洁思考预览按内容宽度排版，最多两行；原位更新保留图标和文字样式。
# v104：两种思考流共用预览样式，移除空预览提示。
# v105：分组只忽略与程序写入位置相同的滚动事件，同帧手动上翻可以退出跟随。
# v106：仅在有注入工具框时去重，覆盖已折叠分组中的正式块。
# +1（v110）：欢迎卡片会话列表摘除进入动画（session-item-in keyframes +
# 逐条 animation-delay 内联；列表项插入即定态）。CSS 资产变更，旧骨架缓存须失效。
# +1（v111）：简洁模式/原始模式的工具与思考折叠框，展开后的内容区
# （.tool-expanded-content / .think-content）补浅色底与圆角，标题行保持透明。
# +1（v112）：简洁模式展开后的分组栏（.dfx-group-body）整体补浅底与圆角，
# 组内思考行改透明避免叠第二层底；分组标题行（.dfx-group-button）保持透明。
# +1（v113）：简洁模式组内各行统一到同一竖线——思考行改用 22px 固定图标框 +
# margin 间距（Qt WebEngine 5.15 布局层不支持 flex gap，靠 gap 撑的间距全失效），
# padding / 行高 / 字号与工具行对齐。
# +1（v114）：简洁模式分组的失败计数，前导逗号归还摘要色，只给计数与「失败」标红。
# +1（v115）：思考流式预览补左右内边距（原 padding:0 贴边），分组内与各行文字同竖线。
# +1（v116）：折叠框开合分档——大块（>1200px 或刚注入的大 body）直接落终态，
# 小块 160ms 只动 height（opacity 交 CSS）；去掉无效的 will-change: height。
# +1（v117）：欢迎卡片 hero 移到会话网格下方，间距改由相邻选择器给；
# hero 元信息首位改用户消息预览（.welcome-hero-meta-lead）。
# 分组内工具按需加载正文，收起和重新展开直接提交最终高度。
# +1（v120）：欢迎页会话标题行去掉「会话记录」，只留「展开/收起历史会话」
# 动作按钮（撤销原生 title tooltip，鼠标点击不再抢焦点）；开合文案由
# body.welcome-history-open 切换，避免按钮文字与面板状态相反。
# +1（v121）：欢迎会话搜索框鼠标点击蓝框——pointerdown 打 .pointer-focus 标记，
# CSS :focus-visible 排除鼠标来源焦点，键盘 Tab 路径保留。
# +1（v122）：欢迎会话引用按钮默认透明、悬浮整行或键盘聚焦才显示，
# 保留占位避免布局跳变。不用 pointer-events:none/visibility:hidden——
# Qt 5.15 WebEngine 下二者不参与 hover 命中链，祖先 :hover 不触发。
# +1（v123）：v122 首版误带 pointer-events:none 导致 hover 永不显示，
# 改为纯 opacity-only；升版本强制旧骨架缓存失效。
# +1（v124）：[DIAG-probe] 引用按钮常显探针，验证按钮是否渲染。
# +1（v125）：根因 = QtWebEngine 5.15 / Chrome 83 不支持 :focus-visible。
#   该伪类出现在任何选择器列表里会让整条规则块被丢弃（CSS.supports 实测
#   False，规则块 rule_count 直接少一条）——hover 显隐与 :focus-visible
#   同组书写 → hover 规则从未生效，引用按钮永远 opacity:0，焦点处退回
#   原生黄框。全部改 :focus + .pointer-focus 排除鼠标来源焦点。
# 手动开合的最终高度直接同步到外层卡片。
# 消息卡 ECharts 按绘图区边界换算鼠标坐标。
# _SKELETON_CACHE_VERSION +1（v151）：有序列表序号改 data-n + ::before
# （Servo 0.8 marker 不递增，<ol> 全显示 0.）。
# v152：原始布局复用图表，局部冻结折叠过渡，工具完成动画仅播放一次。
# v153：替换流式正文时保留 HTML 动画和交互 iframe。
# v154：分组折叠终值高度延迟两个布局帧再报告，避免 Servo 在大幅收起后
# 仍返回旧 scrollHeight，导致 Qt 外层卡片暂时保留大片空白。
# v155：整卡绘制起点固定到 Servo 视口，折叠标题获取焦点时保持 Qt 分段坐标。
# v156：高度通道与折叠动画共用的 DOM 骨架协议。
# v157：尾部行内重渲改 _replaceLiveTailHtml —— 替换前把已装配的
#   ```widget / html 围栏节点迁入新树，不再由 live.innerHTML 直接销毁
#   iframe（图表变白、动画从头播放的物理来源）。旧骨架无此函数，
#   card_viewers 调它会静默 no-op，必须失效缓存。
# v158：force_full 清容器前暂存已装配的 widget iframe，patchBlocks 按内容键迁回，
#   避免全量补渲 / ctx 切换重载仍在消息里的 iframe。
# v159：流式补丁在已挂载的 iframe 两侧更新 DOM，保留其父节点和绘制状态。
# v160：正文切片和完成态共用逐帧揭示，续写沿用段落或列表项的行内位置。
# v161：工具图片按钮的预览事件和焦点样式。
# v162：有序列表序号改绝对定位——松散列表的 <li> 正文被 <p> 包裹时，
#   inline-block 的 ::before 后跟块级 <p> 会被拆成两行（数字独占一行）。
# v163：高度上报增加视口宽度与页面复用代次，在样式落定后读取几何。
# v164：整卡按自然排版高度落位，只由 Qt 控制纵向滚动。
# v165：工具标题三色改走 :root CSS 变量；工具图标输出深浅双 <img> 靠
#   chart-dark 类切显隐（主题切换零重渲）。旧骨架无变量/无显隐规则必须失效。
# v166：简洁模式分组标题图标标记单色来源（data-group-icon-mono），供浅色主题
#   反色；旧骨架无该属性，单色白图标在浅色底上不可见。JS 资产变更必须失效。
# v167：恢复 Servo 流式正文追赶速度（300ms 目标 / 64ms 慢帧计入）；
#   旧 650ms / 32ms 设置让积压文字显得一段一段出现。
# v168：工具完成框懒加载优先回填实际发起请求的节点。简洁模式下同一工具块
#   可能在正文与「工具与思考」区短暂各有一份，按 id 取第一个会把内容注入隐藏
#   副本，造成可见完成框空白、内容跑到上方以及卡片底部残留空白。
# v169：工具与思考折叠区去浅色底（分组栏/思考块/思考预览/展开内容区），
#   分组栏改左侧竖线 + 缩进（参考 codex）。旧骨架缓存须失效。
# v170：简洁模式整个折叠框左移 10px——分组标题左侧 padding 归零，
#   分组栏竖线同步从 21px 收到 11px（仍落在标题图标槽中心）。
# v171：流式正文和思考按到包节奏逐帧显示。
# v172：折叠分组与后续正文的间距在流式排版和最终排版中保持一致。
# v173：绘制带样式与图表接收状态随页面复用清理。
# v176：流式长表格保留滚动容器和稳定行。
# v177：单层列表追加时保留已显示的完整条目。
# v178：多段思考摘要的收起和展开样式。
# v179：消息分组按需测高，手动折叠遵循桌面减少动效设置。
# v180：不再缓存旧版追问区块。
# v181：代码栏共用复制数据，长回复重复测高复用正文摘要。
# v182：正文视频链接带播放标志。
# v183：流式列表续写时保留逐字显示中的稳定行。
# v184：流式有序列表复用已显示的序号行，多位编号向左展开。
# v185：正文高度报告区分逐字显示和内容丢失。
# v186：已显示的正文在完成时平滑接续末包，并遵循应用的动效偏好。
# v187：慢帧下分摊单次长回复的揭示额度，避免首包或末包跳字。
# v188：慢帧下留出末包的补帧时间，页面挂起后仍及时追上正文。
_SKELETON_CACHE_VERSION = 188


def _js_literal(value) -> str:
    """把 Python 对象序列化成可直接内联进骨架 <script> 的 JS 字面量。

    本模块顶部是 `import orjson as json`：dumps 返回 **bytes** 且不接受
    ensure_ascii 关键字（与 _fence_assets_for_skeleton 的 _dump_js 同因），
    这里统一归一化成 str。
    """
    raw = json.dumps(value)
    return raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)


# ===== 内置可交互 widget 围栏（```widget）=====
# 与 ```html 的分工：html = 静态（脚本被 _sanitize_widget_html 剥离），
# widget = 可执行脚本（沙箱 iframe + 白名单桥）。
#
# 为什么必须隔离（安全红线）：宿主 WebEngine 开了 LocalContentCanAccessFileUrls
# + LocalContentCanAccessRemoteUrls，模型脚本若直接内联进主文档，等价于给出
# 「任意本地文件读取 + 外传」能力。故 widget 内容只以 base64 存在 data 属性里，
# 由 JS 侧装进 sandbox="allow-scripts" 的 iframe —— **不**授予
# allow-same-origin → 内部源为 opaque，拿不到宿主 DOM / sessionStorage /
# file:// 读取能力；iframe 内再叠一层 CSP 禁 connect-src / form-action /
# base-uri。宿主能力经 postMessage 白名单暴露，与插件 fence 的 __drifoxBridge
# 权限模型同款（theme / sendPrompt / storage）。
_BUILTIN_FENCE_PERMS: dict = {"widget": ["theme", "sendPrompt", "storage"]}

_WIDGET_CSP = (
    "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'unsafe-inline'; img-src data: blob: https: http:; "
    "media-src data: blob:; font-src data: https:; connect-src 'none'; "
    "form-action 'none'; base-uri 'none'"
)
_WIDGET_CSP_JS = '"' + _WIDGET_CSP + '"'
_WIDGET_BASE_CSS = (
    "html,body{margin:0;padding:0;background:transparent;color:var(--text);font-size:13px;"
    "-webkit-user-select:none;user-select:none;}"
    "*{box-sizing:border-box;}"
    "input,textarea,select,button,a,[contenteditable]{-webkit-user-select:text;user-select:text;}"
)
_WIDGET_BASE_CSS_JS = '"' + _WIDGET_BASE_CSS + '"'

# iframe 内部前置脚本：必须先于模型内容执行（模型脚本首帧就要用桥）。
# 只做三件事：① 接收宿主下发的主题变量并写进 :root，让 var(--panel) 等宿主
# 令牌在沙箱里继续可用；② 暴露 __drifoxBridge（postMessage 代理）；③ 上报高度。
_WIDGET_PRELUDE = """(function () {
  function post(m) { try { parent.postMessage({ __drifoxWidget: 1, p: m }, '*'); } catch (e) {} }
  var _pending = {}, _seq = 0;
  window.addEventListener('message', function (e) {
    var d = e && e.data;
    if (!d || !d.__drifoxWidgetHost) return;
    if (d.t === 'vars') {
      var s = document.getElementById('__drifoxVars');
      if (!s) { s = document.createElement('style'); s.id = '__drifoxVars'; document.head.appendChild(s); }
      var css = ':root{', k;
      for (k in d.v) { if (Object.prototype.hasOwnProperty.call(d.v, k)) css += k + ':' + d.v[k] + ';'; }
      css += '}';
      if (d.v && d.v['--font-family']) css += 'body{font-family:' + d.v['--font-family'] + ';}';
      s.textContent = css;
      return;
    }
    if (d.t === 'reply') {
      var r = _pending[d.id];
      if (r) { delete _pending[d.id]; r(d.v); }
    }
  });
  function _call(method, arg) {
    return new Promise(function (res) {
      var id = ++_seq;
      _pending[id] = res;
      post({ t: 'call', id: id, m: method, a: arg });
      setTimeout(function () { if (_pending[id]) { delete _pending[id]; res(null); } }, 4000);
    });
  }
  window.__drifoxBridge = {
    getTheme: function () { return _call('getTheme'); },
    sendPrompt: function (t) { post({ t: 'call', m: 'sendPrompt', a: String(t) }); },
    storage: {
      get: function (k) { return _call('storage.get', k); },
      set: function (k, v) { post({ t: 'call', m: 'storage.set', a: [k, v] }); }
    }
  };
  var _lastH = 0;
  function _report() {
    var h = 0;
    try { h = Math.ceil(document.documentElement.getBoundingClientRect().height); } catch (e) { h = 0; }
    if (h > 0 && Math.abs(h - _lastH) > 1) { _lastH = h; post({ t: 'h', v: h }); }
  }
  window.addEventListener('load', _report);
  if (window.ResizeObserver) { try { new ResizeObserver(_report).observe(document.documentElement); } catch (e) {} }
  setInterval(_report, 400);
  _report();
  // 图表/画布类 widget 常需按住拖动交互：mousedown 默认会开启文本选区，
  // 松开后整块 iframe 被选区灰覆盖。表单控件与可编辑区保持原生行为。
  document.addEventListener('mousedown', function (e) {
    if (e.button !== 0) return;
    var t = e.target, tag = (t && t.tagName ? t.tagName : '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    if (t && t.isContentEditable) return;
    e.preventDefault();
    var s = window.getSelection && window.getSelection();
    if (s && s.removeAllRanges) s.removeAllRanges();
  }, true);
})();"""
_WIDGET_PRELUDE_JS = _js_literal(_WIDGET_PRELUDE)

# 流式模式追加的字符统计 HTML 标记，用于 finish_streaming 时移除
_CHAR_COUNT_HTML = '<div id="char-count" style="color: var(--text-muted); font-size: 11px; margin-top: 12px; text-align: right; opacity: 0.7;"></div>'


# ============================================================
# B1：差量渲染 — 闭合段提取
#
# 流式渲染的另一个 80ms 级开销是"每次自然边界全量 md→HTML"。差量策略：
# 只把「已经闭合的完整段落/代码块」增量渲染并追加到 DOM（updateContentAppend），
# 未闭合的尾部（think/tool 未闭合、fence 未闭合、行尾半段）保持增量纯文本状态，
# 等闭合瞬间的全量渲染（或流式结束）统一处理。
#
# 规则（收敛版）：
# - 空行（\n\n）分隔段落
# - ```fence 配对后才切割；fence 内不切（fence 状态跨段累计）
# - think/tool 未闭合不切（尾部留在稳定区之外）
# - 列表/表格/引用跨空行被拆段属可接受差异（diff 场景不参与差量）
#
# 返回 (stable_md_len, segments)：
# - stable_md_len：最后一个完整闭合段之后的偏移（下次从这继续扫描）
# - segments：闭合段列表（每段是一段完整 markdown 文本）
# ============================================================
def _has_unclosed_think_or_tool(md: str) -> bool:
    """md 中是否存在未闭合的 ``<think>`` / ``<tool>`` / 插件注册 tag 块（开标签数 > 闭合标签数）。

    用途：全量渲染应用后决定是否推进差量基线 `_stable_md_len`。
    首次渲染思考预览时，md 可能只包含尚未闭合的部分思考内容。
    若基线照常推进到该位置（think 块内部），后续差量扫描的切片会以
    `内容</think>` 开头（无 `<think>` 配对）→ 配对守卫不触发 →
    残段被当普通正文渲染 → 思考内容泄漏到正文。
    含未闭合块时返回 True（基线保持旧值，等完整闭合后再推进）。
    """
    if "<" not in md:
        return False
    if md.count("<think>") > md.count("</think>") or md.count("<tool>") > md.count("</tool>"):
        return True
    # 插件注册 tag（如 <mood>）未闭合同样视为未闭合协议块：tail 行内渲染、
    # 差量基线推进等守卫点共用本函数，tag 泄漏与 think 泄漏同症（闪现后消失）
    return _has_unclosed_registered_tag(md)


def _last_unpaired_open_pos(md: str, open_tag: str, close_tag: str) -> int:
    """返回最后一个**未闭合**开标签的起始偏移（无未闭合块 → -1）。"""
    depth = 0
    first_open = -1
    # 只有标签处会改变嵌套深度。跳过长正文和首个开标签之前的孤立闭标签。
    i = md.find(open_tag)
    o_len, c_len = len(open_tag), len(close_tag)
    while i >= 0:
        if md.startswith(open_tag, i):
            if depth == 0:
                first_open = i
            depth += 1
            i += o_len
        elif md.startswith(close_tag, i):
            if depth > 0:
                depth -= 1
            i += c_len
        else:
            i += 1
        i = md.find("<", i)
    return first_open if depth > 0 else -1


def _tail_before_unclosed_block(md: str, state=None, *, fences: LiveFenceScan | None = None) -> str:
    """截取 md 中第一个**未闭合** `<think>` / `<tool>` / 注册 tag / 渲染型 fence 之前的部分。

    `state` 为 `StreamScan` 时直接取增量扫描的 tail_cut（与全量结果逐项相等，
    见 tests/widgets/test_stream_scan_consistency.py）；None 保留原全量实现。

    差量渲染的 tail（未闭合尾部）含未闭合协议块时会被静默丢弃（防思考内容泄漏
    到正文、防半截 `<tool>` 被渲染成假卡片、防半截图表源码行内渲染成代码块）。
    但 JS `updateContentAppend` 会无条件 remove 全部 `[data-incremental]` 节点
    ——若 tail 整段不重建，未闭合块**之前**已经显示出来的正文会跟着一起消失，
    且此后无人补回（用户可见“流式输出吞内容”）。

    因此丢弃只应发生在未闭合块起点**之后**：之前的正文照常行内渲染。
    """
    if state is not None:
        cut = int(state.tail_cut)
        return md if cut >= len(md) else md[:cut]
    if not md:
        return md
    _fence_pos = fences.scan(md)[0] if fences is not None else _first_unclosed_chart_fence_pos(md)
    if "<" not in md:
        return md if _fence_pos < 0 else md[:_fence_pos]
    if not _has_unclosed_think_or_tool(md) and _fence_pos == -1:
        return md
    cut = len(md)
    pairs = [("<think>", "</think>"), ("<tool>", "</tool>")]
    pairs += [(f"<{t}>", f"</{t}>") for t in _registered_tag_names_safe()]
    for open_tag, close_tag in pairs:
        pos = _last_unpaired_open_pos(md, open_tag, close_tag)
        if pos != -1:
            cut = min(cut, pos)
    if _fence_pos != -1:
        cut = min(cut, _fence_pos)
    return md[:cut] if cut != len(md) else md


# ===== 句号类标点（软边界触发器）=====
# 句号类标点仅用于 **触发即时渲染**（_has_reached_soft_boundary →
# _schedule_render(immediate=True)）：句号到达时立刻把未闭合尾部整体行内渲染
# （_render_tail_inline，单 convert 保持段落结构），缩短 markdown 语法
# 源码形态的滞留时间。
# ⚠️ 历史教训（2026-09-01 拆段 bug）：曾用句号作差量渲染的**切段边界**
# （_extract_closed_segments 软边界切闭合段），但句号不是 markdown 段落边界——
# 无空行连续正文的同一段被切成多个独立 <p>，闭合段封口 + tail 另起新段，
# 观感是"正在蹦字的片段先换行出现在最下面，全量渲染时又跳回正文合并"。
# 因此闭合段**只**按 \n\n 硬边界切，段落完整性优先于 stable 推进。
_SENTENCE_END_CHARS = frozenset("。！？；…!?;")

# [PERF] _registered_tag_names_safe 的模块级缓存：(signature, names)。
# 签名 = (注册表实例 id, 标签键元组)；只在标签表变化时重建（见该函数注释）。
_REGISTERED_TAG_CACHE: Optional[tuple] = None


def _extract_closed_segments(md: str, *, start: int = 0):
    """提取 markdown 中已闭合的完整段（供差量增量渲染）。

    Args:
        md: 待扫描的 markdown 文本
        start: 已核对原文的闭合段结束偏移。起点保护仍查全文，避免遗漏后补的孤立闭标签。

    Returns:
        (stable_md_len, segments)
        - stable_md_len: 最后一个完整闭合段结束后的字符偏移
        - segments: 闭合段列表（完整段落/代码块 markdown 原文）
    """
    # 空行是唯一切段边界。长段落仍在增长时，可直接跳过协议标签扫描。
    if not md or "\n\n" not in md:
        return 0, []

    if "<" not in md and "```" not in md and "~~~" not in md:
        # 普通正文只认不重叠的空行。末尾连续空段不推进游标，奇数个换行的余项归下一段。
        # 已有稳定前缀时，增长中的尾段可能很长，不复制尚未闭合的部分。
        last = md.rfind("\n\n", start)
        if last < 0:
            return start, []
        # 从头扫描且尾段较短时直接拆原串，避免先复制几乎整篇的前缀。
        stop = len(md) if not start and last >= len(md) // 2 else last + 2
        parts = md[start:stop].split("\n\n")
        stable_len = stop - len(parts.pop())
        while parts and not parts[-1]:
            parts.pop()
            stable_len -= 2
        return stable_len, list(filter(None, parts)) if "" in parts else parts

    # 🐛 起点防护：扫描起点可能位于未闭合 `<think>`/`<tool>` 块内部
    # （历史遗留：首次流式首 chunk 全量渲染把基线推进到 think 中间，
    # 或上一轮差量在未闭合块的半路上被打断）。此时切片第一个闭合标签
    # 出现在开标签之前——若直接产出会得到"无 `<think>` 开头的残段"，
    # _inject_think_cards 会把残段当普通正文渲染 → 思考内容泄漏到正文
    # （后续全量渲染时才折叠消失）。遇到这种情况整个切片不产出，
    # 交给全量渲染兜底（_has_reached_clean_boundary → _sequence_render）。
    _first_open_think = md.find("<think>")
    _first_close_think = md.find("</think>")
    if _first_close_think != -1 and (_first_open_think == -1 or _first_close_think < _first_open_think):
        return 0, []
    _first_open_tool = md.find("<tool>")
    _first_close_tool = md.find("</tool>")
    if _first_close_tool != -1 and (_first_open_tool == -1 or _first_close_tool < _first_open_tool):
        return 0, []
    # 插件注册 tag 同防护：切片起点落在未闭合 tag 内部（历史遗留基线）时，
    # 第一个 close 在 open 之前 → 整个切片不产出，交给全量渲染兜底
    for _tag in _registered_tag_names_safe():
        _fo = md.find(f"<{_tag}>")
        _fc = md.find(f"</{_tag}>")
        if _fc != -1 and (_fo == -1 or _fc < _fo):
            return 0, []

    segments = []
    stable_len = start
    i = start
    n = len(md)
    fence_open = False  # 是否在代码块内（跨段累计）
    fence_marker = ""  # 开栏标记（``` / ~~~）：同 marker 才闭合
    fence_start = 0  # fence 开启段起点偏移（fence 跨 \n\n 时闭合段需回溯到此）
    while i < n:
        # 硬边界：空行 \n\n（markdown 段落分隔）——闭合段**唯一**切段边界。
        # 句号类标点不是 markdown 段落边界，禁止在此切段（会拆裂同段文字，
        # 详见上方 _SENTENCE_END_CHARS 注释块的历史教训）。
        seg_end = md.find("\n\n", i)
        boundary_len = 2  # 空行占 2 字符，跳过
        if seg_end == -1:
            break  # 剩余文本无段落边界：整段未闭合（无稳定边界）→ 停止

        seg = md[i:seg_end]
        if not seg:
            # 空段（连续空行 / 段首恰为分隔符）：跳过，不产出
            i = seg_end + boundary_len
            continue
        # fence 状态推进：段内逐行扫行首标记，与 _last_para_break_outside_fence /
        # _has_unclosed_chart_fence 同语义（行首 ``` / ~~~ 开栏，同 marker 闭合，
        # fence 内内容不计数）。fence 内源码也可能含空行（HTML 常态）→ 开栏后
        # 仍需逐段推进状态。
        # 🐛 旧实现 count("```") 奇偶：①看不见 ~~~ 围栏——图表 fence 用 ~~~
        # 开栏（HTML 内容含 ``` 时模型常换 ~~~ 避冲突）时内容被当普通段落
        # 逐段产出，_render_stable_segment 独立 convert 失去 fence 上下文 →
        # CSS 生肉以裸文本泄露到正文（流式结束全量渲染才消失）；②行内 ```
        # 也计数，与行首状态机口径漂移。
        was_open = fence_open
        if "`" in seg or "~" in seg:
            for line_start, _, end in _fence_line_marks(seg):
                line = seg[line_start : end if end >= 0 else None]
                if fence_open:
                    if line.rstrip() == fence_marker:
                        fence_open = False
                        fence_marker = ""
                elif opening := _FENCE_MARKER_RE.match(line.lstrip()):
                    fence_open = True
                    fence_marker = opening.group()
                    fence_start = i
        if fence_open:
            # fence 开启未闭合（本段开栏 / fence 内延续 / 闭后又开）→ 不产出，
            # fence 状态延续到下一段
            i = seg_end + boundary_len
            continue
        if was_open:
            # 🐛 修复（流式闪现孤立空代码块）：fence 跨 \n\n 时闭合段只是代码块
            # 尾部，若单独产出：①开启段/中间段落在 stable 内却从未追加
            # （updateContentAppend 删增量节点时连带删掉 tail 行内渲染的完整
            # 代码块）；②尾段经 _sanitize_incomplete_markdown 补闭合渲染成
            # 「半截正文 + 空 Plain Text 代码块」，全量渲染才恢复。
            # 回溯到 fence 开启段起点，把整个 fence 区间作为完整闭合段产出。
            seg = md[fence_start:seg_end]

        # fence 已闭合（或与 fence 无关）：检查 think/tool 配对是否闭合
        # think 配对守卫必须用真实标签 `<think>` / `</think>`（与 _build_incremental_md
        # 生成的标签一致）。旧代码误用 ` think` / ` response`：`<think>` 不含子串
        # ` think`、`</think>` 不含 ` response`，count 恒 0 → 守卫恒不触发 → 多段思考
        # 内容（含 \n\n）被在中间切碎成 `<think>段1` + `段2</think>`，后者无 `<think>`
        # 开头 → _inject_think_cards 当普通正文渲染 → 思考内容泄漏到正文（高块闪现）。
        if seg.count("<think>") > seg.count("</think>"):
            break  # think 未闭合 → 停止（尾部留在稳定区之外）
        if seg.count("<tool>") > seg.count("</tool>"):
            break  # tool 未闭合 → 停止
        # 插件注册 tag（如 <mood>，人格块常含 \n\n 多段落）未闭合 → 停止：
        # 半截 tag 段若照常产出，基线推进到 tag 内部，闭合后的 tail 无 open 有
        # close → 孤立 close 被清理、内容当正文渲染（泄漏后随全量渲染消失）
        if _has_unclosed_registered_tag(seg):
            break

        # 该段完整闭合：产出
        segments.append(seg)
        stable_len = seg_end + boundary_len
        i = seg_end + boundary_len

    return stable_len, segments


def _render_stable_segment(md_seg: str, compact: bool = False, lazy_body: bool = False) -> str:
    """B1: 渲染单个闭合段为 HTML（差量增量渲染的段落级快速路径）。

    与 _render_markdown_to_html_worker 管线一致（sanitize→inject→md.convert→
    代码块高亮包装），差量段与全量渲染产物对齐（含 pygments 高亮 + copy 按钮
    + 语言标签），避免"流式期间代码块素色、结束后变高亮"的形态跳变。
    小段同步渲染耗时 <1ms，无需线程池。

    Args:
        md_seg: 单个完整闭合的 markdown 段落
        compact: 工具/思考区简洁模式开关（与全量渲染 _tool_compact_mode 对齐，
            避免差量/全量渲染形态分裂——差量段硬编码 compact=False 会把 think
            渲染成折叠框 think-block，而全量渲染简洁模式下渲染成 think-compact，
            导致差量段与后续全量段形态不一致）。

    Returns:
        该段的 HTML（不含外层容器包裹，供 updateContentAppend 追加）
    """
    safe_md = _sanitize_incomplete_markdown(md_seg)
    safe_md = _protect_inline_svg_blocks(safe_md)
    safe_md = _extract_formulas(safe_md)  # KaTeX 公式提取
    safe_md = _unwrap_code_blocks_with_context_links(safe_md)
    safe_md = _inject_context_links(safe_md)
    # fence 内容保护：代码块内协议标签不被 inject 抽出渲染成假卡片
    _fences, safe_md = _extract_fenced_code(safe_md)
    processed_md = _inject_think_cards(safe_md, True, compact=compact)
    processed_md = _inject_tool_blocks(processed_md, True, compact=compact, lazy_body=lazy_body)
    processed_md = _inject_hook_blocks(processed_md, True)
    processed_md = _inject_tag_cards(processed_md, True, compact=compact)
    processed_md = _restore_fenced_code(processed_md, _fences)
    md = get_markdown_instance()
    md.reset()
    html = md.convert(processed_md)
    # 🐛 修复（结构错乱）：差量段缺 _wrap_code_blocks_with_copy_button_web，
    # 代码块在流式期间渲染为素色 <pre>（无 pygments 高亮、无 copy 按钮、
    # 无语言标签），流式结束全量渲染才补全 → 用户感知"代码块结束后才变样"。
    # 与全量渲染管线对齐补包装（主线程同步渲染，全局 formatter 缓存安全）。
    html = _wrap_code_blocks_with_copy_button_web(html)
    html = number_ordered_lists(_resolve_image_src(html))
    return html


# ── [PERF] 尾部行内渲染的「纯文本快路径」─────────────────────────────────
# 流式期间 _render_tail_inline 每次都要把整个 tail 走一遍完整管线（sanitize →
# 公式提取 → code 解包 → 上下文链接 → fence 抽取 → think/tool/hook/tag 四次
# inject → md.convert → 图片解析），是十余次 O(tail) 扫描 + 一次完整 markdown
# 转换。中文正文绝大多数时候 tail 是**纯文本**（没有 `` ` `` `*` `[` 等任何
# markdown 语法），此时这些扫描全部是无效功。
#
# 命中快路径时直接 escape 输出（与 nl2br 扩展对齐：空行分段、段内换行转
# <br>），把 O(tail) × 10+ 降为 O(tail) × 1。判据保守：只要出现任一语法字符
# 就退回完整管线，**宁可少快一次，不可错渲染一次**。
# 尾部代码块包装（pygments 高亮 + copy 按钮 + 语言标签）的规模上限（字符）。
# [T35] _render_inline_tail 原本**不包装**代码块 —— 与全量渲染
# （_render_markdown_to_html_cached_impl）和差量段（_render_stable_segment）
# 都不一致：流式期间代码块是素色 <pre>（实测同一段 md：inline_tail 87 字节
# vs 全量 2663 字节，差 30 倍），流式结束全量渲染时才变成带高亮/行号/语言
# 标签的卡片 → 每轮回答结束都「代码块整体变样」一次，也是差量收尾产物与
# 全量不一致的根因。补上包装后二者字节级一致。
# 代价：pygments 是 tail 渲染里最贵的一步（200 行 ≈ 5.7ms，而整段 markdown
# convert 只要 0.2ms）。流式期间代码块单调增长、每轮 tail 都重高亮整块 →
# O(n²)。超过本阈值退回素色，结束后由全量渲染补齐。
_TAIL_CODE_WRAP_MAX_CHARS = 4000

# 单字符已经覆盖图片、引用、标题、围栏和表格。行首规则只在有候选标点时扫描。
_TAIL_MARKER_RE = re.compile(r"[`*_~\[\]#<>|\\$]")
_TAIL_LINE_RE = re.compile(r"^\s{0,3}(?:(?:[-+]|\d+[.)])\s|---+$)", re.MULTILINE)


def _has_tail_markup(text: str) -> bool:
    if _TAIL_MARKER_RE.search(text) or "http://" in text or "https://" in text:
        return True
    if "-" in text or "+" in text or "." in text or ")" in text:
        return _TAIL_LINE_RE.search(text) is not None
    return False


def _render_plain_tail(text: str) -> str:
    """纯文本尾部的等价 HTML（仅供 _render_inline_tail 快路径使用）。

    与 markdown + nl2br 的输出对齐：空行分段为 <p>，段内单换行转 <br>。
    """
    parts = []
    for para in text.split("\n\n"):
        para = para.strip("\n")
        if not para.strip():
            continue
        parts.append("<p>" + escape(para).replace("\n", "<br>") + "</p>")
    return "".join(parts)


# 仅保留一帧，以完整文本判等。输入和 HTML 共同计费，避免超长尾帧常驻。
@render_cache(maxsize=1, max_bytes=512 * 1024)
def _render_inline_tail(md_text: str, compact: bool = False) -> str:
    return _render_inline_tail_uncached(md_text, compact)


def _render_inline_tail_uncached(md_text: str, compact: bool = False) -> str:
    """渲染流式未闭合尾部为行内 HTML（差量渲染的即时格式化路径）。

    解决：无空行分隔的长段落（大模型常见输出，尤其中文）在流式期间
    `_extract_closed_segments` 找不到 `\\n\\n` 闭合边界，尾部只能以纯文本
    （textContent）显示 → `**加粗**`、`` `code` ``、`[链接](url)` 等 markdown
    源码字面呈现，直到流式结束全量渲染才格式化（用户感知"内容与最终不符"）。

    与 _render_stable_segment（逐段独立 convert）不同：尾部**整体**一次
    convert，未闭合的段落/列表/引用/代码块结构在单一 markdown 上下文中
    保持正确（不拆段）；未闭合的行内语法（如 `**加粗`）由 markdown 库
    原样输出（字面显示），闭合后由下一次渲染补全。

    含 think/tool 标签的尾部**整体跳过**（返回空串）：思考/工具内容应交由
    _inject_think_cards / _inject_tool_blocks 渲染为卡片/工具块，此处渲染
    会导致内容泄漏为正文。调用方 _render_tail_inline 已用
    _has_unclosed_think_or_tool 拦截未闭合场景。

    Returns:
        行内渲染的 HTML（不含外层 <p> 包裹的额外处理，供 JS innerHTML 注入；
        节点带 data-incremental 标记，后续差量/全量渲染会整体替换）
    """
    if not md_text or not md_text.strip():
        return ""
    # 🐛 防御：tail 含任何 think/tool 标签（已闭合或未闭合）都不在此渲染——
    # 只删标签会把思考内容泄漏到正文；它们应由差量段/全量渲染
    # （_inject_think_cards / _inject_tool_blocks）正确处理为思考卡片/工具块。
    # 调用方 _render_tail_inline 已用 _has_unclosed_think_or_tool 拦截未闭合
    # 场景，此处双保险（防御历史残段/异常路径）。
    if "<think>" in md_text or "</think>" in md_text or "<tool>" in md_text or "</tool>" in md_text:
        return ""
    # [PERF] 纯文本快路径：无任何 markdown / 公式 / 扩展语法时直接 escape 输出，
    # 跳过下方十余道 O(tail) 扫描与一次完整 markdown 转换。中文正文命中率极高
    # （实测长段落流式下这是主线程最大的单项开销）。
    if not _has_tail_markup(md_text):
        return _render_plain_tail(md_text)
    safe_md = _sanitize_incomplete_markdown(md_text)
    safe_md = _extract_formulas(safe_md)  # KaTeX 公式提取
    safe_md = _unwrap_code_blocks_with_context_links(safe_md)
    safe_md = _inject_context_links(safe_md)
    # fence 内容保护：代码块内协议标签不被 inject 抽出渲染成假卡片
    _fences, safe_md = _extract_fenced_code(safe_md)
    processed_md = _inject_think_cards(safe_md, True, compact=compact)
    processed_md = _inject_tool_blocks(processed_md, True, compact=compact)
    processed_md = _inject_hook_blocks(processed_md, True)
    processed_md = _inject_tag_cards(processed_md, True, compact=compact)
    processed_md = _restore_fenced_code(processed_md, _fences)
    md = get_markdown_instance()
    md.reset()
    html = md.convert(processed_md)
    # [T35] 与全量/差量段渲染对齐：补代码块包装（pygments 高亮 + copy 按钮 +
    # 语言标签）。缺它时流式期间代码块是素色 <pre>，结束全量渲染才变样 ——
    # 每轮回答结束一次的可见「代码块变脸」，且让差量收尾产物与全量不一致。
    # 规模保护：超大 tail 不做整页高亮（成本说明见 _TAIL_CODE_WRAP_MAX_CHARS），
    # 但渲染型 fence 必须单独升级 —— 整页跳过会把已闭合的 echarts / mermaid
    # 降级成 <pre><code>（用户可见「图表回退成代码」），未闭合的图表 fence
    # 更是直接裸露半截 JSON。普通代码块仍保持素色（口径与跳过时一致）。
    if len(md_text) <= _TAIL_CODE_WRAP_MAX_CHARS:
        try:
            html = _wrap_code_blocks_with_copy_button_web(html)
        except Exception:  # 包装失败绝不能让正文消失：保留未包装的 HTML
            pass
    else:
        try:
            html = _promote_render_fences_html(html)
        except Exception:  # 同上：降级失败保留原 HTML
            pass
    html = number_ordered_lists(_resolve_image_src(html))
    return html


# ── 流式活动坞（Streaming Dock）骨架资产 ──
# [T44] 坞态不再沉底：简洁模式下工具/思考区**始终在卡片顶部**，正文按自然
# 高度跟在下面，只保留「流式期间工具区限高内滚」+「结束时同帧折叠」两件事。
# 历史：原设计用 CSS order 把工具区沉到底部、正文 600px 限高内滚（双层滚动），
# 用户诉求「一开始就在上面」→ order 调换与正文限高全部移除（沉底没有意义）。
# 由 Python 在流式开始/结束时注入 _setStreamingDock(true/false) 切换。
_STREAMING_DOCK_CSS = """
                /* ── 坞态：工具区限高内滚（位置不动，仍在本就居顶的 #tool-section） ──
                   流式期间工具/思考条目数量不可控，不限高会把正文一路顶出视口；
                   264px ≈ 9-10 行，常规工具序列可看到实时进度，且卡片总高不随
                   流式膨胀。 */
                /* 只约束当前已落地的视口；scrollHeight 仍保留真实文档高度用于 Qt 上报。 */
                .compact-reading:not(.dfx-full-card) body.streaming-dock.dock-collapsed-footer:not(.dfx-grouped) {
                    max-height: min(100vh, var(--dfx-body-max-h, 3000px));
                    box-sizing: border-box;
                }
                .compact-reading body.streaming-dock.dock-collapsed-footer:not(.dock-reading) #content-placeholder + #tool-section {
                    position: sticky;
                    bottom: 0;
                    background-color: var(--bg);
                }
                body.streaming-dock #tool-content {
                    max-height: 264px;
                }
                /* ── [T38] 空正文折叠 ──
                   长工具循环期间（LLM 连续调工具、尚未输出正文）正文区没有任何
                   可见内容，仍会占一段空白；判据由 reportHeight 维护
                   （body.cp-blank）：正文无可见文本且无图片/公式/表格等实体内容时
                   置位，有内容即摘除。 */
                body.streaming-dock.cp-blank:not(.dfx-grouped) #content-placeholder {
                    display: none;
                }
"""

_STREAMING_DOCK_JS = """
                // ===== 流式活动坞（Streaming Dock）=====
                // [T44] 只切工具区限高，**不做位置调换**：工具/思考区始终在卡片
                // 顶部、正文在其下方自然生长（原 order 沉底 + 正文 600px 限高内滚
                // 的双层滚动已移除）。
                window._streamingActive = false;
                function _setStreamingDock(active, collapseAfter) {
                    // 仅简洁模式启用坞态
                    var on = !!active && !!window._toolCompactMode;
                    var wasOn = document.body.classList.contains('streaming-dock');
                    window._streamingActive = !!active;
                    // 用兄弟节点控制工具动画，避免切换时逐一作废正文中的 SVG 缓存。
                    document.head.toggleAttribute('data-tool-activity', !!active);
                    if (on === wasOn) return;
                    var ts = document.getElementById('tool-section');
                    document.body.classList.toggle('streaming-dock', on);
                    // [T30] 归位同帧折叠：坞态归位会让 #tool-content 从 264px 限高
                    // 展开到自然高度（工具多时暴涨数百 px），随后 finish 流程又立刻
                    // 把它折叠回 0 —— 「先胀后缩」的往返峰是结束态剧烈抖动的主因，
                    // 而终态本来就是折叠，中间那次全展开纯属浪费。collapseAfter=true
                    // 时在同一同步块内连置折叠属性：两个 max-height 变化合并为一帧，
                    // 浏览器只算一条 264px→0 的过渡曲线，自然高度峰值从不进布局。
                    // 折叠的 transitionend 终值单报由函数尾部统一的
                    // _beginToolSectionTransition 承接（本帧内开启抑制，无漏报窗口）。
                    if (on === false && wasOn && collapseAfter && (window._toolCompactMode !== false) && ts) {
                        ts.setAttribute('data-collapsed', 'true');
                        var _sepC = document.getElementById('tool-separator');
                        if (_sepC) _sepC.setAttribute('aria-expanded', 'false');
                    }
                    if (!on && wasOn) {
                        // 归位后滚到底部展示最新条目——仅当用户未在上方阅读时；
                        // 用户上滚查看中则保持其位置（内容未更新，不打扰阅读）。
                        // 注：工具区高度变化引起的正文位移由外层聊天列表的
                        // HeightCommitBatch 锚点补偿承接（卡片自身不做 scrollTop 调整）。
                        var tc = document.getElementById('tool-content');
                        if (tc && tc._userScrolledUp && _dfxNearBottom(tc)) tc._userScrolledUp = false;
                        if (tc && !tc._userScrolledUp) { _progScroll(tc, tc.scrollHeight); }
                    }
                    // 高度变化（工具区自然高度 ↔ 264px 限高）后报告文档高度。
                    // 切换会触发 #tool-content 的 max-height 200ms 过渡 →
                    // 用过渡感知报告（抑制中间态，终值单报），无内容时退回 debounced。
                    var _tsHasContent = ts && ts.style.display !== 'none' && ts.offsetHeight > 0;
                    if (_tsHasContent && typeof _beginToolSectionTransition === 'function') {
                        _beginToolSectionTransition();
                    } else if (typeof reportHeightDebounced === 'function') {
                        reportHeightDebounced();
                    }
                }
"""

# ── 复用前的内容清理（保留骨架）──
# 归还 WebViewPool 时执行：只清空内容容器与易失状态，**不重建文档**。
# 与 setHtml("") 相比省掉一次文档重建 + 骨架 JS 重新执行（setInterval /
# ResizeObserver / 事件监听全套重注册），加载大会话时批次反复卸载重建的
# 内存与 CPU 成本显著下降。
_RESET_CONTENT_FOR_REUSE_JS = """
                (function () {
                    // 已归还的滚动位置在移除正文前一次清空，避免重置中途反复排版空容器。
                    if (window._dfxFrontier) {
                        for (const element of [document.body, document.getElementById('content-placeholder'), document.getElementById('tool-content')]) {
                            if (element && element.scrollTop) element.scrollTop = 0;
                        }
                        window._dfxHistoryTag?.remove();
                        delete window._dfxHistoryTag;
                    }
                    window._dfxBandMarker?.remove();
                    delete window._dfxBandMarker;
                    document.documentElement.style.removeProperty('--dfx-page-top');
                    window._dfxBandStyle?.remove();
                    delete window._dfxBandStyle;
                    document.getElementById('dfx-svg-progress')?.remove();
                    // 摘录控件可能先于复用页面销毁，清掉随正文提交的交接底色。
                    document.head.querySelector('style[id^="dfx-history-backdrop-"]')?.remove();
                    var c = document.getElementById('content-placeholder');
                    if (c) { c.innerHTML = ''; c.removeAttribute('data-pending-break'); if (!window._dfxFrontier) c.scrollTop = 0;
                        delete c._groupOverrides; }
                    document.body.classList.remove('dfx-grouped', 'dock-reading');
                    window._dfxSetResizing?.(false);
                    window._dfxCancelGroupMotion?.();
                    var t = document.getElementById('tool-content');
                    if (t) { t.innerHTML = ''; if (!window._dfxFrontier) t.scrollTop = 0; }
                    // 计数药丸复位：清空工具区不等于清空头部文本，不复位会让
                    // 复用卡在新内容到达前顶着上一张卡的「N 次思考 · N 次操作」
                    var _tsc = document.querySelector('#tool-separator > .ts-count');
                    if (_tsc) { _tsc.textContent = ''; _tsc.style.display = 'none'; }
                    var ts = document.getElementById('tool-section');
                    if (ts) { ts.removeAttribute('data-collapsed'); ts.style.display = 'none'; }
                    // 坞态/滚动跟随等易失标志复位（避免沿用上一张卡片的阅读状态）
                    document.body.classList.remove('streaming-dock');
                    document.head.removeAttribute('data-tool-activity');
                    window._clearToolEntries?.();
                    // [T38] 空正文折叠标志同样复位：上一张卡可能停在 cp-blank，
                    // 不复位会让新卡片一开始就隐藏正文区
                    document.body.classList.remove('cp-blank');
                    var _cpR = document.getElementById('content-placeholder');
                    if (_cpR) _cpR._blankState = undefined;
                    // 容器 expando 复位：容器元素跨卡片存活（只清 innerHTML），
                    // _userScrolledUp/_progDepth 等挂在元素上不会随内容清空消失。
                    // 上一张卡停在上滚阅读时，复用方一开始就带 true → 自动置底
                    // 全程跳过（新卡「滚到底也不跟随」的来源之一）。
                    if (_cpR) {
                        if (_cpR._dfxSettleTimer) clearTimeout(_cpR._dfxSettleTimer);
                        _cpR._dfxSettleTimer = 0;
                        _cpR._userScrolledUp = false;
                        _cpR._progDepth = 0;
                        _cpR._lastInputAt = 0;
                        _cpR._lastInputDir = 0;
                        _cpR._downScrollBaseMax = 0;
                        _cpR._dfxReleaseRaf = 0;
                    }
                    var _tcR0 = document.getElementById('tool-content');
                    if (_tcR0) {
                        if (_tcR0._dfxSettleTimer) clearTimeout(_tcR0._dfxSettleTimer);
                        _tcR0._dfxSettleTimer = 0;
                        _tcR0._userScrolledUp = false;
                        _tcR0._progDepth = 0;
                        _tcR0._lastInputAt = 0;
                        _tcR0._lastInputDir = 0;
                        _tcR0._downScrollBaseMax = 0;
                        _tcR0._dfxReleaseRaf = 0;
                    }
                    if (!window._dfxFrontier) document.body.scrollTop = 0;
                    window._userScrolledWithin = false;
                    window._userScrolledUp = false;
                    window._suppressScrollEvent = false;
                    window._streamingActive = false;
                    // 图表：vault 里的节点已随 innerHTML 清空，逐个 dispose 防孤儿实例
                    if (window.__chartVault && window.__chartVault.size) {
                        window.__chartVault.forEach(function (el) {
                            if (typeof window._disposeChartNode === 'function') window._disposeChartNode(el);
                        });
                        window.__chartVault.clear();
                    }
                    window._dfxCancelToolTransition?.();
                    // 队列中的折叠操作属于上一张卡，不能在新正文开始显示后再启动。
                    if (window._animQ) {
                        clearTimeout(window._animQ.timer);
                        window._animQ.items.length = 0;
                        window._animQ.running = false;
                    }
                    // 打字机缓冲（页面仍存活，若上一张卡有未揭示文本必须丢弃）
                    if (typeof window._twReset === 'function') window._twReset();
                })();
"""

# ── 打字机揭示队列（Typewriter Reveal Queue）骨架资产 ──
# 为什么需要它：
# 流式正文的到达节奏由**网络 chunk**决定（上游 80ms 批处理 + 令牌生成抖动，
# 中文长段落常无 \n\n 闭合段 → 安全定时器兜底 150~500ms 才渲染一次），
# 每次到达就把整块文本一次性塞进 DOM → 观感是"一块一块蹦出来"，没有打字机感。
# 队列把"到达节奏"与"显示节奏"解耦：Python 只管把文本 push 进来，
# JS 用 requestAnimationFrame 按帧揭示（~60fps），积压时用指数追赶收敛
# （CATCHUP_MS 内排空），既不拖慢最终显示，也不因突发 chunk 越拉越长。
#
# 与既有渲染路径的关系：
# - 揭示内容同样走 window._dfxAppendStreamText（与旧逻辑同一套段落/host 判定）；
# - updateContent / updateTailHtml / updateContentAppend 会**整体替换**增量节点，
#   且 Python 侧 markdown 已包含全部文本（含未揭示部分），故入口调用 _twReset()
#   丢弃缓冲即可，不会丢字。
_TYPEWRITER_JS = """
                // ===== 打字机揭示队列 =====
                window._tw = {
                    buf: "",          // 待揭示文本
                    raf: 0,           // rAF 句柄（0 = 未运行）
                    last: 0,          // 上一帧时间戳
                    enabled: true,    // 总开关（灰度/降级用）
                    CATCHUP_MS: 110,  // 目标追赶窗口：积压在此时间内排空
                    NORMAL_FRAME_MS: 33,  // 正常帧间隔基准（30fps）：不超过此值则 clamp 行为不变（打字机动效保留）
                    BURST_LEN: 400,   // 超过该积压视为突发，加速揭示
                    GATE_MIN_BUF: 3,  // DOM 替换闸门：缓冲不高于此值即执行（跳变量上限）
                    GATE_STILL_MS: 60,      // 静默窗：距最近一次 push 超此毫秒即认为"间隙"，可执行替换
                    GATE_POLL_MS: 30,       // 静默窗轮询间隔（buf 空时 rAF 停摆，需独立轮询）
                    GATE_MAX_WAIT_MS: 400,  // 硬上限：连续高速流式下防格式化无限延后
                    BOOST_FACTOR: 0.3,      // 挂起期间揭示加速（τ × 此系数）
                    pushed: 0,        // 累计 push 字符数
                    _boost: false,    // 闸门挂起中：揭示加速标记
                    _force: false,    // 强制执行一次标记（超时兜底路径放行，防自我挂起）
                    _lastPushAt: 0,   // 最近一次 push 时刻（静默窗判定）
                    _gateDeadline: 0, // 挂起硬上限时刻
                    // [T31] 挂起的 DOM 替换改为 FIFO 队列（原单槽覆盖）：
                    // updateContentAppend 的 newHtml **只含本轮新闭合段**（Python 侧
                    // 每轮推进 _stable_md_len，后续轮次不再包含早前段），因此
                    // 「新任务含更多文本、旧任务语义被包含」的前提对它不成立 ——
                    // 单槽覆盖 = 被覆盖那轮的段格式化 HTML 永不落地，而紧随的替换
                    // 又无条件移除全部 [data-incremental] 节点（含承载该段纯文本的
                    // 节点）→ 该段从屏上消失且无人补回（用户可见“流式正文偶发丢段”）。
                    // 实测：40 段 × 30ms 喂入，闸门覆盖 3 次 → 流式态缺 7 个段落 token；
                    // 禁用闸门后覆盖 0 次、缺失 0。
                    _gateQueue: [],   // 挂起的 DOM 替换队列（按序执行，不丢任务）
                    _gateTimer: 0,    // 静默窗轮询句柄
                    _gateExtra: ''    // 挂起期间新 push 的文本（不在替换快照里，替换后补回）
                };
                window._twPush = function (text) {
                    var st = window._tw;
                    if (!st || !st.enabled || !text) return;
                    // 骨架尚未注册追加函数（理论上不会发生）：退化为直接调用
                    if (typeof window._dfxAppendStreamText !== 'function') return;
                    st.buf += text;
                    st.pushed += text.length;
                    st._lastPushAt = performance.now();
                    // 闸门挂起期间的新文本不在替换快照里：记账并在替换后补回
                    // （它已随揭示上屏，替换会整段移除，不补回就真丢了）
                    if (st._gateQueue.length) st._gateExtra += text;
                    // 异常态绝对保险：正常指数追赶下 buf 稳态 ~几百字符；超 2000 =
                    // 揭示链被闸门/rAF 饥饿卡死，此时打字机动效已无观感价值，瞬时
                    // 全显优于继续追。_twFlush 会 cancel rAF 并清 buf，必须直接
                    // return，不得再走下方 rAF 分支重起动画链。
                    if (st.buf.length > 2000) { window._twFlush(); return; }
                    if (!st.raf) {
                        st.last = performance.now();
                        st.raf = requestAnimationFrame(window._twStep);
                    }
                };
                window._twStep = function (ts) {
                    var st = window._tw;
                    if (!st) return;
                    st.raf = 0;
                    if (!st.buf) return;
                    var now = (typeof ts === 'number' && ts > 0) ? ts : performance.now();
                    var _raw = Math.max(1, now - st.last);
                    st.last = now;
                    // 🐛 掉帧自适应追赶（2026-10-26）：原逻辑把 dt 硬 clamp 到 200ms，
                    // 主线程繁忙（每轮 42 个 MCP schema 拼装 + hook + 工具执行 + 哨兵
                    // 全量补渲）导致帧间隔拉到 300ms+ 时，每帧揭示量仍按 200ms 算 ——
                    // 指数追赶速度低于积压增长速度，形成「主线程忙 → rAF 饿 → dom 停滞
                    // → 哨兵补渲 → 主线程更忙」的自我强化循环（真机实证：08:58~08:59
                    // 每分钟稳定 4~5 次 content-sentinel，dom 每 2s 仅涨 2~6 字符而
                    // md 同期涨 600~1900）。
                    // 改按实际经过时间补偿：帧间隔 <= NORMAL_FRAME_MS 时 dt 取原 clamp
                    // 值（打字机动效不变）；超出部分说明欠账，按真实时长计入，每帧一次
                    // 补足欠账量。积压仍会在 CATCHUP_MS 内排空，用户观感是"追平"而非
                    // 瞬时全显。2000 字符的 _twFlush 上限保留作最终保险。
                    var _over = Math.max(0, _raw - st.NORMAL_FRAME_MS);
                    var dt = Math.max(1, Math.min(200, _raw)) + _over;
                    // 揭示时间常数：闸门挂起中（等替换）时缩短，尽快把积压放完
                    // ——跳变量 = 执行替换时的剩余缓冲，加速直接压低它
                    var _tau = st.CATCHUP_MS;
                    if (st._boost) _tau = Math.max(16, st.CATCHUP_MS * (st.BOOST_FACTOR || 0.3));
                    // 每帧揭示量：按"剩余缓冲在 CATCHUP_MS 内排空"做指数追赶（最少 1 字）
                    var n = Math.max(1, Math.ceil(st.buf.length * (dt / _tau)));
                    // 突发积压（网络一次送来一大段）：提高下限，避免越拖越长
                    if (st.buf.length > st.BURST_LEN) {
                        n = Math.max(n, Math.ceil(st.buf.length / 8));
                    }
                    var slice = st.buf.slice(0, n);
                    st.buf = st.buf.slice(n);
                    // [PERF] 高度上报节流：揭示是每帧进行，但高度上报会触发
                    // reportHeight → Python setFixedHeight → Chromium 视口变化 →
                    // 重排的回环。按帧上报会让回环频率翻数倍（流式卡顿来源），
                    // 这里限制上报频率——与旧"按 chunk 上报"的节奏一致。
                    // [T29] 80 → 40ms：目标值进入 Python 追踪的频率。应用侧
                    // （追踪 tick 30ms 节拍）已连续化且回环被封死，上报端唯一
                    // 代价是 console.log IPC（微秒级），收紧只减滞后不增成本。
                    var _skipReport = (now - (st.reportedAt || 0)) < 40;
                    if (!_skipReport) st.reportedAt = now;
                    try {
                        window._dfxAppendStreamText(slice, _skipReport);
                    } catch (e) {}
                    // 缓冲降到水位（或已空）：执行挂起的 DOM 替换
                    if (st._gateQueue.length && st.buf.length <= (st.GATE_MIN_BUF || 3)) {
                        window._twDrainGate();
                    }
                    // ⚠️ 不得在此 return：drainGate 后 buf 可能仍非空（非水位路径），
                    // 提前返回会断掉 rAF 链，残留文本不再揭示
                    if (st.buf) {
                        st.raf = requestAnimationFrame(window._twStep);
                    }
                };
                // ── DOM 替换闸门（消除"成块蹦字"）──
                // 背景：updateTailHtml / updateContentAppend 会用「含全部文本」的
                // 格式化 HTML 整体替换增量节点，并在入口 _twReset() 丢弃未揭示缓冲
                // —— 揭示途中被打断时，文字从"已揭示量"瞬跳到"全量"（实测每
                // ~200ms 一次、单次 4~9 字符），观感就是"一顿一顿成块蹦出"。
                //
                // 执行时机（三者取先）：
                //   ① 缓冲降到水位（buf <= GATE_MIN_BUF）：跳变量压到水位以内；
                //   ② 静默窗（距最近 push >= GATE_STILL_MS）：chunk 间隙到了——
                //      持续流式下 buf 稳态高于水位，仅靠①永不触发（只能等超时 →
                //      大跳变），间隙是天然的"文字已停在屏上"时刻；
                //   ③ 硬上限（挂起累计 >= GATE_MAX_WAIT_MS）：防格式化无限延后。
                // 挂起期间揭示加速（τ×BOOST_FACTOR），尽快把积压放完压低①的等待。
                // 返回 true = 已挂起；返回 false = 立即执行（缓冲已在水位内）。
                window._twGate = function (fn) {
                    var st = window._tw;
                    if (!st || !st.enabled || typeof fn !== 'function') return false;
                    // 强制执行标记（超时兜底 / 排空放行）：本次放行，防自我挂起
                    if (st._force) { st._force = false; return false; }
                    if (!st.buf || st.buf.length <= (st.GATE_MIN_BUF || 3)) return false;
                    // [T31] 入队而非覆盖：追加语义的 updateContentAppend 之间互相
                    // 不包含（newHtml 只含本轮新闭合段），覆盖即永久丢失该段。
                    st._gateQueue.push(fn);
                    // 清空 extra：新快照含旧 extra 的全部文本（Python 侧 markdown
                    // 是单调增长的），旧账不清会重复补回
                    st._gateExtra = '';
                    st._boost = true;
                    if (!st._gateTimer) {
                        // 静默窗轮询：buf 揭示完时 rAF 链停摆，静默判定必须独立于
                        // _twStep（否则高速流式挂起后无人检查窗口）
                        st._gateDeadline = performance.now() + (st.GATE_MAX_WAIT_MS || 400);
                        st._gateTimer = setInterval(function () {
                            var now = performance.now();
                            var quiet = (now - (st._lastPushAt || 0)) >= (st.GATE_STILL_MS || 60);
                            if (quiet || now >= st._gateDeadline) {
                                window._twDrainGate();  // 内部 clearInterval
                            }
                        }, st.GATE_POLL_MS || 30);
                    }
                    return true;
                };
                window._twDrainGate = function () {
                    // 执行挂起的 DOM 替换（水位 / 静默窗 / 硬上限）
                    var st = window._tw;
                    if (!st || !st._gateQueue.length) return;
                    if (st._gateTimer) { clearInterval(st._gateTimer); st._gateTimer = 0; }
                    st._boost = false;
                    var queue = st._gateQueue;
                    var extra = st._gateExtra;
                    st._gateQueue = [];
                    st._gateExtra = '';
                    // 强制放行：f 内部重入渲染入口 → _twGate 时必须直接执行
                    // （硬上限路径下缓冲可能仍高于水位，无此标记会再次挂起自己 →
                    //  替换永不执行、格式化永久停留纯文本）
                    // [T31] 按序执行全部挂起任务（原实现为单槽，后者覆盖丢弃前者）：
                    // updateContentAppend 各轮的 newHtml 互不包含（只含本轮新闭合段），
                    // 覆盖即该段格式化 HTML 永不落地 → 随后替换又移除 [data-incremental]
                    // 节点 → 该段从屏上消失。逐任务独立 try：单个失败不阻断其余。
                    for (var _qi = 0; _qi < queue.length; _qi++) {
                        st._force = true;
                        try {
                            queue[_qi]();
                        } catch (e) {
                        } finally {
                            // f 未重入（异常/其他路径）时清理，防标记外泄误放行下一次
                            st._force = false;
                        }
                    }
                    // 替换快照不含挂起期间新 push 的文本：替换后补回。走 _twPush
                    // 而非直接上屏 —— 保留打字机节奏，避免补回本身变成一次跳变
                    // （挂起期间该文本已在屏上，同帧重排无闪烁）。
                    if (extra) {
                        try { window._twPush(extra); } catch (e) {}
                    }
                };
                window._twFlush = function () {
                    // 立即揭示全部（需要"当前文本必须已在 DOM"的场景）
                    var st = window._tw;
                    if (!st) return;
                    if (st.raf) { cancelAnimationFrame(st.raf); st.raf = 0; }
                    // 挂起的 DOM 替换作废：flush 后的调用方（updateContent）
                    // 会用含全部文本的新 HTML 整页替换，旧替换已无意义
                    if (st._gateTimer) { clearInterval(st._gateTimer); st._gateTimer = 0; }
                    st._gateQueue = [];
                    st._gateExtra = '';
                    st._boost = false;
                    if (st.buf) {
                        var all = st.buf;
                        st.buf = "";
                        // [#12 R3] updateContent 场景 flush 后立即整页替换，
                        // _dfxAppendStreamText 尾部的 auto-scroll 与
                        // _userScrolledWithin/_prevScrollTop 基线复位是有害副作用
                        // （滚到底随即被替换丢弃，body 滚动与跟随态却被污染）。
                        // 快照受影响状态、揭示后还原 → 纯揭示语义，不动 _dfx 本体；
                        // cp 的滚动位置由 _endDomUpdate 锚点机制接管。
                        var _svWithin = window._userScrolledWithin;
                        var _svPrev = window._prevScrollTop;
                        var _svBody = document.body ? document.body.scrollTop : 0;
                        try { window._dfxAppendStreamText(all); } catch (e) {}
                        if (document.body) document.body.scrollTop = _svBody;
                        window._userScrolledWithin = _svWithin;
                        window._prevScrollTop = _svPrev;
                    }
                };
                window._twReset = function () {
                    // DOM 已被整体替换：丢弃缓冲（Python 侧 markdown 已含全部文本，
                    // 新渲染结果自带这些文字，保留反而会重复）
                    var st = window._tw;
                    if (!st) return;
                    if (st.raf) { cancelAnimationFrame(st.raf); st.raf = 0; }
                    st.buf = "";
                    // 挂起的替换同样作废：它即将执行的替换对象（旧 DOM）已被本次
                    // 替换覆盖，残留执行会造成旧 HTML 回灌
                    if (st._gateTimer) { clearInterval(st._gateTimer); st._gateTimer = 0; }
                    st._gateQueue = [];
                    st._gateExtra = '';
                    st._boost = false;
                };
"""
_STREAM_APPEND_HELPERS_JS = f"""
            (function() {{
                // ── 流式占位提示（渲染型 fence 未闭合期间唯一可见反馈）──
                // 只注册一次（与 _dfxAppendStreamText 同款守卫）
                if (typeof window._dfxStreamNote === 'undefined') {{
                window._dfxStreamNote = {{
                    show: function(text) {{
                        var c = document.getElementById('content-placeholder');
                        if (!c || document.getElementById('dfx-stream-note')) return;
                        var note = document.createElement('div');
                        note.id = 'dfx-stream-note';
                        note.className = 'dfx-stream-note';
                        note.textContent = text || '';
                        c.appendChild(note);
                    }},
                    hide: function() {{
                        var n = document.getElementById('dfx-stream-note');
                        if (n && n.parentNode) n.parentNode.removeChild(n);
                    }}
                }};
                }}
                // ── 追加逻辑注册为全局函数（只注册一次）──
                // 打字机揭示队列（window._twPush）需要按帧调用同一套"把一段文本
                // 接到正文尾部"的逻辑；注册成函数后队列与直接调用共用一份实现，
                // 避免两处逻辑漂移（段落/host 判定一旦分叉就会出现跳位）。
                if (typeof window._dfxAppendStreamText !== 'function') {{
                window._dfxAppendStreamText = function(text, skipReport) {{
                if (window._dfxStreamNote) window._dfxStreamNote.hide();
                var c = document.getElementById('content-placeholder');
                if (!c || !text) return;
                // ── 尾部文本宿主定位 ──
                // rendered 尾部节点的 innerHTML 是 md.convert 产物（<p>/<ul>/<li>/<pre>…），
                // 直接把文本追加到节点本身会落在最后一个块级元素**之后**（另起一段）。
                // 下潜到最后一块级元素内，让文字接在已有文字后面**连续增长**。
                var _BLOCK_TAGS = {{P:1, UL:1, OL:1, LI:1, BLOCKQUOTE:1, PRE:1, H1:1, H2:1, H3:1, H4:1, H5:1, H6:1}};
                function _tailTextHost(node) {{
                    var host = node;
                    for (var _g = 0; _g < 6; _g++) {{
                        var lc = host.lastElementChild;
                        if (!lc) break;
                        if (lc.tagName === 'PRE') {{
                            // 代码块：文本承载在 <code> 内（行内 <code> 不下潜，
                            // 避免后续正文钻进行内代码）
                            host = (lc.lastElementChild && lc.lastElementChild.tagName === 'CODE')
                                ? lc.lastElementChild : lc;
                            break;
                        }}
                        if (!_BLOCK_TAGS[lc.tagName]) break;
                        host = lc;
                    }}
                    return host;
                }}
                // [PERF] 文本合并追加：帧级揭示（~60fps）下若每次都 appendChild 新建
                // 文本节点，一条 2000 字回复会产出 600+ 个 Text 节点 —— DOM 节点数
                // 膨胀，内存与后续 querySelectorAll / innerHTML 成本同步上升
                // （用户反馈"内存占用高了很多"的主因之一）。
                // 末尾已是文本节点时直接 appendData 合并 → 每段稳定 1 个文本节点。
                function _appendTextMerged(host, txt) {{
                    var lc = host.lastChild;
                    if (lc && lc.nodeType === 3) {{
                        lc.appendData(txt);
                    }} else {{
                        host.appendChild(document.createTextNode(txt));
                    }}
                }}
                function _newIncrementalP(txt) {{
                    var _p = document.createElement('p');
                    // [B1] 标记为增量纯文本节点：差量渲染追加格式化 HTML 时会先移除
                    _p.setAttribute('data-incremental', 'true');
                    _p.textContent = txt;
                    // 常驻图表骨架固定在正文末尾：新段落插在它之前，否则骨架被挤到中间
                    var _sk = c.lastElementChild;
                    if (_sk && _sk.classList && _sk.classList.contains('chart-skeleton')) c.insertBefore(_p, _sk);
                    else c.appendChild(_p);
                    return _p;
                }}
                // ── 智能段落处理 ──
                // 只有**段落分隔**（>=2 个换行）才新建 <p>；单个换行是 Markdown 软换行
                // （最终渲染为空格），必须接在当前段内 —— 否则每个 chunk 独占一行，
                // 流式期间整段正文被切成一堆碎片行。
                var lead = text.match(/^[\\r\\n]+/);
                var newlines = lead ? lead[0].replace(/\\r\\n/g, '\\n').length : 0;
                var last = c.lastElementChild;
                // 🐛 修复（流式文字跳位）：#char-count（字数统计空 DIV）拼在全量 HTML
                // 末尾，是 container 的 lastElementChild。不跳过它的话，全量渲染后
                // 的所有正文 chunk 都拿不到真实末块（稳定 <p>），落入"新建独立 <p>"
                // 兜底分支 → 源文同段文字被拆成独立行先蹦在最底部，下一轮渲染才
                // 合并回正文（用户感知"文字先换行出现在最下面，再跳回正确位置"）。
                if (last && last.id === 'char-count') last = last.previousElementSibling;
                // 常驻图表骨架固定在正文末尾（动画相位连续），文本必须接在它之前的
                // 正文块上，否则会钻进骨架内部
                if (last && last.classList && last.classList.contains('chart-skeleton')) last = last.previousElementSibling;
                if (newlines >= 2) {{
                    // 段落分隔：去掉前导换行，创建独立 <p>
                    var clean = text.replace(/^[\\n\\r]+/, '');
                    if (clean) {{
                        _newIncrementalP(clean);
                    }} else {{
                        // 纯分隔换行（chunk 里只有 \\n\\n）：**不建空节点** ——
                        // 空 <p> 的上下 margin 会凭空撑高一行，150~500ms 后又被
                        // tail 渲染移除，表现为"正文下方闪一段空白"。改为打挂起标记，
                        // 由下一个文字 chunk 建新段落（无空行抖动 + 段落立即正确）。
                        c.setAttribute('data-pending-break', '1');
                    }}
                }} else if (c.getAttribute('data-pending-break') === '1') {{
                    // 上一段以纯分隔换行收尾：新文字必须另起一段。
                    // 否则会短暂粘在上一段末尾，等下次 tail 渲染才分开 → 又是一次跳位。
                    c.removeAttribute('data-pending-break');
                    _newIncrementalP(text);
                }} else if (last && last.getAttribute('data-incremental') === 'true') {{
                    // 🐛 修复（流式文字碎片化）：增量节点（含 data-rendered 的尾部渲染节点）
                    // **就地追加文本节点**承接新文字，保持与已有内容连续。
                    // 旧逻辑对 data-rendered 节点新建独立 <p> —— 流式期间每个 chunk 都堆出
                    // 一个带段落间距的新行，观感就是"文字先在最后几行以片段形式冒出来，
                    // 随后 updateTailHtml 又把碎片合并回正文"（文字不断跳位重排）。
                    // appendChild(textNode) 既不覆盖已渲染的行内 HTML（textContent += 会把
                    // <strong>/<code> 抹回 markdown 源码形态），又让文字连续增长。
                    _appendTextMerged(_tailTextHost(last), text);
                }} else if (last && last.tagName === 'P') {{
                    // 🐛 修复（正文段落丢失）：最后是已格式化渲染的稳定段落（非增量节点）。
                    // 不能打 data-incremental 标记/原地追加——否则下次差量渲染
                    // updateContentAppend 移除全部 data-incremental 节点时会连带
                    // 删除该稳定段落（已渲染正文永久丢失，"内容显示不全"）。
                    // 新建增量节点承载：格式化段落必为已闭合段（\\n\\n 结尾），
                    // 后续文本属新段落，独立 <p> 结构正确。
                    _newIncrementalP(text);
                }} else {{
                    // 思考块 / 工具块 / 空容器等：新段落承载
                    _newIncrementalP(text);
                }}
                // 🐛 修复：同步 auto-scroll（无 setTimeout 渲染间隙），
                // 避免浏览器在异步间隙中 paint 出滚动位置不一致的画面。
                // 附加修复：auto-scroll 成功后复位 _userScrolledWithin，
                // 防止用户一次滚轮操作后永久丧失粘性滚底能力。
                // 用 scrollTop 差值识别用户滚动（替代原 200ms 时间窗，避免
                // 快速流式时时间窗永不过期导致用户滚轮被永久忽略）。
                window._suppressScrollEvent = true;
                if (!window._userScrolledWithin) {{
                    _autoScrollStreamingBody();
                }} else {{
                    var wasAtBottom = Math.abs(document.body.scrollHeight - document.body.scrollTop - document.body.clientHeight) < {AUTO_SCROLL_THRESHOLD};
                    if (wasAtBottom) {{
                        _autoScrollStreamingBody();
                        window._userScrolledWithin = false;
                    }}
                }}
                // 同步 _prevScrollTop，使 delta 检测有正确的基线
                window._prevScrollTop = document.body.scrollTop;
                window._autoScrollTime = performance.now();
                window._suppressScrollEvent = false;
                // skipReport：打字机揭示按帧调用，由队列侧节流（见 _twStep）
                if (!skipReport) reportHeightDebounced();
                }};  // ── _dfxAppendStreamText 定义结束 ──
                }}
            }})();
"""



# ── FLIP 位移动画 + 动画串行队列骨架资产 ──
# 背景：流式结束时「最终全量重排（innerHTML 整体替换）+ 自动折叠」两个动作叠加，
# 每个都带 200ms 过渡 → 视觉上是一次生硬跳变 + 动画互相抢帧的卡顿。
# [T44] 工具区沉底 ↔ 归位的 order 调换已移除，FLIP 仍用于重排/折叠的位移补间。
#
# 对策：
# 1) FLIP（First-Last-Invert-Play）：动作前记录关键容器/块的视口位置，
#    动作后把它们 transform 反向补偿回旧位置，再动画归零 → 位置变化被
#    "补间"成平滑位移，而不是瞬移。
# 2) 动画串行队列 _animEnqueue：归位 / 重排 / 折叠不再同时开跑，
#    按入队顺序一条一条放，避免三段 200ms 过渡叠加造成的掉帧与位置抖动。
_FLIP_JS = """
                // ===== 动画串行队列（结束态三段动画不叠加）=====
                window._animQ = { items: [], running: false };
                window._animEnqueue = function (fn, dur) {
                    var q = window._animQ;
                    if (!q) return;
                    q.items.push({ fn: fn, dur: dur || 0 });
                    if (!q.running) window._animNext();
                };
                window._animNext = function () {
                    var q = window._animQ;
                    if (!q) return;
                    var it = q.items.shift();
                    if (!it) { q.running = false; return; }
                    q.running = true;
                    try { it.fn(); } catch (e) {}
                    if (it.dur > 0) {
                        q.timer = setTimeout(window._animNext, it.dur);
                    } else {
                        window._animNext();
                    }
                };

                // ===== FLIP：位置突变 → 平滑位移 =====
                window._flipFind = function (key) {
                    if (!key) return null;
                    if (key.charAt(0) === '#') return document.getElementById(key.slice(1));
                    var kind = key.slice(0, 3);
                    var val = key.slice(3);
                    if (kind === 'tc:') return document.querySelector('[data-tool-call-id="' + val + '"]');
                    if (kind === 'bk:') return document.querySelector('[data-block-key="' + val + '"]');
                    if (kind === 'fk:') return document.querySelector('[data-flip-key="' + val + '"]');
                    return null;
                };
                // ⚡ 性能：capture 会强制同步布局（getBoundingClientRect），
                // 流式期间每次全量渲染都做一遍代价过高。只有在"即将发生位置突变"
                // 时（坞态归位 / 流式结束的最终重排）由调用方 arm 一个短窗口，
                // 窗口内才真正采集；其余渲染 capture 直接返回 null（零开销）。
                window._flipArm = function (ms) {
                    window._flipArmedUntil = performance.now() + (ms || 1200);
                };
                window._flipCapture = function () {
                    if (!(window._flipArmedUntil > performance.now())) return null;
                    var map = new Map();
                    ['tool-section', 'content-placeholder'].forEach(function (id) {
                        var el = document.getElementById(id);
                        if (el) map.set('#' + id, el.getBoundingClientRect());
                    });
                    document.querySelectorAll('[data-tool-call-id]').forEach(function (el) {
                        var id = el.getAttribute('data-tool-call-id');
                        if (id) map.set('tc:' + id, el.getBoundingClientRect());
                    });
                    document.querySelectorAll('[data-block-key]').forEach(function (el) {
                        var k = el.getAttribute('data-block-key');
                        if (k) map.set('bk:' + k, el.getBoundingClientRect());
                    });
                    // 思考块：流式态（.think-streaming）与完成态（.think-compact/
                    // .think-block）DOM 结构不同、block-key 也不同（内容哈希），
                    // 只有位置键 data-flip-key 能跨形态配对。
                    document.querySelectorAll('[data-flip-key]').forEach(function (el) {
                        var k = el.getAttribute('data-flip-key');
                        if (k) map.set('fk:' + k, el.getBoundingClientRect());
                    });
                    return map;
                };
                window._flipPlay = function (prev, dur) {
                    if (!prev || !prev.size || typeof window._animEnqueue !== 'function') return;
                    dur = dur || 200;
                    var moves = [];
                    prev.forEach(function (rect, key) {
                        var el = window._flipFind(key);
                        if (!el || !el.isConnected) return;
                        var r2 = el.getBoundingClientRect();
                        var dx = rect.left - r2.left;
                        var dy = rect.top - r2.top;
                        // 位移过小（亚像素/重排噪声）不做动画，避免无谓的 transform 抖动
                        if (Math.abs(dx) < 2 && Math.abs(dy) < 2) return;
                        moves.push({ el: el, dx: dx, dy: dy });
                    });
                    if (!moves.length) return;
                    window._animEnqueue(function () {
                        // Invert：先无过渡地搬回旧位置
                        moves.forEach(function (m) {
                            m.el.style.transition = 'none';
                            m.el.style.transform = 'translate(' + m.dx + 'px,' + m.dy + 'px)';
                        });
                        void document.body.offsetHeight;  // 强制同步样式，让跳变立即生效
                        // Play：过渡到 0（回到真实新位置）
                        moves.forEach(function (m) {
                            m.el.style.transition = 'transform ' + dur + 'ms cubic-bezier(0.22, 0.61, 0.36, 1)';
                            m.el.style.transform = '';
                        });
                        setTimeout(function () {
                            moves.forEach(function (m) {
                                m.el.style.transition = '';
                                m.el.style.transform = '';
                            });
                        }, dur + 40);
                    }, dur + 30);
                };
"""

# 正文容器（#content-placeholder）自动滚底 + 用户滚动跟踪。
# 🐛 修复（区域独立）：坞态下正文容器与工具区（#tool-content）是两个独立内滚动
# 容器。工具/思考区更新路径（流式块注入/完成块替换/_apply_viewer_height 高度
# 回调）同样会调用 _autoScrollStreamingBody()——原实现无条件
# _cp.scrollTop = _cp.scrollHeight 置底正文容器，而 _userScrolledWithin 只由
# body 的 scroll 事件置位（用户滚正文容器时 body 不滚，标志恒 false），
# 保护完全失效 → 工具区每来新内容就把正文拉底，打断阅读。
# 修复对齐工具区 _scrollToolContentToBottom 模式：用户主动上滚正文
# （_userScrolledUp）时不拉底，滚回底部附近自动恢复跟随；程序置底打
# _progScroll 标记防误判为用户滚动。
# 🐛 修复（区域独立 II）：_userScrolledUp 保护只覆盖"用户上滚过"的场景，
# 跟随态（标志 false）下工具/思考更新仍会把正文拉底——"工具与思考更新时
# 正文滚到固定位置"。语义修正：正文容器只在**正文自身更新**时置底；
# 工具/思考路径传 bodyOnly=true 仅滚 body（非坞态跟随），不碰正文容器。
# 🐛 修复（wheel 标记意图）：_userScrolledUp 原由 scroll 事件（异步派发）
# 的 atBottom 推断置位，两条失效链：
# 1. 竞争窗口——用户滚轮后 scroll 事件尚未派发（标志仍 false），流式渲染
#    JS（_autoScrollStreamingBody 无参调用）抢先执行 → 无条件拉底覆盖用户
#    位置；后续 updateContent 保存被污染的 _cpPrevTop → 每次恢复到同一错误
#    值 → 表现为"正文更新时滚轮跳到固定偏上位置"。
# 2. 钳制误标——innerHTML 重建/高度回调使内容变短 → scrollTop 被浏览器钳制
#    → 触发 scroll 事件 → atBottom 误判 → userUp 误置 true → 停止跟随漂移。
# 改用 wheel 事件（同步派发、仅用户滚轮/触控板触发，无程序来源）标记上滚
# 意图；scroll 事件只做"滚回底部恢复跟随"，不再置位。
_CONTENT_AUTOSCROLL_JS = """
                // ── 滚动锚点：DOM 重建期间保持阅读位置 ──
                // 旧实现用「绝对 scrollTop + 新 max 钳制」恢复，而 save 与 restore 之间
                // 内容结构会变（reorganizeContent 搬走工具/思考块、save/restore 移除工具
                // 块）→ scrollHeight 收缩 → 恢复值被钳到「新内容底部」，与用户原阅读位置
                // 不是同一语义点（表现为「跳到别处、也不是滚底」）。
                // 改为记录「视口顶部第一个可见块 + 相对偏移」，重建后把同一块拉回同一偏移：
                // 等价于浏览器 scroll anchoring（本页多处显式禁用原生锚定），同时覆盖
                // 「上方内容被搬走」与「下方内容增长」两种情形。
                // 🐛 二次修复（置顶回归）：锚块只认「重建后仍存在且顺序稳定」的 markdown
                // 块。data-incremental（tail 增量节点，每轮整体替换）与 think/tool 块
                // （会被 reorganizeContent 搬走）一当作锚，重建后 key/idx 全对不上，
                // 恢复值系统性偏小，反复更新把阅读位置一步步顶到 0。
                function _anchorable(k) {
                    if (!k || k.nodeType !== 1) return false;
                    if (k.hasAttribute('data-incremental') || k.hasAttribute('data-tool-call-id')) return false;
                    var cl = k.classList;
                    return !(cl.contains('think-block') || cl.contains('think-streaming') ||
                             cl.contains('think-compact') || cl.contains('tool-block') ||
                             cl.contains('tool-streaming-block'));
                }
                function _anchorables(el) {
                    var out = [];
                    var kids = el.children;
                    for (var i = 0; i < kids.length; i++) {
                        if (_anchorable(kids[i])) out.push(kids[i]);
                    }
                    return out;
                }
                function _captureAnchor(el) {
                    if (!el) return null;
                    var st = el.scrollTop;
                    var list = _anchorables(el);
                    for (var i = 0; i < list.length; i++) {
                        var k = list[i];
                        if (k.offsetTop + k.offsetHeight > st) {
                            var key = (k.getAttribute && (k.getAttribute('data-order') || k.getAttribute('data-block-key'))) || '';
                            // 文本前缀：markdown 块重建后内容不变，用它校验 idx 对位是否可靠
                            var text = (k.textContent || '').replace(/\\s+/g, ' ').slice(0, 64);
                            return { idx: i, delta: k.offsetTop - st, key: key, text: text };
                        }
                    }
                    return null;
                }
                function _applyAnchor(el, a) {
                    if (!el || !a) return false;
                    var target = null;
                    if (a.key) {
                        var byKey = el.querySelector('[data-order="' + a.key + '"],[data-block-key="' + a.key + '"]');
                        if (byKey && byKey.parentNode === el) target = byKey;
                    }
                    if (!target) {
                        var list = _anchorables(el);
                        if (!list.length) return false;
                        var c = list[Math.min(a.idx, list.length - 1)];
                        // idx 对位校验：文本对不上说明块序列漂移，线性找同文本块；
                        // 再找不到就放弃锚点（回退绝对值兜底），宁准勿跳。
                        if (a.text && (c.textContent || '').replace(/\\s+/g, ' ').slice(0, 64) !== a.text) {
                            var found = null;
                            for (var i = 0; i < list.length; i++) {
                                if ((list[i].textContent || '').replace(/\\s+/g, ' ').slice(0, 64) === a.text) { found = list[i]; break; }
                            }
                            if (!found) return false;
                            c = found;
                        }
                        target = c;
                    }
                    if (!target) return false;
                    var max = Math.max(0, el.scrollHeight - el.clientHeight);
                    var want = Math.max(0, Math.min(target.offsetTop - a.delta, max));
                    if (Math.abs(el.scrollTop - want) < 1) return false;
                    _progScroll(el, want);
                    return true;
                }
                // 程序滚动令牌：计数而非布尔。布尔在「赋值前后值未变 → 不触发 scroll 事件」
                // 时会残留，吞掉下一次真实用户滚动（跟随标志错乱的根因）；rAF 兜底清零。
                function _progBegin(el) {
                    el._progDepth = (el._progDepth || 0) + 1;
                    requestAnimationFrame(function () { if (el._progDepth > 0) el._progDepth--; });
                }
                function _progScroll(el, value) {
                    _progBegin(el);
                    el.scrollTop = value;
                }
                // 底部判定：容差统一 30px（与 cp/tc 的 scroll 监听同口径）。
                function _dfxNearBottom(el, tol) {
                    return !!el && (el.scrollHeight - el.scrollTop - el.clientHeight) < (tol || 30);
                }
                // 下滚静默判定：向下滚只在**滚动停止后**才决定归属。
                // 滚到底 → 跟随（不置位）；停在中间 → 用户要在那里读，置上滚态。
                // 判据同样扣除本次下滚之后的内容增长（growth）：流式新内容把
                // 「原本已到底」的位置顶开，不应被当成「停在中间」而停止跟随。
                function _dfxSettleDownScroll(el, tol) {
                    if (!el) return;
                    if (el._dfxSettleTimer) clearTimeout(el._dfxSettleTimer);
                    var _tol = tol || 30;
                    el._dfxSettleTimer = setTimeout(function () {
                        el._dfxSettleTimer = 0;
                        if (!el || el._lastInputDir !== 1) return;
                        var _max = Math.max(0, el.scrollHeight - el.clientHeight);
                        var _growth = Math.max(0, _max - (el._downScrollBaseMax || 0));
                        if ((el.scrollHeight - el.scrollTop - el.clientHeight) >= (_tol + _growth)) {
                            el._userScrolledUp = true;
                            if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                        }
                    }, 180);
                }
                // 下滚解封：向下滚 = 用户要看更新的内容，滚到容器底即恢复跟随。
                // 不能只靠 scroll 事件的 atBottom 判定：流式内容常在 scroll 事件
                // 派发之前又长高，事件读到的距底恒 > 阈值 → 「已抵底」被判成
                // 「用户在上方阅读」→ _userScrolledUp 永久卡 true，自动置底从此
                // 失效（症状：明明滚到底了，流式新内容却不再跟随）。
                // 判据：以「最后一次下滚输入时的可滚量」为基准，把之后内容增长
                // （growth）从距底值里扣掉——用户停在原地被新内容顶开的部分不算
                // 离开底部；仍差着一屏就不算（正常阅读态不受影响）。
                // 滚轮应用是异步的，到底那一刻本帧还读不到 → 连续 6 帧复查
                // （≈100ms，覆盖平滑滚动尾巴），任一帧命中即解封。
                function _dfxReleaseFollowOnDown(el, tol) {
                    if (!el) return;
                    el._dfxReleaseFrames = 0;
                    if (el._dfxReleaseRaf) return;
                    var _tol = tol || 30;
                    var tick = function () {
                        el._dfxReleaseRaf = 0;
                        if (el._userScrolledUp && el._lastInputDir === 1) {
                            var _max = Math.max(0, el.scrollHeight - el.clientHeight);
                            var _growth = Math.max(0, _max - (el._downScrollBaseMax || 0));
                            if ((el.scrollHeight - el.scrollTop - el.clientHeight) < (_tol + _growth)) {
                                el._userScrolledUp = false;
                                _progScroll(el, el.scrollHeight);
                                if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                                else if (typeof reportHeight === 'function') reportHeight();
                                return;
                            }
                        }
                        el._dfxReleaseFrames = (el._dfxReleaseFrames || 0) + 1;
                        if (el._dfxReleaseFrames < 6) el._dfxReleaseRaf = requestAnimationFrame(tick);
                    };
                    el._dfxReleaseRaf = requestAnimationFrame(tick);
                }
                // body 版静默判定（语义同 _dfxSettleDownScroll，标志在 window 上）。
                function _dfxSettleBodyDownScroll(tol) {
                    if (window._dfxSettleBodyTimer) clearTimeout(window._dfxSettleBodyTimer);
                    var _tol = tol || 30;
                    window._dfxSettleBodyTimer = setTimeout(function () {
                        window._dfxSettleBodyTimer = 0;
                        var b = document.body;
                        if (!b || b._lastInputDir !== 1) return;
                        var _max = Math.max(0, b.scrollHeight - b.clientHeight);
                        var _growth = Math.max(0, _max - (b._downScrollBaseMax || 0));
                        if ((b.scrollHeight - b.scrollTop - b.clientHeight) >= (_tol + _growth)) {
                            window._userScrolledWithin = true;
                            if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                        }
                    }, 180);
                }
                // body 版（标志挂在 window 上，不在元素 expando）。
                function _dfxReleaseBodyFollowOnDown(tol) {
                    window._dfxReleaseBodyFrames = 0;
                    if (window._dfxReleaseBodyRaf) return;
                    var _tol = tol || 30;
                    var tick = function () {
                        window._dfxReleaseBodyRaf = 0;
                        var b = document.body;
                        if (window._userScrolledWithin && b._lastInputDir === 1) {
                            var _max = Math.max(0, b.scrollHeight - b.clientHeight);
                            var _growth = Math.max(0, _max - (b._downScrollBaseMax || 0));
                            if ((b.scrollHeight - b.scrollTop - b.clientHeight) < (_tol + _growth)) {
                                window._userScrolledWithin = false;
                                b.scrollTop = b.scrollHeight;
                                if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                                return;
                            }
                        }
                        window._dfxReleaseBodyFrames = (window._dfxReleaseBodyFrames || 0) + 1;
                        if (window._dfxReleaseBodyFrames < 6) {
                            window._dfxReleaseBodyRaf = requestAnimationFrame(tick);
                        }
                    };
                    window._dfxReleaseBodyRaf = requestAnimationFrame(tick);
                }
                // 用户滚动意图：只由**真实输入**驱动（wheel / 触摸 / 键盘）。scroll 事件
                // 不再承担置位职责 —— 程序性滚动与浏览器钳制同样派发 scroll，用它推断
                // 意图必然误判（P033）。置位同步完成，用于抢占「滚轮 → 在途渲染 JS 拉底」
                // 的竞争窗口（scroll 事件异步派发，抢不过渲染 JS）。
                // 方向（_lastInputDir）：-1 上滚 / 1 下滚。scroll 监听只允许**上滚**
                // 置位 —— 下滚输入若也参与置位，滚到底途中遇到的任何一次「内容又长
                // 高了」都会被记成上滚阅读，跟随随即停摆。
                function _bindUserScrollIntent(el) {
                    if (!el || el._intentBound) return;
                    el._intentBound = true;
                    var mark = function () {
                        // 真实输入时间戳：scroll 监听的置位许可（见 _recentUserScrollInput）。
                        // Chromium 在几何变化（隐藏页切回 / body 高度上限变化 /
                        // innerHTML 重建钳制）时也会改 scrollTop 并派发 scroll，
                        // 那不是用户意图。
                        el._lastInputAt = performance.now();
                        el._lastInputDir = -1;
                        // 🐛 门控：仅当容器实际可滚（内容溢出）才记为上滚 —— 无溢出时 wheel
                        // 本应转发外层聊天列表，页面内收到的事件属冒泡残留，置位会让
                        // 跟随被无关操作误锁死。
                        if (el.scrollHeight > el.clientHeight) {
                            el._userScrolledUp = true;
                            // 即时上报阅读状态：不等下一次渲染的 reportHeight，抢在
                            // 「滚轮 → 下一帧 chunk 渲染 → 高度变化外层拉底」之前。
                            if (typeof reportHeight === 'function') reportHeight();
                        }
                    };
                    var stamp = function () { el._lastInputAt = performance.now(); };
                    var markDown = function () {
                        stamp();
                        el._lastInputDir = 1;
                        // 解封基准：本次下滚输入时的可滚量。之后内容增长的部分
                        // 是「用户没动、内容顶上来的」，不算离开底部。
                        el._downScrollBaseMax = Math.max(0, el.scrollHeight - el.clientHeight);
                        _dfxSettleDownScroll(el);
                        _dfxReleaseFollowOnDown(el);
                    };
                    el.addEventListener('wheel', function (e) { if (e.deltaY < 0) mark(); else if (e.deltaY > 0) markDown(); else stamp(); }, {passive: true});
                    el.addEventListener('touchstart', mark, {passive: true});
                    el.addEventListener('keydown', function (e) {
                        if (e.key === 'ArrowUp' || e.key === 'PageUp' || e.key === 'Home') mark();
                        else if (e.key === 'ArrowDown' || e.key === 'PageDown' || e.key === 'End') markDown();
                        else stamp();
                    });
                }
                // 置位许可：近期真实输入。scroll 事件本身既可能是用户滚动，也可能是
                // 几何变化引起的自动调整；后者在「后台标签页切回」时必然发生，若据此
                // 置位「用户上滚」，卡内自动滚底会永久失效 —— 症状就是切回后卡内停在
                // 旧位置，必须手动滚到底。
                function _recentUserScrollInput(el, ms) {
                    return !!el && !!el._lastInputAt && (performance.now() - el._lastInputAt) < (ms || 900);
                }
                // DOM 重建事务：最外层（save/restore 包装 / updateContent）开始前捕获锚点 +
                // 用户上滚意图，结束后按锚点复位。嵌套只由最外层生效（depth 守卫）。
                window._domUpdateDepth = 0;
                window._domUpdateAnchors = null;
                function _beginDomUpdate() {
                    if (window._domUpdateDepth++ > 0) return;
                    var cp = document.getElementById('content-placeholder');
                    var tc = document.getElementById('tool-content');
                    window._domUpdateAnchors = {
                        cp: cp ? { a: _captureAnchor(cp), top: cp.scrollTop, up: !!cp._userScrolledUp } : null,
                        tc: tc ? { a: _captureAnchor(tc), top: tc.scrollTop, up: !!tc._userScrolledUp } : null
                    };
                }
                function _endDomUpdate() {
                    window._domUpdateDepth = Math.max(0, window._domUpdateDepth - 1);
                    if (window._domUpdateDepth > 0) return;
                    var s = window._domUpdateAnchors;
                    window._domUpdateAnchors = null;
                    if (!s) return;
                    var cp = document.getElementById('content-placeholder');
                    var tc = document.getElementById('tool-content');
                    if (cp && s.cp) {
                        // 锚点失效（块整体消失）→ 兜底用绝对值钳到新 max
                        if (!_applyAnchor(cp, s.cp.a)) {
                            var cMax = Math.max(0, cp.scrollHeight - cp.clientHeight);
                            var cWant = Math.min(s.cp.top, cMax);
                            if (Math.abs(cp.scrollTop - cWant) >= 1) _progScroll(cp, cWant);
                        }
                        // 恢复用户上滚意图：重建期的钳制不得反过来改写跟随态。
                        // 但快照是重建前的：用户在重建窗口内（scroll 事件被
                        // _suppressScrollEvent 抑制）滚到底时，盲目写回 true 会
                        // 覆盖「已回到底」的事实，跟随随即停摆直到下次滚动。
                        // 此刻几何已贴底 → 不恢复上滚态。
                        cp._userScrolledUp = s.cp.up && !_dfxNearBottom(cp);
                    }
                    if (tc && s.tc) {
                        // [#12 R1] display:none 期间节点在渲染树外，clientHeight/
                        // scrollHeight 均为 0 → tMax=0，钳制恢复会把 scrollTop 写 0
                        // （顶掉 display 切换点的快照）。隐藏时跳过钳制，仅恢复跟随
                        // 标志；滚动位置由 display='' 处的快照写回接管。
                        var _tsEl = document.getElementById('tool-section');
                        var _tsGone = _tsEl && _tsEl.style.display === 'none';
                        if (!_tsGone) {
                            if (!_applyAnchor(tc, s.tc.a)) {
                                var tMax = Math.max(0, tc.scrollHeight - tc.clientHeight);
                                var tWant = Math.min(s.tc.top, tMax);
                                if (Math.abs(tc.scrollTop - tWant) >= 1) _progScroll(tc, tWant);
                            }
                        }
                        tc._userScrolledUp = s.tc.up && !_tsGone && !_dfxNearBottom(tc);
                    }
                }
                function _autoScrollStreamingBody(bodyOnly) {
                    // bodyOnly=true：调用方是工具/思考更新路径（流式块注入/
                    // 完成块替换/高度回调），正文内容未变 → 严禁触碰正文容器
                    // 滚动位置（否则跟随态下正文被拉到固定底部）。
                    if (bodyOnly) return;
                    // [T44] 坞态不再给正文限高，正文容器通常无溢出（scrollTop
                    // 赋值退化为 no-op）；保留该分支仅为兼容「正文里嵌入的超宽
                    // 代码块/图表」等仍可能内滚的容器状态，不做位置调换。
                    var _cp = document.getElementById('content-placeholder');
                    if (document.body.classList.contains('streaming-dock') && _cp) {
                        // 自愈：标志说「用户在上方阅读」，几何却说「已贴底」时以几何
                        // 为准。流式内容增长会让最后一次 scroll 事件的 atBottom 判定
                        // 失真，标志一旦错置，这里若不纠正就再没有自动复位的机会。
                        if (_cp._userScrolledUp && _dfxNearBottom(_cp)) {
                            _cp._userScrolledUp = false;
                            if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                        }
                        if (!_cp._userScrolledUp) {
                            _progScroll(_cp, _cp.scrollHeight);
                        }
                    }
                    // 🔧 核心修复：正文（document.body）只在「跟随底部」状态
                    // （window._userScrolledWithin === false，即用户接近底部）时才拉到底部；
                    // 用户已上滚离开阅读(_userScrolledWithin === true)时绝不触碰，
                    // 保留其阅读位置——这是「不强制控制滚轮、不跳到怪异位置」的关键。
                    if (!window._userScrolledWithin && !document.documentElement.classList.contains('dfx-full-card')) {
                        document.body.scrollTop = document.body.scrollHeight;
                    }
                }
                // 正文容器滚动跟踪：用户主动上滚时停止自动置底跟随，
                // 滚回底部附近自动恢复；程序置底（_progScroll）不算用户行为。
                // wheel/键盘**同步**标记上滚意图（scroll 事件异步派发，与流式
                // 渲染 JS 存在竞争窗口，不得作为置位依据）；scroll 事件仅恢复跟随。
                // 用户滚动意图绑定（wheel / 触摸 / 键盘），语义见 _bindUserScrollIntent
                _bindUserScrollIntent(document.getElementById('content-placeholder'));
                document.getElementById('content-placeholder')?.addEventListener('scroll', function() {
                    var cp = this;
                    // DOM 操作期间（updateContent 重写 innerHTML / reorganizeContent
                    // 搬移 think 块）触发的程序性 scroll 事件必须忽略——与 body 监听的
                    // _suppressScrollEvent 抑制对称。
                    if (window._suppressScrollEvent) return;
                    if (cp._progDepth > 0) { cp._progDepth--; return; }
                    // 位置判定（与 body / #tool-content 监听完全一致）：
                    // 接近底部 = 恢复跟随（_userScrolledUp=false），离开底部 =
                    // 用户主动阅读（_userScrolledUp=true），保留其阅读位置——
                    // 「不强制控制滚轮、不跳到怪异位置」的关键。
                    // 仅程序性滚动（_progScroll，由 _autoScrollStreamingBody /
                    // _cpPrevTop 还原显式打标）被排除，不再依赖"近期滚轮"启发式：
                    // 旧逻辑只在「上滚」时刷新 _lastUserWheelAt，下滚回底不刷新，
                    // 一旦间隔 >800ms 标志卡死为"已离开"→ 内容更新时跟随失效、
                    // 视口被 _cpPrevTop 还原拖回旧阅读位置（弹回中间的根因）。
                    var atBottom = Math.abs(cp.scrollHeight - cp.scrollTop - cp.clientHeight) < 30;
                    // 贴底任何时候都恢复跟随；置位「用户上滚」需近期**上滚**输入证据，
                    // 否则几何变化引起的 scroll（切回标签页 / 重建钳制）会把跟随
                    // 永久锁死（卡内停在旧位置的根因）。
                    // 方向门控：下滚时方向焦点在下方的 _dfxReleaseFollowOnDown；
                    // 此处若因内容高度又增长而置位，会把「正在滚向最新内容」误判
                    // 成「已在上面阅读」，从此停止跟随。
                    if (atBottom) {
                        if (cp._userScrolledUp) {
                            cp._userScrolledUp = false;
                            // 阅读态翻转必须立即回传：外层只看这份标志决定是否让位，
                            // 等到下一次高度上报才刷新会让贴底被白白跳过一拍。
                            if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                        }
                    } else if (cp._lastInputDir === -1 && _recentUserScrollInput(cp)) {
                        cp._userScrolledUp = true;
                    }
                });
                // 异步渲染（mermaid/katex/echarts/widget iframe）完成后补滚底。
                // 这些渲染在 updateContent 置底**之后**才完成并增高内容 →
                // _cp（坞态正文容器）停在旧位置，下一个 chunk 的 updateContent
                // 又拉回底部 → 视口在「固定位置 ↔ 底部」往返抖动（图表卡片
                // 滚轮来回跳的根因）。增高完成后立即补滚。
                // 终帧之后仍可能有图表落高。只延续布局变化前的贴底位置。
                function _autoScrollAfterAsyncRender(wasAtBottom) {
                    if (window._streamingActive || wasAtBottom) {
                        _autoScrollStreamingBody();
                    }
                }
"""

# ── [MEM-2] 文档滚动容器（body）高度上限同步 ──
# 背景（2026-10-11 真机「文本内容超出可视区域造成文本遮挡」）：
#   html{overflow:hidden} 决定了文档级滚动被禁用，body 是**唯一**的滚动容器；
#   而 widget（QWebEngineView）的高度上限自 1aa78021 起按「物理面积」收缩
#   （CodeWebViewer.clamp_surface_height，dpr 2.25 + 1200 逻辑宽 → 仅 ~1975px），
#   远小于 body 的静态 max-height（当时 MAX_HEIGHT=10000 → dpr2.25 时 7111px）。
#   两者不等就会：
#       内容高 > widget 上限，但 内容高 ≤ body max-height
#     → body 自身没有溢出（clientHeight == scrollHeight）→ 不可滚，
#       被 widget 视口裁掉的那一段**既不在视口内、也没有任何滚动手径**
#       （滚轮内外转发读到的可滚动量恒为 0，自动滚底也吃不掉）。
#   修法：Python 每次算出上限后用 _dfxSetBodyMaxH 下发，保证
#      「widget 高度上限」≡「文档滚动容器上限」，
#   超限内容才能按原设计回退为卡内滚动（wheelEvent 内外转发的安全网）。
#   注入时机：骨架 <script>（早于任何内容渲染），值由 _on_js_ready / resizeEvent /
#   高度应用点幂等下发；未下发前走 CSS 的静态 fallback，行为与改动前一致。
_BODY_HEIGHT_CAP_JS = """
                // ===== [MEM-2] 文档滚动容器上限同步（Python 下发）=====
                // px 必须等于 widget 的高度上限，否则被裁内容不可达（见 Python 侧注释）。
                window._dfxSetBodyMaxH = function (px, fullCard) {
                    var v = Math.max(200, px | 0);
                    var root = document.documentElement;
                    root.classList.toggle("dfx-full-card", Boolean(fullCard));
                    if (root.style.getPropertyValue('--dfx-body-max-h') === (v + 'px')) return;
                    root.style.setProperty('--dfx-body-max-h', v + 'px');
                    // 上限变化 ⇒ body 的 clientHeight（可滚动量）变化：
                    //  ① 流式中且用户未上滚 → 贴底，别让正文尾巴落在新视口之外；
                    //  ② 立刻重报几何，让 Python 的卡内滚动判据
                    //     （scrollHeight - clientHeight）与滚轮内外转发即时跟上。
                    try {
                        if (!fullCard && window._streamingActive && window._userScrolledWithin !== true) {
                            document.body.scrollTop = document.body.scrollHeight;
                        }
                    } catch (e) {}
                    if (typeof reportHeight === 'function') reportHeight();
                };

                // ===== [UX] 连续 resize 期冻结 / 延迟 =====
                // 拖窗口、侧栏/工作台动画都会逐帧改变文档宽度。此时：
                //  ① 冻结 CSS 过渡与动画（dfx-resizing 类），避免元素自带的
                //     transition 每帧被重启，产生拖尾与抖动；
                //  ② ```widget 沙箱 iframe 只记最新高度，静默后一次性应用，
                //     切断「宽度变 → iframe 重排 → 高度回传 → 整卡改高」的
                //     逐帧反馈链（连续拖动时整卡高度会跟着抽动）。
                window._dfxResizing = false;
                window._dfxApplyWidgetH = function (f) {
                    var h = f && f._dfxPendingH;
                    if (!h) return;
                    var prev = parseInt(f.getAttribute('data-dfx-h') || '0', 10) || 0;
                    if (Math.abs(h - prev) < 4) return;  // 4px 死区：抑制重排噪声
                    var wasAtBottom = _dfxNearBottom(document.body);
                    f.setAttribute('data-dfx-h', String(h));
                    f.style.height = h + 'px';
                    _autoScrollAfterAsyncRender(wasAtBottom);
                    if (typeof reportHeightDebounced === 'function') reportHeightDebounced();
                };
                window._dfxSetResizing = function (on) {
                    on = !!on;
                    if (window._dfxResizing === on) return;
                    window._dfxResizing = on;
                    try {
                        document.documentElement.classList.toggle('dfx-resizing', on);
                    } catch (e) {}
                    if (on) return;
                    // 退出 resize：一次性落地所有被延迟的 iframe 高度
                    var fs = document.querySelectorAll('.drifox-widget iframe');
                    for (var i = 0; i < fs.length; i++) window._dfxApplyWidgetH(fs[i]);
                };

                // ===== [UX] 占位恢复时的内容淡入 =====
                // 只由 Python 在 resize 恢复链里调用。opacity 走合成层，不触发布局；
                // 先置 0 → 强制样式落定 → 下一拍过渡到 1，保证从透明起跑。
                window._dfxRestoreFade = function () {
                    var root = document.documentElement;
                    try {
                        window._dfxSetResizing(false);
                        root.classList.remove('dfx-restore-fade');
                        root.style.opacity = '0';
                        void root.offsetWidth;
                        root.classList.add('dfx-restore-fade');
                        root.style.opacity = '1';
                    } catch (e) {
                        root.style.opacity = '1';
                    }
                };
"""


def clear_global_render_cache():
    """清理全局 Markdown 渲染 LRU 缓存 + 骨架 HTML 缓存

    应在会话切换、清空聊天区域时调用，释放缓存的 HTML 字符串。
    """
    _render_markdown_to_html_cached_impl.cache_clear()
    _render_tool_block_content.cache_clear()
    _highlight_block_cached.cache_clear()
    _render_inline_tail.cache_clear()
    _skeleton_cache.clear()


def get_random_greeting() -> str:
    """获取随机欢迎语"""
    return random.choice(WELCOME_GREETINGS)


def _ask_proto_block_pattern():
    """think/tool + hook/system-reminder/plan/mood + 插件注册 tag 的块区间正则。

    语义：这些区间里的 `<ask>` 字面量**不属于正文**，一律不参与收拢
    （`_is_ask_content_valid` 只按内容形态熔断，管不到「这行文本属于哪个块」）。
    注册 tag 随插件热重载动态变化 → 按标签名元组缓存，元组变了才重编译。
    """
    global _ASK_PROTO_CACHE
    tags = ("think", "tool", *_ASK_STATIC_PROTO_TAGS, *_registered_tag_names_safe())
    tags = tuple(dict.fromkeys(tags))  # 去重保序
    cached = _ASK_PROTO_CACHE
    if cached is not None and cached[0] == tags:
        return cached[1]
    names = "|".join(re.escape(t) for t in tags)
    pattern = re.compile(rf"<({names})\b[^>]*>.*?(?:</\1>|\Z)", re.DOTALL | re.IGNORECASE)
    _ASK_PROTO_CACHE = (tags, pattern)
    return pattern


def _is_ask_content_valid(content: str) -> bool:
    """判断一段 <ask> 内容是否像真追问（一句话）。

    模型偶尔在正文里字面写出 `<ask>` 却把 `</ask>` 留到文末（或写错闭合标签），
    非贪婪匹配会把两标签之间的整段正文当成旧版追问隐藏 —— 表现为
    「正文已经渲染出来，最后却整段消失」。这里做结构熔断：超长、跨空行、夹带协议
    标签的一律判为误匹配，保留原文不摘除。
    空内容（<ask></ask>、<ask>   </ask>）仍算合法标签：要摘除，但不产出条目。
    """
    c = content.strip()
    if not c:
        return True
    if len(c) > _ASK_MAX_CONTENT_LEN:
        return False
    if "\n\n" in c:
        return False
    low = c.lower()
    return not any(t in low for t in ("<ask>", "<think>", "</think>", "<tool>", "</tool>"))


def _strip_legacy_asks(md_text: str) -> str:
    """隐藏旧版推荐，不改会话原文，也不改代码和插件卡片。"""
    # 流式片段通常没有完整追问，跳过全文围栏、行内代码和协议块扫描。
    if "<ask>" not in md_text or "</ask>" not in md_text:
        return md_text

    # 受保护区间：这些位置里的 <ask> 是示例 / 非正文文本，一律不摘（摘了等于删内容）
    #   - 反引号与波浪线围栏，包括尚未闭合的流式片段
    #   - 缩进代码块（4 空格 / Tab）：markdown 的另一种代码块形态
    #   - 行内代码：同理
    #   - 协议块（think/tool/hook/system-reminder/plan/mood/注册 tag）：块内不是正文
    code_spans = [
        (m.start(), m.end())
        for p in (
            _ASK_FENCE_PATTERN,
            _ASK_INDENTED_CODE_PATTERN,
            _ASK_INLINE_CODE_PATTERN,
        )
        for m in p.finditer(md_text)
    ]

    def _in_code(pos: int) -> bool:
        return any(s <= pos < e for s, e in code_spans)

    # 协议块起点落在代码区间内 → 那是正文里写出来的标签名（如表格里的 `` `<tool>` ``），
    # 不是真的协议块。否则它会被当成未闭合块一路吞到文末，把真正的提问也保护掉。
    protected = code_spans + [
        (m.start(), m.end())
        for m in _ask_proto_block_pattern().finditer(md_text)
        if not _in_code(m.start())
    ]

    def _in_protected(pos: int) -> bool:
        return any(s <= pos < e for s, e in protected)

    def _strip(m: re.Match) -> str:
        if _in_protected(m.start(1)) or not _is_ask_content_valid(m.group(1)):
            return m.group(0)
        before = md_text[m.start() - 1] if m.start() else ""
        after = md_text[m.end()] if m.end() < len(md_text) else ""
        return " " if before.strip() and after.strip() else ""

    return _ASK_STRIP_PATTERN.sub(_strip, md_text)


def _inject_context_links(md_text: str) -> str:
    """将 [文本](jump/create/generate/view/session) 转换为操作胶囊。

    session 类型格式：[文本](session|session_id|last_time)
    last_time 如果为空则不显示
    """

    def replacer(match):
        content = match.group(1)
        action = match.group(2)
        extra = match.group(3) or ""

        if action == "session":
            # session 格式：session_id|last_time
            parts = extra.split("|")
            session_id = parts[0].strip() if parts else ""
            last_time = parts[1].strip() if len(parts) > 1 else ""

            # 如果有 last_time，追加显示
            if last_time:
                display_content = f'{content}<span class="session-time">{last_time}</span>'
            else:
                display_content = content

            attrs = f'data-type="session" data-session-id="{escape(session_id)}" data-action="session"'
            if last_time:
                attrs += f' data-last-time="{escape(last_time)}"'
            return f'<span class="context-tag session-tag" {attrs}>{display_content}</span>'

        return f'<span class="context-tag" data-type="{action}" data-content="{escape(content)}" data-action="{action}">{content}</span>'

    if "](" in md_text:
        md_text = _CONTEXT_LINK_PATTERN.sub(replacer, md_text)

    return _strip_legacy_asks(md_text)


# ===== _resolve_image_src 模块级常量（避免每次渲染重编译正则+重算路径） =====
_IMG_SRC_PATTERN = re.compile(r'(<img\s[^>]*?src\s*=\s*["\'])([^"\']+)(["\'][^>]*?>)', re.IGNORECASE)

# perf: [R2-H4] 图片存在性 memo（dict 超容量整体清空）——流式重渲免重复 isfile；
# 键为 normpath 后的候选路径，渲染期同路径存在性不变（历史重渲不进 resolve）
_IMG_EXISTS: dict = {}
_IMG_EXISTS_CAP = 4096
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
# 正文图片懒加载属性：http(s) 远程图在长会话里会随滚动/重渲染反复请求，
# 一次性打开几十张卡会瞬间打出 N 个并发连接。loading=lazy 让浏览器只在图
# 片接近视口时才发起请求（已在视口内的立即加载，不影响首屏观感）；
# decoding=async 把解码挪出主线程，滚动不卡。
_IMG_LAZY_ATTRS = ' loading="lazy" decoding="async"'


def _append_img_load_attrs(suffix: str, src: str) -> str:
    """给 <img> 尾部属性串补懒加载属性（幂等）。

    Args:
        suffix: 正则 group(3)，形如 引号 + 其余属性 + '>'
        src: 图片地址

    Returns:
        补好属性的 suffix；跳过场景原样返回。

    跳过 qrc:/（UI 图标内联资源，lazy 无意义且可能闪一帧）与 data:/blob:
    （已在内存里，无需网络加载）。
    """
    if src.startswith(("qrc:/", "data:", "blob:")):
        return suffix
    if "loading=" in suffix or "decoding=" in suffix:
        return suffix
    if suffix.endswith(">"):
        return suffix[:-1] + _IMG_LAZY_ATTRS + ">"
    return suffix + _IMG_LAZY_ATTRS


def _resolve_image_src(html_content: str) -> str:
    """
    将 HTML 中的图片 src 相对路径转为绝对 file:/// 路径，并补懒加载属性。

    检测 <img src="相对路径"> 中的 src，如果路径是相对路径且本地文件存在，
    则转换为 file:/// 绝对路径，确保 QWebEngineView 能正常加载。
    已存在的绝对路径（http/https/file/data/qrc）跳过路径解析，但仍会补
    loading/decoding 属性。
    """

    def _replacer(match):
        prefix = match.group(1)
        src = match.group(2)
        suffix = match.group(3)
        new_suffix = _append_img_load_attrs(suffix, src)

        # 跳过已经是绝对 URL 或 data URI 的 src（不改写路径，只补属性）
        if src.startswith(("http://", "https://", "file://", "data:", "qrc:/", "#", "blob:")):
            return f"{prefix}{src}{new_suffix}"

        # 尝试解析为绝对路径
        if os.path.isabs(src):
            # 已经是绝对路径，直接检查文件是否存在
            candidate = os.path.normpath(src)
        else:
            # 相对路径：以项目根目录为基准拼接
            candidate = os.path.normpath(os.path.join(_PROJECT_ROOT, src))

        # perf: memo 命中免重复 isfile（[R2-H4]，容量与键定义见模块头 _IMG_EXISTS）
        if candidate in _IMG_EXISTS:
            exists = _IMG_EXISTS[candidate]
        else:
            exists = os.path.isfile(candidate)
            if len(_IMG_EXISTS) >= _IMG_EXISTS_CAP:
                _IMG_EXISTS.clear()
            _IMG_EXISTS[candidate] = exists
        if exists:
            # 本地文件存在，转为 file:/// 路径
            file_url = QUrl.fromLocalFile(candidate).toString()
            return f"{prefix}{file_url}{new_suffix}"

        return f"{prefix}{src}{new_suffix}"

    return _IMG_SRC_PATTERN.sub(_replacer, html_content)


def _accent_rgba(accent: str, alpha: float) -> str:
    """主题 accent hex → 指定 alpha 的 rgba() 字符串。

    供消息卡 CSS 派生色（边框/微光）使用，随主题切换自动取色，
    替代历史上按 midnight 深色主题硬编码的 rgba(100,198,255,*)。
    """
    h = (accent or "").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) == 6:
        try:
            return f"rgba({int(h[0:2], 16)}, {int(h[2:4], 16)}, {int(h[4:6], 16)}, {alpha})"
        except ValueError:
            pass
    return f"rgba(100, 198, 255, {alpha})"  # 解析失败兜底：原 midnight 色


# ======== 本地 Vendor JS 脚本（离线优先，CDN 降级） ========
# 图表放大/导出通道 payload b64 上限（与 chart_viewer_card._MAX_PAYLOAD_B64 一致）
_MAX_CHART_PAYLOAD_B64 = 8 * 1024 * 1024
_vendor_script_tags_cache: Optional[str] = None


def _get_vendor_script_tags() -> str:
    """构建本地 vendor JS 脚本标签（离线优先，CDN 降级）。

    优先引用本地 plugins/qt_frontend/resources/web/vendor/ 下的 JS 库（离线可用），
    本地文件缺失时降级为 CDN，确保离线环境 echarts 可用。
    结果做模块级缓存，避免每次 _load_skeleton 都做文件系统检查。
    """
    global _vendor_script_tags_cache
    if _vendor_script_tags_cache is not None:
        return _vendor_script_tags_cache

    # PyInstaller 打包后资源可能在 _MEIPASS 下
    base_dirs = [_PROJECT_ROOT]
    if (bundle := getattr(sys, "_MEIPASS", None)) is not None:
        base_dirs.append(bundle)

    vendor_libs = [
        ("plugins/qt_frontend/resources/web/vendor/echarts.min.js", "https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"),
        (
            "plugins/qt_frontend/resources/web/vendor/echarts-wordcloud.min.js",
            "https://cdn.jsdelivr.net/npm/echarts-wordcloud@2/dist/echarts-wordcloud.min.js",
        ),
    ]

    tags = []
    for rel_path, cdn_url in vendor_libs:
        local_found = False
        for base in base_dirs:
            candidate = os.path.join(base, rel_path)
            if os.path.isfile(candidate):
                # 用绝对 file:/// URL，确保任何 baseUrl 下都能加载
                local_url = QUrl.fromLocalFile(candidate).toString()
                tags.append(f'<script src="{local_url}"></script>')
                local_found = True
                break
        if not local_found:
            tags.append(f'<script src="{cdn_url}"></script>')

    _vendor_script_tags_cache = "\n        ".join(tags)
    return _vendor_script_tags_cache


_mermaid_vendor_urls_cache: Optional[tuple] = None


def _get_mermaid_vendor_urls() -> tuple:
    """返回 Servo 的 SVG 测量脚本和按需加载的 Mermaid 库地址。"""
    global _mermaid_vendor_urls_cache
    if _mermaid_vendor_urls_cache is not None:
        return _mermaid_vendor_urls_cache

    base_dirs = [_PROJECT_ROOT]
    if (bundle := getattr(sys, "_MEIPASS", None)) is not None:
        base_dirs.append(bundle)

    metrics_url = ""
    mermaid_url = "https://cdn.jsdelivr.net/npm/mermaid@10.9.1/dist/mermaid.min.js"

    for base in base_dirs:
        candidate = os.path.join(base, "plugins/qt_frontend/resources/web/vendor/mermaid-svg-metrics.js")
        if os.path.isfile(candidate):
            metrics_url = QUrl.fromLocalFile(candidate).toString()
            break

    for base in base_dirs:
        candidate = os.path.join(base, "plugins/qt_frontend/resources/web/vendor/mermaid.min.js")
        if os.path.isfile(candidate):
            mermaid_url = QUrl.fromLocalFile(candidate).toString()
            break

    _mermaid_vendor_urls_cache = (metrics_url, mermaid_url)
    return _mermaid_vendor_urls_cache


_katex_vendor_urls_cache: tuple[str, str] | None = None


def _get_katex_urls() -> tuple:
    """返回 (css_url, js_url)。本地优先成对返回；任一缺失时整体降级 CDN。

    css 与 js 必须同源：katex.min.css 用相对路径 url(fonts/...) 引字体，
    混用本地 css + CDN js（或反之）会导致字体路径错位。
    不并入 `_get_vendor_script_tags()`（骨架缓存会让每条消息都背上 vendor），
    由 JS 侧 `_katexEnsure` 首次遇到公式时动态加载，与 mermaid 同策略。
    """
    global _katex_vendor_urls_cache
    if _katex_vendor_urls_cache is not None:
        return _katex_vendor_urls_cache

    base_dirs = [_PROJECT_ROOT]
    if (bundle := getattr(sys, "_MEIPASS", None)) is not None:
        base_dirs.append(bundle)

    css_url = js_url = ""
    for base in base_dirs:
        css_c = os.path.join(base, "plugins/qt_frontend/resources/web/vendor/katex/katex.min.css")
        js_c = os.path.join(base, "plugins/qt_frontend/resources/web/vendor/katex/katex.min.js")
        if os.path.isfile(css_c) and os.path.isfile(js_c):
            css_url = QUrl.fromLocalFile(css_c).toString()
            js_url = QUrl.fromLocalFile(js_c).toString()
            break
    if not css_url:
        css_url = "https://cdn.jsdelivr.net/npm/katex@0.16.22/dist/katex.min.css"
        js_url = "https://cdn.jsdelivr.net/npm/katex@0.16.22/dist/katex.min.js"

    _katex_vendor_urls_cache = (css_url, js_url)
    return _katex_vendor_urls_cache


_echarts_vendor_urls_cache: tuple[str, str] | None = None


def _get_echarts_vendor_urls() -> tuple:
    """返回 (echarts_url, wordcloud_url)，本地优先、缺失时降级 CDN。

    与 mermaid / KaTeX 同策略：**不并入骨架**。原实现由 `_get_vendor_script_tags()`
    把 echarts.min.js(1MB) + wordcloud 写进骨架 HTML，而骨架被 `_skeleton_cache`
    缓存并在卡片间共享 → 每条消息都背上 1MB 的解析与内存开销，哪怕整篇没有一个
    图表。改为 JS 侧首次遇到 `.echarts-container` 时动态加载，见 `_echartsEnsure`。

    wordcloud 是 echarts 插件，必须在 echarts 本体之后加载（顺序强依赖）。
    """
    global _echarts_vendor_urls_cache
    if _echarts_vendor_urls_cache is not None:
        return _echarts_vendor_urls_cache

    base_dirs = [_PROJECT_ROOT]
    if (bundle := getattr(sys, "_MEIPASS", None)) is not None:
        base_dirs.append(bundle)

    echarts_url = "https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"
    wordcloud_url = "https://cdn.jsdelivr.net/npm/echarts-wordcloud@2/dist/echarts-wordcloud.min.js"

    for base in base_dirs:
        candidate = os.path.join(base, "plugins/qt_frontend/resources/web/vendor/echarts.min.js")
        if os.path.isfile(candidate):
            echarts_url = QUrl.fromLocalFile(candidate).toString()
            break

    for base in base_dirs:
        candidate = os.path.join(base, "plugins/qt_frontend/resources/web/vendor/echarts-wordcloud.min.js")
        if os.path.isfile(candidate):
            wordcloud_url = QUrl.fromLocalFile(candidate).toString()
            break

    _echarts_vendor_urls_cache = (echarts_url, wordcloud_url)
    return _echarts_vendor_urls_cache


def _mmd_theme_vars_js(body_font_size: int) -> str:
    """mermaid themeVariables 的 JS 对象字面量（按当前主题取色）。

    骨架构建与 `refresh_theme` 共用：mermaid 的 `initialize()` 原先只在首次懒加载
    时跑一次，主题切换后新渲染的图沿用建卡时的旧配色（浅色主题下白叠白）。
    现在主题变量挂 `window._MMD_THEME_VARS`，切主题时重新注入并调
    `window._mmdApplyTheme()` 重设。
    """
    from ..utils.design_tokens import Colors

    return (
        "{"
        f"primaryTextColor: '{Colors.TEXT_PRIMARY}', "
        f"lineColor: '{Colors.TEXT_SECONDARY}', "
        f"mainBkg: '{Colors.CONTENT_BG}', "
        f"nodeBorder: '{Colors.BORDER}', "
        "background: 'transparent', "
        f"fontSize: '{body_font_size}px'"
        "}"
    )


def _format_elapsed(elapsed: float) -> str:
    """自适应单位格式化耗时：<60s=秒；<1h=分秒；<1d=时分；>=1d=天时。

    阈值固定（60/3600/86400），与设置/语言无关。返回值不含前缀，前缀由调用方拼接。
    """
    total = int(elapsed)
    if total < 60:
        return f"{total}s"
    if total < 3600:
        m, s = divmod(total, 60)
        return f"{m}m {s}s"
    if total < 86400:
        h, rem = divmod(total, 3600)
        m = rem // 60
        return f"{h}h {m}m"
    d, rem = divmod(total, 86400)
    h = rem // 3600
    return f"{d}d {h}h"


# ======== WebViewer ========
def _defer_emit(sender, fn):
    """延迟到事件循环下一拍执行 ``fn``，并绑定到 ``sender`` 的生命周期。

    用于 Chromium 回调栈（javaScriptConsoleMessage）内的动作类 emit：既要把
    emit 挪出回调栈（族⑤），又要保证延迟期间 sender 不会被「销毁后照旧回调」
    （族⑤-2）。

    ⚠️ 不能退化为 ``QTimer.singleShot(0, fn)``：延迟期间若 sender 被销毁
    （卡片卸载 / viewer 池回收 / 会话切换），回调照样执行 → 对已释放的 sender
    调 emit → ACCESS_VIOLATION（实机 2026-09-16 22:46:30 例，崩在
    ``Qt5Core!QObject::signalsBlocked`` +0x4 —— emit 第一步读
    ``sender->d_ptr->blockSig``，此时对象内存已被释放清零）。

    以 sender 为 parent 的一次性 QTimer 随 sender 析构而销毁，pending 的
    timeout 不再派发，从根上掐断「延迟窗口内 sender 死亡」这条路径。
    """
    from PyQt5.QtCore import QTimer

    timer = QTimer(sender)
    timer.setSingleShot(True)

    def _run():
        try:
            fn()
        finally:
            timer.deleteLater()

    timer.timeout.connect(_run)
    timer.start(0)
