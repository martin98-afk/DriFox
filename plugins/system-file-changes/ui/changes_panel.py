"""回复末尾的文件变更清单。"""

from pathlib import Path
from uuid import uuid4

from PyQt5 import sip
from PyQt5.QtCore import QSize, Qt, QThreadPool, pyqtSignal
from PyQt5.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget
from qfluentwidgets import InfoBar

from app.plugins.sdk import (
    BorderRadius,
    Colors,
    InlinePanelHeader,
    ElidedLabel,
    is_light_theme,
    TabManagerWindow,
    font_size_css,
    get_font_family_css,
    get_icon,
    pool_for,
)
from app.widgets.inline_disclosure import DisclosureMotion
from app.widgets.ui_helpers import generate_multi_file_diff_html, show_diff_viewer

from .snapshots import compute_review_task
from .undo import ChangesUndoReview


class FileChangesPanel(QFrame):
    heightChanged = pyqtSignal()
    reviewReady = pyqtSignal(object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.host = None
        self.session_id = None
        self.rows = []
        self.expanded = False  # 是否显示前三项之外的文件
        self.collapsed = False
        self.undo_view = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.header = InlinePanelHeader("更改", "差异对比", self)
        self.header.clicked.connect(self.toggle_section)
        self.disclosure = self.header.disclosure
        layout.addWidget(self.header)

        self.body = QFrame(self)
        self.body.setObjectName("changesBody")
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(10, 3, 10, 8)
        body_layout.setSpacing(4)
        self.files = QGridLayout()
        self.files.setColumnStretch(0, 1)
        self.files.setHorizontalSpacing(8)
        self.files.setVerticalSpacing(4)
        body_layout.addLayout(self.files)
        self.more = QPushButton(self.body)
        self.more.setObjectName("moreFiles")
        self.more.setCursor(Qt.PointingHandCursor)
        self.more.clicked.connect(self.toggle_files)
        self.footer = QGridLayout()
        self.footer.setContentsMargins(0, 0, 0, 0)
        self.footer.setSpacing(2)
        self.footer.setColumnStretch(0, 1)
        body_layout.addLayout(self.footer)
        self.footer.addWidget(self.more, 0, 0, Qt.AlignLeft)
        self._stacked_actions = None

        self.actions = QWidget(self.body)
        actions = QHBoxLayout(self.actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        actions.addStretch(1)
        self.diff = QToolButton(self.body)
        self.undo = QToolButton(self.body)
        self.review = QToolButton(self.body)
        self._actions = (
            (self.undo, "撤销", "撤销", self.undo_changes),
            (self.diff, "查看差异", "差异对比", self.view_changes),
            (self.review, "快速审查", "Search", self.start_review),
        )
        for button, label, _, callback in self._actions:
            button.setText(label)
            button.setAccessibleName(label)
            button.setToolTip(label)
            button.setMinimumWidth(24)
            button.setIconSize(QSize(14, 14))
            button.setCursor(Qt.PointingHandCursor)
            button.setFocusPolicy(Qt.StrongFocus)
            button.clicked.connect(callback)
            actions.addWidget(button)
        self.review.setToolTip("使用 code-reviewer 子代理快速审查")
        self.footer.addWidget(self.actions, 0, 1, Qt.AlignRight)
        layout.addWidget(self.body)
        self.motion = DisclosureMotion(self.body, self._notify_height)
        self.motion.progressChanged.connect(self.disclosure.set_progress)
        self.reviewReady.connect(self._review_ready, Qt.QueuedConnection)
        self.refresh_style()

    def refresh_style(self):
        self.header.refresh_style()
        self._added_color, self._removed_color = ("#217348", "#ac4046") if is_light_theme() else ("#83c9a0", "#eb9699")
        self._update_summary()
        self.body.setStyleSheet(f"""
            QFrame#changesBody {{ background: {Colors.CARD_BG_DIM}; border: none;
                                  border-radius: {BorderRadius.MD}; }}
            QLabel {{ color: {Colors.TEXT_PRIMARY}; background: transparent;
                      {get_font_family_css()} {font_size_css(12)}; }}
            QLabel#directory {{ color: {Colors.TEXT_SECONDARY}; {font_size_css(11)}; }}
            QLabel#added {{ color: {self._added_color}; }}
            QLabel#removed {{ color: {self._removed_color}; }}
            QToolButton, QPushButton#moreFiles {{ color: {Colors.TEXT_SECONDARY}; border: 1px solid transparent;
                border-radius: {BorderRadius.SM}; padding: 3px 5px; background: transparent; {font_size_css(11)}; }}
            QToolButton:hover, QPushButton#moreFiles:hover {{ background: {Colors.HOVER_BG}; color: {Colors.TEXT_PRIMARY}; }}
            QToolButton:focus, QPushButton#moreFiles:focus {{ border-color: {Colors.TEXT_ACCENT}; }}
            QToolButton:disabled {{ color: {Colors.TEXT_MUTED}; }}
        """)
        for button, _, icon, _ in self._actions:
            button.setIcon(get_icon(icon))
            button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        # 依据当前主题与字体的实际按钮宽度切换，避免放大字体或窄分栏时撑宽气泡。
        self._label_width = sum(button.sizeHint().width() for button, *_ in self._actions) + 26
        self._fit_actions(self.width())

    def _fit_actions(self, width):
        more_width = 0 if self.more.isHidden() else self.more.sizeHint().width() + 6
        style = Qt.ToolButtonIconOnly if width < self._label_width + more_width else Qt.ToolButtonTextBesideIcon
        for button, *_ in self._actions:
            button.setToolButtonStyle(style)
        stacked = width < self.actions.sizeHint().width() + more_width + 22
        if stacked != self._stacked_actions:
            self._stacked_actions = stacked
            self.footer.removeWidget(self.actions)
            if stacked:
                self.footer.addWidget(self.actions, 1, 0, 1, 2, Qt.AlignRight)
            else:
                self.footer.addWidget(self.actions, 0, 1, Qt.AlignRight)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_actions(event.size().width())

    def toggle_section(self):
        self._set_collapsed(not self.collapsed, animate=True)

    def _set_collapsed(self, collapsed, animate=False):
        self.collapsed = collapsed
        self.header.set_expanded(not collapsed)
        self.motion.set_expanded(not collapsed, animate=animate)

    def _notify_height(self):
        self.layout().invalidate()
        self.updateGeometry()
        self.heightChanged.emit()

    def set_changes(self, rows, host, sid, *, history=False):
        self.host, self.session_id = host, sid
        if self.rows == rows:
            return
        first = not self.rows
        self.rows = rows
        self._update_summary()
        self._render_rows()
        self.show()
        if first:
            self._set_collapsed(history)

    def _update_summary(self):
        count = len(self.rows)
        additions = sum(row["additions"] for row in self.rows)
        deletions = sum(row["deletions"] for row in self.rows)
        self.header.set_extra(
            f'{count} 个文件&nbsp;&nbsp; <span style="color: {self._added_color}">+{additions}</span>'
            f'&nbsp; <span style="color: {self._removed_color}">−{deletions}</span>',
            description=f"{count} 个文件，新增 {additions} 行，删除 {deletions} 行",
        )

    def toggle_files(self):
        self.expanded = not self.expanded
        self._render_rows()

    def _render_rows(self):
        while self.files.count():
            widget = self.files.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        root = self.host._get_current_workdir()
        visible_rows = self.rows if self.expanded else self.rows[:3]
        for index, change in enumerate(visible_rows):
            path = Path(change["path"])
            display = path.relative_to(root) if root and path.is_relative_to(root) else path
            file_info = QWidget(self.body)
            info_layout = QVBoxLayout(file_info)
            info_layout.setContentsMargins(0, 0, 0, 0)
            info_layout.setSpacing(1)
            label = ElidedLabel(path.name, file_info)
            label.setTextFormat(Qt.PlainText)
            label.setToolTip(str(path))
            info_layout.addWidget(label)
            if display.parent != Path("."):
                directory = ElidedLabel(str(display.parent), file_info)
                directory.setObjectName("directory")
                directory.setTextFormat(Qt.PlainText)
                directory.setToolTip(str(path))
                info_layout.addWidget(directory)
            self.files.addWidget(file_info, index, 0)
            for column, (name, value) in enumerate(
                (("added", f"+{change['additions']}"), ("removed", f"−{change['deletions']}")), start=1
            ):
                stat = QLabel(value, self.body)
                stat.setObjectName(name)
                self.files.addWidget(stat, index, column, Qt.AlignRight | Qt.AlignTop)
        self.more.setVisible(len(self.rows) > 3)
        self.more.setText("收起" if self.expanded else f"展开其余 {len(self.rows) - 3} 个文件")
        self._fit_actions(self.width())
        self.motion.refresh_target()
        self._notify_height()

    def _is_current(self):
        return (
            self.host is not None
            and not sip.isdeleted(self.host)
            and (self.host._current_session_id_for_extras() == self.session_id)
        )

    def _operations(self):
        return [op for row in self.rows for op in row["operations"]]

    def view_changes(self):
        if self._is_current():
            html = generate_multi_file_diff_html(self._operations(), fallback_to_disk=True)
            show_diff_viewer(self.host, html)

    def undo_changes(self):
        if not self._is_current():
            return
        pending = self.host.__dict__.get("_pending_file_undo")
        if pending is not None:
            pending.close_review()
        review = ChangesUndoReview(TabManagerWindow.get_instance(), self.host, self._operations())
        review.confirmed.connect(self._restore)
        self.undo_view = review
        self.host._pending_file_undo = review
        review.open()

    def _restore(self, selected):
        if self._is_current() and selected:
            result = self.host.backend.file_recorder.rollback_operations(selected, keep_backups=True)
            self.host._show_undo_result(result)

    def start_review(self):
        if not self._is_current() or not self.review.isEnabled():
            return
        self.review.setEnabled(False)
        rows = self.rows

        def compute():
            result, error = None, ""
            try:
                result = compute_review_task(rows)
            except Exception as exc:
                error = str(exc)
            if not sip.isdeleted(self):
                self.reviewReady.emit(result, error)

        QThreadPool.globalInstance().start(compute)

    def _review_ready(self, result, error):
        self.review.setEnabled(True)
        if not self._is_current():
            return
        if error or not result or result["kind"] != "ok":
            InfoBar.warning("无法审查", error or "未找到可审查的差异。", parent=self.host.window())
            return
        pool = pool_for("system-file-changes", surface="ui", host=self.host)
        service = pool["subagent.run"] if pool is not None and "subagent.run" in pool else None
        if service is None:
            InfoBar.warning("无法审查", "子代理服务尚未就绪。", parent=self.host.window())
            return
        try:
            started = service.execute_task(
                task_id=f"review_{uuid4().hex}",
                agent_name="code-reviewer",
                task_description=result["task_description"],
                parent_context="",
                share_context=False,
                on_finished=None,
                on_error=None,
                llm_config=self.host._resolve_model_config_by_query(""),
                session_id=self.session_id,
            )
        except Exception as exc:
            InfoBar.error("审查启动失败", str(exc), parent=self.host.window())
            return
        if started:
            message = f"code-reviewer 正在审查 {result['file_count']} 个文件"
            if result["truncated"]:
                message += "（差异已截断至 60 KB）"
            InfoBar.success("快速审查", message, parent=self.host.window())
        else:
            InfoBar.warning("审查启动失败", "请检查子代理配置。", parent=self.host.window())

    def deactivate(self):
        if self.undo_view is not None and not sip.isdeleted(self.undo_view):
            self.undo_view.close_review()
        self.host = None
