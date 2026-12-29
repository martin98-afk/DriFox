# -*- coding: utf-8 -*-
"""新建和编辑项目共用的名称及工作区设置卡片。"""

import os

from PyQt5.QtCore import QSize, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..dependencies import base_paths
from ..qt.dialogs import MaskDialogBase
from ..utils.appearance import get_font_family_css, get_icon
from ..utils.design_tokens import (
    Colors,
    ControlMetrics,
    font_size_css,
    get_unified_scrollbar_style,
    qcolor_from_token,
    readable_text_on,
    scale_font_size,
)
from ..utils.motion import Animations, retarget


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

    def resizeEvent(self, a0):
        super().resizeEvent(a0)
        shown = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideMiddle, max(0, self.width()))
        if shown != self._shown_text:
            self._shown_text = shown
            self.setText(shown)


class _WorkspaceRow(QWidget):
    """主目录标记立即变化，底色淡入淡出，不参与列表布局。"""

    _level = 0.0
    _motion = None
    promote: QPushButton
    replace: QPushButton
    remove: QPushButton

    def set_primary(self, primary, *, animate=True):
        self.promote.setText("主工作区" if primary else "设为主工作区")
        self.promote.setEnabled(not primary)
        self.promote.setToolTip("工具默认在此目录执行，其他工作区使用绝对路径" if primary else "")
        target = float(primary)
        if animate and self.isVisible() and Animations.motion_enabled():
            if self._motion is None:
                self._motion = QVariantAnimation(self)
                self._motion.valueChanged.connect(self._set_level)
            if retarget(
                self._motion,
                self._level,
                target,
                duration=round(Animations.HOVER_MS * abs(target - self._level)),
                curve=Animations.EASE_HOVER,
                epsilon=1 / 255,
            ):
                return
        if self._motion is not None:
            self._motion.stop()
        self._set_level(target)

    def _set_level(self, value):
        self._level = value
        self.update()

    def hideEvent(self, a0):
        if self._motion is not None:
            self._motion.stop()
            self._level = float(not self.promote.isEnabledTo(self))
        super().hideEvent(a0)

    def paintEvent(self, a0):
        if not self._level:
            return
        painter = QPainter(self)
        painter.setOpacity(self._level * 0.7)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor_from_token(Colors.SELECTED_BG))
        painter.drawRoundedRect(self.rect(), ControlMetrics.RADIUS, ControlMetrics.RADIUS)
        painter.setOpacity(self._level)
        painter.setBrush(qcolor_from_token(Colors.TEXT_ACCENT))
        painter.drawRoundedRect(2, (self.height() - 18) // 2, 3, 18, 1.5, 1.5)


class NewProjectDialog(MaskDialogBase):
    """首项为主工作区，未选工作区时使用默认项目目录。"""

    created = pyqtSignal(str, list)

    CARD_WIDTH = 500
    ZONE_HEIGHT = 176
    ROW_BATCH = 6

    def __init__(self, parent=None, existing_projects=(), *, project_name="", workspaces=()):
        super().__init__(parent)
        self._original_name = project_name
        self._workspaces_only = False
        self._submitted: tuple[str, tuple[str, ...]] | None = None
        self._auto_name = None
        original_key = str(project_name).strip().casefold()
        self._existing = {
            key for key in (str(name).strip().casefold() for name in existing_projects) if key and key != original_key
        }
        self._paths = base_paths.normalize_workspace_paths(list(workspaces))
        self._initial_paths = self._paths.copy()
        self._build_ui()
        self._name_edit.setText(project_name)
        self._render_workspaces()
        self.setAcceptDrops(True)

    @property
    def project_name(self) -> str:
        return self._submitted[0] if self._submitted else self._name_edit.text().strip()

    @property
    def workspaces(self) -> list[str]:
        return list(self._submitted[1] if self._submitted else self._paths)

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
        title = self._title = QLabel("编辑项目" if self._original_name else "创建项目", self.widget)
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
        close_btn.setAccessibleName("关闭")
        close_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: none; border-radius: 6px; }}
            QPushButton:hover {{ background: {Colors.HOVER_BG}; }}
            QPushButton:focus {{ background: {Colors.HOVER_BG}; border: 1px solid {Colors.INPUT_FOCUS_BORDER}; }}
        """)
        close_btn.clicked.connect(self.reject)
        row.addWidget(close_btn)
        return row

    def _build_name_input(self):
        self._name_edit = QLineEdit(self.widget)
        self._name_edit.setPlaceholderText("项目名称")
        self._name_edit.setAccessibleName("项目名称")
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
            QLineEdit:focus {{ border-color: {Colors.INPUT_FOCUS_BORDER}; }}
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
            QPushButton:focus {{ color: {Colors.TEXT_PRIMARY}; border: 1px solid {Colors.INPUT_FOCUS_BORDER}; border-radius: 6px; }}
        """)
        self._empty_state.clicked.connect(self._choose_folder)
        zone_layout.addWidget(self._empty_state)

        self._picked_state = QScrollArea(zone)
        self._picked_state.setWidgetResizable(True)
        self._picked_state.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._picked_state.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }" + get_unified_scrollbar_style()
        )
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        self._rows = QVBoxLayout(content)
        self._rows.setContentsMargins(2, 0, 2, 0)
        self._rows.setSpacing(2)
        self._rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._rows.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        self._picked_state.setWidget(content)
        zone_layout.addWidget(self._picked_state)
        self._show_added = None
        self._more_rows = QTimer(self)
        self._more_rows.setSingleShot(True)
        self._more_rows.timeout.connect(self._append_rows)
        return zone

    def _render_workspaces(self):
        self._refresh_create_state()
        self._empty_state.setVisible(not self._paths)
        self._picked_state.setVisible(bool(self._paths))
        self._append_rows()

    def _append_rows(self):
        # 提交和校验始终使用完整路径列表，只把屏外控件分批创建。
        start = self._rows.count()
        for index in range(start, min(start + self.ROW_BATCH, len(self._paths))):
            row = self._workspace_row(index, self._paths[index])
            self._rows.addWidget(row)
            self._connect_tab_order(index, row)
            if self._paths[index] == self._show_added:
                QTimer.singleShot(0, self._reveal_added)
        if self.isVisible() and self._rows.count() < len(self._paths):
            self._more_rows.start(8)

    def _row_at(self, index: int, *, take: bool = False) -> _WorkspaceRow:
        # 布局只包含已装载的工作区。调用方先检查已装载行数，路径总数可能更大。
        item = self._rows.takeAt(index) if take else self._rows.itemAt(index)
        assert item is not None
        row = item.widget()
        assert isinstance(row, _WorkspaceRow)
        return row

    def _connect_tab_order(self, index, row):
        previous = self._row_at(index - 1).remove if index else self._add_btn
        QWidget.setTabOrder(previous, row.promote)
        QWidget.setTabOrder(row.promote, row.replace)
        QWidget.setTabOrder(row.replace, row.remove)

    def _reveal_added(self):
        path, self._show_added = self._show_added, None
        if self.isVisible() and path in self._paths:
            index = self._paths.index(path)
            if index < self._rows.count():
                self._picked_state.ensureWidgetVisible(self._row_at(index), 0, 4)

    def _workspace_row(self, index, path):
        item = _WorkspaceRow()
        row = QHBoxLayout(item)
        row.setContentsMargins(10, 5, 4, 5)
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
        promote = item.promote = QPushButton()
        promote.setAccessibleDescription(path)
        promote.setAutoDefault(False)
        promote.setCursor(Qt.CursorShape.PointingHandCursor)
        promote.setStyleSheet(f"""
            QPushButton {{ color: {Colors.TEXT_ACCENT}; border: none; padding: 4px 6px; border-radius: 6px;
                {get_font_family_css()} {font_size_css(12)} }}
            QPushButton:enabled:hover, QPushButton:enabled:focus {{ background: {Colors.HOVER_BG}; }}
            QPushButton:disabled {{ color: {Colors.TEXT_PRIMARY}; font-weight: 600; }}
        """)
        promote.clicked.connect(lambda: self._make_primary(self._rows.indexOf(item)))
        row.addWidget(promote)
        item.set_primary(index == 0, animate=False)
        replace = item.replace = QPushButton("更换")
        replace.setAccessibleName(f"更换工作区 {path}")
        replace.setToolTip("选择另一个文件夹，保留原文件和工作区顺序")
        replace.setAutoDefault(False)
        replace.setCursor(Qt.CursorShape.PointingHandCursor)
        replace.setStyleSheet(promote.styleSheet())
        replace.clicked.connect(lambda: self._replace_workspace(item))
        row.addWidget(replace)
        remove = item.remove = QPushButton()
        remove.setAccessibleName(f"移除工作区 {path}")
        remove.setAutoDefault(False)
        remove.setIcon(get_icon("关闭"))
        remove.setFixedSize(24, 24)
        remove.setCursor(Qt.CursorShape.PointingHandCursor)
        remove.setToolTip(f"移除工作区（保留文件）\n{path}")
        remove.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: none; border-radius: 6px; }}
            QPushButton:hover {{ background: {Colors.HOVER_BG}; }}
            QPushButton:focus {{ background: {Colors.HOVER_BG}; border: 1px solid {Colors.INPUT_FOCUS_BORDER}; }}
        """)
        remove.clicked.connect(lambda: self._remove_workspace(self._rows.indexOf(item)))
        row.addWidget(remove)
        return item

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
            QPushButton:focus {{ border-color: {Colors.INPUT_FOCUS_BORDER}; }}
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
            QPushButton:focus {{ background-color: {Colors.HOVER_BG}; border: 1px solid {Colors.INPUT_FOCUS_BORDER}; padding: 1px 15px; }}
        """)
        cancel_btn.clicked.connect(self.reject)
        row.addWidget(cancel_btn)

        self._create_btn = QPushButton("保存" if self._original_name else "创建项目", self.widget)
        self._create_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._create_btn.setFixedHeight(scale_font_size(13) + 21)
        foreground = readable_text_on(Colors.TEXT_ACCENT, Colors.BUTTON_TEXT_ON_ACCENT, min_ratio=4.5)
        hover_foreground = readable_text_on(Colors.SEND_BTN_END, foreground, min_ratio=4.5)
        self._create_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {Colors.TEXT_ACCENT};
                color: {foreground};
                border: none;
                border-radius: 8px;
                padding: 2px 20px;
                {get_font_family_css()} {font_size_css(13)}; font-weight: bold;
            }}
            QPushButton:hover {{ background-color: {Colors.SEND_BTN_END}; color: {hover_foreground}; }}
            QPushButton:focus {{ border: 2px solid {foreground}; padding: 0 18px; }}
            QPushButton:hover:focus {{ border-color: {hover_foreground}; }}
            QPushButton:disabled {{ background-color: {Colors.CARD_BG.format(alpha=200)}; color: {Colors.TEXT_MUTED}; }}
        """)
        self._create_btn.clicked.connect(self._try_create)
        row.addWidget(self._create_btn)
        return row

    # ── 状态 ──────────────────────────────────────────────

    def edit_workspaces_only(self):
        """文件树入口保留项目名，选择工作区后再保存。"""
        self._workspaces_only = True
        self._title.setText("设置工作区")
        self._name_edit.setReadOnly(True)
        self._name_edit.setClearButtonEnabled(False)
        self._empty_state.setText("点击选择文件夹，或直接拖入（可多个）")
        self._refresh_create_state()

    def _refresh_create_state(self):
        name = self._name_edit.text().strip()
        if name and name.casefold() in self._existing:
            error = f"项目「{name}」已存在"
        elif not self._paths and (name in {".", ".."} or "/" in name or "\\" in name or os.path.splitdrive(name)[0]):
            error = "项目名请使用单个文件夹名称。要指定路径，请点「添加文件夹」。"
        else:
            error = ""
        self._error_label.setText(error or "工具默认在主工作区运行，@ 可搜索所有工作区的文件。")
        if bool(error) != getattr(self, "_showing_error", None):
            self._showing_error = bool(error)
            self._error_label.setStyleSheet(
                f"color: {Colors.ERROR if error else Colors.TEXT_MUTED}; background: transparent; "
                f"{get_font_family_css()} {font_size_css(11)}"
            )
        changed = not self._workspaces_only or (bool(self._paths) and self._paths != self._initial_paths)
        self._create_btn.setEnabled(bool(name) and not error and changed)

    def _pick_directory(self, current: str) -> str:
        start = os.path.dirname(current) if current else os.path.expanduser("~")
        return QFileDialog.getExistingDirectory(
            self,
            "选择工作区",
            start,
            QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks,
        )

    def _choose_folder(self):
        if path := self._pick_directory(self._paths[-1] if self._paths else ""):
            self.add_workspaces([path])

    def _replace_workspace(self, row: _WorkspaceRow):
        index = self._rows.indexOf(row)
        if index < 0:
            return
        path = self._pick_directory(self._paths[index])
        if not path or self._rows.indexOf(row) != index:
            return
        paths = self._paths.copy()
        paths[index] = path
        updated = base_paths.normalize_workspace_paths(paths)
        if len(updated) != len(paths):
            self._error_label.setText("这个文件夹已在工作区列表中，请选择其他文件夹。")
            return
        self._paths = updated
        if index == 0:
            self._sync_folder_name()
        self._rows.takeAt(index)
        row.hide()
        row.deleteLater()
        new_row = self._workspace_row(index, updated[index])
        self._rows.insertWidget(index, new_row)
        self._connect_tab_order(index, new_row)
        if index + 1 < self._rows.count():
            self._connect_tab_order(index + 1, self._row_at(index + 1))
        self._refresh_create_state()
        new_row.replace.setFocus()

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
        if not first and self.isVisible() and len(updated) > len(self._paths):
            self._show_added = updated[len(self._paths)]
        self._paths = updated
        self._render_workspaces()
        if first and not self.project_name and not self._original_name:
            self._auto_name = ""
            self._sync_folder_name()
            self._name_edit.setFocus()

    def _make_primary(self, index):
        if not 0 < index < len(self._paths):
            return
        self._show_added = None
        self._paths.insert(0, self._paths.pop(index))
        self._sync_folder_name()
        previous = self._row_at(0)
        if index < self._rows.count():
            row = self._row_at(index, take=True)
        else:
            row = self._workspace_row(0, self._paths[0])
        self._rows.insertWidget(0, row)
        self._connect_tab_order(0, row)
        if row.promote.hasFocus():
            row.remove.setFocus()
        previous.set_primary(False)
        row.set_primary(True)
        if (bar := self._picked_state.verticalScrollBar()) is not None:
            bar.setValue(0)
        self._refresh_create_state()

    def _remove_workspace(self, index):
        if not 0 <= index < len(self._paths):
            return
        self._show_added = None
        self._paths.pop(index)
        had_focus = False
        if index < self._rows.count():
            row = self._row_at(index, take=True)
            had_focus = row.remove.hasFocus()
            row.hide()
            row.deleteLater()
        if index == 0:
            self._sync_folder_name()
            if self._rows.count():
                self._row_at(0).set_primary(True)
        self._render_workspaces()
        if had_focus:
            next_index = min(index, self._rows.count() - 1)
            target = self._row_at(next_index).remove if next_index >= 0 else self._empty_state
            target.setFocus()

    def _try_create(self):
        if self._submitted or not self._create_btn.isEnabled() or self._closing_result is not None:
            return
        # 信号可能重入，编辑模式又要等退场动画结束才读取。两条路径使用同一份确认值。
        self._submitted = self.project_name, tuple(self._paths)
        self._more_rows.stop()
        self.widget.setEnabled(False)
        if not self._original_name:
            self.created.emit(self.project_name, self.workspaces)
        self.accept()

    # ── 几何 ──────────────────────────────────────────────

    def _center_widget(self):
        x = max(0, (self.width() - self.widget.width()) // 2)
        y = max(0, (self.height() - self.widget.height()) // 2)
        self.widget.move(x, y)

    def resizeEvent(self, a0):
        super().resizeEvent(a0)
        self._center_widget()

    def showEvent(self, a0):
        if self._submitted:
            self._submitted = None
            self.widget.setEnabled(True)
        super().showEvent(a0)
        if self._workspaces_only:
            (self._row_at(0).replace if self._paths else self._empty_state).setFocus()
        else:
            self._name_edit.setFocus()
        if self._rows.count() < len(self._paths):
            self._more_rows.start(8)

    def hideEvent(self, a0):
        self._show_added = None
        self._more_rows.stop()
        super().hideEvent(a0)
