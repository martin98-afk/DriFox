"""Qt 的主题渲染入口，与其他前端共用配置数据。"""

from PyQt5.QtGui import QColor

from ..dependencies import config_items

THEME_GROUP = config_items.THEME_GROUP
Theme = config_items.Theme
ConfigValidator = config_items.ConfigValidator
OptionsValidator = config_items.OptionsValidator
BoolValidator = config_items.BoolValidator
RangeValidator = config_items.RangeValidator
ConfigSerializer = config_items.ConfigSerializer
EnumSerializer = config_items.EnumSerializer
ConfigItem = config_items.ConfigItem
OptionsConfigItem = config_items.OptionsConfigItem
RangeConfigItem = config_items.RangeConfigItem
QConfig = config_items.QConfig
qconfig = config_items.qconfig


def on_theme_changed(callback):
    """接收深浅主题切换通知。Qt 在接收控件销毁时自动断开槽。"""
    return qconfig.themeChanged.connect(callback)


def isDarkTheme():
    return qconfig.theme is Theme.DARK


def themeColor():
    return QColor(qconfig.themeColor.value)


def setTheme(theme, save=False):
    qconfig.set(qconfig.themeMode, theme, save=save)


def setFontFamilies(families):
    qconfig.set(qconfig.fontFamilies, list(families), save=False)
