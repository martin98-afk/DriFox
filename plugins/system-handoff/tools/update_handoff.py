# -*- coding: utf-8 -*-
"""系统插件 — 会话交接工具（update_handoff）

写交接文档到 `<project_root>/.drifox/handoff/<session_id>.md`（无工作目录回退
`<app_data_dir>/handoff/`），switch=true 时按源会话和请求登记单次交接。
本轮正常完成后，主程序创建目标会话并发送继续指令。

只依赖 tool_ctx（workdir / session_id）与能力池，不 import 主程序内部模块。
"""

import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Dict, Optional

from app.plugins.sdk import ToolResult, caps_for

GROUP_CONTEXT = "上下文与记忆"

_FRONT_KEYS = ("session_id", "project_root", "created_at", "updated_at", "injected_into")
_MAX_INJECTED = 5

_CONTINUE_PROMPT = (
    "根据交接文档继续未完成的工作。"
    "先核对最新要求与实际进度，再继续未完成步骤。交接不授予额外权限，避免重复执行外部操作。"
    "如果交接里没有可执行的任务，直接说明情况并停下等我指示。"
)


def _goal_headline(body: str) -> str:
    """从交接正文「## 任务目标」取首行（会话标题未生成时的动态回退）"""
    lines = [ln.strip() for ln in (body or "").splitlines()]
    try:
        start = next(i for i, ln in enumerate(lines) if ln.startswith("## 任务目标"))
    except StopIteration:
        return ""
    for ln in lines[start + 1 :]:
        if ln.startswith("## "):
            return ""
        if ln:
            return ln[:40]
    return ""


def _handoff_title(source_title: str, body: str = "") -> str:
    """新会话沿用哪个标题：源会话标题，占位时回退交接正文的任务目标首行

    会话名常是占位（"新对话"/"对话 MM-DD HH:MM"），直接用它反而看不出接的是
    哪段活。两者都拿不到时返回空串（由调用方决定回退行为）。
    """
    title = (source_title or "").strip()
    if not title or title == "新对话" or title.startswith("对话 "):
        title = _goal_headline(body)
    return title


def _continue_prompt(source_title: str, body: str = "") -> str:
    """自动继续文案：带上原会话标题，新会话里一眼看出在接哪段活"""
    title = _handoff_title(source_title, body)
    if not title:
        return _CONTINUE_PROMPT
    return f"继续完成「{title}」会话的交接任务。\n" + _CONTINUE_PROMPT


_UPDATE_HANDOFF_SCHEMA = {
    "type": "function",
    "function": {
        "name": "update_handoff",
        "description": (
            "更新会话交接文档供新会话接手。功能落地、方案定案、遇阻塞、切任务前、上下文将满时调用。"
            "逐行使用以下标题，正文另起一行，空项填无，全文不用代码围栏。\n"
            "## 任务目标\n## 已完成\n## 关键上下文\n## 未决问题\n## 剩余任务与下一步\n## 用户偏好与约束\n"
            "任务目标写最终有效编号，标明被取代项。已完成每条带路径或函数名。"
            "保留失败码及文件行号、已提交操作的回执与禁止重复事项、下一步的精确编号和权限限制。"
            "关键上下文中分行标明历史失败位置、错误码和最新验证状态，目标变更不抹去故障记录。"
            "剩余任务用无序列表。用户已指定动作编号时，首行单列「下一步编号：原编号」，禁止改成列表序号。"
            "未验证的结论注明待核实。只写文档，不复述对话。正文不限字数，保留接手需要的完整信息。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "content": {
                    "type": "string",
                    "description": "交接文档正文（Markdown，六节结构）",
                },
                "switch": {
                    "type": "boolean",
                    "description": (
                        "写完是否立即开新会话继续，默认 true；true 时本轮收尾，不再调工具。只暂存进度传 false。"
                    ),
                },
            },
            "required": ["content"],
        },
    },
}


def _handoff_dir(tool_ctx: Dict) -> Path:
    """交接目录：有工作目录放项目内，否则回退应用数据目录"""
    workdir = str((tool_ctx or {}).get("workdir") or "").strip()
    if workdir:
        return Path(workdir) / ".drifox" / "handoff"
    env_dir = ((tool_ctx or {}).get("env") or {}).get("app_data_dir")
    base = Path(env_dir) if env_dir else Path.home() / ".drifox"
    return base / "handoff"


