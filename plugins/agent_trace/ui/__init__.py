# -*- coding: utf-8 -*-
"""agent_trace UI 入口。

注册 UI 组件：

1. **full 容器浮动卡** (`register_floating_card`)
   - card_id = ``agent_trace``
   - container = ``full``
   - default_visible = False
   - 自动注册 ``/agent_trace`` 命令
   - metadata.primary_entry = titlebar tab「轨迹」（一处注册、多处分发：
     框架自动派生常驻 tab + 卡绑定回调，无需手写 on_click 样板；
     懒创建 / 可见性检查 / 宿主解析由 ``_make_card_tab_callback`` 单点处理，
     **不能**用 ``card_manager.show_card``：它不创建实例，首次点击会静默失败）

2. **消息卡片页脚信息项** (`register_footer_stat`)：会话平均吞吐量

热重载兼容：清理 ``ui_plugin_agent_trace.*`` 旧子模块。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Dict, List

from loguru import logger

# 卡片 ID：titlebar tab（primary_entry 派生）与浮动卡共用同一命名空间
CARD_ID = "agent_trace"


def _plugin_icons_dir() -> str:
    """返回 ``icons/`` 资源目录的绝对字符串（主程序读取 SVG 用）。"""
    here = Path(__file__).resolve().parent
    return str(here.parent / "icons")


# ── [T4-5] 流式 token 累加器 ────────────────────────────────────────
# 宿主每拍只给增量片段，这里累加得到「本流累计 token」。
# key = (round_index, message_index)：同一轮同一条消息一个累加槽。
# 自愈：gen_s 回退（新一轮开始，宿主复位为 0）时自动重置，无需宿主通知。
# 上限保护：条目超 _STREAM_ACC_MAX 整体清空（极端多轮会话）。
_STREAM_TOKEN_ACC: dict = {}
_STREAM_ACC_MAX = 256


def _acc_key(ctx) -> tuple:
    # window_id 必须进 key：多窗口同时流式时 (round_index, message_index) 会撞，
    # 两个窗口互相累加 / 用对方的 gen_s 触发「新一轮」重置 → token 归零，
    # 页脚在该卡片上整段消失（且数值可能被另一窗口带偏）。
    return (ctx.get("window_id"), ctx.get("round_index"), ctx.get("message_index"))


def _stream_token_acc(ctx) -> int:
    return _STREAM_TOKEN_ACC.get(_acc_key(ctx), (0.0, 0))[1]


def _reset_stream_token_acc(ctx) -> None:
    _STREAM_TOKEN_ACC.pop(_acc_key(ctx), None)


def _accum_stream_tokens(ctx, delta: str, gen_s: float) -> int:
    """累加增量片段的 token 数，返回本流累计 token。

    gen_s 比上次小 = 新一轮（宿主已复位 live_gen_s）→ 丢弃旧累加值。
    """
    from .trace_models import estimate_tokens_text

    key = _acc_key(ctx)
    last_gen, total = _STREAM_TOKEN_ACC.get(key, (0.0, 0))
    if gen_s < last_gen:
        total = 0  # 新一轮
    if delta:
        total += estimate_tokens_text(delta)
    if len(_STREAM_TOKEN_ACC) >= _STREAM_ACC_MAX:
        _STREAM_TOKEN_ACC.clear()
    _STREAM_TOKEN_ACC[key] = (gen_s, total)
    return total


def _footer_avg_throughput(ctx) -> dict | None:
    """页脚信息项回调：流式期间显示本条回复的实时吞吐量，回合落定后显示会话平均。

    口径对齐 detail_panel 统计页：生成秒 = 总时长 − 首 token 延迟；
    吞吐量 = 输出 token ÷ 生成秒。

    - 流式期间：token 用 ``estimate_tokens_text``（与轨迹卡 Tokens 列同源的
      tiktoken/cl100k 估算，中文约 1.2 token/字，不是 chars÷4），时间取宿主给的
      ``live_gen_s``（**累计出字时间**，已排除工具执行 / 长等待空档）→ 当前这条
      流的最近一次采样值；起步 0.3s 内不显示，避免首字抖动。
    - 回合落定 / 历史会话加载：统一从 collector 投影**逐条**聚合，
      Σ每条输出 token ÷ Σ每条生成秒（生成秒 = 该次 LLM 调用耗时 − 其 TTFT）。

      ⚠️ 不能用宿主卡片给的 ``elapsed`` + ``token_usage.output`` 直接相除：
      加载历史会话时 ``_restore_meta_from_batch`` 取的 ``elapsed`` 是**整轮墙钟**
      （含全部工具迭代），``token_usage.output`` 只是**最后一次** API 调用的输出，
      分子取末次、分母取整轮 → 实测偏差达百倍量级（真实样本 603 tok ÷ 1584 s
      = 0.38 tok/s，同期 per-call 口径是 42 tok/s），页脚长期显示 0~2 tok/s。
      per-call 的 ``elapsed_ms`` / ``ttft_ms`` 由 worker 逐条落盘在 assistant 消息上
      （历史会话同样有），collector 投影时已回填进 ``rec.meta``，才是同源数据。
    """
    try:
        from .trace_models import estimate_tokens_text

        if bool(ctx.get("streaming")):
            # [T4-5] 增量编码：host 每拍只给「上次采样以来的新增片段」
            # (live_text_delta)，这里累加增量 token，避免每拍对整段
            # （可达数万字）重新 tiktoken —— 耗时随流式长度线性增长。
            # live_text 保留原语义，未消费 delta 的宿主版本自动回落全量。
            delta = ctx.get("live_text_delta")
            if delta is None:
                delta = ctx.get("live_text") or ""  # 兼容：老宿主无 delta
                _reset_stream_token_acc(ctx)
            gen_s = float(ctx.get("live_gen_s") or 0.0)
            if not delta and not _stream_token_acc(ctx):
                return None
            if gen_s < 0.3:
                return None
            tokens = _accum_stream_tokens(ctx, delta, gen_s)
            if tokens <= 0:
                return None
            tps = tokens / gen_s
            return {
                "text": f"{_fmt_tps(tps)} tok/s",
                "color": _tps_color(tps),
                "tooltip": "当前这条回复的实时吞吐量（估算 token ÷ 累计出字秒数，已排除工具执行空档）",
            }

        agg = _aggregate_records(ctx)
        if agg is None:
            return None
        total_tokens, total_gen_s, rounds = agg
        tps = total_tokens / total_gen_s
        return {
            "text": f"{_fmt_tps(tps)} tok/s",
            "color": _tps_color(tps),
            "tooltip": f"本会话 {rounds} 次调用平均吞吐量（Σ输出 token ÷ Σ生成秒）",
        }
    except Exception as e:  # noqa: BLE001 — 页脚回调异常不能影响消息渲染
        logger.debug(f"[agent_trace] footer 吞吐量计算失败: {e}")
        return None


# 会话级轮次累加表已移除（2026-09-17）：
# 旧实现把宿主卡片的 ``elapsed``（整轮墙钟）与 ``token_usage.output``（末次调用输出）
# 当同一次调用相加，历史会话加载回填时分子分母跨调用串口径，实测偏差百倍；
# 且真实落定路径的 ``set_meta_info`` 不带 output，累加表只会装脏数据、永不被修正。
# 现统一走 ``_aggregate_records``（collector 逐条 per-call 口径）。

# 会话重投影节流表：(window_id, 目标 session_id) -> 上次尝试时刻。
# 只用于「投影落后于会话切换」这一种情况，防止每张卡片构建都触发全量投影。
_REPROJECT_GUARD: "Dict[tuple, float]" = {}
_REPROJECT_GUARD_WINDOW_S = 5.0


def _aggregate_records(ctx):
    """从 collector 投影聚合 (Σ输出 token, Σ生成秒, 调用次数)。

    逐条 assistant 取**同一次调用**的同源字段：token 用 ``rec.tokens``
    （有真实 usage 取 output，否则文本估算），耗时用 ``rec.meta["elapsed_ms"]``
    （单次 LLM 调用）减 ``rec.meta["ttft_ms"]``。两者都由 worker 逐条落盘在
    assistant 消息上（历史会话同样具备），不存在跨调用串口径。

    ⚠️ 缺 ``ttft_ms`` 的记录**整条不计入**（2026-11-01 真实 bug）：
    ``elapsed_ms`` 包含首 token 到达前的 prefill/排队，长上下文下可达 8~35s。
    早期把缺失当 ttft=0，于是 29 tok / 35s 被算成 0.8 tok/s，一条就把会话
    均值从 40+ 拉到个位数；纯工具调用尤其容易命中（模型不吐正文/思考，
    sink 曾只在 content/reasoning 打 TTFT）。少一个样本好过贡献错误数值。
    """
    from .trace_collector import TraceCollectorHub
    from .trace_models import EntryKind

    mw = ctx.get("main_widget")
    if mw is None:
        return None
    collector = _footer_hub(TraceCollectorHub).collector_for(mw)
    if collector is None:
        return None
    # 投影未跟上会话切换时不聚合：加载历史会话瞬间 collector.records 可能还
    # 是上一个会话的投影，聚合出来就是别的会话的均值。此处**驱动一次重投影**
    # 而不是直接放弃 —— 切会话路径（_load_session_from_record → set_current_session）
    # 不触发任何 backend 信号，collector 不会自己感知，不 refresh 的话页脚在
    # 用户下一次发消息前一直空白。重投影成功即对齐 sid，后续刷新自然跳过。
    #
    # ⚠️ 节流：refresh 内部会拿 backend 当前会话重新投影，会话拿不到时 sid 不变，
    # 不设守卫就会在「每张历史卡片构建 + 落定补刷」时各跑一次全量投影
    # （实测 200+ 消息会话单次 40~115ms，主线程）。同一 (窗口, 目标会话) 在
    # 窗口期内只试一次，失败就退化成不显示（下次节拍再试）。
    cur_sid = str(getattr(mw, "_current_session_id", "") or "")
    if cur_sid and str(getattr(collector, "_active_session_id", "") or "") != cur_sid:
        # ⚠️ 先确认 backend 真的切到目标会话：卡片构建早于 set_current_session 时
        # 投影只会拿旧会话重算一遍（40~115ms 白烧），而且旧实现会写 5s 守卫，
        # 把之后会话已就位时的 1s 补刷也挡在窗口外 → 该卡片页脚永久空白。
        # get_current_session() 只是取引用（微秒级），每次刷新都可以放心探一次。
        be_sid = ""
        try:
            be = getattr(collector, "_bound_backend", None)
            be_sess = be.get_current_session() if be is not None else None
            be_sid = str(getattr(be_sess, "session_id", "") or "")
        except Exception:
            be_sid = ""
        if be_sid != cur_sid:
            # 会话还没就位：不投影、不记守卫，下一次刷新（1s/3s 补刷）自然重试。
            logger.debug(
                f"[agent_trace] footer 聚合跳过：backend 会话未就位 "
                f"(be={be_sid[:8] or '空'} != cur={cur_sid[:8]})，等下一拍重试"
            )
            return None
        wid = str(ctx.get("window_id") or "")
        guard_key = (wid, cur_sid)
        now = time.time()
        if now - _REPROJECT_GUARD.get(guard_key, 0.0) < _REPROJECT_GUARD_WINDOW_S:
            return None
        _REPROJECT_GUARD[guard_key] = now
        if len(_REPROJECT_GUARD) > 32:  # 防御：切会话频繁时不让守卫表无限增长
            _REPROJECT_GUARD.clear()
            _REPROJECT_GUARD[guard_key] = now
        try:
            collector.refresh()
        except Exception as e:  # noqa: BLE001 — 重投影失败只能退化，不影响渲染
            logger.debug(f"[agent_trace] footer 重投影失败: {e}")
        if str(getattr(collector, "_active_session_id", "") or "") != cur_sid:
            return None
        # 对齐成功：清掉守卫，避免同窗口后续真实切换被残留时间戳挡住。
        _REPROJECT_GUARD.pop(guard_key, None)
    total_tokens = 0
    total_gen_s = 0.0
    rounds = 0
    for rec in collector.records:
        if rec.kind != EntryKind.ASSISTANT or rec.is_pending:
            continue
        tokens = rec.tokens
        if tokens <= 0:
            continue
        total_ms = rec.duration_ms if rec.duration_ms > 0 else int(rec.meta.get("elapsed_ms") or 0)
        ttft = rec.meta.get("ttft_ms")
        if not (isinstance(ttft, (int, float)) and ttft > 0):
            # 缺 TTFT：elapsed 含首 token 前的 prefill/排队，不能当生成时间（见函数注释）。
            continue
        gen_ms = total_ms - int(ttft)
        if gen_ms <= 200:
            continue
        total_tokens += tokens
        total_gen_s += gen_ms / 1000.0
        rounds += 1
    if total_gen_s <= 0 or total_tokens <= 0:
        # 常见命中：纯工具轮（无 content/reasoning delta）缺 ttft_ms 被口径整条跳过，
        # 新会话仅此一条时聚合为空 → 页脚不显示 tps。留 DEBUG 便于定位「不显示」。
        logger.debug(
            f"[agent_trace] footer 聚合为空：rounds={rounds} tokens={total_tokens} "
            f"gen_s={total_gen_s:.1f}（多为缺 ttft_ms 的纯工具轮被口径跳过）"
        )
        return None
    return total_tokens, total_gen_s, rounds


def _fmt_tps(tps: float) -> str:
    """吞吐量文本格式化：≥1000 显示 K 位，其余取整。"""
    return f"{tps / 1000:.1f}K" if tps >= 1000 else str(round(tps))


# 页脚吞吐量配色阈值（tok/s）：慢 = 红，一般 = 黄，其余 = 绿
_TPS_SLOW = 30
_TPS_OK = 60
_COLOR_SLOW = "#f85149"
_COLOR_OK = "#d29922"
_COLOR_FAST = "#2ea043"


def _tps_color(tps: float) -> str:
    """吞吐量配色：<30 红 / <60 黄 / 其余绿（红绿语义对齐差异徽章的 +/-）。"""
    if tps < _TPS_SLOW:
        return _COLOR_SLOW
    if tps < _TPS_OK:
        return _COLOR_OK
    return _COLOR_FAST


# 页脚与轨迹卡共享的窗口采集器 hub（模块级单例；
# 轨迹卡未打开也能对任意窗口惰性建 collector 并重投影落盘消息）
_FOOTER_HUB = None


def _footer_hub(hub_cls):
    global _FOOTER_HUB
    if _FOOTER_HUB is None:
        from PySide6.QtCore import QCoreApplication

        _FOOTER_HUB = hub_cls(QCoreApplication.instance())
    return _FOOTER_HUB


def register_ui(registry) -> None:
    """注册 agent_trace 的 UI 组件。"""
    # 热重载兼容：清理旧子模块缓存（避免 Python 用旧 sys.modules 引用）
    global _FOOTER_HUB
    if _FOOTER_HUB is not None:
        _FOOTER_HUB.dispose()
        _FOOTER_HUB.deleteLater()
        _FOOTER_HUB = None
    prefix = "ui_plugin_agent_trace."
    stale = [k for k in sys.modules if k.startswith(prefix)]
    for k in stale:
        del sys.modules[k]

    # 延迟 import — card widget 依赖 qfluentwidgets / PyQt5，注册期不必即时加载
    from .trace_card import TraceCardWidget

    icons_dir = _plugin_icons_dir()
    icon_dark = str(Path(icons_dir) / "icon.svg")
    icon_light = str(Path(icons_dir) / "icon_light.svg")

    # ── full 容器浮动卡（primary_entry 派生标题栏「轨迹」常驻 tab）──
    registry.register_floating_card(
        plugin_name="agent_trace",
        card_id=CARD_ID,
        widget_class=TraceCardWidget,
        container="full",
        title="轨迹",
        default_visible=False,
        metadata={
            "icon_dark": icon_dark,
            "icon_light": icon_light,
            # 全窗口卡（与已有设置卡同款：可被标题栏 full tab 接管；
            # 「常驻 tab」由 primary_entry 派生，见 _derive_primary_entry）。
            "full_card": True,
            # 不进 Tab 侧边栏插件列表：入口只有标题栏「轨迹」常驻 tab，
            # 侧边栏再列一份是冗余（tab_panel.py 按此键过滤）。
            "hide_sidebar": True,
            # 一处注册、多处分发：声明主入口为标题栏 tab，框架自动注册
            # tab（card_id 绑定回调：已可见忽略、否则唤出本卡）。
            "primary_entry": {"kind": "titlebar", "label": "轨迹"},
        },
    )

    # ── 消息卡片页脚信息项：会话平均吞吐量（流式期间跟随刷新）──
    registry.register_footer_stat(
        plugin_name="agent_trace",
        stat_id="agent_trace:avg_tps",
        provider=_footer_avg_throughput,
        priority=0,
        metadata={"label": "会话平均吞吐量"},
    )

    logger.info(
        "[agent_trace] UI 组件已注册：floating_card(agent_trace/full+primary_entry=titlebar) + footer_stat(avg_tps)"
    )
