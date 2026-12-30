"""补全浮层独立于已加载的行控件，命令和文件面板可分别延迟导入。"""

from PyQt5.QtCore import QRectF
from PyQt5.QtGui import QPainter, QPen
from PyQt5.QtWidgets import QWidget

from ....utils.design_tokens import Colors, qcolor_from_token
from ....utils.theme_style import apply_theme_qss


class CompletionPanel(QWidget):
    """命令与文件列表使用相同的浮层。切换底色不触发整棵控件树的样式重算。"""

    def _refresh_surface(self, area):
        Colors.refresh()
        # install_fast_wheel 已为竖向滚动条绑定了主题，单独刷新它即可。
        apply_theme_qss(area.verticalScrollBar())
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(qcolor_from_token(Colors.CARD_BG.format(alpha=255)))
        painter.setPen(QPen(qcolor_from_token("rgba(128,128,128,0.32)"), 1))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 16, 16)
        painter.end()
