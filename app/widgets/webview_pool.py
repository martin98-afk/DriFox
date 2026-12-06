"""CodeWebViewer 复用池（方案 A：WebView 池化）。

为什么需要它
------------
既有 B4 层（``MainWidget._recycle_lru_batches`` / ``_unload_batch``）已经能把
离屏批次的 UI 卸载掉，把并发 WebEngine 页数压在配额内。但它卸载的方式是
``delete_widgets_from_layout(..., call_cleanup=True)`` —— **销毁**
``QWebEngineView``。用户上滚回去时，批次要重建卡片并重新创建一个
``CodeWebViewer``，代价是：

* 一次 Chromium renderer 进程/上下文初始化（项目注释记录的量级 100–500ms 主线程占用）；
* 骨架 HTML 重新注入 + 全量渲染；
* 视觉上闪一下（用户描述的「重新加载一下」）。

池化把这步改成「摘下来 → 放池里 → 需要时直接复用实例」，
**renderer 进程与已初始化的 WebContents 保留，只换父对象与内容**。

设计要点
--------
* **分桶**：welcome 卡片用 light 骨架（无 echarts CDN），与常规骨架不能混用，
  按 ``light`` 分成两个桶。
* **隐藏宿主**：归还的 viewer 挂到一个 ``WA_DontShowOnScreen`` 的宿主上，
  保持 native 资源存活但绝不映射到屏幕（避免幽灵窗口，这是项目里踩过的坑）。
* **异常自愈**：任何一步 RuntimeError / C++ 对象已删除，都丢弃该 viewer 并
  回退到「新建」；连续失败达到阈值则整池停用，绝不因为池化引入崩溃。
* **与 B4 协同**：池中 viewer 的 renderer 进程仍占用内存且随时会被复用，
  因此通过 :meth:`pids` 暴露给 ``_pid_still_in_use`` 护栏，避免被强回收误杀。
"""

import contextlib
import math
import os
import time
from typing import Dict, List, Optional, Set

from PySide6.QtCore import QTimer, Qt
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
    import shiboken6 as sip
except Exception:  # pragma: no cover
    sip = None

# 每个桶（light / full）保留的空闲 viewer 上限。
# 这是"常驻但不显示"的 Chromium 实例，直接占用内存，不宜过大；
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
    release 入池后挂 180s 延迟单发 QTimer，到点仍无复用则 clear() 清池。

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

