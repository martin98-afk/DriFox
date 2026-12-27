"""运行时端口只接收脱敏摘要。原文、凭据、工具参数和工作目录始终留在宿主。"""

import hashlib
import os
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

import orjson
from loguru import logger

from ...contracts.agent_runtime import AgentTurn


active_turn: ContextVar[AgentTurn | None] = ContextVar("runtime_audit_turn", default=None)


def targets(arguments):
    if not isinstance(arguments, dict):
        return ()
    return tuple(
        ("command" if k == "command" else "path", fingerprint(v))
        for k, v in arguments.items()
        if k in {"path", "file", "file_path", "filePath", "target", "command", "directory", "source", "cwd"} and v
    )


def fingerprint(value):
    if isinstance(value, str):
        raw = value.encode("utf-8", "replace")
    else:
        raw = orjson.dumps(value, option=orjson.OPT_SORT_KEYS, default=str)
    return hashlib.blake2s(raw, digest_size=16).hexdigest()


def scope(worker, arguments, tool_name=""):
    resolver: Callable[[str, str], tuple[str, str, str]] | None = getattr(worker.tool_executor, "runtime_target", None)
    role, root, name = resolver(worker.session_id, tool_name) if callable(resolver) else ("", os.getcwd(), tool_name)
    root = root or os.getcwd()
    paths = []
    for key in ("path", "file", "file_path", "filePath", "workdir", "directory", "target", "source", "cwd"):
        value = arguments.get(key) if isinstance(arguments, dict) else None
        if isinstance(value, str) and value:
            raw = Path.from_uri(value) if value.startswith("file://") else Path(os.path.expandvars(value)).expanduser()
            paths.append(str((Path(root) / raw).resolve(strict=False)))
    return fingerprint([worker.session_id, role, name, root, paths, arguments])


def segments(messages):
    """以角色和调用 ID 标记片段，按可见序列化字节估算，绝不重复物化图片。"""
    rows = []
    for message in messages or ():
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "tool_schema")
        body = message.get("content", "")
        if isinstance(body, str) and not message.get("tool_calls") and "function" not in message:
            raw = body.encode("utf-8", "replace")
        else:
            raw = orjson.dumps([body, message.get("tool_calls"), message.get("function")], default=str)
        digest = hashlib.blake2s(raw, digest_size=12).hexdigest()
        rows.append((role, str(message.get("tool_call_id", "")), digest, (len(raw) + 3) // 4))
    return rows


def project(audit, stage, source, output, tools=None, *, policy="", attempt=0):
    try:
        before = segments(source)
        after = before if source is output else segments(output)
        schemas = []
        if tools:
            # 相同 schema 只做一次摘要。按内容键校验动态工具更新。
            signature = fingerprint(tools)
            cached = getattr(audit, "tools_signature", None)
            if cached and cached[0] == signature:
                schemas = cached[1]
            else:
                schemas = segments(tools)
                audit.tools_signature = (signature, schemas)
        audit.project(stage, before, after, schemas, policy=policy, attempt=attempt)
    except Exception:
        logger.warning("[AgentRuntime] 上下文审计不可用，保留原投影")


def result(audit, call_id, name, success, content, raw=None, artifacts=None):
    try:
        refs = []
        children = []
        if isinstance(raw, dict):
            for key in ("task_id", "thread_id", "agent_id", "child_session_id"):
                if value := raw.get(key):
                    children.append(fingerprint(str(value)))
            for key in ("thread_ids", "task_ids"):
                if isinstance(raw.get(key), list):
                    children.extend(fingerprint(str(v)) for v in raw[key])
        for item in artifacts or ():
            refs.append(fingerprint(item))
        audit.result(str(call_id), name, bool(success), fingerprint(content), refs, list(dict.fromkeys(children)))
    except Exception:
        logger.warning("[AgentRuntime] 结果审计不可用，保留原结果")
