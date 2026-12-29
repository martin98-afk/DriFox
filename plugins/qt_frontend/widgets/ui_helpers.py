# -*- coding: utf-8 -*-
"""
UI 辅助模块 - 从 main_widget.py 提取的 UI 辅助方法

职责划分：
1. 样式常量：窗口、滚动条、按钮等样式定义
2. 卡片管理：卡片的创建、删除、回收逻辑
3. 消息处理：消息格式化、导出、过滤
4. Diff 辅助：生成文件对比 HTML

使用注意：
- 这些方法独立于主类，可以安全使用
- 部分函数依赖 MessageCard，需确保已导入
- 循环导入通过延迟导入解决
"""

import copy
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable, List, Optional, Tuple

from loguru import logger
from PyQt5.QtCore import QEvent, QRect, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import QFontMetrics, QPainter, QPixmap
from PyQt5.QtWidgets import QApplication, QHBoxLayout, QLabel, QLineEdit, QSizePolicy, QWidget

from ..utils.color_parse import parse_color as _parse_color_shared
from ..utils.design_tokens import Animations, Colors, font_size_css
from ..utils.motion import retarget
from ..utils.appearance import get_icon
from . import MessageCard
from .elided_label import _ElidedLabel

if TYPE_CHECKING:
    from .question_edge_navigator import QuestionBatchIndex

__all__ = [
    # 代码保存辅助
    "LANG_EXT_MAP",
    "get_language_extension",
    "extract_code_suggested_filename",
    "get_default_save_filename",
    "export_messages_to_markdown",
    # 样式常量
    "WINDOW_STYLE",
    "CHAT_SCROLL_STYLE",
    "TITLE_STYLE",  # noqa: F822 —— PEP 562 惰性属性，由模块级 __getattr__ 提供
    "TitleEditWidget",
    "MODEL_BTN_STYLE",  # noqa: F822
    "MODEL_BTN_TEXT_STYLE",  # noqa: F822
    # UI 辅助函数
    "setup_background_label",
    "is_widget_alive",
    "sanitize_user_message_for_display",
    "get_default_timestamp",
    "filter_alive_cards",
    "cleanup_stale_card_cache",
    # 卡片管理辅助
    "normalize_lines",
    "truncate_text",
    "collect_tool_call_ids",
    "format_file_list",
    # 动作颜色辅助
    "ACTION_COLORS",
    "DEFAULT_ACTION_COLOR",
    "get_action_color",
    # Diff 辅助
    "read_backup_files",
    "generate_diff_html",
    "generate_multi_file_diff_html",
    # Node Preview 辅助
    "build_node_preview_data",
    # 卡片删除辅助
    "find_widgets_to_remove_for_round",
    "find_widgets_to_remove_from_round",
    "deduplicate_operations",
    "find_last_assistant_card",
    "count_user_cards_in_layout",
    "collect_message_cards_from_layout",
    "collect_user_card_widgets",
    "create_session_from_record",
    "collect_operations_for_round",
    "get_round_message_indices",
    "create_new_session_state",
    "is_session_empty",
    "truncate_messages_at_round",
    "get_session_compaction_info",
]

# 延迟导入 content_to_text（避免循环导入）
_content_to_text_getter: Optional[Callable] = None


def _get_content_to_text() -> Callable:
    """延迟获取 content_to_text 函数"""
    global _content_to_text_getter
    if _content_to_text_getter is None:
        from ..dependencies import engine_messages

        _content_to_text_getter = engine_messages.content_to_text
    return _content_to_text_getter


# ========== 性能优化：预编译正则表达式 ==========
_CLASS_PATTERN = re.compile(r"class\s+(\w+)")
_FUNC_PATTERN = re.compile(r"def\s+(\w+)|function\s+(\w+)")


# ==================== 代码保存辅助 ====================

LANG_EXT_MAP = {
    "python": ".py",
    "py": ".py",
    "javascript": ".js",
    "js": ".js",
    "typescript": ".ts",
    "ts": ".ts",
    "html": ".html",
    "htm": ".html",
    "css": ".css",
    "scss": ".scss",
    "sass": ".sass",
    "less": ".less",
    "json": ".json",
    "yaml": ".yaml",
    "yml": ".yaml",
    "xml": ".xml",
    "markdown": ".md",
    "md": ".md",
    "shell": ".sh",
    "bash": ".sh",
    "sh": ".sh",
    "sql": ".sql",
    "go": ".go",
    "java": ".java",
    "c": ".c",
    "cpp": ".cpp",
    "c++": ".cpp",
    "csharp": ".cs",
    "cs": ".cs",
    "rust": ".rs",
    "ruby": ".rb",
    "php": ".php",
    "swift": ".swift",
    "kotlin": ".kt",
    "scala": ".scala",
    "r": ".r",
    "lua": ".lua",
    "perl": ".pl",
    "powershell": ".ps1",
    "dockerfile": "Dockerfile",
    "makefile": "Makefile",
    "toml": ".toml",
    "ini": ".ini",
    "cfg": ".cfg",
    "conf": ".conf",
    "txt": ".txt",
    "csv": ".csv",
    "vue": ".vue",
    "jsx": ".jsx",
    "tsx": ".tsx",
    "graphql": ".graphql",
    "proto": ".proto",
    "docker": "Dockerfile",
}


def get_language_extension(lang: str) -> str:
    """获取语言对应的文件扩展名"""
    return LANG_EXT_MAP.get(lang.lower() if lang else "", ".txt")


def extract_code_suggested_filename(code: str, ext: str) -> str:
    """从代码中提取建议的文件名"""
    class_match = _CLASS_PATTERN.search(code)
    func_match = _FUNC_PATTERN.search(code)
    if class_match:
        return class_match.group(1) + ext
    elif func_match:
        return (func_match.group(1) or func_match.group(2)) + ext
    return "code" + ext


def get_default_save_filename(lang: str, code: str) -> str:
    """
    获取默认保存文件名

    Args:
        lang: 语言名称
        code: 代码内容

    Returns:
        默认文件名
    """
    lang_lower = lang.lower() if lang else ""
    ext = get_language_extension(lang)

    # 特殊文件名
    if lang_lower in ("dockerfile", "makefile"):
        return lang_lower

    return extract_code_suggested_filename(code, ext)


def export_messages_to_markdown(messages: list, timestamp: str = None) -> str:
    """
    将消息列表导出为 Markdown 格式

    Args:
        messages: 消息列表
        timestamp: 时间戳，默认为当前时间

    Returns:
        Markdown 格式的对话内容
    """
    from datetime import datetime

    from ..dependencies import engine_messages

    if timestamp is None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    lines = ["# 对话记录\n\n", f"导出时间: {timestamp}\n\n"]

    for msg in messages:
        role = msg.get("role")

        if role == "user":
            content = engine_messages.content_to_text(msg.get("content", ""))
            lines.append(f"## 用户\n\n{content}\n\n")
        elif role == "assistant":
            content = engine_messages.content_to_text(msg.get("content", ""))
            if content:
                lines.append(f"## 助手\n\n{content}\n\n")
        elif role == "tool":
            # 工具调用信息
            tool_name = msg.get("name", "unknown")
            tool_call_id = msg.get("tool_call_id", "")
            arguments = msg.get("arguments", {})
            content = msg.get("content", "")
            success = msg.get("success", True)

            lines.append(f"## 工具调用: {tool_name}\n\n")
            if tool_call_id:
                lines.append(f"**Call ID**: `{tool_call_id}`\n\n")
            if arguments:
                lines.append(f"**参数**:\n```json\n{arguments}\n```\n\n")
            if content:
                lines.append(f"**结果** ({'成功' if success else '失败'}):\n```\n{content}\n```\n\n")
            lines.append("---\n\n")

    return "".join(lines)


# ==================== 样式常量 ====================

WINDOW_STYLE = """
    OpenAIChatToolWindow {
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 rgba(10, 14, 22, 255),
            stop:1 rgba(15, 20, 30, 255));
    }
"""

CHAT_SCROLL_STYLE = """
    SingleDirectionScrollArea {
        background-color: transparent;
        border: none;
        border-radius: 18px;
    }
"""


def _get_title_style():
    """获取标题样式（响应主题）"""
    Colors.refresh()
    return f"""
        QLabel {{
            color: {Colors.TEXT_PRIMARY};
            {font_size_css(15)}
            font-weight: bold;
            padding: 6px 4px;
            border-radius: 10px;
            background-color: transparent;
        }}
        QLabel:hover {{
            background-color: {Colors.HOVER_BG};
        }}
    """


def _get_model_btn_style():
    """获取模型按钮样式（响应主题）"""
    Colors.refresh()
    return f"""
        QWidget {{
            background-color: transparent;
            border: none;
            border-radius: 8px;
            padding: 0px;
        }}
        QWidget:hover {{
            background-color: {Colors.HOVER_BG_STRONG};
        }}
    """


def _get_model_btn_text_style():
    """获取模型按钮文字样式（响应主题）"""
    Colors.refresh()
    return f"color: {Colors.TEXT_PRIMARY}; {font_size_css(13)} font-weight: bold; background: transparent;"


# 兼容旧引用（PEP 562 模块级惰性属性）：模块导入不再触发主题解析链
# （Colors.refresh → config.load → secret_store.unwrap_secrets，暖启动 -213ms）。
# 首次属性访问时经原 _get_* 函数构建并缓存进模块 globals，返回值与原实现
# 逐字节一致（同一函数、同一三级链语义），from import 与属性访问两种用法
# 均兼容；主题切换刷新路径不受影响（消费方持有的仍是 import/首访时固值，
# 与原实现固值语义相同）。
def __getattr__(name: str):
    if name == "TITLE_STYLE":
        value = _get_title_style()
    elif name == "MODEL_BTN_STYLE":
        value = _get_model_btn_style()
    elif name == "MODEL_BTN_TEXT_STYLE":
        value = _get_model_btn_text_style()
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


# ==================== 预编译正则 ====================

# 用户消息清理正则
_USER_MESSAGE_PATTERN = re.compile(
    r"^\[Task Stage:.*?\]\n\[Current Goal:.*?\]\n\[Verification:.*?\]\n\n",
    re.DOTALL,
)


# ==================== UI 辅助函数 ====================


def setup_background_label(viewport: QLabel, parent: Optional[object] = None) -> QLabel:
    """
    创建背景图片标签

    Args:
        viewport: 父控件的 viewport
        parent: 父对象

    Returns:
        配置好的背景标签
    """
    from PyQt5.QtWidgets import QGraphicsOpacityEffect

    bg_label = QLabel(viewport)
    bg_label.setPixmap(QPixmap(":/icons/fox_bg.png"))
    bg_label.setScaledContents(True)

    opacity_effect = QGraphicsOpacityEffect(bg_label)
    opacity_effect.setOpacity(0.1)
    bg_label.setGraphicsEffect(opacity_effect)
    bg_label.lower()
    bg_label.setAttribute(Qt.WA_TransparentForMouseEvents)
    bg_label.resize(viewport.size())
    bg_label.show()

    return bg_label


def is_widget_alive(widget: Optional[object]) -> bool:
    """检查 widget 是否仍然存活"""
    if widget is None:
        return False
    try:
        import sip

        return not sip.isdeleted(widget)
    except Exception:
        return True


