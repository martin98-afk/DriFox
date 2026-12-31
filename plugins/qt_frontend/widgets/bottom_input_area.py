# 大模型输入框
import logging
import math
import ntpath
import os
import random
import re
import threading
import time
from collections import Counter
from datetime import datetime
from functools import lru_cache
from itertools import count, pairwise
from typing import NamedTuple, Optional

from PyQt5.QtCore import (
    QDir,
    QEvent,
    QMimeData,
    QObject,
    QPointF,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    QSizeF,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt5.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QHoverEvent,
    QIcon,
    QImage,
    QInputMethodEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPixmap,
    QPen,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
    QTextLayout,
    QTextObjectInterface,
    QTextOption,
)
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QShortcut,
    QSizePolicy,
    QWidget,
)
from ..qt.controls import ComboBox, TextEdit, TransparentToolButton
from ..qt.icon import IconWidget
from ..utils.app_icon import AppIcon

from ..utils.motion import HoverMotion, retarget
from ..utils.scroll_tuning import install_fast_wheel

from ._bounded_caches import _BoundedLRUCache
from .command_filters import parse_type_filter
from .file_drop import local_file_paths
from .composer_surface import update_outline
from .stop_button import SendStopButton

from ..utils.design_tokens import (
    Animations,
    Colors,
    _contrast_ratio,
    font_size_css,
    qcolor_from_token,
    readable_text_on,
    set_style_sheet_if_changed,
)
from ..dependencies import base_paths
from ..utils.appearance import get_font_family_css
from .simple_hover_tooltip import (
    install_hover_tooltip,
)

logger = logging.getLogger(__name__)

# 各聊天窗口共用截图目录。后台编码开始前磁盘上还没有文件，需同时检查已分配的路径。
_pasting_images: set[str] = set()
_pasting_lock = threading.Lock()

# ── IME 事件追踪探针（排查「拼音组字被打断、字母直落成英文」）──────────
# 默认关闭，仅 DRIFOX_IME_TRACE=1 时写 <app_data>/logs/ime_trace.log。
# 记录：inputMethodEvent 的 preedit/commit、焦点在谁身上、组字期间是否改高度、
# 哪些同步逻辑没被 _ime_composing 挡住。用来证明打断点到底在 IME 层还是业务层。
_IME_TRACE_ENABLED = os.environ.get("DRIFOX_IME_TRACE", "0") not in ("", "0", "false", "False")
_ime_trace_path: Optional[str] = None


def _ime_trace(tag: str, detail: str = "") -> None:
    """追加一行输入法追踪日志（开关关闭时立即返回，无副作用）"""
    global _ime_trace_path
    if not _IME_TRACE_ENABLED:
        return
    try:
        if _ime_trace_path is None:
            log_dir = base_paths.get_app_data_dir() / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            _ime_trace_path = str(log_dir / "ime_trace.log")
        stamp = time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"
        with open(_ime_trace_path, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {tag} {detail}\n")
    except Exception:
        pass


def _widget_desc(widget) -> str:
    """焦点追踪用：类名 + objectName，区分同名类"""
    if widget is None:
        return "None"
    return f"{type(widget).__name__}({widget.objectName() or '-'})"


# 也消耗未闭合的 [[...，避免在日志或数组中从每个 [[ 重扫到文末。
_PLACEHOLDER_CANDIDATE = re.compile(r"\[\[([^\]]*+)(\]\])?")


def placeholder_matches(text: str):
    if "[[" in text:
        for match in _PLACEHOLDER_CANDIDATE.finditer(text):
            if match[2]:
                yield match


def placeholder_names(text: str) -> list[str]:
    return [match[1] for match in placeholder_matches(text)]


def strip_placeholders(text: str) -> str:
    pieces = []
    pos = 0
    for match in placeholder_matches(text):
        pieces.append(text[pos:match.start()])
        pos = match.end()
    if not pos:
        return text
    pieces.append(text[pos:])
    return "".join(pieces)


def _qt_span_length(text: str, start: int, end: int) -> int:
    """按 Python 字符边界分段，限制长中文草稿转码的临时内存。"""
    units = 0
    while end - start > 16384:
        units += len(text[start : start + 16384].encode("utf-16-le", "surrogatepass")) // 2
        start += 16384
    return units + len(text[start:end].encode("utf-16-le", "surrogatepass")) // 2


def _qt_spans(text, spans):
    """顺序把不重叠的 Python 区间换成 Qt UTF-16 坐标，表情符号占两格。"""
    # ASCII 的 Python 和 Qt 坐标相同，长草稿无需切片和转码。
    if text.isascii():
        prev = 0
        for span in spans:
            if span[0] >= prev:
                yield span
                prev = span[1]
        return
    prev = offset = 0
    for start, end, value in spans:
        if start < prev:
            continue
        offset += _qt_span_length(text, prev, start)
        stop = offset + _qt_span_length(text, start, end)
        yield offset, stop, value
        prev, offset = end, stop


# 输入框「必然超过 maxHeight」的快速判据（见 _adjust_height_to_content）。
# 输入框 maxHeight=300、上下 padding 14，即最多容纳 286px 正文；字号 15px。
#
# ① 硬换行数 blockCount：行高取**最小可能值** 15px（字号 15 时不会更小），
#    286 / 15 ≈ 19 → 20 行 × 15px = 300px > 286px，必然溢出。
# ② 字符数：应对「一大段无换行」的粘贴（blockCount 恒为 1）。按最乐观排版
#    （窗口宽 4000px、单字符宽 0.35×15=5.25px）估算：每行最多 762 字符，
#    填满 286px 需 15 行（行高按 19px）→ 11430 字符；向上取 15000 留余量。
# 两条命中任一条即不再向 QTextDocument 要全量布局（doc.size() 对 50 万字符
# 要 4.5 秒，是长文本粘贴卡死的主因）。阈值偏大只损失一点性能，偏小会把
# 短短几行误钉到 300 高度（气泡下方大片空白）——宁可偏大。
_TALL_BLOCK_THRESHOLD = 20
_TALL_CHAR_THRESHOLD = 15000
_DRAFT_PROGRESSIVE_CHARS = 65536

# 粘贴纯文本超过该字符数 → 自动转为文本附件（input-context 引用）加入附件栏，
# 避免大段文本撑爆输入框、拖慢编辑与布局。按字符数而非字节数：中英文同尺度。
_PASTE_TEXT_ATTACH_CHARS = 10000

# ── inline 文件引用胶囊（QTextDocument 自定义对象）──────────────────
# Qt 用 U+FFFC（object replacement character）在文档里代表一个 inline object。
_FILE_MENTION_TYPE = QTextFormat.UserObject + 1
_OBJECT_REPLACEMENT = "\ufffc"
# 文件路径存在 charFormat 的自定义属性里（int key，见 QTextFormat.UserProperty）
_FILE_MENTION_PATH_PROP = QTextFormat.UserProperty + 1
_MEDIA_PATHS_PROP = 0x100005  # QTextFormat.UserProperty + 5，纯常量可在线安装

# ── 行内智能体提及（@名字，角色色）──
_ASSISTANT_MENTION_TYPE = QTextFormat.UserObject + 2
_ASSISTANT_MENTION_NAME_PROP = QTextFormat.UserProperty + 2
_ASSISTANT_MENTION_COLOR_PROP = QTextFormat.UserProperty + 3
_DEFAULT_ASSISTANT_COLOR = "#7C3AED"

# ── 行内命令与技能（/名字，命令色）──
# 与文件/助手胶囊同款机制：文档里占一个 U+FFFC，toPlainText() 展开回 "/名字"，
# 对发送链路的命令检测完全透明。
_COMMAND_MENTION_TYPE = QTextFormat.UserObject + 3
_COMMAND_MENTION_NAME_PROP = QTextFormat.UserProperty + 4


_SESSION_MENTION_TYPE = QTextFormat.UserObject + 4
_SESSION_ID_PROP = QTextFormat.UserProperty + 6
_SESSION_TITLE_PROP = QTextFormat.UserProperty + 7
_SESSION_INSTANCE_PROP = QTextFormat.UserProperty + 8
_session_instances = count()


class SessionLink(NamedTuple):
    session_id: str
    title: str

    @classmethod
    def from_format(cls, fmt):
        return cls(fmt.stringProperty(_SESSION_ID_PROP), fmt.stringProperty(_SESSION_TITLE_PROP))

    def make_format(self):
        fmt = QTextCharFormat()
        fmt.setObjectType(_SESSION_MENTION_TYPE)
        fmt.setProperty(_SESSION_ID_PROP, self.session_id)
        fmt.setProperty(_SESSION_TITLE_PROP, self.title)
        # 删除两个同名引用之间的空格时，Qt 不应把相同格式的两个对象合并为单一片段。
        fmt.setProperty(_SESSION_INSTANCE_PROP, next(_session_instances))
        fmt.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignTop)
        return fmt


def session_spans(text, refs):
    """只接受由编辑器记录、位置和原文仍相符的引用。不按标题反查会话。"""
    previous = 0
    for item in refs or ():
        if not isinstance(item, dict):
            continue
        start, sid, title = item.get("start"), item.get("session_id"), item.get("title")
        if not isinstance(start, int) or start < previous or not isinstance(sid, str) or not sid:
            continue
        if not isinstance(title, str) or not title or not text.startswith("@" + title, start):
            continue
        previous = start + 1 + len(title)
        yield start, previous, SessionLink(sid, title)


def _mention_basename(path: str) -> str:
    """兼容跨平台恢复的 Windows 路径，保留本机文件名中的合法反斜线。"""
    if path.startswith("\\\\") or (len(path) > 2 and path[1:3] == ":\\"):
        return ntpath.basename(path.rstrip("\\/"))
    return os.path.basename(path.rstrip(os.sep))


# ======== 输入框 placeholder 定时轮播 tips ========
# 空输入框只有一行高。窄窗口或大字号下用完整短句，避免提示的下半行被裁掉。
_COMPACT_TIPS = {
    "点回形针添加附件，也可以直接拖入文件": "拖入文件添加附件",
    "按 Enter 发送，Shift+Enter 换行": "Shift+Enter 换行",
    "输入框为空时，按 ↑ 找回上次输入": "按 ↑ 找回上次输入",
    "输入 @ 引用项目文件或历史会话": "@ 引用文件或会话",
    "在开头输入 / 查看可用命令": "输入 / 查看命令",
}
PLACEHOLDER_TIPS = list(_COMPACT_TIPS)

# 轮播间隔（毫秒）
_PLACEHOLDER_ROTATE_INTERVAL_MS = 15000

# detail 参数同步防抖窗口（毫秒）。T-014 从 100 收到 50：真窗实测 detail 模式
# 按键到列表更新 P50 109ms，其中 100ms 是这个防抖；50ms 减半且仍合并连打。
# 提为模块常量便于 A/B 时一处改动。
_DETAIL_SYNC_DEBOUNCE_MS = 50

# ======== 输入框光晕 QPen 缓存 ========
# 外阴影和焦点环共用描边缓存，避免每帧重建画笔。
_HALO_PEN_CACHE: dict = {}


def _halo_pen(rgb: int, alpha: int) -> QPen:
    """按 (颜色 rgb, alpha) 取缓存 QPen；未命中则新建并存入。

    QPen 在 drawRoundedRect 期间不被修改，可跨多次 paintEvent 复用。
    """
    key = (rgb, alpha)
    pen = _HALO_PEN_CACHE.get(key)
    if pen is None:
        c = QColor()
        c.setRgb(rgb)
        c.setAlpha(alpha)
        pen = QPen(c, 1)
        pen.setCosmetic(True)
        pen.setJoinStyle(Qt.RoundJoin)
        _HALO_PEN_CACHE[key] = pen
    return pen


class _ImageSave(threading.Event):
    """记录待写文件，切换草稿后只等待仍在使用的图片。"""

    def __init__(self, path: str):
        super().__init__()
        self.path = path


