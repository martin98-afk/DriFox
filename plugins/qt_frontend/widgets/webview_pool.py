"""聊天网页复用池。按聊天面板和骨架种类取回空闲页面，超容或到期后释放。
Servo 视图的销毁负责释放其页面，共享宿主在最后一页销毁后退出。
"""

import contextlib
import math
import os
import time
from typing import Dict, List, Optional, Set

from PyQt5 import sip
from PyQt5.QtCore import Qt, QTimer
from loguru import logger


def _load_max_idle_per_bucket() -> int:
    """每个桶默认保留两页，覆盖往返滚动。无效的容量设置回退到默认值。"""
    try:
        v = int(os.environ.get("DRIFOX_POOL_MAX_IDLE", ""))
        if v >= 1:
            return v
    except ValueError:
        pass
    return 2


def _enabled_by_default(key: str) -> bool:
    return os.environ.get(key, "").strip().lower() not in ("0", "false", "no")


def _load_idle_gc_delay_ms() -> int:
    """空闲页仍保留 DOM 和绘图上下文，默认仅保留五秒。"""
    raw = os.environ.get("DRIFOX_WEBVIEW_POOL_IDLE_SECONDS", "5")
    try:
        seconds = float(raw)
        if not math.isfinite(seconds):
            raise ValueError
    except OverflowError, ValueError:
        seconds = 5.0
    # 配置上限为 300 秒，先按秒限制范围，再换算成 Qt 定时器的毫秒。
    return int(max(0, min(300, seconds)) * 1000)


# 配置在进程启动时读取。连续归还失败时停用复用，调用方会新建页面。
MAX_IDLE_PER_BUCKET = _load_max_idle_per_bucket()
MAX_CONSECUTIVE_FAILURES = 3
_IDLE_GC_DELAY_MS = _load_idle_gc_delay_ms()
_IDLE_GC_DELAY_S = _IDLE_GC_DELAY_MS / 1000.0
_IDLE_GC_ENABLED = _enabled_by_default("DRIFOX_WEBVIEW_POOL_IDLE_GC")
_STATS_LOG_ENABLED = _enabled_by_default("DRIFOX_WEBVIEW_POOL_STATS")
_STATS_LOG_INTERVAL_MS = 60_000
_ENABLED = True


