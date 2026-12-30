"""Pulse 本地宿主。只加载入口与清单要求的服务，不安装到桌面。"""

import argparse
import asyncio
import json
import random
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from drifox_zero import ServiceProject

ROOT = Path(__file__).resolve().parent
TARGET = ROOT / "pulse-report"
TEMPLATE = ROOT / "dashboard.html"


def sample():
    """固定种子，模拟三段持续时间不同的故障，加入重复记录、坏数据及乱序。"""
    rng = random.Random(42)
    rows = []
    start = int(datetime(2026, 12, 29, 1, tzinfo=UTC).timestamp())
    for minute in range(60):
        for route, base, volume in [
            ("/v1/chat", 420, 42),
            ("/v1/search", 180, 34),
            ("/v1/embed", 290, 28),
            ("/v1/files", 105, 12),
        ]:
            for _ in range(volume + rng.randint(-7, 7)):
                ms = int(base * rng.uniform(0.52, 1.41))
                status = 200
                if route == "/v1/chat" and 11 <= minute <= 16:
                    ms += 1100 - 165 * abs(minute - 13)
                if route == "/v1/search" and 31 <= minute <= 34 and rng.random() < 0.48:
                    status = 429
                if route == "/v1/embed" and 45 <= minute <= 51:
                    ms += 1700 - 340 * abs(minute - 48)
                    if rng.random() < 0.40:
                        status = 503
                at = start + minute * 60 + rng.randrange(60)
                rows.append(dict(id=f"req-{len(rows)}", at=at, route=route, ms=ms, status=status))
    rows += rows[:19] + [None, {}, {"ms": -1}]
    rng.shuffle(rows)
    return rows


def read_rows(path):
    if path is None:
        return sample()
    with path.open("rb") as stream:
        raw = stream.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("输入超过 4 MiB")
    rows = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        if len(rows) == 10000:
            raise ValueError("超过 10000 条请求")
        try:
            row = json.loads(line)
            # 未知字段不跨进程传递。保留坏行计数，避免把失败行当作缺失样本。
            item = (
                {key: row.get(key) for key in ("id", "at", "ms", "route", "status")} if isinstance(row, dict) else None
            )
            json.dumps(item, allow_nan=False, ensure_ascii=False).encode()
        except ValueError, RecursionError:
            item = None
        rows.append(item)
    return rows


def save_report(report, path, *, demo):
    data = json.dumps({**report, "demo": demo}, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    page = TEMPLATE.read_text(encoding="utf-8").replace("__PULSE_DATA__", data.replace("<", r"\u003c"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as file:
        file.write(page.encode())
        file.close()
        Path(file.name).replace(path)


async def replay(args):
    runtimes = {("pulse-ingest", "node"): args.node, ("pulse-stats", "swift"): args.swift}
    limits = {"p95": args.p95, "error_pct": args.error_pct}
    previous = None
    failed = False
    async with ServiceProject(TARGET, runtimes=runtimes) as project:
        initial = True
        while True:
            try:
                # 不扫描未选中的服务目录。外部进程握手和健康检查完成后才读新版。
                changed = project.changed if initial else await project.reload()
                initial = False
                stamps = tuple(path.stat().st_mtime_ns for path in (TEMPLATE, args.input) if path)
                if changed or previous != stamps:
                    rows = read_rows(args.input)
                    report = await project.call("analyze", rows, limits)
                    save_report(report, args.out, demo=args.input is None)
                    previous = stamps
                    failed = False
                    quality = report["quality"]
                    print(
                        f"{', '.join(changed) or '数据或界面'}  ·  {quality['accepted']}/{quality['input']} 条有效"
                        f"  ·  {len(report['series'][0]['incidents'])} 段异常  ·  {args.out.resolve()}",
                        flush=True,
                    )
            except Exception as exc:
                if not args.watch:
                    raise
                if not failed:
                    print(f"{type(exc).__name__}，报告未更新。修复后自动重试。", file=sys.stderr, flush=True)
                previous = None
                failed = True
            if not args.watch:
                break
            await asyncio.sleep(0.8)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", required=True, type=Path, help="可信 Node.js 24+ 的绝对路径")
    parser.add_argument("--swift", required=True, type=Path, help="可信 Swift 解释器的绝对路径")
    parser.add_argument("--input", type=Path, help="本地 JSONL 文件，默认使用模拟数据")
    parser.add_argument("--out", type=Path, default=Path("pulse.html"), help="输出 HTML，重复运行时替换该报告")
    parser.add_argument("--p95", type=int, default=800, help="P95 延迟上限，单位为毫秒")
    parser.add_argument("--error-pct", type=int, default=5, help="每窗失败率上限，单位为百分比")
    parser.add_argument("--watch", action="store_true", help="持续检测已选服务、数据和界面，保存后重新生成报告")
    args = parser.parse_args()
    for path in (args.node, args.swift):
        if not path.is_absolute() or not path.is_file():
            parser.error("请传入本机可信 node 与 swift 的绝对路径")
    if args.out.suffix.lower() != ".html" or args.out.resolve() in {TEMPLATE, args.input and args.input.resolve()}:
        parser.error("请指定独立的 .html 报告路径")
    try:
        asyncio.run(replay(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
