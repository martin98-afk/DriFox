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
    QTableWidget,
    QTableWidgetItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.plugins.sdk import Colors, caps_for

from .appearance import BoardColors, BoardDelegate, BoardHeader, LaneView
from .flow import MAIL_STATES, STATES, FlowModel, TimelineReader, clock_text


class TeamBoard(QWidget):
    def __init__(self, parent=None, context=None):
        super().__init__(parent)
        self._run_id = (context or {}).get("team_run_id")
        self._window_id = (context or {}).get("window_id", "")
        self._task_version = None
        self._member_count = 0
        self._api = None
        self._load_more = False
        self._has_older = False
        self._tasks = {}
        self._detail_data = None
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
        if self._state not in STATES:
            self._state = ""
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
        self.team = QLabel((context or {}).get("team_label") or "团队任务板")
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
        for i, name in enumerate(("团队任务", "消息泳道")):
            button = self._choice(name, "nav", self.nav, i)
            self.nav_buttons.append(button)
            controls.addWidget(button)
        controls.addStretch()
        self.older_button = QPushButton("加载更早消息")
        self.older_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.older_button.clicked.connect(self._older_clicked)
        controls.addWidget(self.older_button)
        self.filter_keys = ["", *STATES]
        for i, state in enumerate(self.filter_keys):
            button = self._choice(STATES.get(state, "全部"), "filter", self.filters, i)
            self.filter_buttons.append(button)
            button.setAccessibleName("筛选" + button.text())
            controls.addWidget(button)
        self.filter_buttons[self.filter_keys.index(self._state)].setChecked(True)
        layout.addLayout(controls)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["团队任务", "状态", "进度", "负责人", "完成人", "更新时间"])
        self.flow = LaneView(self)
        self.flow_model = FlowModel(self.flow)
        self.flow.setModel(self.flow_model)
        self.empty_labels = []
        for view in (self.table, self.flow):
            empty = QLabel("正在读取消息…" if view is self.flow else "正在读取团队任务…", view.viewport())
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
        for col, width in enumerate((90, 64, 88, 88, 122), 1):
            self.table.setColumnWidth(col, width)
        self.tabs.setCurrentIndex(self._restore.get("tab", 0))
        self.nav_buttons[self.tabs.currentIndex()].setChecked(True)
        self.detail = QTextBrowser()
        self.detail.setOpenLinks(False)
        self.detail.setAccessibleName("任务详情")
        self.detail.setPlaceholderText("选择一行查看详情")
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
        self.flow.setColumnWidth(0, 86)
        self.flow.setColumnWidth(1, 218)
        self._sync_filters()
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
        self._sync_filters()
        self._detail_data = None
        self._show_detail()
        if self.isVisible():
            self._poll()

    def _older_clicked(self):
        self._load_more = True
        self.older_button.setEnabled(False)
        self._poll()

    def _sync_filters(self):
        self.older_button.setVisible(bool(self.tabs.currentIndex()) and self._has_older)
        for key, button in zip(self.filter_keys, self.filter_buttons):
            visible = not self.tabs.currentIndex()
            if key == "blocked":
                visible = visible and (self._state == key or any(t["status"] == key for t in self._tasks.values()))
            button.setVisible(visible)

    def set_state(self, state):
        self._state = state
        self.filter_buttons[self.filter_keys.index(state)].setChecked(True)
        self._render_tasks()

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
            f"QToolTip {{ background: {c.ink}; color: {c.surface}; border: 0; padding: 4px 8px; font-size: 12px; }}"
            f"QHeaderView, QHeaderView::section {{ background: {c.surface}; border: none; }}"
            f"QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}"
            f"QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 2px; }}"
            f"QScrollBar::handle {{ background: {c.muted}; border-radius: 2px; min-height: 24px; min-width: 24px; }}"
            "QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }"
            "QScrollBar::add-page, QScrollBar::sub-page, QSplitter::handle { background: transparent; }"
        )
        self._detail_data = None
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
        try:
            if self._future is not None:
                if not self._future.done():
                    return
                future, self._future = self._future, None
                tasks, timeline = future.result()
                if tasks["run_id"] != self._run_id:
                    return
                if tasks["label"] and tasks["label"] != self._run_id:
                    self.team.setText(tasks["label"])
                self._member_count = tasks["members"]
                if tasks["items"] is not None:
                    self._tasks = {t["id"]: t for t in tasks["items"]}
                    self._task_version = tasks["version"]
                    self._render_tasks()
                if timeline is not None:
                    self._accept(timeline)
                self._update_summary()
                self._timer.setInterval(1000)
                return
            if self._api is None:
                factory = caps_for("team.read", plugin="team-board", surface="ui")
                if factory is None:
                    self.summary.setText("团队读取能力不可用")
                    return
                self._api = factory()
                self._reader = TimelineReader(self._api, self._run_id)
            include_mail = bool(self.tabs.currentIndex())
            self._future = self._executor.submit(self._read, self._task_version, include_mail, self._load_more)
            if include_mail:
                self._load_more = False
            self._timer.setInterval(50)
        except Exception as exc:
            self.summary.setText(f"读取失败：{exc}")
            self._api = None
            self._timer.setInterval(1000)

    def _read(self, version, include_mail, load_more):
        tasks = self._api.get_team_tasks(self._window_id, version)
        timeline = self._reader.poll(load_more) if include_mail and tasks["run_id"] == self._run_id else None
        return tasks, timeline

    def _update_summary(self):
        text = f"{self._member_count} 位成员  ·  {len(self._tasks)} 项团队任务"
        if self.tabs.currentIndex():
            text += f"  ·  {len(self.flow_model.mails)} 条已载入消息"
        self.summary.setText(text)

    def _restore_scroll(self):
        if self.tabs.currentIndex() != self._restore.get("tab", 0):
            return
        scroll = self._restore.pop("scroll", None)
        if scroll:
            view = self.tabs.currentWidget()
            view.horizontalScrollBar().setValue(scroll[0])
            view.verticalScrollBar().setValue(scroll[1])

    def _accept(self, update):
        lanes, reset, replace, changed, self._has_older = update
        self.older_button.setEnabled(True)
        self.older_button.setVisible(bool(self.tabs.currentIndex()) and self._has_older)
        old_columns = self.flow_model.columnCount()
        key = self._event_key
        if self.flow_model.apply(lanes, reset, replace, changed):
            header = cast(BoardHeader, self.flow.horizontalHeader())
            for col in range(old_columns, self.flow_model.columnCount()):
                header.setSectionResizeMode(col, QHeaderView.Stretch)
            if not self.flow.currentIndex().isValid() and self.flow_model.events:
                row = next((i for i, e in enumerate(self.flow_model.events) if (e.mail_id, e.step) == key), 0)
                self.flow.selectRow(row)
            self._show_detail()
            self._restore_scroll()
        self.empty_labels[1].setText("成员之间的消息会显示在这里")
        self.empty_labels[1].setVisible(not self.flow_model.events)
        if self._has_older and not any(changed.values()) and (reset or replace or not self.flow_model.mails):
            self._load_more = True
        self._update_summary()

    def _render_tasks(self):
        for key, button in zip(self.filter_keys, self.filter_buttons):
            count = sum(not key or t["status"] == key for t in self._tasks.values())
            button.setText(f"{STATES.get(key, '全部')}  {count}")
        self._sync_filters()
        self._visible_tasks = [k for k, t in self._tasks.items() if not self._state or t["status"] == self._state]
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._visible_tasks))
        for row, key in enumerate(self._visible_tasks):
            t = self._tasks[key]
            values = (
                f"{key}　{t['title']}",
                STATES.get(t["status"], t["status"]),
                f"{t['progress']}%" if t.get("progress") is not None else "—",
                t["owner"] or "待认领",
                t.get("completed_by") or "—",
                clock_text(t["updated_at"]),
            )
            for col, value in enumerate(values):
                self.table.setItem(row, col, QTableWidgetItem(value))
        self.table.blockSignals(False)
        self.empty_labels[0].setText(
            "暂无团队任务，成员可通过 team_task 创建" if not self._state else "当前状态下没有团队任务"
        )
        self.empty_labels[0].setVisible(not self._visible_tasks)
        if self._visible_tasks:
            row = self._visible_tasks.index(self._selected) if self._selected in self._visible_tasks else 0
            self.table.selectRow(row)
            self._selected = self._visible_tasks[row]
        else:
            self._selected = ""
        self._update_summary()
        self._show_detail()
        if not self.tabs.currentIndex():
            self._restore_scroll()

    def _pick_task(self):
        row = self.table.currentRow()
        if 0 <= row < len(self._visible_tasks):
            self._selected = self._visible_tasks[row]
            self._show_detail()

    def _pick_event(self, index, previous):
        if index.isValid():
            event = self.flow_model.events[index.row()]
            self._event_key = (event.mail_id, event.step)
        self._show_detail()

    def _show_detail(self):
        heading = meta = body = result = ""
        if self.tabs.currentIndex() == 0:
            task = self._tasks.get(self._selected)
            if task:
                heading = f"{task['id']}　{task['title']}"
                owner = f"{task['owner']}@{task['window']}" if task["window"] else "待认领"
                meta = f"{STATES.get(task['status'], task['status'])}　·　{owner}　·　{task['created_by']} 创建"
                if task.get("progress") is not None:
                    meta += f"　·　{task['progress']}%"
                body = f"创建于 {clock_text(task['created_at'])}　·　更新于 {clock_text(task['updated_at'])}"
                for change in task.get("assignment_history", ()):
                    old = f"{change['from_owner']}@{change['from_window']}" if change["from_window"] else "待认领"
                    new = f"{change['to_owner']}@{change['to_window']}" if change["to_window"] else "待认领"
                    body += f"\n{clock_text(change['at'])}　{change['by']}@{change['by_window']}　{old} → {new}"
                if task.get("completed_at"):
                    body += f"\n{task['completed_by']}@{task['completed_by_window']} 完成于 {clock_text(task['completed_at'])}"
        elif self._event_key:
            mail = self.flow_model.mails.get(self._event_key[0])
            if mail:
                heading = mail.get("subject") or "消息"
                meta = f"{mail.get('from_agent') or '外部'} → {mail.get('to_agent') or '外部'}　·　{clock_text(mail.get('created_at'))}"
                if mail.get("status") in MAIL_STATES:
                    meta += "　·　" + {"pending": "待处理", "running": "处理中"}.get(
                        mail["status"], MAIL_STATES[mail["status"]]
                    )
                body = mail.get("body") or ""
                result = mail.get("result") or ""
                linked = self.flow_model.mails.get(mail.get("reply_to"), mail)
                if linked.get("team_task_id"):
                    tid = linked["team_task_id"]
                    scope = linked.get("task_run_id", linked.get("from_run_id", ""))
                    task = self._tasks.get(tid) if scope == self._run_id else None
                    meta += f"　·　{tid} " + (task["title"] if task else "（关联团队任务）")
                if mail.get("reply_to"):
                    parent = self.flow_model.mails.get(mail["reply_to"], {})
                    meta += "　·　回复 " + (parent.get("subject") or mail["reply_to"])
        data = (heading, meta, body, result)
        if data == self._detail_data:
            return
        self._detail_data = data
        if not heading:
            self.detail.clear()
            return
        c = self.colors
        parts = [
            f'<div style="font-size:15px;font-weight:600;color:{c.ink}">{escape(heading)}</div>',
            f'<p style="color:{c.muted};font-size:12px">{escape(meta)}</p>',
        ]
        if body and body != heading:
            parts.append(escape(body).replace("\n", "<br>"))
        if result and result != body:
            parts.append("<p><b>处理结果</b><br>" + escape(result).replace("\n", "<br>") + "</p>")
        self.detail.setHtml(f'<body style="color:{c.ink};font-size:13px">' + "".join(parts) + "</body>")
