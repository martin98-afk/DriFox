"""长会话的等高空白占位与网页首帧遮罩。"""

from itertools import count

from PyQt5 import sip
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QPainter, QPalette
from PyQt5.QtWidgets import QWidget

from app.utils.design_tokens import Colors, _rgba_to_qcolor, opaque_surface_color
from app.widgets.web_composition import hold_web_surface, release_web_surface


class HistorySpan(QWidget):
    """沿用消息列表背景，滚轮输入直接交给视口。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)


class HistoryCardCover(QWidget):
    """网页首次排版期间，用卡片底色遮住复用的旧网页。"""

    _tokens = count(1)

    def __init__(self, card):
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
        self._web_surface = None
        self.token = str(next(self._tokens))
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
        painter.fillRect(event.rect(), self.background)

    def attach_viewer(self, viewer):
        # 首次合成就使用遮罩所在正文区的尺寸，避免从 40px 空页再拉伸一次。
        viewer.setFixedHeight(viewer.clamp_surface_height(max(1, self.parentWidget().height())))
        self.hold_surface(viewer.__dict__.get("_surface_widget") or viewer.focusProxy())
        page = viewer.page()
        self._waiting_for_web_frame = False
        page._history_cover = self
        self.raise_()

    def hold_surface(self, surface):
        # Servo 的 GL 子控件可能在遮罩建立后才收到第一帧，普通 raise_ 无法盖住它。
        self._web_surface = surface if hold_web_surface(surface, self) else None

    def prepare_web_content(self, script):
        if self._web_surface is None:
            return script
        # 正文与不透明底色进入同一张网页帧。合成时下面仍可保留遮罩，不会透出两层文字。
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
            self.dismiss(page)
            return
        if self._waiting_for_web_frame:
            return
        self._waiting_for_web_frame = True
        release_web_surface(self._web_surface, self)
        # 网页先覆盖遮罩。恢复合成顺序之后再向该页面请求帧，确认后撤掉下层和临时底色。
        page.runJavaScript(
            "requestAnimationFrame(() => requestAnimationFrame(() => "
            f"console.log('pywebview_history_presented:{self.token}')));"
        )

    def dismiss(self, page=None):
        release_web_surface(self._web_surface, self)
        if page is not None and not sip.isdeleted(page):
            if page.__dict__.get("_history_cover") is self:
                page.__dict__.pop("_history_cover")
            if self._web_surface is not None:
                page.runJavaScript(f"document.getElementById('dfx-history-backdrop-{self.token}')?.remove();")
        self._web_surface = None
        self.hide()
        self.deleteLater()
