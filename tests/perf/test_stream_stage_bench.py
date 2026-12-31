# -*- coding: utf-8 -*-
"""流式 token → 卡片刷新：viewer 层阶段耗时分解基准（T2 基线，T5/T5-fix 对照）。

定位与既有基准的关系：
    - `test_stream_render_bench.py` 测 **MessageCard.append_text 全链路**
      （含 _content_data 合并 / think·tag·fence 守卫 / viewer 增量 /
      _schedule_render / reconcile / finish）。它此前因 MessageCard 无 parent
      时 `_update_anim` 读 `self._parent.chat_scroll_area` 抛 AttributeError，
      被 Qt 事件循环捕获判 CALL ERROR；T5 改为 getattr 判空后恢复正常。
    - `test_stream_render_bench_web.py` 测 Servo 宿主渲染通道。

本文件取中间层：**MarkdownBlockViewer 单卡的流式刷新路径**，把一次
"token 推送 → 卡片刷新" 拆成可归因的阶段：

    append_chunk      累积 md + 自适应档位 + 派发决策（_schedule_render）
    boundary_dispatch 派发决策命中分支（clean/soft/adaptive）→ 触发渲染的时机
    render            软/硬边界或兑底时的 _perform_update → _reconcile(force=True)
    reconcile_inner   _reconcile 内部的 _parse_viewer_blocks 解析与 reconcile_widgets 差量对齐
    finish            finish_streaming 收尾，和 append_chunk 一样扣除同步触发的渲染耗时

渲染通道：DRIFOX_QT_RENDERER=1 纯 Qt 块级渲染器（offscreen 下 WebEngine
    原生层 0xC0000409 必崩，同 test_stream_render_bench.py 取舍）。

**两个场景必须成对阅读**（T5-fix2 新增第二个）：
    1. `test_bench_stream_stage_baseline`：模板循环 payload，保持与历史基线可比；
    2. `test_bench_stream_stage_unique_segments`：段文本**各不相同**的真实形态。

    ⚠️ 只有场景 1 会严重美化缓存收益：3 种文本段重复填充，段级缓存 2-3 条即
    100% 命中。真实 LLM 回复每段文本都不同，缓存条目随段数线性增长、靠 LRU
    平滑退化 —— 那才是线上形态，必须看场景 2 的数字。

运行：
    cd <仓库根> && uv run pytest tests/perf/test_stream_stage_bench.py -v -s
    （tests/perf 被 addopts 默认排除，必须显式指定本文件路径）

基线演进
    采集环境：Windows / Python 3.14 / dev 分支 / offscreen + DRIFOX_QT_RENDERER=1
    采集命令：uv run pytest tests/perf/test_stream_stage_bench.py -v -s

    | 阶段 | T2 优化前 | T5 优化后 | T5-fix 后 |
    |---|---|---|---|
    | `_reconcile`（渲染） | 6283.9 ms | 2972.8 ms | 4875.2 ms |
    | └ `parse_blocks`（模板 payload） | 3248.4 ms | 424.2 ms | **194.4 ms** |
    | └ 差量对齐 | 2989.1 ms | 2525.3 ms | 3890.7 ms |
    | `append_chunk`（累积+派发） | 957.0 ms | 554.1 ms | — |
    | `finish_streaming`（收尾） | 101.6 ms | 51.1 ms | — |

    p50 口径（模板 payload）：`parse_blocks` 11.2ms（优化前）→ 1.63ms（T5）→ 0.59ms。

    **真实形态（unique 场景，段文本各不相同）**：`parse_blocks` 累计 ~928.7ms，
    p50 1.25ms，**p95 23.5ms**。与模板场景（194ms / p95 1.2ms）差 4.8 倍 ——
    这正是 T5-fix2 把缓存上限从 24 提到 128 并改真 LRU 的原因。

    ⚠️ 重要口径更正（T5-fix 实测）。T5 报告的 −52.7% 建立在**段内 prefix/tail
    切分 + 文本寻址缓存**上，但该缓存的粒度放错了层：
    `parse_blocks` 会把全文按 think/tool/fence 切成 N 个文本段，**每段各调一次**
    `_plain_text_blocks` → 段内切分的 prefix 每段都不同 → 缓存 0 命中、每段做
    两次转换。实测 32000 字符：`parse_blocks` 段内切分 17.0ms vs 不优化 17.2ms，
    **几乎无净收益**（T5 的 −86.9% 是当时插桩复刻逻辑导致的口径失真）。

    T5-fix 改为**段级结果缓存**（`_TEXT_BLOCK_CACHE`，key = 配置指纹 + 文本段原文）：
    流式推进时只有最后一个段在变，前 N-1 段文本恒定 → 稳定段全部命中。
    且这是纯函数结果缓存（同输入必同输出），**天然等价、不需要等价性守卫**。

    被否决 / 已修正的方向：
    - 逐块转换 + 块间补 `\n` 不等价（600 组 164 处不一致，相邻列表/blockquote 会合并）
    - 同 `_md` 去重跳过 reconcile：相邻重复仅 1/800，收益 ~1%
    - 文本级 LRU（key=输入文本）：流式输入每 chunk 必变，命中率 0%
    - 段内 prefix/tail 切分：调用 69 次、缓存 0 命中 → 负收益（见上）
    - 缓存上限 24 + 整体 clear：真实段数（可达上百）下频繁触顶 → 断崖归零

    等价性回归：tests/widgets/test_markdown_incremental_html_equivalence.py。

    ⚠️ 基线随机器与负载漂移 ±20%，跨机对比无意义；只在同一台机器做前后对比。
"""

