# -*- coding: utf-8 -*-
"""历史会话首屏一次揭示（history-first-paint）。

背景：从历史列表打开会话时，卡片先以起步高度（40px）进布局，WebEngine 再
异步上报真实高度；视口贴底跟随每一次落高，用户看到的就是「整屏骨架 + 一路
抖动着撑开」。本模块把这段中间态整体遮住：等**首屏内**卡片正文落地、首屏
几何连续两拍不变、且视口贴底后，一次揭示。屏外卡片继续后台补齐，不阻塞。

就绪还有一条「整屏高度静止」条件（``LAYOUT_QUIET_GRACE_MS`` 限时）：屏内已
就绪、但屏外卡片刚落高时揭示，落高会把可见内容顶走（实测 224px 台阶）。
加载的初始窗口是有限的一小段，等它静止通常只多两三百毫秒；超出宽限则按
「屏外不阻塞」如期揭示。

职责边界：
- 只做状态机（遮罩 / 轮询 / 超时 / 取消 / 主题重刷），不认识 MessageCard，
  也不碰渲染链。宿主（main_widget）用三个回调提供输入输出。
- 就绪判定**不读** ``_lazy_rendered`` 当「正文已就绪」（它只代表 viewer 已建，
  正文未必落地、高度未必提交）。该标志只用作**反面**信号：未置位 = 屏内卡
  还没派发 viewer，此时禁止走「长时间静止」兜底（见 ``_QUIET_TICKS``）。

宿主回调：
- ``cover_parent() -> QWidget | None``：遮罩的父控件（通常是滚动区 viewport）
- ``state_provider() -> dict | None``：就绪判定输入，键见 ``_read_state``
- ``on_reveal(stick_bottom: bool) -> None``：揭示动作（宿主负责贴底）

环境变量 ``DRIFOX_HISTORY_FIRST_PAINT=0/false/no`` 关闭本特性（import 期固化）。
"""

from __future__ import annotations

import os
import time
from typing import Any, Callable, Dict, Optional

from PyQt5.QtCore import QEvent, QObject, Qt, QTimer, QVariantAnimation
from PyQt5.QtGui import QPainter, QPixmap
from PyQt5.QtWidgets import QLabel, QWidget

from ..utils.design_tokens import Colors, opaque_surface_color, qcolor_from_token, scale_font_size
from ..utils.motion import Animations, retarget
from .waiting_dots import DOTS_WIDTH, PERIOD_MS, paint_waiting_dots

# 轮询节奏：25ms 对齐 40Hz 感知帧，一次采样成本 ~O(屏内卡片数)
POLL_INTERVAL_MS = 25
# 慢加载才出提示文字：快加载（一个静默保持周期内就绪，约 250ms）不该闪一行字
HINT_TEXT_DELAY_MS = 320
# 旧文字尽早退出，避免新旧段落叠在一起。慢加载提示独立计时。
FRAME_FADE_MS = 240
_MAX_FRAME_PIXELS = 8 * 1024 * 1024
# 硬超时：慢卡 / 渲染失败不得永久遮挡聊天区
MAX_WAIT_MS = 1500
# 整屏高度需要连续静止这么久才揭示：屏外卡片落高会把可见内容顶走，
# 揭示前必须确认初始加载窗口真的停下来了（实测分批落高间隔 ≤200ms）
LAYOUT_QUIET_HOLD_MS = 200
# 屏内卡片已全部派发 viewer、但高度长时间不动：视为落地失败（如 viewer 停在
# 起步高度），按 25ms × 16 = 400ms 兜底揭示，好过死等 MAX_WAIT_MS
_QUIET_TICKS = 16
HINT_TEXT = "正在加载会话…"


def _load_enabled() -> bool:
    """实验开关读取：缺失/空/未知值一律默认开，显式 0/false/no 关闭。"""
    raw = os.environ.get("DRIFOX_HISTORY_FIRST_PAINT", "").strip().lower()
    return raw not in ("0", "false", "no")


# perf: import 期固化开关，进程内不热变（实验按进程设 env 启动）
ENABLED = _load_enabled()