class WebViewPool:
    """``CodeWebViewer`` 实例复用池（进程级单例）。"""

    _instance: Optional["WebViewPool"] = None

    def __init__(self) -> None:
        self._idle: Dict[tuple, List] = {}
        self._host = None
        self._failures = 0
        # perf: #26 延迟清池单发 QTimer（挂 host；本类非 QObject 勿 self 挂）
        self._idle_gc_timer = None
        # 周期日志定时器由池持有，热更新淘汰旧池时一并释放。
        self._stats_timer = None
        self._stats: Dict[str, int] = {
            "acquire": 0,
            "hit": 0,
            "miss": 0,
            "release": 0,
            "rejected": 0,  # 归还时被判定不可复用
            "evicted": 0,  # 取出时被判定已失效 / 超配额销毁
        }

    @classmethod
    def get_instance(cls) -> "WebViewPool":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ── 开关与统计 ──────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return _ENABLED and self._failures < MAX_CONSECUTIVE_FAILURES

    @staticmethod
    def set_enabled(value: bool) -> None:
        """全局开关（供设置项 / 故障降级使用）。"""
        global _ENABLED
        _ENABLED = bool(value)

    @property
    def stats(self) -> Dict[str, int]:
        return dict(self._stats)

    def size(self, light: bool = False, kind: str = "chat") -> int:
        return len(self._idle.get((kind, bool(light)), ()))

    def _bucket(self, kind: str, light: bool) -> List:
        return self._idle.setdefault((kind, bool(light)), [])

    @staticmethod
    def _owner_process(viewer, chat_owner):
        # Windows 画布与普通文档共用属主，但各自独立退出和重建。
        return getattr(chat_owner, viewer.__dict__.get("_servo_process_slot", "_chat_servo_process"), None)

    @staticmethod
    def _matches_owner(viewer, chat_owner):
        if not getattr(viewer, "_view_id", 0):
            return chat_owner is None
        process = WebViewPool._owner_process(viewer, chat_owner)
        return process is not None and getattr(viewer, "_process", None) is process

    def _find(self, kind, light, chat_owner, allow_raster, *, take):
        """探测和借用共用有效性检查。先排除已析构的 Qt 对象，再读取页面属性。"""
        key = (kind, bool(light))
        bucket = self._idle.get(key)
        if not bucket:
            return None
        found = None
        for viewer in tuple(bucket):
            if not self._is_usable(viewer):
                bucket.remove(viewer)
                self._stats["evicted"] += 1
                self._safe_delete(viewer)
            elif (allow_raster or not viewer.__dict__.get("_raster_canvas")) and self._matches_owner(
                viewer, chat_owner
            ):
                found = viewer
                if take:
                    bucket.remove(viewer)
                break
        if not bucket:
            self._idle.pop(key, None)
            if not any(self._idle.values()):
                self._cancel_idle_gc()
        return found

    def can_reuse_chat(self, chat_owner, *, allow_raster=False):
        return self.enabled and self._find("chat", False, chat_owner, allow_raster, take=False) is not None

    def acquire(self, light: bool = False, *, chat_owner=None, kind: str = "chat", allow_raster=False):
        """从池里取一个可复用的 viewer；没有则返回 None（调用方新建）。"""
        if not self.enabled:
            return None
        self._ensure_stats_timer()
        self._stats["acquire"] += 1
        viewer = self._find(kind, light, chat_owner, allow_raster, take=True)
        if viewer is None:
            self._stats["miss"] += 1
            return None
        self._failures = 0
        self._stats["hit"] += 1
        viewer.__dict__.pop("_transfer_in_pool", None)
        viewer.__dict__.pop("_pool_large_frame", None)
        viewer.__dict__.pop("_pool_idle_since", None)
        viewer.__dict__.pop("_pool_held", None)
        viewer._heal_suppressed = False
        if kind == "chat":
            # 新卡接管时重评通道开关，插件视图不加载卡片模块。
            from .card_viewers import _render_v2_enabled

            viewer._render_v2 = _render_v2_enabled()
        return viewer

    def release(self, viewer, light: bool = False, *, chat_owner=None, kind: str = "chat") -> bool:
        """归还一个 viewer 到池。返回是否成功入池（失败则调用方负责销毁）。"""
        if viewer is None:
            return False
        # 隔离视图自带独立进程，池化会破坏隔离语义，由调用方直接销毁。
        # 用 __dict__ 读取：测试替身常用 __getattr__ 兜底 MagicMock，getattr
        # 默认值不会生效，会把「无标记」误判成隔离视图。
        if viewer.__dict__.get("_isolated", False):
            self._stats["rejected"] += 1
            return False
        if not self.enabled or not self._is_usable(viewer):
            self._stats["rejected"] += 1
            return False
        process = self._owner_process(viewer, chat_owner)
        view_id = getattr(viewer, "_view_id", 0)
        if view_id and chat_owner is not None and getattr(viewer, "_process", None) is not process:
            self._stats["rejected"] += 1
            return False
        try:
            host = self._ensure_host()
            if host is None:
                return False
            # 归还期间也可能重入。重复归还不能把同一网页放进两个桶，或延长回收期限。
            if viewer.__dict__.get("_pool_held"):
                return True
            viewer._pool_held = True
            # 暂停绘制会清空映射容量，先记下大帧。显式配置的回收期限优先。
            large = (
                kind == "chat"
                and not light
                and "DRIFOX_WEBVIEW_POOL_IDLE_SECONDS" not in os.environ
                and viewer.__dict__.get("_frame_capacity", 0) >= 1024 * 1024
            )
            viewer._pool_large_frame = large
            viewer._pool_idle_since = time.time()
            viewer.setParent(host)
            viewer.setUpdatesEnabled(False)
            # 复位为"干净实例"：清空文档与卡片相关状态，避免复用时残留旧内容
            viewer.reset_for_reuse()
            # 入池后旧帧已无用途。立即释放共享映射，避免迟到的帧重新填满图像缓存。
            # 复用时 CodeWebViewer.showEvent 会恢复视口并重新接收帧。
            if kind == "chat" and hasattr(viewer, "setFramesPaused"):
                if viewer.__dict__.get("_history_transfer"):
                    # 仅同一事件内有明确接收方的交接可保留映射。未取走时按正常路径冻结。
                    ticket = viewer._transfer_in_pool = object()

                    def expire():
                        if viewer.__dict__.get("_transfer_in_pool") is not ticket:
                            return
                        del viewer._transfer_in_pool
                        if self._is_alive(viewer):
                            viewer.setFramesPaused(True)

                    QTimer.singleShot(0, expire)
                else:
                    viewer.setFramesPaused(True)
        except Exception:
            viewer.__dict__.pop("_pool_idle_since", None)
            viewer.__dict__.pop("_pool_held", None)
            self._note_failure()
            self._stats["rejected"] += 1
            return False

        bucket = self._bucket(kind, light)
        if len(bucket) >= MAX_IDLE_PER_BUCKET:
            oldest = bucket.pop(0)
            self._stats["evicted"] += 1
            self._safe_delete(oldest)
        bucket.append(viewer)
        # 为首个空闲页面启动计时，其他页面沿用同一计时器。
        self._schedule_idle_gc(min(1000, _IDLE_GC_DELAY_MS) if large else _IDLE_GC_DELAY_MS)
        self._stats["release"] += 1
        self._failures = 0
        if view_id and kind == "chat" and _IDLE_GC_ENABLED:
            retire = getattr(process, "retire_if_all_pooled", None)
            if retire is not None and retire(host):
                self._discard_host_pages(process)
        return True

    def _discard_host_pages(self, process) -> None:
        # 只移除该进程的空闲视图，插件和其他宿主沿用自己的回收期限。
        for key, bucket in tuple(self._idle.items()):
            for page in tuple(bucket):
                if page.__dict__.get("_process") is process:
                    bucket.remove(page)
                    self._stats["evicted"] += 1
                    self._safe_delete(page)
            if not bucket:
                del self._idle[key]
        if not self._idle:
            self._cancel_idle_gc()

    def clear(self) -> None:
        """清空池并销毁视图，每个 ServoView 负责释放自己的进程。"""
        self._cancel_idle_gc()
        viewers = [viewer for bucket in self._idle.values() for viewer in bucket]
        self._idle.clear()
        self._dispose_idle(viewers)

    def _dispose_idle(self, viewers) -> None:
        for viewer in viewers:
            self._safe_delete(viewer)

    # ── [MEM #26] 池内 idle 延迟清池 ────────────────────────────

    def _schedule_idle_gc(self, delay_ms: int = _IDLE_GC_DELAY_MS) -> None:
        """单个定时器守候最早到期的页面，新归还的视图不延长已有等待。"""
        if not _IDLE_GC_ENABLED:
            return
        host = self._ensure_host()
        if host is None:
            return
        timer = self._idle_gc_timer
        if timer is None or not self._is_alive(timer):
            timer = QTimer(host)
            timer.setSingleShot(True)
            timer.timeout.connect(self._idle_gc)
            self._idle_gc_timer = timer
        if not timer.isActive() or timer.remainingTime() > delay_ms:
            timer.start(delay_ms)

    def _cancel_idle_gc(self) -> None:
        """acquire 命中池时取消待执行的清池。"""
        timer = self._idle_gc_timer
        if timer is not None and self._is_alive(timer):
            timer.stop()

    def _idle_gc(self) -> None:
        """按各页面的归还时间释放，到最早剩余期限时再检查。"""
        self._cancel_idle_gc()
        now = time.time()
        expired = []
        next_delay = None
        for key, bucket in tuple(self._idle.items()):
            keep = []
            for viewer in bucket:
                since = viewer.__dict__.get("_pool_idle_since") or 0
                ttl = min(1.0, _IDLE_GC_DELAY_S) if viewer.__dict__.get("_pool_large_frame") else _IDLE_GC_DELAY_S
                remaining = ttl - (now - since)
                if remaining <= 0 or not math.isfinite(remaining) or not self._is_alive(viewer):
                    expired.append(viewer)
                else:
                    keep.append(viewer)
                    next_delay = remaining if next_delay is None else min(next_delay, remaining)
            if keep:
                bucket[:] = keep
            else:
                del self._idle[key]
        self._dispose_idle(expired)
        if next_delay is not None:
            # A test or a restored object can carry a timestamp slightly beyond
            # the current policy window.  Do not clamp that remaining interval
            # back to the policy value, or the page would be swept too early.
            self._schedule_idle_gc(max(1, math.ceil(next_delay * 1000)))

    # ── [O4] 池命中率周期日志 ──────────────────────────────────

    def _ensure_stats_timer(self) -> None:
        """只在应用事件循环可用时启动，计时器寿命与当前池一致。"""
        if not _STATS_LOG_ENABLED or self._stats_timer is not None:
            return
        try:
            from PyQt5.QtCore import QCoreApplication

            app = QCoreApplication.instance()
            if app is None:
                return
            timer = QTimer()
            app.aboutToQuit.connect(timer.stop)
            timer.setInterval(_STATS_LOG_INTERVAL_MS)  # >=60s，低频
            timer.timeout.connect(self._log_stats)
            timer.start()
            self._stats_timer = timer
        except Exception:
            self._stats_timer = None

    def _log_stats(self) -> None:
        """落一行池统计：字段与 stats() 一致，附 hit_rate 派生值。"""
        try:
            st = self.stats
            attempts = st["hit"] + st["miss"]
            hit_rate = round(st["hit"] / attempts, 4) if attempts else 0.0
            logger.info(
                "[WebViewPool] acquire={} hit={} miss={} release={} rejected={} evicted={} "
                "hit_rate={} idle_light={} idle_full={} idle_plugin={} enabled={} failures={}",
                st["acquire"],
                st["hit"],
                st["miss"],
                st["release"],
                st["rejected"],
                st["evicted"],
                hit_rate,
                self.size(True),
                self.size(False),
                self.size(kind="plugin"),
                self.enabled,
                self._failures,
            )
        except Exception:
            pass  # 观测日志不得反噬池主流程

    # ── 与 B4 强回收护栏的协同 ──────────────────────────────────────

    def pids(self) -> Set[int]:
        """返回空闲页面的宿主 PID 集合，供诊断工具读取。"""
        pids: Set[int] = set()
        for bucket in self._idle.values():
            for viewer in bucket:
                with contextlib.suppress(Exception):
                    pid = getattr(viewer, "_renderer_pid", 0) or 0
                    if pid > 0:
                        pids.add(pid)
        return pids

    def _ensure_host(self):
        """懒创建隐藏宿主：保持 native 资源存活，但绝不显示。"""
        if self._host is not None and self._is_alive(self._host):
            return self._host
        try:
            from PyQt5.QtWidgets import QWidget

            host = QWidget()
            host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            host.setWindowFlags(Qt.WindowType.Tool)
            host.resize(600, 400)
            self._host = host
            return host
        except Exception:
            self._note_failure()
            return None

    @staticmethod
    def _is_alive(widget) -> bool:
        try:
            return widget is not None and not sip.isdeleted(widget)
        except RuntimeError, TypeError:
            return False

    def _is_usable(self, viewer) -> bool:
        """viewer 是否还能复用：未销毁、page 仍在、渲染上下文未丢失。"""
        if not self._is_alive(viewer) or viewer.__dict__.get("_closed"):
            return False
        try:
            process = viewer.__dict__.get("_process")
            if process is not None or getattr(viewer, "_view_id", 0):
                if not self._is_alive(process) or process.retiring:
                    return False
            return viewer.page() is not None and not getattr(viewer, "_context_lost", False)
        except Exception:
            return False

    @staticmethod
    def _safe_delete(viewer) -> None:
        # 已归还的视图在隐藏宿主下等待析构，移出桶即可，无需另建顶层窗口。
        with contextlib.suppress(Exception):
            viewer.deleteLater()

    def _note_failure(self) -> None:
        self._failures += 1