class SendableTextEdit(TextEdit):
    _suggestion_candidate = ""
    _suggestion_text = ""
    _suggestion_layout = None
    _suggestion_box = None
    _hint_motion: QVariantAnimation | None = None
    _suggestion_close = None
    _suggestion_hint = True
    _suggestion_enter_held = False

    # 默认文案属于控件类。只保存轮播选择，热重载时现有控件也能读到新文案。
    _DEFAULT_INPUT_TIP = "输入消息，按 @ 引用项目文件"
    sendMessageRequested = pyqtSignal()
    sendMessageInverseRequested = pyqtSignal()  # Ctrl+Enter 发送：繁忙时恒为设置项的另一行为
    stopMessageRequested = pyqtSignal()
    clearRequested = pyqtSignal()
    newSessionRequested = pyqtSignal()
    historyUpRequested = pyqtSignal()
    historyDownRequested = pyqtSignal()
    agentChanged = pyqtSignal(str)
    slashTriggered = pyqtSignal(str)  # 检测到 / 触发，携带查询文本
    slashDismissed = pyqtSignal()  # / 触发结束
    slashShowHint = pyqtSignal(str, str)  # cmd_name, selected_display_type
    atTriggered = pyqtSignal(str)  # 检测到 @ 触发，携带查询文本
    atDismissed = pyqtSignal()  # @ 触发结束
    fileMentionConfirmed = pyqtSignal(str)  # @路径 + 空格确认：携带绝对路径，供上层登记附件
    imagePreviewRequested = pyqtSignal(str)
    imageReferenceReplaced = pyqtSignal(str, str)
    files_dropped = pyqtSignal(list)  # list[str] 拖入/粘贴的文件路径
    paste_image_saved = pyqtSignal(str)  # 粘贴图片后台落盘完成（跨线程刷新附件芯片用）
    historyPositionChanged = pyqtSignal(int, int)  # 回看位置（1 为最近一条，0 为退出）、总数
    enteringHistoryMode = pyqtSignal()  # 即将进入历史浏览模式（main_widget 需保存当前附件）
    historyAttachmentsRestored = pyqtSignal(list)  # 恢复附件路径列表
    historyModeExited = pyqtSignal()  # 退出历史浏览模式（main_widget 从备份恢复附件）
    attachmentsRemoved = pyqtSignal(list)  # list[str] 正文中被用户删除的 [[basename]] 引用名
    # 复用 _on_text_changed 已取的 toPlainText 快照，供上层草稿缓存等消费
    # object 保留不可变 str 的引用，避免每键经 QString 往返复制全文。
    draftTextChanged = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._initializing = True
        self._adjusting_height = False
        self._is_stop_mode = False
        self._glow_effect = None

        # ⚠️ 状态属性前置区 —— 必须在 textChanged 连接（下方）之前初始化
        #
        # 以下属性全部会被 textChanged 的槽函数（_on_text_changed /
        # _on_slash_trigger_check / _on_at_trigger_check）读取。而 textChanged
        # 在信号连接完成的那一刻起就可能被触发：PlaceholderHighlighter 构造时的
        # rehighlight、样式应用、文档初始化等都会让 Qt 发出内容变更信号。
        # 一旦属性晚于连接初始化，就会在构造期间炸 AttributeError
        # （'_SendableTextEdit' object has no attribute 'xxx'）。
        # 因此这里集中声明，后续各功能区只保留注释、不再重复赋值。
        self._ime_composing = False  # IME 输入法组合状态
        self._slash_trigger_pos = -1  # / 触发位置
        self._at_trigger_pos = -1  # @ 触发位置
        self._collapsing_mention = False  # 正在把 @路径 折叠为胶囊（阻止 textChanged 重入）
        self._setting_history_text = False  # 正在 _set_history_text 中，阻止 _on_text_changed 误触发 reset
        self._suppress_slash_trigger = False  # 切换历史时临时阻止 / 触发
        # 文本 → 附件 反向同步（详见 _sync_placeholder_removals）
        self._last_placeholder_names: list[str] = []  # 上一次文本里的 [[...]] 快照
        self._media_paths = []
        self._media_aliases = {}
        self._media_base = None
        self._registering_files = False
        self._syncing_attachments = False  # 程序化改文本中：只校准快照，不上报删除
        self._sync_attachments_enabled = True  # 总开关：批量流程整体暂停反向同步

        # 🛡️ R1：粘贴图片异步保存的进行中集合（threading.Event，发送前等待就绪）
        self._pending_image_saves: list = []
        self._pending_saves_lock = threading.Lock()
        # 防重入：嵌套 QEventLoop 等待期间用户再次触发发送（递归进入 wait）
        self._waiting_image_saves: bool = False
        # 并发信号量：限制 PNG 编码线程数（大图 64MB 驻留 × N 线程，R1-R2）
        self._paste_save_semaphore = threading.Semaphore(2)

        # ⚠️ 必须先于 textChanged.connect 初始化：
        # _on_slash_trigger_check → _schedule_detail_sync() 会读 _detail_sync_timer；
        # _on_text_changed → _reset_history_mode 分支会读 _history_index/_history_list。
        # QTimer 占位为 None，下方原位置再创建实例（依赖 self 的 QObject 父对象）。
        self._detail_sync_timer: Optional[QTimer] = None
        self._history_list: list = []  # 最近输入历史（最新在前）
        self._history_index: int = -1  # -1 = 不在浏览模式
        self._history_working_line: str = ""  # 进入历史模式时保存的当前输入（退出时恢复）
        # 卡片引用前置：_on_slash_trigger_check → _get_card() 会读 _command_card_ref
        self._command_card_ref = None
        self._file_mention_card_ref = None
        self.mention_workdir = None

        if _IME_TRACE_ENABLED:
            # 焦点抖动是「输入法被反复重置成英文」的头号来源：全应用监听一次
            app = QApplication.instance()
            if app is not None:
                app.focusChanged.connect(self._trace_focus_changed)

        self._setup_glow_effect()
        self._apply_input_style()
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        install_fast_wheel(self, step_ratio=1.0, native_scrollbar=False)
        self._team_recipient = ""
        self._input_tip = ""
        self._fit_input_tip()
        self.setAcceptRichText(False)
        self.setLineWrapMode(TextEdit.WidgetWidth)
        self.setAcceptDrops(True)
        self.setMinimumHeight(44)
        self.setMaximumHeight(300)
        self.setFixedHeight(44)

        self._agent_combo = ComboBox(self)
        self._agent_combo.setFixedSize(75, 28)
        self._apply_agent_combo_style()
        self._agent_combo.currentTextChanged.connect(self._on_agent_changed)

        self.send_btn = SendStopButton(self)
        self.send_btn.setToolTip("发送（Enter）")
        install_hover_tooltip(self.send_btn)
        self.send_btn.clicked.connect(self._on_send_click)
        self.send_btn.set_send_enabled(False)

        self._plain_snapshot = None
        self._session_refs = []
        self._checked_placeholder_text = None
        self._redo_available = False
        self._restored_span = None
        self.redoAvailable.connect(self._on_redo_available)
        # 空文档先不挂语法高亮器，否则回填普通日志时 Qt 也会逐行回调 Python。
        self._placeholder_highlighter = None
        doc = self.document()
        assert doc is not None
        doc.contentsChange.connect(self._track_plain_edit)
        self.textChanged.connect(self._on_text_changed)
        # 草稿缓存复用 _on_text_changed 已取的 toPlainText 快照，避免每键多次全文拷贝
        self.textChanged.connect(self._on_slash_trigger_check)
        self.textChanged.connect(self._on_at_trigger_check)
        # 先让历史、命令和 @ 卡片处理本次编辑，再决定能否恢复影子。
        self.textChanged.connect(self._sync_suggestion_visibility)

        self._setup_keyboard_shortcuts()

        # inline 文件引用胶囊：注册自定义对象处理器
        # ⚠️ 必须持有强引用（self._file_mention_object），否则被 GC 后
        #    文档布局拿到悬空指针，绘制时直接崩溃。
        self._file_mention_object = FileMentionObject()
        self.document().documentLayout().registerHandler(_FILE_MENTION_TYPE, self._file_mention_object)
        self.document().documentLayout().registerHandler(_SESSION_MENTION_TYPE, self._file_mention_object)
        # 助手提及胶囊（@ 智能体角色）同款强引用要求
        self._assistant_mention_object = AssistantMentionObject()
        self.document().documentLayout().registerHandler(_ASSISTANT_MENTION_TYPE, self._assistant_mention_object)
        # 命令胶囊（/ 命令名）同款强引用要求
        self._command_mention_object = CommandMentionObject()
        self.document().documentLayout().registerHandler(_COMMAND_MENTION_TYPE, self._command_mention_object)
        # 命令 token 折叠防重入：折叠内部的 insertText 会同步触发
        # textChanged → _on_slash_trigger_check 重入，无标志会递归
        self._collapsing_command = False

        # detail 参数同步防抖（参考 / 命令触发节流：合并快速敲键 + IME 保护）
        # 值选择模式（枚举列表）每次 textChanged 都会触发 _sync_detail_params →
        # update_active_params → _refresh_value_list 重建全部 widget。打拼音时
        # 每敲一个字母 textChanged 就触发一次重建，打断输入法且浪费性能。
        # 统一 50ms 防抖：快速敲键期间只执行最后一次过滤/渲染。
        # 前置属性区已声明 self._detail_sync_timer = None 占位；此处创建实例。
        self._detail_sync_timer = QTimer(self)
        self._detail_sync_timer.setSingleShot(True)
        self._detail_sync_timer.timeout.connect(self._on_detail_sync_timeout)

        # 卡片选中项：供 execute() 按选中类型执行
        self._card_selected_name: Optional[str] = None
        self._card_selected_type: Optional[str] = None  # display_type: command/prompt/agent/skill

        # 节流相关：/ 命令触发
        self._slash_throttle_timer = QTimer(self)
        self._slash_throttle_timer.setSingleShot(True)
        self._slash_throttle_timer.timeout.connect(self._on_slash_throttle_timeout)
        self._pending_slash_query = None  # None 表示无待发射 query
        self._last_slash_trigger_time = 0  # 上次触发时间（毫秒）
        self._slash_trigger_count = 0  # 快速触发计数

        # 节流相关：@ 文件提及触发（与 / 共用逻辑，分开状态独立追踪）
        self._at_throttle_timer = QTimer(self)
        self._at_throttle_timer.setSingleShot(True)
        self._at_throttle_timer.timeout.connect(self._on_at_throttle_timeout)
        self._pending_at_query = None  # None 表示无待发射 query（空字符串也是合法 query）
        self._last_at_trigger_time = 0  # 上次 @ 触发时间（毫秒）
        self._at_trigger_count = 0  # @ 快速触发计数（保留用于兼容）

        # _history_list / _history_index / _history_working_line 见顶部状态属性前置区
        #
        # 普通文件按胶囊快照反向同步；媒体独立于文本，不参与占位符计数。

        # placeholder 定时随机切换 tips
        self._placeholder_tip_timer = QTimer(self)
        self._placeholder_tip_timer.setInterval(_PLACEHOLDER_ROTATE_INTERVAL_MS)
        self._placeholder_tip_timer.timeout.connect(self._rotate_placeholder_tip)

        # 使用 QTimer.singleShot(0, ...) 在事件循环启动后重置初始化标志
        QTimer.singleShot(0, self._finish_initialization)

    def refresh_live(self, *, undo):
        """在原输入控件上重新计算布局和主题，不触发初始化、发消息或重新绑定快捷键。"""
        undo.callback(self._agent_combo.setStyleSheet, self._agent_combo.styleSheet())
        self.refresh_style()
        self._apply_send_btn_style()
        # 旧草稿的行内对象尺寸由 QTextDocument 缓存，重新排版不改正文或撤销栈。
        doc = self.document()
        if (
            self._last_placeholder_names
            or getattr(self, "_draft_has_at", False)
            or doc.characterAt(0) == _OBJECT_REPLACEMENT
        ):
            doc.markContentsDirty(0, doc.characterCount())

    def _apply_send_btn_style(self):
        """发送和停止共用自绘控件，颜色由 SendStopButton.paintEvent 按当前主题读取。"""
        self.send_btn.update()

    def _finish_initialization(self):
        """初始化完成后重置标志，允许高度调整"""
        self._initializing = False
        self._adjust_height_to_content(initial=True)

    def set_team_recipient(self, name: str) -> None:
        """成员输入框固定显示收件人，离队时恢复随机提示。"""
        if name == self._team_recipient:
            return
        self.dismiss_suggestion()
        self._team_recipient = name
        if name:
            self._placeholder_tip_timer.stop()
            self._fit_input_tip()
        else:
            self._input_tip = random.choice(PLACEHOLDER_TIPS)
            self._fit_input_tip()
            if self.isVisible() and not self.hasFocus():
                self._placeholder_tip_timer.start()

    def _rotate_placeholder_tip(self):
        """定时随机切换 placeholder tips (QTimer 15s 触发 random.choice)"""
        if not self.hasFocus() and not self._team_recipient and self.document().isEmpty():
            self._input_tip = random.choice(PLACEHOLDER_TIPS)
            self._fit_input_tip()

    def can_suggest(self, *, allow_draft=False) -> bool:
        return (
            (allow_draft or self.document().isEmpty())
            and self.isEnabled()
            and not self.isReadOnly()
            and not getattr(self, "_is_stop_mode", False)
            and not self._ime_composing
            and not self._team_recipient
            and self._history_index < 0
            and not any(card and card.is_card_visible for card in (self._get_card(), self._get_file_mention_card()))
        )

    def dismiss_suggestion(self, *, dismissed=False):
        if self._suggestion_close is not None:
            self._suggestion_close(dismissed=dismissed)

    def set_suggestion_text(self, text: str):
        # 新收到一条推荐时一并恢复「按 Tab 采纳」胶囊提示（之前采纳过的标志不应泄漏给下一批）。
        fresh = text and text != self._suggestion_candidate
        self._suggestion_candidate = text
        self._sync_suggestion_visibility()
        # 只在收到新推荐时强调一次，按键确认、撤销、输入法切换都无需等待或重播。
        if fresh and self._suggestion_box and self.isVisible() and Animations.motion_enabled():
            if self._hint_motion is None:
                self._hint_motion = QVariantAnimation(self)
                self._hint_motion.valueChanged.connect(self._update_suggestion_hint)
            if not self._hint_motion.state():
                retarget(self._hint_motion, 0, 1, duration=Animations.HOVER_MS, curve=Animations.EASE_HOVER)

    def _update_suggestion_hint(self):
        if self._suggestion_box:
            box = self._suggestion_box[2].toAlignedRect()
            self.viewport().update(box.adjusted(-1, -1, 1, 1))

    def _sync_suggestion_visibility(self):
        # 推荐归属当前轮次，输入、采纳和撤销只改变可见性，不修改候选或草稿。
        text = self._suggestion_candidate
        if text and not self.can_suggest():
            text = ""
        if self._suggestion_text != text:
            self._suggestion_hint = True
            self._suggestion_text = text
            self._fit_input_tip()
            self._adjust_height_to_content()
            self.viewport().update()

    def _suggestion_wrap_width(self) -> int:
        cursor = self.cursorRect()
        margin = int(self.document().documentMargin())
        width = self.viewport().width() - (cursor.right() + 1) - margin
        if self.send_btn.parent() is self and self.send_btn.isVisible():
            width = min(width, self.send_btn.x() - self.viewport().x() - (cursor.right() + 1) - 6)
        return max(1, width)

    def _suggestion_hint_box(self) -> tuple[str, QFont, QRectF] | None:
        """计算「按 Tab 采纳」胶囊的位置与盒尺寸。长推荐放不下时移到文字下方另起一行，绝不静默丢弃。"""
        layout = self._suggestion_layout
        if not layout or not layout.lineCount() or not self._suggestion_text:
            return None
        font = self.font()
        font.setPixelSize(max(10, self.fontMetrics().height() * 2 // 3))
        hint = "按 Tab 采纳"
        text_w = QFontMetrics(font).horizontalAdvance(hint)
        width = text_w + 14
        line = layout.lineAt(layout.lineCount() - 1)
        margin = self.document().documentMargin()
        wrap_width = self._suggestion_wrap_width()
        left_in_row = line.naturalTextWidth() + 6
        if left_in_row + width <= wrap_width:
            box = QRectF(line.x() + left_in_row, line.y(), width, line.height())
        else:
            x = line.x()
            if line.y() == layout.lineAt(0).y():
                x = margin
            y = layout.boundingRect().bottom() + 4.0
            box = QRectF(x, y, width, line.height())
        return hint, font, box

    def _layout_suggestion(self):
        # 独立排版，不改文档、光标、撤销栈或草稿。窄窗口也能看全采纳的内容与胶囊提示。
        cursor = self.cursorRect()
        x = cursor.right() + 1
        width = self._suggestion_wrap_width()
        layout = QTextLayout(self._suggestion_text, self.font())
        options = QTextOption()
        options.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(options)
        layout.setCacheEnabled(True)
        layout.beginLayout()
        y = cursor.y()
        while (line := layout.createLine()).isValid():
            line.setLineWidth(max(1, width))
            line.setPosition(QPointF(x, y))
            y += line.height()
        layout.endLayout()
        self._suggestion_layout = layout
        self._suggestion_box = self._suggestion_hint_box()

    def _paint_suggestion_hint(self, painter):
        info = self._suggestion_box
        if not info:
            return
        hint, font, box = info
        painter.setRenderHint(QPainter.Antialiasing)
        motion = self._hint_motion
        level = motion.currentValue() if motion and motion.state() else 1.0
        accent = qcolor_from_token(Colors.TEXT_ACCENT)
        accent.setAlpha(round(8 + 14 * level))
        painter.setBrush(accent)
        accent.setAlpha(round(25 + 37 * level))
        painter.setPen(QPen(accent, 1))
        painter.drawRoundedRect(box, 6, 6)
        # 文字单独设笔，不能沿用低透明度的描边，否则 Tab 提示几乎看不见。
        painter.setPen(qcolor_from_token(Colors.INPUT_TEXT))
        painter.setOpacity(0.7 + 0.16 * level)
        painter.setFont(font)
        painter.drawText(box, Qt.AlignCenter, hint)

    def paintEvent(self, event):
        super().paintEvent(event)
        layout = self._suggestion_layout
        if not layout or not layout.lineCount() or not self.document().isEmpty():
            return
        painter = QPainter(self.viewport())
        painter.setPen(qcolor_from_token(Colors.TEXT_MUTED))
        layout.draw(painter, QPointF())
        if self._suggestion_hint:
            self._paint_suggestion_hint(painter)
        painter.end()

    def _fit_input_tip(self) -> None:
        if self._suggestion_text:
            self.setPlaceholderText("")
            self._layout_suggestion()
            return
        self._suggestion_layout = self._suggestion_box = None
        if self._hint_motion is not None:
            self._hint_motion.stop()
        metrics = self.fontMetrics()
        available = max(0, self.viewport().width() - int(2 * self.document().documentMargin()) - 2)
        if self._team_recipient:
            text = metrics.elidedText(f"发给 {self._team_recipient} 的消息…", Qt.ElideMiddle, available)
        else:
            tip = getattr(self, "_input_tip", "")
            text = tip if tip in PLACEHOLDER_TIPS else self._DEFAULT_INPUT_TIP
            if metrics.horizontalAdvance(text) > available:
                text = _COMPACT_TIPS.get(text, "输入消息，@ 引用文件")
                if metrics.horizontalAdvance(text) > available:
                    text = metrics.elidedText("输入消息", Qt.ElideRight, available)
        if self.placeholderText() != text:
            self.setPlaceholderText(text)

    def set_command_card(self, card):
        """注入命令卡片引用（由 main_widget 创建并注册）"""
        self._command_card_ref = card
        card.commandSelected.connect(self._on_command_selected)
        if hasattr(card, "categorySelected"):
            card.categorySelected.connect(self._on_category_selected)
        card.parameterSelected.connect(self._on_parameter_selected)
        card.parameterDeselected.connect(self._on_parameter_deselected)
        card.parameterValueSelected.connect(self._on_param_value_selected)
        card.dismissed.connect(self._on_card_dismissed)

    def _get_card(self):
        """获取命令卡片引用"""
        return self._command_card_ref

    def set_file_mention_card(self, card):
        """注入文件提及卡片引用（由 main_widget 创建并注册）"""
        self._file_mention_card_ref = card
        card.dismissed.connect(self._cancel_at_throttle)
        # 目录进/退联动：卡片浏览层变化 → 同步输入框 @ 后文本（如 "src/sub/"）
        card.browseChanged.connect(self.set_at_query)

    def _get_file_mention_card(self):
        """获取文件提及卡片引用"""
        return self._file_mention_card_ref

    def set_at_query(self, text: str):
        """@ 卡片目录浏览联动：把 @ 后到光标的文本替换为指定值

        FileMentionCard 进入/退出目录时经 browseChanged 驱动（参数如 "src/sub/"；
        退回根层为 ""）。文本变化经 textChanged → _on_at_trigger_check →
        atTriggered 闭环回卡片（尾缀 / 语义 = 浏览该层），双向同步且幂等。
        """
        if self._at_trigger_pos < 0:
            return
        at_pos = self._at_trigger_pos
        cursor = self.textCursor()
        end = max(cursor.position(), at_pos + 1)
        cursor.setPosition(at_pos + 1)
        cursor.setPosition(end, QTextCursor.KeepAnchor)
        cursor.insertText(text)
        # insertText 后光标已停在插入文本之后，与 @ 卡片高亮区间保持一致
        self.setTextCursor(cursor)

    def _on_slash_trigger_check(self):
        """检测 / 触发——仅在开头（位置0）的 / 触发命令卡片，支持节流

        扩展逻辑：
        - `/cmd`（无空格）→ 列表模式（原行为）
        - `/cmd `（有空格，且 cmd 是已知命令）→ detail 模式（显示参数提示）
        - `/xxx `（有空格，但 xxx 不是已知命令）→ 关闭卡片
        """
        # IME 组合输入中跳过检测，避免打断中文输入法
        if self._ime_composing:
            return

        # 历史浏览模式下，如果当前历史项以 / 开头，阻止命令卡片触发
        if self._suppress_slash_trigger or self._setting_history_text:
            self._suppress_slash_trigger = False
            card = self._get_card()
            if card and card.is_card_visible:
                card.dismiss()
                self.slashDismissed.emit()
            return

        # 只为已经打开的参数面板调度一次，普通正文不启动防抖计时器。
        card = self._get_card()
        if card and getattr(card, "is_detail_mode", False):
            self._schedule_detail_sync()
        try:
            # 普通正文不用展开胶囊，也不用从首段逐个计算光标偏移。
            first = self.document().characterAt(0)
            # 命令只在首段有效。光标已跨段时无需逐块换算偏移；文件和助手
            # 胶囊也不会展开成 / 命令，不再为它们重复展开整份草稿。
            cursor = self.textCursor()
            # 回填草稿时 Qt 先把光标放在 / 前面。此时没有键入查询，
            # 不应打开全量命令列表，让回车误选第一项。
            possible = (
                cursor.position() > 0
                and cursor.blockNumber() == 0
                and (first == "/" or (first == _OBJECT_REPLACEMENT and self._command_mention_at(0) is not None))
            )
            text = self.toPlainText() if possible else ""
            if not text.startswith("/"):
                # 没有在开头
                self._cancel_slash_throttle()
                if card and card.is_card_visible:
                    card.dismiss()
                    self.slashDismissed.emit()
                self._slash_trigger_pos = -1
                return

            cursor_pos = self._plain_offset_from_doc(self.textCursor().position())
            if cursor_pos < 0 or cursor_pos > len(text):
                return
            query = text[1:cursor_pos] if cursor_pos > 1 else ""

            # 换行符 → 关闭
            if "\n" in query:
                self._cancel_slash_throttle()
                if card and card.is_card_visible:
                    card.dismiss()
                    self.slashDismissed.emit()
                self._slash_trigger_pos = -1
                return

            # 空格 → 检查是否是已知命令或技能后跟参数
            if " " in query:
                cmd_name = query.split(" ", 1)[0]
                # 与候选列表共用分类语法，中文别名和 type: 组合后也允许继续输入。
                if parse_type_filter(cmd_name.lower())[0]:
                    self._slash_trigger_pos = 0
                    self._apply_slash_throttle(query)
                    return

                self._cancel_slash_throttle()
                # 🚀 性能优化：已处于同一命令的 detail 模式时跳过
                # 避免每次敲键都触发 get_skill_by_name（扫描文件系统）和 signal 发射
                card = self._get_card()
                if card and card.is_detail_mode and card.detail_cmd_name == cmd_name:
                    return

                from ..dependencies import command_parser
                from ..dependencies import base_resources

                # 解析后缀：如 "tdd-skill" → base="tdd", type="skill"
                raw_cmd, suffix_type = command_parser.CommandManager.parse_suffixed_name(cmd_name)

                # ── 确定实际匹配的「真名」：按实际匹配来源选择 ──
                # 不能用 raw_cmd or cmd_name 一刀切——当技能名恰好以 -skill/-prompt/-cmd/-agent
                # 结尾时，raw_cmd 会把真名"my-skill"截断为"my"，导致后续 show_command_detail
                # 用错误的名字查不到技能，参数卡片不弹出。
                #
                # ★ 关键修复：用 has_command（精确匹配，不剥后缀）代替 is_known_command_name
                # （它会内部剥后缀），避免 display_name 后缀导致 check_name 传入带后缀的假名，
                # 使 show_command_detail 在命令字典中找不到条目而直接 return 不显示参数。
                cmd_mgr = command_parser.CommandManager.get_instance()
                exact_match = cmd_mgr.has_command(cmd_name) or bool(base_resources.get_skill_by_name(cmd_name))
                raw_match = (
                    not exact_match
                    and raw_cmd
                    and raw_cmd != cmd_name
                    and (cmd_mgr.has_command(raw_cmd) or bool(base_resources.get_skill_by_name(raw_cmd)))
                )

                if exact_match or raw_match:
                    # 已知命令/技能 + 参数 → 切换到 detail 模式
                    # 手打的命令名折叠成行内命令（幂等；已折叠则 no-op）
                    self._collapse_command_token()
                    self._slash_trigger_pos = 0
                    # check_name：精确匹配用原 cmd_name（防止真名含后缀被截断），
                    # 只有 raw_cmd 才匹配时用 raw_cmd（处理 display_name 后缀如"tdd-prompt"→"tdd"）
                    check_name = cmd_name if exact_match else raw_cmd

                    # 传入当前选中项的 display_type（供 show_command_detail 显示对应类型的 hint）
                    # 优先使用 _on_command_selected 中由卡片传来的精确类型（_card_selected_type），
                    # 避免 card._current_selected_type 在未导航时仍是首个命令条目的类型而误判。
                    # 同时用 _card_selected_name 做名称匹配校验，防止上次选择残留的类型泄漏。
                    if suffix_type:
                        # 用户手工输入了后缀（如 -prompt），类型由后缀精确决定
                        selected_type = suffix_type
                    elif self._card_selected_name == check_name and self._card_selected_type:
                        selected_type = self._card_selected_type
                    else:
                        selected_type = card._current_selected_type if card else ""
                    self.slashShowHint.emit(check_name, selected_type)
                    self._schedule_detail_sync()
                else:
                    # 未知命令/技能 + 参数 → 关闭
                    if card and card.is_card_visible:
                        card.dismiss()
                        self.slashDismissed.emit()
                    self._slash_trigger_pos = -1
                return

            # 无空格 → 列表模式（使用节流）
            self._slash_trigger_pos = 0
            self._apply_slash_throttle(query)
        except Exception:
            pass

    # 第一次 / 等当前编辑事件完成再弹出，后续输入合并在同一窗口内。
    # 连续输入不重启计时，避免长按按键时一直等到松手才更新。
    _COMPLETION_INTERVAL_MS = 32

    def _apply_slash_throttle(self, query: str):
        if query == self._pending_slash_query:
            return
        first = self._pending_slash_query is None
        self._pending_slash_query = query
        if not self._slash_throttle_timer.isActive():
            self._slash_throttle_timer.start(0 if first else self._COMPLETION_INTERVAL_MS)

    def _on_slash_throttle_timeout(self):
        """节流定时器超时：发射最终的 query"""
        if self._slash_trigger_pos >= 0:
            self.slashTriggered.emit(self._pending_slash_query)

    def _cancel_slash_throttle(self):
        """取消节流定时器"""
        self._slash_throttle_timer.stop()
        self._pending_slash_query = None
        self._slash_trigger_count = 0

    # ==================== @ 文件提及节流 ====================

    def _apply_at_throttle(self, query: str):
        """首次 @ 立即弹出，后续输入与命令列表使用相同节奏。"""
        # 连续输入相同 query（如按方向键/退格到原位置）→ 跳过
        # 注意：初始 _pending_at_query = None，此时空字符串 query = "" 是合法首次触发
        if self._pending_at_query is not None and query == self._pending_at_query:
            return

        if self._at_trigger_pos < 0:
            return

        self._pending_at_query = query

        # 卡片尚未显示 = 用户正在等列表出现 → 立即发射，不进防抖窗口
        file_card = self._get_file_mention_card()
        if file_card is None or not file_card.is_card_visible:
            self._at_throttle_timer.stop()
            self.atTriggered.emit(query)
            return

        if not self._at_throttle_timer.isActive():
            self._at_throttle_timer.start(self._COMPLETION_INTERVAL_MS)

    def _on_at_throttle_timeout(self):
        """@ 节流定时器超时：发射最终的 query"""
        if self._at_trigger_pos >= 0:
            self.atTriggered.emit(self._pending_at_query)

    def _cancel_at_throttle(self):
        """取消 @ 节流定时器"""
        self._at_throttle_timer.stop()
        self._pending_at_query = None

    # ==================== @ 文件提及触发检测 ====================

    def _on_at_trigger_check(self):
        """检测 @ 触发——在文本中任意位置的 @ 触发文件提及卡片

        规则：
        - @ 必须处于单词边界（前面是空格/换行/制表符/文本开头）
        - query = @ 到光标之间的文本（不含换行）
        - 若 query 含换行 → 关闭卡片
        - 若 @ 前后无合法 query 区间 → 关闭卡片
        - IME 组合输入中跳过检测，避免打断中文输入法
        """
        if self._ime_composing:
            return
        # textChanged 先更新草稿快照。没有 @ 且无待关闭的提及时，不必再复制整段文字。
        if not getattr(self, "_draft_has_at", True) and self._at_trigger_pos < 0:
            card = self._get_file_mention_card()
            if not (card and card.is_card_visible):
                return
        if self._collapsing_mention:
            # 折叠自身引发的 textChanged：此时 @ 已被胶囊替换，重扫只会误判
            return

        try:
            cursor = self.textCursor()
            cursor_pos = cursor.position()
            # 段尾直接读取当前块，避免反复建立跨整段的选区。段中仍用 UTF-16 光标截取。
            if cursor.atBlockEnd():
                prefix = cursor.block().text()
            else:
                cursor.setPosition(cursor_pos)
                cursor.setPosition(cursor.block().position(), QTextCursor.KeepAnchor)
                prefix = cursor.selectedText()
            prefix = prefix.replace("\u2028", "\n").replace("\xa0", " ")
            marker = prefix.rfind("@")
            file_card = self._get_file_mention_card()

            if marker < 0 or (marker and prefix[marker - 1] not in " \n\t\r"):
                # 没有找到合法 @ → 关闭卡片
                self._cancel_at_throttle()
                self._at_trigger_pos = -1
                if file_card and file_card.is_card_visible:
                    file_card.dismiss()
                    self.atDismissed.emit()
                return

            query = prefix[marker + 1 :]

            # 换行 → 关闭
            if "\n" in query or "\r" in query:
                self._cancel_at_throttle()
                self._at_trigger_pos = -1
                if file_card and file_card.is_card_visible:
                    file_card.dismiss()
                    self.atDismissed.emit()
                return

            # 空白终止：@ 后的过滤词不允许包含空白。已完成的提及
            # （如胶囊展开的 "@助手名 "）之后的正文不应再触发补全
            # QTextCursor 以 UTF-16 计数，emoji 等字符在文档里占两格。
            at_pos = cursor_pos - len(query.encode("utf-16-le", "surrogatepass")) // 2 - 1
            if any(ch in query for ch in (" ", "\t", "\u3000")):
                # 空格即确认：@ 后文本是真实存在的路径时折叠成胶囊并登记附件
                # （与 /cmd 空格的 _collapse_command_token 对称），否则保持字面
                # 内部空格也可能属于文件名。仅在光标前是确认空白时解析路径，
                # 避免在「@名字 后续正文」的每次按键上访问工作区文件系统。
                if query.endswith((" ", "\t", "\u3000")):
                    self._collapse_file_mention_token(at_pos, cursor_pos, query)
                self._cancel_at_throttle()
                self._at_trigger_pos = -1
                if file_card and file_card.is_card_visible:
                    file_card.dismiss()
                    self.atDismissed.emit()
                return

            self._at_trigger_pos = at_pos
            # 使用节流发射（合并快速敲键，只发最后一次）
            self._apply_at_throttle(query)

        except Exception:
            pass

    def setPlainText(self, text: str) -> None:
        self._replace_text(text, tail=self._setting_history_text)

    def restore_draft_text(self, text: str) -> None:
        self._replace_text(text, tail=True)

    def _replace_text(self, text: str, *, tail: bool) -> None:
        """覆盖：写入前清空光标残留的 charFormat

        QTextEdit.setPlainText 内部用 control cursor 执行 insertText，新文本
        继承光标当前 charFormat。历史切换链路里光标常停在胶囊（U+FFFC）之后，
        charFormat 残留胶囊 objectType/属性 → 整段新文本的 fragment 被污染成
        「胶囊格式」；此后文档中只要再出现一枚真胶囊，重写版 toPlainText 的
        展开路径（_expand_mention_objects）就会把这段文字整体折叠成
        [[旧文件名]]——表现为切换历史输入后发送出去只剩附件路径、正文丢失
        （2026-10-13 排障，光标在胶囊尾时 objectType 残留复现）。
        """
        cursor = self.textCursor()
        cursor.clearSelection()
        cursor.setCharFormat(QTextCharFormat())
        self.setTextCursor(cursor)
        self._media_aliases.clear()
        self._media_base = None
        if text and len(text) >= 32768 and "\n" in text:
            self._restore_long_text(text, tail)
        else:
            super().setPlainText(text)

    @staticmethod
    def _shared_draft_suffix(doc, previous: str, text: str, keep: int, ends: list[int]) -> tuple[int, str] | None:
        """保留改写段后的完整段落。只试相邻两片，覆盖跨分片的短编辑，避免反复比较整篇。"""
        start = ends.index(keep) + 1 if keep else 0
        for end in ends[start : start + 2]:
            # 匹配开头的换行，旧稿中这段不能与已保留的前缀重叠。
            split = end - 1
            if end == len(text) or len(previous) - (len(text) - split) < keep:
                continue
            if previous.endswith(text[split:]):
                first = doc.findBlockByNumber(doc.blockCount() - text.count("\n", split))
                if first.isValid() and first.position() > 0:
                    return first.position() - 1, text[keep:split]
        return None

    def _ensure_draft_layout(self):
        layout = self.__dict__.get("_draft_layout")
        if layout is None:
            from .draft_layout import DraftLayout

            layout = self._draft_layout = DraftLayout(self)
        return layout

    def _restore_long_text(self, text: str, show_tail: bool) -> None:
        """逐段排版长草稿。历史和会话恢复后立即跳到文末，避免 Qt 一次重排全部段落。"""
        # 软换行和不换行空格在纯文本快照里会被规范化。可以按 Qt 段号分批显示，
        # 但不能用快照复用这些段落，否则再切到普通空格的草稿会带入旧格式。
        simple = not any(c in text for c in ("\ufdd0", "\ufdd1", _OBJECT_REPLACEMENT))
        plain = simple and "\u2028" not in text and "\xa0" not in text
        # 少数很长的段落同样会让 Qt 一次换行数千次。首屏和后续批次都按字符量限流。
        progressive = simple and not self._ime_composing and len(text) >= _DRAFT_PROGRESSIVE_CHARS
        ends = []
        start = 0
        while len(text) - start > 8192:
            newline = text.find("\n", start + 4096, start + 8192)
            if newline < 0:
                if progressive:
                    # 混有长行的日志无法按固定字符窗口切开，整篇交给按段号排版的路径。
                    ends.clear()
                    break
                super().setPlainText(text)
                return
            start = newline + 1
            ends.append(start)
        ends.append(len(text))
        doc = self.document()
        assert doc is not None
        undo_enabled = doc.isUndoRedoEnabled()
        had_undo = doc.isUndoAvailable()
        had_redo = doc.isRedoAvailable()
        # 历史翻页时长提示常共用完整前缀。只复用上次纯文本回填后未经编辑的段落，
        # 避免把用户新插的胶囊、字符格式或输入法预编辑串带到另一份草稿。
        keep = 0
        replacement = None
        snapshot = self._plain_snapshot
        if (
            not self._ime_composing
            and snapshot is not None
            and snapshot[0] is doc
            and snapshot[1] == doc.revision() == self.__dict__.get("_long_restore_revision")
        ):
            previous = snapshot[3]
            for end in ends[:-1]:
                if not previous.startswith(text[keep:end], keep):
                    break
                keep = end
            if plain and "\r" not in text and "\u2029" not in text:
                replacement = self._shared_draft_suffix(doc, previous, text, keep, ends)
        draft_layout = self.__dict__.get("_draft_layout")
        # 局部改写可以保留两侧的段落。整段重写尾部时，从已排版区开始才沿用旧进度。
        if draft_layout and draft_layout.tail_row:
            if not show_tail and not doc.begin().isVisible():
                keep = 0
                replacement = None
            elif replacement is None and text.count("\n", 0, keep) < draft_layout.tail_row:
                keep = 0
        if progressive and replacement is None and len(text) - keep >= _DRAFT_PROGRESSIVE_CHARS:
            self._ensure_draft_layout().replace(super().setPlainText, text, show_tail=show_tail)
            self._long_restore_revision = doc.revision() if plain else None
            return
        # 不替换 document，保留高亮器和胶囊处理器。输入监听器只收到完整草稿。
        with QSignalBlocker(self):
            if not keep and replacement is None:
                super().setPlainText(text[: ends[0]])
            doc.setUndoRedoEnabled(False)
            try:
                tail = QTextCursor(doc)
                if keep or replacement is not None:
                    self.setTextCursor(tail)
                    # 按换行定位，避免把 Python 的字符数当作 Qt 的 UTF-16 下标。
                    tail.setPosition(doc.findBlockByNumber(text.count("\n", 0, keep)).position())
                    if replacement is not None:
                        replace_end, changed = replacement
                        tail.setPosition(replace_end, QTextCursor.KeepAnchor)
                        tail.insertText(changed)
                        self.setTextCursor(QTextCursor(doc))
                        ends.clear()  # 两侧的段落都已在文档中。
                    else:
                        tail.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
                        tail.removeSelectedText()
                        ends = ends[ends.index(keep) :]
                else:
                    tail.movePosition(QTextCursor.End)
                layout = doc.documentLayout()
                assert layout is not None
                for start, end in pairwise(ends):
                    layout.blockBoundingRect(doc.lastBlock())
                    tail.insertText(text[start:end])
            finally:
                doc.setUndoRedoEnabled(undo_enabled)
                doc.setModified(False)
        self._long_restore_revision = doc.revision() if plain else None
        if had_undo:
            self.undoAvailable.emit(False)
        if had_redo:
            self.redoAvailable.emit(False)
        if show_tail and draft_layout and draft_layout.tail_row:
            self.moveCursor(QTextCursor.End)
        else:
            self.cursorPositionChanged.emit()
        self.textChanged.emit()

    def toPlainText(self) -> str:
        """返回纯文本，inline 文件胶囊展开为 ``[[basename]]`` 形式

        QTextDocument 用 U+FFFC 表示 inline object，``super().toPlainText()``
        会原样吐出 ``\\ufffc``，文件名信息就丢了。这里遍历 document 的 fragment
        把它还原成 ``[[basename]]``，从而 **对上层完全透明** —— 命令检测、@ 检测、
        输入历史、发送文本构建、附件反向同步等所有既有的 toPlainText() 调用点
        拿到的字符串与旧的「字面占位符」实现完全一致，无需任何改动。
        """
        return self._expand_mention_objects()

    def insert_quote(self, text: str) -> bool:
        """把外部内容以引用块追加到输入框（消息卡片右键「引用到对话框」）

        落成 Markdown 引用块（每行 ``> `` 前缀）而非独立 chip：引用与草稿同处
        一个文本光标，用户可直接编辑/删减；发送链路零改动，模型按引用语法即可
        识别边界。已有草稿时补空行追加到末尾，光标落在引用块之后供继续提问。
        空内容不插入，返回是否实际写入。
        """
        text = (text or "").strip("\n")
        if not text.strip():
            return False
        quoted = "\n".join(
            ("> " + line) if line.strip() else ">" for line in text.splitlines()
        )
        prefix = ""
        plain = self.toPlainText()
        if plain.strip():
            prefix = "\n" if plain.endswith("\n") else "\n\n"
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(f"{prefix}{quoted}\n\n")
        self.setTextCursor(cursor)
        self.setFocus()
        return True

    def _on_redo_available(self, available: bool):
        self._redo_available = available

    def _check_placeholder_start(self, doc: QTextDocument, pos: int, added: int, source: str | None) -> None:
        """只查变化区及两侧，覆盖删除中间字符、粘贴及撤销拼出 [[ 的情况。"""
        end = doc.characterCount() - 1
        if end < 2:
            return
        if added == 1 and doc.characterAt(pos) != "[":
            return
        if not added and (not pos or pos >= end or doc.characterAt(pos - 1) != "["):
            return
        if source is None:
            span = QTextCursor(doc)
            span.setPosition(max(0, pos - 1))
            span.setPosition(min(end, pos + added + 1), QTextCursor.KeepAnchor)
            source = span.selectedText()
        if "[[" in source:
            # rehighlight 自身也会发 textChanged，保留外层真实编辑的那一次。
            with QSignalBlocker(self):
                self._placeholder_highlighter = PlaceholderHighlighter(doc)

    def _track_plain_edit(self, pos: int, removed: int, added: int):
        """长草稿的小幅编辑只取变化段，无法安全映射的编辑由下一次读取重建。"""
        current = self.document()
        assert current is not None
        source = None
        layout = self.__dict__.get("_draft_layout")
        if layout is not None:
            # 高亮器初始化时会同步排版。先折起离屏段落，防止 Qt 将点击位置映射到未显示的行。
            layout.on_contents_change(current, pos, added)
            if not pos and not removed and added > 1 and added == current.characterCount():
                source = layout.loading_text
        if self._placeholder_highlighter is None:
            self._check_placeholder_start(current, pos, added, source)
        elif not pos and not added and current.isEmpty():
            # setPlainText 先清空再写入。此时解绑无需遍历旧段落。
            highlighter, self._placeholder_highlighter = self._placeholder_highlighter, None
            with QSignalBlocker(self):
                highlighter.setDocument(None)
            highlighter.deleteLater()
        # Qt 在撤销/重做的内容变化之后更新 redoAvailable 信号。最后一次重做
        # 此刻 isRedoAvailable() 已是 False，仍可从上一次信号辨别。
        restoring = added and (self._redo_available or current.isRedoAvailable())
        self._restored_span = (pos, pos + added) if restoring else None
        snapshot = self._plain_snapshot
        checked = self._checked_placeholder_text
        self._plain_snapshot = self._checked_placeholder_text = None
        # 仅复用整篇纯文本回填。分隔符和空格可能被 Qt 规范化，仍按文档原样回读。
        if source is not None and not any(ch in source for ch in ("\r", "\u2028", "\u2029", "\xa0")):
            self._session_refs = []
            self._plain_snapshot = (current, current.revision(), added - 1, source, None)
            return
        if snapshot is None or (removed and added) or not 0 < removed + added <= 256:
            return
        # 无胶囊时为 None，有胶囊时记录最后一个胶囊之后的纯文本字符数。
        doc, revision, end, text, plain_tail = snapshot
        if doc is None or doc is not current or doc.revision() != revision + 1:
            return
        new_end = end - removed + added
        if doc.characterCount() != new_end + 1 or pos + removed > end:
            return
        at_end = pos + removed == end
        # 中段只在 Qt 的 UTF-16 坐标与 Python 字符逐一对应时拼接。
        # 胶囊展开或含非 BMP 字符的草稿仍走完整读取；尾部保留专门的逆向换算。
        if not at_end and (plain_tail is not None or len(text) != end):
            return
        if removed and at_end:
            # 删除触及胶囊边界时，重新确认片段格式和占位符。
            if plain_tail is not None and removed >= plain_tail:
                return
            # Qt 按 UTF-16 单元计数。含非 BMP 字符时只反查被删的尾段，半个代理对则回读。
            cut = pos
            if plain_tail is not None or end != len(text):
                cut = len(text)
                while removed > 0 and cut:
                    cut -= 1
                    removed -= 2 if ord(text[cut]) > 0xFFFF else 1
                if removed:
                    return
            if plain_tail is not None:
                plain_tail -= len(text) - cut
            updated = text[:cut]
            self._plain_snapshot = (doc, doc.revision(), pos, updated, plain_tail)
            if checked is text and "]" not in text[cut:]:
                self._checked_placeholder_text = updated
            return
        inserted = ""
        if added:
            cursor = QTextCursor(doc)
            cursor.setPosition(pos)
            cursor.setPosition(pos + added, QTextCursor.KeepAnchor)
            inserted = cursor.selectedText()
            if _OBJECT_REPLACEMENT in inserted or "\ufdd0" in inserted or "\ufdd1" in inserted:
                return
            inserted = inserted.replace("\u2029", "\n")
            # 含胶囊时，展开路径会保留软换行和不换行空格。
            if plain_tail is None:
                inserted = inserted.replace("\u2028", "\n").replace("\xa0", " ")
            else:
                plain_tail += len(inserted)
        if not at_end:
            # 中段的普通文字也可能改变 [[文件名]]，不能沿用附件同步标记。
            updated = "".join((text[:pos], inserted, text[pos + removed :]))
            self._plain_snapshot = (doc, doc.revision(), new_end, updated, None)
            return
        updated = text + inserted
        self._plain_snapshot = (doc, doc.revision(), new_end, updated, plain_tail)
        # 仅增删文末时，只有改动右括号才可能增减完整的 [[...]]。
        # 只沿用确实做过附件同步的快照，信号阻塞和输入法组合期间不能跳过补查。
        if checked is text and "]" not in inserted:
            self._checked_placeholder_text = updated

    @staticmethod
    def _object_blocks(doc, raw):
        """按块跳过纯文本。字符串区间仅用于切片，所有编辑位置仍由 Qt 片段提供。"""
        start = index = 0
        while (pos := raw.find(_OBJECT_REPLACEMENT, start)) >= 0:
            left = max(start, raw.rfind("\u2029", start, pos) + 1)
            index += raw.count("\u2029", start, left)
            end = raw.find("\u2029", pos)
            yield left, end if end >= 0 else len(raw), doc.findBlockByNumber(index)
            if end < 0:
                break
            index += 1
            start = end + 1

    def _expand_mention_objects(self) -> str:
        """把文档中的 inline 胶囊展开为纯文本

        文件胶囊 → ``[[basename]]``；助手胶囊 → ``@名字``（保留 @ 前缀，
        发送链路的 @提及检测依赖它）。
        """
        # 原始正文保留不换行空格、软换行。Qt 用 U+2029 分段，表格和
        # 文本框边界也各占一个块分隔符。只有含对象的块需要跨 Qt 读取格式。
        doc = self.document()
        snapshot = self._plain_snapshot
        if snapshot is not None and snapshot[0] is doc and snapshot[1] == doc.revision():
            return snapshot[3]
        self._plain_snapshot = None
        self._session_refs = []
        raw = doc.toRawText().replace("\ufdd0", "\u2029").replace("\ufdd1", "\u2029")
        # 只从 Qt 拷贝一次全文。无对象时遵守 QTextEdit.toPlainText 的空格和换行语义；
        # 有胶囊时保持原始软换行和不换行空格，避免额外构建一份随即丢弃的纯文本。
        if _OBJECT_REPLACEMENT not in raw:
            text = raw.replace("\u2029", "\n").replace("\u2028", "\n").replace("\xa0", " ")
            if len(text) >= 8192:
                self._plain_snapshot = (doc, doc.revision(), doc.characterCount() - 1, text, None)
            return text
        # 只处理含对象的段落，普通正文按整片复制，长草稿无需为每行分配字符串。
        output: list[str] = []
        start = 0
        plain_pos = 0
        for left, end, block in self._object_blocks(doc, raw):
            output.append(raw[start:left])
            plain_pos += left - start
            parts: list[str] = []
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.isValid():
                    fmt = frag.charFormat()
                    # 胶囊的可靠特征是「单个 U+FFFC + object 格式」。格式污染的
                    # 普通文本 fragment（多字符但带 objectType，见 setPlainText
                    # 覆盖处的注释）不能当胶囊折叠，否则整段正文会被替换成
                    # [[旧文件名]]，发送后只剩附件路径。
                    is_single_object = frag.length() <= 2 and frag.text() == _OBJECT_REPLACEMENT
                    if fmt.objectType() == _FILE_MENTION_TYPE and is_single_object:
                        path = fmt.stringProperty(_FILE_MENTION_PATH_PROP) or ""
                        parts.append(f"[[{_mention_basename(path)}]]")
                    elif fmt.objectType() == _SESSION_MENTION_TYPE and is_single_object:
                        link = SessionLink.from_format(fmt)
                        self._session_refs.append({"start": plain_pos, "session_id": link.session_id, "title": link.title})
                        parts.append("@" + link.title)
                    elif fmt.objectType() == _ASSISTANT_MENTION_TYPE and is_single_object:
                        name = fmt.stringProperty(_ASSISTANT_MENTION_NAME_PROP) or ""
                        parts.append(f"@{name}")
                    elif fmt.objectType() == _COMMAND_MENTION_TYPE and is_single_object:
                        name = fmt.stringProperty(_COMMAND_MENTION_NAME_PROP) or ""
                        parts.append(f"/{name}")
                    else:
                        parts.append(frag.text())
                    plain_pos += len(parts[-1])
                it += 1
            output.extend(parts)
            start = end
        output.append(raw[start:])
        text = "".join(output).replace("\u2029", "\n")
        # 胶囊在末尾时，后续输入可能与它合并成同格式片段，需要重查对象边界。
        # 很短的输入也可能拖入几十个文件。继续在尾部输入时不必逐个重新展开。
        if not raw.endswith(_OBJECT_REPLACEMENT):
            plain_tail = len(raw) - raw.rfind(_OBJECT_REPLACEMENT) - 1
            self._plain_snapshot = (doc, doc.revision(), doc.characterCount() - 1, text, plain_tail)
        return text

    @staticmethod
    def _make_mention_format(file_path: str) -> QTextCharFormat:
        return FileMentionObject.make_format(file_path)

    def _file_mentions(self):
        """一轮读取真实文件胶囊，避免逐个 doc.find 构建光标并重复排版长段落。"""
        doc = self.document()
        raw = doc.toRawText().replace("\ufdd0", "\u2029").replace("\ufdd1", "\u2029")
        for _, _, block in self._object_blocks(doc, raw):
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.length() == 1 and frag.text() == _OBJECT_REPLACEMENT:
                    fmt = frag.charFormat()
                    if fmt.objectType() == _FILE_MENTION_TYPE:
                        yield frag.position(), fmt.stringProperty(_FILE_MENTION_PATH_PROP)
                it += 1

    def inline_file_paths(self):
        """保留真实胶囊路径，用于同名附件删除和外部引用去重。"""
        return [path for _, path in self._file_mentions()]

    def set_media_paths(self, paths):
        """草稿/历史还原时仅校准基线，不能产生新的撤销步骤。"""
        if self._media_paths == paths:
            return
        self._media_paths = list(paths)
        if not self.send_btn.is_stop_mode():
            self._draft_send_enabled = bool(paths or self.toPlainText().strip())
            self.send_btn.set_send_enabled(self._draft_send_enabled)

    def _record_media(self, paths):
        # 使用根框架的格式属性加入 Qt 原生编辑块。既不插入字符，也不占用光标位置。
        if paths == self._media_paths:
            return
        if self._history_index >= 0 and not self._setting_history_text:
            # 只改附件也表示采用了这条历史，正文可能和回看时完全一致。
            self._reset_history_mode()
            self.draftTextChanged.emit(self.toPlainText())
        if self._media_base is None:
            self._media_base = self._media_paths
        self._media_paths = list(paths)
        frame = self.document().rootFrame()
        fmt = frame.frameFormat()
        fmt.setProperty(_MEDIA_PATHS_PROP, paths)
        frame.setFrameFormat(fmt)

    def _restore_media_edit(self):
        paths = self.document().rootFrame().frameFormat().property(_MEDIA_PATHS_PROP)
        if paths is None:
            paths = self._media_base
        old = self._media_paths
        if paths == old:
            return
        # 同个 Windows 文件可能来自 QUrl 或旧版草稿。撤销时保留仍在用的路径拼写。
        paths = [self._media_aliases.get(p, p) for p in paths]
        self._media_paths = list(paths)
        if len(paths) == len(old):
            for before, after in zip(old, paths):
                if before != after:
                    self.imageReferenceReplaced.emit(before, after)
        else:
            if callback := self.__dict__.get("_media_restored"):
                callback(old, paths)

    def _register_files(self, paths):
        self._registering_files = True
        try:
            self.files_dropped.emit(paths)
        finally:
            self._registering_files = False

    def insert_attachments(self, paths, *, notify=True):
        """同一批媒体与普通文件共用一次撤销；纯媒体不覆盖选区。"""
        from .attachment_media import is_media
        paths = list(dict.fromkeys(paths))
        files = [p for p in paths if not is_media(p)]
        media = list(dict.fromkeys([*self._media_paths, *(p for p in paths if is_media(p))]))
        cursor = self.textCursor()
        cursor.beginEditBlock()
        try:
            self._record_media(media)
            if files:
                for path in files:
                    cursor.insertText(_OBJECT_REPLACEMENT, self._make_mention_format(path))
                    cursor.insertText(' ', QTextCharFormat())
                # 独立的格式命令阻止 Qt 把后续键入的正文合并进本批撤销。
                end = cursor.position()
                cursor.setPosition(end - 1, QTextCursor.KeepAnchor)
                cursor.setCharFormat(QTextCharFormat())
                cursor.setPosition(end)
        finally:
            cursor.endEditBlock()
        self.setTextCursor(cursor)
        if notify:
            self._register_files(paths)

    def insert_file_mention(self, file_path: str):
        """@ 提及选中文件 → 把已键入的 @query 替换为一枚 inline 文件胶囊

        与拖放/粘贴走同一个通道（见 insertFromMimeData），因此 @ 选中的文件
        在正文里同样显示为行内链接，发送时展开为 ``[[basename]]``。
        """
        from .attachment_media import is_media
        cursor = self.textCursor()
        cursor_pos = cursor.position()
        trigger_pos = self._at_trigger_pos

        if trigger_pos >= 0:
            cursor.setPosition(trigger_pos)
            cursor.setPosition(cursor_pos, QTextCursor.KeepAnchor)

        if is_media(file_path):
            cursor.beginEditBlock()
            if trigger_pos >= 0:
                cursor.removeSelectedText()
            self._record_media(list(dict.fromkeys([*self._media_paths, file_path])))
            cursor.endEditBlock()
        else:
            cursor.insertText(_OBJECT_REPLACEMENT, self._make_mention_format(file_path))
            cursor.insertText(" ", QTextCharFormat())
        self.setTextCursor(cursor)

        self._cancel_at_throttle()
        self._at_trigger_pos = -1
        self.setFocus(Qt.OtherFocusReason)

    def _mention_root_dir(self) -> str:
        """未打开过补全卡时，粘贴 @路径和展开已有胶囊也能使用当前工作目录。"""
        root = getattr(self._get_file_mention_card(), "root_dir", "")
        if not root and self.mention_workdir:
            root = self.mention_workdir()
        return root or ""

    def _collapse_file_mention_token(self, at_pos: int, cursor_pos: int, raw: str) -> bool:
        """「@相对路径 + 空白」空格确认 → 折叠为一枚文件胶囊

        触发时机：_on_at_trigger_check 检测到 @ 后出现空白。路径按卡片
        root_dir 解析，真实存在才折叠并 emit ``fileMentionConfirmed``
        （上层登记附件）；不存在保持字面文本，只关卡片——不做模糊匹配，
        避免把「@请你分析」这类正文误折叠成附件。

        与 /cmd 的 _collapse_command_token 对称：手敲确认走这里；卡片选中
        走 insert_file_mention（直接插入，不经过本方法）。

        at_pos / cursor_pos 均为文档域位置（胶囊占 1 字符）。
        """
        from .attachment_media import is_media
        if self._collapsing_mention or at_pos < 0:
            return False
        root_dir = self._mention_root_dir()
        if not root_dir:
            return False
        token = raw.rstrip(" \t\u3000")
        if not token:
            return False
        card = self._get_file_mention_card()
        resolve = getattr(card, "resolve_mention_path", None)
        if callable(resolve) and card.root_dir:
            path = resolve(token)
        else:
            path = os.path.join(root_dir, token)
        path = os.path.normpath(path)
        if not os.path.exists(path):
            return False

        end = cursor_pos - (len(raw) - len(token))  # 尾随空白均为单个 UTF-16 单元
        self._collapsing_mention = True
        try:
            ins = QTextCursor(self.document())
            ins.setPosition(at_pos)
            ins.setPosition(end, QTextCursor.KeepAnchor)
            if is_media(path):
                ins.beginEditBlock()
                ins.setPosition(cursor_pos, QTextCursor.KeepAnchor)
                ins.removeSelectedText()
                self._record_media(list(dict.fromkeys([*self._media_paths, path])))
                ins.endEditBlock()
                cursor = ins
            else:
                ins.insertText(_OBJECT_REPLACEMENT, self._make_mention_format(path))
                cursor = self.textCursor()
                cursor.setPosition(at_pos + 1 + cursor_pos - end)
            self.setTextCursor(cursor)
        finally:
            self._collapsing_mention = False
        self.fileMentionConfirmed.emit(path)
        return True

    # ==================== 命令文本插入 ====================

    @staticmethod
    def _make_command_format(name: str) -> QTextCharFormat:
        """构造 inline 命令胶囊的字符格式（objectType + 命令名属性 + tooltip）"""
        fmt = QTextCharFormat()
        fmt.setObjectType(_COMMAND_MENTION_TYPE)
        fmt.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignTop)
        fmt.setProperty(_COMMAND_MENTION_NAME_PROP, name)
        fmt.setToolTip(f"命令：/{name}")
        return fmt

    @staticmethod
    def _is_mention_frag(frag) -> bool:
        """fragment 是否为严格意义上的 inline 胶囊（单 U+FFFC + 已知 object 类型）

        格式污染的多字符 fragment（见 setPlainText 覆盖处注释）不算胶囊。
        """
        if frag.length() > 2 or frag.text() != _OBJECT_REPLACEMENT:
            return False
        return frag.charFormat().objectType() in (
            _FILE_MENTION_TYPE,
            _ASSISTANT_MENTION_TYPE,
            _SESSION_MENTION_TYPE,
            _COMMAND_MENTION_TYPE,
        )

    def _frag_expanded_len(self, frag) -> int:
        """fragment 在 toPlainText() 展开文本中的长度（胶囊展开后变长）"""
        if not self._is_mention_frag(frag):
            return frag.length()
        fmt = frag.charFormat()
        ot = fmt.objectType()
        if ot == _FILE_MENTION_TYPE:
            path = fmt.stringProperty(_FILE_MENTION_PATH_PROP) or ""
            return len(f"[[{_mention_basename(path)}]]")
        if ot == _SESSION_MENTION_TYPE:
            return 1 + len(fmt.stringProperty(_SESSION_TITLE_PROP))
        if ot == _ASSISTANT_MENTION_TYPE:
            name = fmt.stringProperty(_ASSISTANT_MENTION_NAME_PROP) or ""
            return len(f"@{name}")
        name = fmt.stringProperty(_COMMAND_MENTION_NAME_PROP) or ""
        return len(f"/{name}")

    def _plain_offset_from_doc(self, doc_pos: int) -> int:
        """文档位置 → toPlainText() 展开文本位置

        胶囊在文档里占 1 字符、展开文本里占多字符，两套坐标不等长。
        detail 模式参数定位（_find_partial_param → setPosition）在 plain 域
        搜索、在 doc 域落光标，必须经本组函数换算，否则胶囊后所有参数
        偏移错位。
        """
        plain = 0
        block = self.document().begin()
        while block.isValid():
            block_end = block.position() + block.length()  # 含块分隔符
            if doc_pos >= block_end:
                it = block.begin()
                while not it.atEnd():
                    frag = it.fragment()
                    if frag.isValid():
                        plain += self._frag_expanded_len(frag)
                    it += 1
                plain += 1  # 块分隔符 → 展开文本里的 \n
                block = block.next()
                continue
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if not frag.isValid():
                    it += 1
                    continue
                frag_end = frag.position() + frag.length()
                if frag_end <= doc_pos:
                    plain += self._frag_expanded_len(frag)
                    it += 1
                    continue
                if self._is_mention_frag(frag):
                    return plain  # doc_pos 落在胶囊字符上（光标进不去，防御）
                return plain + (doc_pos - frag.position())
            return plain  # doc_pos 落在块分隔符上 → 展开文本里换行符之前
        return plain

    def _doc_offset_from_plain(self, plain_pos: int) -> int:
        """toPlainText() 展开文本位置 → 文档位置（_plain_offset_from_doc 逆变换）

        plain_pos 落在胶囊展开区间内时钳到胶囊后（光标进不去胶囊）；
        落在块尾时对应块分隔符位置。
        """
        plain = 0
        block = self.document().begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if not frag.isValid():
                    it += 1
                    continue
                flen = self._frag_expanded_len(frag)
                if plain + flen > plain_pos:
                    if self._is_mention_frag(frag):
                        return frag.position() + 1
                    return frag.position() + (plain_pos - plain)
                plain += flen
                it += 1
            block_end = block.position() + block.length()
            if plain == plain_pos:
                return block_end - 1  # 块尾 → 分隔符位置（光标在行尾）
            plain += 1
            if plain > plain_pos:
                return block_end - 1
            block = block.next()
        return max(0, self.document().characterCount() - 1)

    def _mention_at(self, doc_pos: int, kind: int, prop: int) -> Optional[str]:
        """普通退格不遍历段落。仅在对象字符处核对所在段的格式和边界。"""
        doc = self.document()
        if doc_pos < 0 or doc.characterAt(doc_pos) != _OBJECT_REPLACEMENT:
            return None
        it = doc.findBlock(doc_pos).begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.isValid() and frag.position() <= doc_pos < frag.position() + frag.length():
                if self._is_mention_frag(frag) and frag.charFormat().objectType() == kind:
                    return frag.charFormat().stringProperty(prop) or ""
                break
            it += 1
        return None

    def _command_mention_at(self, doc_pos: int) -> Optional[str]:
        return self._mention_at(doc_pos, _COMMAND_MENTION_TYPE, _COMMAND_MENTION_NAME_PROP)

    @staticmethod
    def _is_known_command_token(name: str) -> bool:
        """命令名是否已知（精确或剥 display_name 后缀后匹配），与
        _on_slash_trigger_check 的 detail 判定同一口径"""
        from ..dependencies import command_parser
        from ..dependencies import base_resources

        cmd_mgr = command_parser.CommandManager.get_instance()
        if cmd_mgr.has_command(name) or bool(base_resources.get_skill_by_name(name)):
            return True
        raw_cmd, _ = command_parser.CommandManager.parse_suffixed_name(name)
        return bool(raw_cmd and raw_cmd != name) and (
            cmd_mgr.has_command(raw_cmd) or bool(base_resources.get_skill_by_name(raw_cmd))
        )

    @staticmethod
    def _leading_command(text: str) -> str:
        """只识别开头已注册的命令或技能，路径和普通斜杠保持原样。"""
        match = re.match(r"^/([^\s\ufffc]+)", text)
        if not match:
            return ""
        try:
            return match[1] if SendableTextEdit._is_known_command_token(match[1]) else ""
        except Exception:
            # 历史消息可能先于命令服务恢复，不能让异常穿过 Qt 的 highlightBlock 回调。
            logger.debug("命令注册表未就绪，按原文显示", exc_info=True)
            return ""

    def _collapse_command_token(self) -> bool:
        """把文档开头的已知命令 token（"/cmd"）折叠为行内命令

        触发时机：手敲空格确认已知命令（_on_slash_trigger_check detail 分支）。
        卡片选中路径由 insert_command_text 直接插入胶囊，不走这里。
        幂等：开头已是命令胶囊时返回 False。光标 plain 位置全程保持。
        """
        if self._collapsing_command:
            return False
        text = self.toPlainText()
        # 首 fragment 已是胶囊：命令胶囊 → 已折叠；其他胶囊 → token 不在文档开头
        first_frag = self.document().firstBlock().begin().fragment()
        if first_frag.isValid() and self._is_mention_frag(first_frag):
            return False
        name = self._leading_command(text)
        if not name:
            return False
        token = f"/{name}"
        self._collapsing_command = True
        try:
            old_plain_pos = self._plain_offset_from_doc(self.textCursor().position())
            ins = QTextCursor(self.document())
            ins.setPosition(0)
            ins.setPosition(len(token), QTextCursor.KeepAnchor)
            ins.insertText(_OBJECT_REPLACEMENT, self._make_command_format(name))
            # 光标恢复：折叠使 token 区间 len(token) 字符 → 1 字符；光标原本
            # 在 token 内（异常时序）则钳到胶囊后
            cursor = self.textCursor()
            cursor.setPosition(self._doc_offset_from_plain(max(old_plain_pos, len(token))))
            self.setTextCursor(cursor)
            return True
        finally:
            self._collapsing_command = False

    def _unfold_command_if_at_cursor(self, backspace: bool) -> bool:
        """光标紧贴命令胶囊按 Backspace/Delete 时「解封」为纯文本

        与 @ 胶囊「整体删除」不同：命令名是用户可能要改的文本，第一次按键
        只解封（胶囊 → "/cmd" 纯文本，不删字），再按才逐字删除；解封后
        textChanged → slash 检测自然回到命令列表模式。

        backspace=True：光标在胶囊后，解封后光标落在文本尾；
        backspace=False：光标在胶囊前（Delete），解封后光标原地。
        """
        cursor = self.textCursor()
        if cursor.hasSelection():
            return False  # 用户明确选了一段，交给默认删除行为
        check_pos = cursor.position() - 1 if backspace else cursor.position()
        name = self._command_mention_at(check_pos)
        if not name:
            return False
        full = f"/{name}"
        ins = QTextCursor(self.document())
        ins.setPosition(check_pos)
        ins.setPosition(check_pos + 1, QTextCursor.KeepAnchor)
        # 干净 charFormat：防胶囊格式残留污染解封后的文本
        ins.insertText(full, QTextCharFormat())
        new_pos = ins.position() if backspace else check_pos
        cursor.setPosition(new_pos)
        self.setTextCursor(cursor)
        return True

    def _file_mention_at(self, doc_pos: int) -> Optional[str]:
        return self._mention_at(doc_pos, _FILE_MENTION_TYPE, _FILE_MENTION_PATH_PROP)

    def _unfold_file_mention_if_at_cursor(self, backspace: bool) -> bool:
        """光标紧贴文件胶囊按 Backspace/Delete 时解封为 "@相对路径"

        与命令胶囊解封同构：第一次只解封（胶囊 → 纯文本，不删字），再按才
        逐字删除。解封后的 textChanged 会走 _on_at_trigger_check 重开文件卡片，
        同时附件反向同步移除 chip —— 回到「已选但未确认」的状态。

        回填相对路径（相对卡片 root_dir），让卡片能按路径精确定位到该文件；
        工作区外路径回填绝对路径，盘符不同（Windows）也走绝对路径。

        backspace=True：光标在胶囊后，解封后光标落在文本尾；
        backspace=False：光标在胶囊前（Delete），解封后光标原地。
        """
        cursor = self.textCursor()
        if cursor.hasSelection():
            return False  # 用户明确选了一段，交给默认删除行为
        check_pos = cursor.position() - 1 if backspace else cursor.position()
        path = self._file_mention_at(check_pos)
        if not path:
            return False
        # 应用管理的文本引用不是用户文件，删除时不能暴露内部临时目录。
        from ..utils.input_context import context_file

        if context_file(path):
            return False
        root_dir = self._mention_root_dir()
        rel = ""
        if root_dir:
            try:
                rel = os.path.relpath(path, root_dir)
            except ValueError:
                rel = path  # Windows 跨盘
            if rel.startswith(".."):
                rel = path  # 工作区外：相对路径回不到根，用绝对路径
        else:
            rel = path
        full = "@" + rel.replace("\\", "/")
        # @ 前不是单词边界（中文紧邻、句读）时补一个空格：否则
        # _on_at_trigger_check 的边界判定拒绝这个 @，卡片不会重开
        if check_pos > 0 and self.document().characterAt(check_pos - 1) not in " \n\t\r\u2028\u2029\xa0":
            full = " " + full
        ins = QTextCursor(self.document())
        ins.setPosition(check_pos)
        ins.setPosition(check_pos + 1, QTextCursor.KeepAnchor)
        # 干净 charFormat：防胶囊格式残留污染解封后的文本
        ins.insertText(full, QTextCharFormat())
        new_pos = ins.position() if backspace else check_pos
        cursor.setPosition(new_pos)
        self.setTextCursor(cursor)
        return True

    @staticmethod
    def _make_assistant_format(name: str, color: str) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setObjectType(_ASSISTANT_MENTION_TYPE)
        fmt.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignTop)
        fmt.setProperty(_ASSISTANT_MENTION_NAME_PROP, name)
        fmt.setProperty(_ASSISTANT_MENTION_COLOR_PROP, color or _DEFAULT_ASSISTANT_COLOR)
        fmt.setToolTip(f"临时使用助手：{name}")
        return fmt

    def insert_assistant_mention(self, name: str, color: str = ""):
        """@ 提及选中助手 → 把已键入的 @query 替换为一枚助手胶囊

        胶囊在文档里占一个字符（U+FFFC），整体删除不可拆坏；
        ``toPlainText()`` 展开为 ``@名字``，发送后 PreUserMessage hook
        依旧能识别并切换会话临时助手。
        """
        self._insert_named_mention(self._make_assistant_format(name, color))

    def insert_session_mention(self, session_id: str, title: str):
        if session_id:
            title = " ".join(title.splitlines()).strip() or "历史会话"
            self._insert_named_mention(SessionLink(session_id, title).make_format())

    def session_references(self, text: str):
        """坐标来自展开过程，去掉发送时 strip 掉的前导空白。"""
        plain = self.toPlainText()
        if not self._session_refs:
            return []
        if plain == text:
            return self._session_refs.copy()
        if plain.strip() != text:
            return []
        lead = len(plain) - len(plain.lstrip())
        return [dict(ref, start=ref["start"] - lead) for ref in self._session_refs]

    def _insert_named_mention(self, fmt):
        cursor = self.textCursor()
        cursor_pos = cursor.position()
        trigger_pos = self._at_trigger_pos

        if trigger_pos >= 0:
            cursor.setPosition(trigger_pos)
            cursor.setPosition(cursor_pos, QTextCursor.KeepAnchor)

        # 与 insert_file_mention 同款两步插入：胶囊与后续空格分开，
        # 避免空格带上 objectType 被渲染成第二个胶囊
        cursor.insertText(_OBJECT_REPLACEMENT, fmt)
        cursor.insertText(" ")
        self.setTextCursor(cursor)

        self._cancel_at_throttle()
        self._at_trigger_pos = -1
        self.setFocus(Qt.OtherFocusReason)

    def insert_command_text(self, item_name: str):
        """将选中的命令/技能文本插入输入框（由 main_widget 调用）

        命令名以带 / 的彩色文字插入（与手打空格确认后的折叠观感一致），
        胶囊后跟一个普通空格供继续输入参数。
        """
        cursor = self.textCursor()
        cursor_pos = cursor.position()

        trigger_pos = self._slash_trigger_pos

        if trigger_pos >= 0:
            cursor.setPosition(trigger_pos)
            cursor.setPosition(cursor_pos, QTextCursor.KeepAnchor)

            # 与 insert_file_mention 同款两步插入：胶囊与后续空格分开，
            # 避免空格带上 objectType 被渲染成第二个胶囊
            cursor.insertText(_OBJECT_REPLACEMENT, self._make_command_format(item_name))
            cursor.insertText(" ")
            self.setTextCursor(cursor)

        self._slash_trigger_pos = -1
        self.setFocus(Qt.OtherFocusReason)

    def _on_category_selected(self, prefix: str):
        """只追加缺少的后缀，单次撤销即可恢复输入和分类候选。"""
        cursor = self.textCursor()
        if cursor.hasSelection() or cursor.blockNumber() != 0:
            return
        typed = cursor.block().text()[: cursor.positionInBlock()]
        target = "/" + prefix
        if not typed.startswith("/#") or not target.startswith(typed.lower()):
            return
        cursor.beginEditBlock()
        cursor.insertText(target[len(typed) :] + " ")
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        self.setFocus(Qt.OtherFocusReason)
        # 立即换成该分类下的真实候选，避免连续两次确认选到旧行。
        if self._slash_throttle_timer.isActive():
            self._slash_throttle_timer.stop()
            self._on_slash_throttle_timeout()

    def _on_command_selected(self, item_name: str, item_type: str = ""):
        """命令/技能被选中（由 CommandCard.commandSelected 触发）"""
        # 记录卡片选中的名称和类型，供 execute() 按选中类型执行
        self._card_selected_name = item_name if item_type else None
        self._card_selected_type = item_type or None

        card = self._get_card()
        self.insert_command_text(item_name)
        if card:
            # insert_command_text 可能触发 textChanged → detail 模式，
            # 此时卡片应保持可见，不 dismiss
            if not card.is_detail_mode:
                card.dismiss()
        if not (card and card.is_detail_mode):
            self.slashDismissed.emit()

    def pop_card_selected_type(self, cmd_name: str) -> Optional[str]:
        """弹出卡片选中项的类型（供 main_widget 调用 execute() 前使用）

        调用本方法会同时清除存储，避免二次消费。

        Args:
            cmd_name: 命令名（不含 /）

        Returns:
            显示类型字符串 "command"/"prompt"/"agent"，或 None
        """
        if self._card_selected_name == cmd_name and self._card_selected_type:
            result = self._card_selected_type
            self._card_selected_name = None
            self._card_selected_type = None
            return result
        return None

    def _on_card_dismissed(self):
        """取消还未显示的查询，避免点击关闭后旧列表又弹出。"""
        self._cancel_slash_throttle()
        self._slash_trigger_pos = -1

    # ==================== Detail 模式参数交互 ====================

    def _on_parameter_selected(self, param_name: str, param_type: str):
        """参数项被选中（来自 CommandCard.parameterSelected）"""
        self.insert_parameter_text(param_name, param_type)
        # 插入文本后显式同步参数显隐，确保互斥规则立即生效
        self._sync_detail_params()

    def _on_parameter_deselected(self, param_name: str, param_type: str):
        """已激活参数被再次点击（来自 CommandCard.parameterDeselected）

        从输入框中移除该参数并同步卡片激活态。
        """
        self.remove_parameter_text(param_name, param_type)

    def _on_param_value_selected(self, value: str):
        """值选择完成（来自 CommandCard.parameterValueSelected）

        自动补全 --model= 的值。
        如果值包含空格（如 "Azure OpenAI:gpt-4o"），自动加双引号。
        防御：如果文本在当前光标前已包含该值，跳过插入避免重复。
        替换：用户在 --model= 后已输入部分过滤词（如 "gpt"），选中项应替换该部分，
        而不是追加在末尾。
        """
        text = self.toPlainText()
        # plain 域光标：before_cursor 切片与 eq_matches 搜索全在 plain 域
        cursor_pos = self._plain_offset_from_doc(self.textCursor().position())
        before_cursor = text[:cursor_pos]

        # 确定要插入的值（含空格时自动加双引号）
        inserted_value = f'"{value}"' if " " in value else value

        # 替换模式：查找光标前最近的 --xxx= 模式，把 = 后的部分输入替换为选中值
        # 这样用户在 --model=gpt 后选中 "Azure OpenAI:gpt-4o" 时，
        # 结果是 --model="Azure OpenAI:gpt-4o" 而不是 --model=gpt"Azure OpenAI:gpt-4o"
        import re

        eq_matches = list(re.finditer(r"--[\w-]+=", before_cursor))
        if eq_matches:
            last_eq = eq_matches[-1]
            eq_end = last_eq.end()
            partial_input = before_cursor[eq_end:]  # = 到光标之间的部分输入

            if partial_input:
                cursor = self.textCursor()
                # 选中 partial_input 并替换为完整值（plain span → doc 落点换算）
                cursor.setPosition(self._doc_offset_from_plain(eq_end))
                cursor.setPosition(self._doc_offset_from_plain(cursor_pos), QTextCursor.KeepAnchor)
                cursor.insertText(inserted_value)
                cursor.insertText(" ")
                self.setTextCursor(cursor)
                self.setFocus(Qt.OtherFocusReason)
                # 值插入后同步参数显隐（如 --model= 选择完成后）
                self._sync_detail_params()
                return

        # 检查光标前是否已有 --key=value（用户手动输入后按 Tab 确认）
        # 同时检查原始值和带引号版本
        if value in before_cursor or inserted_value in before_cursor:
            # 已存在值，只确保有空格
            if not text.endswith(" ") and not text.endswith("\n"):
                self.textCursor().insertText(" ")
            return

        cursor = self.textCursor()
        cursor.insertText(inserted_value)
        cursor.insertText(" ")
        self.setTextCursor(cursor)
        self.setFocus(Qt.OtherFocusReason)
        # 值插入后同步参数显隐（如 --model= 选择完成后）
        self._sync_detail_params()

    def _find_partial_param(self, text: str, param_name: str, cursor_pos: int = None):
        """在输入文本中查找参数名的部分匹配（优先光标附近）

        用于智能补全：文本中已有 --subag，点击 --subagent 参数时
        原地替换为 --subagent，避免变成 --subag --subagent

        Args:
            text: 输入框全文
            param_name: 参数名，如 "--subagent", "--model="
            cursor_pos: 光标位置（可选），存在时优先匹配光标附近的参数

        Returns:
            (start, end) 部分匹配范围，或 None
        """
        import re

        clean_name = param_name.rstrip("=")

        def _is_partial_match(token: str, m_end: int) -> bool:
            """判断 token 是否为 param_name 的部分匹配

            额外条件：
            - token 不能与 param_name 完全相等（已完整无需替换）
            - token 后不能有 =（属于已完成 value 参数，如 --model=GPT-4o）
            """
            if m_end < len(text) and text[m_end] == "=":
                return False
            return clean_name.startswith(token) and token != param_name

        # 如果有光标位置，优先找光标附近一定范围内的匹配
        if cursor_pos is not None:
            nearby_match = None
            for m in re.finditer(r"--[\w-]+", text):
                token = m.group()
                if _is_partial_match(token, m.end()):
                    # 匹配在光标附近（前后 30 字符范围内）
                    if abs(m.start() - cursor_pos) <= 30:
                        if nearby_match is None or abs(m.start() - cursor_pos) < abs(nearby_match.start() - cursor_pos):
                            nearby_match = m
            if nearby_match:
                return (nearby_match.start(), nearby_match.end())

        # 无光标位置或附近无匹配 → 返回第一个匹配（向后兼容）
        for m in re.finditer(r"--[\w-]+", text):
            token = m.group()
            if _is_partial_match(token, m.end()):
                return (m.start(), m.end())
        return None

    def insert_parameter_text(self, param_name: str, param_type: str):
        """在光标处插入参数文本（detail 模式参数补全）

        智能补全：如果输入框中已有部分匹配（如 --subag），
        则原地替换为完整参数名（--subagent），而非追加。

        - flag: 插入 " --param-name "
        - value: 插入 " --param="（等待值选择）
        - positional: 不插入（提示用户自行输入）
        """
        if param_type == "positional":
            return

        cursor = self.textCursor()
        text = self.toPlainText()

        # 智能补全：部分匹配则原地替换（优先光标附近的匹配）
        # ⚠️ _find_partial_param 在 plain 域搜索，setPosition 落在 doc 域；
        # 胶囊展开后两套坐标不等长，必须经 _doc_offset_from_plain 换算
        cursor_pos = self._plain_offset_from_doc(cursor.position())
        partial = self._find_partial_param(text, param_name, cursor_pos)
        if partial:
            cursor.setPosition(self._doc_offset_from_plain(partial[0]))
            cursor.setPosition(self._doc_offset_from_plain(partial[1]), QTextCursor.KeepAnchor)
            if param_type == "flag":
                cursor.insertText(f"{param_name} ")
            elif param_type == "value":
                cursor.insertText(f"{param_name}")
            self.setTextCursor(cursor)
            self.setFocus(Qt.OtherFocusReason)
            # 参数插入后立即同步卡片显隐（含互斥逻辑）
            self._sync_detail_params()
            return

        # 无部分匹配 → 在光标处追加
        # 光标 doc pos → plain pos：后文用 plain 域判断前导空格/前缀
        pos = self._plain_offset_from_doc(cursor.position())
        if pos < 0:
            pos = len(text)
        cursor.setPosition(self._doc_offset_from_plain(pos))
        # 智能判断是否需要前导空格：光标前是空格 / -- / 文本开头 → 不加
        need_space = pos > 0 and text[pos - 1] not in (" ", "\t", "\n")
        if pos > 0 and text[pos - 1] == "-":
            # 光标前是用户手动输入的参数前缀（-、--），替换前缀为完整参数名，
            # 避免追加到前缀后面变成 `- --parameter` 或 `----parameter`。
            prefix_start = pos - 1
            while prefix_start > 0 and text[prefix_start - 1] == "-":
                prefix_start -= 1
            # 仅处理独立的参数前缀，避免修改普通文本末尾的连字符。
            if prefix_start == 0 or text[prefix_start - 1] in (" ", "\t", "\n"):
                cursor.setPosition(self._doc_offset_from_plain(prefix_start))
                cursor.setPosition(self._doc_offset_from_plain(pos), QTextCursor.KeepAnchor)
                if param_type == "flag":
                    cursor.insertText(f"{param_name} ")
                elif param_type == "value":
                    cursor.insertText(f"{param_name}")
                self.setTextCursor(cursor)
                self.setFocus(Qt.OtherFocusReason)
                self._sync_detail_params()
                return

        prefix = " " if need_space else ""
        if param_type == "flag":
            cursor.insertText(f"{prefix}{param_name} ")
        elif param_type == "value":
            cursor.insertText(f"{prefix}{param_name}")
        self.setTextCursor(cursor)
        self.setFocus(Qt.OtherFocusReason)
        # 参数插入后立即同步卡片显隐（含互斥逻辑）
        self._sync_detail_params()

    def remove_parameter_text(self, param_name: str, param_type: str):
        """从输入框文本中移除指定参数（点击已固化参数时调用）

        与 insert_parameter_text 对称：点击已激活参数时反向删除。
        - flag: 匹配 `--param-name` 整段并删除
        - value: 匹配 `--param-name=value` 或 `--param-name="value"` 整段并删除
          （值含空格时会被引号包裹，按需识别）
        - positional: 无操作

        删除范围包含该参数段前的一个空格（若有），保留参数位置；
        光标位置按其在删除段前/中/后智能调整。
        删除后调用 _sync_detail_params 触发卡片激活态同步。
        """
        import re

        if param_type == "positional":
            return

        text = self.toPlainText()
        if not text:
            return

        clean_name = param_name.rstrip("=")
        # value 类型：参数名 + = + 值（带引号整段 OR 无空格的非引号值）
        # flag 类型：仅参数名
        # 末尾用 (?=\s|$) 防止误吞 --with-contexts 这类更长前缀
        if param_type == "value":
            pattern = r"\s*" + re.escape(clean_name) + r"""=(?:"[^"]*"|[^\s"]*)(?=\s|$)"""
        else:
            pattern = r"\s*" + re.escape(clean_name) + r"(?=\s|$)"

        m = re.search(pattern, text)
        if not m:
            return

        start, end = m.start(), m.end()
        new_text = text[:start] + text[end:]

        # 保留参数后一个空格，避免删除参数后重新进入命令补全列表状态
        # 如 "/cmd --model=xxx" → "/cmd "（而非 "/cmd"）
        if new_text and not new_text.endswith(" "):
            new_text += " "

        # 光标位置智能调整：前/中/后 三段（plain 域：start/end 来自 plain 文本）
        old_pos = self._plain_offset_from_doc(self.textCursor().position())
        if old_pos <= start:
            new_pos = old_pos
        elif old_pos >= end:
            new_pos = old_pos - (end - start)
        else:
            new_pos = start

        self.setPlainText(new_text)
        # setPlainText 重置光标到位置 0，导致 textChanged→_on_slash_trigger_check
        # 误判为"无空格→列表模式"并启动节流定时器，100ms 后发射 slashTriggered("")
        # 进而 show_card 调用 _reset_detail_mode 破坏 detail 模式。
        # 需要立即取消这个过期的节流。
        self._cancel_slash_throttle()
        cursor = self.textCursor()
        cursor.setPosition(max(0, new_pos))
        self.setTextCursor(cursor)
        # setPlainText 把命令胶囊打回纯文本，重折叠恢复观感
        # （内部保持光标 plain 位置：token 区间折叠后光标前移）
        self._collapse_command_token()
        self.setFocus(Qt.OtherFocusReason)
        # 用正确的光标位置重新评估 / 状态
        self._on_slash_trigger_check()
        # 删除后同步卡片显隐（set_active(False) 即取消固化打勾）
        self._sync_detail_params()

    def _sync_detail_params(self):
        """同步 detail 模式的参数显隐：从输入文本提取已存在参数 → 更新卡片

        同时透传完整文本和光标位置，供卡片做：
        - 自动检测 --model 前缀并弹出模型列表
        - 模型列表的实时搜索过滤
        """
        from ..dependencies import command_parser

        card = self._get_card()
        if not card or not card.is_detail_mode:
            return
        text = self.toPlainText()
        # 卡片内部全程在 plain 域用 cursor_pos 切片/比较 full_text，
        # 胶囊存在时 doc 与 plain 坐标不等长，必须先换算
        cursor_pos = self._plain_offset_from_doc(self.textCursor().position())
        active = command_parser.CommandManager.parse_active_params(text) if text else set()
        card.update_active_params(active, full_text=text, cursor_pos=cursor_pos)

    # ==================== 输入历史浏览 ====================

    def load_history(self, history_list: list):
        """从外部加载输入历史列表（支持 list[dict] 和 list[str]）"""
        processed = []
        for item in history_list:
            if isinstance(item, dict):
                processed.append(item)
            else:
                # 兼容旧数据：纯字符串转为 dict
                processed.append({"text": str(item), "attachments": []})
        self._history_list = processed
        self._reset_history_mode()

    def _enter_history_mode(self):
        """进入历史浏览模式：保存当前文本和附件，加载最新一条"""
        if not self._history_list:
            return
        # 保存当前输入为 working line，退出时恢复
        self._history_working_line = self.toPlainText()
        self._history_working_refs = self.session_references(self._history_working_line)
        # 发出信号让 main_widget 保存当前附件到 _history_working_attachments
        self.enteringHistoryMode.emit()
        # 进入历史模式时，隐藏命令卡片
        card = self._get_card()
        if card and card.is_card_visible:
            card.dismiss()
            self.slashDismissed.emit()
        self._suppress_slash_trigger = False
        self._history_index = 0
        self._set_history_text()

    def _set_history_text(self):
        """根据当前 history_index 设置输入框文本和附件

        - index >= 0: 显示对应历史条目（含附件）
        - index == -1: 恢复 working line（退出历史模式，main_widget 从备份恢复附件）
        """
        self._setting_history_text = True
        try:
            if self._history_index < 0:
                # 退出历史模式，恢复进入时保存的文本和附件
                self._suppress_slash_trigger = self._history_working_line.strip().startswith("/")
                self.setPlainText(self._history_working_line)
                self.historyModeExited.emit()
            elif self._history_index < len(self._history_list):
                entry = self._history_list[self._history_index]
                text = entry["text"]
                self._suppress_slash_trigger = text.strip().startswith("/")
                self.setPlainText(text)
                # [[basename]] 字面占位符转回 inline 胶囊（依条目附件路径还原）
                self.convert_placeholders_to_mentions(entry.get("attachments", []), entry.get("_session_refs"))
                self.historyAttachmentsRestored.emit(entry.get("attachments", []))
            # 回看和退出都在末尾继续编辑，不能全选后让首个按键清空正文。
            self.moveCursor(QTextCursor.End)
        finally:
            self._setting_history_text = False
        self.historyPositionChanged.emit(self._history_index + 1, len(self._history_list))

    def return_from_history(self):
        """恢复进入回看之前的正文和附件。"""
        if self._history_index >= 0:
            self._history_index = -1
            self._set_history_text()

    def _navigate_history(self, direction: int):
        """方向导航：1 = 更旧（Up），-1 = 更新（Down）"""
        if not self._history_list:
            return

        if self._history_index < 0:
            # 不在浏览模式
            if direction == 1:  # Up → 进入模式
                self._enter_history_mode()
            return

        new_index = self._history_index + direction

        if new_index >= len(self._history_list):
            # 超过最旧条目，停留在最旧
            return

        if new_index < 0:
            # 超过最新条目 → 退出浏览模式，恢复 working line
            self.return_from_history()
            return

        self._history_index = new_index
        self._set_history_text()

    def _reset_history_mode(self, clear_attachments: bool = False):
        """退出历史浏览模式

        Args:
            clear_attachments: 是否同时清空当前恢复的附件。
                               鼠标点击退出时不清（chip 保持可见），
                               编辑文本时不清（chip 转为工作附件保持可见），
                               仅外部主动清空时传 True。
        """
        if self._history_index >= 0:
            self._history_index = -1
            self.historyPositionChanged.emit(0, len(self._history_list))
        if clear_attachments:
            self.historyAttachmentsRestored.emit([])

    def _tab_complete_if_card_visible(self):
        """Tab 补全：卡片可见时选中当前项"""
        card = self._get_card()
        if card and card.is_card_visible:
            card.select_current()
            if card.is_card_visible and not card.is_detail_mode:
                # Tab 选择分类或打开技能组后还需要原始 / 的位置，供下一次确认替换。
                return
        self._slash_trigger_pos = -1

    def _on_agent_changed(self, text: str):
        self.agentChanged.emit(text)

    def _setup_keyboard_shortcuts(self):
        self._shortcut_clear = QShortcut(QKeySequence("Ctrl+L"), self)
        self._shortcut_clear.activated.connect(self._on_clear_shortcut)

    def _on_clear_shortcut(self):
        self.clearRequested.emit()

    def _on_text_changed(self):
        # perf: 入口取一次 toPlainText 全函数复用（原实现 has_text/历史比对/
        # placeholder 同步各取一次 = 3×O(n) 全量快照，粘贴大 prompt 白付 2 份拷贝）
        text = self.toPlainText()
        self._draft_has_at = "@" in text
        if self.__dict__.get('_media_base') is not None and self._sync_attachments_enabled:
            self._restore_media_edit()
        has_text = bool((text and not text.isspace()) or self.__dict__.get("_media_paths"))
        # 在停止模式下，按钮应该始终可用（用于停止正在进行的请求）
        # 只在发送模式下才根据文本内容决定是否启用
        if not self._is_stop_mode and self.__dict__.get("_draft_send_enabled") != has_text:
            self._draft_send_enabled = has_text
            self.send_btn.set_send_enabled(has_text)
        # 文本变化时总是需要调整高度，不管是否在停止模式
        if not getattr(self, "_initializing", False):
            self._adjust_height_to_content()
        # 历史模式：用户修改了当前显示的文本 → 退出历史模式，↑↓ 不再切历史
        # 注意：_setting_history_text 为 True 时跳过，避免 setPlainText 期间误触发
        if self._history_index >= 0 and not self._setting_history_text:
            idx = self._history_index
            if idx < len(self._history_list) and self._history_list[idx].get("text", "") != text:
                self._reset_history_mode(clear_attachments=False)
        # 文本 → 附件 反向同步：正文里的 [[basename]] 被删掉时通知附件栏
        self._sync_placeholder_removals(text)
        self.draftTextChanged.emit(text)

    # ==================== 文本 → 附件 反向同步 ====================

    def _sync_placeholder_removals(self, text: Optional[str] = None):
        """扫描正文中的 [[basename]]，与上一次快照做差集并上报被删除的引用

        这是「删除文字里的附件引用 → 附件栏同步删除」的实现。判定规则：

        - **多重集差，不是集合差**：两个同名文件各自占一个占位符，删掉其中一个
          不应把另一个也带走。因此逐个消耗式做差，而非简单 set 相减。
        - **只在减少时上报**：``[[a]] [[b]]`` 变成 ``[[a]]`` 才上报 ``b``；
          新增占位符不上报（附件只能由附件栏或拖放产生，正文打字不会凭空造附件）。
        - **基线校准**：程序化设置文本（历史浏览切换、附件→文本同步）时只更新
          快照不上报，否则「恢复历史文本」会被误判成「用户删光了引用」→ 附件被清空。

        Args:
            text: 调用方已取好的 toPlainText 结果（_on_text_changed 链路复用，
                省 1×O(n)）；None 时自取。三重守卫（IME/_setting_history_text/
                _syncing_attachments）语义不受参数化影响。
        """
        if not self._sync_attachments_enabled:
            return

        # perf: 复用调用方传入的 text（None 时自取，其他调用点行为不变）
        if text is None:
            text = self.toPlainText()
        if self.__dict__.get("_checked_placeholder_text") is text:
            return
        current = placeholder_names(text)
        last = self._last_placeholder_names
        snapshot = self.__dict__.get("_plain_snapshot")
        if not self._ime_composing or self._setting_history_text or self._syncing_attachments:
            self._checked_placeholder_text = text if snapshot and snapshot[3] is text else None

        # 程序化改文本：只校准基线
        if self._setting_history_text or self._syncing_attachments:
            self._last_placeholder_names = current
            return
        # IME 组合期间 preedit 未提交，文本处于不稳定中间态，等提交后再判
        if self._ime_composing:
            return
        if current == last:
            return

        # 同名附件按出现次数消耗。整段替换时避免对每个旧引用都搜索、搬移一次列表。
        counts = Counter(current)
        removed: list[str] = []
        for name in last:
            if counts[name]:
                counts[name] -= 1
            else:
                removed.append(name)
        remaining = list(counts.elements())

        self._last_placeholder_names = current
        if removed:
            self.attachmentsRemoved.emit(removed)
        span = self.__dict__.get("_restored_span")
        if remaining and span:
            # 仅从本次恢复的真实文件胶囊取路径。手输 [[名称]] 不能登记本地文件。
            names = set(remaining)
            paths = [
                path
                for pos, path in self._file_mentions()
                if span[0] <= pos < span[1] and path and _mention_basename(path) in names
            ]
            if paths:
                self._register_files(paths)

    def remove_placeholder(self, basename: str) -> bool:
        """删除正文中第一个 [[basename]] 占位符（附件 → 文本 方向的同步）

        与 :meth:`_sync_placeholder_removals` 互补：点 chip 的 × 删除附件时，
        正文里对应的引用也应一并消失。

        只删第一个匹配 —— 旧实现用 ``str.replace(placeholder, "")`` 会把同名
        占位符一次删光，两个同名文件删一个会连带删掉另一个的引用。

        Returns:
            是否实际发生了改动
        """
        pattern = re.compile(r"\[\[" + re.escape(basename) + r"\]\][ \u3000]?")
        current = self.toPlainText()
        new_text = pattern.sub("", current, count=1)
        if new_text == current:
            return False

        # 光标恢复用 plain 域（new_text 是 plain 域；setPlainText 后 doc=plain）
        cursor_pos = self._plain_offset_from_doc(self.textCursor().position())
        # 守卫：setPlainText 会同步触发 textChanged → _sync_placeholder_removals。
        # 不加守卫的话，这次程序化删除会被误判成「用户删了引用」，反过来再删一遍附件。
        self._syncing_attachments = True
        try:
            self.setPlainText(new_text)
        finally:
            self._syncing_attachments = False

        # setPlainText 会把光标重置到开头，恢复原位置（截断到新文本长度内）
        cursor = self.textCursor()
        cursor.setPosition(max(0, min(cursor_pos, len(new_text))))
        self.setTextCursor(cursor)
        return True

    def replace_image_reference(self, old: str, new: str, attachments: list[str]):
        """标注只替换对应预览；正文、同名的其它媒体和光标都不变。"""
        from .attachment_media import is_media
        media = [p for p in attachments if is_media(p)]
        if old in media:
            for path in media:
                native = QDir.toNativeSeparators(path)
                if native != path:
                    self._media_aliases[native] = path
            self.set_media_paths(media)
            media[media.index(old)] = new
            self._record_media(media)
            self.imageReferenceReplaced.emit(old, new)

    def remove_media(self, path):
        if path in self._media_paths:
            self._record_media([p for p in self._media_paths if p != path])

    def remove_mention_objects(self, path: str) -> bool:
        """删除正文中指向 path 的 inline 文件胶囊（附件 → 正文 方向的同步）

        与 :meth:`_sync_placeholder_removals` 互补：点附件栏 chip 的 × 删除附件时，
        正文里对应的胶囊也应一并消失。

        Returns:
            是否实际删除了
        """
        doc = self.document()
        spans = [(pos, pos + 1) for pos, file_path in self._file_mentions() if file_path == path]
        if not spans:
            return False

        cursor = QTextCursor(doc)
        # 守卫：删除会同步触发 textChanged → _sync_placeholder_removals，
        # 不抑制的话这次程序化删除会被误判成「用户删了引用」，反过来再删一遍附件。
        self._syncing_attachments = True
        try:
            # 从后往前删：前面的 span 位置不会因删除而偏移
            cursor.beginEditBlock()
            for start, end in reversed(spans):
                cursor.setPosition(start)
                # 连胶囊后紧跟的一个空格一起删。
                stop = end + int(doc.characterAt(end) == " ")
                cursor.setPosition(stop, QTextCursor.KeepAnchor)
                cursor.removeSelectedText()
        finally:
            cursor.endEditBlock()
            self._syncing_attachments = False
        return True

    def convert_placeholders_to_mentions(self, attachments: list, session_refs=None):
        """把正文中的 [[basename]]、@名字和开头已确认的 /命令转回行内对象

        历史条目 / working line 恢复走 setPlainText（纯文本通道），胶囊信息
        在保存时已被 toPlainText() 展开成 [[basename]] / @名字。这里还原：

        - 文件占位符：依条目保存的附件路径，与「同名文件逐个消耗」的发送侧
          替换（_build_user_text_with_attachments）互为逆操作。只还原能匹配
          到路径的占位符；手动键入的无路径引用保持字面，发送时由占位符
          替换逻辑兜底。
        - 助手胶囊：名字精确匹配当前 @ 提供者条目才转（颜色取列表值），
          匹配不到保持字面——发送链路 PreUserMessage hook 认 @名字 字面
          文本，不转也不影响功能，纯视觉差异。

        必须在 _setting_history_text / _syncing_attachments 守卫内调用：
        替换触发的 textChanged 在守卫内只校准反向同步快照，不会误报；
        且转换后 toPlainText() 重新展开为同样的 [[basename]] / @名字，
        快照不变。
        """
        from .attachment_media import is_media
        # 刚写入的纯文本快照已按 Qt 规则规范化。含对象时仍需原始坐标。
        snapshot = self._plain_snapshot
        if snapshot and snapshot[0] is self.document() and snapshot[1] == snapshot[0].revision() and snapshot[4] is None:
            raw = snapshot[3]
        else:
            raw = super().toPlainText()
        name_colors = self._collect_assistant_name_colors() if "@" in raw else {}
        # 翻历史时不会触发 / 补全；未确认的草稿（只有 /查询）仍保留可编辑文字。
        command = self._leading_command(raw) if raw.startswith("/") else ""
        if command and len(raw) == len(command) + 1 and self._history_index < 0:
            command = ""
        if not attachments and not name_colors and not command and not session_refs:
            return
        # basename → 待消耗路径队列（同名文件按占位符出现顺序逐个消耗）
        queues: dict[str, list[str]] = {}
        for p in reversed(attachments):
            queues.setdefault(_mention_basename(p), []).append(p)

        # 此刻文档内无胶囊对象，super().toPlainText() 与重写版等价且更省事；
        # 文件占位符与 @名字 两种模式不重叠，span 可在同一份文本上收集
        spans: list[tuple[int, int, QTextCharFormat | None]] = []
        # 同名智能体和标题里的 [[...]] 不得抢占选中的会话。
        if session_refs:
            # 屏蔽标题内的 @、空格和文件占位符，保留 Python 下标，Qt 坐标仍用原文计算。
            pieces = []
            pos = 0
            for start, end, link in session_spans(raw, session_refs):
                spans.append((start, end, link.make_format()))
                pieces.extend((raw[pos:start], "\ufffc" * (end - start)))
                pos = end
            pieces.append(raw[pos:])
            match_text = "".join(pieces)
        else:
            match_text = raw
        if command:
            spans.append((0, len(command) + 1, self._make_command_format(command)))
        for m in placeholder_matches(match_text):
            queue = queues.get(m.group(1))
            if queue:
                # 正序消耗：正文第 N 个同名占位符 ↔ 附件列表第 N 个同名路径
                path = queue.pop()
                fmt = None if is_media(path) else self._make_mention_format(path)
                spans.append((m.start(), m.end(), fmt))
        for start, end, fmt in self._find_assistant_mention_spans(match_text, name_colors):
            spans.append((start, end, fmt))
        if not spans:
            return

        # 从后往前替换：前面的 span 位置不会因替换而偏移
        spans.sort(key=lambda s: s[0])
        cursor = QTextCursor(self.document())
        syncing = self._syncing_attachments
        self._syncing_attachments = True
        layout = self.__dict__.get("_draft_layout")
        rows = self.document().blockCount() if layout and layout.tail_row else 0
        cursor.beginEditBlock()
        try:
            for start, end, fmt in reversed(list(_qt_spans(raw, spans))):
                cursor.setPosition(start)
                cursor.setPosition(end, QTextCursor.KeepAnchor)
                if fmt is None:
                    cursor.removeSelectedText()
                else:
                    cursor.insertText(_OBJECT_REPLACEMENT, fmt)
        finally:
            if rows:
                layout.commit_mentions(cursor, rows)
            else:
                cursor.endEditBlock()
            self._syncing_attachments = syncing

    @staticmethod
    def _collect_assistant_name_colors() -> dict[str, str]:
        """从 @ 提及提供者拉取 名字→颜色 映射（历史恢复胶囊还原用）

        与 file_mention_card._collect_mention_items 同款取数模式：
        provider list_func 均为内存回调，同步拉取无阻塞；异常静默返回空。
        """
        result: dict[str, str] = {}
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            providers = UIPluginRegistry.get_instance().get_mention_providers()
        except Exception:
            return result
        for provider in providers:
            try:
                for entry in provider.list_func() or []:
                    name = str(entry.get("name", "")).strip()
                    if name and name not in result:
                        result[name] = str(entry.get("color") or _DEFAULT_ASSISTANT_COLOR)
            except Exception:
                continue
        return result

    @staticmethod
    def _find_assistant_mention_spans(
        raw: str, name_colors: dict[str, str]
    ) -> list[tuple[int, int, QTextCharFormat]]:
        """在纯文本 raw 中定位可还原的 @名字，返回 (start, end, 格式) 列表

        - 长名优先 + 重叠丢弃："阿明2" 与 "阿明" 同时在列时前者整段成胶囊，
          不给后者留前缀残段
        - 后边界要求名字后是串尾/空白/常见标点/占位符起始符 `[`；前边界只挡
          ASCII 字母数字与 @ _（邮箱、路径里的 @），中文紧邻（"问下@阿明"）放行
        """
        if not name_colors:
            return []
        # 历史翻页时通常只有一两处 @，不能为每个可用助手都编译正则、扫描整条消息。
        # 从合法的 @ 位置按不同名字长度查字典，允许名字本身包含空格、标点或 @。
        lengths = sorted({len(name) for name in name_colors})
        matches: dict[str, list[int]] = {}
        for marker in re.finditer("@", raw):
            if marker.start():
                prev = raw[marker.start() - 1]
                if prev.isascii() and (prev.isalnum() or prev in "@_"):
                    continue
            for size in lengths:
                end = marker.end() + size
                if end > len(raw):
                    break
                if end < len(raw) and not (raw[end].isspace() or raw[end] in "[\ufffc，。！？；：、)）】」》\"'"):
                    continue
                name = raw[marker.end() : end]
                if name in name_colors:
                    matches.setdefault(name, []).append(marker.start())
        if not matches:
            return []

        # 按长度及提供者顺序消解重叠。只检查匹配区间，不逐一比较此前所有胶囊。
        spans: list[tuple[int, int, QTextCharFormat]] = []
        taken = bytearray(len(raw))
        for name in sorted((n for n in name_colors if n in matches), key=len, reverse=True):
            fmt = SendableTextEdit._make_assistant_format(name, name_colors[name])
            for start in matches[name]:
                end = start + len(name) + 1
                if taken.find(b"\x01", start, end) >= 0:
                    continue
                taken[start:end] = b"\x01" * (end - start)
                spans.append((start, end, fmt))
        return spans

    def set_attachment_sync_enabled(self, enabled: bool):
        """暂停 / 恢复「文本 → 附件」反向同步

        发送、清空输入框等批量流程会连续改动文本与附件列表，中间态不应触发
        反向同步（否则正文占位符随文本一起消失时，会被误判成用户删除了附件）。
        由调用方显式决定附件去留更安全。

        恢复时会把快照校准到当前文本，暂停期间的改动被忽略。
        """
        self._sync_attachments_enabled = bool(enabled)
        if enabled:
            self._last_placeholder_names = placeholder_names(self.toPlainText())

    def _schedule_detail_sync(self):
        """detail 参数同步防抖调度（参考命令卡片列表刷新方式）

        - IME 组合中（打拼音）直接跳过：每敲一个拼音字母 textChanged 都会
          触发，若每次重建值列表 widget 会打断输入法。提交后 preedit 清空，
          textChanged 再次触发，此时正常走防抖同步。
        - 非组合时统一 50ms 防抖：快速敲键期间合并为最后一次过滤/渲染。
        """
        if self._ime_composing:
            return
        # 防 __init__ 期间被提前触发的 textChanged 命中：定时器尚未创建
        timer = self._detail_sync_timer
        if timer is None:
            return
        timer.stop()
        timer.start(_DETAIL_SYNC_DEBOUNCE_MS)

    def _on_detail_sync_timeout(self):
        """detail 参数同步防抖超时：执行真正的同步"""
        _ime_trace("DETAIL_SYNC", f"composing={self._ime_composing}")
        # 防抖窗口内若进入 IME 组合（如拼音刚敲下），跳过本次同步，
        # 等提交后的 textChanged 再触发一轮防抖。
        if self._ime_composing:
            return
        self._sync_detail_params()

    def _input_line_height(self) -> int:
        """按 Qt 实际排版量一行中英文，字体或屏幕 DPI 改变后才重新测量。"""
        font = self.font()
        key = (font, self.logicalDpiY())
        if self.__dict__.get("_input_line_key") != key:
            layout = QTextLayout("输入消息，@", font, self)
            layout.beginLayout()
            line = layout.createLine()
            layout.endLayout()
            self._input_line_px = max(self.fontMetrics().lineSpacing(), math.ceil(line.height()))
            self._input_line_key = key
        return self._input_line_px

    def single_line_height(self) -> int:
        """单行输入区的自然高度，供并排的输入区对齐，不受当前草稿行数影响。"""
        return max(44, self._input_line_height() + 2 * int(self.document().documentMargin()) + 14)

    def _adjust_height_to_content(self, *, initial=False):
        """根据内容自动调整高度

        setFixedHeight + resize + updateGeometry 三步保证：
        1. setFixedHeight(new_h) 固定约束（min = max = new_h）
        2. resize(w, new_h) 立即应用新高度，不等布局 defer → 消除发送超高内容时
           空输入框滞留高位的"回弹"卡顿感（旧行为只用 setFixedHeight，实际高度要等
           下一轮布局传递才生效，clear 后输入框短暂悬在 300px 再回落 44px）
        3. updateGeometry() 通知父布局尺寸变更，级联调整父卡片与工具栏位置

        防重入：_adjusting_height 标识在 resize 全程保持 True，嵌套的 resizeEvent
        再入 _adjust_height_to_content 时直接返回。
        """
        if getattr(self, "_initializing", False):
            return
        if getattr(self, "_adjusting_height", False):
            return  # 防重入：级联 resize 不要再进入
        # IME 组字期间不动几何：拼音 preedit 变长/换行会改高，每敲一键就
        # setFixedHeight+resize 会让部分 Windows 输入法重置组字上下文
        # （候选框消失，字母直接落成英文）。提交后的 textChanged 会再跑一次
        # 本方法，高度自然补齐。
        if self._ime_composing:
            return

        # 启动时恢复窗口位置也会置上拖动标志。空输入框只需量一行，
        # 必须在首绘前定高；已有正文仍在拖动期间跳过换行重排。
        doc = self.document()
        try:
            from ..utils.window_drag_state import any_window_dragging

            if any_window_dragging and not (initial and doc.isEmpty()):
                return
        except ImportError:
            pass

        # 14 = QSS 上下 padding (8 + 4) + 2px 余量；最小高度 44（单行时
        # 文字区 44-12=32px，完整容纳 15px 字号一行不裁切）
        #
        # [PERF] 超长文本 O(1) 快速路径：doc.size() 会强制 QTextDocument 对整篇
        # 做一次全量布局，成本随字符数超线性增长（offscreen 实测：10 万字符
        # 183ms / 30 万 1458ms / 50 万 4556ms）。粘贴几十万字符时 textChanged
        # → 本方法一次全量布局就把主线程钉住数秒，表现即「整个软件卡死」。
        # 两个 O(1) 判据（硬换行数 / 字符数）任一命中即说明内容必然溢出上限，
        # 直接钉到 300，不问布局；与 PlainTextViewer 的
        # _definitely_tall_chars 快速路径同一思路。
        if (
            doc.blockCount() > _TALL_BLOCK_THRESHOLD
            or doc.characterCount() >= _TALL_CHAR_THRESHOLD
        ):
            content_height = 300
        else:
            # 空文档按主字体排版，中文回退字体可能更高。用中英文混排行高
            # 作为下限，避免提示文字被裁切，或输入第一个汉字时才增高。
            content_height = max(int(doc.size().height()) + 14, self.single_line_height())
        if self._suggestion_layout:
            last = self._suggestion_layout.boundingRect().bottom()
            if self._suggestion_hint and self._suggestion_box:
                last = max(last + self.cursorRect().y(), self._suggestion_box[2].bottom())
            content_height = max(content_height, math.ceil(last + doc.documentMargin()) + 14)
        new_height = max(44, min(300, content_height))

        if self.height() != new_height:
            _ime_trace("HEIGHT", f"{self.height()}->{new_height} composing={self._ime_composing}")
            self._adjusting_height = True
            try:
                self.setFixedHeight(new_height)
                # ⭐ 立即 apply 新高度，不等布局 defer → clear 后输入框不回弹
                self.resize(self.width(), new_height)
                self.updateGeometry()
                # 发送按钮位置由 resizeEvent → _position_send_button 同步到位
            finally:
                self._adjusting_height = False
        # 高度未变也要刷：内容变长/变短但高度已在上限（或已在下限）时，
        # `height() != new_height` 分支不执行，而滚动余量已经跨过阈值
        # （粘贴长文本、删除整段都走这条）→ 放在分支外，每次都按真实余量校正。

    def toggle_send_button(self, enable: bool):
        """切换发送/停止模式（enable=True=发送模式, enable=False=停止模式）"""
        if enable:
            self._is_stop_mode = False
            self.send_btn.set_send_mode()
            self.send_btn.setToolTip("发送（Enter）")
            # 切换项目时目标草稿尚未恢复，刷新按钮不能触发 draftTextChanged。
            self._draft_send_enabled = bool(self._media_paths or self.toPlainText().strip())
            self.send_btn.set_send_enabled(self._draft_send_enabled)
        else:
            self.dismiss_suggestion()
            self._is_stop_mode = True
            self.send_btn.set_stop_mode()
            self.send_btn.setToolTip("停止")

        self._sync_external_send_btn()

    def _sync_external_send_btn(self):
        """不再需要外部同步，发送按钮在输入框内部"""
        pass

    def _on_send_click(self):
        """发送/停止按钮点击事件（点击按钮触发）"""
        if self.send_btn.is_stop_mode():
            # 停止模式 → 停止当前请求
            self.toggle_send_button(True)
            self.stopMessageRequested.emit()
        else:
            self._on_enter_send()

    def _on_enter_send(self, inverse: bool = False):
        """Enter 键发送：始终触发发送流程

        与按钮点击不同，Enter 键不检查停止模式，直接发射发送信号。
        main_widget 的 _on_send_clicked 内部会处理：
        - 命令（/xxx）→ 不打断流式直接执行
        - 非命令 + 流式中 → 按设置项路由：插话发送 / 排队发送；
          inverse=True（Ctrl+Enter）恒为设置项的另一行为
        """
        if not self._media_paths and not self.toPlainText().strip():
            return
        # 保存期间 Qt 仍会派发鼠标和键盘事件。重复发送交给第一次请求，避免抢发和双发。
        if self.__dict__.get("_send_pending", False):
            return
        self._send_pending = True
        try:
            if not self._wait_pending_image_saves():
                self._warn_image_save_pending()
                return
        finally:
            self._send_pending = False
        # 直接发送请求，由 main_widget 内部逻辑处理命令/繁忙路由
        if inverse:
            self.sendMessageInverseRequested.emit()
        else:
            self.sendMessageRequested.emit()

    def resizeEvent(self, a0) -> None:
        if a0 is None:
            return
        previous_width = a0.oldSize().width()
        changed = a0.size().width() != previous_width
        anchor = None
        # QTextEdit 在 resizeEvent 里同步换行。先留下视口和光标附近的段落，避免每个拖动事件重排全文。
        if changed and previous_width > 0 and not getattr(self, "_ime_composing", False):
            doc = self.document()
            if doc is not None and doc.blockCount() > 1 and (doc.blockCount() >= 256 or doc.characterCount() >= 32768):
                anchor = self._ensure_draft_layout().before_resize()
        super().resizeEvent(a0)
        if anchor is not None:
            self._draft_layout.after_resize(*anchor)
        self._position_send_button()
        if changed:
            self._fit_input_tip()
        # 窗口 resize → 宽度变化 → 文本换行量变化 → 文档高度变化
        # 必须触发高度重算，否则滚动条会在远未达到 maxHeight 时出现
        self._adjust_height_to_content()

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_input_tip()
        draft_layout = self.__dict__.get("_draft_layout")
        if draft_layout and draft_layout.tail_row:
            draft_layout.start()
        # 首次显示时字体和视口宽度已确定，按实际行高排版，避免首字输入时撑高卡片。
        self._adjust_height_to_content(initial=True)
        if not self._team_recipient and not self.hasFocus():
            self._placeholder_tip_timer.start()
        # 首次显示时同步定位发送按钮——showEvent 在 paintEvent 之前
        # 同步执行，且此时 width()/height() 已由父布局确定。
        # 否则：__init__ 阶段 width/height 都是 0，send_btn 落在 (0, 0)
        # （输入框内的"左边"），要等 resizeEvent → debounce timer(0ms)
        # 异步跑一轮才到右下角——视觉上就是"刚进去按钮在左边，过一会
        # 才到右边"。后续 resize 仍走 debounce timer 路径。
        self._position_send_button()

    def hideEvent(self, event):
        self._placeholder_tip_timer.stop()
        if self._hint_motion is not None:
            self._hint_motion.stop()
        super().hideEvent(event)

    def _position_send_button(self):
        """定右下角（仅兼容兼底）：发送按钮已由 bottom_toolbar 模块迁入工具栏。

        迁移成功时 send_btn 的 parent 不再是输入框，直接跳过；
        若模块未装配（插件 override 等场景），按钮仍留在输入框内，照常定位。
        """
        if self.send_btn is None or self.send_btn.parent() is not self:
            return
        btn_size = self.send_btn.size()
        send_btn_x = self.width() - btn_size.width() - 10
        # 底部偏移与 QSS padding-bottom (4px) 对齐，按钮与文字底缘齐平
        send_btn_y = self.height() - btn_size.height() - 4
        self.send_btn.move(max(0, send_btn_x), max(0, send_btn_y))

    def _flush_completion_query(self, key):
        """导航或确认前同步最新查询，避免按下 Tab 时选到上一批结果。"""
        if key in (Qt.Key_Down, Qt.Key_Up, Qt.Key_PageDown, Qt.Key_PageUp, Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab):
            if self._slash_throttle_timer.isActive():
                self._slash_throttle_timer.stop()
                self._on_slash_throttle_timeout()
            if self._detail_sync_timer.isActive():
                self._detail_sync_timer.stop()
                self._on_detail_sync_timeout()
        elif key not in (Qt.Key_Home, Qt.Key_End):
            return
        if self._at_throttle_timer.isActive():
            self._at_throttle_timer.stop()
            self._on_at_throttle_timeout()

    def keyReleaseEvent(self, event: QKeyEvent):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not event.isAutoRepeat():
            self._suggestion_enter_held = False
        super().keyReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent):
        # 普通可打印按键直接交给 Qt，编辑后的命令和提及仍走 textChanged。
        key = event.key()
        if Qt.Key_Space <= key <= Qt.Key_AsciiTilde and key != Qt.Key_Slash and not event.modifiers():
            super().keyPressEvent(event)
            return
        if event.matches(QKeySequence.Open):
            cursor = self.textCursor()
            pos = cursor.selectionStart()
            path = self._file_mention_object.target_at(self.document(), pos)
            if not path and not cursor.hasSelection():
                path = self._file_mention_object.target_at(self.document(), pos - 1)
            if path and cursor.selectionEnd() - cursor.selectionStart() <= 1:
                event.accept()
                if not event.isAutoRepeat():
                    if isinstance(path, SessionLink):
                        self._file_mention_object.open_path(self, path)
                    else:
                        self._open_file_mention(path)
                return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self._suggestion_enter_held:
            if event.isAutoRepeat():
                event.accept()
                return
            self._suggestion_enter_held = False
        # 强制 / 键直接输入 /，不受中文输入法影响（防止变成、）
        # 仅在光标在输入框第一个字符位置时生效，中间位置仍交给输入法处理
        if event.key() == Qt.Key_Slash and not event.modifiers():
            cursor = self.textCursor()
            if cursor.position() == 0:
                cursor.insertText("/")
                event.accept()
                return

        # 胶囊解封：Backspace/Delete 第一次只解封为纯文本（不删字），
        # 再按才逐字删除；无胶囊紧贴光标时返回 False 走默认行为。
        # 命令 → "/cmd" 回命令列表；文件 → "@相对路径" 回文件卡片
        if event.key() in (Qt.Key_Backspace, Qt.Key_Delete) and not event.modifiers():
            backspace = event.key() == Qt.Key_Backspace
            if self._unfold_command_if_at_cursor(backspace=backspace):
                event.accept()
                return
            if self._unfold_file_mention_if_at_cursor(backspace=backspace):
                event.accept()
                return

        # 历史浏览模式下，↑↓ 始终导航历史，不受命令卡片影响
        in_history_mode = self._history_index >= 0
        if in_history_mode and event.key() == Qt.Key_Escape and not event.modifiers():
            # 无论回看了多少条，都能一步回到进入历史前的正文和附件。
            self.return_from_history()
            event.accept()
            return

        card = self._get_card()
        if not in_history_mode:
            if event.key() == Qt.Key_Escape:
                pending = self._slash_throttle_timer.isActive()
                self._cancel_slash_throttle()
                self._cancel_at_throttle()
                self._detail_sync_timer.stop()
                if pending and not (card and card.is_card_visible):
                    event.accept()
                    return
            elif event.key() == Qt.Key_Tab and self._slash_throttle_timer.isActive() and not (
                card and card.is_card_visible
            ):
                # 首次 Tab 走下方显式补全分支，使用当前文本，只触发一次。
                self._cancel_slash_throttle()
            elif (
                self._slash_throttle_timer.isActive()
                or self._at_throttle_timer.isActive()
                or self._detail_sync_timer.isActive()
            ):
                confirming = event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab)
                selecting = confirming and card and card.is_card_visible and not card.is_detail_mode
                self._flush_completion_query(event.key())
                # 首次查询的信号槽可能刚刚按需创建卡片，旧引用仍是 None。
                card = self._get_card()
                if selecting and not (card and card.is_card_visible):
                    # 确认时最后一个字符使结果变空，不把原本的选中按键当作发送。
                    event.accept()
                    return

        # 在命令参数中输入 @ 时，方向键、Tab 和 Esc 都应作用于当前的文件列表。
        file_card = self._get_file_mention_card()
        browsing_files = file_card and file_card.is_card_visible and not in_history_mode
        if card and card.is_card_visible and not in_history_mode and not (browsing_files and card.is_detail_mode):
            if (
                event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Escape)
                and not event.modifiers()
                and not self._ime_composing
                and not card.is_detail_mode
                and hasattr(card, "navigate_skill_group")
                and card.navigate_skill_group(event.key())
            ):
                event.accept()
                return
            if event.key() == Qt.Key_Down:
                if card.select_next():
                    event.accept()
                    return
            elif event.key() == Qt.Key_Up:
                if card.select_prev():
                    event.accept()
                    return
            elif event.key() in (Qt.Key_PageDown, Qt.Key_PageUp):
                # 按类型分区跳转（置顶/命令/UI 插件/技能/智能体）；detail 模式不抢
                if not card.is_detail_mode:
                    card.select_group(1 if event.key() == Qt.Key_PageDown else -1)
                    event.accept()
                    return
            elif event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab):
                if event.key() == Qt.Key_Tab or not card.is_detail_mode:
                    card.select_current()
                    event.accept()
                    return
            elif event.key() == Qt.Key_Escape:
                card.dismiss()
                self.slashDismissed.emit()
                event.accept()
                return

        if browsing_files:
            mods = event.modifiers()
            key = event.key()
            if key in (Qt.Key_Up, Qt.Key_Down):
                # 方向键可能带小键盘标志。仅 Ctrl 单独按下时跳组，组合选区键交回编辑器，
                # 避免 Ctrl+Shift+↑↓ 穿透到下方的会话切换分支。
                arrow_mods = mods & ~Qt.KeypadModifier
                if arrow_mods == Qt.ControlModifier:
                    file_card.select_group(1 if key == Qt.Key_Down else -1)
                elif arrow_mods:
                    super().keyPressEvent(event)
                    return
                elif key == Qt.Key_Down:
                    file_card.select_next()
                else:
                    file_card.select_prev()
                # 首末项也消费方向键，长按时不突然移动多行草稿的光标。
                event.accept()
                return
            handled = False
            if key == Qt.Key_PageDown and not mods:
                # 按类型分组跳转（智能体/会话/文件）
                file_card.select_group(1)
                event.accept()
                return
            elif key == Qt.Key_PageUp and not mods:
                file_card.select_group(-1)
                event.accept()
                return
            elif key == Qt.Key_Home and not mods:
                # Home/End 在卡片可见期间归卡片（@ 选文件时输入框内容很短，
                # 行首/行尾编辑需求让位于列表导航）；无修饰才抢，Ctrl+Home 仍归输入框
                handled = file_card.select_edge(first=True)
            elif key == Qt.Key_End and not mods:
                handled = file_card.select_edge(first=False)
            if handled:
                event.accept()
                return
            if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab):
                # Tab 优先用于「进入目录」：当前选中目录项 → 进入其下一层列表
                # （DSH 式目录导航，仅浏览模式目录项可进入）
                if key == Qt.Key_Tab and file_card.enter_selected_dir():
                    event.accept()
                    return
                file_card.select_current()
                event.accept()
                return
            if key == Qt.Key_Escape:
                # 两层退出：浏览态深层先回上一层（输入框 @ 后文本随 browseChanged
                # 回写），根层或搜索态才关卡片
                if file_card.go_up():
                    event.accept()
                    return
                file_card.dismiss()
                self.atDismissed.emit()
                event.accept()
                return

        # 补全卡片优先。推荐只在空编辑器里接管无修饰按键，采纳不触发发送。
        if self._suggestion_text and not event.modifiers() and self.can_suggest():
            if event.key() == Qt.Key_Escape:
                self.dismiss_suggestion(dismissed=True)
                event.accept()
                return
            if event.key() in (Qt.Key_Tab, Qt.Key_Right, Qt.Key_Return, Qt.Key_Enter):
                if not event.isAutoRepeat():
                    text = self._suggestion_text
                    self._suggestion_enter_held = event.key() in (Qt.Key_Return, Qt.Key_Enter)
                    self.insertPlainText(text)
                event.accept()
                return

        # Tab 键：开头有 / 时触发补全（detail 模式不触发）
        if event.key() == Qt.Key_Tab:
            # 命令已折叠（确认过）→ 不再重新触发补全：否则 slashTriggered →
            # select_current → insert_command_text 会把「胶囊+已打参数」整段
            # 替换成新胶囊。detail 卡片自身的 Tab 选参数在上面分支已处理，
            # 不受此拦截影响。
            if self._command_mention_at(0) is not None:
                event.accept()
                return
            text = self.toPlainText()
            if text.startswith("/") and not (card and card.is_detail_mode):
                # 模拟 / 触发，然后选择当前项
                self._slash_trigger_pos = 0
                self.slashTriggered.emit(text[1:] if len(text) > 1 else "")
                # 宿主同线程创建并筛选卡片。延迟确认可能误选下一次输入的结果。
                self._tab_complete_if_card_visible()
                event.accept()
                return

        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if event.modifiers() & Qt.ShiftModifier:
                super().keyPressEvent(event)  # 换行
            elif event.modifiers() & Qt.ControlModifier:
                self._on_enter_send(inverse=True)
                event.accept()
            else:
                self._on_enter_send()
                event.accept()
        elif event.key() == Qt.Key_Up:
            if self._history_index >= 0 or not self.toPlainText():
                # 历史浏览模式，或在空输入框按↑
                self._navigate_history(1)
                event.accept()
            elif event.modifiers() & Qt.ControlModifier:
                self.historyUpRequested.emit()
                event.accept()
            else:
                super().keyPressEvent(event)
        elif event.key() == Qt.Key_Down:
            if self._history_index >= 0:
                # 历史浏览模式
                self._navigate_history(-1)
                event.accept()
            elif event.modifiers() & Qt.ControlModifier:
                self.historyDownRequested.emit()
                event.accept()
            else:
                super().keyPressEvent(event)
        else:
            super().keyPressEvent(event)

    def inputMethodEvent(self, event: QInputMethodEvent):
        """拦截输入法事件：光标在开头时输入法提交、→ 替换为/

        中文输入法在输入 / 时会提交 、，这绕过了 keyPressEvent 的拦截。
        通过重写 inputMethodEvent 在 IME 提交阶段拦截、并替换为 /。

        同时追踪 IME 组合状态（preedit），组合进行中时跳过 @ 检测，
        避免每次按键触发卡片刷新打断输入法。
        """
        if _IME_TRACE_ENABLED:
            _ime_trace(
                "IME",
                f"preedit={event.preeditString()!r} commit={event.commitString()!r} "
                f"pos={self.textCursor().position()} focus={_widget_desc(QApplication.focusWidget())}",
            )
        # 追踪 IME 组合状态。判据保持「preedit 非空即组字中」：不用「空事件
        # 保持旧状态」的写法，因为输入法取消组字（Esc）发的同样是一枚全空
        # 事件，那样会让 _ime_composing 永久卡在 True，高度从此不再更新。
        self._ime_composing = bool(event.preeditString())

        if self.textCursor().position() == 0 and event.commitString() == "、":
            cursor = self.textCursor()
            cursor.insertText("/")
            return  # 不调用 super，阻止 IME 提交 、
        super().inputMethodEvent(event)
        # 仅开始或取消组字时，Qt 不一定发出 textChanged。
        self._sync_suggestion_visibility()

    def canInsertFromMimeData(self, source: QMimeData) -> bool:
        """允许拖放/粘贴图片和文件"""
        if source.hasImage() or source.hasUrls():
            return True
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        """重写以处理拖放和粘贴 —— 文件/图片走附件芯片，纯文本走默认"""
        try:
            file_paths = local_file_paths(source)

            # 粘贴剪贴板图片 → 保存到临时文件
            if source.hasImage() and not file_paths:
                img = source.imageData()
                if isinstance(img, QPixmap):
                    # 同进程 clipboard().setPixmap() 写入的剪贴板，同进程回读为
                    # QPixmap（未走系统 CF_DIB 转换）；外部进程截图则为 QImage。
                    img = img.toImage()
                if isinstance(img, QImage) and not img.isNull():
                    # 落 <app_data>/screenshots/paste/：收进数据目录便于统一查看与清理。
                    # resolve() 必要：开发环境 get_app_data_dir() 返回相对路径 .drifox，
                    # 附件路径会写进消息与 DB，必须绝对化才不受 cwd 变化影响。
                    tmp_dir = (base_paths.get_app_data_dir() / "screenshots" / "paste").resolve()
                    tmp_dir.mkdir(parents=True, exist_ok=True)
                    # 可读命名：原为 paste_<uuid8>.png，显示为附件名时是一串无意义
                    # 的十六进制。改为「截图_月日_时分秒.png」，同秒内追加序号防覆盖。
                    stamp = datetime.now().strftime("%m%d_%H%M%S")
                    with _pasting_lock:
                        path = tmp_dir / f"截图_{stamp}.png"
                        seq = 1
                        failed = self.__dict__.get("_failed_image_saves", ())
                        while str(path) in _pasting_images or str(path) in failed or path.exists():
                            path = tmp_dir / f"截图_{stamp}_{seq}.png"
                            seq += 1
                        _pasting_images.add(str(path))
                    # 🛡️ R1：PNG 编码+写盘移出主线程（大截图同步 save 100-500ms
                    # 冻结 UI）。UI 立即返回：附件芯片照常创建；
                    # 发送前 _wait_pending_image_saves 保证文件就绪。
                    self._save_paste_image_async(img, str(path))
                    file_paths.append(str(path))

            if file_paths:
                self.insert_attachments(file_paths)
                return

            # 跨进程剪贴板可能每次读取都要转换全文。长度、附件写入和胶囊清理共用一次读取。
            if source.hasText():
                text = source.text()
                if len(text) > _PASTE_TEXT_ATTACH_CHARS and self._attach_pasted_text(text):
                    return
                # 胶囊复制回来的 U+FFFC 已失去路径属性，留着只会渲染成空白块。
                if _OBJECT_REPLACEMENT in text:
                    cleaned = QMimeData()
                    cleaned.setText(text.replace(_OBJECT_REPLACEMENT, ""))
                    super().insertFromMimeData(cleaned)
                    return

            super().insertFromMimeData(source)

        except Exception:
            try:
                super().insertFromMimeData(source)
            except Exception:
                pass

    def _attach_pasted_text(self, text: str) -> bool:
        """粘贴的超长纯文本 → 落盘为文本附件并插入 inline 胶囊

        优先走 input-context 引用（<app_data>/input-context/<uuid>/<标题>.md）：
        发送时内容直接内联进 prompt，芯片悬停可预览前 420 字。超过该机制
        256 KiB 上限时降级写普通 .txt 附件（发送时只发路径）。
        落盘失败返回 False，调用方退回默认插入，至少不丢内容。
        """
        from ..utils.input_context import create_context

        cleaned = text.replace(_OBJECT_REPLACEMENT, "")
        title = f"粘贴文本_{datetime.now().strftime('%m%d_%H%M%S')}"
        path = None
        try:
            path = create_context(title, cleaned)
        except ValueError:
            # 超过 input-context 256 KiB 上限 → 降级普通 .txt 附件
            try:
                folder = (base_paths.get_app_data_dir() / "attachments" / "paste").resolve()
                folder.mkdir(parents=True, exist_ok=True)
                # 独占创建，同一秒内连续粘贴或多窗口同时写入也不能覆盖已有附件。
                for seq in count():
                    target = folder / (f"{title}_{seq}.txt" if seq else f"{title}.txt")
                    try:
                        with target.open("x", encoding="utf-8") as stream:
                            stream.write(cleaned)
                    except FileExistsError:
                        continue
                    path = str(target)
                    break
            except OSError as e:
                logger.warning(f"[InputArea] 粘贴长文本落盘失败: {e}")
        except OSError as e:
            logger.warning(f"[InputArea] 粘贴长文本落盘失败: {e}")
        if not path:
            return False
        self.insert_attachments([path])
        return True

    def _save_paste_image_async(self, img: QImage, path: str) -> None:
        """粘贴图片后台保存（PNG 编码+写盘移出主线程，避免大图粘贴冻结 UI）

        - QImage 隐式共享（implicit sharing）跨线程安全：主线程不再使用 img
        - 保存失败按路径登记，防止缺图发送，也不阻塞其它会话。
        """
        ev = _ImageSave(path)
        with self._pending_saves_lock:
            self._pending_image_saves.append(ev)

        def _release(saved):
            # 先登记结果再通知等待者，失败的路径在撤销、切换会话后仍可识别。
            with self._pending_saves_lock:
                if not saved:
                    self.__dict__.setdefault("_failed_image_saves", set()).add(path)
                ev.set()
                self._pending_image_saves.remove(ev)
            with _pasting_lock:
                _pasting_images.discard(path)

        def _do_save():
            saved = False
            try:
                with self._paste_save_semaphore:
                    saved = img.save(path)
                if not saved:
                    logger.warning(f"[InputArea] 粘贴图片保存失败: {path}")
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[InputArea] 粘贴图片保存失败: {path}: {e}")
            finally:
                _release(saved)
            if saved:
                try:
                    self.paste_image_saved.emit(path)
                except RuntimeError:
                    pass  # 窗口已关闭

        try:
            threading.Thread(target=_do_save, daemon=True, name="drifox-paste-image-save").start()
        except RuntimeError as e:
            _release(False)
            logger.warning(f"[InputArea] 无法启动图片保存任务: {path}: {e}")

    def _image_save_state(self) -> str:
        with self._pending_saves_lock:
            failed = self.__dict__.get("_failed_image_saves")
            if failed and not failed.isdisjoint(self._media_paths):
                return "failed"
            for task in self._pending_image_saves:
                # 热更新前创建的任务没有路径，仍按旧规则等待。
                if not task.is_set() and (not hasattr(task, "path") or task.path in self._media_paths):
                    return "waiting"
        return "ready"

    def _image_wait_context(self):
        owner_key = self.__dict__.get("_image_draft_key")
        key = owner_key() if owner_key else ()
        if key is None:
            return None
        return key, self.document().revision(), tuple(self._media_paths)

    def _wait_pending_image_saves(self, timeout: float = 5.0) -> bool:
        """发送前等待粘贴图片保存完成（保证附件路径就绪）

        QEventLoop + QTimer 驱动等待：等待期间 UI 事件循环正常运转（不冻结），
        用户仍可交互。正常情况（保存早已完成）立即返回 True；极端情况
        （粘贴后立即发送）最多等待 timeout 秒。

        Returns:
            True 表示当前草稿附件已就绪。超时、失败、关窗或切换草稿均取消此次请求。

        🛡️ 防重入：嵌套 QEventLoop 中用户再次触发发送会递归进入本方法，
        `_waiting_image_saves` 标志阻止递归（外层 wait 已覆盖同一批附件）。
        """
        if getattr(self, "_waiting_image_saves", False):
            return False
        self._image_wait_cancelled = False
        state = self._image_save_state()
        if state != "waiting":
            return state == "ready"

        self._waiting_image_saves = True
        feedback = False
        try:
            from PyQt5 import sip
            from PyQt5.QtCore import QEventLoop

            # 先接入完成信号再复查待保存列表，避免两者之间丢失通知。多个图片逐次唤醒，
            # 每次都确认全部就绪；计时器只为未发出信号的旧任务和超时兜底。
            loop = QEventLoop()
            timer = QTimer(loop)
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            self.paste_image_saved.connect(loop.quit, Qt.QueuedConnection)
            context = self._image_wait_context()
            started = time.monotonic()
            while True:
                # 事件循环会派发切换会话、编辑、关闭甚至销毁事件。先验证归属，再读取保存结果。
                if (
                    self._image_wait_cancelled
                    or sip.isdeleted(self)
                    or context is None
                    or self._image_wait_context() != context
                ):
                    self._image_wait_cancelled = True
                    return False
                state = self._image_save_state()
                if state != "waiting":
                    return state == "ready"
                elapsed = time.monotonic() - started
                if elapsed >= timeout:
                    return False
                # 快速落盘、单纯预览均不闪动发送按钮。慢保存直接复用超时检查，无额外定时器。
                if not feedback and self.__dict__.get("_send_pending") and elapsed * 1000 >= Animations.FAST_MS:
                    if not sip.isdeleted(self.send_btn):
                        self.send_btn.set_saving_images(True)
                        feedback = True
                timer.start(math.ceil(min(0.05, timeout - elapsed) * 1000))
                if loop.exec_() < 0:
                    self._image_wait_cancelled = True
        finally:
            self._waiting_image_saves = False
            if feedback and not sip.isdeleted(self.send_btn):
                self.send_btn.set_saving_images(False)

    def _warn_image_save_pending(self) -> None:
        """切换草稿或关窗时静默取消，保存失败与超时分别提示。"""
        if self.__dict__.get("_image_wait_cancelled"):
            return
        failed = self._image_save_state() == "failed"
        try:
            from ..qt.info_bar import InfoBar, InfoBarPosition
            from .tab_manager_window import TabManagerWindow

            InfoBar.warning(
                "图片保存失败" if failed else "图片仍在保存",
                "请移除保存失败的图片，重新粘贴后再发送" if failed else "粘贴的大图正在后台保存，请稍候再发送",
                parent=TabManagerWindow.get_instance() or self.window() or self,
                duration=3000,
                position=InfoBarPosition.BOTTOM,
            )
        except Exception:  # noqa: BLE001
            logger.debug("[InputArea] 图片保存等待超时（提示失败，静默跳过发送）")

    def _setup_glow_effect(self):
        """设置输入卡片发光效果 — 挂载到父卡片而非输入框自身"""
        self._glow_effect = QGraphicsDropShadowEffect(self)
        self._glow_effect.setBlurRadius(0)
        self._glow_effect.setColor(QColor(201, 168, 92, 0))
        self._glow_effect.setOffset(0, 0)
        # 延迟挂载：等 input_area 加入 _input_card 后再设置
        self._glow_target = None

    def _apply_input_style(self):
        """应用输入框样式 - 融入卡片，无边框

        """
        Colors.refresh()
        qss = f"""
            QTextEdit {{
                background: transparent;
                color: {Colors.INPUT_TEXT};
                border: none;
                border-radius: 16px 16px 0 0;
                padding: 8px 12px 4px 12px;
                selection-background-color: {Colors.SELECTED_BG};
                {get_font_family_css()} {font_size_css(15)};
            }}
            QTextEdit:hover,
            QTextEdit:focus {{
                background: transparent;
                border: none;
            }}
            QTextEdit:focus {{
                color: {Colors.INPUT_FOCUS_TEXT};
            }}
            QTextEdit:disabled {{
                background: transparent;
                border: none;
            }}
            QTextEdit QScrollBar:vertical {{
                background: transparent;
                width: 6px;
                margin: 0;
            }}
            QTextEdit QScrollBar::handle:vertical {{
                background: {Colors.SCROLLBAR_HANDLE_BG};
                border-radius: 3px;
                min-height: 20px;
            }}
            QTextEdit QScrollBar::handle:vertical:hover {{
                background: {Colors.SCROLLBAR_HANDLE_HOVER_BG};
            }}
            QTextEdit QScrollBar::add-line:vertical,
            QTextEdit QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QTextEdit QScrollBar::add-page:vertical,
            QTextEdit QScrollBar::sub-page:vertical {{
                background: none;
            }}
        """
        set_style_sheet_if_changed(self, qss)

        # 行内文件、智能体和命令都使用文档默认字体，须与正文 QSS 字号同步。
        doc = self.document()
        if doc is not None and doc.defaultFont() != self.font():
            doc.setDefaultFont(self.font())

    def _apply_agent_combo_style(self):
        qss = self._build_combo_style()
        set_style_sheet_if_changed(self._agent_combo, qss)

    def _build_combo_style(self) -> str:
        """构建智能体下拉框样式"""
        Colors.refresh()
        # 选中项 TEXT_ACCENT 实心底：真黑主题 accent 为纯白，需自适应前景
        selected_fg = readable_text_on(Colors.TEXT_ACCENT, Colors.BUTTON_TEXT_ON_ACCENT)
        return f"""
            ComboBox {{
                background-color: {Colors.TOOLBAR_BG};
                color: {Colors.INPUT_TEXT};
                border: 1px solid {Colors.INPUT_BORDER};
                border-radius: 10px;
                padding: 3px 10px;
                {get_font_family_css()} {font_size_css(12)};
            }}
            ComboBox:hover {{
                background-color: {Colors.HOVER_BG};
                border-color: {Colors.INPUT_FOCUS_BORDER};
            }}
            ComboBox::drop-down {{
                border: none;
                width: 16px;
            }}
            ComboBox::down-arrow {{
                border-left: 4px solid transparent;
                border-right: 4px solid transparent;
                border-top: 5px solid {Colors.INPUT_TEXT};
                margin-right: 2px;
            }}
            ComboBox AbstractItemView {{
                background-color: {Colors.CONTENT_BG};
                color: {Colors.INPUT_TEXT};
                selection-background-color: {Colors.TEXT_ACCENT};
                selection-color: {selected_fg};
                border: 1px solid {Colors.INPUT_BORDER};
                border-radius: 10px;
                padding: 4px;
            }}
        """

    def refresh_style(self):
        """刷新样式（响应主题切换）"""
        self._apply_input_style()
        self._fit_input_tip()
        # 启动时用户字号可能晚于首次布局加载，字体变化本身不会触发 textChanged。
        self._adjust_height_to_content()
        if hasattr(self, "_agent_combo") and self._agent_combo:
            self._apply_agent_combo_style()

    def _animate_glow(self, target_blur, target_alpha, duration=300):
        try:
            host = self.parent()
            while host and not hasattr(host, "_apply_bottom_input_stack_style"):
                host = host.parent()
            if host:
                host._apply_bottom_input_stack_style(target_alpha > 0)
                return
        except Exception:
            pass
        """后备：刷新输入卡样式（仅样式表，双层 glow 由 host._apply_bottom_input_stack_style 管理）"""
        if not self._glow_effect:
            return
        try:
            Colors.refresh()
            # 延迟定位父卡片
            if self._glow_target is None:
                card = self.parent()
                while card and not hasattr(card, "_input_card"):
                    card = card.parent()
                if card and hasattr(card, "_input_card"):
                    self._glow_target = card._input_card
            if self._glow_target:
                # 后备样式：与 main_widget._apply_bottom_input_stack_style 保持一致
                # （一体舱单色底，无渐变；不再 setGraphicsEffect，_input_card 已有
                # _input_card_primary_shadow 管理主光）
                if target_alpha > 0:
                    self._glow_target.setStyleSheet(f"""
                        QWidget {{
                            background: {Colors.INPUT_FOCUS_BG_END};
                            border: 2px solid {Colors.INPUT_FOCUS_BORDER};
                            border-bottom: none;
                            border-top-left-radius: 16px;
                            border-top-right-radius: 16px;
                            border-bottom-left-radius: 0px;
                            border-bottom-right-radius: 0px;
                        }}
                    """)
                else:
                    self._glow_target.setStyleSheet(f"""
                        QWidget {{
                            background: {Colors.INPUT_BG_END};
                            border: 1px solid {Colors.INPUT_BORDER};
                            border-bottom: none;
                            border-top-left-radius: 16px;
                            border-top-right-radius: 16px;
                            border-bottom-left-radius: 0px;
                            border-bottom-right-radius: 0px;
                        }}
                    """)
        except Exception:
            pass

    def focusInEvent(self, event):
        try:
            super().focusInEvent(event)
            _ime_trace("FOCUS_IN", _widget_desc(self))
            self._placeholder_tip_timer.stop()
            self._animate_glow(25, 180, 250)
            self._ime_composing = False  # 重新获得焦点时重置 IME 组合状态
            self._sync_suggestion_visibility()
            QTimer.singleShot(0, self._ensure_cursor_visible)
        except Exception:
            pass

    def focusOutEvent(self, event):
        try:
            super().focusOutEvent(event)
            _ime_trace("FOCUS_OUT", f"next={_widget_desc(QApplication.focusWidget())}")
            if self.isVisible() and not self._team_recipient:
                self._placeholder_tip_timer.start()
            self._animate_glow(0, 0, 200)
            # 延迟检查失焦后的焦点去向：点击 CommandCard 项时焦点可能短暂转移，
            # 这里用 0ms 延迟等焦点稳定后再判断焦点是否在命令卡片子树中。
            # 若焦点在卡片内 → 保持卡片可见；若焦点在外（真正失焦）→ 关闭卡片。
            QTimer.singleShot(0, self._deferred_focus_check_dismiss)
        except Exception:
            pass

    def _deferred_focus_check_dismiss(self):
        """失焦延迟检查：若焦点仍在输入框或在卡片内，不关闭卡片"""
        focused = QApplication.focusWidget()
        if focused is self:
            return

        # 检查命令卡片
        card = self._get_card()
        if card and card.is_card_visible:
            if focused:
                p = focused
                while p:
                    if p is card:
                        return
                    p = p.parent()
            card.dismiss()
            self.slashDismissed.emit()

        # 检查文件提及卡片
        file_card = self._get_file_mention_card()
        if file_card and file_card.is_card_visible:
            if focused:
                p = focused
                while p:
                    if p is file_card:
                        return
                    p = p.parent()
            file_card.dismiss()
            self.atDismissed.emit()

    def _trace_focus_changed(self, old, new):
        """全应用焦点变化：谁在打字时把焦点从输入框抢走"""
        _ime_trace("FOCUS", f"{_widget_desc(old)} -> {_widget_desc(new)}")

    def _ensure_cursor_visible(self):
        cursor = self.textCursor()
        if cursor.position() > 0:
            self.ensureCursorVisible()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            # ExactHit 排除行尾空白；坐标从视口转换到可滚动的文档。
            pos = event.localPos() + QPointF(self.horizontalScrollBar().value(), self.verticalScrollBar().value())
            index = self.document().documentLayout().hitTest(pos, Qt.ExactHit)
            if index >= 0 and self.document().characterAt(index) == _OBJECT_REPLACEMENT:
                cursor = QTextCursor(self.document())
                cursor.setPosition(index)
                cursor.movePosition(QTextCursor.NextCharacter, QTextCursor.KeepAnchor)
                fmt = cursor.charFormat()
                path = fmt.stringProperty(_FILE_MENTION_PATH_PROP)
                if fmt.objectType() == _FILE_MENTION_TYPE and AttachmentChip.supports_image_preview(path):
                    event.accept()
                    self.imagePreviewRequested.emit(path)
                    return
        super().mouseDoubleClickEvent(event)

    def _open_file_mention(self, path):
        self._file_mention_object.open_path(self, path)

    def viewportEvent(self, event):
        # 旧草稿及撤销栈中的字符格式可能仍带 tooltip，不改写文档以免破坏撤销。
        if event.type() == QEvent.ToolTip and self._file_mention_object.path_at(self, event.pos()):
            event.accept()
            return True
        return super().viewportEvent(event)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        self._file_mention_object.handle_pointer(self, event)

    def mousePressEvent(self, event):
        self._file_mention_object.handle_pointer(self, event)
        # 点击时退出历史浏览模式
        # 注意：点击输入框内不主动 dismiss 命令卡片 —— 卡片跟随输入框失焦关闭
        # （见 focusOutEvent），这样点击卡片项或在输入框内继续编辑时卡片仍可见。
        if self._history_index >= 0:
            self._reset_history_mode()
            # 点击采用这条历史时正文没变，Qt 不会再发 textChanged。
            self.draftTextChanged.emit(self.toPlainText())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self._file_mention_object.handle_pointer(self, event)

    def wheelEvent(self, event):
        # 输入框内滚轮不主动 dismiss 命令卡片 —— 同 mousePressEvent
        super().wheelEvent(event)

    def clear(self):
        """重写 clear 方法，清空输入时退出历史浏览模式"""
        self._reset_history_mode()
        self._media_aliases.clear()
        self._media_base = None
        super().clear()

    def contextMenuEvent(self, event):
        """Phase E：接管输入框右键菜单——cut/copy/paste（按可用性置灰）+ 追加插件项"""
        from .rounded_menu import ActionMenu

        menu = ActionMenu(self)
        # 禁用态走 Qt 自身判据：空选区时 cut/copy 无意义，剪贴板无可用内容时 paste 无意义
        has_selection = self.textCursor().hasSelection()
        cut_act = menu.addAction("剪切")
        cut_act.setEnabled(has_selection)
        cut_act.triggered.connect(lambda: self.cut())
        copy_act = menu.addAction("复制")
        copy_act.setEnabled(has_selection)
        copy_act.triggered.connect(lambda: self.copy())
        paste_act = menu.addAction("粘贴")
        paste_act.setEnabled(self.canPaste())
        paste_act.triggered.connect(lambda: self.paste())
        # 插件菜单项注入（main_widget 提供方法）
        win = self.window()
        builder = getattr(win, "_build_plugin_input_menu", None)
        if callable(builder):
            try:
                builder(menu)
            except Exception:
                pass
        menu.exec_once(event.globalPos())

    def closeEvent(self, event):
        """关闭时摘除拖放 OLE 注册，避免析构后 drop target 回调 COM failfast。"""
        self._image_wait_cancelled = True
        try:
            self.setAcceptDrops(False)
        except (RuntimeError, AttributeError):
            pass
        super().closeEvent(event)


