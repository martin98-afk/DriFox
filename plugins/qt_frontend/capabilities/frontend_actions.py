"""跨 Qt / Web 的桌面操作。每个动作仍由调用者已注入的能力授权。"""

from typing import Any, Iterator

from . import presentation

# 只公开能安全穿过 JSON 边界的操作。不要向网页透传服务、任意 Python 方法或令牌。
_METHODS = {
    "window.workbench": "open refresh close_tab update_tab collapse_if_auto",
    "team.session": "describe start leave back restore archive enter_member",
    "session.history": "list archived projects message_window search_content team_sessions temp_sessions",
    "session.history.write": "rename set_pinned move_to_project archive restore",
    "project.read": "current list meta root_dirs",
    "project.write": "create rename open_folder pick_folder edit",
    "conversation.activity": "sessions states",
    "plugin.entries": "entries grouped catalog pinned set_pinned activate popout move",
    "ui.dialog": "confirm prompt pick_file pick_dir save_file",
}
_DIRECT = {
    "window.active": "window.active",
    "window.current": "window.current",
    "window.list": "window.list",
    "window.events": "window.events",
    "window.focus_main": "window.focus_main",
    "model.set": "model.set",
    "plugin.enable": "plugin.enable",
    **{name: name for name in presentation.ACTIONS},
    "ui.clipboard.write": "ui.clipboard.write",
    "ui.url.open": "ui.url.open",
}
_ACTIONS = {f"{cap}.{method}": (cap, method) for cap, methods in _METHODS.items() for method in methods.split()}
_ACTIONS.update({action: (cap, "") for action, cap in _DIRECT.items()})
_CAPS = frozenset(cap for cap, _ in _ACTIONS.values()) | {
    "config.read",
    "config.write",
    "ui.panels",
    "session.approval",
    "plugin.read",
    "plugin.preferences",
}


def supported(names):
    return tuple(sorted(_CAPS.intersection(names)))


# 只投影标量。有密钥、平台副作用、专用保存流程的选项走各自的设置面板。
_FIELDS = {
    "common": {
        "auto_check_update": "自动检查更新",
        "allow_beta_update": "接收测试版更新",
        "crash_notify_on_startup": "启动时提示上次崩溃",
        "enable_single_instance": "单实例运行",
        "remember_desktop_state": "状态记忆",
        "llm_notify_enabled": "消息通知",
        "llm_notify_skip_focused": "窗口聚焦时跳过通知",
        "llm_notify_sound": "通知音效",
        "busy_enter_behavior": "生成中回车操作",
    },
    "appearance": {
        "ui_font_size": "界面字号",
        "ui_compact_tool_area": "紧凑工具区域",
        "ui_chat_width": "聊天宽度",
        "ui_message_identity": "消息身份行",
        "ui_music_volume": "音乐音量",
        "ui_motion_always_on": "始终启用动效",
        "tab_panel_mode": "会话栏模式",
        "ui_sidebar_collapsed": "折叠侧栏",
        "ui_workbench_visible": "显示工作台",
    },
    "tools": {"tool_loading": "工具加载方式"},
}


def _settings(ready, fields_by_group=None) -> "Iterator[dict[str,Any]]":
    from ..dependencies import base_settings

    cfg = base_settings()
    for group, fields in (fields_by_group or _FIELDS).items():
        for key, title in fields.items():
            item = getattr(cfg, key, None)
            if item is None:
                continue
            value = ready["config.read"](key)
            if type(value) not in (str, int, bool, float):
                continue
            yield dict(
                key=key,
                title=title,
                group=group,
                value=value,
                default=item.defaultValue,
                options=[] if type(value) is bool else list(getattr(item.validator, "options", ())),
                range=list(getattr(item.validator, "range", ())),
                restart=item.restart,
            )


