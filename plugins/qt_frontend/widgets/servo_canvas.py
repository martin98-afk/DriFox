"""让共享画布只给视口附近的聊天卡片分配像素区域。"""

from collections.abc import MutableMapping
from time import monotonic
from weakref import WeakKeyDictionary, WeakSet, ref

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QPoint, QTimer
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QAbstractScrollArea, QApplication


class _SnapshotBudget(MutableMapping[QObject, int]):
    """停放、解码和回收都只结算这一页的差额，不逐页复制并扫描全局弱表。"""

    def __init__(self):
        self._costs: dict[ref[QObject], int] = {}
        self._total = 0

        # 所有弱引用共享一个回调，不为每张历史卡保留绑定方法。
        def expire(key, handle=ref(self)):
            if (budget := handle()) is not None:
                budget._total -= budget._costs.pop(key, 0)

        self._expire = expire

    def fits(self, owner, size):
        return self._total + size - self._costs.get(ref(owner), 0) <= _CACHE_BYTES

    def __contains__(self, owner):
        return ref(owner) in self._costs

    def __setitem__(self, owner, size):
        key = ref(owner, self._expire)
        self._total += size - self._costs.get(key, 0)
        self._costs[key] = size

    def __getitem__(self, owner):
        return self._costs[ref(owner)]

    def __delitem__(self, owner):
        size = self._costs.pop(ref(owner))
        self._total -= size

    def __len__(self):
        return len(self._costs)

    def __iter__(self):
        for key in tuple(self._costs):
            if (owner := key()) is not None:
                yield owner


# 只复用 Qt 已经持有的成品帧，按进程计量。长绘制带和未落定帧不占用缓存。
_CACHE_BYTES = 64 * 1024 * 1024
_SNAPSHOTS = _SnapshotBudget()


