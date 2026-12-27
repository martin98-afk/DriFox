# -*- coding: utf-8 -*-
"""长文本流式渲染微基准：活动 text 块逐 chunk 追加时的每批成本曲线。

测的是纯 Python 侧渲染成本（``render_message`` → ``render_blocks``），不涉及
GUI/WebView，可在无显示器环境跑。

口径
----
* 两种文本形态分开测：``plain``（纯段落，可安全按空行拆段）与 ``mixed``
  （含列表/代码块，退回整块渲染）。两者成本曲线不同，混在一起看不出优化点。
* 输出首批/中段/末批成本与总耗时；末批成本决定流式收尾那一帧是否掉帧。
* ``--profile`` 额外对末批跑 cProfile，打印 cumtime top。

运行：
    .venv\\Scripts\\python.exe benchmarks/bench_block_render_stream.py
    .venv\\Scripts\\python.exe benchmarks/bench_block_render_stream.py --chars 96000 --mode mixed
    .venv\\Scripts\\python.exe benchmarks/bench_block_render_stream.py --profile
"""

from __future__ import annotations

import argparse
import cProfile
import io
import os
import pstats
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("DRIFOX_DATA_DIR", str(PROJECT_ROOT / ".drifox-test"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# markdown 渲染需要 Qt 应用上下文（字体/资源解析在 Qt 层）
from PyQt5.QtCore import QCoreApplication, Qt  # noqa: E402

QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
from PyQt5.QtWidgets import QApplication  # noqa: E402

from benchmarks.bench_common import save_result, set_result_tag  # noqa: E402

PLAIN_UNIT = (
    "这是一段用于模拟大语言模型输出的中文正文，句子以句号分隔，段落之间留有空行以触发自然边界全量渲染。"
    "流式渲染管线会在软边界处合并派发渲染任务，在自然边界处立即刷新。"
    "**重点**：行内格式（加粗、`代码`、链接）在同一段内不影响切分。\n\n"
)
MIXED_UNIT = (
    PLAIN_UNIT
    + "- 列表项一：块级 reconcile 只重建尾部变化块，key 指纹命中直接复用\n"
    "- 列表项二：增量注入经节流合并，避免每 chunk 都打穿渲染层\n\n"
    "```python\n"
    "def bench_point(cards: list[str]) -> int:\n"
    "    return sum(len(c) for c in cards)\n"
    "```\n\n"
)


def _payload(chars: int, mode: str) -> str:
    unit = MIXED_UNIT if mode == "mixed" else PLAIN_UNIT
    n, rem = divmod(chars, len(unit))
    return unit * n + unit[:rem]


def run(chars: int, mode: str, step: int, profile: bool) -> dict:
    from plugins.qt_frontend.widgets.render import BlockCache, RenderCtx, render_message

    text = _payload(chars, mode)
    ctx = RenderCtx(streaming=True, compact=False)
    cache = BlockCache()
    costs: list[tuple[int, float]] = []
    t_all = time.perf_counter()
    buf = ""
    prof_text = ""
    for off in range(0, len(text), step):
        buf = text[: off + step]
        blocks = [{"type": "text", "text": buf}]
        t0 = time.perf_counter()
        if profile and off + step >= len(text) - step * 3:
            pr = cProfile.Profile()
            pr.enable()
            render_message(blocks, ctx, cache=cache)
            pr.disable()
            stream = io.StringIO()
            pstats.Stats(pr, stream=stream).sort_stats("cumtime").print_stats(15)
            prof_text = stream.getvalue()
        else:
            render_message(blocks, ctx, cache=cache)
        costs.append((len(buf), round((time.perf_counter() - t0) * 1000, 2)))
    total_ms = round((time.perf_counter() - t_all) * 1000, 1)

    def at(idx: int) -> dict:
        chars_at, ms = costs[idx]
        return {"chars": chars_at, "ms": ms}

    picks = sorted({0, len(costs) // 4, len(costs) // 2, (3 * len(costs)) // 4, len(costs) - 1})
    result = {
        "metric": "block_render_stream",
        "mode": mode,
        "chars": chars,
        "step": step,
        "batches": len(costs),
        "total_ms": total_ms,
        "samples": {f"batch_{i}": at(i) for i in picks},
        "last_batch_ms": costs[-1][1],
        "cache": cache.stats,
    }
    if prof_text:
        result["profile_top"] = prof_text
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="长文本流式渲染微基准")
    ap.add_argument("--chars", type=int, default=96000)
    ap.add_argument("--mode", choices=("plain", "mixed", "both"), default="both")
    ap.add_argument("--step", type=int, default=40, help="每批追加字符数（贴近真实吞字粒度）")
    ap.add_argument("--profile", action="store_true")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    QApplication.instance() or QApplication(["-platform", "offscreen"])

    modes = ("plain", "mixed") if args.mode == "both" else (args.mode,)
    report = {"metric": "block_render_stream", "runs": {}}
    for mode in modes:
        res = run(args.chars, mode, args.step, args.profile)
        report["runs"][mode] = res
        print(
            f"\n[{mode}] chars={res['chars']} batches={res['batches']} total={res['total_ms']}ms "
            f"last={res['last_batch_ms']}ms cache={res['cache']}",
            flush=True,
        )
        for name, sample in res["samples"].items():
            print(f"    {name}: chars={sample['chars']} cost={sample['ms']}ms", flush=True)
        if args.profile and res.get("profile_top"):
            print(res["profile_top"][:3000], flush=True)

    set_result_tag(args.tag or None)
    path = save_result("block_render_stream", report)
    print(f"结果已写入 {path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
