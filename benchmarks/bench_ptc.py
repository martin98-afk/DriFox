#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PTC（programmatic tool calling）编排效率基准。

口径
----
全部走**真实链路**：ToolRegistry 真实插件注册 → ToolExecutor → ModelExchange
审批回调 → programmatic 的 隔离 QuickJS 子进程→ 子工具真实实现。
不复制算法、不 mock 工具，测量设施只负责发调用、计时、汇总。

- 直调基线 = 同一 worker 上逐次调用 read（每回合 1 个 tool_call），与 PTC 唯一的
  差别是少了「JS 子进程 + 管道 IPC」这一层，因此差值即 PTC 的净开销。
- 每项预热 2 次丢弃，再跑 --rounds 次（默认 5），报告 n / 中位 / min / max / stdev。
- 冷启动单列：进程内第一次 PTC 调用（含宿主惰性加载与启动器初始化）。

已知口径限制（结论必须带着看）
----
1) meta.launcher 记录首次实际启动路径。POSIX 源码环境可预加载独立解释器，
   Windows / 打包或不可用时 spawn 会重新导入宿主主模块。PTC_BENCH_HEAVY_MAIN=1 模拟桌面导入。
2) 无 GUI、无模型推理延迟；这里量的是工具层耗时，不含 LLM 生成时间。
3) 全部文件已进页缓存，属热缓存 IO；冷盘会放大并行收益。

用法
----
  uv run python benchmarks/bench_ptc.py
  uv run python benchmarks/bench_ptc.py --rounds 10 --json > .perf_out/ptc.json
  uv run python benchmarks/bench_ptc.py --only engine,parallel
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# 重宿主开关：spawn 会重新 import 主模块，此处模拟 main.py 同源的 GUI+app 导入链。
HEAVY_MAIN = os.environ.get("PTC_BENCH_HEAVY_MAIN") == "1"
if HEAVY_MAIN:
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from plugins.qt_frontend.qt import setFontFamilies  # noqa: F401

        from plugins.conversation_engine.core.workers.model_exchange import ModelExchange  # noqa: F401
    except Exception as exc:  # 装不上 GUI 栈时降级为轻宿主，并在 meta 里标出来
        HEAVY_MAIN = f"failed: {type(exc).__name__}"

SCHEMA = "drifox.ptc-bench/1"
GROUPS = ("engine", "output", "batch", "parallel", "direct", "volume", "fail")
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "dist",
        "build",
        "node_modules",
        "__pycache__",
        ".drifox",
        ".drifox-test",
        ".drifox6",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".idea",
        ".vscode",
        ".worktrees",
        ".codegraph",
        ".probe",
        "tmp",
        "logs",
        "cur",
        "images",
        "icons",
    }
)


# ============================== 宿主构造 ==============================


def build_worker():
    """真实插件注册 + ToolExecutor + 全放行审批回调的最小 Worker。"""
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    import plugins.tool_runtime.toolkit as tools_pkg

    # 避免别名查询触发全局插件 watcher，污染后续测量
    tools_pkg._plugin_tools_loaded = True

    from plugins.tool_runtime.execution.tool_executor import ToolExecutor
    from plugins.conversation_engine.core.workers.model_exchange import ModelExchange
    from plugins.tool_runtime.loaders.plugin_tool_loader import _run_register
    from plugins.tool_runtime.toolkit.registry import ToolRegistry

    try:
        from loguru import logger

        logger.remove()  # 工具执行日志不进测量输出
    except Exception:
        pass

    reg = ToolRegistry()
    ToolRegistry._instance = reg
    root = PROJECT_ROOT / "plugins"
    for plugin, filename in (("system-core", "file_tools"), ("system-ptc", "programmatic")):
        assert _run_register(reg, plugin, root / plugin / "tools" / f"{filename}.py", root, {}), plugin
    executor = ToolExecutor(workdir=str(PROJECT_ROOT))
    names = ("programmatic", "glob", "list", "read", "grep", "write")
    worker = ModelExchange(
        [],
        [],
        {},
        tools=[reg.get(n).schema for n in names],
        tool_executor=executor,
        permission_check_callback=lambda *_: "allow",
    )
    return worker


def run_turn(worker, calls: list[tuple[str, dict]]) -> tuple[float, list[dict]]:
    """一次 Fox 会话回合：派发 calls，返回 (毫秒, 结果行)。"""
    worker._current_tool_calls = {
        f"c{i}": {
            "id": f"c{i}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
        }
        for i, (name, args) in enumerate(calls)
    }
    t0 = time.perf_counter()
    from tests.runtime_probe import dispatch_calls
    rows = dispatch_calls(worker)
    return (time.perf_counter() - t0) * 1000.0, rows


