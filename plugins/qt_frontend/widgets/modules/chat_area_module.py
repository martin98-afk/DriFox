# -*- coding: utf-8 -*-
"""chat_area 模块 — 对话滚动区装配（源 main_widget.setup_ui L3076-3105）

属性契约（host.setattr）：
- chat_scroll_area  SingleDirectionScrollArea
- chat_container    QWidget（承载消息的容器）
- chat_layout       QVBoxLayout（chat_container 内部布局）
- _on_chat_scrolled 滚动条回调（connect scroll_bar.valueChanged）

PR3 扩展（多区域主题插件基础设施）：
- _decoration_layer  DecorationLayer（host 子 widget，撑满整屏，按 anchor 摆放装饰件）
- _apply_decorations  应用 decorations 主题配置（apply_config）

注意：scene_layer（撑满整个 TabManagerWindow._chat_frame 的场景背景）
**不**在这里创建——它在 TabManagerWindow._setup_ui 里创建在 _chat_frame
上（详见 plugins/qt_frontend/widgets/tab_manager_window.py）。原因：scene 背景需要覆盖整
个右侧圆角矩形（含 tab bar / LEFT/RIGHT/BOTTOM 停靠区 / UI 插件槽位等），
而 host（OpenAIChatToolWindow）只是 _chat_frame 内部嵌入的对话子窗口，
挂在自己身上无法覆盖 _chat_frame 内其它元素。
"""

import os
from collections.abc import Callable

from PyQt5.QtCore import QEvent, QRectF, Qt, QTimer, QVariantAnimation
from PyQt5.QtGui import QPainter
from PyQt5.QtWidgets import QApplication, QScrollBar, QStyle, QStyleOptionSlider, QVBoxLayout

from ...contracts.ui_module import UIModule
from ...utils.scroll_tuning import install_fast_wheel


def _resolve_chat_image(image: str) -> str:
    """解析图片路径（chat_area_module 局部 helper，复用 theme_manager.get_theme_resource）

    - 'qrc:/...' / ':/icons/...' / 绝对路径 → 原样返回
    - 相对路径 → 主题目录下查找，存在则返回绝对路径，否则原样返回（QPixmap.load 失败兜底）
    """
    from ...utils.theme_manager import theme_manager

    if not image or image.startswith(":") or os.path.isabs(image):
        return image
    theme_id = theme_manager.get_current_theme_id()
    resource_path = theme_manager.get_theme_resource(theme_id, image)
    if resource_path is not None:
        return str(resource_path)
    return image



def _chat_theme_has_scene_backdrop() -> bool:
    """当前主题是否在聊天区下方垫了逐像素变化的背景层（决定能否实底化）

    判据（theme_manager.get_theme_backgrounds）：window / scene / chat_area
    任一区域配了 image、animation 或 video，或 overlay 动态光影启用 →
    backdrop 逐像素变化，预合成实色会盖掉背景观感，必须保持透明。
    window 是整窗最底层壁纸（主题库 57 套里 48 套把壁纸/动画放这里，旧
    `background.chat_list` 也归一到 window），漏判会让聊天区被刷成不透明
    实色块、壁纸在消息列表处断开；scene 只配 animation（无 image）同理。
    纯色主题（含 chat_area 纯色底）返回 False。
    """
    from ...utils.theme_manager import theme_manager

    bgs = theme_manager.get_theme_backgrounds(theme_manager.get_current_theme_id())
    for region in ("window", "scene", "chat_area"):
        cfg = bgs.get(region) or {}
        if not cfg or not cfg.get("enabled", True):
            continue
        if cfg.get("image") or cfg.get("video"):
            return True
        anim = cfg.get("animation") or {}
        if anim and anim.get("enabled", True):
            return True
    overlay = bgs.get("overlay") or {}
    if overlay and overlay.get("enabled", True):
        return True
    return False


