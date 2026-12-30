# -*- coding: utf-8 -*-
"""
UI 渲染辅助函数
"""

import hashlib
import os
import re
from html import escape
from itertools import zip_longest

import orjson as json
from loguru import logger

from ..dependencies import tools_tool_metadata
from ..utils.design_tokens import Colors, chat_font_family, scale_font_size

# 行内 diff 高亮子系统已抽取至 plugins/qt_frontend/utils/diff_highlight（消除 utils→widgets 反向依赖）。
# 此处 re-export 供内部渲染管线（format_tool_block 等）与存量引用使用，tests 无需改动。
# invalidate_render_caches 所清的 diff formatter/lexer 缓存现居新模块，一并 re-export。
from ..utils.diff_highlight import (
    _DIFF_FORMATTER_CACHE,
    _DIFF_LEXER_CACHE,
    _TEXT_LEXER,
    _get_diff_lexer,
    _highlight_code_line,
    _highlight_code_line_cached,
    _highlighted_word_diff_html,
    _sync_diff_style_to_theme,
    set_diff_highlight_style,
)


# ===== 主题感知的 qrc 图标前缀（单一来源，替代 render_helpers / message_card 散落的硬编码） =====
# 主题判断失败默认走深色，与 history 行为一致；调用方必须接受 fallback。
def get_tool_qrc_prefix() -> str:
    """获取当前主题对应的工具图标 qrc 前缀（qrc:/icons_light 或 qrc:/icons）"""
    try:
        from ..utils.theme_manager import theme_manager

        return "qrc:/icons_light" if theme_manager.is_light_theme() else "qrc:/icons"
    except Exception:
        return "qrc:/icons"

# ===== 工具图标 HTML 缓存（避免同一图标重复读盘 + 重复 base64） =====
# 背景实测（2026-11-23）：`_get_tool_icon_html` 每次调用都 `svg_path.exists()`
# + `read_bytes()`，在逐帧渲染栈里分别出现 16 次 / 18 次阻塞，合计 17.9s。
# 入口分布：JS console / on_tool_call_started / on_tool_args_updated / reasoning
# —— 工具调用密集时每个事件都重新读盘。
#
# 缓存**最终 HTML**（不只是 bytes）：连 base64 编码与拼接也省掉。
#
# key 必须含所有影响输出的输入：
# - icon_name / size / tool_name（决定查哪个目录、出什么尺寸）
# - is_light（决定 icons_light 还是 icons，也决定 qrc prefix）
# 不含 prefix（等价于 is_light）、不含 qrc 存在性（`_QRC_ICON_EXISTS_CACHE`
# 已单独缓存且 qrc 编译期固化）、不含 icon_dir（只在插件注册时变，由 version 覆盖）。
#
# 失效用 **ToolRegistry.version() 世代号**：version 在 register / unregister /
# unregister_by_source / clear 四处自增（registry.py:289/299/314/325），其中
# `unregister_by_source` 才是插件卸载的真实路径 —— 手动挂 6 个入口容易漏它。
#
# **线程安全：不加锁**。假定调用方在主线程（渲染路径实际如此）；即便并发，
# CPython GIL 保证 dict 的 get / __setitem__ / clear 是原子操作，最坏情况是
# 两个线程各算一次再各自写入（重复计算），**不会读到半写值** —— 缓存值是不可变
# str，不存在部分写入状态。`_ICON_HTML_CACHE_VER` 同理。
_ICON_HTML_CACHE: dict = {}
_ICON_HTML_CACHE_VER: int = -1
_ICON_HTML_CACHE_MAX = 512

# ===== 主程序 qrc 资源存在性缓存（避免每条消息都查 QFile） =====# icon 在插件目录里查不到时，渲染层会用 DEFAULT_FALLBACK_ICON ("工具") 兜底——
# 该常量已知存在于 icons.qrc + icons_light.qrc，避免破图。
_QRC_ICON_EXISTS_CACHE: dict = {}
_QRC_ICON_CACHE_MAX = 256


def _qrc_icon_exists(prefix: str, icon_name: str) -> bool:
    """检查主程序 qrc 资源是否存在指定 icon（带缓存，避免每次都 QFile.exists）

    prefix 形如 "qrc:/icons"，QFile 接受 ":icons/..."（去 qrc 前缀加冒号）。
    主题管理器/Qt 未初始化时按"找不到"处理，让上层走 DEFAULT_FALLBACK_ICON 兜底。
    """
    key = f"{prefix}/{icon_name}.svg"
    cached = _QRC_ICON_EXISTS_CACHE.get(key)
    if cached is not None:
        return cached
    exists = False
    try:
        from PyQt5.QtCore import QFile
        qrc_path = ":" + prefix[len("qrc:"):] if prefix.startswith("qrc:") else prefix
        exists = QFile.exists(f"{qrc_path}/{icon_name}.svg")
    except Exception:
        exists = False
    if len(_QRC_ICON_EXISTS_CACHE) >= _QRC_ICON_CACHE_MAX:
        _QRC_ICON_EXISTS_CACHE.clear()
    _QRC_ICON_EXISTS_CACHE[key] = exists
    return exists


# qrc svg → data URI 缓存。HTML 里不能写 qrc: 路径：
# - Servo 宿主没有 qrc scheme 的取图通路，实测 naturalWidth/naturalHeight 恒为 0；
# - QtWebEngine 把 qrc: 当非白名单 scheme，按 CORS 拦截（见 _code_icon_mask_uri）。
# 两种后端下 <img src="qrc:/..."> 都只剩破图占位，故统一内联成 data URI。
_QRC_ICON_DATA_URI_CACHE: dict = {}
_QRC_ICON_DATA_URI_CACHE_MAX = 256
_QRC_REGISTERED = False


def _ensure_qrc_registered() -> None:
    """幂等注册 icons_rc / icons_light_rc。

    main.py 已导入两者，正常链路这里是 sys.modules 命中（零成本）；
    测试、插件独立加载等未走 main 的链路靠这里补齐，否则读字节全空。
    """
    global _QRC_REGISTERED
    if _QRC_REGISTERED:
        return
    _QRC_REGISTERED = True
    try:
        from ..utils import icons_light_rc
        from ..utils import icons_rc  # noqa: F401
    except Exception:
        logger.debug("[icon] qrc 资源注册失败", exc_info=True)


def qrc_icon_data_uri(icon_name: str, is_light: bool | None = None) -> str:
    """qrc svg 图标 → ``data:image/svg+xml;base64,...``；读不到返回空串。

    主题感知：前缀走 ``get_tool_qrc_prefix()``（qrc:/icons 或 qrc:/icons_light），
    缓存键含前缀，主题切换后自动命中另一份字节。
    ``is_light`` 显式传入时按该主题态取前缀（工具图标预取深浅双版本用），
    缺省保持原语义（按当前主题）。
    """
    prefix = get_tool_qrc_prefix() if is_light is None else ("qrc:/icons_light" if is_light else "qrc:/icons")
    key = f"{prefix}/{icon_name}.svg"
    cached = _QRC_ICON_DATA_URI_CACHE.get(key)
    if cached is not None:
        return cached
    _ensure_qrc_registered()
    uri = ""
    try:
        import base64

        from PyQt5.QtCore import QFile, QIODevice

        qrc_path = ":" + prefix[len("qrc:"):] if prefix.startswith("qrc:") else prefix
        f = QFile(f"{qrc_path}/{icon_name}.svg")
        if f.open(QIODevice.OpenModeFlag.ReadOnly):
            try:
                uri = "data:image/svg+xml;base64," + base64.b64encode(
                    bytes(f.readAll())
                ).decode("ascii")
            finally:
                f.close()
    except Exception:
        uri = ""
    if len(_QRC_ICON_DATA_URI_CACHE) >= _QRC_ICON_DATA_URI_CACHE_MAX:
        _QRC_ICON_DATA_URI_CACHE.clear()
    _QRC_ICON_DATA_URI_CACHE[key] = uri
    return uri


