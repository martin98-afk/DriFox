"""本地模板共享的主题和外壳。生成的插件独立运行。"""

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QLabel, QVBoxLayout, QWidget

from app.plugins.sdk import theme_manager


class Tool(QWidget):
    closed = pyqtSignal()

    def __init__(self, title, accent, parent=None):
        super().__init__(parent)
        self.accent = accent
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(10, 12, 10, 12)
        self.box.setSpacing(10)
        self.heading = QLabel(self)
        self.heading.setWordWrap(True)
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setText(title)
        self.heading.setObjectName("heading")
        self.box.addWidget(self.heading)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setObjectName("status")
        self.box.addWidget(self.status)
        self.refresh_style()

    def refresh_style(self):
        light = theme_manager.is_light_theme()
        text, muted, fill = ("#17253e", "#53637d", "#eff3fa") if light else ("#f2f5fc", "#bdc9df", "#283247")
        self.setStyleSheet(
            f"QLabel, QPushButton, QListWidget, QCheckBox, QLineEdit, QPlainTextEdit {{color:{text};font-size:14px;}}"
            "QLabel#heading {font-weight:600; font-size:19px;}"
            f"QLabel#status {{color:{muted}; font-size:13px;}}"
            f"QLabel#clock {{font-size:38px; font-weight:600; background:{fill}; border-radius:15px; padding:14px;}}"
            f"QPushButton, QLineEdit, QPlainTextEdit, QListWidget {{border:1px solid transparent; background:{fill};"
            "border-radius:9px; padding:7px; min-width:0px;}}"
            f"QPushButton#primary, QListWidget::item:selected {{background:{self.accent};color:white;}}"
            f"QPushButton:hover, QLineEdit:focus, QPlainTextEdit:focus {{border:1px solid {self.accent};}}"
            f"QPushButton:disabled {{background:{fill};color:{muted};}}"
            "QListWidget::item {border-radius:6px; padding:7px 3px;}"
        )

    refresh_theme = refresh_style

    def show_card(self):
        self.refresh_style()
        self.show()