def _cover_background() -> str:
    """遮罩底色：跟随主题聊天区实底（纯色主题色优先，其次 Colors.CONTENT_BG）。"""
    Colors.refresh()
    base = None
    try:
        from ..utils.theme_manager import theme_manager

        bgs = theme_manager.get_theme_backgrounds(theme_manager.get_current_theme_id())
        chat_area = bgs.get("chat_area") or {}
        if chat_area and chat_area.get("enabled", True):
            base = chat_area.get("color")
    except Exception:
        base = None
    base = base or Colors.CONTENT_BG
    if qcolor_from_token(base).alpha() != 255:
        return base
    # 与 chatFrame 及 apply_chat_surface_opaque 的实底一致，避免切换时闪出一块窗口底色。
    return opaque_surface_color(Colors.CARD_BG.format(alpha=255), 150, base).name()


def _hint_color() -> str:
    Colors.refresh()
    return Colors.TEXT_MUTED


def capture_chat_frame(viewport: QWidget) -> QPixmap | None:
    """只取聊天视口，不抓整段历史。透明主题下不填充系统窗口底色。"""
    if not ENABLED or not Animations.motion_enabled() or not viewport.isVisible() or viewport.visibleRegion().isEmpty():
        return None
    dpr = viewport.devicePixelRatioF()
    size = viewport.size() * dpr
    # 超大屏幕避免在切换热路径分配超过 32 MiB 的单帧。
    if size.width() * size.height() > _MAX_FRAME_PIXELS:
        return None
    frame = QPixmap(size)
    if frame.isNull():
        return None
    frame.setDevicePixelRatio(dpr)
    # 实底主题直接在底色上抓图，驻留会话同尺寸交接可以复用唯一一张图。
    # 半透明主题仍保留原始 alpha，留待揭示时按实际视口合成。
    background = qcolor_from_token(_cover_background())
    frame.fill(background if background.alpha() == 255 else Qt.GlobalColor.transparent)
    viewport.render(frame, flags=QWidget.DrawChildren)
    return frame


