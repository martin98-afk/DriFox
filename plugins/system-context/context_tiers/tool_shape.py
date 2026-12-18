# -*- coding: utf-8 -*-
"""内置 tier（order 18）：超长 JSON 工具结果结构骨架化，省略段落盘并写回路径。

骨架化保留结构，模型能看出“这是被省略的列表”而不是“数据就这些”：
  - 对象：保留键名（键数超限时保留前 N 个 + 省略计数）
  - 数组：保留前 4 项 + 后 2 项，中间插入 {"_omitted": 数量}
  - 长字符串：保留前 200 字符
  - 嵌套深度上限 6 层

每一处被省略的内容都会单独写入会话工具结果目录（可用 read 回读），并把文件路径写回
对应的省略标记；省略段各自一个文件，互不覆盖。写盘失败或无法缩短时保留原文。

非 JSON 内容一律不动，交给单条工具结果限额层处理。

cache_impact=none：同一条结果（同 tool_call_id、同内容）的落盘路径恒定，输出幂等，
后续每轮投影字节一致，前缀稳定。
"""
from __future__ import annotations

import json
import re
from itertools import islice
from typing import Any, Callable, Dict, List

from app.core.context import TextTransformMemo
from app.core.tools.tool_result_persister import ToolResultPersister
from app.plugins.contracts.context_policy import CACHE_NONE, STAGE_INGEST, TierOutcome, needs_tool_projection
from app.plugins.sdk import cfg_int

# 触发骨架化的 JSON 正文长度（字符）
_DEFAULT_MAX_CHARS = 8000
# 单字符串保留长度
_STR_KEEP = 200
# 数组保留头尾
_LIST_HEAD = 4
_LIST_TAIL = 2
# 对象键数上限
_MAX_KEYS = 30
# 嵌套深度上限
_MAX_DEPTH = 6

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


class _PathSlot:
    """省略段文件路径占位；空路径时对应字段整体不输出。"""

    __slots__ = ("index",)

    def __init__(self, index: int):
        self.index = index


def _shrink(value: Any, depth: int, omissions: List[str]) -> Any:
    """递归骨架化：返回仍是可 JSON 序列化的结构；省略内容原文收集进 omissions。"""
    if depth >= _MAX_DEPTH:
        if isinstance(value, (dict, list)):
            omissions.append(json.dumps(value, ensure_ascii=False, indent=2))
            name = type(value).__name__
            count = len(value)
            return _TextOmit(
                len(omissions) - 1,
                f"<{name} 深度超限，共 {count} 项>",
                f"<{name} 深度超限，共 {count} 项，完整内容：{{path}}>",
            )
        return value
    if isinstance(value, str):
        if len(value) <= _STR_KEEP:
            return value
        omissions.append(value[_STR_KEEP:])
        prefix = value[:_STR_KEEP]
        total = len(value)
        return _TextOmit(
            len(omissions) - 1,
            prefix + f"…(共 {total} 字符)",
            prefix + f"…(共 {total} 字符，其余内容：{{path}})",
        )
    if isinstance(value, dict):
        # 已骨架化的对象：带省略标记且键数在上限内，原样返回（保证幂等）
        if "_omitted_keys" in value and len(value) <= _MAX_KEYS + 2:
            return value
        out: Dict[str, Any] = {}
        for k, v in islice(value.items(), _MAX_KEYS):
            out[str(k)] = _shrink(v, depth + 1, omissions)
        if len(value) > _MAX_KEYS:
            extra = {str(k): v for k, v in islice(value.items(), _MAX_KEYS, None)}
            omissions.append(json.dumps(extra, ensure_ascii=False, indent=2))
            out["_omitted_keys"] = len(value) - _MAX_KEYS
            out["_omitted_keys_path"] = _PathSlot(len(omissions) - 1)
        return out
    if isinstance(value, list):
        # 已骨架化的数组：头 + {"_omitted"} + 尾，原样返回（保证幂等）
        if (
            len(value) == _LIST_HEAD + _LIST_TAIL + 1
            and isinstance(value[_LIST_HEAD], dict)
            and {"_omitted"} <= set(value[_LIST_HEAD]) <= {"_omitted", "_omitted_path"}
        ):
            return value
        if len(value) <= _LIST_HEAD + _LIST_TAIL:
            return [_shrink(v, depth + 1, omissions) for v in value]
        head = [_shrink(v, depth + 1, omissions) for v in value[:_LIST_HEAD]]
        tail = [_shrink(v, depth + 1, omissions) for v in value[-_LIST_TAIL:]]
        omitted = value[_LIST_HEAD:-_LIST_TAIL]
        omissions.append(json.dumps(omitted, ensure_ascii=False, indent=2))
        marker = {"_omitted": len(omitted), "_omitted_path": _PathSlot(len(omissions) - 1)}
        return head + [marker] + tail
    return value


