"""在当前 Git 工作树查看回合差异和恢复所选文件。"""

from concurrent.futures import Future
from datetime import datetime, timezone
from pathlib import Path

from PyQt5.QtCore import QSize, Qt, QThreadPool, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFontDatabase, QSyntaxHighlighter, QTextCharFormat
from PyQt5.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPlainTextEdit, QSizePolicy, QSplitter, QStackedWidget, QVBoxLayout, QWidget,
)
from drifox_zero.sdk import CheckBox, ComboBox, AppIcon, PushButton

from drifox_zero.sdk import Colors, TurnSnapshots, get_font_family_css


class _PatchColors(QSyntaxHighlighter):
    def highlightBlock(self, line):
        dark = QColor(Colors.CONTENT_BG).lightness() < 130
        if line.startswith("@@"):
            color = "#94b7e7" if dark else "#355c94"
        elif line.startswith("+"):
            color = "#89d6ae" if dark else "#11613c"
        elif line.startswith("-"):
            color = "#f3a29f" if dark else "#932a31"
        else:
            return
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        shade = QColor(color)
        shade.setAlpha(32)
        fmt.setBackground(shade)
        self.setFormat(0, len(line), fmt)


class TurnChangesPage(QWidget):
    reviewRequested = pyqtSignal(str, object)

    def __init__(self, workdir, parent=None):
        super().__init__(parent)
        Colors.refresh()
        self.workdir = workdir
        self.setObjectName("turnReview")
        self.setStyleSheet(f"""
            QWidget#turnReview {{ background: transparent; {get_font_family_css()} }}
            QLabel, QCheckBox, QPushButton {{ color: {Colors.TEXT_PRIMARY}; font-size: 13px; }}
            QLabel#muted {{ color: {Colors.TEXT_MUTED}; }}
            QFrame#pane {{ background: {Colors.CARD_BG_SOLID}; border: 1px solid {Colors.BORDER}; border-radius: 8px; }}
            QLabel#paneTitle {{ font-size: 14px; font-weight: 600; }}
            QListWidget, QPlainTextEdit {{ background: transparent; border: none; color: {Colors.TEXT_PRIMARY}; }}
            QPlainTextEdit {{ font-family: Consolas, monospace; font-size: 14px; }}
            QListWidget {{ font-size: 13px; }}
            QListWidget::item {{ padding: 4px; border-radius: 4px; }}
            QListWidget::item:selected {{ background: {Colors.SELECTED_BG}; color: {Colors.TEXT_PRIMARY}; }}
            QSplitter::handle {{ background: transparent; }}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 12)
        layout.setSpacing(8)
        directory = QLabel(str(workdir))
        directory.setTextFormat(Qt.PlainText)
        directory.setObjectName("muted")
        directory.setWordWrap(True)
        directory.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(directory)
        self.record = CheckBox("记录后续回合")
        self.record.setToolTip("记录此工作树的后续回合")
        layout.addWidget(self.record)
        self.turns = ComboBox()
        self.turns.setAccessibleName("选择回合")
        self.turns.setMinimumWidth(218)
        self.stack = QStackedWidget()
        self.empty = QLabel("正在读取工作树…")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setObjectName("muted")
        self.stack.addWidget(self.empty)

        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 0, 0)
        body.addWidget(self.turns, 0, Qt.AlignLeft)
        self.split = split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(8)
        split.setChildrenCollapsible(False)
        self.files = QListWidget()
        self.files.setIconSize(QSize(16, 16))
        self.files.setAccessibleName("改动文件")
        self.files.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.files.setTextElideMode(Qt.ElideMiddle)
        self.file_count = QLabel("改动文件")
        self.diff = QPlainTextEdit()
        self.diff.setAccessibleName("差异预览")
        self.diff.setReadOnly(True)
        self.diff.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.diff.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.diff.document().setDocumentMargin(8)
        self._highlight = _PatchColors(self.diff.document())
        self.preview_title = QLabel("差异预览")
        self.preview_title.setTextFormat(Qt.PlainText)
        self.change_counts = QLabel()
        self.change_counts.setTextFormat(Qt.RichText)
        self.change_counts.setMinimumWidth(112)
        self.change_counts.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        for label, view in ((self.file_count, self.files), (self.preview_title, self.diff)):
            panel = QFrame()
            panel.setObjectName("pane")
            col = QVBoxLayout(panel)
            col.setContentsMargins(10, 12, 10, 8)
            label.setObjectName("paneTitle")
            row = QHBoxLayout()
            row.addWidget(label, 1)
            if view is self.diff:
                row.addWidget(self.change_counts)
            col.addLayout(row)
            col.addWidget(view, 1)
            split.addWidget(panel)
        split.setStretchFactor(0, 0)
        split.setSizes([245, 625])
        split.setStretchFactor(1, 1)
        self.preview_title.setMinimumWidth(0)
        self.preview_title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        body.addWidget(split, 1)
        self.stack.addWidget(content)
        layout.addWidget(self.stack, 1)
        footer = QHBoxLayout()
        self.status = QLabel()
        self.status.setObjectName("muted")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.review = PushButton("在右侧审阅")
        self.review.setEnabled(False)
        self.review.clicked.connect(self._open_review)
        footer.addWidget(self.review)
        self._patch = b""
        self.restore = PushButton("恢复所选文件…")
        self.restore.setAutoDefault(False)
        self.restore.setEnabled(False)
        footer.addWidget(self.restore)
        layout.addLayout(footer)
        self.record.clicked.connect(self._toggle)
        self.turns.currentIndexChanged.connect(self._select_turn)
        self.files.itemSelectionChanged.connect(self._preview)
        self.cancel_restore = PushButton("取消")
        self.confirm_restore = PushButton("确认恢复")
        for button in (self.cancel_restore, self.confirm_restore):
            footer.addWidget(button)
            button.hide()
        self.restore.clicked.connect(self._ask_restore)
        self.cancel_restore.clicked.connect(self._cancel_restore)
        self.confirm_restore.clicked.connect(self._restore)
        self._pending_job = None
        self._job_timer = QTimer(self)
        self._job_timer.timeout.connect(self._take_result)
        self._job(lambda: TurnSnapshots(workdir), self._opened)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        orientation = Qt.Vertical if event.size().width() < 560 else Qt.Horizontal
        if self.split.orientation() != orientation:
            self.split.setOrientation(orientation)
            self.split.setSizes([100, 270] if orientation == Qt.Vertical else [210, 460])

    def _job(self, fn, receive):
        self.record.setEnabled(False)
        self.turns.setEnabled(False)
        self.files.setEnabled(False)
        self.restore.setEnabled(False)
        self.review.setEnabled(False)
        self.status.setText("正在读取工作树…")
        self.cancel_pending()
        # 线程只持有 Python 结果对象。页面销毁时 Qt 自动停止子计时器，
        # 即使 Git 调用仍在执行，线程也无需触碰窗口或已销毁的信号对象。
        result = Future()
        self._pending_job = (result, receive)

        def run():
            if not result.set_running_or_notify_cancel():
                return
            try:
                value = fn()
            except Exception as exc:
                result.set_result((None, str(exc)))
            else:
                result.set_result((value, None))

        QThreadPool.globalInstance().start(run)
        self._job_timer.start(16)

    def cancel_pending(self):
        self._job_timer.stop()
        if self._pending_job is not None:
            self._pending_job[0].cancel()
            self._pending_job = None

    def _take_result(self):
        if self._pending_job is None or not self._pending_job[0].done():
            return
        result, receive = self._pending_job
        self._job_timer.stop()
        self._pending_job = None
        value, error = result.result()
        self.record.setEnabled(hasattr(self, "store"))
        self.turns.setEnabled(True)
        self.files.setEnabled(True)
        self.restore.setEnabled(bool(self.files.selectedItems()))
        self.review.setEnabled(bool(self._patch))
        self.status.setText(error or "")
        if error is None:
            receive(value)
        elif hasattr(self, "store"):
            self.record.setChecked(self.store.marker.exists())

    def _opened(self, store):
        self.store = store
        self.record.setChecked(store.marker.exists())
        self._job(store.list, self._show_turns)

    def _show_turns(self, turns):
        if not turns:
            self.empty.setText("还没有回合记录" if self.record.isChecked() else "开启「记录后续回合」后，可在这里查看文件差异。")
            self.restore.hide()
            return
        self.stack.setCurrentIndex(1)
        self.turns.blockSignals(True)
        for turn in turns:
            try:
                stamp = datetime.strptime(turn[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                label = stamp.astimezone().strftime("%Y-%m-%d   %H:%M:%S")
            except ValueError:
                label = turn
            self.turns.addItem(label, userData=turn)
        self.turns.blockSignals(False)
        self.turns.setCurrentIndex(0)
        self._select_turn()

    def _toggle(self, enabled):
        marker = self.store.marker
        self._job(lambda: marker.touch() if enabled else marker.unlink(missing_ok=True), lambda _: self._show_turns([]) if self.turns.count() == 0 else None)

    def _select_turn(self, *_):
        self._patch = b""
        turn = self.turns.currentData()
        store = self.store
        self._job(lambda: store.files(turn), self._show_files)

    def _show_files(self, paths):
        self.files.blockSignals(True)
        self.files.clear()
        for path in paths:
            item = QListWidgetItem(AppIcon.DOCUMENT.icon(), path)
            item.setToolTip(path)
            item.setSizeHint(QSize(0, 32))
            self.files.addItem(item)
        self.file_count.setText(f"改动文件   {len(paths)}")
        self.files.blockSignals(False)
        self.diff.clear()
        self.change_counts.clear()
        self.restore.setEnabled(False)
        if paths:
            self.files.setCurrentRow(0)

    def _selection(self):
        return self.turns.currentData(), [item.text() for item in self.files.selectedItems()]

    def _preview(self):
        self._patch = b""
        self.review.setEnabled(False)
        turn, paths = self._selection()
        self.change_counts.clear()
        self.restore.setEnabled(bool(paths))
        self.preview_title.setText(Path(paths[0]).name if len(paths) == 1 else f"差异预览 · {len(paths)} 个文件")
        self.preview_title.setToolTip("\n".join(paths))
        if paths:
            store = self.store
            self._job(lambda: store.changes(turn, paths), self._show_patch)
        else:
            self.diff.clear()

    def _open_review(self):
        if self._patch:
            self.reviewRequested.emit(self._patch.decode("utf-8", "replace"), self.store.root)

    def _show_patch(self, patch):
        self._patch = patch
        self.review.setEnabled(bool(patch))
        lines = patch[:200000].decode("utf-8", "replace").splitlines()
        visible = []
        added = removed = 0
        in_hunk = False
        multiple = len(self.files.selectedItems()) > 1
        for line in lines:
            if line.startswith("diff --git "):
                in_hunk = False
                if multiple:
                    visible.append(line)
            elif line.startswith("@@"):
                in_hunk = True
                visible.append(line)
            elif in_hunk or not line.startswith(("index ", "--- ", "+++ ")):
                visible.append(line)
                added += int(in_hunk and line.startswith("+"))
                removed += int(in_hunk and line.startswith("-"))
        self.diff.setPlainText("\n".join(visible))
        if len(patch) <= 200000:
            self.change_counts.setText(f'<span style="color:{Colors.SUCCESS}">+{added}</span>'
                                       f' &nbsp; <span style="color:{Colors.ERROR}">−{removed}</span>')
        if len(patch) > 200000:
            self.status.setText("差异较大，仅显示前 200 KB。")

    def _ask_restore(self):
        _, paths = self._selection()
        if not paths:
            return
        self.status.setText(f"将 {len(paths)} 个文件恢复到回合开始时？")
        for control in (self.files, self.turns, self.record):
            control.setEnabled(False)
        self.restore.hide()
        self.review.hide()
        self.cancel_restore.show()
        self.confirm_restore.show()
        self.cancel_restore.setFocus()

    def _cancel_restore(self):
        self.confirm_restore.hide()
        self.cancel_restore.hide()
        self.status.clear()
        self.restore.show()
        self.review.show()
        for control in (self.files, self.turns, self.record):
            control.setEnabled(True)

    def _restore(self):
        turn, paths = self._selection()
        self._cancel_restore()
        if paths:
            store = self.store
            self._job(lambda: store.changes(turn, paths, restore=True),
                      lambda _: self.status.setText("已恢复所选文件。"))
