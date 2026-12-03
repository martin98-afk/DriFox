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

import sys
from contextlib import contextmanager

from PyQt5.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QGradient, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QRegion
from PyQt5.QtWidgets import QApplication, QDialog, QMenu, QWidget

from app.plugins.contracts.ui_module import UIModule
from app.utils.app_icon import AppIcon
from app.utils.design_tokens import Colors, font_size_css, opaque_surface_color
from app.utils.scroll_tuning import scroll_wheel_to
from app.utils.theme_manager import theme_manager
from app.utils.utils import get_font_family_css, get_icon, get_unified_font
from app.widgets.web_composition import hold_web_surface, release_web_surface


class _SessionBarSurface(QWidget):
    """承载原有交互控件，由窗口系统将透明表面合成在网页纹理上方。

    ★ paintEvent 必须铺一层 alpha=1 的底：本窗口是 WA_TranslucentBackground
    的顶层窗口，Windows 按逐像素 alpha 做 hit-test，全透明像素直接把鼠标
    穿透给下层窗口。实测「更多」按钮 28x28 内只有图标笔画那 36 个像素可命中
    （4.6%），其余位置 hover/click 全部落空——这正是「按钮 hover 不灵敏」的
    根因，同一条上的标题 QLabel hover、分支 chip 亦同。alpha=1 在视觉上等价于
    全透明（1/255），但让整条标题栏恢复成正常的可交互区域。"""

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))
        painter.end()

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
        self.paint_gradient(painter, QRectF(self.rect()))

    def paint_gradient(self, painter, rect):
        if self.top_radius:
            radius = min(self.top_radius, rect.width() / 2, rect.height() / 2)
            path = QPainterPath()
            path.setFillRule(Qt.WindingFill)
            path.addRoundedRect(rect, radius, radius)
            path.addRect(rect.adjusted(0, radius, 0, 0))
            painter.setRenderHint(QPainter.Antialiasing)
            painter.fillPath(path, self._fade)
        else:
            painter.fillRect(rect, self._fade)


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
        self._batching_geometry = False
        self._covered_web_surfaces = set()
        self._covered_region = QRegion()
        self._web_overlap = False
        self._mask_timer = QTimer(self)
        self._mask_timer.setSingleShot(True)
        self._mask_timer.timeout.connect(self._sync_layer_masks)
        self._native_layers = ()
        self._native_resize_base_rect = None
        self._native_resize_base_geometry = ()
        self.surface = _SessionBarSurface(self)
        self.title_row = QWidget(self.surface)
        self._controls = None
        self._backdrop = None
        self._mac_title_bar = None
        self._width_widget = None
        self._chat_frame = None

    def sizeHint(self):
        return self.title_row.sizeHint()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.surface.isWindow():
            self.surface.setGeometry(self.rect())
            self.title_row.setGeometry(self.surface.rect())

    def overlay_on(self, area, message_layout) -> None:
        hidden = self.isHidden()
        self.setParent(area)
        self._scroll_area = area
        self._bar_container = area.verticalScrollBar().parentWidget()
        self._bar_top_margin = self._bar_container.layout().contentsMargins().top()
        self._viewport_top_margin = area.viewportMargins().top()
        self._message_layout = message_layout
        self._message_top_margin = message_layout.contentsMargins().top()
        # 透明 QWebEngineView 的合成纹理可覆盖普通子控件，即使子控件已 raise_。
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
        self._width_widget = area.parentWidget() or area
        self._backdrop = _SessionBarBackdrop(self, flags | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self._backdrop.setAttribute(Qt.WA_TransparentForMouseEvents)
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
        if self._controls is not None:
            self._controls.show()
            self._controls.raise_()
        self._attach_mac_layers()

    @property
    def message_overlap(self) -> int:
        if self._scroll_area is None or self.isHidden() or self.title_row.parentWidget() is not self.surface:
            return 0
        return max(0, self.y() + self.height() - self._scroll_area.viewport().y())

    def _mac_sidebar_button_right(self) -> int:
        """mac 侧栏折叠按钮右缘 + 8（全局 x）；非 mac 或取不到按钮返回 0。

        ★ self.window() 在对话页里可能是 OpenAIChatToolWindow（对话页自身是
        顶层窗），它没有 titleBar —— 这类场景回落到主窗单例，否则让位整段
        静默失效，项目头像直接压在 rail 与折叠按钮上（实测）。
        """
        bar = getattr(self.window(), "titleBar", None)
        if bar is None:
            try:
                from app.widgets.tab_manager_window import TabManagerWindow

                bar = getattr(TabManagerWindow.get_instance(), "titleBar", None)
            except Exception:  # noqa: BLE001 — 循环导入/单例未建时静默跳过
                bar = None
        if not getattr(bar, "_is_mac", False):
            return 0
        button = getattr(bar, "_sidebar_btn", None)
        if button is None or button.isHidden() or not button.isVisibleTo(bar):
            return 0
        return button.mapToGlobal(button.rect().topRight()).x() + 8

    @contextmanager
    def batch_layout_changes(self):
        """侧栏动画每步只按最终布局定位一次，分层窗口仍在当前帧提交。"""
        if self._batching_geometry or not self._observed:
            yield
            return
        self._batching_geometry = True
        try:
            yield
        finally:
            self._batching_geometry = False
            if self._observed:
                self._sync_geometry(defer_masks=True)

    def _sync_geometry(self, drag_offset: QPoint = QPoint(), *, defer_masks=False) -> None:
        viewport = self._scroll_area.viewport()
        height = min(self.sizeHint().height(), self._scroll_area.height())
        area_origin = self._scroll_area.mapToGlobal(QPoint())
        origin = QPoint(self._width_widget.mapToGlobal(QPoint()).x(), area_origin.y())
        bounds = QRect(origin.x(), origin.y(), self._width_widget.width(), height)
        frame = self._chat_frame
        panel = QRect()
        radius = 0
        # 非 None 时只约束 surface（标题行）：窗口按钮左界。backdrop 不受影响。
        surface_right_limit = None
        if frame is not None:
            inset = int(frame._panel_border)
            panel = QRect(frame.mapToGlobal(QPoint()), frame.size()).adjusted(inset, inset, -inset, -inset)
            # 以对话列的左留白统一标题行三边，避开面板 QSS 额外的顶部、右侧 margin。
            pad = max(0, frame.contentsRect().left() + frame.layout().contentsMargins().left() - inset)
            bounds.setRight(panel.right() - pad)
            top_cards = getattr(self._scroll_area.parentWidget(), "_top_card_container", None)
            if top_cards is None or not top_cards.isVisible() or top_cards.height() == 0:
                bounds.moveTop(panel.top() + pad)
                bar = self._owner_title_bar()
                wc = getattr(bar, "window_controls", None)
                if wc is not None:
                    # mac 主窗标题栏铺满整宽，按钮组左界取右上角控件而非标题栏本身
                    available_right = bar.mapToGlobal(QPoint(bar.width() - wc.sizeHint().width(), 0)).x() - 1
                elif bar is not None:
                    available_right = bar.mapToGlobal(QPoint()).x() - 1
                else:
                    available_right = None
                # ★ 只约束 surface，不动 bounds：backdrop 的渐变必须继续铺到
                #   窗口按钮下方（右界取 panel.right()），否则标题栏右端缺一条
                #   渐变（有回归测试拿像素卡这一点）。此前把限制写在 bounds 上，
                #   又在下面被 panel.right() 冲掉，运气好等于没生效；现在显式分离。
                surface_right_limit = available_right
                radius = max(0, frame._panel_radius - inset)
        origin = bounds.topLeft()
        self.setGeometry(0, origin.y() - area_origin.y(), viewport.geometry().right() + 1, height)
        bounds.setHeight(self.height())
        if self._controls is not None:
            bar = self._owner_title_bar()
            wc = getattr(bar, "window_controls", None)
            if wc is not None:
                size = wc.sizeHint()
                # ★ 组高只有按钮高（28），贴 y=0 会让工作台开关中心停在 14，
                #   而会话标题行的 ⋯ 中心在 24，同一标题栏上错开 10px。
                #   按标题栏高度垂直居中，两者与交通灯落在同一条中线。
                top = max(0, (bar.height() - size.height()) // 2)
                origin = bar.mapToGlobal(QPoint(bar.width() - size.width(), top))
            elif bar is not None:
                size = bar.size()
                origin = bar.mapToGlobal(QPoint())
            else:
                size = self._controls.sizeHint()
                origin = self.mapToGlobal(QPoint())
            self._controls.setGeometry(QRect(origin + drag_offset, size))
        area_bottom = area_origin.y() + self._scroll_area.height() - 1
        bounds.setBottom(min(bounds.bottom() + self._backdrop.TAIL_HEIGHT, area_bottom))
        if not panel.isEmpty():
            left = panel.left()
            bounds.setLeft(left)
            bounds.setRight(panel.right())
            if radius:
                bounds.setTop(panel.top())
            bounds = bounds.intersected(panel)
        # ★ 两套几何，别合并：
        #   - backdrop（渐变底）铺满内容区，左界取 panel.left()，不随按钮让位；
        #   - surface（承载项目 avatar / 分支 / 标题）单独让到 mac 侧栏按钮右侧。
        #   此前两者共用一份 bounds，让位只落在 backdrop 上（surface 在让位前
        #   就已 setGeometry），表现为「渐变让了、项目 icon 还压在按钮上」。
        surface_bounds = QRect(bounds)
        surface_bounds.setHeight(self.height())
        safe_right = self._mac_sidebar_button_right()
        if safe_right:
            surface_bounds.setLeft(max(surface_bounds.left(), safe_right))
        if surface_right_limit is None:
            surface_bounds.setRight(bounds.right())
        else:
            # 「更多」以右止于右上角按钮组左界：否则铺到窗口最右，正好画在
            # 关闭按钮上（实测 Windows surface 右缘 1099 vs 应止于 961）。
            surface_bounds.setRight(max(surface_bounds.left(), min(bounds.right(), surface_right_limit)))
        surface_resized = self.surface.size() != surface_bounds.size()
        self.surface.setGeometry(surface_bounds.translated(drag_offset))
        self.title_row.setGeometry(self.surface.rect())
        if self._backdrop.top_radius != radius:
            self._backdrop.top_radius = radius
            self._backdrop.update()
        geometry = bounds.translated(drag_offset)
        backdrop_resized = self._backdrop.size() != geometry.size()
        moved_left_edge = self._backdrop.x() != geometry.x()
        self._backdrop.setGeometry(geometry)

        bar_top = self._bar_container.mapToGlobal(QPoint()).y()
        self._set_scrollbar_inset(0 if self.isHidden() else max(0, bounds.bottom() + 1 - bar_top))

        if defer_masks and not (moved_left_edge and not self._covered_region.isEmpty()):
            # 合并祖先链上的遮挡扫描，尺寸变化先沿用已知遮挡区。
            if not self._covered_region.isEmpty():
                self._apply_layer_masks(self._covered_region)
            self._mask_timer.start(0)
        else:
            self._mask_timer.stop()
            self._sync_layer_masks(drag_offset)
        self._sync_message_inset()
        self._paint_resized_layers(surface_resized, backdrop_resized)

    def _paint_resized_layers(self, surface_resized, backdrop_resized):
        # Windows 的透明顶层窗在提交 backing store 时才呈现新内容。
        # 尺寸变化当帧只绘制这两条窄浮层；单纯移动可直接平移已有纹理。
        if QGuiApplication.platformName() == "windows":
            if backdrop_resized:
                self._backdrop.repaint()
            if surface_resized:
                self.surface.repaint()

    def sync_native_resize(self, base_rect, target_rect, scale: float) -> None:
        """按 Windows 的 WM_SIZING 预览标题浮层，绕过等待 Qt relayout。"""
        if self._backdrop is None or not self.isVisible():
            return
        if self._native_resize_base_rect != base_rect or not self._native_resize_base_geometry:
            self._native_resize_base_rect = base_rect
            self._native_resize_base_geometry = tuple(
                (layer, QRect(layer.geometry()))
                for layer in (self._backdrop, self.surface)
                if layer is not None and layer.isWindow()
            )
        base_left, base_top, base_right, base_bottom = base_rect
        target_left, target_top, target_right, target_bottom = target_rect
        dx = round((target_left - base_left) / scale)
        dy = round((target_top - base_top) / scale)
        dw = round(((target_right - target_left) - (base_right - base_left)) / scale)
        old_surface_size = self.surface.size()
        old_backdrop_size = self._backdrop.size()
        for layer, geometry in self._native_resize_base_geometry:
            layer.setGeometry(
                geometry.x() + dx,
                geometry.y() + dy,
                max(1, geometry.width() + dw),
                geometry.height(),
            )
        self.title_row.setGeometry(self.surface.rect())
        layout = self.title_row.layout()
        if layout is not None:
            layout.activate()
        self._paint_resized_layers(self.surface.size() != old_surface_size, self._backdrop.size() != old_backdrop_size)

    def reset_native_resize(self) -> None:
        self._native_resize_base_rect = None
        self._native_resize_base_geometry = ()

    def _set_scrollbar_inset(self, inset: int) -> None:
        # 只移动轨道的起点，视口继续延伸到渐变下方；Qt 布局负责滑块和点击坐标。
        layout = self._bar_container.layout()
        margins = layout.contentsMargins()
        top = self._bar_top_margin + inset
        if margins.top() != top:
            margins.setTop(top)
            layout.setContentsMargins(margins)

    @staticmethod
    def _is_popup(widget) -> bool:
        return isinstance(widget, QDialog) or widget.windowType() in (Qt.Popup, Qt.ToolTip, Qt.Tool)

    def _sync_layer_masks(self, drag_offset=QPoint()) -> None:
        # 原生浮窗跨过了 QWidget 的堆叠边界。按消息区祖先链向上，只为前方兄弟控件让位。
        covered = QRegion()
        controls = self._owner_title_bar()
        for branch, parent in zip(self._observed, self._observed[1:]):
            for sibling in reversed(parent.children()):
                if sibling is branch:
                    break
                if not isinstance(sibling, QWidget) or sibling is self or sibling.isWindow():
                    continue
                # 滚动条容器属于消息区，顶部留白应完整合成标题渐变。
                if sibling is self._bar_container or sibling is controls:
                    continue
                if sibling.isVisible() and not sibling.testAttribute(Qt.WA_TransparentForMouseEvents):
                    region = sibling.mask()
                    if region.isEmpty():
                        region = QRegion(sibling.rect())
                    region.translate(sibling.mapToGlobal(QPoint()) + drag_offset)
                    covered |= region

        viewport = self._scroll_area.viewport()
        viewport_rect = QRect(viewport.mapToGlobal(QPoint()) + drag_offset, viewport.size())
        web_region = covered.intersected(self._backdrop.geometry()).intersected(viewport_rect)
        self._web_overlap = not web_region.isEmpty()
        self._sync_web_surfaces(web_region.translated(-drag_offset))

        owner = self.window()
        for popup in QApplication.topLevelWidgets():
            if popup in (self.surface, self._backdrop, self._controls) or not popup.isVisible() or not self._is_popup(popup):
                continue
            parent = popup.parentWidget()
            if (parent is not None and parent.window() in (owner, self.surface, self._controls)) or popup in (
                QApplication.activeModalWidget(), QApplication.activePopupWidget()
            ):
                covered |= QRegion(popup.frameGeometry())

        self._covered_region = covered
        self._apply_layer_masks(covered)

    def _apply_layer_masks(self, covered):
        for layer in (self._backdrop, self.surface, self._controls):
            if layer is None:
                continue
            visible = QRegion(layer.rect()).subtracted(covered.translated(-layer.pos()))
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
            if active:
                self._set_scrollbar_inset(0)
            self._sync_message_inset()

    def _get_mac_title_bar(self):
        if sys.platform != "darwin":
            return None
        owner = self.window()
        bar = getattr(owner, "titleBar", None)
        if getattr(bar, "session_slot", None) is not None:
            return bar
        try:
            from app.widgets.tab_manager_window import TabManagerWindow

            manager = TabManagerWindow.get_instance()
            if manager is not None and id(owner) in getattr(manager, "_window_to_index", {}):
                return getattr(manager, "titleBar", None)
        except Exception:  # noqa: BLE001 — 主窗口尚未创建时保留独立窗口布局
            pass
        return None

    def _owner_title_bar(self):
        bar = self._mac_title_bar or getattr(self.window(), "titleBar", None)
        if bar is not None:
            return bar
        return self._get_mac_title_bar()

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
        layers = tuple(getNSWindow(w.winId()) for w in (self._backdrop, self.surface, self._controls) if w is not None)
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
        if kind in (QEvent.Move, QEvent.Resize) and (
            obj in self._observed or obj is getattr(self.window(), "titleBar", None)
        ):
            # AppKit 的原生拖动循环会同步平移子窗口。侧栏动画则在 splitter 分配完宽度时统一定位。
            native_move = kind == QEvent.Move and self._native_layers and obj.isWindow()
            if not self._batching_geometry and not native_move:
                self._sync_geometry(defer_masks=True)
            return False
        if obj not in self._observed:
            if obj in (self, self.surface, self._backdrop, self._controls):
                return False
            if (
                obj.parentWidget() in self._observed[1:]
                or (obj.isWindow() and self._is_popup(obj))
                or (self._web_overlap and self._scroll_area.viewport().isAncestorOf(obj))
            ):
                # 合并通知滑入、控件重排产生的事件，等 Qt 完成显隐和堆叠调整再取几何。
                self._mask_timer.start(0)
            return False
        if obj.isWindow() and event.type() == QEvent.WindowStateChange:
            if obj.isMinimized():
                if self._controls is not None:
                    self._controls.hide()
                self.surface.hide()
                self._backdrop.hide()
            elif self.isVisible() and obj.isVisible():
                self._show_layers()
        if kind == QEvent.ZOrderChange:
            self._mask_timer.start(0)
        return super().eventFilter(obj, event)

    def showEvent(self, event):
        super().showEvent(event)
        if self._scroll_area is None:
            return
        bar = self._get_mac_title_bar()
        slot = getattr(bar, "session_slot", None)
        if slot is not None:
            # 只借出当前会话的控件；标签切换和欢迎页继续由本页的显隐驱动。
            self._mac_title_bar = bar
            slot.layout().addWidget(self.title_row)
            self.title_row.installEventFilter(bar.top_row_drag)
            self.title_row.show()
            self.resize(0, 0)
            self._set_scrollbar_inset(0)
            self._sync_message_inset()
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
        owner = self.window()
        if hasattr(owner, "set_session_backdrop"):
            self._controls = owner.titleBar.window_controls
            # 固定大小的按钮窗口由系统直接平移，拖宽时无需等待整条分层窗口重绘。
            self._controls.setParent(self, self.surface.windowFlags() | Qt.WindowDoesNotAcceptFocus)
            self._controls.setAttribute(Qt.WA_TranslucentBackground)
            self._controls.setAttribute(Qt.WA_ShowWithoutActivating)
            self._controls.installEventFilter(owner.titleBar.top_row_drag)
            owner.set_session_backdrop(self._backdrop)
            self.surface.installEventFilter(owner.titleBar.top_row_drag)
        self._show_layers()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self.title_row.parentWidget() is not self.surface:
            bar = self._mac_title_bar
            if bar is not None:
                self.title_row.removeEventFilter(bar.top_row_drag)
            self.title_row.setParent(self.surface)
            self.title_row.show()
            self._mac_title_bar = None
            return
        controls = getattr(self.window(), "titleBar", None)
        if self._backdrop is not None and getattr(controls, "session_backdrop", None) is self._backdrop:
            self._controls.clearMask()
            self._controls.setParent(controls, Qt.Widget)
            controls.layout().addWidget(self._controls)
            self._controls.show()
            self.window().set_session_backdrop(None)
        self._controls = None
        if self._scroll_area is not None:
            for layer in self._native_layers:
                owner = layer.parentWindow()
                if owner is not None:
                    owner.removeChildWindow_(layer)
            self._native_layers = ()
            self.surface.hide()
            self._backdrop.hide()
            self._set_scrollbar_inset(0)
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
        session_bar_layout = QHBoxLayout(host._session_bar.title_row)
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
        rename = menu.addAction(AppIcon.EDIT.icon(), "重命名会话")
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
            host.title_edit.window().activateWindow()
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