class _ScrollWatch(QObject):
    """每个滚动区只观察一次内容移动。已有快照的页面等停滚再计算位置。"""

    def __init__(self, area, body):
        super().__init__(body)
        self.members = WeakSet()
        # 已归还映射且未解码的页面不参与滚动回收。停滚后仍对全体校验一次。
        self.resident = WeakSet()
        self.reused_images = 0
        self.reused_bytes = 0
        self.prepared_images = 0
        self.row_jobs = self.row_hits = 0
        self._lead = None
        self._edge = None
        self.decoded = WeakSet()
        self.sparse = False
        self._position = body.y()
        self._viewport = area.viewport()
        # 已有完整图的停放页会在 paintEvent 按需解码。移动事件只需定位无图页。
        self.uncovered = WeakSet()
        self.pending = WeakKeyDictionary()
        self.inflight = WeakSet()
        self._wave = QTimer(self)
        self._wave.setSingleShot(True)
        self._wave.timeout.connect(self._advance)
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
            if self._lead is not None:
                if event.type() == QEvent.Move and obj is self.parent():
                    self._predict(obj, event.oldPos().y() - obj.y())
                else:
                    self._lead.stop()
                    self._edge = None
            if (
                self.sparse and event.type() == QEvent.Move and obj is self.parent()
                and not sip.isdeleted(self._viewport)
                and abs(obj.y() - self._position) >= max(1, self._viewport.height())
            ):
                # 一次大跳或累计移动一屏都只安排一个回收任务，不在滚动事件栈内改布局。
                self._position = obj.y()
                self._sweep.start(0)
            candidates = self.members if event.type() == QEvent.Resize else self.uncovered
            for member in candidates:
                if not sip.isdeleted(member) and member._parked:
                    member.schedule()
        return False

    def enable_lead(self):
        if self._lead is None:
            self._lead = QTimer(self)
            self._lead.setSingleShot(True)
            self._lead.timeout.connect(self._prepare_edge)

    def _predict(self, body, delta):
        # 只在曝光边界离开上一张已知卡片时搜索。跨屏跳转与反向输入撤销旧任务。
        if sip.isdeleted(self._viewport):
            return
        height = self._viewport.height()
        if not 0 < abs(delta) < height:
            self._edge = None
            self._lead.stop()
            return
        y = (height - 1 if delta > 0 else 0) - body.y() + delta
        if self._edge is not None:
            above, below, forward = self._edge
            if forward == (delta > 0) and above <= y <= below:
                return
        self._lead.stop()
        self._edge = None
        self._direction = delta > 0
        self._row = y
        self._lead.start(1)

    def _prepare_edge(self):
        body = self.parent()
        if body is None or not body.isVisible() or not self._idle.isActive():
            return
        node = body.childAt(body.width() // 2, self._row)
        while node is not None and node is not body:
            view = node.__dict__.get("viewer", node)
            control = getattr(view, "_canvas_visibility", None)
            if isinstance(control, CanvasVisibility) and not sip.isdeleted(control) and control._scroll is self:
                if sip.isdeleted(view) or not body.isAncestorOf(view) or not view.isVisible():
                    return
                top = view.mapTo(body, QPoint()).y()
                self._edge = (top, top + view.height() - 1, self._direction)
                if (
                    control._parked and control._frozen is not None and control in _SNAPSHOTS
                    and view.__dict__.get("_scene_rows") and view.__dict__.get("_compact_canvas")
                    and view._image.isNull() and not view._streaming and not view._has_charts
                    and (view.__dict__.get("_compact_lines") or control._frozen.matches(view))
                ):
                    control.thaw(view, spare_only=True)
                return
            node = node.parentWidget()

    def _advance(self):
        # 每批下发一屏左右的离屏成品帧。已曝光、变宽或转入流式的卡随时可以抢先。
        # 上一批正常由成品帧推进。超时只解除等待，迟到的帧仍需校验。
        for member in list(self.inflight):
            if not sip.isdeleted(member):
                member.schedule()
        self.inflight.clear()
        pixels = 0
        for member in list(self.pending):
            self.pending.pop(member, None)
            view = member._view()
            if view is None or sip.isdeleted(view) or member._scroll is not self or view._frames_paused:
                continue
            if (
                pixels and view.__dict__.get("_incremental_canvas")
                and pixels + view.width() * view.height() > self.parent().width() * member._viewport.height()
            ):
                # 额度在发出下一次扩容前核算，第一张超宽页始终能独立前进。
                self.pending[member] = True
                break
            member.allocated = True
            if view.__dict__.get("_sparse_canvas"):
                self.inflight.add(member)
            view._resize_page()
            pixels += view.width() * view.height()
            if pixels >= self.parent().width() * member._viewport.height():
                break
        if self.inflight:
            self._wave.start(120)
        elif self.pending:
            self._wave.start(32)

    def complete(self, member):
        if member in self.inflight:
            self.inflight.discard(member)
            if not self.inflight:
                self._wave.stop()
                if self.pending:
                    self._wave.start(0)

    def page_resumed(self):
        # 全程命中快照时，保留起点的一屏预取，反向滚回不必重建。
        if self._idle.isActive() and not self._sweep.isActive():
            self._sweep.start(240)

    def recycle_image(self, frame):
        """在下一张原图曝光时移交已经滚远的像素，绝不占用额外常驻缓存。"""
        from .history_scene import RasterScene

        if not isinstance(frame.data, RasterScene):
            return None
        for member in tuple(self.decoded):
            if sip.isdeleted(member) or not member._parked or not member._decoded:
                continue
            old = member._decoded[1]
            if (
                old.size != frame.size or old.ratio != frame.ratio or old.style != frame.style
                or old.image_format != frame.image_format or not isinstance(old.data, RasterScene)
            ):
                continue
            image = member._release_decoded(transfer=True)
            if image is not None:
                self.reused_images += 1
                self.reused_bytes += sum(
                    (b - a) * image.bytesPerLine() for (a, b, strip), entry in zip(frame.data.commands, old.data.commands)
                    if entry == (a, b, strip)
                )
                return image, old.data
        return None

    def _trim(self):
        # 持续滚动时也回收已远离视口的画布，避免长会话一路唤醒到末尾。
        for member in list(self.resident if self.sparse else self.members):
            if not sip.isdeleted(member):
                if not member._parked:
                    member._sync(settled=True)
                elif member._decoded is not None:
                    member._release_decoded()

    def close_opening(self, gate):
        opening = self.__dict__.get("_opening")
        if not opening or opening[0]() is not gate or opening[1] != gate.session_id or gate.is_waiting:
            return
        self._idle.stop()
        self._settled()

    def _settled(self):
        # 首屏切换期间的安静间隔不代表用户停滚。避免在揭示前缩回画布、首轮输入再扩容。
        if opening := self.__dict__.pop("_opening", None):
            handle, session = opening
            gate = handle()
            if gate is not None and not sip.isdeleted(gate) and gate.session_id == session and gate.is_waiting:
                self._opening = opening
                self._idle.start(90)
                return
        self._sweep.stop()
        self._edge = None
        if self._lead is not None:
            self._lead.stop()
        self._position = self.parent().y()
        self._checked_mix = self._mixed_rows = False
        if encoder := self.__dict__.pop("encoder", None):
            self.row_hits += encoder.hits
        self.__dict__.pop("_frame_cost", None)
        retry = False
        for member in list(self.members):
            if not sip.isdeleted(member):
                # 输入停顿不代表网页已换帧。此时停放或改尺寸会作废在途的第一张正文。
                view = member._view()
                if (
                    view is not None and not sip.isdeleted(view) and view.__dict__.get("_reserve_rows")
                    and view.__dict__.get("_history_frame_verified") is False
                    and (page := view.__dict__.get("_page")) is not None
                    and (cover := page.__dict__.get("_history_cover")) is not None
                    and monotonic() - cover._started < 0.5
                ):
                    retry = True
                    continue
                member._sync(settled=True)
                # 停滚后批量归还纯正文画布的多余行，避免跨会话保留预绘容量。
                view = member._view()
                if view is not None and not sip.isdeleted(view):
                    if cleanup := view.__dict__.pop("_history_cleanup", None):
                        view.page().runJavaScript(cleanup)
                    view.__dict__.pop("_opening_exact", None)
                    if view.__dict__.pop("_reserve_rows", None):
                        view._resize_page()
        if retry:
            self._idle.start(90)


class CanvasVisibility(QObject):
    """区分滚出视口和显式隐藏，避免恢复已归还复用池的页面。"""

    def __init__(self, view):
        super().__init__(view)
        self._view = ref(view)
        self.allocated = False
        self._scroll = None
        self._watched = []
        self._card = None
        self._viewport = None
        self._parked = False
        self._frozen = self._decoded = None
        self._awaiting_generation = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._sync)
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self._settled)

    def _settled(self):
        self._sync(settled=True)

    def detach(self):
        self._clear_loan()
        self._timer.stop()
        self._idle.stop()
        self._awaiting_generation = None
        self._frozen = self._decoded = None
        self._release_transient_frame()
        if _SNAPSHOTS.pop(self, 0) and (view := self._view()) is not None and not sip.isdeleted(view):
            view._image = QImage()
        for widget in self._watched:
            if not sip.isdeleted(widget):
                widget.removeEventFilter(self)
        if self._scroll is not None:
            if not sip.isdeleted(self._scroll):
                self._scroll.complete(self)
            self._scroll.pending.pop(self, None)
            self.allocated = False
            self._scroll.members.discard(self)
            self._scroll.resident.discard(self)
            self._scroll.decoded.discard(self)
            self._scroll.uncovered.discard(self)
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
                    self._scroll.resident.add(self)
                    if self._view().__dict__.get("_sparse_canvas") and self._view().__dict__.get("_compact_canvas"):
                        self._scroll.sparse = True
                        if self._view().__dict__.get("_scene_rows"):
                            self._scroll.enable_lead()
                    # 流式页面单独绘制，不能改写历史组的配对能力或消费它的就绪通知。
                    if self._view().__dict__.get("_shared_script_thread") and not self._view().__dict__.get(
                        "_separate_stream"
                    ):
                        body._servo_history_frames = True
                        body._session_replay = self._view().__dict__.get("_session_replay", False)
                        card = self._card() if self._card else None
                        initial = card.__dict__.pop("_initial_rows", None) if card is not None else None
                        if initial and body._session_replay:
                            # 仅在本次首屏使用。停滚或无输入时沿用原有归还路径。
                            rows, self._scroll._opening = initial
                            self._view()._reserve_rows = rows
                            if self._view().__dict__.get("_adaptive_rows"):
                                self._view()._opening_exact = True
                            self._scroll._mixed_rows = rows
                            self._scroll._checked_mix = True
                            self._scroll._idle.start(90)
                        body._adaptive_rows = self._view().__dict__.get("_adaptive_rows", False)
                        body._scene_rows = self._view().__dict__.get("_scene_rows", False)
                        body._session_rows = self._view().__dict__.get("_session_rows", False)
                        body._compact_lines = self._view().__dict__.get("_compact_lines", False)
                        body._servo_paired_surface = self._view().__dict__.get("_paired_surface", False)
                        body._scene_replay = self._view().__dict__.get("_scene_replay", False)
                        body._frame_budget = self._view().__dict__.get("_frame_budget", False)
                        body._retained_handoff = self._view().__dict__.get("_retained_handoff", False)
                        body._retained_frontier = self._view().__dict__.get("_retained_frontier", False)
                        body._sparse_canvas = self._view().__dict__.get("_sparse_canvas", False)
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
        if self.__dict__.get("_loan") and obj is self._view() and event.type() in (
            QEvent.FocusIn, QEvent.Enter, QEvent.StyleChange, QEvent.PaletteChange,
            QEvent.KeyPress, QEvent.Resize, QEvent.MouseButtonPress, QEvent.TouchBegin,
        ):
            self.resume()
        if event.type() in (QEvent.Move, QEvent.Resize, QEvent.Show):
            self.schedule()
        return False

    def schedule(self):
        if not self._timer.isActive():
            self._timer.start(0)

    def frame_arrived(self, view):
        watch = self._scroll
        if watch is None or sip.isdeleted(watch):
            return
        queued = self in watch.inflight
        if (not queued and self._awaiting_generation is None) or not self._matches_generation(view):
            return
        if self._awaiting_generation is not None:
            self._awaiting_generation = None
            if not queued:
                self.schedule()
        if queued:
            if view.__dict__.get("_incremental_canvas"):
                # 先排入归还，再通知下一批。接收帧的回调中不改变当前映射。
                QTimer.singleShot(0, self._finish_allocation)
            else:
                self.schedule()
                watch.complete(self)

    @staticmethod
    def _matches_generation(view):
        return (
            view._image_generation == view._frame_generation and view._last_resize
            and view._last_resize[:2] == (view._image.width(), view._image.height())
        )

    def _finish_allocation(self):
        watch = self._scroll
        if watch is None or sip.isdeleted(watch) or self not in watch.inflight:
            return
        view = self._view()
        if view is None or sip.isdeleted(view) or not self._matches_generation(view):
            return
        self._sync(settled=True)
        watch.complete(self)

    def defer_growth(self, view, width, height):
        watch = self._scroll
        if self.allocated or watch is None or sip.isdeleted(watch):
            return False
        last = view._last_resize
        if (
            last and last[0] == width and last[1] < height and last[2] == view.devicePixelRatioF()
            and view._full_card_height and view._is_js_ready and not view._streaming
            and not view._has_charts and not view._paint_y and view._band_pending is None
            and not view.__dict__.get("_exporting_image") and not view.__dict__.get("_image_export")
            and 0 < width * height * 4 <= 3 * 1024 * 1024 and view.isVisible()
            and self._viewport is not None and not sip.isdeleted(self._viewport)
            and self._viewport.isAncestorOf(view)
        ):
            y = view.mapTo(self._viewport, QPoint()).y()
            # 有完整成品回执的紧凑页只让实际曝光者抢占。进入视口立即解除等待。
            margin = 0 if view.__dict__.get("_incremental_canvas") else self._viewport.height()
            if y >= self._viewport.height() + margin or y + view.height() <= -margin:
                watch.pending[self] = True
                if not watch._wave.isActive():
                    watch._wave.start(0)
                return True
        if self in watch.pending:
            watch.pending.pop(self)
            self.allocated = True
        return False

    def lend_surface(self, active):
        """流式页借用同一表面的静态历史区域，原页面仍持有原图和 DOM。"""
        from .history_scene import can_reserve

        view = self._view()
        card = self._card() if self._card else None
        if (
            view is None or card is None or sip.isdeleted(view) or sip.isdeleted(card)
            or view is active or self._parked or view._frames_paused or not view.isVisible()
            or not view.__dict__.get("_scene_rows") or not view.__dict__.get("_paired_surface")
            or not view.__dict__.get("_history_frame_verified") or view._process is not active._process
            or view._paint_y or view._image_y or view._band_pending is not None
            or view._streaming or view._has_charts or view._error or view._resize_preview is not None
            or view.__dict__.get("_plane_active") or view.__dict__.get("_exporting_image")
            or view.__dict__.get("_image_export") or not view._is_js_ready
            or view._preserve_hidden_frame or QApplication.mouseButtons()
            or view.hasFocus() or view.underMouse() or card.underMouse() or view.page().selectedText()
            or view._image.devicePixelRatioF() != view.devicePixelRatioF()
            or not card.is_layout_height_settled() or not can_reserve(card.__dict__.get("_source_message") or {})
            or not self._can_cache_frame(view)
        ):
            return False
        self._loan = ref(active), view._image.cacheKey()
        active.destroyed.connect(self._end_loan)
        self._parked = True
        _SNAPSHOTS[self] = view._image.sizeInBytes()
        preserve = view._preserve_hidden_frame
        view._preserve_hidden_frame = True
        try:
            view.setFramesPaused(True)
        finally:
            view._preserve_hidden_frame = preserve
        return True

    def return_surface(self, active):
        loan = self.__dict__.get("_loan")
        if loan and loan[0]() is active:
            self._end_loan()

    def _end_loan(self):
        if self.__dict__.get("_loan"):
            self._clear_loan()
            self.schedule()

    def _clear_loan(self):
        loan = self.__dict__.pop("_loan", None)
        if loan and (active := loan[0]()) is not None and not sip.isdeleted(active):
            active.destroyed.disconnect(self._end_loan)

    def resume(self):
        self._clear_loan()
        view = self._view()
        if not self._parked or view is None or sip.isdeleted(view) or not view.isVisible():
            return
        self.thaw(view)
        self.__dict__.pop("_transient_frame_key", None)
        if self._decoded and self._scroll is not None:
            self._scroll.decoded.discard(self)
        self._decoded = None
        _SNAPSHOTS.pop(self, None)
        self._parked = False
        if self._scroll is not None and not sip.isdeleted(self._scroll):
            self._scroll.uncovered.discard(self)
            self._scroll.resident.add(self)
            self._scroll.page_resumed()
        view.setFramesPaused(False)
        view._sync_visible_band()

    def has_snapshot(self):
        return self in _SNAPSHOTS

    def thaw(self, view, *, spare_only=False):
        frozen, self._frozen = self._frozen, None
        if frozen is not None and view._image.isNull():
            recycled = None
            verified = bool(view.__dict__.get("_compact_lines") and frozen.matches(view))
            if spare_only and view.__dict__.get("_compact_lines") and not verified:
                self._frozen = frozen
                return
            if (
                view.__dict__.get("_adaptive_rows") and view.__dict__.get("_compact_canvas")
                and self._scroll is not None and not sip.isdeleted(self._scroll) and (verified or frozen.matches(view))
            ):
                recycled = self._scroll.recycle_image(frozen)
            if spare_only:
                if recycled is None:
                    self._frozen = frozen
                    return
                self._scroll.prepared_images += 1
            share = bool(view.__dict__.get("_quad_canvas") or view.__dict__.get("_incremental_canvas"))
            # 移交只改屏外原图引用，不运行事件循环。避免在同一次曝光重复求字体和几何。
            if verified:
                image = frozen.decode_verified(share_rows=share, recycled=recycled, immutable=True)
            else:
                image = frozen.decode(view, share_rows=share, recycled=recycled)
            if image is not None:
                view._image = image
                if (
                    self._parked and view.__dict__.get("_frame_budget")
                    and (not view.__dict__.get("_paired_surface") or view.__dict__.get("_incremental_canvas"))
                    and self._scroll is not None
                ):
                    # 停放页短暂曝光并未恢复网页。保留压缩源，滑过后不用再次编码。
                    if view.__dict__.get("_sparse_canvas"):
                        cost = image.sizeInBytes() + len(frozen.data)
                        if not _SNAPSHOTS.fits(self, cost):
                            # 当前图仍能立即显示，但不能再留作停放缓存。安排恢复真实页面。
                            self._transient_frame_key = image.cacheKey()
                            _SNAPSHOTS.pop(self, None)
                            self._scroll.uncovered.add(self)
                            self.schedule()
                            return
                        _SNAPSHOTS[self] = cost
                    self._decoded = (image.cacheKey(), frozen)
                    self._scroll.decoded.add(self)
                    self._scroll.resident.add(self)
                    self._scroll.page_resumed()
            else:
                _SNAPSHOTS.pop(self, None)
                if self._scroll is not None and self._parked:
                    self._scroll.uncovered.add(self)
                    self.schedule()

    def _release_transient_frame(self):
        # 预算已满时只借用解码图绘制当前页。快速划走或解绑时不能留下未计费的整图。
        key = self.__dict__.pop("_transient_frame_key", None)
        if key is not None:
            view = self._view()
            if view is not None and not sip.isdeleted(view) and view._image.cacheKey() == key:
                view._image = QImage()

    def _release_decoded(self, *, transfer=False):
        view = self._view()
        if view is None or sip.isdeleted(view) or self._decoded is None:
            return
        key, frozen = self._decoded
        if key != view._image.cacheKey() or self not in _SNAPSHOTS or not frozen.matches(view):
            if self._scroll is not None:
                self._scroll.decoded.discard(self)
            self._decoded = None
            return
        viewport = self._viewport
        if viewport is None or sip.isdeleted(viewport) or not viewport.isAncestorOf(view):
            return
        y = view.mapTo(viewport, QPoint()).y()
        height = viewport.height()
        margin = 0 if transfer else height
        if y >= height + margin or y + view.height() <= -margin:
            # 仅复制 Qt 的引用。外部有其它持有者时，写入 bits() 会先分离。
            image = QImage(view._image) if transfer else None
            self._decoded = None
            self._frozen = frozen
            view._image = QImage()
            if view.__dict__.get("_sparse_canvas"):
                _SNAPSHOTS[self] = len(frozen.data)
            if self._scroll is not None:
                self._scroll.resident.discard(self)
                self._scroll.decoded.discard(self)
            return image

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
            or (
                view.__dict__.get("_reserve_rows")
                and not (view.__dict__.get("_incremental_canvas") and view.__dict__.get("_history_frame_verified"))
            )
        ):
            return
        from .history_frame import HistoryFrame
        from .history_scene import scroll_encoder

        frozen = HistoryFrame(
            image, None, replay=view.__dict__.get("_scene_replay", False),
            incremental=view.__dict__.get("_incremental_canvas", False), workspace=scroll_encoder(view),
        )
        if len(frozen.data) < image.sizeInBytes() // 2:
            # 可按需解码的停放页按压缩源记账，短暂曝光时同时计入原图。
            if (
                view.__dict__.get("_sparse_canvas") and view.__dict__.get("_frame_budget")
                and (not view.__dict__.get("_paired_surface") or view.__dict__.get("_incremental_canvas"))
                and self._scroll is not None
            ):
                _SNAPSHOTS[self] = len(frozen.data)
            self._frozen = frozen
            view._image = QImage()

    @staticmethod
    def _snapshot_limit(view):
        # 历史交接与停放共同持有同一张已核验原图。两条路径必须认可相同的正文尺寸。
        if (
            view.__dict__.get("_sparse_canvas") and view.__dict__.get("_history_frame_verified")
            and not view.__dict__.get("_has_charts") and not view.__dict__.get("_image_y")
            and not view.__dict__.get("_paint_y") and not view.__dict__.get("_plane_active")
        ):
            from .history_frame import MAX_HISTORY_IMAGE_BYTES

            return MAX_HISTORY_IMAGE_BYTES
        return 3 * 1024 * 1024

    def _cacheable_rows(self, view, *, trim_reserved):
        image = view._image
        ratio = view.devicePixelRatioF()
        rows = round(view.height() * ratio)
        if (
            image.isNull()
            or image.devicePixelRatioF() != ratio
            or image.width() != round(view.width() * ratio)
            or view.__dict__.get("_history_frame_verified") is False
            or view._image_generation != view._frame_generation
        ):
            return 0
        # 停滚时按已验证的正文行核算预算。预判不改原图，真正停放时才剪掉预留尾行。
        if rows != image.height() and not (
            trim_reserved and 0 < rows < image.height()
            and view.__dict__.get("_retained_frontier") and view.__dict__.get("_reserve_rows")
            and view.__dict__.get("_history_frame_verified") and not view.__dict__.get("_has_charts")
            and not view.__dict__.get("_image_y") and not view.__dict__.get("_paint_y")
        ):
            return 0
        cost = rows * image.bytesPerLine()
        return rows if cost <= self._snapshot_limit(view) and _SNAPSHOTS.fits(self, cost) else 0

    def _can_cache_frame(self, view, *, trim_reserved=False):
        return bool(self._cacheable_rows(view, trim_reserved=trim_reserved))

    def _cache_frame(self, view):
        rows = self._cacheable_rows(view, trim_reserved=True)
        if not rows:
            return False
        image = view._image
        if rows != image.height():
            cropped = image.copy(0, 0, image.width(), rows)
            if cropped.isNull():
                return False
            view._image = cropped
        _SNAPSHOTS[self] = view._image.sizeInBytes()
        return True

    @staticmethod
    def _unused_slot(card, view):
        # 未开始的空回复没有正文高度可以落定。只让出离屏分区，不替换卡片或提交估高。
        return (
            view.__dict__.get("_sparse_canvas") and view.__dict__.get("_compact_canvas")
            and card.__dict__.get("_content_data") == [] and card.__dict__.get("_source_message") is None
            and not card.__dict__.get("_streaming") and not card.__dict__.get("_pending_content")
            and not card.__dict__.get("_pending_viewer_height") and not card.__dict__.get("_queued_height_batch")
            and not view.__dict__.get("_markdown_text") and not view.__dict__.get("_has_charts")
            and not view.__dict__.get("_render_deferred") and not view.__dict__.get("_lazy_markdown_cb")
            and getattr(view.__dict__.get("_page"), "_dom_text_len", -1) == 0
        )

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
        if loan := self.__dict__.get("_loan"):
            active = loan[0]()
            if (
                active is not None and not sip.isdeleted(active) and active._streaming and active.isVisible()
                and view._image.cacheKey() == loan[1] and not view.hasFocus() and not view.underMouse()
                and self in _SNAPSHOTS and not view._streaming and not view._has_charts
                and view._image.devicePixelRatioF() == (ratio := view.devicePixelRatioF())
                and view._image.width() == round(view.width() * ratio)
                and view._image.height() == round(view.height() * ratio)
            ):
                return
            self.resume()
            return
        y = view.mapTo(viewport, QPoint()).y()
        height = viewport.height()
        if self._scroll is not None and self in self._scroll.pending:
            margin = 0 if view.__dict__.get("_incremental_canvas") else height
            if y < height + margin and y + view.height() > -margin:
                view._resize_page()
            return
        # 提前一屏恢复，离开一屏半再回收，减少边界往返时的分配。
        margin = height if self._parked else height * 3 // 2
        far = y >= height + margin or y + view.height() <= -margin
        # 常驻卡片仅在原尺寸成品帧有额度时收回相邻页。长带、图表与无快照页保留预热距离。
        if (
            not far and height > 0 and (y >= height or y + view.height() <= 0)
            and view.__dict__.get("_retained_handoff")
            and (
                (view.__dict__.get("_compact_canvas") and not view.__dict__.get("_reserve_rows"))
                # 已落定的相邻历史页只在停滚后让出分区。滚回前沿用原图，避免跟随每次增高反复唤醒。
                or (
                    view.__dict__.get("_incremental_canvas") and view.__dict__.get("_paired_surface")
                    and view.__dict__.get("_is_history") and not view.__dict__.get("_reserve_rows")
                    and not view.__dict__.get("_paint_y") and not view.__dict__.get("_plane_active")
                    and (self._parked or (
                        settled and self._scroll is not None and not self._scroll._idle.isActive()
                        and self._matches_generation(view) and view._image.devicePixelRatioF() == view.devicePixelRatioF()
                        and not view._preserve_hidden_frame
                    ))
                )
                or (
                    view.__dict__.get("_incremental_canvas") and view.__dict__.get("_paired_surface")
                    and view.__dict__.get("_history_frame_verified") and settled and self._scroll is not None
                    and not self._scroll._idle.isActive() and view.__dict__.get("_reserve_rows")
                )
            )
            and not view.__dict__.get("_has_charts") and not view.__dict__.get("_image_y")
        ):
            far = self in _SNAPSHOTS if self._parked else self._can_cache_frame(
                view, trim_reserved=not view._preserve_hidden_frame
            )
        park = far and not (
            view._streaming
            or view._band_pending is not None
            or view.__dict__.get("_exporting_image")
            or view.__dict__.get("_image_export")
        )
        if park and self._parked:
            if "_transient_frame_key" in self.__dict__ and view._frames_paused and not view._preserve_hidden_frame:
                self._release_transient_frame()
            if settled and self._decoded is not None:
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
            if card is None or sip.isdeleted(card):
                return
            if not card.is_layout_height_settled() and not self._unused_slot(card, view):
                return
            # 已收到同代原尺寸帧的静态常驻卡直接让出物理分区，不等待下一批卡加载。
            if not settled and not (
                view.__dict__.get("_retained_frontier") and view.__dict__.get("_compact_canvas")
                and not view.__dict__.get("_has_charts") and not view.__dict__.get("_image_y")
                and not view.__dict__.get("_reserve_rows") and self._can_cache_frame(view)
            ):
                self._idle.start(120)
                return
            # 高度落定早于新映射首帧。此时停放会丢失唯一可复用的成品，快滚时被迫重建整张画布。
            if (
                view.__dict__.get("_settled_canvas") and view.__dict__.get("_compact_canvas")
                and not view.__dict__.get("_reserve_rows") and not view.__dict__.get("_has_charts")
                and self._scroll is not None and view._last_resize
                and not self._matches_generation(view)
                and view._last_resize[:2] == (
                    round(view.width() * view.devicePixelRatioF()), round(view.height() * view.devicePixelRatioF())
                )
            ):
                if self._awaiting_generation != view._frame_generation:
                    self._awaiting_generation = view._frame_generation
                    self._idle.start(120)
                    return
                if self._idle.isActive():
                    return
            self._awaiting_generation = None
            preserve = view._preserve_hidden_frame
            keep = preserve or self._cache_frame(view)
            if (
                not keep and view.__dict__.get("_sparse_canvas") and view.__dict__.get("_history_frame_verified")
                and not view._image.isNull() and self._scroll is not None and self._scroll._idle.isActive()
            ):
                # 旧映射还在交接或快照余额不足时，不在手势内清掉唯一的已验收图像。
                # 停滚的全量校验会重试，仍不合格的页面按原流程释放。
                return
            self._parked = True
            view._preserve_hidden_frame = keep
            try:
                view.setFramesPaused(True)
                self._freeze(view)
                if self._scroll is not None:
                    self._scroll.resident.discard(self)
                    if self not in _SNAPSHOTS:
                        self._scroll.uncovered.add(self)
            finally:
                view._preserve_hidden_frame = preserve
        elif not park and self._parked:
            self.thaw(view)
            # 快速滑过时直接显示完整原分辨率帧。停下或交互时再唤醒文档。
            if (
                self in _SNAPSHOTS
                and not settled
                and not view._streaming
                and view._image.devicePixelRatioF() == (ratio := view.devicePixelRatioF())
                and view._image.width() == round(view.width() * ratio)
                and view._image.height() == round(view.height() * ratio)
            ):
                self._idle.start(90)
                return
            self.resume()
