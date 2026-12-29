# -*- coding: utf-8 -*-
"""QSplitter 角点联动 + 悬浮延迟高亮（VSCode 式交互）

两项能力都挂在 QApplication 级事件过滤器上，对任何 QSplitter 生效
（主程序与插件里的 splitter 一视同仁，无需各自注册）：

1. **角点联动**：横向与纵向 splitter 的 handle 在几何上交叉（或隔着容器
   留白相邻）时，交叉处构成一个角点。悬停变对角光标，按住拖动可同时调整
   两个 splitter 的尺寸 —— 等价 VSCode 里拖拽左右分栏与上下分栏交汇点的
   行为。角点命中方块覆盖两条线的交点及之间的留白，因此鼠标不必精确压在
   handle 上。
2. **延迟高亮**：handle 悬停 ``HOVER_DELAY_MS`` 后才点亮（设置动态属性
   ``splitterHot=True``），移出立即熄灭，避免鼠标快速划过时分割线闪蓝。
   视觉由样式表里的 ``QSplitterHandle[splitterHot="true"]`` 规则决定，
   本模块只负责属性的时序。

设计约束：
- 同一窗口内连续移动复用分隔条的命中区域，布局变化或按下时重新取几何；
- 不改 QSplitter 的既有拖拽：非角点区域一律放行，由 handle 自己处理；
- 不 import 任何窗口/容器类，纯 Qt 实现，插件侧同样可用。
"""

from typing import Dict, List, Optional, Tuple

from PyQt5.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QCursor
from PyQt5.QtWidgets import QApplication, QScrollBar, QSplitter, QSplitterHandle, QStyle, QStyleOptionSlider, QWidget

# 点亮判定的样式表属性名（样式表作者用 QSplitterHandle[splitterHot="true"]）
PROP_HOT = "splitterHot"

# 应用级过滤器会收到每次绘制、布局和计时事件，先排除无需检查控件类型的事件。
_CORNER_EVENTS = frozenset(
    {
        QEvent.Type.ChildAdded,
        QEvent.Type.ChildRemoved,
        QEvent.Type.Enter,
        QEvent.Type.Leave,
        QEvent.Type.MouseMove,
        QEvent.Type.MouseButtonPress,
        QEvent.Type.MouseButtonRelease,
    }
)

# 任一祖先移动都会改变全局坐标，包括停靠面板、滚动容器和窗口本身。
_GEOMETRY_EVENTS = frozenset((QEvent.Move, QEvent.Resize, QEvent.Show, QEvent.Hide, QEvent.ParentChange))

# _find_corner 的返回：(handle_a, 索引_a, splitter_a, handle_b, 索引_b, splitter_b)
Corner = Tuple[QSplitterHandle, int, QSplitter, QSplitterHandle, int, QSplitter]


def _handle_rect(handle: QSplitterHandle) -> QRect:
    """handle 的全局矩形（mapToGlobal + size）"""
    return QRect(handle.mapToGlobal(QPoint(0, 0)), handle.size())


def _min_extent(widget: QWidget, orientation: Qt.Orientation) -> int:
    """窗格在该轴上的最小尺寸（与 QSplitter 的窗格下限同口径）

    QSplitter 取窗格下限时：显式 minimumSize 在该轴 > 0 就直接采用该值，
    否则才回落到 minimumSizeHint。不能无条件把 hint 算进来——「显式锁
    1px」的窗格（如 _chat_frame.setMinimumSize(1, 1)）会被内容 hint 重新
    钳死：多标签页时 QStackedWidget 的 minimumSizeHint 取所有页最大值，
    数据一多就把 hints 顶到接近窗口宽，角点拖动被钳得拖不动。
    """
    if widget is None or widget.isHidden():
        return 0
    explicit = widget.minimumSize()
    if orientation == Qt.Horizontal:
        if explicit.width() > 0:
            return explicit.width()
        return max(0, widget.minimumSizeHint().width())
    if explicit.height() > 0:
        return explicit.height()
    return max(0, widget.minimumSizeHint().height())


def _has_splitter_ancestor(widget: QWidget, depth: int = 8) -> bool:
    """控件是否位于某个 splitter 子树内（鼠标事件才有角点意义）"""
    current = widget
    for _ in range(depth):
        if isinstance(current, QSplitter):
            return True
        current = current.parentWidget() if current is not None else None
        if current is None:
            return False
    return False


