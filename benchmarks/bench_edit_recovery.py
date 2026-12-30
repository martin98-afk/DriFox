"""文件编辑配对基准。离线只做固定回放，--live 会使用付费模型。"""

import argparse
import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from drifox_zero import configure
from tools.eol_guard import write_text_keep_eol

ROOT = Path(__file__).resolve().parents[1]
TOOLS = Path("plugins/system-core/tools")
BASE = "bc592fad502f9f30e6ea759c92fcb69165e43f4b"
MODELS = ["DeepSeek-Flash", "MiniMax-M3.1-Flash", "MiniMax-M4"]
NAME = "sample.py"


def history(database):
    """只读当前可见的消息序列，绝不导出参数、路径、标识或对话原文。"""
    from plugins.storage_backend.store.message_log import read_messages, revision

    totals = Counter()
    categories = {
        "未找到 oldString": "miss",
        "请选用 oldString": "missing_args",
        "超出已读取区间": "scope",
        "短串与行参数不可混用": "mixed_args",
        "需要非空 oldString": "invalid_pair",
        "ast.parse": "syntax",
        "用户插话": "interrupted",
    }
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        for sid, value in db.execute("SELECT session_id,messages FROM sessions"):
            if not (head := revision(value)):
                continue
            totals["sessions"] += 1
            messages = read_messages(db, sid, head, recent=0)
            tools = [m for m in messages if m.get("role") == "tool"]
            for i, item in enumerate(tools):
                name = item.get("name")
                if name not in ("edit", "multi_edit", "write") or type(item.get("success")) is not bool:
                    continue
                totals[name] += 1
                if item["success"]:
                    continue
                totals[name + "_failed"] += 1
                if name == "write":
                    continue
                first = str(item.get("content", "")).partition("\n")[0]
                key = next((key for phrase, key in categories.items() if phrase in first), "other")
                totals["first_" + key] += 1
                if i + 1 < len(tools) and tools[i + 1].get("name") == "read":
                    totals["next_read"] += 1
                    totals["next_read_chars"] += len(str(tools[i + 1].get("content", "")))
    return dict(totals)


def load_tools(folder):
    spec = importlib.util.spec_from_file_location("bench_file_tools", folder / "file_tools.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def versions(root, revision):
    configure(ROOT)
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"], cwd=ROOT, text=True
    ).strip()
    for name in ("file_tools", "_file_read_v2", "_file_edit_v2", "_tool_desc", "_path_utils"):
        filename = f"{name}.py"
        blob = subprocess.check_output(["git", "show", f"{revision}:{TOOLS.as_posix()}/{filename}"], cwd=ROOT)
        write_text_keep_eol(root / filename, blob.decode(), reference=blob)
    return {"before": load_tools(root), "after": load_tools(ROOT / TOOLS)}


def fixture(root, source):
    path = root / NAME
    path.write_bytes(source.encode())
    state = {}
    ctx = {"workdir": str(root), "services": {"window_state": {"get": state.get, "set": state.__setitem__}}}
    return path, ctx


def short(old, new):
    return {"oldString": old, "newString": new}


def offline(ft):
    # 既测成功也测必须拒绝的调用。为每个样本独立创建窗口和文件。
    cases = [
        ("direct", "a = 1\n", {"oldString": "1", "newString": "2"}, "a = 2\n"),
        ("aliases", "a = 1\n", {"oldText": "1", "newText": "2"}, "a = 2\n"),
        ("batch_action", "a = 1\n", {"edits": [dict(action="replace", **short("1", "2"))]}, "a = 2\n"),
        ("line_value", "a = 1\n", {"edits": [dict(start_line=1, newString="a = 2")]}, "a = 2\n"),
        ("mixed", "a = 1\r\nb = 2\nc = 3\n", short("b = 2\nc = 3", "b = 5\nc = 6"), "a = 1\r\nb = 5\nc = 6\n"),
        ("mixed_duplicate", "# x\r\n# y\r\n# x\n# y\n", short("# x\n# y", "# z"), None),
        ("ambiguous", "a = 1\nb = 1\n", short("1", "2"), None),
        ("overlap", "a = 1\n", {"edits": [short("a", "b"), short("a = 1", "c = 3")]}, None),
        ("syntax", "a = 1\n", short("1", "("), None),
        ("conflict", "a = 1\n", dict(oldText="2", **short("1", "3")), None),
        ("after_write", "a = 1\n", {"edits": [{"start_line": 1, "text": "a = 3"}]}, "a = 3\n"),
        ("resume", "a = 1\nb = 2\n", {"edits": [short("a = 1", "a = 5"), short("b = 3", "b = 6")]}, "a = 5\nb = 6\n"),
    ]
    failed = []
    for case, source, args, expected in cases:
        with tempfile.TemporaryDirectory() as tmp:
            path, ctx = fixture(Path(tmp), source)
            assert ft._read_impl(ctx, path=NAME).success
            if case == "after_write":
                assert ft._write_impl(ctx, path=NAME, content="a = 2\n").success
            result = ft._edit_impl(ctx, path=NAME, **args)
            if case == "resume":
                assert not result.success and path.read_bytes() == source.encode()
                result = ft._edit_impl(
                    ctx, path=NAME, resume=result.data["transaction"], corrections=[dict(id=2, oldString="b = 2")]
                )
            if result.success != (expected is not None) or path.read_bytes() != (expected or source).encode():
                failed.append(case)
    return {"cases": len(cases), "failed": failed}


