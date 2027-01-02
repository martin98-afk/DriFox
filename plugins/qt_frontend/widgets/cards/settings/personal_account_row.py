"""侧栏个人信息和快捷菜单。"""

import hashlib
import sys
import weakref
import sip
import time
from functools import lru_cache
from loguru import logger
from PyQt5.QtCore import Qt, QSize, pyqtSignal, QPoint, QPointF, QRectF, QTimer
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from ....qt.info_bar import InfoBar, InfoBarPosition
from ....qt.controls import SwitchButton, TransparentToolButton
from ....utils.app_icon import AppIcon

from .... import window_registry
from ....utils import theme_mode
from ....dependencies import base_settings
from ....utils.design_tokens import Colors, font_size_css, scale_font_size, system_font_family
from ....utils.appearance import get_font_family_css, get_icon, get_unified_font
from ...button_warmup import ButtonWarmup
from .theme_mode_card import ThemeModeSelector
from ...elided_label import _ElidedLabel

_AVATAR_COLORS = [
    "#c71d23",
    "#e74c3c",
    "#e67e22",
    "#f39c12",
    "#27ae60",
    "#2ecc71",
    "#1abc9c",
    "#3498db",
    "#2980b9",
    "#9b59b6",
    "#8e44ad",
    "#34495e",
]

# QEvent 枚举值：PyQt5 未暴露这两个名字（QEvent.DevicePixelRatioChange 访问即
# AttributeError），Qt5 的数值固定，直接写常量。用于 DPR 变化时使头像缩放缓存失效。
_EV_DEVICE_PIXEL_RATIO_CHANGE = 154  # QEvent::DevicePixelRatioChange (Qt 5.9+)
_EV_SCREEN_CHANGE_INTERNAL = 175  # QEvent::ScreenChangeInternal


def _color_for_name(name: str) -> str:
    idx = int(hashlib.md5(name.encode()).hexdigest(), 16) % len(_AVATAR_COLORS)
    return _AVATAR_COLORS[idx]


@lru_cache(maxsize=16)
def _avatar_font(size: int) -> QFont:
    """头像字母字体：系统 UI 无衬线 + 像素档随头像尺寸

    不用 get_unified_font（楷体）：楷体字形斜倾且 em 框偏移，单字母在圆内
    视觉上偏斜偏心（用户实测 D 不在圆心）。缩写头像（GitHub/Teams 风）惯例
    用无衬线粗体。Windows 保留拉丁与中文回退链，其他平台优先使用系统界面
    字体，避免启动时为不存在的 Windows 字体同步遍历全部字体别名。

    按 size 缓存（返回值只读）：族链与像素大小均不依赖主题；DPI/字号变化会
    随控件逻辑尺寸改变 size，自然命中新键。
    """
    if sys.platform == "win32":
        # Qt 5 的 setFamilies 不会改写 family()，首选字体与回退链需要保持一致。
        f = QFont("Segoe UI")
        f.setFamilies(["Segoe UI", "Microsoft YaHei UI", "Helvetica", "Arial"])
    else:
        f = QFont(system_font_family())
    f.setPixelSize(max(9, int(size * 0.65)))
    f.setBold(True)
    return f


@lru_cache(maxsize=16)
def _avatar_metrics(size: int) -> tuple[QFont, QFontMetrics]:
    """头像字母 (font, metrics) 缓存：QFontMetrics 构造是首次 paint 的冷成本之一"""
    font = _avatar_font(size)
    return font, QFontMetrics(font)


@lru_cache(maxsize=64)
def _avatar_text_offset(size: int, text: str) -> tuple[float, float]:
    """字母以字形 ink rect 居中所需的左上偏移（按 (尺寸, 字符) 缓存）"""
    _font, metrics = _avatar_metrics(size)
    br = metrics.boundingRect(text)
    return (size - br.width()) / 2.0 - br.x(), (size - br.height()) / 2.0 - br.y()


def warmup_avatar_text() -> None:
    """预热头像字母绘制缓存（须在 GUI 线程调用）。

    首次 QFontMetrics/字形度量会冷加载字体引擎，实测首帧 paint 阻塞 70ms+；
    调用后按当前 DPI/字号预先填好缓存，避免首次 paintEvent 承担该成本。
    """
    # 36：非 macOS 折叠态默认尺寸（_COLLAPSED_PANEL_WIDTH=46 → rail-4-6）；
    # 28/32/40/44 按当前字号缩放（默认控件 / 展开态 / 折叠上限 / 弹窗头像）。
    sizes = {
        scale_font_size(28),
        scale_font_size(32),
        scale_font_size(40),
        scale_font_size(44),
        36,
    }
    for size in sizes:
        _avatar_text_offset(size, "?")


def _avatar_palette(base: QColor) -> tuple:
    """头像配色：降饱和基色 + 对角渐变深端色

    12 色表本身高饱和，纯色填充在浅色卡片上很扎眼（用户反馈「难看」）；
    统一压饱和 28%，深端 darker(122) 约深 18%，立体感交给渐变而非色相差。
    """
    c = QColor(base)
    h, s, l, _a = c.getHslF()
    if h >= 0:  # 灰阶（h=-1）无饱和度可降
        c.setHslF(h, s * 0.72, l)
    return c, QColor(c).darker(122)


