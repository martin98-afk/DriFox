# -*- coding: utf-8 -*-
"""title_bar 模块 — 会话栏（项目/标题/右侧按钮组）

源 main_widget.py L2878-L3013（setup_ui 段，搬运时基线）。
属性契约（host.setattr，全量搬运原 self.* 赋值）：
- _project_branch_container  QFrame（项目+分支组合容器）
- _project_avatar           _SquareAvatar（项目缩写方形 icon）
- _project_label            QLabel（隐藏，仅 avatar 展示缩写）
- _branch_widget            插件 BranchChip（slot="branch" 装配；worktree-manager 缺失时为 None）
- title_edit                TitleEditWidget（行内标题编辑）
- balance_display           BalanceDisplay（余额/用量，稍后入底部工具栏）
- coding_plan_ring          CodingPlanRing（编码计划圆环）
- _coding_plan_hidden       bool（圆环初始隐藏标记）
- context_usage_ring        ContextUsageRing（上下文用量圆环）
- _share_btn                TransparentToolButton（会话操作，保留原属性名）
- diff_btn                  TransparentToolButton（差异对比）

极简化：移除 _pb_separator（▸ 三角连接符），avatar 与分支之间靠 8px 留白 + 视觉重量差分组。
容器不再 hover，avatar 与 branch 各自独立 hover（语义不同：切项目 vs 打开工作树页）。

host 方法/属性引用均经 getattr 兜底（模块对宿主弱耦合：主程序路径下解析为真实方法，
行为零变化；测试 stub 缺失时静默跳过）。
"""

from PyQt5.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QGradient, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QRegion
from PyQt5.QtWidgets import QApplication, QDialog, QMenu, QStyle, QStyleOptionSlider, QWidget

from app.plugins.contracts.ui_module import UIModule
from app.utils.app_icon import AppIcon
from app.utils.design_tokens import Colors, font_size_css, opaque_surface_color
from app.utils.scroll_tuning import scroll_wheel_to
from app.utils.theme_manager import theme_manager
from app.utils.utils import get_font_family_css, get_icon, get_unified_font
from app.widgets.web_composition import hold_web_surface, release_web_surface


class _SessionBarSurface(QWidget):
    """承载原有交互控件，由窗口系统将透明表面合成在网页纹理上方。"""

    def wheelEvent(self, event):
        area = self.parentWidget()._scroll_area
        if area is not None and scroll_wheel_to(area, event):
            event.accept()
        else:
            super().wheelEvent(event)


class _SessionBarBackdrop(QWidget):
    """独立的无输入背景窗，让下缘渐变和滚动条上的鼠标操作穿透到消息区。"""

    TAIL_HEIGHT = 12
    top_radius = 0

    def refresh_theme(self) -> None:
        Colors.refresh()
        tint = opaque_surface_color(Colors.TEXT_ACCENT, 26, Colors.CONTENT_BG)
        peak = 237 if theme_manager.is_light_theme() else 230
        self._fade = QLinearGradient(0, 0, 0, 1)
        self._fade.setCoordinateMode(QGradient.ObjectBoundingMode)
        for i in range(17):
            t = i / 16
            # 延后衰减，让标题文字所在的上半段也有足够的衬底。
            progress = t * t
            opacity = 1 - progress * progress * (3 - 2 * progress)
            tint.setAlpha(round(peak * opacity))
            self._fade.setColorAt(t, tint)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        if self.top_radius:
            rect = QRectF(self.rect())
            radius = min(self.top_radius, rect.width() / 2, rect.height() / 2)
            path = QPainterPath()
            path.setFillRule(Qt.WindingFill)
            path.addRoundedRect(rect, radius, radius)
            path.addRect(rect.adjusted(0, radius, 0, 0))
            painter.setRenderHint(QPainter.Antialiasing)
            painter.fillPath(path, self._fade)
        else:
            painter.fillRect(self.rect(), self._fade)
        painter.end()