def sanitize_user_message_for_display(content: str) -> str:
    """
    清理用户消息用于显示

    移除消息开头的任务阶段标记。
    """
    if not isinstance(content, str):
        return content
    return _USER_MESSAGE_PATTERN.sub("", content, count=1)


def get_default_timestamp() -> str:
    """获取默认时间戳"""
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def filter_alive_cards(cards: List[Any]) -> Tuple[List[Any], bool]:
    """
    过滤存活的卡片

    Returns:
        (存活的卡片列表, 是否有卡片被移除)
    """
    alive = [c for c in cards if is_widget_alive(c)]
    removed = len(alive) != len(cards)
    return alive, removed


# ==================== 卡片管理辅助 ====================


def cleanup_stale_card_cache(session_card_cache: dict, all_session_ids: set, max_size: int = 10) -> None:
    """
    清理过期的卡片缓存

    Args:
        session_card_cache: 会话卡片缓存字典
        all_session_ids: 所有有效的会话 ID 集合
        max_size: 最大缓存数量
    """
    # 移除不存在的会话缓存，并清理卡片对象
    stale_ids = set(session_card_cache.keys()) - all_session_ids
    for sid in stale_ids:
        cache_entry = session_card_cache.pop(sid, None)
        # 清理缓存中的卡片对象
        if cache_entry and isinstance(cache_entry, dict):
            cards = cache_entry.get("cards", [])
            for card in cards:
                if hasattr(card, "cleanup"):
                    try:
                        card.cleanup()
                    except Exception:
                        pass
                if hasattr(card, "deleteLater"):
                    try:
                        card.deleteLater()
                    except Exception:
                        pass

    # 如果缓存过大，移除最旧的缓存
    if len(session_card_cache) <= max_size:
        return

    current_ids = all_session_ids & set(session_card_cache.keys())
    for sid in list(session_card_cache.keys()):
        if sid not in current_ids:
            cache_entry = session_card_cache.pop(sid, None)
            # 清理缓存中的卡片对象
            if cache_entry and isinstance(cache_entry, dict):
                cards = cache_entry.get("cards", [])
                for card in cards:
                    if hasattr(card, "cleanup"):
                        try:
                            card.cleanup()
                        except Exception:
                            pass
                    if hasattr(card, "deleteLater"):
                        try:
                            card.deleteLater()
                        except Exception:
                            pass
            if len(session_card_cache) <= max_size:
                break


# ==================== Diff 辅助 ====================


def normalize_lines(content: str) -> list:
    """
    规范化文本行，确保每行都有换行符

    Args:
        content: 原始文本内容

    Returns:
        行列表
    """
    lines = content.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    return lines


def truncate_text(text: str, max_length: int = 300) -> str:
    """
    截断过长的文本

    Args:
        text: 原始文本
        max_length: 最大长度

    Returns:
        截断后的文本
    """
    if len(text) <= max_length:
        return text
    return text[:max_length] + "..."


_BULK_JSON_ITEMS = 256


class RestoredHistoryBatches(list):
    """批次只读引用已恢复的会话消息，随布局保留，建卡时才交付私有副本。"""

    __slots__ = ("bulk_json_batches", "_copy_json")

    def __init__(self, batches):
        super().__init__(batches)
        self.bulk_json_batches = {}

    def prepare_tool_copies(self, indices):
        for idx in indices:
            batch = self[idx]
            for msg in batch:
                args = msg.get("arguments")
                if type(args) not in (dict, list):
                    continue
                values = args.values() if type(args) is dict else args
                if len(args) < _BULK_JSON_ITEMS and not any(type(v) in (dict, list) for v in values):
                    continue
                if _is_bulk_json_tree(batch):
                    self.bulk_json_batches[idx] = batch
                break
        if self.bulk_json_batches:
            # 仅含大参数的后台恢复任务加载复制器，首次建卡时不在 GUI 线程导入扩展。
            from msgspec import to_builtins

            self._copy_json = to_builtins

    def copy_for_card(self, batch, index, prepared, session):
        if (
            self.bulk_json_batches.get(index) is batch
            and prepared is not None
            and prepared.batches is self
            and prepared.matches(session)
        ):
            # JSON 原生容器在 C 层重建；字符串仍共享，插件可独立修改任意嵌套列表。
            return self._copy_json(batch)
        return copy.deepcopy(batch)


def _is_bulk_json_tree(root):
    """后台识别大 JSON 树。自定义类型、循环和共享容器沿用 deepcopy 的对象语义。"""
    pending = [root]
    seen = set()
    bulk = False
    while pending:
        container = pending.pop()
        identity = id(container)
        if identity in seen:
            return False
        seen.add(identity)
        bulk = bulk or len(container) >= _BULK_JSON_ITEMS
        if type(container) is dict:
            if any(type(key) is not str for key in container):
                return False
            children = container.values()
        else:
            children = container
        for child in children:
            kind = type(child)
            if kind is dict or kind is list:
                pending.append(child)
            elif child is not None and kind not in (str, int, float, bool):
                return False
    return bulk


@dataclass(slots=True)
class PreparedHistory:
    session: Any
    version: int
    message_count: int
    batches: list
    previews: list
    batch_index: "QuestionBatchIndex"

    def matches(self, session):
        return (
            session is self.session
            and session._messages_version == self.version
            and len(session.messages) == self.message_count
        )


def is_short_cached_history(record):
    """冷记录、长会话和需要计算大段书签摘要的旧记录交给后台准备。"""
    messages = record.get("messages") if record else None
    if not messages or len(messages) >= 200:
        return False
    # 无轮次 ID 的提问用全文生成书签键。只读字符串长度，避免在点击回调里编码或拼接正文。
    remaining = 256 * 1024
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        turn_id = message.get("_turn_id")
        if isinstance(turn_id, str) and turn_id:
            continue
        content = message.get("content")
        if isinstance(content, str):
            remaining -= len(content)
            if remaining < 0:
                return False
    return True


def prepare_history_display(session, *, consolidated=False, scan_tool_args=True):
    """从同一规范快照构建历史回复批次和提问预览。"""
    from ..dependencies import engine_messages
    from .question_edge_navigator import QuestionBatchIndex, question_previews

    # 刚从记录恢复的会话由 ChatSession.from_dict 完成规范化，此时尚未发布给窗口。
    messages = session.messages if consolidated else engine_messages.consolidate_messages(session.messages, owner=session)
    batches = engine_messages.group_messages_for_display(
        messages,
        consolidated=True,
        compaction_cache=getattr(session, "compaction_cache", None),
    )
    if consolidated:
        batches = RestoredHistoryBatches(batches)
    # 同步切换不遍历所有工具参数。未预检的批次仍在真正建卡时独立深拷贝。
    if scan_tool_args and isinstance(batches, RestoredHistoryBatches):
        batches.prepare_tool_copies(i for i, batch in enumerate(batches) if batch[0]["role"] != "user")
    legacy_keys: dict[int, str | None] = {}
    previews = question_previews(messages, legacy_keys=legacy_keys)
    index = QuestionBatchIndex(batches, legacy_keys=legacy_keys)
    return PreparedHistory(session, session._messages_version, len(session.messages), batches, previews, index)


def collect_tool_call_ids(messages: list, start_idx: int, end_idx: int) -> list:
    """
    收集指定范围内的 tool_call_id

    Args:
        messages: 消息列表
        start_idx: 起始索引
        end_idx: 结束索引

    Returns:
        tool_call_id 列表
    """
    call_ids = []
    seen = set()

    def add(tid):
        if not tid:
            return
        # 同一调用通常同时出现在请求和结果里。保留首次出现顺序，兼容旧记录中的非字符串 ID。
        try:
            if tid in seen:
                return
            seen.add(tid)
        except TypeError:
            if tid in call_ids:
                return
        call_ids.append(tid)

    for i in range(start_idx, min(end_idx, len(messages))):
        msg = messages[i]
        role = msg.get("role")
        if role == "assistant":
            for tc in msg.get("tool_calls", ()):
                if isinstance(tc, dict):
                    add(tc.get("id"))
        elif role == "tool":
            add(msg.get("tool_call_id"))
    return call_ids


def format_file_list(files: list, max_count: int = 5) -> str:
    """
    格式化文件列表用于显示

    Args:
        files: 文件列表
        max_count: 最大显示数量

    Returns:
        格式化后的字符串
    """
    if not files:
        return ""
    display = files[:max_count]
    result = "\n".join(f"  - {f}" for f in display)
    if len(files) > max_count:
        result += f"\n  ... 还有 {len(files) - max_count} 个文件"
    return result


# ==================== 动作颜色辅助 ====================

ACTION_COLORS = {
    "jump": "#FFA500",
    "create": "#9370DB",
    "generate": "#32CD32",
    "ask": "#FF6347",
    "view": "#4169E1",
}
DEFAULT_ACTION_COLOR = "#888888"


def get_action_color(action: str) -> str:
    """获取动作对应的颜色"""
    return ACTION_COLORS.get(action.lower(), DEFAULT_ACTION_COLOR)


# ==================== Diff 辅助 ====================


def read_backup_files(backup_path: str) -> tuple:
    """
    读取编辑前后的备份文件

    Args:
        backup_path: 编辑前备份文件路径

    Returns:
        (old_content, new_content, backup_file) 或抛出异常
    """
    from pathlib import Path

    from ..dependencies import file_operation_recorder as versions

    backup_file = Path(backup_path)
    old_content, new_content = (
        (versions.read_snapshot(backup_file, after) or b"").decode("utf-8", "replace")
        for after in (False, True)
    )
    return old_content, new_content, backup_file


def generate_diff_html(
    old_content: str, new_content: str, backup_file, *, file_path=None, light: bool | None = None
) -> str:
    """
    生成 diff HTML 报告

    Args:
        old_content: 原始内容
        new_content: 新内容
        backup_file: 文件路径对象

    Returns:
        HTML 报告字符串
    """
    import difflib

    from ..utils.diff_html import DiffHtmlGenerator

    old_lines = normalize_lines(old_content)
    new_lines = normalize_lines(new_content)

    path = str(file_path or backup_file.name)
    diff = difflib.unified_diff(
        old_lines, new_lines, fromfile=path, tofile=path, lineterm="\n", n=10
    )

    diff_output = "".join(diff)
    return DiffHtmlGenerator.generate_html_report(diff_output, "", light=light)