import os
import statistics
import time

# 必须早于 QApplication 与任何 app.* 导入（pytest 收集期即执行）
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DRIFOX_DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "..", ".drifox-test"))

import pytest  # noqa: E402

# Qt 属性必须在 QApplication 创建前设置（与 main.py / 既有 perf 基准对齐）
from PyQt5.QtCore import QCoreApplication, Qt, QTimer  # noqa: E402
from PyQt5.QtTest import QTest  # noqa: E402

QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)

pytestmark = pytest.mark.perf

ROUNDS = 3  # 基线重复轮数
CHUNK_CHARS = 40  # 与 test_stream_render_bench.py 一致
FEED_INTERVAL_MS = 8  # 与 test_stream_render_bench.py 一致
TOTAL_CHARS = 32000  # 与 test_stream_render_bench.py 一致

# 与 test_stream_render_bench.py 同款混合 markdown 模板（段落软边界 + 列表 +
# 成对代码块 fence），保证跨文件可比。
_MD_TEMPLATE = (
    "这是一段用于模拟大语言模型流式输出的中文正文，句子以句号分隔，"
    "段落之间留有空行以触发自然边界全量渲染。"
    "流式渲染管线会在软边界处合并派发渲染任务，在自然边界处立即刷新。\n\n"
    "- 列表项一：块级 reconcile 只重建尾部变化块，key 指纹命中直接复用\n"
    "- 列表项二：增量注入经 80ms 节流，避免每 chunk 都打穿渲染层\n"
    "- 列表项三：finish 收尾再做一次全量渲染保证最终态一致\n\n"
    "```python\n"
    "def bench_point(cards: list[str]) -> int:\n"
    "    return sum(len(c) for c in cards)\n"
    "```\n\n"
)


@pytest.fixture(autouse=True)
def _native_renderer(monkeypatch):
    monkeypatch.setenv("DRIFOX_QT_RENDERER", "1")


def _build_payload() -> str:
    """循环填充模板到 TOTAL_CHARS（截断到 chunk 对齐边界）。"""
    unit = _MD_TEMPLATE
    n, text = divmod(TOTAL_CHARS, len(unit))
    return unit * n + unit[: text - text % CHUNK_CHARS]


def _build_payload_unique() -> str:
    """构造「段文本各不相同」的 payload（真实回复形态的对照组）。

    ⚠️ 为什么需要这个对照：`_build_payload()` 是模板循环，同样 3 种文本段重复
    填充凑满 32000 字符 —— 段级缓存只需存 2-3 条就能 100% 命中，**严重美化了
    缓存命中率与收益数字**。真实 LLM 回复的每个段落内容都不相同，缓存条目数随
    段数线性增长，触顶后依赖 LRU 平滑退化。

    本构造器给每一段插入唯一序号与唯一填充文本，保证任意两段文本不等。
    """
    parts: list[str] = []
    total = 0
    i = 0
    while total < TOTAL_CHARS:
        i += 1
        # 每段都带唯一标识：序号 + 该段独有的填充词，确保文本不同
        filler = "".join(chr(0x4E00 + (i * 37 + k * 11) % 2000) for k in range(40))
        block = (
            f"第 {i} 段：{filler}。本段用于验证段级缓存在真实分布下的表现。"
            "句子以句号分隔，段落之间留有空行。\n\n"
            f"- 第 {i} 条列表项：{filler[:20]}\n"
            f"- 第 {i} 条列表项之二：{filler[10:30]}\n\n"
            f"```python\n# 段 {i}\nvalue_{i} = {i * 7}\n```\n\n"
        )
        parts.append(block)
        total += len(block)
    payload = "".join(parts)
    return payload[: len(payload) - len(payload) % CHUNK_CHARS]