class SessionBar(QWidget):
    """视口内的定位控件，负责标题表面的尺寸、坐标和可见性。"""

    _LAYER_EVENTS = frozenset((
        QEvent.Show, QEvent.Hide, QEvent.Resize, QEvent.Move, QEvent.ZOrderChange,
        QEvent.ParentChange, QEvent.WindowStateChange,
    ))

    def __init__(self, parent):
        super().__init__(parent)
        self._scroll_area = None
        self._message_layout = None
        self._welcome_active = False
        self._message_top_margin = 0
        self._observed = []
        self._covered_web_surfaces = set()
        self._web_overlap = False
        self._mask_timer = QTimer(self)
        self._mask_timer.setSingleShot(True)
        self._mask_timer.timeout.connect(self._sync_layer_masks)
        self._native_layers = ()
        self.surface = _SessionBarSurface(self)
        self._backdrop = None
        self._width_widget = None
        self._chat_frame = None

    def sizeHint(self):
        return self.surface.sizeHint()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.surface.isWindow():
            self.surface.setGeometry(self.rect())

    def overlay_on(self, area, message_layout) -> None:
        hidden = self.isHidden()
        self.setParent(area)
        self._scroll_area = area
        self._viewport_top_margin = area.viewportMargins().top()
        self._message_layout = message_layout
        self._message_top_margin = message_layout.contentsMargins().top()
        # 透明 QWebEngineView 的合成纹理可覆盖普通子控件，即使子控件已 raise_。
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
        self._width_widget = area.parentWidget() or area
        self._backdrop = _SessionBarBackdrop(self, flags | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self._backdrop.setAttribute(Qt.WA_TranslucentBackground)
        self._backdrop.setAttribute(Qt.WA_ShowWithoutActivating)
        self._backdrop.refresh_theme()
        self.surface.setWindowFlags(flags)
        self.surface.setAttribute(Qt.WA_TranslucentBackground)
        self.surface.setAttribute(Qt.WA_ShowWithoutActivating)
        self._sync_geometry()
        self.setVisible(not hidden)
        self._sync_message_inset()

    def _show_layers(self) -> None:
        # 在最小化期间切回会话也会收到 showEvent，恢复显示时再挂浮层。
        if self.window().isMinimized():
            return
        self._sync_geometry()
        self._backdrop.show()
        self.surface.show()
        self.surface.raise_()
        self._attach_mac_layers()

    @property
    def message_overlap(self) -> int:
        if self._scroll_area is None or self.isHidden():
            return 0
        return max(0, self.y() + self.height() - self._scroll_area.viewport().y())

    def _sync_geometry(self, drag_offset: QPoint = QPoint(), *, defer_masks=False) -> None:
        viewport = self._scroll_area.viewport()
        height = min(self.sizeHint().height(), self._scroll_area.height())
        area_origin = self._scroll_area.mapToGlobal(QPoint())
        origin = QPoint(self._width_widget.mapToGlobal(QPoint()).x(), area_origin.y())
        bounds = QRect(origin.x(), origin.y(), self._width_widget.width(), height)
        frame = self._chat_frame
        panel = QRect()
        radius = 0
        if frame is not None:
            inset = int(frame._panel_border)
            panel = QRect(frame.mapToGlobal(QPoint()), frame.size()).adjusted(inset, inset, -inset, -inset)
            # 以对话列的左留白统一标题行三边，避开面板 QSS 额外的顶部、右侧 margin。
            pad = max(0, bounds.left() - panel.left())
            bounds.setRight(panel.right() - pad)
            top_cards = getattr(self._scroll_area.parentWidget(), "_top_card_container", None)
            if top_cards is None or not top_cards.isVisible() or top_cards.height() == 0:
                bounds.moveTop(panel.top() + pad)
                radius = max(0, frame._panel_radius - inset)
        origin = bounds.topLeft()
        self.setGeometry(0, origin.y() - area_origin.y(), viewport.geometry().right() + 1, height)
        bounds.setHeight(self.height())
        self._sync_surface_geometry(bounds, drag_offset)
        area_bottom = area_origin.y() + self._scroll_area.height() - 1
        bounds.setBottom(min(bounds.bottom() + self._backdrop.TAIL_HEIGHT, area_bottom))
        if not panel.isEmpty():
            bounds.setLeft(panel.left())
            bounds.setRight(panel.right())
            if radius:
                bounds.setTop(panel.top())
            bounds = bounds.intersected(panel)
        if self._backdrop.top_radius != radius:
            self._backdrop.top_radius = radius
            self._backdrop.update()
        self._backdrop.setGeometry(bounds.translated(drag_offset))

        if defer_masks:
            # 侧栏布局会在一帧中调整多层祖先。标题立即跟随，只在几何落定后遍历遮挡控件。
            self._mask_timer.start(0)
        else:
            self._mask_timer.stop()
            self._sync_layer_masks(drag_offset)
        self._sync_message_inset()

    def _sync_surface_geometry(self, bounds: QRect, drag_offset: QPoint = QPoint()) -> None:
        """同步标题表面，并让右侧控件布局避开原生滚动条。"""
        self.surface.setGeometry(bounds.translated(drag_offset))
        layout = self.surface.layout()
        if layout is None:
            return
        right_inset = 0
        bar = self._scroll_area.verticalScrollBar()
        if bar.isVisible():
            bar_left = self.surface.mapFromGlobal(bar.mapToGlobal(QPoint()) + drag_offset).x()
            if 0 < bar_left < self.surface.width():
                right_inset = self.surface.width() - bar_left
        margins = layout.contentsMargins()
        if margins.right() != right_inset:
            layout.setContentsMargins(margins.left(), margins.top(), right_inset, margins.bottom())

    @staticmethod
    def _is_popup(widget) -> bool:
        return isinstance(widget, QDialog) or widget.windowType() in (Qt.Popup, Qt.ToolTip, Qt.Tool)

    @staticmethod
    def _scrollbar_handle_rect(bar) -> QRect:
        option = QStyleOptionSlider()
        bar.initStyleOption(option)
        return bar.style().subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarSlider, bar)

    def _sync_layer_masks(self, drag_offset=QPoint()) -> None:
        # 原生浮窗跨过了 QWidget 的堆叠边界。按消息区祖先链向上，只为前方兄弟控件让位。
        covered = QRegion()
        for branch, parent in zip(self._observed, self._observed[1:]):
            for sibling in reversed(parent.children()):
                if sibling is branch:
                    break
                if not isinstance(sibling, QWidget) or sibling is self or sibling.isWindow():
                    continue
                if sibling.isVisible() and not sibling.testAttribute(Qt.WA_TransparentForMouseEvents):
                    region = sibling.mask()
                    if region.isEmpty():
                        region = QRegion(sibling.rect())
                    covered |= region.translated(sibling.mapToGlobal(QPoint()) + drag_offset)

        viewport = self._scroll_area.viewport()
        viewport_rect = QRect(viewport.mapToGlobal(QPoint()) + drag_offset, viewport.size())
        web_region = covered.intersected(self._backdrop.geometry()).intersected(viewport_rect)
        self._web_overlap = not web_region.isEmpty()
        self._sync_web_surfaces(web_region.translated(-drag_offset))

        owner = self.window()
        for popup in QApplication.topLevelWidgets():
            if popup in (self.surface, self._backdrop) or not popup.isVisible() or not self._is_popup(popup):
                continue
            parent = popup.parentWidget()
            if (parent is not None and parent.window() in (owner, self.surface)) or popup in (
                QApplication.activeModalWidget(), QApplication.activePopupWidget()
            ):
                covered |= QRegion(popup.frameGeometry())

        for layer in (self._backdrop, self.surface):
            visible = QRegion(layer.rect()).subtracted(covered.translated(-layer.pos()))
            if layer is self.surface:
                bar = self._scroll_area.verticalScrollBar()
                if bar.isVisible():
                    handle = self._scrollbar_handle_rect(bar)
                    if not handle.isEmpty():
                        rect = QRect(
                            bar.mapToGlobal(QPoint()) + drag_offset + handle.topLeft() - layer.pos(),
                            handle.size(),
                        )
                        visible -= QRegion(rect)
            if visible == QRegion(layer.rect()):
                if not layer.mask().isEmpty():
                    layer.clearMask()
            else:
                # Qt 把空 mask 当成取消裁剪，用窗外的像素表示完全遮挡。
                mask = visible if not visible.isEmpty() else QRegion(-1, -1, 1, 1)
                if layer.mask() != mask:
                    layer.setMask(mask)

    def _sync_web_surfaces(self, region: QRegion) -> None:
        # 透明网页默认最后合成。标题让位的同时，交叠的网页也要交回 QWidget 堆叠顺序。
        covered = set()
        if not region.isEmpty():
            from PyQt5.QtWebEngineWidgets import QWebEngineView

            for view in self._scroll_area.findChildren(QWebEngineView):
                if view.isVisible() and region.intersects(QRect(view.mapToGlobal(QPoint()), view.size())):
                    surface = view.focusProxy()
                    if hold_web_surface(surface, self):
                        covered.add(surface)
        if covered == self._covered_web_surfaces:
            return
        for surface in self._covered_web_surfaces - covered:
            release_web_surface(surface, self)
        self._covered_web_surfaces = covered
        self.window().update()

    def set_welcome_mode(self, active: bool) -> None:
        self._welcome_active = active
        self.setVisible(not active)
        if self._scroll_area is not None:
            margins = self._scroll_area.viewportMargins()
            margins.setTop(0 if active else self._viewport_top_margin)
            self._scroll_area.setViewportMargins(margins)
            # 父窗口首次显示前切到欢迎页时，Qt 不一定会派发 hideEvent。
            self._sync_message_inset()

    def _sync_message_inset(self) -> None:
        if self._message_layout is None:
            return
        margins = self._message_layout.contentsMargins()
        top = 0 if self._welcome_active else self._message_top_margin + self.message_overlap
        if margins.top() != top:
            margins.setTop(top)
            self._message_layout.setContentsMargins(margins)

    def _attach_mac_layers(self) -> None:
        if QGuiApplication.platformName() != "cocoa":
            return
        from AppKit import NSWindowAbove
        from qframelesswindow.utils.mac_utils import getNSWindow

        owner = getNSWindow(self.window().winId())
        layers = tuple(getNSWindow(w.winId()) for w in (self._backdrop, self.surface))
        if owner is None or any(layer is None for layer in layers):
            return
        for layer in layers:
            if layer.parentWindow() != owner:
                owner.addChildWindow_ordered_(layer, NSWindowAbove)
        self._native_layers = layers

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind not in self._LAYER_EVENTS or not isinstance(obj, QWidget):
            return False
        if obj not in self._observed:
            if obj in (self, self.surface, self._backdrop):
                return False
            if (
                obj.parentWidget() in self._observed[1:]
                or (obj.isWindow() and self._is_popup(obj))
                or (self._web_overlap and self._scroll_area.viewport().isAncestorOf(obj))
            ):
                # 合并通知滑入、控件重排产生的事件，等 Qt 完成显隐和堆叠调整再取几何。
                self._mask_timer.start(0)
            return False
        # AppKit 在原生拖动循环内同步移动子窗口，避免 Qt 再按屏幕坐标逐帧追赶。
        if event.type() == QEvent.Move and self._native_layers and obj.isWindow():
            return False
        if obj.isWindow() and event.type() == QEvent.WindowStateChange:
            if obj.isMinimized():
                self.surface.hide()
                self._backdrop.hide()
            elif self.isVisible() and obj.isVisible():
                self._show_layers()
        if kind in (QEvent.Resize, QEvent.Move):
            self._sync_geometry(defer_masks=True)
        elif kind == QEvent.ZOrderChange:
            self._mask_timer.start(0)
        return super().eventFilter(obj, event)

    def showEvent(self, event):
        super().showEvent(event)
        if self._scroll_area is None:
            return
        # 侧栏伸缩、分隔条拖动及整窗移动均可能只改变祖先的坐标。
        if not self._observed:
            self._chat_frame = None
            self._width_widget = self._scroll_area.parentWidget() or self._scroll_area
            widget = self._scroll_area.viewport()
            while widget is not None:
                if widget.objectName() == "chatWrapper":
                    self._width_widget = widget
                elif widget.objectName() == "chatFrame" and hasattr(widget, "_panel_radius"):
                    self._chat_frame = widget
                self._observed.append(widget)
                if widget.isWindow():
                    break
                widget = widget.parentWidget()
            QApplication.instance().installEventFilter(self)
        self._show_layers()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._scroll_area is not None:
            for layer in self._native_layers:
                owner = layer.parentWindow()
                if owner is not None:
                    owner.removeChildWindow_(layer)
            self._native_layers = ()
            self.surface.hide()
            self._backdrop.hide()
            QApplication.instance().removeEventFilter(self)
            self._mask_timer.stop()
            self._observed.clear()
            self._web_overlap = False
            self._sync_web_surfaces(QRegion())
        self._sync_message_inset()

    def refresh_theme(self) -> None:
        if self._backdrop is not None:
            self._backdrop.refresh_theme()


