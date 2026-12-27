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
            allowed = {spec["artifact"]}
            if name == "read":
                allowed.update(spec["inputs"])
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
    dest = root / "events" / uuid4().hex
    write(dest, json.dumps(record))
    dest.rename(dest.with_suffix(".json"))
    return ""