def generate_multi_file_diff_html(
    operations: list, *, working_tree: bool = False, fallback_to_disk: bool = False, light: bool | None = None
) -> str:
    """
    为多个文件生成合并的 diff HTML 报告；working_tree 使用当前磁盘内容作为新版

    Args:
        operations: 文件操作列表，每个元素包含 backup_path

    Returns:
        HTML 报告字符串
    """
    import difflib

    from pathlib import Path

    from ..utils.diff_html import DiffHtmlGenerator
    from ..dependencies import file_operation_recorder as versions
    from .diff_snapshot import SnapshotPair, SnapshotReport, snapshot_digest

    # 同一文件多次修改时，用首次编辑前与末次编辑后的快照保留回合净差异。
    snapshots = {}
    for op in operations:
        if backup := op.get("backup_path"):
            before = Path(backup)
            path = str(op.get("file_path") or before.name)
            snapshots.setdefault(path, []).append(before)

    diff_parts = []
    pairs = {}
    for path, history in snapshots.items():
        before, last = history[0], history[-1]
        try:
            original = versions.read_snapshot(before, target=path) or b""
            old = original.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
            after = last if last.suffix == ".dfx" else last.with_suffix(".after.bak")
            missing = last.suffix != ".dfx" and not after.exists() and not last.with_suffix(".deleted").exists()
            disk = working_tree or (fallback_to_disk and missing)
            destination = path
            try:
                current = Path(path).read_bytes() if disk else versions.read_snapshot(last, True, path)
                if current is None:
                    current, destination = b"", "/dev/null"
                new = current.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
                if (
                    not disk
                    and Path(path).is_absolute()
                    and (original or not versions.backup_info(before)[1])
                    and current
                    and "\0" not in old
                    and "\0" not in new
                    and "\ufffd" not in old
                    and "\ufffd" not in new
                    and versions.continuous_history(path, history)
                ):
                    pairs[path] = SnapshotPair(before, after, snapshot_digest(original), snapshot_digest(current))
            except FileNotFoundError:
                if not working_tree:
                    raise
                new, destination = "", "/dev/null"
        except (OSError, ValueError) as exc:
            logger.warning(f"[DiffViewer] 无法读取 {path} 的回合快照: {exc}")
            continue
        diff = difflib.unified_diff(normalize_lines(old), normalize_lines(new), fromfile=path, tofile=destination, n=10)
        diff_parts.extend(diff)

    combined_diff = "".join(diff_parts)
    html = DiffHtmlGenerator.generate_html_report(combined_diff, "", light=light)
    return SnapshotReport(html, pairs) if pairs else html


# ==================== Node Preview 辅助 ====================


def build_node_preview_data(messages: list, content_getter: Optional[Callable] = None, max_len: int = 30) -> list:
    """
    从消息列表构建 node preview 数据

    Args:
        messages: 消息列表
        content_getter: 获取消息内容的函数，默认为 content_to_text
        max_len: 最大内容长度

    Returns:
        [(content, timestamp), ...] 列表
    """
    if content_getter is None:
        content_getter = _get_content_to_text()

    from ..dependencies import engine_messages

    node_data = []
    current_user_msg = None
    # 与提问刻度一样，每次刷新只解析一次服务，下一次刷新仍跟随插件换代。
    is_hook = engine_messages.is_hook_message

    for msg in messages:
        if msg.get("role") == "user":
            # 跳过 hook 合成消息（如 Stop block 续命注入的 user 消息）与流式
            # hook 注入的团队邮件，不在时间线显示为节点。与
            # group_messages_for_display 的 _is_hook_message 过滤保持一致，
            # 避免节点数与批次映射错位；非流式普通任务邮件仍生成节点。
            if is_hook(msg):
                continue
            content = content_getter(msg.get("content", ""))[:max_len]
            current_user_msg = content
        elif msg.get("role") == "assistant" and current_user_msg:
            timestamp = msg.get("timestamp", "")
            timestamp_short = timestamp[-5:] if timestamp else ""
            node_data.append((current_user_msg, timestamp_short))
            current_user_msg = None

    # 处理最后未配对的 user message
    if current_user_msg:
        node_data.append((current_user_msg, ""))

    return node_data


# ==================== 卡片删除辅助 ====================


def find_widgets_to_remove_for_round(
    chat_layout,
    round_index: int,
    user_card_count: int,
) -> list:
    """
    找出指定 round 需要删除的消息卡片

    Args:
        chat_layout: 聊天布局
        round_index: 目标 round 索引
        user_card_count: 用户消息卡片总数

    Returns:
        需要删除的卡片列表
    """
    if round_index >= user_card_count:
        return []

    widgets_to_remove = []
    user_card_idx = 0
    removing = False

    for i in range(chat_layout.count()):
        item = chat_layout.itemAt(i)
        if not item or not item.widget():
            continue
        widget = item.widget()

        if not hasattr(widget, "role"):
            continue
        if getattr(widget, "_is_welcome", False):
            continue
        if widget.role not in ("user", "assistant"):
            continue

        if widget.role == "user":
            if user_card_idx == round_index:
                widgets_to_remove.append(widget)
                removing = True
            else:
                removing = False
            user_card_idx += 1
        elif widget.role == "assistant" and removing:
            widgets_to_remove.append(widget)

    return widgets_to_remove


def find_widgets_to_remove_from_round(
    chat_layout,
    round_index: int,
    cards_to_remove_hint: int = 0,
) -> list:
    """
    找出从指定 round 到末尾的所有消息卡片（用于撤销操作）

    Args:
        chat_layout: 聊天布局
        round_index: 起始 round 索引
        cards_to_remove_hint: 预期删除的卡片数量（来自 session 数据）

    Returns:
        需要删除的卡片列表
    """
    from loguru import logger

    widgets_to_remove = []
    user_card_idx = 0
    removing = False

    for i in range(chat_layout.count()):
        item = chat_layout.itemAt(i)
        if not item or not item.widget():
            continue
        widget = item.widget()

        if not hasattr(widget, "role"):
            continue
        if getattr(widget, "_is_welcome", False):
            continue
        if widget.role not in ("user", "assistant"):
            continue

        if widget.role == "user":
            if user_card_idx >= round_index:
                widgets_to_remove.append(widget)
                removing = True
            user_card_idx += 1
        elif widget.role == "assistant" and removing:
            widgets_to_remove.append(widget)

    # 关键修复：检查删除数量是否与预期相符
    if cards_to_remove_hint > 0 and len(widgets_to_remove) < cards_to_remove_hint:
        logger.warning(
            f"[UNDO] Partial card removal: found {len(widgets_to_remove)} cards, "
            f"expected {cards_to_remove_hint}. round_index={round_index}. "
            f"This may indicate some cards are not in current layout (lazy loaded)."
        )

    return widgets_to_remove


def deduplicate_operations(operations: list) -> list:
    """
    对文件操作列表去重

    Args:
        operations: 文件操作列表

    Returns:
        去重后的列表
    """
    seen = set()
    unique_ops = []
    for op in operations:
        key = (op.get("id"), op.get("file_path"), op.get("call_id"))
        if key not in seen:
            seen.add(key)
            unique_ops.append(op)
    return unique_ops


def find_last_assistant_card(chat_layout) -> Any:
    """
    找到布局中最后一个 assistant 卡片

    Args:
        chat_layout: 聊天布局

    Returns:
        最后一个 assistant 卡片，或 None
    """
    # 延迟导入避免循环依赖

    for i in range(chat_layout.count() - 1, -1, -1):
        item = chat_layout.itemAt(i)
        if not item or not item.widget():
            continue
        widget = item.widget()
        if not isinstance(widget, MessageCard):
            continue
        if getattr(widget, "_is_welcome", False):
            continue
        if widget.role == "assistant":
            return widget
    return None


def count_user_cards_in_layout(chat_layout) -> int:
    """
    计算布局中的用户消息卡片数量（不包括欢迎卡片）

    Args:
        chat_layout: 聊天布局

    Returns:
        用户消息卡片数量
    """
    # 延迟导入避免循环依赖

    count = 0
    for i in range(chat_layout.count()):
        item = chat_layout.itemAt(i)
        if not item or not item.widget():
            continue
        widget = item.widget()
        if isinstance(widget, MessageCard) and widget.role == "user" and not getattr(widget, "_is_welcome", False):
            count += 1
    return count


def collect_message_cards_from_layout(
    chat_layout,
    filter_func=None,
) -> list:
    """
    从布局中收集消息卡片

    Args:
        chat_layout: 聊天布局
        filter_func: 可选的过滤函数，接受 (widget) 返回 True/False

    Returns:
        卡片列表
    """
    # 延迟导入避免循环依赖

    cards = []
    for i in range(chat_layout.count()):
        item = chat_layout.itemAt(i)
        if not item or not item.widget():
            continue
        widget = item.widget()
        if not isinstance(widget, MessageCard):
            continue
        if getattr(widget, "_is_welcome", False):
            continue
        if filter_func and not filter_func(widget):
            continue
        cards.append(widget)
    return cards


def collect_user_card_widgets(chat_layout) -> list:
    """
    收集布局中的用户消息卡片 widgets

    Args:
        chat_layout: 聊天布局

    Returns:
        用户卡片 widget 列表
    """
    # 延迟导入避免循环依赖

    widgets = []
    for i in range(chat_layout.count()):
        item = chat_layout.itemAt(i)
        if not item or not item.widget():
            continue
        widget = item.widget()
        if isinstance(widget, MessageCard) and widget.role == "user":
            widgets.append(widget)
    return widgets


def create_session_from_record(session_record: dict, messages: list, title: str = None) -> Any:
    """
    从历史记录创建 ChatSession

    Args:
        session_record: 会话记录字典
        messages: 消息列表
        title: 会话标题

    Returns:
        ChatSession 实例
    """
    from ..dependencies import chat_session

    session_id = session_record.get("session_id")
    title = title or session_record.get("name") or "历史对话"

    # ⚠️ API 权威上下文占用值必须透传（旧实现漏传 → 加载后 last_api_prompt_tokens
    # 恒为 0，圆环/卡片只能退回本地重新估算，与 API 真实值差出几倍）。
    return chat_session.ChatSession.from_dict(
        {
            **session_record,
            "session_id": session_id,
            "name": title,
            "messages": messages,
            "topic_summary": title,
            "compaction_state": session_record.get("compaction_state", {}),
            "compaction_cache": session_record.get("compaction_cache", {}),
            "system_prompt": session_record.get("system_prompt", "") or "",
            "context_usage": session_record.get("context_usage", 0),
            "last_api_prompt_tokens": session_record.get("last_api_prompt_tokens", 0),
            "last_api_message_count": session_record.get("last_api_message_count", 0),
            # None 表示"未知"（老记录），按来自 API 处理
            "last_api_prompt_from_usage": session_record.get("last_api_prompt_from_usage", None),
            "token_calibration": session_record.get("token_calibration", 0),
            "token_calibration_model": session_record.get("token_calibration_model", "") or "",
            "metadata": {
                **(session_record.get("metadata", {}) or {}),
                **(
                    {"worktree_path": session_record.get("worktree_path")}
                    if session_record.get("worktree_path")
                    else {}
                ),
            },
            "originating_project": (
                session_record.get("originating_project") or session_record.get("project") or ""
            ),
        }
    )


def collect_operations_for_round(file_recorder, session_id: str, call_ids: list) -> list:
    """
    收集指定 round 的所有文件操作

    Args:
        file_recorder: 文件记录器
        session_id: 会话 ID
        call_ids: tool call ID 列表

    Returns:
        操作列表（已去重）
    """
    if callable(getattr(type(file_recorder), "get_operations_for_calls", None)):
        return deduplicate_operations(file_recorder.get_operations_for_calls(session_id, call_ids))
    operations = []
    for call_id in call_ids:
        ops = file_recorder.get_operations_for_preview(session_id, call_id)
        operations.extend(ops)
    return deduplicate_operations(operations)


