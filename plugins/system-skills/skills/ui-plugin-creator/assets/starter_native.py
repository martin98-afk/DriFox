"""示例为内存便签。替换功能时保留上下文和主题刷新入口。"""

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from app.plugins.sdk import theme_manager


class PluginPage(QWidget):
    title = "便签"
    closed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._context = dict
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        head = QHBoxLayout()
        title = QLabel(self)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setText(self.title)
        title.setWordWrap(True)
        title.setStyleSheet("font-weight: 600")
        head.addWidget(title, 1)
        self.count = QLabel(self)
        head.addWidget(self.count)
        layout.addLayout(head)
        self.editor = QPlainTextEdit(self)
        self.editor.setPlaceholderText("记下一点想法…")
        self.editor.setAccessibleName("便签内容")
        self.editor.setTabChangesFocus(True)
        layout.addWidget(self.editor, 1)
        self.clear = QPushButton("清空", self)
        layout.addWidget(self.clear, 0, Qt.AlignmentFlag.AlignRight)
        self.clear.clicked.connect(self.editor.clear)
        self.editor.textChanged.connect(self._sync)
        self._sync()
        self.refresh_style()

    def _sync(self):
        size = len(self.editor.toPlainText())
        self.count.setText(f"{size} 字")
        self.clear.setEnabled(size > 0)

    def set_context_provider(self, provider):
        self._context = provider
        self.refresh_style()

    def refresh_style(self):
        colors = (self._context() or {}).get("colors") or theme_manager.get_current_colors() or {}
        text = colors.get("text_primary") or ("#efeff2" if not theme_manager.is_light_theme() else "#25252a")
        border = colors.get("border") or "rgba(128,128,128,0.35)"
        self.setStyleSheet(
            f"QLabel, QPlainTextEdit, QPushButton {{color: {text};}}"
            f"QPushButton {{padding:5px 12px; border:1px solid {border}; border-radius:8px;}}"
            "QPushButton:hover {background:rgba(128,128,128,0.12);}"
            "QPushButton:disabled {color:rgba(128,128,128,0.6);}"
            f"QPlainTextEdit {{border: 1px solid {border}; border-radius: 9px; padding: 8px;"
            "background: rgba(128,128,128,0.08);}"
            f"QPlainTextEdit:focus {{border-color: {colors.get('accent') or '#df9026'};}}"
        )

    refresh_theme = refresh_style

    def show_card(self):
        self.refresh_style()
        self.show()