def scenarios():
    # 断点场景模拟长会话只保留失败调用与工具结果，首轮失败由固定输入注入。
    pad = "".join(f"slot_{i} = {i}\n" for i in range(60))
    src = pad + "retry_budget = 13  # client\nretry_delay = 4\n"
    yield (
        "miss",
        src,
        "把 retry_budget 改为 21，保留注释。",
        short("retry_budget = 12", "retry_budget = 21"),
        src.replace("= 13  #", "= 21  #"),
    )
    first = [short(f"slot_{i} = {i}", f"slot_{i} = {i + 100}") for i in range(31, 37)]
    goal = src.replace("retry_delay = 4", "retry_delay = 8")
    for item in first:
        goal = goal.replace(item["oldString"], item["newString"])
    yield (
        "batch",
        src,
        "slot_31 到 slot_36 的值各加 100，并把 retry_delay 改成 8。",
        {"edits": [*first, short("retry_delay = 3", "retry_delay = 8")]},
        goal,
    )
    src = pad + "def slow():\n    return 17  # cold\n\ndef fast():\n    return 17  # hot\n"
    yield (
        "duplicate",
        src,
        "只把标注 hot 的 return 17 改为 return 19，保留注释。",
        short("return 17", "return 19"),
        src.replace("17  # hot", "19  # hot"),
    )
    src = "def fee(x):\n    return x + 3\n\ndef tax(x):\n    return x + 3\n"
    yield (
        "clean",
        src,
        "只将 tax 中的加数改为 5。",
        None,
        src.replace("tax(x):\n    return x + 3", "tax(x):\n    return x + 5"),
    )
    src = "limit = 8\nmode = 'auto'\ntrace = False\n"
    yield ("multi", src, "将 limit 改成 12，trace 改成 True。", None, src.replace("8", "12").replace("False", "True"))


def invoke(ft, ctx, name, args):
    # 模型永远只能操作临时目录中唯一的固定文件。拒绝未知工具及参数注入。
    if not isinstance(args, dict) or args.get("path") != NAME or name not in ("read", "edit", "multi_edit"):
        return SimpleNamespace(success=False, error="仅允许操作 sample.py")
    if name != "read" and not args.get("description"):
        return SimpleNamespace(success=False, error="缺少 description")
    if "tool_ctx" in args or any(not isinstance(key, str) for key in args):
        return SimpleNamespace(success=False, error="参数无效")
    return getattr(ft, f"_{name}_impl")(ctx, **args)


def feedback(call, result):
    return {
        "type": "tool_result",
        "tool_use_id": call["id"],
        "is_error": not result.success,
        "content": result.content if result.success else result.error,
    }


class QuotaExceeded(Exception):
    pass


def request(client, url, payload, row, stopped):
    import httpx

    for attempt in range(4):
        if stopped.is_set():
            raise QuotaExceeded
        try:
            response = client.post(url, json=payload)
            if response.status_code == 429 and ("(2056)" in response.text or "用量上限" in response.text):
                stopped.set()
                raise QuotaExceeded
            if response.status_code not in (429, 502, 503, 504) or attempt == 3:
                response.raise_for_status()
                return response.json()
        except httpx.TransportError:
            if attempt == 3:
                raise
        row["network_retries"] += 1
        stopped.wait(6 * (2**attempt))


