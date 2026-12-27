"""消息内嵌面板的列表样式。按当前主题和字号生成，插件在 refresh_style 中调用。"""

from PyQt5.QtCore import QSize
from PyQt5.QtGui import QIcon, QPainter

from ..utils.design_tokens import BorderRadius, Colors, font_size_css, qcolor_from_token, scale_font_size
from ..utils.appearance import get_font_family_css, get_icon


class InlinePanelStyle:
    """图标中心与文字起点固定，行高只设下限，允许大字号和多行说明自然撑开。"""

    ICON = 16
    LEADING = 24
    INSET = 8
    GAP = 8
    ROW = 32
    DETAIL_ROW = 50
    TITLE = 13
    DETAIL = 11

    @classmethod
    def layout_row(cls, layout, icon_width=ICON, *, detail=False):
        offset = (cls.LEADING - icon_width) // 2
        pad = 5 if detail else 4
        layout.setContentsMargins(cls.INSET + offset, pad, cls.INSET, pad)
        layout.setSpacing(cls.GAP + offset)
        minimum = cls.DETAIL_ROW if detail else max(cls.ROW, scale_font_size(cls.TITLE) + 17)
        layout.parentWidget().setMinimumHeight(minimum)

    @staticmethod
    def row_css(name):
        return f"""
            QFrame#{name} {{ background: transparent; border: 1px solid transparent; border-radius: {BorderRadius.SM}; }}
            QFrame#{name}:hover {{ background: {Colors.HOVER_BG}; }}
            QFrame#{name}:focus {{ border-color: {Colors.TEXT_ACCENT}; }}
        """

    @classmethod
    def text_css(cls, *, secondary=False):
        color = Colors.REALTIME_TEXT_SECONDARY if secondary else Colors.TEXT_PRIMARY
        # 放大界面时给主文本留出空间，元数据与操作文案按较小的步幅跟随。
        font = font_size_css(cls.TITLE)
        if secondary:
            size = max(9, cls.DETAIL + round((scale_font_size(14) - 14) * 0.6))
            font = f"font-size: {size}px"
        return f"background: transparent; color: {color}; font-weight: normal; {get_font_family_css()} {font};"

    @classmethod
    def action_css(cls, selector):
        return f"""
            {selector} {{ {cls.text_css(secondary=True)} border: 1px solid transparent;
                border-radius: {BorderRadius.SM}; padding: 3px 5px; font-weight: 400; }}
            {selector}:hover {{ color: {Colors.TEXT_PRIMARY}; background: {Colors.HOVER_BG}; }}
            {selector}:focus {{ color: {Colors.TEXT_PRIMARY}; border-color: {Colors.TEXT_ACCENT}; }}
            {selector}:disabled {{ color: {Colors.TEXT_MUTED}; }}
        """

    @classmethod
    def style_more(cls, button, expanded):
        button.setIconSize(QSize(22, 22))
        button.setIcon(cls.icon("折叠" if expanded else "展开", 22))
        button.setStyleSheet(cls.action_css("QPushButton") + "QPushButton { padding: 1px 5px 1px 12px; }")

    @staticmethod
    def icon(name, size=14):
        """复用主题图标轮廓，操作图标和次要文字使用相同明度。"""
        pixmap = get_icon(name).pixmap(size, size)
        if not pixmap.isNull():
            painter = QPainter(pixmap)
            painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
            painter.fillRect(pixmap.rect(), qcolor_from_token(Colors.REALTIME_TEXT_SECONDARY))
            painter.end()
        return QIcon(pixmap)
