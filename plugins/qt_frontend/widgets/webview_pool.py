"""聊天网页复用池。按聊天面板和骨架种类取回空闲页面，超容或到期后释放。
Servo 视图的销毁负责释放其页面，共享宿主在最后一页销毁后退出。
"""

import contextlib
import math
import os
import time
from typing import Dict, List, Optional, Set

from PyQt5.QtCore import QTimer, Qt
from loguru import logger


def _load_max_idle_per_bucket() -> int:
    """[A3-3] 池容量实验开关：DRIFOX_POOL_MAX_IDLE（1/2/4/6 churn 对比用）。

    容量上限 2/桶；实测稳态常驻 1 个（light 桶 welcome viewer），
    full 桶常态 0 —— 收益估算勿按「viewer 数 × 常量」线性外推。
    非法值 / 缺失 / <1 回退 2 —— 与 fd440524f 逐字节等价。
    注意：import 期读取固化，进程内不热变（实验按进程设 env 启动）。
    """
    try:
        v = int(os.environ.get("DRIFOX_POOL_MAX_IDLE", ""))
        if v >= 1:
            return v
    except ValueError:
        pass
    return 2

try:  # 仅用于剔除已销毁对象，缺失时退化为不清理
    import sip
except Exception:  # pragma: no cover
    sip = None

# 每个桶（light / full）保留的空闲 viewer 上限。
# 空闲 Servo 页面仍占用内存，直接占用内存，不宜过大；
# 2 个足以覆盖上下滚动时的一进一出（顺/逆序各一次）。
# [MEM] 4 → 2：每桶 4 个 = 两桶共 8 个常驻 renderer（实测每个 renderer 常驻
# 50MB 起，高分屏上还挂着页面级 JS 堆），而滚动方向的复用需求本来就只有
# 「一进一出」两次 —— 多的那 4 个是纯内存成本。命中率下降时退化为新建实例，
# 有 100-500ms 代价（见模块头），但只发生在快速来回滚动时。
MAX_IDLE_PER_BUCKET = _load_max_idle_per_bucket()

# 连续失败多少次后整池停用（防止在异常环境里反复做无效尝试）
MAX_CONSECUTIVE_FAILURES = 3

def _load_idle_gc_enabled() -> bool:
    """[MEM #26] 池内 idle renderer 延迟清池总开关：DRIFOX_WEBVIEW_POOL_IDLE_GC。

    背景：关 tab 后 viewer 入池保活，池内 renderer 进程（单个 65~217MB）
    原本只有关闭最后一个 tab 才清池 → 「关闭对话后内存不回落」。开时，
    release 入池后挂延迟单发 QTimer，到点仍无复用则 clear() 清池。

    默认开；设 0/false/no（不分大小写）关闭 → 完全回现状（不清池）。
    import 期读取固化，进程内不热变（实验按进程设 env 启动），
    与 _load_max_idle_per_bucket 同一先例。
    """
    raw = os.environ.get("DRIFOX_WEBVIEW_POOL_IDLE_GC", "")
    return raw.strip().lower() not in ("0", "false", "no")

# import 期固化（与 MAX_IDLE_PER_BUCKET 同一先例）
_IDLE_GC_ENABLED = _load_idle_gc_enabled()

def _idle_gc_enabled() -> bool:
    return _IDLE_GC_ENABLED

def _load_idle_gc_delay_ms() -> int:
    """Return the short default lifetime for an unused Servo page.

    A pooled page still owns a Servo WebView and its DOM/JS/rendering state.  A
    long cache lifetime therefore keeps the shared host's working set high even
    after the message card has left the UI.  Keep a small reuse window for fast
    scroll-back, while making reclamation prompt by default.
    """
    raw = os.environ.get("DRIFOX_WEBVIEW_POOL_IDLE_SECONDS", "5")
    try:
        seconds = float(raw)
        if not math.isfinite(seconds):
            raise ValueError
    except (OverflowError, ValueError):
        seconds = 5.0
    # 配置上限为 300 秒，先按秒限制范围，再换算成 Qt 定时器的毫秒。
    return int(max(0, min(300, seconds)) * 1000)


# The old value was 180s.  That made a hidden tab retain renderer pages for
# minutes and was the main reason Windows working set appeared to only grow.
_IDLE_GC_DELAY_MS = _load_idle_gc_delay_ms()
_IDLE_GC_DELAY_S = _IDLE_GC_DELAY_MS / 1000.0

# [O4] 池命中率周期日志：60s 一行 INFO（字段与 stats() 一致 + hit_rate 派生值）。
_STATS_LOG_INTERVAL_MS = 60_000


