"""让共享画布只给视口附近的聊天卡片分配像素区域。"""

from weakref import WeakKeyDictionary, WeakSet, ref

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QPoint, QTimer
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QAbstractScrollArea

# 只复用 Qt 已经持有的成品帧，按进程计量。长绘制带和未落定帧不占用缓存。
_SNAPSHOTS = WeakKeyDictionary()
_CACHE_BYTES = 64 * 1024 * 1024


class _ScrollWatch(QObject):
    """每个滚动区只观察一次内容移动。已有快照的页面等停滚再计算位置。"""

    def __init__(self, area, body):
        super().__init__(body)
        self.members = WeakSet()
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self._settled)
        self._sweep = QTimer(self)
        self._sweep.setSingleShot(True)
        self._sweep.setInterval(240)
        self._sweep.timeout.connect(self._trim)
        body.installEventFilter(self)
        area.viewport().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Move, QEvent.Resize, QEvent.Show):
            self._idle.start(90)
            for member in self.members:
                if (
                    not sip.isdeleted(member)
                    and member._parked
                    and (member not in _SNAPSHOTS or event.type() == QEvent.Resize)
                ):
                    member.schedule()
        return False

    def page_resumed(self):
        # 全程命中快照时，保留起点的一屏预取，反向滚回不必重建。
        if self._idle.isActive() and not self._sweep.isActive():
            self._sweep.start()

    def _trim(self):
        # 持续滚动时也回收已远离视口的画布，避免长会话一路唤醒到末尾。
        for member in list(self.members):
            if not sip.isdeleted(member):
                if not member._parked:
                    member._sync(settled=True)
                elif member._decoded is not None:
                    member._release_decoded()

    def _settled(self):
        self._sweep.stop()
        self._checked_mix = self._mixed_rows = False
        self.__dict__.pop("_frame_cost", None)
        for member in list(self.members):
            if not sip.isdeleted(member):
                member._sync(settled=True)
                # 停滚后批量归还纯正文画布的多余行，避免跨会话保留预绘容量。
                view = member._view()
                if view is not None and not sip.isdeleted(view):
                    if cleanup := view.__dict__.pop("_history_cleanup", None):
                        view.page().runJavaScript(cleanup)
                    if view.__dict__.pop("_reserve_rows", None):
                        view._resize_page()