# 预编译正则表达式（模块级别缓存，避免重复编译）
_CODE_BLOCK_PATTERN = re.compile(r"```[\w]*\n")
_CODE_BLOCK_FINAL_PATTERN = re.compile(r"```")
# 匹配 HTML 代码块标签
_HTML_CODE_BLOCK_PATTERN = re.compile(r"<(pre|code)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
# HTML 标签清理正则（避免每次调用 re.sub）
_HTML_TAG_PATTERN = re.compile(r"<[^>]+>")
# Null 字符清理（编译一次，多次使用）
_NULL_CHAR = "\x00"  # 避免 str.replace 被重复调用


def format_tool_block(
    tool_name: str,
    tool_args: dict,
    result: str | None = None,
    success: bool = True,
) -> str:
    """格式化工具块为纯文本标记，用于存储"""
    args_json = json.dumps(tool_args).decode("utf-8")
    result_str = str(result) if result else ""

    return f"<tool>\nname: {tool_name}\nargs: {args_json}\nresult: {result_str}\nsuccess: {success}\n</tool>"


def _tool_font_css() -> str:
    """工具块字体：跟随骨架 :root 变量，与正文同源且切字体即时生效。

    骨架把正文字体挂在 ``--dfx-font-family``（card_viewers.refresh_font 运行时
    注入），工具块 HTML 若内联写死族名，切字体后已渲染的卡片不会跟随。
    非骨架环境（测试/离线渲染）无变量，回退到聊天正文字体。
    """
    return f"font-family: var(--dfx-font-family, '{chat_font_family()}');"


def _escape_text_for_plain(text: str) -> str:
    """
    清理文本中的特殊字符，避免纯文本渲染错误。
    移除：
    - HTML 标签 <...>
    - Markdown 代码块标记 ```language, ```
    - 独立反引号 `
    - 思考标签 <think>、
    - 其他可能导致渲染问题的特殊字符
    """
    if not text:
        return ""
    # 日志和普通参数通常没有标记。只在出现对应起始字符时扫描，保持清理顺序。
    has_tags = "<" in text
    if has_tags:
        text = _HTML_CODE_BLOCK_PATTERN.sub("", text.replace("<think>", ""))
    if "`" in text:
        text = _CODE_BLOCK_PATTERN.sub("", text)
        text = _CODE_BLOCK_FINAL_PATTERN.sub("", text)
        text = text.replace("`", "")
    if has_tags:
        text = _HTML_TAG_PATTERN.sub("", text)
    text = text.replace(_NULL_CHAR, "")
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\n", "\\n")  # 换行符转为字面量 \n
    return text.strip()


def _truncate_value(v, max_len: int = 80) -> str:
    """截断单个参数值"""
    if isinstance(v, (dict, list)):
        data = json.dumps(v)
        # orjson 产出合法 UTF-8。最多四字节一个字符，多读一个用于判断是否需要省略号。
        if max_len >= 0 and len(data) > 4 * (max_len + 1):
            return data[: 4 * (max_len + 1)].decode("utf-8", errors="ignore")[:max_len] + "..."
        s = data.decode("utf-8")
    else:
        s = v if isinstance(v, str) else str(v)
    return s[:max_len] + "..." if len(s) > max_len else s


def _shorten_path(path: str, max_len: int = 56) -> str:
    """折叠头右侧的路径缩短：保留开头目录与末尾文件名，中间省略。
    绝对路径动辄上百字符，原样塞进单行会被 CSS 从尾部裁掉——文件名正好是
    最该看见的部分，所以在 Python 侧先做首尾截断。
    """
    if not path or len(path) <= max_len:
        return path
    half = (max_len - 1) // 2
    return f"{path[:half]}…{path[-half:]}"


# ===== 工具卡路径可点（点击 → 宿主用系统程序打开该文件/目录） =====
# 只覆盖工具完成框上显示的路径：header 右侧地址、inline 卡（read/grep/list/glob）
# 自然语言预览里的路径片段。显示文本可能被 _shorten_path 截断，data-open-path
# 始终携带原始完整路径；相对路径由宿主按会话 workdir 解析。
def _tool_path_arg(tool_args) -> str:
    """取工具参数里的主路径（单目标工具：read/write/edit/grep/list/glob 等）"""
    if not isinstance(tool_args, dict):
        return ""
    for key in ("file_path", "path"):
        value = tool_args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""

# 路径链接要带 tool_call_id 的工具（结果自带 unified diff，点击后可在插件预览页
# 直接跳到变更行并渲染差异）。其余工具不带：宿主反查 diff 是白跑一趟。
_DIFF_LINK_TOOLS = frozenset({"edit", "multi_edit", "write"})

def _render_path_link(display: str, path: str, tool_call_id: str = "") -> str:
    """可点路径元素：显示 display（可为截断文本），携带完整原始路径

    不设 title：hover 会弹浏览器原生 tooltip 盖住正文（长绝对路径换行后尤甚）。
    完整路径已在 data-open-path，点击即交给宿主打开，无需悬浮预览。

    tool_call_id 非空时附带 data-tool-call-id：宿主据此反查该次工具调用的 diff
    （编辑类工具点击路径后可在插件预览页直接跳到变更行并渲染差异）。
    """
    tc_attr = f' data-tool-call-id="{escape(tool_call_id)}"' if tool_call_id else ""
    return (
        f'<span class="tool-path-link" data-open-path="{escape(path)}"{tc_attr}>'
        f'{escape(display)}</span>'
    )

def _linkify_path(text: str, path: str, tool_call_id: str = "") -> str:
    """把纯文本里的路径片段替换成可点元素，属性始终携带完整原始 ``path``

    插件 preview 会用 to_rel_path 把绝对路径相对化后再显示（如
    ``D:/work/DriFox/app/main.py`` 显示成 ``app/main.py``），且 Windows 下
    分隔符可能混用。此时精确子串匹配必然失配，完成框里的路径就变纯文本、
    点击无反应。回退策略：取原始路径的**尾部若干段**（含末段目录名），
    归一化分隔符后在文本里找最长命中，命中片段可点但仍指向完整原路径。
    未命中返回空串（调用方自行 escape 整段文本），不猜、不编造路径。
    """
    if not text or not path:
        return ""

    def _norm(s: str) -> str:
        return s.replace("\\", "/")

    idx = text.find(path)
    if idx >= 0:
        return (
            escape(text[:idx])
            + _render_path_link(path, path, tool_call_id)
            + escape(text[idx + len(path) :])
        )

    # 精确未命中：按「原始路径的尾部片段」在归一化文本里找最长匹配。
    # 从最长后缀逐段缩短（含末段）；目录型工具（grep/list/glob）的 path 相对化后
    # 只剩 "app" 这类单段，也必须可点。长尾优先命中，单段仅在前缀都不在文本里
    # 时才发生，此时文本里本就只有这一段，不会把更长路径截半。
    parts = [p for p in _norm(path).split("/") if p]
    if not parts:
        return ""
    norm_text = _norm(text)
    for start in range(0, len(parts)):  # start 越小 tail 越长：最长后缀优先
        tail = "/".join(parts[start:])
        hit = norm_text.find(tail)
        if hit >= 0:
            # 命中区间按归一化坐标定位；text 中的反斜杠与归一串等长（1:1 替换）
            return (
                escape(text[:hit])
                + _render_path_link(text[hit : hit + len(tail)], path, tool_call_id)
                + escape(text[hit + len(tail) :])
            )
    return ""

def _format_args_preview(tool_args: dict, max_total_len: int = 80) -> str:
    """
    格式化参数预览为 '参数1=值1; 参数2=值2' 格式。
    限制总字数，超过则截断并添加 '...'。

    优化：优先显示简短的参数值，长内容进行截断。
    """
    if not tool_args:
        return ""

    # 按值的长度排序（短的优先），确保重要的简短参数优先显示
    # 单参数无需为排序构造嵌套对象的完整 Python 字符串。
    items = tool_args.items()
    sorted_args = items if len(tool_args) == 1 else sorted(items, key=lambda x: len(str(x[1])))

    parts = []
    total_len = 0

    for key, value in sorted_args:
        # 清理值中的特殊字符
        value_str = _truncate_value(value)
        value_str = _escape_text_for_plain(value_str)
        # 构建参数片段
        part = f"{key}={value_str}"

        # 检查加上分隔符后是否会超过限制
        if parts:
            next_len = total_len + len(part) + 2  # +2 for "; "
            if next_len > max_total_len:
                # 检查当前是否已经超过限制
                if total_len >= max_total_len:
                    break
                # 添加当前部分（如果还没超过）
                remaining = max_total_len - total_len - 3  # space for "..."
                if remaining > 0:
                    parts.append(part[:remaining] + "...")
                else:
                    parts.append("...")
                break

        parts.append(part)
        total_len += len(part) + 2

        # 再次检查是否超过总长度
        if total_len > max_total_len:
            break

    result = "; ".join(parts)
    if len(result) > max_total_len:
        result = result[:max_total_len] + "..."

    return result


def _table_arg_preview(text: str | bytes, limit: int = 200) -> str:
    """纯文本或 orjson 输出。无标记的前缀已填满预览时，后缀不会改变可见字符。"""
    if len(text) > 2 * limit:
        if isinstance(text, bytes):
            head = text[: 4 * (limit + 1)].decode("utf-8", errors="ignore")
        else:
            head = text[: 2 * limit]
        if "<" not in head and "`" not in head:
            plain = _escape_text_for_plain(head)
            if len(plain) > limit:
                return plain[:limit] + "..."
    plain = _escape_text_for_plain(text.decode("utf-8") if isinstance(text, bytes) else text)
    return plain[:limit] + "..." if len(plain) > limit else plain


def _format_unified_table(
    tool_args: dict, result: str | None = None, is_sub_agent_task: bool = False, success: bool | None = None
) -> str:
    """
    将参数字典和结果合并为一个表格。
    前几行是参数（key=value 形式），最后一行是结果。

    状态色一律走主题变量（--success / --danger / --text-muted）：早先写死
    #F44336 / #5FD18C / #666，跟主题脱节。结果超长时给「展开全部」而不是直接砍断
    （用原生 <details>，展开时折叠体已 height:auto，不会被裁掉）。
    """
    max_result_len = 500
    rows = []

    # 根据成功/失败状态确定颜色
    if success is False:
        row_class = "args-row result-row result-fail"
        key_color = "var(--danger)"
    elif success is True:
        row_class = "args-row result-row result-success"
        key_color = "var(--success)"
    else:
        row_class = "args-row result-row"
        key_color = "var(--text-muted)"

    # 参数行
    if tool_args:
        for key, value in tool_args.items():
            raw_value = json.dumps(value) if isinstance(value, (dict, list)) else str(value)
            escaped_key = escape(key)
            escaped_value = escape(_table_arg_preview(raw_value))

            rows.append(
                f'<div class="args-row">'
                f'<span class="args-key">{escaped_key}</span>'
                f'<span class="args-value">{escaped_value}</span>'
                f"</div>"
            )
    else:
        rows.append('<div class="args-row empty">无参数</div>')

    # 结果行（最后一行）：结果通常是一大段文本，超长时给「展开全部」
    result_label = "调用子代理" if is_sub_agent_task else "结果"
    if result:
        full_text = _escape_text_for_plain(str(result))
        if len(full_text) > max_result_len:
            result_inner = (
                f"{escape(full_text[:max_result_len])}…"
                f'<details style="display:block;margin-top:6px;">'
                f'<summary style="cursor:pointer;color:var(--accent);'
                f'font-size:{scale_font_size(11)}px;">展开全部（共 {len(full_text)} 字符）</summary>'
                f'<div style="margin-top:6px;max-height:420px;overflow-y:auto;">{escape(full_text)}</div>'
                f"</details>"
            )
        else:
            result_inner = escape(full_text)
        rows.append(
            f'<div class="{row_class}">'
            f'<span class="args-key" style="color: {key_color};">{result_label}</span>'
            f'<span class="args-value">{result_inner}</span>'
            f"</div>"
        )
    else:
        rows.append(
            f'<div class="{row_class}">'
            f'<span class="args-key" style="color: {key_color};">{result_label}</span>'
            f'<span class="args-value" style="color: var(--text-muted); font-style: italic;">无结果</span>'
            f"</div>"
        )

    return f'<div class="args-table">{"".join(rows)}</div>'


_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+),?\d* \+(\d+),?\d* @@(.*)")


