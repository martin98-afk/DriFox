"""空会话的页签跟随输入区，正文仍由原欢迎卡片负责。"""

from PyQt5.QtCore import QEvent, QMetaObject, QObject, QPoint, Qt, QVariantAnimation
from PyQt5.QtGui import QPainter
from PyQt5.QtWidgets import QGraphicsOpacityEffect, QSizePolicy, QSpacerItem, QVBoxLayout, QWidget

from ..utils.motion import Animations, retarget


class _OutgoingPage(QWidget):
    """保留切换前的最后一帧，切页时无需同时持有两个网页实例。"""

    def __init__(self, area):
        viewport = area.viewport()
        frame = viewport.grab()
        super().__init__(viewport)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.viewport = viewport
        self._origin = viewport.mapTo(viewport.window(), QPoint())
        self._frame = frame
        self.progress = 0.0
        self.setGeometry(viewport.rect())
        self.show()

    def paintEvent(self, a0):
        p = QPainter(self)
        # 旧内容先退场，再露出正在展开的新内容，避免两页文字重影。
        t = self.progress
        p.setOpacity(max(0.0, 1.0 - t * 1.65))
        offset = self._origin - self.viewport.mapTo(self.window(), QPoint())
        p.drawPixmap(offset.x(), offset.y() - round(Animations.FADE_SLIDE_Y * t), self._frame)
        p.end()


