# -*- coding: utf-8 -*-
"""内置 tier（order 20）：工具结果截断（S1）。

超阈值 tool 输出按类型分层截断，保留头 + 尾 + 可操作省略标记：
  - read 类：给出被截断区间的文件行号 + read 取回指引
  - 行式条目（grep/list/glob）：按行保索引 + 缩小范围重查指引
  - 通用文本：字符头尾 + 缩小输出范围指引

错误保护（Manus keep-wrong-turns）：工具报错的结果（success=False）
截断阈值按倍数放宽（config: error_keep_multiplier，默认 ×4），
错误栈与纠错轨迹优先保留；超大错误仍会截断（防失控），
超长全文走 tool_offload 落盘可回读。

stage=ingest：只在入口裁新增 tool 结果。send 阶段会按运行时模型窗口重裁历史 tool 结果，切模型/改窗口即整段前缀失效。

cache_impact=none：截断发生在入口，同一条 tool 结果每次投影的字节完全一致，
前缀稳定 —— 这是本层与其他层的关键区别。

order 20 在 tool_offload(15) 落盘之后兜底：>50K 已落盘可回读，本层截断 24K~50K 的结果，保留头尾 + 取回指引，信息损失可控。
"""

from __future__ import annotations

from typing import Any, Dict, List

from app.plugins.sdk import cfg_int, prune_skip_tools, prune_tool_result
from app.plugins.sdk import resolve_tool_result_max_len, tool_registry_api
from app.plugins.contracts.context_policy import CACHE_NONE, STAGE_INGEST, TierOutcome, needs_tool_projection

_ERROR_KEEP_MULTIPLIER_DEFAULT = 4  # 错误结果保留倍数默认值（与 plugin.json default 同步）


def _tool_api(kind: str = "read"):
    """工具注册表只读面 / 注入面。

    优先用本模块的 ``ToolRegistry`` 符号（若存在：插件可注入替身，测试常用），
    否则经能力池（tool.read / tool.inject）。两者都不可用时返回 None。
    """
    cap = "tool.inject" if kind == "inject" else "tool.read"
    reg = globals().get("ToolRegistry")
    if reg is not None:
        try:
            inst = reg.get_instance()
            return _registry_api(inst, kind)
        except Exception:
            pass
    try:
        from app.plugins.capabilities.bootstrap import ensure_registered
        from app.plugins.capabilities.registry import CapabilityRegistry

        ensure_registered("tool")
        plugin = ""
        try:
            from pathlib import Path

            parts = Path(__file__).resolve().parts
            if "plugins" in parts:
                plugin = parts[parts.index("plugins") + 1]
        except Exception:
            pass
        pool = CapabilityRegistry.get_instance().build_pool(
            surface="tool", host=None, plugin=plugin, declared={cap, "state.kv", "plugin.log"}
        )
        if cap not in pool:
            return None
        return pool[cap]()
    except Exception:
        return None


def _tool_api(kind: str = "read"):
    """工具注册表只读面 / 注入面（实现见 sdk.tool_registry_api）。"""
    return tool_registry_api(kind, module_globals=globals())


class ToolPruneTier:
    id = "tool_prune"
    label = "工具结果截断"
    order = 20
    # 设置页细项行副标题（component_items 走 AST 静态读取，仅支持字面量）
    description = "超阈值工具结果保留头尾、省略中段并附重查指引；报错结果阈值×4 优先保留错误栈；阈值为 0 时按模型上下文容量自动定"
    stages = frozenset({STAGE_INGEST})
    cache_impact = CACHE_NONE
    preview_safe = True
    preview_sample = "任务开始\n" + "中间输出 " * 5500 + "\n任务完成"
    per_message = True

    def should_apply(self, view) -> bool:
        base = self._limit(view)
        mult = self._error_mult()
        skip = prune_skip_tools()
        # 能力面在循环外取一次：_tool_api 每次都要经能力池 + 调用方插件名推断，
        # 按「每条 tool 消息」调用时长会话会累积成主线程数百 ms 阻塞。
        api = _tool_api("read")
        for m in view.messages:
            if not needs_tool_projection(m) or self._skip(m.get("name", ""), skip, api):
                continue
            c = m.get("content")
            if isinstance(c, str) and len(c) > self._limit_for(m, base, mult):
                return True
        return False

    def apply(self, view) -> TierOutcome:
        base = self._limit(view)
        mult = self._error_mult()
        skip = prune_skip_tools()
        api = _tool_api("read")
        result: List[Dict[str, Any]] = []
        changed = 0
        pruned_errors = 0
        for m in view.messages:
            if needs_tool_projection(m) and isinstance(m.get("content"), str):
                name = m.get("name", "")
                if self._skip(name, skip, api):
                    result.append(m)
                    continue
                new_content = prune_tool_result(m["content"], max_len=self._limit_for(m, base, mult), tool_name=name)
                if new_content != m["content"]:
                    if self._is_error(m):
                        pruned_errors += 1
                    m = {**m, "content": new_content}
                    changed += 1
            result.append(m)
        if changed == 0:
            return TierOutcome(messages=list(view.messages), saved_tokens=0, note="无超阈值结果")
        # [#R6] saved 由 pipeline 统一增量计（view 前后两次 #I3 增量刷新差值），
        # tier 不再全量 count_messages_tokens(result)（N=800 档整表遍历已删）。
        note = f"截断 {changed} 条工具结果"
        if pruned_errors:
            note += f"（含 {pruned_errors} 条错误）"
        return TierOutcome(messages=result, saved_tokens=0, note=note)

    def _limit(self, view) -> int:
        """截断阈值：插件配置优先（0/未配则按模型上下文容量动态放大）。"""
        override = cfg_int("tool_result_max_len", 0)
        return override if override > 0 else resolve_tool_result_max_len(view.llm_config)

    @staticmethod
    def _error_mult() -> int:
        """错误保留倍数（config: error_keep_multiplier，默认 4，下限 1=关闭保护）。"""
        return max(1, cfg_int("error_keep_multiplier", _ERROR_KEEP_MULTIPLIER_DEFAULT))

    @staticmethod
    def _is_error(m: Dict[str, Any]) -> bool:
        """错误结果判定：worker 构造的 tool 消息带 success 字段，False 即报错。

        无 success 字段（外部导入的会话等）保守视为非错误，按原阈值截断。
        """
        return m.get("success") is False

    @classmethod
    def _limit_for(cls, m: Dict[str, Any], base: int, mult: int) -> int:
        """单条结果的实际截断阈值：错误结果按倍数放宽。"""
        return base * mult if cls._is_error(m) else base

    @staticmethod
    def _skip(name: str, skip: frozenset = frozenset(), api=None) -> bool:
        """免裁剪判定：工具自声明（metadata["no_prune"]）∪ 插件配置名单。

        api: 已取到的工具注册表只读面。批量判定时由调用方在循环外取一次传入，
        避免按条重建能力池；省略则就地取（单条调用 / 测试路径）。
        """
        if not name:
            return False
        try:
            if api is None:
                api = _tool_api("read")
            if api and api["is_no_prune"](name):
                return True
        except Exception:
            pass
        return name in skip


def register(registry):
    """系统插件注册入口 — 被 runtime_component_loader.scan_roots 调用。"""
    registry.register(ToolPruneTier())