def _save(ready, *, key, expected, value, fields_by_group=None):
    field = next((f for f in _settings(ready, fields_by_group) if f["key"] == key), None)
    if not field or type(value) is not type(field["value"]):
        raise ValueError("设置项或类型无效")
    if type(expected) is not type(value) or expected != field["value"]:
        raise ValueError("设置已被修改，请重新读取")
    if field["options"] and value not in field["options"]:
        raise ValueError("请使用提供的选项")
    if field["range"] and not field["range"][0] <= value <= field["range"][1]:
        raise ValueError("超出设置范围")
    if not ready["config.write"](key, value):
        raise RuntimeError("未保存设置")
    from .ui_core import _resolve_tab_window

    manager = _resolve_tab_window()
    if manager is not None:
        for window in tuple(getattr(manager, "_windows", ())):
            refresh = getattr(window, "_on_settings_config_changed", None)
            if refresh:
                refresh()
    return ready["config.read"](key)


def _title(plugin):
    name = plugin.manifest.get("display_name")
    if isinstance(name, dict):
        name = name.get("zh") or name.get("en")
    return str(name or plugin.name)


def _inventory(read):
    api = read()
    return [
        dict(
            name=p.name,
            title=_title(p),
            version=str(p.version),
            enabled=bool(api["is_enabled"](p.name)),
            system=bool(p.is_system),
            description=p.description,
        )
        for p in api["list"]()
    ]


def invoke(link, action, params):
    ready = link._ready
    enabled = link.features
    if action == "describe":
        actions = [name for name, (cap, _) in _ACTIONS.items() if cap in enabled]
        if "ui.post" in actions and not any(channel in enabled for channel in presentation.NOTICES):
            actions.remove("ui.post")
        if "config.read" in enabled:
            actions.append("settings.list")
            if "config.write" in enabled:
                actions.append("settings.set")
        if "plugin.read" in enabled:
            actions.append("plugins.list")
        if "plugin.preferences" in enabled:
            actions.extend(["preferences.list", "preferences.set"])
        if "ui.panels" in enabled:
            actions.append("panels.list")
        return {
            "version": 1,
            "capabilities": list(enabled),
            "actions": sorted([*actions, "options", "teams"] if link._teams else [*actions, "options"]),
        }
    if action == "options":
        return link.state(query="options", **params)
    if action == "teams":
        return link.state(query="teams")
    if action in ("preferences.list", "preferences.set") and "plugin.preferences" in enabled:
        return ready["plugin.preferences"](action.split(".")[1], **params)
    if action == "panels.list" and "ui.panels" in enabled:
        return ready["ui.panels"]("list")
    if action == "plugins.list" and "plugin.read" in enabled:
        return _inventory(ready["plugin.read"])
    if "config.read" in enabled:
        if action == "settings.list":
            return list(_settings(ready))
        if action == "settings.set" and "config.write" in enabled:
            return _save(ready, **params)
    cap, method = _ACTIONS.get(action, ("", ""))
    if cap not in enabled:
        raise PermissionError(f"未开放桌面操作 {action}")
    if cap.startswith("window."):
        from .frontend_windows import invoke as window_action

        return window_action(link, cap, method, params)
    if action in presentation.ACTIONS:
        return presentation.invoke(ready, enabled, link._live, action, params)
    target = ready[cap]
    if not method:
        return target(**params)
    methods: Any = target() if callable(target) else target
    if action == "plugin.entries.activate" and params.keys() - {"kind", "key"}:
        raise ValueError("仅接受 kind 与 key")
    result = methods[method](**params)
    if action == "plugin.entries.entries":
        return [_entry(row) for row in result]
    if action == "plugin.entries.grouped":
        return {key: [_entry(row) for row in rows] for key, rows in result.items()}
    return result


def _entry(row):
    # 入口不一定是一个面板。只给带内容工厂的入口提供可嵌入的 ID。
    kind, key = row["kind"], row["key"]
    if kind == "sidebar" and row.get("card_id"):
        kind, key = "card", row["card_id"]
    return dict(row, id=f"{kind}:{key}") if kind in ("card", "window") else row
