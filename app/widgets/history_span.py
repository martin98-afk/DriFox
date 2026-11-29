"""长会话滑块经过未挂载的消息时，直接绘制视口内的文字摘录。"""

from PyQt5.QtCore import QRect, Qt
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import QWidget

from app.utils.design_tokens import Colors
from app.utils.session_preview import get_reply_preview


class HistorySpan(QWidget):
    def __init__(self, batches, step, parent):
        super().__init__(parent)
        self.batches = batches
        self.step = step
        self._previews = {}
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)

    def _preview(self, index):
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
            self._previews[index] = (user, preview or ("用户消息" if user else "消息详情"))
        return self._previews[index]

    def paintEvent(self, event):
        painter = QPainter(self)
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
