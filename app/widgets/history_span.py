"""长会话滑块经过未挂载的消息时，直接绘制视口内的文字摘录。"""

from collections import OrderedDict
from itertools import count
from weakref import ref

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QRect, Qt
from PyQt5.QtGui import QColor, QFont, QPainter, QPalette
from PyQt5.QtWidgets import QAbstractScrollArea, QWidget

from app.utils.design_tokens import Colors, _rgba_to_qcolor, chat_font_family, opaque_surface_color, scale_font_size
from app.utils.session_preview import get_reply_preview


def _excerpt_font():
    font = QFont(chat_font_family())
    font.setPixelSize(scale_font_size(14))
    return font


class HistorySpan(QWidget):
    # 保存最近经过的消息，覆盖在边界往返拖动；旧行离开后可重新从 batch 提取。
    _cache_limit = 64
    _ids = count()

    def __init__(self, batches, step, parent):
        super().__init__(parent)
        self.batches = batches
        self.step = step
        self._span_id = next(self._ids)
        self._scroll_bar = None
        self._visible_top = 0
        # 同一聊天区的占位共享上限。容器只留弱引用，最后一段释放即回收摘录。
        previous = getattr(parent, "_history_previews_ref", None)
        self._previews = previous() if previous is not None else None
        if self._previews is None:
            self._previews = OrderedDict()
            if parent is not None:
                parent._history_previews_ref = ref(self._previews)
        self._text_font = _excerpt_font()
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)

    def excerpt(self, index):
        key = (self._span_id, index)
        cached = self._previews.get(key)
        if cached is not None:
            self._previews.move_to_end(key)
            return cached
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
        result = (user, preview)
        if len(self._previews) >= self._cache_limit:
            self._previews.popitem(last=False)
        self._previews[key] = result
        return result

    def _preview(self, index):
        user, text = self.excerpt(index)
        return user, text or ("用户消息" if user else "消息详情")

    def _refresh_clipped_row(self):
        visible = self.visibleRegion().boundingRect()
        if visible.isEmpty():
            self._scroll_bar.valueChanged.disconnect(self._refresh_clipped_row)
            self._scroll_bar = None
            return
        previous, self._visible_top = self._visible_top, visible.top()
        if previous == self._visible_top or abs(previous - self._visible_top) >= self._scroll_bar.pageStep():
            return
        # 小步滚动时 Qt 会平移旧像素。只使旧、新上沿所在行的可见部分失效。
        for row in {previous // self.step, self._visible_top // self.step}:
            damage = QRect(0, row * self.step, self.width(), self.step).intersected(visible)
            if not damage.isEmpty():
                self.update(damage)

    def paintEvent(self, event):
        visible_top = self.visibleRegion().boundingRect().top()
        if self._scroll_bar is None:
            ancestor = self.parentWidget()
            while ancestor is not None and not isinstance(ancestor, QAbstractScrollArea):
                ancestor = ancestor.parentWidget()
            if ancestor is not None:
                # 仅已绘制的占位监听滚动，离屏时解除，数量随视口而非历史轮数增长。
                self._scroll_bar = ancestor.verticalScrollBar()
                self._visible_top = visible_top
                self._scroll_bar.valueChanged.connect(self._refresh_clipped_row)
        painter = QPainter(self)
        painter.setFont(self._text_font)
        painter.setPen(QColor(Colors.TEXT_PRIMARY))
        # 远距离拖动时行号可对应数十万像素，使用损伤区域附近的局部绘图坐标。
        origin = event.rect().top()
        painter.translate(0, origin)
        first = max(0, origin // self.step)
        last = min(len(self.batches), event.rect().bottom() // self.step + 1)
        # 首行可能只露出下半段。与拆开的单条占位保持同一阅读位置。
        for index in range(first, last):
            user, text = self._preview(index)
            row_top = index * self.step
            top = max(row_top, visible_top)
            box = QRect(18, top - origin + 12, max(1, self.width() - 36), max(1, row_top + self.step - top - 24))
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
        self._page_ref = None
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
        page = viewer.page()
        self._page_ref = ref(page)
        page._history_excerpt = self
        self.raise_()

    def prepare_web_content(self, script):
        if self._web_surface is None:
            return script
        # 正文与不透明底色进入同一张网页帧。合成时下面仍可保留摘录，不会透出两层文字。
        style_id = f"dfx-history-backdrop-{self.token}"
        return script + (
            f"\n;if (!document.getElementById('{style_id}')) {{"
            "const style = document.createElement('style');"
            f"style.id = '{style_id}';"
            f"style.textContent = 'html {{ background-color: {self.background.name()} !important; }}';"
            "document.head.appendChild(style);}"
        )

    def reveal_web_content(self, page):
        if self._web_surface is None or sip.isdeleted(self._web_surface):
            self.dismiss()
            return
        if self._web_surface.testAttribute(Qt.WA_AlwaysStackOnTop):
            return
        self._web_surface.setAttribute(Qt.WA_AlwaysStackOnTop, True)
        # 网页先覆盖摘录。恢复合成顺序之后再向该页面请求帧，确认后撤掉下层和临时底色。
        page.runJavaScript(
            "requestAnimationFrame(() => requestAnimationFrame(() => "
            f"console.log('pywebview_history_presented:{self.token}')));"
        )

    def dismiss(self):
        if self._web_surface is not None and not sip.isdeleted(self._web_surface):
            self._web_surface.setAttribute(Qt.WA_AlwaysStackOnTop, True)
        page = self._page_ref() if self._page_ref is not None else None
        if page is not None and not sip.isdeleted(page):
            if page.__dict__.get("_history_excerpt") is self:
                page.__dict__.pop("_history_excerpt")
            if self._web_surface is not None:
                page.runJavaScript(f"document.getElementById('dfx-history-backdrop-{self.token}')?.remove();")
        self._page_ref = None
        self._web_surface = None
        self.hide()
        self.deleteLater()