def _outline_axis(start, length, shift, ratio, cap, pad):
    """仅从直边减去整物理像素，保留两个圆角在目标画布上的亚像素位置。"""
    physical, step = ratio.as_integer_ratio()
    first = start * ratio + shift
    origin = math.floor((first - pad * ratio) / physical) * physical
    minimum = 2 * cap + 4
    span = minimum + (length - minimum) % step
    last = first + span * ratio
    # 源切片用整物理像素，目标还原为控件局部坐标。相邻切片共用分界线。
    src = (
        0,
        math.ceil(first + cap * ratio) - origin,
        math.floor(last - cap * ratio) - origin,
        math.ceil(last + pad * ratio) - origin,
    )
    near = (origin - shift) / ratio
    far = near + length - span
    dest = (near, near + src[1] / ratio, far + src[2] / ratio, far + src[3] / ratio)
    return (first - origin) / ratio, span, src, dest


class InputGlowUnderlay(QWidget):
    """沿输入框和工具栏的共同外轮廓绘制投影与焦点环，鼠标事件穿透。"""

    DEFAULT_RADIUS = 18

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._dark = False
        self._color = QColor(201, 168, 92)
        self._primary_alpha = 0
        self._primary_blur = 0
        self._ambient_alpha = 0
        self._ambient_blur = 0
        self._pill_x = 0
        self._pill_y = 0
        self._pill_w = 0
        self._pill_h = 0
        self._radius = self.DEFAULT_RADIUS
        # 辉光过渡动画：0..1 归一化插值 + from/target 快照，retarget 时从当前值续接
        self._glow_anim: Optional[QVariantAnimation] = None
        self._ring_key = None
        self._ring_image: QPixmap | None = None
        self._draft_height = 0
        self._toolbar_height = 0
        self._surface = QColor()
        self._glow_from: tuple = (0, 0, 0, 0)
        self._glow_target: tuple = (0, 0, 0, 0)

    def set_draft_fade(self, full_height: int = 0, toolbar_height: int = 0):
        """复用透明的焦点环图层，让草稿随实际高度淡出，不给编辑器挂图形效果。"""
        self._draft_height = full_height
        self._toolbar_height = toolbar_height
        self.update()

    def set_color(self, color: QColor, *, dark: bool = False, surface: str = ""):
        self._surface = QColor(surface)
        c = QColor(color)
        if c.rgb() == self._color.rgb() and dark == self._dark:
            return
        self._dark = dark
        self._color = c
        # 换色后旧色 pen 不能再复用，否则光晕停在上一套主题色
        _HALO_PEN_CACHE.clear()
        self.update()

    def set_glow(
        self,
        primary_alpha: int,
        primary_blur: int,
        ambient_alpha: int,
        ambient_blur: int,
    ):
        if (
            primary_alpha == self._primary_alpha
            and primary_blur == self._primary_blur
            and ambient_alpha == self._ambient_alpha
            and ambient_blur == self._ambient_blur
        ):
            return
        self._primary_alpha = max(0, int(primary_alpha))
        self._primary_blur = max(0, int(primary_blur))
        self._ambient_alpha = max(0, int(ambient_alpha))
        self._ambient_blur = max(0, int(ambient_blur))
        update_outline(self, QRect(self._pill_x, self._pill_y, self._pill_w, self._pill_h), self._radius)

    def animate_glow_to(
        self,
        primary_alpha: int,
        primary_blur: int,
        ambient_alpha: int,
        ambient_blur: int,
        duration: int = 200,
    ):
        """辉光参数平滑过渡到目标值（聚焦/失焦切换用）

        中途反向切换时从当前实际值续接（retarget），不会跳回起点。
        reduced-motion 开启时直接落终值。
        """
        target = (
            max(0, int(primary_alpha)),
            max(0, int(primary_blur)),
            max(0, int(ambient_alpha)),
            max(0, int(ambient_blur)),
        )
        current = (
            self._primary_alpha,
            self._primary_blur,
            self._ambient_alpha,
            self._ambient_blur,
        )
        # 同一轮焦点/主题通知可能多次到达，重复目标不能重置时钟。
        if self._glow_anim is not None:
            if (
                self._glow_anim.state() == QVariantAnimation.Running
                and self._glow_target == target
                and duration > 0
                and Animations.motion_enabled()
            ):
                return
            self._glow_anim.stop()
        if target == current:
            return
        if self._glow_anim is None:
            self._glow_anim = QVariantAnimation(self)
            self._glow_anim.valueChanged.connect(self._on_glow_anim_tick)
        self._glow_from = current
        self._glow_target = target
        if not retarget(self._glow_anim, 0, 1, duration=duration, curve=Animations.EASE_HOVER):
            self.set_glow(*target)

    def _on_glow_anim_tick(self, t: float):
        t = max(0.0, min(1.0, float(t)))
        f = self._glow_from
        d = self._glow_target
        self.set_glow(
            f[0] + (d[0] - f[0]) * t,
            f[1] + (d[1] - f[1]) * t,
            f[2] + (d[2] - f[2]) * t,
            f[3] + (d[3] - f[3]) * t,
        )

    def set_pill_geometry(
        self,
        pill_x: int,
        pill_y: int,
        pill_w: int,
        pill_h: int,
        radius: int = DEFAULT_RADIUS,
    ):
        if (
            pill_x == self._pill_x
            and pill_y == self._pill_y
            and pill_w == self._pill_w
            and pill_h == self._pill_h
            and radius == self._radius
        ):
            return
        # 高度变化一律走下面的重绘：MainWidget._position_input_glow_underlay
        # 每拍无条件 setGeometry（underlay 高度 = 胶囊高度 + 2*margin），resize
        # 自身就会 invalidate backing store 并重绘；在此做 1px 去抖只会把
        # _pill_h 基准提前挪走，绘制次数不变、零收益。若将来把 setGeometry
        # 改成条件调用，才需要重新考虑高度抖动去抖。
        self._pill_x = int(pill_x)
        self._pill_y = int(pill_y)
        self._pill_w = max(0, int(pill_w))
        self._pill_h = max(0, int(pill_h))
        self._radius = max(0, int(radius))
        self.update()

    def has_visible_glow(self) -> bool:
        return (
            self._pill_w > 0
            and self._pill_h > 0
            and (
                (self._primary_alpha > 0 and self._primary_blur > 0)
                or (self._ambient_alpha > 0 and self._ambient_blur > 0)
            )
        )

    def paintEvent(self, event):
        if self._pill_w <= 0 or self._pill_h <= 0:
            return

        rect = QRectF(self._pill_x, self._pill_y, self._pill_w, self._pill_h)
        if self._draft_height and self._surface.isValid():
            # 输入卡内边距 8px。草稿在上方约三分之一的行程内渐隐，避免文字被腰斩。
            visible = self._pill_h - self._toolbar_height
            if 8 < visible < self._draft_height:
                color = QColor(self._surface)
                color.setAlphaF(min(1.0, 3 * (1 - visible / self._draft_height)))
                fade = QPainter(self)
                fade.fillRect(self._pill_x + 8, self._pill_y + 8, self._pill_w - 16, visible - 8, color)
                fade.end()

        # 文字或光标只弄脏圆角内侧时，外圈没有任何像素需要绘制。
        dirty = QRectF(event.rect())
        inset = self._radius + 1
        if rect.adjusted(inset, 1, -inset, -1).contains(dirty) or rect.adjusted(1, inset, -1, -inset).contains(dirty):
            return
        # 圆角保持原始像素，直边只需一小段样本。拖宽、换行和多行粘贴复用同一张图。
        painter = QPainter(self)
        self._draw_outline(painter, rect, dirty)
        painter.end()

    def _draw_outline(self, painter: QPainter, rect: QRectF, dirty: QRectF) -> None:
        ratio = painter.device().devicePixelRatioF()
        step = ratio.as_integer_ratio()[1]
        cap = self._radius + 2
        pad = max(10, self._ambient_blur + 1, self._primary_blur + 1)
        side = 2 * cap + 4
        transform = painter.deviceTransform()
        if (
            step > 4
            or min(rect.width(), rect.height()) < side
            or (side + 2 * (pad + step)) * ratio > 512
            or transform.m11() != ratio
            or transform.m22() != ratio
            or transform.isRotating()
        ):
            self._paint_outline(painter, rect)
            return

        left, width, sx, xs = _outline_axis(rect.x(), rect.width(), transform.dx(), ratio, cap, pad)
        top, height, sy, ys = _outline_axis(rect.y(), rect.height(), transform.dy(), ratio, cap, pad)
        sample = QRectF(left, top, width, height)
        key = (
            ratio,
            self._radius,
            self._dark,
            self._color.rgb(),
            sample,
            self._primary_alpha,
            self._primary_blur,
            self._ambient_alpha,
            self._ambient_blur,
        )
        if key != self._ring_key or self._ring_image is None:
            image = QPixmap(sx[3], sy[3])
            image.setDevicePixelRatio(ratio)
            image.fill(Qt.GlobalColor.transparent)
            layer = QPainter(image)
            self._paint_outline(layer, sample)
            layer.end()
            self._ring_key, self._ring_image = key, image
        for x, y in ((0, 0), (1, 0), (2, 0), (0, 1), (2, 1), (0, 2), (1, 2), (2, 2)):
            dest = QRectF(xs[x], ys[y], xs[x + 1] - xs[x], ys[y + 1] - ys[y])
            if dirty.intersects(dest):
                source = QRectF(sx[x], sy[y], sx[x + 1] - sx[x], sy[y + 1] - sy[y])
                painter.drawPixmap(dest, self._ring_image, source)

    def hideEvent(self, event):
        if self._glow_anim is not None and self._glow_anim.state() == QVariantAnimation.Running:
            self._glow_anim.stop()
            self.set_glow(*self._glow_target)
        self._ring_image = self._ring_key = None
        super().hideEvent(event)

    def _paint_outline(self, painter: QPainter, rect: QRectF):
        painter.setRenderHint(QPainter.Antialiasing)
        # 上层控件只能画轮廓外侧，防止投影压暗文字或在工具栏接缝处叠色。
        outside = QPainterPath()
        outside.addRect(QRectF(painter.viewport()))
        outside.addRoundedRect(rect, self._radius, self._radius)
        painter.setClipPath(outside)

        shadow = 0x080B12 if self._dark else 0x17233C
        self._paint_rings(painter, rect.translated(0, 1), shadow, 8, 36 if self._dark else 12)
        self._paint_rings(painter, rect.translated(0, 1), shadow, 3, 32 if self._dark else 10)
        if self.has_visible_glow():
            self._paint_rings(painter, rect, self._color.rgb(), self._ambient_blur, self._ambient_alpha)
            self._paint_rings(painter, rect, self._color.rgb(), self._primary_blur, self._primary_alpha)

    def _paint_rings(self, painter: QPainter, rect: QRectF, rgb: int, blur: int, alpha: int):
        """按物理像素向外衰减，避免高分屏上相邻的 1px 画笔之间出现空隙。"""
        if blur <= 0 or alpha <= 0:
            return
        ratio = painter.device().devicePixelRatioF()
        steps = max(1, round(blur * ratio))
        for i in range(steps):
            opacity = round(alpha * math.exp(-((2 * i / steps) ** 2)))
            if opacity < 1:
                break
            painter.setPen(_halo_pen(rgb, min(255, opacity)))
            offset = (i + 0.5) / ratio
            r = self._radius + offset
            painter.drawRoundedRect(rect.adjusted(-offset, -offset, offset, offset), r, r)


