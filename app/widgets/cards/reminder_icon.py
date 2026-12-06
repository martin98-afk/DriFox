"""长驻绑定提醒复用已着色的 SVG，绘制仍由当前 Fluent 图标后端负责。"""

from qfluentwidgets import FluentIconBase, InfoBarIcon, Theme, themeColor
from qfluentwidgets.common import icon as fluent_icons


class ReminderIcon(FluentIconBase):
    def __init__(self):
        self._key = None
        self._svg = b""

    def path(self, theme=Theme.AUTO):
        return InfoBarIcon.INFORMATION.path(theme)

    def render(self, painter, rect, theme=Theme.AUTO, indexes=None, **attributes):
        if indexes is not None or attributes:
            return InfoBarIcon.INFORMATION.render(painter, rect, theme, indexes, **attributes)
        path = self.path(theme)
        fill = themeColor().name()
        if self._key != (path, fill):
            # 与 InfoIconWidget 一致，仅第一条 path 使用当前强调色。
            self._svg = fluent_icons.writeSvg(path, [0], fill=fill).encode()
            self._key = (path, fill)
        fluent_icons.drawSvgIcon(self._svg, painter, rect)
