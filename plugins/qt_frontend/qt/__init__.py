"""DriFox PyQt5 UI 入口。配置、同步和无界面进程无需加载控件。"""

from importlib import import_module

_EXPORTS = {
    "Action": ".menus",
    "AppIcon": "..utils.app_icon",
    "BodyLabel": ".controls",
    "BoolValidator": ".config",
    "CaptionLabel": ".controls",
    "CardSeparator": ".cards",
    "CardWidget": ".cards",
    "CheckBox": ".controls",
    "CheckableMenu": ".menus",
    "ComboBox": ".controls",
    "ConfigItem": ".config",
    "ConfigSerializer": ".config",
    "ConfigValidator": ".config",
    "Dialog": ".dialogs",
    "EditableComboBox": ".controls",
    "EnumSerializer": ".config",
    "ExpandGroupSettingCard": ".cards",
    "ExpandSettingCard": ".cards",
    "HyperlinkButton": ".controls",
    "IconWidget": ".icon",
    "IndeterminateProgressBar": ".controls",
    "IndeterminateProgressRing": ".controls",
    "InfoBadge": ".info_bar",
    "InfoBadgePosition": ".info_bar",
    "InfoBar": ".info_bar",
    "InfoBarIcon": ".info_bar",
    "InfoBarManager": ".info_bar",
    "InfoBarPosition": ".info_bar",
    "LineEdit": ".controls",
    "ListWidget": ".controls",
    "MaskDialogBase": ".dialogs",
    "OptionsConfigItem": ".config",
    "OptionsSettingCard": ".cards",
    "OptionsValidator": ".config",
    "PasswordLineEdit": ".controls",
    "Pivot": ".controls",
    "PrimaryPushButton": ".controls",
    "PrimaryToolButton": ".controls",
    "PushButton": ".controls",
    "PushSettingCard": ".cards",
    "QConfig": ".config",
    "RadioButton": ".controls",
    "RangeConfigItem": ".config",
    "RangeValidator": ".config",
    "ScrollArea": ".controls",
    "SearchLineEdit": ".controls",
    "SegmentedWidget": ".controls",
    "SettingCard": ".cards",
    "SimpleCardWidget": ".cards",
    "SingleDirectionScrollArea": ".controls",
    "Slider": ".controls",
    "SpinBox": ".controls",
    "StrongBodyLabel": ".controls",
    "SwitchButton": ".controls",
    "SwitchSettingCard": ".cards",
    "TextEdit": ".controls",
    "TextLabel": ".controls",
    "Theme": ".config",
    "ThemeIcon": ".icon",
    "ToolButton": ".controls",
    "TransparentPushButton": ".controls",
    "TransparentToolButton": ".controls",
    "getIconColor": ".icon",
    "install_fast_wheel": "..utils.scroll_tuning",
    "isDarkTheme": ".config",
    "qconfig": ".config",
    "setFont": ".controls",
    "setFontFamilies": ".config",
    "setTheme": ".config",
    "themeColor": ".config",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name):
    module = _EXPORTS.get(name)
    if not module:
        raise AttributeError(name)
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
