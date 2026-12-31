# -*- coding: utf-8 -*-
"""内置 tier（order 15）：长工具结果落盘。

单条结果超阈值、或单条消息内结果合计超阈值时，把内容写入磁盘，
上下文内替换为 <persisted-output> 块（含文件路径 + 预览），
模型可按需用 read 回读完整内容。

只处理尚未入库的工具消息。全文先落盘，再交给后续单条结果限额处理。
该层只在 ingest 生效，不参与 send/ui 投影。
"""

from __future__ import annotations

from drifox_zero.sdk import (
    CACHE_NONE,
    STAGE_INGEST,
    TierOutcome,
    cfg_int,
    needs_tool_projection,
    offload_skip_tools,
    tool_registry_api,
    use,
)
from loguru import logger

tool_result_persister = use("service.tool_service:tool_result_persister")

_CHARS_PER_TOKEN = 4  # 节省字符 → token 的粗算口径（仅用于 stats 统计）


def _tool_api(kind: str = "read"):
    """工具注册表只读面 / 注入面（实现见 sdk.tool_registry_api）。"""
    return tool_registry_api(kind, module_globals=globals())


class ToolOffloadTier:
    id = "tool_offload"
    label = "长工具结果落盘"
    order = 15
    before = ("tool_result_shape", "codex_tool_output")
    # 设置页细项行副标题（component_items 走 AST 静态读取，仅支持字面量）
    description = "超长工具结果全文写入磁盘，上下文内留预览块+路径，模型可按需读回；对 prompt cache 友好"
    stages = frozenset({STAGE_INGEST})
    cache_impact = CACHE_NONE
    # 预览时 ContextPipelinePage 注入临时 artifact_root，落盘产物随预览更新清理。
    preview_safe = True
    default_enabled = False

    def should_apply(self, view) -> bool:
        single = cfg_int("single_result_threshold", 50_000)
        total = cfg_int("message_total_threshold", 200_000)
        skip = offload_skip_tools()
        # 能力面在循环外取一次：_tool_api 每次都要经能力池 + 调用方插件名
        # 推断，按条调用时长会话累积成主线程数百 ms 阻塞。
        api = _tool_api("read") or {}
        from drifox_zero.sdk import HARD_PERSIST_LIMIT as _HARD_PERSIST_LIMIT
        from drifox_zero.sdk import is_command_failure, needs_persist

        error_threshold = cfg_int("command_error_threshold", 4000)
        acc = 0
        for r in view.messages:
            if not needs_tool_projection(r):
                continue
            c = r.get("content", "")
            if not isinstance(c, str):
                continue  # 结构化内容由后续限额层按文本块处理，保留图片等非文本块。
            if self._skip(r.get("name", ""), skip, api):
                # 声明 no_offload（或名单内）却输出超硬上限：属工具自身缺陷，不兜底但要留痕。
                # 同一批消息每轮只被 should_apply 看一次；重试会重新 ingest，再告警一次是对的。
                if len(c) > _HARD_PERSIST_LIMIT:
                    logger.warning(
                        f"[Offload] 豁免工具返回超大结果: {r.get('name', '')} {len(c)} 字符"
                        f"（> {_HARD_PERSIST_LIMIT}），tier 不兜底"
                    )
                continue
            acc += len(c)
            # 与 persister.process 同源判定，避免「触发 apply 但什么都不做」的空转
            hit_cf = is_command_failure(r) and len(c) > error_threshold
            if needs_persist(len(c), r.get("success", True), single, hit_cf):
                return True
        return acc > total

    def apply(self, view) -> TierOutcome:
        single = cfg_int("single_result_threshold", 50_000)
        total = cfg_int("message_total_threshold", 200_000)
        skip = offload_skip_tools()
        api = _tool_api("read") or {}
        results = list(view.messages)
        indices = [
            i
            for i, msg in enumerate(results)
            if needs_tool_projection(msg)
            and isinstance(msg.get("content"), str)
            and not self._skip(msg.get("name", ""), skip, api)
        ]
        if not indices:
            return TierOutcome(messages=results, saved_tokens=0, note="无超大结果")
        batch = [dict(results[i]) for i in indices]
        persister = tool_result_persister.ToolResultPersister(
            view.session_id, app_data_root=getattr(view, "artifact_root", None)
        )
        processed, stats = persister.process(
            batch,
            single_threshold=single,
            total_threshold=total,
            command_error_threshold=cfg_int("command_error_threshold", 4000),
        )
        persisted = getattr(stats, "persisted_count", 0) or 0
        if not persisted:
            return TierOutcome(messages=results, saved_tokens=0, note="无超大结果")
        for i, msg in zip(indices, processed):
            results[i] = msg
        saved_chars = getattr(stats, "saved_chars", 0) or 0
        return TierOutcome(
            messages=results,
            saved_tokens=max(0, saved_chars // _CHARS_PER_TOKEN),
            note=f"落盘 {persisted} 个工具结果",
        )

    @staticmethod
    def _skip(name: str, skip: frozenset = frozenset(), api=None) -> bool:
        """配置名单或工具元数据声明免落盘，批处理在循环外取一次注册表。"""
        if not name:
            return False
        if name in skip:
            return True
        try:
            if api is None:
                api = _tool_api("read")
            return bool(api and api["is_no_offload"](name))
        except Exception:
            return False


def register(registry):
    """系统插件注册入口 — 被 runtime_component_loader.scan_roots 调用。"""
    registry["context.tier.register"](ToolOffloadTier())
