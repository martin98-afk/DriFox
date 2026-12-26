# -*- coding: utf-8 -*-
"""内存/生命周期治理 — 自 main_widget.py 尾部迁出（2026-09-29 拆分步骤 1）

职责：
- ``_is_sip_deleted``：PyQt C++ 对象销毁防御守卫
- GC 钩子（T9）：防抖触发全局渲染缓存清理 + Python 堆回收
- Servo 页面配额与内存压力下的离屏回收

所有权说明：可变全局 ``_global_rendered_pages`` / ``_gc_hook_pending`` 归本模块。
调用方必须以 ``memory_governor._global_rendered_pages`` 模块属性方式读写；
禁止 from-import 这两个名字（int 值拷贝会与真实计数脱钩，闸门/防抖失效）。
"""

import contextlib
import gc
import time

from loguru import logger

import sip


def _is_sip_deleted(obj) -> bool:
    """判断 PyQt 对象是否已被 C++ 侧销毁（防御 wrapped C/C++ object has been deleted）。

    destroyed 信号在 C++ 对象真正销毁时触发，此时 Python 侧的 self 仍存在但
    C++ 包装已失效，访问 self 的任何 Qt 属性都会抛 RuntimeError。
    用于 destroyed 回调 / 清理路径的入口守卫，静默返回 False 兜底。
    """
    try:
        return sip.isdeleted(obj)
    except Exception:
        return False


# GC 钩子（T9）：模块级防抖标志，150ms 内多次触发只执行一次。
_gc_hook_pending = False


# 配额按页面计数。共享宿主的多个页面各占一个名额。
_MAX_RENDERED_CARDS = 12
_global_rendered_pages = 0
_DPR_QUOTA_MIN = 6
_MAX_GLOBAL_RENDERED_PAGES = 32
_MIN_RENDERED_CARDS_PER_WINDOW = 6
_MIN_RENDERED_CARDS_PER_WINDOW_FLOOR = 3


def effective_render_quota(base: int = _MAX_RENDERED_CARDS, dpr: float = 1.0) -> int:
    """按本机 devicePixelRatio 收缩并发渲染页配额（纯函数，便于单测）。

    dpr ≤ 1 时返回 base（老机器 / 1080p@100% 行为完全不变）；
    dpr > 1 时按 1/dpr 收缩，但不低于 ``_DPR_QUOTA_MIN``。

    Args:
        base: 基准配额（默认 _MAX_RENDERED_CARDS=12）。
        dpr: 本机 devicePixelRatio；非法值（0/None/非数）按 1.0 处理。

    Returns:
        int: 本窗口的并发已渲染卡片上限。
    """
    try:
        dpr = float(dpr)
    except (TypeError, ValueError):
        dpr = 1.0
    if dpr <= 1.0:
        return base
    return max(_DPR_QUOTA_MIN, int(round(base / dpr)))


def _run_gc_hook():
    """GC 钩子执行体：清理全局渲染缓存 + 回收进程堆。

    由 _schedule_gc_hook 防抖合并后调用（150ms singleShot），
    全 try/except 吞异常，不影响主流程。
    """
    global _gc_hook_pending
    _gc_hook_pending = False
    try:
        from app.widgets.card_render_core import clear_global_render_cache

        clear_global_render_cache()
    except Exception:
        pass
    try:
        _compact_process_heap_after_cleanup()
    except Exception:
        pass


def _cleanup_global_lru_caches():
    """清理全局 LRU 缓存，释放旧会话渲染/估算占用的内存。

    在新建会话、切换会话时调用，避免缓存的 HTML 渲染结果和 token 估算值累积。
    """
    try:
        from app.widgets.card_render_core import clear_global_render_cache

        clear_global_render_cache()
    except Exception:
        pass
    try:
        from app.core.infra.token_estimator import clear_session_token_caches

        clear_session_token_caches()
    except (ImportError, AttributeError) as e:
        logger.warning(f"[memory_governor] token 估算缓存清理失败: {e}")
    try:
        from app.widgets.message_card import _render_tool_block_content

        _render_tool_block_content.cache_clear()
    except Exception:
        pass
    try:
        from app.widgets.render_helpers import invalidate_render_caches

        invalidate_render_caches()
    except Exception:
        pass
    # [E2-R] 图标缓存（utils._ICON_CACHE / provider_icons._ICON_CACHE）不再随会话清理：
    # 两者键空间均与会话无关（前者键=图标名且 QIcon 持主题感知 engine，后者键含
    # provider 名与主题位），切会话清掉只会导致图标重载；主题切换由键/engine 自行适配。


