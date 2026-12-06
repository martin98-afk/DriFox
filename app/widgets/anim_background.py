# -*- coding: utf-8 -*-
"""动画背景播放器（动画 WebP / GIF）

为什么不用 QMediaPlayer（2026-11-07 实测）：Qt5 的 QMediaPlayer 只是一层壳，
解码委托给系统媒体栈（Windows: DirectShow / Media Foundation，Linux: GStreamer，
macOS: AVFoundation）。同一份素材能不能播取决于那台机器装了什么解码器，
本机 MediaFoundation 注册被剥时表现为 InvalidMedia 且 errorString 为空。
跨平台一致这条路走不通。

改用动画 WebP：Qt 内置 qwebp 插件直接解码（实测 640x360@12fps 单帧 2.6~3.2ms，
1280x720 为 8.8~9.5ms），零外部依赖，三平台行为一致。

三个角色：
- AnimationSource   单个文件的帧源，逐帧解码；同一路径全局共享一个实例，
                    多个区域引用同一张动画时只解码一次
- AnimationRegistry 路径 → Source 注册表
- BackgroundClock   全局时钟，按最近可见源的截止时间唤醒，隐藏时降频检查

性能约束：QMovie 的 CacheAll 会把全部帧解到内存（60 帧 640x360 约 55MB），
这里只保留当前帧，内存恒定。

[PERF] 解码移出主线程（2026-11-09）：WebP 单帧解码实测 1600x900 约 4.8ms，
15fps 下占主线程 7.2%。改为后台线程预解码到小容量帧队列，主线程 advance()
只从队列取现成帧；队列空时保留上一帧。只显示静态首帧时不启动工作线程。最多预读 3 帧，按原帧与缩放图的合计大小调整深度。
"""
from __future__ import annotations

import collections
import logging
import math
import threading
import time
import weakref
from typing import Dict, List, NamedTuple, Optional

import shiboken6 as sip
from PySide6.QtCore import QObject, Qt, QRect, QTimer
from PySide6.QtGui import QImage, QImageReader

from app.utils.design_tokens import Animations

logger = logging.getLogger(__name__)

# 帧率上限：与 theme_manager._ANIM_FPS_CAP 同源，客户端再 clamp 一次，
# 防止插件绕过归一化直接构造 Source。
FPS_CAP = 15
# 新源挂载时按最高帧率唤醒一次；后续根据各可见源的截止时间调度。
_TICK_MS = math.ceil(1000 / FPS_CAP)
# 全部订阅者不可见时的降频轮询间隔。不能停表：停表后没有任何可见性回调
# 能重启它（Qt 不因窗口恢复可见唤醒已 stop 的 QTimer），窗口最小化/切走
# 再恢复后动画永久卡在最后一帧。500ms 空转只是一次弱引用列表遍历。
_IDLE_TICK_MS = 500
# 应用失焦（本进程无激活窗口，用户切到别的应用）时的降帧倍数。
# 分屏开发是常态：DriFox 挂在后台仍可见，但用户正在看的是别的窗口，
# 壁纸动效没必要全速。5 倍 = 12fps→2.4fps，timer 唤醒同步降 5 倍；
# 切回后最多一个降档间隔（~333ms）恢复全速，无感。
# 不合并进 _IDLE_TICK_MS：失焦档仍推进解码队列（回来时不卡帧重解码）。
_UNFOCUSED_FACTOR = 5  # perf: O3 失焦降帧 3→5（纯失焦 tick 12fps→2.4fps）
# 公开别名：测试与外部模块（theme_manager 同款 FPS_CAP 模式）引用用
TICK_MS = _TICK_MS
IDLE_TICK_MS = _IDLE_TICK_MS
UNFOCUSED_TICK_MS = _TICK_MS * _UNFOCUSED_FACTOR
# 预解码队列上限（帧）。3 帧 @15fps = 200ms 前瞻：足够吸收一次主线程卡顿
# （弹窗/流式长帧），又不会把内存抬太多（1600x900 单帧 5.5MB → 最坏 +16.5MB）。
# 队列满则工作线程等待，不会无限堆积。
_PREFETCH_MAX = 3
_PREFETCH_TARGET_BYTES = 24 * 1024 * 1024