def ptc(worker, code: str, timeout: int = 20) -> tuple[float, dict]:
    ms, rows = run_turn(worker, [("programmatic", {"code": code, "description": "ptc bench", "timeout": timeout})])
    return ms, rows[0]


def _phases(row: dict) -> dict:
    value = row.get("trace_phases")
    return value if isinstance(value, dict) else {}


def direct(worker, name: str, args: dict) -> tuple[float, dict]:
    ms, rows = run_turn(worker, [(name, args)])
    return ms, rows[0]


# ============================== 采样 ==============================


def measure(fn, rounds: int, warmup: int = 2) -> tuple[dict, object]:
    """预热 warmup 次丢弃，再计时 rounds 次；返回 (统计, 最后一次返回值)。"""
    for _ in range(max(1, warmup)):
        fn()
    gc.collect()
    samples: list[float] = []
    last = None
    for _ in range(rounds):
        t0 = time.perf_counter()
        last = fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    ordered = sorted(samples)
    return {
        "n": len(ordered),
        "median_ms": round(statistics.median(ordered), 2),
        "min_ms": round(ordered[0], 2),
        "max_ms": round(ordered[-1], 2),
        "stdev_ms": round(statistics.pstdev(ordered), 2) if len(ordered) > 1 else 0.0,
    }, last


# ============================== 目标样本 ==============================


def targets(count: int, lines: int) -> list[str]:
    """稳定的一组真实源文件（相对路径，posix 形式）。"""
    found: list[Path] = []
    for entry in sorted(PROJECT_ROOT.iterdir()):
        if not entry.is_dir() or entry.name in _SKIP_DIRS or entry.name.startswith("."):
            continue
        for dirpath, dirnames, filenames in __import__("os").walk(entry):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
            for name in sorted(filenames):
                if not name.endswith(".py"):
                    continue
                path = Path(dirpath) / name
                try:
                    if path.stat().st_size < 8_000:
                        continue
                except OSError:
                    continue
                found.append(path)
                if len(found) >= count:
                    return [p.relative_to(PROJECT_ROOT).as_posix() for p in found]
    return [p.relative_to(PROJECT_ROOT).as_posix() for p in found]


def big_files(count: int) -> list[str]:
    """行数最多的若干文本文件，用于并行与吞吐测量。"""
    best: list[tuple[int, Path]] = []
    for entry in sorted(PROJECT_ROOT.iterdir()):
        if not entry.is_dir() or entry.name in _SKIP_DIRS or entry.name.startswith("."):
            continue
        for dirpath, dirnames, filenames in __import__("os").walk(entry):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
            for name in filenames:
                if not name.endswith((".py", ".md")) or name.endswith("_rc.py"):
                    continue
                path = Path(dirpath) / name
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                if size > 4 * 1024 * 1024:
                    continue
                best.append((size, path))
                if len(best) > 400:
                    best.sort(reverse=True)
                    best = best[: count * 4]
    best.sort(reverse=True)
    return [p.relative_to(PROJECT_ROOT).as_posix() for _, p in best[:count]]


# ============================== 被测程序 ==============================


def js_serial_reads(paths: list[str], lines: int) -> str:
    return (
        f"const paths={json.dumps(paths)};"
        "const out=[];"
        "for(const p of paths){const r=tools.read({path:p,endline:" + str(lines) + "});"
        "out.push(r.text?r.text.length:0);}"
        "emit({n:out.length,chars:out.reduce((a,b)=>a+b,0)});"
    )


def js_parallel_reads(paths: list[str], lines: int) -> str:
    return (
        f"const paths={json.dumps(paths)};"
        "const rows=parallel(paths.map(p=>()=>tools.read({path:p,endline:" + str(lines) + "})));"
        "emit({n:rows.length,ok:rows.filter(r=>r.ok).length,"
        "chars:rows.reduce((a,r)=>a+((r.text||'').length),0)});"
    )


def js_single_read(path: str, lines: int) -> str:
    return (
        f"const r=tools.read({{path:{json.dumps(path)},endline:{lines}}});"
        "emit({chars:r.text.length,next:r.next_startline});"
    )


_GREP_JOBS = [["QWidget", "app"], ["def register", "plugins"], ["class ", "app"], ["import ", "tests"]]


def js_defer(paths: list[str]) -> str:
    return (
        f"const paths={json.dumps(paths)};"
        "const rows=await Promise.all(paths.map(p=>tools.defer('read',{path:p,endline:120})));"
        "emit({n:rows.length,ok:rows.filter(r=>r.ok).length,"
        "chars:rows.reduce((a,r)=>a+((r.text||'').length),0)});"
    )


