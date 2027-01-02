"""只投影可验证的桌面偏好与声明式表单。调用方已绑定当前窗口和会话。"""

import re

from ..dependencies import base_settings, model_selection, ui_settings
from . import frontend_actions

_APP = {
    "common": {
        **frontend_actions._FIELDS["common"],
        "ctrl_enter_send": "Ctrl+Enter 发送，回车换行",
        "llm_visual_preference": "可视化倾向",
        "window_always_on_top": "窗口置顶",
    },
    "appearance": {
        **frontend_actions._FIELDS["appearance"],
        "ui_theme_mode": "外观模式",
        "ui_early_entry": "提前进入",
    },
    "tools": frontend_actions._FIELDS["tools"],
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


def _app_fields(cfg):
    read = {"config.read": lambda key: getattr(cfg, key).value}
    for item in frontend_actions._settings(read, _APP):
        key = item["key"]
        if key == "llm_notify_sound":
            from ..utils.notification_sounds import NOTIFICATION_SOUNDS

            item["labels"] = NOTIFICATION_SOUNDS
        if key in _HINTS:
            item["hint"] = _HINTS[key]
        item["effect"] = "重启" if item["restart"] else _EFFECT.get(key, "设置已更新，按对应功能核对")
        yield item


def inspect_settings(*, scope="auto", plugin="", query="", page=1):
    return ui_settings.inspect_assistant_v1(
        scope=scope,
        plugin=plugin,
        query=query,
        page=page,
        app_fields=lambda: _app_fields(base_settings()),
        choices=model_selection.assistant_model_choices_v1,
    )


def _save_app(cfg, key, expected, value):
    def write(name, new):
        from ..utils import design_tokens, theme_mode

        if name == "ui_theme_mode":
            theme_mode.set_mode(new)
        else:
            item = getattr(cfg, name)
            try:
                cfg.set(item, new, save=True)
            except Exception:
                item.value = expected
                raise
            if name == "ui_font_size":
                design_tokens.invalidate_font_cache()
            if name == "ui_motion_always_on":
                design_tokens.Animations.refresh_reduce_motion()
        return getattr(cfg, name).value == new

    ready = {"config.read": lambda name: getattr(cfg, name).value, "config.write": write}
    return frontend_actions._save(ready, key=key, expected=expected, value=value, fields_by_group=_APP)


def _integer(value):
    # 只接受无歧义的十进制整数，不能把 True、浮点数或带单位的文本当作数值。
    if isinstance(value, str) and re.fullmatch(r"-?(?:0|[1-9][0-9]{0,9})", value):
        return int(value)
    return value


def _check(before, expected, value):
    if type(before) is not type(expected):
        raise ValueError(f"expected 类型不匹配，应为 {type(before).__name__}，请按查询返回的 value 类型传入")
    if before != expected:
        raise ValueError("设置已变化，请重新查询并核对，不要覆盖用户的新选择")
    if type(value) not in (bool, str, int):
        raise ValueError("请按设置类型传入新值")


def configure(*, key, value, expected, plugin="", profile="", label="", description=""):
    if plugin or profile or key in ("plugin_models", "add_model_profile"):
        from ..widgets.cards.settings.plugin_config_form import refresh_config_field

        return ui_settings.configure_assistant_v1(
            plugin=plugin,
            key=key,
            expected=expected,
            value=value,
            profile=profile,
            label=label,
            description=description,
            choices=model_selection.assistant_model_choices_v1,
            observe=refresh_config_field,
        )
    cfg = base_settings()
    if cfg.ai_capability_management.value is not True:
        raise PermissionError("未开启 AI 接管，请在能力管理 → 总览中授权")
    if (
        getattr(cfg, "_suppress_save_reason", "")
        or getattr(cfg, "_closing", False)
        or getattr(cfg, "_closing_down", False)
    ):
        raise RuntimeError("设置正在同步或软件即将退出，请稍后复查")
    if not isinstance(plugin, str) or not isinstance(key, str) or not key or len(key) > 160:
        raise ValueError("请指定准确的设置项")
    if label or description:
        raise ValueError("名称和用途只用于新增档案")
    row = next((r for r in _app_fields(cfg) if r["key"] == key), None)
    if row is None:
        raise ValueError("未开放该软件设置，请通过系统设置调整")
    if type(row["value"]) is int:
        expected, value = _integer(expected), _integer(value)
    _check(row["value"], expected, value)
    actual = expected if type(value) is type(expected) and value == expected else _save_app(cfg, key, expected, value)
    effect = row["effect"]
    if type(actual) is not type(value) or actual != value:
        raise RuntimeError("回读与请求值不一致，请重新查询实际设置")
    return dict(scope="app", key=key, before=expected, value=actual, changed=actual != expected, effect=effect)
