#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工具执行效率基线（grep / glob / read 分页 / bash 往返 / 结果序列化落盘）。

口径
----
全部直接调用**真实工具实现**（plugins/system-core/tools/file_tools.py、
terminal_tools.py，结果落盘走 plugins/tool_runtime/execution/tool_result_persister.py），
不复制算法、不改业务代码；测量设施只负责计时与汇总。

- 无 GUI、无 DriFox 主进程依赖，可直接 python 运行。
- 每项先预热 2 次丢弃（避开首次磁盘/模块加载与目录项缓存），再跑 --rounds
  次（默认 5），输出中位数 / min / max / 标准差。
- 落盘类指标写入临时 DRIFOX_DATA_DIR，跑完删除，不污染真实 .drifox。
- 搜索根缺省自动取项目内「层数最深」的真实源码目录（排除缓存/构建/版本库），
  实测目录、文件数与字节数写进 meta，对照前先核对这几项再比数字。

噪声与对照纪律（Windows 11 / Py3.14.2 / 5 轮中位实测）
----
- 稳定项：grep 复跑漂移 ±2%、bash 往返 ±4%。
- 小值项：glob / read 首屏 / serialize 绝对值 <25ms，中位复跑漂移可达 60%，
  判回归要把 --rounds 提到 10 或直接比 min。
- 对照必须同机、同一 --dir、同 rounds，且 meta.search_root_files /
  search_root_bytes / read_file_lines 三项一致；否则先查口径再谈回归。

改造前后对照标准流程
----
1) 改造前：uv run python benchmarks/bench_tool_exec.py --dir plugins --rounds 10 \
     --json > .perf_out/tool_exec_before_<日期>.json
2) 改造后：同机、同 --dir、同 --rounds 再跑一遍，输出 _after_<日期>.json
3) 出百分比：uv run python benchmarks/bench_tool_exec.py --diff \
     .perf_out/tool_exec_before_<日期>.json .perf_out/tool_exec_after_<日期>.json
   先看头部 meta 是否一致，再看判定；判定阈值 grep ±2% / bash ±4% / 其余 ±5%，
   <25ms 的指标改用 ±30%（同代码复跑噪声上限）并标「需 --rounds 10 或比 min 复核」。
   有回归时退出码 1；小值项判「回归」先看 min 再下结论。

用法
----
  uv run python benchmarks/bench_tool_exec.py
  uv run python benchmarks/bench_tool_exec.py --rounds 5 --json > before.json
  uv run python benchmarks/bench_tool_exec.py --diff before.json after.json
  uv run python benchmarks/bench_tool_exec.py --only grep,bash
  uv run python benchmarks/bench_tool_exec.py --dir plugins --out .perf_out/tool_exec.json
