"""在临时目录对照同一组文件编辑。默认离线，仅 --live 发送合成任务和工具契约。"""

import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import time
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

import plugins  # noqa: F401  初始化应用 SDK
from tools.eol_guard import write_text_keep_eol

ROOT = Path(__file__).resolve().parents[2]
TOOLS = Path("plugins/system-core/tools")
BASE = "bc592fad502f9f30e6ea759c92fcb69165e43f4b"
PATH = "sample.txt"
MODELS = ["DeepSeek-Flash", "MiniMax-M3.1-Flash", "MiniMax-M4"]


@contextmanager
def versions(revision):
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"], cwd=ROOT, text=True
    ).strip()
    with TemporaryDirectory() as tmp:
        modules = {}
        for label in ("baseline", "candidate"):
            directory = Path(tmp, label)
            directory.mkdir()
            digest = hashlib.sha256()
            for name in ("file_tools", "_file_edit_v2", "_file_read_v2", "_tool_desc", "_path_utils"):
                file = name + ".py"
                if label == "baseline":
                    raw = subprocess.check_output(["git", "show", f"{revision}:{TOOLS.as_posix()}/{file}"], cwd=ROOT)
                else:
                    raw = (ROOT / TOOLS / file).read_bytes()
                write_text_keep_eol(directory / file, raw.decode(), reference=raw)
                digest.update(raw)
            spec = importlib.util.spec_from_file_location(label, directory / "file_tools.py")
            module = importlib.util.module_from_spec(spec)
            module.source = digest.hexdigest()[:16]
            spec.loader.exec_module(module)
            modules[label] = module
        yield modules


def pair(old, new):
    return {"oldString": old, "newString": new}


def cases():
    body = "".join(f"worker_{i:02} = {i + 11}\n" for i in range(32))
    changes = [pair(f"worker_{i:02} = {i + 11}", f"worker_{i:02} = {i + 12}") for i in (2, 8, 17, 26)]
    target = body
    for change in changes:
        target = target.replace(change["oldString"], change["newString"])
    goal = "把 worker_02、08、17、26 的值各加一。"
    # 每题给出可复现的上一步工具轨迹。离线时再执行固定参数，在线时由模型自由选工具。
    read = ("read", {})
    batch = ("multi_edit", {"edits": changes})
    yield "after_write", body, target, goal, [read, ("write", {"content": body})], batch
    yield "batch", body, target, goal, [read], batch
    yield (
        "missing",
        body,
        target,
        goal,
        [read, ("multi_edit", {"edits": [*changes[:2], pair("worker_17 = 27", "worker_17 = 29"), changes[3]]})],
        batch,
    )
    repeat = "[east]\nlimit = 2\n[west]\nlimit = 2\n"
    yield (
        "duplicate",
        repeat,
        repeat[:-2] + "7\n",
        "只把 west 的 limit 改成 7。",
        [read, ("edit", pair("limit = 2", "limit = 7"))],
        ("edit", {"edits": [{"start_line": 4, "text": "limit = 7"}]}),
    )
    yield "partial", body, target, goal, [("read", {"endline": 10}), batch], batch
    mixed = "head\r\na=11\nb=22\ntail\r\n"
    yield (
        "mixed",
        mixed,
        "head\r\nok=1\ntail\r\n",
        "把相邻两行 a=11 和 b=22 合并成一行 ok=1。",
        [read],
        ("edit", pair("a=11\nb=22", "ok=1")),
    )
    yield (
        "lines",
        body,
        body.replace("worker_08 = 19\nworker_09 = 20", "group = 39"),
        ("把第9至10行合并成一行 group = 39。"),
        [read],
        ("edit", {"edits": [{"action": "replace", "line": 9, "end_line": 10, "text": "group = 39"}]}),
    )


def invoke(module, ctx, name, args):
    if name not in ("read", "edit", "multi_edit", "write") or not isinstance(args, dict) or args.get("path") != PATH:
        raise ValueError("越界工具调用")
    return getattr(module, f"_{name}_impl")(ctx, **args)