_DIFF_HEADERS = re.compile(r"\n(?:--- |\+\+\+ )[^\n]*")


def _normalize_diff_lines(diff_text: str, *, counts_only: bool = False) -> str:
    # 只读行首时 CRLF 的 LF 已足够定位，无需复制整个差异。
    if "\r" in diff_text and (not counts_only or diff_text.count("\r") != diff_text.count("\r\n")):
        diff_text = diff_text.replace("\r\n", "\n").replace("\r", "\n")
    if any(sep in diff_text for sep in "\v\f\x1c\x1d\x1e\x85\u2028\u2029"):
        diff_text = "\n".join(diff_text.splitlines())
    return diff_text


def _diff_counts(diff_text: str) -> tuple[int, int]:
    """按已规范化的行首计数，跳过文件头。"""

    def count_changes(sign: str) -> int:
        marker = sign * 3
        first = diff_text.startswith(sign) and not diff_text.startswith(marker)
        return first + diff_text.count("\n" + sign) - diff_text.count("\n" + marker)

    return count_changes("+"), count_changes("-")


def _summarize_diff(diff_text: str) -> dict:
    """按行首计数，仅为文件头分配字符串。兼容 splitlines 支持的其它行分隔符。"""
    diff_text = _normalize_diff_lines(diff_text)
    added, deleted = _diff_counts(diff_text)

    def headers():
        if diff_text.startswith(("--- ", "+++ ")):
            end = diff_text.find("\n")
            yield diff_text if end < 0 else diff_text[:end]
        for match in _DIFF_HEADERS.finditer(diff_text):
            yield diff_text[match.start() + 1 : match.end()]

    files = {}
    pending_old = ""
    for line in headers():
        path = line[4:].strip()
        if path.startswith(("a/", "b/")):
            path = path[2:]
        if line.startswith("--- "):
            pending_old = path
        else:
            display = path or pending_old
            if display and display != "/dev/null":
                files[display] = None
            pending_old = ""

    return {"added": added, "deleted": deleted, "files": list(files)}


def _diff_preview_lines(text: str, limit: int = 500) -> tuple[list, int]:
    """跳过首行及尾部空行，仅切分可见的首尾行，避免为被省略的行分配对象。"""
    end = len(text)
    while end and text[end - 1] == "\n":
        end -= 1
    count = text.count("\n", 0, end)
    if count <= limit:
        return text[:end].split("\n")[1:], 0
    half = limit // 2
    left = 0
    right = end
    for _ in range(half):
        left = text.index("\n", left) + 1
        right = text.rindex("\n", 0, right)
    left = text.index("\n", left)
    return text[:left].split("\n")[1:] + [None] + text[right + 1 : end].split("\n"), count - limit


def _render_diff_preview(diff_text: str) -> str:
    """
    将 unified diff 渲染为带语法高亮、段落级差异的 HTML。

    渲染入口先同步主题（见 _sync_diff_style_to_theme 注释），避免主题切换
    后 formatter 仍是旧主题的前景色导致浅色背景下白字白底不可见。
    - 相邻的增/删差异（包括被 hunk 头隔开的紧邻小改动）聚合成一个
      「差异段」，差异段同时输出两套视图：
      · 单列视图（.diff-seg-col，默认）：所有删除行先、所有新增行后，
        配对行做词级差异高亮（与双列共用同一份 _highlighted_word_diff_html
        输出，未配对行降级为整行高亮
      · 双列视图（.diff-seg-paired，split-view）：左右对照的配对行 + 词级差异高亮
    超过 500 行时截断并显示行数。
    """
    # 渲染前按当前主题同步 diff 风格，避免工具渲染管线漏同步导致浅色背景白字
    _sync_diff_style_to_theme()
    lines, shown = _diff_preview_lines(diff_text)

    def _clean_path(p: str) -> str:
        p = p.strip()
        if p.startswith("a/") or p.startswith("b/"):
            p = p[2:]
        return p

    # ---- 1. 解析为带类型的行对象 ----
    parsed = []
    old_ln = new_ln = 0
    i = 0
    pending_old = None
    current_lexer = _TEXT_LEXER  # 随 +++ 文件头切换，用于逐行语法高亮
    while i < len(lines):
        line = lines[i]
        if line is None:
            parsed.append({"kind": "truncated"})
            i += 1
            continue
        if line.startswith("--- "):
            pending_old = line
            i += 1
            continue
        if line.startswith("+++ "):
            new_path = _clean_path(line[4:])
            old_path = _clean_path(pending_old[4:]) if pending_old else ""
            if old_path == new_path:
                display = old_path
            elif old_path and new_path:
                display = f"{old_path} → {new_path}"
            else:
                display = new_path or old_path
            current_lexer = _get_diff_lexer(new_path or old_path)
            parsed.append({"kind": "file", "text": display, "lexer": current_lexer})
            pending_old = None
            i += 1
            continue
        if pending_old:
            # 单独的 --- 行（没有 +++ 跟随）
            parsed.append({"kind": "file", "text": _clean_path(pending_old[4:]), "lexer": current_lexer})
            pending_old = None
            continue
        if line.startswith("@@"):
            m = _HUNK_HEADER_RE.match(line)
            if m:
                old_ln = int(m.group(1))
                new_ln = int(m.group(2))
            parsed.append({"kind": "hunk", "text": line})
            i += 1
            continue
        if line.startswith("-") and not line.startswith("---"):
            parsed.append({"kind": "del", "text": line[1:], "old_ln": old_ln, "new_ln": new_ln, "lexer": current_lexer})
            old_ln += 1
            i += 1
            continue
        if line.startswith("+") and not line.startswith("+++"):
            parsed.append({"kind": "add", "text": line[1:], "old_ln": old_ln, "new_ln": new_ln, "lexer": current_lexer})
            new_ln += 1
            i += 1
            continue
        # 上下文行（unified diff 上下文带前导空格）；其余元信息行（index / \ No newline 等）跳过，不占行号
        if line.startswith(" ") or line == "":
            stripped = line[1:] if line.startswith(" ") else line
            parsed.append({"kind": "ctx", "text": stripped, "old_ln": old_ln, "new_ln": new_ln, "lexer": current_lexer})
            old_ln += 1
            new_ln += 1
        i += 1

    # ---- 2. 聚合成段落级差异段 ----
    segments = []
    cur = None  # 当前差异段（仅含 del/add）

    def _flush():
        nonlocal cur
        if cur:
            segments.append(cur)
            cur = None

    for p in parsed:
        k = p["kind"]
        if k in ("del", "add"):
            if cur is None:
                cur = []
            cur.append(p)
        elif k == "hunk":
            # hunk 头不打断相邻差异段的聚合（紧邻小改动合并为一段）
            if cur is None:
                segments.append(p)
        else:  # file / ctx / truncated
            _flush()
            segments.append(p)
    _flush()

    # ---- 3. 渲染 ----
    def _cell(kind, ln, sign, code_html, empty=False):
        if empty:
            return (
                '<div class="diff-line diff-seg-empty">'
                '<span class="line-num">&nbsp;</span>'
                '<span class="line-sign"></span>'
                '<span class="line-code">&nbsp;</span></div>'
            )
        cls = "diff-del" if kind == "del" else "diff-add"
        return (
            f'<div class="diff-line {cls}">'
            f'<span class="line-num">{ln}</span>'
            f'<span class="line-sign">{sign}</span>'
            f'<span class="line-code">{code_html}</span></div>'
        )

    empty_cell = _cell("", "", "", "", empty=True)
    rows = []
    _prev_blank = False  # 折叠连续空上下文行，只保留一条细分隔线
    for seg in segments:
        if isinstance(seg, list):
            _prev_blank = False
            dels = [p for p in seg if p["kind"] == "del"]
            adds = [p for p in seg if p["kind"] == "add"]
            pair = min(len(dels), len(adds))

            # === 双模式差异段 ===
            # .diff-seg-col（单列默认）：所有删除先、所有新增后（带词级高亮）
            # .diff-seg-paired（双列 split-view）：左右对照的配对行
            rows.append('<div class="diff-segment">')

            # 单列和双列共用整行 HTML，包括未配对的增删行。
            left_cells = []
            right_cells = []
            for k in range(pair):
                od, oa = dels[k], adds[k]
                old_html, new_html = _highlighted_word_diff_html(od["text"], oa["text"], od["lexer"])
                left_cells.append(_cell("del", od["old_ln"], "-", old_html))
                right_cells.append(_cell("add", oa["new_ln"], "+", new_html))
            for od in dels[pair:]:
                left_cells.append(_cell("del", od["old_ln"], "-", _highlight_code_line(od["text"], od["lexer"])))
            for oa in adds[pair:]:
                right_cells.append(_cell("add", oa["new_ln"], "+", _highlight_code_line(oa["text"], oa["lexer"])))

            rows.append('<div class="diff-seg-col">')
            rows.extend(left_cells)
            rows.extend(right_cells)
            rows.append("</div>")
            rows.append('<div class="diff-seg-paired">')
            for left, right in zip_longest(left_cells, right_cells, fillvalue=empty_cell):
                rows.extend(('<div class="diff-seg-row">', left, right, "</div>"))
            rows.append("</div>")  # /.diff-seg-paired

            rows.append("</div>")  # /.diff-segment
        elif seg["kind"] == "file":
            _prev_blank = False
            rows.append(
                f'<div class="diff-line diff-file-header diff-meta">'
                f'<span class="line-num">&nbsp;</span>'
                f'<span class="line-sign"></span>'
                f'<span class="line-code" style="color: #8b949e; font-weight: 600;">{escape(seg["text"])}</span></div>'
            )
        elif seg["kind"] == "hunk":
            _prev_blank = False
            rows.append(
                f'<div class="diff-line diff-hunk diff-meta">'
                f'<span class="line-num">&nbsp;</span>'
                f'<span class="line-sign"></span>'
                f'<span class="line-code">{escape(seg["text"])}</span></div>'
            )
        elif seg["kind"] == "truncated":
            _prev_blank = False
            rows.append(
                f'<div class="diff-line diff-truncated diff-meta">'
                f'<span class="line-num">&nbsp;</span>'
                f'<span class="line-sign"></span>'
                f'<span class="line-code">⋯ 省略 {shown} 行 ⋯</span></div>'
            )
        else:  # ctx
            # 空白上下文行（源文件里的空行）折叠成一条紧凑细分隔线，避免单列模式下
            # 段落差异之间出现 bulky 的空行。连续多个空行只保留第一条。
            if seg["text"].strip() == "":
                if _prev_blank:
                    continue
                _prev_blank = True
                rows.append(
                    '<div class="diff-line diff-ctx diff-ctx-blank">'
                    '<span class="line-num">&nbsp;</span>'
                    '<span class="line-sign"></span>'
                    '<span class="line-code">&nbsp;</span></div>'
                )
                continue
            _prev_blank = False
            rows.append(
                f'<div class="diff-line diff-ctx">'
                f'<span class="line-num">{seg["new_ln"] if seg["new_ln"] > 0 else ""}</span>'
                f'<span class="line-sign"></span>'
                f'<span class="line-code">{_highlight_code_line(seg["text"], seg["lexer"])}</span></div>'
            )

    return "".join(rows)


