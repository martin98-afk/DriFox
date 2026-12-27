# -*- coding: utf-8 -*-
"""Servo 消息卡片离屏流式基准。800 个块模拟 32000 字符的 Markdown 输出。

记录 Python 投递耗时、收尾耗时和 Qt 主线程定时器间隔。定时器间隔不能衡量显示器帧率。
运行 python -m pytest tests/perf/test_stream_render_bench_web.py -s。
"""

import statistics
import time

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtTest import QTest
import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要已构建的 Servo 宿主")

ROUNDS = 3  # 基线重复轮数
CHUNK_CHARS = 40  # 每 chunk 字符数（贴近真实 LLM 吞吐粒度）
FEED_INTERVAL_MS = 8  # 投递节奏
TOTAL_CHARS = 32000  # 总量 ≥3 万字符
JS_READY_TIMEOUT_MS = 30000  # Servo 首次骨架注入 ~2-5s（冷启动更久），放宽到 30s

# 混合 markdown 模板：普通段落（高频软边界）+ 列表 + 成对代码块（fence 守卫）。
# 无 <think> / 渲染型 fence（```echarts），避免测到「静默累积」特殊分支。
_MD_TEMPLATE = (
    "这是一段用于模拟大语言模型流式输出的中文正文，句子以句号分隔，"
    "段落之间留有空行以触发自然边界全量渲染。"
    "流式渲染管线会在软边界处合并派发渲染任务，在自然边界处立即刷新。\n\n"
    "- 列表项一：块级 reconcile 只重建尾部变化块，key 指纹命中直接复用\n"
    "- 列表项二：增量注入经节流合并，避免每 chunk 都打穿渲染层\n"
    "- 列表项三：finish 收尾再做一次全量渲染保证最终态一致\n\n"
    "```python\n"
    "def bench_point(cards: list[str]) -> int:\n"
    "    return sum(len(c) for c in cards)\n"
    "```\n\n"
)


def _build_payload() -> str:
    """循环填充模板到 TOTAL_CHARS（截断到 chunk 对齐边界）"""
    unit = _MD_TEMPLATE
    n, rem = divmod(TOTAL_CHARS, len(unit))
    return unit * n + unit[:rem]


def _pct(vals: list, q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, int(len(s) * q))]