class CanvasVisibility(QObject):
    """区分滚出视口和显式隐藏，避免恢复已归还复用池的页面。"""

    def __init__(self, view):
        super().__init__(view)
        self._view = ref(view)
        self._scroll = None
        self._watched = []
        self._card = None
        self._viewport = None
        self._parked = False
        self._frozen = self._decoded = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._sync)
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self._settled)

    def _settled(self):
        self._sync(settled=True)

    def detach(self):
        self._timer.stop()
        self._idle.stop()
        self._frozen = self._decoded = None
        if _SNAPSHOTS.pop(self, 0) and (view := self._view()) is not None and not sip.isdeleted(view):
            view._image = QImage()
        for widget in self._watched:
            if not sip.isdeleted(widget):
                widget.removeEventFilter(self)
        if self._scroll is not None:
            self._scroll.members.discard(self)
            self._scroll = None
        self._watched.clear()
        self._viewport = None
        self._parked = False
        self._card = None

    def attach(self):
        self.detach()
        node = self._view()
        while node is not None:
            if hasattr(node, "is_layout_height_settled"):
                self._card = ref(node)
            if isinstance(node, QAbstractScrollArea):
                self._viewport = node.viewport()
                # QWidget 的直接父链以滚动内容和 viewport 结束。
                if len(self._watched) >= 2 and self._watched[-1] is self._viewport:
                    self._watched.pop()
                    body = self._watched.pop()
                    if not hasattr(body, "_servo_scroll_watch"):
                        body._servo_scroll_watch = _ScrollWatch(node, body)
                    self._scroll = body._servo_scroll_watch
                    self._scroll.members.add(self)
                    if self._view().__dict__.get("_shared_script_thread"):
                        body._servo_history_frames = True
                        body._servo_paired_surface = self._view().__dict__.get("_paired_surface", False)
                        body._scene_replay = self._view().__dict__.get("_scene_replay", False)
                        body._frame_budget = self._view().__dict__.get("_frame_budget", False)
                        body._retained_handoff = self._view().__dict__.get("_retained_handoff", False)
                        ready = body.__dict__.pop("_servo_seed_ready", None)
                        if ready and body._servo_paired_surface:
                            ready()
                break
            self._watched.append(node)
            node = node.parentWidget()
        if self._viewport is not None:
            for widget in self._watched:
                widget.installEventFilter(self)
            self.schedule()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Move, QEvent.Resize, QEvent.Show):
            self.schedule()
        return False

    def schedule(self):
        if not self._timer.isActive():
            self._timer.start(0)

    def resume(self):
        view = self._view()
        if not self._parked or view is None or sip.isdeleted(view) or not view.isVisible():
            return
        self.thaw(view)
        self._decoded = None
        _SNAPSHOTS.pop(self, None)
        self._parked = False
        if self._scroll is not None and not sip.isdeleted(self._scroll):
            self._scroll.page_resumed()
        view.setFramesPaused(False)
        view._sync_visible_band()

    def has_snapshot(self):
        return self in _SNAPSHOTS

    def thaw(self, view):
        frozen, self._frozen = self._frozen, None
        if frozen is not None and view._image.isNull():
            image = frozen.decode(view)
            if image is not None:
                view._image = image
                if (
                    self._parked and view.__dict__.get("_frame_budget")
                    and not view.__dict__.get("_paired_surface") and self._scroll is not None
                ):
                    # 停放页短暂曝光并未恢复网页。保留压缩源，滑过后不用再次编码。
                    self._decoded = (image.cacheKey(), frozen)
                    self._scroll.page_resumed()
            else:
                _SNAPSHOTS.pop(self, None)

    def _release_decoded(self):
        view = self._view()
        if view is None or sip.isdeleted(view) or self._decoded is None:
            return
        key, frozen = self._decoded
        if key != view._image.cacheKey() or self not in _SNAPSHOTS or not frozen.matches(view):
            self._decoded = None
            return
        viewport = self._viewport
        if viewport is None or sip.isdeleted(viewport) or not viewport.isAncestorOf(view):
            return
        y = view.mapTo(viewport, QPoint()).y()
        height = viewport.height()
        if y >= 2 * height or y + view.height() <= -height:
            self._decoded = None
            self._frozen = frozen
            view._image = QImage()

    def _freeze(self, view):
        image = view._image
        if (
            self not in _SNAPSHOTS
            # 紧凑画布仅在宿主支持按需提交时冻结。复用同一行带资源，不保留双份像素。
            or not (view.__dict__.get("_paired_surface") or view.__dict__.get("_frame_budget"))
            or not view.__dict__.get("_retained_scene")
            or image.format() not in (QImage.Format_RGBA8888_Premultiplied, QImage.Format_ARGB32_Premultiplied)
            or view.__dict__.get("_has_charts")
            or view.__dict__.get("_image_y")
            or not view.visibleRegion().isEmpty()
            or view.__dict__.get("_history_frame_verified") is False
            or view.__dict__.get("_reserve_rows")
        ):
            return
        from app.widgets.history_frame import HistoryFrame

        frozen = HistoryFrame(image, None, replay=view.__dict__.get("_scene_replay", False))
        if len(frozen.data) < image.sizeInBytes() // 2:
            # 仍按原始字节预留额度，即使所有停放页同时解压也不超出预算。
            self._frozen = frozen
            view._image = QImage()

    def _can_cache_frame(self, view):
        image = view._image
        ratio = view.devicePixelRatioF()
        if (
            image.isNull()
            or image.width() != round(view.width() * ratio)
            or image.height() != round(view.height() * ratio)
            or view.__dict__.get("_history_frame_verified") is False
            or view._image_generation != view._frame_generation
            or image.sizeInBytes() > 3 * 1024 * 1024
        ):
            return False
        if sum(_SNAPSHOTS.values()) + image.sizeInBytes() > _CACHE_BYTES:
            return False
        return True

    def _cache_frame(self, view):
        if not self._can_cache_frame(view):
            return False
        _SNAPSHOTS[self] = view._image.sizeInBytes()
        return True

    def _sync(self, settled=False):
        view = self._view()
        viewport = self._viewport
        if (
            view is None
            or sip.isdeleted(view)
            or viewport is None
            or sip.isdeleted(viewport)
            or not view._shared_canvas
            or not view.isVisible()
            or not viewport.isAncestorOf(view)
            or not view._is_js_ready
        ):
            return
        y = view.mapTo(viewport, QPoint()).y()
        height = viewport.height()
        # 提前一屏恢复，离开一屏半再回收，减少边界往返时的分配。
        margin = height if self._parked else height * 3 // 2
        far = y >= height + margin or y + view.height() <= -margin
        # 常驻卡片仅在原尺寸成品帧有额度时收回相邻页。长带、图表与无快照页保留预热距离。
        if (
            not far and height > 0 and (y >= height or y + view.height() <= 0)
            and view.__dict__.get("_retained_handoff") and view.__dict__.get("_compact_canvas")
            and not view.__dict__.get("_has_charts") and not view.__dict__.get("_image_y")
            and not view.__dict__.get("_reserve_rows")
        ):
            far = self in _SNAPSHOTS if self._parked else self._can_cache_frame(view)
        park = far and not (
            view._streaming
            or view._band_pending is not None
            or view.__dict__.get("_exporting_image")
            or view.__dict__.get("_image_export")
        )
        if park and settled and self._parked and self._decoded is not None:
            self._release_decoded()
        if park and not view._frames_paused:
            # 短正文正按同一个物理槽连续交接，中途停放会使整组几何失效。
            # 只保护有行数配额的活跃滚动，停下后仍按真实距离回收。
            if (
                view.__dict__.get("_frame_budget") and view.__dict__.get("_reserve_rows")
                and self._scroll is not None and self._scroll._idle.isActive()
                and self._scroll.__dict__.get("_mixed_rows")
            ):
                return
            # 高度是历史会话滚动锚点。骨架就绪与正文实际落高之间不能冻结。
            card = self._card() if self._card else None
            if card is None or sip.isdeleted(card) or not card.is_layout_height_settled():
                return
            if not settled:
                self._idle.start(120)
                return
            self._parked = True
            preserve = view._preserve_hidden_frame
            view._preserve_hidden_frame = preserve or self._cache_frame(view)
            try:
                view.setFramesPaused(True)
                self._freeze(view)
            finally:
                view._preserve_hidden_frame = preserve
        elif not park and self._parked:
            self.thaw(view)
            # 快速滑过时直接显示完整原分辨率帧。停下或交互时再唤醒文档。
            if (
                self in _SNAPSHOTS
                and not settled
                and not view._streaming
                and view._image.width() == round(view.width() * view.devicePixelRatioF())
                and view._image.height() == round(view.height() * view.devicePixelRatioF())
            ):
                self._idle.start(90)
                return
            self.resume()
