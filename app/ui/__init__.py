"""DriFox PyQt5 UI 入口。配置、同步和无界面进程无需加载控件。"""

from importlib import import_module

_EXPORTS = {
    "Action": "app.ui.menus",
    "AppIcon": "app.utils.app_icon",
    "BodyLabel": "app.ui.controls",
    "BoolValidator": "app.ui.config",
    "CaptionLabel": "app.ui.controls",
    "CardSeparator": "app.ui.cards",
    "CardWidget": "app.ui.cards",
    "CheckBox": "app.ui.controls",
    "CheckableMenu": "app.ui.menus",
    "ComboBox": "app.ui.controls",
    "ConfigItem": "app.ui.config",
    "ConfigSerializer": "app.ui.config",
    "ConfigValidator": "app.ui.config",
    "Dialog": "app.ui.dialogs",
    "EditableComboBox": "app.ui.controls",
    "EnumSerializer": "app.ui.config",
    "ExpandGroupSettingCard": "app.ui.cards",
    "ExpandSettingCard": "app.ui.cards",
    "HyperlinkButton": "app.ui.controls",
    "IconWidget": "app.ui.icon",
    "IndeterminateProgressBar": "app.ui.controls",
    "IndeterminateProgressRing": "app.ui.controls",
    "InfoBadge": "app.ui.info_bar",
    "InfoBadgePosition": "app.ui.info_bar",
    "InfoBar": "app.ui.info_bar",
    "InfoBarIcon": "app.ui.info_bar",
    "InfoBarManager": "app.ui.info_bar",
    "InfoBarPosition": "app.ui.info_bar",
    "LineEdit": "app.ui.controls",
    "ListWidget": "app.ui.controls",
    "MaskDialogBase": "app.ui.dialogs",
    "OptionsConfigItem": "app.ui.config",
    "OptionsSettingCard": "app.ui.cards",
    "OptionsValidator": "app.ui.config",
    "PasswordLineEdit": "app.ui.controls",
    "Pivot": "app.ui.controls",
    "PrimaryPushButton": "app.ui.controls",
    "PrimaryToolButton": "app.ui.controls",
    "PushButton": "app.ui.controls",
    "PushSettingCard": "app.ui.cards",
    "QConfig": "app.ui.config",
    "RadioButton": "app.ui.controls",
    "RangeConfigItem": "app.ui.config",
    "RangeValidator": "app.ui.config",
    "ScrollArea": "app.ui.controls",
    "SearchLineEdit": "app.ui.controls",
    "SegmentedWidget": "app.ui.controls",
    "SettingCard": "app.ui.cards",
    "SimpleCardWidget": "app.ui.cards",
    "SingleDirectionScrollArea": "app.ui.controls",
    "Slider": "app.ui.controls",
    "SpinBox": "app.ui.controls",
    "StrongBodyLabel": "app.ui.controls",
    "SwitchButton": "app.ui.controls",
    "SwitchSettingCard": "app.ui.cards",
    "TextEdit": "app.ui.controls",
    "TextLabel": "app.ui.controls",
    "Theme": "app.ui.config",
    "ThemeIcon": "app.ui.icon",
    "ToolButton": "app.ui.controls",
    "TransparentPushButton": "app.ui.controls",
    "TransparentToolButton": "app.ui.controls",
    "getIconColor": "app.ui.icon",
    "install_fast_wheel": "app.utils.scroll_tuning",
    "isDarkTheme": "app.ui.config",
    "qconfig": "app.ui.config",
    "setFont": "app.ui.controls",
    "setFontFamilies": "app.ui.config",
    "setTheme": "app.ui.config",
    "themeColor": "app.ui.config",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name):
    module = _EXPORTS.get(name)
    if not module:
        raise AttributeError(name)
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value
