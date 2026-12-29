"""插件运行监控。只在页面可见时读取汇总与选中行的详情，不访问插件实现。"""

from PyQt5.QtCore import QEvent, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QTextEdit,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .... import dependencies
from ....qt.controls import CaptionLabel, PushButton, SearchLineEdit, StrongBodyLabel
from ....utils.design_tokens import Colors, get_unified_scrollbar_style
from .plugin_settings_page import _RUNTIME_TEXT, _apply_font, _component_display_name


class PluginRuntimeMonitor(QWidget):
    back = pyqtSignal()
    openPlugin = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._page = 1
        self._detail_page = 1
        self._last_rows = None
        self._has_more_detail = False
        self._timer = QTimer(self, interval=3000)
        self._timer.timeout.connect(self.refresh)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)
        header = QHBoxLayout()
        close = PushButton("‹  返回", self)
        close.setToolTip("返回插件设置")
        close.clicked.connect(self.back)
        header.addWidget(close)
        header.addSpacing(6)
        header.addWidget(StrongBodyLabel("插件运行监控", self))
        header.addStretch()
        header.addWidget(CaptionLabel("每 3 秒更新", self))
        update = PushButton("刷新", self)
        update.setShortcut("F5")
        update.setToolTip("每 3 秒更新，按 F5 立即刷新")
        update.clicked.connect(self.refresh)
        header.addWidget(update)
        layout.addLayout(header)
        self._summary = CaptionLabel("", self)
        self._summary.setWordWrap(True)
        layout.addWidget(self._summary)
        filters = QHBoxLayout()
        self._search = SearchLineEdit(self)
        self._search.setPlaceholderText("搜索插件名或标识")
        self._search.setAccessibleName("筛选插件运行状态")
        self._debounce = QTimer(self, interval=180, singleShot=True)
        self._debounce.timeout.connect(self._filter)
        self._search.textChanged.connect(lambda: self._debounce.start())
        self._search.returnPressed.connect(self._filter)
        filters.addWidget(self._search, 1)
        self._issues = PushButton("仅需关注", self)
        self._issues.setCheckable(True)
        self._issues.setToolTip("装卸异常、被拦截、等待或失败的能力绑定；不含已恢复的历史错误")
        self._issues.toggled.connect(self._filter)
        filters.addWidget(self._issues)
        layout.addLayout(filters)

        splitter = QSplitter(Qt.Vertical, self)
        splitter.setChildrenCollapsible(False)
        self._table = QTableWidget(0, 7, splitter)
        self._table.setAccessibleName("插件运行监控，按回车查看插件设置")
        self._table.setHorizontalHeaderLabels(
            ["插件", "装载状态", "发布项", "资源", "等待 / 失败", "最慢耗时", "历史错误"]
        )
        self._table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._table.setShowGrid(False)
        self._table.verticalHeader().hide()
        self._table.setWordWrap(False)
        self._table.setMinimumHeight(72)
        self._table.currentCellChanged.connect(self._selection_changed)
        self._table.cellDoubleClicked.connect(self._open_selected)
        self._table.installEventFilter(self)
        self._detail = QTextEdit(splitter)
        self._detail.setAccessibleName("选中插件的运行详情")
        self._detail.setReadOnly(True)
        self._detail.setMinimumHeight(44)
        self._detail.setTabChangesFocus(True)
        splitter.setHandleWidth(10)
        splitter.setSizes([400, 118])
        layout.addWidget(splitter, 1)
        footer = QHBoxLayout()
        self._previous = PushButton("上一页", self)
        self._next = PushButton("下一页", self)
        self._previous.clicked.connect(lambda: self._move(-1))
        self._next.clicked.connect(lambda: self._move(1))
        self._position = CaptionLabel("", self)
        for control in (self._previous, self._position, self._next):
            footer.addWidget(control)
        footer.addStretch()
        self._more = PushButton("更多详情", self)
        self._more.clicked.connect(self._next_detail)
        self._more.hide()
        footer.addWidget(self._more)
        self._open = PushButton("插件详情", self)
        self._open.clicked.connect(self._open_selected)
        footer.addWidget(self._open)
        layout.addLayout(footer)
        self.refresh_style()

    def refresh_style(self):
        _apply_font(self)
        from ....utils.design_tokens import card_container_surface_color
        from .monitor_dashboard import install, styles
        from .monitor_table import MonitorCell, MonitorHeader

        install(self)

        self.setObjectName("pluginRuntimeMonitor")
        self.setAttribute(Qt.WA_StyledBackground, True)
        surface = card_container_surface_color().name()

        table = self._table
        if not isinstance(table.horizontalHeader(), MonitorHeader):
            table.setHorizontalHeader(MonitorHeader(table))
            table.setItemDelegate(MonitorCell(table))
            table.setMouseTracking(True)
            table.setHorizontalHeaderLabels(["插件名称", "状态", "发布", "资源", "等待 / 失败", "最慢耗时", "历史错误"])
        table.verticalHeader().setDefaultSectionSize(max(40, table.fontMetrics().height() + 18))
        table.horizontalHeader().setFixedHeight(max(34, table.fontMetrics().height() + 12))
        table.horizontalHeader().fit(table.viewport().width())
        self.setStyleSheet(
            f"QWidget#pluginRuntimeMonitor {{background:{surface};}}"
            f"QWidget#pluginRuntimeMonitor QLabel {{color:{Colors.TEXT_PRIMARY};}}"
            f"QTableWidget, QTextEdit {{background:{Colors.CARD_BG.format(alpha=245)};"
            f"color:{Colors.TEXT_PRIMARY};border:1px solid {Colors.BORDER};border-radius:8px;}}"
            "QTableWidget {outline:none;} QTextEdit {padding:6px 10px;}"
            "QSplitter::handle {background:transparent;}"
            + styles()
            + get_unified_scrollbar_style(8)
        )
        self._last_rows = None

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if "_split" in self.__dict__:
            from .monitor_dashboard import adapt

            adapt(self)

    def _sync_layout(self):
        from .monitor_dashboard import adapt

        if "_split" not in self.__dict__:
            self.refresh_style()
        adapt(self)

    def refresh_live(self):
        self.refresh_style()
        self._sync_layout()
        self.refresh()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._sync_layout()
        self.refresh()
        self._timer.start()

    def hideEvent(self, event):  # noqa: N802
        self._timer.stop()
        self._debounce.stop()
        self._table.itemDelegate().finish_motion()
        super().hideEvent(event)

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self._table and event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._open_selected()
            return True
        return super().eventFilter(obj, event)

    def _selected(self):
        item = self._table.item(self._table.currentRow(), 0)
        return item.data(Qt.UserRole) if item else ""

    def _open_selected(self):
        if name := self._selected():
            self.openPlugin.emit(name)

    def _filter(self):
        self._debounce.stop()
        self._page = 1
        self.refresh()

    def _move(self, step):
        self._page = max(1, self._page + step)
        self.refresh()

    def refresh(self):
        if not self.isVisible():
            return
        params = dict(query=self._search.text(), issues_only=self._issues.isChecked(), limit=30)
        try:
            report = dependencies.inspect_plugins("overview", page=self._page, **params)
            if self._page > 1 and not report["items"]:
                self._page = 1
                report = dependencies.inspect_plugins("overview", page=1, **params)
        except Exception as exc:
            self._summary.setText(f"运行监控不可用（{type(exc).__name__}），请核对宿主服务与授权后刷新")
            self._summary.setProperty("failed", True)
            self._summary.show()
            self._metrics.hide()
            self._position.clear()
            self._previous.setEnabled(False)
            self._next.setEnabled(False)
            self._set_rows([])
            return
        stats = report["summary"]
        active = sum(t["active"] for t in report["tasks"])
        queued = sum(t["queued"] for t in report["tasks"])
        self._summary.setText(
            f"插件  <b>{stats['plugins']}</b>　　需关注 {stats['attention']}　　托管资源  <b>{stats['resources']}</b>　　"
            + (f"任务  <b>{active}</b> 运行 / <b>{queued}</b> 排队" if active or queued else "暂无运行任务")
        )
        from .monitor_dashboard import summary

        summary(self, stats, active, queued)
        self._position.setText(f"{self._page} / {max(1, (report['total'] + 29) // 30)} 页  ·  {report['total']} 项")
        self._previous.setEnabled(self._page > 1)
        self._next.setEnabled(report["has_more"])
        self._set_rows(report["items"])

    def _set_rows(self, rows):
        if rows != self._last_rows:
            selected = self._selected()
            scroll = self._table.verticalScrollBar()
            position = scroll.value()
            target = 0
            previous = self._last_rows or []
            with QSignalBlocker(self._table):
                if self._table.rowCount() != len(rows):
                    self._table.setRowCount(len(rows))
                for i, row in enumerate(rows):
                    if row["name"] == selected:
                        target = i
                    # 周期采样只更新发生变化的插件。原行对象、阅读位置和键盘当前列保持不变。
                    if i < len(previous) and previous[i] == row:
                        continue
                    values = (
                        row["title"],
                        {"discovered": "已发现", "partial": "部分确认"}.get(row["state"], _RUNTIME_TEXT[row["state"]]),
                        row["services"],
                        row["resources"],
                        f"{row['waiting']} / {row['binding_errors']}" if row["waiting"] or row["binding_errors"] else "—",
                        "—" if row["max_ms"] is None else f"{row['max_ms']:.2f} ms",
                        row["errors"],
                    )
                    for col, value in enumerate(values):
                        item = QTableWidgetItem(str(value))
                        item.setData(Qt.UserRole, row["name"])
                        item.setToolTip(row["name"])
                        tone = "muted" if value in (0, "—") else ""
                        if col == 0:
                            item.setToolTip(f"{row['title']} · {row['name']}")
                        elif col == 1:
                            item.setToolTip(_RUNTIME_TEXT[row["state"]])
                            tone = "ok" if row["state"] == "active" else "muted"
                            if row["attention"] and row["state"] != "active":
                                tone = "alert"
                        elif col == 4 and value != "—":
                            tone = "alert"
                        item.setData(Qt.UserRole + 1, tone)
                        self._table.setItem(i, col, item)
                if rows:
                    if self._table.currentRow() != target or selected != rows[target]["name"]:
                        self._table.setCurrentCell(target, 0)
                    scroll.setValue(position if self._selected() == selected else 0)
            if self._selected() != selected:
                self._detail_page = 1
            self._last_rows = [row.copy() for row in rows]
        self._refresh_detail()

    def _selection_changed(self, row, column, previous_row, previous_column):
        if row == previous_row:
            return
        self._table.itemDelegate().select_row()
        self._detail_page = 1
        self._refresh_detail()

    def _next_detail(self):
        self._detail_page = self._detail_page + 1 if self._has_more_detail else 1
        self._refresh_detail()

    def _refresh_detail(self):
        name = self._selected()
        self._open.setEnabled(bool(name))
        if not name:
            self._more.hide()
            self._detail.setProperty("markup", None)
            self._detail.setPlainText("没有匹配的插件")
            return
        try:
            report = dependencies.inspect_plugins("detail", plugin=name, page=self._detail_page, limit=30)
        except Exception as exc:
            self._more.hide()
            self._detail.setProperty("markup", None)
            self._detail.setPlainText(f"无法读取 {name} 的运行详情（{type(exc).__name__}）")
            return
        self._has_more_detail = report["has_more"]
        self._more.setVisible(self._has_more_detail or self._detail_page > 1)
        self._more.setText("更多详情" if report["has_more"] else "首屏详情")
        text = _describe(report)
        from .monitor_dashboard import detail_html

        markup = detail_html(report, text)
        if self._detail.property("markup") != markup or self._detail.property("pageKey") != f"{name}:{self._detail_page}":
            scroll = self._detail.verticalScrollBar()
            key = f"{name}:{self._detail_page}"
            position = scroll.value() if self._detail.property("pageKey") == key else 0
            self._detail.setProperty("pageKey", key)
            self._detail.setProperty("markup", markup)
            self._detail.setHtml(markup)
            scroll.setValue(position)


