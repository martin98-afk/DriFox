"""终端工作台页：按当前聊天窗口和工作目录保存终端标签。"""

import json
from pathlib import Path
import queue
import sys
from typing import Any

from PyQt5.QtCore import QObject, QSize, Qt, QTimer, QUrl, pyqtSignal, pyqtSlot
from PyQt5.QtCore import pyqtProperty  # pyright: ignore[reportAttributeAccessIssue]
from PyQt5.QtGui import QColor, QFont, QFontDatabase, QFontInfo, QKeySequence
from PyQt5.QtWidgets import (
    QAction,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QShortcut,
    QStackedLayout,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

# UI 与工具由宿主分别加载，通过插件私有包共享同一进程表。
_plugin_dir = str(Path(__file__).resolve().parents[1])
if _plugin_dir not in sys.path:
    sys.path.insert(0, _plugin_dir)

from drifox_terminal.tasks import manager

from drifox_terminal.shell import ShellSession, default_shell


class _ViewBridge(QObject):
    outputReady = pyqtSignal()
    copyRequested = pyqtSignal()
    pasteRequested = pyqtSignal(str)

    appearanceChanged = pyqtSignal()

    def __init__(self, parent, shell, cwd, appearance):
        super().__init__(parent)
        self._appearance = appearance
        self.shell = shell
        self.cwd = cwd
        self.session = None
        self.finished = False

    @pyqtProperty("QVariantMap", notify=appearanceChanged)
    def appearance(self):
        return self._appearance

    def set_appearance(self, appearance):
        self._appearance = appearance
        self.appearanceChanged.emit()

    @pyqtSlot(str)
    def copySelection(self, text):
        clipboard = QApplication.clipboard()
        if clipboard is not None and text:
            clipboard.setText(text)

    def paste(self):
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            self.pasteRequested.emit(clipboard.text())


class TerminalBridge(_ViewBridge):
    @pyqtSlot(int, int)
    def resize(self, cols, rows):
        size = max(2, min(cols, 1000)), max(1, min(rows, 500))
        if self.session is None:
            self.session = ShellSession(self.cwd, self.shell, *size, self.outputReady.emit)
            self.destroyed.connect(self.session.close)
            app = QApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self.session.shutdown)
        elif not self.finished:
            self.session.resize(*size)

    @pyqtSlot(str)
    def input(self, text):
        if self.session and not self.finished:
            self.session.write(text)

    @pyqtSlot(result="QVariantMap")
    def takeOutput(self):
        chunks = []
        if self.session:
            for _ in range(8):
                try:
                    text, self.finished = self.session.output.get_nowait()
                except queue.Empty:
                    break
                chunks.append(text)
                if self.finished:
                    break
        return {"text": "".join(chunks), "finished": self.finished}


def monospace_stack(family):
    """xterm 按单宽字格排版，比例字体（macOS 的 .AppleSystemUIFont）会把字符撑开错位。"""
    resolved = QFontInfo(QFont(family))
    stack = [resolved.family()] if resolved.fixedPitch() else []
    fixed = QFontDatabase.systemFont(QFontDatabase.FixedFont).family()
    if fixed and fixed not in stack:
        stack.append(fixed)
    return stack


class TaskBridge(_ViewBridge):
    """在同一个 xterm 页面回放后台输出，每个打开的视图有自己的读取位置。"""

    def __init__(self, parent, task, appearance):
        super().__init__(parent, None, task.cwd, appearance)
        self.task = task
        self.stream = task.transcript()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.outputReady.emit)

    @pyqtSlot(int, int)
    def resize(self, cols, rows):
        self.task.resize(max(2, min(cols, 1000)), max(1, min(rows, 500)))

    @pyqtSlot(str)
    def input(self, text):
        self.task.write(text)

    @pyqtSlot(result="QVariantMap")
    def takeOutput(self):
        text = next(self.stream, None)
        if text is None:
            code = self.task.returncode
            status = "任务已停止" if self.task.status == "stopped" else "进程已退出"
            detail = f"，退出码 {code}" if code is not None else ""
            text = f"\r\n[{status}{detail}]\r\n"
            self.finished = True
        elif not text:
            self.timer.start(200)
        return {"text": text, "finished": self.finished}


