"""助手中心的跨层检索，按一次查询固定助手和项目，后台读取历史日志。"""

import re

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QHBoxLayout, QLineEdit, QListWidget, QPlainTextEdit

from app.plugins.sdk import Colors, install_fast_wheel, pool_for

from .memory_graph import MemoryGraphDialog, RowPainter, _add_item, _button, _label
from .overlays import OverlayBase
from .sections import _input_style
from .snapshot_dialog import _panel_qss

_LABELS = {"global": "全局记忆", "project": "项目记忆", "daily": "执行日志"}


class MemorySearchDialog(OverlayBase):
    def __init__(self, mgr, aid, workdir, parent=None):
        Colors.refresh()
        super().__init__("搜索记忆", parent, width=660, height=510)
        self._manager = mgr
        self._aid = aid
        self._wd = workdir or ""
        self._records = []
        self._query = QLineEdit(self.widget)
        self._query.setStyleSheet(_input_style())
        self._query.setClearButtonEnabled(True)
        self._query.setMaxLength(512)
        self._query.setPlaceholderText("输入约定、错误信息或代码标识符")
        self._query.setFixedHeight(36)
        self._query.returnPressed.connect(self._search)
        self._query.textChanged.connect(self._reset)
        self._submit = _button("搜索", primary=True)
        self._submit.setAutoDefault(False)
        self._submit.clicked.connect(self._search)
        top = QHBoxLayout()
        top.addWidget(self._query, 1)
        top.addWidget(self._submit)
        self._v.addLayout(top)
        self._hint = _label("", muted=True)
        self._hint.setTextFormat(Qt.TextFormat.PlainText)
        self._v.addWidget(self._hint)
        self._results = QListWidget(self.widget)
        self._results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._results.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._results.setItemDelegate(RowPainter(self._results))
        self._results.setMouseTracking(True)
        self._results.currentRowChanged.connect(self._preview)
        self._detail = QPlainTextEdit(self.widget)
        self._detail.setReadOnly(True)
        self._detail.setPlaceholderText("选中一条结果查看原文和来源")
        for panel, stretch in ((self._results, 4), (self._detail, 3)):
            panel.setStyleSheet(
                _panel_qss()
                + "QListWidget { padding: 5px; background:transparent; } QPlainTextEdit {font-size:14px; padding:10px;}"
            )
            panel.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            install_fast_wheel(panel)
            self._v.addWidget(panel, stretch)
        bottom = QHBoxLayout()
        self._graph = _button("知识图谱与反馈")
        self._graph.setAutoDefault(False)
        self._graph.clicked.connect(self._open_graph)
        bottom.addWidget(self._graph)
        bottom.addStretch()
        close = _button("关闭")
        close.setAutoDefault(False)
        close.clicked.connect(self.accept)
        bottom.addWidget(close)
        self._v.addLayout(bottom)
        self._tasks = None
        self.finished.connect(self._stop_search)
        self._reset()
        self._query.setFocus()

    def _open_graph(self):
        MemoryGraphDialog(self._manager, self._aid, self._wd, self.window()).exec_()
        if self._query.text().strip():
            self._search()

    def _reset(self):
        self._results.clear()
        self._records = []
        self._detail.clear()
        self._hint.setText("全局记忆 · 当前项目记忆 · 执行日志（含归档）" if self._wd else "未选择项目，仅搜索全局记忆")

    def _search(self):
        query = self._query.text().strip()
        if not query or not self._submit.isEnabled():
            return
        self._reset()
        self._submit.setEnabled(False)
        self._submit.setText("搜索中")
        self._hint.setText("正在查找相关记录…")

        manager, aid, wd = self._manager, self._aid, self._wd
        try:
            if self._tasks is None:
                pool = pool_for("assistant_hub", surface="ui", host=self.window())
                if pool is None:
                    raise RuntimeError("能力池未就绪")
                self._tasks = pool.branch("task.background", owner=self)
            self._tasks["task.background"](
                lambda _: manager.search_memory_records(aid, wd, query),
                name="assistant-memory-search",
                on_done=lambda rows: self._show_results(query, rows),
                on_error=lambda _: self._show_results(query, None),
            )
        except (KeyError, PermissionError, RuntimeError):
            self._show_results(query, None)

    def _stop_search(self):
        if self._tasks is not None:
            self._tasks.close()
            self._tasks = None
        self._submit.setEnabled(True)
        self._submit.setText("搜索")

    def _show_results(self, query, rows):
        self._submit.setEnabled(True)
        self._submit.setText("搜索")
        if query != self._query.text().strip():
            return
        if rows is None:
            self._hint.setText("读取记忆失败，请稍后重试")
            return
        if not rows:
            self._hint.setText("没有找到相关记录，试试更短的关键词")
            return
        self._records = rows
        self._hint.setText(f"按相关性显示前 {len(rows)} 条" if len(rows) == 12 else f"找到 {len(rows)} 条相关记忆")
        for row in rows:
            source = row.ref[:10] if row.scope == "daily" else row.title
            preview = " ".join(row.text.split())
            if row.note:
                source = row.note
            if row.scope == "project":
                source = f"{row.ref}  {source}".strip()
            _add_item(self._results, preview, "  ·  ".join(filter(None, (_LABELS[row.scope], source))))
        self._results.setCurrentRow(0)

    def _preview(self, index):
        if 0 <= index < len(self._records):
            row = self._records[index]
            ref = row.ref
            if row.scope == "daily":
                ref = re.sub(r"#(\d+) p\d+", r"第 \1 条", ref)
            elif row.scope == "project":
                ref = f"第 {ref[1:]} 行"
            source = "  ·  ".join(filter(None, (_LABELS[row.scope], ref, row.title)))
            if row.note:
                source += "\n" + row.note
            self._detail.setPlainText(f"{source}\n\n{row.text}")