def _render(node: Any, paths: List[str] | None) -> str:
    """把骨架树序列化为 JSON 文本；paths 提供每个省略段落盘路径（None=不带路径）。"""
    if isinstance(node, _TextOmit):
        path = paths[node.index] if paths and node.index < len(paths) else ""
        text = node.template.format(path=path) if path else node.plain
        return json.dumps(text, ensure_ascii=False)
    if isinstance(node, _PathSlot):
        path = paths[node.index] if paths and node.index < len(paths) else ""
        return json.dumps(path, ensure_ascii=False)
    if isinstance(node, dict):
        items = []
        for k, v in node.items():
            if isinstance(v, _PathSlot) and not (paths and v.index < len(paths) and paths[v.index]):
                continue
            items.append(json.dumps(str(k), ensure_ascii=False) + ":" + _render(v, paths))
        return "{" + ",".join(items) + "}"
    if isinstance(node, list):
        return "[" + ",".join(_render(v, paths) for v in node) + "]"
    return json.dumps(node, ensure_ascii=False)


def shape_json_text(text: str) -> str:
    """骨架化 JSON 文本（不落盘，省略标记只含计数）；非 JSON 或无法缩短时原样返回。"""
    hit = _shape_memo.get(text)
    if hit is not None:
        return hit
    if not _JSON_START_RE.match(text):
        return _shape_memo.put(text, text)
    try:
        data = json.loads(text.strip())
    except Exception:
        return _shape_memo.put(text, text)
    try:
        omissions: List[str] = []
        shaped = _render(_shrink(data, 0, omissions), None)
    except Exception:
        return _shape_memo.put(text, text)
    out = shaped if len(shaped) < len(text) else text
    return _shape_memo.put(text, out)


def shape_json_with_save(text: str, save: Callable[[str], str]) -> str | None:
    """骨架化并把每段省略原文交给 save 落盘，路径写回对应标记。

    返回新文本；非 JSON、没有可省略内容、缩短后不更短或 save 抛错时返回 None（调用方保留原文）。
    """
    if not _JSON_START_RE.match(text):
        return None
    try:
        data = json.loads(text.strip())
    except Exception:
        return None
    try:
        omissions: List[str] = []
        tree = _shrink(data, 0, omissions)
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
    description = "超长 JSON 工具结果保留结构骨架（键名、数组头尾、长串截断），每段省略内容分别落盘并把文件路径写回结果，可用 read 回查；输出仍是合法 JSON，非 JSON 内容不动"
    stages = frozenset({STAGE_INGEST})
    cache_impact = CACHE_NONE
    preview_safe = True
    preview_sample = '{"values":[' + ",".join(['"long diagnostic value"'] * 500) + ']}'

    def _limit(self) -> int:
        return max(1000, cfg_int("json_shape_max_chars", _DEFAULT_MAX_CHARS))

    def should_apply(self, view) -> bool:
        limit = self._limit()
        for m in view.messages:
            if not needs_tool_projection(m):
                continue
            c = m.get("content")
            if isinstance(c, str) and len(c) > limit and _JSON_START_RE.match(c):
                return True
        return False

    @staticmethod
    def _save_segment(persister: ToolResultPersister, msg: Dict[str, Any], counter: List[int]):
        def save(payload: str) -> str:
            index = counter[0]
            counter[0] += 1
            call_id = str(msg.get("tool_call_id") or msg.get("name") or "tool")
            meta = {"tool_call_id": f"{call_id}#omitted-{index}", "name": msg.get("name") or "tool", "arguments": {}}
            return persister.persist_original(meta, payload)

        return save

    def apply(self, view) -> TierOutcome:
        limit = self._limit()
        can_persist = bool(str(getattr(view, "session_id", "") or "")) or getattr(view, "artifact_root", None) is not None
        persister: ToolResultPersister | None = None
        result: List[Dict[str, Any]] = []
        changed = 0
        for m in view.messages:
            c = m.get("content")
            if needs_tool_projection(m) and isinstance(c, str) and len(c) > limit and _JSON_START_RE.match(c):
                new_content: str | None = None
                if can_persist:
                    if persister is None:
                        try:
                            persister = ToolResultPersister(
                                str(getattr(view, "session_id", "") or "context"),
                                app_data_root=getattr(view, "artifact_root", None),
                            )
                        except Exception:
                            persister = None
                    if persister is not None:
                        new_content = shape_json_with_save(c, self._save_segment(persister, m, [0]))
                if new_content is None and not can_persist:
                    new_content = shape_json_text(c)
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
