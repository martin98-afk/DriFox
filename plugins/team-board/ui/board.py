"""团队任务列表和消息泳道共享只读邮箱快照。"""

from concurrent.futures import ThreadPoolExecutor
from html import escape
from typing import cast

from PyQt5.QtCore import QEvent, QPoint, QSize, Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPalette
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QButtonGroup,
    QPushButton,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTextBrowser,
    QSplitter,
    QScrollBar,
    QShortcut,
    QTableWidget,
    QTableWidgetItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from drifox_zero.sdk import AppIcon, Colors, caps_for, font_size_css, global_font_family, scale_font_size

from .appearance import BoardColors, BoardDelegate, BoardHeader, LaneView, ThinScrollBar
from .flow import MAIL_STATES, STATES, FlowModel, TimelineReader, clock_text


class TeamBoard(QWidget):
    def __init__(self, parent=None, context=None):
        super().__init__(parent)
        self._run_id = (context or {}).get("team_run_id")
        self._window_id = (context or {}).get("window_id", "")
        self._task_version = None
        self._api = None
        self._load_more = False
        self._has_older = False
        self._auto_pages = 0  # 自动补齐历史的页数（每页 64 封），达上限后留给手动按钮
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
        self.colors = BoardColors(False)
        self._font_px = 0  # 已应用的基础字号；只有它变化才重算行高与列宽
        self._lane_layout = None  # 泳道列宽缓存 (n, avail, time, subject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 12)
        layout.setSpacing(10)
        heading = self.heading = QHBoxLayout()
        self.return_button = None
        self._return_action = None
        self._return_to_chat = (context or {}).get("return_to_chat")
        label = (context or {}).get("team_label")
        self.team = QLabel("默认团队" if label == "default-team" else label or "团队任务板")
        self.team.setObjectName("teamName")
        self.team.setTextFormat(Qt.TextFormat.PlainText)
        self.summary = QLabel()
        self.summary.setObjectName("summary")
        heading.addWidget(self.team)
        heading.addWidget(self.summary)
        heading.addStretch()

        # 视图切换与标题同排：顶部不再为 tab 单占一行
        self.tabs = QStackedWidget()
        self.nav_buttons = []
        self.filter_buttons = []
        self.nav = QButtonGroup(self)
        self.filters = QButtonGroup(self)
        for i, name in enumerate(("团队任务", "消息泳道")):
            button = self._choice(name, "nav", self.nav, i)
            self.nav_buttons.append(button)
            heading.addWidget(button)
        layout.addLayout(heading)

        # 筛选行只服务任务列表；消息泳道下筛选全隐时整行收起，不留空白
        self.controls = QWidget()
        controls = QHBoxLayout(self.controls)
        controls.setContentsMargins(0, 0, 0, 0)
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
        layout.addWidget(self.controls)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["团队任务", "状态", "进度", "负责人", "完成人", "更新时间"])
        self.flow = LaneView(self)
        self.flow_model = FlowModel(self.flow)
        self.flow.setModel(self.flow_model)
        for view in (self.table, self.flow):
            view.setHorizontalScrollBar(ThinScrollBar(self, Qt.Orientation.Horizontal, view))
            view.setVerticalScrollBar(ThinScrollBar(self, Qt.Orientation.Vertical, view))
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
            self.tabs.addWidget(view)
        cast(BoardHeader, self.table.horizontalHeader()).setSectionResizeMode(0, QHeaderView.Stretch)
        self.tabs.setCurrentIndex(self._restore.get("tab", 0))
        self.nav_buttons[self.tabs.currentIndex()].setChecked(True)
        self.detail = QTextBrowser()
        self.detail.setOpenLinks(False)
        self.detail.setAccessibleName("任务详情")
        self.detail.setPlaceholderText("选择一行查看详情")
        self.detail.setVerticalScrollBar(ThinScrollBar(self, Qt.Orientation.Vertical, self.detail))
        self.detail.setHorizontalScrollBar(ThinScrollBar(self, Qt.Orientation.Horizontal, self.detail))
        self.detail.installEventFilter(self)
        self.detail_close = QPushButton(AppIcon.CLOSE.qicon(), "", self)
        self.detail_close.setIconSize(QSize(16, 16))
        self.detail_close.setObjectName("detailClose")
        self.detail_close.setAccessibleName("关闭详情")
        self.detail_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.detail_close.setFixedSize(scale_font_size(22), scale_font_size(22))
        self.detail_close.setVisible(False)
        self.detail_close.clicked.connect(lambda: self._set_detail_open(False))
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(2)
        self.splitter.addWidget(self.tabs)
        self.splitter.addWidget(self.detail)
        previous = self._restore.get("task_sizes") or (
            self._restore.get("sizes") if not self.tabs.currentIndex() else None
        )
        self._task_sizes = previous if previous and all(previous) else [340, 225]
        self.splitter.setSizes(self._task_sizes)
        self.splitter.splitterMoved.connect(self._remember_task_sizes)
        # 表格与详情合成一张卡片：外壳统一画圆角半透明底，内部只留一条分隔线
        self.shell = QWidget(self)
        self.shell.setObjectName("viewFrame")
        self.shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        shell_layout = QVBoxLayout(self.shell)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.addWidget(self.splitter)
        layout.addWidget(self.shell)
        self._detail_open = not self.tabs.currentIndex()
        self.detail.setVisible(self._detail_open)

        self.filters.idClicked.connect(lambda i: self.set_state(self.filter_keys[i]))
        self.nav.idClicked.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.table.itemSelectionChanged.connect(self._pick_task)
        self.table.clicked.connect(lambda *_: self._set_detail_open(True))
        selection = self.flow.selectionModel()
        assert selection is not None
        selection.currentRowChanged.connect(self._pick_event)
        self.flow.doubleClicked.connect(self._toggle_event_detail)
        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        esc.activated.connect(self._close_event_detail)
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
        if index:
            self._auto_pages = 0
        # 任务页始终带详情栏；泳道页默认全高展示，详情由双击行临时弹出
        self._set_detail_open(not index)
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
        task_view = not self.tabs.currentIndex()
        show_older = not task_view and self._has_older
        self.older_button.setVisible(show_older)
        for key, button in zip(self.filter_keys, self.filter_buttons):
            visible = task_view
            if key == "blocked":
                visible = visible and (self._state == key or any(t["status"] == key for t in self._tasks.values()))
            button.setVisible(visible)
        self.controls.setVisible(task_view or show_older)

    def set_state(self, state):
        self._state = state
        self.filter_buttons[self.filter_keys.index(state)].setChecked(True)
        self._render_tasks()

    def _remember_task_sizes(self):
        if not self.tabs.currentIndex():
            self._task_sizes = self.splitter.sizes()

    def view_state(self):
        view = self.flow if self.tabs.currentIndex() else self.table
        return {
            "tab": self.tabs.currentIndex(),
            "state": self._state,
            "task": self._selected,
            "event": self._event_key,
            "sizes": self.splitter.sizes(),
            "task_sizes": self._task_sizes,
            "scroll": (
                cast(QScrollBar, view.horizontalScrollBar()).value(),
                cast(QScrollBar, view.verticalScrollBar()).value(),
            ),
        }

    _COLUMN_WIDTHS = (90, 64, 88, 88, 122)
    _LANE_WIDTHS = (84, 252)
    _LANE_MIN = 120  # 成员再多也不把泳道压到读不出名字，塞不下就横向滚动

    def _apply_font(self):
        """跟随全局界面字体族与字号：先设字体再重建 QSS，QSS 才能拿到新 font 作基准。"""
        font = QFont(global_font_family())
        font.setPixelSize(scale_font_size(13))
        self.setFont(font)

    def _apply_metrics(self):
        """行高 / 列宽 / 表头高度随字号缩放；字号未变时跳过，不覆盖用户拖过的列宽。"""
        px = scale_font_size(14)
        if px == self._font_px:
            return
        self._font_px = px
        for view in (self.table, self.flow):
            vertical = view.verticalHeader()
            if vertical is not None:
                vertical.setDefaultSectionSize(scale_font_size(42))
            header = view.horizontalHeader()
            if isinstance(header, BoardHeader):
                header.refresh_font_size()
        for col, width in enumerate(self._COLUMN_WIDTHS, 1):
            self.table.setColumnWidth(col, scale_font_size(width))
        for col, width in enumerate(self._LANE_WIDTHS):
            self.flow.setColumnWidth(col, scale_font_size(width))
        self._layout_lanes()

    def _layout_lanes(self):
        """泳道列宽：空间够就铺满；不够按最长名字放宽，再挤就横向滚动而不是把名字截成缩写。"""
        n = len(self.flow_model.columns)
        header = self.flow.horizontalHeader()
        if header is None:
            return
        time_width = self.flow.columnWidth(0)
        subject_width = self.flow.columnWidth(1)
        font = header.font()
        viewport = self.flow.viewport()
        if viewport is None:
            return
        # 预留 8px 给垂直滚动条，避免刚好卡在临界时多出一条横向滚动条
        avail = viewport.width() - time_width - subject_width - 8
        key = (n, avail, time_width, subject_width, font.pixelSize(), tuple(self.flow_model.lanes.values()))
        if n <= 0 or avail <= 0 or key == self._lane_layout:
            return
        self._lane_layout = key
        bar = self.flow.horizontalScrollBar()
        pos = bar.value() if bar is not None else 0
        metrics = QFontMetrics(font)
        needed = max((metrics.horizontalAdvance(name) for name in self.flow_model.lanes.values()), default=0)
        room = avail // n
        if room >= scale_font_size(self._LANE_MIN):
            each = room  # 空间够：铺满，避免右侧留空
        else:
            # 空间不够：按最长名字放宽（封顶 150），再挤就横向滚动，不去压名字
            each = max(scale_font_size(self._LANE_MIN), min(needed + scale_font_size(16), scale_font_size(150)))
        for col in range(2, n + 2):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.flow.setColumnWidth(col, each)
        # 重设列宽会按变化中的总宽钳制横向滚动值，逐列设完后恢复用户位置
        if bar is not None and pos:
            bar.setValue(pos)

    def _near_bottom(self):
        """滚轮停在底部附近（一行以内）就算贴底，后续更新继续跟随。"""
        bar = self.flow.verticalScrollBar()
        return bar is not None and bar.value() >= bar.maximum() - max(24, scale_font_size(42))

    def _scroll_to_bottom(self):
        try:
            bar = self.flow.verticalScrollBar()
            if bar is None:
                return
            bar.setValue(bar.maximum())
        except RuntimeError:
            pass  # 控件已销毁

    def refresh_theme(self):
        c = self.colors = BoardColors(QColor(Colors.CONTENT_BG).lightness() < 128)
        palette = self.palette()
        palette.setColor(QPalette.Base, QColor(0, 0, 0, 0))
        palette.setColor(QPalette.Text, QColor(c.ink))
        self.setPalette(palette)
        # 仅覆盖表格选区，保留详情内文本选择的系统高亮。
        palette.setColor(QPalette.Highlight, QColor(0, 0, 0, 0))
        palette.setColor(QPalette.HighlightedText, QColor(c.ink))
        for view in (self.table, self.flow):
            view.setPalette(palette)
        self._apply_font()
        self._apply_metrics()
        font = f"font-family: '{global_font_family()}';"
        self.setStyleSheet(
            f"QWidget#teamBoard {{ {font} background: {Colors.CONTENT_BG}; }}"
            f"QLabel#teamName {{ {font_size_css(21)} {font} font-weight: 650; color: {c.ink}; }}"
            f"QLabel#summary, QLabel#empty {{ {font_size_css(12)} {font} color: {c.muted}; }}"
            f"QPushButton {{ {font_size_css(12)} {font} border: none; border-radius: 8px;"
            f"padding: {scale_font_size(6)}px {scale_font_size(10)}px;"
            f"color: {c.muted}; background: transparent; }}"
            f"QPushButton:hover {{ background: {c.tint}; color: {c.ink}; }}"
            f"QPushButton#nav:checked {{ background: {c.selected}; color: {c.roles[0]}; font-weight: 600; }}"
            f"QPushButton#filter:checked {{ color: {c.roles[0]}; background: {c.selected}; font-weight: 600; }}"
            f"QWidget#viewFrame {{ background: {c.surface_rgba}; border: 1px solid {c.line};"
            "border-radius: 10px; }"
            f"QTableView, QTextBrowser {{ background: transparent; color: {c.ink}; {font} border: none;"
            "padding: 4px; }"
            f"QTextBrowser {{ padding: 8px {scale_font_size(34)}px 8px 8px; }}"
            f"QStackedWidget {{ background: transparent; }}"
            f"QPushButton#detailClose {{ padding: 0; border: none; border-radius: {scale_font_size(11)}px;"
            f"{font_size_css(15)} color: {c.muted}; background: transparent; }}"
            f"QPushButton#detailClose:hover {{ background: {c.tint}; color: {c.ink}; }}"
            f"QToolTip {{ background: {c.ink}; color: {c.surface}; border: 0; padding: 4px 8px;"
            f"{font_size_css(12)} {font} }}"
            f"QHeaderView, QHeaderView::section {{ background: transparent; border: none; }}"
            f"QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}"
            f"QScrollBar:horizontal {{ background: transparent; height: {scale_font_size(10)}px; margin: 0; }}"
            f"QScrollBar::handle:vertical {{ background: {c.muted}; border-radius: 3px; min-height: 24px; }}"
            f"QScrollBar::handle:horizontal {{ background: {c.muted}; border-radius: 3px;"
            f"min-width: {scale_font_size(40)}px; }}"
            "QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }"
            "QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }"
            f"QSplitter::handle {{ background: {c.line}; }}"
        )
        self._detail_data = None
        self._show_detail()
        for view in (self.table, self.flow):
            for bar in (view.horizontalScrollBar(), view.verticalScrollBar()):
                if bar is not None:
                    bar.update()
        # 容器在样式表应用前创建：重设 QSS 后需重新 polish，否则圆角半透明背不生效
        if (style := self.shell.style()) is not None:
            style.unpolish(self.shell)
            style.polish(self.shell)
            self.shell.update()
        self.update()

    def set_return_action(self, action):
        self._return_action = action or self._return_to_chat
        if self._return_action and self.return_button is None:
            self.return_button = QPushButton(AppIcon.LEFT_ARROW.qicon(), "发起会话", self)
            self.return_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.return_button.clicked.connect(self._return_to_source)
            self.heading.insertWidget(0, self.return_button)
        if self.return_button is not None:
            self.return_button.setText("发起会话" if action else "回到对话")
            self.return_button.setVisible(bool(self._return_action))

    def _return_to_source(self):
        if self._return_action:
            self._return_action()

    def showEvent(self, a0):
        super().showEvent(a0)
        self._poll()
        self._timer.start()
        self._place_detail_close()

    def resizeEvent(self, a0):
        super().resizeEvent(a0)
        self._layout_lanes()
        self._place_detail_close()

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
                    self._timer.stop()
                    self.summary.setText("团队已切换，请从当前团队重新打开看板")
                    return
                if tasks["label"] and tasks["label"] != self._run_id:
                    self.team.setText("默认团队" if tasks["label"] == "default-team" else tasks["label"])
                if tasks["items"] is not None:
                    self._tasks = {t["id"]: t for t in tasks["items"]}
                    self._task_version = tasks["version"]
                    self._render_tasks()
                elif self._detail_open and not self.tabs.currentIndex():
                    self._show_detail()
                if timeline is not None:
                    self._accept(timeline)
                self._clear_summary()
                self._timer.setInterval(50 if self._load_more and self.tabs.currentIndex() else 1000)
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
        if self._api is None or self._reader is None:
            raise RuntimeError("团队读取能力不可用")
        tasks = self._api.get_team_tasks(self._window_id, version)
        timeline = self._reader.poll(load_more) if include_mail and tasks["run_id"] == self._run_id else None
        return tasks, timeline

    def _clear_summary(self):
        """成员与任务数已体现在筛选按钮和泳道表头上，这行只给读取异常用。"""
        self.summary.clear()

    def _restore_scroll(self):
        if self.tabs.currentIndex() != self._restore.get("tab", 0):
            return False
        scroll = self._restore.pop("scroll", None)
        if not scroll:
            return False
        view = self.tabs.currentWidget()
        if not isinstance(view, QAbstractScrollArea):
            return False
        for bar, value in zip((view.horizontalScrollBar(), view.verticalScrollBar()), scroll):
            if bar is not None:
                bar.setValue(value)
        return True

    def _accept(self, update):
        follow = self._near_bottom()
        lanes, reset, replace, changed, has_older = update
        self.older_button.setEnabled(True)
        if has_older != self._has_older:
            self._has_older = has_older
            self._sync_filters()
        key = self._event_key
        if self.flow_model.apply(lanes, reset, replace, changed):
            self._layout_lanes()
            bar = self.flow.horizontalScrollBar()
            pos = bar.value() if bar is not None else 0
            selection = self.flow.selectionModel()
            if self.flow_model.events and not (selection is not None and selection.hasSelection()):
                row = next((i for i, e in enumerate(self.flow_model.events) if (e.mail_id, e.step) == key), 0)
                self.flow.selectRow(row)
            # selectRow 会把视图横移去露出选中行首列，刷新时以用户当前横向位置为准
            if bar is not None and pos:
                bar.setValue(pos)
            self._show_detail()
            restored = self._restore_scroll()
            if follow and not restored:
                QTimer.singleShot(0, self._scroll_to_bottom)
        self.empty_labels[1].setText("成员之间的消息会显示在这里")
        self.empty_labels[1].setVisible(not self.flow_model.events)
        if self._has_older and self._auto_pages < 8:
            self._auto_pages += 1
            self._load_more = True
        self._clear_summary()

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
                item = self.table.item(row, col)
                if item is None:
                    self.table.setItem(row, col, QTableWidgetItem(value))
                elif item.text() != value:
                    item.setText(value)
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
        self._clear_summary()
        self._show_detail()
        if not self.tabs.currentIndex():
            self._restore_scroll()

    def _pick_task(self):
        row = self.table.currentRow()
        if 0 <= row < len(self._visible_tasks):
            self._selected = self._visible_tasks[row]
            self._show_detail()

    def _set_detail_open(self, open_: bool):
        """任务优先显示交付结果，消息泳道默认收起详情。切换视图时保留用户调整的任务区大小。"""
        open_ = bool(open_)
        if open_ == self._detail_open and self.detail.isVisible() == open_ and (not open_ or self.tabs.currentIndex()):
            return
        self._detail_open = open_
        self.detail.setVisible(open_)
        self.detail_close.setVisible(open_)
        if open_:
            total = max(self.splitter.height(), 260)
            if self.tabs.currentIndex():
                self.splitter.setSizes([total - max(120, total // 4), max(120, total // 4)])
            else:
                self.splitter.setSizes(self._task_sizes)
            self._place_detail_close()
            QTimer.singleShot(0, self._place_detail_close)

    def _place_detail_close(self):
        if not self.detail.isVisible():
            self.detail_close.setVisible(False)
            return
        bar = self.detail.verticalScrollBar()
        inset = (bar.width() if bar is not None else 0) + 8
        local = QPoint(self.detail.width() - self.detail_close.width() - inset, 8)
        self.detail_close.move(self.detail.mapTo(self, local))
        self.detail_close.setVisible(True)
        self.detail_close.raise_()

    def eventFilter(self, a0, a1):
        obj, event = a0, a1
        if obj is self.detail and event is not None and event.type() == QEvent.Type.Resize:
            self._place_detail_close()
        return super().eventFilter(obj, event)

    def _close_event_detail(self):
        if self.tabs.currentIndex():
            self._set_detail_open(False)

    def _toggle_event_detail(self, index):
        """双击行：展开详情；已展开且就是这一行时收起。"""
        if index is None or not index.isValid() or not self.tabs.currentIndex():
            return
        event = self.flow_model.events[index.row()]
        key = (event.mail_id, event.step)
        if self._detail_open and self._event_key == key:
            self._set_detail_open(False)
            return
        self._event_key = key
        self._show_detail()
        self._set_detail_open(True)

    def _pick_event(self, index, previous):
        if index.isValid():
            event = self.flow_model.events[index.row()]
            self._event_key = (event.mail_id, event.step)
        self._show_detail()

    @staticmethod
    def _owner_runtime(session_id):
        if session_id:
            try:
                read = caps_for("service.fox-runtime:summary", plugin="team-board", surface="ui")
                row = read(session_id) if callable(read) else None
                if isinstance(row, dict) and row:
                    return (
                        f"负责人最近一次 Fox 运行　{int(row['steps'])} 步　·　{int(row['verified'])} 条核验回执"
                        f"　·　{int(row.get('failed', 0))} 次工具失败　·　{int(row['denied'])} 次拒绝"
                    )
            except Exception:
                pass
        return ""

    def _show_detail(self):
        from drifox_zero.sdk import member_label as _member_label

        heading = meta = body = result = ""
        if self.tabs.currentIndex() == 0:
            task = self._tasks.get(self._selected)
            if task:
                heading = f"{task['id']}　{task['title']}"
                owner = _member_label(task["owner"], task["window"]) if task["window"] else "待认领"
                meta = f"{STATES.get(task['status'], task['status'])}　·　{owner}　·　{task['created_by']} 创建"
                if task.get("progress") is not None:
                    meta += f"　·　{task['progress']}%"
                details = []
                if task.get("depends_on"):
                    state = "已就绪" if task.get("ready") else "等待中"
                    details.append(f"前置任务　{'、'.join(task['depends_on'])}　·　{state}")
                if task.get("blocked_reason"):
                    details.append("受阻原因　" + task["blocked_reason"])
                if task.get("description"):
                    details.append("任务说明　" + task["description"])
                details.append(f"创建于 {clock_text(task['created_at'])}　·　更新于 {clock_text(task['updated_at'])}")
                if runtime := self._owner_runtime(task["window"]):
                    details.append(runtime)
                body = "\n".join(details)
                result = task.get("report") or ""
                for change in task.get("assignment_history", ()):
                    old = (
                        _member_label(change["from_owner"], change["from_window"])
                        if change["from_window"]
                        else "待认领"
                    )
                    new = _member_label(change["to_owner"], change["to_window"]) if change["to_window"] else "待认领"
                    body += f"\n{clock_text(change['at'])}　{_member_label(change['by'], change['by_window'])}　{old} → {new}"
                if task.get("completed_at"):
                    body += f"\n{_member_label(task['completed_by'], task['completed_by_window'])} 完成于 {clock_text(task['completed_at'])}"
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
        family = global_font_family()
        parts = [
            f'<div style="font-size:{scale_font_size(15)}px;font-weight:600;color:{c.ink}">{escape(heading)}</div>',
            f'<p style="color:{c.muted};font-size:{scale_font_size(12)}px">{escape(meta)}</p>',
        ]
        if result and not self.tabs.currentIndex():
            parts.append("<p><b>交付结果</b><br>" + escape(result).replace("\n", "<br>") + "</p>")
        if body and body != heading:
            parts.append(escape(body).replace("\n", "<br>"))
        if result and result != body and self.tabs.currentIndex():
            parts.append("<p><b>处理结果</b><br>" + escape(result).replace("\n", "<br>") + "</p>")
        self.detail.setHtml(
            f"<body style=\"color:{c.ink};font-size:{scale_font_size(13)}px;font-family:'{family}'\">"
            + "".join(parts)
            + "</body>"
        )