def apply_chat_surface_opaque(host) -> None:
    """纯色主题下给聊天滚动内容层刷等价实底（启用 Qt 滚动 blit）。幂等。

    [PERF #I2] chat_container 原 QSS transparent：滚动 blit 要求内容 widget
    自身不透明，透明时 Qt 无法判定搬移残留可直接复用，每滚一步整视口重绘
    （离屏实测 8 格滚动 220 paint，实底 91，2.4x）。实底色按 source-over
    预合成（chatFrame CARD_BG a150 ⊕ 下层纯色），视觉与透明时逐像素等价
    （结合律：气泡半透明底叠加结果不变，message_card._base_bg 的 rgba 无需
    参与合成）。

    原生滚动条独立持有主题样式，纯色和壁纸主题均需刷新。
    壁纸/动态层主题跳过并还原透明（autofill 关闭即不画底，palette 残留色
    无副作用）。主题切换经 host.refresh_theme 重入本函数完成刷/还原翻转。
    注意：必须已在 QScrollArea.setWidget 之后调用（reparent 会重置属性）。
    """
    container = getattr(host, "chat_container", None)
    if container is None:
        return
    try:
        from ...utils.theme_style import apply_theme_qss

        area = getattr(host, "chat_scroll_area", None)
        if area is not None:
            apply_theme_qss(area.verticalScrollBar())
        if _chat_theme_has_scene_backdrop():
            container.setAutoFillBackground(False)
            return
        from ...utils.design_tokens import Colors, make_scroll_content_opaque
        from ...utils.theme_manager import theme_manager

        bgs = theme_manager.get_theme_backgrounds(theme_manager.get_current_theme_id())
        chat_area = bgs.get("chat_area") or {}
        base = (
            chat_area.get("color")
            if chat_area and chat_area.get("enabled", True)
            else None
        ) or Colors.CONTENT_BG
        # alpha=150 = chatFrame 面板自身 alpha（_ThemedPanel 默认 bg_alpha=150）
        make_scroll_content_opaque(
            container,
            fg=Colors.CARD_BG.format(alpha=255),
            alpha=150,
            backdrop=base,
        )
    except RuntimeError:
        pass  # 宿主析构期（窗口关闭 / 插件热重载）


def overlay_session_bar(host) -> None:
    """把会话标题条挂到对话页顶部（滚动区上方一行），自定义标题栏由插件负责布局。"""
    from .title_bar_module import SessionBar

    session_bar = getattr(host, "_session_bar", None)
    if isinstance(session_bar, SessionBar):
        session_bar.mount_on(host.chat_scroll_area, host.chat_layout)


class _ChatScrollBar(QScrollBar):
    """单屏时留下透明的滚动条位置，避免首个溢出帧压窄正文和重画图表。"""

    _reading_height = 0
    _floating = False
    _opacity = 0.0

    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.setInterval(650)
        self._idle.timeout.connect(self._fade_out)
        self._motion = QVariantAnimation(self)
        self._motion.valueChanged.connect(self._set_opacity)

    def set_reading_height(self, height, *, floating):
        if self._floating != floating:
            self._floating = floating
            self._idle.stop()
            self._motion.stop()
            self._set_opacity(0.0)
        if self._reading_height != height:
            self._reading_height = height
            self.setPageStep(height)

    def reveal_thumb(self):
        if self._floating and self.maximum() > self.minimum():
            self._motion.stop()
            if self._opacity != 1.0:
                self._set_opacity(1.0)
            self._idle.start()

    def _set_opacity(self, opacity):
        self._opacity = opacity
        self.update()

    def _fade_out(self):
        from ...utils.design_tokens import Animations
        from ...utils.motion import retarget

        if not retarget(self._motion, self._opacity, 0.0, duration=Animations.EXIT_MS):
            self._set_opacity(0.0)

    def sliderChange(self, change):
        # QScrollArea 每次重算滚动范围时都会写入完整视口高度。翻页只跨过可读区，
        # 否则 PageDown 或点击轨道会直接跳过被标题和输入框挡住的几行文字。
        if change == self.SliderStepsChange and self._reading_height and self.pageStep() != self._reading_height:
            self.setPageStep(self._reading_height)
            return
        super().sliderChange(change)

    def paintEvent(self, a0):
        if self.maximum() <= self.minimum():
            return
        if not self._floating or self.underMouse() or self.isSliderDown():
            super().paintEvent(a0)
            return
        if not self._opacity:
            return
        # 只收窄可见滑块，不改变原生拖动命中区、滚动范围及握点。
        from ...utils.design_tokens import Colors, qcolor_from_token

        option = QStyleOptionSlider()
        self.initStyleOption(option)
        style = self.style()
        if style is None:
            return
        rect = style.subControlRect(
            QStyle.ComplexControl.CC_ScrollBar, option, QStyle.SubControl.SC_ScrollBarSlider, self
        )
        thumb = QRectF(rect)
        thumb.setWidth(min(4, rect.width()))
        thumb.moveCenter(QRectF(rect).center())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(self._opacity)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor_from_token(Colors.SCROLLBAR_HANDLE_BG))
        painter.drawRoundedRect(thumb, 2, 2)
        painter.end()