def _get_tool_icon_name(tool_name: str, tool_args: dict | None = None) -> str:
    """根据工具名（必要时结合 tool_args）查找图标文件名（不含扩展名）

    数据源：ToolRegistry（工具插件注册时声明的 icon）。
    插件可通过 metadata["operation_icons"] 声明按参数切换的图标（如 lsp 按 operation）。
    """
    try:
        from ..dependencies import tools_registry

        reg = tools_registry().get(tool_name)
        if reg is not None and tool_args:
            op_icons = reg.metadata.get("operation_icons") if reg.metadata else None
            # 类型守门：坏元数据（非 dict）回退静态图标，不抛异常
            if isinstance(op_icons, dict):
                operation = tool_args.get("operation", "")
                if operation in op_icons:
                    return op_icons[operation]
        return tools_registry().get_icon(tool_name)
    except Exception:
        return tools_tool_metadata.DEFAULT_FALLBACK_ICON


def _get_tool_cn_name(tool_name: str) -> str:
    """获取工具的中文显示名（registry 驱动）"""
    # MCP 工具：返回服务名（动态发现，不进 registry）
    if tool_name.startswith("mcp__"):
        return "__".join(tool_name.split("__")[2:]) if len(tool_name.split("__")) > 2 else "MCP"
    try:
        from ..dependencies import tools_registry

        cn = tools_registry().get_cn_name(tool_name)
        if cn:
            return cn
    except Exception:
        pass
    return tool_name


def _get_tool_icon_html(icon_name: str, size: int = 18, tool_name: str | None = None) -> str:
    """生成工具图标的 HTML <img> 标签（主题感知）

    图标来源优先级：
    1. 工具插件自带图标（<插件>/tools/icons/ + icons_light/，icon 自包含）
       - 浅色主题 → icons_light/；深色主题 → icons/
       - 缺浅色版 → 回退深色版 → 回退主程序 qrc
    2. 主程序 qrc 资源（qrc:/icons 或 qrc:/icons_light，主题感知）

    [PERF] 结果按 `(icon_name, size, tool_name, is_light)` 缓存**最终 HTML**。
    原先每次调用都 `exists()` + `read_bytes()` + base64 + 拼串，在逐帧渲染
    栈里分别贡献 16 / 18 次阻塞（合计 17.9s）。缓存失效走
    `ToolRegistry.version()` 世代号，插件注册/卸载/热重载全部自动失效。
    """
    global _ICON_HTML_CACHE_VER

    # 先取主题态与 registry 世代号（都必须在缓存键/失效判定之前）
    is_light = False
    try:
        from ..utils.theme_manager import theme_manager

        is_light = theme_manager.is_light_theme()
    except Exception:
        pass

    reg_mgr = None
    try:
        from ..dependencies import tools_registry

        reg_mgr = tools_registry()
        _ver = reg_mgr.version()
        if _ver != _ICON_HTML_CACHE_VER:
            # 插件集合变了（register/unregister/unregister_by_source/clear 任一）
            # → 图标目录与可用图标都可能变，整表作废
            _ICON_HTML_CACHE.clear()
            _ICON_HTML_CACHE_VER = _ver
    except Exception:
        reg_mgr = None

    cache_key = (icon_name, int(size), tool_name or "", bool(is_light))
    cached_html = _ICON_HTML_CACHE.get(cache_key)
    if cached_html is not None:
        return cached_html

    html = _build_tool_icon_html(icon_name, int(size), tool_name or "", is_light, reg_mgr)

    # 写缓存（含负结果：图标全找不着时同样返回 fallback HTML，也缓存）
    if len(_ICON_HTML_CACHE) >= _ICON_HTML_CACHE_MAX:
        _ICON_HTML_CACHE.clear()
    _ICON_HTML_CACHE[cache_key] = html
    return html


_SVG_PAINT_ATTR_RE = re.compile(r'(?:fill|stroke)\s*=\s*"([^"]+)"')


def _svg_paint_colors(svg_bytes: bytes) -> set[str]:
    """提取 SVG 的 fill/stroke 颜色字面量（小写；忽略 none/url(#...)）。"""
    if not svg_bytes:
        return set()
    try:
        text = svg_bytes.decode("utf-8", "ignore")
    except Exception:
        return set()
    out = set()
    for val in _SVG_PAINT_ATTR_RE.findall(text):
        v = val.strip().lower()
        if not v or v == "none" or v.startswith("url("):
            continue
        out.add(v)
    return out