class _DecodedFrame(NamedTuple):
    image: QImage
    scaled: dict[tuple, QImage]
    dirty: QRect | None


def _cover_source_rect(iw: int, ih: int, tw: int, th: int, position: str) -> QRect:
    """cover 绘制、预缩放与局部重绘共用同一整数裁切范围。"""
    if iw <= 0 or ih <= 0 or tw <= 0 or th <= 0:
        return QRect(0, 0, max(1, iw), max(1, ih))
    scale = max(tw / iw, th / ih)
    sw, sh = tw / scale, th / scale
    sx = (iw - sw) / 2
    if position == "top":
        sy = 0.0
    elif position == "bottom":
        sy = ih - sh
    else:
        sy = (ih - sh) / 2
    return QRect(int(sx), int(sy), max(1, int(sw)), max(1, int(sh)))


def _contain_size(iw: int, ih: int, tw: int, th: int) -> tuple[int, int]:
    scale = min(tw / iw, th / ih)
    return max(1, int(iw * scale)), max(1, int(ih * scale))


def _scale_frame_for(
    img: QImage, tw: int, th: int, fit: str, position: str
) -> Optional[QImage]:
    """按目标几何缩放一帧（O1 纯函数，供解码线程调用）。

    与 scene_layer._scaled_frame 的同步兜底路径同源：contain 等比缩放，
    cover 先裁可见段再缩放（省掉不可见区域重采样）。缩放统一用
    SmoothTransformation（O2 回退后与同步路径同口径；2026-11-15 实测
    该 upscale 场景 Fast 反比 Smooth 慢 ~45%）。tile 由调用方
    跳过（原帧直绘），这里遇到 tile/非法尺寸返回 None。
    """
    iw, ih = img.width(), img.height()
    if iw <= 0 or ih <= 0 or tw <= 0 or th <= 0:
        return None
    if fit == "tile":
        return None
    if fit == "contain":
        w, h = _contain_size(iw, ih, tw, th)
        return img.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    src = _cover_source_rect(iw, ih, tw, th, position)
    visible = img if src == img.rect() else img.copy(src)
    return visible.scaled(tw, th, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)

