"""在工作台选择要随消息一起撤销的文件改动。"""

import sys
from functools import partial
from pathlib import Path
from time import monotonic

from PyQt5 import sip
from PyQt5.QtCore import QRect, QSignalBlocker, Qt, pyqtSignal
from PyQt5.QtGui import QPainter
from PyQt5.QtWidgets import QHBoxLayout, QListWidgetItem, QStackedWidget, QVBoxLayout, QWidget

from ..qt.controls import BodyLabel, CheckBox, ListWidget, PrimaryPushButton, PushButton, StrongBodyLabel
from ..qt.config import qconfig
from ..utils.design_tokens import Colors, ControlMetrics, font_size_css, get_unified_scrollbar_style, qcolor_from_token
from ..utils.motion import Animations, LoopTimer
from ..utils.theme_manager import is_light_theme
from ._bounded_caches import _BoundedLRUCache
from .diff_report_task import DiffReportTask
from .diff_review_tab import DiffReviewView
from .diff_snapshot import snapshot_digest
from .ui_helpers import generate_diff_html
from .waiting_dots import DOTS_WIDTH, PERIOD_MS, paint_waiting_dots


def _file_state(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


def _build_preview(target, backup, current_state, backup_state, light, cache):
    # 排队期间文件可能已变大或已被替换。沿用打开时的大小限制和状态快照。
    if _file_state(target) != current_state or _file_state(backup) != backup_state:
        raise OSError("文件状态已变化")
    current = target.read_bytes() if current_state is not None else b""
    before = backup.read_bytes()
    if not current and not before:
        return ""
    if b"\x00" in current or b"\x00" in before:
        raise UnicodeError
    # 同尺寸、同时间戳也可能已经改写。读完两份文件后只复用内容完全相同的差异报告。
    key = target, light, snapshot_digest(current), snapshot_digest(before)
    cached = cache.get(key)
    if cached is not None:
        return cached
    html = generate_diff_html(current.decode(), before.decode(), target, file_path=target, light=light)
    if html and sys.getsizeof(html) <= 4 * 1024 * 1024:
        cache[key] = html
    return html


class _PreviewNotice(BodyLabel):
    """差异预览与会话加载共用等待提示。告警不播放动效。"""

    def __init__(self, parent):
        super().__init__(parent)
        self._busy = False
        self._clock = LoopTimer(self, 60, self._tick)

    def set_busy(self, busy):
        self._busy = busy
        if busy and Animations.motion_enabled():
            self._clock.start()
        else:
            self._clock.stop()
        self.update()

    def _dots_rect(self):
        return QRect(
            (self.width() - DOTS_WIDTH) // 2, self.height() // 2 - self.fontMetrics().height() - 12, DOTS_WIDTH + 2, 14
        )

    def _tick(self):
        self.update(self._dots_rect())

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._busy:
            return
        dots = self._dots_rect()
        if dots.top() < 0 or not dots.intersects(event.rect()):
            return
        phase = monotonic() * 1000 / PERIOD_MS % 1 if self._clock.active else None
        painter = QPainter(self)
        paint_waiting_dots(painter, qcolor_from_token(Colors.TEXT_ACCENT), dots.x(), dots.center().y(), phase)
        painter.end()


class FileUndoReview(QWidget):
    confirmed = pyqtSignal(list)
    keep_label = "只撤销消息"
    restore_label = "还原所选并撤销"

    def __init__(self, host, owner, operations):
        super().__init__(owner)
        self.host = host
        self.owner = owner
        self.session_id = owner._current_session_id
        self.panel = getattr(host, "workbench_panel", None)
        self.tab_id = f"file-undo-{id(self)}"
        # 文件级回滚只需要该文件在撤销范围内最早的快照。
        self.first_operations = {}
        for op in operations:
            self.first_operations.setdefault(op["file_path"], op)
        self.states = {}
        self.closed = False
        # 同一窗口的构建任务串行执行，缓存仅由工作线程访问，最多保留三份报告。
        self._preview_cache = _BoundedLRUCache(3)
        self._running_preview = None
        self._requested_preview = None
        self._waiting_for_page = False

        layout = QVBoxLayout(self)
        self.select_all = CheckBox("全选", self)
        self.select_all.clicked.connect(self._toggle_all)
        layout.addWidget(self.select_all)
        self.files = ListWidget(self)
        self.files.setAccessibleName("选择要还原的文件")
        self.files.setUniformItemSizes(True)
        self.files.setTextElideMode(Qt.ElideMiddle)
        layout.addWidget(self.files)
        root = owner._get_current_workdir()
        for path in self.first_operations:
            target = Path(path)
            label = target.relative_to(root) if root and target.is_relative_to(root) else target
            item = QListWidgetItem(str(label))
            item.setData(Qt.UserRole, path)
            try:
                state = self._state(path)
                self.states[path] = state
            except (OSError, ValueError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) else "备份或文件不可读"
                item.setText(f"{label}（{reason}）")
                item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
            else:
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked)
            item.setToolTip(path)
            self.files.addItem(item)

        self._refresh_list_style()
        qconfig.themeChanged.connect(self._refresh_list_style)
        self.preview_title = StrongBodyLabel("当前内容 → 还原后", self)
        layout.addWidget(self.preview_title)
        self.preview = DiffReviewView(self, root)
        self.preview.loadFinished.connect(self._page_loaded)
        self.notice = _PreviewNotice(self)
        self.notice.setTextFormat(Qt.PlainText)
        self.notice.setWordWrap(True)
        self.notice.setAlignment(Qt.AlignCenter)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.preview)
        self.pages.addWidget(self.notice)
        layout.addWidget(self.pages, 1)

        buttons = QHBoxLayout()
        self.cancel = PushButton("取消", self)
        self.keep = PushButton(self.keep_label, self)
        self.keep.setVisible(bool(self.keep_label))
        self.restore = PrimaryPushButton(self.restore_label, self)
        self.cancel.clicked.connect(self.close_review)
        self.keep.clicked.connect(lambda: self._submit(set()))
        self.restore.clicked.connect(lambda: self._submit(self._selected_paths()))
        for button in (self.cancel, self.keep, self.restore):
            buttons.addWidget(button)
        layout.addLayout(buttons)

        self.files.currentItemChanged.connect(self._preview_file)
        # 初始状态只有可还原项被勾选，构造时已按路径去重。
        self._checked = set(self.states)
        self.files.itemChanged.connect(self._update_selection)
        self.files.setCurrentRow(0)
        self._update_selection()
        owner.destroyed.connect(self.close_review)
        if self.panel is not None:
            host.activeTabChanged.connect(self.sync_owner)

    def _refresh_list_style(self):
        radius = ControlMetrics.RADIUS
        self.files.setStyleSheet(
            f"""
            QListWidget {{
                background: {Colors.CONTENT_BG}; color: {Colors.TEXT_PRIMARY}; {font_size_css(13)}
                border: 1px solid {Colors.BORDER}; border-radius: {radius}px; outline: none; padding: 3px;
            }}
            QListWidget:focus {{ border-color: {Colors.INPUT_FOCUS_BORDER}; }}
            QListWidget::item {{ padding: 5px 8px; border-radius: {radius - 2}px; }}
            QListWidget::item:hover {{ background: {Colors.HOVER_BG}; }}
            QListWidget::item:selected {{ background: {Colors.SELECTED_BG}; color: {Colors.TEXT_PRIMARY}; }}
            """
            + get_unified_scrollbar_style(6)
        )
        self.files.setFixedHeight(min(150, self.files.sizeHintForRow(0) * self.files.count() + 10))

    def open(self):
        if self.panel is None:
            self.setWindowFlag(Qt.Window)
            self.setWindowTitle("撤销更改")
            self.resize(640, 520)
            self.show()
        else:
            if not self.host.is_workbench_visible():
                self.host.set_workbench_visible(True, auto=True)
            self.panel.open_card_tab(self.tab_id, "撤销更改", self, on_close=self.close_review)

    def sync_owner(self):
        if self.owner._current_session_id != self.session_id or (
            self.panel is not None and self.host.get_current_window() is not self.owner
        ):
            self.close_review()

    def closeEvent(self, event):
        self.close_review()
        super().closeEvent(event)

    def close_review(self):
        if self.closed:
            return
        self.closed = True
        self._preview_cache = None
        self.notice.set_busy(False)
        self._requested_preview = None
        if self.owner.__dict__.get("_pending_file_undo") is self:
            self.owner._pending_file_undo = None
        if self.panel is not None and not sip.isdeleted(self.panel):
            self.panel.close_card_tab(self.tab_id, user=True)
        self.deleteLater()

    def _state(self, path):
        backup = self.first_operations[path].get("backup_path")
        backup_state = _file_state(Path(backup)) if backup else None
        if backup_state is None:
            raise FileNotFoundError
        return _file_state(Path(path)), backup_state

    def _selected_paths(self):
        return {
            item.data(Qt.UserRole)
            for i in range(self.files.count())
            if (item := self.files.item(i)).checkState() == Qt.Checked
        }

    def _toggle_all(self):
        checked = len(self._checked) != len(self.states)
        with QSignalBlocker(self.files):
            for i in range(self.files.count()):
                item = self.files.item(i)
                if item.flags() & Qt.ItemIsUserCheckable:
                    item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self._checked = set(self.states) if checked else set()
        self._update_selection()

    def _update_selection(self, item=None):
        # 计数只处理本次变化。确认还原仍从列表读取实际选择并重新核验文件快照。
        if item is not None:
            path = item.data(Qt.UserRole)
            if path in self.states and item.checkState() == Qt.Checked:
                self._checked.add(path)
            else:
                self._checked.discard(path)
        count = len(self._checked)
        total = len(self.states)
        self.select_all.setText(f"全选（已选 {count} / {total} 个文件）")
        state = Qt.Unchecked
        if count:
            state = Qt.Checked if count == total else Qt.PartiallyChecked
        self.select_all.setCheckState(state)
        self.select_all.setEnabled(bool(total))
        self.restore.setEnabled(bool(count))

    def _show_notice(self, text, *, busy=False):
        # 提交校验的警告优先，迟到的预览不能盖掉它。
        self._requested_preview = None
        self._waiting_for_page = False
        self.notice.set_busy(busy)
        self.notice.setText(text)
        self.pages.setCurrentWidget(self.notice)

    def _preview_file(self, item):
        self._requested_preview = None
        self._waiting_for_page = False
        if self.closed or item is None:
            return
        path = item.data(Qt.UserRole)
        self.preview_title.setText("当前内容 → 还原后")
        if path not in self.states:
            self._show_notice(item.text())
            return
        target = Path(path)
        backup = Path(self.first_operations[path]["backup_path"])
        current_state, backup_state = self.states[path][:2]
        if backup_state[0] == 0 and not backup.name.endswith(".empty.bak"):
            self.preview_title.setText("还原后将删除此文件")
        elif current_state is None:
            self.preview_title.setText("还原后将重新创建此文件")
        if current_state and current_state[0] > self.owner.FILE_SNAPSHOT_MAX_BYTES:
            self._show_notice("当前文件较大，省略文本差异预览。")
            return
        if backup_state[0] > self.owner.FILE_SNAPSHOT_MAX_BYTES:
            self._show_notice("备份较大，省略文本差异预览。")
            return

        self._show_notice("正在生成差异预览", busy=True)
        build = partial(
            _build_preview, target, backup, current_state, backup_state, is_light_theme(), self._preview_cache
        )
        self._requested_preview = DiffReportTask(build, self._preview_done)
        self._start_preview()

    def _start_preview(self):
        # 方向键连按只保留最后一个目标，最多一项在途，无需等待旧结果才能操作列表。
        if self._running_preview is None and self._requested_preview is not None:
            self._running_preview = self._requested_preview
            self._running_preview.start()

    def _preview_done(self, task, html, error):
        self._running_preview = None
        if self.closed or self.owner._current_session_id != self.session_id:
            return
        if task is not self._requested_preview:
            self._start_preview()
            return
        self._requested_preview = None
        if error or not html:
            self._show_notice(error or self.preview_title.text())
            return
        # Servo 导航也需要时间。等新文档加载后再切页，避免在新文件名下展示上一份报告。
        self._waiting_for_page = True
        self.preview.load_report(html)

    def _page_loaded(self, ok):
        if not self._waiting_for_page or self.closed or self.owner._current_session_id != self.session_id:
            return
        self._waiting_for_page = False
        if ok:
            self.notice.set_busy(False)
            self.pages.setCurrentWidget(self.preview)
        else:
            self._show_notice("无法加载差异预览，请重新选择文件。")

    def _submit(self, paths):
        if self.closed:
            return
        self.sync_owner()
        if self.closed:
            return
        try:
            stale = any(self._state(path) != self.states[path] for path in paths)
        except OSError, ValueError:
            stale = True
        if stale:
            self._show_notice("所选文件或备份已变化，请从消息重新打开撤销更改。")
            return
        selected = [op for path, op in self.first_operations.items() if path in paths]
        self.close_review()
        self.confirmed.emit(selected)
