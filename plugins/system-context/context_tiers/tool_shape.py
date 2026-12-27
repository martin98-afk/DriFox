# -*- coding: utf-8 -*-
"""内置 tier（order 18）：超长 JSON 工具结果结构骨架化，省略段落盘并写回路径。

只处理 JSON 内部长度超过阈值的字符串值。键、数组元素和短字符串原样保留，
长字符串内联保留前缀，剩余部分单独落盘并在标记中提供路径。

每一处被省略的内容都会单独写入会话工具结果目录（可用 read 回读），并把文件路径写回
对应的省略标记；省略段各自一个文件，互不覆盖。写盘失败或无法缩短时保留原文。

非 JSON 内容一律不动，交给单条工具结果限额层处理。

cache_impact=none：同一条结果（同 tool_call_id、同内容）的落盘路径恒定，输出幂等，
后续每轮投影字节一致，前缀稳定。
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List

from drifox_zero.sdk import (
    CACHE_NONE,
    STAGE_INGEST,
    TextTransformMemo,
    TierOutcome,
    cfg_int,
    needs_tool_projection,
    use,
)

tool_result_persister = use("service.tool_runtime:tool_result_persister")

# JSON 内部字符串超过此长度时才触发本层。
# 容器总长度不参与触发，包含大量短字段的 JSON 交给后续工具结果层处理。
_DEFAULT_STRING_OFFLOAD_CHARS = 8000
# 单字符串保留长度
_STR_KEEP = 200

# 判断内容是否以 JSON 容器开头（避免 lstrip 复制大字符串）
_JSON_START_RE = re.compile(r"\s*[\{\[]")

_SHAPE_MEMO_MAX = 512
_shape_memo = TextTransformMemo(_SHAPE_MEMO_MAX, max_bytes=4 * 1024 * 1024)


class _TextOmit:
    """省略标记：无路径时用 plain，有落盘路径时用 template({path})。"""

    __slots__ = ("index", "plain", "template")

    def __init__(self, index: int, plain: str, template: str):
        self.index = index
        self.plain = plain
        self.template = template


def _shrink(value: Any, omissions: List[str], string_limit: int) -> Any:
    """迭代替换长字符串，避免嵌套 JSON 的递归深度限制。"""
    root = value
    stack: List[tuple[Any, Any, Any]] = [(None, None, value)]
    while stack:
        parent, key, node = stack.pop()
        if isinstance(node, str):
            if len(node) <= string_limit:
                continue
            omissions.append(node[_STR_KEEP:])
            prefix = node[:_STR_KEEP]
            total = len(node)
            replacement = _TextOmit(
                len(omissions) - 1,
                prefix + f"…(共 {total} 字符)",
                prefix + f"…(共 {total} 字符，其余内容：{{path}})",
            )
            if parent is None:
                root = replacement
            else:
                parent[key] = replacement
        elif isinstance(node, dict):
            stack.extend((node, child_key, child_value) for child_key, child_value in reversed(list(node.items())))
        elif isinstance(node, list):
            stack.extend((node, index, child_value) for index, child_value in reversed(list(enumerate(node))))
    return root


def _contains_long_string(value: Any, string_limit: int) -> bool:
    """迭代判断 JSON 值中是否存在需要落盘的长字符串。"""
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            if len(node) > string_limit:
                return True
        elif isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return False


def _has_candidate_long_string(text: str, string_limit: int) -> bool:
    """快速扫描 JSON 字符串字面量，避免解析只有大量短字符串的大容器。"""
    in_string = False
    escaped = False
    length = 0
    for char in text:
        if not in_string:
            if char == '"':
                in_string = True
                length = 0
            continue
        if escaped:
            escaped = False
            length += 1
        elif char == "\\":
            escaped = True
            length += 1
        elif char == '"':
            in_string = False
        else:
            length += 1
        if length > string_limit:
            return True
    return False


def _load_json(text: str, string_limit: int) -> tuple[Any, bool] | None:
    """解析 JSON，同时返回是否含有超长字符串值。"""
    # 先扫描字面量，避免解析仅由大量短字符串组成的大容器。
    if len(text) <= string_limit or not _JSON_START_RE.match(text):
        return None
    if not _has_candidate_long_string(text, string_limit):
        return None
    try:
        data = json.loads(text.strip())
    except Exception:
        return None
    return data, _contains_long_string(data, string_limit)


def _render(node: Any, paths: List[str] | None) -> str:
    """迭代渲染骨架树为 JSON 文本，paths 提供省略段落盘路径。"""
    parts: List[str] = []
    stack: List[tuple[str, Any]] = [("value", node)]
    while stack:
        kind, value = stack.pop()
        if kind == "raw":
            parts.append(value)
        elif isinstance(value, _TextOmit):
            path = paths[value.index] if paths and value.index < len(paths) else ""
            text = value.template.format(path=path) if path else value.plain
            parts.append(json.dumps(text, ensure_ascii=False))
        elif isinstance(value, dict):
            events: List[tuple[str, Any]] = [("raw", "{")]
            for index, (key, child) in enumerate(value.items()):
                if index:
                    events.append(("raw", ","))
                events.extend(
                    [
                        ("raw", json.dumps(str(key), ensure_ascii=False)),
                        ("raw", ":"),
                        ("value", child),
                    ]
                )
            events.append(("raw", "}"))
            stack.extend(reversed(events))
        elif isinstance(value, list):
            events = [("raw", "[")]
            for index, child in enumerate(value):
                if index:
                    events.append(("raw", ","))
                events.append(("value", child))
            events.append(("raw", "]"))
            stack.extend(reversed(events))
        else:
            parts.append(json.dumps(value, ensure_ascii=False))
    return "".join(parts)


def shape_json_text(text: str, string_limit: int = _DEFAULT_STRING_OFFLOAD_CHARS) -> str:
    """骨架化 JSON 文本（不落盘，省略标记只含计数）；非 JSON 或无法缩短时原样返回。"""
    use_memo = string_limit == _DEFAULT_STRING_OFFLOAD_CHARS
    if use_memo:
        hit = _shape_memo.get(text)
        if hit is not None:
            return hit
    loaded = _load_json(text, string_limit)
    if loaded is None or not loaded[1]:
        return _shape_memo.put(text, text) if use_memo else text
    data = loaded[0]
    try:
        omissions: List[str] = []
        shaped = _render(_shrink(data, omissions, string_limit), None)
    except Exception:
        return _shape_memo.put(text, text) if use_memo else text
    out = shaped if len(shaped) < len(text) else text
    return _shape_memo.put(text, out) if use_memo else out


def shape_json_with_save(
    text: str,
    save: Callable[[str], str],
    string_limit: int = _DEFAULT_STRING_OFFLOAD_CHARS,
) -> str | None:
    """骨架化并把每段省略原文交给 save 落盘，路径写回对应标记。

    返回新文本；非 JSON、没有可省略内容、缩短后不更短或 save 抛错时返回 None（调用方保留原文）。
    """
    loaded = _load_json(text, string_limit)
    if loaded is None or not loaded[1]:
        return None
    data = loaded[0]
    try:
        omissions: List[str] = []
        tree = _shrink(data, omissions, string_limit)
        if not omissions:
            return None
        # 先用无路径形态判断是否真的更短，避免无意义落盘。
        if len(_render(tree, None)) >= len(text):
            return None
        paths: List[str] = []
        for payload in omissions:
            try:
                path = save(payload)
            except Exception:
                return None
            if not path:
                return None
            paths.append(str(path))
        out = _render(tree, paths)
        return out if len(out) < len(text) else None
    except Exception:
        return None


class ToolResultShapeTier:
    id = "tool_result_shape"
    label = "JSON 结果骨架化"
    order = 18
    # 设置页细项行副标题（component_items 走 AST 静态读取，仅支持字面量）
    description = "JSON 内字符串超过配置阈值时保留结构并将省略内容落盘；大量短字段不触发本层"
    stages = frozenset({STAGE_INGEST})
    cache_impact = CACHE_NONE
    preview_safe = True
    preview_sample = '{"payload":"' + "x" * 9000 + '"}'

    @staticmethod
    def _limit() -> int:
        return max(1000, cfg_int("json_shape_max_chars", _DEFAULT_STRING_OFFLOAD_CHARS))

    def snapshot_key(self) -> int:
        return self._limit()

    def should_apply(self, view) -> bool:
        limit = self._limit()
        for m in view.messages:
            if not needs_tool_projection(m):
                continue
            c = m.get("content")
            loaded = _load_json(c, limit) if isinstance(c, str) else None
            if loaded is not None and loaded[1]:
                return True
        return False

    @staticmethod
    def _save_segment(persister: tool_result_persister.ToolResultPersister, msg: Dict[str, Any], counter: List[int]):
        def save(payload: str) -> str:
            index = counter[0]
            counter[0] += 1
            call_id = str(msg.get("tool_call_id") or msg.get("name") or "tool")
            meta = {"tool_call_id": f"{call_id}#omitted-{index}", "name": msg.get("name") or "tool", "arguments": {}}
            return persister.persist_original(meta, payload)

        return save

    def apply(self, view) -> TierOutcome:
        limit = self._limit()
        can_persist = (
            bool(str(getattr(view, "session_id", "") or "")) or getattr(view, "artifact_root", None) is not None
        )
        persister: tool_result_persister.ToolResultPersister | None = None
        result: List[Dict[str, Any]] = []
        changed = 0
        for m in view.messages:
            c = m.get("content")
            if needs_tool_projection(m) and isinstance(c, str):
                loaded = _load_json(c, limit)
                if loaded is None or not loaded[1]:
                    result.append(m)
                    continue
                new_content: str | None = None
                if can_persist:
                    if persister is None:
                        try:
                            persister = tool_result_persister.ToolResultPersister(
                                str(getattr(view, "session_id", "") or "context"),
                                app_data_root=getattr(view, "artifact_root", None),
                            )
                        except Exception:
                            persister = None
                    if persister is not None:
                        new_content = shape_json_with_save(
                            c,
                            self._save_segment(persister, m, [0]),
                            string_limit=limit,
                        )
                if new_content is None and not can_persist:
                    new_content = shape_json_text(c, string_limit=limit)
                if new_content is not None and new_content != c:
                    m = {**m, "content": new_content}
                    changed += 1
            result.append(m)
        if changed == 0:
            return TierOutcome(messages=list(view.messages), saved_tokens=0, note="无超长 JSON")
        # [#R6] saved 由 pipeline 统一增量计（同 tool_prune），不再全量 count。
        return TierOutcome(messages=result, saved_tokens=0, note=f"骨架化 {changed} 条 JSON 结果")


def register(registry):
    """系统插件注册入口 — 被 runtime_component_loader.scan_roots 调用。"""
    registry.register(ToolResultShapeTier())