def _pct(vals: list, q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, int(len(s) * q))]


def _stats(vals: list) -> tuple:
    """返回 (n, total, p50, p95, max)，统一口径供报告复用。"""
    return (
        len(vals),
        round(sum(vals), 2),
        round(_pct(vals, 0.50), 3),
        round(_pct(vals, 0.95), 3),
        round(max(vals), 3) if vals else 0.0,
    )


def _run_one_round(round_idx: int, payload: str) -> dict:
    """单轮压测：新 MarkdownBlockViewer + 模拟定时投喂，返回阶段指标 dict。"""
    import plugins.qt_frontend.widgets.markdown_block_viewer as mbv

    viewer = mbv.MarkdownBlockViewer()
    viewer.resize(900, 800)
    viewer.show()
    QTest.qWait(10)
    append_cost, render_cost, parse_cost, align_cost = [], [], [], []
    dispatch_kinds = []
    feed_timer = QTimer()
    feed_timer.setInterval(FEED_INTERVAL_MS)
    total = len(payload)
    sent = 0

    def feed():
        nonlocal sent
        piece = payload[sent : sent + CHUNK_CHARS]
        viewer.append_chunk(piece)
        sent += len(piece)
        if sent >= total:
            feed_timer.stop()

    def timed(fn, costs, *, exclusive=False):
        def measured(*args, **kwargs):
            start_index = len(render_cost)
            start = time.perf_counter()
            value = fn(*args, **kwargs)
            elapsed = (time.perf_counter() - start) * 1000
            # 立即派发和收尾会同步调用 _reconcile。分段相加时只计一次。
            costs.append(elapsed - sum(render_cost[start_index:]) if exclusive else elapsed)
            return value

        return measured

    # 只观察真实派发判定。每个 chunk 再读一次 _md 会强制拼接所有增量。
    clean = viewer._has_reached_clean_boundary
    soft = viewer._has_reached_soft_boundary
    schedule = viewer._schedule_render

    def on_clean(tail):
        matched = clean(tail)
        if matched:
            dispatch_kinds.append("clean")
        return matched

    def on_soft(tail):
        matched = soft(tail)
        dispatch_kinds.append("soft" if matched else "adaptive")
        return matched

    def on_schedule(immediate=False):
        if immediate:
            dispatch_kinds.append("immediate")
        return schedule(immediate)

    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(viewer, "_has_reached_clean_boundary", on_clean)
            patch.setattr(viewer, "_has_reached_soft_boundary", on_soft)
            patch.setattr(viewer, "_schedule_render", on_schedule)
            patch.setattr(viewer, "append_chunk", timed(viewer.append_chunk, append_cost, exclusive=True))
            patch.setattr(viewer, "_reconcile", timed(viewer._reconcile, render_cost))
            # 闭合代码栏可以直接复用前缀，不经过 parse_blocks。
            patch.setattr(mbv, "_parse_viewer_blocks", timed(mbv._parse_viewer_blocks, parse_cost))
            patch.setattr(mbv, "reconcile_widgets", timed(mbv.reconcile_widgets, align_cost))
            feed_timer.timeout.connect(feed)
            t_start = time.perf_counter()
            feed_timer.start()
            while sent < total:
                QTest.qWait(20)
            feed_elapsed = (time.perf_counter() - t_start) * 1000
            QTest.qWait(300)
            finish_cost = []
            timed(viewer.finish_streaming, finish_cost, exclusive=True)()
            finish_ms = finish_cost[0]
            QTest.qWait(100)
            total_elapsed = (time.perf_counter() - t_start) * 1000
            assert viewer.get_plain_text() == payload
    finally:
        feed_timer.stop()
        viewer.cleanup()
        viewer.deleteLater()
        QTest.qWait(100)

    assert sent == total, f"round{round_idx}: 字符未投递完 {sent}/{total}"
    assert append_cost, f"round{round_idx}: append_chunk 未被调用"
    assert len(dispatch_kinds) == len(append_cost)
    assert render_cost, f"round{round_idx}: 渲染一次都没触发（派发链断了？）"
    assert parse_cost and align_cost, f"round{round_idx}: reconcile 内部分段未采样到"

    metrics = {
        "round": round_idx,
        "total_chars": total,
        "chunks": (total + CHUNK_CHARS - 1) // CHUNK_CHARS,
        "feed_elapsed_ms": round(feed_elapsed, 1),
        "total_elapsed_ms": round(total_elapsed, 1),
        "finish_ms": round(finish_ms, 1),
        "append": _stats(append_cost),
        "render": _stats(render_cost),
        "parse": _stats(parse_cost),
        "align": _stats(align_cost),
        "dispatch_clean": dispatch_kinds.count("clean"),
        "dispatch_soft": dispatch_kinds.count("soft"),
        "dispatch_adaptive": dispatch_kinds.count("adaptive"),
        "dispatch_immediate": dispatch_kinds.count("immediate"),
    }
    return metrics