def _compact_process_heap_after_cleanup():
    """卡片清理后触发 gc，回收 Python 对象图（T11：移除失效的 HeapCompact/malloc_trim）。

    T10 实测：Python 3.14 下 ctypes.WinDLL("kernel32").HeapCompact 100% 抛
    access violation（被 except 吞掉），主线程高频路径（新建/切换/恢复会话、
    切换项目、undo）上制造无效异常开销；Linux malloc_trim 收益同样有限。
    故移除两者，保留 gc.collect() —— pymalloc arena 的归还由 CPython
    内存管理自行处理，gc 收集足够。

    [PERF] 全代 gc.collect() 在对象图大时实测 627ms 主线程冻结（主线程
    watchdog 日志实证）。改为分代 + 全代节流：
    - 默认 gc.collect(1) 只扫 gen0+gen1，毫秒级。会话切换/卡片清理产生的
      临时对象基本都在年轻代，这部分已覆盖。
    - 全代只在「累积 ≥_GC_FULL_EVERY_N 次且距上次全代 ≥_GC_FULL_MIN_INTERVAL_S」
      时做一次，负责跨代老对象。网页由窗口和空闲池按页面回收。
    """
    global _gc_partial_count, _last_gc_full_at
    _gc_partial_count += 1
    now = time.monotonic()
    if _gc_partial_count >= _GC_FULL_EVERY_N and now - _last_gc_full_at >= _GC_FULL_MIN_INTERVAL_S:
        _gc_partial_count = 0
        _last_gc_full_at = now
        gc.collect()
    else:
        gc.collect(1)


# [PERF] 全代 GC 节流参数：主线程 watchdog 实测单次全代 627ms。
# 每 8 次清理尝试 + 至少 120s 间隔才做一次全代，其余只收年轻代。
_GC_FULL_EVERY_N = 8
_GC_FULL_MIN_INTERVAL_S = 120.0
_gc_partial_count = 0
_last_gc_full_at = 0.0


def freeze_startup_objects() -> int:
    """把启动期常驻对象移入永久代，缩短后续全代 GC 的扫描量。

    动机（benchmarks/bench_gc_cost.py 实测）：全代 ``gc.collect()`` 的成本
    与**扫描对象数**成正比。本仓启动完成后对象图 13 万级，全代 10.8ms；
    用户长时间使用后对象图到百万级，实测主线程阻塞 524ms
    （2026-12-13 03:00:15 watchdog，栈顶 ``gc.collect()``）。

    ``gc.freeze()`` 把**当前所有对象**移入永久代，之后的全代回收不再遍历
    它们。启动期对象（模块、类、单例、常量表）本就活到进程结束，把它们
    排除出扫描范围是纯收益：探针实测 13 万常驻对象移出后，同样规模运行期
    对象的全代成本 10.8ms → 0.8ms（13.5×）。

    时机约束：必须**晚于**主窗首帧 + 一次全代回收。太早会把启动期临时对象
    （配置解析中间结果、一次性 dict）也冻进永久代，变成真泄漏。调用方用
    延迟定时器（见 main.py）保证这一点。

    返回移出的对象数（0 表示 gc.freeze 不可用）。
    """
    if not hasattr(gc, "freeze"):
        return 0
    gc.collect()  # 先回收启动期临时对象，剩下的才是真正常驻的
    # 直接读永久代计数，避免为了日志在主线程枚举整个对象图两次。
    before = gc.get_freeze_count()
    gc.freeze()
    return max(0, gc.get_freeze_count() - before)

# 主进程或网页宿主承压时按页释放，受保护的批次由聊天窗口判断。
# macOS 按 phys_footprint 判断以覆盖 Servo 的 Metal / IOSurface 图形内存。
# 其它平台的采样器会退回 RSS。阈值均为软回收起点，不会终止进程。
_MAIN_MEMORY_GATE_SOFT_MB = 1200
RENDERER_MEMORY_GATE_SOFT_MB = 800
_MAX_PRESSURE_BATCHES = 12


def _gate_soft_unload(host, active: bool) -> int:
    """软阈动作：温和卸载离屏远批（卸 UI 保数据，不 kill、不误伤）。

    距可视区 < min_offscreen（活跃窗 4 批、非活跃窗 2 批）的批次绝不卸。
    """
    min_off = 4 if active else 2
    batch_cards = getattr(host, "_batch_cards", None) or []
    if not batch_cards:
        return 0
    viewport = host._resolve_viewport_range()
    cands = []
    for idx, cards in enumerate(batch_cards):
        if not cards or host._batch_must_stay_loaded(idx):
            continue
        dist = host._batch_distance(idx, viewport)
        if dist >= min_off:
            cands.append((dist, idx))
    cands.sort(reverse=True)  # 最远的先卸
    done = 0
    for _, idx in cands[:_MAX_PRESSURE_BATCHES]:
        try:
            host._unload_batch(idx)  # 保数据：只卸 UI，_message_batch 原样保留
            if not batch_cards[idx]:
                done += 1
        except Exception:
            continue
    return done


def enforce_renderer_rss_gate(host, active: bool) -> None:
    """单个宿主的检查入口。"""
    enforce_renderer_pressure_for_windows(((host, active),))


def enforce_renderer_pressure_for_windows(targets) -> None:
    """每轮只采样一次，超限时才遍历各窗口，并统一清空闲渲染器池。"""
    from app.core.infra.rss_sampler import rss_sampler
    from app.widgets.webview_pool import WebViewPool

    main_mb, web_mb = rss_sampler.cached_pressure_totals()
    if main_mb < _MAIN_MEMORY_GATE_SOFT_MB and web_mb < RENDERER_MEMORY_GATE_SOFT_MB:
        return
    for host, active in targets:
        if not _is_sip_deleted(host):
            _gate_soft_unload(host, active)
    WebViewPool.get_instance().clear()
