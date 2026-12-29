# -*- coding: utf-8 -*-
"""运行状态圆点的 Qt 覆盖层：预渲染帧 + 低频播放。

背景：历史页由 Servo WebView 渲染，Servo 无合成器——CSS 动画每帧都会触发
整幅重绘 + 整幅回读（实测 65 帧/秒、Qt 父链 Paint 1000+/秒）。这里把「运行中
旋转环 / 等待回答点」从 Web 挪到 WebView 外的透明 QWidget：位图预渲染成
帧缓存，只需 drawPixmap。

⚠️ 帧率必须保持低（当前 8fps，每拍跳 3 帧）：覆盖层是透明子控件，每次
update 都会让整窗父链重绘一遍；实测 30fps 会产生 1100~2200 Paint 事件/秒，
主线程被打满，历史列表刷新/归档回喋明显卡顿。应用退到后台时暂停。
"""

from __future__ import annotations

import math

from PyQt5.QtCore import QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QPainter, QPen, QPixmap, QRegion
from PyQt5.QtWidgets import QApplication, QWidget

_DOT = 14.0  # 与 view.css `.run-state` 的 14×14 对齐（CSS px = Qt 逻辑 px）
_FRAME_COUNT = 48  # 1.6s 一周期 @ 30fps 原始序列
_ANIM_INTERVAL_MS = 125  # 8fps：兼顾可见转动与整窗重绘开销
_ANIM_STEP = 3  # 每拍推进 3 帧（48/3 * 125ms = 2s 一周期）
# 固定橙：不跟主题 accent_warm（lumia 是红橙 #c2410c、true-black 是灰），
# 与报错红点（--danger）拉开系；与 tab_panel 的 question 状态环同色。
_WAITING_COLOR = QColor(245, 158, 11)
_RUNNING_FALLBACK_ACCENT = "#3b82f6"
_RUNNING_FALLBACK_TRACK = "#bcc7d6"

# (kind, dpr, 颜色签名) → 帧列表（QLazily 预渲染，跨实例共享）
_FRAME_CACHE: dict[tuple, list] = {}

def _motion_enabled() -> bool:
    """与 Qt 侧动画同一开关：系统「减少动态效果」时不播放只留静态帧。"""
    try:
        from drifox_zero.sdk import Animations

        return bool(Animations.motion_enabled())
    except Exception:  # noqa: BLE001 - 取不到设置时按允许动画处理
        return True

def _color(value, fallback: str) -> QColor:
    """主题色字符串 → QColor；兼容 '#rrggbb' 与 'rgba(r, g, b, a)' 两种写法。"""
    if isinstance(value, QColor) and value.isValid():
        return QColor(value)
    text = str(value or "").strip()
    if text:
        color = QColor(text)
        if color.isValid():
            return color
        if text.startswith(("rgb(", "rgba(")) and text.endswith(")"):
            parts = [part.strip() for part in text[text.index("(") + 1 : -1].split(",")]
            try:
                red, green, blue = (int(round(float(parts[i]))) for i in range(3))
                alpha = float(parts[3]) if len(parts) > 3 else 1.0
                return QColor(red, green, blue, int(round(max(0.0, min(1.0, alpha)) * 255)))
            except (ValueError, IndexError):
                pass
    return QColor(fallback)

def _ring_colors() -> tuple[QColor, QColor]:
    """running 环的 (亮弧色, 底环色)：与 CSS 的 (--accent, --border) 同源，随主题变化。"""
    accent, track = _RUNNING_FALLBACK_ACCENT, _RUNNING_FALLBACK_TRACK
    try:
        from drifox_zero.sdk import theme_manager

        colors = theme_manager.get_current_colors() or {}
        accent = colors.get("accent") or accent
        track = colors.get("border") or track
    except Exception:  # noqa: BLE001 - 主题未就绪时用兜底色
        pass
    return _color(accent, _RUNNING_FALLBACK_ACCENT), _color(track, _RUNNING_FALLBACK_TRACK)

def _frame_signature(kind: str) -> tuple[tuple, tuple[QColor, ...]]:
    """帧缓存签名：主题色变化 → 换 key 重建；waiting 固定色无需签名。"""
    if kind == "running":
        accent, track = _ring_colors()
        return (accent.rgb(), track.rgb()), (accent, track)
    return (), ()

