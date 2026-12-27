# -*- coding: utf-8 -*-
"""日志写入路径的主线程阻塞探针。

问题背景（真实日志证据）：
    [MainThreadWatchdog] 主线程阻塞 ≥500ms（当前间隙 542ms）
      main_widget.py:21415 _on_scroll_range_changed → logger.debug
      → loguru/_handler.py:206 emit → _simple_sinks.py:16 write
      → self._stream.write(message)      ← 栈顶

两条独立缺陷：
1. ``logger.remove()`` 从未调用 → loguru 默认 stderr sink（同步 StreamSink）
   一直存在。源码版从终端启动时 stderr 是 tty（实测 lsof → /dev/ttys00x），
   终端输出缓冲满/被暂停滚动时 write 会阻塞，卡的就是主线程。
2. POSIX semaphore 耗尽时 10 个文件 sink 全部降级为同步写盘 → 每条日志在
   主线程做 10 次文件写。

本脚本用 **pty 模拟真实终端**（stderr 是 tty），量化两种配置下的日志成本：
    before: 默认 stderr sink + 全部 sink 同步
    after : 无 stderr sink + 仅 all.log 同步

运行：
    uv run --active python benchmarks/bench_log_burn.py
    uv run --active python benchmarks/bench_log_burn.py --lines 5000

判据：
    per_line_us <= 20    单条日志的主线程成本（tty 下同步写会到毫秒级）
    block_max_ms <= 50   连续写日志期间主线程最长卡顿
"""
from __future__ import annotations

import argparse
import os
import pty
import select
import sys
import threading
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from benchmarks.bench_common import save_result, set_result_tag, setup_isolation  # noqa: E402

PER_LINE_US_MAX = 20.0
BLOCK_MAX_MS = 50.0

LOG_LINE = (
    "2026-12-13 03:00:00 | DEBUG | [bench] 模拟真实日志 "
    "plugins.qt_frontend.main_widget:_on_scroll_range_changed:21415 - "
    "[scroll-yank] 上界收缩 max 18015→14003 越界 4012px hold=False "
    "keep_gap=False gap=0px follow=True away=False depth=0"
)


class BlockWatch:
    """主线程心跳：测连续写日志期间的最长卡顿。"""

    def __init__(self) -> None:
        self._beat = time.perf_counter()
        self._max_ms = 0.0
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True, name="LogBlockWatch")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop = True

    def reset(self) -> None:
        self._beat = time.perf_counter()
        self._max_ms = 0.0

    def _run(self) -> None:
        while not self._stop:
            time.sleep(0.002)
            gap = (time.perf_counter() - self._beat) * 1000.0
            if gap > self._max_ms:
                self._max_ms = gap
            self._beat = time.perf_counter()

    @property
    def max_ms(self) -> float:
        return round(self._max_ms, 1)


def _make_tty_stderr():
    """把 sys.stderr 换成 pty 从端，模拟「从终端启动」的真实环境。

    返回 (master_fd, slave_fd, 原始 stderr)。必须持续读 master，否则 pty
    缓冲区（macOS 约 1KB）写满后 write 会阻塞 —— 这正是真实终端被用户
    暂停滚动时的行为，也是我们要复现的阻塞条件。
    """
    master, slave = pty.openpty()
    orig = sys.stderr
    tty = os.fdopen(slave, "w", buffering=1, encoding="utf-8", errors="replace")
    sys.stderr = tty
    return master, slave, orig


def _drain_pty(master: int, stop: threading.Event) -> None:
    """后台读走 pty 数据（模拟终端在正常消费输出）。"""
    while not stop.is_set():
        try:
            r, _, _ = select.select([master], [], [], 0.05)
            if r:
                os.read(master, 65536)
        except OSError:
            break