def _median_metrics(results):
    """每个分位数单独取中位，避免按元组第一列的调用次数选择整行。"""

    def middle(values):
        if isinstance(values[0], tuple):
            return tuple(map(statistics.median, zip(*values, strict=True)))
        return statistics.median(values)

    return {k: middle([m[k] for m in results]) for k in results[0]}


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
        f"  append_chunk   n={m['append'][0]:<4} total={m['append'][1]:<9}ms"
        f" p50={m['append'][2]} p95={m['append'][3]} max={m['append'][4]}ms",
        flush=True,
    )
    print(
        f"  _reconcile(渲染) n={m['render'][0]:<4} total={m['render'][1]:<9}ms"
        f" p50={m['render'][2]} p95={m['render'][3]} max={m['render'][4]}ms",
        flush=True,
    )
    print(
        f"    └ 增量解析       n={m['parse'][0]:<4} total={m['parse'][1]:<9}ms"
        f" p50={m['parse'][2]} p95={m['parse'][3]} max={m['parse'][4]}ms",
        flush=True,
    )
    print(
        f"    └ reconcile_diff n={m['align'][0]:<4} total={m['align'][1]:<9}ms"
        f" p50={m['align'][2]} p95={m['align'][3]} max={m['align'][4]}ms",
        flush=True,
    )
    print(
        f"  dispatch 分支命中：clean={m['dispatch_clean']} soft={m['dispatch_soft']}"
        f" adaptive={m['dispatch_adaptive']} immediate={m['dispatch_immediate']}",
        flush=True,
    )


def _bench_payload(qapp, payload: str, label: str) -> list:
    """对给定 payload 跑「预热 + ROUNDS 轮采样」，打印指标并返回 results。"""
    assert len(payload) >= 30000, f"压测文本不足 3 万字符（{label}）：{len(payload)}"

    # 段数检查（T8 P2 防线）：段数取 _plain_text_blocks 的真实调用次数 ——
    # 数 \n\n 不可靠（fence 内空行不是段边界，会高估）。
    # 段数 > 缓存上限是 unique 场景的**测量目标**（LRU 颠簸下的耗时），
    # 故只 WARN 不 assert；但段数必须 > 3，否则说明 payload 退化成了单段
    # 模板、缓存收益被无限放大，场景失去意义。
    import plugins.qt_frontend.widgets.markdown_block_viewer as mbv
    from plugins.qt_frontend.widgets.markdown_block_viewer import parse_blocks

    _orig_ptb = mbv._plain_text_blocks
    _seg_calls = {"n": 0}

    def _counting_ptb(text):
        _seg_calls["n"] += 1
        return _orig_ptb(text)

    mbv._plain_text_blocks = _counting_ptb
    try:
        parse_blocks(payload)
        seg_n = _seg_calls["n"]
    finally:
        mbv._plain_text_blocks = _orig_ptb

    limit = mbv._TEXT_BLOCK_CACHE_MAX
    if seg_n > limit:
        print(
            f"[WARN] 段数={seg_n} > _TEXT_BLOCK_CACHE_MAX={limit}：本场景必然触发 LRU 淘汰，"
            f"缓存命中率会下降（unique 场景的测量目标，非失败）",
            flush=True,
        )
    print(f"[SEG] {label}: 段数={seg_n}, 缓存上限={limit}", flush=True)
    assert seg_n > 3, f"payload 段数退化（{seg_n}）：unique 场景未真正生效"

    # 预热轮：加载 pygments/字体/类初始化等一次性成本，不计入基线
    _run_one_round(0, payload[: 5 * CHUNK_CHARS])
    QTest.qWait(200)

    print(f"\n######## 场景：{label}（{len(payload)} 字符）########", flush=True)
    results = []
    for i in range(1, ROUNDS + 1):
        m = _run_one_round(i, payload)
        _print_metrics(m)
        results.append(m)
    return results


