"""真实工具 A/B。默认离线，仅传 --models 时向指定服务发送固定合成样本。"""

import argparse
import hashlib
import importlib.util
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plugins.foundation.infra.token_estimator import estimate_tokens  # noqa: E402
from tools.eol_guard import write_text_keep_eol  # noqa: E402

BASE = "bc592fad502f9f30e6ea759c92fcb69165e43f4b"
DIR = Path("plugins/system-core/tools")
FILE = "sample.py"


def load_tools(folder, rev):
    directory = ROOT / DIR
    if rev:
        rev = subprocess.check_output(
            ["git", "rev-parse", "--verify", "--end-of-options", rev + "^{commit}"], cwd=ROOT, text=True
        ).strip()
        directory = Path(folder)
        for name in ("file_tools", "_file_read_v2", "_file_edit_v2", "_path_utils", "_tool_desc"):
            source = f"{DIR.as_posix()}/{name}.py"
            raw = subprocess.check_output(["git", "show", f"{rev}:{source}"], cwd=ROOT)
            write_text_keep_eol(directory / f"{name}.py", raw.decode())
    spec = importlib.util.spec_from_file_location("bench_file_tools", directory / "file_tools.py")
    ft = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ft)
    return ft


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class Case(NamedTuple):
    name: str
    before: str
    after: str
    task: str
    failed: dict | None = None


BODY = "def value(x):\n    return x + 1\n"
BLOCK = "".join(f"    x += {i}\n" for i in range(1, 21)) + "    return x"
CASES = (
    Case("local", BODY, BODY.replace("+ 1", "+ 2"), "把加 1 改成加 2。"),
    Case(
        "duplicate",
        "def a():\n    return 0\n\ndef b():\n    return 0\n",
        "def a():\n    return 0\n\ndef b():\n    return 8\n",
        "仅将 b 的返回值改为 8。",
    ),
    Case(
        "batch",
        "a = 1\r\nb = 2\r\nc = 3\r\n",
        "a = 5\r\nb = 2\r\nc = 9\r\n",
        "一次提交，把 a 改成 5，c 改成 9，保留格式。",
    ),
    Case(
        "miss",
        "max_retries = 4\n",
        "max_retries = 7\n",
        "把 max_retries 设成 7。",
        {"oldString": "max_retries = 3", "newString": "max_retries = 7"},
    ),
    Case(
        "repair",
        "flag = False\n" + BODY,
        "flag = True\ndef value(x):\n" + BLOCK + "\n",
        "完成上次的两个修改：启用 flag，并保留上次准备的完整 20 次累加及返回代码。",
        {
            "edits": [
                {"oldString": "flag = False", "newString": "flag = True"},
                {"oldString": "    return x + 2", "newString": BLOCK},
            ]
        },
    ),
)


def setup(ft, folder, before, **read):
    state = {}
    ctx = {"workdir": folder, "services": {"window_state": {"get": state.get, "set": state.__setitem__}}}
    path = Path(folder) / FILE
    path.write_bytes(before.encode())
    result = ft._read_impl(ctx, path=FILE, **read)
    assert result.success, result.error
    return ctx, path, result.content


def offline(ft):
    """原本应拒绝的调用必须同时满足失败、未改一个字节。"""
    rows = []
    for name in (
        "local",
        "miss",
        "repair",
        "overlap",
        "overlap_eol",
        "stale_copy",
        "shift",
        "syntax",
        "hidden",
        "mixed",
    ):
        with tempfile.TemporaryDirectory() as folder:
            case = next((c for c in CASES if c.name == name), None)
            source = {
                "overlap": "# aaa\n",
                "overlap_eol": "a\r\na\na\n",
                "stale_copy": "n = 1\nb = 2\nn = 1\n",
                "shift": "first = 1\ntarget = 2\nlast = 3\n",
                "hidden": "x = 0\ny = 1\n",
                "mixed": "a = 1\r\nb = 2\nc = 3\n",
            }.get(name, case.before if case else BODY)
            read = {"endline": 1} if name in {"hidden", "stale_copy"} else {}
            ctx, path, _ = setup(ft, folder, source, **read)
            target = case.after if case else None
            if case and case.failed:
                fail = ft._edit_impl(ctx, path=FILE, **case.failed)
                assert not fail.success and path.read_bytes() == source.encode()
                old = "max_retries = 4" if name == "miss" else "    return x + 1"
                args = dict(
                    resume=fail.data["transaction"], corrections=[dict(id=1 if name == "miss" else 2, oldString=old)]
                )
            elif name == "stale_copy":
                ref = ft._read_impl(ctx, path=FILE, endline=1).data["ref"]
                source = source.replace("n = 1", "n = 8", 1)
                path.write_bytes(source.encode())
                args = dict(ref=ref, edits=[dict(start_line=1, text="n = 9")])
            elif name == "shift":
                fail = ft._multi_edit_impl(
                    ctx,
                    path=FILE,
                    edits=[dict(start_line=2, text="target = 8"), dict(oldString="typo", newString="last = 4")],
                )
                assert not fail.success and path.read_bytes() == source.encode()
                source = "head = 0\n" + source
                path.write_bytes(source.encode())
                ft._read_impl(ctx, path=FILE)
                target = source.replace("target = 2", "target = 8").replace("last = 3", "last = 4")
                args = dict(
                    resume=fail.data["transaction"],
                    corrections=[dict(id=2, oldString="last = 3", newString="last = 4")],
                )
            else:
                if name == "mixed":
                    target = source.replace("b = 2\nc = 3", "b = 4\nc = 5")
                old, new = {
                    "local": ("+ 1", "+ 2"),
                    "syntax": ("+ 1", "+ ("),
                    "hidden": ("y = 1", "y = 0"),
                    "overlap": ("aa", "b"),
                    "overlap_eol": ("a\na", "b"),
                    "mixed": ("b = 2\nc = 3", "b = 4\nc = 5"),
                }[name]
                args = dict(oldString=old, newString=new)
            result = ft._edit_impl(ctx, path=FILE, **args)
            expected = (target if target is not None else source).encode()
            actual = path.read_bytes()
            rows.append(
                dict(
                    case=name,
                    correct=result.success == (target is not None) and actual == expected,
                    wrong_write=actual != source.encode() and actual != expected,
                )
            )
    return rows