def _measure(lines: int, label: str) -> dict:
    """在指定配置下写 N 条日志，返回耗时与最长卡顿。"""
    from loguru import logger

    watch = BlockWatch()
    watch.start()
    time.sleep(0.01)
    watch.reset()

    t0 = time.perf_counter()
    for i in range(lines):
        logger.debug(f"{LOG_LINE} #{i}")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    time.sleep(0.02)
    watch.stop()

    handlers = []
    for hid, h in logger._core.handlers.items():
        s = h._sink
        handlers.append(
            {
                "id": hid,
                "type": type(s).__name__,
                "enqueue": bool(getattr(s, "_enqueue", False)),
                "is_stderr": getattr(s, "_stream", None) is sys.stderr,
            }
        )
    return {
        "label": label,
        "lines": lines,
        "total_ms": round(elapsed_ms, 1),
        "per_line_us": round(elapsed_ms * 1000.0 / max(1, lines), 1),
        "block_max_ms": watch.max_ms,
        "handlers": handlers,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="日志写入路径主线程阻塞探针")
    ap.add_argument("--lines", type=int, default=2000, help="每个配置写入的日志条数")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    tmp = setup_isolation("log_burn")
    os.environ["DRIFOX_DATA_DIR"] = str(tmp / ".drifox")
    os.environ["DRIFOX_LOG_LEVEL"] = "DEBUG"

    from loguru import logger

    # ── 阶段 1：真实 tty 环境下的默认配置（有 stderr sink）──
    master, slave, orig_stderr = _make_tty_stderr()
    stop = threading.Event()
    drain = threading.Thread(target=_drain_pty, args=(master, stop), daemon=True, name="pty-drain")
    drain.start()

    # 复现修复前的行为：默认 stderr sink 保留 + 所有 sink 都允许同步降级
    from plugins.foundation.infra import logging_setup as ls

    orig_setup = ls.setup_logging

    def setup_before(log_dir, mem_diag_enabled=False):
        """修复前语义：不清 stderr sink，所有 sink 都允许同步降级。"""
        log_dir.mkdir(parents=True, exist_ok=True)
        ls._memoize_exception_formatter_lib_dirs()
        sink_level = ls._resolve_sink_level()
        ls._install_stdlib_logging_bridge()

        def add(name, **kw):
            kw["diagnose"] = False
            try:
                logger.add(**kw)
            except Exception:
                kw["enqueue"] = False
                try:
                    logger.add(**kw)
                except Exception:
                    pass

        add("all.log", sink=log_dir / "all.log", rotation="10 MB", retention="7 days",
            level=sink_level, format=ls.LOG_FORMAT, enqueue=True)
        for file_name, include, exclude in ls.LOG_ROUTES:
            add(file_name, sink=log_dir / file_name, rotation="00:00", retention="7 days",
                level=sink_level, format=ls.LOG_FORMAT,
                filter=ls.make_module_filter(include, exclude), enqueue=True)

    setup_before(tmp / "logs_before")
    before = _measure(args.lines, "before（默认 stderr sink + 全部 sink 同步）")
    logger.remove()

    # ── 阶段 2：修复后配置 ──
    orig_setup(tmp / "logs_after")
    after = _measure(args.lines, "after（无 stderr sink + 仅 all.log 同步）")
    logger.remove()

    stop.set()
    try:
        sys.stderr = orig_stderr
        os.close(master)
    except OSError:
        pass

    print(f"\n=== {before['label']} ===")
    print(f"  {before['lines']} 条  total={before['total_ms']}ms  "
          f"per_line={before['per_line_us']}us  block_max={before['block_max_ms']}ms")
    for h in before["handlers"]:
        print(f"    id={h['id']:<3d} {h['type']:<10s} enqueue={h['enqueue']} stderr={h['is_stderr']}")

    print(f"\n=== {after['label']} ===")
    print(f"  {after['lines']} 条  total={after['total_ms']}ms  "
          f"per_line={after['per_line_us']}us  block_max={after['block_max_ms']}ms")
    for h in after["handlers"]:
        print(f"    id={h['id']:<3d} {h['type']:<10s} enqueue={h['enqueue']} stderr={h['is_stderr']}")

    speedup = before["per_line_us"] / max(0.001, after["per_line_us"])
    print(f"\n单条成本 {before['per_line_us']}us → {after['per_line_us']}us "
          f"（{speedup:.1f}× 改善）")

    verdict = {
        "per_line_ok": after["per_line_us"] <= PER_LINE_US_MAX,
        "block_ok": after["block_max_ms"] <= BLOCK_MAX_MS,
    }
    verdict["pass"] = all(verdict.values())
    print(
        f"\n[verdict] {'PASS' if verdict['pass'] else 'FAIL'} "
        f"(per_line {after['per_line_us']}us <= {PER_LINE_US_MAX}us ? {verdict['per_line_ok']}; "
        f"block_max {after['block_max_ms']}ms <= {BLOCK_MAX_MS}ms ? {verdict['block_ok']})",
        flush=True,
    )

    set_result_tag(args.tag)
    save_result(
        "log_burn",
        {
            "metric": "log_burn",
            "settings": {"lines": args.lines},
            "before": before,
            "after": after,
            "speedup": round(speedup, 2),
            "thresholds": {"per_line_us": PER_LINE_US_MAX, "block_max_ms": BLOCK_MAX_MS},
            "verdict": verdict,
        },
    )
    return 0 if verdict["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
