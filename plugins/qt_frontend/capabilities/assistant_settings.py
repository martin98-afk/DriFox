"""绑定当前桌面的保存入口和界面刷新。"""

from ..dependencies import base_settings, config_items, model_selection, ui_settings
from .frontend_actions import _refresh_windows


def inspect_settings(*, scope="auto", plugin="", query="", page=1):
    return ui_settings.inspect_assistant_v1(
        scope=scope,
        plugin=plugin,
        query=query,
        page=page,
        sounds=config_items.NOTIFICATION_SOUNDS,
        choices=model_selection.assistant_model_choices_v1,
    )


def _apply(key, expected, value):
    from ..utils import design_tokens, theme_mode

    if key == "ui_theme_mode":
        theme_mode.set_mode(value)
    else:
        cfg = base_settings()
        item = getattr(cfg, key)
        try:
            cfg.set(item, value, save=True)
        except Exception:
            item.value = expected
            raise
        if key == "ui_font_size":
            design_tokens.invalidate_font_cache()
        if key == "ui_motion_always_on":
            design_tokens.Animations.refresh_reduce_motion()
    _refresh_windows()


def _observe(*args):
    from ..widgets.cards.settings.plugin_config_form import refresh_config_field

    refresh_config_field(*args)


def configure(*, key, value, expected, plugin="", profile="", label="", description=""):
    return ui_settings.configure_assistant_v1(
        plugin=plugin,
        key=key,
        expected=expected,
        value=value,
        profile=profile,
        label=label,
        description=description,
        choices=model_selection.assistant_model_choices_v1,
        observe=_observe,
        apply_app=_apply,
    )