def _load_stats_log_enabled() -> bool:
    """[O4] 周期统计日志开关：DRIFOX_WEBVIEW_POOL_STATS=0/false/no 关闭（默认开）。

    60s 一行的量级远低于日志轮转阈值，默认开以便线上直接观察池命中率；
    需要安静时可即时用 env 关闭。与 _load_idle_gc_enabled 同一先例：
    import 期读取固化，进程内不热变。
    """
    raw = os.environ.get("DRIFOX_WEBVIEW_POOL_STATS", "")
    return raw.strip().lower() not in ("0", "false", "no")


_STATS_LOG_ENABLED = _load_stats_log_enabled()

# 总开关：出现问题时可在运行时整体关闭，回退到"每次新建"的既有行为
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
        # [O4] 池命中率周期日志 QTimer（挂 QCoreApplication，见 _ensure_stats_timer）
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
        return len(self._bucket(kind, light))

    def _bucket(self, kind: str, light: bool) -> List:
        return self._idle.setdefault((kind, bool(light)), [])

    @staticmethod
    def _matches_owner(viewer, chat_owner):
        if not getattr(viewer, "_view_id", 0):
            return chat_owner is None
        process = getattr(chat_owner, "_chat_servo_process", None)
        return process is not None and getattr(viewer, "_process", None) is process

    def can_reuse_chat(self, chat_owner, *, allow_raster=False):
        return any(
            (allow_raster or not viewer.__dict__.get("_raster_canvas"))
            and self._matches_owner(viewer, chat_owner) and self._is_usable(viewer)
            for viewer in self._bucket("chat", False)
        )

    # ── 借出 / 归还 ─────────────────────────────────────────────────

    def acquire(self, light: bool = False, *, chat_owner=None, kind: str = "chat", allow_raster=False):
        """从池里取一个可复用的 viewer；没有则返回 None（调用方新建）。"""
        if not self.enabled:
            return None
        self._ensure_stats_timer()
        self._stats["acquire"] += 1
        bucket = self._bucket(kind, light)
        for viewer in list(bucket):
            if not allow_raster and viewer.__dict__.get("_raster_canvas"):
                continue
            if not self._matches_owner(viewer, chat_owner):
                continue
            bucket.remove(viewer)
            if not self._is_usable(viewer):
                self._stats["evicted"] += 1
                self._safe_delete(viewer)
                continue
            self._failures = 0
            self._stats["hit"] += 1
            # perf(memory): 取用即复位回收抑制标志（兜底）——正常时序中置位后
            # kill 成功的实例走上方 evict 分支销毁、kill 失败的已回滚，此处覆盖
            # 未来新增置位路径遗漏回滚的情况，保证复用行为与未回收实例一致
            viewer.__dict__.pop("_transfer_in_pool", None)
            viewer.__dict__.pop("_pool_idle_since", None)
            viewer._heal_suppressed = False
            # [R2 #13] 新卡接管时通道开关重评（同 reset_for_reuse 归还路径，此处
            # 兜底覆盖池外遗留置 False 的情况）。惰性 import：本模块被启动链
            # （memory_governor 等）惰性引用，顶层引 card_viewers 会连带重模块。
            # 插件池没有卡片通道开关，跳过。
            if kind == "chat":
                from .card_viewers import _render_v2_enabled
                viewer._render_v2 = _render_v2_enabled()
            # 空闲窗口内重开 tab 取走 viewer → 取消清池，保留复用收益
            # 仅全池取空才取消；其他桶或本桶剩余页面仍需到期释放。
            if not any(self._idle.values()):
                self._cancel_idle_gc()
            return viewer
        self._stats["miss"] += 1
        return None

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
        process = getattr(chat_owner, "_chat_servo_process", None)
        view_id = getattr(viewer, "_view_id", 0)
        if view_id and chat_owner is not None and getattr(viewer, "_process", None) is not process:
            self._stats["rejected"] += 1
            return False
        bucket = self._bucket(kind, light)
        try:
            host = self._ensure_host()
            if host is None:
                return False
            viewer.setParent(host)
            viewer.setUpdatesEnabled(False)
            # 按本页归还时间计算到期时间。
            viewer._pool_idle_since = time.time()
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
        except RuntimeError:
            self._note_failure()
            self._stats["rejected"] += 1
            return False
        except Exception:
            # 兜底：任何非预期异常都不让池化影响主流程
            self._note_failure()
            self._stats["rejected"] += 1
            return False

        if len(bucket) >= MAX_IDLE_PER_BUCKET:
            oldest = bucket.pop(0)
            self._stats["evicted"] += 1
            self._safe_delete(oldest)
        bucket.append(viewer)
        # 为首个空闲页面启动计时，其他页面沿用同一计时器。
        self._schedule_idle_gc()
        self._stats["release"] += 1
        self._failures = 0
        if view_id and kind == "chat" and _idle_gc_enabled():
            retire = getattr(process, "retire_if_all_pooled", None)
            if retire is not None and retire(host):
                self._discard_host_pages(process)
        return True

    def _discard_host_pages(self, process) -> None:
        # 只移除该进程的空闲视图，插件和其他宿主沿用自己的回收期限。
        for bucket in self._idle.values():
            for page in list(bucket):
                if getattr(page, "_process", None) is process:
                    bucket.remove(page)
                    self._stats["evicted"] += 1
                    self._safe_delete(page)
        if not any(self._idle.values()):
            self._cancel_idle_gc()

    def clear(self) -> None:
        """清空池并销毁视图，每个 ServoView 负责释放自己的进程。"""
        self._cancel_idle_gc()
        viewers = [viewer for bucket in self._idle.values() for viewer in bucket]
        for bucket in self._idle.values():
            bucket.clear()
        self._dispose_idle(viewers)

    def _dispose_idle(self, viewers) -> None:
        for viewer in viewers:
            self._safe_delete(viewer)

    # ── [MEM #26] 池内 idle 延迟清池 ────────────────────────────

    def _schedule_idle_gc(self, delay_ms: int = _IDLE_GC_DELAY_MS) -> None:
        """单个定时器守候最早到期的页面，新归还的视图不延长已有等待。"""
        if not _idle_gc_enabled():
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
        if not timer.isActive():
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
        for bucket in self._idle.values():
            keep = []
            for viewer in bucket:
                since = getattr(viewer, "_pool_idle_since", 0) or 0
                remaining = _IDLE_GC_DELAY_S - (now - since)
                if remaining <= 0:
                    expired.append(viewer)
                else:
                    keep.append(viewer)
                    next_delay = remaining if next_delay is None else min(next_delay, remaining)
            bucket[:] = keep
        self._dispose_idle(expired)
        if next_delay is not None:
            # A test or a restored object can carry a timestamp slightly beyond
            # the current policy window.  Do not clamp that remaining interval
            # back to the policy value, or the page would be swept too early.
            self._schedule_idle_gc(max(1, math.ceil(next_delay * 1000)))

    # ── [O4] 池命中率周期日志 ──────────────────────────────────

    def _ensure_stats_timer(self) -> None:
        """首次使用时启动 60s 周期统计日志。

        QTimer 挂 ``QCoreApplication.instance()``：本类非 QObject，self 挂不了；
        app 与进程同生命周期，timer 随 app 销毁，无需显式 stop/deleteLater。
        无事件循环（早于 QApplication / 纯脚本）时静默跳过，下次 acquire 再试。
        """
        if not _STATS_LOG_ENABLED or self._stats_timer is not None:
            return
        try:
            from PyQt5.QtCore import QCoreApplication

            app = QCoreApplication.instance()
            if app is None:
                return
            timer = QTimer(app)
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
                st["acquire"], st["hit"], st["miss"], st["release"],
                st["rejected"], st["evicted"], hit_rate,
                self.size(True), self.size(False), self.size(kind="plugin"), self.enabled, self._failures,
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
            host.setAttribute(Qt.WA_DontShowOnScreen, True)
            host.setWindowFlags(Qt.Tool)
            host.resize(600, 400)
            self._host = host
            return host
        except Exception:
            self._note_failure()
            return None

    @staticmethod
    def _is_alive(widget) -> bool:
        if widget is None:
            return False
        if sip is not None:
            try:
                if sip.isdeleted(widget):
                    return False
            except Exception:
                return False
        return True

    def _is_usable(self, viewer) -> bool:
        """viewer 是否还能复用：未销毁、page 仍在、渲染上下文未丢失。"""
        if not self._is_alive(viewer):
            return False
        try:
            if getattr(viewer, "_view_id", 0) and (not self._is_alive(viewer._process) or viewer._process.retiring):
                return False
            if viewer.page() is None:
                return False
            if getattr(viewer, "_context_lost", False):
                return False
        except RuntimeError:
            return False
        except Exception:
            return False
        return True

    @staticmethod
    def _safe_delete(viewer) -> None:
        # 已归还的视图在隐藏宿主下等待析构，移出桶即可，无需另建顶层窗口。
        with contextlib.suppress(Exception):
            viewer.deleteLater()

    def _note_failure(self) -> None:
        self._failures += 1