def _tool_icon_payload(
    icon_name: str, tool_name: str, is_light: bool, reg_mgr
) -> tuple[str, bytes]:
    """按指定主题态解析工具图标 (data URI, svg 字节)；找不到返回 ("", b"")。"""
    if tool_name and reg_mgr is not None:
        try:
            from pathlib import Path

            reg = reg_mgr.get(tool_name)
            if reg is not None:
                # 主题感知：浅色优先 icons_light，深色用 icons
                icon_dirs = [reg.icon_dir_light if is_light else reg.icon_dir]
                if is_light and not icon_dirs[0]:
                    icon_dirs.append(reg.icon_dir)  # 浅色缺失 → 回退深色
                for d in icon_dirs:
                    if not d:
                        continue
                    svg_path = Path(d) / f"{icon_name}.svg"
                    if svg_path.exists():
                        import base64

                        raw = svg_path.read_bytes()
                        b64 = base64.b64encode(raw).decode("ascii")
                        return f"data:image/svg+xml;base64,{b64}", raw
                    logger.debug(
                        f"[icon] 插件目录 {d} 找不到 {icon_name}.svg（tool={tool_name}），跳过"
                    )
        except Exception as e:
            logger.debug(
                f"[icon] tool={tool_name} icon={icon_name} 插件目录查询异常：{e}"
            )
    # 2) 主程序 qrc 资源（主题感知）
    prefix = "qrc:/icons_light" if is_light else "qrc:/icons"
    # 插件目录与主程序 qrc 都查不到时（插件声明了一个 qrc 未收录的文件名），
    # 强制回退到 DEFAULT_FALLBACK_ICON，避免 WebEngineView 显示破图。
    if not _qrc_icon_exists(prefix, icon_name):
        logger.debug(
            f"[icon] qrc {prefix}/{icon_name}.svg 不存在，回退到 {tools_tool_metadata.DEFAULT_FALLBACK_ICON}"
        )
        icon_name = tools_tool_metadata.DEFAULT_FALLBACK_ICON
    # HTML 内不能引用 qrc:（Servo 取图失败、QtWebEngine 按 CORS 拦截），内联为 data URI
    uri = qrc_icon_data_uri(icon_name, is_light=is_light)
    if not uri:
        logger.debug(f"[icon] qrc {prefix}/{icon_name}.svg 读取失败，跳过图标")
        return "", b""
    try:
        import base64

        raw = base64.b64decode(uri.split(",", 1)[1])
    except Exception:
        raw = b""
    return uri, raw


def _build_tool_icon_html(
    icon_name: str, size: int, tool_name: str, is_light: bool, reg_mgr
) -> str:
    """真正生成图标 HTML（无缓存逻辑，供 `_get_tool_icon_html` 调用）。

    主题切换零重渲：
    - 单色图标（深色版纯白 / 浅色版 #333333，占 145/146）：只嵌深色版一张
      <img>，浅色主题由骨架 CSS `img.dfx-ti-mono{filter:invert(0.8)}` 变 #333
      （white 经 invert(0.8) = 0.2*255 = #333333），HTML 体积不翻倍；
    - 多色/形状不同图标：嵌深浅两张 <img>（当前主题在前）+ .dfx-ti-* 类，
      由 html.chart-dark 类切显隐。
    """
    dark_uri, dark_svg = _tool_icon_payload(icon_name, tool_name, False, reg_mgr)
    light_uri, light_svg = _tool_icon_payload(icon_name, tool_name, True, reg_mgr)
    style = f"width:{size}px;height:{size}px;pointer-events:none;"
    active_uri, alt_uri = (light_uri, dark_uri) if is_light else (dark_uri, light_uri)
    if not active_uri:
        if not alt_uri:
            return ""
        # 当前主题态找不到时保留旧行为（能用另一主题的字节就兜底，总比空白强）
        return f'<img src="{alt_uri}" style="{style}" />'
    if not alt_uri or alt_uri == active_uri:
        return f'<img src="{active_uri}" style="{style}" />'
    if (
        dark_uri
        and _svg_paint_colors(dark_svg) == {"#ffffff"}
        and _svg_paint_colors(light_svg) == {"#333333"}
    ):
        return f'<img src="{dark_uri}" class="dfx-ti-mono" style="{style}" />'
    active_cls = "dfx-ti-light" if is_light else "dfx-ti-dark"
    alt_cls = "dfx-ti-dark" if is_light else "dfx-ti-light"
    return (
        f'<img src="{active_uri}" class="{active_cls}" style="{style}" />'
        f'<img src="{alt_uri}" class="{alt_cls}" style="{style}" />'
    )


def _get_tool_icon(tool_name: str, tool_args: dict | None = None) -> str:
    """[已弃用] 根据工具名查找图标（保留兼容，返回图标文件名）

    新代码请使用 _get_tool_icon_name + _get_tool_icon_html 组合。
    """
    return _get_tool_icon_name(tool_name, tool_args)




# 参数展示型工具（render_mode="inline"）→ 紧凑单行卡片（无折叠、无 body、无工具结果）
# 注意：不再有工具名白名单 —— 是否 inline 完全由插件注册的 render_mode 决定。


def _format_natural_preview(tool_name: str, tool_args: dict) -> str:
    """将工具调用转为自然语言描述（用于内联卡片和折叠头的预览）

    渲染完全由工具插件决定：优先调用插件注册的 preview 闭包
    （preview(tool_args) -> str），未注册时返回空串（渲染层 fallback key=value）。
    """
    try:
        from ..dependencies import tools_registry

        preview_fn = tools_registry().get_preview(tool_name)
        if preview_fn is not None:
            return preview_fn(tool_args or {}) or ""
    except Exception:
        pass
    return ""


def _render_tool_status_badge(success: bool | None) -> str:
    """在工具图标右上角显示执行结果状态点，运行中或未知时不显示。"""
    if success is None:
        return ""
    label = "已完成" if success else "失败"
    bg = "#4CAF50" if success else "#F44336"
    return (
        f'<span class="tool-status-badge" role="img" aria-label="{label}" '
        'style="position:absolute;top:-2px;right:-2px;width:7px;height:7px;border-radius:50%;'
        f'background:{bg};z-index:2;box-shadow:0 1px 2px rgba(0,0,0,0.35);"></span>'
    )


def _render_tool_body_heading(label: str, detail: str = "") -> str:
    """给展开内容提供稳定的小标题，避免结果与参数表连续堆叠。"""
    detail_html = f'<span class="tool-body-heading__detail">{escape(detail)}</span>' if detail else ""
    return (
        f'<div class="tool-body-heading"><span class="tool-body-heading__label">'
        f'{escape(label)}</span>{detail_html}</div>'
    )


def _tool_success_attr(success) -> str:
    """失败标记：JS「工具与思考」头部按此统计「失败操作」数。

    只在 success is False 时输出；None（运行中/未知）与 True 都不输出，
    避免运行中块被算成失败。
    """
    return ' data-tool-success="false"' if success is False else ""

def _result_items_html(view):
    from pathlib import Path
    from ..contracts.tool_result_view import Image

    nodes = []
    for item in view.items:
        if isinstance(item, Image):
            url = escape(Path(item.path).as_uri())
            nodes.append(
                f'<button type="button" class="tool-image-preview" aria-label="预览原图" title="预览原图" '
                f'style="max-width:min({item.width + 2}px,100%);padding:0;border:1px solid var(--border);'
                'border-radius:8px;background:transparent;cursor:zoom-in;">'
                # 外层 Qt 在长回复内滚动，网页自己的视口可能始终看不到此节点。
                # 同一路径可能被工具覆盖。缩略图按文件版本取图，点击仍交付原始地址。
                f'<img src="{url}?dfx_rev={item.revision}" alt="图片不可用" decoding="async" loading="eager" '
                f'style="display:block;max-width:100%;max-height:{item.height}px;width:auto;height:auto;'
                'cursor:zoom-in;border-radius:7px;"></button>'
            )
        else:
            color = "--text-muted" if item.muted else "--text"
            size = scale_font_size(11 if item.muted else 13)
            nodes.append(f'<div style="color:var({color});font-size:{size}px;white-space:pre-wrap;'
                         f'overflow-wrap:anywhere;">{escape(item.text)}</div>')
    indent = 34 if view.header else 0
    return (f'<div class="tool-result-view" style="flex:0 0 100%;min-width:0;box-sizing:border-box;'
            f'padding:5px 0 1px {indent}px;display:flex;flex-direction:column;align-items:flex-start;gap:4px;">'
            f'{"".join(nodes)}</div>')


def _tool_title_css_var(kind: str = "plain") -> str:
    """工具标题色的 CSS 表达式：优先走骨架 :root 的 --dfx-tool-title* 变量
    （主题切换仅更新变量，已渲染卡片零重渲即可跟随）；变量缺失环境回退到
    当前 token 值（兼容单测直出 HTML / 非骨架上下文）。
    """
    if kind == "mcp":
        return f"var(--dfx-tool-title-mcp, {Colors.TOOL_TITLE_MCP})"
    if kind == "subagent":
        return f"var(--dfx-tool-title-subagent, {Colors.TOOL_TITLE_SUBAGENT})"
    return f"var(--dfx-tool-title, {Colors.TOOL_TITLE})"


