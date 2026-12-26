"""把用户明确要求的少量文本读取交给正常的工具调度器，省一次模型往返。"""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from app.tools.registry import DANGER_SAFE, ToolRegistry
from app.tools.tool_loading import can_discover

# 只解析句首的肯定祈使句。路径必须完整，正文、示例和后续问题里的路径不参与补全。
_PATH = r"(?:\./)?(?:[\w-][\w.-]*/)*[\w-][\w.-]*\.(?:txt|md|csv|py|js|ts|rs|go|java|cpp|h|css|html|json|yaml|yml|toml)"
_ITEM = rf"(?:`{_PATH}`|{_PATH})"
_JOIN = r"\s*(?:、|和|与|及|and\s+)\s*"
_REQUEST = re.compile(
    rf"^(?:请\s*)?(?:读取|阅读|(?:please\s+)?read\s+)\s*(?P<paths>{_ITEM}(?:{_JOIN}{_ITEM}){{0,3}})"
    r"(?=$|[，。！？,?!\n]|\.\s|\.$)", re.I
)
_RESTRICTED = re.compile(
    r"取消|不要读|不要实际|暂不|先别|先问|确认|授权|禁止|未经|如果|假如|假设|只读[取前后第]|"
    r"不(?:要|用|能|可)?(?:访问|打开|使用工具|执行工具|调用工具|发给|上传|发送|外传)|"
    r"\b(?:if|unless|never|instead|without|before|avoid|except|don't|not|permission|only read)\b", re.I
)
_PRIVATE = re.compile(r"secret|credential|password|token|private[._-]?key|(^|[./_-])(?:env|passwd|id_rsa)([./_-]|$)", re.I)
_MAX_BYTES = 4096


def requested_paths(text):
    if not isinstance(text, str) or len(text) > 512:
        return ()
    match = _REQUEST.match(text.strip())
    if not match or _RESTRICTED.search(text):
        return ()
    paths = re.findall(_ITEM, match["paths"], flags=re.I)
    if any(_PRIVATE.search(p) for p in paths):
        return ()
    return tuple(dict.fromkeys(p.strip("`").removeprefix("./") for p in paths))


def _size(root, name):
    path = root / name
    # 拒绝目录链接、文件链接和指向设备的路径。目录不存在时留给模型定位。
    if path.resolve(strict=True) != path or not path.is_file():
        return None
    return path.stat().st_size


@dataclass(frozen=True)
class ReadBatch:
    entry: object
    root: Path
    files: dict[str, tuple[str, int]]

    def matches(self, reg, workdir, call_id, args):
        """审批和 PreToolUse 后再核对一次，避免插件热换、工作区切换或参数改写。"""
        if reg is not self.entry or not workdir or call_id not in self.files:
            return False
        name, size = self.files[call_id]
        try:
            return (
                args == {"path": name}
                and Path(workdir).resolve(strict=True) == self.root
                and _size(self.root, name) == size
            )
        except (OSError, ValueError, RuntimeError):
            return False


def prepare_reads(worker, messages):
    """仅准备调用。任何条件不满足时仍由模型决策，不自行打开文件或拼接上下文。"""
    if not worker.session_messages or not worker.tools or not worker.tool_executor or not messages:
        return None
    msg = worker.session_messages[-1]
    if (
        msg.get("role") != "user"
        or not msg.get("_turn_id")
        or any(msg.get(k) for k in ("_hook_event", "_hook_injected", "_image_attachments", "_input_attachments"))
        or msg.get("_raw_input_text", msg.get("content")) != msg.get("content")
        or messages[-1].get("role") != "user"
        or messages[-1].get("content") != msg.get("content")
    ):
        return None
    paths = requested_paths(msg.get("content"))
    if not paths or not any(t.get("function", {}).get("name") == "read" for t in worker.tools):
        return None
    events = worker._session_events
    if (
        events.child or events.had_tools or events.allowed_tools is not None or events.steering
        or worker._has_pending_interject() or worker._is_cancelled
        or getattr(worker, "_session_ticket", None)
    ):
        return None
    policy = worker._loop_policy()
    if policy.id != "default" or policy.max_rounds(worker.llm_config or {}) is not None:
        return None
    flags = worker._adapter_flags()
    if flags.is_gemini or flags.requires_reasoning_content:
        return None
    entry = ToolRegistry.get_instance().get("read")
    if not entry or entry.source != "plugin:system-core" or entry.danger != DANGER_SAFE:
        return None
    executor = worker.tool_executor
    sid = worker.session_id
    if not sid or not can_discover("read", sid, executor._denied_tools_for_call(None, sid)):
        return None
    workdir = executor._resolve_session_workdir(sid)
    if not workdir or not Path(workdir).is_absolute():
        return None
    root = Path(workdir).resolve(strict=True)
    files = {}
    remaining = _MAX_BYTES
    for name in paths:
        size = _size(root, name)
        if size is None or size > remaining:
            return None
        remaining -= size
        files["call_read_" + uuid4().hex[:16]] = (name, size)
    return ReadBatch(entry, root, files)


def queue_reads(worker, messages):
    try:
        batch = prepare_reads(worker, messages)
    except (OSError, ValueError, RuntimeError, AttributeError):
        return None
    if batch:
        for call_id, (path, _) in batch.files.items():
            worker._current_tool_calls[call_id] = {
                "id": call_id,
                "type": "function",
                "function": {"name": "read", "arguments": json.dumps({"path": path}, ensure_ascii=False)},
            }
            worker._response_content_blocks.append({"type": "tool_call_marker", "tool_call_id": call_id})
    return batch
