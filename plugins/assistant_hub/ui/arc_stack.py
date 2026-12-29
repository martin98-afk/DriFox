# -*- coding: utf-8 -*-
"""助手选择区。固定显示头像、名称和新建入口，超出两行时在区内滚动。"""

from __future__ import annotations

import math
from typing import List, Optional

from PyQt5.QtCore import QRectF, Qt, QVariantAnimation, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QColor, QPainter, QPen
from PyQt5.QtWidgets import QAbstractButton, QFrame, QLabel, QScrollArea, QWidget

from drifox_zero.sdk import Animations, Colors, Shadows, retarget

from .assistant_avatar import RoundAvatar, qcolor_from

CARD_SIZE = 62
NAME_AREA = 22
LIFT_HOVER = 4
PAD = 8  # 选中光环、缩放和上浮的绘制余量
CARD_W = CARD_SIZE + 2 * PAD
CARD_H = CARD_SIZE + NAME_AREA + 2 * PAD
SPREAD_STEP = CARD_W + 8
SIDE_MARGIN = 8
CONTAINER_H = CARD_H + 2 * SIDE_MARGIN


class _PickerButton(QAbstractButton):
    """原生按钮处理点击、空格和焦点，补充回车确认和键盘焦点框。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(CARD_W, CARD_H)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
            return
        super().keyPressEvent(event)

    def _draw_focus(self, painter):
        if self.hasFocus() and not self.underMouse():
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(Colors.TEXT_ACCENT), 1, Qt.DashLine))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), 8, 8)


class _AgentCard(_PickerButton):
    """单张卡片：圆形头像 + 名字 + 选中/主助手/悬停态。"""

    def __init__(self, aid: str, name: str, color: str, image_path: str, parent=None):
        super().__init__(parent)
        self.aid = aid
        self.set_name(name)
        self._selected = False
        self._primary = False
        self._hover = False
        self._lift = 0.0
        self._scale = 1.0
        self._avatar = RoundAvatar(
            size=CARD_SIZE - 6, text=name, color=color, image_path=image_path or None, parent=self
        )
        self._avatar.move(3 + PAD, 3 + PAD)
        self._avatar.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._avatar.show()
        # 主助手徽章：独立子控件（z 序高于头像，不被遮挡），set_primary 时显示
        self._badge = QLabel("★", self)
        self._badge.setAlignment(Qt.AlignCenter)
        self._badge.setFixedSize(16, 16)
        self._badge.setStyleSheet(
            f"QLabel {{ background: {Colors.TEXT_ACCENT}; color: #FFFFFF;"
            f"border: 2px solid {Colors.CARD_BG_SOLID}; border-radius: 8px;"
            f"font-size: 9px; font-weight: bold; }}"
        )
        self._badge.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._badge.hide()

    # ── 状态 ──
    def set_selected(self, on: bool) -> None:
        if self._selected != on:
            self._selected = on
            self._animate_scale(1.06 if on else 1.0)
            self.update()

    def set_name(self, name: str) -> None:
        self.name = name
        self.setAccessibleName(name)
        self.setToolTip(name)
        self.update()

    def set_primary(self, on: bool) -> None:
        if self._primary != on:
            self._primary = on
            self.setAccessibleDescription("主助手" if on else "")
            if on:
                self._badge.show()
                self._badge.raise_()
            else:
                self._badge.hide()
            self._update_badge_geom()
            self.update()

    def _update_badge_geom(self) -> None:
        """徽章几何：底部中央，随 scale（绕圆心）与 lift 动画同步移动。"""
        size = 16
        cx = CARD_SIZE / 2
        cy = CARD_SIZE / 2 + (CARD_SIZE - 4 - CARD_SIZE / 2) * self._scale - self._lift
        self._badge.setGeometry(PAD + round(cx - size / 2), PAD + round(cy - size / 2), size, size)

    def set_avatar_image(self, image_path: Optional[str]) -> None:
        """换人格头像后轻量刷新单卡（不重建堆叠，保留动画状态）。"""
        self._avatar.set_image(image_path or None)

    def set_hover_lift(self, on: bool) -> None:
        self._animate_lift(LIFT_HOVER if on else 0.0)

    # ── 动画（QVariantAnimation 回调式：valueChanged 同步 avatar 子控件几何，
    #    避免 paintEvent 的 translate/scale 只作用于自绘部分、头像掉队）──
    @pyqtSlot("QVariant")
    def _apply_scale(self, v: float) -> None:
        self._scale = v
        # 围绕圆心缩放头像，与 paintEvent 的 scale 变换保持一致。
        # ⚠ 尺寸取偶：奇数尺寸中心落在 x.5，round 后偏离圆心 0.5px（视觉显歪）；
        # ⚠ 必须经 set_avatar_size 同步真实尺寸：setFixedSize 钳制下 setGeometry
        #   只改位置不改大小 → 位置按目标尺寸算、实际尺寸还是旧的 → 中心跑偏
        av = CARD_SIZE - 6
        size = int(round(av * v))
        if size % 2 == 1:
            size -= 1
        cx = cy = CARD_SIZE / 2
        x = PAD + round(cx - size / 2)
        y = PAD + round(cy - size / 2 - round(self._lift))
        self._avatar.set_avatar_size(size)
        self._avatar.setGeometry(x, y, size, size)
        self._update_badge_geom()
        self.update()

    @pyqtSlot("QVariant")
    def _apply_lift(self, v: float) -> None:
        self._lift = v
        offset = PAD + (CARD_SIZE - self._avatar.width()) // 2
        self._avatar.move(offset, offset - round(v))
        self._update_badge_geom()
        self.update()

    def _scaled_anim(self, attr: str, apply_cb) -> QVariantAnimation:
        """取（或惰性创建）缩放/上浮动画对象：同名属性全程只用一个动画

        ★ 旧实现每次 new 一个且不停旧的：连点/快速 hover 时新旧两条同时
        ``valueChanged`` 写同一个 ``_scale`` / ``_lift`` → 数值打架、非单调抖动。
        """
        key = f"{attr}_anim"
        anim = getattr(self, key, None)
        if anim is None:
            anim = QVariantAnimation(self)
            # 直接绑定 Qt 槽，卡片销毁时自动断开，不让闭包持有旧头像。
            anim.valueChanged.connect(apply_cb)
            setattr(self, key, anim)
        return anim

    def _animate_scale(self, target: float) -> None:
        # 缩放是比例，按像素的默认阈值会让 1.06 倍直接跳到终点。
        if not retarget(
            self._scaled_anim("scale", self._apply_scale),
            self._scale,
            target,
            duration=Animations.HOVER_MS if self.isVisible() and Animations.motion_enabled() else 0,
            epsilon=0.001,
            curve=Animations.EASE_HOVER,
        ):
            self._apply_scale(target)

    def _animate_lift(self, target: float) -> None:
        if not retarget(
            self._scaled_anim("lift", self._apply_lift),
            self._lift,
            target,
            duration=Animations.HOVER_MS if self.isVisible() and Animations.motion_enabled() else 0,
            curve=Animations.EASE_HOVER,
        ):
            self._apply_lift(target)

    # ── 事件 ──
    def enterEvent(self, e):  # noqa: N802
        self._hover = True
        self.set_hover_lift(True)
        self.update()

    def leaveEvent(self, e):  # noqa: N802
        self._hover = False
        self.set_hover_lift(False)
        self.update()

    # ── 绘制 ──
    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        self._draw_focus(p)
        p.save()
        # 余量平移：光环/缩放画出内容区也不被控件边界裁剪（历史坑：光环被裁成弓形）
        p.translate(PAD, PAD)
        # 缩放绘制（选中 1.06）
        if self._scale != 1.0:
            p.translate(CARD_SIZE / 2, CARD_SIZE / 2)
            p.scale(self._scale, self._scale)
            p.translate(-CARD_SIZE / 2, -CARD_SIZE / 2)
        p.translate(0, -self._lift)

        # 底框（原版 2.5px bg-card 描边 + 阴影）
        rect = QRectF(1.5, 1.5, CARD_SIZE - 3, CARD_SIZE - 3)
        shadow = Shadows.CARD if not self._hover else Shadows.FLOATING
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, shadow.get("alpha", 40) if isinstance(shadow, dict) else 40))
        p.drawEllipse(rect.adjusted(0, 2, 0, 2))
        # 选中柔光环：外侧低透明度 accent 圈，柔化实色描边的生硬感
        if self._selected:
            glow = QColor(Colors.TEXT_ACCENT)
            glow.setAlpha(64)
            p.setPen(QPen(glow, 4))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(rect.adjusted(-2.5, -2.5, 2.5, 2.5))
        # 边框：选中 accent，其余灰
        border = QColor(Colors.TEXT_ACCENT) if self._selected else QColor(Colors.BORDER)
        p.setPen(QPen(border, 2))
        # ⚠ QColor 不认 "rgba(...)" 字符串（无效色不报错、绘制成黑），必须经 qcolor_from 解析
        p.setBrush(qcolor_from(Colors.CARD_BG.format(alpha=250)))
        p.drawEllipse(rect)
        # 只让头像上浮，选中、悬停时名称始终对齐。
        p.restore()
        p.setPen(QColor(Colors.TEXT_ACCENT if self._selected else Colors.TEXT_PRIMARY))
        font = self.font()
        font.setPixelSize(12)
        font.setBold(self._selected)
        p.setFont(font)
        label = p.fontMetrics().elidedText(self.name, Qt.ElideRight, CARD_W - 4)
        p.drawText(QRectF(2, PAD + CARD_SIZE + 4, CARD_W - 4, NAME_AREA), Qt.AlignCenter, label)
        p.end()


class _AddCard(_PickerButton):
    """始终可见的新建入口。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAccessibleName("新建助手")
        self.setToolTip("新建助手")

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        self._draw_focus(p)
        p.translate(PAD, PAD)
        rect = QRectF(2, 2, CARD_SIZE - 4, CARD_SIZE - 4)
        pen = QPen(QColor(Colors.TEXT_ACCENT), 1.5, Qt.DashLine)
        pen.setDashPattern([4, 3])
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(rect)
        p.setPen(QColor(Colors.TEXT_ACCENT))
        font = self.font()
        font.setPixelSize(22)
        p.setFont(font)
        p.drawText(QRectF(0, 0, CARD_SIZE, CARD_SIZE), Qt.AlignCenter, "+")
        p.setPen(QColor(Colors.TEXT_ACCENT))
        font2 = self.font()
        font2.setPixelSize(12)
        p.setFont(font2)
        p.drawText(QRectF(0, CARD_SIZE + 4, CARD_SIZE, NAME_AREA), Qt.AlignCenter, "新建助手")
        p.end()