def _render_inline_tool(
    tool_name: str,
    tool_args: dict,
    success: bool | None = None,
    tool_call_id: str | None = None,
    view=None,
) -> str:
    """渲染紧凑工具卡及可选的声明式视图，不改变消息分组。

    新设计：SVG 图标 + 状态徽章 + 中文名 + 自然语言参数描述
    """
    icon_name = _get_tool_icon_name(tool_name, tool_args)
    icon_html = _get_tool_icon_html(icon_name, tool_name=tool_name)
    badge_html = _render_tool_status_badge(success)
    cn_name = _get_tool_cn_name(tool_name)
    natural_preview = _format_natural_preview(tool_name, tool_args)
    # 去重：自然语言预览开头如与工具名重复则省略
    if natural_preview.startswith(cn_name):
        natural_preview = natural_preview[len(cn_name) :].lstrip()
    # 预览里的路径片段可点（read/grep/list/glob 这类单行卡只有 preview 承载路径）。
    # 只有编辑类工具带 tool_call_id（宿主据此反查 diff），其余工具不带。
    _native = tool_name or ""
    try:
        from ..dependencies import tool_names

        _native = tool_names.ToolNameMapper.to_native(tool_name)
    except Exception:
        pass
    _link_call_id = tool_call_id or "" if _native in _DIFF_LINK_TOOLS else ""
    preview_html = (
        _linkify_path(natural_preview, _tool_path_arg(tool_args), _link_call_id)
        or escape(natural_preview)
    )
    tc_id_attr = f' data-tool-call-id="{escape(tool_call_id)}"' if tool_call_id else ""
    # 编辑/子智能体/提问类工具标记 data-keep-in-content：JS 正文分区据此保留在正文（registry 派生）
    _keep_attr = ' data-keep-in-content="true"' if tool_name in _keep_in_content_tools() else ""
    _succ_attr = _tool_success_attr(success)
    wrap = "flex-wrap:wrap;" if view else ""
    shell = f"""<div class="tool-block" data-tool-name="{escape(tool_name)}"{tc_id_attr}{_keep_attr}{_succ_attr} style="margin: 4px 0; background: transparent; border: none; border-radius: 6px; box-shadow: none; display: flex; {wrap}align-items: center; padding: 4px 10px; {_tool_font_css()}">"""
    header = f"""
        <span style="display: inline-flex; align-items: center; gap: 6px; flex: 0 0 auto;">
            <span class="tool-result-icon" style="position:relative;display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;flex:0 0 auto;">
                {icon_html}
                {badge_html}
            </span>
            <span class="tool-result-title" style="white-space: nowrap; flex: 0 0 auto; margin-left: 6px; line-height: 22px; color: {_tool_title_css_var('mcp' if tool_name.startswith('mcp__') else 'plain')}; font-size: {scale_font_size(13)}px; font-weight: 500;">{escape(cn_name)}</span>
        </span>
        <span class="tool-result-preview" style="flex: 1 1 auto; min-width: 0; text-align: left; color: var(--text-secondary); font-size: {scale_font_size(11)}px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-left: 12px;">
            {preview_html}
        </span>
""" if not view or view.header else ""
    body = _result_items_html(view) if view else ""
    return shell + header + body + "</div>"


def _unescape_newlines(result: str) -> str:
    """将 \\\\n 字面量还原为真实换行符（逆向 _render_tool_block_content 的转义）"""
    return result.replace("\\n", "\n")


# 文本输出渲染最大长度，防止意外长内容撑爆 DOM
_MAX_OUTPUT_CHARS = 5000


def _render_text_output(
    result: str, tool_name: str = "", tool_args: dict | None = None, *, defer_plain: bool = False
) -> str | None:
    """将工具结果以格式化 <pre> 文本块渲染

    渲染完全由工具插件决定：优先调用插件注册的 render 闭包
    （如 bash 终端风格 / question 弹窗 / screenshot 图片 / codegraph 结构化），
    未注册闭包时回退通用等宽 <pre> 兜底。允许延迟注入时，None 表示有正文但可延后构造。
    """
    if not isinstance(result, str):
        result = str(result)
    # 每个显示字符最多消耗两个原字符。只还原可见前缀，插件仍拿完整原文。
    raw = _unescape_newlines(result[: 2 * _MAX_OUTPUT_CHARS])[:_MAX_OUTPUT_CHARS]
    if not raw or raw.isspace():
        return ""
    tool_args = tool_args or {}

    # ── 插件自定义渲染闭包优先（工具完成框渲染插件化） ──
    try:
        from ..dependencies import tools_registry

        render_fn = tools_registry().get_render(tool_name)
        if render_fn is not None:
            # 闭包签名：render(result, tool_name, tool_args, success)，result 为 ToolResult 对象
            from ..dependencies import tools_results

            body = render_fn(tools_results.ToolResult(True, content=result), tool_name, tool_args, True)
            if body:
                return body
    except Exception as e:
        logger.warning(f"[render] 工具 {tool_name} render 闭包异常，回退默认渲染: {e}")

    # 插件照常接收原文。通用输出一旦确定会折叠，就留到展开时再计数、转义和编码。
    if defer_plain:
        return None
    _gf = chat_font_family()

    # ── 通用文本输出兜底 (webfetch, websearch, mouse, keyboard 等) ──
    # 颜色一律走主题变量：早先写死深色底 + 浅色字（rgba(13,17,23,.40) / #c9d1d9），
    # 浅色主题下就是一块突兀的深色盒子。
    # word-break 用 break-word 而非 break-all：搜索摘要这类散文会被 break-all 切碎。
    # max-height + 内部滚动：兜底块最长 5000 字符，不设限会把正文顶掉整屏。
    note = ""
    # 换行转义每次恰少一个字符。仅通用渲染需要提示总长，不构造整份副本。
    length = len(result)
    if length > _MAX_OUTPUT_CHARS:
        length -= result.count("\\n")
    if length > _MAX_OUTPUT_CHARS:
        note = (
            f'<div style="margin-top:6px;color:var(--text-muted);'
            f'font-size:{scale_font_size(11)}px;font-style:italic;">'
            f"共 {length} 字符，已截断显示前 {_MAX_OUTPUT_CHARS} 字符</div>"
        )
    # 复制按钮：骨架里已有 document 级委托（button[data-action=copy] → clipboard），
    # 复用即可，不用改骨架 JS。复制的是当前显示的内容（截断后的 raw）。
    try:
        import base64 as _b64

        copy_btn = (
            f'<button type="button" data-action="copy" class="code-btn" data-tooltip="复制结果" '
            f'data-copy="{_b64.b64encode(raw.encode("utf-8")).decode("ascii")}" '
            f'style="position:absolute;top:6px;right:6px;height:22px;padding:0 8px;'
            "background:var(--panel-soft);border:1px solid var(--border);border-radius:6px;"
            f'cursor:pointer;color:var(--text-secondary);font-size:{scale_font_size(11)}px;">复制</button>'
        )
    except Exception:  # base64 失败不影响展示
        copy_btn = ""
    return f"""
    <div style="position:relative;">
    <pre style="margin:0;padding:10px 12px;background:var(--panel-soft);color:var(--text);font-family:Consolas,Menlo,var(--dfx-font-family,'{_gf}'),monospace;font-size:{scale_font_size(13)}px;line-height:1.5;white-space:pre-wrap;word-break:break-word;max-height:520px;overflow-y:auto;border:1px solid var(--border);border-radius:8px;">{escape(raw)}</pre>{copy_btn}</div>{note}"""


def _keep_in_content_tools() -> frozenset:
    """始终展示在正文的工具集合（registry 派生，与 message_card._edit_tools 同源）。

    规则：注册时显式声明 keep_in_content=True（write/edit/multi_edit、
    subagent_para、question 等）。用于工具块渲染 data-keep-in-content 属性。
    """
    try:
        from ..dependencies import tools_registry

        return tools_registry().keep_in_content_tools()
    except Exception:
        return frozenset()


def _reg_metadata_flag(tool_name: str, key: str) -> bool:
    """查询工具注册声明的 metadata 布尔标记（未注册/异常返回 False）"""
    try:
        from ..dependencies import tools_registry
        from ..dependencies import tool_names

        reg = tools_registry().get(tool_names.ToolNameMapper.to_native(tool_name))
        return bool(reg and reg.metadata and reg.metadata.get(key))
    except Exception:
        return False


def _tool_block_key(tool_name: str, tool_args: dict, result: str | None, success: bool | None) -> str:
    """沿用已有的 name|args|result|success 字节序列。"""
    digest = hashlib.sha1(str(tool_name or "").encode("utf-8"))
    digest.update(b"|")
    digest.update(json.dumps(tool_args or {}, option=json.OPT_SORT_KEYS))
    digest.update(b"|")
    # 长结果分段编码，避免一份中文日志临时分配数 MiB。分隔符和原始字节序列保持不变。
    text = str(result or "")
    chunk = 64 * 1024
    for start in range(0, len(text), chunk):
        digest.update(text[start : start + chunk].encode("utf-8"))
    digest.update(b"|")
    digest.update(str(success).encode("utf-8"))
    return "tool-" + digest.hexdigest()[:12]


