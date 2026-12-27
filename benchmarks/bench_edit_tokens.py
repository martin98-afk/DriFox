"""编辑重试的逐字节 A/B 与 Chat Completions 用量。默认离线，仅 --live 发送合成任务。"""

import argparse
import hashlib
import json
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from benchmarks.bench_edit_recovery import NAME, ROOT, TOOLS, fixture, invoke, short, versions
from tools.eol_guard import write_text_keep_eol

BASE = "bc592fad502f9f30e6ea759c92fcb69165e43f4b"


def cases():
    block = "\n".join(f"    'key_{i:02}': {i * 3}," for i in range(32))
    value = "options = {\n" + block + "\n}"
    first, last = "enabled = False", "options = {}"
    source = first + "\n" + "".join(f"item_{i} = {i}\n" for i in range(180)) + last + "\n"
    target = source.replace(first, "enabled = True").replace(last, value)
    pair = [short(first, "enabled = True"), short(last, value)]
    yield "scope", source, 2, {"edits": pair}, target, "启用 enabled 并按上次调用中的完整映射替换 options。"
    yield "typo", last + "\n", 1, short("options  = {}", value), value + "\n", "将 options 换成上次调用中的完整映射。"
    source = "def a():\n    return 0\n\ndef b():\n    return 0\n"
    yield "duplicate", source, 5, short("return 0", "return 7"), source[:-2] + "7\n", "只把 b 的返回值改成 7。"
    yield "fresh", source, 5, None, source.replace("0", "1", 1)[:-2] + "2\n", "一次调用把 a 返回值改为 1，b 改为 2。"


def episode(ft, case, model=None):
    label, source, end, seed, target, goal = case
    tools = [ft._EDIT_SCHEMA, ft._MULTI_EDIT_SCHEMA, ft._READ_SCHEMA]
    row = dict(
        case=label, model=model, requests=0, input=0, output=0, argument_bytes=0, calls=[], success=False, wrong=False
    )
    with tempfile.TemporaryDirectory() as tmp:
        path, ctx = fixture(Path(tmp), source)
        messages = [{"role": "user", "content": f"编辑 {NAME}。{goal}其余字节不变。只调用工具，尽量节约 token。"}]

        def record(name, args):
            call = {
                "id": f"call_{name}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }
            messages.append({"role": "assistant", "content": None, "tool_calls": [call]})
            result = invoke(ft, ctx, name, args)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": result.content if result.success else result.error,
                }
            )
            return result

        read = record("read", {"path": NAME, "endline": end, "show_line_numbers": True})
        if not read.success:
            raise RuntimeError("读取合成样本失败")
        if seed:
            failed = record("multi_edit" if "edits" in seed else "edit", {"path": NAME, "description": goal, **seed})
            if failed.success or path.read_bytes() != source.encode():
                raise AssertionError("冲突种子不应写入")
        if model:
            play(ft, ctx, messages, tools, row, path, source)
        else:
            if label == "scope":
                record("read", {"path": NAME, "startline": 182, "endline": 182})
                correction = {"id": 2}
            elif label == "typo":
                correction = {"id": 1, "oldString": "options = {}"}
            elif label == "duplicate":
                correction = {"id": 1, "start_line": 5, "text": "    return 7"}
            if seed:
                if not failed.data or "transaction" not in failed.data:
                    raise RuntimeError(f"{label} 无法恢复，{failed.error}")
                args = dict(resume=failed.data["transaction"], corrections=[correction])
            else:
                args = dict(edits=[dict(start_line=i, text=f"    return {i // 2}") for i in (2, 5)])
            result = invoke(ft, ctx, "edit", dict(path=NAME, description=goal, **args))
            if not result.success and path.read_bytes() != source.encode():
                raise AssertionError("失败后文件有变动")
        actual = path.read_bytes()
        row["success"] = actual == target.encode()
        row["wrong"] = actual not in (source.encode(), target.encode())
    return row