class _AvatarCircleWidget(QWidget):
    """使用 QPainter 绘制的圆形头像 — DPI 感知

    替代 QLabel + QPixmap + setDevicePixelRatio 方案。
    直接在 paintEvent 中用 QPainter 绘制圆 + 文字，Qt 自动处理 DPI 缩放，
    避免物理像素四舍五入导致的逻辑尺寸不匹配和裁剪问题。
    """

    clicked = pyqtSignal()

    def __init__(self, text: str = "?", parent=None):
        super().__init__(parent)
        self._text = text[0].upper() if text else "?"
        self._bg_color = QColor(_color_for_name(text))
        self._size = 28
        self._invalid = False  # 绑定失效警示（红边 + 红点角标）
        self._image: QPixmap | None = None  # 真实头像原图（未缩放）；None 回退字母渐变球
        # 缩放结果缓存：键为 (逻辑边长, dpr)。高分屏下每帧重采样 512→58 物理像素
        # 约 0.1ms，卡片刷新/悬浮动画期间会被反复触发，缓存掉。
        self._scaled_cache: QPixmap | None = None
        self._scaled_key: tuple | None = None
        self.setFixedSize(self._size, self._size)
        self.setCursor(Qt.PointingHandCursor)

    def set_image(self, pixmap: "QPixmap | bytes | None"):
        """设置真实头像图（圆形裁剪渲染）；None 清除回退字母渐变球"""
        if self._image is None and pixmap is None:
            return
        from .avatar import avatar_pixmap

        self._image = avatar_pixmap(pixmap)
        self._scaled_cache = None
        self._scaled_key = None
        self.update()

    def image(self) -> "QPixmap | None":
        """当前真实头像图（未拉到时 None，调用方自行回退字母球）"""
        return self._image

    def has_image(self) -> bool:
        return self._image is not None and not self._image.isNull()

    def set_avatar(self, text: str):
        """更新头像文字和背景色"""
        self._text = text[0].upper() if text else "?"
        self._bg_color = QColor(_color_for_name(text))
        self.setToolTip(text)
        self.update()

    def set_invalid(self, invalid: bool):
        """设置绑定失效警示样式（红色圆环边框 + 右上角红点角标）"""
        if self._invalid == invalid:
            return
        self._invalid = invalid
        self.update()

    def set_size(self, size: int):
        """更新头像逻辑尺寸"""
        self._size = size
        self.setFixedSize(size, size)
        self.update()

    def _scaled_for(self, ellipse_rect: QRectF, device) -> QPixmap:
        """按物理像素预缩放头像（带 dpr），结果按 (边长, dpr) 缓存

        为什么缩到「物理」而不是「逻辑」：paintEvent 的 QPainter 已带 DPR 变换
        （逻辑 1 单位 = 物理 dpr 像素）。若把 pixmap 缩到逻辑尺寸再交给它绘制，
        等于 512 → 26 → 放大回 58 物理像素，先砍掉 ~82% 再插值，高分屏上头像发糊。
        缩到物理尺寸并 setDevicePixelRatio(dpr)，绘制时是 1:1 映射，细节全留
        （实测 2.25x 屏 Laplacian 方差 17 → 123）。dpr=1 时两者等价，无副作用。
        """
        dpr = float(device.devicePixelRatioF()) if device is not None else 1.0
        if dpr <= 0:
            dpr = 1.0
        side = max(1, int(round(ellipse_rect.width())))
        key = (side, round(dpr, 3))
        if self._scaled_cache is not None and self._scaled_key == key:
            return self._scaled_cache

        src = QPixmap(self._image)
        src.setDevicePixelRatio(1.0)  # 源按物理像素计，勿让它自带 dpr 参与换算
        px = max(1, int(round(ellipse_rect.width() * dpr)))
        out = src.scaled(px, px, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        out.setDevicePixelRatio(dpr)
        self._scaled_cache = out
        self._scaled_key = key
        return out

    def event(self, event):
        """跨屏拖动 / 系统缩放变更 → DPR 变化，缩放缓存失效

        不监听会使窗口移到不同缩放比的显示器后继续使用旧 dpr 的位图（发糊或过大）。

        用数值而不用 QEvent.DevicePixelRatioChange：PyQt5 未暴露这两个枚举
        （访问即 AttributeError，event() 里抛异常会刷爆日志），Qt5 的数值如下。
        """
        et = int(event.type())
        if et in (_EV_DEVICE_PIXEL_RATIO_CHANGE, _EV_SCREEN_CHANGE_INTERNAL):
            self._scaled_cache = None
            self._scaled_key = None
        return super().event(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        rect = self.rect()
        size = min(rect.width(), rect.height())

        # 圆形裁剪区域（留 1px 内边距避免抗锯齿溢出）
        ellipse_rect = QRectF(1, 1, size - 2, size - 2)

        if self.has_image():
            # 真实头像：cover 缩放 + 圆形裁剪，同字母球一致的描边与失效警示
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            clip = QPainterPath()
            clip.addEllipse(ellipse_rect)
            painter.setClipPath(clip)
            dpr = painter.device().devicePixelRatioF() if painter.device() else 1.0
            scaled = self._scaled_for(ellipse_rect, painter.device() or self)
            # source rect 必须按物理像素给：pixmap 带 dpr 时 Qt 直读物理源矩形，
            # 传逻辑坐标（26×26）会被当成 26 个物理像素，只取到原图左上角一小块
            # 再放大铺满整圆 —— 即「只有左上角一点点」。
            pw = max(1, int(round(ellipse_rect.width() * (dpr or 1.0))))
            ph = max(1, int(round(ellipse_rect.height() * (dpr or 1.0))))
            sx = (scaled.width() - pw) / 2.0
            sy = (scaled.height() - ph) / 2.0
            painter.drawPixmap(
                QPointF(ellipse_rect.left(), ellipse_rect.top()),
                scaled,
                QRectF(sx, sy, pw, ph),
            )
            painter.setClipping(False)
            painter.setPen(QPen(QColor(0, 0, 0, 30), 1.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(ellipse_rect.adjusted(0.5, 0.5, -0.5, -0.5))
        else:
            # 字母渐变球（无真实头像时的回退）
            # 对角渐变填充（左上亮 → 右下深）：纯色圆在卡片上扁平扎眼，渐变给球面感
            c1, c2 = _avatar_palette(self._bg_color)
            grad = QLinearGradient(ellipse_rect.topLeft(), ellipse_rect.bottomRight())
            grad.setColorAt(0.0, c1)
            grad.setColorAt(1.0, c2)
            painter.setPen(Qt.NoPen)
            painter.setBrush(grad)
            painter.drawEllipse(ellipse_rect)

            # 顶部柔高光：上半圆内白→透明垂直渐变，clip 在圆内（球面受光的点睛笔）
            painter.save()
            circle = QPainterPath()
            circle.addEllipse(ellipse_rect)
            painter.setClipPath(circle)
            hl = QLinearGradient(0, ellipse_rect.top(), 0, ellipse_rect.center().y())
            hl.setColorAt(0.0, QColor(255, 255, 255, 72))
            hl.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setBrush(hl)
            painter.drawRect(ellipse_rect)
            painter.restore()

            # 1px 半透明深色内描边：浅色卡上让头像有清晰边界（无描边时亮色圆糊进底色）
            painter.setPen(QPen(QColor(0, 0, 0, 30), 1.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(ellipse_rect.adjusted(0.5, 0.5, -0.5, -0.5))

            # 居中白色文字（96% 不透明度）：按字形 ink rect 居中——AlignCenter 按字体
            # em 框对齐，大写字母会偏高偏心；boundingRect 给实际笔画范围，视觉正中
            painter.setPen(QColor(255, 255, 255, 245))
            painter.setFont(_avatar_font(size))
            painter.drawText(QPointF(*_avatar_text_offset(size, self._text)), self._text)

        # 绑定失效警示：红色圆环边框 + 右上角红点角标
        if self._invalid:
            ring_width = max(1.5, size * 0.08)
            painter.setPen(QPen(QColor("#f85149"), ring_width))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(ellipse_rect)
            dot_r = max(2.5, size * 0.22)
            painter.setPen(QPen(QColor("#ffffff"), 1.0))
            painter.setBrush(QColor("#f85149"))
            painter.drawEllipse(QRectF(size - 2 * dot_r - 1, 0, 2 * dot_r, 2 * dot_r))

    def mousePressEvent(self, event: QMouseEvent):
        self.clicked.emit()


class _ClickableElidedLabel(_ElidedLabel):
    clicked = pyqtSignal()

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


# ── 仓库可见性选择弹窗（参考 _ProjectExportChoiceDialog） ──


class _UpdateDownloadButton(TransparentToolButton):
    """左下角更新下载按钮：静止态只显示图标，下载中在图标外圈画圆环进度。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._progress = -1  # <0 未下载；0~100 为圆环进度

    def progress(self) -> int:
        return self._progress

    def set_progress(self, value: int) -> None:
        value = max(0, min(100, int(value)))
        if value == self._progress:
            return
        self._progress = value
        self.update()

    def reset_progress(self) -> None:
        if self._progress < 0:
            return
        self._progress = -1
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._progress < 0:
            return
        Colors.refresh()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        # 按钮 24px：圆环贴外缘 1.5px 内缩，图标 15px 居中不打架
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        track = QColor(Colors.TEXT_MUTED)
        track.setAlpha(70)
        painter.setPen(QPen(track, 2.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(rect)
        if self._progress > 0:
            pen = QPen(QColor(Colors.TEXT_ACCENT), 2.0, Qt.SolidLine, Qt.RoundCap)
            painter.setPen(pen)
            painter.drawArc(rect, 90 * 16, -int(360 * 16 * self._progress / 100))
        painter.end()


class PersonalAccountRow(QFrame):
    """Tab 模式底部的紧凑个人信息快捷栏。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("personalAccountRow")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        self.cfg = base_settings()
        self._invalid = False  # 绑定是否已失效（token 失效，需重新绑定）
        self._avatar_only = False  # 仅头像形态（侧边栏折叠态）
        self._update_checker = None
        self._has_update = False
        self._update_version = ""
        self._update_download_status = "idle"

        from ....dependencies import sync

        self._sync_svc = sync()
        self._setup_ui()
        self._connect_update_checker()
        self.cfg.personal_nickname.valueChanged.connect(self._refresh_ui)
        self.cfg.personal_cloud_connected.valueChanged.connect(self._refresh_ui)
        self._sync_svc.stateChanged.connect(self._refresh_ui)
        self._sync_svc.profileChanged.connect(self._refresh_ui)
        self._refresh_ui()
        # 把首次字母球绘制的字体冷加载挪到构造期（窗口显示前），不让首帧承担
        warmup_avatar_text()

    def _setup_ui(self):
        layout = QBoxLayout(QBoxLayout.LeftToRight, self)
        # 下边距 0：分隔线→头像 6px、头像→面板底 6px（#tabFrame 底 padding），上下对称；
        # 此前 bottom=6 会与 frame padding 叠成 12px，头像行沉底、上下间隔不均。
        # 左右对称 6：与 #tabFrame padding 同拍，此前左 8 右 4 显得左 pad 偏大
        layout.setContentsMargins(6, 6, 6, 0)
        layout.setSpacing(8)

        avatar_size = self._desired_avatar_size()
        self._avatar = _AvatarCircleWidget("?", self)
        self._avatar.set_size(avatar_size)
        layout.addWidget(self._avatar)

        # 单行布局：名字 + 齿轮设置按钮，状态文案移入 tooltip
        self._name_label = _ClickableElidedLabel("", self)
        layout.addWidget(self._name_label, 1)

        from ....utils.app_icon import AppIcon as _FIF

        # popup 关闭时刻（monotonic 秒）：防抖用，见 _toggle_popup
        self._popup_closed_at = 0.0

        def _make_icon_btn(icon, tooltip: str) -> "TransparentToolButton":
            btn = TransparentToolButton(self)
            btn.setIcon(icon)
            btn.setFixedSize(scale_font_size(24), scale_font_size(24))
            btn.setIconSize(QSize(scale_font_size(15), scale_font_size(15)))
            btn.setToolTip(tooltip)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFocusPolicy(Qt.NoFocus)
            return btn

        # 有更新时显示：展开在设置齿轮左侧，折叠在头像上方。
        self._update_btn = _UpdateDownloadButton(self)
        self._update_btn.setIcon(_FIF.DOWNLOAD)
        self._update_btn.setFixedSize(scale_font_size(24), scale_font_size(24))
        self._update_btn.setIconSize(QSize(scale_font_size(15), scale_font_size(15)))
        self._update_btn.setToolTip("下载更新")
        self._update_btn.setCursor(Qt.PointingHandCursor)
        self._update_btn.setFocusPolicy(Qt.NoFocus)
        self._update_btn.setVisible(False)
        self._update_btn.clicked.connect(self._on_update_btn_clicked)
        layout.addWidget(self._update_btn)

        # 设置按钮（齿轮图标，点击打开完整设置卡片）
        self._settings_btn = _make_icon_btn(_FIF.SETTING, "设置")
        self._settings_btn.clicked.connect(self._toggle_settings_card)
        ButtonWarmup(self._settings_btn, self._prepare_settings)
        layout.addWidget(self._settings_btn)

        # 整块区域点击触发 Personal 管理弹窗（头像/名称）
        # 图标按钮独立：外链打开仓库 / 齿轮打开完整设置卡片
        self.setCursor(Qt.PointingHandCursor)
        self._avatar.setCursor(Qt.PointingHandCursor)
        self._name_label.setCursor(Qt.PointingHandCursor)
        self._avatar.clicked.connect(self._toggle_popup)
        self._name_label.clicked.connect(self._toggle_popup)
        self._popup: "_PersonalMorePopup" | None = None

    def _refresh_ui(self, _value=None):
        account = self._sync_svc.profile if self.cfg.personal_cloud_connected.value else None
        name = str(self.cfg.personal_nickname.value or (account.login if account else "DriFox 用户"))
        self._avatar.set_image(self._sync_svc.avatar if account else None)
        self._invalid = self._sync_svc._state == "error"
        self._name_label.setTextFormat(Qt.PlainText)
        self._name_label.setText(name)
        self._avatar.set_avatar(name)
        self._avatar.set_invalid(self._invalid)
        self._avatar.setToolTip("云同步失败，点击管理" if self._invalid else "个人信息")
        self._name_label.setToolTip("个人信息与云同步")
        self._apply_style()
        if self._popup is not None and not sip.isdeleted(self._popup):
            self._popup._refresh_account_state()

    def _apply_style(self):
        self.setStyleSheet("""
            QFrame#personalAccountRow {
                background: transparent;
                border: none;
            }
        """)
        # 失效时名称显示红色警示；字重降为 500 避免与头像/图标争抢视觉
        name_color = "#f85149" if self._invalid else Colors.TEXT_PRIMARY
        self._name_label.setStyleSheet(
            f"color: {name_color}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(13)}; font-weight: 500;"
        )
        # 图标染灰（弱于前景色）；主题/字号变化经 refresh_style → _refresh_ui → 本方法重染
        from ....utils.app_icon import AppIcon as _FIF

        muted = QColor(Colors.TEXT_MUTED)
        self._update_btn.setIcon((_FIF.CLOSE if getattr(self, "_update_download_status", "idle") in ("downloading", "cancelling") else _FIF.DOWNLOAD).icon(color=muted))
        self._update_btn.setStyleSheet("""
            TransparentToolButton {
                background: transparent;
                border: none;
            }
        """)
        self._settings_btn.setIcon(_FIF.SETTING.icon(color=muted))
        self._settings_btn.setStyleSheet("""
            TransparentToolButton {
                background: transparent;
                border: none;
            }
        """)

    def set_show_only_avatar(self, avatar_only: bool):
        """收起侧边栏时保留头像与可用的下载入口，隐藏名称和设置。"""
        if self._avatar_only == avatar_only:
            return
        self._avatar_only = avatar_only
        self._settings_btn.setVisible(not avatar_only)
        self._name_label.setVisible(not avatar_only)
        layout = self.layout()
        # 复用按钮，折叠/展开时保留正在下载的进度。
        layout.removeWidget(self._update_btn)
        if avatar_only:
            layout.setDirection(QBoxLayout.TopToBottom)
            layout.insertWidget(0, self._update_btn, alignment=Qt.AlignHCenter)
            layout.setAlignment(self._avatar, Qt.AlignHCenter)
            self._fit_avatar_only()
        else:
            layout.setDirection(QBoxLayout.LeftToRight)
            layout.insertWidget(2, self._update_btn)
            layout.setAlignment(self._avatar, Qt.Alignment())
            layout.setContentsMargins(6, 6, 6, 0)
            self._avatar.set_size(self._desired_avatar_size())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 收起态宽度随折叠动画变化：逐帧按实际行宽收头像，避免最后一帧溢出
        if self._avatar_only:
            self._fit_avatar_only()

    def _fit_avatar_only(self):
        """仅头像形态：按行实际宽收头像，保证头像完整落在可视区内。

        不能按 rail 常量推算：mac 收起态主布局左右边距不对称（左 6 右 10，
        抵消 #tabFrame 左侧 QSS margin），行宽只有 rail - 16。沿用 rail - 4
        估出的 42px 头像会超出行的右边界，被父控件裁掉右边一角。
        """
        layout = self.layout()
        if layout is None:
            return
        width = self.width() if self.width() > 1 else self._rail_wide() - 4
        size = self._desired_avatar_size()
        pad = max(0, (width - size) // 2)
        margins = layout.contentsMargins()
        if (margins.left(), margins.right()) != (pad, pad):
            layout.setContentsMargins(pad, 6, pad, 0)
        if self._avatar.width() != size:
            self._avatar.set_size(size)
            # 头像变小后行高 hint 跟着变，通知父布局立即重排（否则残留旧行高，
            # 头像与底边之间多出一截空白）
            self.updateGeometry()

    @staticmethod
    def _rail_wide() -> int:
        """侧栏收起态内容宽（与 tab_manager_window._COLLAPSED_PANEL_WIDTH 同口径）"""
        from ...tab_manager_window import _COLLAPSED_PANEL_WIDTH

        return _COLLAPSED_PANEL_WIDTH

    def _desired_avatar_size(self) -> int:
        """头像尺寸：展开态跟随字号档放大；折叠窄条按行实际宽 clamp

        真实头像可读性高，展开基准从 26 提到 32（用户要求）。
        收起态留左右各 3px 呼吸区，上限 40。
        """
        base = scale_font_size(32)
        if not self._avatar_only:
            return base
        width = self.width() if self.width() > 1 else self._rail_wide() - 4
        return max(1, min(scale_font_size(40), width - 6))

    def refresh_style(self):
        """主题或字号变化后重建头像、尺寸和样式。"""
        if self._avatar_only:
            self._fit_avatar_only()
        else:
            self._avatar.set_size(self._desired_avatar_size())
        btn_size = scale_font_size(24)
        for btn in (self._update_btn, self._settings_btn):
            btn.setFixedSize(btn_size, btn_size)
            btn.setIconSize(QSize(scale_font_size(15), scale_font_size(15)))
        self._refresh_ui()

    # ── 更新入口（系统设置左侧的下载按钮）───────────────
    def _connect_update_checker(self):
        try:
            from ....update_checker import UpdateChecker

            checker = UpdateChecker.get_instance()
            checker.update_available_changed.connect(self._on_update_available_changed)
            checker.download_progress.connect(self._on_update_download_progress)
            checker.download_failed.connect(self._on_update_download_failed)
            checker.download_state_changed.connect(self._on_update_download_state)
            self._update_checker = checker
            self._on_update_available_changed(checker.get_available_update())
            self._on_update_download_state(checker.get_download_state())
            self.destroyed.connect(self._disconnect_update_checker)
        except Exception:
            logger.exception("[PersonalAccountRow] 订阅更新状态失败")

    def _disconnect_update_checker(self, *_args):
        checker = self._update_checker
        self._update_checker = None
        if checker is None:
            return
        for sig, slot in (
            (checker.update_available_changed, self._on_update_available_changed),
            (checker.download_progress, self._on_update_download_progress),
            (checker.download_failed, self._on_update_download_failed),
            (checker.download_state_changed, self._on_update_download_state),
        ):
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):
                pass

    def _update_version_text(self) -> str:
        v = self._update_version
        if not v:
            return ""
        return v if v.lower().startswith("v") else f"v{v}"

    def _on_update_available_changed(self, state):
        self._update_version = str((state or {}).get("version") or "")
        self._has_update = bool(self._update_version)
        self._sync_update_button()

    def _sync_update_button(self):
        from ....utils.app_icon import AppIcon as _FIF

        status = getattr(self, "_update_download_status", "idle")
        if status == "downloading":
            text = f"取消下载（{max(0, self._update_btn.progress())}%）"
        elif status == "cancelling":
            text = "正在取消下载…"
        elif status == "installing":
            text = "下载完成，正在安装…"
        else:
            text = f"下载更新 {self._update_version_text()}"
        icon = _FIF.CLOSE if status in ("downloading", "cancelling") else _FIF.DOWNLOAD
        self._update_btn.setIcon(icon.icon(color=QColor(Colors.TEXT_MUTED)))
        self._update_btn.setToolTip(text)
        self._update_btn.setAccessibleName(text)
        self._update_btn.setEnabled(status not in ("cancelling", "installing"))
        # 更新检查可能清除可用版本，但正在传输的任务仍须提供取消入口。
        self._update_btn.setVisible(self._has_update or status != "idle")

    def _on_update_download_state(self, state):
        self._update_download_status = state.get("status", "idle")
        if self._update_download_status == "idle":
            self._update_btn.reset_progress()
        else:
            self._update_btn.set_progress(state.get("progress", 0))
        self._sync_update_button()

    def _on_update_download_progress(self, value):
        self._update_btn.set_progress(value)
        if getattr(self, "_update_download_status", "idle") == "downloading":
            text = f"取消下载（{self._update_btn.progress()}%）"
            self._update_btn.setToolTip(text)
            self._update_btn.setAccessibleName(text)

    def _on_update_download_failed(self, _msg):
        self._update_btn.reset_progress()
        self._sync_update_button()

    def _on_update_btn_clicked(self):
        checker = self._update_checker
        if checker is None:
            return
        status = checker.get_download_state()["status"]
        if status == "downloading":
            checker.cancel_download()
        elif status == "idle":
            checker.download_available_update()

    def _toggle_popup(self):
        """点击整块区域切换浮动卡片显示状态

        绑定等待中仍允许打开：浮层主操作此时是「中止授权」，是退出等待的唯一入口。
        """
        # 防抖：Qt.Popup 被点击外部关闭的瞬间，⚙ 按钮的 click 才到达；
        # 此时 _popup 已被置 None，不拦住就会「关闭后立刻重开」（表现为点切换失效）
        if time.monotonic() - self._popup_closed_at < 0.3:
            return

        # 防御性检查：如果 C++ 对象已被删除，清理引用
        if self._popup is not None and sip.isdeleted(self._popup):
            self._popup = None

        if self._popup and self._popup.isVisible():
            self._popup.close()
            self._popup = None
            return

        # 确保旧 popup 已清理
        if self._popup:
            self._popup.deleteLater()
            self._popup = None

        popup = _PersonalMorePopup(self)
        popup.destroyed.connect(self._on_popup_closed)
        popup.adjustSize()
        popup_width = max(popup.sizeHint().width(), 220)
        popup_height = popup.sizeHint().height()

        # 定位：在当前行上方弹出，与窗口左边缘对齐，确保不超出窗口
        row_global = self.mapToGlobal(QPoint(0, 0))
        window = self.window()
        if window:
            win_rect = window.frameGeometry()
        else:
            win_rect = QApplication.primaryScreen().availableGeometry()

        # X：贴近窗口左边框（留 3px 呼吸），不超出窗口左右边界
        x = win_rect.left() + 3
        if x + popup_width > win_rect.right() - 4:
            x = win_rect.right() - 4 - popup_width
        if x < win_rect.left() + 2:
            x = win_rect.left() + 2

        # Y：贴着本行（设置栏）上方弹出，留 3px 呼吸。
        # 按「可见卡片」高度算，不能用 popup 外框高度：外框底部有
        # _content_margins[3] 的透明阴影留白，算进去会凭空多出一截间距
        # （字号 delta 越大留白越宽，弹窗看起来离分隔线越远）。
        visible_height = popup_height - popup.content_margins()[3]
        y = row_global.y() - visible_height - 3
        if y < win_rect.top() + 4:
            # 空间不够则向下弹出
            y = row_global.y() + self.height() + 3
            # 向下弹出也超出底部时，对齐窗口底部
            if y + popup_height > win_rect.bottom() - 4:
                y = win_rect.bottom() - 4 - popup_height
        if y < win_rect.top() + 4:
            y = win_rect.top() + 4

        popup.setFixedSize(popup_width, popup_height)
        popup.move(x, y)
        popup.show()
        self._popup = popup

    def _prepare_settings(self):
        from ..global_card_controller import get_global_card_controller

        controller = get_global_card_controller()
        if controller is not None and controller._tab_manager is self.window():
            controller.prepare_settings()

    def _toggle_settings_card(self):
        """打开完整设置卡片"""
        # 沿父链向上找 OpenAIChatToolWindow._toggle_settings_card
        parent = self.parent()
        while parent is not None:
            if hasattr(parent, "_toggle_settings_card"):
                parent._toggle_settings_card()
                return
            parent = parent.parent()
        # 兜底：通过 TabManagerWindow 获取当前窗口
        from ...tab_manager_window import TabManagerWindow

        tm = TabManagerWindow.get_instance()
        if tm:
            current = tm.get_current_window()
            if current and hasattr(current, "_toggle_settings_card"):
                current._toggle_settings_card()

    def _on_popup_closed(self):
        """浮动卡片关闭后的清理"""
        self._popup = None
        self._popup_closed_at = time.monotonic()


# ── 浮动卡片 ──────────────────────────────────────────────


def _menu_icon_pixmap(icon_src, size: int) -> QPixmap:
    """菜单行图标 → QPixmap：字符串走主题感知资源图标，AppIcon 枚举走动态主题图标"""
    if isinstance(icon_src, str):
        return get_icon(icon_src).pixmap(size, size)
    if hasattr(icon_src, "qicon"):
        return icon_src.qicon().pixmap(size, size)
    if hasattr(icon_src, "icon"):
        return icon_src.icon().pixmap(size, size)
    return QPixmap()


class _MenuRow(QPushButton):
    """WorkBuddy 风格菜单行：图标 + 文字 + 右侧插槽（开关/箭头），hover 圆角高亮

    借 QPushButton 的 :hover/:pressed 伪类实现高亮；文字/图标子控件
    设鼠标穿透保证整行 hover 生效。右侧交互控件（SwitchButton）自身
    消费鼠标事件，点击开关时行高亮暂时消失属预期行为。
    """

    def __init__(self, icon_src, text: str, right: QWidget | None = None, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(scale_font_size(34))
        self._icon_src = icon_src
        row_layout = QHBoxLayout(self)
        row_layout.setContentsMargins(scale_font_size(12), 0, scale_font_size(12), 0)
        row_layout.setSpacing(scale_font_size(10))

        self._icon_lbl = QLabel(self)
        self._icon_lbl.setPixmap(_menu_icon_pixmap(icon_src, scale_font_size(16)))
        self._icon_lbl.setFixedSize(scale_font_size(16), scale_font_size(16))
        self._icon_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        row_layout.addWidget(self._icon_lbl)

        self._text_lbl = QLabel(text, self)
        self._text_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        row_layout.addWidget(self._text_lbl)
        row_layout.addStretch(1)

        if right is not None:
            row_layout.addWidget(right)

        self.refresh_style()

    def refresh_style(self) -> None:
        """主题切换后重刷（图标是主题着色位图、文字与 hover 底色是构造期快照）"""
        Colors.refresh()
        self._text_lbl.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; {get_font_family_css()} {font_size_css(12)};"
        )
        self._icon_lbl.setPixmap(_menu_icon_pixmap(self._icon_src, scale_font_size(16)))
        self.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: none;
                border-radius: 8px;
                text-align: left;
                padding: 0;
            }}
            QPushButton:hover {{ background: {Colors.HOVER_BG}; }}
            QPushButton:pressed {{ background: {Colors.SELECTED_BG}; }}
        """)


# ── 主题切换刷新：走 UIEventBus 的 EV_THEME_CHANGED，不用 qconfig.themeChanged ──
# qconfig.themeChanged 只在 Theme 枚举真变化时发射：深色主题之间
# 互切（true-black → midnight）时 setTheme 命中幂等短路，信号不发 → 弹窗停在旧配色
# （真机反馈"主题刷新了，弹窗没刷，关掉重开才对"）。
# UIEventBus 强引用回调，所以只订阅模块级函数 + WeakSet 登记实例，避免弹窗泄漏。
_POPUPS: "weakref.WeakSet" = weakref.WeakSet()
_popup_theme_subscribed = False


def _on_popup_theme_changed(payload=None):
    for popup in list(_POPUPS):
        try:
            popup.refresh_style()
        except Exception:  # noqa: BLE001
            pass


def _ensure_popup_theme_subscription():
    global _popup_theme_subscribed
    if _popup_theme_subscribed:
        return
    try:
        from ....dependencies import base_events, event_bus

        event_bus().subscribe(base_events.EV_THEME_CHANGED, _on_popup_theme_changed)
        _popup_theme_subscribed = True
    except Exception:  # noqa: BLE001
        pass


class _PersonalMorePopup(QWidget):
    """Personal 更多操作浮动卡片 — WorkBuddy 风格悬浮菜单

    点击 PersonalAccountRow 的 ⚙ 按钮后弹出，分区结构：
    ① 账号区（头像 + 名称/仓库，点击跳仓库）+ 绑定/解绑
    ② 快捷设置：外观模式（自动 / 深 / 浅，三态分段控件）/ 窗口置顶
    ③ 快捷导航：外观 / 插件设置（直跳设置卡对应页）
    ③ 快捷导航：外观 / 插件设置（直跳设置卡对应页）
    ④ 帮助与反馈（新建会话发起 issue 提交引导）/ 检查更新
    ⑤ 设置（底部）
    """

    def __init__(self, account_row: "PersonalAccountRow", parent=None):
        # NoDropShadowWindowHint：禁掉 Windows 对 popup 的系统直角投影（会在透明边距外露出套层直角框）
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self._account_row = account_row
        self._cfg = account_row.cfg
        self._build_ui()

    def _build_ui(self):
        Colors.refresh()

        # ── 主容器：圆角卡片背景（阴影由 paintEvent 自绘；DropShadowEffect
        # 在 Qt.Popup + WA_TranslucentBackground 上会带出直角不透明底框，不可用）──
        self._container = QWidget(self)
        self._container.setObjectName("personalPopupContainer")
        self._container.setStyleSheet(f"""
            #personalPopupContainer {{
                background: {Colors.CONTENT_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 12px;
            }}
        """)

        layout = QVBoxLayout(self._container)
        layout.setContentsMargins(scale_font_size(6), scale_font_size(6), scale_font_size(6), scale_font_size(6))
        layout.setSpacing(0)

        # ── 账号信息区域（可点击跳转仓库） ──
        self._info_widget = QWidget(self._container)
        self._info_widget.setCursor(Qt.PointingHandCursor)
        info_layout = QHBoxLayout(self._info_widget)
        info_layout.setContentsMargins(scale_font_size(10), scale_font_size(8), scale_font_size(10), scale_font_size(8))
        info_layout.setSpacing(10)

        self._popup_avatar = _AvatarCircleWidget("?", self._info_widget)
        self._popup_avatar.set_size(scale_font_size(44))
        # 鼠标事件穿透，由 _info_widget 统一处理点击
        self._popup_avatar.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        info_layout.addWidget(self._popup_avatar)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        self._popup_name = QLabel("", self._info_widget)
        self._popup_name.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(13)}; font-weight: 600;"
        )
        self._popup_name.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._popup_repo = QLabel("", self._info_widget)
        self._popup_repo.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(10)};"
        )
        self._popup_repo.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        text_col.addWidget(self._popup_name)
        text_col.addWidget(self._popup_repo)
        info_layout.addLayout(text_col, 1)
        # 整行点击打开仓库
        self._info_widget.mousePressEvent = lambda ev: self._on_info_clicked(ev)
        layout.addWidget(self._info_widget)

        # ── 绑定/解绑按钮 ──
        self._popup_action_btn = QPushButton("", self._container)
        self._popup_action_btn.setCursor(Qt.PointingHandCursor)
        self._popup_action_btn.setFixedHeight(scale_font_size(28))
        self._popup_action_btn.clicked.connect(self._on_action_clicked)
        layout.addWidget(self._popup_action_btn, 0, Qt.AlignCenter)

        layout.addSpacing(scale_font_size(6))

        # ── 分隔线 ──
        layout.addWidget(self._make_separator())

        # ── 快捷设置：外观模式（三态，与设置页同一控件）/ 窗口置顶 ──
        self._mode_selector = ThemeModeSelector(self._container, compact=True)
        self._mode_selector.set_mode(theme_mode.current_mode(), emit=False, animate=False)
        self._mode_selector.modeChanged.connect(self._on_theme_mode_changed)
        self._appearance_mode_row = _MenuRow(
            AppIcon.BRIGHTNESS, "外观模式", right=self._mode_selector, parent=self._container
        )
        layout.addWidget(self._appearance_mode_row)

        topmost_switch = SwitchButton(self._container)
        topmost_switch.setOnText("")
        topmost_switch.setOffText("")
        topmost_switch.label.setVisible(False)
        topmost_switch.setChecked(bool(self._cfg.window_always_on_top.value))
        topmost_switch.checkedChanged.connect(self._on_topmost_toggled)
        self._topmost_row = _MenuRow(AppIcon.PIN, "窗口置顶", right=topmost_switch, parent=self._container)
        layout.addWidget(self._topmost_row)
        # 保持 Python 引用，防止 SwitchButton 被提前 GC 回收
        self._switch_refs = [self._mode_selector, topmost_switch]

        layout.addWidget(self._make_separator())

        # ── 快捷导航：直跳设置卡对应页 ──
        self._appearance_row = _MenuRow(
            "主题风格", "外观", right=self._make_chevron(), parent=self._container
        )
        self._appearance_row.clicked.connect(lambda: self._open_settings_tab("appearance"))
        layout.addWidget(self._appearance_row)

        self._plugins_row = _MenuRow(
            AppIcon.APPLICATION, "插件设置", right=self._make_chevron(), parent=self._container
        )
        self._plugins_row.clicked.connect(lambda: self._open_settings_tab("plugins"))
        layout.addWidget(self._plugins_row)

        # ── 帮助与反馈 ──
        self._feedback_row = _MenuRow(
            AppIcon.FEEDBACK, "帮助与反馈", right=self._make_chevron(), parent=self._container
        )
        self._feedback_row.clicked.connect(self._on_help_feedback)
        layout.addWidget(self._feedback_row)

        # ── 检查更新（右侧显示当前版本号，与托盘菜单同款）──
        self._version_lbl = QLabel(str(self._cfg.current_version or ""), self._container)
        self._version_lbl.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(11)};"
        )
        self._version_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._update_row = _MenuRow(AppIcon.UPDATE, "检查更新", right=self._version_lbl, parent=self._container)
        self._update_row.clicked.connect(self._on_check_update)
        layout.addWidget(self._update_row)

        layout.addWidget(self._make_separator())

        # ── 设置（最底部） ──
        self._open_settings_btn = _MenuRow(
            "配置管理", "设置", right=self._make_chevron(), parent=self._container
        )
        self._open_settings_btn.clicked.connect(self._on_open_settings)
        layout.addWidget(self._open_settings_btn)

        # 容器宽度：252 为视觉基准；「检查更新」行右侧是完整版本号，必须给足宽度，
        # 否则尾部被裁（显示成 v0.8.0-b…）。QPushButton.sizeHint 只看自身样式、
        # 不含内部布局，所以取行布局的 sizeHint。
        layout.activate()
        margins = layout.contentsMargins()
        version_width = self._update_row.layout().sizeHint().width()
        self._container.setFixedWidth(
            max(scale_font_size(252), version_width + margins.left() + margins.right())
        )

        # 阴影透明边距：投影画在容器外（popup 自身为透明层）；收紧边距让卡片贴近窗口边角
        main_layout = QVBoxLayout(self)
        pad = scale_font_size(5)
        pad_bottom = scale_font_size(7)
        main_layout.setContentsMargins(pad, pad, pad, pad_bottom)
        main_layout.addWidget(self._container)
        # 可见卡片（container）相对 popup 外框的透明边距 (左, 上, 右, 下)：
        # 定位与阴影绘制共用同一来源，避免「按外框高度定位」把底部阴影留白算进视觉高度
        self._content_margins = (pad, pad, pad, pad_bottom)

        # 刷新账号状态
        self._refresh_account_state()

        # 主题切换 → 整卡重刷（弹窗是独立顶层窗口，不在设置刷新链的遍历范围）
        try:
            _POPUPS.add(self)
            _ensure_popup_theme_subscription()
        except Exception:  # noqa: BLE001
            pass

    def _on_theme_changed(self, *_args) -> None:
        self.refresh_style()

    def refresh_style(self) -> None:
        """主题切换后重刷整卡

        弹窗内的颜色全部写在构造期（容器背景、标签、行 hover 底色、图标位图），
        QLabel 与自绘控件不会自动跟随 setTheme，必须显式重写。
        解绑按钮的配色按绑定状态生成，交给 _refresh_account_state 覆盖。
        """
        Colors.refresh()
        self._container.setStyleSheet(f"""
            #personalPopupContainer {{
                background: {Colors.CONTENT_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 12px;
            }}
        """)
        self._popup_name.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(13)}; font-weight: 600;"
        )
        self._popup_repo.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(10)};"
        )
        if getattr(self, "_version_lbl", None) is not None:
            self._version_lbl.setStyleSheet(
                f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(11)};"
            )
        for sep in self.findChildren(QFrame):
            if sep.objectName() == "personalMenuSeparator":
                sep.setStyleSheet(f"background: {Colors.DIVIDER_COLOR}; border: none;")
        for chevron in self.findChildren(QLabel):
            if chevron.objectName() == "personalMenuChevron":
                chevron.setStyleSheet(
                    f"color: {Colors.TEXT_MUTED}; background: transparent; "
                    f"{get_font_family_css()} {font_size_css(14)};"
                )
        for row in self.findChildren(_MenuRow):
            row.refresh_style()
        if getattr(self, "_mode_selector", None) is not None:
            self._mode_selector.refresh_style()
        self._refresh_account_state()
        self.update()

    def _make_separator(self) -> QWidget:
        """带左右留白的分隔线（全宽直顶圆角边不够精致）"""
        wrap = QWidget(self._container)
        wrap.setStyleSheet("background: transparent;")
        wrap_layout = QVBoxLayout(wrap)
        wrap_layout.setContentsMargins(scale_font_size(10), 0, scale_font_size(10), 0)
        sep = QFrame(wrap)
        sep.setFrameShape(QFrame.HLine)
        sep.setFixedHeight(1)
        sep.setObjectName("personalMenuSeparator")
        sep.setStyleSheet(f"background: {Colors.DIVIDER_COLOR}; border: none;")
        wrap_layout.addWidget(sep)
        return wrap

    def _make_chevron(self) -> QLabel:
        """导航行右侧箭头"""
        lbl = QLabel("›", self._container)
        lbl.setObjectName("personalMenuChevron")
        lbl.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; {get_font_family_css()} {font_size_css(14)};"
        )
        lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        return lbl

    def _refresh_account_state(self):
        from ....dependencies import sync

        service = sync()
        account = service.profile if self._cfg.personal_cloud_connected.value else None
        name = str(self._cfg.personal_nickname.value or (account.login if account else "DriFox 用户"))
        self._popup_avatar.set_image(service.avatar if account else None)
        self._popup_avatar.set_avatar(name)
        self._popup_name.setTextFormat(Qt.PlainText)
        self._popup_name.setText(name)
        self._popup_repo.setText(f"{account.provider} · {account.login}" if account else "云同步未连接")
        self._popup_action_btn.setText("个人信息与云同步")
        self._popup_action_btn.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: {Colors.HOVER_BG}; padding: 4px 16px; border-radius: 6px; "
            f"{get_font_family_css()} {font_size_css(12)};"
        )

    def _on_info_clicked(self, event):
        if event.button() == Qt.LeftButton:
            self._open_settings_tab("personal")

    def _on_action_clicked(self):
        self._open_settings_tab("personal")

    def _on_open_settings(self):
        """打开设置卡片（默认页）"""
        self.close()
        if self._account_row:
            self._account_row._toggle_settings_card()

    def _open_settings_tab(self, tab_id: str):
        """直跳设置卡并切换到指定导航页（appearance/plugins 等）"""
        self.close()
        from ..global_card_controller import get_global_card_controller

        cc = get_global_card_controller()
        if cc is not None:
            cc.open_settings(tab_id)
            return
        # 兜底：控制器不可用时走原 toggle 链（无指定页）
        if self._account_row:
            self._account_row._toggle_settings_card()

    def _on_help_feedback(self):
        """帮助与反馈：新建会话并自动发起 issue 提交引导（issue-reporter 技能）"""
        self.close()
        from ...tab_manager_window import TabManagerWindow

        tm = TabManagerWindow.get_instance()
        if tm is None:
            return
        source = tm.get_current_window()
        if source is None and self._account_row is not None:
            source = self._account_row.window()
        if source is None:
            return
        new_win = tm.spawn_tab(source, new_session=True)
        if new_win is None:
            return
        # 等新 tab 就绪再预填输入框（不自动发送，用户改完自己发）；经类名调用避免捕获已销毁的 self
        QTimer.singleShot(300, lambda w=new_win: _PersonalMorePopup._send_feedback_prompt(w))

    def _on_check_update(self):
        """检查更新：手动触发，结果 InfoBar 落地在 TabManagerWindow（与托盘同款）"""
        self.close()
        from ...tab_manager_window import TabManagerWindow

        tm = TabManagerWindow.get_instance()
        if tm is None:
            return
        try:
            from ....update_checker import UpdateChecker

            UpdateChecker.get_instance(tm).check_update()
        except Exception as e:
            logger.warning(f"[personal-popup] 检查更新失败: {e}")

    @staticmethod
    def _send_feedback_prompt(win):
        """把 issue 提交引导 prompt 预填到新窗口输入框，由用户修改后自行发送"""
        try:
            if getattr(win, "_is_destroyed", False):
                return
            prompt = (
                "我想给 DriFox 提交一个 issue（反馈 bug / 建议）。"
                "请使用 issue-reporter 技能：先自动收集环境信息（版本、系统、最近错误日志），"
                "再引导我补充问题描述，与我确认后提交到 GitHub 仓库，并把 issue 链接贴给我。"
            )
            win.input_area.setPlainText(prompt)
            win.input_area.setFocus()
        except Exception:
            pass

    # ── 快捷开关回调 ──

    def _on_theme_mode_changed(self, mode: str):
        """外观模式三态切换（自动 / 深 / 浅）

        与设置页共用 theme_mode.set_mode：写配置 + 主题深浅对齐 + 窗口广播，
        设置卡未构建时也能即时生效。
        """
        theme_mode.set_mode(mode)

    def _on_topmost_toggled(self, checked: bool):
        """与系统设置共用配置，由主窗口监听并应用。"""
        self._cfg.set(self._cfg.window_always_on_top, checked, save=True)

    # ── 自绘柔和阴影（画在卡片下层的透明边距内）──

    def content_margins(self) -> tuple[int, int, int, int]:
        """可见卡片（container）相对 popup 外框的透明边距 (左, 上, 右, 下)"""
        return self._content_margins

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        Colors.refresh()
        left, top, right, bottom = self._content_margins
        radius = scale_font_size(12)
        # 阴影矩形与 container 几何严格重合（边距取自主布局），外环 grow 后在透明边距内露出。
        # 此前底部写成 margin + scale_font_size(2)：字号 delta 被算两次
        # （底线距底 = 7 + 2*delta > container 的 7 + delta），card 反被 container 整块遮住，
        # 阴影实际不可见。
        card = self.rect().adjusted(left, top, -right, -bottom)
        painter.setPen(Qt.NoPen)
        for grow, alpha in ((4, 8), (3, 12), (2, 16), (1, 22)):
            painter.setBrush(QColor(0, 0, 0, alpha))
            painter.drawRoundedRect(card.adjusted(-grow, -grow, grow, grow), radius + grow, radius + grow)

    def closeEvent(self, event):
        if self._account_row:
            self._account_row._on_popup_closed()
        super().closeEvent(event)
