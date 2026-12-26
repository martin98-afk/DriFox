"""用勾选记录进度。试用中的清单只在内存中，安装后保存到插件自己的数据目录。"""

import json
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QPushButton

from .base import Tool


class Page(Tool):
    def __init__(self, name, title, accent, parent=None, *, storage=None):
        super().__init__(title, accent, parent)
        self.path = Path(storage) / "plugin_data" / name / "tasks.json" if storage else None
        self.warning = ""
        row = QHBoxLayout()
        self.input = QLineEdit(self)
        self.input.setPlaceholderText("写下待办，按回车添加")
        self.input.setAccessibleName("新待办")
        self.input.setMaxLength(200)
        self.add = QPushButton("添加", self)
        self.add.setObjectName("primary")
        self.add.setDisabled(True)
        row.addWidget(self.input, 1)
        row.addWidget(self.add)
        self.box.addLayout(row)
        self.tasks = QListWidget(self)
        self.tasks.setWordWrap(True)
        self.tasks.setAccessibleName("待办清单")
        self.box.addWidget(self.tasks, 1)
        self.remove = QPushButton("移除所选", self)
        self.remove.setEnabled(False)
        self.undo = QPushButton("撤销移除", self)
        self.undo.hide()
        self.undo.clicked.connect(self._undo)
        self.removed = None
        actions = QHBoxLayout()
        actions.addWidget(self.remove)
        actions.addWidget(self.undo)
        self.box.addLayout(actions)
        if self.path:
            try:
                rows = json.loads(self.path.read_bytes())
                if not isinstance(rows, list) or not all(
                    isinstance(r, list) and len(r) == 2 and isinstance(r[0], str) and isinstance(r[1], bool)
                    for r in rows
                ):
                    raise ValueError()
                for text, done in rows:
                    self._append(text, done)
            except FileNotFoundError:
                pass
            except OSError, ValueError:
                self.path = None
                self.warning = "未能读取原清单，本次只临时记录。"
        self.tasks.itemChanged.connect(self._sync)
        self.tasks.currentRowChanged.connect(lambda index: self.remove.setEnabled(index >= 0))
        self.input.returnPressed.connect(self._add)
        self.input.textChanged.connect(lambda s: self.add.setEnabled(bool(s.strip())))
        self.add.clicked.connect(self._add)
        self.remove.clicked.connect(self._remove)
        self._sync(save=False)

    def _append(self, text, done):
        item = QListWidgetItem(text)
        item.setCheckState(Qt.CheckState.Checked if done else Qt.CheckState.Unchecked)
        self.tasks.addItem(item)

    def _add(self):
        if text := self.input.text().strip():
            self._append(text, False)
            self.input.clear()
            self.input.setFocus()
            self.tasks.scrollToBottom()
            self._sync()

    def _remove(self):
        index = self.tasks.currentRow()
        if index >= 0:
            self.removed = (index, self.tasks.takeItem(index))
            self.undo.show()
            self._sync()

    def _undo(self):
        if self.removed is not None:
            index, item = self.removed
            self.removed = None
            self.undo.hide()
            self.tasks.insertItem(index, item)
            self.tasks.setCurrentRow(index)
            self._sync()

    def _sync(self, *_args, save=True):
        items = [self.tasks.item(i) for i in range(self.tasks.count())]
        rows = [[item.text(), item.checkState() == Qt.CheckState.Checked] for item in items if item]
        done = sum(row[1] for row in rows)
        if save and self.path:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_bytes(json.dumps(rows, ensure_ascii=False).encode())
                tmp.replace(self.path)
                self.warning = ""
            except OSError:
                self.warning = "暂时无法保存，请检查本地磁盘。"
        progress = f"完成 {done} / {len(rows)}" if rows else "先从一件小事开始"
        if rows and done == len(rows):
            progress += "  ★ 全部完成"
        self.status.setText(progress + ("  " + self.warning if self.warning else ""))