def play(ft, ctx, messages, tools, row, path, source):
    import httpx

    base = os.environ.get("RJFW_BASE_URL", "https://s.rjfw.com/v1").rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("需要 HTTPS 模型端点")
    with httpx.Client(timeout=60) as client:
        for _ in range(3):
            response = client.post(
                base + "/chat/completions",
                headers={"Authorization": "Bearer " + os.environ["RJFW_API_KEY"]},
                json={"model": row["model"], "messages": messages, "tools": tools, "max_completion_tokens": 1200},
            )
            response.raise_for_status()
            data = response.json()
            if data["model"] != row["model"]:
                raise ValueError("返回的模型与请求不符")
            row["requests"] += 1
            row["input"] += data["usage"]["prompt_tokens"]
            row["output"] += data["usage"]["completion_tokens"]
            msg = data["choices"][0]["message"]
            calls = msg.get("tool_calls") or []
            if not calls:
                break
            messages.append({k: msg[k] for k in ("role", "content", "tool_calls") if k in msg})
            for tc in calls:
                name = tc["function"]["name"]
                row["argument_bytes"] += len(tc["function"]["arguments"].encode())
                try:
                    args = json.loads(tc["function"]["arguments"])
                    result = invoke(ft, ctx, name, args)
                    content = result.content if result.success else result.error
                    op = "resume" if args.get("resume") else name
                    row["calls"].append(
                        (op if op in ("resume", "edit", "multi_edit", "read") else "blocked")
                        + ("" if result.success else "!")
                    )
                except ValueError, TypeError, AttributeError:
                    content = "参数错误，仅允许 sample.py 和提供的工具"
                    row["calls"].append("blocked")
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": content})
            if path.read_bytes() != source.encode():
                break


def digest():
    return hashlib.sha256(
        b"".join((ROOT / TOOLS / name).read_bytes() for name in ("_file_edit_v2.py", "file_tools.py"))
    ).hexdigest()


def aggregate(rows):
    groups = {}
    for row in rows:
        arm = groups.setdefault(row["model"], {}).setdefault(row["arm"], {"tasks": 0, "reads": 0})
        arm["tasks"] += 1
        arm["reads"] += row["calls"].count("read")
        for field in ("success", "wrong", "requests", "input", "output", "argument_bytes"):
            arm[field] = arm.get(field, 0) + row[field]
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE)
    parser.add_argument("--models", nargs="+", default=["gpt-6.2-sol", "gpt-6.3-astra"])
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--rounds", type=int, default=1)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds 必须大于零")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DRIFOX_DATA_DIR"] = str(Path(tmp) / "data")
        signature = digest()
        modules = versions(Path(tmp), args.base)
        if digest() != signature:
            raise RuntimeError("源码在加载过程中变动，需重新运行")
        checks = {arm: [episode(ft, case) for case in cases()] for arm, ft in modules.items()}
        for arm, rows in checks.items():
            print(arm, {r["case"]: r["success"] for r in rows}, flush=True)
        if not all(r["success"] for r in checks["after"]):
            raise SystemExit(1)
        if not args.live:
            return

        import httpx

        def pair(job):
            i, case, model, repeat = job
            rows = []
            for arm in list(modules)[:: 1 if (i + repeat) % 2 == 0 else -1]:
                try:
                    row = episode(modules[arm], case, model)
                except httpx.HTTPError as error:
                    # 网络中断不计为模型失败，也不默默重发付费请求。
                    row = dict(model=model, case=case[0], network_error=type(error).__name__)
                row.update(arm=arm, round=repeat + 1)
                print(json.dumps(row), flush=True)
                rows.append(row)
            return rows

        jobs = [(i, c, m, r) for r in range(args.rounds) for i, c in enumerate(cases()) for m in args.models]
        with ThreadPoolExecutor(3) as pool:
            rows = [row for pair_rows in pool.map(pair, jobs) for row in pair_rows]
        complete = not any("network_error" in r for r in rows)
        summary = aggregate(rows) if complete else {}
        report = dict(
            base=args.base, source_sha256=signature, unchanged=digest() == signature, summary=summary, rows=rows
        )
        print(json.dumps(summary))
        if args.output:
            args.output.parent.mkdir(exist_ok=True, parents=True)
            write_text_keep_eol(args.output, json.dumps(report, indent=2) + "\n")
        if not complete or not report["unchanged"] or not all(row["success"] for row in rows if row["arm"] == "after"):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