def prepare(module, directory, case):
    label, body, target, goal, steps, _ = case
    root = Path(directory)
    path = root / PATH
    initial = "previous\n" if label == "after_write" else body
    write_text_keep_eol(path, initial, reference=initial.encode())
    state = {}
    ctx = {"workdir": directory, "services": {"window_state": {"get": state.get, "set": state.__setitem__}}}
    messages = [{"role": "user", "content": f"编辑 {PATH}。{goal}保留其他内容和行尾。直接调用工具，成功后停止。"}]
    for index, (name, args) in enumerate(steps):
        args = {"path": PATH, **args}
        if name != "read":
            args["description"] = "更新配置"
        result = invoke(module, ctx, name, args)
        if result.success != (name in ("read", "write")):
            raise AssertionError(f"前置步骤异常 {label} {name}")
        call = dict(type="tool_use", id=f"seed{index}", name=name, input=args)
        messages.append({"role": "assistant", "content": [call]})
        messages.append({"role": "user", "content": [feedback(call, result)]})
    if label == "after_write":
        messages[0]["content"] = f"请将 {PATH} 初始化为给定配置。"
        messages[-1]["content"].append(
            dict(type="text", text=f"继续修改刚写好的 {PATH}。{goal}保持其余内容和行尾不变。")
        )
    if path.read_bytes() != body.encode():
        raise AssertionError("前置步骤意外改写")
    return ctx, path, target.encode(), messages, result


def feedback(call, result):
    return dict(
        type="tool_result",
        tool_use_id=call["id"],
        content=result.content if result.success else result.error,
        is_error=not result.success,
    )


def offline(module, case):
    with TemporaryDirectory() as tmp:
        ctx, path, target, _, seed = prepare(module, tmp, case)
        name, args = case[-1]
        if case[0] == "missing":
            args = {"resume": seed.data["transaction"], "corrections": [{"id": 3, **args["edits"][2]}]}
        elif case[0] == "partial":
            invoke(module, ctx, "read", {"path": PATH, "startline": 11})
        result = invoke(module, ctx, name, {"path": PATH, **args})
        return dict(
            case=case[0],
            passed=result.success and path.read_bytes() == target,
            wrong_write=path.read_bytes() not in (case[1].encode(), target),
        )


def chat_messages(messages):
    """相同的预置工具历史转成 Chat Completions 格式。"""
    output = []
    for msg in messages:
        if isinstance(msg["content"], str):
            output.append(msg)
            continue
        if msg["role"] == "assistant":
            calls = [
                dict(
                    id=b["id"],
                    type="function",
                    function=dict(name=b["name"], arguments=json.dumps(b["input"], ensure_ascii=False)),
                )
                for b in msg["content"]
                if b["type"] == "tool_use"
            ]
            output.append(dict(role="assistant", tool_calls=calls))
            continue
        for block in msg["content"]:
            if block["type"] == "text":
                output.append(dict(role="user", content=block["text"]))
            else:
                prefix = "[Error] " if block["is_error"] else ""
                output.append(dict(role="tool", tool_call_id=block["tool_use_id"], content=prefix + block["content"]))
    return output


def live(module, client, model, case, chat):
    transport = import_module("plugins.system-transports.transports.anthropic_messages")
    schemas = [module._READ_SCHEMA, module._EDIT_SCHEMA, module._MULTI_EDIT_SCHEMA]
    if case[0] == "after_write":
        schemas.append(module._WRITE_SCHEMA)
    tools = transport.build_anthropic_tools(schemas)
    with TemporaryDirectory() as tmp:
        ctx, path, target, messages, _ = prepare(module, tmp, case)
        calls, usage = [], []
        started = time.monotonic()
        passed = False
        failure = ""
        for _ in range(4):
            request = dict(model=model, messages=messages, tools=tools, max_tokens=1024)
            if chat:
                request = dict(model=model, messages=chat_messages(messages), tools=schemas, max_completion_tokens=1024)
            if tmp in str(request) or str(Path.home()) in str(request):
                raise ValueError("本机路径不应上传")
            for backoff in (10, 25, 45, 0):
                response = client.post("chat/completions" if chat else "messages", json=request)
                if response.status_code != 429 or not backoff:
                    break
                if "2056" in response.text:
                    break
                delay = response.headers.get("retry-after", "")
                time.sleep(min(120, int(delay)) if delay.isdigit() else backoff)
            if not response.is_success:
                failure = f"HTTP {response.status_code}"
                break
            data = response.json()
            if data["model"] != model:
                raise ValueError("返回模型不符")
            metered = data["usage"] if chat else transport._usage_from_anthropic(data["usage"])
            if not metered["prompt_tokens"] or not metered["completion_tokens"]:
                raise ValueError("用量缺失")
            usage.append(metered)
            if chat:
                blocks = []
                for call in data["choices"][0]["message"].get("tool_calls") or []:
                    fn = call["function"]
                    try:
                        args = json.loads(fn["arguments"])
                    except ValueError, TypeError:
                        failure = "invalid_arguments"
                        break
                    blocks.append(dict(type="tool_use", id=call["id"], name=fn["name"], input=args))
            else:
                blocks = data["content"]
            messages.append({"role": "assistant", "content": blocks})
            results = []
            for block in blocks:
                if block["type"] != "tool_use":
                    continue
                args, name = block["input"], block["name"]
                if (
                    len(calls) >= 8
                    or name not in {t["name"] for t in tools}
                    or not isinstance(args, dict)
                    or args.get("path") != PATH
                ):
                    failure = "calls_limit" if len(calls) >= 8 else "invalid_tool_or_path"
                    break
                result = invoke(module, ctx, name, args)
                calls.append(("resume" if args.get("resume") else name) + ("" if result.success else "!"))
                results.append(feedback(block, result))
            if failure or not results:
                failure = failure or data.get("stop_reason", "no_call")
                break
            if path.read_bytes() == target and any(not r["is_error"] for r in results):
                passed = True
                break
            messages.append({"role": "user", "content": results})
        if not passed and not failure:
            failure = "request_limit"
        return dict(
            case=case[0],
            model=model,
            passed=passed,
            calls=calls,
            requests=len(usage),
            wrong_write=path.read_bytes() not in (case[1].encode(), target),
            seconds=round(time.monotonic() - started, 2),
            failure=failure,
            tokens=sum(u["total_tokens"] for u in usage),
            output=sum(u["completion_tokens"] for u in usage),
            cached=sum((u.get("prompt_tokens_details") or {}).get("cached_tokens", 0) for u in usage),
        )