# 让间隔约 100 ms 的相邻两格重叠推进，避免每格之间停顿。
_CHAT_WHEEL_MS = 160


def install_chat_scrolling(area):
    # 必须在连接滚动信号前完成。原生条保留握点拖动、按页滚动与主题适配。
    area.setVerticalScrollBar(_ChatScrollBar(Qt.Vertical, area))
    area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
    install_fast_wheel(area, native_scrollbar=True, smooth_ms=_CHAT_WHEEL_MS, immediate_frame=True)


class ChatMessageLayout(QVBoxLayout):
    """消息增长时先同步滚动区高度，避免在旧容器尺寸里把屏内卡片临时压矮。"""

    def __init__(self, container, area):
        self._area = area
        self._resizing_area = False
        self._members = None
        self._span_ranges = None
        self._scans = 0
        # 消息正文不接管标题拖拽，挂入滚动区之前就标出边界。
        container._exclude_title_drag = True
        super().__init__(container)

    def invalidate(self):
        # remove/insert 等量替换、销毁子控件也会触发失效，不能只比较 count。
        self._members = None
        self._reset_ranges()
        super().invalidate()

    def message_widgets(self):
        """仅复用布局成员，滚动每一拍仍读控件的最新几何。"""
        if self._members is None:
            self._members = tuple(
                widget for i in range(self.count()) if (widget := self.itemAt(i).widget()) is not None
            )
        return self._members

    def _reset_ranges(self):
        self._scans = 0
        if self._span_ranges is not None:
            self._span_ranges.release()
            self._span_ranges = None

    def widgets_near(self, lower, upper, placeholders):
        """只在长列表稳定滚动时监听占位几何，重排前移除，避免大量跨语言回调。"""
        widgets = self.message_widgets()
        if not placeholders or len(placeholders) < 128 or not self.isEnabled():
            return widgets
        container = self.parentWidget()
        if container is None or not container.isVisible():
            return widgets
        if self._span_ranges is not None and not self._span_ranges.valid:
            self._reset_ranges()
        if self._span_ranges is None:
            self._scans += 1
            if self._scans <= 6:
                return widgets
            from ..history_span import HistorySpanRanges

            self._span_ranges = HistorySpanRanges(widgets)
        return self._span_ranges.nearby(lower, upper, placeholders)

    def setGeometry(self, rect):
        self._reset_ranges()
        if not self._resizing_area and rect.height() < self.minimumSize().height():
            container = self.parentWidget()
            if container is not None and self._area.widget() is container and self._area.widgetResizable():
                self._resizing_area = True
                try:
                    # 收缩保位会写入显式 minimumHeight，Qt 随后忽略内容的 minimumSizeHint。
                    # 新正文已填满这段预留时恢复自动测高，否则搜索跳转后页脚会裁掉末行。
                    if 0 < container.minimumHeight() < self.minimumSize().height():
                        container.setMinimumHeight(0)
                    QApplication.sendEvent(self._area, QEvent(QEvent.LayoutRequest))
                    rect = container.contentsRect()
                finally:
                    self._resizing_area = False
        super().setGeometry(rect)


def create_message_search_bar(host):
    from ..message_search import MessageSearchBar

    bar = MessageSearchBar(host)
    query_handler: Callable[[str], None] | None = getattr(host, "_on_message_search_query", None)
    next_handler: Callable[[int], None] | None = getattr(host, "_navigate_message_search", None)
    close_handler: Callable[[], None] | None = getattr(host, "_close_message_search", None)
    if callable(query_handler):
        bar.queryChanged.connect(query_handler)
    if callable(next_handler):
        bar.nextRequested.connect(lambda: next_handler(1))
        bar.previousRequested.connect(lambda: next_handler(-1))
    if callable(close_handler):
        bar.closed.connect(close_handler)
    bar.hide()
    host._message_search_bar = bar
    return bar


