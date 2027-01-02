"""桌面偏好策略。助手与自定义前端各自绑定本地写入口，不能互借权限。"""

from .preferences import _integer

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


_APP = {
    "common": {
        **_FIELDS["common"],
        "ctrl_enter_send": "Ctrl+Enter 发送，回车换行",
        "llm_visual_preference": "可视化倾向",
        "window_always_on_top": "窗口置顶",
    },
    "appearance": {
        **_FIELDS["appearance"],
        "ui_theme_mode": "外观模式",
        "ui_early_entry": "提前进入",
    },
    "tools": _FIELDS["tools"],
}
_HINTS = {
    "busy_enter_behavior": "回复中发送 interject 插话，queue 排队",
    "ui_font_size": "字体大小，档位字符串，实际像素为 14 加档位",
    "ui_chat_width": "对话区宽度 narrow 720，standard 900，wide 1200，full 铺满",
    "ui_theme_mode": "主题 auto 跟随系统，dark 深色模式，light 浅色模式",
    "ui_message_identity": "头像和名称",
    "ui_sidebar_collapsed": "启动恢复偏好，当前窗口展开情况查 drifox_ui",
    "ui_workbench_visible": "启动恢复偏好，当前窗口显示情况查 drifox_ui",
    "llm_notify_sound": "通知声音 提示音",
    "llm_notify_enabled": "智能体完成通知，桌面提醒",
    "ctrl_enter_send": "发送快捷键，默认 Enter 发送，Shift+Enter 换行",
    "ui_motion_always_on": "关闭后尊重系统减少动态效果偏好",
    "tab_panel_mode": "list 列表，tree 工作区树",
}
_EFFECT = {
    "enable_single_instance": "下次启动",
    "remember_desktop_state": "下次恢复桌面",
    "ui_early_entry": "下次启动",
    "crash_notify_on_startup": "下次启动",
    "ui_sidebar_collapsed": "下次恢复桌面",
    "ui_workbench_visible": "下次恢复桌面",
    "tool_loading": "新对话",
    "ui_compact_tool_area": "新加载的消息",
    "tab_panel_mode": "重新打开会话栏时核对",
}


def _rows(cfg, read, fields_by_group, *, only=None):
    for group, fields in fields_by_group.items():
        for key, title in fields.items():
            if only is not None and key != only:
                continue
            item = getattr(cfg, key, None)
            if item is None:
                continue
            value = read(key)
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


def assistant_rows(cfg, sounds):
    for item in _rows(cfg, lambda key: getattr(cfg, key).value, _APP):
        key = item["key"]
        if key == "llm_notify_sound":
            item["labels"] = dict(sounds)
        if key in _HINTS:
            item["hint"] = _HINTS[key]
        item["effect"] = "重启" if item["restart"] else _EFFECT.get(key, "设置已更新，按对应功能核对")
        yield item


def _validate(field, expected, value):
    if not field or type(value) is not type(field["value"]):
        raise ValueError("设置项或类型无效")
    if type(expected) is not type(value) or expected != field["value"]:
        raise ValueError("设置已被修改，请重新读取")
    if field["options"] and value not in field["options"]:
        raise ValueError("请使用提供的选项")
    if field["range"] and not field["range"][0] <= value <= field["range"][1]:
        raise ValueError("超出设置范围")


def _verify(actual, value):
    if type(actual) is not type(value) or actual != value:
        raise RuntimeError("回读与请求值不一致，请重新查询实际设置")
    return actual


def _available(cfg):
    if (
        getattr(cfg, "_suppress_save_reason", "")
        or getattr(cfg, "_closing", False)
        or getattr(cfg, "_closing_down", False)
    ):
        raise RuntimeError("设置正在同步或软件即将退出，请稍后复查")


def require_management(cfg):
    if cfg.ai_capability_management.value is not True:
        raise PermissionError("未开启 AI 接管，请在能力管理 → 总览中授权")
    _available(cfg)


def configure_app(cfg, key, expected, value, apply):
    if apply is None:
        raise PermissionError("需要当前桌面的设置写入入口")
    row = next((r for r in assistant_rows(cfg, {}) if r["key"] == key), None)
    if row is None:
        raise ValueError("未开放该软件设置，请通过系统设置调整")
    if type(row["value"]) is int:
        expected, value = _integer(expected), _integer(value)
    before = row["value"]
    if type(before) is not type(expected):
        raise ValueError(f"expected 类型不匹配，应为 {type(before).__name__}，请按查询返回的 value 类型传入")
    if before != expected:
        raise ValueError("设置已变化，请重新查询并核对，不要覆盖用户的新选择")
    if type(value) not in (bool, str, int):
        raise ValueError("请按设置类型传入新值")

    changed = type(value) is not type(expected) or value != expected
    if changed:
        _validate(row, expected, value)
        require_management(cfg)
        current = getattr(cfg, key).value
        if type(current) is not type(expected) or current != expected:
            raise ValueError("设置已变化，请重新查询并核对，不要覆盖用户的新选择")
        apply(key, expected, value)
    actual = _verify(getattr(cfg, key).value, value)
    return dict(scope="app", key=key, before=expected, value=actual, changed=changed, effect=row["effect"])


def desktop_fields_v1(cfg, read):
    return list(_rows(cfg, read, _FIELDS))


def save_desktop_v1(cfg, read, write, refresh, /, *, key, expected, value):
    # 能力回调来自同一条连接，绝不回退到助手或全局 Settings 写入。
    if not isinstance(key, str) or not key:
        raise ValueError("设置项或类型无效")
    field = next(_rows(cfg, read, _FIELDS, only=key), None)
    _validate(field, expected, value)
    current = read(key)
    if type(current) is not type(expected) or current != expected:
        raise ValueError("设置已被修改，请重新读取")
    _available(cfg)
    if not write(key, value):
        raise RuntimeError("未保存设置")
    refresh()
    return _verify(read(key), value)