"""

from __future__ import annotations

import argparse
import gc
import importlib.util
import json
import os
import platform
import shutil
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = PROJECT_ROOT / "plugins" / "system-core" / "tools"
SCHEMA = "drifox.tool-exec-bench/1"

# 探测源码目录时跳过的目录：缓存/构建产物/版本库/运行数据，均不代表源码规模
_SKIP_DIRS = frozenset(
    {
        ".git", ".venv", "venv", "dist", "build", "node_modules", "__pycache__",
        ".drifox", ".drifox-test", ".drifox6", ".pytest_cache", ".ruff_cache",
        ".mypy_cache", ".idea", ".vscode", ".worktrees", ".codegraph", ".probe",
        "tmp", "logs", "cur",
    }
)

# 大文件口径：源码与文档；排除 *_rc.py（Qt 资源自动生成，随图标变动）
_READ_SUFFIXES = (".py", ".md")
_READ_MAX_BYTES = 3 * 1024 * 1024

GROUPS = ("grep", "glob", "read", "bash", "persist")

def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT))
    except Exception:
        return str(path)

def _load_plugin_module(filename: str, alias: str):
    """按文件路径加载插件工具模块（与插件 loader 同为文件级加载，不建包）。"""
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    spec = importlib.util.spec_from_file_location(alias, TOOLS_DIR / filename)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载插件模块: {TOOLS_DIR / filename}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def _walk_stats(top: Path) -> tuple[int, int, int]:
    """返回 (最大相对深度, 文件数, 总字节数)；跳过缓存/构建目录与隐藏目录。"""
    files = 0
    total_bytes = 0
    max_depth = 0
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames[:] = [
            d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")
        ]
        rel = Path(dirpath).relative_to(top)
        max_depth = max(max_depth, 0 if str(rel) == "." else len(rel.parts))
        for name in filenames:
            files += 1
            try:
                total_bytes += (Path(dirpath) / name).stat().st_size
            except OSError:
                pass
    return max_depth, files, total_bytes

def _pick_deepest_dir() -> tuple[Path, int, int, int]:
    """项目内层数最深的真实源码目录（平局取文件数多者）。"""
    best: tuple[int, int, Path, int] | None = None
    for entry in sorted(PROJECT_ROOT.iterdir()):
        if not entry.is_dir() or entry.name in _SKIP_DIRS or entry.name.startswith("."):
            continue
        depth, files, total_bytes = _walk_stats(entry)
        if files == 0:
            continue
        cand = (depth, files, entry, total_bytes)
        if best is None or cand[:2] > best[:2]:
            best = cand
    if best is None:
        raise SystemExit("未找到可用的源码目录")
    return best[2], best[0], best[1], best[3]

def _pick_large_file() -> tuple[Path, int]:
    """项目内最大的真实文本文件（源码/文档，排除自动生成资源）。"""
    best: tuple[int, Path] | None = None
    for entry in sorted(PROJECT_ROOT.iterdir()):
        if not entry.is_dir() or entry.name in _SKIP_DIRS or entry.name.startswith("."):
            continue
        for dirpath, dirnames, filenames in os.walk(entry):
            dirnames[:] = [
                d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")
            ]
            for name in filenames:
                if not name.endswith(_READ_SUFFIXES) or name.endswith("_rc.py"):
                    continue
                path = Path(dirpath) / name
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                if size > _READ_MAX_BYTES:
                    continue
                if best is None or size > best[0]:
                    best = (size, path)
    if best is None:
        raise SystemExit("未找到可用的大文件")
    size, path = best
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        lines = sum(1 for _ in f)
    return path, lines

def _timeit(fn, rounds: int, extra: dict | None = None, warmup: int = 2) -> dict:
    """预热 warmup 次丢弃后计时 rounds 次；返回 (毫秒统计, 最后一次返回值)。

    预热取 2：首轮只热页缓存，目录项与线程池仍可能冷启动（实测首次全扫
    比稳态慢 25%~55%），预热 2 次后数字才可跨轮对照。
    """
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
    data = {
        "n": len(ordered),
        "median_ms": round(statistics.median(ordered), 2),
        "min_ms": round(ordered[0], 2),
        "max_ms": round(ordered[-1], 2),
        "stdev_ms": round(statistics.pstdev(ordered), 2) if len(ordered) > 1 else 0.0,
    }
    if extra:
        data["extra"] = extra
    return data, last

# ============================== 各类度量 ==============================

def bench_grep(file_tools, root: Path, rounds: int) -> dict:
    """a1) grep 全目录扫描（默认路径：不设 max_matches）。"""
    ctx = {"workdir": str(PROJECT_ROOT)}
    kwargs = {"pattern": r"def register\(", "path": str(root), "include": "*.py"}

    def run():
        return file_tools._grep_impl(ctx, **kwargs)

    stat, last = _timeit(run, rounds, {"pattern": kwargs["pattern"], "include": "*.py"})
    stat["extra"]["result_chars"] = len(last.content or "")
    stat["extra"]["success"] = bool(last.success)
    return stat

def bench_glob(file_tools, root: Path, rounds: int) -> dict:
    """a2) glob 全目录匹配。"""
    ctx = {"workdir": str(PROJECT_ROOT)}
    kwargs = {"pattern": "**/*.py", "path": str(root)}

    def run():
        return file_tools._glob_impl(ctx, **kwargs)

    stat, last = _timeit(run, rounds, {"pattern": kwargs["pattern"]})
    stat["extra"]["result_chars"] = len(last.content or "")
    stat["extra"]["success"] = bool(last.success)
    return stat

def bench_read(file_tools, target: Path, total_lines: int, rounds: int) -> dict:
    """b) read 分页：首屏 500 行 + 中段翻页 500 行。"""
    ctx = {"workdir": str(PROJECT_ROOT)}
    mid = max(1, total_lines // 2)
    out = {}
    for key, start in (("read.first_page", 1), ("read.deep_page", mid)):
        kwargs = {"path": str(target), "startline": start}

        def run(kwargs=kwargs):
            return file_tools._read_impl(ctx, **kwargs)

        stat, last = _timeit(run, rounds, {"startline": start, "file_lines": total_lines})
        stat["extra"]["result_chars"] = len(last.content or "")
        stat["extra"]["success"] = bool(last.success)
        out[key] = stat
    return out

def bench_bash(terminal_tools, rounds: int) -> dict:
    """c) bash 往返：无 shell 元字符（argv 路径）与管道（shell 路径）各一项。"""
    ctx = {"workdir": str(PROJECT_ROOT)}
    cases = {
        "bash.argv_roundtrip": "echo ok",
        "bash.shell_roundtrip": "echo ok | findstr ok",
    }
    out = {}
    for key, command in cases.items():
        def run(command=command):
            return terminal_tools._bash_impl(ctx, command=command)

        stat, last = _timeit(run, rounds, {"command": command})
        stat["extra"]["success"] = bool(last.success)
        out[key] = stat
    return out

def _big_result_content(round_no: int, target_chars: int = 200_000) -> str:
    """构造与 grep 输出同形态的大结果（约 200KB），每轮内容唯一以保证真落盘。"""
    line = 'plugins/system-core/tools/file_tools.py:795:    def _grep_impl(tool_ctx, **kwargs):'
    times = max(1, target_chars // (len(line) + 1))
    body = "\n".join(f"{i}:{line}" for i in range(times))
    return f"搜索到 1 个文件:\n{body}\n# round {round_no}"

def bench_persist(rounds: int, keep_data: bool = False) -> dict:
    """d) 单次工具结果的序列化 + 落盘。

    - result.serialize_persist_200k：ToolResult.to_dict → orjson.dumps → 原子写
      （与 ToolResultPersister._write_atomic 同一落盘方法）
    - result.persist_pipeline_200k：走 ToolResultPersister.process 端到端
      （阈值判定 + 内容格式化 + meta 序列化 + 双文件原子写 + 预览渲染）
    """
    data_dir = Path(tempfile.mkdtemp(prefix="drifox-toolbench-"))
    os.environ["DRIFOX_DATA_DIR"] = str(data_dir)
    try:
        from plugins.tool_runtime.execution.tool_result_persister import ToolResultPersister
        from plugins.tool_runtime.toolkit.result import ToolResult

        try:
            from loguru import logger

            logger.remove()  # 落盘日志不进测量输出
        except Exception:
            pass

        try:
            import orjson

            serializer = "orjson"
            encode = lambda obj: orjson.dumps(obj)  # noqa: E731
        except Exception:  # 兜底：与项目依赖对齐，缺包时退标准库并如实标注
            serializer = "json"
            encode = lambda obj: json.dumps(obj, ensure_ascii=False).encode("utf-8")  # noqa: E731

        persister = ToolResultPersister("bench-tool-exec")
        out = {}
        # 内容预生成在计时区外：测量的是序列化+落盘，不是字符串拼接
        contents = {n: _big_result_content(n) for n in range(1, rounds + 3)}

        # d1: 序列化 + 原子写（同名覆盖，单次落盘稳态代价）
        def serialize_run():
            result = ToolResult(True, content=contents[1])
            raw = encode(result.to_dict())
            path = data_dir / "serialize_probe.json"
            ToolResultPersister._write_atomic(path, raw)
            return len(raw)

        stat, last = _timeit(
            serialize_run,
            rounds,
            {"serializer": serializer, "overwrite_same_path": True},
        )
        stat["extra"]["bytes"] = last
        out["result.serialize_persist_200k"] = stat

        # d2: 端到端持久化管线（每轮独立 tool_call_id + 唯一内容）
        counter = {"n": 0}

        def pipeline_run():
            counter["n"] += 1
            n = counter["n"]
            tool_results = [
                {
                    "role": "tool",
                    "tool_call_id": f"call_bench_{n}",
                    "name": "grep",
                    "content": contents[n],
                    "success": True,
                }
            ]
            processed, stats = persister.process(tool_results, single_threshold=50_000)
            return stats

        stat, last = _timeit(
            pipeline_run, rounds, {"threshold_chars": 50_000, "serializer": serializer}
        )
        stat["extra"]["persisted_count"] = last.persisted_count
        stat["extra"]["saved_chars"] = last.saved_chars
        out["result.persist_pipeline_200k"] = stat
        return out
    finally:
        if not keep_data:
            shutil.rmtree(data_dir, ignore_errors=True)
        os.environ.pop("DRIFOX_DATA_DIR", None)

# ============================== 输出 ==============================

_DESC = {
    "grep.dir_scan": "grep 扫最深源码目录（并行路径，不设上限）",
    "glob.pattern_scan": "glob **/*.py 扫同一目录",
    "read.first_page": "read 大文件首屏 500 行",
    "read.deep_page": "read 大文件中段翻页 500 行",
    "bash.argv_roundtrip": "bash 往返（无元字符，argv 直执行）",
    "bash.shell_roundtrip": "bash 往返（管道，走 cmd.exe）",
    "result.serialize_persist_200k": "ToolResult→dict→orjson→原子写（约 200KB）",
    "result.persist_pipeline_200k": "ToolResultPersister.process 端到端（约 200KB）",
}

def _print_table(metrics: dict) -> None:
    print("\n===== 工具执行效率基线 =====")
    print(f"{'指标':34s}{'n':>3s}{'median(ms)':>12s}{'min':>10s}{'max':>10s}  说明")
    for key in _DESC:
        stat = metrics.get(key)
        if not stat:
            continue
        print(
            f"{key:34s}{stat['n']:>3d}{stat['median_ms']:>12.2f}"
            f"{stat['min_ms']:>10.2f}{stat['max_ms']:>10.2f}  {_DESC[key]}"
        )

# ============================== 对照 ==============================

# 判定容差（%）：与 docstring「噪声与对照纪律」一致
_TOL_PCT = {"grep": 2.0, "bash": 4.0}
_DEFAULT_TOL_PCT = 5.0
# 小值项（中位 <25ms）噪声大：同代码 10 轮复跑实测偏差最大 30%，故单列容差，
# 否则 serialize / glob 这类指标每批都会假红。
_SMALL_MS = 25.0
_SMALL_TOL_PCT = 30.0
# 对照前必须一致的口径字段（漂移了先查口径，别急着判回归）
_META_KEYS = ("search_root", "search_root_files", "search_root_bytes", "read_file_lines", "rounds")

def _verdict(key: str, old_ms: float, new_ms: float) -> tuple[float, str, str]:
    """按分组容差判改善/持平/回归；<25ms 的指标用 ±30% 容差并标需复核。"""
    small = min(old_ms, new_ms) < _SMALL_MS
    tol = _SMALL_TOL_PCT if small else _TOL_PCT.get(key.split(".")[0], _DEFAULT_TOL_PCT)
    delta = (new_ms - old_ms) / old_ms * 100.0 if old_ms else 0.0
    if abs(delta) < tol:
        verdict = "持平"
    elif delta < 0:
        verdict = "改善"
    else:
        verdict = "回归"
    note = "小值项：需 --rounds 10 或比 min 复核" if small else ""
    return delta, verdict, note

def _diff(old_path: str, new_path: str) -> int:
    """对齐两份 --json 产物输出对照表；有回归返回 1，口径漂移只告警不改判定。"""
    with open(old_path, encoding="utf-8") as f:
        old = json.load(f)
    with open(new_path, encoding="utf-8") as f:
        new = json.load(f)

    old_meta, new_meta = old.get("meta", {}), new.get("meta", {})
    print("\n===== 改造前后对照 =====")
    print(f"old: {old_path} (ts={old_meta.get('ts')})")
    print(f"new: {new_path} (ts={new_meta.get('ts')})")
    drift = [k for k in _META_KEYS if old_meta.get(k) != new_meta.get(k)]
    if drift:
        for k in drift:
            print(f"[WARN] meta.{k} 不一致: {old_meta.get(k)} → {new_meta.get(k)}（口径漂移，先核对再判回归）")
    else:
        print(
            f"口径一致: search_root={new_meta.get('search_root')} "
            f"files={new_meta.get('search_root_files')} "
            f"bytes={new_meta.get('search_root_bytes')} "
            f"read_lines={new_meta.get('read_file_lines')} rounds={new_meta.get('rounds')}"
        )

    old_m, new_m = old.get("metrics", {}), new.get("metrics", {})
    for key in sorted(set(old_m) ^ set(new_m)):
        print(f"[WARN] 指标只在一侧存在，已跳过: {key}")

    print(
        f"\n{'指标':34s}{'old(ms)':>10s}{'new(ms)':>10s}{'delta':>10s}  {'判定':6s}备注"
    )
    regressions = 0
    for key in _DESC:
        if key not in old_m or key not in new_m:
            continue
        old_ms = float(old_m[key]["median_ms"])
        new_ms = float(new_m[key]["median_ms"])
        delta, verdict, note = _verdict(key, old_ms, new_ms)
        if verdict == "回归":
            regressions += 1
        print(
            f"{key:34s}{old_ms:>10.2f}{new_ms:>10.2f}{delta:>+9.2f}%  {verdict:6s}{note}"
        )
    print(f"\n回归 {regressions} 项；退出码 {1 if regressions else 0}")
    return 1 if regressions else 0

def main() -> None:
    ap = argparse.ArgumentParser(description="工具执行效率基线（无 GUI，可复跑）")
    ap.add_argument("--rounds", type=int, default=5, help="每项重复次数（默认 5，最小 3）")
    ap.add_argument("--dir", default="", help="grep/glob 搜索根，缺省自动取最深源码目录")
    ap.add_argument("--only", default="", help=f"只跑指定组，逗号分隔；可选 {','.join(GROUPS)}")
    ap.add_argument("--json", action="store_true", help="只输出 JSON（便于重定向对照）")
    ap.add_argument("--out", default="", help="把 JSON 结果同时写入该路径")
    ap.add_argument("--keep-data", action="store_true", help="保留落盘测量的临时数据目录")
    ap.add_argument(
        "--diff",
        nargs=2,
        metavar=("OLD", "NEW"),
        help="只做对照：读取两份 --json 产物，输出 old/new/delta%%/判定；有回归退出码 1",
    )
    args = ap.parse_args()

    if args.diff:
        sys.exit(_diff(*args.diff))

    rounds = max(3, args.rounds)
    groups = tuple(x.strip() for x in args.only.split(",") if x.strip()) or GROUPS
    bad = [g for g in groups if g not in GROUPS]
    if bad:
        raise SystemExit(f"未知组: {bad}；可选 {GROUPS}")

    sys.path.insert(0, str(PROJECT_ROOT))
    from drifox_zero import configure

    configure(PROJECT_ROOT)
    if args.dir:
        search_root = Path(args.dir)
        if not search_root.is_absolute():
            search_root = PROJECT_ROOT / search_root
        depth, files, root_bytes = _walk_stats(search_root)
    else:
        search_root, depth, files, root_bytes = _pick_deepest_dir()
    large_file, large_lines = _pick_large_file()

    file_tools = _load_plugin_module("file_tools.py", "bench_file_tools") if (
        {"grep", "glob", "read"} & set(groups)
    ) else None
    terminal_tools = _load_plugin_module("terminal_tools.py", "bench_terminal_tools") if (
        "bash" in groups
    ) else None

    metrics: dict[str, dict] = {}
    if "grep" in groups:
        metrics["grep.dir_scan"] = bench_grep(file_tools, search_root, rounds)
    if "glob" in groups:
        metrics["glob.pattern_scan"] = bench_glob(file_tools, search_root, rounds)
    if "read" in groups:
        metrics.update(bench_read(file_tools, large_file, large_lines, rounds))
    if "bash" in groups:
        metrics.update(bench_bash(terminal_tools, rounds))
    if "persist" in groups:
        metrics.update(bench_persist(rounds, keep_data=args.keep_data))

    report = {
        "meta": {
            "schema": SCHEMA,
            "ts": datetime.now().isoformat(timespec="seconds"),
            "platform": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(),
            "root": str(PROJECT_ROOT),
            "rounds": rounds,
            "search_root": _rel(search_root),
            "search_root_depth": depth,
            "search_root_files": files,
            "search_root_bytes": root_bytes,
            "read_file": _rel(large_file),
            "read_file_lines": large_lines,
            "read_page_lines": 500,
            "persist_content_chars": 200_000,
        },
        "metrics": metrics,
    }

    if args.out:
        out_path = Path(args.out)
        if not out_path.is_absolute():
            out_path = PROJECT_ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    print(
        f"搜索根: {report['meta']['search_root']} "
        f"(depth={depth}, files={files}) | 大文件: {report['meta']['read_file']} "
        f"({large_lines} 行) | rounds={rounds}"
    )
    _print_table(metrics)
    if args.out:
        print(f"\nJSON: {args.out}")

if __name__ == "__main__":
    main()