class _FirstPaintCover(QLabel):
    """首屏遮罩：不透明面板，超时才显示提示文字。

    ⚠️ 等待时不设 ``WA_TransparentForMouseEvents``：一旦声明鼠标穿透，``QWidget.childAt``
    会跳过本层，把下面的骨架卡片重新判成「可见」——逐帧验收/截图的可见性采样
    又会看到成排空白卡。遮罩必须在覆盖语义上真实存在。滚轮仍可用：QLabel 忽略
    wheel 事件，Qt 会继续向父级（滚动区 viewport）传播，用户想中断随时能滚。
    """

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("historyFirstPaintCover")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self._frame: QPixmap | None = None
        self._composited = False
        self._frame_opacity = 1.0
        self._opacity = 1.0
        self._hint_phase: float | None = None
        self._hint_opacity = 1.0
        self._background = self.palette().window().color()
        self._dot_color = self.palette().highlight().color()
        self._frame_anim: QVariantAnimation | None = None
        self.apply_theme()

    def show_previous_frame(self, frame: QPixmap, *, ready: bool = False) -> None:
        """等待期间逐渐淡去旧正文，慢加载提示出现前释放快照。"""
        self._frame = frame
        if ready:
            return
        anim = self._frame_anim = QVariantAnimation(self)
        anim.valueChanged.connect(self._set_frame_opacity)
        if not retarget(anim, 1.0, 0.0, duration=FRAME_FADE_MS, curve=Animations.EASE_EXIT, epsilon=0.01):
            self._set_frame_opacity(0.0)

    def _stop_frame_animation(self) -> None:
        if self._frame_anim is not None:
            self._frame_anim.stop()

    def _set_frame_opacity(self, opacity: float) -> None:
        if opacity <= 0:
            self._frame = None
        self._frame_opacity = opacity
        self.update()

    def _set_opacity(self, value: float) -> None:
        self._opacity = value
        self.update()

    def paintEvent(self, event) -> None:
        # 自绘遮罩避免对整个视口使用 QGraphicsOpacityEffect。等待时仍完整盖住新卡片。
        painter = QPainter(self)
        painter.setOpacity(self._opacity)
        if self._frame is None or not self._composited:
            painter.fillRect(event.rect(), self._background)
        if self._frame is not None:
            painter.setOpacity(self._frame_opacity * self._opacity)
            painter.drawPixmap(0, 0, self._frame)
        elif self._hint_opacity and self.text():
            painter.setOpacity(self._opacity * self._hint_opacity)
            y = self.height() // 2
            if self.height() > self.fontMetrics().height() + 46:
                paint_waiting_dots(painter, self._dot_color, (self.width() - DOTS_WIDTH) / 2, y - 15, self._hint_phase)
                if event.rect().bottom() < y + 9 - self.fontMetrics().height() // 2:
                    painter.end()
                    return
                bounds = self.rect().translated(0, 9)
                caption = self.text().removesuffix("…")
            else:
                bounds = self.rect()
                caption = self.text()
            painter.setPen(self.palette().windowText().color())
            painter.drawText(bounds, Qt.AlignCenter | Qt.TextWordWrap, caption)
        painter.end()

    def advance_hint(self, elapsed_ms: float) -> None:
        # 复用就绪检测节拍。短会话不启动加载动效，慢会话仅重绘三个点。
        motion = Animations.motion_enabled()
        phase = elapsed_ms / PERIOD_MS % 1 if motion else None
        progress = min(1.0, elapsed_ms / Animations.HOVER_MS) if motion else 1.0
        opacity = 1 - (1 - progress) ** 2
        moved = self._hint_phase != phase
        self._hint_phase = phase
        if self._hint_opacity != opacity:
            self._hint_opacity = opacity
            # 淡入时只更新实际的文字和三点。窄窗口允许换行，不能按单行高度裁剪。
            metrics = self.fontMetrics()
            width = max(DOTS_WIDTH, metrics.horizontalAdvance(self.text())) + 16
            height = metrics.height() + 46
            if width >= self.width():
                self.update()
            else:
                self.update((self.width() - width) // 2, (self.height() - height) // 2, width, height)
        elif moved and self.height() > self.fontMetrics().height() + 46:
            self.update((self.width() - DOTS_WIDTH) // 2 - 1, self.height() // 2 - 21, DOTS_WIDTH + 3, 12)

    def fade_out(self, finished: Callable[[], None]) -> None:
        # 新会话就绪即允许操作。直接绘制淡出，不再为每一帧申请全屏临时表面。
        self._stop_frame_animation()
        # 正文已就绪，不把旧的加载文案叠到新会话上。仅淡去底色，缩短这段过渡。
        if self.text():
            self._hint_opacity = 0.0
            self.update()
        # 从淡出的第一帧起就需要下层正文参与合成。
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        if (
            self._frame is not None
            and self._frame_opacity == 1.0
            and not self._frame.hasAlphaChannel()
            and self._frame.size() == self.size() * self._frame.devicePixelRatioF()
        ):
            self._composited = True
        elif self._frame is not None:
            # 先按正在显示的透明度合一次底色。分别对底色和旧图淡出会在中途闪白。
            dpr = self._frame.devicePixelRatioF()
            size = self.size() * dpr
            if size.width() * size.height() > _MAX_FRAME_PIXELS:
                finished()
                return
            composite = QPixmap(size)
            if composite.isNull():
                finished()
                return
            composite.setDevicePixelRatio(dpr)
            composite.fill(self._background)
            painter = QPainter(composite)
            painter.setOpacity(self._frame_opacity)
            painter.drawPixmap(0, 0, self._frame)
            painter.end()
            self._frame = composite
            self._composited = True
            self._frame_opacity = 1.0
        # 只有新正文排版、定位完成后才会撤罩。此时按点击反馈时长交接，
        # 减少全视口混合次数，加载期的旧帧淡出和慢提示仍独立计时。
        anim = self._fade_anim = QVariantAnimation(self)
        anim.valueChanged.connect(self._set_opacity)
        if not retarget(
            anim,
            1.0,
            0.0,
            duration=Animations.PRESS_MS,
            curve=Animations.EASE_EXIT,
            epsilon=1 / 255,
            on_finished=finished,
        ):
            finished()

    def apply_theme(self) -> None:
        """按当前主题重刷底色/字色（主题切换随时可能落在等待窗口内）。"""
        try:
            self._stop_frame_animation()
            self._frame = None
            self._background = qcolor_from_token(_cover_background())
            self._dot_color = qcolor_from_token(Colors.TEXT_ACCENT)
            self.setStyleSheet(
                f"#historyFirstPaintCover {{ background: transparent; color: {_hint_color()};"
                f" font-size: {scale_font_size(13)}px; }}"
            )
            # 等待时底色始终铺满，旧快照淡去无需连带重绘底下整棵消息树。
            self.ensurePolished()
            opaque = self._background.alpha() == 255 and not hasattr(self, "_fade_anim")
            self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, opaque)
            self.update()
        except Exception:
            pass  # 主题系统未就绪：保持上一次样式，不阻塞加载

    def set_hint_visible(self, visible: bool) -> None:
        if visible:
            self._stop_frame_animation()
            self._frame = None
        text = HINT_TEXT if visible else ""
        if self.text() != text:
            self.setText(text)


class HistoryFirstPaintGate(QObject):
    """历史重建期的首屏揭示状态机。

    状态：空闲 → 等待（遮罩已上、轮询中）→ 揭示 / 取消。
    每次 ``begin`` 都会先 ``cancel`` 旧一轮并递增 ``_token``，旧回调与新会话
    之间不存在共享的可写状态；``_tick`` 还额外核对 ``session_id``，两层都拦
    「旧等待把新会话揭出来」。
    """

    def __init__(
        self,
        cover_parent: Callable[[], Optional[QWidget]],
        state_provider: Callable[[], Optional[Dict[str, Any]]],
        on_reveal: Callable[[bool], None],
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self._cover_parent = cover_parent
        self._state_provider = state_provider
        self._on_reveal = on_reveal
        self._cover: Optional[_FirstPaintCover] = None
        self._fading: Optional[_FirstPaintCover] = None
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)
        self._waiting = False
        self._session_id: Optional[str] = None
        self._token = 0
        self._started_at = 0.0
        self._last_visible_sig: Any = None
        self._last_layout_height: Any = None
        self._layout_quiet_since = 0.0
        self._visible_stable_samples = 0
        self._settled_bottom_viewport = False
        self._settled_reading_viewport = False
        self._hint_visible = False

    # ── 观测（测试 / 诊断用） ──────────────────────────────
    @property
    def is_waiting(self) -> bool:
        return self._waiting

    @property
    def session_id(self) -> Optional[str]:
        return self._session_id

    def cover_visible(self) -> bool:
        cover = self._cover
        if cover is None:
            return False
        try:
            # 用 isHidden 而非 isVisible：父窗口未 show（离屏/未激活标签页）时
            # isVisible 恒 False，但遮罩确实已挂在视口上，会在首绘时生效。
            return not cover.isHidden()
        except RuntimeError:
            return False

    def hint_text(self) -> str:
        cover = self._cover
        if cover is None:
            return ""
        try:
            return cover.text()
        except RuntimeError:
            return ""

    def cover_style(self) -> str:
        cover = self._cover
        if cover is None:
            return ""
        try:
            return cover.styleSheet()
        except RuntimeError:
            return ""

    # ── 生命周期 ─────────────────────────────────────────
    def begin(self, session_id: Optional[str], previous_frame: QPixmap | None = None) -> None:
        """开始一轮等待：立刻上罩（赶在本轮首绘之前），随后轮询就绪。"""
        self.cancel()
        self._token += 1
        self._session_id = session_id
        self._started_at = time.monotonic()
        self._last_visible_sig = None
        self._last_layout_height = None
        self._layout_quiet_since = self._started_at
        self._launch_wait_ms = None
        self._opening_launch = False
        self._settled_bottom_viewport = False
        self._visible_stable_samples = 0
        self._hint_visible = False
        if not ENABLED:
            return
        if not self._show_cover(previous_frame):
            return
        self._waiting = True
        self._timer.start()

    def transition_to_ready(self, previous_frame: QPixmap) -> None:
        """驻留会话已完成定位，直接交叉淡化，不轮询、不重复贴底。"""
        self.cancel()
        if ENABLED and Animations.motion_enabled() and self._show_cover(previous_frame, ready=True):
            self._remove_cover(animate=True)

    def cancel(self) -> bool:
        """撤罩作废且不揭示（切会话 / 宿主清理用）。返回是否取消了一轮等待。"""
        if not self._waiting and self._cover is None and self._fading is None:
            return False
        was_waiting = self._waiting
        self._waiting = False
        self._token += 1
        self._timer.stop()
        self._remove_cover()
        if self._fading is not None:
            self._finish_fade(self._fading)
        return was_waiting

    def reveal(self, stick_bottom: bool = True, *, animate: bool = False) -> bool:
        """撤罩并通知宿主（宿主负责贴底）。"""
        if not self._waiting:
            self._remove_cover()
            return False
        self._waiting = False
        self._token += 1
        self._timer.stop()
        self._remove_cover(animate=animate)
        try:
            self._on_reveal(bool(stick_bottom))
        except Exception:
            pass  # 揭示动作失败不影响已撤罩这一事实
        return True

    def on_theme_changed(self) -> None:
        """主题切换：等待中的遮罩就地重刷配色。"""
        cover = self._cover
        if cover is not None:
            cover.apply_theme()
        if self._fading is not None:
            self._finish_fade(self._fading)

    # ── 内部 ────────────────────────────────────────────
    def _show_cover(self, previous_frame: QPixmap | None, *, ready: bool = False) -> bool:
        try:
            parent = self._cover_parent()
        except Exception:
            parent = None
        if parent is None:
            return False
        try:
            cover = _FirstPaintCover(parent)
            cover.setGeometry(parent.rect())
            if previous_frame is not None:
                cover.show_previous_frame(previous_frame, ready=ready)
            cover.show()
            cover.raise_()
            parent.installEventFilter(self)
        except RuntimeError, AttributeError, TypeError:
            return False
        self._cover = cover
        return True

    def _remove_cover(self, *, animate: bool = False) -> None:
        cover, self._cover = self._cover, None
        if cover is None:
            return
        try:
            if animate and cover.isVisible() and Animations.motion_enabled():
                self._fading = cover
                cover.fade_out(lambda: self._finish_fade(cover))
                return
        except RuntimeError:
            pass
        self._finish_fade(cover)

    def _finish_fade(self, cover: _FirstPaintCover) -> None:
        if self._fading is cover:
            self._fading = None
        # 取消时先停掉帧回调。保留父子关系，事件循环退出时也能随视口一起销毁。
        try:
            parent = cover.parentWidget()
            if parent is not None:
                parent.removeEventFilter(self)
            for anim in cover.findChildren(QVariantAnimation):
                anim.stop()
            cover.hide()
            cover.deleteLater()
        except RuntimeError:
            pass

    def _sync_cover_geometry(self) -> None:
        cover = self._cover
        if cover is not None and (parent := cover.parentWidget()) is not None:
            cover.setGeometry(parent.rect())
            self._last_visible_sig = None
            self._settled_bottom_viewport = False

    def eventFilter(self, a0: QObject | None, a1: QEvent | None) -> bool:
        # 输入框换高、工作台开合会在两次采样之间改变视口，下一次绘制前必须盖满。
        if a1 is not None and a1.type() == QEvent.Type.Resize:
            if self._cover is not None and a0 is self._cover.parentWidget():
                self._sync_cover_geometry()
            elif self._fading is not None and a0 is self._fading.parentWidget():
                # 正文已经就绪。旧尺寸的图既不能拉伸，也不能留在新布局上。
                self._finish_fade(self._fading)
        return False

    def _read_state(self) -> Optional[Dict[str, Any]]:
        try:
            state = self._state_provider()
        except Exception:
            return None
        return state if isinstance(state, dict) else None

    def _elapsed_ms(self, now: Optional[float] = None) -> float:
        current = time.monotonic() if now is None else now
        return max(0.0, (current - self._started_at) * 1000.0)

    def _tick(self) -> None:
        if not self._waiting:
            self._timer.stop()
            return
        elapsed = self._elapsed_ms()
        state = self._read_state()
        if state is None:
            self._settled_bottom_viewport = False
            self._settled_reading_viewport = False
            self._last_visible_sig = None
            # 几何不可用（窗口未布局/最小化/宿主属性缺失）：只等硬超时
            if elapsed >= MAX_WAIT_MS:
                self.reveal(stick_bottom=True)
            return
        if state.get("session_id") != self._session_id:
            # 会话已切走：静默作废，绝不把新会话揭出来
            self.cancel()
            return
        if state.get("away"):
            # 用户自己滚开看历史：立刻揭示，且不要再强行贴底
            self.reveal(stick_bottom=False)
            return

        visible = int(state.get("visible_cards") or 0)
        pending = int(state.get("pending_cards", -1))
        unrendered = int(state.get("unrendered_cards") or 0)
        visible_sig = state.get("visible_geometry")
        layout_height = state.get("layout_height")
        now = time.monotonic()

        visible_stable = visible_sig is not None and visible_sig == self._last_visible_sig
        if layout_height is None or layout_height != self._last_layout_height:
            self._layout_quiet_since = now  # 整屏高度变了 → 重新计静默时长
        self._last_visible_sig = visible_sig
        self._last_layout_height = layout_height
        # 浏览器启动期间的占位高度也会静止；从屏内页面就绪后才累计静止拍数。
        self._visible_stable_samples = self._visible_stable_samples + 1 if visible_stable and not unrendered else 0

        at_reading_position = bool(state.get("at_reading_position"))
        settled = visible > 0 and (bool(state.get("at_bottom")) or at_reading_position) and pending == 0
        quiet_ms = (now - self._layout_quiet_since) * 1000.0
        hold_ms = LAYOUT_QUIET_HOLD_MS
        if state.get("offscreen_pending"):
            # 屏外 viewer 分批上报，实测两次提交之间可间隔约 300ms；
            # 只延长安静窗口，不等待每张屏外卡就绪（卡片失败仍会揭示）。
            hold_ms = 450
        bottom_viewport = settled and not at_reading_position and bool(state.get("settled_bottom_viewport"))
        # 两拍均为完整尾屏且屏幕坐标未变，屏外布局可以在既有贴底跟随下继续。
        bottom_ready = bottom_viewport and self._settled_bottom_viewport
        self._settled_bottom_viewport = bottom_viewport
        reading_viewport = settled and at_reading_position and bool(state.get("settled_reading_viewport"))
        reading_ready = reading_viewport and self._settled_reading_viewport
        self._settled_reading_viewport = reading_viewport
        # 冷启动可能用完布局的整个期限。只给带原图交接标记的混排首组单独计启动期。
        # 进入首个可执行文档后开始算排版时间，卡死时总等待仍有界，手动滚动始终优先。
        opening = state.get("opening_pending", False)
        # 只对仍在启动的本机进程扩展交接期。已有文档、退出和切换会话均不能续期。
        launching = opening and state.get("opening_launch") and not state.get("opening_ready")
        self._opening_launch |= bool(launching)
        launch_cap = (4 if self._opening_launch else 1) * MAX_WAIT_MS
        if self._launch_wait_ms is None and (not opening or state.get("opening_ready")):
            # 快到达启动硬期限时首次收到文档，仍给真实首帧完整的一段排版时间。
            # 只允许一次交接。一直没有文档的进程不会获得这段额外等待。
            ready_cap = launch_cap + MAX_WAIT_MS if self._opening_launch else launch_cap
            self._launch_wait_ms = min(elapsed, ready_cap) if opening else 0
        if settled and visible_stable and (bottom_ready or reading_ready or (not opening and quiet_ms >= hold_ms)):
            self.reveal(stick_bottom=not at_reading_position, animate=True)
            return

        stagnant = pending > 0 and unrendered == 0 and self._visible_stable_samples >= _QUIET_TICKS
        launch = self._launch_wait_ms
        if launch is None:
            launch = launch_cap if launching else MAX_WAIT_MS
        if (stagnant and not opening) or elapsed >= MAX_WAIT_MS + launch:
            self.reveal(stick_bottom=not at_reading_position)
            return

        if elapsed >= HINT_TEXT_DELAY_MS and self._cover is not None:
            try:
                if not self._hint_visible:
                    self._hint_visible = True
                    self._cover.set_hint_visible(True)
                self._cover.advance_hint(elapsed - HINT_TEXT_DELAY_MS)
            except RuntimeError:
                pass