class ChatAreaModule(UIModule):
    """对话区模块：top/bottom 卡容器间嵌入 chat scroll 区域"""

    module_id = "chat_area"

    def build(self, host) -> None:
        from PyQt5.QtCore import Qt, QTimer
        from PyQt5.QtGui import QKeySequence
        from PyQt5.QtWidgets import QShortcut, QSizePolicy, QWidget
        from ...qt.controls import SingleDirectionScrollArea

        # CHAT_SCROLL_STYLE 单一数据源在 ui_helpers（2026-09-29 断反向 import）
        from ..ui_helpers import CHAT_SCROLL_STYLE
        from ...utils.theme_manager import theme_manager
        from ..decoration_layer import DecorationLayer

        layout = host.layout()

        # ── 对话滚动区 ──
        host.chat_scroll_area = SingleDirectionScrollArea(host)
        # 宽高下限都锁 1px：minimumSize 有效时布局直接采用它，
        # 不再回落 minimumSizeHint——对话区被拖到任意窄时内容跟随视口收缩，
        # 而不是表面卡在 320 把整块右边挤出可视区。
        host.chat_scroll_area.setMinimumSize(1, 1)
        host.chat_scroll_area.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        host.chat_scroll_area.setStyleSheet(CHAT_SCROLL_STYLE)
        host.chat_scroll_area.setWidgetResizable(True)
        # 右保留 6 = 滚动条等宽（原 10 使文字区右缘比左缘宽 8px，
        # 用户反馈「右侧多一点」后收敛）
        # 顶部不裁视口。独立模块默认留 8px，主窗装配后由 ChatViewport 计算首尾留白。
        host.chat_scroll_area.setViewportMargins(2, 0, 6, 2)
        host.chat_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        host.chat_container = QWidget()
        # 高度仍按内容滚动；宽度由视口决定，不能被离屏助手卡的旧固定宽撑住。
        host.chat_container.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        host.chat_container.setMinimumWidth(1)
        host.chat_container.setStyleSheet("background: transparent;")
        host.chat_container.setAcceptDrops(True)
        try:
            host.chat_container.installEventFilter(host)
        except Exception:
            pass
        host.chat_layout = ChatMessageLayout(host.chat_container, host.chat_scroll_area)
        # 底 2：贴底滚动时与输入区顶部留白（容器 top 3 + 主 margin 1）合计 ≈8，
        # 原 6 使 footer 行上贴卡 10 / 下离输入框 23 明显失衡
        host.chat_layout.setContentsMargins(6, 8, 6, 2)
        host.chat_layout.setSpacing(6)  # 消息间距（2026-09-23 收敛：8→6，配合卡片内边距收紧）
        host.chat_layout.setAlignment(Qt.AlignBottom)
        host.chat_scroll_area.setWidget(host.chat_container)
        # 聊天区同样关掉平滑动画：流式期每帧逐帧滚动会把整视口重绘叠加到
        # 渲染负载上；接管器保留连续滚轮加速，一次 setValue 到位。
        install_chat_scrolling(host.chat_scroll_area)
        # [PERF #I2] 纯色主题刷等价实底启用滚动 blit（壁纸主题保持透明，见函数 docstring）
        apply_chat_surface_opaque(host)

        # 连接滚动事件（虚拟滚动回收）
        try:
            scroll_bar = host.chat_scroll_area.verticalScrollBar()
            scroll_bar.valueChanged.connect(host._on_chat_scrolled)
        except Exception:
            pass

        # ── 装配三段式：top 卡容器 → chat 滚动区 → bottom 卡容器 ──
        # _top_card_container / _bottom_card_container 已在 setup_ui 头部创建
        if getattr(host, "_top_card_container", None) is not None:
            layout.addWidget(host._top_card_container)
        # 每个聊天页只挂快捷键。首次搜索再创建独立的 Tool 窗口和输入控件。
        host._message_search_bar = None
        layout.addWidget(host.chat_scroll_area, 1)
        if getattr(host, "_bottom_card_container", None) is not None:
            layout.addWidget(host._bottom_card_container)

        overlay_session_bar(host)

        toggle_handler = getattr(host, "_toggle_message_search", None)
        if callable(toggle_handler):
            host._message_search_shortcut = QShortcut(QKeySequence.StandardKey.Find, host)
            host._message_search_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            host._message_search_shortcut.activated.connect(toggle_handler)

        # ── PR3：装饰件叠加层（decorations） ──
        # 注意：scene_layer 由 TabManagerWindow 在自己的 _chat_frame 上创建
        # （撑满整个右侧圆角矩形），不在这里创建。
        # DecorationLayer 作为 host 子 widget（撑满 host 整屏，按 anchor 定位）
        host._decoration_layer = DecorationLayer(
            host,
            ref_resolver=lambda attr: getattr(host, attr, None),
        )
        # 浮在 host 所有子 widget 之上（蝴蝶结等装饰件在输入框之上）
        host._decoration_layer.raise_()

        # 注册主题刷新钩子：refresh_theme 触发重新应用配置
        host._apply_decorations = _make_apply(host)
        host._decoration_layer.refresh_theme = host._apply_decorations
        theme_manager.register_refresh_target(host._decoration_layer)

        # 轻量插件宿主可以单独使用对话布局，主窗才提供自动贴底行为。
        wire_range = getattr(host, "_wire_scroll_range_changed", None)
        if callable(wire_range):
            wire_range()

        # rangeChanged 的槽按连接顺序执行。先完成贴底/阅读锚点补偿，
        # 再判断浮钮是否需要出现，避免同一拍用新上界和旧位置先显示再隐藏。
        # ── 「回到底部」浮动胶囊 ──
        # 必须在 _decoration_layer.raise_() 之后创建，否则会被装饰层盖住。
        # 滚动守卫变强后用户上滚不会被拽回，靠它补上「新内容到了」的感知与一键归位。
        from ..scroll_to_bottom_button import ScrollToBottomButton

        on_click = getattr(host, "_on_scroll_to_bottom_clicked", None)
        update_button = getattr(host, "_update_scroll_to_bottom_button", None)
        if callable(on_click) and callable(update_button):
            host._scroll_to_bottom_button = ScrollToBottomButton(
                host, anchor=host.chat_scroll_area, on_click=on_click
            )
            host._scroll_to_bottom_button.watch_scrollbar(update_button)

        # 视口尺寸/滚动变化 → 重算装饰件
        # 装饰件现在按滚动区 viewport 定位（不随内容高度跳动），但视口本身的
        # 尺寸变化（窗口缩放、侧栏开合、上下卡片显隐）不会触发 chat_container
        # 的 Resize，必须显式订阅，否则装饰件会停在旧位置。
        try:
            _vp = host.chat_scroll_area.viewport()
            _vp.installEventFilter(host._decoration_layer)
            host._decoration_layer.observe_widget(_vp)
        except Exception:
            pass

        # 初始加载（延迟到首帧后，避免阻塞 setup_ui 关键路径）
        QTimer.singleShot(0, host._apply_decorations)
        # 首刷时机兜底：singleShot(0) 时 QScrollArea 的 viewport 往往还没完成
        # 布局（实测仍是 98x28 默认尺寸），装饰件会按错误尺寸定位，用户侧
        # 表现为「装了插件装饰层没显示/位置歪」。布局落定后再刷一次，
        # 位置与缩放即恢复正常。两次 apply 幂等（_clear 会先隐藏旧件）。
        QTimer.singleShot(120, host._apply_decorations)


def _make_apply(host) -> callable:
    """闭包工厂：构造绑定 host 的 apply 函数（避免 self 闭包抽象）"""
    def apply():
        from ...utils.theme_manager import theme_manager

        bgs = theme_manager.get_theme_backgrounds(theme_manager.get_current_theme_id())
        if hasattr(host, "_decoration_layer") and host._decoration_layer is not None:
            host._decoration_layer.apply_config(bgs["decorations"], _resolve_chat_image)
    return apply
