"""回复末尾的文件变更清单。"""

from pathlib import Path
from time import perf_counter
from uuid import uuid4

from PyQt5 import sip
from PyQt5.QtCore import QPointF, QSize, Qt, QThreadPool, QTimer, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import (
    QWIDGETSIZE_MAX,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from drifox_zero.sdk import (
    Animations,
    Colors,
    ElidedLabel,
    InfoBar,
    InlinePanelStyle as Style,
    TabManagerWindow,
    is_light_theme,
    pool_for,
    qcolor_from_token,
    retarget,
)

from .snapshots import Changes, compute_review_task


_REVIEW_HINT = "使用 code-reviewer 子代理审查本回合改动"


def _row_operations(row, sid):
    """单个文件的版本链必须完整。缺失任一环时仅展示统计或已有补丁。"""
    ops = row.get("operations")
    if not ops or not isinstance(ops, (list, tuple)):
        return ()
    path = row.get("path")
    if not isinstance(path, str) or not path:
        return ()
    for op in ops:
        if not isinstance(op, dict) or op.get("file_path") != path or op.get("session_id", sid) != sid:
            return ()
        backup = op.get("backup_path")
        if not isinstance(backup, str) or not backup or not Path(backup).name:
            return ()
    return ops


def _iter_operations(rows, sid):
    for row in rows:
        yield from _row_operations(row, sid)


def _write_receipts(pool, session_id, rows):
    """只使用当前变更卡片确实涉及的写入，不把会话总数当作这次审查的依据。"""
    key = "service.fox-runtime:receipts"
    try:
        if pool is None or key not in pool:
            return ""
        ids = list(dict.fromkeys(op["call_id"] for op in _iter_operations(rows, session_id) if op.get("call_id")))
        stats = pool[key](session_id, ids) if ids else None
        if stats:
            matched, verified = int(stats["matched"]), int(stats["verified"])
            if 0 <= verified <= matched <= len(ids):
                return f"Fox 最近一轮匹配 {matched} 次写入，其中 {verified} 次通过回读核验。"
    except Exception:
        pass
    return ""


class _FileGlyph(QWidget):
    """文件轮廓和代码标记，使用行内次要文字色。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(16, 16)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color = qcolor_from_token(Colors.REALTIME_TEXT_SECONDARY)
        painter.setPen(QPen(color, 1.25, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for points in (
            [(2.5, 7), (2.5, 2), (3.5, 1), (9, 1), (13.5, 5.5), (13.5, 14), (12.5, 15), (10.5, 15)],
            [(9, 1), (9, 5.5), (13.5, 5.5)],
            [(3.5, 9.5), (1.5, 11.5), (3.5, 13.5)],
            [(6.5, 9.5), (8.5, 11.5), (6.5, 13.5)],
        ):
            painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))


class _FileChevron(QWidget):
    """只重绘行尾的 14px，避免鼠标经过每一行时来回设置样式表。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(14, 16)
        self.progress = 0.0
        self._slide = None

    def point(self, active):
        target = float(active)
        if self._slide is None and not active:
            return
        if self._slide is None:
            self._slide = QVariantAnimation(self)
            self._slide.valueChanged.connect(self._move)
        if self._slide.state() and self._slide.endValue() == target:
            return
        if not retarget(
            self._slide,
            self.progress,
            target,
            epsilon=1 / 255,
            duration=round(Animations.HOVER_MS * max(1 / 3, abs(target - self.progress))),
            curve=Animations.EASE_HOVER,
        ):
            self._move(target)

    def _move(self, value):
        self.progress = value
        self.update()

    def hideEvent(self, event):
        if self._slide is not None:
            self._slide.stop()
        self.progress = 0.0
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color = qcolor_from_token(Colors.REALTIME_TEXT_SECONDARY)
        if self.progress:
            accent = qcolor_from_token(Colors.TEXT_ACCENT)
            color.setRgb(*(round(a + (b - a) * self.progress) for a, b in zip(color.getRgb(), accent.getRgb())))
        painter.setPen(QPen(color, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if self.progress and Animations.motion_enabled():
            painter.translate(2 * self.progress, 0)
        painter.drawPolyline(QPolygonF([QPointF(5, 4.5), QPointF(8.5, 8), QPointF(5, 11.5)]))


class _FileChangeRow(QFrame):
    """单行文件变更条目：整行 hover 高亮，点击/回车打开该文件的差异。"""

    activated = pyqtSignal(object)

    def __init__(self, path: Path, display: Path, change: dict, parent=None):
        super().__init__(parent)
        self._change = change
        self.setObjectName("fileChangeRow")
        # 自定义 QWidget 子类不设 WA_StyledBackground 时 QSS 背景一行都不绘制；
        # WA_Hover 是 QSS :hover 伪状态对自定义控件生效的前提。
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAttribute(Qt.WA_Hover, True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        Style.layout_row(row)
        row.addWidget(_FileGlyph(self))
        directory_text = str(display.parent) if display.parent != Path(".") else ""
        self._directory = ElidedLabel(directory_text, self, elide_mode=Qt.ElideRight)
        self._directory.setObjectName("directory")
        self._directory.setTextFormat(Qt.PlainText)
        self._directory.setVisible(bool(directory_text))
        # 宽度分配（纯布局，实测勿再改）：
        # - 文件名 Preferred + stretch 0：sizeHint 是全文宽，布局优先满足，
        #   长路径不会把文件名挤成「Au…ua」；
        # - 目录 Ignored + stretch 1：不参与 sizeHint 竞争，只吃文件名剩下的空间。
        # 反面结论（均已实测）：两项都 Ignored 会按比例平分；目录改 Preferred 会因
        # sizeHint=全文宽 而撑满整行；在 resizeEvent 里用 setFixedWidth/setMaximumWidth
        # 手算会与 layout 二次分配打架，出现目录压住统计列或宽度棘轮。
        # ElidedLabel 构造时会自动挂全文 tooltip，这里清空：行内已有目录+文件名，
        # 悬停弹全路径会盖住下面的行。
        self._directory.setToolTip("")
        # 目录守一个最小可读宽度：长文件名 + 短目录（tests\widgets 这类）在窄行时
        # 会被布局压到 0，连 “te…” 都看不到。
        self._directory.setMinimumWidth(44)
        self._name = ElidedLabel(path.name, self)
        self._name.setTextFormat(Qt.PlainText)
        self._name.setToolTip("")
        self._name.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        # 文件名是识别文件的主键：守一个最小可读宽度。
        self._name.setMinimumWidth(72)
        row.addWidget(self._name, 0)
        if directory_text:
            row.addWidget(self._directory, 1)
        else:
            # 无父目录（如项目根下文件）：目录整项不入布局，改加弹性 spacer，
            # 否则剩余空间无人接收，统计列会被顶到行中间散开（实测 +47/−0 分离）。
            self._directory.setVisible(False)
            row.addStretch(1)
        self._added = QLabel(f"+{change['additions']}", self)
        self._added.setObjectName("added")
        self._removed = QLabel(f"−{change['deletions']}", self)
        self._removed.setObjectName("removed")
        self._added.setVisible(bool(change["additions"]))
        self._removed.setVisible(bool(change["deletions"]))
        self._chevron = _FileChevron(self)
        self.setAccessibleName(str(display))
        row.addWidget(self._added, 0)
        row.addWidget(self._removed, 0)
        row.addWidget(self._chevron, 0)

    def update_change(self, change):
        # 同一文件后续编辑可能只更新快照路径。点击要用新快照，焦点和控件保持不变。
        self._change = change
        for label, key, prefix in ((self._added, "additions", "+"), (self._removed, "deletions", "−")):
            value = change[key]
            if label.text() != f"{prefix}{value}":
                label.setText(f"{prefix}{value}")
                label.setVisible(bool(value))

    def enterEvent(self, event):
        super().enterEvent(event)
        self._chevron.point(True)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._chevron.point(self.hasFocus())

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._chevron.point(True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._chevron.point(self.underMouse() and self.isVisible())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self.activated.emit(self._change)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if event.modifiers() == Qt.NoModifier and key in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End):
            # 只访问已经就绪的行，方向键不强制把剩余文件同步建完。
            rows = self.parentWidget().layout()
            i = rows.indexOf(self)
            target = {Qt.Key_Up: i - 1, Qt.Key_Down: i + 1, Qt.Key_Home: 0, Qt.Key_End: rows.count() - 1}[key]
            if 0 <= target < rows.count():
                rows.itemAt(target).widget().setFocus(Qt.TabFocusReason)
            event.accept()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            if not event.isAutoRepeat():
                self.activated.emit(self._change)
            event.accept()
            return
        super().keyPressEvent(event)


class _FileGrid(QGridLayout):
    """外层只裁切底部，避免过渡中 Qt 把文件行挤在一起。"""

    def setGeometry(self, rect):
        extra = max(0, self.sizeHint().height() - rect.height())
        super().setGeometry(rect.adjusted(0, 0, 0, extra))


class FileChangesPanel(QFrame):
    heightChanged = pyqtSignal()
    summaryChanged = pyqtSignal()
    reviewReady = pyqtSignal(object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.host = None
        self.session_id = None
        self.rows = []
        self.expanded = False  # 是否显示前三项之外的文件
        self.undo_view = None
        self.setObjectName("changesBody")
        body_layout = QVBoxLayout(self)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(4)
        self._row_timer = QTimer(self)
        self._row_timer.setSingleShot(True)
        self._row_timer.timeout.connect(self._append_rows)
        self._row_root = None
        self._reports = None
        self._file_wrap = QWidget(self)
        self.files = _FileGrid(self._file_wrap)
        self.files.setContentsMargins(0, 0, 0, 0)
        self.files.setColumnStretch(0, 1)
        self.files.setHorizontalSpacing(8)
        self.files.setVerticalSpacing(1)
        body_layout.addWidget(self._file_wrap)
        self._file_motion = QVariantAnimation(self)
        self._file_motion.valueChanged.connect(self._step_files)
        self.more = QPushButton(self)
        self.more.setObjectName("moreFiles")
        self.more.setCursor(Qt.PointingHandCursor)
        self.more.clicked.connect(self.toggle_files)
        self.footer = QGridLayout()
        self.footer.setContentsMargins(0, 0, 7, 3)
        self.footer.setSpacing(2)
        self.footer.setColumnStretch(0, 1)
        body_layout.addLayout(self.footer)
        # 审查按钮在窄栏会换行，展开入口始终贴近文件行，避免切换布局时上下抖动。
        self.footer.addWidget(self.more, 0, 0, Qt.AlignLeft | Qt.AlignTop)
        self._stacked_actions = None

        self._action_bar = QWidget(self)
        actions = QHBoxLayout(self._action_bar)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        actions.addStretch(1)
        self.diff = QToolButton(self)
        self.undo = QToolButton(self)
        self.review = QToolButton(self)
        self._actions = (
            (self.undo, "撤销", "撤销", self.undo_changes),
            (self.diff, "查看", "差异对比", self.view_changes),
            (self.review, "审查", "Search", self.start_review),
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
        self.diff.setToolTip("查看本回合所有文件的合并差异（点击单行可只看该文件）")
        self.review.setToolTip(_REVIEW_HINT)
        self.footer.addWidget(self._action_bar, 0, 1, Qt.AlignRight)
        self.reviewReady.connect(self._review_ready, Qt.QueuedConnection)
        self.refresh_style()

    def refresh_style(self):
        light = is_light_theme()
        self._added_color, self._removed_color = ("#217348", "#ac4046") if light else ("#84d5a5", "#ee9290")
        self.summaryChanged.emit()
        self.setStyleSheet(f"""
            QFrame#changesBody {{ background: transparent; border: none; }}
            {Style.row_css("fileChangeRow")}
            QLabel {{ {Style.text_css()} border: none; }}
            QLabel#directory {{ {Style.text_css(secondary=True)} }}
            QLabel#added, QLabel#removed {{ {Style.text_css(secondary=True)} }}
            QLabel#added {{ color: {self._added_color}; }}
            QLabel#removed {{ color: {self._removed_color}; }}
            {Style.action_css("QToolButton")}
        """)
        Style.style_more(self.more, self.expanded)
        for button, _, icon, _ in self._actions:
            button.setIcon(Style.icon(icon))
            button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        # 依据当前主题与字体的实际按钮宽度切换，避免放大字体或窄分栏时撑宽气泡。
        self._label_width = sum(button.sizeHint().width() for button, *_ in self._actions) + 26
        self._fit_actions(self.width())

    def _fit_actions(self, width):
        more_width = 0 if self.more.isHidden() else self.more.sizeHint().width() + 6
        style = Qt.ToolButtonIconOnly if width < self._label_width + more_width else Qt.ToolButtonTextBesideIcon
        for button, *_ in self._actions:
            button.setToolButtonStyle(style)
        stacked = width < self._action_bar.sizeHint().width() + more_width + 22
        if stacked != self._stacked_actions:
            self._stacked_actions = stacked
            self.footer.removeWidget(self._action_bar)
            if stacked:
                self.footer.addWidget(self._action_bar, 1, 0, 1, 2, Qt.AlignRight)
            else:
                self.footer.addWidget(self._action_bar, 0, 1, Qt.AlignRight)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_actions(event.size().width())

    def _notify_height(self):
        self.layout().invalidate()
        self.updateGeometry()
        self.heightChanged.emit()

    def set_changes(self, rows, host, sid):
        rebound = self.host is not host or self.session_id != sid
        if rebound and self._reports is not None:
            self._reports.clear()
        # 相等的行对象也可能被原地修改，先比对打开撤销时的操作副本。
        review = self.undo_view
        if review is not None and (
            rebound
            or sip.isdeleted(review)
            or review.closed
            or not review.matches(host, sid, list(_iter_operations(rows, sid)))
        ):
            self._close_undo()
        self.host, self.session_id = host, sid
        note = _write_receipts(pool_for("system-file-changes", surface="ui", host=host), sid, rows)
        self.review.setToolTip(_REVIEW_HINT + ("\n" + note if note else ""))
        snapshots = any(_row_operations(row, sid) for row in rows)
        partial = any(row.get("inline_diff") for row in rows)
        self._action_bar.setEnabled(snapshots or partial)
        self.undo.setEnabled(snapshots)
        if not rebound and self.rows == rows:
            return
        if rebound or len(rows) <= 3:
            self._stop_files()
        self.rows = rows
        self.undo.setToolTip("仅有工具差异的文件没有快照，无法撤销" if partial else "撤销")
        self.summaryChanged.emit()
        self._render_rows()

    def inline_tab(self):
        if self.rows:
            summary = self.panel_summary()
            return dict(
                title="更改",
                icon="差异对比",
                count=str(len(self.rows)),
                extra=summary["diff"],
                summary=summary["description"],
            )

    def panel_summary(self):
        count = len(self.rows)
        additions = sum(row["additions"] for row in self.rows)
        deletions = sum(row["deletions"] for row in self.rows)
        diff = (
            f'<span style="color: {self._added_color}">+{additions}</span>'
            f'&nbsp; <span style="color: {self._removed_color}">−{deletions}</span>'
        )
        cumulative = sum("inline_diff" in row for row in self.rows)
        label = ("按次累计 " if cumulative == count else "含累计值 ") if cumulative else ""
        diff = label + diff
        return {
            "html": f"{count} 个文件&nbsp;&nbsp; {diff}",
            "diff": diff,
            "description": f"{count} 个文件，{label}新增 {additions} 行，删除 {deletions} 行",
        }

    def toggle_files(self):
        self._row_timer.stop()
        # 反向时布局可能还没应用上一帧的高度，沿用已提交给宿主的裁切值，避免跳回旧位置。
        wrap = self._file_wrap
        start = wrap.maximumHeight() if self._file_motion.state() else wrap.height()
        self._file_motion.stop()
        self.expanded = not self.expanded
        Style.style_more(self.more, self.expanded)
        if not self.isVisible() or len(self.rows) <= 3 or not Animations.motion_enabled():
            self._stop_files()
            self._render_rows()
            return

        # 先锁住当前可见高度再增行；收起时保留后续行，等裁切到前三行才回收。
        self._file_wrap.setMaximumHeight(start)
        if self.expanded:
            self._render_rows()
        else:
            self._retained_rows = self.files.count()
            self._update_more()
        self._file_height = float(start)
        self._file_progress = 0.0
        if not retarget(
            self._file_motion,
            0.0,
            1.0,
            duration=Animations.ENTER_MS if self.expanded else Animations.EXIT_MS,
            curve=Animations.EASE_ENTER if self.expanded else Animations.EASE_EXIT,
            on_finished=self._finish_files,
        ):
            self._finish_files()

    def _step_files(self, progress):
        # 大清单分帧建行，按剩余进度追随最新自然高度，不因新一批到达重启动画。
        if self.expanded:
            target = self.files.sizeHint().height()
        else:
            target = sum(self.files.itemAt(i).sizeHint().height() for i in range(3)) + 2 * self.files.verticalSpacing()
        fraction = (progress - self._file_progress) / (1.0 - self._file_progress)
        self._file_progress = progress
        self._file_height += (target - self._file_height) * fraction
        height = round(self._file_height)
        if height != self._file_wrap.maximumHeight():
            self._file_wrap.setMaximumHeight(height)
            self._notify_height()

    def _stop_files(self):
        self._file_motion.stop()
        self._file_wrap.setMaximumHeight(QWIDGETSIZE_MAX)

    def _finish_files(self):
        self._stop_files()
        if self.expanded:
            self._notify_height()
        else:
            self._render_rows()

    def _session_workdir(self):
        """按面板归属会话取工作目录；后台会话不能用窗口当前会话的目录。"""
        if self.host is None:
            return ""
        getter = Changes(self.host).directory
        if self.session_id:
            try:
                path = getter(self.session_id)
            except Exception:
                path = ""
            if path:
                return path
        return self.host._get_current_workdir()

    def _row_limit(self):
        if self.expanded:
            return len(self.rows)
        # 收起期间的后台更新仍复用可见行，不提前删掉裁切区内的文件。
        return min(self._retained_rows if self._file_motion.state() != QVariantAnimation.Stopped else 3, len(self.rows))

    def _render_rows(self):
        self._row_timer.stop()
        root = self._session_workdir()
        limit = self._row_limit()
        # 后台统计刷新和开合都保留相同的前缀。更新统计时不重建已有的文件行。
        keep = 0
        geometry_changed = False
        if self._row_root == root:
            for index in range(min(limit, self.files.count())):
                row = self.files.itemAt(index).widget()
                change = self.rows[index]
                if row._change["path"] != change["path"]:
                    break
                if row._change is not change:
                    row.update_change(change)
                keep += 1
        self._row_root = root
        while self.files.count() > keep:
            widget = self.files.takeAt(self.files.count() - 1).widget()
            widget.hide()
            widget.deleteLater()
            geometry_changed = True
        button_changed = self._update_more()
        if keep < limit:
            self._append_rows()
        elif geometry_changed or button_changed:
            self._notify_height()

    def _update_more(self):
        self.more.setVisible(len(self.rows) > 3)
        text = "收起" if self.expanded else f"展开其余 {max(0, len(self.rows) - 3)} 个文件"
        if self.more.text() == text:
            return False
        self.more.setText(text)
        self._fit_actions(self.width())
        return True

    def _append_rows(self):
        # 小清单一次可用。大批量更改分帧建行，下一拍只读取最新数据。
        deadline = perf_counter() + 0.003
        root = self._row_root
        limit = self._row_limit()
        for index in range(self.files.count(), limit):
            change = self.rows[index]
            path = Path(change["path"])
            display = path.relative_to(root) if root and path.is_relative_to(root) else path
            row = _FileChangeRow(path, display, change, self._file_wrap)
            row.activated.connect(self._open_row_diff)
            self.files.addWidget(row, index, 0, 1, 3)
            # 已显示的父控件下 Qt 默认下一拍才 show，新行要参与本帧的高度测量。
            if self._file_wrap.isVisible():
                row.show()
            if index >= 5 and index + 1 < limit and perf_counter() >= deadline:
                # 让出本轮事件循环。Windows 的 1 ms 计时可能逐批等满一个系统时钟周期。
                self._row_timer.start(0)
                break
        # 裁切动画期间实际占高由 _step_files 逐帧上报；同一帧内的建行批次不重复触发宿主布局。
        if not self._row_timer.isActive() or self._file_motion.state() == QVariantAnimation.Stopped:
            self._notify_height()

    def _is_current(self):
        return (
            self.host is not None
            and not sip.isdeleted(self.host)
            and (self.host._current_session_id_for_extras() == self.session_id)
        )

    def _operations(self):
        return list(_iter_operations(self.rows, self.session_id))

    def _open_row_diff(self, change):
        """单行点击：只渲染该文件的回合净差异。"""
        self._queue_diff([change], Path(change["path"]).name)

    def view_changes(self):
        self._queue_diff(self.rows, "差异审阅")

    def _queue_diff(self, rows, title):
        if not self._is_current():
            return
        operations = list(_iter_operations(rows, self.session_id))
        patches = tuple(row["inline_diff"] for row in rows if row.get("inline_diff"))
        if not operations and not patches:
            return
        if self._reports is None:
            from drifox_zero.sdk import DiffReportQueue

            self._reports = DiffReportQueue(self)
        self._reports.request(self.host, self.session_id, operations, title=title, patches=patches)

    def _close_undo(self):
        review, self.undo_view = self.undo_view, None
        if review is not None and not sip.isdeleted(review):
            review.close_review()

    def undo_changes(self):
        if not self._is_current() or not self.undo.isEnabled():
            return
        from .undo import ChangesUndoReview

        operations = self._operations()
        if not operations:
            return
        pending = self.host.__dict__.get("_pending_file_undo")
        if pending is not None:
            pending.close_review()
        review = ChangesUndoReview(TabManagerWindow.get_instance(), self.host, operations)
        review.confirmed.connect(self._restore)
        self.undo_view = review
        self.host._pending_file_undo = review
        review.open()

    def _restore(self, selected):
        # 旧窗口的信号不得消耗新窗口的授权。
        review = self.undo_view
        if review is None or self.sender() is not review or not review.closed:
            return
        self.undo_view = None
        if (
            selected
            and selected == review.confirmed_operations
            and self.undo.isEnabled()
            and self._is_current()
            and self.host.__dict__.get("_pending_file_undo") is None
            and review.matches(self.host, self.session_id, self._operations())
        ):
            result = Changes(review.owner).rollback(selected)
            review.owner._show_undo_result(result)

    def start_review(self):
        if not self._is_current() or not self.review.isEnabled():
            return
        self.review.setEnabled(False)
        rows = self.rows
        sid = self.session_id

        def compute():
            result, error = None, ""
            try:
                result = compute_review_task(
                    [row for row in rows if row.get("inline_diff") or _row_operations(row, sid)]
                )
                result["source"] = (sid, rows)
            except Exception as exc:
                error = str(exc)
            if not sip.isdeleted(self):
                self.reviewReady.emit(result, error)

        QThreadPool.globalInstance().start(compute)

    def _review_ready(self, result, error):
        self.review.setEnabled(True)
        if not self._is_current():
            return
        if result and (result["source"][0] != self.session_id or result["source"][1] is not self.rows):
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
            description = result["task_description"]
            note = _write_receipts(pool, self.session_id, self.rows)
            if note:
                description += f"\n\n{note}回读只核对写入内容，请独立审查逻辑和测试覆盖。"
            started = service.execute_task(
                task_id=f"review_{uuid4().hex}",
                agent_name="code-reviewer",
                task_description=description,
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
        self._row_timer.stop()
        self._stop_files()
        if self._reports is not None:
            self._reports.clear()
        self._close_undo()
        self.host = None
