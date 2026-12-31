# -*- coding: utf-8 -*-
"""FileTreeCard 浮动卡片 — 项目文件树浏览（重构版）

功能：
- QTreeView + FileTreeModel + FilterProxy：多选 / 懒加载 / 搜索过滤
- 完整的文件 CRUD：新建 / 重命名(F2) / 删除 / 剪切 / 复制 / 粘贴
- 键盘快捷键：Ctrl+C/V/X、F2、Delete、Ctrl+A
- 右键菜单全功能
- 内部拖拽移动 + Ctrl拖拽复制
- 实时文件监听 + 异步扫描
- 主题色跟随主程序

设计约束（闭包）：
- 不导入 plugins.session_backend.core 或 plugins.qt_frontend.widgets 内部的任何模块
"""

import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Tuple

from loguru import logger
from PyQt5.QtCore import (
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QPoint,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    pyqtSignal,
)
from PyQt5.QtGui import QColor, QCursor, QFont, QIcon, QKeySequence
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProxyStyle,
    QSplitter,
    QStackedWidget,
    QStyle,
    QVBoxLayout,
    QWidget,
)
from drifox_zero.sdk import (
    Animations,
    BodyLabel,
    MaskDialogBase,
    ScrollArea,
    TransparentPushButton,
    TransparentToolButton,
)
from drifox_zero.sdk import AppIcon, ThemeIcon
from drifox_zero.sdk import WorkspaceSelector, caps_for, pool_for

from .global_preview import GlobalPreviewDialog
from .openwith import (
    DEFAULT_SUFFIX,
    icon_for_exe,
    launch,
    menu_openers,
)
from .quote import quote_to_input
from .preview import (
    FilePreviewPage,
    QuickPreviewPanel,
    _ElidedLabel,
    _FindBar,
    _SplitButton,
    detect_kind,
    request_browser,
)
from .scanner import (
    NameQuery,
    _DirEntry,
    _TreeScanner,
    _read_directory,
    build_name_index,
    match_name_index,
    scan_directory,
)
from .sticky_scroll import StickyScrollOverlay
from .tree_widget import (
    FileTreeFilterProxy,
    FileTreeModel,
    FileTreeView,
    RenameDelegate,
)
from .watcher import _DirWatcher

icons = caps_for("ui.icons", plugin="file-tree", surface="ui") or AppIcon

# ── 常量 ──────────────────────────────────────────────────

# 恢复队列队首目录等待扫描的超时秒数（超时跳过，防单个异常目录堵死整队）
_EXPAND_WAIT_TIMEOUT_S = 3.0
# 文件名索引 TTL：过期后先用旧索引即时出结果，后台重建供下次使用
_NAME_INDEX_TTL_S = 30.0
# 小索引直接匹配，较大的索引等连续输入停顿后再检索。
_IMMEDIATE_INDEX_LIMIT = 20000
# 命中链自动 populate/展开的目录上限（命中过多时限制工作量，继续输入缩窄）
_SEARCH_AUTO_DIRS = 120

# 卡片关闭后，慢盘上的 scandir 仍可能在执行。线程对象和扫描器活到 Qt 回收线程为止。
_SCAN_JOBS: dict[int, tuple] = {}

# _stack 页索引
_PAGE_TREE = 0
_PAGE_PLACEHOLDER = 1
_PAGE_PREVIEW = 2

# 系统文件管理器叫法（菜单 / 提示文案；mac 是访达）
if os.name == "nt":
    _FILE_MANAGER = "资源管理器"
elif sys.platform == "darwin":
    _FILE_MANAGER = "访达"
else:
    _FILE_MANAGER = "文件管理器"


def _same_path(a: str, b: str) -> bool:
    """路径同一性判定（Windows 大小写不敏感 + 分隔符 / 尾斜杠归一）

    裸字符串比较会把 ``D:/work/X`` 与 ``d:\\work\\X\\`` 判为不同根目录，
    导致同一项目的扫描结果被误当「换项目」处理（整树 reset → 展开状态全丢）。
    """
    if not a or not b:
        return False
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _path_within(path: str, root: str) -> bool:
    """path 是否位于 root 目录之内（跨盘 / 空值 / 非法路径一律 False）

    用于判断「当前预览的文件是否属于换根前的旧项目」：不属于就不构成串台，
    换根也没必要把它从预览页抢回树页。
    """
    if not path or not root:
        return False
    try:
        path_n = os.path.normcase(os.path.abspath(path))
        root_n = os.path.normcase(os.path.abspath(root))
        return os.path.commonpath([path_n, root_n]) == root_n
    except (OSError, ValueError):
        return False


class _TransferChanged(OSError):
    """覆盖确认期间文件发生变化，本批操作需要停止。"""


def _unchanged(path: str, expected: os.stat_result, *, renamed: bool = False) -> bool:
    try:
        current = os.lstat(path)
    except OSError:
        return False
    return (
        current.st_dev == expected.st_dev
        and current.st_ino == expected.st_ino
        and current.st_mode == expected.st_mode
        and current.st_size == expected.st_size
        and current.st_mtime_ns == expected.st_mtime_ns
        and (renamed or current.st_ctime_ns == expected.st_ctime_ns)
    )


def _cleanup_move(*directories: str) -> None:
    for folder in directories:
        if folder:
            try:
                shutil.rmtree(folder)
            except OSError as exc:
                logger.warning(f"[FileTree] 未能清理备份 {folder}: {exc}")


def _move_over_existing(src: str, dst: str, source: os.stat_result, target: os.stat_result) -> None:
    """新内容齐备才切换目标。跨卷复制期间保留源，失败的恢复路径不能随临时目录清掉。"""
    if not _unchanged(src, source) or not _unchanged(dst, target):
        raise _TransferChanged("源或目标已变化，已停止粘贴。请重新核对文件。")
    folder = tempfile.mkdtemp(prefix=".drifox-move-", dir=os.path.dirname(dst))
    incoming = os.path.join(folder, "new")
    backup = os.path.join(folder, "old")
    source_folder = ""
    original = ""
    try:
        if source.st_dev == os.stat(folder).st_dev:
            original = incoming
            shutil.move(src, incoming)
        else:
            if stat.S_ISDIR(source.st_mode):
                shutil.copytree(src, incoming, symlinks=True)
            else:
                shutil.copy2(src, incoming, follow_symlinks=False)
            if not _unchanged(src, source):
                raise _TransferChanged("复制期间源文件已变化，已停止粘贴。")
            source_folder = tempfile.mkdtemp(prefix=".drifox-move-", dir=os.path.dirname(src))
            original = os.path.join(source_folder, "original")
            os.rename(src, original)
        if not _unchanged(dst, target):
            raise _TransferChanged("目标已变化，已停止粘贴。请重新核对文件。")
        os.rename(dst, backup)
        if os.path.lexists(dst) or not _unchanged(backup, target, renamed=True):
            raise _TransferChanged("目标已变化，已停止粘贴。请重新核对文件。")
        os.replace(incoming, dst)
    except BaseException as exc:
        # 移动可能只写入了半成品。源仍在原位时，不得用半成品回写。
        retained = []
        for saved, path in ((backup, dst), (original, src)):
            if not saved or not os.path.lexists(saved):
                continue
            if path == src and _unchanged(src, source):
                continue
            try:
                if os.path.lexists(path):
                    raise FileExistsError(path)
                os.replace(saved, path)
            except OSError:
                retained.append(saved)
        if retained:
            raise _TransferChanged(f"未能自动恢复，请保留并检查 {'、'.join(retained)}") from exc
        _cleanup_move(folder, source_folder)
        raise
    _cleanup_move(folder, source_folder)


# ── 主题色辅助 ────────────────────────────────────────────


def _on_solid(bg: str) -> str:
    """实心底上的前景文字色：亮底用深字，暗底用白字。

    真黑类主题（true-black / amoled-black 等）把 accent 定为纯白，
    按钮再写死白字就是白底白字。由主程序 token 统一判定，插件不自己拍阈值。
    """
    from drifox_zero.sdk import readable_text_on

    return readable_text_on(bg, "#ffffff")


def _file_tree_context(ctx: dict) -> dict:
    # 工作台页可能比会话窗口长寿。仅保留绘制和目录定位用到的值，
    # backend 只作 WorkbenchPanel 的就绪标志，不持有后端实例。
    fields = ("colors", "is_dark", "card_bg", "font_family", "font_size", "project_root", "project_name")
    paths = WorkspaceSelector.roots(
        ctx.get("project_name"), ctx.get("project_root"), ctx.get("backend"), ctx.get("main_widget")
    )
    return {
        **{k: ctx[k] for k in fields if k in ctx},
        "backend": bool(ctx.get("backend")),
        "workspace_paths": paths,
        "is_temp_scope": bool(ctx.get("is_temp_scope")),
        "can_edit_workspace": "project.workspace_dialog" in (ctx.get("capabilities") or ()),
    }


def _parse_theme_color(color_str: str) -> QColor:
    if not color_str:
        return QColor(33, 33, 38)
    # alpha 兼容小数（CSS 风格 rgba(...,0.66)，主题 YAML 常用）与整数（rgba(...,160)）两种写法；
    # 小数 alpha 不匹配会落到 QColor() 兜底，而 QColor 不认 CSS 函数格式 → invalid 纯黑
    m = re.match(r"rgba\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([\d.]+)\s*\)", color_str)
    if m:
        a = float(m.group(4))
        alpha = int(round(a * 255)) if a <= 1 else int(a)
        return QColor(int(m.group(1)), int(m.group(2)), int(m.group(3)), min(255, max(0, alpha)))
    m = re.match(r"rgb\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", color_str)
    if m:
        return QColor(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    c = QColor(color_str)
    return c if c.isValid() else QColor(150, 150, 150)


def _make_colors_from_context(ctx: dict) -> dict:
    raw = ctx.get("colors", {})
    is_dark = ctx.get("is_dark", True)

    def _qcolor(key: str, fallback_light: str, fallback_dark: str) -> QColor:
        val = raw.get(key, "")
        if val:
            return _parse_theme_color(val)
        return QColor(fallback_dark if is_dark else fallback_light)

    accent = _qcolor("accent", "#2878dc", "#62a0ea")
    border = _qcolor("border", "#cccccc80", "#ffffff1e")
    bg = ctx.get("card_bg", None) or ctx.get("colors", {}).get("card_bg", None)

    return {
        "accent": accent,
        "border": border,
        "text": _qcolor("text_primary", "#000000", "#ffffff"),
        "text_secondary": _qcolor("text_secondary", "#666666", "#aaaaaa"),
        "card_bg": _parse_theme_color(bg) if bg else QColor("#212126" if is_dark else "#ffffff"),
        "is_dark": is_dark,
        "font_family": ctx.get("font_family") or QApplication.font().family(),
        "font_size": ctx.get("font_size", 14),
    }


class _MenuIconStyle(QProxyStyle):
    """菜单样式代理：图标尺寸 + 禁画原生面板

    1. QMenu 没有 setIconSize，只能改 PM_SmallIconSize。默认值随系统 DPI 放大
       （150% 屏上 16→24），菜单项会被图标和行高一起撑胖。
    2. ★ 原生 PE_PanelMenu 会先画一块**矩形底板**，QSS 的 border-radius 只裁
       内容、裁不掉底板，四角就留方角（暗色主题下是黑角）。拦掉面板绘制后，
       圆角完全由 QSS 背景决定，配合透明窗口四角才真透明。
    """

    def __init__(self, icon_size: int = 16):
        super().__init__()
        self._icon_size = int(icon_size)

    def pixelMetric(self, metric, option=None, widget=None):  # noqa: N802 (Qt 命名)
        if metric == QStyle.PM_SmallIconSize:
            return self._icon_size
        return super().pixelMetric(metric, option, widget)

    def drawPrimitive(self, element, option, painter, widget=None):  # noqa: N802
        if element == QStyle.PE_PanelMenu:
            return
        super().drawPrimitive(element, option, painter, widget)


def _menu_icon(icon: ThemeIcon, color: QColor) -> QIcon:
    """按主题文字色给菜单图标着色（菜单项用 icon 代替 emoji）

    AppIcon 资源是 SVG，``icon(theme=..., color=...)`` 才会重新着色；
    裸 ``icon()`` 取的是固定黑/白版，在亮底或暗底菜单里会看不清。
    """
    try:
        return icon.icon(color=color)
    except Exception:
        return icon.icon()

_OBJC_BRIDGE = None  # (objc_lib, msg, msg1) mac ObjC 桥接缓存

def _objc_bridge():
    global _OBJC_BRIDGE
    if _OBJC_BRIDGE is None:
        import ctypes
        import ctypes.util
        lib = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        lib.objc_getClass.restype = ctypes.c_void_p
        lib.sel_registerName.restype = ctypes.c_void_p
        msg = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
            ("objc_msgSend", lib)
        )
        msg1 = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", lib))
        _OBJC_BRIDGE = (lib, msg, msg1)
    return _OBJC_BRIDGE

def _mac_clear_window_bg(widget: QMenu) -> None:
    """mac：把菜单窗口的 NSWindow.backgroundColor 设为 clearColor

    ★ WA_TranslucentBackground 只把窗口标记为非 opaque，
    backgroundColor 照旧填充默认窗底色（浅色外观=白灰），从 QSS 圆角外的
    四角露出来 → 白角。必须显式 clearColor。渲染层与 isOpaque 都查不出：
    menu.grab() 四角 alpha=0、isOpaque=False，白角在合成层。
    实测（screencapture 像素统计）：四角白色 2% → 0%。仅 darwin 生效。

    ★ 时机必须在外层菜单 Show 之后（Qt 已按 popup 路径建好原生窗口）：
    提前用 winId() 强创窗口会绕开 Qt 的 popup 管理路径，菜单关闭后
    grab 不释放，整个界面僵死（点击无响应、不重绘）。已踩坑。
    """
    if sys.platform != "darwin" or QApplication.platformName() != "cocoa":
        return
    if not widget.isWindow() or not widget.isVisible():
        return
    # 只读已显示菜单的窗口。对子控件调用 QWidget.winId() 会把工作台的祖先和兄弟也变成原生视图。
    handle = widget.windowHandle()
    if handle is None:
        return
    try:
        import ctypes

        lib, msg, msg1 = _objc_bridge()
        view = ctypes.c_void_p(int(handle.winId()))
        window = ctypes.c_void_p(msg(view, lib.sel_registerName(b"window")))
        nscolor = ctypes.c_void_p(lib.objc_getClass(b"NSColor"))
        clear = ctypes.c_void_p(msg(nscolor, lib.sel_registerName(b"clearColor")))
        msg1(window, lib.sel_registerName(b"setBackgroundColor:"), clear)
    except Exception as e:
        logger.warning(f"[FileTree] 清除菜单窗口底色失败: {e}")

# ══════════════════════════════════════════════════════════
# 主题对话框辅助
# ══════════════════════════════════════════════════════════


def _styled_message_box(
    colors: dict,
    icon: QMessageBox.Icon,
    title: str,
    text: str,
    buttons: QMessageBox.StandardButtons = QMessageBox.Yes | QMessageBox.No,
    default_button: QMessageBox.StandardButton = QMessageBox.No,
    parent_widget: Optional[QWidget] = None,
) -> int:
    """创建适配主题色的消息框 — 统一 MaskDialogBase 风格"""
    bg = colors.get("card_bg", QColor(33, 33, 38))
    tc = colors.get("text", QColor(255, 255, 255))
    accent = colors.get("accent", QColor(102, 198, 255))
    border = colors.get("border", QColor(61, 61, 61))
    font_size = colors.get("font_size", 14)
    ff = colors.get("font_family", "Microsoft YaHei")
    is_dark = colors.get("is_dark", True)

    hover_bg = bg.lighter(115) if is_dark else bg.darker(110)

    has_yes = bool(buttons & QMessageBox.Yes)
    has_no = bool(buttons & QMessageBox.No)
    has_ok = bool(buttons & QMessageBox.Ok)
    has_cancel = bool(buttons & QMessageBox.Cancel)

    class _Dialog(MaskDialogBase):
        def __init__(self, pw):
            super().__init__(pw)
            self._result = QMessageBox.No
            self._setup()

        def _setup(self):
            self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
            self.setClosableOnMaskClicked(True)
            self.setDraggable(True)
            self.setMaskColor(QColor(0, 0, 0, 76))

            self.widget.setObjectName("fileTreeStyledDialog")
            self.widget.setStyleSheet(
                f"#fileTreeStyledDialog {{"
                f"  background-color: {bg.name()};"
                f"  border: 1px solid {border.name()};"
                f"  border-radius: 8px;"
                f"}}"
            )

            layout = QVBoxLayout(self.widget)
            layout.setContentsMargins(28, 28, 28, 20)
            layout.setSpacing(0)

            title_lb = BodyLabel(title, self.widget)
            title_lb.setWordWrap(True)
            title_lb.setStyleSheet(
                f"color: {tc.name()}; background: transparent; "
                f"font-family: '{ff}'; font-size: {font_size + 2}px; font-weight: bold;"
            )
            layout.addWidget(title_lb)
            layout.addSpacing(6)

            content_lb = BodyLabel(text, self.widget)
            content_lb.setWordWrap(True)
            content_lb.setStyleSheet(
                f"color: {tc.name()}; background: transparent; "
                f"font-family: '{ff}'; font-size: {font_size - 1}px; line-height: 1.6;"
            )
            layout.addWidget(content_lb)
            layout.addStretch()

            btn_layout = QHBoxLayout()
            btn_layout.setSpacing(10)

            def _make_btn(label_text: str, result_code, is_default: bool, is_primary: bool):
                btn = TransparentPushButton(label_text, self.widget)
                btn.setCursor(Qt.PointingHandCursor)
                btn.setFixedHeight(36)
                if is_primary:
                    btn.setStyleSheet(
                        f"QPushButton {{"
                        f"  background-color: {accent.name()}; color: {_on_solid(accent.name())};"
                        f"  border: none; border-radius: 8px; padding: 4px 28px;"
                        f"  font-family: '{ff}'; font-size: {font_size - 1}px; font-weight: bold;"
                        f"}}"
                    )
                else:
                    btn.setStyleSheet(
                        f"QPushButton {{"
                        f"  background-color: {bg.name()}; color: {tc.name()};"
                        f"  border: 1px solid {border.name()}; border-radius: 8px;"
                        f"  padding: 4px 28px; font-family: '{ff}';"
                        f"  font-size: {font_size - 1}px;"
                        f"}}"
                        f"QPushButton:hover {{"
                        f"  background-color: {hover_bg.name()}; border-color: {accent.name()};"
                        f"}}"
                    )
                if is_default:
                    btn.setDefault(True)
                    btn.setFocus()
                btn.clicked.connect(lambda: [setattr(self, "_result", result_code), self.close()])
                return btn

            btn_layout.addStretch()

            if has_ok:
                btn_layout.addWidget(_make_btn("确定", QMessageBox.Ok, True, True))
            else:
                if has_no:
                    btn_layout.addWidget(_make_btn("否", QMessageBox.No, default_button == QMessageBox.No, False))
                if has_yes:
                    btn_layout.addWidget(_make_btn("是", QMessageBox.Yes, default_button == QMessageBox.Yes, True))
                if has_cancel:
                    btn_layout.addWidget(
                        _make_btn("取消", QMessageBox.Cancel, default_button == QMessageBox.Cancel, False)
                    )

            layout.addLayout(btn_layout)
            # 布局管理 + 居中：显式 AlignCenter 避免默认无对齐导致
            # widget 高度 = layout 高度（dialog 全屏）；勿 removeWidget——
            # 脱离布局后位置固定 (0,0)，弹窗会钉在主窗口左上角
            self._hBoxLayout.addWidget(self.widget, 0, Qt.AlignCenter)
            # 内容自适应：minSize 保底（420×200），maxSize 防撑爆（620×720）
            self.widget.setMinimumSize(420, 200)
            self.widget.setMaximumSize(620, 720)

    dialog = _Dialog(parent_widget)
    dialog.exec_()
    return dialog._result


