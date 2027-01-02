"""斜杠候选的插件展示信息。原始技能始终独立可查，分组仅用于浏览。"""

from collections import defaultdict
from functools import lru_cache

from PyQt5.QtGui import QIcon

from ....dependencies import ui_settings


@lru_cache(maxsize=128)
def plugin_icon(path: str) -> QIcon:
    return QIcon(path)


def command_catalog(commands, registry, *, project_dir=None):
    """Only UI command names and owner IDs leave the local registry."""
    plugin_icon.cache_clear()
    specs = registry.get_ui_commands() if hasattr(registry, "get_ui_commands") else {}
    owners = {}
    for name in registry.get_ui_command_names():
        spec = specs.get(name)
        owners[name] = spec[2] if spec else ""
    return ui_settings.command_catalog_v1(commands, owners, project_dir)["rows"]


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