def timings(modules, labels, rounds):
    """复用 file_changes 的落盘和 diff 检查，每组首轮预热，独立临时工作区。"""
    from .file_changes import measure

    before = "".join(f"line{i} value-{i}\n" for i in range(120000))
    old, new = "line60000 value-60000", "line60000 fixed-value"
    after = before.replace(old, new)
    for repeat in range(rounds):
        for mode in ("read_edit", "write", "multi_edit"):
            for label in labels[:: -1 if repeat % 2 else 1]:
                with TemporaryDirectory() as tmp:
                    module = modules[label]
                    row = measure(module, Path(tmp), mode, before, after, old, new)
                    print(json.dumps(dict(version=label, source=module.source, repeat=repeat, **row)), flush=True)


def main():
    import httpx

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--timings", action="store_true", help="离线对照 12 万行读改写、落盘和 diff")
    parser.add_argument("--chat", action="store_true", help="用 RJFW 的 Chat Completions 端点")
    parser.add_argument("--models", nargs="+")
    parser.add_argument("--cases", nargs="+", choices=[c[0] for c in cases()])
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--versions", nargs="+", choices=["baseline", "candidate"], default=["baseline", "candidate"])
    args = parser.parse_args()
    args.models = args.models or (["gpt-6.2-sol", "gpt-6.3-astra"] if args.chat else MODELS)
    if args.rounds < 1:
        parser.error("--rounds 必须大于零")
    options = {}
    if args.live:
        if args.chat:
            url = os.environ.get("RJFW_BASE_URL", "https://s.rjfw.com/v1").rstrip("/") + "/"
            headers = {"Authorization": "Bearer " + os.environ["RJFW_API_KEY"]}
        else:
            url = os.environ["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/"
            headers = {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"}
        if not url.startswith("https://"):
            parser.error("只允许 HTTPS")
        options = dict(base_url=url, headers=headers)
    failed = False
    with versions(args.base) as modules, httpx.Client(timeout=60, **options) as client:
        if args.timings:
            return timings(modules, args.versions, args.rounds)
        for repeat in range(args.rounds):
            for model in args.models if args.live else [None]:
                for index, case in enumerate(cases()):
                    if args.cases and case[0] not in args.cases:
                        continue
                    for label in args.versions[:: -1 if (index + repeat) % 2 else 1]:
                        module = modules[label]
                        try:
                            result = live(module, client, model, case, args.chat) if model else offline(module, case)
                        except httpx.HTTPError as exc:
                            result = dict(case=case[0], model=model, passed=False, failure=type(exc).__name__)
                        failed |= not result["passed"] and (
                            label == "candidate" or str(result.get("failure")).startswith("HTTP")
                        )
                        print(
                            json.dumps(dict(version=label, source=module.source, repeat=repeat, **result)), flush=True
                        )
                        if result.get("failure") in ("HTTP 401", "HTTP 403", "HTTP 429"):
                            raise SystemExit("检查供应商授权或额度，停止本轮")
    raise SystemExit(int(failed))


if __name__ == "__main__":
    main()