def get_round_message_indices(session, round_index: int) -> tuple:
    """
    获取指定 round 的消息索引范围

    Args:
        session: ChatSession 对象
        round_index: round 索引

    Returns:
        (start_idx, end_idx) 或 (None, None)
    """
    from ..dependencies import engine_messages

    round_ranges = engine_messages.get_user_round_ranges(session.messages)

    if round_index < 0 or round_index >= len(round_ranges):
        return None, None

    return round_ranges[round_index]


def create_new_session_state(old_session_manager=None, old_chat_engine=None) -> dict:
    """
    创建新会话所需的状态初始化

    Args:
        old_session_manager: 旧的会话管理器
        old_chat_engine: 旧的聊天引擎

    Returns:
        dict 包含 new_session, new_session_id
    """
    # 延迟导入避免循环依赖
    from ..dependencies import chat_session

    session_manager = old_session_manager if callable(getattr(old_session_manager, "create_new_session", None)) else chat_session.SessionManager()
    session_manager.create_new_session()
    new_session = session_manager.get_current_session()
    new_session_id = new_session.session_id

    # [统一会话] 不再把旧引擎的 session_manager 换成新 SessionManager：每会话引擎
    # 绑定自己的 BoundSessionManager，换绑会让旧会话 runner 的定向发送写进新会话。

    return {
        "session_manager": session_manager,
        "new_session": new_session,
        "new_session_id": new_session_id,
    }


def is_session_empty(session) -> bool:
    """
    检查会话是否为空

    Args:
        session: ChatSession 对象

    Returns:
        是否为空
    """
    from ..dependencies import engine_messages

    return not session or not any(
        msg.get("role") in ("user", "assistant", "tool") and not engine_messages.is_hook_message(msg)
        for msg in session.messages
    )


def truncate_messages_at_round(session, round_index: int, round_ranges: list) -> bool:
    """
    截断会话消息到指定 round 之前

    Args:
        session: ChatSession 对象
        round_index: round 索引
        round_ranges: round 范围列表

    Returns:
        是否成功
    """
    if round_index < 0 or round_index >= len(round_ranges):
        return False

    cutoff_index = round_ranges[round_index][0]
    session.set_messages(session.messages[:cutoff_index], preserve_compaction=False)
    return True


def get_session_compaction_info(session) -> dict:
    """
    获取会话的压缩信息

    Args:
        session: ChatSession 对象

    Returns:
        dict 包含 compaction_state 和 compaction_cache
    """
    return {
        "compaction_state": getattr(session, "compaction_state", {}),
        "compaction_cache": getattr(session, "compaction_cache", {}),
    }


def save_or_archive_session(
    history_manager,
    session,
    current_session_id,
    compaction_info=None,
    project_fallback: str = None,
) -> str:
    """
    保存或归档会话

    Args:
        history_manager: 历史管理器
        session: ChatSession 对象
        current_session_id: 当前会话 ID
        compaction_info: 压缩信息字典
        project_fallback: 项目归属兜底值（当该会话首次落库且无任何已知归属时使用）；
            通常为 main_widget._current_project。**警告**：仅在已知会话从未保存过时
            才会被采用——对已有 SQLite 记录的会话，永远沿用其原有 project，避免
            "项目切换后老会话被错误划归新项目"或"被默认项目兜底覆盖"。

    Returns:
        新的会话 ID
    """
    if compaction_info is None:
        compaction_info = get_session_compaction_info(session)

    # 🛡️ 优先沿用会话已存在的 project 归属，避免被 "默认项目" 兜底覆盖
    # 优先级（从高到低）：
    #   1. session.originating_project：会话级首发项目快照（用户在哪个项目下首发的对话）
    #   2. 内存缓存 / SQLite 中该 session_id 的已有 project
    #   3. project_fallback（通常是当前 main_widget._current_project）
    resolved_project = None
    if session is not None:
        op = getattr(session, "originating_project", "") or ""
        if op:
            resolved_project = op
    target_session_id = current_session_id or (session.session_id if session else None)
    if resolved_project is None and target_session_id and history_manager:
        try:
            existing = history_manager.get_session_by_session_id(target_session_id)
            if existing:
                existing_project = existing.get("project")
                # 仅当字段确实非空才采用（避免空字符串污染）
                if existing_project:
                    resolved_project = existing_project
        except Exception:
            # 查询失败不影响主流程，走 fallback
            pass
    if resolved_project is None:
        resolved_project = project_fallback

    # 🛡️ 会话 ID 以 session 本体为权威：current_session_id 只是调用方缓存，
    # 后台 finalize / 多标签页并发下可能滞后。旧实现优先用它定位记录，
    # 一旦两者不一致，A 会话的消息会被写进 B 会话（标题保留、内容串台）。
    source_session_id = getattr(session, "session_id", None) if session is not None else None
    if current_session_id and source_session_id and current_session_id != source_session_id:
        logger.warning(
            f"[SessionSave] session_id 不一致，以会话本体为准: cached={current_session_id[:8]} "
            f"session={source_session_id[:8]}"
        )
    target_session_id = source_session_id or current_session_id

    save_kwargs = dict(compaction_info)
    if resolved_project is not None:
        save_kwargs["project"] = resolved_project
    # API 权威上下文占用值随保存透传（否则一次保存即清零，加载后退回本地估算）
    if session is not None and hasattr(session, "api_usage_dict"):
        save_kwargs.update(session.api_usage_dict())
    # 会话级元数据（模型选择等）随会话落库；_ 前缀临时态不持久化
    raw_meta = getattr(session, "metadata", None) if session is not None else None
    if isinstance(raw_meta, dict):
        save_kwargs["metadata"] = {
            k: v for k, v in raw_meta.items() if isinstance(k, str) and not k.startswith("_")
        }

    if target_session_id:
        if history_manager.update_session_by_id(target_session_id, session.messages, **save_kwargs):
            return target_session_id
        history_manager.save_session(session.messages, session_id=target_session_id, **save_kwargs)
        return target_session_id
    # 无任何可用 id（理论不可达）：交给 history_manager 生成新 id
    history_manager.save_session(session.messages, session_id=None, **save_kwargs)
    return getattr(session, "session_id", "") or ""


def truncate_and_remove_round(session, round_index, round_ranges, remove_cards_func=None) -> tuple:
    """
    截断并删除指定 round 的消息

    Args:
        session: ChatSession 对象
        round_index: round 索引
        round_ranges: round 范围列表（基于规范消息的索引）
        remove_cards_func: 删除卡片的函数

    Returns:
        (success, old_count, new_count)
    """
    if round_index < 0 or round_index >= len(round_ranges):
        return False, 0, 0

    from ..dependencies import engine_messages

    start_idx, end_idx = round_ranges[round_index]
    canonical = engine_messages.consolidate_messages(session.messages)
    old_count = len(canonical)
    new_messages = canonical[:start_idx] + canonical[end_idx:]
    new_count = len(new_messages)

    session.set_messages(new_messages, preserve_compaction=False)

    return True, old_count, new_count


def show_diff_viewer(parent, html, title: str = "差异审阅", *, project_root=None) -> Any:
    """聊天差异优先在右侧工作台打开。"""
    from .tab_manager_window import TabManagerWindow

    host = TabManagerWindow.get_instance()
    if host is not None and getattr(host, "workbench_panel", None) is not None:
        from .diff_review_tab import DiffReviewTab

        return DiffReviewTab.open_report(host, parent, html, title, project_root or parent._get_current_workdir())
    return show_html_preview(parent, html, title)


def show_html_preview(parent, html, title: str) -> Any:
    """在全局预览卡中显示 HTML，独立窗口回退为弹窗。"""
    logger.debug(f"[DiffViewer] show_diff_viewer title={title}, html_len={len(html or '')}")

    # 内嵌卡片模式：与系统设置一致，覆盖右侧对话区域
    try:
        from .cards.global_card_controller import get_global_card_controller

        controller = get_global_card_controller()
        if controller is not None:
            controller.show_diff_viewer(html, title)
            return controller
    except Exception as e:
        logger.warning(f"[DiffViewer] 内嵌模式失败，回退到弹窗: {e}")

    # 回退：弹窗模式
    from ..utils.diff_viewer import DiffViewerWindow

    viewer = DiffViewerWindow(parent=parent, title=title)
    viewer.load_html(html)
    viewer.show()
    return viewer


def save_png_from_b64(parent, png_b64: str, default_name: str = "图表") -> Optional[str]:
    """把 PNG b64 保存为文件（弹保存对话框）

    Args:
        parent: 父控件
        png_b64: PNG 文件内容的 base64 字符串
        default_name: 默认文件名主体

    Returns:
        保存路径；用户取消返回 None
    """
    import base64 as _b64mod

    from PyQt5.QtWidgets import QFileDialog

    default_file = f"{default_name}_{time.strftime('%Y%m%d_%H%M%S')}.png"
    file_path, _ = QFileDialog.getSaveFileName(parent, "导出图表 PNG", default_file, "PNG 图片 (*.png)")
    if not file_path:
        return None
    if not file_path.lower().endswith(".png"):
        file_path += ".png"
    try:
        with open(file_path, "wb") as f:
            f.write(_b64mod.b64decode(png_b64))
        return file_path
    except Exception as e:
        logger.error(f"[ChartViewer] PNG 保存失败: {e}")
        return None


