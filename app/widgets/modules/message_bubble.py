# -*- coding: utf-8 -*-
"""消息气泡：靠近发送者头像的一角收小，其余三个角保持圆润。

轮廓自绘，避免背景样式传播给内部的正文、图片和工具面板。
"""

from typing import Optional

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import QWidget

from app.widgets.modules.identity_header import _qcolor

RADIUS = 15.0
SENDER_RADIUS = 5.0
BORDER_WIDTH = 1.0


def ensure_bubble_contrast(bg_spec: str, backdrop_spec: str, role: str = "user") -> str:
    """助手用聊天背景的浅色层，用户保留主题色相和透明度。"""
    color = _qcolor(bg_spec, QColor(Qt.transparent))
    backdrop = _qcolor(backdrop_spec, QColor(Qt.transparent))
    if not color.alpha() or not backdrop.alpha():
        return bg_spec

    hue, saturation, lightness, alpha = color.getHslF()
    bg_hue, bg_saturation, bg_lightness, _ = backdrop.getHslF()
    if role == "assistant":
        # 取背景色相，避免深蓝等冷色主题的回答区域泛棕。
        lightness = min(1.0, bg_lightness + 22 / 255)
        hue, saturation = bg_hue, min(bg_saturation, 0.20)
    elif abs(lightness - bg_lightness) < 44 / 255:
        # 浅色主题少压暗、保留更多色彩，避免短消息显成一块灰。
        if bg_lightness >= 0.5:
            lightness = bg_lightness - 26 / 255
            saturation = min(saturation, 0.65)
        else:
            lightness = bg_lightness + 56 / 255
            saturation = min(saturation, 0.35)

    out = QColor.fromHslF(hue, saturation, lightness, alpha)
    return f"rgba({out.red()}, {out.green()}, {out.blue()}, {out.alpha()})"


class MessageBubble(QWidget):
    """pin_side 指定发送者所在侧，省略时使用四个相同的圆角。"""

    def __init__(self, pin_side: Optional[str] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._pin_side = pin_side
        self._color = QColor(Qt.transparent)
        self._border_color = QColor(Qt.transparent)
        # 气泡轮廓路径缓存（几何不变即复用，resizeEvent 失效）：流式光带
        # 50ms/帧逐次 paint 重建路径是热点，缓存后 paint
        # 只复用现成路径（2026-11-19 采样 TOP1 修复）。
        self._shape_path: Optional[QPainterPath] = None
        # ⚠️ 不在这里建 layout：调用方（_setup_user_bubble / _setup_ui）会建自己的
        # layout —— widget 已有 layout 时再 Q-XxxLayout(self) 会产生孤儿 layout，
        # 子控件不再被管理（2026-09-23 用户气泡内容塌缩根因）。
        if pin_side == "right":
            # 用户的纯文本视图自带留白。两侧水平内边距与 sync_width 的 24px 预留一致。
            self.setContentsMargins(12, 4, 12, 4)
        else:
            # 助手气泡收紧四边内边距；正文 WebView 自带 body padding，文字不贴边。
            self.setContentsMargins(8, 6, 8, 6)

    def resizeEvent(self, event):
        self._shape_path = None  # 几何变化 → 轮廓缓存失效
        super().resizeEvent(event)

    def set_bubble_color(self, color: str) -> None:
        """更新气泡底色（幂等；主题切换时由 MessageCard._apply_card_style 调用）

        ⚠️ 颜色串走 _qcolor 安全解析：主题色常是 CSS rgba(...) 格式，
        QColor 直接解析返回无效色，QPainter 拿无效 brush 会画成纯黑。
        """
        c = _qcolor(color, QColor(Qt.transparent))
        if c == self._color:
            return
        self._color = c
        self.update()

    def set_border_color(self, color: str) -> None:
        """设置气泡的细边框色（幂等；透明 = 不画）"""
        c = _qcolor(color, QColor(Qt.transparent))
        c.setAlphaF(c.alphaF() * 0.55)
        if c == self._border_color:
            return
        self._border_color = c
        self._shape_path = None  # 有无边框决定轮廓内缩量，缓存必须失效
        self.update()

    def paintEvent(self, event):
        if self._color.alpha() == 0 and self._border_color.alpha() == 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        has_border = self._border_color.isValid() and self._border_color.alpha() > 0
        shape = self._shape_path
        if shape is None:
            # 描边沿轮廓线居中绘制：轮廓贴 0/h/w 时半个笔宽落在控件外被裁。
            # 实测助手气泡左缘只剩 1 设备像素、右侧 2 像素且更实——左侧看着
            # 像被边界切掉一点（2026-11-28）。有边框时四边内缩半个笔宽。
            inset = (BORDER_WIDTH / 2.0) if has_border else 0.0
            shape = self._make_shape(inset)
            self._shape_path = shape

        # 填充+描边合并为一次 drawPath（brush 填内部 + pen 描居中轮廓；Qt 同一次
        # 绘制先 brush 后 pen，与旧「先填后描」视觉等价，抗锯齿栅格化减半）。
        # 无边框时退化为 NoPen，与旧行为一致。
        if has_border:
            pen = QPen(self._border_color)
            pen.setWidthF(BORDER_WIDTH)
            painter.setPen(pen)
        else:
            painter.setPen(Qt.NoPen)
        painter.setBrush(self._color)
        painter.drawPath(shape)

        painter.end()

    def _make_shape(self, inset: float) -> QPainterPath:
        """从上边开始顺时针描出轮廓，窄气泡的圆角不超过短边的一半。"""
        x, y = self.width() - inset, self.height() - inset
        radius = min(RADIUS, (min(x, y) - inset) / 2)
        small = min(SENDER_RADIUS, radius)
        left = small if self._pin_side == "left" else radius
        right = small if self._pin_side == "right" else radius

        path = QPainterPath()
        path.moveTo(inset + left, inset)
        path.lineTo(x - right, inset)
        path.quadTo(x, inset, x, inset + right)
        path.lineTo(x, y - radius)
        path.quadTo(x, y, x - radius, y)
        path.lineTo(inset + radius, y)
        path.quadTo(inset, y, inset, y - radius)
        path.lineTo(inset, inset + left)
        path.quadTo(inset, inset, inset + left, inset)
        path.closeSubpath()
        return path