def _styled_input_dialog(
    colors: dict,
    title: str,
    hint: str = "",
    placeholder: str = "",
    default_text: str = "",
    confirm_text: str = "确定",
    cancel_text: str = "取消",
    parent_widget: Optional[QWidget] = None,
    on_confirm: Optional[Callable[[str], str]] = None,
) -> Tuple[str, bool]:
    """创建适配主题色的单行输入弹框 — 统一 MaskDialogBase 风格

    原生 QInputDialog 不跟主题（浅色底、系统字体、英文按钮），
    文件树里其余弹框都走 _styled_message_box 的 Mask 风格，这里保持一致。
    """
    bg = colors.get("card_bg", QColor(33, 33, 38))
    tc = colors.get("text", QColor(255, 255, 255))
    secondary = colors.get("text_secondary", QColor(170, 170, 170))
    accent = colors.get("accent", QColor(102, 198, 255))
    border = colors.get("border", QColor(61, 61, 61))
    font_size = colors.get("font_size", 14)
    ff = colors.get("font_family", "Microsoft YaHei")
    is_dark = colors.get("is_dark", True)

    hover_bg = bg.lighter(115) if is_dark else bg.darker(110)
    input_bg = bg.lighter(112) if is_dark else bg.darker(104)

    class _Dialog(MaskDialogBase):
        def __init__(self, pw):
            super().__init__(pw)
            self._result = ""
            self._accepted = False
            self._setup()

        def _setup(self):
            self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
            self.setClosableOnMaskClicked(True)
            self.setDraggable(True)
            self.setMaskColor(QColor(0, 0, 0, 76))

            self.widget.setObjectName("fileTreeStyledDialog")
            self.widget.setStyleSheet(
                f"#fileTreeStyledDialog {{"
                f"  background-color: {bg.name()};"
                f"  border: 1px solid {border.name()};"
                f"  border-radius: 8px;"
                f"}}"
            )

            layout = QVBoxLayout(self.widget)
            layout.setContentsMargins(28, 28, 28, 20)
            layout.setSpacing(0)

            title_lb = BodyLabel(title, self.widget)
            title_lb.setWordWrap(True)
            title_lb.setStyleSheet(
                f"color: {tc.name()}; background: transparent; "
                f"font-family: '{ff}'; font-size: {font_size + 2}px; font-weight: bold;"
            )
            layout.addWidget(title_lb)
            layout.addSpacing(6)

            if hint:
                hint_lb = BodyLabel(hint, self.widget)
                hint_lb.setWordWrap(True)
                hint_lb.setStyleSheet(
                    f"color: {secondary.name()}; background: transparent; "
                    f"font-family: '{ff}'; font-size: {font_size - 1}px;"
                )
                layout.addWidget(hint_lb)
            layout.addSpacing(10)

            self._edit = QLineEdit(self.widget)
            self._edit.setPlaceholderText(placeholder)
            self._edit.setText(default_text)
            self._edit.setFixedHeight(36)
            self._edit.setStyleSheet(
                f"QLineEdit {{"
                f"  background-color: {input_bg.name()}; color: {tc.name()};"
                f"  border: 1px solid {border.name()}; border-radius: 8px;"
                f"  padding: 4px 10px; font-family: '{ff}'; font-size: {font_size - 1}px;"
                f"}}"
                f"QLineEdit:focus {{ border-color: {accent.name()}; }}"
            )
            self._edit.returnPressed.connect(self._accept)
            layout.addWidget(self._edit)
            self._error = QLabel(self.widget)
            self._error.setWordWrap(True)
            self._error.setTextFormat(Qt.PlainText)
            self._error.setStyleSheet(
                f"color: {'#ff998d' if is_dark else '#b42318'}; background: transparent; padding-top: 6px;"
                f"font-family: '{ff}'; font-size: {font_size - 1}px;"
            )
            self._error.hide()
            self._edit.textChanged.connect(self._error.hide)
            self._edit.textChanged.connect(lambda: self._edit.setAccessibleDescription(""))
            layout.addWidget(self._error)
            layout.addSpacing(16)

            btn_layout = QHBoxLayout()
            btn_layout.setSpacing(10)

            def _make_btn(label_text: str, is_primary: bool):
                btn = TransparentPushButton(label_text, self.widget)
                btn.setCursor(Qt.PointingHandCursor)
                btn.setAutoDefault(False)
                btn.setFixedHeight(36)
                if is_primary:
                    btn.setStyleSheet(
                        f"QPushButton {{"
                        f"  background-color: {accent.name()}; color: {_on_solid(accent.name())};"
                        f"  border: none; border-radius: 8px; padding: 4px 28px;"
                        f"  font-family: '{ff}'; font-size: {font_size - 1}px; font-weight: bold;"
                        f"}}"
                    )
                else:
                    btn.setStyleSheet(
                        f"QPushButton {{"
                        f"  background-color: {bg.name()}; color: {tc.name()};"
                        f"  border: 1px solid {border.name()}; border-radius: 8px;"
                        f"  padding: 4px 28px; font-family: '{ff}';"
                        f"  font-size: {font_size - 1}px;"
                        f"}}"
                        f"QPushButton:hover {{"
                        f"  background-color: {hover_bg.name()}; border-color: {accent.name()};"
                        f"}}"
                    )
                return btn

            btn_layout.addStretch()
            cancel_btn = _make_btn(cancel_text, False)
            cancel_btn.clicked.connect(self.reject)
            confirm_btn = _make_btn(confirm_text, True)
            confirm_btn.clicked.connect(self._accept)
            btn_layout.addWidget(cancel_btn)
            btn_layout.addWidget(confirm_btn)
            layout.addLayout(btn_layout)

            self._hBoxLayout.addWidget(self.widget, 0, Qt.AlignCenter)
            self.widget.setMinimumSize(420, 200)
            self.widget.setMaximumSize(620, 720)

        def _accept(self):
            if self._accepted:
                return
            text = self._edit.text()
            if on_confirm is not None:
                error = on_confirm(text.strip())
                if error:
                    self._error.setText(error)
                    self._error.show()
                    self._edit.setAccessibleDescription(error)
                    self._edit.setFocus()
                    return
            self._result = text
            self._accepted = True
            self.accept()

        def showEvent(self, event):  # noqa: N802 (Qt 命名)
            super().showEvent(event)
            self._edit.setFocus()
            self._edit.selectAll()

    dialog = _Dialog(parent_widget)
    try:
        dialog.exec_()
        return dialog._result, dialog._accepted
    finally:
        dialog.deleteLater()


class PreviewTabPage(QWidget):
    """独立预览页签：双击文件后在工作台新页签里承载 FilePreviewPage。"""

    def __init__(self, tree: "FileTreeCard", path: str, tab_id: str):
        super().__init__()
        self._tree = tree
        self._tab_id = tab_id
        self._theme_provider = getattr(tree, "_host_context_provider", None)
        self._colors: dict = dict(getattr(tree, "_colors", {}) or {})
        self._page = FilePreviewPage(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._page)
        self._page.back_requested.connect(self._close_tab)
        self._page.open_with_requested.connect(self._on_open_with)
        self._page.open_default_requested.connect(FileTreeCard._open_file)
        self._page.context_menu_requested.connect(self._on_context_menu)
        self._page.prompt_unsaved = self._prompt_unsaved
        self._page.prompt_overwrite = self._prompt_overwrite
        self.refresh_style()
        self._page.load(path)

    def _tree_alive(self) -> bool:
        tree = self._tree
        if tree is None:
            return False
        try:
            from PyQt5 import sip

            return not sip.isdeleted(tree)
        except Exception:
            return False

    def refresh_style(self) -> None:
        """主题变化：重取宿主上下文刷预览页配色（不依赖文件树页本身是否还开着）"""
        ctx = None
        provider = self._theme_provider
        if callable(provider):
            try:
                ctx = provider()
            except Exception:
                ctx = None
        if isinstance(ctx, dict) and ctx:
            ctx = _file_tree_context(ctx)
        elif self._tree_alive():
            ctx = _file_tree_context(getattr(self._tree, "_context", {}) or {})
        if isinstance(ctx, dict) and ctx:
            self._colors = _make_colors_from_context(ctx)
        # 滚动条用主程序统一视觉语言（与树卡片内预览同口径）
        try:
            from drifox_zero.sdk import get_unified_scrollbar_style

            scrollbar_qss = get_unified_scrollbar_style()
        except Exception:
            scrollbar_qss = ""
        self._page.set_colors(
            self._colors,
            font_family=(ctx or {}).get("font_family", ""),
            font_size=(ctx or {}).get("font_size", 0),
            scrollbar_qss=scrollbar_qss,
        )

    def confirm_close(self) -> bool:
        """页签 × 关闭前确认（未保存修改时可取消）"""
        return bool(self._page.confirm_switch())

    def _close_tab(self) -> None:
        wb = caps_for("window.workbench", plugin="file-tree", surface="ui")
        try:
            if wb is not None and wb["close_tab"](self._tab_id):
                return
        except Exception:
            pass

    def _on_open_with(self, path: str) -> None:
        if self._tree_alive():
            self._tree._show_open_with_menu(path, anchor=self._page.open_with_anchor())
        else:
            FileTreeCard._open_file(path)

    def _on_context_menu(self, pos: QPoint) -> None:
        if self._tree_alive():
            self._tree._on_preview_context_menu(self._page, pos)

    def _prompt_unsaved(self, text: str) -> int:
        return _styled_message_box(
            self._colors,
            QMessageBox.Warning,
            "有未保存的修改",
            text,
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
            QMessageBox.Yes,
            parent_widget=self.window(),
        )

    def _prompt_overwrite(self, text: str) -> bool:
        return (
            _styled_message_box(
                self._colors,
                QMessageBox.Warning,
                "文件已被修改",
                text,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
                parent_widget=self.window(),
            )
            == QMessageBox.Yes
        )


# ══════════════════════════════════════════════════════════
# FileTreeCard — 主卡片
# ══════════════════════════════════════════════════════════