def _run_one_round(qapp, round_idx: int, payload: str) -> dict:
    """单轮压测：新 MessageCard + 模拟定时投递，返回指标 dict"""
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard("assistant")
    card.resize(900, 800)
    card.show()
    card.ensure_rendered()
    for _ in range(JS_READY_TIMEOUT_MS // 100):  # Servo 骨架就绪等待（放宽）
        QTest.qWait(100)
        if card.viewer is not None and getattr(card.viewer, "_is_js_ready", False):
            break
    viewer = card.viewer
    assert isinstance(viewer, CodeWebViewer) and getattr(viewer, "_is_js_ready", False), (
        f"round{round_idx}: viewer 未就绪（Servo 骨架注入超时 {JS_READY_TIMEOUT_MS}ms）"
    )

    card.start_streaming_anim()
    QTest.qWait(200)

    append_cost: list[float] = []
    _orig_append = card.append_text

    def timed_append(text, immediate_render=True):
        t0 = time.perf_counter()
        _orig_append(text, immediate_render)
        append_cost.append((time.perf_counter() - t0) * 1000)

    card.append_text = timed_append

    # 主线程帧节奏采样：1ms PreciseTimer，间隔突刺即阻塞证据
    frames: list[float] = []
    _last = time.perf_counter()

    def on_tick():
        nonlocal _last
        now = time.perf_counter()
        frames.append((now - _last) * 1000)
        _last = now

    tick = QTimer()
    tick.setTimerType(Qt.PreciseTimer)
    tick.timeout.connect(on_tick)

    marker = f"ServoEndOfRound{round_idx}"
    payload = payload[:-len(marker)] + marker
    total = len(payload)
    sent = 0
    feed_timer = QTimer()
    feed_timer.setInterval(FEED_INTERVAL_MS)

    def feed():
        nonlocal sent
        if sent >= total:
            feed_timer.stop()
            return
        piece = payload[sent : sent + CHUNK_CHARS]
        sent += len(piece)
        card.append_text(piece)

    feed_timer.timeout.connect(feed)

    t_start = time.perf_counter()
    tick.start(1)
    feed_timer.start()

    while sent < total:
        QTest.qWait(20)
    feed_elapsed = (time.perf_counter() - t_start) * 1000

    QTest.qWait(800)  # 冲刷 80ms 增量节流 + 90ms 渲染合并定时器 + 打字机揭示尾

    t_finish = time.perf_counter()
    card.finish_streaming()
    finish_ms = (time.perf_counter() - t_finish) * 1000
    QTest.qWait(300)
    total_elapsed = (time.perf_counter() - t_start) * 1000

    tick.stop()
    card.append_text = _orig_append
    rendered = []
    viewer.runJavaScript(f'document.body.textContent.includes("{marker}")', rendered.append)
    for _ in range(150):
        if rendered:
            break
        QTest.qWait(20)
    card.cleanup()
    card.deleteLater()
    QTest.qWait(200)

    assert rendered == [True], f"round{round_idx}: Servo 正文缺少流式末尾标记"
    assert sent == total, f"round{round_idx}: 字符未投递完 {sent}/{total}"
    assert append_cost, f"round{round_idx}: append_text 未被调用"

    metrics = {
        "round": round_idx,
        "total_chars": total,
        "chunks": (total + CHUNK_CHARS - 1) // CHUNK_CHARS,
        "feed_elapsed_ms": round(feed_elapsed, 1),
        "total_elapsed_ms": round(total_elapsed, 1),
        "append_p50_ms": round(_pct(append_cost, 0.50), 3),
        "append_p90_ms": round(_pct(append_cost, 0.90), 3),
        "append_p99_ms": round(_pct(append_cost, 0.99), 3),
        "append_max_ms": round(max(append_cost), 3),
        "append_total_ms": round(sum(append_cost), 1),
        "finish_ms": round(finish_ms, 1),
        "frame_p50_ms": round(_pct(frames, 0.50), 3),
        "frame_p99_ms": round(_pct(frames, 0.99), 3),
        "jank_count": sum(1 for v in frames if v > 33),
        "big_jank_count": sum(1 for v in frames if v > 100),
    }
    return metrics


def _print_metrics(m: dict) -> None:
    print(
        f"\n--- round {m['round']} | {m['total_chars']} chars / {m['chunks']} chunks ---",
        flush=True,
    )
    print(
        f"  feed_elapsed={m['feed_elapsed_ms']}ms  total_elapsed={m['total_elapsed_ms']}ms  finish={m['finish_ms']}ms",
        flush=True,
    )
    print(
        f"  append p50={m['append_p50_ms']} p90={m['append_p90_ms']} p99={m['append_p99_ms']} max={m['append_max_ms']}ms"
        f"  累计={m['append_total_ms']}ms",
        flush=True,
    )
    print(
        f"  frame p50={m['frame_p50_ms']}ms p99={m['frame_p99_ms']}ms"
        f"  jank(>33ms)={m['jank_count']}  big-jank(>100ms)={m['big_jank_count']}",
        flush=True,
    )


def test_bench_stream_render_servo(qapp, monkeypatch):
    """Servo 通道流式基线：1 轮预热 + 3 轮正式采样，打印指标供采集。"""
    monkeypatch.delenv("DRIFOX_QT_RENDERER", raising=False)
    payload = _build_payload()
    assert len(payload) >= 30000, f"压测文本不足 3 万字符：{len(payload)}"

    # 预热轮：骨架注入 / Servo 上下文初始化 / 字体加载等一次性成本，不计入基线
    _run_one_round(qapp, 0, payload[: 5 * CHUNK_CHARS])
    QTest.qWait(300)

    results = []
    for i in range(1, ROUNDS + 1):
        m = _run_one_round(qapp, i, payload)
        _print_metrics(m)
        results.append(m)

    # 稳定性：3 轮 total_elapsed 离散度（max/min）应可控（<2x），异常尖刺说明环境噪声大
    totals = [m["total_elapsed_ms"] for m in results]
    spread = max(totals) / max(1.0, min(totals))
    print(
        f"\n=== 基线汇总：total_elapsed 3 轮 = {totals} ms，max/min 离散度 = {spread:.2f}x ===",
        flush=True,
    )
    assert spread < 2.0, f"3 轮基线离散度过大（{spread:.2f}x），环境噪声影响采样可信度"

    med = {k: statistics.median(m[k] for m in results) for k in results[0]}
    _print_metrics(med)