# 页面复用窗口：每个 viewer 自归还起可等待 180s。
# [#R3/#11c] 30s → 180s：池心跳实测 94% 采样两桶皆空，命中率 9% 不是取不到
# 而是没货——30s 比实测 acquire 间隔（60~120s）还短，归还的 viewer 在下次
# 取用前就被 _idle_gc → clear() 清掉（67 次归还中 22 次如此）。180s 覆盖
# 该间隔；代价=关 tab 后最长 180s 才回收 renderer，容量仍 2 不新增实例。
_IDLE_GC_DELAY_MS = 180_000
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
        self._idle: Dict[bool, List] = {True: [], False: []}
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

    def size(self, light: bool = False) -> int:
        return len(self._idle.setdefault(bool(light), []))

    # ── 借出 / 归还 ─────────────────────────────────────────────────

    def acquire(self, light: bool = False):
        """从池里取一个可复用的 viewer；没有则返回 None（调用方新建）。"""
        if not self.enabled:
            return None
        self._ensure_stats_timer()
        self._stats["acquire"] += 1
        bucket = self._idle.setdefault(bool(light), [])
        while bucket:
            viewer = bucket.pop(0)
            if not self._is_usable(viewer):
                self._stats["evicted"] += 1
                self._safe_delete(viewer)
                continue
            self._failures = 0
            self._stats["hit"] += 1
            # perf(memory): 取用即复位回收抑制标志（兜底）——正常时序中置位后
            # kill 成功的实例走上方 evict 分支销毁、kill 失败的已回滚，此处覆盖
            # 未来新增置位路径遗漏回滚的情况，保证复用行为与未回收实例一致
            viewer._heal_suppressed = False
            # [R2 #13] 新卡接管时通道开关重评（同 reset_for_reuse 归还路径，此处
            # 兜底覆盖池外遗留置 False 的情况）。惰性 import：本模块被启动链
            # （memory_governor 等）惰性引用，顶层引 card_viewers 会连带重模块。
            from app.widgets.card_viewers import _render_v2_enabled
            viewer._render_v2 = _render_v2_enabled()
            # perf: #26 180s 窗口内重开 tab 取走 viewer → 取消清池，保留复用收益
            # 仅全池取空才取消；其他桶或本桶剩余页面仍需到期释放。
            if not any(self._idle.values()):
                self._cancel_idle_gc()
            return viewer
        self._stats["miss"] += 1
        return None

    def release(self, viewer, light: bool = False) -> bool:
        """归还一个 viewer 到池。返回是否成功入池（失败则调用方负责销毁）。"""
        if viewer is None:
            return False
        if not self.enabled or not self._is_usable(viewer):
            self._stats["rejected"] += 1
            return False
        bucket = self._idle.setdefault(bool(light), [])
        try:
            host = self._ensure_host()
            if host is None:
                return False
            viewer.setParent(host)
            viewer.setUpdatesEnabled(False)
            # T31 空闲回收的判据（_idle_pool_pids 读它）。不打点会让兜底把刚
            # 归还的 viewer 判成「已空闲 421s」→ 池内 renderer 立即被误杀。
            viewer._pool_idle_since = time.time()
            # 复位为"干净实例"：清空文档与卡片相关状态，避免复用时残留旧内容
            viewer.reset_for_reuse()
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
        return True

    def clear(self) -> None:
        """清空并销毁所有池中 viewer（退出 / 主题全局刷新等场景）。

        perf(memory) I2 点位②：销毁前把 viewer 持有的 renderer pid 移交活窗口
        卸载记账（_register_unloaded_pid，复用其按 pid 去重与背压）。此前 clear
        只 deleteLater，进程退出依赖 Chromium 内部回收；池内 pid 只在「viewer
        在池」时被 T31 的 _idle_pool_pids 覆盖，clear 后 pid 离开所有候选域——
        进程若未随对象销毁退出，~60MB 滞留无兜底。移交后 T31 按记账 ts 兜底
        （idx=-1 → 批次视为已裁掉=足够远，允许回收），回收窗口 60s~285s → ~65s。
        复用安全性：移交 pid 若被新卡片共享复用，T31/闸门 kill 前的
        _pid_still_in_use 卡片护栏命中跳过，不会误杀在用 renderer。
        """
        self._cancel_idle_gc()
        viewers = [viewer for bucket in self._idle.values() for viewer in bucket]
        for bucket in self._idle.values():
            bucket.clear()
        self._dispose_idle(viewers)

    def _dispose_idle(self, viewers) -> None:
        handover = []
        for viewer in viewers:
            try:
                pid = int(viewer.__dict__.get("_renderer_pid", 0) or 0)
            except Exception:
                pid = 0
            if pid > 0:
                handover.append(pid)
            self._safe_delete(viewer)
        if handover:
            self._handover_pids_to_ledger(handover)

    @staticmethod
    def _handover_pids_to_ledger(pids: List[int]) -> None:
        """把池 clear 后仍存活的 renderer pid 登记进一个活窗口的卸载记账。

        登记一个窗口即够：T31 回收拍（45s）按窗口逐个执行，任一窗口的
        记账都会被兜底扫描。无活窗口（退出期）静默跳过——进程即将结束，
        记账无意义。异常全兜底，不得反噬 clear 主流程。
        """
        try:
            from app.core.infra import window_registry

            for win in window_registry.alive_window_instances():
                register = getattr(win, "_register_unloaded_pid", None)
                if register is None:
                    continue
                now = time.time()
                for pid in pids:
                    try:
                        register(pid, now, -1)
                    except Exception:
                        pass
                return
        except Exception:
            pass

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
        """acquire 命中池时取消待执行的清池（180s 内重开 tab 的场景）。"""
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
            self._schedule_idle_gc(max(1, min(_IDLE_GC_DELAY_MS, math.ceil(next_delay * 1000))))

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
            from PySide6.QtCore import QCoreApplication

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
                "hit_rate={} idle_light={} idle_full={} enabled={} failures={}",
                st["acquire"], st["hit"], st["miss"], st["release"],
                st["rejected"], st["evicted"], hit_rate,
                self.size(True), self.size(False), self.enabled, self._failures,
            )
        except Exception:
            pass  # 观测日志不得反噬池主流程

    # ── 与 B4 强回收护栏的协同 ──────────────────────────────────────

    def pids(self) -> Set[int]:
        """池中 viewer 当前占用的 renderer PID 集合。

        B4 强回收在 kill 离屏 renderer 前会调用 ``_pid_still_in_use``。
        池中 viewer 虽然不属于任何卡片，但其 renderer 仍在用，
        必须被视为"在用"，否则会被 kill → 复用时出现白屏。
        """
        pids: Set[int] = set()
        for bucket in self._idle.values():
            for viewer in bucket:
                with contextlib.suppress(Exception):
                    pid = getattr(viewer, "_renderer_pid", 0) or 0
                    if pid > 0:
                        pids.add(pid)
        return pids

    # ── [MEM] 与 T31/RSS 闸门回收的协同：pid 反查 ─────────────

    def viewer_for_pid(self, pid: int):
        """按 renderer PID 反查池内 viewer（memory_governor kill 前置抑制用）。

        回收池内候选时需先在 viewer 上置 _heal_suppressed，阻断 renderCrashed
        自愈链把刚 kill 的 renderer 重建回来（P1-1）。池内无此 pid 返回 None
        （记账条目的 viewer 可能已被 evict 销毁，属正常）。
        """
        for bucket in self._idle.values():
            for viewer in bucket:
                try:
                    # __dict__.get：getattr 读缺失属性会触发 sip 直构实例检查
                    if int(viewer.__dict__.get("_renderer_pid", 0) or 0) == pid:
                        return viewer
                except Exception:
                    continue
        return None

    # ── 内部 ────────────────────────────────────────────────────────

    def _ensure_host(self):
        """懒创建隐藏宿主：保持 native 资源存活，但绝不显示。"""
        if self._host is not None and self._is_alive(self._host):
            return self._host
        try:
            from PySide6.QtWidgets import QWidget

            host = QWidget()
            # WA_DontShowOnScreen：窗口资源会被创建（native surface 保留），
            # 但不会映射到屏幕 —— 既不弹幽灵窗口，也不会因父链不可见
            # 导致 Chromium 弹出独立原生窗口。
            host.setAttribute(Qt.WA_DontShowOnScreen, True)
            host.setWindowFlags(Qt.Tool)
            host.resize(600, 400)  # 有效几何：避免 0 尺寸下 Chromium 视口塌陷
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
                if not sip.isValid(widget):
                    return False
            except Exception:
                return False
        return True

    def _is_usable(self, viewer) -> bool:
        """viewer 是否还能复用：未销毁、page 仍在、渲染上下文未丢失。"""
        if not self._is_alive(viewer):
            return False
        try:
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