class TitleBarModule(UIModule):
    """会话栏模块：项目/分支容器 + 标题编辑 + 右侧按钮组，挂入 host 根布局"""

    module_id = "title_bar"

    def build(self, host) -> None:
        from PyQt5.QtCore import Qt
        from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel
        from qfluentwidgets import (
            TransparentToolButton,
        )
        from app.utils.utils import get_font_family_css
        from app.widgets.ui_helpers import TitleEditWidget, font_size_css
        from app.widgets.balance_display import BalanceDisplay
        from app.widgets.coding_plan_ring import CodingPlanRing
        from app.widgets.context_usage_ring import ContextUsageRing
        from app.utils.project_meta import extract_project_initials, get_project_color
        from app.widgets.square_avatar import _SquareAvatar

        # host 弱耦合回调/属性（主程序路径解析为真实方法，测试 stub 缺失则兜底）
        _current_project = getattr(host, "_current_project", "")
        on_project_label_clicked = getattr(host, "_on_project_label_clicked", None)
        refresh_branch_widget_style = getattr(host, "_refresh_branch_widget_style", lambda: None)
        refresh_project_branch_style = getattr(host, "_refresh_project_branch_style", lambda: None)
        is_duplicate_window = getattr(host, "_is_duplicate_window", False)
        source_window = getattr(host, "_source_window", None)
        copy_branch_from = getattr(host, "_copy_branch_from", lambda *_a: None)
        update_branch = getattr(host, "_update_branch", lambda: None)
        on_title_edit_finished = getattr(host, "_on_title_edit_finished", None)
        # 差异按钮入口已移除；保留 host.diff_btn = None 的兼容，
        # 防止外部代码仍持有引用（见 main_widget._open_diff_viewer）。
        host.diff_btn = None

        layout = host.layout()

        # 标题栏分组分隔线（1px 竖线，用主题色 DIVIDER_COLOR）
        def _make_vdivider() -> QFrame:
            div = QFrame(host)
            div.setFrameShape(QFrame.VLine)
            div.setFixedHeight(18)
            div.setFixedWidth(1)
            Colors.refresh()
            div.setStyleSheet(f"color: {Colors.DIVIDER_COLOR}; background: {Colors.DIVIDER_COLOR}; border: none;")
            return div

        host._session_bar = SessionBar(host)
        session_bar_layout = QHBoxLayout(host._session_bar.surface)
        session_bar_layout.setContentsMargins(0, 0, 0, 0)

        # ===== 项目+分支组合控件（一体感布局） =====
        # 极简风格：项目 avatar 与分支文字之间靠 8px 留白分组，不再画三角连接符。
        host._project_branch_container = QFrame(host)
        host._project_branch_container.setObjectName("projectBranchContainer")
        pb_layout = QHBoxLayout(host._project_branch_container)
        pb_layout.setContentsMargins(4, 0, 8, 0)  # 左侧贴近标题编辑区，间距由 spacing 提供
        pb_layout.setSpacing(8)  # avatar ↔ 分支的连接：纯留白

        # 项目方形 icon（缩写字母，flat design squircle 风格）
        # 26px：用户反馈 22px 偏小，调大一点（字号随 size 自适应）
        host._project_avatar = _SquareAvatar(
            extract_project_initials(_current_project), get_project_color(_current_project), host, size=26
        )
        host._project_avatar.setCursor(Qt.PointingHandCursor)
        if on_project_label_clicked is not None:
            host._project_avatar.mousePressEvent = on_project_label_clicked
        host._project_avatar.setToolTip("点击切换项目")  # tooltip 在 _update_branch() 中动态更新（含项目名/路径/分支）
        pb_layout.addWidget(host._project_avatar)

        # 项目选择标签（隐藏，仅通过 avatar icon 展示项目缩写）
        host._project_label = QLabel(_current_project, host)
        host._project_label.setCursor(Qt.PointingHandCursor)
        if on_project_label_clicked is not None:
            host._project_label.mousePressEvent = on_project_label_clicked
        host._project_label.setToolTip("点击切换项目")
        host._project_label.setVisible(False)

        # Git 分支 chip：插件 slot 装配（worktree-manager 缺失时 slot 空置，无分支标签）
        # 分支点击 = 打开工作树页，avatar 点击 = 切项目，语义各自独立。
        # 点击行为/初始 tooltip/隐藏态均已内聚在插件的 BranchChip 内。
        host._branch_widget = None
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

            _tb_info = UIPluginRegistry.get_instance().get_titlebar_widget("branch")
            if _tb_info is not None:
                host._branch_widget = _tb_info.widget_factory(host)
        except Exception:
            pass
        if host._branch_widget is not None:
            pb_layout.addWidget(host._branch_widget)

        refresh_project_branch_style()
        # 性能优化：复制/分支窗口直接从源窗口复制 git 分支标签状态，
        # 跳过同步 git 子进程（最坏可达 3s），避免重复窗口出现卡顿
        if is_duplicate_window and source_window is not None:
            copy_branch_from(source_window)
        else:
            update_branch()

        # 将组合控件加入布局
        # 标题编辑（行内编辑模式）
        host.title_edit = TitleEditWidget("新对话", host)
        font_css = get_font_family_css()
        Colors.refresh()
        title_style = f"""QLabel {{
            color: {Colors.TEXT_PRIMARY};
            {font_size_css(15)}
            font-weight: bold;
            padding: 6px 4px;
            border-radius: 10px;
            background-color: transparent;
            {font_css}
        }}
        QLabel:hover {{
            background-color: {Colors.HOVER_BG};
        }}
        QLineEdit {{
            color: {Colors.TEXT_PRIMARY};
            {font_size_css(15)}
            font-weight: bold;
            padding: 6px 4px;
            border-radius: 10px;
            background-color: transparent;
            border: none;
            {font_css}
        }}
        QLineEdit:focus {{
            background-color: {Colors.TOOLBAR_BG};
            border: 1px solid {Colors.BORDER};
        }}
    """
        host.title_edit.setStyleSheet(title_style)
        if on_title_edit_finished is not None:
            host.title_edit.returnPressed.connect(on_title_edit_finished)
            host.title_edit.editingFinished.connect(on_title_edit_finished)

        session_bar_layout.addWidget(host._project_branch_container)

        # 标题栏分组分隔线：[项目▸分支] │ [标题]
        session_bar_layout.addWidget(_make_vdivider())

        session_bar_layout.addWidget(host.title_edit, 1)  # 占据剩余空间

        # 先创建余额/用量/上下文组件（稍后添加到底部工具栏，模型选择右侧）
        host.balance_display = BalanceDisplay(host)
        host.coding_plan_ring = CodingPlanRing(host)
        # 圆环隐藏状态（ring 初始隐藏）：_on_coding_plan_result 据此判断
        # 是否打"无数据"日志，避免多标签页下无数据广播刷屏
        host._coding_plan_hidden = True
        host.context_usage_ring = ContextUsageRing(host)

        # 标题栏右侧：当前对话操作
        right_layout = QHBoxLayout()
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(2)
        right_layout.setAlignment(Qt.AlignVCenter)

        host._share_btn = TransparentToolButton(get_icon("更多"), host)
        host._share_btn.setFixedSize(28, 28)
        host._share_btn.setToolTip("更多对话操作")
        host._share_btn.setAccessibleName("更多对话操作")
        host._share_btn.clicked.connect(lambda: self._show_session_menu(host))
        right_layout.addWidget(host._share_btn)

        # 差异对比按钮不再常驻标题栏：逐工具/逐卡差异在对应卡片上触发，
        # 全量产物差异入口随工作台产物页退场（2026-11-17）。
        right_layout.addSpacing(4)  # 与左侧项目头像留白一致

        session_bar_layout.addLayout(right_layout)
        layout.addWidget(host._session_bar)

    @staticmethod
    def _show_session_menu(host):
        manager = getattr(host, "session_manager", None)
        session = manager.get_current_session() if manager else None
        if session is None:
            return
        history = host.history_manager
        pinned = history.get_pin_state(session.session_id) if history else None
        button = host._share_btn
        menu = QMenu(button)
        menu.setFont(get_unified_font(10))
        Colors.refresh()
        menu.setStyleSheet(f"""
            QMenu {{ {get_font_family_css()} {font_size_css(13)} background: {Colors.CONTENT_BG}; color: {Colors.TEXT_PRIMARY};
                    border: 1px solid {Colors.BORDER}; border-radius: 8px; padding: 5px; }}
            QMenu::item {{ padding: 7px 24px 7px 30px; border-radius: 4px; }}
            QMenu::item:selected {{ background: {Colors.HOVER_BG}; }}
            QMenu::item:disabled {{ color: {Colors.TEXT_MUTED}; }}
            QMenu::separator {{ height: 1px; background: {Colors.BORDER}; margin: 4px 6px; }}
        """)
        rename = menu.addAction(AppIcon.EDIT.icon(), "重命名")
        pin = menu.addAction(get_icon("取消置顶" if pinned else "置顶"), "取消置顶" if pinned else "置顶聊天")
        share = menu.addAction(AppIcon.SHARE.icon(), "分享对话")
        branch = menu.addAction(get_icon("分支"), "创建聊天分支")
        menu.addSeparator()
        archive = menu.addAction(get_icon("归档"), "归档")
        delete = menu.addAction(AppIcon.DELETE.icon(color=QColor(Colors.ERROR)), "删除")
        pin.setEnabled(pinned is not None)
        share.setEnabled(bool(session.messages))
        branch.setEnabled(bool(session.messages))
        can_remove = pinned is not None and not host._is_streaming
        archive.setEnabled(can_remove)
        delete.setEnabled(can_remove)
        pos = QPoint(button.width() - menu.sizeHint().width(), button.height() + 4)
        selected = menu.exec_(button.mapToGlobal(pos))
        menu.deleteLater()
        if selected is None or manager.get_current_session() is not session or host.session_manager is not manager:
            return
        if selected == rename:
            host.title_edit.setReadOnly(False)
        elif selected == share:
            host._on_share_clicked()
        elif selected == branch:
            host._safe_duplicate_window(branch=True)
        elif selected == pin:
            if history.set_session_pinned(session.session_id, not pinned):
                host._notify_history_data_changed()
                host._refresh_chat_tree()
        elif selected == archive or selected == delete:
            host._remove_current_chat(session.session_id, permanent=selected == delete)