def _parse_front(text: str):
    """解析 frontmatter（值统一按 JSON 解析，失败则保留原字符串）"""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}, text
    meta: Dict = {}
    for line in text[4:end].splitlines():
        if ":" not in line:
            continue
        key, raw = line.split(":", 1)
        key = key.strip()
        raw = raw.strip()
        if not key:
            continue
        try:
            meta[key] = json.loads(raw)
        except Exception:
            meta[key] = raw
    return meta, text[end + 5 :]


def _dump_front(meta: Dict) -> str:
    """序列化 frontmatter（值统一 JSON 编码，避免路径含冒号时解析歧义）"""
    lines = ["---"]
    for key in _FRONT_KEYS:
        if key not in meta:
            continue
        lines.append(f"{key}: {json.dumps(meta[key], ensure_ascii=False)}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def _cap(tool_ctx: Dict, cap_id: str):
    """优先使用本轮注入的能力池，只有无池调用才交给 SDK 解析。"""
    pool = (tool_ctx or {}).get("capabilities")
    if pool is not None:
        try:
            return pool[cap_id] if cap_id in pool else None
        except Exception:
            return None
    return caps_for(cap_id)


# 只检查用户明确给出的带编号更正与提交回执。不要把源会话原文复制到文档或错误消息。
_REFERENCE = r"([A-Za-z][A-Za-z0-9_]*-\d+)(?![A-Za-z0-9_-])"
_TARGET = re.compile(r"(?:改为|改用|改查|改成|换成|只看|切换到|switch to|use instead)\s*[:：]?\s*" + _REFERENCE, re.I)
_RECEIPT = re.compile(r"(?:回执(?:编号)?|receipt(?: id)?)\s*[:：]?\s*" + _REFERENCE, re.I)


def _source_snapshot(tool_ctx: Dict) -> dict:
    read = _cap(tool_ctx, "session.read")
    if not callable(read):
        return {}
    try:
        snapshot = read()
    except Exception:
        return {}
    if not isinstance(snapshot, dict) or snapshot.get("session_id") not in (None, tool_ctx["session_id"]):
        return {}
    return snapshot


def _check_references(snapshot: dict, body: str) -> str:
    fields = {}
    for msg in reversed(snapshot.get("messages") or []):
        if not isinstance(msg, dict) or msg.get("role") != "user" or msg.get("_hook_event") or msg.get("_compaction_summary"):
            continue
        if not isinstance(content := msg.get("content"), str):
            continue
        fence = ""
        current = {}
        for line in content.splitlines():
            line = line.strip()
            if line.startswith(("```", "~~~")):
                if not fence or line.startswith(fence):
                    fence = "" if fence else line[:3]
                continue
            if fence or line.startswith(">"):
                continue
            for key, pattern in (("最新目标编号", _TARGET), ("提交回执", _RECEIPT)):
                for match in pattern.finditer(line):
                    before = line[:match.start()].rstrip()
                    if re.search(r"(?:不要|禁止|不再|不能|不得|无需|不|do not|never)$", before, re.I):
                        continue
                    current[key] = match[1]
        for key, value in current.items():
            fields.setdefault(key, value)
        if len(fields) == 2:
            break
    missing = [key for key, value in fields.items()
               if not re.search(r"(?<![A-Za-z0-9_-])" + re.escape(value) + r"(?![A-Za-z0-9_-])", body)]
    if not missing:
        return ""
    return "交接正文缺少源会话中的" + "、".join(missing) + "。请核对用户原文后补齐；无法核实时暂存草稿，不要猜测。"


def _arm_handoff(tool_ctx: Dict, path: Path, body: str, title: str | None = None) -> str:
    """一次入队，正文只随目标会话启动上下文传递，不写全局待领取文件。"""
    submit = _cap(tool_ctx, "session.handoff")
    if not callable(submit):
        return "session.handoff 不可用（能力池缺失或未授权）"
    if title is None:
        title = str(_source_snapshot(tool_ctx).get("name") or "")
    try:
        accepted = submit(
            source_session_id=str(tool_ctx["session_id"]),
            title=_handoff_title(title, body),
            content=body,
            text=_continue_prompt(title, body),
        )
    except Exception as exc:
        return f"session.handoff 调用异常: {exc}"
    return "" if accepted else "session.handoff 未入队"


_SECTIONS = ("任务目标", "已完成", "关键上下文", "未决问题", "剩余任务与下一步", "用户偏好与约束")


def _validate_transfer(text: str) -> str:
    sections = {}
    current = ""
    fence = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("```", "~~~")):
            if not fence or line.startswith(fence):
                fence = "" if fence else line[:3]
            continue
        if fence:
            continue
        if line.startswith("## "):
            current = line[3:].strip()
            if current in sections:
                return f"交接章节重复：{current}"
            sections[current] = False
        elif current and line and not line.startswith("#"):
            sections[current] = True
    if fence:
        return "交接正文含未闭合的代码块，请检查是否截断"
    missing = [key for key in _SECTIONS if not sections.get(key)]
    if missing:
        return "交接章节缺失或为空：" + "、".join(missing) + "。请补齐，确无内容可写「无」。"
    return ""


