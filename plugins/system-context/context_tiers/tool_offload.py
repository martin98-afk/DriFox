# -*- coding: utf-8 -*-
"""内置 tier（order 15）：长工具结果落盘。

单条结果超阈值、或单条消息内结果合计超阈值时，把内容写入磁盘，
上下文内替换为 <persisted-output> 块（含文件路径 + 预览），
模型可按需用 read 回读完整内容。

════ 顺序：为何在 tool_prune(20) 之前 ════
落盘可回读全文（信息保留），截断中间段永久丢失（有损）。单条 >50K
的结果无论先后都必然被处理，先落盘只多一次写盘；若排在截断之后，
内容已被截到 ≤24K，single 阈值(50K)永不触发，本层退化成死层。
先落盘后截断：>50K 落盘、24K~50K 截断，两层语义正交。

════ 缓存保护 ════
这是全 cascade 中对 prompt cache 最友好的一层：persister 内部的 _frozen
冻结表保证「同一 tool_call_id 每轮都用同一份预览字符串」，字节恒定，
因此本层实际 cache_impact=none —— 落盘只发生一次，后续每轮投影完全相同。

stage 仅 ingest：落盘按既有决策继续改存储（省内存与磁盘带宽），
属入库副作用，不参与 send/ui 投影。声明式约束替代了原先
「ui 估算处没写那行 persister 调用」的隐式保证。
"""

from __future__ import annotations

from typing import Any, Dict, List

from drifox_zero.sdk import CACHE_NONE, STAGE_INGEST, TierOutcome, cfg_int, offload_skip_tools, tool_registry_api, use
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
        api = _tool_api("read")
        from drifox_zero.sdk import HARD_PERSIST_LIMIT as _HARD_PERSIST_LIMIT
        from drifox_zero.sdk import is_command_failure, needs_persist

        error_threshold = cfg_int("command_error_threshold", 4000)
        acc = 0
        for r in view.messages:
            if r.get("_context_ingested"):
                continue
            c = r.get("content", "")
            if not isinstance(c, str):
                c = str(c) if c is not None else ""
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
        # 阈值打通：插件配置直达 persister 判定（process 不再用模块常量兜底）


        skip = offload_skip_tools()
        api = _tool_api("read")
        results = list(view.messages)
        indices = [
            i
            for i, msg in enumerate(results)
            if not msg.get("_context_ingested") and not self._skip(msg.get("name", ""), skip, api)
        ]
        batch = [dict(results[i]) for i in indices]
        artifact_root = getattr(view, "artifact_root", None)
        persister = (
            tool_result_persister.ToolResultPersister(view.session_id, app_data_root=artifact_root)
            if artifact_root is not None
            else tool_result_persister.ToolResultPersister(view.session_id)
        )
        processed, stats = persister.process(
            batch,
            single_threshold=single,
            total_threshold=total,
            command_error_threshold=cfg_int("command_error_threshold", 4000),
        )
        for i, msg in zip(indices, processed):
            results[i] = msg
        persisted = getattr(stats, "persisted_count", 0) or 0
        if not persisted:
            return TierOutcome(messages=list(view.messages), saved_tokens=0, note="无超大结果")
        saved_chars = getattr(stats, "saved_chars", 0) or 0
        return TierOutcome(
            messages=results,
            saved_tokens=max(0, saved_chars // _CHARS_PER_TOKEN),
            note=f"落盘 {persisted} 个工具结果",
        )

    @staticmethod
    def _skip(name: str, skip: frozenset = frozenset(), api=None) -> bool:
        """免落盘判定：工具自声明（metadata["no_offload"]）∪ 插件配置名单。

        api: 已取到的工具注册表只读面。批量判定时由调用方在循环外取一次传入，
        避免按条重建能力池；省略则就地取（单条调用 / 测试路径）。

        ⚠️ 声明 no_offload 却返回 >_HARD_PERSIST_LIMIT 属工具自身缺陷，tier 不兜底；
        这类情况由 should_apply 侧的告警留痕（apply 不会跑，不负责告警）。
        """
        if not name:
            return False
        try:
            if api is None:
                api = _tool_api("read")
            if api and api["is_no_offload"](name):
                return True
        except Exception:
            pass
        return name in skip


def register(registry):
    """系统插件注册入口 — 被 runtime_component_loader.scan_roots 调用。"""
    registry["context.tier.register"](ToolOffloadTier())