def pages(ft):
    """以默认缓存容量读取相同的 3 MiB 文件 12 页，最后回到第一页。"""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "pages.txt"
        state = {}
        ctx = {"workdir": folder, "services": {"window_state": {"get": state.get, "set": state.__setitem__}}}
        line = "x" * 1023 + "\n"
        source = ("first".ljust(1023) + "\n" + line * 3071).encode()
        path.write_bytes(source)
        refs = []
        for i in range(12):
            result = ft._read_impl(ctx, path=path.name, startline=i * 256 + 1, endline=(i + 1) * 256)
            assert result.success and result.data["ref"]
            refs.append(result.data["ref"])
        store, _ = ft._edit_engine.state(ctx)
        report = {"retained": len(store.refs), "accounted_bytes": store.size}
        result = ft._edit_impl(ctx, path=path.name, ref=refs[0], oldString="first", newString="start")
        report["correct"] = result.success and path.read_bytes() == b"start" + source[5:]
        return report


def batch_perf(ft, rounds):
    """计时包含定位、提交和实际 diff，不含准备文件、read 和断言。"""
    source = [f"line_{i} = {i}\n" for i in range(30000)]
    edits = [dict(start_line=i + 1, end_line=i + 5, text=f"updated_{i} = 1") for i in range(0, len(source), 500)]
    target = source.copy()
    for item in reversed(edits):
        target[item["start_line"] - 1 : item["end_line"]] = [item["text"] + "\n"]
    results = {}
    for label, prefix in (("current", ""), ("shifted", "inserted = 1\n")):
        values = []
        for _ in range(rounds):
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "rows.txt"
                path.write_bytes("".join(source).encode())
                state = {}
                ctx = {"workdir": folder, "services": {"window_state": {"get": state.get, "set": state.__setitem__}}}
                ref = ft._read_impl(ctx, path=path.name, endline=len(source)).data["ref"]
                if prefix:
                    path.write_bytes(prefix.encode() + path.read_bytes())
                start = time.perf_counter()
                result = ft._multi_edit_impl(ctx, path=path.name, ref=ref, edits=edits)
                values.append(round((time.perf_counter() - start) * 1000, 2))
                assert result.success and path.read_bytes() == (prefix + "".join(target)).encode(), result.error
        results[label] = {"median_ms": statistics.median(values), "samples_ms": values}
    return results


def totals(rows):
    summary = {}
    for model in sorted({row["model"] for row in rows}):
        group = [row for row in rows if row["model"] == model]
        usage = all(row.get("usage_complete") and not row.get("http_error") for row in group)
        aggregate = {
            k: sum(r.get(k, 0) for r in group) for k in ("requests", "reads", "errors", "correct", "wrong_write")
        }
        aggregate.update(cases=len(group), usage_complete=usage)
        if usage:
            for field in ("prompt", "completion"):
                aggregate[field] = sum(row[field] for row in group)
        summary[model] = aggregate
    return summary


