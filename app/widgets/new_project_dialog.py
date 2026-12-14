# -*- coding: utf-8 -*-
"""新建项目弹窗（Codex 风格）：项目名称 + 源文件夹，确认后才创建。

入口：项目选择浮层「新建项目」、工作区树标题行「+」（都走
``OpenAIChatToolWindow._on_project_open_folder_btn``）。改造前该入口直接弹
文件夹选择器、选完再弹一次名称输入框；现在统一到本卡片：名称与源文件夹
在同一屏内填写，创建按钮做空名/重名即时校验。
"""

import os

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import MaskDialogBase

from app.utils.design_tokens import Colors, font_size_css, scale_font_size
from app.utils.utils import get_font_family_css, get_icon

class NewProjectDialog(MaskDialogBase):
    """创建项目卡片。

    Signal:
        created(str, str): （项目名, 源文件夹绝对路径）；源文件夹可为空字符串，
            表示不绑定目录（沿用默认项目文件夹）。
    """

    created = pyqtSignal(str, str)

    CARD_WIDTH = 480
    ZONE_HEIGHT = 112

    def __init__(self, parent=None, existing_projects=()):
        super().__init__(parent)
        self._existing = {str(name).strip().casefold() for name in existing_projects if str(name).strip()}
        self._source_dir = ""
        self._build_ui()

    # ── 构建 ──────────────────────────────────────────────

    def _build_ui(self):
        Colors.refresh()
        self.setShadowEffect(60, (0, 12), QColor(0, 0, 0, 110))
        self.setClosableOnMaskClicked(True)
        self.setDraggable(True)
        self.setMaskColor(QColor(0, 0, 0, 76))

        self.widget.setObjectName("newProjectDialogWidget")
        self.widget.setStyleSheet(f"""
            #newProjectDialogWidget {{
                background-color: {Colors.CONTENT_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 12px;
            }}
        """)

        layout = QVBoxLayout(self.widget)
        layout.setContentsMargins(24, 18, 24, 20)
        layout.setSpacing(0)

        layout.addLayout(self._build_title_row())
        layout.addSpacing(18)
        layout.addWidget(self._build_name_input())
        self._error_label = QLabel("", self.widget)
        self._error_label.setStyleSheet(
            f"color: {Colors.ERROR}; background: transparent; {get_font_family_css()} {font_size_css(11)}"
        )
        self._error_label.setFixedHeight(self._error_label.fontMetrics().lineSpacing() + 2)
        layout.addSpacing(4)
        layout.addWidget(self._error_label)
        layout.addSpacing(10)

        layout.addWidget(self._section_label("源文件夹"))
        layout.addSpacing(8)
        layout.addWidget(self._build_source_zone())
        layout.addSpacing(20)
        layout.addLayout(self._build_button_row())

        self.layout().removeWidget(self.widget)
        self.widget.setParent(self)
        self.widget.setFixedSize(self.CARD_WIDTH, self.widget.sizeHint().height())
        self._center_widget()
        self._refresh_create_state()

    def _build_title_row(self):
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 0, 0)
        title = QLabel("创建项目", self.widget)
        title.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(16)}; font-weight: bold;"
        )
        row.addWidget(title)
        row.addStretch(1)
        close_btn = QPushButton(self.widget)
        close_btn.setIcon(get_icon("关闭"))
        close_btn.setFixedSize(24, 24)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setToolTip("关闭")
        close_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: none; border-radius: 6px; }}
            QPushButton:hover {{ background: {Colors.HOVER_BG}; }}
        """)
        close_btn.clicked.connect(self.reject)
        row.addWidget(close_btn)
        return row

    def _build_name_input(self):
        self._name_edit = QLineEdit(self.widget)
        self._name_edit.setPlaceholderText("项目名称")
        self._name_edit.setClearButtonEnabled(True)
        self._name_edit.setFixedHeight(scale_font_size(13) + 27)
        self._name_edit.addAction(get_icon("folder"), QLineEdit.LeadingPosition)
        self._name_edit.setStyleSheet(f"""
            QLineEdit {{
                background-color: {Colors.CARD_BG.format(alpha=120)};
                border: 1px solid {Colors.INPUT_BORDER};
                border-radius: 8px;
                color: {Colors.TEXT_PRIMARY};
                padding: 4px 10px;
                {get_font_family_css()} {font_size_css(13)}
            }}
            QLineEdit:focus {{ border-color: {Colors.INFO}; }}
        """)
        self._name_edit.textChanged.connect(self._refresh_create_state)
        self._name_edit.returnPressed.connect(self._try_create)
        return self._name_edit

    def _section_label(self, text):
        label = QLabel(text, self.widget)
        label.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; background: transparent; {get_font_family_css()} {font_size_css(12)}"
        )
        return label

    def _build_source_zone(self):
        zone = QFrame(self.widget)
        zone.setObjectName("newProjectSourceZone")
        zone.setFixedHeight(self.ZONE_HEIGHT)
        zone.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        zone.setStyleSheet(f"""
            #newProjectSourceZone {{
                background-color: {Colors.CARD_BG.format(alpha=90)};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
            }}
        """)

        zone_layout = QVBoxLayout(zone)
        zone_layout.setContentsMargins(14, 10, 14, 10)
        zone_layout.setSpacing(0)

        # 空态：居中提示 + 添加按钮
        self._empty_state = QWidget(zone)
        empty = QVBoxLayout(self._empty_state)
        empty.setContentsMargins(0, 0, 0, 0)
        empty.setSpacing(8)
        empty.addStretch(1)
        empty_hint = QPushButton("在此电脑上添加文件夹", self._empty_state)
        empty_hint.setCursor(Qt.PointingHandCursor)
        empty_hint.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: none;
                color: {Colors.TEXT_SECONDARY};
                {get_font_family_css()} {font_size_css(12)}
            }}
            QPushButton:hover {{ color: {Colors.TEXT_PRIMARY}; }}
        """)
        empty_hint.clicked.connect(self._choose_folder)
        empty.addWidget(empty_hint)
        add_row = QHBoxLayout()
        add_row.addStretch(1)
        self._add_btn = self._flat_button(get_icon("folder-plus"), "添加", self._empty_state)
        self._add_btn.clicked.connect(self._choose_folder)
        add_row.addWidget(self._add_btn)
        add_row.addStretch(1)
        empty.addLayout(add_row)
        empty.addStretch(1)
        zone_layout.addWidget(self._empty_state)

        # 已选态：文件夹名 + 路径 + 移除
        self._picked_state = QWidget(zone)
        picked = QHBoxLayout(self._picked_state)
        picked.setContentsMargins(0, 0, 0, 0)
        picked.setSpacing(8)
        icon = QLabel(self._picked_state)
        icon.setPixmap(get_icon("folder").pixmap(18, 18))
        icon.setFixedSize(18, 18)
        picked.addWidget(icon, 0, Qt.AlignVCenter)
        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(2)
        self._folder_name = QLabel("", self._picked_state)
        self._folder_name.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(13)}; font-weight: bold;"
        )
        self._folder_path = QLabel("", self._picked_state)
        self._folder_path.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(11)}"
        )
        text_box.addWidget(self._folder_name)
        text_box.addWidget(self._folder_path)
        picked.addLayout(text_box, 1)
        remove_btn = QPushButton(self._picked_state)
        remove_btn.setIcon(get_icon("关闭"))
        remove_btn.setFixedSize(24, 24)
        remove_btn.setCursor(Qt.PointingHandCursor)
        remove_btn.setToolTip("移除源文件夹")
        remove_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: none; border-radius: 6px; }}
            QPushButton:hover {{ background: {Colors.HOVER_BG}; }}
        """)
        remove_btn.clicked.connect(self._clear_source_dir)
        picked.addWidget(remove_btn, 0, Qt.AlignVCenter)
        self._picked_state.hide()
        zone_layout.addWidget(self._picked_state)
        return zone

    def _flat_button(self, icon, text, parent):
        btn = QPushButton(icon, text, parent)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setFixedHeight(scale_font_size(12) + 18)
        btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {Colors.CARD_BG.format(alpha=200)};
                color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
                padding: 2px 16px;
                {get_font_family_css()} {font_size_css(12)}
            }}
            QPushButton:hover {{ background-color: {Colors.HOVER_BG}; border-color: {Colors.BORDER_ACCENT}; }}
        """)
        return btn

    def _build_button_row(self):
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addStretch(1)
        cancel_btn = QPushButton("取消", self.widget)
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.setFixedHeight(scale_font_size(13) + 21)
        cancel_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: {Colors.TEXT_PRIMARY};
                border: none;
                border-radius: 8px;
                padding: 2px 16px;
                {get_font_family_css()} {font_size_css(13)}
            }}
            QPushButton:hover {{ background-color: {Colors.HOVER_BG}; }}
        """)
        cancel_btn.clicked.connect(self.reject)
        row.addWidget(cancel_btn)

        self._create_btn = QPushButton("创建项目", self.widget)
        self._create_btn.setCursor(Qt.PointingHandCursor)
        self._create_btn.setFixedHeight(scale_font_size(13) + 21)
        self._create_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {Colors.INFO};
                color: white;
                border: none;
                border-radius: 8px;
                padding: 2px 20px;
                {get_font_family_css()} {font_size_css(13)}; font-weight: bold;
            }}
            QPushButton:hover {{ background-color: {Colors.SEND_BTN_END}; }}
            QPushButton:disabled {{ background-color: {Colors.CARD_BG.format(alpha=200)}; color: {Colors.TEXT_MUTED}; }}
        """)
        self._create_btn.clicked.connect(self._try_create)
        row.addWidget(self._create_btn)
        return row

    # ── 状态 ──────────────────────────────────────────────

    def _refresh_create_state(self):
        name = self._name_edit.text().strip()
        if name and name.casefold() in self._existing:
            error = f"项目「{name}」已存在"
        else:
            error = ""
        self._error_label.setText(error)
        self._create_btn.setEnabled(bool(name) and not error)

    def _choose_folder(self):
        start_dir = self._source_dir or os.path.expanduser("~")
        path = QFileDialog.getExistingDirectory(
            self,
            "选择源文件夹",
            start_dir,
            QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks,
        )
        if path:
            self.set_source_dir(path)

    def set_source_dir(self, path: str):
        """设置源文件夹（同时给测试与拖拽入口复用）。"""
        path = (path or "").strip()
        if not path:
            self._clear_source_dir()
            return
        self._source_dir = path
        folder_name = os.path.basename(path.rstrip("/\\")) or path
        self._folder_name.setText(folder_name)
        elided = self._folder_path.fontMetrics().elidedText(path, Qt.ElideMiddle, self.CARD_WIDTH - 140)
        self._folder_path.setText(elided)
        self._folder_path.setToolTip(path)
        self._empty_state.hide()
        self._picked_state.show()
        # 名称留空时用文件夹名兜底（与原「选目录后默认填文件夹名」一致）
        if not self._name_edit.text().strip():
            self._name_edit.setText(folder_name)
            self._name_edit.setFocus()
            self._name_edit.selectAll()

    def _clear_source_dir(self):
        self._source_dir = ""
        self._folder_name.clear()
        self._folder_path.clear()
        self._folder_path.setToolTip("")
        self._picked_state.hide()
        self._empty_state.show()

    def _try_create(self):
        name = self._name_edit.text().strip()
        if not name or name.casefold() in self._existing:
            return
        self.created.emit(name, self._source_dir)
        self.accept()

    # ── 几何 ──────────────────────────────────────────────

    def _center_widget(self):
        x = max(0, (self.width() - self.widget.width()) // 2)
        y = max(0, (self.height() - self.widget.height()) // 2)
        self.widget.move(x, y)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._center_widget()

    def showEvent(self, event):
        super().showEvent(event)
        self._name_edit.setFocus()