def _on_scrollbar_thumb(bar: QScrollBar, pos: QPoint) -> bool:
    """按当前样式和滚动位置判断滑块，含 Qt 自己创建的滚动条。"""
    if not bar.isEnabled() or bar.maximum() <= bar.minimum():
        return False
    # QScrollArea 的原生滚动条不允许从 Python 调用受保护的 initStyleOption。
    option = QStyleOptionSlider()
    option.initFrom(bar)
    option.orientation = bar.orientation()
    option.minimum, option.maximum = bar.minimum(), bar.maximum()
    option.pageStep, option.singleStep = bar.pageStep(), bar.singleStep()
    option.sliderPosition, option.sliderValue = bar.sliderPosition(), bar.value()
    option.upsideDown = bar.invertedAppearance()
    if bar.orientation() == Qt.Horizontal:
        option.state |= QStyle.State_Horizontal
    thumb = bar.style().subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarSlider, bar)
    return thumb.contains(pos)


class SplitterCornerController(QObject):
    """全局角点拖动 + handle 延迟高亮控制器（每进程一个）"""

    dragStarted = pyqtSignal(QSplitter)
    dragFinished = pyqtSignal(object)  # 所属窗口，覆盖单轴和交点拖动
    cornerDragChanged = pyqtSignal(object, bool)  # 横向分栏，是否正在联动

    HOVER_DELAY_MS = 140
    HIT_PAD = 5  # 角点命中方块的外扩（像素）
    EDGE_PAD = 10  # 两条线端点相距多远仍算「相邻」（容器留白）
    NEAR_PAD = 24  # 交点落在另一条线范围外的最大容忍（超过即平行错开，不组角点）

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._app = QApplication.instance()
        self._drag: Optional[Dict] = None
        self._pending_handle: Optional[QSplitterHandle] = None
        self._hot_handle: Optional[QSplitterHandle] = None
        self._cursor_widget: Optional[QWidget] = None
        self._cursor_shape: Optional[Qt.CursorShape] = None
        self._previous_cursor: Optional[QCursor] = None
        self._handle_zones = None
        self._splitter_cache: Optional[Tuple[QWidget, List[QSplitter]]] = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self.HOVER_DELAY_MS)
        self._timer.timeout.connect(self._flush_hot)
        if self._app is not None:
            from ..utils.ui_event_guard import observe_events

            events = _CORNER_EVENTS | _GEOMETRY_EVENTS | {QEvent.Type.UngrabMouse, QEvent.Type.WindowDeactivate}
            self._unsubscribe = observe_events(self._app, events, self)

    # ── 生命周期 ──

    def stop(self) -> None:
        """卸载（窗口销毁 / 插件热重载）"""
        self._timer.stop()
        self._end_drag()
        self._restore_cursor()
        self._pending_handle = None
        if self._hot_handle is not None:
            self._set_hot(self._hot_handle, False)
            self._hot_handle = None
        self._splitter_cache = None
        self._handle_zones = None
        if self._app is not None:
            if hasattr(self, "_unsubscribe"):
                self._unsubscribe()
            else:
                try:
                    self._app.removeEventFilter(self)
                except RuntimeError:
                    pass
            self._app = None

    # ── 事件入口 ──

    def eventFilter(self, obj, event):  # noqa: N802 (Qt 命名)
        # 关闭或热重载时，Qt 的全局过滤器可能比 Python 实例状态多存活一轮。
        if getattr(self, "_app", None) is None:
            return False
        et = event.type()
        if et not in _CORNER_EVENTS:
            if self._handle_zones is not None and et in _GEOMETRY_EVENTS:
                self._handle_zones = None
            if self._drag is not None and et in (QEvent.UngrabMouse, QEvent.WindowDeactivate, QEvent.Hide):
                if obj is self._drag["grab"] or obj is self._drag["window"]:
                    self._end_drag()
            return False

        # 拖动中：全局接管鼠标（grabMouse 保证事件都落到抓取控件上）
        if self._drag is not None:
            if et == QEvent.MouseMove:
                self._drag_to(event.globalPos())
                return True
            if et == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                self._end_drag(keep_hover=True)
                return True
            if et in (QEvent.Enter, QEvent.Leave):
                return False  # 拖动期间两个把手保持高亮，松开时统一恢复。

        if et == QEvent.ChildAdded or et == QEvent.ChildRemoved:
            # 子控件增减会让 splitter 缓存失真（工作台 / 卡片随页面创建销毁）
            if self._splitter_cache is not None:
                self._splitter_cache = None
                self._handle_zones = None
            return False

        if not isinstance(obj, QWidget):
            return False

        if isinstance(obj, QScrollBar) and et in (QEvent.MouseMove, QEvent.MouseButtonPress):
            # 滑块归滚动条，空轨道和分栏交点重叠的部分仍可双向调宽。
            if obj.isSliderDown() or _on_scrollbar_thumb(obj, event.pos()):
                self._restore_cursor()
                return False
            if et == QEvent.MouseButtonPress:
                if event.button() == Qt.LeftButton and self._begin_drag(obj, event.globalPos()):
                    return True
                if self._cursor_widget is not None:
                    self._restore_cursor()
                return False
            self._sync_cursor(obj, event.globalPos())
            return False

        if et == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton and isinstance(obj, QSplitterHandle):
            self.dragFinished.emit(obj.window())
        elif et == QEvent.Enter and isinstance(obj, QSplitterHandle):
            self._pending_handle = obj
            self._timer.start()
        elif et == QEvent.Leave:
            if obj is self._cursor_widget and self._drag is None:
                self._restore_cursor()
            if isinstance(obj, QSplitterHandle):
                self._on_leave(obj)
        elif et == QEvent.MouseMove:
            is_handle = isinstance(obj, QSplitterHandle)
            if is_handle or _has_splitter_ancestor(obj):
                # Enter 事件在部分窗口类型上会丢（合成器/浮层），用移动事件兼作兜底
                if is_handle:
                    self._ensure_pending(obj)
                self._sync_cursor(obj, event.globalPos())
        elif et == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            if self._begin_drag(obj, event.globalPos()):
                return True
            if isinstance(obj, QSplitterHandle):
                self.dragStarted.emit(obj.splitter())
        return False

    # ── 延迟高亮 ──

    def _on_leave(self, handle: QSplitterHandle) -> None:
        if self._pending_handle is handle:
            self._timer.stop()
            self._pending_handle = None
        if self._hot_handle is handle:
            self._set_hot(handle, False)
            self._hot_handle = None

    def _ensure_pending(self, handle: QSplitterHandle) -> None:
        """鼠标已在 handle 上但未进入 pending/hot 态时补启动延迟计时"""
        if handle is self._hot_handle or handle is self._pending_handle:
            return
        if self._hot_handle is not None:
            self._set_hot(self._hot_handle, False)
            self._hot_handle = None
        self._pending_handle = handle
        self._timer.start()

    def _flush_hot(self) -> None:
        handle = self._pending_handle
        self._pending_handle = None
        if handle is None:
            return
        try:
            rect = QRect(handle.mapToGlobal(QPoint(0, 0)), handle.size())
        except RuntimeError:
            return
        # macOS 上 underMouse() 在部分窗口类型下不可靠，改按光标位置判定
        if not rect.contains(QCursor.pos()):
            return
        self._set_hot(handle, True)
        self._hot_handle = handle

    def _set_hot(self, handle: QSplitterHandle, hot: bool) -> None:
        """切换 splitterHot 属性并触发样式重算（样式表按属性选择器上色）"""
        try:
            if bool(handle.property(PROP_HOT)) == bool(hot):
                return
            handle.setProperty(PROP_HOT, bool(hot))
            style = handle.style()
            style.unpolish(handle)
            style.polish(handle)
            handle.update()
        except RuntimeError:
            pass  # C++ 对象已销毁

    # ── 角点检测 ──

    def _splitters_for_window(self, window: QWidget) -> List[QSplitter]:
        """同一顶层窗口内的全部 splitter（子控件增减时失效）"""
        cache = self._splitter_cache
        if cache is not None and cache[0] is window:
            return cache[1]
        splitters = window.findChildren(QSplitter) if window is not None else []
        self._handle_zones = None
        self._splitter_cache = (window, splitters)
        return splitters

    def _measure_handles(self, window, splitters):
        """按 Qt 控件顺序记录窄轴命中区。只缓存当前窗口，不预先展开所有交点组合。"""
        zones = []
        for splitter in splitters:
            try:
                if not splitter.isVisible() or splitter.window() is not window:
                    continue
                axis = 0 if splitter.orientation() == Qt.Horizontal else 1
                for idx in range(1, splitter.count()):
                    handle = splitter.handle(idx)
                    if handle is None or not handle.isVisible():
                        continue
                    rect = _handle_rect(handle)
                    center = rect.center().x() if axis == 0 else rect.center().y()
                    extent = rect.width() if axis == 0 else rect.height()
                    margin = max(self.NEAR_PAD, extent / 2) + self.HIT_PAD
                    zones.append((axis, center - margin, center + margin, rect, handle, idx, splitter))
            except RuntimeError:
                continue
        return zones

    def _find_corner(self, window: QWidget, global_pos: QPoint) -> Optional[Corner]:
        """global_pos 命中的角点（两条正交 handle 的交叉/相邻处）"""
        if window is None:
            return None
        splitters = self._splitters_for_window(window)
        if len(splitters) < 2:
            return None
        if self._handle_zones is None:
            self._handle_zones = self._measure_handles(window, splitters)
        pos = global_pos.x(), global_pos.y()
        candidates = [zone for zone in self._handle_zones if zone[1] <= pos[zone[0]] <= zone[2]]
        for i, (axis, _, _, ra, ha, ia, a) in enumerate(candidates):
            for other_axis, _, _, rb, hb, ib, b in candidates[i + 1 :]:
                if axis == other_axis:
                    continue
                vertical, horizontal = (ra, rb) if axis == 0 else (rb, ra)
                if self._hit(vertical, horizontal, global_pos):
                    return ha, ia, a, hb, ib, b
        return None

    def _hit(self, vertical_rect: QRect, horizontal_rect: QRect, global_pos: QPoint) -> bool:
        """相邻分隔条的可拖区域包括两端之间的留白。"""
        # 交点必须落在两条线的可视范围内（±NEAR_PAD），排除两条平行错开的线
        if not (
            vertical_rect.top() - self.NEAR_PAD
            <= horizontal_rect.center().y()
            <= vertical_rect.bottom() + self.NEAR_PAD
        ):
            return False
        if not (
            horizontal_rect.left() - self.NEAR_PAD
            <= vertical_rect.center().x()
            <= horizontal_rect.right() + self.NEAR_PAD
        ):
            return False
        # 水平方向的允许距离：竖线到横线最近端点的间距（容器留白）
        center_x = vertical_rect.center().x()
        if horizontal_rect.left() > center_x:
            gap_x = horizontal_rect.left() - center_x
        elif center_x > horizontal_rect.right():
            gap_x = center_x - horizontal_rect.right()
        else:
            gap_x = 0
        # 垂直方向同理（横线到竖线最近端点）
        center_y = horizontal_rect.center().y()
        if vertical_rect.top() > center_y:
            gap_y = vertical_rect.top() - center_y
        elif center_y > vertical_rect.bottom():
            gap_y = center_y - vertical_rect.bottom()
        else:
            gap_y = 0
        limit_x = max(vertical_rect.width() / 2.0, gap_x) + self.HIT_PAD
        limit_y = max(horizontal_rect.height() / 2.0, gap_y) + self.HIT_PAD
        return abs(global_pos.x() - center_x) <= limit_x and abs(global_pos.y() - center_y) <= limit_y

    def _corner_cursor(self, corner: Corner) -> Qt.CursorShape:
        """角点的对角光标方向：与 VSCode 的 nwse / nesw 同语义

        竖线与横线的相对位置决定拖拽时两条线的运动方向：
        竖线在左、横线在上（或反之）→ NWSE，否则 NESW。
        """
        handle_a, _, splitter_a, handle_b, _, _ = corner
        rect_a = _handle_rect(handle_a)
        rect_b = _handle_rect(handle_b)
        if splitter_a.orientation() == Qt.Horizontal:
            vertical_rect, horizontal_rect = rect_a, rect_b
        else:
            vertical_rect, horizontal_rect = rect_b, rect_a
        left_side = vertical_rect.center().x() <= horizontal_rect.center().x()
        top_side = vertical_rect.center().y() <= horizontal_rect.center().y()
        return Qt.SizeFDiagCursor if left_side == top_side else Qt.SizeBDiagCursor

    def _sync_cursor(self, obj: QWidget, global_pos: QPoint) -> None:
        """角点用对角光标；离开角点把光标还给原控件"""
        try:
            corner = self._find_corner(obj.window(), global_pos)
        except RuntimeError:
            corner = None
        if corner is None:
            if self._cursor_widget is not None:
                self._restore_cursor()
            return
        try:
            shape = self._corner_cursor(corner)
        except RuntimeError:
            return
        if obj is self._cursor_widget and shape == self._cursor_shape:
            return
        self._restore_cursor()
        try:
            self._previous_cursor = obj.cursor() if obj.testAttribute(Qt.WA_SetCursor) else None
            obj.setCursor(shape)
            self._cursor_widget = obj
            self._cursor_shape = shape
        except RuntimeError:
            pass

    def _restore_cursor(self) -> None:
        widget = self._cursor_widget
        previous, self._previous_cursor = self._previous_cursor, None
        self._cursor_widget = None
        shape, self._cursor_shape = self._cursor_shape, None
        if widget is None:
            return
        try:
            if widget.cursor().shape() != shape:
                return  # 插件已接管光标。
            if previous is not None:
                widget.setCursor(previous)
            else:
                widget.unsetCursor()
        except RuntimeError:
            pass

    # ── 角点拖动 ──

    def _begin_drag(self, obj: QWidget, global_pos: QPoint) -> bool:
        # 按下时再核对一次，避免窗口管理器尚未投递移动事件时误抢普通点击。
        self._handle_zones = None
        try:
            corner = self._find_corner(obj.window(), global_pos)
        except RuntimeError:
            return False
        if corner is None:
            return False
        try:
            handle_a, idx_a, splitter_a, handle_b, idx_b, splitter_b = corner
            if splitter_a.orientation() == Qt.Horizontal:
                horizontal, h_idx = splitter_a, idx_a
                vertical, v_idx = splitter_b, idx_b
            else:
                horizontal, h_idx = splitter_b, idx_b
                vertical, v_idx = splitter_a, idx_a
            # 先让停靠区完成展开，再记录双轴拖动的基准尺寸。
            self.dragStarted.emit(horizontal)
            self.dragStarted.emit(vertical)
            self._drag = {
                "grab": obj,
                "window": obj.window(),
                "handle_a": handle_a,
                "handle_b": handle_b,
                "origin": global_pos,
                "h_sp": horizontal,
                "h_idx": h_idx,
                "h_sizes": list(horizontal.sizes()),
                "v_sp": vertical,
                "v_idx": v_idx,
                "v_sizes": list(vertical.sizes()),
            }
            obj.grabMouse()
        except RuntimeError:
            self._drag = None
            return False
        self.cornerDragChanged.emit(horizontal, True)
        # 拖动期间两条分割线一起点亮（用户能看到正在联动哪两条）
        self._timer.stop()
        self._pending_handle = None
        if self._hot_handle is not None and self._hot_handle not in (handle_a, handle_b):
            self._set_hot(self._hot_handle, False)
        self._hot_handle = None
        self._set_hot(handle_a, True)
        self._set_hot(handle_b, True)
        return True

    def _drag_to(self, global_pos: QPoint) -> None:
        drag = self._drag
        if drag is None:
            return
        delta = global_pos - drag["origin"]
        try:
            self._shift_pair(drag["h_sp"], drag["h_idx"], drag["h_sizes"], delta.x())
            self._shift_pair(drag["v_sp"], drag["v_idx"], drag["v_sizes"], delta.y())
        except RuntimeError:
            self._end_drag()

    @staticmethod
    def _shift_pair(splitter: QSplitter, index: int, base_sizes: List[int], delta: int) -> None:
        """平移 handle(index) 的两侧窗格（窗格 = index-1 与 index），以拖动起始尺寸为基准"""
        if index <= 0 or index >= splitter.count():
            return
        total = base_sizes[index - 1] + base_sizes[index]
        if total <= 0:
            return
        orientation = splitter.orientation()
        min1 = _min_extent(splitter.widget(index - 1), orientation)
        min2 = _min_extent(splitter.widget(index), orientation)
        upper = max(min1, total - min2)
        target = min(max(base_sizes[index - 1] + delta, min1), upper)
        if target == splitter.sizes()[index - 1]:
            return
        if orientation == Qt.Vertical and splitter.count() == 2:
            # 下槽位与普通拖动共用 Qt 的 splitterMoved 记忆路径。setSizes 不发
            # 该信号，下一轮布局会按交点拖动前的记忆高度回弹。
            splitter.moveSplitter(splitter.contentsRect().top() + target, index)
            return
        sizes = list(base_sizes)
        sizes[index - 1] = target
        sizes[index] = total - target
        splitter.setSizes(sizes)

    def _end_drag(self, *, keep_hover=False) -> None:
        drag = self._drag
        if drag is None:
            return
        self._drag = None
        self.cornerDragChanged.emit(drag["h_sp"], False)
        self.dragFinished.emit(drag["window"])
        grab = drag.get("grab")
        try:
            if grab is not None:
                grab.releaseMouse()
        except RuntimeError:
            pass
        for handle in (drag["handle_a"], drag["handle_b"]):
            try:
                if keep_hover and self._hot_handle is None and handle.underMouse():
                    self._hot_handle = handle
                else:
                    self._set_hot(handle, False)
            except RuntimeError:
                pass
        self._restore_cursor()
