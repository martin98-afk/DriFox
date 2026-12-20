# -*- coding: utf-8 -*-
"""欢迎卡片模式页签条（Qt 层，不放进单页 WebView）。

与旧 MessageCard._build_welcome_mode_tabs 同款：CustomTabButton + FlowLayout +
TabIndicatorController；由 ChatAreaModule 挂在单页视图下方，仅欢迎页显示。
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

from PyQt5.QtCore import QEvent, QRect, Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QSizePolicy

from app.utils.design_tokens import scale_font_size
from app.widgets.custom_title_bar import CustomTabButton, TabHoverSyncHost, TabIndicatorController
from app.widgets.flow_layout import FlowLayout


class WelcomeTabsBar(TabHoverSyncHost):
    """欢迎页模式切换页签条（会话 / 插件注册 tab）。"""

    modeSelected = pyqtSignal(str)
    _FONT = 12

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._layout = FlowLayout(self, spacing=4, alignment=Qt.AlignHCenter, margins=(4, 4, 4, 0))
        self._buttons: List[CustomTabButton] = []
        self._ids: List[str] = []
        self._active = ""
        self._indicator = TabIndicatorController(self, self, self._active_geometry)
        self._snap_timer = QTimer(self)
        self._snap_timer.setSingleShot(True)
        self._snap_timer.timeout.connect(self._snap)
        self.installEventFilter(self)
        if parent is not None:
            parent.installEventFilter(self)
        self.setVisible(False)

    def eventFilter(self, watched, event):
        if watched is self.parentWidget() and event.type() == QEvent.Resize:
            self._place_at_bottom()
        return super().eventFilter(watched, event)

    # ── 状态 ──────────────────────────────────────────────
    def _active_geometry(self) -> Optional[QRect]:
        try:
            idx = self._ids.index(self._active)
        except ValueError:
            return None
        if not (0 <= idx < len(self._buttons)):
            return None
        try:
            return self._buttons[idx].geometry()
        except RuntimeError:
            return None

    def set_specs(self, specs: Sequence[Tuple[str, str]], active_mode: str = "") -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.setParent(None)
                w.hide()
                w.deleteLater()
        self._buttons = []
        self._ids = []
        for key, label in specs:
            btn = CustomTabButton(str(key), str(label), self, indicator_managed=True, font_size=self._FONT)
            btn.clicked.connect(self._on_clicked)
            self._layout.addWidget(btn)
            self._buttons.append(btn)
            self._ids.append(str(key))
        self._active = str(active_mode or "")
        if self._active not in self._ids and self._ids:
            self._active = self._ids[0]
        for i, btn in enumerate(self._buttons):
            btn.set_active(self._ids[i] == self._active)
        self.setVisible(len(self._ids) > 1)
        self._apply_font()
        self._sync_height()
        self._snap_timer.start(0)

    def set_active(self, mode: str) -> None:
        mode = str(mode or "")
        if mode not in self._ids:
            return
        self._active = mode
        for i, btn in enumerate(self._buttons):
            btn.set_active(self._ids[i] == self._active)
        self._snap_timer.start(0)

    def _on_clicked(self, mode: str) -> None:
        if mode == self._active:
            return
        self.set_active(mode)
        self.modeSelected.emit(mode)

    # ── 布局 ──────────────────────────────────────────────
    def _apply_font(self) -> None:
        fs = scale_font_size(self._FONT)
        for btn in self._buttons:
            try:
                btn.set_font_size(fs)
            except Exception:
                pass

    def _sync_height(self) -> None:
        width = self.width()
        if width <= 0:
            return
        try:
            h = self._layout.heightForWidth(width)
            if h > 0 and self.height() != h:
                self.setFixedHeight(h)
        except Exception:
            pass
        self._place_at_bottom()

    def _place_at_bottom(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        h = self.sizeHint().height()
        if h > 0:
            self.setGeometry(0, max(0, parent.height() - h), parent.width(), h)
            self.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_height()
        self._snap_timer.start(0)

    def _snap(self) -> None:
        try:
            self._indicator.snap_to_active()
        except Exception:
            pass
