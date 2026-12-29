# -*- coding: utf-8 -*-
"""插件组件细项枚举（D10：per-tool / per-hook / per-template 粒度）

把「某插件的某组件下到底有哪些可单独开关的条目」这件事收敛到一处，
供设置卡 UI 展开子项时调用，也供过滤链路反查条目合法性。

设计要点：
- **现读内容**：细项枚举每次读磁盘 / registry。仅按完整源码或 YAML 头复用
  解析后的展示字符串，同路径等长改写、增删文件和注册表更新仍可见。
- **尽力而为**：任何一路枚举失败都只记 warning 并返回已收集到的部分，
  绝不让设置界面因为一个插件的怪异目录结构而整体崩掉。
- **条目 id 必须稳定**：它会被写进 `Settings.disabled_plugin_components`
  （形如 `plugin:component:item_id`）。因此只使用天然稳定的标识——
  注册名 / hook id / 文件名 stem——不使用序号或路径。
"""

from __future__ import annotations

import ast
import json
import time
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from sys import getsizeof
from typing import Dict, List, Optional, Tuple

from loguru import logger


@dataclass(frozen=True)
class ComponentItem:
    """组件下的一个可开关条目"""

    id: str  # 稳定标识（写入配置用）
    label: str = ""  # 展示名（空则回退 id）
    description: str = ""  # 副标题（辅助辨认，可空）

    @property
    def display_label(self) -> str:
        return self.label or self.id


# 细项来源分类：同一类目录结构共用一套枚举策略
_MD_SUBDIRS = frozenset({"commands", "agents", "skills", "themes"})
_YAML_SUBDIRS = frozenset({"team_templates"})
_PY_SUBDIRS = frozenset(
    {
        "providers",
        "model_adapters",
        "loop_policies",
        "hook_policies",
        "storages",
        "serializers",
        "gateways",
        "engines",
        "agent_runtimes",
        "context_tiers",
        "budget_resolvers",
    }
)
# 整体开关、不支持细分的组件（ui 是插件的一个 __init__ 入口，内部槽位
# 由插件自己 register_* 决定，切分没有稳定 id）
_ATOMIC_COMPONENTS = frozenset({"ui"})

_DESC_MAX = 72
_PY_SOURCE_CACHE_BYTES = 96 * 1024


def _shorten(text: str, limit: int = _DESC_MAX) -> str:
    """压缩描述为单行短文本（hook 的 prompt 常是多行长文）"""
    if not text:
        return ""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _resolve_plugin_path(plugin_name: str) -> Optional[Path]:
    """从 PluginManager 取插件根目录"""
    try:
        from .managers.plugin_manager import PluginManager

        plugin = PluginManager.get_instance().get_plugin(plugin_name)
        return plugin.path if plugin is not None else None
    except Exception:
        return None


# ── 各组件枚举实现 ────────────────────────────────


def _registered_tools() -> list:
    """插件工具是惰性加载的，读取快照前先触发首次加载。"""
    from .dependencies import schemas, tools_registry

    schemas.ensure_plugin_tools_loaded()
    return tools_registry().list()


def _items_tools(registrations: Iterable) -> List[ComponentItem]:
    items: List[ComponentItem] = []
    for reg in registrations:
        items.append(
            ComponentItem(
                id=reg.name,
                label=getattr(reg, "display_cn_name", "") or reg.name,
                description=_shorten(getattr(reg, "description", "") or ""),
            )
        )
    return sorted(items, key=lambda it: it.id)


