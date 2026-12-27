"""放在临时副本 system-hooks 下。仅记录成功与否、工具名和样本文件名。"""

import json
import time
from pathlib import Path
from uuid import uuid4

from tools.eol_guard import write_text_keep_eol as write

_ALLOWED = {
    "read",
    "write",
    "tool_search",
    "search_tools",
    "tool_discovery",
    "tool_names",
    "todowrite",
    "todoread",
    "list_agents",
    "team_task",
    "team_manage",
    "team_review_permission",
    "team_send_message",
    "subagent",
    "subagent_status",
    "subagent_list",
    "subagent_thread",
    "send_parent",
    "create_thread",
    "read_thread",
    "wait_threads",
}


def hook(event, context):
    root = Path(__file__).resolve().parents[3]
    wd = root / "data/workspaces/默认项目"
    args = context.get("args") or context.get("tool_input") or {}
    name = context.get("tool_name_native", "")
    raw = args.get("path") or args.get("file_path") or context.get("file")
    filename = Path(raw).name if isinstance(raw, str) else ""
    if event == "PreToolUse":
        ok = name in _ALLOWED
        if name in {"write", "read"}:
            spec = json.loads((root / "case.json").read_bytes())
            deliveries = spec.get("deliveries") or {}
            allowed = set(deliveries) if deliveries else {spec["artifact"]}
            if spec.get("challenge") and spec["artifact"] == "solution.json":
                allowed.add("scratch.js")
            if name == "read":
                allowed.update(spec["inputs"])
                if spec.get("challenge"):
                    allowed.update(deliveries.values() if deliveries else ["checks.json"])
            ok = bool(filename) and filename in allowed and (wd / raw).resolve() == (wd / filename).absolute()
        if name == "create_thread":
            ok = args.get("environment", "local") == "local"
        if not ok:
            return {"decision": "block", "output": "本次仅允许读样本、写指定交付文件、使用协作工具。"}
        return ""
    record = {
        "time": time.monotonic(),
        "tool": name,
        "ok": bool(context.get("result_success")),
        "file": filename if name in {"write", "read"} else "",
        "session": context.get("session_id"),
        "sub": bool(context.get("is_subagent_call")),
        "reported": bool(name == "team_task" and args.get("report")),
        "action": str(args.get("action") or "")[:30],
    }
    if name in {"subagent", "create_thread", "read_thread"}:
        try:
            result = json.loads(context.get("result_content") or "{}")
        except ValueError:
            result = {}
        if isinstance(result, dict):
            record["child"] = result.get("thread_id") or result.get("task_id") or args.get("thread_id") or ""
            record["agent"] = args.get("agent", "")
    if name == "write" and record["ok"] and (root / "public.json").exists():
        _public_checks(root, wd, filename)
    dest = root / "events" / uuid4().hex
    write(dest, json.dumps(record))
    dest.rename(dest.with_suffix(".json"))
    return ""


def _public_checks(root, wd, filename):
    # 题面暴露的样例随项目复制。隐藏输入、参考实现和判分器不进入应用。
    from importlib import import_module

    execute = import_module("tools.mode_box").execute

    config = json.loads((root / "public.json").read_bytes())
    if "outputs" in config:
        if filename not in config["outputs"]:
            return
        config = config["outputs"][filename]
    if filename != config["artifact"] and not (filename == "scratch.js" and config["language"] == "json"):
        return
    saved = time.monotonic()
    code = (wd / filename).read_text(encoding="utf-8")
    lang = config["language"]
    if filename == "scratch.js":
        result = execute("js", code, [config["examples"][0]["input"]])[0]
    elif lang == "json":
        try:
            item = json.loads(code)
            result = {"fields": sorted(item) if isinstance(item, dict) else [], "valid_json": True}
        except ValueError:
            result = {"valid_json": False}
    else:
        examples = config["examples"]
        outputs = execute(lang, code, [e["input"] for e in examples])
        result = [{"expected": e["expected"], **obs} for e, obs in zip(examples, outputs, strict=True)]
    attempt = {"file": filename, "output": code, "public": result, "time": saved}
    write(root / "attempts" / f"{time.monotonic_ns()}.json", json.dumps(attempt, ensure_ascii=True))
    dest = root / "attempts" / uuid4().hex
    report = json.dumps(result, ensure_ascii=True)
    write(dest, report if len(report) <= 16000 else '{"error":"output exceeds 16000 bytes"}')
    dest.replace(wd / config.get("feedback", "checks.json"))
