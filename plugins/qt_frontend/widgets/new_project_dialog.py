# -*- coding: utf-8 -*-
"""新建和编辑项目共用的名称及工作区设置卡片。"""

import os

from PyQt5.QtCore import QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from ..qt.dialogs import MaskDialogBase

from ..dependencies import base_paths
from ..utils.design_tokens import Colors, font_size_css, get_unified_scrollbar_style, scale_font_size
from ..utils.appearance import get_font_family_css, get_icon


class _ElidedLabel(QLabel):
    """按实际可用宽度中间省略：长路径不会撑开滚动区。"""

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self._full_text = text
        self._shown_text = text
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self.setText(text)

    def sizeHint(self):
        return QSize(0, super().sizeHint().height())

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        shown = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideMiddle, max(0, self.width()))
        if shown != self._shown_text:
            self._shown_text = shown
            self.setText(shown)


class NewProjectDialog(MaskDialogBase):
    """首项为主工作区，未选工作区时使用默认项目目录。"""

    created = pyqtSignal(str, list)

    CARD_WIDTH = 500
    ZONE_HEIGHT = 176

    def __init__(self, parent=None, existing_projects=(), *, project_name="", workspaces=()):
        super().__init__(parent)
        self._original_name = project_name
        self._auto_name = None
        original_key = str(project_name).strip().casefold()
        self._existing = {
            key
            for key in (str(name).strip().casefold() for name in existing_projects)
            if key and key != original_key
        }
        self._paths = base_paths.normalize_workspace_paths(list(workspaces))
        self._build_ui()
        self._name_edit.setText(project_name)
        self._render_workspaces()
        self.setAcceptDrops(True)

    @property
    def project_name(self) -> str:
        return self._name_edit.text().strip()

    @property
    def workspaces(self) -> list[str]:
        return list(self._paths)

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
        self._error_label.setTextFormat(Qt.TextFormat.PlainText)
        self._error_label.setFixedHeight(self._error_label.fontMetrics().lineSpacing() + 2)
        layout.addSpacing(4)
        layout.addWidget(self._error_label)
        layout.addSpacing(10)

        header = QHBoxLayout()
        header.addWidget(self._section_label("工作区"))
        header.addStretch()
        self._add_btn = self._flat_button(get_icon("folder-plus"), "添加文件夹", self.widget)
        self._add_btn.clicked.connect(self._choose_folder)
        header.addWidget(self._add_btn)
        layout.addLayout(header)
        layout.addSpacing(8)
        layout.addWidget(self._build_source_zone())
        layout.addSpacing(20)
        layout.addLayout(self._build_button_row())

        if outer := self.layout():
            outer.removeWidget(self.widget)
        self.widget.setParent(self)
        self.widget.setFixedSize(self.CARD_WIDTH, self.widget.sizeHint().height())
        self._center_widget()
        for button in self.widget.findChildren(QPushButton):
            button.setAutoDefault(False)
        self._refresh_create_state()

    def _build_title_row(self):
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 0, 0)
        title = QLabel("编辑项目" if self._original_name else "创建项目", self.widget)
        title.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(16)}; font-weight: bold;"
        )
        row.addWidget(title)
        row.addStretch(1)
        close_btn = QPushButton(self.widget)
        close_btn.setIcon(get_icon("关闭"))
        close_btn.setFixedSize(24, 24)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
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
        zone_layout.setContentsMargins(6, 6, 6, 6)
        self._empty_state = QPushButton("点击选择文件夹，或直接拖入（可多个）\n留空时使用默认项目目录", zone)
        self._empty_state.setCursor(Qt.CursorShape.PointingHandCursor)
        self._empty_state.setStyleSheet(f"""
            QPushButton {{
                background: transparent; border: none; color: {Colors.TEXT_SECONDARY};
                {get_font_family_css()} {font_size_css(12)}
            }}
            QPushButton:hover {{ color: {Colors.TEXT_PRIMARY}; }}
        """)
        self._empty_state.clicked.connect(self._choose_folder)
        zone_layout.addWidget(self._empty_state)

        self._picked_state = QScrollArea(zone)
        self._picked_state.setWidgetResizable(True)
        self._picked_state.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._picked_state.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }" + get_unified_scrollbar_style()
        )
        zone_layout.addWidget(self._picked_state)
        return zone

    def _render_workspaces(self):
        self._refresh_create_state()
        self._empty_state.setVisible(not self._paths)
        self._picked_state.setVisible(bool(self._paths))
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        rows = QVBoxLayout(content)
        rows.setContentsMargins(4, 0, 4, 0)
        rows.setSpacing(2)
        for index, path in enumerate(self._paths):
            rows.addLayout(self._workspace_row(index, path))
        rows.addStretch()
        old = self._picked_state.takeWidget()
        if old is not None:
            old.deleteLater()
        self._picked_state.setWidget(content)

    def _workspace_row(self, index, path):
        row = QHBoxLayout()
        row.setContentsMargins(4, 5, 4, 5)
        row.setSpacing(8)
        icon = QLabel()
        icon.setPixmap(get_icon("folder").pixmap(18, 18))
        row.addWidget(icon)
        labels = QVBoxLayout()
        labels.setSpacing(2)
        for text, size, color in (
            (os.path.basename(path) or path, 13, Colors.TEXT_PRIMARY),
            (path, 11, Colors.TEXT_MUTED),
        ):
            label = _ElidedLabel(text)
            label.setStyleSheet(f"color: {color}; {get_font_family_css()} {font_size_css(size)}")
            label.setToolTip(path)
            labels.addWidget(label)
        row.addLayout(labels, 1)
        if index == 0:
            primary = self._section_label("主工作区")
            primary.setToolTip("工具默认在此目录执行，其他工作区使用绝对路径")
            row.addWidget(primary)
        else:
            promote = QPushButton("设为主工作区")
            promote.setAutoDefault(False)
            promote.setCursor(Qt.CursorShape.PointingHandCursor)
            promote.setStyleSheet(f"color: {Colors.INFO}; border: none; {get_font_family_css()} {font_size_css(12)}")
            promote.clicked.connect(lambda: self._make_primary(index))
            row.addWidget(promote)
        remove = QPushButton()
        remove.setAutoDefault(False)
        remove.setIcon(get_icon("关闭"))
        remove.setFixedSize(24, 24)
        remove.setCursor(Qt.CursorShape.PointingHandCursor)
        remove.setToolTip(f"移除工作区（保留文件）\n{path}")
        remove.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: none; border-radius: 6px; }}
            QPushButton:hover {{ background: {Colors.HOVER_BG}; }}
        """)
        remove.clicked.connect(lambda: self._remove_workspace(index))
        row.addWidget(remove)
        return row

    def _flat_button(self, icon, text, parent):
        btn = QPushButton(icon, text, parent)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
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
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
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

        self._create_btn = QPushButton("保存" if self._original_name else "创建项目", self.widget)
        self._create_btn.setCursor(Qt.CursorShape.PointingHandCursor)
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
        elif not self._paths and (name in {".", ".."} or "/" in name or "\\" in name or os.path.splitdrive(name)[0]):
            error = "项目名请使用单个文件夹名称。要指定路径，请点「添加文件夹」。"
        else:
            error = ""
        self._error_label.setText(error or "工具默认在主工作区运行，@ 可搜索所有工作区的文件。")
        self._error_label.setStyleSheet(
            f"color: {Colors.ERROR if error else Colors.TEXT_MUTED}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(11)}"
        )
        self._create_btn.setEnabled(bool(name) and not error)

    def _choose_folder(self):
        start = os.path.dirname(self._paths[-1]) if self._paths else os.path.expanduser("~")
        path = QFileDialog.getExistingDirectory(
            self,
            "选择工作区",
            start,
            QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks,
        )
        if path:
            self.add_workspaces([path])

    @staticmethod
    def _dropped_folders(event) -> list[str]:
        mime = event.mimeData()
        paths = [url.toLocalFile() for url in mime.urls()] if mime else []
        return [path for path in paths if os.path.isdir(path)]

    def dragEnterEvent(self, a0):
        if a0 and self._dropped_folders(a0):
            a0.acceptProposedAction()

    def dropEvent(self, a0):
        if a0 and (folders := self._dropped_folders(a0)):
            self.add_workspaces(folders)
            a0.acceptProposedAction()

    def suggest_name(self, name: str):
        """带入搜索词，保留新建模式及重名校验。"""
        self._name_edit.setText(name)
        self._name_edit.selectAll()

    def _sync_folder_name(self):
        # 只有最初由目录推导的名字随主工作区变化，手动改名后保留用户输入。
        if self._auto_name is None or self.project_name != self._auto_name:
            self._auto_name = None
            return
        self._auto_name = (os.path.basename(self._paths[0]) or self._paths[0]) if self._paths else ""
        self.suggest_name(self._auto_name)

    def add_workspaces(self, paths: list[str]):
        updated = base_paths.normalize_workspace_paths([*self._paths, *paths])
        if updated == self._paths:
            return
        first = not self._paths
        self._paths = updated
        self._render_workspaces()
        if first and not self.project_name and not self._original_name:
            self._auto_name = ""
            self._sync_folder_name()
            self._name_edit.setFocus()

    def _make_primary(self, index):
        self._paths.insert(0, self._paths.pop(index))
        self._sync_folder_name()
        self._render_workspaces()

    def _remove_workspace(self, index):
        self._paths.pop(index)
        if index == 0:
            self._sync_folder_name()
        self._render_workspaces()

    def _try_create(self):
        if not self._create_btn.isEnabled():
            return
        if not self._original_name:
            self.created.emit(self.project_name, self.workspaces)
        self.accept()

    # ── 几何 ──────────────────────────────────────────────

    def _center_widget(self):
        x = max(0, (self.width() - self.widget.width()) // 2)
        y = max(0, (self.height() - self.widget.height()) // 2)
        self.widget.move(x, y)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._center_widget()

    def showEvent(self, e):
        super().showEvent(e)
        self._name_edit.setFocus()