def _items_hooks(plugin_dir: Optional[Path]) -> List[ComponentItem]:
    """Hook：读 hooks/hooks.json，每条带 id 的 hook 为一个条目

    结构：{"hooks": {EventName: [{"matcher": ..., "hooks": [{id, type, ...}]}]}}
    """
    if plugin_dir is None:
        return []
    hooks_file = plugin_dir / "hooks" / "hooks.json"
    if not hooks_file.exists():
        return []

    try:
        with open(hooks_file, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        logger.warning(f"[ComponentItems] 解析 {hooks_file} 失败: {e}")
        return []

    items: List[ComponentItem] = []
    seen: set = set()
    for event_name, rules in (data.get("hooks") or {}).items():
        if not isinstance(rules, list):
            continue
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            for hook in rule.get("hooks") or []:
                if not isinstance(hook, dict):
                    continue
                hook_id = hook.get("id")
                # 无 id 的 hook 无法稳定寻址，跳过（不写进配置）
                if not hook_id or hook_id in seen:
                    continue
                seen.add(hook_id)
                hook_type = hook.get("type", "")
                desc = hook.get("prompt") or hook.get("command") or hook.get("function") or ""
                items.append(
                    ComponentItem(
                        id=hook_id,
                        label=hook_id,
                        description=_shorten(f"{event_name} · {hook_type} · {desc}"),
                    )
                )
    return sorted(items, key=lambda it: it.id)


def _items_mcp(plugin_dir: Optional[Path]) -> List[ComponentItem]:
    """MCP：.mcp.json 的 mcpServers 下每个 server 为一个条目"""
    return _items_json_keys(plugin_dir / ".mcp.json" if plugin_dir else None, wrapper="mcpServers")


def _items_lsp(plugin_dir: Optional[Path]) -> List[ComponentItem]:
    """LSP：.lsp.json 顶层每个 server 为一个条目（无 mcpServers 包装）"""
    return _items_json_keys(plugin_dir / ".lsp.json" if plugin_dir else None, wrapper="")


def _items_json_keys(json_path: Optional[Path], wrapper: str = "") -> List[ComponentItem]:
    if json_path is None or not json_path.exists():
        return []
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        logger.warning(f"[ComponentItems] 解析 {json_path} 失败: {e}")
        return []
    node = data.get(wrapper) if wrapper else data
    if not isinstance(node, dict):
        return []
    return [ComponentItem(id=name) for name in sorted(node.keys())]


@lru_cache(maxsize=64)
def _md_labels(header: str, agent: bool = False) -> tuple[str, str]:
    import yaml

    meta = yaml.safe_load(header)
    if not isinstance(meta, dict):
        return "", ""
    # 智能体的 display_name 只用于展示，用户开关和调用仍以文件名为准。
    label = meta.get("display_name") if agent else None
    label = label.strip() if isinstance(label, str) else ""
    return label or str(meta.get("name") or ""), _shorten(str(meta.get("description") or ""))


def _parse_md_frontmatter(path: Path) -> tuple[str, str]:
    """只复用小型 YAML 头的展示值，不保留正文和可变字典。"""
    try:
        content = path.read_text(encoding="utf-8")
        if content.startswith("---"):
            end = content.find("---", 3)
            header = content[3:end] if end >= 0 else content[3:]
            if getsizeof(header) > 8192:
                return _md_labels.__wrapped__(header, path.parent.name == "agents")
            return _md_labels(header, path.parent.name == "agents")
    except Exception:
        pass
    return "", ""


def _items_md(directory: Optional[Path], pattern: str = "*.md") -> List[ComponentItem]:
    """按文件名 stem 枚举 md 目录，并从 frontmatter 取显示名、名称与描述

    智能体 / 命令等 md 组件的说明写在 frontmatter 的 description 里，
    只取文件名的话设置页细项行就没有任何可辨认信息。
    """
    if directory is None or not directory.exists():
        return []
    items: List[ComponentItem] = []
    for p in sorted(directory.glob(pattern)):
        if p.name.startswith("_"):
            continue
        label, desc = _parse_md_frontmatter(p)
        items.append(ComponentItem(id=p.stem, label=label, description=desc))
    return sorted(items, key=lambda it: it.id)


def _items_stem(directory: Optional[Path], pattern: str) -> List[ComponentItem]:
    """按文件名 stem 枚举（yaml / py 目录通用；md 目录走 _items_md）

    py 目录额外尝试读取模块内实现的 ``label`` / ``order`` / ``description``
    类属性（上下文层这类组件：类上有中文 label 与 order，比裸文件名好辨认
    得多；description 给细项行副标题，说明这一层具体干什么）。
    读取走 AST 静态解析，不 exec 模块 —— 避免枚举设置页时触发插件副作用。
    """
    if directory is None or not directory.exists():
        return []
    py_mode = pattern.endswith(".py")
    items: List[ComponentItem] = []
    for p in sorted(directory.glob(pattern)):
        if p.name.startswith("_"):
            continue
        label, desc = _py_module_meta(p) if py_mode else ("", "")
        items.append(ComponentItem(id=p.stem, label=label, description=desc))
    return sorted(items, key=lambda it: it.id)


def _py_module_meta(path: Path) -> Tuple[str, str]:
    """从 py 文件静态提取实现类的 label / order / description（失败返回空对）。

    只做 AST 遍历取类属性字面量，不导入模块 —— 枚举动作必须零副作用。
    返回 ``(显示名, 副标题)``：有 order 时显示名拼「order N ·」前缀；
    副标题为 description（超长按单行压缩，悬停可看全文由 UI tooltip 兜底）。
    """
    try:
        source = path.read_text(encoding="utf-8")
        if "class" not in source:
            return "", ""
        if getsizeof(source) > _PY_SOURCE_CACHE_BYTES:
            return _py_labels.__wrapped__(source)
        return _py_labels(source)
    except OSError, SyntaxError, UnicodeDecodeError:
        return "", ""


@lru_cache(maxsize=48)
def _py_labels(source: str) -> tuple[str, str]:
    """仅缓存不可变的展示值，不持有 AST。源码键合计最多 4.5 MiB。"""
    # Python 将标识符按 NFKC 规范化。仅对小文件做候选筛选，解析始终使用原文。
    if "label" not in source and "description" not in source and getsizeof(source) <= _PY_SOURCE_CACHE_BYTES:
        normalized = unicodedata.normalize("NFKC", source)
        if "label" not in normalized and "description" not in normalized:
            return "", ""
    tree = ast.parse(source)
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        label = ""
        order = None
        description = ""
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign):
                continue
            for tgt in stmt.targets:
                if not isinstance(tgt, ast.Name):
                    continue
                if tgt.id == "label" and isinstance(stmt.value, ast.Constant):
                    label = str(stmt.value.value or "")
                elif tgt.id == "order" and isinstance(stmt.value, ast.Constant):
                    order = stmt.value.value
                elif tgt.id == "description" and isinstance(stmt.value, ast.Constant):
                    description = str(stmt.value.value or "")
        if not (label or description):
            continue
        name = f"order {order} · {label}" if order is not None else label
        return name, _shorten(description)
    return "", ""


