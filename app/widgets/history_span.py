"""长会话滑块经过未挂载的消息时，直接绘制视口内的文字摘录。"""

from itertools import count

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QRect, Qt
from PyQt5.QtGui import QColor, QFont, QPainter, QPalette
from PyQt5.QtWidgets import QWidget

from app.utils.design_tokens import Colors, _rgba_to_qcolor, chat_font_family, opaque_surface_color, scale_font_size
from app.utils.session_preview import get_reply_preview


def _excerpt_font():
    font = QFont(chat_font_family())
    font.setPixelSize(scale_font_size(14))
    return font


class HistorySpan(QWidget):
    def __init__(self, batches, step, parent):
        super().__init__(parent)
        self.batches = batches
        self.step = step
        self._previews = {}
        self._text_font = _excerpt_font()
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)

    def excerpt(self, index):
        if index not in self._previews:
            batch = self.batches[index]
            preview = ""
            user = False
            for message in batch or ():
                role = message.get("role")
                if role not in ("user", "assistant") or message.get("_hook_event"):
                    continue
                user = role == "user"
                content = message.get("content", "")
                if isinstance(content, list):
                    content = next(
                        (
                            b["text"]
                            for b in content
                            if isinstance(b, dict)
                            and b.get("type") == "text"
                            and isinstance(b.get("text"), str)
                            and b["text"]
                        ),
                        "",
                    )
                if isinstance(content, str) and content:
                    excerpt = content[:480] if user else get_reply_preview(content[:1024], 480)
                    if excerpt:
                        preview = excerpt
                        break
            self._previews[index] = (user, preview)
        return self._previews[index]

    def _preview(self, index):
        user, text = self.excerpt(index)
        return user, text or ("用户消息" if user else "消息详情")

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setFont(self._text_font)
        painter.setPen(QColor(Colors.TEXT_PRIMARY))
        first = max(0, event.rect().top() // self.step)
        last = min(len(self.batches), event.rect().bottom() // self.step + 1)
        for index in range(first, last):
            user, text = self._preview(index)
            row_top = index * self.step
            top = max(row_top, self.visibleRegion().boundingRect().top()) if len(self.batches) == 1 else row_top
            box = QRect(18, top + 12, max(1, self.width() - 36), max(1, row_top + self.step - top - 24))
            align = Qt.AlignRight if user else Qt.AlignLeft
            painter.drawText(box, Qt.TextWordWrap | Qt.AlignTop | align, text)


class HistoryExcerpt(QWidget):
    """网页首次排版期间，沿用滑块经过该消息时的纯文本摘录。"""

    _tokens = count(1)

    def __init__(self, text, card):
        parent = card._viewer_container
        super().__init__(parent)
        surface = card.parentWidget()
        backdrop = (
            surface.palette().color(QPalette.Window).name()
            if surface is not None and surface.autoFillBackground()
            else Colors.CONTENT_BG
        )
        tint = card._base_bg
        self.background = opaque_surface_color(tint, _rgba_to_qcolor(tint).alpha(), backdrop)
        self._text_font = _excerpt_font()
        self._web_surface = None
        self.token = str(next(self._tokens))
        self.text = text
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.setGeometry(parent.rect())
        parent.installEventFilter(self)
        self.show()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            self.setGeometry(obj.rect())
        return False

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setFont(self._text_font)
        painter.setPen(QColor(Colors.TEXT_PRIMARY))
        painter.fillRect(event.rect(), self.background)
        visible = self.visibleRegion().boundingRect()
        box = self.rect().adjusted(8, visible.top() + 2, -8, 0)
        painter.drawText(box, Qt.TextWordWrap | Qt.AlignTop | Qt.AlignLeft, self.text)

    def attach_viewer(self, viewer):
        # 首次合成就使用摘录所在正文区的尺寸，避免从 40px 空页再拉伸一次。
        viewer.setFixedHeight(viewer.clamp_surface_height(max(1, self.parentWidget().height())))
        # 透明 WebEngine 的合成子控件默认盖过 Qt 兄弟控件，普通 raise_ 无法盖住池中旧帧。
        surface = viewer.focusProxy()
        self._web_surface = surface if surface is not None and surface.testAttribute(Qt.WA_AlwaysStackOnTop) else None
        if self._web_surface is not None:
            self._web_surface.setAttribute(Qt.WA_AlwaysStackOnTop, False)
        viewer.page()._history_excerpt = self
        self.raise_()

    def dismiss(self):
        if self._web_surface is not None and not sip.isdeleted(self._web_surface):
            self._web_surface.setAttribute(Qt.WA_AlwaysStackOnTop, True)
        self._web_surface = None
        self.hide()
        self.deleteLater()
