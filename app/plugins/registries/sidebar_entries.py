# -*- coding: utf-8 -*-
"""侧栏插件条目快照 —— TabPanel 侧栏与能力池 plugin.entries 的唯一口径。

条目来源三条（与 refresh_ui_plugins 原有采集顺序一致）：
1. register_sidebar_item 独立侧栏项
2. register_window 独立弹窗项（popout: 合成分身除外）
3. 存量 floating card（插件已注册独立 sidebar 项时跳过其卡片派生）

分组（常驻区 / 「插件扩展」弹窗）判定优先序：用户固定（pin）> 显式注册 group > 插件归属。
pin 与 is_system 只有主程序知道，故分组结果由本模块统一给出，插件不得自行重算。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from loguru import logger

PINNED_PLUGINS_KEY = "pinned_plugins"

# 内置入口接管声明（写在 register_sidebar_item 的 metadata 里）：
# 值 = 内置入口 ID，宿主据此把内置行隐藏、改为渲染该条目。
# 目前支持的入口："custom_plugins"（侧栏「插件扩展」行）。
REPLACES_BUILTIN_KEY = "replaces_builtin_entry"
BUILTIN_ENTRY_CUSTOM_PLUGINS = "custom_plugins"


def get_pinned_plugins() -> set:
    """读取固定在常驻区的插件名集合（异常/脏数据回退空集）"""
    try:
        from app.utils.app_state import get as _state_get

        pinned = _state_get(PINNED_PLUGINS_KEY, [])
        return set(pinned) if isinstance(pinned, list) else set()
    except Exception:  # noqa: BLE001
        return set()


def set_plugin_pinned(plugin_name: str, pinned: bool = True) -> List[str]:
    """写插件固定标记（用户级，落 app_state）；返回排序后的新集合"""
    from app.utils.app_state import set as _state_set

    current = get_pinned_plugins()
    name = str(plugin_name or "").strip()
    if not name:
        return sorted(current)
    if pinned:
        current.add(name)
    else:
        current.discard(name)
    fresh = sorted(current)
    _state_set(PINNED_PLUGINS_KEY, fresh)
    return fresh


def resolve_entry_group(plugin_name: str, explicit_group: str, pm: Any, pinned: Iterable[str]) -> str:
    """侧边栏条目归属区判定：返回 "system"（常驻区）| "custom"（自定义折叠区）

    优先序：用户固定（pin）> 显式注册 group > 插件归属。
    插件归属 = is_system（仓库内置）或 overridden_by == "system"——后者是
    「用户根同名副本覆盖内置版」（插件市场更新内置插件的影子副本策略），
    不消费该标记时更新后的内置插件条目会从常驻区掉进自定义区。
    """
    if plugin_name in pinned:
        return "system"
    if explicit_group in ("system", "custom"):
        return explicit_group
    try:
        plugin_info = pm.get_plugin(plugin_name)
    except Exception:  # noqa: BLE001
        plugin_info = None
    if plugin_info is not None and (
        plugin_info.is_system or getattr(plugin_info, "overridden_by", "") == "system"
    ):
        return "system"
    return "custom"


def _entry_fields(entry: Any) -> Tuple[str, int, str]:
    """条目取 (plugin_name, priority, title)；dict 与旧 tuple 两种形态都吃"""
    if isinstance(entry, dict):
        return (
            str(entry.get("plugin_name") or ""),
            int(entry.get("priority") or 0),
            str(entry.get("title") or ""),
        )
    return str(entry[3]), int(entry[4] or 0), str(entry[2] or "")


def sort_plugin_entries(entries: list, pinned: Iterable[str] = frozenset()) -> list:
    """插件条目统一排序：固定项置顶 → priority 降序 → title 字母序兜底（稳定）

    regression：refresh_ui_plugins 曾直接 `sort(key=title.lower())`
    导致 SidebarItemInfo.priority 失效（注册优先级被字母序覆盖）。
    """
    pinned_set = set(pinned)

    def _key(entry: Any):
        plugin_name, priority, title = _entry_fields(entry)
        return (0 if plugin_name in pinned_set else 1, -priority, title.lower())

    return sorted(entries, key=_key)


def _make_entry(
    kind: str,
    key: str,
    title: str,
    plugin_name: str,
    group: str,
    priority: int,
    icon_path: str,
    badge: Any,
    pinned: bool,
    container: str = "",
    launcher: bool = False,
) -> Dict[str, Any]:
    return {
        "kind": kind,
        "key": key,
        "title": title,
        "plugin_name": plugin_name,
        "group": group,
        "priority": priority,
        "icon_path": icon_path,
        "badge": badge,
        "pinned": pinned,
        "container": container,
        "launcher": launcher,
    }


def collect_sidebar_entries(pm: Any = None) -> Dict[str, Any]:
    """采集侧栏插件条目快照

    返回 {"entries": [...], "system": [...], "custom": [...], "pinned": [...],
    "replacements": {...}}：
    entries 为全量（常驻在前、各自组内已排序），system/custom 为分组切片，
    replacements 为声明接管内置入口的条目（按入口 ID 索引，不进上述分组）。
    条目字段：kind / key / title / plugin_name / group / priority /
    icon_path / badge / pinned / container（当前停靠位置）/ launcher（每次新建页面）。
    sidebar 条目另含 card_id，供试改定位到绑定的实际页面。
    """
    from app.plugins.contracts.ui_slots import parse_sidebar_badge
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    if pm is None:
        from app.plugins.managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
    registry = UIPluginRegistry.get_instance()
    sidebar_items = registry.get_sidebar_items()
    cards = registry.get_floating_cards()
    window_infos = registry.get_window_infos()
    pinned = get_pinned_plugins()
    # 兼容映射：已注册独立 sidebar 项的插件 → 跳过其 container="left" 卡片派生
    sidebar_plugin_names = {info.plugin_name for info in sidebar_items}

    system: List[Dict[str, Any]] = []
    custom: List[Dict[str, Any]] = []
    replacements: Dict[str, Dict[str, Any]] = {}

    def _append(entry: Dict[str, Any]) -> None:
        if entry["group"] == "system":
            system.append(entry)
        else:
            custom.append(entry)

    for info in sidebar_items:
        plugin_name = info.plugin_name
        # 接管内置入口的条目只占槽位、不作为独立条目渲染（否则会双份/自引用）
        builtin_id = str((info.metadata or {}).get(REPLACES_BUILTIN_KEY) or "").strip()
        if builtin_id:
            replacements[builtin_id] = _make_entry(
                "sidebar",
                info.item_id,
                (info.label or "").strip() or info.item_id,
                plugin_name,
                "builtin",
                info.priority,
                str(info.icon_path or ""),
                parse_sidebar_badge(info.metadata),
                plugin_name in pinned,
            )
            continue
        card_id = registry.sidebar_card_id(info.item_id)
        bound = cards.get(card_id)
        group = resolve_entry_group(plugin_name, info.group, pm, pinned)
        _append(
            _make_entry(
                "sidebar",
                info.item_id,
                (info.label or "").strip() or info.item_id,
                plugin_name,
                group,
                info.priority,
                str(info.icon_path or ""),
                parse_sidebar_badge(info.metadata),
                plugin_name in pinned,
                registry.card_placement(card_id) if bound else "",
                bool(bound and bound.metadata.get("launcher_command")),
            )
            | {"card_id": card_id if bound else ""}
        )
    for info in window_infos:
        # 合成弹窗（popout_card 生成）不出现在左侧栏，避免与源卡片重复条目
        if info.window_id.startswith("popout:"):
            continue
        plugin_name = info.plugin_name
        # group 注册参数覆盖插件归属（"system" 常驻 / "custom" 自定义 / 空跟随）
        group = resolve_entry_group(plugin_name, getattr(info, "group", "") or "", pm, pinned)
        _append(
            _make_entry(
                "window",
                info.window_id,
                (info.title or "").strip() or info.window_id,
                plugin_name,
                group,
                0,
                str(info.icon_path or ""),
                parse_sidebar_badge(info.metadata),
                plugin_name in pinned,
                registry.window_placement(info.window_id),
            )
        )
    for card_id, info in cards.items():
        # 兼容映射：插件已注册独立 sidebar 项 → 跳过其卡片派生（sidebar 优先）
        if info.plugin_name in sidebar_plugin_names:
            continue
        # 声明 hide_sidebar 的卡片不进侧边栏（如 autoloop 的 config/running
        # 仅经输入按钮/控制器弹出，避免侧边栏冗余条目）
        if info.metadata.get("hide_sidebar"):
            continue
        try:
            plugin_name = info.plugin_name
            # 注册 metadata 可显式声明 sidebar_group 覆盖插件归属：
            # 内置工具卡（快捷键管理/系统清理等）收进「插件扩展」弹窗，不占常驻区
            group = resolve_entry_group(
                plugin_name, str(info.metadata.get("sidebar_group") or ""), pm, pinned
            )
            _append(
                _make_entry(
                    "card",
                    card_id,
                    (info.title or "").strip() or card_id,
                    plugin_name,
                    group,
                    0,
                    "",
                    parse_sidebar_badge(info.metadata),
                    plugin_name in pinned,
                    registry.card_placement(card_id),
                    bool(info.metadata.get("launcher_command")),
                )
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("[sidebar_entries] 跳过异常卡片 %s: %s", card_id, e)
            continue

    system = sort_plugin_entries(system, pinned)
    custom = sort_plugin_entries(custom)
    return {
        "entries": system + custom,
        "system": system,
        "custom": custom,
        "pinned": sorted(pinned),
        "replacements": replacements,
    }


def activate_sidebar_entry(kind: str, key: str, ctx: Optional[Dict[str, Any]] = None) -> bool:
    """按条目类型激活（与 TabPanel 点击语义一致）；返回是否找到并执行

    sidebar → 调 info.on_click(ctx)；window → toggle_window；card → toggle_floating_card。
    ctx 缺省补最小上下文（调用方通常传窗口上下文）。
    """
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry.get_instance()
    context = dict(ctx or {})
    context.setdefault("item_id", key)
    if kind == "sidebar":
        info = next((s for s in registry.get_sidebar_items() if s.item_id == key), None)
        if info is None or info.on_click is None:
            logger.warning("[sidebar_entries] 侧栏项 %s 无回调或已注销", key)
            return False
        context.setdefault("plugin_name", info.plugin_name)
        info.on_click(context)
        return True
    if kind == "window":
        registry.toggle_window(key)
        return True
    if kind == "card":
        registry.toggle_floating_card(key)
        return True
    logger.warning("[sidebar_entries] 未知条目类型 %r（key=%s）", kind, key)
    return False
