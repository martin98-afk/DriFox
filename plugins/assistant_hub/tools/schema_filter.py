# -*- coding: utf-8 -*-
"""schema_filter.py — 助手预置工具档位（控制初始注入的 schema）

按当前会话归属助手的 tool_access 档位，控制初始注入的工具 schema（不影响可用性，未注入的可经 tool_search 找回）：
- full    不过滤（默认）
- coding  常用文件与终端工具直接调用，其余可搜索后中转
- readonly 仅保留安全类工具（registry danger 分类驱动，动态，MCP 工具走启发式兜底）
- minimal 仅保留 bash / write / edit（无元工具，其余不可调用）
- search  仅保留 tool_search / tool_execute（其余搜索后中转调用）
- none    不注入任何工具

注册：register(registry)（PluginToolLoader 调用）→ ToolRegistry 单例
register_schema_filter("assistant_hub", fn)；插件禁用/卸载/热重载时
unload_plugin_tools 按 owner 自动清理。

manager 获取：只读 sys.modules["assistant_hub_manager"]（与 experience_tools 同模式）。
"""

import sys
from typing import Any, Dict, List

from loguru import logger
from drifox_zero.sdk import tool_registry_api

_MANAGER_MODULE_NAME = "assistant_hub_manager"
_CODING_TOOLS = frozenset({"read", "grep", "glob", "list", "write", "edit", "multi_edit", "bash", "programmatic"})


def _tool_api(kind: str = "read"):
    """工具注册表只读面 / 注入面（实现见 sdk.tool_registry_api）。"""
    return tool_registry_api(kind, module_globals=globals())

def _get_manager():
    mod = sys.modules.get(_MANAGER_MODULE_NAME)
    if mod is None:
        return None
    return mod.AssistantManager.get_instance()


def _without_learning(schemas):
    """关闭接管时，不向模型推荐不可用的验收和经验检索。保留注册表原定义。"""
    for index, schema in enumerate(schemas):
        fn = schema.get("function", {})
        if fn.get("name") != "tool_search":
            continue
        # 同名覆盖或其他过滤器已改写契约时不裁剪。注册表不可读也不能中断后续角色过滤。
        try:
            api = _tool_api()
            entry = api["get"]("tool_search") if api else None
            if not entry or entry.source != "plugin:assistant_hub" or entry.schema["function"] != fn:
                return schemas
        except Exception:
            return schemas
        params = fn.get("parameters")
        props = params.get("properties") if isinstance(params, dict) else None
        mode = props.get("mode") if isinstance(props, dict) else None
        if not isinstance(mode, dict) or mode.get("enum") != ["search", "discover", "list", "experience"]:
            return schemas
        optional = {"checks", "experience_id"}
        if not optional.issubset(props) or optional.intersection(params.get("required") or ()):
            return schemas
        visible = {key: value for key, value in props.items() if key not in optional}
        visible["mode"] = {**mode, "enum": mode["enum"][:-1], "description": "默认 search，discover 找组合，list 列目录"}
        updated = {**fn, "parameters": {**params, "properties": visible}}
        result = list(schemas)
        result[index] = {**schema, "function": updated}
        return result
    return schemas


def filter_tools_schema(schemas: List[Dict[str, Any]], ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    """按会话归属助手的档位裁剪 schema 列表（ToolRegistry schema 过滤器协议）。"""
    if (ctx or {}).get("ai_capability_management") is False:
        schemas = _without_learning(schemas)
    mgr = _get_manager()
    if mgr is None or not schemas:
        return schemas
    sid = str((ctx or {}).get("session_id") or "")
    try:
        mode = mgr.tool_access_for(sid)
    except Exception as e:
        if (ctx or {}).get("nested_call"):
            return []
        logger.debug(f"[assistant_hub.schema_filter] 档位解析失败，不过滤: {e}")
        return schemas
    if mode == "full":
        return schemas
    if mode == "minimal":
        # bash 万能执行 + 写入/编辑；无元工具，未注入的其余工具不可调用
        return [s for s in schemas if s.get("function", {}).get("name", "") in ("bash", "write", "edit")]
    if mode in ("coding", "search"):
        # 编排按需查询不占初始工具快照；readonly / minimal / none 仍按原档位过滤。
        if (ctx or {}).get("nested_call"):
            return schemas
        # 缺少任一检索或中转入口时不可延后加载，保留已获准的定义。
        if not {"tool_search", "tool_execute"}.issubset(s.get("function", {}).get("name") for s in schemas):
            return schemas
        # 主对话先收集档位偏好，等角色、团队及其他过滤器执行完再生成目录。
        projection = (ctx or {}).get("tool_projection")
        if projection is not None:
            projection["direct"] = {"tool_search", "tool_execute"} | (_CODING_TOOLS if mode == "coding" else set())
            return schemas
        # 快照仅列服务名，让模型知道应搜什么；具体工具和参数按需取。
        servers = sorted({
            name.split("__", 2)[1]
            for schema in schemas
            if (name := schema.get("function", {}).get("name", "")).startswith("mcp__")
        })
        kept = []
        catalog = []
        for schema in schemas:
            fn = schema.get("function", {})
            name = fn.get("name")
            if name == "tool_execute" or (mode == "coding" and name in _CODING_TOOLS):
                kept.append(schema)
            elif name == "tool_search":
                kept.append(schema)
            elif not name or name.startswith("mcp__"):
                continue
            else:
                brief = (fn.get("description") or "").strip().split("\n")[0][:32]
                catalog.append(f"{name}: {brief}" if brief else name)
        search = next((s for s in kept if s.get("function", {}).get("name") == "tool_search"), None)
        if search is not None:
            fn = search["function"]
            extra = []
            if servers:
                summary = "、".join(servers[:16])
                if len(servers) > 16:
                    summary += f" 等 {len(servers)} 个"
                extra.append(f"当前工具快照的 MCP 服务：{summary}。")
            if catalog:
                shown = catalog[:20]
                line = "；".join(shown)
                if len(catalog) > len(shown):
                    line += f"；另 {len(catalog) - len(shown)} 个"
                extra.append(f"可搜索的工具：{line}。")
            if extra:
                desc = fn.get("description", "") + "\n" + "\n".join(extra)
                kept[kept.index(search)] = {**search, "function": {**fn, "description": desc}}
        return kept
    if mode == "none":
        return []
    # readonly：仅安全类工具（registry danger 驱动；mcp__ 工具按启发式兜底）
    from drifox_zero.sdk import DANGER_SAFE, classify_tool_danger

    kept = []
    for s in schemas:
        name = s.get("function", {}).get("name", "")
        if classify_tool_danger(name) == DANGER_SAFE:
            kept.append(s)
    return kept


def register(registry):
    """工具插件化注册入口（PluginToolLoader 调用）：注册 schema 过滤器。"""
    try:
        api = _tool_api("inject")

        if api is None:
            logger.warning("[assistant_hub] 无 tool.inject 能力，schema 过滤器未注册")
            return
        api["register_schema_filter"]("assistant_hub", filter_tools_schema)
        logger.debug("[assistant_hub] schema 过滤器已注册")
    except Exception as e:
        logger.warning(f"[assistant_hub] schema 过滤器注册失败: {e}")
