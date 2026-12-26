"""逐行清理文本。保留原始输入，结果可以选中复制。"""

from PyQt5.QtWidgets import QCheckBox, QPlainTextEdit, QPushButton

from .base import Tool


class Page(Tool):
    def __init__(self, name, title, accent, parent=None):
        super().__init__(title, accent, parent)
        self.source = QPlainTextEdit(self)
        self.source.setPlaceholderText("每行一条，粘贴要整理的内容…")
        self.source.setAccessibleName("原文")
        self.example = QPushButton("填入示例", self)
        self.example.clicked.connect(lambda: self.source.setPlainText("苹果\n 梨 \n苹果\n\n橙子"))
        self.unique = QCheckBox("去掉重复行，保留原顺序", self)
        self.unique.setChecked(True)
        self.result = QPlainTextEdit(self)
        self.result.setReadOnly(True)
        self.result.setAccessibleName("整理结果")
        self.result.setPlaceholderText("这里会显示整理后的结果")
        for widget in (self.source, self.example, self.unique, self.result):
            self.box.addWidget(widget)
        self.unique.toggled.connect(self._sync)
        self.source.textChanged.connect(self._sync)
        self._sync()

    def _sync(self):
        text = self.source.toPlainText()
        self.example.setDisabled(bool(text))
        rows = text.splitlines()
        cleaned = [line.strip() for line in rows if line.strip()]
        if self.unique.isChecked():
            cleaned = list(dict.fromkeys(cleaned))
        self.result.setPlainText("\n".join(cleaned))
        self.status.setText(f"{len(rows)} 行 → {len(cleaned)} 行" if text else "去空行和首尾空格，原文会保留")