def js_greps(mode: str) -> str:
    jobs = json.dumps(_GREP_JOBS)
    if mode == "serial":
        return (
            f"const jobs={jobs};const out=[];"
            "for(const [p,d] of jobs){const r=tools.grep({pattern:p,path:d,include:'*.py'});"
            "out.push((r.text||'').length);}"
            "emit({n:out.length,chars:out.reduce((a,b)=>a+b,0)});"
        )
    return (
        f"const jobs={jobs};"
        "const rows=parallel(jobs.map(([p,d])=>()=>tools.grep({pattern:p,path:d,include:'*.py'})));"
        "emit({n:rows.length,ok:rows.filter(r=>r.ok).length,"
        "chars:rows.reduce((a,r)=>a+((r.text||'').length),0)});"
    )


# ============================== 分组测量 ==============================


def bench_engine(worker, rounds: int) -> dict:
    out = {}
    stat, row = measure(lambda: ptc(worker, "emit(1)")[1], rounds)
    trace = row.get("ptc_trace") or {}
    stat["extra"] = {"phases": _phases(row), "launcher": trace.get("launcher"), "launch_ms": trace.get("launch_ms")}
    out["ptc.empty"] = stat

    schema_code = "const n=[];for(let i=0;i<20;i++){n.push(tools.schema('read').name);}emit(n.length);"
    stat, row = measure(lambda: ptc(worker, schema_code)[1], rounds)
    stat["extra"] = {"queries": 20, "phases": _phases(row)}
    out["ptc.schema_x20"] = stat
    return out


def bench_output(worker, rounds: int) -> dict:
    """每轮校验真实 QuickJS 输出，覆盖多次追加、宽字符计量和超限摘要。"""
    results = {}
    for label, code, expected in (
        ("small", "emit(1)", 1),
        ("append", "for(let i=0;i<64;i++) emit([i,'中🙂'.repeat(48)])", [[i, "中🙂" * 48] for i in range(64)]),
        ("unicode", "emit('中🙂'.repeat(4000))", "中🙂" * 4000),
        ("preview", "emit('中🙂'.repeat(100000))", None),
    ):

        def run_checked(code=code, expected=expected):
            _, row = ptc(worker, code)
            if not row.get("success"):
                raise RuntimeError(f"PTC 输出失败：{str(row.get('content'))[:100]}")
            body = row["content"]
            value = json.loads(body)
            if expected is not None:
                if value != expected:
                    raise RuntimeError("PTC 输出与输入不符")
            else:
                head, tail = value["preview"].split("\n…\n")
                if not (
                    value["truncated"]
                    and value["original_bytes"] == 700002
                    and head.startswith('"中🙂')
                    and tail.endswith('中🙂"')
                    and len((head + tail).encode()) + value["preview_omitted_bytes"] == 700002
                    and len(body.encode()) <= value["limit_bytes"] == 32768
                ):
                    raise RuntimeError("PTC 超限预览或字节核对失败")
            return len(body.encode())

        stat, size = measure(run_checked, rounds)
        stat["extra"] = {"output_bytes": size}
        results[f"ptc.emit_{label}"] = stat
    return results