def test_bench_stream_stage_baseline(qapp):
    """流式 viewer 层阶段基线：模板循环 payload（1 轮预热 + 3 轮采样）。

    ⚠️ 场景特征：本 payload 是 3 种文本段重复填充，段级缓存几乎全命中，
    **会美化缓存收益**。真实形态请看 `test_bench_stream_stage_unique_segments`，
    两个场景必须成对阅读（本用例保住与历史基线的可比性）。
    """
    payload = _build_payload()
    results = _bench_payload(qapp, payload, "模板循环（段文本高度重复）")

    # 稳定性：3 轮 total_elapsed 离散度应可控（<2x），异常尖刺说明环境噪声大
    totals = [m["total_elapsed_ms"] for m in results]
    spread = max(totals) / max(1.0, min(totals))
    print(
        f"\n=== 阶段基线汇总：total_elapsed 3 轮 = {totals} ms，max/min 离散度 = {spread:.2f}x ===",
        flush=True,
    )

    # 阶段占比（3 轮累计口径）：回答「哪一阶段最贵」
    stage_total = {
        "_reconcile(渲染)": sum(m["render"][1] for m in results),
        "  └ 增量解析": sum(m["parse"][1] for m in results),
        "  └ 差量对齐": sum(m["align"][1] for m in results),
        "append_chunk(累积+派发)": sum(m["append"][1] for m in results),
        "finish_streaming(收尾)": sum(m["finish_ms"] for m in results),
    }
    measured = stage_total["_reconcile(渲染)"] + stage_total["append_chunk(累积+派发)"] + stage_total["finish_streaming(收尾)"]
    print("=== 阶段耗时占比（3 轮累计 / 已测量耗时）===", flush=True)
    for k, v in sorted(stage_total.items(), key=lambda kv: -kv[1]):
        share = (v / measured * 100) if measured > 0 else 0.0
        print(f"  {k:<22} {v:>10.2f} ms   {share:>5.1f}%", flush=True)
    print(
        f"  已测量合计              {measured:>10.2f} ms"
        f"   （墙钟 total_elapsed 之和 {sum(totals):.1f} ms，差额为 chunk 间隔等待与定时器冲刷）",
        flush=True,
    )

    assert spread < 2.0, f"3 轮基线离散度过大（{spread:.2f}x），环境噪声影响采样可信度"

    # 稳定参考口径：取 3 轮中位数
    _print_metrics(_median_metrics(results))


def test_bench_stream_stage_unique_segments(qapp):
    """真实形态对照组：段文本各不相同的 payload。

    为什么必须单独跑：模板循环 payload（见上一个用例）只有 3 种文本段重复填充，
    段级缓存 2-3 条就 100% 命中，收益数字被严重美化。真实 LLM 回复每段文本都
    不同，缓存条目数随段数线性增长，要靠 LRU 平滑退化 —— 本场景量的是那个。
    """
    payload = _build_payload_unique()
    results = _bench_payload(qapp, payload, "真实形态（段文本各不相同）")

    totals = [m["total_elapsed_ms"] for m in results]
    spread = max(totals) / max(1.0, min(totals))
    parse_totals = [m["parse"][1] for m in results]
    print(
        f"\n=== unique 场景汇总：total_elapsed={totals} ms（离散度 {spread:.2f}x）"
        f"  增量解析累计={parse_totals} ms ===",
        flush=True,
    )
    assert spread < 2.0, f"unique 场景 3 轮离散度过大（{spread:.2f}x）"

    _print_metrics(_median_metrics(results))