def _draw_waiting_frame(painter: QPainter, t: float) -> None:
    """等待回答的呼吸点：亮度 1→.25→1 + 直径 1→.78→1（与旧 CSS pulse 同节奏，平滑正弦）"""
    wave = 0.5 - 0.5 * math.cos(2.0 * math.pi * t)  # 0 → 1 → 0
    color = QColor(_WAITING_COLOR)
    color.setAlpha(int(round(255.0 * (1.0 - 0.75 * wave))))
    scale = 1.0 - 0.22 * wave
    painter.save()
    painter.translate(_DOT / 2.0, _DOT / 2.0)
    painter.scale(scale, scale)
    painter.translate(-_DOT / 2.0, -_DOT / 2.0)
    painter.setPen(Qt.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(QRectF(0.0, 0.0, _DOT, _DOT))
    painter.restore()

def _draw_running_frame(painter: QPainter, t: float, accent: QColor, track: QColor) -> None:
    """运行中旋转环：底环 + 绕圈 90° 亮弧（与旧 CSS border-top 旋转同观感）"""
    box = QRectF(1.0, 1.0, _DOT - 2.0, _DOT - 2.0)
    track_pen = QPen(track, 2.0)
    track_pen.setCapStyle(Qt.FlatCap)
    painter.setPen(track_pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawEllipse(box)
    head_pen = QPen(accent, 2.0)
    head_pen.setCapStyle(Qt.FlatCap)
    painter.setPen(head_pen)
    # Qt 角度逆时针为正：起点随时间递减 = 顺时针旋转
    painter.drawArc(box, int(round((90.0 - 360.0 * t) * 16)), 90 * 16)

def _frames(kind: str, dpr: float) -> list:
    """按 (kind, dpr, 主题色签名) 缓存整套预渲染帧（首次取时一次画完）。"""
    signature, colors = _frame_signature(kind)
    key = (kind, round(dpr, 3), signature)
    cached = _FRAME_CACHE.get(key)
    if cached is not None:
        return cached
    side = max(1, int(round(_DOT * dpr)))
    frames = []
    for index in range(_FRAME_COUNT):
        t = index / _FRAME_COUNT
        pixmap = QPixmap(side, side)
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if kind == "running":
            _draw_running_frame(painter, t, colors[0], colors[1])
        else:
            _draw_waiting_frame(painter, t)
        painter.end()
        frames.append(pixmap)
    if len(_FRAME_CACHE) >= 32:
        _FRAME_CACHE.clear()
    _FRAME_CACHE[key] = frames
    return frames

class RunStateOverlay(QWidget):
    """覆盖在历史页 WebView 上的透明层：只画运行状态圆点的动画帧。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.NoFocus)
        self._placements: list[tuple[str, QRectF, float | None]] = []
        self._viewport: QRectF | None = None
        self._clip_right: float | None = None
        self._items: list[tuple[str, QRectF]] = []
        self._clip: QRectF | None = None
        self._dot_region = QRegion()
        self._phase = 0
        self._timer = QTimer(self)
        self._timer.setInterval(_ANIM_INTERVAL_MS)
        self._timer.timeout.connect(self._advance)

    # ── 输入（JS 上报）──────────────────────────────────
    def _sync_timer(self, *, repaint: bool = False) -> None:
        if not self.isVisible() or self._dot_region.isEmpty():
            self._timer.stop()
            return
        if _motion_enabled():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            # 减弱动效时回到完整静态帧，避免等待点停在最暗的相位。
            if self._phase:
                self._phase = 0
                repaint = True
        if repaint:
            self.update(self._dot_region)

    def set_items(self, items, clip=None) -> None:
        """右栏传 right，成员行和旧页面传 x；裁剪框同样支持跟随右边缘。"""
        self._placements = self._parse_items(items)
        self._viewport, self._clip_right = self._parse_clip(clip)
        self._layout_items()
        self._sync_timer()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 回调
        super().resizeEvent(event)
        if self._placements and event.size().width() != event.oldSize().width():
            was_empty = self._dot_region.isEmpty()
            self._layout_items()
            if was_empty != self._dot_region.isEmpty():
                self._sync_timer()

    def _layout_items(self) -> None:
        # 从当前宽度重新求坐标，晚到的旧视口上报也不会把圆环拉回旧位置。
        width = self.width()
        parsed = []
        for kind, rect, right in self._placements:
            if right is not None:
                rect = QRectF(rect)
                rect.moveRight(width - right)
            parsed.append((kind, rect))
        next_clip = self._viewport
        if next_clip is not None and self._clip_right is not None:
            next_clip = QRectF(next_clip)
            next_clip.setRight(max(next_clip.left(), width - self._clip_right))
        if parsed == self._items and next_clip == self._clip:
            return
        # 几何变更才合并各点的裁剪区。动画每拍只交给 Qt 一份区域，点之间的空白不重绘。
        region = QRegion()
        for _kind, rect in parsed:
            region = region.united(self._dirty_rect(rect))
        if next_clip is not None:
            region &= QRegion(next_clip.toAlignedRect())
        dirty = self._dot_region | region
        self._dot_region = region
        self._items = parsed
        self._clip = next_clip
        if not dirty.isEmpty():
            self.update(dirty)

    def clear(self) -> None:
        self.set_items([])
        self._phase = 0

    def pause(self) -> None:
        """宿主页隐藏：停播放但保留圆点坐标（重新显示后由 JS 强制重新同步）。"""
        self._timer.stop()

    def resume(self) -> None:
        """宿主页重新可见：按保留坐标恢复播放。"""
        self._sync_timer()

    def refresh_theme(self) -> None:
        """主题/字号变更后重画当前点（帧缓存按颜色签名自动取新主题的帧）。"""
        self._sync_timer(repaint=True)

    @staticmethod
    def _parse_items(items) -> list[tuple[str, QRectF, float | None]]:
        out: list[tuple[str, QRectF, float | None]] = []
        if not isinstance(items, (list, tuple)):
            return out
        for item in items:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "")
            if kind not in ("running", "waiting"):
                continue
            try:
                right = float(item["right"]) if "right" in item else None
                x = float(item.get("x")) if right is None else 0.0
                y = float(item.get("y"))
                w, h = float(item.get("w")), float(item.get("h"))
            except (TypeError, ValueError):
                continue
            if w <= 0.0 or h <= 0.0:
                continue
            out.append((kind, QRectF(x, y, w, h), right))
        return out

    @staticmethod
    def _parse_clip(clip) -> tuple[QRectF | None, float | None]:
        if not isinstance(clip, dict):
            return None, None
        try:
            x, y = float(clip.get("x")), float(clip.get("y"))
            right = float(clip["right"]) if "right" in clip else None
            w = float(clip.get("w")) if right is None else 0.0
            h = float(clip.get("h"))
        except (TypeError, ValueError):
            return None, None
        if (right is None and w <= 0.0) or h <= 0.0:
            return None, None
        return QRectF(x, y, w, h), right

    @staticmethod
    def _dirty_rect(rect: QRectF):
        # 抗锯齿边缘可能越出圆点 1px，扩一点再重绘
        return rect.toAlignedRect().adjusted(-2, -2, 2, 2)

    # ── 播放 ───────────────────────────────────────────
    def _advance(self) -> None:
        # 应用退到后台不重绘（定时器空转极轻）；回到前台后自然接上
        try:
            if QApplication.applicationState() != Qt.ApplicationActive:
                return
        except Exception:
            pass
        self._phase = (self._phase + _ANIM_STEP) % _FRAME_COUNT
        if not self._dot_region.isEmpty():
            self.update(self._dot_region)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 回调
        if not self._items:
            return
        clip = event.rect()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if self._clip is not None:
            painter.setClipRect(self._clip)
        frames_by_kind: dict[str, list] = {}
        dpr = self.devicePixelRatioF()
        phase = self._phase % _FRAME_COUNT
        for kind, rect in self._items:
            if not self._dirty_rect(rect).intersects(clip):
                continue
            frames = frames_by_kind.get(kind)
            if frames is None:
                frames = _frames(kind, dpr)
                frames_by_kind[kind] = frames
            frame = frames[phase]
            if rect.width() == _DOT and rect.height() == _DOT:
                painter.drawPixmap(rect.topLeft(), frame)
            else:
                # 项目计数小环复用同一相位，按实际占位缩放，不能盖住相邻数字。
                painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
                painter.drawPixmap(rect, frame, QRectF(frame.rect()))
        painter.end()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 回调
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 回调
        self._timer.stop()
        super().hideEvent(event)