class AnimationSource:
    """一个动画文件的帧源

    同一 path 由 AnimationRegistry 保证只有一个实例；多个图层订阅同一
    source，共享解码结果。
    """

    def __init__(self, path: str, fps: int = 12):
        self.path = path
        try:
            self.fps = max(1, min(int(fps), FPS_CAP))
        except (TypeError, ValueError):
            self.fps = 12
        self.current: Optional[QImage] = None
        self._previous_frame_key: int | None = None
        self._dirty: QRect | None = None
        self.frame_count = 0
        self.failed = False
        self._subscribers: Dict[int, weakref.ref] = {}
        self.next_frame_ms = 0.0  # 首次进入可见区域时可立即推进
        # 预解码队列 + 线程原语。只用 threading（不依赖 Qt 线程）：这里纯计算，
        # 不需要事件循环/信号槽；跟线程只传 QImage（Qt 隐式共享，只读安全）。
        self._prefetch: collections.deque[_DecodedFrame] = collections.deque()
        self._prefetch_lock = threading.Lock()
        self._prefetch_space = threading.Condition(self._prefetch_lock)
        # None 供独立使用的帧源；时钟接管后仅为可见订阅者预缩放，空集时暂停。
        self._playback_layers: frozenset[int] | None = None
        self._prefetch_thread: Optional[threading.Thread] = None
        self._prefetch_stop = threading.Event()
        # perf: O1 几何注册表——layer 侧 id → (w, h, fit, position)，主线程
        # 写、解码线程持锁取快照；只存数值 tuple 不存 widget 引用。
        self._geo_lock = threading.Lock()
        self._geometries: Dict[int, tuple] = {}
        # perf: O1 回退开关——True 时快照恒空，整帧走主线程旧同步缩放路径
        self._scale_off = False
        # perf: O1 与 current 同帧到达的预缩放成品（几何 key → 缩放图）
        self._pending_map: Optional[Dict[tuple, QImage]] = None
        self._open()

    # ── 解码 ─────────────────────────────────────────

    def _open(self) -> None:
        # 局部 reader 在首帧解码后关闭文件。静态展示只保留这一张图。
        reader = QImageReader(self.path)
        reader.setAutoTransform(True)
        self.frame_count = reader.imageCount()
        poster = reader.read()
        if poster.isNull():
            self.failed = True
            logger.warning(f"[AnimBackground] 动画素材不可读: {self.path}")
            return
        self.current = poster

    # ── 预解码线程 ──────────────────

    def _start_prefetch(self) -> None:
        """启动后台解码线程（幂等）。

        线程只负责「把下一帧解出来放进队列」，不接触 Qt 对象树、不调任何
        widget 方法；跟线程只传 QImage（Qt 隐式共享，只读安全）。
        """
        if self.failed or self._prefetch_stop.is_set() or self._prefetch_thread is not None:
            return
        t = threading.Thread(
            target=self._prefetch_loop,
            name="anim-prefetch",
            daemon=True,
        )
        self._prefetch_thread = t
        t.start()

    def _prefetch_loop(self) -> None:
        """后台循环：队列有空位就解一帧。"""
        reader = QImageReader(self.path)
        reader.setAutoTransform(True)
        # 首帧已显示。后台 reader 从同一位置续播，后续循环仍从首帧开始。
        reader.read()
        previous_rect = QRect()  # 第一张预读帧与独立 reader 读取的首图之间完整重绘
        depth = _PREFETCH_MAX
        while not self._prefetch_stop.is_set():
            with self._prefetch_lock:
                while not self._prefetch_stop.is_set() and (
                    self._playback_layers == frozenset() or len(self._prefetch) >= depth
                ):
                    self._prefetch_space.wait()
                if self._prefetch_stop.is_set():
                    return
                active = self._playback_layers
            img = reader.read()
            if img.isNull():
                # 播到尾：重开回到首帧（动画 WebP 的循环语义）
                reader = QImageReader(self.path)
                reader.setAutoTransform(True)
                img = reader.read()
                previous_rect = QRect()  # 新一轮的首帧必须覆盖上一轮的整个画面
                if img.isNull():
                    self.failed = True
                    logger.warning(f"[AnimBackground] 动画解码失败: {self.path}")
                    return
            dirty = None
            # WebP 的 currentImageRect 是本帧的编码区域。旋转过的图像坐标系不同。
            if reader.format().toLower() == b"webp" and not reader.transformation():
                rect = reader.currentImageRect()
                bounds = img.rect()
                # 上一帧可能在换帧时清除自己的区域，两个区域都需要重绘。
                if (
                    previous_rect.isValid()
                    and rect.isValid()
                    and bounds.contains(previous_rect)
                    and bounds.contains(rect)
                ):
                    changed = previous_rect.united(rect)
                    if changed != bounds:
                        dirty = changed
                previous_rect = rect
            # Qt 已交付独占缓冲时直接入队；共享解码画布仍先复制，避免后续读帧改写。
            if not img.isDetached():
                img = img.copy()
            scaled_map = self._prescale(img, active)
            # 以最近一帧估算下一帧开销。4K 或多个视图同时预缩放时仍保留一帧前瞻。
            frame_bytes = img.sizeInBytes() + sum(frame.sizeInBytes() for frame in scaled_map.values())
            depth = max(1, min(_PREFETCH_MAX, _PREFETCH_TARGET_BYTES // frame_bytes))
            with self._prefetch_lock:
                if self._prefetch_stop.is_set():
                    return
                # 解码途中可能刚暂停。留下原帧以保持顺序，释放屏外成品。
                if self._playback_layers == frozenset():
                    scaled_map.clear()
                self._prefetch.append(_DecodedFrame(img, scaled_map, dirty))

    def _prescale(self, img: QImage, active: frozenset[int] | None) -> dict[tuple, QImage]:
        with self._geo_lock:
            if self._scale_off:
                return {}
            targets = {geo for key, geo in self._geometries.items() if active is None or key in active}
        scaled_map = {}
        for tw, th, fit, pos in targets:
            scaled = _scale_frame_for(img, tw, th, fit, pos)
            if scaled is not None and not scaled.isNull():
                scaled_map[img.width(), img.height(), tw, th, fit, pos] = scaled
        return scaled_map

    def _take_prefetched(self) -> Optional[_DecodedFrame]:
        """取一帧预解码结果；无可用帧返回 None。"""
        with self._prefetch_lock:
            if not self._prefetch:
                return None
            item = self._prefetch.popleft()
            self._prefetch_space.notify()
            return item

    def _set_playback_layers(self, layers) -> None:
        active = frozenset(id(layer) for layer in layers)
        with self._prefetch_space:
            if active == self._playback_layers:
                return
            self._playback_layers = active
            if not active:
                # 不消费队列，恢复后继续下一帧；隐藏期间不需要预缩放的像素。
                for frame in self._prefetch:
                    frame.scaled.clear()
                self._pending_map = None
            self._prefetch_space.notify()

    def stop_prefetch(self) -> None:
        """停止后台线程（registry.prune / 进程退出时调用）。"""
        self._prefetch_stop.set()
        with self._prefetch_lock:
            self._prefetch.clear()
            self._prefetch_space.notify_all()

    def advance(self, now_ms: float) -> bool:
        """到期且后台帧就绪时换帧；生产者较慢时继续显示当前完整帧。"""
        if self.failed or self._prefetch_stop.is_set() or now_ms < self.next_frame_ms:
            return False
        self._start_prefetch()
        self.next_frame_ms = now_ms + 1000.0 / self.fps
        item = self._take_prefetched()
        if item is None:
            return False
        self._previous_frame_key = self.current.cacheKey() if self.current is not None else None
        self.current, self._pending_map, self._dirty = item
        return True

    def changed_rect_since(self, previous: Optional[QImage]) -> QRect | None:
        """仅连续展示的两帧可局部更新，初挂或漏帧的视图需完整重绘。"""
        if self._dirty is not None and previous is not None and previous.cacheKey() == self._previous_frame_key:
            return self._dirty
        return None

    # ── 订阅 ─────────────────────────────────────────

    # ── 预缩放几何注册（O1，主线程调用） ──────────────

    def register_geometry(self, key: int, geo: tuple) -> None:
        """登记一个动画视图的目标几何（解码线程按快照预缩放）。"""
        with self._geo_lock:
            self._geometries[key] = geo

    def unregister_geometry(self, key: int) -> None:
        """注销（view 销毁/换源时）；不存在的 key 静默忽略。"""
        with self._geo_lock:
            self._geometries.pop(key, None)

    def subscribe(self, layer) -> None:
        self._subscribers[id(layer)] = weakref.ref(layer)

    def unsubscribe(self, layer) -> None:
        self._subscribers.pop(id(layer), None)
        self.unregister_geometry(id(layer))

    def _live_layers(self):
        for key, ref in tuple(self._subscribers.items()):
            layer = ref()
            if layer is None or (isinstance(layer, QObject) and not sip.isValid(layer)):
                self._subscribers.pop(key, None)
                self.unregister_geometry(key)
                continue
            yield layer

    def notify(self, layers=None) -> None:
        for layer in self._live_layers() if layers is None else layers:
            try:
                # perf: O1 有预缩放成品才带第二参下发，保持旧单参调用形态
                # 兼容（空 map/None 等效，订阅者无几何注册时不新增签名负担）
                pending = self._pending_map
                if pending:
                    layer.on_animation_frame(self.current, pending)
                else:
                    layer.on_animation_frame(self.current)
            except RuntimeError:
                continue  # C++ 对象已销毁

    def has_subscribers(self) -> bool:
        return next(self._live_layers(), None) is not None

class AnimationRegistry:
    """路径 → AnimationSource（同素材多区域共享解码）"""

    _instance: Optional["AnimationRegistry"] = None

    def __init__(self) -> None:
        self._sources: Dict[str, AnimationSource] = {}

    @classmethod
    def instance(cls) -> "AnimationRegistry":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def acquire(self, path: str, fps: int = 12) -> AnimationSource:
        src = self._sources.get(path)
        if src is None:
            src = AnimationSource(path, fps)
            self._sources[path] = src
        return src

    def prune(self) -> None:
        """回收没有订阅者的源（主题切换后旧素材不再占内存）

        必须同时停掉后台预解码线程：线程持有 reader 与队列帧，只从字典里
        pop 会让线程成为孤儿继续解码（daemon 虽不阻退出，但会白烧 CPU）。
        """
        for path in [p for p, s in self._sources.items() if not s.has_subscribers()]:
            src = self._sources.pop(path, None)
            if src is not None:
                src.stop_prefetch()

    def clear(self) -> None:
        for src in self._sources.values():
            src.stop_prefetch()
        self._sources.clear()

class BackgroundClock(QObject):
    """全局动画时钟

    只有一个 QTimer：多区域同时动时不会各起一个定时器互相抢主线程。
    没有任何可见订阅者时降频到 _IDLE_TICK_MS 轮询（解码与通知全跳过，
    只留列表遍历），窗口最小化/切走几乎不烧 CPU；恢复可见后下一拍
    自动回到全速。不能停表：停表后没有任何回调能重启它，窗口恢复
    后动画会永久卡帧（2026-11-08 用户实测「播一会就卡住」即此根因）。
    """

    _instance: Optional["BackgroundClock"] = None

    def __init__(self) -> None:
        super().__init__()
        self._timer = QTimer(self)
        self._timer.setInterval(_TICK_MS)
        self._timer.setTimerType(0)  # Qt.PreciseTimer = 0
        self._timer.timeout.connect(self._tick)
        self._sources: List[weakref.ref] = []

    @classmethod
    def instance(cls) -> "BackgroundClock":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def track(self, source: AnimationSource) -> None:
        if not any(r() is source for r in self._sources):
            self._sources.append(weakref.ref(source))
        if self._playable_layers(source, Animations.motion_enabled()):
            source._start_prefetch()
        # 无论 timer 是否已活跃都恢复全速：可能正停在 idle 降频间隔上，
        # 新源（如刚挂上的动画层）不该等最多 500ms 才动第一帧
        if not self._timer.isActive() or self._timer.remainingTime() > _TICK_MS:
            self._timer.start(_TICK_MS)

    def _tick(self) -> None:
        now_ms = time.monotonic() * 1000
        alive: List[weakref.ref] = []
        next_frame_ms = math.inf
        orphaned = False
        motion_enabled = Animations.motion_enabled()
        for ref in self._sources:
            src = ref()
            if src is None or src._prefetch_stop.is_set():
                continue
            alive.append(ref)
            visible = self._playable_layers(src, motion_enabled)
            if not visible:
                orphaned |= not src._subscribers
                continue
            if src.advance(now_ms):
                src.notify(visible)
            next_frame_ms = min(next_frame_ms, src.next_frame_ms)
        self._sources = alive
        if orphaned and AnimationRegistry._instance is not None:
            AnimationRegistry._instance.prune()
        if not alive:
            self._timer.stop()
            return
        # 对齐最近一个可见源的帧截止时间：固定 66ms 轮询会让 12fps 素材
        # 每隔两拍才更新一次。多个源共享一次唤醒，后台/隐藏继续降频。
        if next_frame_ms == math.inf:
            interval = _IDLE_TICK_MS
        else:
            interval = max(1, math.ceil(next_frame_ms - time.monotonic() * 1000))
            if not self._app_focused():
                interval = max(interval, UNFOCUSED_TICK_MS)
        self._timer.start(interval)

    def _playable_layers(self, source, motion_enabled):
        visible = [
            layer for layer in source._live_layers() if motion_enabled and not source.failed and self._layer_visible(layer)
        ]
        source._set_playback_layers(visible)
        return visible

    @staticmethod
    def _app_focused() -> bool:
        """本进程当前是否有激活窗口（用户是否在看本应用）。

        QApplication.activeWindow() 无激活窗口时返回 None。调用成本是一次
        窗口管理器查询，在 tick 频率（≤15 次/秒）下可忽略。
        """
        try:
            from PySide6.QtWidgets import QApplication

            return QApplication.activeWindow() is not None
        except Exception:
            return True  # 查询失败按有焦点处理，宁可全速不可卡帧

    @staticmethod
    def _layer_visible(layer) -> bool:
        if not layer.isVisible():
            return False
        win = layer.window()
        return win is None or not win.isMinimized()

    def stop(self) -> None:
        self._timer.stop()

def reset_for_tests() -> None:
    """测试用：清空全局状态，避免跨用例串味"""
    clock = BackgroundClock._instance
    if clock is not None:
        clock.stop()
        clock._sources = []
    if AnimationRegistry._instance is not None:
        AnimationRegistry._instance.clear()
        AnimationRegistry._instance = None