def render_tool_block(
    tool_name: str,
    tool_args: dict,
    result: str | None = None,
    success: bool | None = None,
    collapsed: bool = False,
    tool_call_id: str | None = None,
    diff: str | None = None,
    echarts: str | None = None,
    lazy_body: bool = False,
    body_only: bool = False,
) -> str:
    """渲染工具块，参数横向表格展示（左列参数名，右列结果值）

    lazy_body：折叠态 body 只留空占位，内容完全不构造。折叠只是
        `.cm-collapsible__body{height:0}` 的视觉隐藏，节点照样进 DOM，而工具块
        body 是 DOM 内存大头（pygments 高亮实测膨胀 12.7 倍：12KB diff → 154KB
        HTML + 3200 个 span）。展开时由 viewer 从 markdown 反查该块重渲染后注入
        （见 card_viewers 的 tool_body 通道 / window._fillToolBody）。
    body_only：只返回 body 内部 HTML（不含外层块与 header），供懒注入取内容。
    """

    # 检测是否为 MCP 工具（mcp__ 前缀，动态发现工具；固定工具走 registry 图标）
    is_mcp_tool = tool_name.startswith("mcp__")

    # 子智能体任务检测：插件注册 metadata["subagent_task"]=True 声明（表格语义 + 图标配色）
    # 历史消息中的旧名 task（现为 subagent_para 的 alias）经 to_native 归一化后命中
    _native = tool_name or ""
    try:
        from ..dependencies import tools_registry
        from ..dependencies import tool_names

        _native = tool_names.ToolNameMapper.to_native(tool_name)
        _sub_reg = tools_registry().get(_native)
        is_sub_agent_task = bool(_sub_reg and _sub_reg.metadata and _sub_reg.metadata.get("subagent_task"))
    except Exception:
        _sub_reg = None
        is_sub_agent_task = False

    # to_native 首次调用会加载插件工具，必须在查询展示模式之前执行。
    # 参数展示型工具 → 紧凑单行卡片（无折叠、无 body；render_mode="inline"，read 风格）
    try:
        from ..dependencies import tools_registry

        render_mode = tools_registry().get_render_mode(tool_name)
    except Exception:
        render_mode = ""
    # render_mode="expand"：禁用折叠框 — 完整卡但无 cm-collapsible 折叠交互，body 始终展开
    no_collapse = render_mode == "expand"
    if render_mode == "none":
        # 不渲染工具完成框
        return ""
    if render_mode == "inline":
        return _render_inline_tool(
            tool_name=tool_name,
            tool_args=tool_args,
            success=success,
            tool_call_id=tool_call_id,
        )

    # 图标与颜色按类型区分（标题色走 CSS 变量引用，主题切换零重渲即时跟随）
    if is_mcp_tool:
        icon_name = "websearch"
        title_color = _tool_title_css_var("mcp")
    elif is_sub_agent_task:
        icon_name = "设置-subagent"
        title_color = _tool_title_css_var("subagent")
    else:
        icon_name = _get_tool_icon_name(tool_name, tool_args)
        title_color = _tool_title_css_var("plain")

    # 状态徽章（图标右上角）
    badge_html = _render_tool_status_badge(success)
    _succ_attr = _tool_success_attr(success)
    icon_html = _get_tool_icon_html(icon_name, tool_name=tool_name)
    cn_name = _get_tool_cn_name(tool_name)

    # 文件编辑工具判断
    diff_summary = _summarize_diff(diff or "") if diff else {"added": 0, "deleted": 0, "files": []}

    # 差异统计（+N/-N）— 纯展示，无差异对比按钮
    diff_stats_html = ""
    if diff:
        added = diff_summary["added"]
        deleted = diff_summary["deleted"]
        if added or deleted:
            # sep 不再写内联颜色——交给 message_card.py 的 .tool-diff-stats__sep
            # CSS 类按主题自适应（浅色用 --text-muted，深色用 #6e7681）。
            # 之前写死 rgba(255,255,255,0.3) 在浅色背景下几乎不可见。
            diff_stats_html = f"""
            <span class="tool-diff-stats" style="font-size: {scale_font_size(11)}px; {_tool_font_css()}">
                <span class="tool-diff-stats__add" style="color: #39d353; font-weight: 600;">+{added}</span>
                <span class="tool-diff-stats__sep">/</span>
                <span class="tool-diff-stats__del" style="color: #f85149; font-weight: 600;">-{deleted}</span>
            </span>"""

    # 生成参数预览（折叠时显示）
    # 优先使用插件 preview 闭包（自然语言预览），无匹配时 fallback 到 key=value 格式
    natural = _format_natural_preview(tool_name, tool_args)
    args_preview = natural if natural else _format_args_preview(tool_args)

    # 去重：自然语言预览开头如与工具名重复则省略
    if args_preview.startswith(cn_name):
        args_preview = args_preview[len(cn_name) :].lstrip()

    # 有 description（模型填的意图说明）时：描述进标题位替换工具名，
    # 右侧继续显示被它挤掉的事实信息（文件路径）。描述与路径挤在同一行
    # 会把两者都压扁，故分居两侧；路径缺了不知道这一步改的是哪个文件。
    desc_text = ""
    if isinstance(tool_args, dict):
        desc_text = str(tool_args.get("description") or "").strip()
    title_text = desc_text or cn_name
    # 标题位不挂 title：文案与可见文字同文，hover 只是把同一句话再弹一遍。
    # 标题可换行；空间不足时路径和差异统计作为一组排在它下方。
    path_arg = _tool_path_arg(tool_args)
    preview_text = args_preview
    preview_is_path = False
    if desc_text or (_native in _DIFF_LINK_TOOLS and path_arg):
        # 编辑卡直接显示路径，完整地址保留在点击载荷中。
        preview_text = _shorten_path(path_arg)
        preview_is_path = bool(path_arg)
    elif len(preview_text) > 80:
        # 无描述时保持原预览，只对超长串做首尾缩短（尾部通常是文件名）
        preview_text = _shorten_path(preview_text, 80)
    # 插件声明的点击目标（registry.metadata["preview_target"]）：点击标记打在
    # 右侧预览文字上——标题说的是「做了什么」，预览才是目标对象本身。
    preview_target = ""
    if _sub_reg and success is not False:
        from ..dependencies import tools_registry

        preview_target = tools_registry().preview_target(_native, tool_args, result) or ""
    if preview_target and not preview_text.strip():
        # 有意图描述、无文件路径时仍保留插件入口，避免把内部载荷当文案展示。
        preview_text = "查看详情"
    preview_span = ""
    # 只有编辑类工具（edit / multi_edit / write）的路径才带 tool_call_id：宿主据此
    # 反查该次调用的 diff 交给接管方渲染差异。其余工具带 call_id 只会让宿主白查一遍。
    # _native 在上面的 try 里赋值，异常时未定义 → 回退到原始工具名。
    _link_call_id = tool_call_id or "" if _native in _DIFF_LINK_TOOLS else ""
    if preview_text:
        # 右侧必须单行：路径换行会撑破 header 行高，和下一块工具卡叠在一起
        if preview_is_path:
            preview_inner = _render_path_link(preview_text, path_arg, _link_call_id)
        else:
            preview_inner = (
                _linkify_path(preview_text, path_arg, _link_call_id) or escape(preview_text)
            )
        if preview_target:
            preview_inner = (
                f'<span class="tool-path-link" data-preview-tool="{escape(_native)}" '
                f'data-preview-target="{escape(preview_target)}">{preview_inner}</span>'
            )
        preview_span = f'''<span class="tool-result-preview" style="color: var(--text-secondary); font-size: {scale_font_size(11)}px; text-align: left; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">
                {preview_inner}
            </span>'''

    title_html = escape(title_text)

    # 仅外壳使用块标识。展开正文时无需再次编码整份工具结果。
    block_key = "" if body_only else _tool_block_key(tool_name, tool_args, result, success)

    # ── 不可见工具块懒注入：内容一律不构造，body 只留空占位 ──
    # 两种形态都懒：
    #   折叠态（cm-collapsible，body 是 height:0 的隐藏层）→ 点击 summary 时注入；
    #   无折叠态（render_mode="expand"，body 本应常展开）→ 工具区整体折叠时
    #     用户同样看不到，展开工具区时批量注入（历史卡典型场景）。
    # 无 tool_call_id 的块无法反查源文本，不懒化（否则展开后永久空白）。
    metadata = (
        f'<span class="tool-result-meta">{preview_span}{diff_stats_html}</span>'
        if preview_span or diff_stats_html else ""
    )
    head_spans = f"""<span class="tool-result-icon">{icon_html}{badge_html}</span>
        <span class="tool-result-labels">
            <span class="tool-result-title">{title_html}</span>
            {metadata}
        </span>"""

    def _lazy_body_shell() -> str:
        """body 内容不构造的空占位骨架（折叠态 / 不可见态共用一份模板）。"""
        _keep_attr = ' data-keep-in-content="true"' if tool_name in _keep_in_content_tools() else ""
        if no_collapse:
            return f"""<div class="tool-block tool-block--no-collapse" data-block-key="{block_key}" data-lazy-body="1" data-tool-name="{escape(tool_name)}" data-tool-call-id="{escape(tool_call_id or "")}"{_keep_attr}{_succ_attr} style="margin: 4px 0; background: transparent; border-radius: 6px;">
    <div class="tool-block__header" style="cursor: default; padding: 4px 10px; color: {title_color}; font-size: {scale_font_size(13)}px; font-weight: 500; display: flex; align-items: center; gap: 6px; width: 100%; overflow: hidden; background: transparent; border: none; text-align: left; box-sizing: border-box; {_tool_font_css()}">
        {head_spans}
    </div>
    <div class="tool-block__body" style="padding: 0 8px 4px;"></div>
</div>"""
        return f"""<div class="cm-collapsible tool-block" data-block-key="{block_key}" data-expanded="false" data-lazy-body="1" data-tool-name="{escape(tool_name)}" data-tool-call-id="{escape(tool_call_id or "")}"{_keep_attr}{_succ_attr} style="margin: 4px 0; background: transparent; border-radius: 6px;">
    <button type="button" class="cm-collapsible__summary tool-block__summary" aria-expanded="false" style="cursor: pointer; padding: 4px 10px; color: {title_color}; font-size: {scale_font_size(13)}px; font-weight: 500; display: flex; align-items: center; gap: 6px; width: 100%; overflow: hidden; background: transparent; border: none; text-align: left; box-sizing: border-box; {_tool_font_css()}">
        {head_spans}
        <span class="cm-collapsible__chevron" aria-hidden="true" style="flex: 0 0 auto; margin-left: auto;"></span>
    </button>
    <div class="cm-collapsible__body" style="height:0;opacity:0;overflow:hidden;"></div>
</div>"""

    if not body_only and tool_call_id and (collapsed and not no_collapse or lazy_body and no_collapse):
        return _lazy_body_shell()

    # ── inline diff 预览区（编辑类工具：全部由插件 render 闭包渲染） ──
    # 主程序不做任何 diff 渲染兜底：工具有 diff 时插件闭包负责输出（如 edit/
    # multi_edit/write 注册的 _render_edit_diff_body），闭包返回 None/异常时
    # 回退通用文本/表格渲染。diff 行数统计仅用于折叠阈值判断。
    diff_html = ""
    diff_line_count = 0
    if diff:
        try:
            from ..dependencies import tools_registry
            from ..dependencies import tools_results

            diff_render_fn = tools_registry().get_render(tool_name)
            if diff_render_fn is not None:
                body = diff_render_fn(tools_results.ToolResult(True, content=result or "", diff=diff), tool_name, tool_args, success)
                if body:
                    diff_html = body
        except Exception as e:
            logger.warning(f"[render] 工具 {tool_name} diff 渲染闭包异常: {e}")
            diff_html = ""
        if diff_html:
            diff_line_count = diff_summary["added"] + diff_summary["deleted"]

    # ── ECharts 图表区 ──
    echarts_html = ""
    if echarts:
        try:
            # 工具自定义渲染闭包优先（注册时声明 render 的工具）
            from ..dependencies import tools_registry
            from ..dependencies import tools_results

            render_fn = tools_registry().get_render(tool_name)
            if render_fn is not None:
                body = render_fn(tools_results.ToolResult(True, content=result or "", echarts=echarts), tool_name, tool_args, success)
                if body:
                    echarts_html = body
            if not echarts_html:
                import base64 as _b64

                b64_json = _b64.b64encode(echarts.encode("utf-8")).decode("ascii")
                chart_id = "echart-tool-" + hashlib.sha1(echarts.encode("utf-8")).hexdigest()[:12]
                echarts_html = f'''
                <div id="{chart_id}" class="echarts-container" data-echarts-json="{b64_json}" style="width: 100%; height: 400px; margin: 12px 0; border-radius: 10px; overflow: hidden;"></div>'''
        except Exception as e:
            logger.warning(f"[render] 工具 {tool_name} echarts 渲染闭包异常，回退默认图表: {e}")

    # ── 文本输出：所有成功且有结果文本的工具均渲染（闭包路由 / 通用 pre） ──
    # 不再有工具名白名单：任何工具的结果渲染都优先走插件 render 闭包，
    # 未注册闭包则回退通用 <pre>；子智能体任务保持表格渲染。
    raw_output_html = ""
    if result and success is not False and not is_sub_agent_task and not (diff_html or echarts):
        raw_output_html = _render_text_output(
            result, tool_name, tool_args, defer_plain=bool(tool_call_id and not no_collapse and not body_only)
        )
        if raw_output_html is None:
            return _lazy_body_shell()

    # 有 echarts / 截图 / 文本输出 / diff 时：跳过参数表格，直接显示内容
    # 注意：调用方传入的 collapsed 代表模式偏好（简洁模式=True，非简洁=False）。
    # 内容类型逻辑仅在非简洁模式下生效；简洁模式下保持 collapsed=True 全部折叠。
    DIFF_AUTO_COLLAPSE_LINES = 10
    if no_collapse:
        # 禁用折叠框：无论简洁模式偏好，内容始终展开
        collapsed = False
    if echarts:
        if not collapsed:  # 非简洁模式下图表默认展开
            collapsed = False
    elif diff and (diff_html or diff_line_count > 0):
        # 编辑类工具：diff 优先于文本输出（diff 是核心结果）。
        # 闭包成功（diff_html 非空）或主程序兜底（diff_line_count > 0）都走此分支
        if not collapsed:  # 非简洁模式下按行数自动判断
            collapsed = diff_line_count > DIFF_AUTO_COLLAPSE_LINES
    elif raw_output_html:
        # 文本输出始终折叠（内容通常很长），简洁/非简洁均保持
        collapsed = True

    # ── 折叠态 body 一律懒构造（任何模式，不限简洁/历史） ──
    # 折叠只是 .cm-collapsible__body{height:0} 的视觉隐藏：节点照样进 DOM，
    # 且每次整页重排都要重算这批内容。工具块 body 是 DOM 大头（pygments
    # 膨胀 12.7 倍，实测一条含 6 个工具块的回复 12k 节点、8k span，展开
    # 动画掉到 30fps、峰值 66ms）。折叠块的内容改为展开时经 tool_body 通道
    # 反查 markdown 重渲染注入（与历史/简洁模式同一条通道），点击即构造。
    # 无 tool_call_id 的块无法反查源文本，保持构造（否则展开永久空白）。
    if tool_call_id and collapsed and not no_collapse and not body_only:
        return _lazy_body_shell()

    # ── body 内容组装（collapsed 已定，懒构造已在上面返回） ──
    if echarts:
        expanded_content = f"""
        <div class="tool-expanded-content">
            {_render_tool_body_heading("图表结果")}
            {echarts_html}
            {diff_html}
        </div>"""
    elif diff and (diff_html or diff_line_count > 0):
        expanded_content = f"""
        <div class="tool-expanded-content">
            {_render_tool_body_heading("文件变更")}
            {echarts_html}
            {diff_html}
        </div>"""
    elif raw_output_html:
        expanded_content = f"""
        <div class="tool-expanded-content">
            {_render_tool_body_heading("执行结果", f"{len(result)} 字符" if result else "")}
            {raw_output_html}
        </div>"""
    else:
        # 无特殊渲染时：显示参数表格
        # collapsed 保持调用方传入值（简洁模式=True折叠，非简洁=False展开）
        unified_table_html = _format_unified_table(tool_args, result, is_sub_agent_task, success)
        expanded_content = f"""
        <div class="tool-expanded-content">
            {echarts_html}
            {unified_table_html}
            {diff_html}
        </div>"""

    expanded_attr = "false" if collapsed else "true"
    body_style = "" if collapsed else ' style="height:auto; opacity:1;"'

    # 只取 body 内容（懒注入通道用）：不含外层块与 header
    if body_only:
        return expanded_content

    if no_collapse:
        # 禁用折叠框渲染：无 cm-collapsible 交互，标题栏 + body 直接展示
        _keep_attr = ' data-keep-in-content="true"' if tool_name in _keep_in_content_tools() else ""
        return f"""<div class="tool-block tool-block--no-collapse" data-tool-name="{escape(tool_name)}" data-tool-call-id="{escape(tool_call_id or "")}"{_keep_attr}{_succ_attr} style="margin: 4px 0; background: transparent; border-radius: 6px;">
    <div class="tool-block__header" style="cursor: default; padding: 4px 10px; color: {title_color}; font-size: {scale_font_size(13)}px; font-weight: 500; display: flex; align-items: center; gap: 6px; width: 100%; overflow: hidden; background: transparent; border: none; text-align: left; box-sizing: border-box; {_tool_font_css()}">
        {head_spans}
    </div>
    <div class="tool-block__body" style="padding: 0 8px 4px;">
        {expanded_content}
    </div>
</div>"""

    _keep_attr = ' data-keep-in-content="true"' if tool_name in _keep_in_content_tools() else ""
    return f"""<div class="cm-collapsible tool-block" data-block-key="{block_key}" data-expanded="{expanded_attr}" data-tool-name="{escape(tool_name)}" data-tool-call-id="{escape(tool_call_id or "")}"{_keep_attr}{_succ_attr} style="margin: 4px 0; background: transparent; border-radius: 6px;">
    <button type="button" class="cm-collapsible__summary tool-block__summary" aria-expanded="{expanded_attr}" style="cursor: pointer; padding: 4px 10px; color: {title_color}; font-size: {scale_font_size(13)}px; font-weight: 500; display: flex; align-items: center; gap: 6px; width: 100%; overflow: hidden; background: transparent; border: none; text-align: left; box-sizing: border-box; {_tool_font_css()}">
        {head_spans}
        <span class="cm-collapsible__chevron" aria-hidden="true" style="flex: 0 0 auto; margin-left: auto;"></span>
    </button>
    <div class="cm-collapsible__body"{body_style}>
        {expanded_content}
    </div>
</div>"""




def invalidate_render_caches():
    """清除 render_helpers 模块级缓存（qrc icon 存在性 + diff formatter + lexer）。

    在新建/切换会话或主题切换时调用，避免缓存的 qrc 查询结果、diff formatter
    实例和 pygments lexer 实例累积。每个缓存内部已有 max 防御上限，本函数
    用于主动一次性释放。
    """
    _QRC_ICON_EXISTS_CACHE.clear()
    _DIFF_FORMATTER_CACHE.clear()
    _DIFF_LEXER_CACHE.clear()
    _highlight_code_line_cached.cache_clear()