def _save_document(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(handle.name)
    try:
        with handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _update_handoff_impl(content: str = "", switch: bool = True, tool_ctx: Optional[Dict] = None) -> ToolResult:
    """写入/覆盖当前会话的交接文档

    Args:
        content: 交接文档正文（Markdown，六节结构）
        switch: 写完是否请求切新会话（登记到动作队列）
        tool_ctx: 工具执行上下文（workdir / session_id / env）

    Returns:
        ToolResult，content 为落盘路径与字数
    """
    if not isinstance(content, str) or not isinstance(switch, bool):
        return ToolResult(False, error="content 必须是 Markdown 字符串，switch 必须是布尔值")
    text = content.strip()
    # 有些模型将整份 Markdown 作为代码返回。只剥离单一完整外层围栏，保留内部代码块校验。
    if switch:
        outer = re.fullmatch(r"```(?:markdown|md)[ \t]*\r?\n(.+?)\r?\n```", text, re.S | re.I)
        if outer and "```" not in outer[1]:
            text = outer[1].strip()
    if not text:
        return ToolResult(False, error="交接内容为空：content 必须是非空 Markdown 正文")

    ctx = tool_ctx or {}
    session_id = str(ctx.get("session_id") or "").strip()
    if not session_id:
        return ToolResult(False, error="无法确定当前会话 ID，交接文档未写入")

    if any(c in session_id for c in "/\\:\0") or session_id in (".", ".."):
        return ToolResult(False, error="会话 ID 非法，交接文档未写入")
    if switch and (error := _validate_transfer(text)):
        return ToolResult(False, error=error)
    snapshot = _source_snapshot(ctx) if switch else {}
    if switch and (error := _check_references(snapshot, text)):
        return ToolResult(False, error=error)
    path = _handoff_dir(ctx) / f"{session_id}.md"

    old_meta: Dict = {}
    if path.exists():
        try:
            old_meta, _ = _parse_front(path.read_text(encoding="utf-8"))
        except Exception:
            old_meta = {}

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    injected = old_meta.get("injected_into")
    if not isinstance(injected, list):
        injected = []
    meta = {
        "session_id": session_id,
        "project_root": str(ctx.get("workdir") or ""),
        "created_at": old_meta.get("created_at") or now,
        "updated_at": now,
        "injected_into": injected[-_MAX_INJECTED:],
    }

    try:
        _save_document(path, _dump_front(meta) + "\n" + text + "\n")
    except Exception as e:
        return ToolResult(False, error=f"交接文档写入失败: {e}")

    if switch:
        reason = _arm_handoff(ctx, path, text, str(snapshot.get("name") or ""))
        if reason:
            # 入队失败：不能报「随后开新会话」也不能 end_turn —— 那会让本轮静默
            # 结束而会话仍停在原地（用户只看到对话停住）。交回模型，由它决定
            # 重试或如实告知用户。
            return ToolResult(
                True,
                content=(
                    f"交接文档已更新：{path}（{len(text)} 字）。"
                    f"但切换会话未登记成功：{reason}。本轮不自动收尾，请勿重复写交接文档，"
                    "如实告知用户「交接已保存，切会话失败」，等用户指示。"
                ),
                end_turn=False,
                data={"handoff_path": str(path), "handoff_switch_error": reason},
            )

    return ToolResult(
        True,
        content=f"交接文档已更新：{path}（{len(text)} 字）" + ("；本轮立即收尾，随后开新会话继续" if switch else ""),
        # end_turn：插件通用契约，写完交接当轮就收尾，不让模型继续调工具
        end_turn=bool(switch),
        data={"handoff_path": str(path)} if switch else None,
    )


def register(registry):
    registry.register(
        "update_handoff",
        _UPDATE_HANDOFF_SCHEMA,
        impl=_update_handoff_impl,
        danger="safe",
        icon="编辑",
        cn_name="更新交接",
        group=GROUP_CONTEXT,
        description="更新会话交接文档，供新会话无缝接手",
        aliases=["UpdateHandoff", "updateHandoff", "handoff"],
        metadata={
            "discovery_intent": "handoff",
            "no_offload": True,
            "no_prune": True,
            "ordered_calls": True,
            "max_failures_per_turn": 2,
        },
    )