class PlaceholderHighlighter(QSyntaxHighlighter):
    """[[filename]] 占位符语法高亮

    样式刻意做得克制（主题强调色 + 淡底，不加粗）：正文里出现 [[...]] 现在只是
    「这是一个附件引用标记」的提示，而不是附件的主体呈现 —— 主体在附件栏的 chip 上。
    旧实现的「金色加粗」过于抢眼，满屏方括号正是「附件显示很简陋」的直接观感来源。
    """

    def __init__(self, document):
        super().__init__(document)
        self._fmt = QTextCharFormat()
        self.refresh_theme()

    def refresh_theme(self):
        """主题切换后重取颜色

        必须走 qcolor_from_token：主题 YAML 里的色值是 rgba(r,g,b,a) 写法，
        QColor(str) 不认这种格式（实测 isValid() == False），直接传会静默失效。
        """
        Colors.refresh()
        self._fmt.setForeground(qcolor_from_token(Colors.INPUT_FOCUS_BORDER))
        self._fmt.setBackground(qcolor_from_token(Colors.TOOLBAR_BG))
        self._fmt.setFontWeight(QFont.Normal)
        self.rehighlight()

    def highlightBlock(self, text: str):
        if "[[" not in text:
            return
        spans = ((m.start(), m.end(), self._fmt) for m in placeholder_matches(text))
        for start, end, fmt in _qt_spans(text, spans):
            self.setFormat(start, end - start, fmt)