class FileTreeCard(QWidget):
    """项目文件树浮动卡片（重构版）"""

    closed = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None, context: Optional[dict] = None):
        super().__init__(parent)
        self._context_provider: Optional[Callable[[], dict]] = None
        # 工作台页形态：宿主 _build_ui_context() 一次性注入；转为 provider 复用
        # 浮动卡的取数链路（project_root / 主题色 / 字体等字段同构）
        # 挂到实例属性：WorkbenchPanel._page_context_incomplete 据此检测
        # 「启动早期宿主未就绪 → 拿到残缺 context」的坏页并触发重建
        self._context = _file_tree_context(context) if isinstance(context, dict) and context else {}
        # 宿主上下文拉取入口（工作台页由 WorkbenchPanel._make_page_widget 注入）：
        # 构造时的 context 是快照，项目切换后 project_root 会过期，refresh_data
        # 时经此重取最新上下文。
        self._host_context_provider: Optional[Callable[[], dict]] = (
            context.get("context_provider") if self._context else None
        )
        if not callable(self._host_context_provider):
            self._host_context_provider = None
        if self._context:

            def _ctx_provider(_ctx=self._context):
                return _ctx

            self._context_provider = _ctx_provider
        self._worker_thread: Optional[QThread] = None
        self._scanner: Optional[_TreeScanner] = None
        # 扫描串行队列：[(dir, dedup_key, on_done)]。任何时刻只一个扫描在跑，
        # 其余排队 —— 不杀线程（quit 打断不了 os.scandir，wait 会阻塞主线程）
        self._scan_queue: deque[Tuple[str, str, Callable]] = deque()
        self._scan_queued: set = set()  # 已排队/在途的 dedup_key（幂等去重）
        self._scan_gen: int = 0  # 树世代：换根时 +1，在途扫描的旧世代回调作废
        self._colors: dict = {}
        self._project_root: str = ""
        self._scrollbar_qss: str = ""  # 主题滚动条样式（预览页文本视图复用）
        self._current_scan_target: str = ""  # 当前扫描目标目录
        # 当前在途扫描的派发上下文 (gen, key, scan_dir, on_done)。串行队列保证
        # 同一时刻至多一个在途扫描，回调经主线程槽读取无需加锁。
        self._current_dispatch: tuple = ()

        # 视图状态缓存：按项目根索引保存展开/选中/滚动（换项目时先存旧根，
        # 切回同根时还原 —— 整树 reset 唯一的兜底）。
        # ★ 仅内存不落盘：跨重启恢复不是需求（用户明确不要），重启后从零展开。
        self._view_state_cache: dict = {}
        # 当前展开目录（原路径，实时维护；换项目时并入 _view_state_cache）
        self._live_expanded: set = set()
        # 视图状态恢复队列（整树 reset 后按路径串行还原展开/选中/滚动）
        self._pending_expand: deque[str] = deque()
        self._pending_selected: List[str] = []
        self._pending_scroll: int = 0
        self._restore_scroll_timer = QTimer(self)
        self._restore_scroll_timer.setSingleShot(True)
        self._restore_scroll_timer.timeout.connect(self._restore_scroll)
        # 队首目录扫描请求发起时刻（monotonic）：超时跳过防单层拖死整队
        self._pending_expand_since: float = 0.0
        # 外部投递预览的「待定位路径」：首次打开工作台时页刚构建、根扫描尚未
        # 落地，此刻树里还没有该节点。记下来，根条目落地后补一次定位。
        self._pending_reveal_path: str = ""
        # 待定位链路已请求过扫描的目录（防 populate 失败时反复重扫 → 递归）
        self._pending_reveal_scanned: set = set()
        # 主题签名缓存（_apply_latest_theme 产出全等时跳过全部 set，切页高频路径）
        self._theme_signature: Optional[tuple] = None

        # 快捷预览（树下方面板）：按钮开关状态 + 关闭前的分隔高度
        self._quick_preview_on = False
        self._quick_sizes: List[int] = []

        # 全局面板（遮罩式图片/文本预览）：同一时刻只留一个
        self._global_preview: Optional[GlobalPreviewDialog] = None

        # 剪贴板: [(路径, 是否剪切)]
        self._clipboard: List[Tuple[str, bool]] = []

        self._setup_ui()
        self._setup_model()
        self._setup_watcher()
        self._setup_connections()
        self._setup_shortcuts()

        # 销毁前收尾（插件热重载先杀旧实例）
        self.destroyed.connect(self._cleanup_worker)
        self._first_show_done = False

    # ── UI 初始化 ──

    def _setup_ui(self):
        self.setObjectName("file-tree-card")
        self.setAttribute(Qt.WA_StyledBackground, True)

        self._vbox = QVBoxLayout(self)
        self._vbox.setContentsMargins(0, 0, 0, 0)
        self._vbox.setSpacing(0)

        # ── 树控件区域 ──
        self._scroll_area = ScrollArea(self)
        self._scroll_area.setObjectName("file-tree-scroll")
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self._tree_view = FileTreeView(self._scroll_area)
        self._tree_view.setObjectName("file-tree-widget")
        self._tree_view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        # 吸顶滚动的几何补偿以像素为单位。
        self._tree_view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)

        # 吸顶滚动：顶部可见行的祖先链显示在树**上方一行区域**（真实占位，
        # 不遮挡任何内容）。条高变化时由 StickyScrollOverlay 内部做双向对称
        # 补偿（条高与滚动值同进同退），并在拖拽滚动条期间冻结刷新 —— 细节
        # 见 sticky_scroll.py 的 _apply_height / _is_dragging。
        self._tree_host = QWidget(self._scroll_area)
        _tree_host_layout = QVBoxLayout(self._tree_host)
        _tree_host_layout.setContentsMargins(0, 0, 0, 0)
        _tree_host_layout.setSpacing(0)
        self._sticky = StickyScrollOverlay(self._tree_view, self._tree_host)
        self._sticky.context_menu_requested.connect(self._on_sticky_context_menu)
        _tree_host_layout.addWidget(self._sticky)
        _tree_host_layout.addWidget(self._tree_view, 1)

        # 占位页面（QStackedWidget 切换，避免子控件无布局时左上角残留）
        # ★ 外层 stack：0=树区（含 ScrollArea）/ 1=居中占位页 / 2=文件预览页。
        # 预览页不能放进 ScrollArea：图片自绘缩放与文本自身滚动都会被外层
        # 滚动拦截，且预览页需要自己填满高度。
        self._stack = QStackedWidget(self)
        self._stack.setObjectName("file-tree-stack")

        self._placeholder = QLabel("正在加载文件树...")
        self._placeholder.setAlignment(Qt.AlignCenter)
        self._placeholder.setWordWrap(True)
        self._ph_page = QWidget()
        _ph_layout = QVBoxLayout(self._ph_page)
        _ph_layout.setAlignment(Qt.AlignVCenter)
        _ph_layout.addWidget(self._placeholder)
        self._setup_workspace = TransparentPushButton(icons.FOLDER, "设置工作区", self._ph_page)
        self._setup_workspace.setCursor(Qt.PointingHandCursor)
        self._setup_workspace.clicked.connect(self._open_workspace_dialog)
        self._setup_workspace.hide()
        _ph_layout.addWidget(self._setup_workspace, 0, Qt.AlignCenter)
        self._new_file = TransparentPushButton(icons.DOCUMENT, "新建文件", self._ph_page)
        self._new_file.clicked.connect(lambda: self._create_new_file(self._project_root))
        self._new_file.hide()
        _ph_layout.addWidget(self._new_file, 0, Qt.AlignCenter)
        self._new_folder = TransparentPushButton(icons.FOLDER_ADD, "新建文件夹", self._ph_page)
        self._new_folder.clicked.connect(lambda: self._create_new_dir(self._project_root))
        self._new_folder.hide()
        _ph_layout.addWidget(self._new_folder, 0, Qt.AlignCenter)
        # 先挂初始页。Qt 会保留当前 widget，避免启动时切页触发布局与字体计算。
        self._stack.addWidget(self._ph_page)
        self._stack.insertWidget(_PAGE_TREE, self._scroll_area)
        self._preview_page: Optional[FilePreviewPage] = None
        # 预览页自带顶栏（返回 + 文件名 + 视图开关）；切页时树顶栏让位。
        # 用 currentChanged 统一控制可见性，所有切页入口（预览 / 返回 / 占位）都覆盖。
        self._stack.currentChanged.connect(self._on_page_changed)

        # ── 树模式顶栏（路径 + 刷新 + 打开方式）──
        # 高度/底色/分隔线与预览页顶栏同口径，两页切换时观感连续。
        self._tree_header = QFrame(self)
        self._tree_header.setObjectName("file-tree-header")
        self._tree_header.setFixedHeight(38)
        head = QHBoxLayout(self._tree_header)
        head.setContentsMargins(10, 0, 6, 0)
        head.setSpacing(2)

        self._root_label = _ElidedLabel("", self._tree_header)
        self._root_label.setMinimumWidth(36)
        self._root_label.elide_mode = Qt.ElideLeft

        # 即使工作区已有文件，也无需先找到能唤出右键菜单的空白区域。
        self._create_btn = TransparentToolButton(icons.ADD, self._tree_header)
        self._create_btn.setFixedSize(26, 26)
        self._create_btn.setAccessibleName("新建文件或文件夹")
        self._create_btn.setToolTip("在工作区根目录新建文件或文件夹")
        self._create_btn.clicked.connect(self._show_create_menu)
        self._create_btn.setEnabled(False)

        # 搜索文件或路径（快捷键或点按钮展开输入行）
        self._search_btn = TransparentToolButton(icons.SEARCH, self._tree_header)
        self._search_btn.setFixedSize(26, 26)
        self._search_btn.setCheckable(True)
        shortcut = QKeySequence(QKeySequence.Find).toString(QKeySequence.NativeText)
        self._search_btn.setToolTip(f"搜索文件或路径（{shortcut}）")
        self._search_btn.setAccessibleName("搜索文件或路径")
        self._search_btn.clicked.connect(self._toggle_search)

        # 快捷预览开关（眼睛）：开启后树下方展开面板，随选中项实时预览
        self._quick_btn = TransparentToolButton(icons.VIEW, self._tree_header)
        self._quick_btn.setFixedSize(26, 26)
        self._quick_btn.setCheckable(True)
        self._quick_btn.setToolTip("快捷预览：选中文件即在下方预览")
        self._quick_btn.toggled.connect(self._on_quick_preview_toggled)
        self._refresh_btn = TransparentToolButton(icons.SYNC, self._tree_header)
        self._refresh_btn.setFixedSize(26, 26)
        self._refresh_btn.setToolTip("刷新文件树")
        self._refresh_btn.clicked.connect(self._on_refresh)

        # 分裂按钮：左半直接交给系统默认程序，右半拉候选列表
        self._folder_btn = _SplitButton(self._tree_header)
        self._folder_btn.set_icon(icons.FOLDER.icon())
        self._folder_btn.set_tooltip(f"在{_FILE_MANAGER}中打开")
        self._folder_btn.default_clicked.connect(self._open_root_folder)
        self._folder_btn.menu_clicked.connect(self._show_root_open_with_menu)

        self._workspace = WorkspaceSelector(self._tree_header)
        self._workspace.currentIndexChanged.connect(self._select_workspace)
        head.addWidget(self._workspace, 1)
        head.addWidget(self._root_label, 1)
        head.addWidget(self._create_btn)
        head.addWidget(self._search_btn)
        head.addWidget(self._quick_btn)
        head.addWidget(self._refresh_btn)
        head.addWidget(self._folder_btn)

        self._scroll_area.setWidget(self._tree_host)

        # ── 树下方快捷预览（可拖拽分隔条调高度，眼睛按钮开关）──
        self._quick_panel = QuickPreviewPanel(self)
        self._quick_panel.hide()
        # 快手预览内容区右键：菜单由卡片统一构建（全局面板 / 引用 / 打开方式）
        self._quick_panel.context_menu_requested.connect(
            lambda pos: self._on_preview_context_menu(self._quick_panel.page(), pos)
        )
        # 防抖：键盘连续导航时合并加载（单次文本高亮 ~170ms，逐项加载会卡）
        self._quick_timer = QTimer(self)
        self._quick_timer.setSingleShot(True)
        self._quick_timer.setInterval(120)
        self._quick_timer.timeout.connect(self._load_quick_preview)

        self._split = QSplitter(Qt.Vertical, self)
        self._split.setObjectName("file-tree-split")
        self._split.setChildrenCollapsible(False)
        self._split.setHandleWidth(4)
        self._split.addWidget(self._stack)
        self._split.addWidget(self._quick_panel)
        self._split.setStretchFactor(0, 3)
        self._split.setStretchFactor(1, 2)
        self._split.setSizes([600, 260])

        self._search_bar = _FindBar(self, placeholder="文件名或路径", confirm=True)
        self._search_edit = self._search_bar._edit
        self._search_bar.query_changed.connect(self._on_search_text_changed)
        self._search_bar.closed.connect(self._close_search)
        self._search_bar.step_requested.connect(self._move_search_result)
        self._search_edit.returnPressed.connect(self._activate_search_result)
        self._search_hint = _ElidedLabel(self._SEARCH_HELP, self)
        self._search_hint.hide()

        # 别名索引缓存：整树只扫一次（后台），之后每次输入纯内存匹配；
        # 过期/磁盘变更后重建（重建期间先用旧索引出结果）
        self._name_index: Optional[dict] = None
        self._name_index_root = ""
        self._name_index_at = 0.0
        self._index_tasks = None
        self._index_job = None
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._run_tree_search)
        self._search_pattern = ""
        self._search_state: Optional[dict] = None
        self._search_hits: list[str] = []
        self._search_positions: dict[str, int] = {}
        self._search_chosen = ""
        self._search_wait_path = ""
        self._search_row = -1
        self._search_pending_open = False
        self._search_pending_step = 0
        self._search_loading = False
        self._search_more = False
        self._search_dirs: list[str] = []
        self._expand_timer = QTimer(self)
        self._expand_timer.setSingleShot(True)
        self._expand_timer.timeout.connect(self._advance_search)

        self._tree_view.installEventFilter(self)
        self._search_edit.installEventFilter(self)

        self._vbox.addWidget(self._tree_header)
        self._vbox.addWidget(self._search_bar)
        self._vbox.addWidget(self._search_hint)
        self._vbox.addWidget(self._split, 1)

    def _on_page_changed(self, index: int) -> None:
        """树顶栏只在树/占位页显示：预览页自带顶栏，不重复占一行

        全屏预览页占满整块区域，快捷面板让位；返回树页时按开关状态恢复，
        并补一次渲染（预览期间选中项可能已经变了）。
        """
        self._tree_header.setVisible(index != _PAGE_PREVIEW)
        # 筛选输入行只在树页显示：进预览时藏起，回来时若正在筛选则恢复
        if index == _PAGE_PREVIEW:
            self._set_search_visible(False)
        elif self._search_edit.text().strip():
            self._set_search_visible(True)
        if index != _PAGE_PREVIEW and self._preview_page is not None:
            self._preview_page.release_image()
            self._preview_page.release_readonly()
        panel = getattr(self, "_quick_panel", None)
        if panel is None:
            return
        if index != _PAGE_PREVIEW and self._quick_preview_on:
            panel.show()
            self._split.setSizes(self._quick_sizes or [600, 260])
            self._load_quick_preview()
        else:
            if panel.isVisible():
                self._quick_sizes = self._split.sizes()  # 全屏预览后返回时还原高度
            self._quick_timer.stop()
            panel.hide()
            panel.clear()

    # ── 树内按文件名筛选（整树，含未展开目录） ──

    def _toggle_search(self) -> None:
        if self._search_bar.isVisible():
            self._close_search()
        else:
            self._open_search()

    def _set_search_visible(self, visible: bool) -> None:
        self._search_btn.setChecked(visible)
        self._search_bar.setVisible(visible)
        self._search_hint.setVisible(visible)

    def _open_search(self) -> None:
        self._set_search_visible(True)
        self._search_bar.open_bar()

    def _close_search(self) -> None:
        if self._search_edit.text():
            self._search_edit.clear()
        self._set_search_visible(False)
        self._tree_view.setFocus()

    _SEARCH_HELP = "输入文件名或路径，回车查看"

    def _set_search_hits(self, hits: list[str], *, loading=False, more=False, keep="") -> None:
        self._search_hits = hits
        self._search_positions = {path: i for i, path in enumerate(hits)}
        self._search_row = self._search_positions.get(keep, 0 if hits else -1)
        self._search_loading = loading
        self._search_more = more
        if hits:
            if self._search_pending_step:
                self._search_row = (self._search_row + self._search_pending_step) % len(hits)
                self._search_chosen = hits[self._search_row]
                self._search_pending_step = 0
        elif not loading:
            self._search_pending_open = False
            self._search_pending_step = 0
        self._update_search_feedback()

    def _update_search_feedback(self) -> None:
        total = len(self._search_hits)
        if self._search_loading:
            description = f"已加载内容匹配 {total} 项，正在检索"
        else:
            description = f"匹配{'至少' if self._search_more else ''} {total} 项"
        self._search_bar.set_count(
            self._search_row, total, self._search_more, pending=self._search_loading, description=description
        )
        if total:
            path = self._search_hits[self._search_row]
            relative = os.path.relpath(path, self._project_root) if self._project_root else path
            self._search_hint.setText(f"回车查看 · {relative}")
        elif self._search_loading:
            self._search_hint.setText("正在查找文件和文件夹…")
        else:
            self._search_hint.setText("已扫描范围内没有匹配项" if self._search_more else "未找到匹配项")

    def _move_search_result(self, step: int) -> None:
        """按树的显示顺序循环选择命中项。尚未加载的分支也能直接跳到。"""
        self._search_pending_open = False
        if not self._search_hits or (len(self._search_hits) == 1 and self._search_loading):
            if self._search_loading:
                if self._search_hits:
                    self._search_chosen = self._search_hits[self._search_row]
                self._search_pending_step += step
                if self._search_timer.isActive():
                    self._search_timer.stop()
                    self._run_tree_search()
            return
        self._search_row = (self._search_row + step) % len(self._search_hits)
        self._search_chosen = self._search_hits[self._search_row]
        self._update_search_feedback()
        self._focus_search_hit()

    def _focus_search_hit(self) -> None:
        if not self._search_hits:
            return
        path = self._search_hits[self._search_row]
        self._search_wait_path = ""
        if self._source_model.find_node(path) is None:
            self._search_wait_path = path
            # 先加载当前项的父链，避免等其他目录全部展开。连按时只追踪最后一次选择。
            chain = []
            parent = os.path.dirname(path)
            while parent and not _same_path(parent, self._project_root):
                if os.path.dirname(parent) == parent:
                    break
                chain.append(parent)
                parent = os.path.dirname(parent)
            self._search_dirs = [p for p in self._search_dirs if p not in chain] + chain
            self._advance_search()
            return
        self._select_search_hit(path)

    def _select_search_hit(self, path: str) -> None:
        if not self._reveal_in_tree(path):
            return
        self._search_wait_path = ""
        if self._search_pending_open:
            self._search_pending_open = False
            self._activate_search_result()

    def _activate_search_result(self) -> None:
        if not self._search_pattern:
            return
        if not self._search_hits or (self._search_loading and self._search_pending_step):
            if self._search_loading:
                self._search_pending_open = True
                if self._search_timer.isActive():
                    self._search_timer.stop()
                    self._run_tree_search()
            return
        target = self._search_hits[self._search_row]
        self._search_chosen = target
        path, is_dir = self._selected_tree_path()
        if path != target:
            self._search_pending_open = True
            self._focus_search_hit()
            return
        self._search_pending_open = False
        if is_dir:
            self._locate_search_result(path, expand=True)
        elif detect_kind(path):
            # 筛选框回车只在应用内预览，不意外启动系统程序。
            if not self._open_preview_tab(path) and not self._render_preview(path):
                self._search_hint.setText("无法预览此文件，可右键选择打开方式")
        else:
            self._tree_view.setFocus()
            self._search_hint.setText("已定位文件，可右键选择打开方式")

    def _locate_search_result(self, path: str, *, expand=False) -> None:
        self._close_search()
        self._restore_scroll_timer.stop()
        self._pending_scroll = 0
        if self._reveal_in_tree(path) and expand:
            self._expand_immediately(self._tree_view.currentIndex())

    def _cancel_search_expansion(self):
        self._expand_timer.stop()
        self._search_dirs.clear()
        self._search_wait_path = ""

    def _clear_search_results(self):
        self._search_hits = []
        self._search_positions.clear()
        self._search_row = -1
        self._search_loading = False
        self._search_pending_step = 0
        self._search_pending_open = False
        self._search_hint.setText(self._SEARCH_HELP)
        self._search_bar.set_count(0, 0)
        self._proxy_model.set_search_text("")
        state, self._search_state = self._search_state, None
        if state is not None:
            # 只收起搜索期间增加的目录，原有展开项、选区和滚动位置按快照恢复。
            original = set(state["expanded"])
            for path in sorted(self._live_expanded - original, key=len, reverse=True):
                node = self._source_model.find_node(path)
                if node is not None:
                    idx = self._proxy_model.mapFromSource(self._source_model._index_for_node(node))
                    self._tree_view.collapse(idx)
                self._live_expanded.discard(path)
                self._watcher.remove_path(path)
            self._tree_view.setCurrentIndex(QModelIndex())
            self._restore_view_state(state)
            for path in original:
                self._watcher.schedule_path(path)

    def _on_search_text_changed(self, text: str) -> None:
        pattern = text.strip()
        self._search_timer.stop()
        self._cancel_search_expansion()
        changed = pattern != self._search_pattern
        if changed:
            self._search_chosen = ""
            self._search_pending_step = 0
            self._search_pending_open = False
        self._search_pattern = pattern
        if not pattern:
            self._clear_search_results()
            return
        if self._search_state is None:
            self._search_state = self._snapshot_view_state()
        matches, dirs = self._quick_loaded_matches(pattern)
        self._search_positions.clear()
        self._proxy_model.set_loaded_matches(pattern, set(matches), dirs)
        self._set_search_hits(matches, loading=True, keep=self._search_chosen)
        self._queue_search_dirs(dirs, limit=_SEARCH_AUTO_DIRS)
        if self._name_index is not None and len(self._name_index.get("items", ())) < _IMMEDIATE_INDEX_LIMIT:
            self._run_tree_search()
        else:
            self._search_timer.start()

    def _quick_loaded_matches(self, pattern: str):
        """按树的实际顺序收集命中项，回溯时每个目录只加入一次。"""
        query = NameQuery(self._project_root, pattern)
        matches: list[str] = []
        dirs: set = set()

        def walk(nodes):
            found = False
            for node in nodes or ():
                name = node.name.lower()
                matched = query.leaf in name if query.simple else query.matches(name, node.path)
                if matched:
                    matches.append(node.path)
                    found = True
                if node.is_dir and node.loaded and walk(node.children):
                    dirs.add(node.path)
                    found = True
            return found

        walk(self._source_model._root_entries)
        return matches, dirs

    def _invalidate_name_index(self) -> None:
        """磁盘变更后作废缓存索引（下次搜索重建）"""
        if self._index_job is not None:
            self._index_job.cancel()
            self._index_job = None
        self._name_index = None
        self._name_index_root = ""
        self._name_index_at = 0.0

    def _run_tree_search(self) -> None:
        """防抖到期：用文件名索引匹配当前词（索引未建/过期则后台建一次）"""
        pattern = self._search_edit.text().strip()
        if not pattern:
            return
        if not self._project_root:
            self._show_loaded_count()
            return
        root_key = os.path.normcase(os.path.normpath(self._project_root))
        index = self._name_index
        same_root = index is not None and self._name_index_root == root_key
        if same_root:
            # 有过期的索引也先用（即时出结果），过期/缺失时后台重建供下次用
            self._apply_tree_search(match_name_index(index, pattern))
        fresh = same_root and (time.monotonic() - self._name_index_at) <= _NAME_INDEX_TTL_S
        if not fresh:
            self._start_name_index_build()

    def _start_name_index_build(self) -> None:
        """后台建整树文件名索引（同一时刻只跑一个；结果按当前项目校验）"""
        if self._index_job is not None and not self._index_job.cancelled():
            return
        root = self._project_root
        try:
            if self._index_tasks is None:
                pool = pool_for("file-tree", surface="ui", host=self.window())
                if pool is None:
                    self._show_loaded_count()
                    return
                self._index_tasks = pool.branch("task.background", owner=self)
            self._index_job = self._index_tasks["task.background"](
                lambda handle: build_name_index(root, is_cancelled=handle.cancelled),
                name="file-tree-index",
                on_done=self._accept_name_index,
                on_error=self._index_failed,
            )
        except (KeyError, PermissionError, RuntimeError) as exc:
            self._index_failed(exc)

    def _show_loaded_count(self):
        if self._search_pattern and not self._name_index:
            self._set_search_hits(self._search_hits, keep=self._selected_tree_path()[0])
            count = len(self._search_hits)
            self._search_edit.setAccessibleDescription(f"已加载内容匹配 {count} 项")
            if self._search_pending_open and count:
                self._activate_search_result()
            if not count:
                self._search_hint.setText("已加载的文件中没有匹配项")

    def _index_failed(self, exc):
        self._index_job = None
        self._show_loaded_count()
        logger.debug(f"[FileTree] 建文件名索引失败（忽略）: {exc}")

    def _accept_name_index(self, index):
        self._index_job = None
        if not index:
            return
        root_key = os.path.normcase(os.path.normpath(self._project_root or ""))
        if os.path.normcase(os.path.normpath(index.get("root") or "")) != root_key:
            return  # 项目已切走：丢弃旧项目的索引
        self._name_index = index
        self._name_index_root = root_key
        self._name_index_at = time.monotonic()
        pattern = self._search_edit.text().strip()
        if pattern and pattern == self._search_pattern:
            self._search_timer.stop()
            self._apply_tree_search(match_name_index(index, pattern))

    def _apply_tree_search(self, result: dict) -> None:
        """应用匹配结果：过滤集合 + 限量加载并展开命中目录链"""
        matches = result.get("matches") or []
        dirs = result.get("dirs") or []
        more = bool(result.get("truncated"))
        unchanged = self._proxy_model.can_keep_loaded_matches(matches, dirs, truncated=more)
        if unchanged:
            # 相同结果不重筛、不展开用户刚收起的目录，也不移动选中行。
            self._search_loading = False
            self._search_more = more
            self._search_pending_step = 0
            self._update_search_feedback()
            if self._search_pending_open and self._search_hits:
                self._activate_search_result()
            else:
                self._search_pending_open = False
            return
        if more:
            # 索引被截断时保留已加载命中与其祖先链。
            loaded, parents = self._quick_loaded_matches(self._search_pattern)
            matches = set(loaded).union(matches)
            dirs = parents.union(dirs)
        self._search_positions.clear()
        self._proxy_model.set_match_results(matches, dirs)
        folders = (self._name_index or {}).get("folders", set())

        def tree_order(path):
            # 与目录扫描一致：同层目录在前，同组按名称排序，子项紧跟父目录。
            parent, name = os.path.split(path)
            node = self._source_model.find_node(path)
            folder = node.is_dir if node else path in folders
            parts = parent[len(self._project_root) :].lower().split(os.sep)
            return (*((0, part) for part in parts), (0 if folder else 1, name.lower()))

        self._set_search_hits(sorted(matches, key=tree_order), more=more, keep=self._search_chosen)
        self._queue_search_dirs(dirs, limit=_SEARCH_AUTO_DIRS)

    def _queue_search_dirs(self, dirs, *, limit=None):
        self._cancel_search_expansion()
        ordered = sorted(dirs, key=lambda p: (p.count(os.sep), p.lower()))
        self._search_dirs = ordered[:limit]
        self._search_dirs.reverse()
        self._focus_search_hit()
        if self._search_dirs and not self._search_wait_path:
            self._advance_search()

    def _advance_search(self):
        """浅层先落地，每次只派一个缺失目录。换词直接替换余下队列。"""
        if self._search_wait_path and self._source_model.find_node(self._search_wait_path):
            self._select_search_hit(self._search_wait_path)
        deadline = time.perf_counter() + 0.004
        while self._search_dirs:
            path = self._search_dirs[-1]
            node = self._source_model.find_node(path)
            if node and node.is_dir and not node.loaded and not self._source_model.node_is_failed(path):
                # 共享手动展开的去重与换根保护，等线程退出再检查最新查询。
                if self._worker_thread is None:
                    self._request_scan(path, lambda entries, p=path: self._on_child_scan_done(entries, p))
                return
            self._search_dirs.pop()
            if node and node.is_dir and node.loaded:
                src = self._source_model._index_for_node(node)
                idx = self._proxy_model.mapFromSource(src)
                tree = self._tree_view
                if idx.isValid() and not tree.isExpanded(idx):
                    # 后到的上游目录可能把已定位结果挤出视口。只跟随仍可见的选中行，
                    # 用户手动滚开或折叠后不抢回位置。
                    current = tree.currentIndex()
                    viewport = tree.viewport()
                    visible = viewport and current.isValid() and viewport.rect().intersects(tree.visualRect(current))
                    self._expand_immediately(idx)
                    if visible and viewport and not viewport.rect().contains(tree.visualRect(current)):
                        tree.scrollTo(current, QAbstractItemView.EnsureVisible)
            if self._search_dirs and time.perf_counter() >= deadline:
                self._expand_timer.start(0)
                return
        if self._search_wait_path:
            # 目录扫描失败或文件在索引完成后已移动，不能将回车留给下一次刷新。
            self._search_pending_open = False
            self._search_wait_path = ""
            self._search_hint.setText("无法定位此项，请刷新文件树")

    def _expand_immediately(self, index: QModelIndex) -> None:
        """搜索与项目恢复避免叠加整树截图动画，手动开合仍按系统偏好播放。"""
        tree = self._tree_view
        animated = tree.isAnimated()
        tree.setAnimated(False)
        try:
            tree.expand(index)
        finally:
            tree.setAnimated(animated)

    def _setup_model(self):
        """创建 Model → Proxy → View 链路"""
        self._source_model = FileTreeModel(self)
        self._proxy_model = FileTreeFilterProxy(self)
        self._proxy_model.setSourceModel(self._source_model)
        self._tree_view.setModel(self._proxy_model)
        self._sticky.bind_model(self._proxy_model)

        # RenameDelegate
        self._rename_delegate = RenameDelegate(self._tree_view)
        self._tree_view.setItemDelegateForColumn(0, self._rename_delegate)

    def _setup_watcher(self):
        self._watcher = _DirWatcher(self)
        self._watcher.dir_changed.connect(self._on_dir_changed_externally)

    def _setup_connections(self):
        # Model 信号
        self._source_model.need_scan.connect(self._on_lazy_scan)

        # View 信号
        self._tree_view.delete_requested.connect(self._on_delete_requested)
        self._tree_view.move_requested.connect(self._on_move_requested)
        self._tree_view.copy_requested.connect(self._on_copy_drop_requested)
        self._tree_view.double_clicked_file.connect(self._on_file_activated)
        self._tree_view.enter_expand_requested.connect(self._on_enter_expand)
        self._tree_view.context_menu_requested.connect(self._on_context_menu)
        self._tree_view.clipboard_copy.connect(self.copy_to_clipboard)
        self._tree_view.clipboard_cut.connect(self.cut_to_clipboard)
        self._tree_view.clipboard_paste.connect(self.paste_from_clipboard)

        # 目录展开/折叠 — 通过 expanded/collapsed 信号代理
        self._tree_view.pressed.connect(self._remember_search_choice)
        self._tree_view.expanded.connect(self._on_proxy_expanded)
        self._tree_view.collapsed.connect(self._on_proxy_collapsed)

        # RenameDelegate
        self._rename_delegate.rename_requested.connect(self._on_rename_file)
        # 树选中项变化 → 快捷预览跟随（selectionModel 已在 _setup_model 就位）
        self._tree_view.selectionModel().currentChanged.connect(self._on_tree_current_changed)

    def _setup_shortcuts(self):
        """快捷键已通过 FileTreeView 信号处理（clipboard_copy/cut/paste）"""
        pass

    # ── 公开接口 ──

    def set_context_provider(self, provider: Callable[[], dict]):
        self._context_provider = provider

    def set_context(self, context: dict):
        """工作台页形态：宿主补注 UI context（推模型，浮动卡契约兼容）

        context 到达即更新取数链并重载目录树（修「启动早期挂载时宿主未就绪、
        project_root 恒空、一直显示加载中」的问题）。
        """
        if not isinstance(context, dict) or not context:
            return
        if callable(context.get("context_provider")):
            self._host_context_provider = context["context_provider"]
        self._context = _file_tree_context(context)
        self._context_provider = lambda ctx=self._context: ctx
        if self.isVisible():
            self.show_card()

    def show_card(self):
        self._apply_latest_theme()
        self._async_load_tree()
        self.setVisible(True)

    # ── 项目 / 工作目录联动（UI 插件可选协议） ──

    def on_project_changed(self, project: str = "", workdir: str = "", window_id: str = "") -> None:
        """项目 / 工作目录变更（宿主经 EV_PROJECT_CHANGED 派发）：立即重载目录树"""
        self.refresh_data()

    # ── 视图状态快照 / 恢复（整树 reset 的兜底） ──

    def _expanded_source_paths(self) -> List[str]:
        """当前展开中的目录 source 路径（BFS，父在子前 —— 恢复时须按此序串行展开）"""
        paths: List[str] = []
        queue = deque([self._source_model._root_entries])
        while queue:
            for node in queue.popleft():
                # 未展开的文件和目录不必逐行跨 Qt 查询。保留正在扫描的目录，
                # 已加载的目录可能已改名或被筛选，最终以视图中的展开态为准。
                if not node.is_dir or not (node.loaded or node.path in self._live_expanded):
                    continue
                proxy_idx = self._proxy_model.mapFromSource(self._source_model._index_for_node(node))
                if not proxy_idx.isValid() or not self._tree_view.isExpanded(proxy_idx):
                    continue
                paths.append(node.path)
                if node.children:
                    queue.append(node.children)
        return paths

    def _snapshot_selected_paths(self) -> List[str]:
        """无筛选时按连续选区取路径，全选大目录不必逐行构建 Qt 索引。"""
        proxy = self._proxy_model
        if proxy._search_text or proxy.sortColumn() >= 0:
            return self._tree_view.selected_source_paths()
        paths = []
        for span in self._tree_view.selectionModel().selection():
            parent = proxy.mapToSource(span.parent())
            rows = parent.internalPointer().children if parent.isValid() else self._source_model._root_entries
            paths.extend(node.path for node in rows[span.top() : span.bottom() + 1])
        return paths

    def _snapshot_view_state(self) -> dict:
        """记录展开 / 选中 / 滚动位置 —— 必须在 ``beginResetModel`` **之前**调用

        ``beginResetModel`` 会连带清空 selectionModel 的选中项，reset 后再取只剩空集。
        """
        return {
            "expanded": self._expanded_source_paths(),
            "selected": self._snapshot_selected_paths(),
            "scroll": self._tree_view.verticalScrollBar().value(),
        }

    # ── 视图状态缓存（仅内存：会话内换项目 A→B→A 恢复，不跨重启） ──

    def _stash_view_state(self, root: str) -> None:
        """把当前视图状态存进按项目根索引的缓存（换项目前存旧根）"""
        if not root:
            return
        key = os.path.normcase(os.path.normpath(root))
        self._view_state_cache[key] = self._snapshot_view_state()
        if len(self._view_state_cache) > 32:  # 上限保护：丢掉最早的一项
            self._view_state_cache.pop(next(iter(self._view_state_cache)))

    def _restore_view_state(self, state: dict) -> None:
        """按快照还原视图状态：串行展开 → 选中 → 滚动"""
        self._restore_scroll_timer.stop()
        self._pending_expand = deque(state.get("expanded") or ())
        self._pending_selected: List[str] = list(state.get("selected") or [])
        self._pending_scroll = int(state.get("scroll") or 0)
        if not self._pending_scroll:
            # 相同行数的模型 reset 后 Qt 可能沿用上一项目的滚动值。
            self._tree_view.verticalScrollBar().setValue(0)
        self._pending_expand_since = 0.0
        self._process_expand_queue()

    def _process_expand_queue(self) -> None:
        """推进状态恢复队列：逐个展开，未加载目录先请求扫描

        ★ 完全串行：一次只处理队首一个目录，数据未就绪就 ``return``，由扫描
        回调回来继续 —— 下载式推进避免一次性连带多次扫描。
        ★ 不依赖 ``expand()`` 内部触发 ``fetchMore``：视图不可见 / 布局首帧时
        Qt 可能推迟该调用，展开时机不可控；这里显式请求扫描，展开必定紧跟数据。
        """
        while self._pending_expand:
            path = self._pending_expand[0]
            node = self._source_model.find_node(path)
            if node is None or not node.is_dir:
                logger.debug(f"[FileTree] 恢复队列跳过(节点不存在): {path}")
                self._pending_expand.popleft()
                self._pending_expand_since = 0.0
                continue  # 路径已不在（换了项目 / 已被删除）
            if self._source_model.node_is_failed(path):
                logger.debug(f"[FileTree] 恢复队列跳过(已熔断): {path}")
                self._pending_expand.popleft()
                self._pending_expand_since = 0.0
                continue  # 熔断：不反复重试（用户点刷新可恢复）
            src_idx = self._source_model._index_for_node(node)
            proxy_idx = self._proxy_model.mapFromSource(src_idx)
            if not proxy_idx.isValid():
                logger.debug(f"[FileTree] 恢复队列跳过(proxy 无效): {path}")
                self._pending_expand.popleft()
                self._pending_expand_since = 0.0
                continue  # 父级尚未加载，当前不可达
            if not node.loaded:
                # 请求扫描（入队即占位 loading，幂等）；回调回来再推进。
                # ★ 超时熔断：扫描回调迟到/丢失（目录被占用、QThread 异常）时
                # 队首会永久堵死整条恢复队列，后面目录全部无法展开 —— 等待超
                # 过阈值就跳过该项继续，恢复进度不为单个异常目录买单。
                now = time.monotonic()
                if self._pending_expand_since and now - self._pending_expand_since > _EXPAND_WAIT_TIMEOUT_S:
                    logger.warning(f"[FileTree] 恢复队列等待扫描超时，跳过: {path}")
                    self._pending_expand.popleft()
                    self._pending_expand_since = 0.0
                    self._source_model.clear_loading(path)
                    continue
                if not self._pending_expand_since:
                    self._pending_expand_since = now
                self._on_lazy_scan(path)
                return
            self._pending_expand.popleft()
            self._pending_expand_since = 0.0
            if not self._tree_view.isExpanded(proxy_idx):
                t0 = time.perf_counter()
                self._expand_immediately(proxy_idx)
                dt = (time.perf_counter() - t0) * 1000
                if dt > 50:
                    logger.warning(f"[FileTree] 恢复展开慢: {path} expand {dt:.0f}ms")
        self._finish_state_restore()

    def _selection_for_paths(self, paths: List[str]) -> QItemSelection:
        """只为连续选区的端点构建索引。文件增删后逐一核对路径，不选入中间新增的文件。"""
        model = self._source_model
        proxy = self._proxy_model
        direct = not proxy._search_text and proxy.sortColumn() < 0
        selection = QItemSelection()
        start = QModelIndex()
        siblings = ()
        next_row = 0

        def finish_range():
            if start.isValid():
                end = proxy.index(next_row - 1, 0, start.parent())
                selection.select(start, end)

        for path in paths:
            if next_row < len(siblings) and siblings[next_row].path == path:
                next_row += 1
                continue
            node = model.find_node(path)
            if node is None:
                continue
            index = proxy.mapFromSource(model._index_for_node(node))
            if not index.isValid():
                continue
            finish_range()
            start = index
            next_row = start.row() + 1
            if direct:
                siblings = node.parent_node.children if node.parent_node else model._root_entries
        finish_range()
        return selection

    def _finish_state_restore(self) -> None:
        """还原选中项与滚动位置（展开队列排空后调用；无恢复任务时为零操作）"""
        selected = self._pending_selected
        self._pending_selected = []
        sm = self._tree_view.selectionModel()
        if selected and sm is not None:
            selection = self._selection_for_paths(selected)
            sm.select(selection, QItemSelectionModel.ClearAndSelect)
            if selection:
                # 只移动键盘焦点，QTreeView.setCurrentIndex 会清空多选。
                sm.setCurrentIndex(QModelIndex(selection[0].topLeft()), QItemSelectionModel.NoUpdate)
        if self._pending_scroll > 0:
            # 等布局重算滚动上限。下一次切换项目时撤销尚未落地的旧位置。
            self._restore_scroll_timer.start(0)

    def _restore_scroll(self) -> None:
        """还原滚动位置（钳到当前上限，避免越界跳顶）"""
        scroll = self._pending_scroll
        self._pending_scroll = 0
        if not self._tree_view.isVisible():
            return
        bar = self._tree_view.verticalScrollBar()
        if bar is not None:
            bar.setValue(min(scroll, bar.maximum()))

    def refresh_data(self) -> None:
        """工作台页刷新协议入口（宿主切页 / 项目联动共用）

        重取宿主上下文 → 应用主题与 project_root → 重载目录树。切走再切回
        该页也会走这里，修掉「只加载一次」的旧行为。
        """
        self._refresh_host_context()
        self._apply_latest_theme()
        self._async_load_tree()

    def refresh_style(self) -> None:
        """只更新外观，保留树模型、展开项和当前预览。"""
        self._refresh_host_context()
        self._apply_latest_theme()

    def _refresh_host_context(self) -> None:
        """向宿主拉最新上下文（拿不到时保持旧 context，不抛）"""
        provider = self._host_context_provider
        if not callable(provider):
            return
        try:
            ctx = provider()
        except Exception:
            return
        if isinstance(ctx, dict) and ctx:
            self._context = _file_tree_context(ctx)
            self._context_provider = lambda _ctx=self._context: _ctx

    def _select_workspace(self):
        self._set_tree_root(self._workspace.currentData() or "")
        self._async_load_tree()

    def _set_tree_root(self, root: str):
        if self._project_root and not _same_path(root, self._project_root):
            self._invalidate_name_index()
            self._search_edit.clear()
            # 清空筛选会恢复原先展开的目录，换根时最后再移除旧项目监听。
            self._watcher.clear()
            self._set_search_visible(False)
            self._pending_reveal_path = ""
            self._pending_reveal_scanned.clear()
            if self._stack.currentIndex() != _PAGE_PREVIEW:
                self._show_placeholder("正在加载文件树...")
                self._stack.setCurrentIndex(1)
        self._project_root = root
        if not root:
            self._set_root_actions(False)
        self._root_label.setText(root)
        self._tree_view.project_root = root
        self._watcher.set_root(root)

    # ── 主题色 ──

    def _apply_latest_theme(self):
        if self._context_provider is None:
            return
        try:
            ctx = self._context_provider()
        except Exception:
            return

        self._colors = _make_colors_from_context(ctx)
        self._tree_view.setAnimated(Animations.motion_enabled())
        if "workspace_paths" not in ctx:
            ctx = _file_tree_context(ctx)
        paths = ctx["workspace_paths"]
        self._root_label.setVisible(len(paths) <= 1)
        self._set_tree_root(self._workspace.set_paths(ctx.get("project_name", ""), paths))

        font_family = self._colors["font_family"]
        font_size = ctx.get("font_size", 14)

        is_dark = ctx.get("is_dark", True)
        hover_bg = "rgba(255,255,255,0.08)" if is_dark else "rgba(0,0,0,0.06)"

        tc_hex = self._colors["text"].name()
        # 滚动条用主程序统一视觉语言（细圆角半透明条），树 / 预览文本视图共用
        try:
            from drifox_zero.sdk import get_unified_scrollbar_style

            scrollbar_style = get_unified_scrollbar_style()
        except Exception:
            scrollbar_style = ""
        self._scrollbar_qss = scrollbar_style

        accent_tint = (
            f"rgba({self._colors['accent'].red()},{self._colors['accent'].green()},"
            f"{self._colors['accent'].blue()},64)"
        )
        tree_style = (
            f"#file-tree-widget {{ selection-background-color: transparent; show-decoration-selected: 0;"
            f"  background: transparent; border: none;"
            f"  color: {tc_hex}; font-size: {font_size}px;"
            f"}}"
            f"#file-tree-widget::item {{ padding: 3px 4px; border-radius: 6px; }}"
            f"#file-tree-widget::item:selected {{"
            f"  background: {accent_tint}; color: {tc_hex};"
            f"}}"
            f"#file-tree-widget::item:hover:!selected {{"
            f"  background: {hover_bg};"
            f"}}"
            f"{scrollbar_style}"
        )
        ph_color = self._colors["text_secondary"].name()
        placeholder_style = (
            f"color: {ph_color}; background: transparent; font-family: '{font_family}'; font-size: {font_size}px;"
        )

        # 树顶栏：与预览页顶栏同口径（透明底 + 1px 分隔线）
        border = self._colors["border"]
        header_style = (
            f"#file-tree-header {{ background: transparent;"
            f"  border-bottom: 1px solid rgba({border.red()},{border.green()},{border.blue()},90); }}"
        )
        root_style = (
            f"color: {tc_hex}; background: transparent;"
            f"  font-family: '{font_family}'; font-size: {font_size}px;"
        )
        # 快捷预览分隔条：2px 冷线，悬停延迟点亮为强调色（属性 splitterHot
        # 由主程序全局角点控制器维护；插件侧只写样式，不重复实现延迟逻辑）
        accent = self._colors["accent"]
        split_style = "#file-tree-split { background: transparent; }"
        quick_handle_qss = (
            "QSplitterHandle {"
            "  background: transparent;"
            f"  border-top: 2px solid rgba({border.red()},{border.green()},{border.blue()},90);"
            "  margin: 0; border-radius: 1px;"
            "}"
            "QSplitterHandle[splitterHot=\"true\"] {"
            f"  border-top: 2px solid {accent.name()};"
            "}"
        )

        # ★ 签名缓存：产出（全部样式串 + 字体）与上次全等时跳过所有 set。
        # 切工作台页 / 项目联动高频走这里，对整棵 QTreeView 重复
        # setStyleSheet + setFont 会触发整树 unpolish/polish + 全量重绘
        # （树 2000+ 行时单次 40-130ms，实测），而主题 / 字体 / 颜色未变时
        # 产出必然不变 —— 跳过后切页路径零成本。
        signature = (
            tree_style,
            placeholder_style,
            header_style,
            root_style,
            split_style,
            quick_handle_qss,
            font_family,
            font_size,
            self._colors["text_secondary"].rgba(),
            self._colors["card_bg"].rgba(),
        )
        if signature == self._theme_signature:
            return
        self._theme_signature = signature

        self._tree_view.setStyleSheet(tree_style)
        self._tree_header.setStyleSheet(header_style)
        self._root_label.setStyleSheet(root_style)
        secondary = self._colors.get("text_secondary", QColor(150, 150, 150))
        self._search_bar.apply_theme(self._colors["text"], secondary, border, font_family, font_size)
        self._search_hint.setStyleSheet(
            f"color: {secondary.name()}; font-size: {max(12, font_size - 2)}px; padding: 3px 8px;"
        )
        self._create_btn.setIcon(icons.ADD.icon(color=secondary))
        self._search_btn.setIcon(icons.SEARCH.icon(color=secondary))
        self._refresh_btn.setIcon(icons.SYNC.icon(color=secondary))
        self._quick_btn.setIcon(
            icons.VIEW.icon(
                color=self._colors["accent"] if self._quick_preview_on else secondary
            )
        )
        # 主图标与刷新钮同口径显式带色：icon() 无 color 时按界面控件
        # isDarkTheme() 翻转，深色模式下翻转未命中 → 图标仍是黑色
        self._folder_btn.set_icon(icons.FOLDER.icon(color=secondary))
        self._folder_btn.set_icon_color(secondary)
        self._folder_btn.set_hover_color(
            QColor(255, 255, 255, 26) if is_dark else QColor(0, 0, 0, 18)
        )

        self._scroll_area.setStyleSheet("#file-tree-scroll { background: transparent; border: none;}")
        self._scroll_area.viewport().setStyleSheet("background: transparent; border: none;")

        self._tree_view.setFont(QFont(font_family, font_size))

        # 占位页主题色
        self._placeholder.setStyleSheet(placeholder_style)
        self._ph_page.setStyleSheet("background: transparent;")
        # 独立卡片的主题可能和宿主默认主题不同，空目录操作跟随当前文件树。
        create_style = (
            f"QAbstractButton {{ color: {tc_hex}; background: transparent; border: 1px solid transparent;"
            f" border-radius: 6px; padding: 5px 13px; font-size: {font_size}px; }}"
            f"QAbstractButton:hover {{ background: {hover_bg}; }}"
            f"QAbstractButton:pressed {{ background: {accent_tint}; }}"
            f"QAbstractButton:focus {{ border-color: {accent.name()}; }}"
        )
        self._setup_workspace.setStyleSheet(
            create_style + f"QAbstractButton {{ color: {tc_hex}; background: {accent_tint}; padding: 7px 15px; }}"
            f"QAbstractButton:hover {{ border-color: {accent.name()}; }}"
        )
        self._setup_workspace.setIcon(icons.FOLDER.icon(color=self._colors["text"]))
        for button, icon in ((self._new_file, icons.DOCUMENT), (self._new_folder, icons.FOLDER_ADD)):
            button.setStyleSheet(create_style)
            button.setIcon(icon.icon(color=self._colors["text"]))
        self._stack.setStyleSheet("background: transparent;")
        self._split.setStyleSheet(split_style)
        # handle 样式下沉到 handle 自身（与主程序同口径，避免 splitter 子树 repolish）
        for idx in range(self._split.count() + 1):
            handle = self._split.handle(idx)
            if handle is None:
                continue
            handle.setAttribute(Qt.WA_StyledBackground, True)
            handle.setStyleSheet(quick_handle_qss)

        # 通知 delegate 更新主题色
        self._rename_delegate.set_colors(self._colors)
        self._sticky.apply_colors(self._colors)
        if self._preview_page is not None:
            self._preview_page.set_colors(
                self._colors,
                font_family=font_family,
                font_size=font_size,
                scrollbar_qss=scrollbar_style,
            )
        self._quick_panel.set_colors(
            self._colors,
            font_family=font_family,
            font_size=font_size,
            scrollbar_qss=scrollbar_style,
        )

        if self._global_preview is not None:
            self._global_preview.set_colors(self._colors, scrollbar_style)

    # ── 异步加载 ──

    def _async_load_tree(self, target_dir: Optional[str] = None):
        scan_dir = target_dir or self._project_root
        if not scan_dir or not os.path.isdir(scan_dir):
            if not target_dir or _same_path(scan_dir, self._project_root):
                self._show_missing_workspace()
            return

        if _same_path(scan_dir, self._project_root):
            self._set_root_actions(True)
            self._request_scan(scan_dir, self._on_root_scan_done, urgent=True)
        else:
            self._request_scan(scan_dir, lambda entries, _d=scan_dir: self._on_child_scan_done(entries, _d))

    def _reset_scan_queue(self):
        self._scan_queue.clear()
        self._scan_queued.clear()
        self._source_model.clear_all_loading()
        self._source_model.clear_failed()  # 重扫重置熔断（点刷新可恢复失败目录）
        self._scan_gen += 1

    def _request_scan(self, scan_dir: str, on_done, *, urgent: bool = False) -> bool:
        """请求扫描（串行队列 + 幂等去重），返回是否新入队

        ★ 为什么不“杀掉上一个扫描再起新的”（旧实现）：``QThread.quit()`` 只停
          事件循环，**打断不了工作线程里正在执行的 ``os.scandir``**，``wait(3000)``
          会把主线程真阻塞住。用户连续展开 N 个目录 = N 次阻塞；更糟的是被杀
          目录的 loading 标记被清后回到「已展开且 canFetchMore」状态，Qt 下一轮
          布局再次请求它 —— 与扫描请求互相踩踏形成自激循环。实测 6 个目录触发
          223 次扫描、主线程累计阻塞 25s（卡死）。
        ★ 现改为串行队列：任何时刻只一个扫描在执行，其余排队等待；入队即占位
          loading，Qt 既不会重复请求，也不会有目录永远卡在空态。

        Args:
            urgent: 根目录扫描（树换血）—— 丢弃排队中的子目录扫描、世代 +1 让
                在途扫描的回调作废；但**不杀线程**（结果被丢弃即可）。
        """
        key = os.path.normcase(os.path.normpath(scan_dir))
        if urgent:
            self._reset_scan_queue()
        elif key in self._scan_queued:
            return False  # 已排队 / 在途：幂等，不重复排
        self._scan_queued.add(key)
        self._source_model.mark_loading(scan_dir)  # 入队即占位，覆盖整个生命周期
        item = (scan_dir, key, on_done)
        if urgent:
            self._scan_queue.appendleft(item)
        else:
            self._scan_queue.append(item)
        self._pump_scan_queue()
        return True

    def _pump_scan_queue(self) -> None:
        """推进扫描队列：空闲则取队首开扫（任何时刻至多一个扫描在跑）

        ★ 信号连接纪律（此前卡死根因，勿改回 lambda）：必须连接 **bound
          method**，PyQt 按 receiver 的线程亲和决定执行线程 ——
          - ``started → scanner.scan``：receiver=scanner（worker 亲和）→ 扫描
            真正落在 worker 线程；连 lambda 时会被 queued 回主线程，扫描全程
            卡 UI。
          - ``scanner.finished/error → card 槽``：receiver=card（主线程亲和）→
            结果排队回主线程处理，model 操作不越线程。
        ★ 生命周期：结果槽里 ``quit()`` 收线程 → ``_on_thread_finished``
          （线程真 finished 后）才置 None。直接置 None 会 GC 掉仍在运行的
          QThread，Qt5 ``~QThread`` 直接 qFatal（0xC0000409 整窗死）。
        """
        if self._worker_thread is not None or not self._scan_queue:
            return
        scan_dir, key, on_done = self._scan_queue.popleft()
        gen = self._scan_gen
        self._current_scan_target = scan_dir
        self._current_dispatch = (gen, key, scan_dir, on_done)

        self._worker_thread = QThread()
        self._scanner = _TreeScanner(scan_dir)
        self._scanner.moveToThread(self._worker_thread)

        thread = self._worker_thread
        if hasattr(thread, "destroyed"):
            key_id = id(thread)
            _SCAN_JOBS[key_id] = (thread, self._scanner)
            thread.destroyed.connect(lambda: _SCAN_JOBS.pop(key_id, None))
            self.destroyed.connect(thread.quit)
            thread.finished.connect(self._scanner.deleteLater)
        self._worker_thread.started.connect(self._scanner.scan)
        self._scanner.finished.connect(self._on_scan_finished)
        self._scanner.error.connect(self._on_scan_error)
        self._worker_thread.finished.connect(self._worker_thread.deleteLater)
        self._worker_thread.finished.connect(self._on_thread_finished)

        self._worker_thread.start()

    def _on_scan_finished(self, entries: List[_DirEntry]):
        """扫描成功（主线程槽，scanner.finished queued 回）：落地结果 + 收线程"""
        gen, key, scan_dir, on_done = self._current_dispatch
        # 旧任务退出时，同路径可能已由新一代请求占位。
        if gen == self._scan_gen or not any(item[1] == key for item in self._scan_queue):
            self._scan_queued.discard(key)
        if gen == self._scan_gen:
            self._source_model.clear_loading(scan_dir)
            on_done(entries)
            # 落地后仍未加载（节点丢失 / 目录不可读）→ 熔断，避免反反复复重扫
            if not _same_path(scan_dir, self._project_root):
                node = self._source_model.find_node(scan_dir)
                if node is not None and node.is_dir and not node.loaded:
                    self._source_model.mark_failed(scan_dir)
        if self._worker_thread is not None:
            self._worker_thread.quit()  # 异步退出 → finished → _on_thread_finished 收尾

    def _on_scan_error(self, error_msg: str):
        """扫描失败（主线程槽）：熔断 + 收线程（旧世代丢弃）"""
        gen, key, scan_dir, _on_done = self._current_dispatch
        if gen == self._scan_gen or not any(item[1] == key for item in self._scan_queue):
            self._scan_queued.discard(key)
        if gen == self._scan_gen:
            self._source_model.clear_loading(scan_dir)
            self._source_model.mark_failed(scan_dir)  # 熔断：不再自动重试
            logger.error(f"[FileTree] 扫描失败: {error_msg}")
            if _same_path(scan_dir, self._project_root):
                if os.path.isdir(scan_dir):
                    self._show_error("无法读取工作区，请检查文件夹访问权限后刷新")
                else:
                    self._show_missing_workspace()
        if self._worker_thread is not None:
            self._worker_thread.quit()

    def _on_thread_finished(self):
        """worker 线程真 finished 后的收尾（主线程槽）：此刻置 None 才不会
        GC 到仍在运行的 QThread（qFatal 0xC0000409 卡死根因），随后推进队列
        与展开恢复队列。"""
        self._worker_thread = None
        self._scanner = None
        self._pump_scan_queue()
        self._process_expand_queue()  # 队列推进：下一个目录入队 / 收尾
        if self._search_dirs:
            self._expand_timer.start(0)

    def _cleanup_worker(self):
        """停止扫描并清空队列（仅供销毁 / 关闭路径）"""
        self._reset_scan_queue()
        self._cancel_search_expansion()
        self._search_timer.stop()
        self._invalidate_name_index()
        self._pending_expand.clear()
        if self._worker_thread is not None:
            # 换代后旧结果不会写入模型。保留线程引用到 finished，不在 GUI 线程等待磁盘。
            try:
                self._worker_thread.quit()
            except RuntimeError:
                pass

    def _on_root_scan_done(self, entries: List[_DirEntry]):
        """项目根扫描完成：落地条目 + 重挂根目录监听"""
        scan_dir = self._project_root
        self._apply_root_entries(scan_dir, entries)
        if self._search_pattern:
            self._on_search_text_changed(self._search_pattern)
        if self._project_root and os.path.isdir(self._project_root):
            self._watcher.add_path(self._project_root)

    def _on_child_scan_done(self, entries: List[_DirEntry], dir_path: str):
        """指定子目录扫描完成（``_async_load_tree(target)`` 路径）"""
        self._source_model.populate_children(dir_path, entries)

    def _apply_root_entries(self, scan_dir: str, entries: List[_DirEntry]) -> None:
        """项目根扫描结果落地：同根走增量，异根才整体重建

        ★ 旧实现无条件 ``set_project``（``beginResetModel``）。切工作台页签、
        切对话标签、点刷新、项目上下文同步都经此重扫根目录，QTreeView 随之
        丢弃全部展开 / 选中 / 滚动状态 —— 用户展开的层级被「刷没」。同一项目根
        下目录内容只增删少量条目，``refresh_root`` 已实现增量同步（不 reset、
        未变节点保持原引用），状态天然保留。
        ★ 异根（真换项目）：reset 不可免，走视图状态缓存 —— 离开旧根先存，
        回到该根时还原，故 A→B→A 来回切不丢用户展开的层级。
        ★ 换根不再无条件退出预览：判断依据是「当前预览的文件属不属于**旧根**」。
        属于旧根才是真的串台（切到别的项目仍停在旧项目的文件上），必须退出；
        不属于旧根意味着这份预览来自外部投递（工具卡点路径 → preview_path，
        文件可能在新根内或项目外），退出等于把刚渲染的内容抢回树页 ——
        「首击只开文件树、再点一次才预览」正是这条路径（根扫描落地比投递晚一拍）。
        ★ 初装（model_root 为空）没有旧根，天然落入「不属于旧根」分支，不必再
        单独判 ``is_initial_load``。
        """
        self._set_root_actions(True)
        model_root = self._source_model.project_root()
        if _same_path(scan_dir, model_root):
            self._source_model.refresh_root(entries)
            if self._stack.currentIndex() == _PAGE_PREVIEW:
                self._flush_pending_reveal()
                return  # 同根刷新不抢页面（预览中保留当前阅读内容）
        else:
            self._stash_view_state(model_root)  # 必须先存：reset 后旧状态已不可取
            self._live_expanded.clear()
            self._source_model.set_project(scan_dir, entries)
            # 换根：旧根的快捷预览内容不再属于当前上下文（同根刷新保留）
            self._quick_timer.stop()
            self._quick_panel.clear()
            cached = self._view_state_cache.get(os.path.normcase(os.path.normpath(scan_dir)))
            self._restore_view_state(cached or {})  # 无缓存也要取消旧项目待恢复的目录与滚动
            # 仅当正在预览的文件属于旧根时才退出预览（真串台）；外部投递的内容保留。
            # 旧根为空（初装）→ 无「旧预览」可言，同样保留。
            keep_preview = False
            if self._stack.currentIndex() == _PAGE_PREVIEW:
                previewed = self._preview_page.current_path() if self._preview_page is not None else ""
                keep_preview = _path_within(previewed, scan_dir) or not _path_within(previewed, model_root)
            if keep_preview:
                self._flush_pending_reveal()
                return
        self._stack.setCurrentIndex(0 if entries else 1)
        if not entries:
            self._show_placeholder("项目目录为空", allow_create=True)
        self._flush_pending_reveal()

    def _set_root_actions(self, enabled: bool) -> None:
        for button in (self._create_btn, self._search_btn, self._quick_btn, self._folder_btn):
            button.setEnabled(enabled)

    def _show_missing_workspace(self) -> None:
        self._reset_scan_queue()
        self._set_root_actions(False)
        self._search_edit.clear()
        self._set_search_visible(False)
        self._quick_btn.setChecked(False)
        self._watcher.clear()
        if self._source_model.project_root():
            self._source_model.set_project("", [])
        message = "工作区文件夹不可用" if self._project_root else "还没有为项目选择文件夹"
        self._show_placeholder(message, setup=True)
        if self._stack.currentIndex() != _PAGE_PREVIEW:
            self._stack.setCurrentIndex(_PAGE_PLACEHOLDER)

    def _open_workspace_dialog(self) -> None:
        # 工作台跨会话复用。点击时重新获取当前窗口能力，不能缓存旧窗口的闭包。
        try:
            ctx = self._host_context_provider() if self._host_context_provider else {}
            pool = ctx.get("capabilities") if isinstance(ctx, dict) else None
            if pool is not None and "project.workspace_dialog" in pool:
                if pool["project.workspace_dialog"](self._workspace.project):
                    self.refresh_data()
                    return
        except (KeyError, PermissionError, RuntimeError) as exc:
            logger.warning(f"[FileTree] 打开工作区设置失败: {exc}")
        self._notify("请切回项目对话，再设置工作区。", title="工作区设置不可用")

    def _show_placeholder(self, message: str, *, allow_create: bool = False, setup: bool = False) -> None:
        editable = bool(
            self._workspace.project
            and self._host_context_provider
            and self._context.get("can_edit_workspace")
            and not self._context.get("is_temp_scope")
        )
        if setup and not editable:
            if self._context.get("is_temp_scope") or not self._workspace.project:
                message = "请先切换到项目对话，再设置工作区"
            else:
                message += "\n请在项目菜单中选择「编辑项目」"
        self._placeholder.setText(message)
        self._setup_workspace.setVisible(editable and (setup or allow_create))
        self._new_file.setVisible(allow_create and bool(self._project_root))
        self._new_folder.setVisible(allow_create and bool(self._project_root))

    def _flush_pending_reveal(self) -> None:
        """根条目落地后补一次树内定位（外部投递预览早于根扫描的场景）

        首次打开工作台点开文件时页刚构建、根扫描尚未落地，``_reveal_in_tree``
        找不到节点只能跳过；不补这一步，用户点返回箭头回来会看到「树里没有
        任何选中」，不知道刚才看的是哪个文件。
        """
        self._advance_pending_reveal()

    def _show_error(self, message: str):
        if self._stack.currentIndex() == _PAGE_PREVIEW:
            return  # 预览态不抢页面
        self._show_placeholder(message)
        self._stack.setCurrentIndex(1)

    # ── 懒加载（展开触发扫描） ──

    def _on_lazy_scan(self, dir_path: str):
        """Model 请求扫描某目录的子节点（走串行队列，幂等去重）"""
        self._request_scan(dir_path, lambda entries, _d=dir_path: self._on_lazy_scan_done(entries, _d))

    def _on_lazy_scan_done(self, entries: List[_DirEntry], dir_path: str):
        t0 = time.perf_counter()
        self._source_model.populate_children(dir_path, entries)
        if dir_path in self._live_expanded:
            self._watcher.schedule_path(dir_path)
        dt = (time.perf_counter() - t0) * 1000
        if dt > 50:
            logger.warning(f"[FileTree] 子目录落地慢: {dir_path} populate+watch {dt:.0f}ms ({len(entries)} 条)")
        # 外部投递的深层文件定位：每落一层就往前推一步（未投递时为零操作）
        if self._pending_reveal_path:
            self._advance_pending_reveal()
        self._process_expand_queue()  # 恢复队列：本层加载完成，展开下一层

    # ── 展开/折叠 ──

    def _on_proxy_expanded(self, proxy_idx: QModelIndex):
        src_idx = self._proxy_model.mapToSource(proxy_idx)
        if not src_idx.isValid():
            return
        dir_path = src_idx.data(FileTreeModel.COL_PATH)
        if not dir_path:
            return
        # fetchMore 已在 Qt 层自动触发扫描，这里只管理文件监听与展开态落盘
        if not self._source_model.node_is_loading(dir_path) and not self._source_model.node_is_loaded(src_idx):
            logger.debug(f"[FileTree] 展开未加载目录(应由 fetchMore 触发): {dir_path}")
        # 合并批量展开，由后台线程注册系统目录事件。
        self._watcher.schedule_path(dir_path)
        self._live_expanded.add(dir_path)

    def _on_proxy_collapsed(self, proxy_idx: QModelIndex):
        src_idx = self._proxy_model.mapToSource(proxy_idx)
        if not src_idx.isValid():
            return
        dir_path = src_idx.data(FileTreeModel.COL_PATH)
        if dir_path:
            self._watcher.remove_path(dir_path)
            self._live_expanded.discard(dir_path)

    # ── Enter 展开 ──

    def _on_enter_expand(self, dir_path: str):
        node = self._source_model.find_node(dir_path)
        if not node:
            return
        src_idx = self._source_model._index_for_node(node)
        if not src_idx.isValid():
            return
        proxy_idx = self._proxy_model.mapFromSource(src_idx)
        if proxy_idx.isValid():
            if self._tree_view.isExpanded(proxy_idx):
                self._tree_view.collapse(proxy_idx)
            else:
                self._tree_view.expand(proxy_idx)

    # ── 目录变更监听 ──

    def _on_dir_changed_externally(self, dir_path: str):
        logger.debug(f"[FileTree] 外部变更: {dir_path}")
        self._invalidate_name_index()
        # 根目录自身在 model 中无节点（_root_entries 只含根下条目），需单独处理
        is_root = os.path.normpath(dir_path) == os.path.normpath(self._project_root)
        if not is_root:
            node = self._source_model.find_node(dir_path)
            if node is None or not node.loaded:
                return
        # 异步重新扫描（走串行队列）
        self._request_scan(dir_path, lambda entries, _d=dir_path: self._on_watcher_reload(entries, _d))

    def _on_watcher_reload(self, entries: List[_DirEntry], dir_path: str):
        if _same_path(dir_path, self._project_root):
            self._source_model.refresh_root(entries)
            if self._stack.currentIndex() == _PAGE_PREVIEW:
                return  # 预览态不抢页面
            if entries:
                self._stack.setCurrentIndex(0)
            else:
                self._show_placeholder("项目目录为空", allow_create=True)
                self._stack.setCurrentIndex(1)
        else:
            self._source_model.refresh_children(dir_path, entries)
        if self._search_pattern:
            self._on_search_text_changed(self._search_pattern)
        # 磁盘变更后，当前预览的正是该目录下的文件则重读，保持内容与磁盘一致
        self._refresh_quick_preview_for_dir(dir_path)

    # ── 剪贴板操作 ──

    def copy_to_clipboard(self):
        """Ctrl+C — 复制到内部剪贴板"""
        paths = self._snapshot_selected_paths()
        if not paths:
            return
        self._clipboard = [(p, False) for p in paths]
        logger.debug(f"[FileTree] 复制 {len(paths)} 项到剪贴板")

    def cut_to_clipboard(self):
        """Ctrl+X — 剪切到内部剪贴板"""
        paths = self._snapshot_selected_paths()
        if not paths:
            return
        # 排除项目根目录
        root = os.path.normpath(self._project_root)
        valid = [p for p in paths if os.path.normpath(p) != root]
        if not valid:
            return
        self._clipboard = [(p, True) for p in valid]
        logger.debug(f"[FileTree] 剪切 {len(valid)} 项到剪贴板")

    def paste_from_clipboard(self):
        """Ctrl+V — 粘贴剪贴板内容"""
        selection_model = self._tree_view.selectionModel()
        if not self._clipboard or selection_model is None:
            return

        # 只取第一个选区的首行，避免全选大目录时构造所有行的索引。
        selection = selection_model.selection()
        dest = self._project_root
        if selection:
            first = selection[0].topLeft()
            path = first.data(FileTreeModel.COL_PATH)
            dest = path if first.data(FileTreeModel.COL_IS_DIR) else os.path.dirname(path)
        if dest and os.path.isdir(dest):
            clipboard = self._clipboard
            moved = self._transfer_entries(clipboard, dest, drop=False)
            if moved and self._clipboard is clipboard:
                self._clipboard = [(p, cut) for p, cut in clipboard if not cut or p not in moved]

    def _transfer_entries(self, entries: Iterable[tuple[str, bool]], dest: str, *, drop: bool) -> set[str]:
        """粘贴与拖放共用磁盘操作。整批完成后只刷新一次，剪切失败的项可重试。"""
        moved: set[str] = set()
        replaced: set[str] = set()
        changed = False
        for src, move in entries:
            if not os.path.exists(src):
                logger.warning(f"[FileTree] 源文件不存在: {src}")
                continue
            name = os.path.basename(os.path.normpath(src))
            dst = os.path.join(dest, name)
            if move and _same_path(src, dst):
                continue
            try:
                directory = os.path.isdir(src)
                if directory and _path_within(os.path.realpath(dest), os.path.realpath(src)):
                    raise ValueError("不能将文件夹复制或移动到自身或子文件夹。")
                if move:
                    if os.path.lexists(dst):
                        if drop:
                            logger.warning(f"[FileTree] 目标已存在，跳过: {dst}")
                            continue
                        if _path_within(os.path.realpath(src), os.path.realpath(dst)):
                            raise ValueError("目标已包含源文件，无法覆盖。")
                        source, target = os.lstat(src), os.lstat(dst)
                        reply = _styled_message_box(
                            self._colors,
                            QMessageBox.Warning,
                            "确认覆盖",
                            f"「{name}」已存在，确定覆盖？",
                            parent_widget=self.window(),
                        )
                        if reply != QMessageBox.Yes:
                            continue
                        _move_over_existing(src, dst, source, target)
                        replaced.add(dst)
                    else:
                        shutil.move(src, dst)
                    moved.add(src)
                else:
                    if os.path.lexists(dst):
                        base, ext = os.path.splitext(name)
                        counter = 1
                        while os.path.lexists(dst):
                            dst = os.path.join(dest, f"{base} ({counter}){ext}")
                            counter += 1
                    (shutil.copytree if directory else shutil.copy2)(src, dst)
                changed = True
                logger.info(f"[FileTree] {'移动' if move else '复制'}: {src} → {dst}")
            except _TransferChanged as exc:
                self._notify(str(exc), title="已停止粘贴")
                replaced.add(dst)
                break
            except Exception as e:
                logger.error(f"[FileTree] 操作失败 {src}: {e}")
                if not drop:
                    _styled_message_box(
                        self._colors,
                        QMessageBox.Critical,
                        "操作失败",
                        f"无法粘贴「{name}」:\n{e}",
                        QMessageBox.Ok,
                        QMessageBox.Ok,
                        parent_widget=self.window(),
                    )
        if moved:
            self._source_model.remove_nodes(moved)
        for path in replaced:
            self._reload_replaced_directory(path)
        if changed or replaced:
            self._refresh_dir_in_model(dest)
        return moved

    def _reload_replaced_directory(self, path: str) -> None:
        """父目录增量同步会复用同名目录。旧子树和进行中的旧扫描都不能沿用。"""
        node = self._source_model.find_node(path)
        if not node or not node.is_dir:
            return
        if self._worker_thread is not None and self._current_dispatch:
            generation, key, current, _ = self._current_dispatch
            if generation == self._scan_gen and _path_within(current, path):
                self._scan_gen += 1
                self._scan_queued.discard(key)
                self._source_model.clear_loading(current)
        directory = os.path.isdir(path)
        for watched in tuple(self._live_expanded):
            if _path_within(watched, path):
                self._watcher.remove_path(watched)
                if directory and _same_path(watched, path):
                    self._watcher.schedule_path(watched)
                else:
                    self._live_expanded.discard(watched)
        if directory and (node.loaded or path in self._live_expanded):
            self._source_model.populate_children(path, scan_directory(path))

    # ── 删除 ──

    def _on_delete_requested(self, paths: List[str]):
        deletable = [p for p in paths if os.path.normpath(p) != os.path.normpath(self._project_root)]
        if not deletable:
            _styled_message_box(
                self._colors,
                QMessageBox.Information,
                "提示",
                "不能删除项目根目录",
                QMessageBox.Ok,
                QMessageBox.Ok,
                parent_widget=self.window(),
            )
            return

        if len(deletable) == 1:
            msg = f"确定要永久删除「{os.path.basename(deletable[0])}」？\n\n路径: {deletable[0]}\n\n⚠️ 此操作不可撤销！"
        else:
            names = "\n".join(f"• {os.path.basename(p)}" for p in deletable)
            msg = f"确定要永久删除以下 {len(deletable)} 个项目？\n\n{names}\n\n⚠️ 此操作不可撤销！"

        reply = _styled_message_box(
            self._colors,
            QMessageBox.Warning,
            "确认永久删除",
            msg,
            parent_widget=self.window(),
        )
        if reply != QMessageBox.Yes:
            return

        deleted = []
        for path in deletable:
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                deleted.append(path)
                logger.info(f"[FileTree] 已删除: {path}")
            except Exception as e:
                logger.error(f"[FileTree] 删除失败: {path}: {e}")
                _styled_message_box(
                    self._colors,
                    QMessageBox.Critical,
                    "删除失败",
                    f"无法删除「{os.path.basename(path)}」:\n{e}",
                    QMessageBox.Ok,
                    QMessageBox.Ok,
                    parent_widget=self.window(),
                )

        if deleted:
            self._source_model.remove_nodes(deleted)
            self._invalidate_name_index()
            if self._search_pattern:
                self._on_search_text_changed(self._search_pattern)

    # ── 拖拽移动/复制 ──

    def _on_move_requested(self, source_paths: List[str], dest_dir: str):
        self._confirm_drop(source_paths, dest_dir, move=True)

    def _on_copy_drop_requested(self, source_paths: List[str], dest_dir: str):
        self._confirm_drop(source_paths, dest_dir, move=False)

    def _confirm_drop(self, source_paths: List[str], dest_dir: str, *, move: bool):
        action = "移动" if move else "复制"
        names = "\n".join(os.path.basename(p) for p in source_paths)
        target_name = os.path.basename(dest_dir) or dest_dir
        reply = _styled_message_box(
            self._colors,
            QMessageBox.Question,
            f"确认{action}",
            f"确定要将以下项目{action}到「{target_name}」？\n\n{names}",
            parent_widget=self.window(),
        )
        if reply == QMessageBox.Yes:
            self._transfer_entries(((p, move) for p in source_paths), dest_dir, drop=True)

    # ── 重命名 ──

    def _on_rename_file(self, old_path: str, new_name: str):
        if not os.path.exists(old_path):
            logger.warning(f"[FileTree] 重命名失败，路径不存在: {old_path}")
            return

        new_path = os.path.join(os.path.dirname(old_path), new_name)
        if os.path.exists(new_path):
            _styled_message_box(
                self._colors,
                QMessageBox.Warning,
                "重命名失败",
                f"「{new_name}」已存在",
                QMessageBox.Ok,
                QMessageBox.Ok,
                parent_widget=self.window(),
            )
            return

        try:
            os.rename(old_path, new_path)
            result = self._source_model.rename_node(old_path, new_name)
            if result:
                logger.info(f"[FileTree] 重命名: {old_path} → {result}")
        except Exception as e:
            logger.error(f"[FileTree] 重命名失败: {e}")
            _styled_message_box(
                self._colors,
                QMessageBox.Critical,
                "重命名失败",
                str(e),
                QMessageBox.Ok,
                QMessageBox.Ok,
                parent_widget=self.window(),
            )

    # ── 新建文件/文件夹 ──

    def _show_create_menu(self):
        root = self._project_root
        if not root:
            return
        menu = QMenu(self._create_btn)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        self._style_menu(menu)
        color = self._colors["text"]
        for icon, label, create in (
            (icons.DOCUMENT, "新建文件…", self._create_new_file),
            (icons.FOLDER_ADD, "新建文件夹…", self._create_new_dir),
        ):
            action = menu.addAction(_menu_icon(icon, color), label)
            action.triggered.connect(lambda _, create=create: create(root))
        menu.adjustSize()
        self._round_menu(menu)
        menu.popup(self._create_btn.mapToGlobal(QPoint(0, self._create_btn.height() + 4)))

    def _create_new_file(self, parent_path: str):
        self._create_entry(parent_path, directory=False)

    def _create_new_dir(self, parent_path: str):
        self._create_entry(parent_path, directory=True)

    def _create_entry(self, parent_path: str, *, directory: bool):
        from .scanner import _should_show

        kind = "文件夹" if directory else "文件"

        def create(name: str) -> str:
            # 直接尝试独占创建，避免预检与实际写入之间的重名竞争。
            if not name:
                return f"请输入{kind}名。"
            if name in {".", ".."} or "/" in name or "\\" in name or Path(name).drive:
                return f"请输入单个{kind}名，不要包含路径。"
            path = Path(parent_path) / name
            try:
                if directory:
                    path.mkdir()
                else:
                    path.touch(exist_ok=False)
            except FileExistsError:
                return f"「{name}」已存在，请换个名字。"
            except PermissionError:
                return "没有权限写入这个文件夹，请选择其他位置。"
            except (OSError, ValueError) as exc:
                return f"创建「{name}」失败。{exc}"
            return ""

        name, ok = _styled_input_dialog(
            self._colors,
            f"新建{kind}",
            hint=f"请输入{kind}名，不要包含路径分隔符",
            placeholder=f"请输入{kind}名",
            confirm_text="新建",
            parent_widget=self.window(),
            on_confirm=create,
        )
        if not ok:
            return
        name = name.strip()
        path = Path(parent_path) / name
        self._refresh_dir_in_model(parent_path)
        if not _should_show(name, directory):
            self._notify(f"已创建「{name}」。文件树默认隐藏此项。", kind="info", title="文件树")
        elif self._search_pattern and not NameQuery(self._project_root, self._search_pattern).matches(
            name.lower(), str(path)
        ):
            self._notify(f"已创建「{name}」。按 Esc 退出筛选后查看。", kind="info", title="文件树")
        else:
            # 右键在尚未展开的目录中新建时，沿用预览定位的逐层加载逻辑。
            self._pending_reveal_path = str(path)
            self._pending_reveal_scanned.clear()
            self._advance_pending_reveal()

    def _refresh_dir_in_model(self, dir_path: str):
        """刷新模型中的单个目录（同步重扫）"""
        try:
            entries = _read_directory(dir_path)
            if not entries and not os.path.isdir(dir_path):
                return
            self._invalidate_name_index()
            self._on_watcher_reload(entries, dir_path)
        except Exception as e:
            logger.error(f"[FileTree] 刷新目录失败: {e}")

    # ── 菜单样式 ──

    def _style_menu(self, menu: QMenu) -> None:
        """右键 / 打开方式菜单统一主题样式

        ★ 原生 QMenu 默认度量很难看：图标按 style 的 PM_SmallIconSize 放大到 20-32px、
        行高跟字体一起膨胀、圆角吃不到窗口层。这里把字号收敛到 12-14px、图标固定
        16px、item 加圆角悬浮块，并开透明窗口让 10px 圆角真生效。
        """
        ff = self._colors.get("font_family", "Microsoft YaHei")
        fs = self._colors.get("font_size", 14)
        bg = self._colors.get("card_bg", QColor(33, 33, 38))
        tc = self._colors.get("text", QColor(255, 255, 255))
        border = self._colors.get("border", QColor(255, 255, 255, 30))
        is_dark = self._colors.get("is_dark", True)
        # 菜单比卡片亮/暗一档，才能从内容区“浮”出来；悬浮块用中性色不抢强调色
        menu_bg = bg.lighter(118) if is_dark else bg.darker(103)
        hover_bg = bg.lighter(150) if is_dark else bg.darker(112)
        disabled = tc.darker(190) if is_dark else tc.lighter(190)
        sep = f"rgba({border.red()},{border.green()},{border.blue()},{110 if is_dark else 90})"
        menu_fs = max(12, min(14, fs - 4))

        # ★ QWidget.setStyle 不接管所有权：必须把 style 挂到菜单上，
        # 否则 Python GC 后菜单持有已析构的 style 指针（悬空 → 绘制时崩）
        icon_style = _MenuIconStyle(16)
        icon_style.setParent(menu)
        menu.setStyle(icon_style)
        menu.setAttribute(Qt.WA_TranslucentBackground, True)
        # mac 上 popup 窗口透明未生效时，NSWindow 会拿默认底色（浅色外观=白）
        # 从 QSS 圆角外的四角露出来；禁掉系统背景填充才不漏
        menu.setAttribute(Qt.WA_NoSystemBackground, True)
        # 系统方角阴影会在透明圆角外画一圈黑灰边，直接关掉
        menu.setWindowFlag(Qt.NoDropShadowWindowHint, True)
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: {menu_bg.name()};
                border: 1px solid {sep};
                border-radius: 12px;
                padding: 6px;
            }}
            QMenu::item {{
                padding: 7px 26px 7px 10px;
                margin: 1px 3px;
                border-radius: 8px;
                color: {tc.name()};
                font-family: '{ff}';
                font-size: {menu_fs}px;
            }}
            QMenu::item:selected {{
                background-color: {hover_bg.name()};
                color: {tc.name()};
            }}
            QMenu::item:disabled {{
                color: {disabled.name()};
            }}
            QMenu::separator {{
                height: 1px;
                background-color: {sep};
                margin: 4px 10px;
            }}
        """)
        # mac：默认窗底色会从 QSS 圆角外四角露出（白角），设 clearColor 消除。
        # 不能在这里直接调：winId() 提前强创原生窗口会绕开 Qt popup 管理，
        # 菜单关闭后 grab 残留导致全界面僵死；挂 filter 等菜单 Show 时再设
        if sys.platform == "darwin":
            menu.installEventFilter(self)

    # ── 右键菜单 ──

    def _on_sticky_context_menu(self, proxy_idx: QModelIndex, global_pos):
        """吸顶条右键 → 复用树的右键菜单（映射 proxy → source 后走同一链路）"""
        src_idx = self._proxy_model.mapToSource(proxy_idx)
        self._on_context_menu(src_idx, global_pos)

    def _on_context_menu(self, src_idx: QModelIndex, global_pos):
        menu = QMenu(self)
        self._style_menu(menu)
        tc = self._colors.get("text", QColor(255, 255, 255))

        # 获取右键目标路径
        if src_idx.isValid():
            item_path = src_idx.data(FileTreeModel.COL_PATH)
            item_name = src_idx.data(Qt.DisplayRole)
            is_dir = src_idx.data(FileTreeModel.COL_IS_DIR)
            parent_path = os.path.dirname(item_path) if not is_dir else item_path
        else:
            # 点击空白 → 在根目录操作
            item_path = self._project_root
            item_name = ""
            is_dir = True
            parent_path = self._project_root

        # 菜单图标按主题文字色着色（裸 icon() 是固定黑白版，暗底/亮底会看不清）
        icon_color = tc

        def _act(icon: ThemeIcon, text: str):
            action = menu.addAction(_menu_icon(icon, icon_color), text)
            return action

        if self._search_pattern and item_name:
            locate = _act(icons.SEARCH, "在文件树中定位")
            if locate:
                locate.triggered.connect(lambda: self._locate_search_result(item_path))

        # 系统操作置顶：打开类动作是右键最高频入口，不再埋到菜单底部
        if item_path:
            if not is_dir:
                if item_path.lower().endswith((".htm", ".html", ".xhtml")):
                    _act(icons.VIEW, "在浏览器中打开").triggered.connect(
                        lambda: self._open_web_page(item_path)
                    )
                _act(icons.APPLICATION, "用默认程序打开").triggered.connect(
                    lambda: self._open_file(item_path)
                )
            _act(
                icons.FOLDER,
                f"在{_FILE_MANAGER}中打开" if is_dir else "打开所在文件夹",
            ).triggered.connect(lambda: self._open_in_explorer(item_path))
            # 可预览文件：预览 / 全局面板 / 引用三件套（图片同样适用）
            # ★ QAction.triggered 会带一个 checked(bool)：lambda 必须先用 *_) 吃掉它，
            #   否则默认参数 p 会被覆盖成 False，动作静默失灵（踩过）
            if not is_dir and detect_kind(item_path):
                _act(icons.VIEW, "预览").triggered.connect(
                    lambda *_, p=item_path: self._open_preview(p)
                )
                _act(icons.FULL_SCREEN, "全局预览").triggered.connect(
                    lambda *_, p=item_path: self._open_global_preview(p)
                )
                _act(icons.SHARE, "引用到输入框").triggered.connect(
                    lambda *_, p=item_path: self._quote_file(p)
                )
            menu.addSeparator()

        # 信息类
        if item_path:
            _act(icons.LINK, "复制路径").triggered.connect(lambda: self._copy_to_clipboard(item_path))

        if item_name:
            _act(icons.LABEL, "复制文件名").triggered.connect(lambda: self._copy_to_clipboard(item_name))

        if item_path:
            menu.addSeparator()

        # 剪贴板操作
        has_selection = self._tree_view.selectionModel().hasSelection()
        action_cut = _act(icons.CUT, "剪切")
        action_cut.setEnabled(has_selection)
        action_cut.triggered.connect(self.cut_to_clipboard)

        action_copy = _act(icons.COPY, "复制")
        action_copy.setEnabled(has_selection)
        action_copy.triggered.connect(self.copy_to_clipboard)

        # 粘贴：剪贴板空时不显示（禁用态只添噪音，用户无内容可贴时也不需要入口）
        if self._clipboard:
            _act(icons.PASTE, "粘贴").triggered.connect(self.paste_from_clipboard)

        menu.addSeparator()

        # 编辑操作
        if item_path:
            _act(icons.EDIT, "重命名").triggered.connect(
                lambda: self._tree_view.start_rename_at_index(src_idx)
            )

            _act(icons.DELETE, "删除").triggered.connect(
                lambda: self._on_delete_requested([item_path])
            )

        # 新建与刷新仅在目录（含空白→根目录）上出现，文件右键不显示
        if is_dir:
            menu.addSeparator()

            _act(icons.DOCUMENT, "新建文件...").triggered.connect(
                lambda: self._create_new_file(parent_path)
            )

            _act(icons.FOLDER_ADD, "新建文件夹...").triggered.connect(
                lambda: self._create_new_dir(parent_path)
            )

            menu.addSeparator()

            # 刷新（原顶栏刷新按钮入口，顶栏已移除）
            _act(icons.SYNC, "刷新").triggered.connect(self._on_refresh)

        menu.adjustSize()
        self._round_menu(menu)
        menu.exec_(global_pos)

    # ── 刷新与关闭 ──

    def _on_refresh(self):
        self._invalidate_name_index()
        # 预览态：刷新当前预览文件（文件被外部改动可即时看），不动目录树
        if self._preview_page is not None and self._stack.currentIndex() == _PAGE_PREVIEW:
            if not self._preview_page.reload_current():
                self._close_preview()
            return
        # 增量刷新不重建节点，已展开目录的监听保持有效，只补缺失项
        self._rebuild_watcher_paths()
        self._async_load_tree()

    def _rebuild_watcher_paths(self):
        """补挂监听：根目录 + 全部展开中的目录（``add_path`` 幂等）"""
        if self._project_root and os.path.isdir(self._project_root):
            self._watcher.add_path(self._project_root)
        for path in self._expanded_source_paths():
            self._watcher.schedule_path(path)

    def _on_close(self):
        self._release_global_preview()
        self._cleanup_worker()
        self._watcher.clear()
        self.closed.emit()

    def deleteLater(self):
        self._release_global_preview()
        self._cleanup_worker()
        self._watcher.clear()
        super().deleteLater()

    # ── 系统操作 ──

    @staticmethod
    def _copy_to_clipboard(text: str):
        QApplication.clipboard().setText(text)

    @staticmethod
    def _open_in_explorer(path: str):
        """在系统文件管理器中打开路径

        - 目录：直接打开并展示其内容（explorer /select 会打开父目录，
          导致层级往外多一层）
        - 文件：打开所在文件夹并选中该文件（/select 对文件行为正确）
        """
        norm = os.path.normpath(path)
        try:
            if os.name == "nt":
                if os.path.isdir(norm):
                    subprocess.Popen(["explorer", norm])
                else:
                    subprocess.Popen(["explorer", "/select,", norm])
            elif sys.platform == "darwin":
                if os.path.isdir(norm):
                    subprocess.Popen(["open", norm])
                else:
                    subprocess.Popen(["open", "-R", norm])
            else:
                if os.path.isdir(norm):
                    subprocess.Popen(["xdg-open", norm])
                else:
                    subprocess.Popen(["xdg-open", os.path.dirname(norm)])
        except Exception as e:
            logger.error(f"[FileTree] 打开资源管理器失败: {e}")

    @staticmethod
    def _open_file(path: str):
        try:
            if os.name == "nt":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            logger.error(f"[FileTree] 打开文件失败: {e}")

    # ── 打开方式 ──

    def _show_open_with_menu(self, path: str, anchor: Optional[QPoint] = None) -> None:
        """立即提供系统操作，其他候选及图标由菜单的后台任务补齐。"""
        if not path:
            return
        if not os.path.exists(path):
            self._show_error(f"文件不存在: {path}")
            return
        if anchor is None and self._preview_page is not None and self._stack.currentIndex() == _PAGE_PREVIEW:
            anchor = self._preview_page.open_with_anchor()
        menu = QMenu(self)
        self._style_menu(menu)
        icon_color = self._colors.get("text", QColor(255, 255, 255))

        def _act(icon: ThemeIcon, text: str):
            return menu.addAction(_menu_icon(icon, icon_color), text)

        is_dir = os.path.isdir(path)
        if not is_dir:
            _act(icons.APPLICATION, "用系统默认程序打开").triggered.connect(lambda: self._open_file(path))
        _act(icons.FOLDER, f"在{_FILE_MANAGER}中显示").triggered.connect(lambda: self._open_in_explorer(path))
        separator = menu.addSeparator()
        pending = menu.addAction("正在查找其他应用…")
        pending.setEnabled(False)
        anchor = anchor or QCursor.pos()

        def apply_choices(choices):
            menu.removeAction(pending)
            if not choices:
                menu.removeAction(separator)
            for opener, image in choices:
                label = opener.label + (DEFAULT_SUFFIX if opener.is_default else "")
                action = menu.addAction(icon_for_exe(opener.exe, image=image), label)
                action.triggered.connect(lambda _checked=False, o=opener: self._launch_with(o, path))
            # 菜单展开后同步调整圆角裁剪和屏幕边界，避免新增行被遮住。
            if menu.isVisible():
                menu.move(self._menu_position(menu, anchor))

        try:
            pool = pool_for("file-tree", surface="ui", host=self.window())
            if pool is None or "task.background" not in pool:
                apply_choices(menu_openers(path, is_dir, lambda: False))
            else:
                tasks = pool.branch("task.background", owner=menu)
                job = tasks["task.background"](
                    lambda handle: menu_openers(path, is_dir, handle.cancelled),
                    name="file-tree-open-with-menu",
                    on_done=apply_choices,
                    on_error=lambda _: apply_choices([]),
                )
                menu.aboutToHide.connect(job.cancel)
        except (KeyError, PermissionError, RuntimeError) as exc:
            logger.debug(f"[FileTree] 未取得打开方式候选: {exc}")
            apply_choices([])
        menu.aboutToHide.connect(menu.deleteLater)
        menu.exec_(self._menu_position(menu, anchor))

    # ── 树顶栏：根目录打开方式 ──

    def _root_open_anchor(self) -> QPoint:
        """分裂按钮右下角的全局坐标（菜单右对齐，不会向右溢出卡片）"""
        btn = self._folder_btn
        return btn.mapToGlobal(QPoint(btn.width(), btn.height()))

    def _open_root_folder(self):
        """左半：用系统默认程序（资源管理器）打开项目根目录"""
        if self._project_root and os.path.isdir(self._project_root):
            self._open_in_explorer(self._project_root)
        else:
            self._show_missing_workspace()

    def _show_root_open_with_menu(self):
        """右半：根目录的候选程序列表"""
        root = self._project_root
        if not root or not os.path.isdir(root):
            self._show_missing_workspace()
            return
        self._show_open_with_menu(root, self._root_open_anchor())

    @staticmethod
    def _round_menu(menu: QMenu, radius: int = 12) -> None:
        """把菜单窗口本身裁成圆角

        ★ Windows 下 QMenu 的 WA_TranslucentBackground 并不会让四角真透明：
        窗口仍是矩形，四角由系统填成纯黑（实测 rgba(0,0,0,255)），QSS 的
        border-radius 只影响绘制、遮不住窗口。setMask 直接把窗口形状裁圆，
        四角连像素都不存在，才不会露黑边（代价是边缘 1px 锯齿）。
        """
        from PyQt5.QtGui import QPainterPath, QRegion

        rect = menu.rect()
        if rect.isEmpty():
            return
        path = QPainterPath()
        path.addRoundedRect(QRectF(rect), radius, radius)
        menu.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def _menu_position(self, menu: QMenu, anchor: Optional[QPoint] = None) -> QPoint:
        """算出菜单左上角：右对齐锚点 + 夹在窗口与屏幕内

        ★ 直接 ``QCursor.pos()`` 弹菜单，在窄卡片上会向右溢出到软件窗口之外。
        这里以锚点为**右边界**反向对齐，再由窗口与屏幕边界夹回来。
        """
        menu.adjustSize()
        self._round_menu(menu)
        point = anchor or QCursor.pos()
        x = point.x() - menu.width()
        y = point.y() + 4
        win = self.window()
        if win is not None and win.isVisible():
            tl = win.mapToGlobal(QPoint(0, 0))
            x = max(tl.x() + 8, min(x, tl.x() + win.width() - menu.width() - 8))
            y = max(tl.y() + 8, min(y, tl.y() + win.height() - menu.height() - 8))
        screen = QApplication.screenAt(point) or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() + 4, min(x, geo.right() - menu.width() - 4))
            y = max(geo.top() + 4, min(y, geo.bottom() - menu.height() - 4))
        return QPoint(int(x), int(y))

    def _launch_with(self, opener, path: str) -> None:
        if not launch(opener, path):
            logger.error(f"[FileTree] 用 {opener.label} 打开失败: {path}")

    def _on_preview_context_menu(self, page, global_pos: QPoint) -> None:
        """预览区右键：接管 QPlainTextEdit 自带的原生英文黑菜单

        page 由调用方传入：卡片内预览页与全局面板共用同一套菜单。
        """
        if page is None or not page.current_path():
            return
        menu = QMenu(self)
        self._style_menu(menu)
        icon_color = self._colors.get("text", QColor(255, 255, 255))

        def _act(icon: ThemeIcon, text: str):
            return menu.addAction(_menu_icon(icon, icon_color), text)

        if page.current_kind() in ("image", "gif"):
            image_path = page.current_path()
            # triggered(bool) 会把默认参数覆盖掉：一律用 *_ 吃掉 checked
            _act(icons.SHARE, "引用到输入框").triggered.connect(
                lambda *_, p=image_path: self._quote_file(p)
            )
            if not self._is_global_preview_page(page):
                _act(icons.FULL_SCREEN, "全局预览").triggered.connect(
                    lambda *_, p=image_path: self._open_global_preview(p)
                )
            _act(icons.LINK, "复制路径").triggered.connect(
                lambda *_, p=image_path: self._copy_to_clipboard(p)
            )
            menu.addSeparator()
            _act(icons.APPLICATION, "用默认程序打开").triggered.connect(
                lambda *_, p=image_path: self._open_file(p)
            )
            _act(icons.SYNC, "重新加载").triggered.connect(lambda *_: page.reload_current())
            menu.exec_(self._menu_position(menu, global_pos))
            return

        path, _start, _end, selected = page.quote_payload()
        if path:
            label = "引用选中内容到输入框" if selected else "引用文件到输入框"
            _act(icons.SHARE, label).triggered.connect(
                lambda *_, p=page: self._quote_from_page(p)
            )
            menu.addSeparator()

        copy_act = _act(icons.COPY, "复制")
        copy_act.setEnabled(page.has_selection())
        copy_act.triggered.connect(page.copy_selection)
        _act(icons.ACCEPT, "全选").triggered.connect(page.select_all_text)
        menu.addSeparator()

        wrap_act = menu.addAction(
            icons.WRAP_TEXT.icon(color=self._colors.get("accent", icon_color) if page.wrap_enabled() else icon_color),
            f"自动换行：{'开' if page.wrap_enabled() else '关'}",
        )
        wrap_act.triggered.connect(page.toggle_wrap)
        highlight_text = f"语法高亮：{'开' if page.highlight_enabled() else '关'}"
        highlight_act = menu.addAction(_menu_icon(icons.CODE, icon_color), highlight_text)
        highlight_act.triggered.connect(page.toggle_highlight)
        menu.addSeparator()

        _act(icons.SYNC, "重新加载").triggered.connect(page.reload_current)
        menu.exec_(self._menu_position(menu, global_pos))

    # ── 预览 ──

    def preview_path(self, path: str, meta: Optional[dict] = None) -> bool:
        """外部投递（宿主 / 其它插件）预览指定文件，返回是否已展示

        供主程序的「打开本地文件」接管链使用：点击工具卡里的文件地址时，
        可预览的文件直接开在本页，不跳出应用。

        两条路径：
        - 文件在**当前项目树内**：展开祖先 → 选中 → 滚动到可见，再进预览页。
          用户返回树页时能直接看到自己在哪。
        - 不在树内 / 项目外临时文件：只进预览页，不动树的展开状态（避免为
          一个目录外的文件把整棵树展开到无关分支）。

        Args:
            path: 目标文件路径
            meta: 可选投递信息。``diff``（编辑类工具结果里的 unified diff）存在
                时预览页直接跳到首个变更行并渲染差异；``line`` 存在时跳到该行。
                缺省 / 解析失败都退化为普通预览，不影响打开本身。

        ★ 不做 ``detect_kind`` 判定以外的兜底：预览失败返回 False，由调用方
          决定是否降级（宿主会继续交系统默认程序）。
        """
        if not path or not os.path.isfile(path):
            return False
        if not detect_kind(path):
            return False
        if self._preview_page is not None and not self._preview_page.confirm_switch():
            return True  # 用户取消切换（未保存确认）：不算失败，避免宿主降级开系统程序
        # 嵌套绑定按最长匹配定位，等对应根目录扫描完成后再展开文件。
        root = max((p for p in self._workspace.paths if _path_within(path, p)), key=len, default="")
        if root and not _same_path(root, self._project_root):
            self._workspace.setCurrentIndex(self._workspace.index_of(root))
        self._pending_reveal_path = os.path.normpath(path)
        self._pending_reveal_scanned.clear()
        self._advance_pending_reveal()
        if not self._render_preview(path):
            return False
        if self._preview_page is not None and _same_path(self._preview_page.current_path(), path):
            self._apply_preview_meta(meta)
        return True

    def _apply_preview_meta(self, meta: Optional[dict]) -> None:
        """把宿主投递的差异 / 行号落到预览页（任何失败都不影响已完成的预览）"""
        if not isinstance(meta, dict) or self._preview_page is None:
            return
        try:
            diff = meta.get("diff")
            if isinstance(diff, str) and diff.strip():
                self._preview_page.show_diff(diff)
                return  # 有差异时已在首个变更行，无需再按 line 跳
            line = meta.get("line")
            if isinstance(line, int) and line > 0:
                self._preview_page.jump_to_line(line)
        except Exception as e:
            logger.debug(f"[FileTree] 预览投递差异/行号失败（忽略）: {e}")

    def _advance_pending_reveal(self) -> None:
        """推进「待定位路径」：逐层展开未加载的祖先目录，就绪后定位选中

        首次打开工作台时页面刚构建、根扫描尚未落地，树里连目标节点都还没有；
        深层文件（``plugins/storage_backend/store/x.py``）更要逐层扫描才能建出节点。所以定位
        是异步的：这里只推进一层（请求扫描最深未加载的祖先目录），由扫描回调
        ``_on_lazy_scan_done`` 再次推进，直到 ``_reveal_in_tree`` 命中。

        树外文件（项目根之外）直接放弃：树里本就没有它，定位无意义。
        """
        path = self._pending_reveal_path
        if not path:
            return
        if self._project_root and not _same_path(self._project_root, self._source_model.project_root()):
            return
        if self._reveal_in_tree(path):
            self._pending_reveal_path = ""
            self._pending_reveal_scanned.clear()
            return
        root = self._source_model.project_root()
        if not root:
            return  # 根尚未落地：等 _apply_root_entries 里的 flush 再推进
        try:
            rel = os.path.relpath(path, root)
        except ValueError:
            rel = ""
        if not rel or rel.startswith(".."):
            self._pending_reveal_path = ""  # 项目外文件：树里没有，放弃
            self._pending_reveal_scanned.clear()
            return
        parts = rel.split(os.sep)
        for depth in range(1, len(parts)):
            dir_path = os.path.join(root, *parts[:depth])
            if self._source_model.node_is_failed(dir_path):
                self._pending_reveal_path = ""  # 目录扫描已熔断，不再重试
                self._pending_reveal_scanned.clear()
                return
            node = self._source_model.find_node(dir_path)
            if node is None:
                return  # 父级还没建出子节点，等其扫描回调再推
            if not node.is_dir:
                self._pending_reveal_path = ""  # 路径中间是文件，树里不存在该目标
                self._pending_reveal_scanned.clear()
                return
            if node.loaded:
                continue
            key = os.path.normcase(os.path.normpath(dir_path))
            if key in self._pending_reveal_scanned:
                return  # 该层已请求过（扫描失败/被过滤）：等下一次触发，不重排
            self._pending_reveal_scanned.add(key)
            self._request_scan(
                dir_path, lambda entries, _d=dir_path: self._on_lazy_scan_done(entries, _d)
            )
            return
        # 祖先全部已加载但目标仍不存在（已被删除 / 被过滤规则隐藏）
        self._pending_reveal_path = ""
        self._pending_reveal_scanned.clear()

    def _reveal_in_tree(self, path: str) -> bool:
        """若目标在已加载的树内：展开祖先、选中并滚动到可见

        Returns:
            True 已定位；False 节点尚未加载 / 定位失败（调用方可稍后重试）。
        """
        try:
            target = os.path.normpath(path)
            node = self._source_model.find_node(target)
            if node is None:
                return False
            # 祖先链自顶向下展开：父级未展开时子节点没有有效 proxy 索引
            ancestors: List[str] = []
            parent = getattr(node, "parent_node", None)
            while parent is not None and getattr(parent, "is_dir", False):
                ancestors.append(parent.path)
                parent = getattr(parent, "parent_node", None)
            for dir_path in reversed(ancestors):
                dir_node = self._source_model.find_node(dir_path)
                if dir_node is None or not dir_node.loaded:
                    continue
                src_idx = self._source_model._index_for_node(dir_node)
                if not src_idx.isValid():
                    continue
                proxy_idx = self._proxy_model.mapFromSource(src_idx)
                if proxy_idx.isValid() and not self._tree_view.isExpanded(proxy_idx):
                    if self._search_pattern:
                        self._expand_immediately(proxy_idx)
                    else:
                        self._tree_view.expand(proxy_idx)
            src_idx = self._source_model._index_for_node(node)
            if not src_idx.isValid():
                return False
            proxy_idx = self._proxy_model.mapFromSource(src_idx)
            if not proxy_idx.isValid():
                return False
            self._tree_view.setCurrentIndex(proxy_idx)
            position = QAbstractItemView.EnsureVisible if self._search_pattern else QAbstractItemView.PositionAtCenter
            self._tree_view.scrollTo(proxy_idx, position)
            return True
        except Exception as e:  # 定位失败不影响预览本身
            logger.debug(f"[FileTree] 树内定位失败（忽略）: {path} -> {e}")
            return False

    def _open_preview(self, path: str) -> None:
        """卡片内预览（双击 / 右键菜单入口）；预览不了回退到默认程序"""
        if not path or not os.path.isfile(path):
            self._show_error(f"文件不存在: {path}")
            return
        if not detect_kind(path):
            self._open_file(path)
            return
        if not self._render_preview(path):
            # 预览失败（超大 / 损坏 / 含二进制内容）→ 回树页并交系统默认程序
            self._close_preview()
            self._open_file(path)

    def _prepare_preview(self) -> Optional[FilePreviewPage]:
        """文件与只读文档共用同一页；未保存确认取消时不替换内容。"""
        if self._preview_page is not None and not self._preview_page.confirm_switch():
            return None
        if self._preview_page is None:
            self._preview_page = FilePreviewPage(self)
            self._preview_page.back_requested.connect(self._close_preview)
            self._preview_page.open_with_requested.connect(self._show_open_with_menu)
            self._preview_page.open_default_requested.connect(self._open_file)
            self._preview_page.context_menu_requested.connect(
                lambda pos: self._on_preview_context_menu(self._preview_page, pos)
            )
            self._preview_page.prompt_unsaved = self._prompt_unsaved
            self._preview_page.prompt_overwrite = self._prompt_overwrite
            self._stack.addWidget(self._preview_page)  # index 2: 文件预览页
            # 此后主题变更由 refresh_style 投递，连续切文件复用已应用的样式。
            self._preview_page.set_colors(
                self._colors,
                font_family=self._colors.get("font_family", ""),
                font_size=self._colors.get("font_size", 0),
                scrollbar_qss=self._scrollbar_qss,
            )
        return self._preview_page

    def _render_preview(self, path: str) -> bool:
        """把文件渲染进预览页并切到预览态；返回是否成功（不含任何降级动作）"""
        page = self._prepare_preview()
        if page is None:
            return True  # 用户取消，不降级到系统打开
        if not page.load(path):
            return False
        self._stack.setCurrentIndex(_PAGE_PREVIEW)
        page.focus_content()
        return True

    def preview_readonly(self, request: dict) -> bool:
        page = self._prepare_preview()
        if page is None:
            return False
        page.load_readonly(request)
        self._stack.setCurrentIndex(_PAGE_PREVIEW)
        page.focus_content()
        return True

    def update_readonly(self, preview_id: str, content: str) -> bool:
        page = self._preview_page
        return bool(page and self._stack.currentWidget() is page and page.update_readonly(preview_id, content))

    def _close_preview(self) -> None:
        """返回文件树（树页未销毁，展开 / 选中 / 滚动原样保留）"""
        if self._preview_page is not None and not self._preview_page.confirm_switch():
            return  # 未保存确认里取消：留在预览页
        self._stack.setCurrentIndex(_PAGE_TREE if self._source_model.rowCount(QModelIndex()) else _PAGE_PLACEHOLDER)
        self._tree_view.setFocus()
        # 返回树页时补一次外部投递定位：用户可能在根扫描落地前就点了返回，
        # 那次定位因节点尚不存在被跳过，这里立刻接上（无待办时为零操作）
        self._advance_pending_reveal()
        # 预览关闭：工作台若是自动展开（如点消息卡片路径打开预览）→ 请求收起；
        # 手动点右侧工作台按钮展开的不受影响
        try:
            wb = caps_for("window.workbench", plugin="file-tree", surface="ui")
            fn = wb.get("collapse_if_auto") if wb is not None else None
            if callable(fn):
                fn()
        except Exception:
            pass

    # ── 全局预览 / 引用到输入框 ──

    def _open_global_preview(self, path: str) -> bool:
        """遮罩式全局面板：不受工作台页宽度限制，图片可自由拖拽

        与卡片内预览页互不影响：同一套渲染链路换个宿主，卡片内选中/展开不变。
        """
        if not path or not os.path.isfile(path) or not detect_kind(path):
            return False
        self._release_global_preview()
        overlay = GlobalPreviewDialog(
            path,
            colors=self._colors,
            parent=self.window(),
            scrollbar_qss=self._scrollbar_qss,
        )
        page = overlay.page()
        page.prompt_unsaved = self._prompt_unsaved
        page.prompt_overwrite = self._prompt_overwrite
        page.open_with_requested.connect(self._show_open_with_menu)
        page.open_default_requested.connect(self._open_file)
        page.context_menu_requested.connect(
            lambda pos, p=page: self._on_preview_context_menu(p, pos)
        )
        # finished 在淡出结束后发：此刻释放引用，面板对象才真正回收
        overlay.finished.connect(lambda *_: self._release_global_preview(overlay))
        self._global_preview = overlay
        overlay.show_overlay()
        return True

    def _is_global_preview_page(self, page) -> bool:
        """该预览页是否承载在全局面板里（决定菜单是否给「全局预览」入口）"""
        overlay = self._global_preview
        return overlay is not None and overlay.page() is page

    def _release_global_preview(self, overlay=None) -> None:
        """释放全局面板：传对象时只回收该对象，不传则连同引用一起清掉

        面板淡出结束（finished）后由信号调到这里 —— 此时对象已不可见，
        deleteLater 不会打断动画；新旧面板交替时旧对象也能走到回收。
        """
        target = overlay if overlay is not None else self._global_preview
        if target is None:
            return
        if self._global_preview is target:
            self._global_preview = None
        try:
            target.deleteLater()
        except Exception:
            pass

    def _close_global_preview(self) -> None:
        overlay = self._global_preview
        if overlay is None:
            return
        try:
            overlay.reject()
        except Exception:
            self._release_global_preview()

    # ── 编辑确认弹窗（注入给 FilePreviewPage，保持与插件主题一致） ──

    def _prompt_unsaved(self, text: str) -> int:
        return _styled_message_box(
            self._colors,
            QMessageBox.Warning,
            "有未保存的修改",
            text,
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
            QMessageBox.Yes,
            parent_widget=self,
        )

    def _prompt_overwrite(self, text: str) -> bool:
        return (
            _styled_message_box(
                self._colors,
                QMessageBox.Warning,
                "文件已被修改",
                text,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
                parent_widget=self,
            )
            == QMessageBox.Yes
        )

    def _quote_file(self, path: str) -> None:
        """树里右键引用整个文件（图片走胶囊，文本走胶囊或 @路径）"""
        if not path:
            return
        ok, how = quote_to_input(path, root=self._workspace.itemData(0) or "")
        if not ok:
            self._notify("引用失败：输入框不可用")
            return
        if how == "text":
            self._notify("输入框胶囊不可用，已改用纯文本 @路径")
        # 引用即收起全局面板（从面板里的右键菜单进来时遮罩还挡着输入框）
        self._close_global_preview()

    def _quote_from_page(self, page) -> None:
        """预览页（卡片内 / 全局面板）引用：有选中则带内容与行号"""
        path, start, end, text = page.quote_payload()
        self._on_quote_requested(path, start, end, text)

    def _on_quote_requested(self, path: str, start: int, end: int, text: str) -> None:
        if not path:
            return
        ok, _how = quote_to_input(
            path, start=start, end=end, text=text, root=self._workspace.itemData(0) or ""
        )
        if not ok:
            self._notify("引用失败：输入框不可用")
            return
        # 引用即收起全局面板：写入会把对话视图切回来，遮罩留着反而挡路
        self._close_global_preview()

    def _notify(self, message: str, kind: str = "warning", *, title: str = "引用到输入框") -> None:
        """轻提示（ui.notify 不可用时只记日志，不弹原生框打断）"""
        try:
            from drifox_zero.sdk import caps_for

            notify = caps_for("ui.notify", plugin="file-tree", surface="ui")
            if notify is not None:
                notify(title, message, kind=kind)
                return
        except Exception:
            pass
        logger.warning(f"[file-tree] {message}")

    # ── 快捷预览（树下方常驻面板） ──

    def _on_quick_preview_toggled(self, checked: bool) -> None:
        """眼睛按钮：展开 / 收起树下方快捷预览面板"""
        self._quick_preview_on = bool(checked)
        secondary = self._colors.get("text_secondary", QColor(150, 150, 150))
        self._quick_btn.setIcon(
            icons.VIEW.icon(
                color=self._colors.get("accent", QColor(80, 150, 220)) if checked else secondary
            )
        )
        if not checked:
            self._quick_timer.stop()
            if self._quick_panel.isVisible():
                self._quick_sizes = self._split.sizes()  # 记住用户拖过的高度
            self._quick_panel.hide()
            self._quick_panel.clear()
            return
        self._quick_panel.show()
        self._split.setSizes(self._quick_sizes or [600, 260])
        self._load_quick_preview()

    def _remember_search_choice(self, index: QModelIndex) -> None:
        # 点击已高亮的首项不会触发 currentChanged，索引补齐后也应保留这次选择。
        if self._search_pattern:
            path = index.data(FileTreeModel.COL_PATH)
            if path in self._search_positions:
                self._search_chosen = path
                self._search_row = self._search_positions[path]
                self._search_wait_path = ""
                self._update_search_feedback()
            self._search_pending_open = False
            self._search_pending_step = 0

    def _on_tree_current_changed(self, current: QModelIndex, previous: QModelIndex) -> None:
        """树选中项变化 → 防抖刷新快捷预览（连按方向键只加载最后一屏）"""
        if self._search_positions and current.isValid():
            row = self._search_positions.get(current.data(FileTreeModel.COL_PATH))
            if row is not None and row != self._search_row:
                self._search_row = row
                self._search_chosen = self._search_hits[row]
                self._search_wait_path = ""
                self._search_pending_open = False
                self._update_search_feedback()
        if not self._quick_preview_on or not self._quick_panel.isVisible():
            return
        if not current.isValid():
            return  # 树刷新导致选中暂时失效：保留上一屏，避免闪烁
        self._quick_timer.start()

    def _selected_tree_path(self) -> Tuple[str, bool]:
        """当前选中项 → (路径, 是否目录)；无有效选中返回 ("", False)"""
        idx = self._tree_view.currentIndex()
        if not idx.isValid():
            return "", False
        src = self._proxy_model.mapToSource(idx)
        if not src.isValid():
            return "", False
        return src.data(FileTreeModel.COL_PATH) or "", bool(src.data(FileTreeModel.COL_IS_DIR))

    def _load_quick_preview(self) -> None:
        """按当前选中项渲染快捷预览（目录/不支持类型给一行说明）"""
        if not self._quick_preview_on:
            return
        self._quick_timer.stop()
        path, is_dir = self._selected_tree_path()
        if not path:
            self._quick_panel.show_hint("选中文件即可在此预览")
        elif is_dir:
            self._quick_panel.show_hint("选中项是文件夹")
        else:
            self._quick_panel.show_path(path)

    def _refresh_quick_preview_for_dir(self, dir_path: str) -> None:
        """目录内容变化后，当前预览文件在该目录内则重读"""
        path = self._quick_panel.current_path()
        if not path or not os.path.isfile(path):
            return
        if _same_path(os.path.dirname(path), dir_path):
            self._quick_panel.show_path(path)

    def _open_preview_tab(self, path: str) -> bool:
        """双击预览文件 → 独立工作台页签（window.workbench.open_tab）；不可用返回 False"""
        wb = caps_for("window.workbench", plugin="file-tree", surface="ui")
        if not wb:
            return False
        try:
            open_tab = wb["open_tab"]
        except Exception:
            return False
        if not callable(open_tab):
            return False
        tab_id = "preview-" + hashlib.sha1(path.encode("utf-8", "ignore")).hexdigest()[:12]
        title = os.path.basename(path) or path
        # 同一文件只开一个页签：已存在时只激活（widget 传 None，不白建预览页）
        try:
            if open_tab(tab_id, title, None, activate=True):
                return True
        except Exception:
            pass
        page = PreviewTabPage(self, path, tab_id)
        try:
            ok = bool(
                open_tab(tab_id, title, page, activate=True, on_close=page.confirm_close)
            )
        except Exception as e:
            logger.warning(f"[FileTree] 打开独立预览页签失败: {e}")
            ok = False
        if not ok:
            try:
                page.deleteLater()
            except Exception:
                pass
        return ok

    def _open_web_page(self, path):
        from PyQt5.QtCore import QUrl

        if not request_browser(QUrl.fromLocalFile(path)):
            self._open_file(path)

    def _on_file_activated(self, path: str) -> None:
        """双击分流：可预览类型 → 独立工作台页签（能力不可用回退卡片内预览），其余仍交系统默认程序"""
        from PyQt5.QtCore import QUrl

        if request_browser(QUrl.fromLocalFile(path)):
            return
        if detect_kind(path):
            if not self._open_preview_tab(path):
                self._open_preview(path)
        else:
            self._open_file(path)

    # ── 比例尺寸（按停靠方位自适应） ──

    def _in_horizontal_dock(self) -> bool:
        """是否停靠在左/右横向停靠区（容器沿宽度轴折叠）"""
        try:
            from drifox_zero.sdk import ContainerType

            ct = getattr(self.parent(), "container_type", None)
            return ct in (ContainerType.LEFT, ContainerType.RIGHT)
        except Exception:
            return False

    def sizeHint(self):
        base = super().sizeHint()
        win = self.window()
        if self._in_horizontal_dock():
            # 左/右停靠：自然宽度 300px（展开动画目标），高度填满停靠区；
            # 展开后宽度由 dockSplitter 拖拽控制，此处仅提供初始值
            h = win.height() if win and win.height() > 0 else base.height()
            return QSize(300, h)
        if win and win.height() > 0:
            return QSize(max(base.width(), 200), int(win.height() * 0.85))
        return base

    def showEvent(self, event):  # noqa: N802 (Qt 命名)
        """显示时：首次应用主题 + 懒加载目录树，随后跟随宿主窗口尺寸

        ★ 本类只允许存在**一个** showEvent：早先工作台页形态的"首次显示加载"
        曾另起同名方法定义在 ``__init__`` 之后，被这里的后定义覆盖 → 页面显示
        时从不调用 ``show_card()``，永远停在「正在加载文件树...」占位，点刷新
        又因 ``_project_root`` 未初始化而报「项目目录不存在」。
        """
        super().showEvent(event)
        if not self._first_show_done:
            self._first_show_done = True
            self.show_card()
        win = self.window()
        if win:
            win.installEventFilter(self)
            self.updateGeometry()

    def eventFilter(self, obj, event):
        if obj in (self._tree_view, self._search_edit) and event.type() in (
            QEvent.Type.ShortcutOverride,
            QEvent.Type.KeyPress,
        ):
            if event.matches(QKeySequence.Find):
                # 与主窗口的消息搜索同键。仅在树和搜索框有焦点时优先响应。
                event.accept()
                if event.type() == QEvent.Type.KeyPress:
                    self._toggle_search()
                return True
        if obj is self._tree_view and event.type() == QEvent.Type.KeyPress and self._search_bar.isVisible():
            if event.key() == Qt.Key.Key_Escape:
                self._close_search()
                return True
            if self._search_pattern and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self._move_search_result(-1)
                    return True
                if self._search_wait_path or self._selected_tree_path()[0] in self._search_positions:
                    self._activate_search_result()
                    return True
            if (
                self._search_pattern
                and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)
                and event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)
            ):
                self._move_search_result(1 if event.key() == Qt.Key.Key_Down else -1)
                return True
        if obj is self.window() and event.type() == QEvent.Resize:
            self.updateGeometry()
        elif event.type() == QEvent.Show and isinstance(obj, QMenu):
            # 树、搜索框和宿主窗口也共用这个过滤器，只有菜单需要调整原生窗口底色。
            _mac_clear_window_bg(obj)
        return super().eventFilter(obj, event)
