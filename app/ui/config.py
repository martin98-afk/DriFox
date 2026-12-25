"""DriFox 配置项、验证与主题状态。只依赖 QtCore 和 QtGui，不加载窗口组件。"""

from copy import deepcopy
from enum import Enum
from pathlib import Path

import orjson
from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtGui import QColor

# 旧版 app.config 及云端同步协议中的分组名，不能改写已有用户的数据。
THEME_GROUP = "QFluentWidgets"


class Theme(Enum):
    LIGHT = "Light"
    DARK = "Dark"
    AUTO = "Auto"


class ConfigValidator:
    def validate(self, value):
        return True

    def correct(self, value):
        return value


class OptionsValidator(ConfigValidator):
    def __init__(self, options):
        self.options = list(options)

    def validate(self, value):
        return value in self.options

    def correct(self, value):
        return value if self.validate(value) else self.options[0]


class BoolValidator(OptionsValidator):
    def __init__(self):
        super().__init__([True, False])


class RangeValidator(ConfigValidator):
    def __init__(self, minimum, maximum):
        self.range = (minimum, maximum)

    def validate(self, value):
        return self.range[0] <= value <= self.range[1]

    def correct(self, value):
        return min(self.range[1], max(self.range[0], value))


class ConfigSerializer:
    def serialize(self, value):
        return value

    def deserialize(self, value):
        return value


class EnumSerializer(ConfigSerializer):
    def __init__(self, enum):
        self.enum = enum

    def serialize(self, value):
        return value.value

    def deserialize(self, value):
        return self.enum(value)


class _ColorSerializer(ConfigSerializer):
    def serialize(self, value):
        return QColor(value).name(QColor.HexArgb)

    def deserialize(self, value):
        color = QColor(value)
        if not color.isValid():
            raise ValueError("无效主题色")
        return color


class ConfigItem(QObject):
    valueChanged = pyqtSignal(object)

    def __init__(self, group, name, default, validator=None, serializer=None, restart=False):
        super().__init__()
        self.group = group
        self.name = name
        self.key = f"{group}.{name}" if name else group
        self.validator = validator or ConfigValidator()
        self.serializer = serializer or ConfigSerializer()
        self.restart = restart
        self.defaultValue = deepcopy(default)
        self._value = self.validator.correct(deepcopy(default))

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        corrected = self.validator.correct(value)
        if self._value != corrected:
            self._value = corrected
            self.valueChanged.emit(corrected)

    def serialize(self):
        return self.serializer.serialize(self.value)

    def deserializeFrom(self, value):
        self.value = self.serializer.deserialize(value)


class OptionsConfigItem(ConfigItem):
    @property
    def options(self):
        return self.validator.options


class RangeConfigItem(ConfigItem):
    @property
    def range(self):
        return self.validator.range


class QConfig(QObject):
    appRestartSig = pyqtSignal()
    themeChanged = pyqtSignal(object)
    themeColorChanged = pyqtSignal(object)
    themeMode = OptionsConfigItem(THEME_GROUP, "ThemeMode", Theme.LIGHT, OptionsValidator(Theme), EnumSerializer(Theme))
    themeColor = ConfigItem(THEME_GROUP, "ThemeColor", QColor("#009faa"), serializer=_ColorSerializer())
    fontFamilies = ConfigItem(THEME_GROUP, "FontFamilies", ["Segoe UI", "Microsoft YaHei", "PingFang SC"])

    def __init__(self):
        super().__init__()
        self.file = Path("config/config.json")
        self.theme = self.themeMode.value
        self._cfg = self

    def _items(self):
        for name in dir(type(self)):
            item = getattr(type(self), name)
            if isinstance(item, ConfigItem):
                yield item

    def toDict(self, serialize=True):
        data = {}
        for item in self._items():
            value = item.serialize() if serialize else item.value
            if item.name:
                data.setdefault(item.group, {})[item.name] = value
            else:
                data[item.group] = value
        return data

    def load(self, file=None):
        if file is not None:
            self.file = Path(file)
        if not self.file.is_file():
            return
        try:
            data = orjson.loads(self.file.read_bytes())
        except orjson.JSONDecodeError:
            return
        if not isinstance(data, dict):
            return
        for item in self._items():
            try:
                raw = data[item.group]
                item.deserializeFrom(raw[item.name] if item.name else raw)
            except KeyError, TypeError, ValueError, IndexError:
                continue
        self.theme = self.themeMode.value

    def get(self, item):
        return item.value

    def set(self, item, value, save=True, copy=True):
        if value == item.value:
            return
        item.value = deepcopy(value) if copy else value
        if item is self.themeMode:
            self.theme = item.value
            self.themeChanged.emit(self.theme)
        elif item is self.themeColor:
            self.themeColorChanged.emit(item.value)
        if item.restart:
            self.appRestartSig.emit()
        if save and hasattr(self, "save"):
            self.save()


class _ActiveSettings:
    """插件与控件共享当前 Settings，配置的写入仍走宿主的加密和同步流程。"""

    def __init__(self):
        self._cfg = QConfig()

    def bind(self, settings):
        self._cfg = settings

    def __getattr__(self, name):
        return getattr(self._cfg, name)

    def set(self, item, value, save=True, copy=True):
        self._cfg.set(item, value, save=save, copy=copy)


qconfig = _ActiveSettings()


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