def bench_batch(worker, rounds: int, paths: list[str], lines: int) -> dict:
    """固定 20 次 read，切成 1 / 4 / 20 个 PTC 程序，量化固定开销摊薄。"""
    out = {}
    n = len(paths)
    stat, row = measure(lambda: ptc(worker, js_serial_reads(paths, lines))[1], rounds)
    stat["extra"] = {"reads": n, "programs": 1, "phases": _phases(row), "emitted": _json(row)}
    out["ptc.read20_in1"] = stat

    chunks = [paths[i : i + 5] for i in range(0, n, 5)]
    stat, _ = measure(lambda: [ptc(worker, js_serial_reads(c, lines)) for c in chunks], rounds)
    stat["extra"] = {"reads": n, "programs": len(chunks)}
    out["ptc.read20_in4"] = stat

    stat, _ = measure(lambda: [ptc(worker, js_single_read(p, lines)) for p in paths], max(2, rounds // 2 + 1))
    stat["extra"] = {"reads": n, "programs": n}
    out["ptc.read20_in20"] = stat
    return out


def bench_parallel(worker, rounds: int, paths: list[str], lines: int) -> dict:
    out = {}
    stat, row = measure(lambda: ptc(worker, js_serial_reads(paths, lines))[1], rounds)
    stat["extra"] = {"reads": len(paths), "mode": "serial", "emitted": _json(row)}
    out["ptc.read20_serial"] = stat

    stat, row = measure(lambda: ptc(worker, js_parallel_reads(paths, lines))[1], rounds)
    stat["extra"] = {"reads": len(paths), "mode": "parallel4", "emitted": _json(row), "phases": _phases(row)}
    out["ptc.read20_parallel"] = stat

    # grep 是真实重 IO 场景：4 个不同 pattern 扫 app 目录
    stat, row = measure(lambda: ptc(worker, js_greps("serial"))[1], rounds)
    stat["extra"] = {"greps": 4, "mode": "serial", "emitted": _json(row)}
    out["ptc.grep4_serial"] = stat

    stat, row = measure(lambda: ptc(worker, js_greps("parallel"))[1], rounds)
    stat["extra"] = {"greps": 4, "mode": "parallel4", "emitted": _json(row)}
    out["ptc.grep4_parallel"] = stat

    # 真并发路径：defer + Promise.all（2026-12-13 版本新增）
    stat, row = measure(lambda: ptc(worker, js_defer(paths))[1], rounds)
    stat["extra"] = {
        "reads": len(paths),
        "mode": "defer/Promise.all",
        "success": row.get("success"),
        "error": (row.get("content") or "")[:120] if not row.get("success") else None,
        "emitted": _json(row),
    }
    out["ptc.defer20"] = stat
    return out


def bench_direct(worker, rounds: int, paths: list[str], lines: int) -> dict:
    """直调基线：同一 worker 上逐回合调用 read（每回合 1 个 tool_call）。"""
    out = {}
    per: list[float] = []
    chars = 0
    for _ in range(max(1, rounds)):
        total = 0.0
        chars = 0
        for path in paths:
            ms, row = direct(worker, "read", {"path": path, "endline": lines})
            total += ms
            chars += len(row.get("content") or "")
        per.append(total)
    ordered = sorted(per)
    out["direct.read20"] = {
        "n": len(ordered),
        "median_ms": round(statistics.median(ordered), 2),
        "min_ms": round(ordered[0], 2),
        "max_ms": round(ordered[-1], 2),
        "stdev_ms": round(statistics.pstdev(ordered), 2) if len(ordered) > 1 else 0.0,
        "extra": {"reads": len(paths), "rounds_included": True},
    }
    return out, chars


def bench_volume(worker, paths: list[str], lines: int) -> dict:
    """上下文成本：直调 20 次的结果字节 vs PTC 聚合后字节。"""
    direct_chars = sum(
        len(direct(worker, "read", {"path": p, "endline": lines})[1].get("content") or "") for p in paths
    )
    _, row = ptc(worker, js_serial_reads(paths, lines))
    ptc_chars = len(row.get("content") or "")
    return {
        "direct_chars": direct_chars,
        "ptc_chars": ptc_chars,
        "ratio": round(direct_chars / max(1, ptc_chars), 2),
        "reads": len(paths),
    }


def bench_fail(worker) -> dict:
    """失败与边界路径的单次代价（不采样，记录耗时与错误文本）。"""
    cases = {
        "ptc.unavailable_x20": (
            "const e=[];for(let i=0;i<20;i++){e.push(tools.call('read_not_exist',{}).code);}"
            "emit(e.filter((c,i)=>i===0));",
            20,
        ),
        "ptc.over_budget": (
            "const n=[];for(let i=0;i<129;i++){n.push(tools.list({}).items.length);}emit(n.length);",
            20,
        ),
        "ptc.timeout_1s": ("const t=Date.now();while(Date.now()-t<3000){}emit(1);", 1),
        "ptc.output_40k": ("emit('x'.repeat(40000));", 20),
        "ptc.parallel_reject_write": (
            "parallel([()=>tools.write({path:'_bench_should_not_exist.txt',content:'x',description:'bench'})]);emit(1)",
            20,
        ),
    }
    out = {}
    for key, (code, timeout) in cases.items():
        ms, row = ptc(worker, code, timeout=timeout)
        out[key] = {
            "ms": round(ms, 2),
            "ok": bool(row.get("success")),
            "error": (row.get("content") or "")[:160],
        }
    return out


# ============================== 汇总 ==============================


def derive(results: dict) -> dict:
    def med(key):
        return results.get(key, {}).get("median_ms")

    out = {}
    empty, serial = med("ptc.empty"), med("ptc.read20_serial")
    direc, par = med("direct.read20"), med("ptc.read20_parallel")
    if empty is not None and serial:
        out["engine_share_pct"] = round(empty / serial * 100, 1)
    if direc and serial:
        out["ptc_vs_direct_read20_pct"] = round((serial - direc) / direc * 100, 1)
    if serial and par:
        out["parallel_speedup_read"] = round(serial / par, 2)
    grep_serial, grep_par = med("ptc.grep4_serial"), med("ptc.grep4_parallel")
    if grep_serial and grep_par:
        out["parallel_speedup_grep"] = round(grep_serial / grep_par, 2)
    if med("ptc.read20_in1") and med("ptc.read20_in20"):
        out["batching_gain_pct"] = round(
            (med("ptc.read20_in20") - med("ptc.read20_in1")) / med("ptc.read20_in1") * 100, 1
        )
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--reads", type=int, default=20)
    ap.add_argument("--lines", type=int, default=120)
    ap.add_argument("--only", default="")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    chosen = {g.strip() for g in args.only.split(",") if g.strip()} or set(GROUPS)

    worker = build_worker()
    main_mod = sys.modules.get("__main__")
    meta = {
        "when": datetime.now().isoformat(timespec="seconds"),
        "python": sys.version.split()[0],
        "host_main": getattr(main_mod, "__file__", None),
        "heavy_main": HEAVY_MAIN,
        "read_targets": args.reads,
        "lines_per_read": args.lines,
        "rounds": args.rounds,
        "workdir": str(PROJECT_ROOT),
        "quickjs": _quickjs_version(),
    }
    paths = targets(args.reads, args.lines)
    meta["read_target_files"] = len(paths)
    meta["read_target_bytes"] = sum((PROJECT_ROOT / p).stat().st_size for p in paths)

    results: dict = {}
    # 冷启动：进程内第一次 PTC 调用，单列
    cold_ms, cold = ptc(worker, "emit(1)")
    if not cold.get("success") or cold.get("content") != "1":
        raise RuntimeError(f"PTC 冷启动失败：{str(cold.get('content'))[:160]}")
    meta["launcher"] = (cold.get("ptc_trace") or {}).get("launcher", "unknown")
    results["ptc.empty_cold"] = {
        "n": 1,
        "median_ms": round(cold_ms, 2),
        "min_ms": round(cold_ms, 2),
        "max_ms": round(cold_ms, 2),
        "stdev_ms": 0.0,
        "extra": {"note": "含宿主惰性加载与启动器初始化"},
    }

    if "engine" in chosen:
        results.update(bench_engine(worker, args.rounds))
    if "output" in chosen:
        results.update(bench_output(worker, args.rounds))
    if "batch" in chosen:
        results.update(bench_batch(worker, args.rounds, paths, args.lines))
    if "parallel" in chosen:
        results.update(bench_parallel(worker, args.rounds, paths, args.lines))
    if "direct" in chosen:
        got, _ = bench_direct(worker, args.rounds, paths, args.lines)
        results.update(got)
    if "volume" in chosen:
        results["volume.ab_20read"] = bench_volume(worker, paths, args.lines)
    if "fail" in chosen:
        results.update(bench_fail(worker))

    # 不能把拒绝、超时或空结果误计成加速。失败场景单独由 bench_fail 汇报。
    for key, stat in results.items():
        extra = stat.get("extra", {})
        emitted = extra.get("emitted")
        if emitted is not None:
            n = extra.get("reads", extra.get("greps"))
            if emitted.get("n") != n or emitted.get("ok", n) != n or not emitted.get("chars"):
                raise RuntimeError(f"{key} 未取得预期完整结果：{emitted}")

    payload = {"schema": SCHEMA, "meta": meta, "results": results, "derived": derive(results)}
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return 0
    _print_human(payload)
    return 0


def _json(row: dict) -> dict:
    try:
        value = json.loads(row.get("content") or "{}")
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _quickjs_version() -> str:
    try:
        import quickjs

        return getattr(quickjs, "__version__", "unknown")
    except Exception:
        return "missing"


def _print_human(payload: dict) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(payload["meta"], ensure_ascii=False, indent=2))
    print(f"{'metric':32} {'n':>3} {'median':>9} {'min':>8} {'max':>8} {'stdev':>7}")
    for key, row in payload["results"].items():
        if "median_ms" in row:
            print(
                f"{key:32} {row['n']:>3} {row['median_ms']:>9.2f} {row['min_ms']:>8.2f} "
                f"{row['max_ms']:>8.2f} {row['stdev_ms']:>7.2f}"
            )
        else:
            print(f"{key:32} {row}")
    print("\nderived:")
    for key, value in payload["derived"].items():
        print(f"  {key:32} {value}")


if __name__ == "__main__":
    raise SystemExit(main())
