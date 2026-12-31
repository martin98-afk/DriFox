"""斜杠候选的插件展示信息。原始技能始终独立可查，分组仅用于浏览。"""

from collections import defaultdict
from functools import lru_cache

from PyQt5.QtGui import QIcon

from ....dependencies import plugin_catalog, plugin_display


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _mapping(value):
    return value if isinstance(value, dict) else {}


@lru_cache(maxsize=128)
def plugin_icon(path: str) -> QIcon:
    return QIcon(path)


def _plugin_info(owner):
    try:
        plugin = plugin_catalog.get_plugin(owner)
        if plugin:
            manifest = plugin.manifest
            icons = plugin.icon_config or {}
            return {
                "plugin_title": plugin_display.plugin_display_name(manifest) or owner,
                "plugin_desc": _text(manifest.get("description")),
                "icon_light": str(icons.get("light") or ""),
                "icon_dark": str(icons.get("dark") or ""),
            }, _mapping(manifest.get("skill_menu"))
    except Exception:
        # 插件卸载或目录服务尚未就绪，仍应允许按名称调用。
        pass
    return {"plugin_title": owner}, {}


def command_catalog(commands, skills, registry):
    """每个插件只取一次元数据。命令账本中的处理函数不进入候选缓存。"""
    plugin_icon.cache_clear()
    plugins = {}

    def lookup(owner):
        if owner not in plugins:
            plugins[owner] = _plugin_info(owner)
        return plugins[owner]

    names = registry.get_ui_command_names()
    specs = registry.get_ui_commands() if hasattr(registry, "get_ui_commands") else {}
    for command in commands:
        if command["type"] == "command" and command["name"] in names:
            command["subtype"] = "ui_plugin"
            spec = specs.get(command["name"])
            if spec and spec[2]:
                command.update(lookup(spec[2])[0])

    items = list(commands)
    for skill in skills:
        name = skill["name"]
        item = {"type": "skill", "name": name, "description": skill.get("description") or ""}
        owner = skill.get("plugin_name")
        options = {}
        if owner:
            info, menu = lookup(owner)
            item.update(info)
            item["plugin_name"] = owner
            options = _mapping(_mapping(menu.get("items")).get(name))
            if menu.get("group") is not False:
                item["group_owner"] = owner
            if category := _text(options.get("category")):
                item["category"] = category
        if title := _text(skill.get("display_name")) or _text(options.get("display_name")):
            item["title"] = title
        if brief := _text(skill.get("short_description")):
            item["short_description"] = brief
        if qualified := _text(skill.get("qualified_name")):
            item["qualified_name"] = qualified
        items.append(item)
    return items


def browse_skills(skills, expanded):
    """只接收未置顶技能。剩余一项时直接选用，不留空组或单项组。"""
    groups = defaultdict(list)
    rows = []
    for item in skills:
        if owner := item.get("group_owner"):
            groups[owner].append(item)
        else:
            rows.append(item)
    for owner, children in groups.items():
        first = children[0]
        if len(children) == 1:
            rows.append(first)
            continue
        rows.append(
            {
                "type": "skill_group",
                "name": owner,
                "title": first.get("plugin_title") or owner,
                "description": first.get("plugin_desc") or "、".join(c.get("title") or c["name"] for c in children),
                "icon_light": first.get("icon_light", ""),
                "icon_dark": first.get("icon_dark", ""),
                "count": str(len(children)),
                "arrow": "⌄" if owner == expanded else "›",
            }
        )
    rows.sort(key=lambda row: (row.get("category", ""), row["name"]))
    result = []
    for row in rows:
        result.append(row)
        if row["type"] == "skill_group" and row["name"] == expanded:
            result.extend(dict(child, parent_group=expanded) for child in groups[expanded])
    return result


def skill_search_terms(item):
    keys = ("title", "short_description", "plugin_name", "plugin_title", "qualified_name", "category")
    return " ".join(item[key] for key in keys if item.get(key) and item[key] != item["name"]).lower()
