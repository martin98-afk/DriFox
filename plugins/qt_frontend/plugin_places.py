# -*- coding: utf-8 -*-
"""插件界面位置清单 —— 按插件聚合全部 UI 扩展点、布局挂载与命令。

与 ``sidebar_entries``（侧栏 / 入口快照）分工不同：本模块以「插件」为键，
覆盖**全部**界面位置，包含没有独立侧栏/卡片入口、只经 desktop-studio
布局服务挂载浮层的插件（例如在聊天区放浮动按钮的插件）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .ui_plugin_registry import UI_SLOT_DECLS

# 停靠位置 → 显示名（与插件扩展页的方位文案保持一致）
CONTAINER_LABELS = {
    "left": "左侧栏",
    "right": "右侧工作台",
    "bottom": "下方",
    "top": "上方",
    "full": "聊天区",
    "completion": "输入框上方",
    "window": "独立窗口",
}

# UI 扩展点槽位 → 界面位置显示名
SLOT_LABELS = {
    "content_renderer": "消息渲染",
    "fence_renderer": "消息渲染",
    "tag_renderer": "消息渲染",
    "message_factory": "消息渲染",
    "input_button": "输入框按钮",
    "welcome_tab": "欢迎页",
    "welcome_action": "欢迎页",
    "workbench_tab": "右侧工作台",
    "workbench_card": "右侧工作台",
    "floating_card": "浮动卡片",
    "workspace_page": "工作区页面",
    "titlebar_tab": "标题栏",
    "titlebar_list": "标题栏",
    "titlebar_widget": "标题栏",
    "sidebar_item": "左侧栏",
    "context_menu": "右键菜单",
    "settings_card": "设置面板",
    "settings_tab": "设置面板",
    "mention_provider": "提及建议",
    "footer_stat": "消息页脚",
    "footer_action": "消息页脚",
    "plugin_window": "独立窗口",
    "identity_name_provider": "消息身份",
    "identity_avatar_provider": "消息身份",
    "ui_module": "界面模块",
    "card_inline_panel": "消息卡片",
}

# 通用区域（slot "region"）的 region_id → 显示名
REGION_LABELS = {
    "sidebar": "左侧栏",
    "toolbar:input": "输入框按钮",
    "toolbar:composer_tray": "输入框上沿",
    "drawer:composer": "输入框抽屉",
    "menu:message_card": "消息卡片右键菜单",
    "menu:tab": "标签页右键菜单",
    "menu:input_area": "输入框右键菜单",
    "workbench:tab": "工作台页签",
    "settings:plugins": "设置面板",
    "settings:llm": "设置面板",
    "settings:common": "设置面板",
    "settings:appearance": "设置面板",
    "settings:update": "设置面板",
}

# 不是界面位置的槽位（服务、同步、文件打开接管等）不进入位置清单
_IGNORED_SLOTS = frozenset({"service", "sync_directory", "sync_file", "file_opener"})

# 真正构成「可打开界面入口」的位置类型。插件扩展只列带这些位置（或声明布局服务）
# 的插件；设置面板、欢迎页内容、输入框按钮、纯命令等附属贡献不算独立 UI 插件。
UI_ENTRY_KINDS = frozenset(
    {
        "sidebar",
        "card",
        "window",
        "layout",
        "workbench_tab",
        "workspace_page",
        "titlebar_tab",
        "titlebar_list",
        "titlebar_widget",
    }
)

# 声明即表示会直接改造界面（如聊天区浮层、桌面覆盖）的布局服务能力
LAYOUT_CAPABILITY = "service.desktop-studio:layout"

_LAYOUT_PLACES = {
    ("chat", "float"): "聊天区浮层",
    ("chat", "cover"): "聊天区覆盖",
    ("chat", "inside"): "聊天区",
    ("desktop", "cover"): "桌面覆盖",
    ("desktop", "float"): "桌面浮层",
    ("desktop", "inside"): "桌面",
}


def _text(value: Any) -> str:
    if isinstance(value, dict):
        for lang in ("zh", "en"):
            item = value.get(lang)
            if isinstance(item, str) and item.strip():
                return item.strip()
        return ""
    return value.strip() if isinstance(value, str) else ""


def _get(entry: Any, name: str, default: Any = "") -> Any:
    if isinstance(entry, dict):
        return entry.get(name, default)
    return getattr(entry, name, default)


def _entry_title(entry: Any, fallback: str = "") -> str:
    """条目显示名：label/title/tooltip/name 依次兜底，region 条目查看 payload。"""
    for attr in ("label", "title", "tooltip", "name"):
        text = _text(_get(entry, attr, ""))
        if text:
            return text
    payload = _get(entry, "payload", None)
    if payload is not None and payload is not entry:
        for attr in ("label", "title", "tooltip"):
            text = _text(_get(payload, attr, ""))
            if text:
                return text
    return fallback


def _card_container(registry: Any, card_id: str, entry: Any) -> str:
    container = ""
    try:
        container = str(registry.card_placement(card_id) or "")
    except Exception:  # noqa: BLE001
        container = ""
    return container or str(_get(entry, "container", "") or "")


def _region_id(key: Any, entry: Any) -> str:
    rid = str(_get(entry, "region_id", "") or "")
    if not rid and isinstance(key, str) and ":" in key:
        rid = key.rsplit(":", 1)[0]
    return rid


def _place_for_slot(slot_id: str, registry: Any, key: Any, entry: Any) -> Optional[Dict[str, Any]]:
    """把某槽位的一条注册项转成位置记录（kind/key/label/title/container）。"""
    if slot_id == "sidebar_item":
        item_id = str(_get(entry, "item_id", "") or key)
        try:
            card_id = registry.sidebar_card_id(item_id)
        except Exception:  # noqa: BLE001
            card_id = ""
        container = _card_container(registry, card_id, {}) if card_id else ""
        return {
            "kind": "sidebar",
            "key": item_id,
            "label": CONTAINER_LABELS.get(container, "左侧栏"),
            "title": _entry_title(entry, item_id),
            "container": container,
        }
    if slot_id in ("floating_card", "workbench_card"):
        card_id = str(_get(entry, "card_id", "") or key)
        container = _card_container(registry, card_id, entry)
        return {
            "kind": "card",
            "key": card_id,
            "label": CONTAINER_LABELS.get(container, "浮动卡片"),
            "title": _entry_title(entry, card_id),
            "container": container,
        }
    if slot_id == "plugin_window":
        window_id = str(_get(entry, "window_id", "") or key)
        container = ""
        try:
            container = str(registry.window_placement(window_id) or "")
        except Exception:  # noqa: BLE001
            container = ""
        return {
            "kind": "window",
            "key": window_id,
            "label": CONTAINER_LABELS.get(container, "独立窗口"),
            "title": _entry_title(entry, window_id),
            "container": container,
        }
    if slot_id == "region":
        rid = _region_id(key, entry)
        label = REGION_LABELS.get(rid) or SLOT_LABELS.get(rid, "区域挂载")
        return {
            "kind": "region",
            "key": str(key),
            "label": label,
            "title": _entry_title(entry, str(key)),
        }
    label = SLOT_LABELS.get(slot_id)
    if not label:
        return None
    return {
        "kind": slot_id,
        "key": str(key),
        "label": label,
        "title": _entry_title(entry, str(key)),
    }


def _append(places: Dict[str, List[Dict[str, Any]]], plugin_name: str, place: Dict[str, Any]) -> None:
    name = str(plugin_name or "").strip()
    if not name:
        return
    items = places.setdefault(name, [])
    # 同一位置可能同时来自专用槽位与通用 region 存储（如菜单项），按标签+标题去重。
    identity = (place.get("label", ""), place.get("title", ""))
    if any((item.get("label", ""), item.get("title", "")) == identity for item in items):
        return
    items.append(place)


def layout_place(target: str, place: str, title: str = "") -> Dict[str, Any]:
    """布局步骤（target/place）→ 位置记录；未知组合回退为「界面布局」。"""
    target = str(target or "").strip().lower() or "desktop"
    mode = str(place or "").strip().lower() or "inside"
    label = _LAYOUT_PLACES.get((target, mode)) or f"界面布局 · {target}/{mode}"
    return {
        "kind": "layout",
        "key": f"{target}:{mode}",
        "label": label,
        "title": str(title or ""),
        "target": target,
        "place": mode,
    }


def collect_plugin_places(registry: Any) -> Dict[str, List[Dict[str, Any]]]:
    """按插件聚合当前全部界面位置；返回 {plugin_name: [place, ...]}。

    来源：UI 扩展点槽位（UI_SLOT_DECLS）、布局服务挂载（_layout_mounts）、
    以及插件显式登记的 UI 命令。不含服务、同步等非界面槽位。
    """
    if registry is None:
        return {}
    places: Dict[str, List[Dict[str, Any]]] = {}

    for slot_id, decl in UI_SLOT_DECLS.items():
        if slot_id in _IGNORED_SLOTS:
            continue
        try:
            pairs = list(decl.entries(registry))
        except Exception:  # noqa: BLE001
            continue
        owner_of = decl.owner if callable(decl.owner) else (lambda _e: "")
        for key, entry in pairs:
            try:
                owner = str(owner_of(entry) or "").strip()
            except Exception:  # noqa: BLE001
                owner = ""
            if not owner:
                continue
            try:
                place = _place_for_slot(slot_id, registry, key, entry)
            except Exception:  # noqa: BLE001
                place = None
            if place is not None:
                _append(places, owner, place)

    # 消息卡片内嵌面板：未在 UI_SLOT_DECLS 声明，单独遍历其注册表。
    try:
        panels = registry.get_card_inline_panels()
    except Exception:  # noqa: BLE001
        panels = []
    for panel in panels or ():
        owner = str(getattr(panel, "plugin_name", "") or "")
        panel_id = str(getattr(panel, "panel_id", "") or "")
        if owner:
            _append(
                places,
                owner,
                {
                    "kind": "card_inline_panel",
                    "key": panel_id,
                    "label": SLOT_LABELS["card_inline_panel"],
                    "title": _entry_title(panel, panel_id),
                },
            )

    # 布局服务挂载（desktop-studio 的 Studio.mount 归属到调用插件）
    try:
        mounts = registry.get_layout_mounts()
    except Exception:  # noqa: BLE001
        mounts = []
    for mount in mounts or ():
        owner = str(mount.get("plugin_name") or "")
        for raw in mount.get("places") or ():
            if not isinstance(raw, dict):
                continue
            # 挂载说明只能描述位置。可执行命令及其归属仅来自下方命令注册表。
            if raw.get("kind") == "command":
                continue
            if raw.get("label"):
                _append(places, owner, dict(raw))
            else:
                _append(places, owner, layout_place(raw.get("target", ""), raw.get("place", ""), raw.get("title", "")))

    # 插件显式登记的 UI 命令（自动生成的卡片/页签/窗口命令不重复计入位置）
    try:
        commands = registry.get_ui_commands()
    except Exception:  # noqa: BLE001
        commands = {}
    auto = set()
    for attr in ("_card_command_names", "_workbench_tab_command_names", "_window_command_names"):
        try:
            auto.update(str(v) for v in getattr(registry, attr, {}).values())
        except Exception:  # noqa: BLE001
            continue
    # 侧栏项、输入区按钮与标题栏 tab 的联动命令同样属于自动生成，不重复计为位置。
    try:
        for getter, id_attr in (
            ("get_sidebar_items", "item_id"),
            ("get_input_buttons", "button_id"),
            ("get_titlebar_tabs", "tab_id"),
        ):
            for info in getattr(registry, getter)() or ():
                ident = str(getattr(info, id_attr, "") or "")
                owner = str(getattr(info, "plugin_name", "") or "")
                if ident and owner and callable(getattr(registry, "_ui_command_name", None)):
                    auto.add(str(registry._ui_command_name(ident, owner)))
    except Exception:  # noqa: BLE001
        pass
    for name, item in (commands or {}).items():
        if name in auto:
            continue
        if isinstance(item, tuple) and len(item) >= 3:
            description, owner = str(item[0] or ""), str(item[2] or "")
        elif isinstance(item, dict):
            description, owner = str(item.get("description") or ""), str(item.get("owner") or "")
        else:
            continue
        if not owner:
            continue
        _append(
            places,
            owner,
            {
                "kind": "command",
                "key": str(name),
                "label": f"命令 /{name}",
                "title": description or f"/{name}",
            },
        )

    return places


def declares_layout(manifest: Any) -> bool:
    """插件清单是否声明了界面工坊布局服务（直接改界面类插件）。"""
    caps = manifest.get("capabilities") if isinstance(manifest, dict) else None
    return isinstance(caps, list) and LAYOUT_CAPABILITY in caps


def _is_ui_plugin(places: List[Dict[str, Any]], direct_ui: bool) -> bool:
    """是否属于插件扩展收录的界面插件：有界面入口位置，或会直接改界面。"""
    if direct_ui:
        return True
    return any(isinstance(place, dict) and place.get("kind") in UI_ENTRY_KINDS for place in places or ())


def collect_catalog(pm: Any, registry: Any = None) -> Dict[str, Any]:
    """界面插件及其界面位置清单（``plugin.entries.catalog`` 与侧栏计数共用）。

    只收录带可打开界面入口的插件，或声明了界面工坊布局服务的插件；纯工具、
    设置面板/欢迎页/输入框按钮等附属贡献的插件不进入清单。
    """
    from .ui_plugin_registry import UIPluginRegistry

    if registry is None:
        try:
            registry = UIPluginRegistry.get_instance()
        except Exception:  # noqa: BLE001
            registry = None
    infos: list = []
    if pm is not None:
        try:
            infos = list(pm.list_plugins() or ())
        except Exception:  # noqa: BLE001
            infos = []
    if not infos:
        return {"plugins": [], "total": 0}
    found = collect_plugin_places(registry)
    items: List[Dict[str, Any]] = []
    for info in infos:
        name = str(getattr(info, "name", "") or "").strip()
        if not name:
            continue
        places = found.pop(name, [])
        manifest = getattr(info, "manifest", {}) or {}
        direct_ui = declares_layout(manifest)
        if not _is_ui_plugin(places, direct_ui):
            continue
        display = manifest.get("display_name") if isinstance(manifest, dict) else ""
        if isinstance(display, dict):
            display = display.get("zh") or display.get("en")
        title = str(display or name).strip() or name
        try:
            enabled = bool(pm.is_enabled(name)) and not bool(getattr(info, "disabled_by_user", False))
        except Exception:  # noqa: BLE001
            enabled = False
        blocked = bool(getattr(info, "load_blocked", False))
        layout = direct_ui or any(place.get("kind") == "layout" for place in places)
        # 位置只供展示。只有管理器与注册表都认可的布局插件可以提供动作。
        commands = [
            place["key"] for place in places
            if layout and enabled and not blocked and place.get("kind") == "command"
        ]
        components = getattr(info, "components", {}) or {}
        items.append(
            {
                "name": name,
                "title": title,
                "version": str(getattr(info, "version", "") or ""),
                "description": str(getattr(info, "description", "") or ""),
                "system": bool(getattr(info, "is_system", False)),
                "enabled": enabled,
                "blocked": blocked,
                "layout_commands": commands,
                "components": [str(k) for k, v in components.items() if v] if isinstance(components, dict) else [],
                "places": places,
                "direct_ui": direct_ui,
            }
        )
    # 插件清单可用时，注册表里存在、管理器未列出的界面入口也补上位置。
    # 管理器尚未扫描出任何插件时不从注册表臆造全量插件清单。
    if items:
        for name, places in found.items():
            if not _is_ui_plugin(places, False):
                continue
            items.append(
                {
                    "name": name,
                    "title": name,
                    "version": "",
                    "description": "",
                    "system": False,
                    "enabled": True,
                    "blocked": False,
                    "components": [],
                    "places": places,
                    "direct_ui": False,
                    "layout_commands": [],
                }
            )
    items.sort(key=lambda item: (item["system"], not item["enabled"], item["title"].lower(), item["name"]))
    return {"plugins": items, "total": len(items)}


def extra_hub_plugins(covered: Any, pm: Any, registry: Any = None) -> List[Dict[str, Any]]:
    """插件扩展面板补入的界面插件：非系统插件里没有标准入口的那些。

    与 ``plugin-hub`` 页面 ``_payload`` 的补行规则一致（系统插件仍只按固定的
    标准入口出现），侧栏「插件扩展」徽标用同一清单计数。
    """
    names = set(covered or ())
    result: List[Dict[str, Any]] = []
    for item in collect_catalog(pm, registry)["plugins"]:
        if item.get("system") or item.get("name") in names:
            continue
        result.append(item)
    return result
