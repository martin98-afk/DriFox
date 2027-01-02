"""Versioned slash-menu display records. No callbacks, skill files or command implementations."""

from ..dependencies import base_resources, base_settings


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _plugin_info(owner):
    try:
        from .settings_ui import skill_display

        return skill_display(owner)
    except Exception:
        # 插件卸载或目录服务尚未就绪，仍应允许按名称调用。
        pass
    return {"plugin_title": owner}, {}


def command_catalog_v1(commands, owners, project_dir=None):
    """每个插件只取一次元数据。命令账本中的处理函数不进入候选缓存。"""
    skills = base_resources.get_local_skills(project_dir=project_dir or None)
    plugins = {}

    def lookup(owner):
        if owner not in plugins:
            plugins[owner] = _plugin_info(owner)
        return plugins[owner]

    items = []
    for command in commands:
        row = {key: command[key] for key in ("name", "type", "description", "shortcut") if key in command}
        if row["type"] == "command" and row["name"] in owners:
            row["subtype"] = "ui_plugin"
            if owner := owners[row["name"]]:
                row.update(lookup(owner)[0])
        items.append(row)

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
    return {"version": 1, "rows": items}


def skill_detail_v1(name, project_dir=None):
    skill = base_resources.get_skill_by_name(name, project_dir=project_dir or None)
    if not skill:
        return None
    enabled = skill["name"] in (base_settings().llm_enabled_skills.value or [])
    return {
        "version": 1,
        "name": skill["name"],
        "description": skill.get("description") or "",
        "option": "--disable" if enabled else "--enable",
    }