class WelcomeFooter(QWidget):
    """只借用当前卡片的页签。卡片离开消息列表时立即归还，缓存与卸载仍归卡片管理。"""

    _HOME_WIDTH = 702
    _TAB_SPACE = 52  # 预留一行页签，插件加载不改变首页输入框位置
    _HOME_HEADER = 266  # 狐狸、问候语及上下间距（调大则首页输入框下移）

    def __init__(self, window, composer):
        super().__init__(window)
        self._window = window
        self._composer = composer
        self._normal_width = composer.maximumWidth()
        self._card = None
        self._layout_connection: QMetaObject.Connection | None = None
        self._home: bool | None = None  # None 为会话，True 为原生首页，False 为插件页
        self._suspended = False
        self._box = QVBoxLayout(self)
        self._box.setSpacing(0)
        self._gap = QSpacerItem(0, 0, QSizePolicy.Minimum, QSizePolicy.Preferred)
        self._box.addSpacerItem(self._gap)
        self._motion = QVariantAnimation(self)
        self._motion.valueChanged.connect(self._step)
        self._outgoing = None
        self._incoming = None
        self._leaving_tabs = None
        self.hide()
        window.installEventFilter(self)
        composer.installEventFilter(self)

    @property
    def showing_home(self) -> bool:
        return self._card is not None and self._home is True

    def prepare(self, home: bool):
        """首帧先确定输入框位置，不等待欢迎卡片延迟创建或插件装载。"""
        if self._card is None:
            self._home = home
            self._settle()

    def attach(self, card):
        if self._card is card:
            return
        if self._card is not None:
            self.detach(keep_space=True)
        self._card = card
        self._home = card._welcome_home
        self._sync_completion()
        tabs = card._welcome_tab_host
        self._box.insertWidget(0, tabs)
        tabs.setVisible(len(card._welcome_tab_ids) > 1)
        tabs.installEventFilter(self)
        card.installEventFilter(self)
        self._mode = card._welcome_mode
        self._layout_connection = card.welcomeLayoutChanged.connect(self._switch_page)
        self._settle()

    def detach(self, *, animate=False, keep_space=False):
        card = self._card
        if not keep_space:
            if card is None and self._home is None:
                return
            self._home = None
        if card is None:
            self._settle()
            return
        # 先抓取仍在原位置的正文，再把页签归还卡片，防止它在正文底部闪一帧。
        animate = animate and self.isVisible() and Animations.motion_enabled()
        frame = _OutgoingPage(self._window.chat_scroll_area) if animate else None
        self._card = None
        # 卡片可能已先清理全部信号。按连接句柄释放可重复调用，也不影响其它订阅。
        if self._layout_connection is not None:
            QObject.disconnect(self._layout_connection)
            self._layout_connection = None
        self._sync_completion()
        card.removeEventFilter(self)
        tabs = card._welcome_tab_host
        tabs.removeEventFilter(self)
        leaving_tabs = tabs.grab() if animate and tabs.isVisible() else None
        card.layout().addWidget(tabs)
        tabs.setVisible(len(card._welcome_tab_ids) > 1)
        if frame is not None:
            self._transition(frame)
            self._leaving_tabs = leaving_tabs
        else:
            self._settle()

    def set_suspended(self, suspended):
        self._suspended = suspended
        self._settle()

    def _switch_page(self):
        # 插件后台刷新同一页时保留滚动位置，不重复播放过渡。
        if self._card is not None and self._mode != self._card._welcome_mode:
            self._mode = self._card._welcome_mode
            self._home = self._card._welcome_home
            self._sync_completion()
            if self.isVisible() and Animations.motion_enabled():
                self._transition(_OutgoingPage(self._window.chat_scroll_area))
            else:
                self._settle()

    def _sync_completion(self):
        container = getattr(self._window, "_completion_container", None)
        if container is not None:
            card = self._card
            viewer = card._viewer_container if card is not None and self.showing_home else None
            container.anchor_home(self._composer, viewer)

    def _transition(self, outgoing):
        # 连点时从当前帧续接，抓图包含尚未完全退场的上一页。
        self._clear_frame()
        self._outgoing = outgoing
        self._start_width = self._composer.width()
        self._start_height = self.height()
        if self._card is not None:
            # 仅在切页期间对正文做合成，不覆盖插件、输入框和上层卡片已有的特效。
            body = self._card._viewer_container
            if body.graphicsEffect() is None and self._card.graphicsEffect() is None:
                self._incoming = body
                effect = QGraphicsOpacityEffect(body)
                # 保留极低的非零透明度，让网页从第一帧开始合成。
                effect.setOpacity(0.005)
                body.setGraphicsEffect(effect)
                # 正文提前按终态排版，窗口沿输入框上沿逐步露出它，避免网页逐帧重排和白闪。
                layout = self._card.layout()
                layout.setEnabled(False)
                rect = self._card.contentsRect().marginsRemoved(layout.contentsMargins())
                rect.setHeight(max(1, rect.height() + self._start_height - self._target_height()))
                body.setGeometry(rect)
        self._step(0.0)
        duration = Animations.SLOW_MS if self._start_height != self._target_height() else Animations.ENTER_MS
        if not retarget(
            self._motion, 0.0, 1.0, duration=duration, curve=Animations.EASE_IN_OUT, on_finished=self._settle
        ):
            self._settle()

    def paintEvent(self, a0):
        if self._leaving_tabs is not None and self._outgoing is not None:
            p = QPainter(self)
            p.setOpacity(max(0.0, 1.0 - self._outgoing.progress * 3))
            p.drawPixmap(0, 10, self._leaving_tabs)
            p.end()

    def _clear_frame(self):
        self._leaving_tabs = None
        if self._incoming is not None:
            layout = self._incoming.parentWidget().layout()
            layout.setEnabled(True)
            layout.invalidate()
            self._incoming.setGraphicsEffect(None)
            self._incoming = None
        if self._outgoing is not None:
            self._outgoing.hide()
            self._outgoing.deleteLater()
            self._outgoing = None

    def _step(self, progress):
        if self._outgoing is None:
            return
        self._outgoing.progress = progress
        self._outgoing.setGeometry(self._outgoing.viewport.rect())
        if self._leaving_tabs is not None:
            self.update()
        self._outgoing.update()
        if self._incoming is not None:
            self._incoming.graphicsEffect().setOpacity(max(0.005, (progress - 0.38) / 0.62))
        # 布局失效期间 contentsRect 可能暂时为空，页脚实宽与输入区可用宽度始终一致。
        width = min(self.width(), self._width_limit())
        # 同一帧先交付页脚高度，再由窗口一次排定输入框的宽度和位置。
        self._set_height(round(self._start_height + (self._target_height() - self._start_height) * progress))
        self._box.activate()
        self._composer.setMaximumWidth(round(self._start_width + (width - self._start_width) * progress))
        self._window.layout().activate()

    def _settle(self):
        self._motion.stop()
        self._clear_frame()
        self._composer.setMaximumWidth(self._width_limit())
        self._set_height(self._target_height())
        self._box.activate()
        self.setVisible(self._home is not None and not self._suspended)

    def _width_limit(self):
        if self._home and not self._suspended:
            return min(self._normal_width, self._HOME_WIDTH)
        return self._normal_width

    def _row_height(self):
        if self._card is None or self._card._welcome_tab_host.isHidden():
            return 0
        return self._card._welcome_tab_host.height() + 20

    def _target_height(self):
        row = self._row_height()
        if self._home is None:
            return 0
        row = max(self._TAB_SPACE, row)
        if not self._home:
            return row
        available = self._window.height() - self._composer.height() - self._HOME_HEADER - row
        return row + max(0, available // 2)

    def _set_height(self, height):
        # 只申请理想留白，不提高窗口最小高度。长草稿、附件和补全面板优先。
        row = self._row_height()
        pad = 10 if row else 0
        self._box.setContentsMargins(0, pad, 0, pad)
        gap = max(0, height - row)
        if gap != self._gap.sizeHint().height():
            self._gap.changeSize(0, gap, QSizePolicy.Minimum, QSizePolicy.Preferred)
            self._box.invalidate()

    def eventFilter(self, a0, a1):
        obj, event = a0, a1
        if self._home is not None and event is not None:
            if obj is self._card and event.type() in (QEvent.Type.HideToParent, QEvent.Type.DeferredDelete):
                self.detach(keep_space=True)
            elif event.type() == QEvent.Type.Resize:
                if obj is self._window and self._outgoing is not None:
                    # 旧快照和冻结的正文高度都基于切页前的视口。缩窗时立即归还布局，
                    # 避免旧首页的最小高度撑出外层滚动条，把插件正文向上推。
                    self._settle()
                    self._window.layout().activate()
                    return False
                if self._card is not None and obj is self._card._welcome_tab_host:
                    self._card._sync_welcome_tab_host_height()
                if self._outgoing is None:
                    self._set_height(self._target_height())
                    self._box.activate()
        return False