# ── 对外 API ──────────────────────────────────────


def list_component_items(
    plugin_name: str,
    component: str,
    plugin_path: Optional[Path] = None,
) -> List[ComponentItem]:
    """列出插件某组件下的全部可开关条目

    Args:
        plugin_name: 插件目录名
        component: 组件名（tools / hooks / team_templates / ...）
        plugin_path: 插件根目录；缺省时向 PluginManager 查询

    Returns:
        条目列表（按 id 排序）。不支持细分的组件（如 ui）返回空列表。
    """
    if component in _ATOMIC_COMPONENTS:
        return []

    path = plugin_path or _resolve_plugin_path(plugin_name)
    try:
        if component == "tools":
            source = f"plugin:{plugin_name}"
            return _items_tools(reg for reg in _registered_tools() if reg.source == source)
        if component == "hooks":
            return _items_hooks(path)
        if component == "mcp":
            return _items_mcp(path)
        if component == "lsp":
            return _items_lsp(path)
        if component in _MD_SUBDIRS:
            return _items_md(path / component if path else None, "*.md")
        if component in _YAML_SUBDIRS:
            return _items_stem(path / component if path else None, "*.yaml")
        if component in _PY_SUBDIRS:
            return _items_stem(path / component if path else None, "*.py")
    except Exception as e:
        logger.warning(f"[ComponentItems] 枚举 {plugin_name}:{component} 失败: {e}")
    return []


def supports_items(component: str) -> bool:
    """该组件是否支持细项级开关"""
    return component not in _ATOMIC_COMPONENTS


#
# 搜索关键词可能命中的是细项 id（用户想关掉某个具体工具时会直接搜工具名），
# 这意味着要遍历全部插件 × 全部组件。逐个现读会放大成上百次目录扫描，
# 因此缓存一份索引。TTL 到期或 invalidate_item_index() 后重建（插件热重载、
# 工具重新注册等场景由调用方触发）。

_item_index_cache: Optional[Tuple[float, Dict[str, Dict[str, List[ComponentItem]]]]] = None
_ITEM_INDEX_TTL = 60.0


def invalidate_item_index() -> None:
    """丢弃细项索引缓存（插件/工具发生增删后调用）"""
    global _item_index_cache
    _item_index_cache = None


def _enabled_plugin_entries() -> List[Tuple[str, Path, List[str]]]:
    """[(plugin_name, plugin_path, [components])]，已启用且至少含一个组件"""
    from .managers.plugin_manager import PluginManager

    entries: List[Tuple[str, Path, List[str]]] = []
    for plugin in PluginManager.get_instance().get_enabled_plugins():
        comps = [c for c, v in plugin.components.items() if v]
        if comps:
            entries.append((plugin.name, plugin.path, comps))
    return entries


def build_item_index(
    entries: Optional[List[Tuple[str, Path, List[str]]]] = None,
    force: bool = False,
) -> Dict[str, Dict[str, List[ComponentItem]]]:
    """构建 {plugin_name: {component: [ComponentItem]}} 索引（带 TTL 缓存）

    Args:
        entries: 预取的插件条目；缺省时向 PluginManager 查询全部已启用插件
        force: 忽略 TTL 强制重建

    Returns:
        只包含「确有细项」的插件与组件——空组件不进索引，
        这样 UI 可以据此决定是否显示展开按钮。
    """
    global _item_index_cache
    if not force and _item_index_cache is not None:
        ts, index = _item_index_cache
        if time.time() - ts < _ITEM_INDEX_TTL:
            return index

    if entries is None:
        try:
            entries = _enabled_plugin_entries()
        except Exception as e:
            logger.warning(f"[ComponentItems] 枚举已启用插件失败: {e}")
            entries = []

    index: Dict[str, Dict[str, List[ComponentItem]]] = {}
    # 只在本次重建期间分组，避免每个工具插件都拷贝、扫描整个注册表。
    tools: dict[str, list] | None = None
    for name, path, comps in entries:
        per: Dict[str, List[ComponentItem]] = {}
        for comp in comps:
            if comp == "tools":
                try:
                    if tools is None:
                        groups: dict[str, list] = {}
                        for reg in _registered_tools():
                            groups.setdefault(reg.source, []).append(reg)
                        tools = groups
                    items = _items_tools(tools.get(f"plugin:{name}", ()))
                except Exception:
                    # 异常注册项仍按单个插件隔离处理。
                    items = list_component_items(name, comp, path)
            else:
                items = list_component_items(name, comp, path)
            if items:
                per[comp] = items
        if per:
            index[name] = per

    _item_index_cache = (time.time(), index)
    return index
