# -*- coding: utf-8 -*-
"""CardStackContainer — 停靠区多卡堆叠容器（Pivot 切换条 + QStackedWidget）

与 CardContainer（单卡互斥 + 展开动画）互补：仅服务 DOCK 容器的堆叠声明卡。
宿主（TabManagerWindow）在 LEFT/RIGHT 停靠区并行挂 CardContainer（非堆叠卡）
与 CardStackContainer（堆叠卡）；两容器互不感知，CardManager 统一裁决。
"""

from typing import Dict, Optional

from PyQt5 import sip
from PyQt5.QtCore import QSignalBlocker
from PyQt5.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from app.ui import Pivot
from app.widgets.cards.card_manager import CardManager, ContainerType


class CardStackContainer(QWidget):
    """堆叠卡容器：可见集来自 CardManager.get_visible_cards"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._window_id: str = ""
        self._container_type: Optional[ContainerType] = None
        self._cm: Optional[CardManager] = None
        self._widgets: Dict[str, QWidget] = {}

        self.setObjectName("cardStackContainer")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(4)
        self._pivot = Pivot(self)
        self._pivot.setObjectName("cardStackPivot")
        self._stack = QStackedWidget(self)
        self._layout.addWidget(self._pivot)
        self._layout.addWidget(self._stack, 1)
        self._pivot.currentItemChanged.connect(self._on_pivot_changed)
        self.hide()

    # ── 上下文与卡片管理 ──

    def set_container_context(self, window_id: str, container_type: ContainerType) -> None:
        self._window_id = window_id
        self._container_type = container_type
        self._cm = CardManager.get_instance()
        self._cm.bind_dock_view(window_id, container_type, self.sync_from_manager)

    def attach_card(self, card_id: str, widget: QWidget) -> None:
        if card_id in self._widgets:
            return
        self._widgets[card_id] = widget
        self._pivot.addItem(routeKey=card_id, text=widget.windowTitle() or card_id)
        self._stack.addWidget(widget)
        widget.destroyed.connect(self._forget_deleted_cards)
        self.sync_from_manager()

    def _forget_deleted_cards(self):
        for cid, page in list(self._widgets.items()):
            if sip.isdeleted(page):
                if self._cm is not None:
                    self._cm.unregister_card(cid, self._window_id)
                if cid in self._widgets:
                    self.detach_card(cid)

    def detach_card(self, card_id: str) -> None:
        self.sync_from_manager(removed=card_id)

    def sync_from_manager(self, removed: Optional[str] = None) -> None:
        """只切换当前页。逐页 show 再 hide 会让后台 Web 页面也开始渲染。"""
        if sip.isdeleted(self):
            return
        old = self._widgets.pop(removed, None) if removed is not None else None
        if old is not None:
            self._pivot.removeItem(removed)
        if self._cm is not None and self._container_type is not None:
            visible = [
                cid for cid in self._cm.get_visible_cards(self._window_id, self._container_type) if cid in self._widgets
            ]
            if visible:
                active = self._cm.active_dock_card(self._window_id, self._container_type)
                target = active if active in visible else visible[-1]
                page = self._widgets[target]
                self._stack.setCurrentWidget(page)
                if page.isHidden():
                    page.show()
                opened = set(visible)
                for key, button in self._pivot.items.items():
                    button.setVisible(key in opened)
                self._pivot.setVisible(len(visible) > 1)
                with QSignalBlocker(self._pivot):
                    self._pivot.setCurrentItem(target)
                self.show()
            else:
                self.hide()
        # 先完成交接再摘当前页，避免 QStackedWidget 自动选中一张未打开的卡。
        if old is not None and not sip.isdeleted(old):
            old.destroyed.disconnect(self._forget_deleted_cards)
            self._stack.removeWidget(old)

    def count(self) -> int:
        return self._stack.count()

    def active_card_id(self) -> Optional[str]:
        if self.isHidden():
            return None
        w = self._stack.currentWidget()
        for cid, cw in self._widgets.items():
            if cw is w:
                return cid
        return None

    def _on_pivot_changed(self, card_id: str) -> None:
        if card_id not in self._widgets:
            return
        if self._cm is not None and self._window_id:
            self._cm.set_active_card(card_id, self._window_id)
