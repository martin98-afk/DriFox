"""UI 目录只投影当前启用状态、可展示的位置及已授权的布局命令。"""

from copy import deepcopy
from dataclasses import dataclass

from . import _manager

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

def declares_layout(manifest) -> bool:
    """插件清单是否声明了界面工坊布局服务（直接改界面类插件）。"""
    caps = manifest.get("capabilities") if isinstance(manifest, dict) else None
    return isinstance(caps, list) and LAYOUT_CAPABILITY in caps


def _is_ui_plugin(places, direct_ui: bool) -> bool:
    """是否属于插件扩展收录的界面插件：有界面入口位置，或会直接改界面。"""
    if direct_ui:
        return True
    return any(isinstance(place, dict) and place.get("kind") in UI_ENTRY_KINDS for place in places or ())


def ui_entries(places_by_plugin):
    pm = _manager()
    infos = list(pm.list_plugins() or ())
    found = dict(places_by_plugin)
    if not infos:
        return {"plugins": [], "total": 0}
    items = []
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


def directory_v1(places_by_plugin, *, uncovered_by=None):
    """Only UI owners supply registration facts. A mount cannot inject private payloads into the SDK."""
    fields = ("kind", "key", "label", "title", "target", "place", "container")
    places = {
        owner: [
            {key: row[key] for key in fields if isinstance(row.get(key), str)}
            for row in rows
            if isinstance(row, dict) and isinstance(row.get("kind"), str) and isinstance(row.get("key"), str)
        ]
        for owner, rows in places_by_plugin.items() if isinstance(owner, str)
    }
    result = ui_entries(places)
    if uncovered_by is None:
        return result
    covered = set(uncovered_by)
    items = [item for item in result["plugins"] if not item["system"] and item["name"] not in covered]
    return {"plugins": items, "total": len(items)}


def layout_allowed_v1(owner, command, places):
    """Recheck the registered owner against the current installation at dispatch time."""
    if not owner or not command:
        return False
    return any(
        item["name"] == owner and command in item["layout_commands"]
        for item in directory_v1({owner: places})["plugins"]
    )


def navigation_v1(*, search=False):
    """Only searchable text and threshold destinations. Never send values, defaults or environment names."""
    from .settings_ui import schema_for

    pm = _manager()
    rows = []
    for entry in search_entries():
        row = {"name": entry.name, "manifest": entry.manifest}
        rows.append(row)
        if not search:
            continue
        thresholds = []
        schema = schema_for(entry.name)
        if not schema:
            continue
        visible = schema.form_fields
        row["schema"] = {
            "plugin_name": entry.name,
            "title": schema.title,
            "form_fields": [
                {"key": field.key, "label": field.label, "collapsed_group": field.collapsed_group}
                for field in visible
            ],
        }
        fields = [
            field for field in visible
            if isinstance(field.pipeline, dict) and field.type not in ("password", "link", "action") and not field.env
        ]
        if fields and not entry.load_blocked and pm.is_enabled(entry.name):
            units = {field.pipeline.get("unit_field") for field in fields}
            groups = {field.pipeline.get("group") or entry.name for field in fields}
            for field in fields:
                if field.pipeline.get("role") == "plain" and field.key in units:
                    continue
                group = field.pipeline.get("group") or entry.name
                thresholds.append({"key": field.key, "title": field.label or field.key,
                                   "group": group if len(groups) > 1 else ""})
        row["thresholds"] = thresholds
    return rows


def icon_paths(name):
    info = _manager().get_plugin(name)
    paths = getattr(info, "icon_config", None) or {}
    return {theme: str(paths[theme]) for theme in ("light", "dark") if paths.get(theme)}


def entry_group(name, explicit, pinned):
    if pinned:
        return "system"
    if explicit in ("custom", "system"):
        return explicit
    info = _manager().get_plugin(name)
    return "system" if info and (info.is_system or getattr(info, "overridden_by", "") == "system") else "custom"


def command_options():
    pm = _manager()
    if not pm.is_initialized():
        return []
    rows = [{"value": p.name, "description": (p.description or "").strip()} for p in pm.list_plugins() if p.name]
    return sorted(rows, key=lambda item: item["value"])


@dataclass(frozen=True, slots=True)
class SearchEntry:
    name: str
    load_blocked: bool
    manifest: dict


def search_entries():
    pm = _manager()
    if not pm.is_initialized():
        return []
    rows = []
    for info in pm.list_plugins():
        public = {k: deepcopy(info.manifest[k]) for k in ("name", "display_name", "keywords") if k in info.manifest}
        public["capabilities"] = bool(info.manifest.get("capabilities"))
        rows.append(SearchEntry(info.name, bool(getattr(info, "load_blocked", False)), public))
    return rows


def edit_metadata(name):
    info = _manager().get_plugin(name)
    if info is None:
        raise ValueError("插件已不在安装列表中")
    fields = ("name", "display_name", "version", "description", "author", "components", "capabilities")
    editable = info.plugin_type == "user" and info.overridden_by != "system" and set(info.components) == {"ui"}
    return {
        "version": info.version,
        "description": info.description,
        "manifest": {key: deepcopy(info.manifest[key]) for key in fields if key in info.manifest},
        "editable": editable,
        "location": "" if editable else str(info.path),
    }