def save_svg_source(parent, content_b64: str, default_name: str = "SVG") -> Optional[str]:
    """把 SVG widget 源码保存为本地 .svg 文件（弹保存对话框）

    缺 xmlns 时补默认命名空间，保证浏览器可直接打开。

    Args:
        parent: 父控件
        content_b64: SVG 源码的 base64 字符串
        default_name: 默认文件名主体

    Returns:
        保存路径；用户取消返回 None
    """
    import base64 as _b64mod

    from PyQt5.QtWidgets import QFileDialog

    try:
        content = _b64mod.b64decode(content_b64).decode("utf-8") if content_b64 else ""
    except Exception as e:
        logger.error(f"[Widget] 源码解码失败: {e}")
        return None
    if not content.strip():
        return None

    # 缺 xmlns 的 svg 存盘后浏览器拒渲染，兜底注入默认命名空间
    if "xmlns=" not in content[:1000]:
        content = content.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"', 1)
    default_file = f"{default_name}_{time.strftime('%Y%m%d_%H%M%S')}.svg"
    file_path, _ = QFileDialog.getSaveFileName(parent, "保存 SVG 源文件", default_file, "SVG 文件 (*.svg)")
    if not file_path:
        return None
    if not file_path.lower().endswith(".svg"):
        file_path += ".svg"

    try:
        with open(file_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        return file_path
    except Exception as e:
        logger.error(f"[Widget] 源文件保存失败: {e}")
        return None


def save_html_source(parent, content_b64: str, default_name: str = "HTML") -> Optional[str]:
    """把 HTML widget（```html fence 净化产物）源码保存为本地 .html 文件（弹保存对话框）

    Args:
        parent: 父控件
        content_b64: HTML 源码的 base64 字符串
        default_name: 默认文件名主体

    Returns:
        保存路径；用户取消返回 None
    """
    import base64 as _b64mod

    from PyQt5.QtWidgets import QFileDialog

    try:
        content = _b64mod.b64decode(content_b64).decode("utf-8") if content_b64 else ""
    except Exception as e:
        logger.error(f"[Widget] 源码解码失败: {e}")
        return None
    if not content.strip():
        return None

    default_file = f"{default_name}_{time.strftime('%Y%m%d_%H%M%S')}.html"
    file_path, _ = QFileDialog.getSaveFileName(parent, "保存 HTML 源文件", default_file, "HTML 文件 (*.html)")
    if not file_path:
        return None
    if not file_path.lower().endswith(".html"):
        file_path += ".html"

    try:
        with open(file_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        return file_path
    except Exception as e:
        logger.error(f"[Widget] 源文件保存失败: {e}")
        return None


def show_chart_viewer(parent, chart_type: str, payload_b64: str) -> Any:
    """显示图表放大查看器（内嵌卡覆盖对话区域；无全局卡片容器时回退弹窗）

    Args:
        parent: 父控件（仅弹窗回退时使用）
        chart_type: "echarts" | "mermaid" | "svg"
        payload_b64: 图表数据 b64
    """
    logger.debug(f"[ChartViewer] show_chart_viewer type={chart_type}, payload_len={len(payload_b64 or '')}")
    try:
        from .cards.global_card_controller import get_global_card_controller

        controller = get_global_card_controller()
        if controller is not None:
            controller.show_chart_viewer(chart_type, payload_b64)
            return controller
    except Exception as e:
        logger.warning(f"[ChartViewer] 内嵌模式失败，回退弹窗: {e}")

    from .cards.settings.chart_viewer_card import ChartViewerWindow

    win = ChartViewerWindow(parent=parent)
    win.load_chart(chart_type, payload_b64)
    win.show()
    return win


# 预编译 hook 内容格式正则（与 message_content.py 中的 _is_hook_message 保持一致）
_HOOK_CONTENT_PATTERN = re.compile(
    r"<system-reminder>\s*<[a-z0-9-]+-hook>.*?</[a-z0-9-]+-hook>\s*</system-reminder>", re.DOTALL
)


def _is_hook_message_ui(msg: dict) -> bool:
    """判断消息是否为 hook 内部通知消息（UI 层兜底检查）

    仅服务 assistant/tool 批次的渲染兜底；user 侧的 hook 过滤（含 TeamMail
    两种形态的区分）统一由 message_content._is_hook_message /
    group_messages_for_display 完成。此处 TeamMail 放行不会让注入邮件显示：
    TeamMail 是 user 角色，进不了 assistant 批次。
    """
    if msg.get("_hook_event") and msg.get("_hook_event") != "TeamMail":
        return True
    content = msg.get("content", "")
    if isinstance(content, str) and _HOOK_CONTENT_PATTERN.search(content):
        return True
    return False


def materialize_batch_with_extras(batch: list, session_id: str, load_extras) -> list:
    """渲染副本注入（message_extras 方案）：为带 _x_idx 哨兵的批次消息补回剥离字段。

    - 批次内无哨兵消息（活跃会话 / 老数据）→ 原样返回，零开销
    - 仅被补回的消息做浅拷贝；session.messages 始终保持轻量，批次卸载随卡片销毁
    - load_extras 异常安全：读库失败按「无 extras」处理，渲染不阻塞
    """
    if not batch or not session_id or not callable(load_extras):
        return batch
    # 中部删除或恢复后，已加载完整字段的旧消息可能仍带原位置。
    # 只给真正的轻量消息补字段，避免新位置上的工具结果串到旧消息。
    def missing_extras(msg):
        return (
            isinstance(msg, dict)
            and isinstance(msg.get("_x_idx"), int)
            and not any(msg.get(field) for field in ("arguments", "reasoning_content", "diff"))
        )

    idxs = [m["_x_idx"] for m in batch if missing_extras(m)]
    if not idxs:
        return batch
    try:
        patch_by_idx = load_extras(session_id, idxs) or {}
    except Exception:
        return batch
    if not patch_by_idx:
        return batch
    out = []
    for m in batch:
        idx = m.get("_x_idx") if isinstance(m, dict) else None
        patch = patch_by_idx.get(idx) if missing_extras(m) else None
        if patch:
            m2 = dict(m)
            m2.update(patch)
            out.append(m2)
        else:
            out.append(m)
    return out


def _hydrate_inline_panels(assistant_card, batch: list) -> None:
    """会话重载：把落库 tool 消息里的历史数据灌回本卡的内嵌面板。

    与运行态投影（``attach_card_inline_panel``）互补——后者恒迁到最新卡，本函数
    只为「产生数据的这张卡」重建，语义同成果栏。插件在注册面板时提供
    ``history_loader(batch, host)`` 才参与；未提供即跳过（主程序不含任何插件业务）。
    """
    try:
        from ..ui_plugin_registry import UIPluginRegistry

        registry = UIPluginRegistry.get_instance()
    except Exception as e:  # noqa: BLE001 - 插件系统未就绪时按无面板处理
        logger.debug(f"[ui_helpers] 内嵌面板回填跳过（注册表不可用）: {e}")
        return
    resolver = getattr(assistant_card, "_resolve_footer_host", None)
    host = resolver() if callable(resolver) else None
    registry.hydrate_inline_panels(assistant_card, batch, main_widget=host)


def _infer_history_phases(batch: list) -> dict:
    """为缺 ``_output_phase`` 的旧会话消息按轮内位置还原阶段。

    只用于展示，不写回消息。v0.8.0 之前落库的会话没有阶段字段，若一律按
    ``unknown`` 处理，聚焦总结会把过程说明与最终答复一起展开（历史会话
    「过滤不出最终消息」）。仅当整批 assistant 都缺阶段时推断；同批已有
    阶段说明是新会话，缺阶段的个别消息保持 ``unknown``（不猜测）。规则
    （正常一轮只有一条最终答复）：
    - 带 ``tool_calls`` 的 assistant 是过程说明；
    - 尾部连续、彼此之间没有工具结果的无 ``tool_calls`` assistant 段：
      第一条是最终答复，其余是 Stop hook 续轮正文；
    - 其余无 ``tool_calls`` 的 assistant（后面还有工具调用）是过程说明。
    """
    assistant_idx = [i for i, m in enumerate(batch) if m.get("role") == "assistant"]
    # 同批已有阶段 = 新会话，缺阶段的是新旧版本夹缝里的消息，保持 unknown
    # （不猜测）；只有整批都缺阶段才按位置还原，避免改写已定型的数据。
    if not assistant_idx or any(batch[i].get("_output_phase") for i in assistant_idx):
        return {}
    tail = []
    for i in reversed(assistant_idx):
        if batch[i].get("tool_calls"):
            break
        if tail and any(m.get("role") == "tool" for m in batch[i + 1:tail[-1]]):
            break
        tail.append(i)
    tail.reverse()
    tail_set = set(tail)
    phases = {}
    for i in assistant_idx:
        msg = batch[i]
        if msg.get("_output_phase"):
            phases[i] = msg["_output_phase"]
        elif msg.get("tool_calls"):
            phases[i] = "process"
        elif i in tail_set:
            phases[i] = "final" if i == tail[0] else "stop_continuation"
        else:
            phases[i] = "process"
    return phases


def render_batch_to_assistant_card(assistant_card, batch: list, immediate_render: bool = True) -> None:
    """
    将消息批次渲染到 assistant 卡片

    Args:
        assistant_card: Assistant 卡片
        batch: 消息批次列表
        immediate_render: 批量加载路径传 False（T11 错峰），避免 N 卡同帧
            全量重渲；交互路径保持默认 True。
    """
    phase_aware = getattr(getattr(assistant_card, "_output_mode", None), "uses_phases", False)
    phases = _infer_history_phases(batch) if phase_aware else {}
    for index, msg in enumerate(batch):
        if msg.get("_subagent_quote") or msg.get("_team_quote"):
            meta = msg.get("_quote_meta") or {}
            if meta.get("body"):
                assistant_card.append_history_blocks([
                    {
                        "type": "custom",
                        "custom_type": "team_mail" if msg.get("_team_quote") else "subagent_mail",
                        "data": meta,
                        "_delivery_id": str(msg.get("_quote_delivery_id") or meta.get("event_id") or ""),
                    }
                ])
            continue
        if msg.get("role") == "assistant":
            # 跳过 hook 消息（内部通知不显示到 UI，仅用于 LLM 上下文）
            if _is_hook_message_ui(msg):
                continue

            for event in msg.get("_context_activity") or ():
                assistant_card.update_context_activity(event, history=True)
            # 处理思考内容：独立 reasoning 块（不再拼进 text 协议串）。
            # 🐛 旧实现拼接 "<think>…</think>\n\n正文" 进 append_text：思考卡混在
            # text 块 wrapper 内（home=CONTENT），v2 简洁模式靠 _v2AfterPatch 把
            # 散落协议卡搬到工具区——搬移插入点恒在最后一个 wrapper 之后，
            # 所有思考卡物理沉底（"历史会话思考全在工具后面"根因）。
            # 独立 reasoning 块走 v2 patchBlocks 保序，与工具块按到达顺序交错。
            reasoning_content = msg.get("reasoning_content", "")
            content = msg.get("content", "")
            if not immediate_render and isinstance(content, str):
                from .card_render_core import prewarm_history_lexer

                prewarm_history_lexer(content)
            if reasoning_content:
                assistant_card.append_reasoning(
                    reasoning_content, defer_render=True, force_new_block=True
                )
            phase = phases.get(index) or msg.get("_output_phase")
            if isinstance(content, list):
                # 历史消息可直接存储结构化块，保留自定义类型供插件渲染。
                if phase:
                    content = [dict(b, _output_phase=phase) if isinstance(b, dict) and b.get("type") == "text" else b
                               for b in content]
                assistant_card.append_history_blocks(content)
            elif content and phase:
                assistant_card.append_text(content, immediate_render=immediate_render, output_phase=phase)
            elif content:
                assistant_card.append_text(content, immediate_render=immediate_render)
        elif msg.get("role") == "tool":
            if msg.get("content", ""):
                assistant_card.append_tool_result(
                    tool_name=msg.get("name", ""),
                    arguments=msg.get("arguments", {}),
                    result=msg.get("content", ""),
                    success=bool(msg.get("success", True)),
                    tool_call_id=msg.get("tool_call_id", ""),
                    diff=msg.get("diff"),
                    echarts=msg.get("echarts"),
                )
    _hydrate_inline_panels(assistant_card, batch)
    assistant_card.finish_streaming(history=True, immediate=immediate_render)


_scroll_last_time = [0.0]  # 使用 list 实现可变闭包


def scroll_to_bottom_if_streaming(scroll_area, is_streaming: bool, suppress: bool = False) -> None:
    """
    如果正在流式输出则滚动到底部（带时间防抖，最高 20fps）

    Args:
        scroll_area: 滚动区域
        is_streaming: 是否正在流式输出
        suppress: True 时跳过滚底——用户已主动滚离底部（阅读历史），
            流式增量不得把视口拽回（位置保持）
    """
    if is_streaming and not suppress:
        now = time.time()
        if now - _scroll_last_time[0] < 0.05:
            return
        _scroll_last_time[0] = now
        scroll_area.verticalScrollBar().setValue(scroll_area.verticalScrollBar().maximum())


def log_deletion_stats(round_index: int, ui_deleted: bool, old_count: int, new_count: int) -> None:
    """
    记录删除操作的统计信息

    Args:
        round_index: round 索引
        ui_deleted: UI 删除是否成功
        old_count: 旧的消息数量
        new_count: 新的消息数量
    """
    from loguru import logger

    logger.debug(f"[DELETE] Starting deletion: round_index={round_index}")
    logger.debug(f"[DELETE] UI cards deleted: {ui_deleted}")
    logger.debug(f"[DELETE] Session messages updated: {old_count} -> {new_count}")


def setup_user_card_signals(card, delete_callback, undo_callback, action_callback) -> None:
    """
    设置用户消息卡片的信号连接

    Args:
        card: 消息卡片
        delete_callback: 删除回调
        undo_callback: 撤销回调
        action_callback: 动作回调
    """
    card.deleteRequested.connect(lambda: delete_callback(card))
    card.undoRequested.connect(lambda: undo_callback(card))
    card.actionRequested.connect(action_callback)


def restore_input_from_card(input_area, card) -> None:
    """
    从卡片恢复输入框内容

    Args:
        input_area: 输入区域控件
        card: 消息卡片
    """
    from PyQt5.QtGui import QTextCursor

    user_input = card.get_plain_text()

    # 🛡️ 撤回的命令已经是完整命令，不需要再弹出命令卡片
    # setPlainText 会触发 textChanged → _on_slash_trigger_check，
    # 如果恢复的文本以 / 开头会导致命令卡片错误弹出
    if user_input.startswith("/"):
        input_area._suppress_slash_trigger = True

    input_area.setPlainText(user_input)
    input_area.moveCursor(QTextCursor.End)
    input_area._on_text_changed()
    input_area.setFocus()


def _normalize_text_for_match(text: str) -> str:
    """匹配用文本归一化：折叠空白（卡片显示文本与消息 content 都会有换行缩进差异）"""
    return " ".join(str(text or "").split())


def _normalize_ts_for_match(ts: str) -> str:
    """时间戳对齐到分钟口径

    session 消息存 ``%Y-%m-%d %H:%M:%S``，MessageCard 构造时截断成 ``%m-%d %H:%M``，
    直接比较永远不等。统一裁成 ``%m-%d %H:%M``。
    """
    s = str(ts or "").strip()
    if len(s) >= 16 and s[4] == "-" and s[7] == "-":
        return s[5:16]  # 2026-11-06 01:33:21 → 11-06 01:33
    return s


def find_user_round_index(
    session, user_text: str, timestamp: str, source_message: Optional[dict] = None
) -> int:
    """在 session 中精确定位 user 消息对应的 round_index（0-based）。

    数据源是 canonical session.messages，不依赖 UI 批次簿记。

    ⚠️ 旧实现用 `user_text in content` **短路返回第一个命中**：用户重复问同一句
    或发的是短句（"好""继续"）时，会命中很早的轮次，撤销因此删错内容、差异统计
    混入撤销点之前的改动（2026-11-06 真机）。现在一律**收集全部候选再收敛**，
    收敛不到唯一值就返回 -1，由调用方走次选定位或拒绝执行 —— 宁可失败不猜。

    定位优先级：
    1. 时间戳（对齐到分钟）唯一命中
    2. 时间戳多条 → 文本全等/包含收敛
    3. 文本全等唯一命中
    4. 文本包含唯一命中（卡片文本常是 content 子串：附件内联、注入剥离）

    Args:
        session: ChatSession 对象
        user_text: 卡片上显示的 user 文本
        timestamp: 卡片时间戳（``%m-%d %H:%M`` 或原样 ``%Y-%m-%d %H:%M:%S``）
        source_message: 卡片持有的消息源（含 ``ts_ms`` / 秒级 ``timestamp``），
            有就越级用于毫秒精确匹配

    Returns:
        round_index；无法唯一确定返回 -1
    """
    if not session or not hasattr(session, "messages"):
        return -1

    from ..dependencies import engine_messages

    canonical = engine_messages.consolidate_messages(session.messages or [])

    rounds: List[Tuple[int, dict]] = []
    round_index = 0
    for msg in canonical:
        # 口径与 _is_hook_message 一致：流式 hook 注入的团队邮件与其他 hook
        # （SessionStart 等）都不渲染卡片/刻度，不占 round；非流式的普通任务
        # 邮件是真实用户消息，照常占 round。
        if engine_messages.is_hook_message(msg):
            continue
        if msg.get("role") != "user":
            continue
        rounds.append((round_index, msg))
        round_index += 1

    if not rounds:
        return -1

    def _plain(msg: dict) -> str:
        content = msg.get("content", "")
        if isinstance(content, str):
            text = content
        else:
            try:
                text = _get_content_to_text()(content)
            except Exception:
                text = ""
        try:
            from ..dependencies import engine_messages

            text = engine_messages.strip_system_reminder(text)
        except Exception:
            pass
        return _normalize_text_for_match(text)

    want_ts = _normalize_ts_for_match(timestamp)
    want_text = _normalize_text_for_match(user_text)

    # 0) 消息源锚点：ts_ms 毫秒唯一，其次源消息的秒级 timestamp。
    # 渲染时卡片的 source_message 就是 _message_batch 里那条 dict，
    # 同一分钟内重复提问也能精确定位。
    src = source_message if isinstance(source_message, dict) else None
    if src is not None:
        # 对象身份：group_messages_for_display 与外部 consolidate 共享同一批 dict，
        # 命中即绝对正确（零成本，最先试）
        for r, m in rounds:
            if m is src:
                return r
    if src:
        want_ms = src.get("ts_ms")
        if want_ms is not None:
            hit = [r for r, m in rounds if m.get("ts_ms") == want_ms]
            if len(hit) == 1:
                return hit[0]
        want_src_ts = str(src.get("timestamp") or "").strip()
        if want_src_ts:
            hit = [r for r, m in rounds if str(m.get("timestamp") or "").strip() == want_src_ts]
            if len(hit) == 1:
                return hit[0]

    def _is_exact(msg: dict) -> bool:
        return bool(want_text) and _plain(msg) == want_text

    def _is_contains(msg: dict) -> bool:
        return bool(want_text) and want_text in _plain(msg)

    # 1) 时间戳
    if want_ts:
        ts_hits = [r for r, m in rounds if _normalize_ts_for_match(m.get("timestamp")) == want_ts]
        if len(ts_hits) == 1:
            return ts_hits[0]
        if len(ts_hits) > 1:
            # 同一分钟内多条：文本收敛；收敛不了就拒绝
            narrowed = [r for r, m in rounds if r in ts_hits and _is_exact(m)]
            if not narrowed:
                narrowed = [r for r, m in rounds if r in ts_hits and _is_contains(m)]
            return narrowed[0] if len(narrowed) == 1 else -1

    # 2) 文本全等
    if want_text:
        exact = [r for r, m in rounds if _is_exact(m)]
        if len(exact) == 1:
            return exact[0]
        if exact:
            # 重复发送同一句：无法判断用户点的是哪一张卡
            return -1
        # 3) 文本包含（唯一才接受）
        contains = [r for r, m in rounds if _is_contains(m)]
        if len(contains) == 1:
            return contains[0]

    return -1


def clear_and_show_welcome(
    session, session_card_cache, clear_chat_func, clear_preview_func, get_welcome_func, add_widget_func
) -> None:
    """
    清空聊天并显示欢迎卡片

    Args:
        session: 当前会话
        session_card_cache: 会话卡片缓存
        clear_chat_func: 清空聊天区域的函数
        clear_preview_func: 清空预览的函数
        get_welcome_func: 获取欢迎卡片的函数
        add_widget_func: 添加 widget 的函数
    """
    if session:
        session_card_cache.pop(session.session_id, None)
    clear_chat_func()
    clear_preview_func()
    if session:
        session.clear()
    welcome_card = get_welcome_func()
    add_widget_func(welcome_card)


def init_new_session_after_archive(
    self_widget, new_state, backend=None, clear_chat_func=None, show_welcome_func=None
) -> None:
    """
    归档后初始化新会话

    Args:
        self_widget: 自身 widget（用于访问 session_manager 等）
        new_state: create_new_session_state 返回的状态
        backend: ChatBackend 实例
        clear_chat_func: 清空聊天函数
        show_welcome_func: 显示欢迎函数
    """
    self_widget.session_manager = new_state["session_manager"]
    self_widget._current_session_id = new_state["new_session_id"]

    if backend:
        backend.set_session_context(self_widget._current_session_id)
        # [统一会话] UI 绑定必须跟到新会话：不重绑时 backend.selected_session_id 仍停在
        # 已归档/删除的旧会话，后续发送会经旧会话 runner/引擎派发 → 消息落进别的会话。
        try:
            backend.bind_ui_session(new_state["new_session_id"], new_state.get("new_session"))
        except Exception as exc:  # noqa: BLE001 - 绑定失败不拦归档后新建
            logger.warning(f"[UnifiedSession] 归档后新建会话绑定 UI 失败: {exc}")

    if clear_chat_func:
        clear_chat_func()
    if show_welcome_func:
        show_welcome_func()
    self_widget.title_edit.setText("新对话")


def init_after_loading_session(self_widget, session, session_id, title=None, backend=None) -> None:
    """
    加载会话后初始化

    Args:
        self_widget: 自身 widget
        session: 加载的会话
        session_id: 会话 ID
        title: 会话标题
        backend: ChatBackend 实例
    """
    if backend:
        backend.set_current_session(session)
    else:
        self_widget.session_manager.set_current_session(session)
    self_widget._history_preview_messages = None
    self_widget._current_session_id = session_id
    self_widget.title_edit.setText(title or "历史对话")

    # 🛡️ 加载会话 = 读操作，起点必须干净：重置脏标记。
    # 此前脏标记跨会话切换传染——新建会话的 SessionStart hook 注入经
    # _on_messages_updated 放行后置脏，但 hook-only 会话被 has_user_message
    # 过滤永不落库，脏标记永无消费机会；残留脏挂到下一个加载的会话上，
    # 切走时 _auto_save_current_session 对无变更会话做无意义保存，
    # DB updated_at 被刷新 → 历史列表「最后对话时间」被错误更新。
    self_widget._session_dirty = False

    if backend:
        backend.set_session_context(session_id)


def post_append_user_message(self_widget, user_round_index, update_preview_func=None, sync_preview_func=None) -> None:
    """
    添加用户消息后的后处理

    Args:
        self_widget: 自身 widget
        user_round_index: 用户消息 round 索引（0-based）
        update_preview_func: 更新预览函数
        sync_preview_func: 同步预览函数
    """
    self_widget._current_assistant_round_index = user_round_index
    if update_preview_func:
        update_preview_func()


def build_node_preview_from_session(session, content_to_text_func, max_len: int = 30) -> list:
    """
    从会话构建节点预览数据

    Args:
        session: ChatSession 对象
        content_to_text_func: 内容转文本函数
        max_len: 最大长度

    Returns:
        节点预览数据列表
    """
    from ..dependencies import engine_messages

    messages = engine_messages.consolidate_messages(session.messages)
    return build_node_preview_data(messages, content_to_text_func, max_len)


def get_first_file_operation(operations: list) -> tuple:
    """
    获取第一个文件操作

    Args:
        operations: 操作列表

    Returns:
        (success, backup_path, operation)
    """
    if not operations:
        return False, None, None

    op = operations[0]
    backup_path = op.get("backup_path", "")

    if not backup_path:
        return False, None, None

    return True, backup_path, op


def invalidate_session_card_cache(session, session_card_cache) -> None:
    """
    使会话卡片缓存失效

    Args:
        session: ChatSession 对象
        session_card_cache: 会话卡片缓存字典
    """
    if session:
        session_card_cache.pop(session.session_id, None)


def refresh_history_card_if_visible(history_card, refresh_func=None) -> None:
    """
    如果历史卡片可见则刷新

    Args:
        history_card: 历史卡片控件
        refresh_func: 刷新函数
    """
    if history_card and history_card.isVisible() and refresh_func:
        refresh_func()


def _detach_focus_from_widgets(widgets: list) -> None:
    """把焦点从待删 widget 子树中摘出（防 Qt 焦点链自动滚动）。

    🐛 根因链（2026-10-14 探针 tests/debug/_tmp_probe_scroll_entry.py 实证）：
    ``widget.hide()`` 时若焦点仍在被隐藏子树内，Qt 会走 ``focusNextPrevChild``
    自动把焦点移到**下一个可聚焦控件**；若该控件位于滚动区内，Qt 随即调用
    ``scrollContentsBy`` 把视口滚到它旁边（实测 value 8602 → 388，跳 8214px）。
    用户可见症状：点击过某条消息卡片内的按钮（焦点遗留）后，虚拟滚动回收
    该卡片时视口瞬跳；长会话上下滚动「动态加载后滚轮跳变、不保持原位」。

    ``clearFocus()`` 让焦点退到窗口级，隐藏过程不再触发 Qt 的自动转移滚动。
    只处理焦点确实落在待删子树内的情形，其余保持不动（不误伤输入框焦点）。
    """
    app = QApplication.instance()
    if app is None:
        return
    try:
        focused = app.focusWidget()
    except RuntimeError:
        return
    if focused is None:
        return
    for widget in widgets:
        try:
            if widget is focused or widget.isAncestorOf(focused):
                focused.clearFocus()
                return
        except RuntimeError:
            continue


def delete_widgets_from_layout(widgets_to_remove: list, chat_layout, call_cleanup: bool = True) -> int:
    """
    从布局中删除指定的 widgets

    Args:
        widgets_to_remove: 要删除的 widget 列表
        chat_layout: 聊天布局
        call_cleanup: 是否在删除前调用 cleanup 方法（默认 True，
                      但在需要保留卡片数据用于恢复的场景下设为 False）

    Returns:
        删除的数量

    [PERF] 布局成员一次性建索引：原实现对每个待删 widget 都从头线性扫描
    ``chat_layout``（O(n×m)）。批量回收场景下（``_recycle_out_of_view_batches``
    一次传入几十张卡）卡片数上千时是滚动卡顿的隐性来源。
    大批量先建一次成员快照，小批量交给 Qt 查询，避免逐项跨越 Python / Qt 边界。
    """
    # 🐛 焦点摘除必须先于任何 hide()：焦点在待删子树内时 hide() 会触发
    # Qt 焦点链自动转移 + 滚动区自动滚动（视口瞬跳，见辅助函数注释）。
    _detach_focus_from_widgets(widgets_to_remove)

    deleted = 0
    # 一次性快照布局成员（removeWidget 会改变布局索引，故必须预先建索引）
    if len(widgets_to_remove) <= 6 and callable(getattr(chat_layout, "indexOf", None)):
        layout_member_ids = {id(w) for w in widgets_to_remove if is_widget_alive(w) and chat_layout.indexOf(w) >= 0}
    else:
        layout_member_ids = set()
        for i in range(chat_layout.count()):
            item = chat_layout.itemAt(i)
            w = item.widget() if item is not None else None
            if w is not None:
                layout_member_ids.add(id(w))

    for widget in widgets_to_remove:
        if not is_widget_alive(widget):
            logger.warning(f"[DELETE] Widget already deleted: {widget}")
            continue

        cleaned_card = False
        if call_cleanup and hasattr(widget, "cleanup"):
            try:
                widget.cleanup()
                cleaned_card = type(widget) is MessageCard
            except Exception as e:
                logger.warning(f"[DELETE] Widget cleanup failed: {e}")

        # 已清理的内置卡片可以直接在父控件下销毁。未清理、插件或其他原生控件
        # 仍先隐藏再脱离父窗口树，避免弹出独立窗口。
        widget_id = id(widget)
        if widget_id in layout_member_ids:
            # 命中后即从索引中摘除，保证同一 widget 被重复传入时行为与原实现
            # 一致（第二次视为「已不在布局中」，走 warning 分支）
            layout_member_ids.discard(widget_id)
            widget.hide()
            chat_layout.removeWidget(widget)
            if not cleaned_card:
                try:
                    widget.setParent(None)
                except Exception:
                    pass
            widget.deleteLater()
            deleted += 1
        else:
            logger.warning(f"[DELETE] Widget not found in layout: role={getattr(widget, 'role', type(widget).__name__)}")

    return deleted


def create_assistant_card_widget(
    parent,
    timestamp: str,
    round_index: int,
    model_name: str = None,
    provider_name: str = None,
    config_id: str = None,
    on_action=None,
    on_context_action=None,
    on_open_file=None,
    on_save_file=None,
    on_branch=None,
    immediate_render: bool = False,
    identity=None,
    source_message: Optional[dict] = None,
    animate_entry: bool = True,
    chat_host=None,
) -> Any:
    """
    创建助手消息卡片（带标准配置）

    Args:
        parent: 布局父控件
        chat_host: 承载消息操作的聊天窗口，省略时使用 parent
        timestamp: 时间戳
        round_index: 轮次索引
        model_name: 模型名称（显示在卡片头部）
        provider_name: 服务商显示名（用于页脚）
        config_id: 服务商配置 UUID（用于精确导航）
        on_action: 动作回调
        on_context_action: 上下文动作回调
        on_save_file: 保存文件回调
        on_branch: 页脚「分支」按钮回调（以该条助手消息为界开新会话）
        immediate_render: 是否立即创建 QWebEngineView。流式输出需要 True；
                         会话加载设为 False，由懒渲染队列统一控制。

    Returns:
        配置好的 MessageCard
    """
    card = MessageCard(
        parent=parent,
        chat_host=chat_host,
        role="assistant",
        timestamp=timestamp,
        model_name=model_name,
        provider_name=provider_name,
        config_id=config_id,
        identity=identity,
        source_message=source_message,
        animate_entry=animate_entry,
    )
    card._round_index = round_index
    if immediate_render:
        # 流式输出需要立即渲染，否则内容无处写入
        scene = getattr(parent, "__dict__", {}).get("_session_scene")
        if scene is not None and source_message is None:
            scene.render_stream(card)
        else:
            card.ensure_rendered()

    if on_action:
        card.actionRequested.connect(on_action)
    if on_context_action:
        card.contextActionRequested.connect(on_context_action)
    if on_open_file:
        card.openFileRequested.connect(on_open_file)
    if on_save_file:
        card.saveFileRequested.connect(on_save_file)
    if on_branch:
        card.branchRequested.connect(on_branch)

    return card


# ==================== 滚动位置辅助 ====================


def add_message_to_layout(widget, chat_layout, is_alive_func=None, *, insert_index: int | None = None) -> None:
    """新建、重排和会话恢复共用同一套消息对齐规则。"""
    if is_alive_func and not is_alive_func(widget):
        return
    index = -1 if insert_index is None else insert_index
    role = getattr(widget, "role", None)
    if role == "welcome":
        chat_layout.insertWidget(index, widget, 1)
    elif role is not None:
        right = role == "user" and not getattr(widget, "_user_quote", None)
        chat_layout.insertWidget(index, widget, 0, Qt.AlignRight if right else Qt.AlignLeft)
    else:
        chat_layout.insertWidget(index, widget)
    # 先让布局接管父子关系，防止无父卡片以独立窗口的默认尺寸显示并触发首轮测高。
    widget.show()


# ==================== 标题编辑控件 ====================


class _TitleMenuChevron(QWidget):
    """标题右侧的下拉箭头（会话标题作下拉按钮的把手）。

    自绘而非放 QToolButton：18px 的小命中区用 QSS 做 hover 底容易在
    Windows 上出锯齿，图标也只需要跟着主题换色。图标走 get_icon（
    _ThemeIconEngine 主题感知），故换主题后下一次 paint 即换色，无需刷新。
    """

    clicked = pyqtSignal()

    #: 命中区边长。标题行 28px 时 18px 够用，又不把标题文字挤走
    SIZE = 18
    #: 图标绘制尺寸（比命中区小一圈，视觉上不顶到上下边）
    ICON_SIZE = 12

    def __init__(self, parent=None):
        super().__init__(parent)
        self._icon = get_icon("展开")
        self._pressed = False
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setCursor(Qt.PointingHandCursor)

    def click(self) -> None:
        """程序化触发（与 QAbstractButton.click 同义，供菜单入口/测试复用）。"""
        self.clicked.emit()

    def leaveEvent(self, event):
        if self._pressed:
            self._pressed = False
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._pressed = True
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._pressed:
            self._pressed = False
            self.update()
            if self.rect().contains(event.pos()):
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if self._pressed:
            painter.setPen(Qt.NoPen)
            painter.setBrush(_parse_color_shared(Colors.HOVER_BG))
            painter.drawRoundedRect(self.rect(), 4, 4)
        progress = getattr(self.parentWidget(), "_hover_progress", 0.0)
        painter.setOpacity(1.0 if self._pressed else 0.55 + 0.30 * progress)
        side = self.ICON_SIZE
        target = QRect(0, 0, side, side)
        target.moveCenter(self.rect().center())
        self._icon.paint(painter, target)
        painter.end()


class TitleEditWidget(QWidget):
    """标题编辑控件：显示时用 _ElidedLabel（中间省略），由会话菜单开启 QLineEdit 行内编辑

    对外暴露 text() / setText() / setStyleSheet() 等兼容 QLineEdit 的 API，
    使得 main_widget.py 中 self.title_edit 的引用几乎无需修改。

    2026-12-12：显示态整体是「会话下拉按钮」——点标题文字或右侧箭头都发
    :attr:`menuRequested`，由 title_bar 模块弹出会话操作菜单（原右上角
    三点「更多」按钮退场）。行尾空白区不发菜单，留给窗口拖动。
    """

    returnPressed = pyqtSignal()
    editingFinished = pyqtSignal()
    #: 显示态下点击标题（文字或箭头）时发出，宿主据此弹出会话菜单
    menuRequested = pyqtSignal()

    #: 高度下限。28px = 窗口按钮图标中线所在带（标题栏 38 高时按钮图标
    #: 中线在 18~19），Windows 上标题行中线要与按钮组同带（2026-12-03）。
    #: 只作下限：QSS 字号（15 + 字号档 delta）与大行高字族会把行高顶到 28
    #: 以上，钉死高度就把文字上下裁掉（2026-12-04 截图反馈「标题文字上下
    #: 有超出可视区的小边缘」——高 28 减 QSS 垂直 padding 12 后只剩 16px
    #: 可用，21px 字的行高 24 必然溢出）。实际高度按行高 + 上下呼吸算。
    MIN_HEIGHT = 28
    #: 单击标题文字到弹菜单的延迟（ms）。不能为 0：第二击的 MouseButtonDblClick
    #: 在第二击 release 之后才送达，立即弹菜单会把这一击吃掉，双击最大化失效。
    #: 取小于系统双击间隔的值：常见快速双击（<200ms）可被识别并取消菜单；
    #: 更慢的双击仍会先出菜单，只能靠行尾空白双击最大化。
    MENU_CLICK_DELAY_MS = 220
    #: 文字上下呼吸（QSS 垂直 padding 已归 0，由控件高度承担）
    TITLE_VPAD = 4

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full_text = text
        self._label_style_cache = ""  # 存 QSS 中 QLabel 部分
        self._edit_style_cache = ""  # 存 QSS 中 QLineEdit 部分
        self._press_pos = None  # 标题文字按下点（判点击 vs 拖窗口）
        self._suppress_release_click = False  # 双击已处理：跳过其 release 的弹菜单
        self._menu_click_timer = QTimer(self)
        self._menu_click_timer.setSingleShot(True)
        self._menu_click_timer.setInterval(self.MENU_CLICK_DELAY_MS)
        self._menu_click_timer.timeout.connect(self.menuRequested.emit)
        self._hover_progress = 0.0
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.valueChanged.connect(self._set_hover_progress)

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

        # 显示标签 — 使用 _ElidedLabel 实现中间省略，与 TabItem 风格一致
        self._label = _ElidedLabel(text, self)
        self._label.setMinimumWidth(0)  # 允许缩窄以触发省略
        # Maximum：宽度止步于全文宽，下拉箭头才紧跟标题文字。Ignored 会让
        # 标签吃满整行，短标题的箭头被推到行尾（Codex 的箭头贴字）。行尾
        # 空出的区域仍归本控件，靠 _attach_owner 装的拖动过滤器接管。
        self._label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self._label.setCursor(Qt.PointingHandCursor)
        self._layout.addWidget(self._label)

        # 会话下拉箭头（显示态可见，行内编辑时收起）
        self._menu_btn = _TitleMenuChevron(self)
        self._menu_btn.setToolTip("对话操作")
        self._menu_btn.clicked.connect(self.menuRequested.emit)
        self._layout.addWidget(self._menu_btn)

        # 编辑输入框 — 编辑模式使用
        self._edit = QLineEdit(text, self)
        self._edit.setCursor(Qt.IBeamCursor)
        self._edit.returnPressed.connect(self._on_edit_return)
        self._edit.editingFinished.connect(self._on_edit_finished)
        self._edit.setVisible(False)
        self._layout.addWidget(self._edit)

        # 行尾弹性占位：显示态把剩余宽度全收进来，标题与箭头才贴在一起。
        # 没有它时 Qt 会把多余宽度均分到每个 item 之前（箭头被推到约 2/3 处）。
        # 编辑态则把弹性让给输入框（见 setReadOnly），否则输入框只剩 sizeHint 宽。
        self._edit_index = self._layout.count() - 1
        self._tail_index = self._layout.count()
        self._layout.addStretch(1)

        self.setReadOnly(True)  # 默认显示模式
        self._label.installEventFilter(self)
        self._menu_btn.installEventFilter(self)
        self._edit.installEventFilter(self)
        self._sync_height()

    # ── 高度自适应 ──
    def _sync_height(self) -> None:
        """按标签实际字体行高设定高度（不低于 MIN_HEIGHT）。

        字体来自 QSS `font-size`（15 + 字号档 delta），字族来自 ui_font_family；
        行高只有样式落地后才拿得到，故 setStyleSheet 与 FontChange 都触发重算。
        """
        fm = QFontMetrics(self._label.font())
        height = max(self.MIN_HEIGHT, fm.height() + 2 * self.TITLE_VPAD)
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)

    def _hover_rect(self) -> QRect:
        return self._label.geometry().united(self._menu_btn.geometry()).adjusted(-2, 2, 2, -2)

    def _set_hover_progress(self, progress: float):
        self._hover_progress = progress
        self.update(self._hover_rect())

    def hideEvent(self, event):
        self._hover_anim.stop()
        self._hover_progress = 0.0
        super().hideEvent(event)

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype == QEvent.FontChange and obj in (self._label, self._edit):
            self._sync_height()
        elif etype in (QEvent.Enter, QEvent.Leave) and obj in (self._label, self._menu_btn):
            # 文字与箭头都是下拉按钮的命中区：任一悬停就给整枚胶囊上 hover 底。
            # 两者之间移动会先发 Leave 再发 Enter，同轮合并后不会闪烁。
            target = float(etype == QEvent.Enter and self._label.isVisible())
            if not retarget(
                self._hover_anim, self._hover_progress, target,
                duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER, epsilon=1 / 255,
            ):
                self._set_hover_progress(target)
        elif etype == QEvent.MouseButtonDblClick and obj is self._label:
            # 双击标题文字 = 窗口最大化（拖动过滤器接管），取消待发的单击菜单。
            self._menu_click_timer.stop()
            self._suppress_release_click = True
        return super().eventFilter(obj, event)

    def paintEvent(self, event):
        """显示态：只在悬停时给「标题文字 + 下拉箭头」画圆角底。

        常态不再铺 capsule 底（2026-12-12 截图反馈：标题行上一块浅色椭圆不好看，
        且与左侧透明底的项目/分支不齐）。悬停底保留，点击区的可发现性不丢。
        只画到箭头右缘，行尾空白（拖动窗口区）不跟着变色。
        """
        if self._hover_progress and self._label.isVisible():
            rect = self._hover_rect()
            painter = QPainter(self)
            painter.setOpacity(self._hover_progress)
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setPen(Qt.NoPen)
            radius = rect.height() / 2
            painter.setBrush(_parse_color_shared(Colors.HOVER_BG, fallback="#00000010"))
            painter.drawRoundedRect(rect, radius, radius)
            painter.end()
        super().paintEvent(event)

    # ── 对外兼容 API ──

    def text(self) -> str:
        return self._full_text

    def setText(self, text: str):
        self._full_text = text
        self._label.setText(text)
        self._edit.setText(text)

    def setReadOnly(self, readonly: bool):
        """True = 显示模式（QLabel + 下拉箭头），False = 编辑模式（QLineEdit）"""
        if not readonly:
            self._hover_anim.stop()
            self._set_hover_progress(0.0)
        self._label.setVisible(readonly)
        self._menu_btn.setVisible(readonly)
        self._edit.setVisible(not readonly)
        # 弹性归谁：显示态归行尾占位（标题贴箭头），编辑态归输入框（铺满整行）
        self._layout.setStretch(self._tail_index, 1 if readonly else 0)
        self._layout.setStretch(self._edit_index, 0 if readonly else 1)
        if not readonly:
            self._press_pos = None
            self._menu_click_timer.stop()
            self._edit.setFocus()
            self._edit.selectAll()

    def isReadOnly(self) -> bool:
        return self._label.isVisible()

    def setFocus(self):
        if self._edit.isVisible():
            self._edit.setFocus()

    def selectAll(self):
        self._edit.selectAll()

    def clear(self):
        self.setText("")

    # ── 样式代理 ──

    def setStyleSheet(self, style_sheet: str):
        """解析 QSS：QLabel 部分给 label，QLineEdit 部分给 edit"""
        # 分离两种控件的样式
        label_part = ""
        edit_part = ""
        if "QLabel" in style_sheet:
            # 提取 QLabel 样式块
            idx = style_sheet.find("QLabel {")
            if idx >= 0:
                end = style_sheet.find("}", idx)
                if end >= 0:
                    label_part = style_sheet[idx : end + 1]
            # 其余部分给 QLineEdit
            rest = style_sheet.replace(label_part, "")
            if "QLineEdit" in rest or style_sheet:
                edit_part = style_sheet
        else:
            edit_part = style_sheet

        if label_part:
            self._label.setStyleSheet(label_part)
        if edit_part:
            self._edit.setStyleSheet(edit_part)

        self._label_style_cache = label_part or style_sheet
        self._edit_style_cache = edit_part
        # QSS 字号决定行高：样式落地后重算高度，否则固定高度会把字裁在上下边
        self._sync_height()

    # ── 事件处理 ──

    def _hit_title_text(self, pos) -> bool:
        """点是否落在标题文字上（行尾空白不算：那里留给拖动窗口）。"""
        return self._label.isVisible() and self._label.geometry().contains(pos)

    def mousePressEvent(self, event):
        # 不 accept：窗口拖动过滤器（_TopRowDragFilter）要靠事件继续流动接住
        # 拖动；本控件只在 release 时判定「原地松开 = 点开菜单」。
        if event.button() == Qt.LeftButton and self._hit_title_text(event.pos()):
            self._press_pos = event.globalPos()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        press = self._press_pos
        self._press_pos = None
        if event.button() == Qt.LeftButton:
            if self._suppress_release_click:
                self._suppress_release_click = False
                super().mouseReleaseEvent(event)
                return
            if press is not None and (event.globalPos() - press).manhattanLength() < QApplication.startDragDistance():
                # 延后弹菜单：给双击（窗口最大化）留判定窗口
                self._menu_click_timer.start()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def _on_edit_return(self):
        changed = self._apply_edit()
        if changed:
            self.returnPressed.emit()

    def _on_edit_finished(self):
        changed = self._apply_edit()
        if changed:
            self.editingFinished.emit()

    def _apply_edit(self) -> bool:
        """应用编辑，返回 True 表示标题有实际变化"""
        new_text = self._edit.text().strip()
        if new_text and new_text != self._full_text:
            self._full_text = new_text
            self._label.setText(self._full_text)
            self.setReadOnly(True)
            return True
        # 空输入或无变化：恢复原标题，不触发信号
        self._label.setText(self._full_text)
        self.setReadOnly(True)
        return False


# ==================== 主题感知图标标签 ====================
# 自 main_widget.py 迁出（2026-09-29 拆分步骤 3），bottom_toolbar_module 等使用


class _ThemedIconLabel(QWidget):
    """主题感知图标标签 — 使用 QIcon 引擎自动适配浅色/深色

    替代静态 emoji/文字图标，支持主题切换时自动更新图标颜色。
    通过 QIconEngine（_ThemeIconEngine）实现每次 paint 时按当前主题加载正确颜色。
    """

    def __init__(self, icon_name: str, size: int = 18, parent=None):
        super().__init__(parent)
        self._icon = get_icon(icon_name)
        self._icon_size = size
        self.setFixedSize(size, size)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        self._icon.paint(painter, self.rect())