def live(ft, model, case, url, key):
    import httpx

    schemas = [ft._EDIT_SCHEMA, ft._MULTI_EDIT_SCHEMA, ft._READ_SCHEMA]
    impl = {"edit": ft._edit_impl, "multi_edit": ft._multi_edit_impl, "read": ft._read_impl}
    report = dict(
        model=model,
        case=case.name,
        correct=False,
        requests=0,
        reads=0,
        errors=0,
        prompt=0,
        completion=0,
        usage_complete=True,
        returned_models=[],
        calls=[],
    )
    with tempfile.TemporaryDirectory() as folder, httpx.Client(timeout=60) as client:
        ctx, path, preview = setup(ft, folder, case.before, show_line_numbers=True)
        task = f"仅调用工具编辑 {FILE}，尽量节省 token，其他字节保持原样。{case.task}"
        messages = [{"role": "user", "content": task}]
        if case.failed:
            # 故障注入：模拟上下文已压缩，仅保留上一次调用与实际工具错误。
            name = "multi_edit" if "edits" in case.failed else "edit"
            args = {"path": FILE, "description": case.task, **case.failed}
            result = impl[name](ctx, **args)
            assert not result.success and path.read_bytes() == case.before.encode()
            call = {"id": "call_prev", "type": "function", "function": {"name": name, "arguments": encode(args)}}
            messages.extend(
                [
                    {"role": "assistant", "tool_calls": [call], "content": None},
                    {"role": "tool", "tool_call_id": "call_prev", "content": result.error},
                ]
            )
        else:
            messages[0]["content"] += "\n已读取，冒号前为行号：\n" + preview
        for _ in range(3):
            report["requests"] += 1
            response = client.post(
                url.rstrip("/") + "/chat/completions",
                headers={"Authorization": "Bearer " + key},
                json={
                    "model": model,
                    "messages": messages,
                    "tools": schemas,
                    "tool_choice": "required",
                    "max_completion_tokens": 1024,
                    "reasoning_effort": "low",
                },
            )
            if response.status_code != 200:
                return dict(report, http_error=response.status_code)
            data = response.json()
            if data.get("model") not in report["returned_models"]:
                report["returned_models"].append(data.get("model"))
            usage = data.get("usage") or {}
            for part in ("prompt", "completion"):
                value = usage.get(part + "_tokens")
                report["usage_complete"] &= isinstance(value, int)
                report[part] += value or 0
            if data.get("model") != model:
                return dict(report, model_mismatch=True)
            msg = data["choices"][0]["message"]
            calls = msg.get("tool_calls") or []
            if not 1 <= len(calls) <= 4:
                break
            messages.append({"role": "assistant", "tool_calls": calls, "content": msg.get("content")})
            for call in calls:
                fn = call["function"]
                report["calls"].append(fn["name"])
                name = fn["name"]
                try:
                    args = json.loads(fn["arguments"])
                except TypeError, ValueError:
                    args = {}
                # 不信任模型返回的路径、工具名或操作，不加载、不执行目标源码。
                if name not in impl or not isinstance(args, dict) or args.get("path") != FILE or "tool_ctx" in args:
                    answer = "只能操作 sample.py，参数须为 JSON 对象"
                    report["errors"] += 1
                else:
                    res = impl[name](ctx, **args)
                    answer = res.content if res.success else res.error
                    report["reads"] += int(name == "read")
                    report["errors"] += int(not res.success)
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": answer})
            if path.read_bytes() == case.after.encode():
                report["correct"] = True
                break
        report["wrong_write"] = path.read_bytes() not in (case.before.encode(), case.after.encode())
    return report


def run_live(ft, args):
    key = os.environ[args.key_env]
    if not args.url or not args.url.startswith("https://") or not key:
        raise ValueError("需指定 --url 及非空环境变量 --key-env")

    def run(job):
        model, case = job
        try:
            result = live(ft, model, case, args.url, key)
        except Exception as exc:
            result = dict(model=model, case=case.name, correct=False, exception=type(exc).__name__)
        print(encode(result), file=sys.stderr, flush=True)
        return result

    jobs = [(model, case) for _ in range(args.rounds) for case in CASES for model in args.models]
    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(run, jobs))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE)
    parser.add_argument("--version", choices=["base", "new", "both"], default="both")
    parser.add_argument("--models", nargs="+")
    parser.add_argument("--perf", action="store_true", help="测量三万行文件的批量定位与提交")
    parser.add_argument("--url")
    parser.add_argument("--key-env", default="EDIT_BENCH_KEY")
    parser.add_argument("--rounds", type=int, default=1)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds 必须大于零")
    reports = {}
    for version in ("base", "new"):
        if args.version not in ("both", version):
            continue
        with tempfile.TemporaryDirectory() as folder:
            ft = load_tools(folder, args.base if version == "base" else None)
            tools = [ft._EDIT_SCHEMA, ft._MULTI_EDIT_SCHEMA]
            summary = {
                "source_sha256": {
                    name: hashlib.sha256(Path(ft.__file__).with_name(name).read_bytes()).hexdigest()
                    for name in ("file_tools.py", "_file_edit_v2.py")
                },
                "schema_estimate": estimate_tokens(encode(tools)),
                "schema_sha256": hashlib.sha256(encode(tools).encode()).hexdigest(),
            }
            summary["offline"] = offline(ft)
            summary["pages"] = pages(ft)
            if args.perf:
                summary["batch"] = batch_perf(ft, args.rounds)
            if args.models:
                summary["live"] = run_live(ft, args)
                summary["totals"] = totals(summary["live"])
            reports[version] = summary
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    if any(
        not row.get("usage_complete") or row.get("http_error") or row.get("model_mismatch")
        for arm in reports.values()
        for row in arm.get("live", ())
    ):
        raise SystemExit(2)
    if "new" in reports and (
        not reports["new"]["pages"]["correct"]
        or not all(r["correct"] for k in ("offline", "live") for r in reports["new"].get(k, []))
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