class AttachmentChip(QFrame):
    """附件标签块：文件类型图标 + 文件名 + 删除按钮

    尺寸约定（直接影响外层 FlowLayout 的 minimumWidth，进而影响 QSplitter 布局）：

    - 高度固定 26px，圆角 13px（半高胶囊）。
    - 文件名中间省略，像素上限 :data:`_MAX_NAME_WIDTH`；
      chip 整体宽度上限 :data:`_MAX_CHIP_WIDTH` 兜底。
      两者共同保证单个 chip 不会宽到把父布局顶开。

    配色约定：**禁止硬编码 rgba(255,255,255,x)**。该写法在浅色主题下是「白叠白」，
    完全不可见（本项目反复出现的缺陷模式）。一律取 :class:`Colors` 的大写属性，
    它们由主题 YAML 自动填充，是主题感知的安全值。
    """

    removed = pyqtSignal(str)  # file path
    imagePreviewRequested = pyqtSignal(str)

    #: 文件名最大像素宽度，超出部分中间省略
    _MAX_NAME_WIDTH = 148
    #: chip 整体宽度硬上限（兜底，防止极端长名顶开布局）
    _MAX_CHIP_WIDTH = 210
    #: chip 固定高度
    _CHIP_HEIGHT = 26
    #: 图片附件的内嵌缩略图尺寸与圆角
    _MEDIA_SIZE = (104, 78)
    _THUMB_SIZE = 20
    _THUMB_RADIUS = 5
    #: hover 可预览缩略图的图像扩展名（与 _FILE_ICON_MAP 图片行一致；
    #  svg/ico 依赖 Qt 图像插件能力，读取失败自动回退纯文本 tooltip）
    _IMAGE_PREVIEW_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg", ".ico")

    # 文件扩展名 → AppIcon 映射
    # 注意：单元素元组必须写尾随逗号，否则 (".cs") 是 str，
    # ``ext in exts`` 会退化成子串判断（历史 bug，曾漏掉三处逗号）。
    _FILE_ICON_MAP: dict[tuple[str, ...], AppIcon] = {
        # 代码
        (".py", ".pyw", ".pyx"): AppIcon.CODE,
        (".js", ".jsx", ".mjs", ".cjs"): AppIcon.CODE,
        (".ts", ".tsx"): AppIcon.CODE,
        (".html", ".htm", ".css", ".scss", ".less"): AppIcon.CODE,
        (".java", ".kt", ".kts"): AppIcon.CODE,
        (".cpp", ".c", ".h", ".hpp", ".hxx", ".cxx", ".cc"): AppIcon.CODE,
        (".cs",): AppIcon.CODE,
        (".go", ".rs", ".rb", ".php"): AppIcon.CODE,
        (".swift", ".m", ".mm"): AppIcon.CODE,
        (".sql",): AppIcon.CODE,
        (".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd"): AppIcon.COMMAND_PROMPT,
        # 图片
        (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg", ".ico"): AppIcon.IMAGE_EXPORT,
        # 视频
        (".mp4", ".avi", ".mov", ".mkv", ".wmv", ".flv", ".webm", ".m4v"): AppIcon.VIDEO,
        # 音频
        (".mp3", ".wav", ".flac", ".aac", ".ogg", ".wma", ".m4a"): AppIcon.MUSIC,
        # 压缩包
        (".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".zst"): AppIcon.ZIP_FOLDER,
        # 文档/数据
        (".pdf",): AppIcon.DOCUMENT,
        (".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"): AppIcon.DOCUMENT,
        (".txt", ".md", ".rst", ".log"): AppIcon.DOCUMENT,
        (".json", ".xml", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf"): AppIcon.DOCUMENT,
        (".csv", ".tsv"): AppIcon.DOCUMENT,
    }

    def __init__(self, filepath: str, parent=None, *, readonly_name: str | None = None):
        super().__init__(parent)
        self._readonly_name = readonly_name
        self.filepath = filepath
        self._missing = not os.path.exists(filepath)
        self._press_pos = None
        self._media = False
        self._setup_ui()

    def _setup_media(self):
        self._media = True
        from .attachment_preview import AttachmentPreview

        self.setFixedSize(*self._MEDIA_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(os.path.basename(self.filepath))
        self._preview = AttachmentPreview(self.filepath, (102, 76), 9, self)
        self._preview.move(1, 1)
        self._close_btn = QPushButton(self)
        self._close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._close_btn.setAccessibleName("移除 " + self.accessibleName())
        self._close_btn.setIcon(AppIcon.CLOSE.icon(color=QColor(Qt.GlobalColor.white)))
        self._close_btn.setIconSize(QSize(12, 12))
        self._close_btn.clicked.connect(lambda: self.removed.emit(self.filepath))
        self._close_btn.hide()
        self._configure_media_controls()
        self.refresh_theme()

    def _configure_media_controls(self):
        # 鼠标操作保留正文焦点，键盘导航由预览图绘制单层焦点框。
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        # 扩大命中区，保持原来的点击中心。QSS 的 margin 会吃掉按钮边缘的点击。
        self._close_btn.setFixedSize(24, 24)
        self._close_btn.move(self.width() - 26, 2)
        self._close_btn.setStyleSheet(
            "QPushButton { background: rgba(0,0,0,158); border: none; border-radius: 12px; }"
            "QPushButton:hover { background: rgba(0,0,0,210); }"
            "QPushButton:pressed { background: rgba(0,0,0,235); }"
        )

    def _open_media(self):
        from .attachment_media import is_video
        if is_video(self.filepath):
            from PyQt5.QtCore import QUrl
            from PyQt5.QtGui import QDesktopServices

            QDesktopServices.openUrl(QUrl.fromLocalFile(self.filepath))
        else:
            self.imagePreviewRequested.emit(self.filepath)

    def keyPressEvent(self, event):
        if self._media and event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.removed.emit(self.filepath)
        elif self._media and event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self._open_media()
        else:
            super().keyPressEvent(event)

    def sync_media_hover(self, hovered: bool):
        """重排不会可靠触发 Enter/Leave，补位时按钮与描边必须同时到位。"""
        if self._preview is None:
            return
        self._preview._hover.set_hovered(hovered, animate=False)
        if hovered:
            self._close_btn.show()
            # Qt 仍可能把已移走的控件当作鼠标所在项。补位项主动接收外层的离开事件。
            tray = self.parentWidget()
            if tray is not None:
                tray.setAttribute(Qt.WidgetAttribute.WA_Hover)
                tray.installEventFilter(self)
        else:
            self._hide_media_close()

    def eventFilter(self, a0, a1):
        if a0 is self.parentWidget() and a1 is not None:
            outside = isinstance(a1, QHoverEvent) and not self.geometry().contains(a1.pos())
            if outside or a1.type() == QEvent.Type.Leave:
                self.sync_media_hover(False)
        return super().eventFilter(a0, a1)

    def _hide_media_close(self):
        if self._media and not self._close_btn.isHidden():
            self._close_btn.hide()
            tray = self.parentWidget()
            if tray is not None:
                tray.removeEventFilter(self)

    def hideEvent(self, a0):
        self._hide_media_close()
        super().hideEvent(a0)

    def leaveEvent(self, a0):
        self._hide_media_close()
        super().leaveEvent(a0)

    @classmethod
    def supports_image_preview(cls, path: str) -> bool:
        return os.path.splitext(path)[1].lower() in cls._IMAGE_PREVIEW_EXTS

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._media:
            self._press_pos = event.pos()
            event.accept()
            return
        self._press_pos = None
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        press = self._press_pos
        self._press_pos = None
        if event.button() == Qt.LeftButton and press is not None:
            moved = (event.pos() - press).manhattanLength()
            if moved <= QApplication.startDragDistance() and self.rect().contains(event.pos()):
                event.accept()
                self._open_media()
                return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        # 单击已在 mouseReleaseEvent 里打开预览；双击的第二次按下不再重复触发。
        if event.button() == Qt.LeftButton and self._media:
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    @staticmethod
    def _get_file_icon(filepath: str, *, is_directory: bool | None = None) -> AppIcon:
        """根据文件扩展名返回对应的 AppIcon"""
        if is_directory is None:
            is_directory = os.path.isdir(filepath)
        if is_directory:
            return AppIcon.FOLDER
        ext = os.path.splitext(filepath)[1].lower()
        for exts, icon in AttachmentChip._FILE_ICON_MAP.items():
            if ext in exts:
                return icon
        return AppIcon.DOCUMENT

    @staticmethod
    def _human_size(path: str) -> str:
        """人类可读的文件大小；目录或读取失败返回空串"""
        try:
            if os.path.isdir(path):
                return "文件夹"
            size = os.path.getsize(path)
        except OSError:
            return ""
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
            size /= 1024
        return ""

    def _setup_ui(self):
        from .attachment_media import is_media
        from html import escape

        from ..utils.input_context import context_file, read_context
        from .elided_label import _ElidedLabel

        if self._readonly_name is None and is_media(self.filepath):
            self._setup_media()
            return
        context = context_file(self.filepath)
        self._is_context = context is not None
        Colors.refresh()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(5, 0, 3, 0)
        layout.setSpacing(5)

        self._preview = None
        self._icon_widget = self._file_icon_widget(context)
        layout.addWidget(self._icon_widget, 0, Qt.AlignVCenter)

        # 按最终字体和可用宽度省略。引用保留元素序号，普通附件保留扩展名。
        name = os.path.basename(self.filepath.rstrip(os.sep)) or self.filepath
        self._label = _ElidedLabel(parent=self, elide_mode=Qt.ElideRight if context else Qt.ElideMiddle)
        self._label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self._label.setMaximumWidth(self._MAX_NAME_WIDTH)
        self._label.setTextFormat(Qt.PlainText)
        if self._readonly_name is not None:
            name = self._readonly_name
        if context:
            name = context.stem
        self._apply_name_color()
        self._label.setText(name)
        self._label.setToolTip("")  # 使用胶囊自身的完整路径或引用预览
        layout.addWidget(self._label)

        if self._readonly_name is None:
            # 删除按钮：16x16 命中区，图标 9x9 保持视觉轻盈
            # （原实现是 10x10 按钮，图标几乎看不见且难点中）
            self._close_btn = TransparentToolButton(AppIcon.CLOSE, self)
            self._close_btn.setFixedSize(16, 16)
            self._close_btn.setIconSize(QSize(11, 11))
            self._close_btn.setToolTip("移除")
            self._close_btn.setCursor(Qt.PointingHandCursor)
            self._close_btn.clicked.connect(lambda: self.removed.emit(self.filepath))
            layout.addWidget(self._close_btn)

            # 整体样式：QFrame 的 border-radius 渲染更可靠，:hover 伪态支持更好
        self.setFixedHeight(self._CHIP_HEIGHT)
        self.setMaximumWidth(self._MAX_CHIP_WIDTH)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._apply_style()

        # tooltip 与 hover 预览：图像附件悬停时在气泡内出大图，读取失败自动回退纯文本
        if context and not self._missing:
            # 页面文字按纯文本展示，避免 Qt 将其中的 HTML 当作富文本渲染。
            preview = (read_context(self.filepath) or "")[:420]
            self.setToolTip("<b>" + escape(name) + "</b><br>" + escape(preview).replace("\n", "<br>"))
            self.setAccessibleName(name)
            if self._readonly_name is None:
                self._close_btn.setAccessibleName("移除 " + name)
            return
        if self._readonly_name is not None:
            self.setToolTip(self.filepath)
            self.setAccessibleName(self.filepath)
            self.setFocusPolicy(Qt.TabFocus)
            return
        self.setAccessibleName(name)
        self._close_btn.setAccessibleName("移除 " + name)
        self._update_tooltip()

    def _file_icon_widget(self, context):
        icon = IconWidget(self)
        icon.setIcon(AppIcon.LINK if context else self._get_file_icon(self.filepath))
        icon.setFixedSize(14, 14)
        return icon

    def set_width_limit(self, width: int):
        limit = min(self._MAX_CHIP_WIDTH, width)
        if self._is_context and self._readonly_name is not None:
            # 窄栏优先保留引用序号，避免「元素 10」和「元素 1」混淆。
            prefix, sep, _ = self.accessibleName().partition(" · ")
            if sep:
                layout = self.layout()
                inset = layout.contentsMargins().left() + layout.contentsMargins().right() + 2 * self.frameWidth()
                needed = self._label.fontMetrics().horizontalAdvance(prefix + "…")
                self._icon_widget.setHidden(needed + self._icon_widget.width() + layout.spacing() + inset > limit)
        if self.maximumWidth() != limit:
            self.setMaximumWidth(limit)

    def _apply_name_color(self):
        color = Colors.REALTIME_ERROR if self._missing else Colors.INPUT_TEXT
        self._label.setStyleSheet(
            f"color: {color}; {get_font_family_css()} {font_size_css(12)}"
            " background: transparent; border: none; padding: 0;"
        )

    def _update_tooltip(self):
        size_text = self._human_size(self.filepath)
        tip = self.filepath + (f"\n{size_text}" if size_text else "")
        if self._missing:
            tip += "\n⚠ 文件已不存在，发送时将被忽略"
        if self.supports_image_preview(self.filepath):
            tip += "\n单击预览与标注"
        self.setToolTip(tip)

    def enterEvent(self, a0):
        if self._preview is not None:
            # 进入相邻项时清掉未退完的描边，避免快速划过留下多个蓝框。
            parent = self.parentWidget()
            if parent is not None:
                for chip in parent.findChildren(AttachmentChip, options=Qt.FindChildOption.FindDirectChildrenOnly):
                    if chip is not self:
                        chip.sync_media_hover(False)
            self._close_btn.show()
            self._preview.refresh()
        super().enterEvent(a0)

    def refresh_thumbnail(self):
        """粘贴图片异步落盘后，重试可能已读取过半成品的预览。"""
        was_missing = self._missing
        self._missing = not os.path.exists(self.filepath)
        if was_missing != self._missing:
            self.refresh_theme()
        if self._preview is not None:
            self._preview.refresh(force=True)
        else:
            self._update_tooltip()

    def _apply_style(self):
        """按当前主题与文件状态生成样式表

        所有颜色取自 Colors（主题感知）。hover 时边框切换为主题强调色，
        比单纯加深背景更容易被察觉。
        """
        Colors.refresh()
        if self._missing:
            border = Colors.REALTIME_ERROR
            border_hover = Colors.REALTIME_ERROR
        else:
            border = Colors.BORDER
            border_hover = Colors.INPUT_FOCUS_BORDER
        if self._is_context:
            self._icon_widget.setIcon(AppIcon.LINK.icon(color=qcolor_from_token(Colors.INPUT_TEXT)))
        if self._readonly_name is None:
            self._close_btn.setIcon(AppIcon.CLOSE.icon(color=qcolor_from_token(Colors.INPUT_TEXT)))
        radius = self._CHIP_HEIGHT // 2
        self.setStyleSheet(
            f"""
            AttachmentChip {{
                background: {Colors.TOOLBAR_BG};
                border: 1px solid {border};
                border-radius: {radius}px;
            }}
            AttachmentChip:hover {{
                background: {Colors.HOVER_BG};
                border: 1px solid {border_hover};
            }}
            """
        )

    def refresh_live(self, *, undo):
        """已挂载的媒体不会重跑构造器；提交成功后再撤销旧版悬停提示。"""
        self.refresh_theme()
        if self._media:
            undo.after_commit(self._refresh_media_controls)

    def _refresh_media_controls(self):
        from PyQt5 import sip
        from .simple_hover_tooltip import get_hover_filter

        if sip.isdeleted(self):
            return
        self._configure_media_controls()
        for widget in (self, self._close_btn):
            widget.setToolTip("")
            hover = get_hover_filter(widget)
            if hover is not None:
                widget.removeEventFilter(hover)
                hover._cleanup()
                hover.deleteLater()

    def refresh_theme(self):
        """主题切换后刷新配色（由 main_widget 统一调用）"""
        if self._media:
            border = Colors.REALTIME_ERROR if self._missing else Colors.BORDER
            self.setStyleSheet(
                f"AttachmentChip {{background: {Colors.TOOLBAR_BG}; border: 1px solid {border}; border-radius: 10px;}}"
            )
            return
        self._apply_name_color()
        self._apply_style()


class _FileMentionHover(HoverMotion):
    """同一文档复用一条时间线，编辑、滚动和隐藏时丢弃旧命中。"""

    def __init__(self, edit):
        super().__init__(edit.viewport())
        self.index = -1
        self.bounds = QRect()
        edit.textChanged.connect(self.clear)
        edit.verticalScrollBar().valueChanged.connect(self.clear)
        edit.horizontalScrollBar().valueChanged.connect(self.clear)

    def eventFilter(self, viewport, event):
        if event.type() in (QEvent.Hide, QEvent.Resize, QEvent.EnabledChange):
            self.clear()
        elif event.type() == QEvent.Leave:
            self.set_hovered(False)
        return False

    def clear(self):
        if self.index >= 0:
            self.set_hovered(False, animate=False)
            self.index = -1
            self.path = ""

    def show_at(self, edit, index, path):
        self.clear()
        cursor = QTextCursor(edit.document())
        cursor.setPosition(index)
        # 只刷新胶囊所在行。换行边界处右侧光标可能已在下一行。
        self.bounds = edit.cursorRect(cursor).adjusted(0, -2, 0, 2)
        self.bounds.setLeft(0)
        self.bounds.setRight(edit.viewport().width() - 1)
        self.index = index
        self.path = path
        self.revision = edit.document().revision()
        self.set_hovered(True)

    def _apply(self, value):
        self.progress = value
        self.parent().update(self.bounds)


@lru_cache(maxsize=32)
def _readable_mention_color(accent: str, background: str, foreground: str) -> QColor:
    """浅色气泡和输入区的底色不同。只在对比不足时向对应正文颜色靠拢。"""
    ink = qcolor_from_token(accent)
    bg = qcolor_from_token(background)
    text = qcolor_from_token(foreground)
    for _ in range(8):
        if _contrast_ratio(ink, bg) >= 4.5:
            return ink
        ink = QColor.fromRgbF(
            ink.redF() * 0.8 + text.redF() * 0.2,
            ink.greenF() * 0.8 + text.greenF() * 0.2,
            ink.blueF() * 0.8 + text.blueF() * 0.2,
        )
    return text


@lru_cache(maxsize=128)
def _mention_accent(kind: int, role: str, accent: str, warning: str) -> str:
    """优先保留角色主色和命令琥珀色。主题强调色相近时才换用备用色。"""
    def similar(a: str, b: str) -> bool:
        x, y = qcolor_from_token(a).hue(), qcolor_from_token(b).hue()
        return x == y if min(x, y) < 0 else min(abs(x - y), 360 - abs(x - y)) < 22

    if kind == _FILE_MENTION_TYPE:
        return accent
    if kind == _SESSION_MENTION_TYPE:
        return "#0891B2" if similar("#0D9488", accent) else "#0D9488"
    command = Colors.INFO if similar(warning, accent) else warning
    if kind == _COMMAND_MENTION_TYPE:
        return command
    for candidate in (role, _DEFAULT_ASSISTANT_COLOR, Colors.SUCCESS):
        if not candidate or not qcolor_from_token(candidate).isValid():
            continue
        if not similar(candidate, accent) and not similar(candidate, command):
            return candidate
    return _DEFAULT_ASSISTANT_COLOR


def _mention_ink(kind: int, role: str = "", *, bubble: bool = False) -> QColor:
    accent = _mention_accent(kind, role, Colors.TEXT_ACCENT, Colors.WARNING)
    if bubble:
        return _readable_mention_color(accent, Colors.USER_CARD_BG, Colors.USER_CARD_TEXT)
    return _readable_mention_color(accent, Colors.INPUT_BG_START, Colors.INPUT_TEXT)


def _mention_baseline(doc, pos, rect, fm):
    # 中文或表情的回退字体可能改变本行基线。纯引用行没有正文，仍按默认字体定位。
    ascent = fm.ascent()
    if doc is not None:
        block = doc.findBlock(pos)
        if block.isValid() and (layout := block.layout()) is not None:
            line = layout.lineForTextPosition(pos - block.position())
            if line.isValid():
                ascent = max(ascent, line.ascent())
    return rect.top() + ascent


class FileMentionObject(QObject, QTextObjectInterface):
    """输入框和用户气泡共用的行内文件链接。文档只占一个 U+FFFC，完整路径留在字符属性里。"""

    _PAD_LEFT = 3
    _PAD_RIGHT = 2
    _GAP = 4
    #: None 表示仅在文件名比整行还宽时才需要省略。
    _MAX_TEXT_WIDTH: int | None = None
    _size_key = None
    _directories = None
    hover: _FileMentionHover | None = None
    _press = None
    _read_only = False

    # AppIcon → QIcon 缓存（构造 QIcon 涉及 SVG 解析，绘制期反复调用太贵）
    _icon_cache: dict[str, QIcon | None] = {}

    def __init__(self, parent=None, *, max_text_width: int | None = None):
        super().__init__(parent)
        Colors.refresh()
        if max_text_width is not None:
            self._MAX_TEXT_WIDTH = int(max_text_width)

    def bind_viewer(self, edit):
        """仅带行内引用的用户消息需要追踪指针。测量文档不绑定事件。"""
        self._read_only = True
        edit.viewport().setMouseTracking(True)
        edit.viewport().installEventFilter(self)

    def eventFilter(self, a0, a1):
        if isinstance(a1, QMouseEvent) and isinstance(a0, QWidget):
            self.handle_pointer(a0.parentWidget(), a1)
        return False

    @staticmethod
    def open_path(edit, path: str | SessionLink):
        if isinstance(path, SessionLink):
            from .session_preview import show_reference

            show_reference(edit, path)
            return
        owner = edit.parentWidget()
        while owner is not None:
            open_file = getattr(owner, "_on_open_file_requested", None)
            if callable(open_file):
                open_file(os.path.abspath(path))
                return
            owner = owner.parentWidget()

    @staticmethod
    def target_at(doc, index):
        if index < 0 or index >= doc.characterCount() - 1 or doc.characterAt(index) != _OBJECT_REPLACEMENT:
            return None
        cursor = QTextCursor(doc)
        cursor.setPosition(index)
        cursor.setPosition(index + 1, QTextCursor.MoveMode.KeepAnchor)
        fmt = cursor.charFormat()
        if fmt.objectType() == _SESSION_MENTION_TYPE:
            return SessionLink.from_format(fmt)
        if fmt.objectType() == _FILE_MENTION_TYPE:
            return fmt.stringProperty(_FILE_MENTION_PATH_PROP)
        return None

    def path_at(self, edit, point, *, hover=False):
        pos = QPointF(point) + QPointF(edit.horizontalScrollBar().value(), edit.verticalScrollBar().value())
        doc = edit.document()
        index = doc.documentLayout().hitTest(pos, Qt.HitTestAccuracy.ExactHit)
        motion = self.hover
        if hover and motion and motion.index == index >= 0 and motion.revision == doc.revision():
            motion.set_hovered(True)
            return motion.path
        path = self.target_at(doc, index)
        if hover:
            if path:
                if motion is None:
                    motion = self.hover = _FileMentionHover(edit)
                motion.show_at(edit, index, path)
            elif motion:
                motion.set_hovered(False)
        return path

    def handle_pointer(self, edit, event):
        """输入框和气泡共用命中与点击判定，拖选、修饰键和行尾空白交给 QTextEdit。"""
        kind = event.type()
        if kind == QEvent.Type.MouseMove and not event.buttons():
            hand = bool(self.path_at(edit, event.pos(), hover=True))
            shape = Qt.CursorShape.PointingHandCursor if hand else Qt.CursorShape.IBeamCursor
            if edit.viewport().cursor().shape() != shape:
                edit.viewport().setCursor(shape)
            return
        click = event.button() == Qt.MouseButton.LeftButton and not event.modifiers()
        if kind == QEvent.Type.MouseButtonPress:
            self._press = None
            if click and (path := self.path_at(edit, event.pos())):
                self._press = (event.pos(), path)
        elif self._press:
            origin, path = self._press
            if (event.pos() - origin).manhattanLength() >= QApplication.startDragDistance():
                self._press = None
                if self.hover:
                    self.hover.clear()
            elif kind == QEvent.Type.MouseButtonRelease:
                self._press = None
                if click and not edit.textCursor().hasSelection() and self.path_at(edit, event.pos()) == path:
                    self.open_path(edit, path)

    @staticmethod
    def make_format(path: str) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setObjectType(_FILE_MENTION_TYPE)
        fmt.setProperty(_FILE_MENTION_PATH_PROP, path)
        # 默认对齐把整个内联对象放在基线以上，正文的下降部又占一次高度。
        fmt.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignTop)
        return fmt

    def _display_name(self, name: str, fm: QFontMetricsF, available: int | None) -> str:
        if available is None or fm.horizontalAdvance(name) <= available:
            return name
        return fm.elidedText(name, Qt.TextElideMode.ElideMiddle, available)

    @staticmethod
    def _pill_height(fm: QFontMetrics | QFontMetricsF) -> int:
        return math.ceil(fm.height())

    @staticmethod
    def _icon_size_for(height: float) -> int:
        return max(1, round(height * 0.82))

    def _measure(self, doc, font, path):
        # 段尾打字会反复询问整段每一项。连同省略后的文字一起缓存，绘制时不再重复量字。
        wrap = doc.textWidth() if doc is not None else -1
        margin = doc.documentMargin() if doc is not None else 0
        key = (font, self._MAX_TEXT_WIDTH, wrap, margin)
        if self._size_key != key:
            font_changed = self._size_key is None or self._size_key[0] != font
            self._size_key = key
            if font_changed:
                self._fm = QFontMetricsF(font)
                self._height = self._pill_height(self._fm)
                self._inset = self._PAD_LEFT + self._icon_size_for(self._height) + self._GAP + self._PAD_RIGHT
            available = self._MAX_TEXT_WIDTH
            if wrap > 0:
                width = max(0, math.floor(wrap - 2 * margin) - self._inset)
                available = width if available is None else min(width, available)
            # 显示和测量文档交替询问尺寸。只要文件名可用宽度相同，就沿用量字和省略结果。
            if font_changed or self._available != available:
                self._sizes = _BoundedLRUCache(512)
                self._available = available
        cached = self._sizes.get(path)
        if cached is None:
            name = path.title if isinstance(path, SessionLink) else _mention_basename(path) or path or "?"
            text = self._display_name(name, self._fm, self._available)
            advance = math.ceil(self._fm.horizontalAdvance(text))
            if self._available is not None and advance > self._available:
                # 字体回退时 Qt 可能用三个点替代省略号，结果比指定宽度还宽。
                # 只在首次测量时校正，避免缩窄窗口后链接反复撑出水平滚动条。
                budget = max(0, 2 * self._available - advance - math.ceil(self._fm.averageCharWidth()))
                text = self._fm.elidedText(name, Qt.TextElideMode.ElideMiddle, budget)
                advance = math.ceil(self._fm.horizontalAdvance(text))
                if advance > self._available:
                    text = "…" if self._fm.horizontalAdvance("…") <= self._available else ""
                    advance = math.ceil(self._fm.horizontalAdvance(text))
            cached = self._sizes[path] = (QSizeF(self._inset + advance, self._height), text)
        return cached

    def intrinsicSize(self, doc, posInDocument, format) -> QSizeF:  # noqa: A002
        font = doc.defaultFont() if doc else QFont()
        path = self._link_target(format)
        return self._measure(doc, font, path)[0]

    @staticmethod
    def _link_target(fmt):
        if fmt and fmt.objectType() == _SESSION_MENTION_TYPE:
            return SessionLink.from_format(fmt)
        return fmt.stringProperty(_FILE_MENTION_PATH_PROP) if fmt else ""

    def drawObject(self, painter, rect, doc, posInDocument, format):  # noqa: A002
        """与正文共用字体和基线，悬停只绘制下划线，不改布局或文档格式。"""
        if painter is None:
            return
        font = doc.defaultFont() if doc else QFont()
        path = self._link_target(format)
        size, text = self._measure(doc, font, path)
        fm = self._fm
        kind = _SESSION_MENTION_TYPE if isinstance(path, SessionLink) else _FILE_MENTION_TYPE
        ink = _mention_ink(kind, bubble=self._read_only)
        baseline = _mention_baseline(doc, posInDocument, rect, fm)
        icon_size = self._icon_size_for(size.height())
        x = rect.left() + self._PAD_LEFT

        painter.save()
        try:
            if isinstance(path, SessionLink):
                icon = AppIcon.CHAT.icon(color=ink)
            else:
                if self._directories is None:
                    from .mention_directories import MentionDirectories

                    self._directories = MentionDirectories(self)
                icon = self._icon_for(path, is_directory=self._directories.is_directory(path, doc), color=ink)
            if icon is not None:
                top = baseline - (fm.capHeight() + icon_size) / 2
                # QTextEdit 重绘时传入的原生绘制设备不归 Python 所有。让着色引擎只在
                # 自己的 QPixmap 上工作，避免回调里再次访问文档画笔的 device()。
                pixels = max(icon_size, round(icon_size * painter.deviceTransform().m11()))
                pixmap = icon.pixmap(QSize(pixels, pixels))
                painter.drawPixmap(QRect(round(x), round(top), icon_size, icon_size), pixmap)
            x += icon_size + self._GAP
            painter.setFont(font)
            painter.setPen(ink)
            painter.drawText(QPointF(x, baseline), text)
            if self.hover and self.hover.index == posInDocument and self.hover.progress:
                painter.setOpacity(painter.opacity() * self.hover.progress)
                y = baseline + max(1.0, fm.descent() - 0.75)
                painter.drawLine(QPointF(x, y), QPointF(rect.right() - self._PAD_RIGHT, y))
        finally:
            painter.restore()

    @classmethod
    def _icon_for(cls, path: str, *, is_directory: bool | None = None, color: QColor | None = None):
        """主题图标内部按源、颜色和像素尺寸缓存。未指定颜色时保持动态换肤。"""
        try:
            icon_enum = AttachmentChip._get_file_icon(path, is_directory=is_directory)
        except Exception:  # noqa: BLE001
            return None
        if color is not None:
            return icon_enum.icon(color=color)
        key = str(icon_enum)
        if key not in cls._icon_cache:
            try:
                cls._icon_cache[key] = icon_enum.qicon()
            except Exception:  # noqa: BLE001
                cls._icon_cache[key] = None
        return cls._icon_cache[key]


class _TextMentionObject(QObject, QTextObjectInterface):
    """输入框里仍是单个可撤销的对象，视觉上与行内文件共用字号、基线和对比度。"""

    _prefix: str
    _name_prop: int
    _kind: int
    _PAD = 2

    def _measure(self, doc, fmt):
        font = doc.defaultFont() if doc else QFont()
        fm = QFontMetricsF(font)
        name = fmt.stringProperty(self._name_prop) if fmt else ""
        text = self._prefix + (name or "?")
        if doc is not None and doc.textWidth() > 0:
            available = max(0, doc.textWidth() - 2 * (doc.documentMargin() + self._PAD))
            if fm.horizontalAdvance(text) > available:
                text = fm.elidedText(text, Qt.TextElideMode.ElideMiddle, math.floor(available))
        return font, fm, text

    def intrinsicSize(self, doc, posInDocument, format) -> QSizeF:  # noqa: A002
        _, fm, text = self._measure(doc, format)
        return QSizeF(math.ceil(fm.horizontalAdvance(text)) + 2 * self._PAD, math.ceil(fm.height()))

    def drawObject(self, painter, rect, doc, posInDocument, format):  # noqa: A002
        if painter is None:
            return
        font, fm, text = self._measure(doc, format)
        role = format.stringProperty(_ASSISTANT_MENTION_COLOR_PROP) if format else ""
        baseline = _mention_baseline(doc, posInDocument, rect, fm)
        painter.save()
        try:
            painter.setFont(font)
            painter.setPen(_mention_ink(self._kind, role))
            painter.drawText(QPointF(rect.left() + self._PAD, baseline), text)
        finally:
            painter.restore()


# SIP 会在具体子类上重新生成同名的原生接口，必须显式绑定这两个 Python 实现。
class AssistantMentionObject(_TextMentionObject):
    intrinsicSize = _TextMentionObject.intrinsicSize
    drawObject = _TextMentionObject.drawObject
    _prefix = "@"
    _name_prop = _ASSISTANT_MENTION_NAME_PROP
    _kind = _ASSISTANT_MENTION_TYPE


class CommandMentionObject(_TextMentionObject):
    intrinsicSize = _TextMentionObject.intrinsicSize
    drawObject = _TextMentionObject.drawObject
    _prefix = "/"
    _name_prop = _COMMAND_MENTION_NAME_PROP
    _kind = _COMMAND_MENTION_TYPE


class UserMentionHighlighter(QSyntaxHighlighter):
    """气泡只着色原文，不折叠字符，保留选区、复制、查找和长消息排版。"""

    def __init__(self, doc):
        super().__init__(doc)
        self.name_colors = None

    def highlightBlock(self, text: str):
        if self.currentBlock().position() == 0 and text.startswith("/"):
            name = SendableTextEdit._leading_command(text)
            if name:
                units = len(name.encode("utf-16-le", "surrogatepass")) // 2 + 1
                self.setFormat(0, units, _mention_ink(_COMMAND_MENTION_TYPE, bubble=True))
        if "@" not in text:
            return
        if self.name_colors is None:
            self.name_colors = SendableTextEdit._collect_assistant_name_colors()
        spans = SendableTextEdit._find_assistant_mention_spans(text, self.name_colors)
        for start, end, fmt in _qt_spans(text, sorted(spans)):
            role = fmt.stringProperty(_ASSISTANT_MENTION_COLOR_PROP)
            self.setFormat(start, end - start, _mention_ink(_ASSISTANT_MENTION_TYPE, role, bubble=True))


class AttachmentOverflowChip(QLabel):
    """胶囊中部保留原来的循环翻页操作，左侧箭头可回到上一页。"""

    activated = pyqtSignal()
    previous = pyqtSignal()
    _CHIP_HEIGHT = 32
    _EDGE = 22

    def __init__(self, count: int, total: int, parent=None):
        super().__init__(parent)
        Colors.refresh()
        self.setFixedHeight(self._CHIP_HEIGHT)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hover = HoverMotion(self)
        self._marker = 0.0
        self._slide = QVariantAnimation(self)
        self._slide.valueChanged.connect(self._set_marker)
        self._pressed = 0
        self._hot = 0
        self._pages = 1
        self._count = count
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.refresh_theme()
        self.set_counts(count, total)

    def refresh_theme(self):
        self._accent = qcolor_from_token(Colors.INPUT_FOCUS_BORDER)
        self._text = qcolor_from_token(Colors.INPUT_TEXT)
        self._border = qcolor_from_token(Colors.BORDER)
        set_style_sheet_if_changed(
            self,
            f"color: {Colors.INPUT_TEXT}; {get_font_family_css()} {font_size_css(12)}"
            " background: transparent; border: none; padding: 0 0 3px 0;",
        )
        self._fit_width()
        self.update()

    def _fit_width(self):
        # 预留最长页码的宽度，+N 和 x/y 之间切换不引起换行。
        self.ensurePolished()
        metrics = self.fontMetrics()
        digits = "8" * len(str(self._pages))
        width = max(metrics.horizontalAdvance(f"{digits}/{digits}"), metrics.horizontalAdvance(f"+{self._count}"))
        self.setFixedWidth(max(72, width + 2 * self._EDGE + 4))

    def _set_marker(self, value):
        self._marker = value
        self.update()

    def paintEvent(self, a0):
        progress = self._hover.progress
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = rect.height() / 2
        fill = QColor(self._accent)
        fill.setAlpha(round(10 + 13 * progress))
        painter.setBrush(fill)
        painter.setPen(QPen(self._accent, 1.5) if self.hasFocus() else QPen(self._border, 1))
        painter.drawRoundedRect(rect, radius, radius)
        for side in (-1, 1):
            x = 13 if side < 0 else self.width() - 13
            y = rect.center().y()
            active = (self._pressed or self._hot) == side
            if active:
                fill.setAlpha(44 if self._pressed else round(28 * progress))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fill)
                painter.drawEllipse(QPointF(x, y), 10, 10)
            pen = QPen(self._accent if active else self._text, 1.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            x += side * (1 if active else 0)
            tip = QPointF(x + 1.5 * side, y)
            painter.drawLine(QPointF(x - 1.5 * side, y - 3), tip)
            painter.drawLine(tip, QPointF(x - 1.5 * side, y + 3))
        if self._pages > 1:
            track = QRectF(self._EDGE, self.height() - 7, self.width() - 2 * self._EDGE, 2)
            painter.setPen(Qt.PenStyle.NoPen)
            fill.setAlpha(40)
            painter.setBrush(fill)
            painter.drawRoundedRect(track, 1, 1)
            length = max(5.0, track.width() / self._pages)
            track.translate(self._marker * (track.width() - length), 0)
            track.setWidth(length)
            painter.setBrush(self._accent)
            painter.drawRoundedRect(track, 1, 1)
        painter.end()
        super().paintEvent(a0)

    def _side(self, pos):
        if not self.rect().contains(pos):
            return 0
        return -1 if pos.x() < self._EDGE else 1

    def mouseMoveEvent(self, ev):
        side = self._side(ev.pos()) if ev is not None else 0
        if side != self._hot:
            self._hot = side
            self.update()
        super().mouseMoveEvent(ev)

    def leaveEvent(self, a0):
        self._hot = 0
        self.update()
        super().leaveEvent(a0)

    def mousePressEvent(self, ev):
        if ev is not None and ev.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._side(ev.pos())
            self.update()
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseDoubleClickEvent(self, a0):
        self.mousePressEvent(a0)

    def mouseReleaseEvent(self, ev):
        if ev is not None and ev.button() == Qt.MouseButton.LeftButton:
            side, self._pressed = self._pressed, 0
            self.update()
            ev.accept()
            if side and side == self._side(ev.pos()):
                (self.previous if side < 0 else self.activated).emit()
            return
        super().mouseReleaseEvent(ev)

    def keyPressEvent(self, ev):
        keys = (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)
        if ev is not None and ev.key() in keys:
            ev.accept()
            (self.previous if ev.key() == Qt.Key.Key_Left else self.activated).emit()
            return
        super().keyPressEvent(ev)

    def hideEvent(self, a0):
        self._hot = self._pressed = 0
        if self._slide.state():
            self._slide.stop()
            self._marker = self._slide.endValue()
        super().hideEvent(a0)

    def set_counts(self, count: int, total: int, page: int = 0, pages: int = 1):
        changed = pages != self._pages
        self._pages = pages
        self._count = count
        self.setText(f"+{count}" if page == 0 else f"{page + 1}/{pages}")
        self._fit_width()
        target = page / max(1, pages - 1)
        if not retarget(
            self._slide,
            self._marker,
            target,
            duration=Animations.HOVER_MS if self.isVisible() and not changed else 0,
            epsilon=0.005,
            curve=Animations.EASE_OUT,
        ):
            self._set_marker(target)
        label = f"共 {total} 个附件，第 {page + 1} 页，共 {pages} 页。← 上一页，点击数字或 → 下一页"
        self.setToolTip(label)
        self.setAccessibleName(label)