def run_model(ft, model, case, arm, stopped):
    import httpx

    name, src, task, seed, goal = case
    tools = [
        dict(name=f["name"], description=f["description"], input_schema=f["parameters"])
        for f in (schema["function"] for schema in [ft._READ_SCHEMA, ft._EDIT_SCHEMA, ft._MULTI_EDIT_SCHEMA])
    ]
    row = dict(
        model=model,
        case=name,
        arm=arm,
        passed=False,
        requests=0,
        input=0,
        output=0,
        cached=0,
        created=0,
        calls=[],
        errors=0,
        network_retries=0,
    )
    base = os.environ["ANTHROPIC_BASE_URL"].rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("需要 HTTPS 模型端点")
    headers = {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"}
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp, httpx.Client(timeout=45, headers=headers) as client:
        path, ctx = fixture(Path(tmp), src)
        read = ft._read_impl(ctx, path=NAME, show_line_numbers=True)
        assert read.success
        prompt = "直接用工具编辑 sample.py，保留其余字节不变。" + task
        if seed:
            prompt += "此前已读全文件，正文已从上下文移除。接着完成。"
        else:
            prompt += "\n" + read.content
        messages = [{"role": "user", "content": prompt}]
        if seed:
            op = "multi_edit" if "edits" in seed else "edit"
            args = dict(path=NAME, description="修改指定值", **seed)
            result = invoke(ft, ctx, op, args)
            assert not result.success and path.read_bytes() == src.encode()
            call = dict(type="tool_use", id="tool_seed", name=op, input=args)
            messages.extend(
                [dict(role="assistant", content=[call]), dict(role="user", content=[feedback(call, result)])]
            )
        try:
            for _ in range(4):
                payload = dict(model=model, messages=messages, tools=tools, max_tokens=1024)
                data = request(client, base + "/v1/messages", payload, row, stopped)
                if data["model"] != model:
                    raise ValueError("模型标识不符")
                usage = data["usage"]
                row["requests"] += 1
                row["input"] += usage["input_tokens"]
                row["output"] += usage["output_tokens"]
                row["cached"] += usage.get("cache_read_input_tokens", 0)
                row["created"] += usage.get("cache_creation_input_tokens", 0)
                replies = []
                for block in data["content"]:
                    if block["type"] != "tool_use":
                        continue
                    op = block["name"]
                    result = invoke(ft, ctx, op, block["input"])
                    row["calls"].append(op if op in ("read", "edit", "multi_edit") else "blocked")
                    row["errors"] += int(not result.success)
                    replies.append(feedback(block, result))
                actual = path.read_bytes()
                row["passed"] = actual == goal.encode()
                row["wrong"] = actual not in (src.encode(), goal.encode())
                if row["passed"] or row["wrong"] or not replies:
                    break
                messages.extend([dict(role="assistant", content=data["content"]), dict(role="user", content=replies)])
        except QuotaExceeded:
            row["failure"] = "quota_exhausted"
        except httpx.HTTPStatusError as exc:
            row["failure"] = exc.response.status_code
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            row["failure"] = type(exc).__name__
    row["tokens"] = row["input"] + row["output"] + row["cached"] + row["created"]
    row["seconds"] = round(time.monotonic() - start, 2)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--history", type=Path, help="只读统计本地 sessions.db 中的新版消息日志")
    parser.add_argument("--models", nargs="+", default=MODELS)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.history:
        print(json.dumps(history(args.history), sort_keys=True))
        return
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DRIFOX_DATA_DIR"] = str(Path(tmp) / "data")
        if args.rounds < 1 or args.workers < 1:
            parser.error("rounds 与 workers 必须大于零")
        digest = hashlib.sha256()
        for filename in ("_file_edit_v2.py", "file_tools.py"):
            digest.update((ROOT / TOOLS / filename).read_bytes())
        modules = versions(Path(tmp), args.base)
        checks = {arm: offline(ft) for arm, ft in modules.items()}
        print(json.dumps(checks), flush=True)
        if args.live:
            stopped = Event()

            def pair(job):
                idx, model, case, repeat = job
                order = ("before", "after") if (idx + repeat) % 2 == 0 else ("after", "before")
                for arm in order:
                    if stopped.is_set():
                        return
                    row = run_model(modules[arm], model, case, arm, stopped)
                    row["round"] = repeat + 1
                    row["source"] = args.base if arm == "before" else digest.hexdigest()
                    print(json.dumps(row), flush=True)
                    rows.append(row)

            rows = []
            jobs = [(i, m, c, r) for r in range(args.rounds) for i, c in enumerate(scenarios()) for m in args.models]
            with ThreadPoolExecutor(args.workers) as pool:
                list(pool.map(pair, jobs))
            for model in args.models:
                for arm in modules:
                    group = [r for r in rows if r["model"] == model and r["arm"] == arm]
                    metrics = {
                        k: sum(r[k] for r in group)
                        for k in ("passed", "requests", "errors", "output", "tokens", "network_retries")
                    }
                    metrics["reads"] = sum(r["calls"].count("read") for r in group)
                    metrics["incomplete"] = sum("failure" in r for r in group)
                    print(model, arm, metrics)
            if args.output:
                args.output.parent.mkdir(exist_ok=True, parents=True)
                write_text_keep_eol(args.output, "".join(json.dumps(row) + "\n" for row in rows))
            if stopped.is_set():
                raise SystemExit("模型用量已达上限，本轮数据不完整")
            if any(not row["passed"] for row in rows if row["arm"] == "after") or any("failure" in row for row in rows):
                raise SystemExit(1)
        if checks["after"]["failed"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