def make_terminal(shell, cwd, appearance, task=None):
    # 工作台会预先挂载所有插件页，只在真正打开终端时加载 WebEngine。
    from PyQt5.QtWebChannel import QWebChannel
    from PyQt5.QtWebEngineWidgets import QWebEnginePage, QWebEngineView

    document_url = QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "web" / "terminal.html"))

    class LocalPage(QWebEnginePage):
        def acceptNavigationRequest(self, url, type, isMainFrame):
            return isMainFrame and url == document_url

    view = QWebEngineView()
    view.setAcceptDrops(False)
    page = LocalPage(view)
    view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    page.setBackgroundColor(QColor(Qt.GlobalColor.transparent))
    view.setPage(page)
    channel = QWebChannel(page)
    bridge = TaskBridge(channel, task, appearance) if task else TerminalBridge(channel, shell, cwd, appearance)
    channel.registerObject("terminal", bridge)
    page.setWebChannel(channel)
    view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    def context_menu(point):
        menu = QMenu(view)
        menu.addAction("复制", bridge.copyRequested.emit)
        menu.addAction("粘贴", bridge.paste)
        menu.exec_(view.mapToGlobal(point))
        menu.deleteLater()

    view.customContextMenuRequested.connect(context_menu)
    for keys, action in (
        ("Ctrl+Shift+C", bridge.copyRequested.emit),
        ("Ctrl+Shift+V", bridge.paste),
    ):
        shortcut = QShortcut(QKeySequence(keys), view, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(action)
    view.setUrl(document_url)
    if task is None:
        return view
    # ConPTY 的重绘会绝对定位光标，启动命令须放在 PTY 画布之外。
    panel = QWidget()
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    prompt = QLabel(f"{task.cwd}> {task.command}")
    prompt.setTextFormat(Qt.PlainText)
    prompt.setTextInteractionFlags(Qt.TextSelectableByMouse)
    prompt.setWordWrap(True)
    prompt.setContentsMargins(8, 4, 8, 2)
    layout.addWidget(prompt)
    layout.addWidget(view, 1)
    panel.setFocusProxy(view)
    return panel


class TerminalGroup(QWidget):
    def __init__(self, cwd, parent):
        super().__init__(parent)
        from app.plugins.sdk import ElidedLabel

        self.cwd = cwd
        self.serial = 0
        self.task_views = {}
        self.setObjectName("terminalGroup")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame()
        header.setObjectName("terminalHeader")
        bar = QHBoxLayout(header)
        bar.setContentsMargins(8, 6, 8, 6)
        bar.setSpacing(4)
        self.selector = QToolButton()
        self.selector.setObjectName("shellSelector")
        self.selector.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.selector.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.selector.setToolTip("切换终端")
        self.selector.setAccessibleName("切换终端")
        self.menu = QMenu(self.selector)
        self.menu.aboutToShow.connect(self._populate_menu)
        self.selector.setMenu(self.menu)
        bar.addWidget(self.selector)
        directory = ElidedLabel(Path(cwd).name or cwd)
        directory.setObjectName("terminalDirectory")
        directory.setToolTip(f"启动目录：{cwd}")
        bar.addSpacing(4)
        bar.addWidget(directory, 1)
        self.add_button = QToolButton()
        self.close_button = QToolButton()
        for button, name in ((self.add_button, "新建终端"), (self.close_button, "关闭当前终端")):
            button.setToolTip(name)
            button.setAccessibleName(name)
            bar.addWidget(button)
        self.add_button.clicked.connect(self.new_terminal)
        self.close_button.clicked.connect(self.close_current)
        layout.addWidget(header)
        self.tabs = QStackedWidget()
        self.tabs.currentChanged.connect(self._selection_changed)
        layout.addWidget(self.tabs)

    def apply_appearance(self, appearance):
        from qfluentwidgets import FluentIcon

        if getattr(self, "appearance", None) == appearance:
            return
        self.appearance = appearance
        dark = appearance["dark"]
        ink = appearance["foreground"]
        header = "#202428" if dark else "#f5f6f8"
        muted = "#a0a7af" if dark else "#616a74"
        edge = "#33393f" if dark else "#dce0e5"
        hover = "#363d44" if dark else "#e5e9ed"
        accent = QColor("#91d6ba" if dark else "#28735b")
        font = QFont(appearance["family"])
        font.setPixelSize(appearance["size"])
        self.setFont(font)
        self.menu.setFont(font)
        for button, icon in (
            (self.selector, FluentIcon.COMMAND_PROMPT),
            (self.add_button, FluentIcon.ADD),
            (self.close_button, FluentIcon.CLOSE),
        ):
            button.setFont(font)
            button.setIcon(icon.icon(color=accent if button is self.selector else QColor(muted)))
            button.setIconSize(QSize(15, 15))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(f"""
            QWidget#terminalGroup {{ background: transparent; }}
            QFrame#terminalHeader {{ background: transparent; border-bottom: 1px solid {edge}; }}
            QLabel#terminalDirectory, QToolButton#shellSelector, QMenu {{
                font-family: {json.dumps(font.family(), ensure_ascii=False)};
                font-size: {font.pixelSize()}px;
            }}
            QLabel#terminalDirectory {{ color: {muted}; background: transparent; }}
            QToolButton {{ border: 1px solid transparent; background: transparent; color: {ink};
                           padding: 5px; border-radius: 5px; }}
            QToolButton#shellSelector {{ padding: 4px 16px 4px 7px; background: transparent; border-color: {edge}; }}
            QToolButton::menu-indicator {{ subcontrol-position: right center; subcontrol-origin: padding; }}
            QToolButton:hover, QToolButton:pressed, QToolButton#shellSelector:hover {{ background: {hover}; }}
            QToolButton:focus {{ border-color: {muted}; }}
            QMenu {{ background: {header}; color: {ink}; border: 1px solid {edge}; padding: 4px; }}
            QMenu::item {{ padding: 5px 16px; border-radius: 4px; }}
            QMenu::item:selected {{ background: {hover}; }}
        """)
        for bridge in self.findChildren(_ViewBridge):
            bridge.set_appearance(appearance)

    def _populate_menu(self):
        self.menu.clear()
        for i in range(self.tabs.count()):
            view = self.tabs.widget(i)
            if view is None or view in self.task_views.values():
                continue
            action = QAction(view.windowTitle(), self.menu)
            action.setCheckable(True)
            action.setChecked(i == self.tabs.currentIndex())
            action.triggered.connect(lambda checked, index=i: self.tabs.setCurrentIndex(index))
            self.menu.addAction(action)

        tasks = manager.tasks_for_workspace(Path(self.cwd).resolve())
        if tasks or self.task_views:
            self.menu.addSection("后台任务")
        listed = set()
        for task in tasks:
            listed.add(task.task_id)
            state = {"running": "运行中", "completed": "已退出", "stopped": "已停止"}[task.status]
            command = " ".join(task.command.split())
            label = command if len(command) <= 48 else command[:47] + "…"
            action = self.menu.addAction(f"{label.replace('&', '&&')} · {state} · {task.task_id}")
            action.setCheckable(True)
            view = self.task_views.get(task.task_id)
            action.setChecked(view is not None and view is self.tabs.currentWidget())
            action.triggered.connect(lambda checked, task=task: self.open_task(task))
        for task_id, view in self.task_views.items():
            if task_id not in listed:
                action = self.menu.addAction(view.windowTitle())
                action.triggered.connect(lambda checked, view=view: self.tabs.setCurrentWidget(view))

    def open_task(self, task):
        view = self.task_views.get(task.task_id)
        if view is None:
            view = make_terminal(None, self.cwd, self.appearance, task)
            view.setWindowTitle(task.task_id)
            self.task_views[task.task_id] = view
            self.tabs.addWidget(view)
        self.tabs.setCurrentWidget(view)

    def _selection_changed(self):
        view = self.tabs.currentWidget()
        self.selector.setText(view.windowTitle() if view else "终端")
        self.close_button.setEnabled(view is not None)
        if view:
            view.setFocus()

    def new_terminal(self):
        shell = default_shell()
        view = make_terminal(shell, self.cwd, self.appearance)
        self.serial += 1
        name = Path(shell).stem
        if name.lower() in {"powershell", "pwsh"}:
            name = "PowerShell"
        view.setWindowTitle(f"{name} {self.serial}" if self.serial > 1 else name)
        self.tabs.addWidget(view)
        self.tabs.setCurrentWidget(view)

    def close_current(self):
        view = self.tabs.currentWidget()
        if view is not None:
            self.task_views.pop(view.windowTitle(), None)
            self.tabs.removeWidget(view)
            view.deleteLater()


class TerminalPage(QWidget):
    def __init__(self, parent=None, context=None):
        super().__init__(parent)
        self._context: dict[str, Any] = context or {}
        self._groups = {}
        self._stack = QStackedLayout(self)
        # 工作台外框自行绘制 1px 描边，页面及其 WebEngine 子控件留在描边内。
        self._stack.setContentsMargins(1, 0, 1, 1)

    def showEvent(self, a0):
        super().showEvent(a0)
        self.refresh_data()

    def refresh_data(self):
        if not self.isVisible():
            return
        provider = self._context.get("context_provider")
        ctx = provider() if callable(provider) else self._context
        if not isinstance(ctx, dict):
            return
        cwd = str(Path(ctx.get("project_root") or Path.home()))
        key = (ctx.get("window_id"), ctx.get("project_name"), cwd)
        dark = ctx.get("is_dark", True)
        fallback = QFontInfo(QApplication.font())
        appearance = {
            "family": ctx.get("font_family") or fallback.family(),
            "monospace": monospace_stack(ctx.get("font_family") or fallback.family()),
            "size": ctx.get("font_size") or fallback.pixelSize(),
            "dark": dark,
            "background": "#16191d" if dark else "#ffffff",
            "foreground": "#e1e5ea" if dark else "#24292f",
        }
        group = self._groups.get(key)
        if group is None:
            group = TerminalGroup(cwd, self)
            self._groups[key] = group
            group.apply_appearance(appearance)
            group.new_terminal()
            self._stack.addWidget(group)
            group.destroyed.connect(lambda: self._groups.pop(key, None))
            owner = ctx.get("main_widget")
            if owner is not None:
                owner.destroyed.connect(group.deleteLater)
        else:
            group.apply_appearance(appearance)
        self._stack.setCurrentWidget(group)

    def show_task(self, task_id):
        from PyQt5.QtWidgets import QToolTip

        self.refresh_data()
        group = self._stack.currentWidget()
        task = manager.get(task_id)
        if group and task and task.workspace == Path(group.cwd).resolve():
            group.open_task(task)
        else:
            QToolTip.showText(self.mapToGlobal(self.rect().center()), "当前项目中找不到这条终端任务记录", self)

    def refresh_theme(self):
        self.refresh_data()

    def on_project_changed(self, **kwargs):
        self.refresh_data()
