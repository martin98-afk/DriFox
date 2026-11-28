"""团队任务列表和消息泳道共享只读邮箱快照。"""

from concurrent.futures import ThreadPoolExecutor
from html import escape
from typing import cast
import sys

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QPalette
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QPushButton,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTextBrowser,
    QSplitter,
    QScrollBar,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.plugins.sdk import Colors, caps_for

from .appearance import BoardColors, BoardDelegate, BoardHeader
from .flow import STATES, FlowModel, clock_text, project


class TeamBoard(QWidget):
    def __init__(self, parent=None, context=None):
        super().__init__(parent)
        self._run_id = (context or {}).get("team_run_id")
        self._versions = {}
        self._members = []
        self._mailboxes = {}
        self._tasks = {}
        self._replies = {}
        self._selected = ""
        self._loaded = False
        self._reader = None
        self._future = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="team-board")
        self.destroyed.connect(lambda _, pool=self._executor: pool.shutdown(wait=False, cancel_futures=True))
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._poll)

        self._restore = dict((context or {}).get("view_state") or {})
        self._state = self._restore.get("state", "")
        self._selected = self._restore.get("task", "")
        self._event_key = self._restore.get("event")
        self.setObjectName("teamBoard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        if sys.platform == "win32":
            self.setFont(QFont("Microsoft YaHei UI"))
        self.colors = BoardColors(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 12)
        layout.setSpacing(10)
        heading = QHBoxLayout()
        self.team = QLabel("团队任务板")
        self.team.setObjectName("teamName")
        self.team.setTextFormat(Qt.TextFormat.PlainText)
        self.summary = QLabel("正在读取团队…")
        self.summary.setObjectName("summary")
        heading.addWidget(self.team)
        heading.addStretch()
        heading.addWidget(self.summary)
        layout.addLayout(heading)

        controls = QHBoxLayout()
        self.tabs = QStackedWidget()
        self.nav_buttons = []
        self.filter_buttons = []
        self.nav = QButtonGroup(self)
        self.filters = QButtonGroup(self)
        for i, name in enumerate(("任务列表", "消息泳道")):
            button = self._choice(name, "nav", self.nav, i)
            self.nav_buttons.append(button)
            controls.addWidget(button)
        controls.addStretch()
        self.filter_keys = ["", *STATES]
        for i, state in enumerate(self.filter_keys):
            button = self._choice(STATES.get(state, "全部"), "filter", self.filters, i)
            self.filter_buttons.append(button)
            button.setAccessibleName("筛选" + button.text())
            controls.addWidget(button)
        self.filter_buttons[self.filter_keys.index(self._state)].setChecked(True)
        layout.addLayout(controls)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["任务", "状态", "发送者", "负责人", "派单时间"])
        self.flow = QTableView()
        self.flow_model = FlowModel(self.flow)
        self.flow.setModel(self.flow_model)
        self.empty_labels = []
        for view in (self.table, self.flow):
            empty = QLabel("正在读取任务…", view.viewport())
            empty.setObjectName("empty")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            QVBoxLayout(view.viewport()).addWidget(empty)
            self.empty_labels.append(empty)
            view.setHorizontalHeader(BoardHeader(self, view, lanes=view is self.flow))
            view.setItemDelegate(BoardDelegate(self, view, lanes=view is self.flow))
            view.setEditTriggers(QAbstractItemView.NoEditTriggers)
            view.setSelectionBehavior(QAbstractItemView.SelectRows)
            view.setSelectionMode(QAbstractItemView.SingleSelection)
            view.setShowGrid(False)
            view.setWordWrap(False)
            view.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
            view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
            vertical = view.verticalHeader()
            assert vertical is not None
            vertical.hide()
            vertical.setDefaultSectionSize(42)
            self.tabs.addWidget(view)
        cast(BoardHeader, self.table.horizontalHeader()).setSectionResizeMode(0, QHeaderView.Stretch)
        for col, width in enumerate((80, 90, 90, 136), 1):
            self.table.setColumnWidth(col, width)
        self.tabs.setCurrentIndex(self._restore.get("tab", 0))
        self.nav_buttons[self.tabs.currentIndex()].setChecked(True)
        self.detail = QTextBrowser()
        self.detail.setOpenLinks(False)
        self.detail.setAccessibleName("任务详情")
        self.detail.setPlaceholderText("选择一个任务查看详情")
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(8)
        self.splitter.addWidget(self.tabs)
        self.splitter.addWidget(self.detail)
        self.splitter.setSizes(self._restore.get("sizes", [420, 145]))
        layout.addWidget(self.splitter)

        self.filters.idClicked.connect(lambda i: self.set_state(self.filter_keys[i]))
        self.nav.idClicked.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.table.itemSelectionChanged.connect(self._pick_task)
        selection = self.flow.selectionModel()
        assert selection is not None
        selection.currentRowChanged.connect(self._pick_event)
        self.refresh_theme()

    @staticmethod
    def _choice(label, name, group, index):
        button = QPushButton(label)
        button.setObjectName(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setCheckable(True)
        group.addButton(button, index)
        return button

    def _tab_changed(self, index):
        self.nav_buttons[index].setChecked(True)
        self._restore_selection()

    def set_state(self, state):
        self._state = state
        self.filter_buttons[self.filter_keys.index(state)].setChecked(True)
        self._render()

    def view_state(self):
        view = self.flow if self.tabs.currentIndex() else self.table
        return {
            "tab": self.tabs.currentIndex(),
            "state": self._state,
            "task": self._selected,
            "event": self._event_key,
            "sizes": self.splitter.sizes(),
            "scroll": (
                cast(QScrollBar, view.horizontalScrollBar()).value(),
                cast(QScrollBar, view.verticalScrollBar()).value(),
            ),
        }

    def refresh_theme(self):
        c = self.colors = BoardColors(QColor(Colors.CONTENT_BG).lightness() < 128)
        palette = self.palette()
        palette.setColor(QPalette.Base, QColor(c.surface))
        palette.setColor(QPalette.Text, QColor(c.ink))
        self.setPalette(palette)
        self.setStyleSheet(
            f"QWidget#teamBoard {{ background: {c.canvas}; }}"
            f"QLabel#teamName {{ font-size: 21px; font-weight: 650; color: {c.ink}; }}"
            f"QLabel#summary, QLabel#empty {{ font-size: 12px; color: {c.muted}; }}"
            f"QPushButton {{ font-size: 12px; border: none; border-radius: 8px; padding: 6px 10px;"
            f"color: {c.muted}; background: transparent; }}"
            f"QPushButton:hover {{ background: {c.tint}; color: {c.ink}; }}"
            f"QPushButton#nav:checked {{ background: {c.ink}; color: {c.surface}; font-weight: 600; }}"
            f"QPushButton#filter:checked {{ color: {c.roles[0]}; background: {c.selected}; font-weight: 600; }}"
            f"QTableView, QTextBrowser {{ background: {c.surface}; color: {c.ink}; border: 1px solid {c.line};"
            "border-radius: 10px; padding: 4px; }"
            f"QHeaderView, QHeaderView::section {{ background: {c.surface}; border: none; }}"
            f"QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}"
            f"QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 2px; }}"
            f"QScrollBar::handle {{ background: {c.muted}; border-radius: 2px; min-height: 24px; min-width: 24px; }}"
            "QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }"
            "QScrollBar::add-page, QScrollBar::sub-page, QSplitter::handle { background: transparent; }"
        )
        self._show_detail()
        self.update()

    def showEvent(self, a0):
        super().showEvent(a0)
        self._poll()
        self._timer.start()

    def hideEvent(self, a0):
        self._timer.stop()
        super().hideEvent(a0)

    def _poll(self):
        # 线程只读邮箱。UI 线程消费完成的快照，窗口销毁后没有跨线程回调。
        try:
            if self._future is not None:
                if not self._future.done():
                    return
                future, self._future = self._future, None
                self._accept(future.result())
            if self._reader is None:
                factory = caps_for("team.read", plugin="team-board", surface="ui")
                if factory is None:
                    self.summary.setText("团队读取能力不可用")
                    return
                self._reader = factory()
            self._future = self._executor.submit(self._reader.get_task_board_snapshot, self._versions.copy())
        except Exception as exc:
            self.summary.setText(f"读取失败：{exc}")
            self._versions = {}
            self._reader = None
            self._loaded = False

    def _accept(self, snapshot):
        members, versions = snapshot["members"], snapshot["versions"]
        if self._loaded and members == self._members and versions == self._versions:
            return
        self._loaded = True
        self._members, self._versions = members, versions
        self._mailboxes.update(snapshot["mailboxes"])
        self._mailboxes = {wid: self._mailboxes[wid] for wid in versions}
        label = next((m.get("team_label") for m in members if m.get("run_id", "") == self._run_id), "")
        self.team.setTextFormat(Qt.TextFormat.PlainText)
        self.team.setText(label or self._run_id or "未归属")
        self._render()

    def _render(self):
        lanes, tasks, events, self._replies = project(self._members, self._mailboxes, self._run_id)
        counts = {state: sum(task.get("status") == state for task in tasks.values()) for state in STATES}
        for i, state in enumerate(self.filter_keys):
            count = counts[state] if state else len(tasks)
            self.filter_buttons[i].setText(f"{STATES.get(state, '全部')}  {count}")
        self._tasks = {mid: mail for mid, mail in tasks.items() if not self._state or mail.get("status") == self._state}
        tag_order = sorted(tasks, key=lambda mid: (tasks[mid].get("created_at") or 0, mid))
        tags = {mid: f"#{i:02d}" for i, mid in enumerate(tag_order, 1)}
        events = [event for event in events if event.task_id in self._tasks]
        selected = self._selected
        for label in self.empty_labels:
            label.setText(f"没有{STATES[self._state]}的任务" if self._state else "团队收到的第一份任务会显示在这里")
            label.setVisible(not self._tasks)
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._tasks))
        ordered = sorted(self._tasks.values(), key=lambda m: (m.get("created_at") or 0, m["id"]), reverse=True)
        for row, m in enumerate(ordered):
            status = m.get("status", "")
            values = [
                m.get("subject") or "无标题任务",
                STATES.get(status, status),
                m.get("from_agent", ""),
                m.get("to_agent", ""),
                clock_text(m.get("created_at")),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, m["id"])
                tooltip = m.get("from_window") if col == 2 else m.get("to_window") if col == 3 else value
                item.setToolTip(tooltip or "")
                self.table.setItem(row, col, item)
        self.table.blockSignals(False)
        self.flow_model.replace(lanes, events, tags)
        self.flow.setColumnWidth(0, 78)
        self.flow.setColumnWidth(1, 218)
        header = cast(BoardHeader, self.flow.horizontalHeader())
        header.setMinimumSectionSize(86)
        for col in range(2, self.flow_model.columnCount()):
            header.setSectionResizeMode(col, QHeaderView.Stretch)
        self.filter_buttons[self.filter_keys.index("failed")].setVisible(
            self._state == "failed" or bool(counts["failed"])
        )
        self._selected = selected if selected in self._tasks else (ordered[0]["id"] if ordered else "")
        member_count = sum(m.get("run_id", "") == self._run_id for m in self._members)
        self.summary.setText(f"{member_count} 位成员  ·  {len(ordered)} 个任务  ·  {len(events)} 条事件")
        self._restore_selection()
        if self._restore:
            scroll = self._restore.pop("scroll", None)
            if scroll:
                view = self.flow if self.tabs.currentIndex() else self.table
                cast(QScrollBar, view.horizontalScrollBar()).setValue(scroll[0])
                cast(QScrollBar, view.verticalScrollBar()).setValue(scroll[1])
            self._restore.clear()

    def _restore_selection(self):
        if self.tabs.currentIndex() == 0:
            for row in range(self.table.rowCount()):
                item = self.table.item(row, 0)
                if item and item.data(Qt.ItemDataRole.UserRole) == self._selected:
                    self.table.selectRow(row)
                    break
        else:
            rows = [(row, e) for row, e in enumerate(self.flow_model.events) if e.task_id == self._selected]
            if rows:
                row = next((r for r, e in rows if (e.at, e.mail_id, e.label) == self._event_key), rows[0][0])
                self.flow.selectRow(row)
        self._show_detail()

    def _pick_task(self):
        item = self.table.currentItem()
        if item:
            self._selected = item.data(Qt.ItemDataRole.UserRole)
            self._show_detail()

    def _pick_event(self, index, previous):
        if index.isValid():
            event = self.flow_model.events[index.row()]
            self._event_key = (event.at, event.mail_id, event.label)
            self._selected = event.task_id
            self._show_detail()

    def _show_detail(self):
        m = self._tasks.get(self._selected)
        if not m:
            self.detail.clear()
            return
        c = self.colors

        def safe(value):
            return escape(str(value or "")).replace("\n", "<br>")

        subject = " ".join((m.get("subject") or "无标题任务").split())
        meta = (
            f"{m.get('from_agent', '')}@{m.get('from_window', '')}  →  {m.get('to_agent', '')}@{m.get('to_window', '')}"
        )
        status = STATES.get(m.get("status"), m.get("status", ""))
        parts = [
            f'<div style="font-size:15px;font-weight:600;color:{c.ink}">{safe(subject)}</div>',
            f'<p style="color:{c.muted};font-size:11px">{safe(status)}　·　{safe(meta)}　·　{clock_text(m.get("created_at"))}</p>',
        ]
        if m.get("body") and m["body"] != m.get("subject"):
            parts.append(safe(m["body"]))
        if m.get("result"):
            parts.append(f"<p><b>处理结果</b><br>{safe(m['result'])}</p>")
        for reply in self._replies.get(m["id"], []):
            parts.append(f"<p><b>回复 · {clock_text(reply.get('created_at'))}</b><br>{safe(reply.get('body'))}</p>")
        self.detail.setToolTip(str(m["id"]))
        self.detail.setHtml(f'<body style="color:{c.ink};font-size:13px">' + "".join(parts) + "</body>")