class ArcCardStack(QScrollArea):
    """置顶助手选择区。卡片从左到右排列，鼠标进入时不改变命中位置。"""

    selectionChanged = pyqtSignal(str)
    createRequested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedHeight(CONTAINER_H)
        self.setMinimumWidth(240)
        self._grid = QWidget()
        self.setWidget(self._grid)
        self._cards: List[_AgentCard] = []
        self._selected_aid = ""
        self._primary_aid = ""
        self._add_card = _AddCard(self._grid)
        self._add_card.clicked.connect(self.createRequested)

    def set_assistants(self, items: List[dict]) -> None:
        for card in self._cards:
            card.hide()
            card.deleteLater()
        self._cards.clear()
        for item in items:
            card = _AgentCard(
                item["id"], item["name"], item.get("color", "#7C3AED"), item.get("avatar_path", ""), self._grid
            )
            card.clicked.connect(lambda checked=False, aid=card.aid: self._on_card_clicked(aid))
            card.show()
            self._cards.append(card)
        if self._cards:
            QWidget.setTabOrder(self._cards[-1], self._add_card)
        self._selected_aid = items[0]["id"] if items else ""
        self._sync_states()
        self._relayout()

    def set_selected(self, aid: str) -> None:
        if self._selected_aid != aid:
            self._selected_aid = aid
            self._sync_states()
            self._reveal_selected()

    def set_primary(self, aid: str) -> None:
        self._primary_aid = aid
        self._sync_states()

    def set_name(self, aid: str, name: str) -> None:
        """改名只更新对应卡片，保持当前选中项和正在编辑的光标。"""
        for card in self._cards:
            if card.aid == aid:
                card.set_name(name)
                card._avatar.set_text(name)
                card.update()
                break

    def set_avatar(self, aid: str, avatar_path: str) -> None:
        """更新单卡头像（人格头像变更后由宿主调用）。"""
        for c in self._cards:
            if c.aid == aid:
                c.set_avatar_image(avatar_path or None)
                break

    def _sync_states(self) -> None:
        for c in self._cards:
            c.set_selected(c.aid == self._selected_aid)
            c.set_primary(c.aid == self._primary_aid)

    def _on_card_clicked(self, aid: str) -> None:
        self.set_selected(aid)
        self.selectionChanged.emit(aid)

    def _reveal_selected(self) -> None:
        for card in self._cards:
            if card.aid == self._selected_aid:
                self.ensureWidgetVisible(card, 0, 0)
                break

    def _relayout(self) -> None:
        # 从未扣除滚动条的宽度计算，避免从窄窗放大后一直多占一行。
        width = self.maximumViewportSize().width()
        cards = [*self._cards, self._add_card]

        def capacity(w):
            # 卡片内部已为光环留白。优先收紧列间距，避免只为新建按钮多占整行。
            return max(1, (w - SIDE_MARGIN * 2) // CARD_W)

        columns = capacity(width)
        if len(cards) > columns * 2:
            width -= self.verticalScrollBar().sizeHint().width()
            columns = capacity(width)
        rows = math.ceil(len(cards) / columns)
        self.setFixedHeight(CONTAINER_H if rows == 1 else CONTAINER_H + CARD_H)
        self._grid.resize(width, rows * CARD_H + SIDE_MARGIN * 2)
        for index, card in enumerate(cards):
            row, col = divmod(index, columns)
            count = min(columns, len(cards) - row * columns)
            available = width - SIDE_MARGIN * 2 - CARD_W
            step = min(SPREAD_STEP, available // max(1, count - 1))
            start = (width - CARD_W - (count - 1) * step) // 2
            card.move(start + col * step, SIDE_MARGIN + row * CARD_H)
        self._reveal_selected()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "_add_card"):
            self._relayout()