def _describe(data):
    source = {"system": "内置", "user": "用户", "claude": "Claude"}.get(data["source"], data["source"])
    title = data['title'] if data['title'] == data['name'] else f"{data['title']}  ·  {data['name']}"
    lines = [
        f"{title}  ·  v{data['version']}  ·  {source}  ·  {'已启用' if data['enabled'] else '已停用'}"
        f"  ·  {data['scopes']} 个作用域 / {data['resources']} 项清理动作",
    ]
    receipt = data.get("reload")
    if receipt:
        stages = {"source": "源码检查", "definitions": "定义替换", "views": "视图刷新", "services": "服务发布"}
        if receipt["state"] == "committed":
            result = "已提交"
        elif receipt["state"] == "partial":
            result = "部分更新已生效"
        else:
            stage = stages.get(receipt["stage"], receipt["stage"])
            result = f"{stage}失败（{receipt['error_type']}），仍用旧版"
        lines.append(f"热更新 · 第 {receipt['generation']} 代 · {result}")
        if receipt["state"] == "partial":
            lines.append("已更新 · " + "、".join(receipt["applied"]))
            lines.append("仍用旧版 · " + "、".join(receipt["pending"]))
        if receipt.get("file"):
            location = receipt["file"]
            if receipt.get("line"):
                if receipt.get("reason") == "definition_removed":
                    location += f"（旧版第 {receipt['line']} 行）"
                else:
                    location += f":{receipt['line']}"
            lines.append(f"失败位置：{location} {receipt.get('symbol', '')}".rstrip())
            reasons = {
                "unsupported_initializer": "不支持在线执行该初始化表达式",
                "callback_signature_changed": "回调参数或同步方式已改变。请保持原签名，新参数可用带默认值的仅关键字参数。",
                "dataclass_field_changed": "数据类字段已改变，构造函数仍使用旧版。请重启后加载新定义。",
                "closure_changed": "回调捕获的变量已改变。请恢复原闭包，或重启后加载新定义。",
                "definition_rejected": "定义不兼容或运行时绑定已改变",
                "definition_removed": "运行中的定义已从源码删除。恢复后保存可重试，或重启以加载新版。",
                "syntax_error": "源码存在语法错误",
                "import_unavailable": "依赖模块或导出尚未加载",
                "import_cycle": "本批新增导入互相依赖。请拆开循环依赖后保存，相关文件将一起重试。",
                "missing_service": f"{receipt.get('surface', '')} 入口缺少已发布的能力或旧键，请补齐注册后保存。",
            }
            if receipt.get("reason") in reasons:
                lines.append(reasons[receipt["reason"]])
    if data["reason"]:
        lines.append(data["reason"])
    for key, reason in data["issues"].items():
        lines.append(f"异常 · {_component_display_name(key)}：{reason}")
    if data["components"]:
        lines.append(
            "组件："
            + "，".join(f"{_component_display_name(k)} {_RUNTIME_TEXT[v]}" for k, v in data["components"].items())
        )
    if data["dependencies"]:
        lines.append(
            "前置插件：" + "、".join(d["name"] + ("（可选）" if d["optional"] else "") for d in data["dependencies"])
        )
    for title, key in (("依赖此插件", "dependents"), ("使用其服务", "consumers")):
        if data[key]:
            lines.append(f"{title}：" + "、".join(data[key]))
    labels = {
        "active": "已绑定",
        "waiting": "等待",
        "failed": "绑定失败",
        "updating": "更新中",
        "pending": "待发布",
    }
    for item in data["bindings"]:
        detail = item["missing"] or item["required"]
        status = labels.get(item["status"], item["status"])
        lines.append(f"{status} [{item['surface']}] {'、'.join(detail)} {item['error_type']}")
    if data["published"]:
        lines.append("已发布：" + "、".join(f"{s['id']} [{s['surface']}]" for s in data["published"]))
    for task in data["tasks"]:
        if task["active"] or task["queued"] or task["outstanding"]:
            kind = {"task.background": "后台任务", "task.compute": "计算任务"}.get(task["kind"], task["kind"])
            lines.append(f"{kind}：运行 {task['active']}，排队 {task['queued']}，未释放 {task['outstanding']}")
    if data["metrics"]:
        lines.append("近期累计采样（非当前故障）")
    for m in data["metrics"]:
        lines.append(
            f"{m['operation']} · {m['calls']} 次 · 均值 {m['avg_ms']:.2f} ms · 最慢 {m['max_ms']:.2f} ms"
            f" · 错误 {m['errors']} · 超时 {m['timeouts']} · 拒绝 {m['rejected']} · 断开 {m['tripped']}"
        )
    return "\n".join(lines)
