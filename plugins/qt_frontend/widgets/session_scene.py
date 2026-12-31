"""滚动期间，将已验收的静态消息交给会话内容区统一绘制。"""

import os
from collections import Counter, OrderedDict
from time import monotonic
from weakref import ref

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PyQt5.QtGui import QCursor, QImage, QPainter, QRegion
from PyQt5.QtWidgets import QApplication, QWidget

from .servo_features import history_frames_enabled
from .history_frame import MAX_HISTORY_IMAGE_BYTES, _style
from .history_scene import RasterScene, RowCache, can_reserve, scroll_encoder


class SceneStore:
    """按实际压缩行带计费。不同消息共享资源，指令和索引仍逐项计费。"""

    def __init__(self, budget=8 * 1024 * 1024):
        self.items = OrderedDict()
        self.users = Counter()
        self.used = 0
        self.budget = budget

    def drop(self, key):
        item = self.items.pop(key, None)
        if item is None:
            return
        self.used -= item.cost
        for resource in item.resources():
            self.users[resource] -= 1
            if not self.users[resource]:
                self.used -= len(resource.data)
                del self.users[resource]

    def put(self, slot, item):
        key = id(slot)
        self.drop(key)
        if item.cost + sum(len(resource.data) for resource in set(item.resources())) > self.budget:
            return
        # active 也会保留这个回调，不能由它延长旧会话整池资源的生命周期。
        owner = ref(self)

        def discard(handle):
            store = owner()
            if store is not None and (current := store.items.get(key)) is not None and current.slot is handle:
                store.drop(key)

        item.slot = ref(slot, discard)
        self.items[key] = item
        self.used += item.cost
        for resource in item.resources():
            if not self.users[resource]:
                self.used += len(resource.data)
            self.users[resource] += 1
        while self.used > self.budget:
            self.drop(next(iter(self.items)))


class _Replay:
    """原图共享的定位、资源记账和局部绘制。"""

    def _bind(self, card, message, image=None):
        self.x = card.x()
        self.body_width = card.parentWidget().width()
        self.style = _style()
        self.ratio = card.devicePixelRatioF() if image is None else image.devicePixelRatioF()
        self.size = card.size() * self.ratio if image is None else image.size()
        self.identity = id(message)
        self.text = message["content"]

    def resources(self):
        for _, scene, _ in self.layers:
            for _, _, resource in scene.commands:
                yield resource

    def paint(self, painter, clip, cache=None):
        for area, scene, width in self.layers:
            exposed = clip.intersected(area)
            if exposed.isEmpty():
                continue
            origin = area.topLeft()
            painter.translate(origin)
            scene.paint(painter, exposed.translated(-origin), width, self.ratio, cache)
            painter.translate(-origin)

    def matches(self, slot, message):
        return (
            id(message) == self.identity and message.get("content") == self.text and self.eligible(message)
            and self.style == _style()
            and slot.devicePixelRatioF() == self.ratio
            and slot.parentWidget() is not None and slot.parentWidget().width() == self.body_width
            and slot.x() <= self.x and self.x + self.size.width() / self.ratio <= slot.x() + slot.width()
            and round(slot.height() * self.ratio) == self.size.height()
        )


class StaticCard(_Replay):
    eligible = staticmethod(can_reserve)

    def __init__(self, image, message, card, rect, frame, *, workspace=None):
        self.rect = rect
        # 原图池按单帧计费，回放池按去重条带计费。只留同一帧的元数据，
        # 前者提前淘汰时仍可把回放池里的像素交回原卡。
        self.frame = frame
        self.body = frame.data
        self.width = frame.size.width()
        self._bind(card, message, image)
        # 正文由独立的原尺寸行带覆盖。外框不再编码和反复解开整个透明内区。
        areas = [card.rect()]
        if history_frames_enabled() and self.ratio.is_integer():
            areas = QRegion(card.rect()).subtracted(QRegion(rect)).rects()
        self.layers = []
        self.cost = 512 + 4 * len(self.text) + 128 * len(self.body.commands)
        for area in areas:
            physical = QRect(area.topLeft() * self.ratio, area.size() * self.ratio)
            if image is None:
                # 直接把每块外框渲染到紧凑缓冲。正文区域不申请像素，也不唤醒停放页。
                stripe = QImage(physical.size(), QImage.Format_ARGB32_Premultiplied)
                stripe.setDevicePixelRatio(self.ratio)
                stripe.fill(Qt.transparent)
                card.render(stripe, QPoint(), QRegion(area), QWidget.DrawChildren)
                offset = 0
            else:
                stripe = image if physical.width() == image.width() else image.copy(physical)
                offset = physical.y() * image.bytesPerLine() if stripe is image else 0
            pixels = stripe.constBits()
            pixels.setsize(stripe.sizeInBytes())
            scene = RasterScene(
                memoryview(pixels)[offset:], physical.width(), physical.height(), stripe.format(),
                incremental=True, workspace=workspace,
            )
            self.layers.append((area, scene, physical.width()))
            self.cost += 128 * (1 + len(scene.commands))
        self.layers.append((self.rect, self.body, self.width))


class StaticQuestion(_Replay):
    """短问题没有网页正文，仅在滚动期间原尺寸复用已完成布局的气泡。"""

    def __init__(self, card, message):
        self._bind(card, message)
        self.timestamp = message.get("timestamp")
        self.rect = card.rect()
        image = QImage(self.size, QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(self.ratio)
        image.fill(Qt.transparent)
        card.render(image, QPoint(), QRegion(self.rect), QWidget.DrawChildren)
        pixels = image.constBits()
        pixels.setsize(image.sizeInBytes())
        self.width = image.width()
        self.body = RasterScene(
            memoryview(pixels), self.width, image.height(), image.format(), incremental=True,
        )
        self.layers = [(self.rect, self.body, self.width)]
        self.cost = 512 + 4 * len(self.text) + 128 * len(self.body.commands)

    @staticmethod
    def eligible(message):
        return (
            message.get("role") == "user" and isinstance(message.get("content"), str)
            and 0 < len(message["content"]) <= 512
            and message.keys() <= {"role", "content", "timestamp", "params"}
        )

    @staticmethod
    def can_capture(card):
        view = card.viewer
        scale = card.devicePixelRatioF()
        focus = QApplication.focusWidget()
        if (
            view is None or card._user_quote or card.error or card._streaming
            or card._user_action_btns or card._inline_panels or card._interactive_options
            or card._attachment_text or card._image_strip or card._file_chips
            or card.underMouse() or card.hasFocus() or (focus is not None and card.isAncestorOf(focus))
            or not card.isVisible() or not card.visibleRegion().isEmpty()
            or not scale.is_integer() or not 0 < card.height() * card.width() * scale**2 <= 256 * 1024
            or not card.is_layout_height_settled()
            or (view.text_edit is not None and view.text_edit.textCursor().hasSelection())
        ):
            return False
        return True

    def matches(self, slot, message):
        return self.timestamp == message.get("timestamp") and super().matches(slot, message)


def capture_card(chat, index, cards, frame):
    if len(cards) != 1 or len(chat._message_batch[index]) != 1 or chat.__dict__.get("_message_search_query"):
        return None
    message = chat._message_batch[index][0]
    card = cards[0]
    if card.role == "user" and frame is None and StaticQuestion.eligible(message):
        return StaticQuestion(card, message) if StaticQuestion.can_capture(card) else None
    if (
        card.role != "assistant" or frame is None or not isinstance(frame.data, RasterScene)
        or not can_reserve(message)
        or card.error or card._streaming or card.underMouse() or card.hasFocus()
        or card.viewer.hasFocus() or card.viewer.page().selectedText()
        or (QApplication.focusWidget() is not None and card.isAncestorOf(QApplication.focusWidget()))
        or not card.isVisible() or not card.visibleRegion().isEmpty()
        or not card.viewer.__dict__.get("_settled_canvas")
    ):
        return None
    scale = card.devicePixelRatioF()
    width, height = round(card.width() * scale), round(card.height() * scale)
    if not 0 < width * height * 4 <= MAX_HISTORY_IMAGE_BYTES or scale != int(scale):
        return None
    # 只取卡片外框和页脚。正文沿用已验收的原尺寸行，不能让 render 唤醒已停放页面。
    view = card.viewer
    rect = QRect(view.mapTo(card, QPoint()), view.size())
    if not card.rect().contains(rect) or not frame.matches(view):
        return None
    if view.__dict__.get("_session_rows") and history_frames_enabled():
        return StaticCard(None, message, card, rect, frame, workspace=scroll_encoder(view))
    image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(scale)
    image.fill(Qt.transparent)
    card.render(image, QPoint(), QRegion(card.rect()).subtracted(QRegion(rect)), QWidget.DrawChildren)
    return StaticCard(image, message, card, rect, frame)


class SessionScene(QObject):
    """以会话内容区为坐标系。只把正在穿越的占位加入绘制集合，不扫描全部历史。"""

    def __init__(self, chat):
        body = chat.chat_container
        super().__init__(body)
        self.owner = ref(chat)
        self.store = SceneStore()
        self.cache = (
            RowCache(self.store.users, adaptive=body.__dict__.get("_adaptive_rows", False))
            if history_frames_enabled() else None
        )
        self.active = {}
        self.prepared = self.paints = self.hits = self.saved = 0
        self.idle = QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.timeout.connect(self.restore)
        self.restoring = False
        self.last_wheel = 0.0
        self._replay_start = self._replay_direction = self._replay_turns = 0
        chat.chat_scroll_area.viewport().installEventFilter(self)
        body.installEventFilter(self)
        body.setAttribute(Qt.WA_Hover)

    def render_stream(self, card):
        """有历史回放时，可给一个高频刷新的正文单独分配物理表面。"""
        body = self.parent()
        current = self.__dict__.get("_live_surface")
        viewer = current() if current else None
        # 已发生会话回放且有历史卡占用表面时，才值得分开高频正文。
        separate = os.getenv("DRIFOX_SEPARATE_STREAM")
        # 只对刚刚反复回看的下一条回复隔离频繁提交。单次去程和返程最多换向一次。
        repeated = self._replay_turns >= 2
        self._replay_start = self.hits
        self._replay_direction = self._replay_turns = 0
        if separate is None and body is not None and body.__dict__.get("_adaptive_rows") and self.hits:
            # 配对表面还有空位且多数历史已停放时，直接沿用字形缓存和设备。
            # 历史仍在绘制或已满时沿用独立表面，不挤走现有页面。
            watch = body.__dict__.get("_servo_scroll_watch")
            members = list(watch.members) if watch is not None and body.__dict__.get("_session_rows") else ()
            share = not repeated and 0 < len(members) < 8 and all(
                (page := member._view()) is not None and not sip.isdeleted(page)
                and page.__dict__.get("_paired_surface") and not page.__dict__.get("_streaming")
                for member in members
            ) and sum(not member._view()._frames_paused for member in members) <= len(members) // 2
            separate = "0" if share else "1"
        if (
            not history_frames_enabled() or separate != "1"
            or body is None or not body.__dict__.get("_servo_paired_surface")
            or not body.__dict__.get("_session_replay") or not self.store.items
            or (viewer is not None and not sip.isdeleted(viewer))
        ):
            card.ensure_rendered()
            return
        # 隐藏窗口内延迟创建时放弃分配，避免占用名额。历史复用不继承此提示。
        card._separate_stream = True
        try:
            card.ensure_rendered()
            if card.viewer is not None and card.viewer.__dict__.get("_separate_stream"):
                self._live_surface = ref(card.viewer)
        finally:
            card.__dict__.pop("_separate_stream", None)

    def remember(self, slot, item):
        self.store.put(slot, item)
        self.saved += 1

    def retained_body(self, slot, message):
        item = self.store.items.get(id(slot))
        if (
            isinstance(item, StaticCard) and item.slot() is slot and not sip.isdeleted(slot)
            and slot.parentWidget() is self.parent() and item.matches(slot, message)
        ):
            return item.frame
        return None

    def can_stay_parked(self, chat, index, slot):
        """停滚后的邻域补建可沿用已验收原图。任何可见或待交互的卡片都要恢复。"""
        item = self.store.items.get(id(slot))
        return bool(
            item is not None and item.slot() is slot and not self.restoring and index not in self.active
            and not chat.__dict__.get("_message_search_query") and not QApplication.mouseButtons()
            and slot.parentWidget() is self.parent() and slot.visibleRegion().isEmpty()
            and not slot.hasFocus() and not slot.underMouse()
            and len(chat._message_batch[index]) == 1 and item.matches(slot, chat._message_batch[index][0])
        )

    def defer(self, chat, index, slot):
        item = self.store.items.get(id(slot))
        if (
            item is None or self.restoring or item.slot() is not slot
            or chat.__dict__.get("_message_search_query") or chat._is_jump_in_flight()
            or QApplication.mouseButtons() or not chat._has_recent_user_scroll_input()
            or monotonic() - max(self.last_wheel, chat.__dict__.get("_history_motion", (0, 0))[0]) > 0.1
            or len(chat._message_batch[index]) != 1 or slot.parentWidget() is not self.parent()
            or not item.matches(slot, chat._message_batch[index][0])
        ):
            return False
        # 输入指针下方始终由原始控件负责，移动或停滚也立即归还。
        if slot.underMouse() or (
            chat.chat_scroll_area.viewport().underMouse() and slot.rect().contains(slot.mapFromGlobal(QCursor.pos()))
        ):
            return False
        self.store.items.move_to_end(id(slot))
        if self.active.get(index) is not item.slot:
            # 只保留来自本次视口和前探区的候选。反向时会按当前占位重新进入。
            if len(self.active) >= 16:
                self.active = {
                    i: handle for i, handle in self.active.items()
                    if (old := handle()) is not None and not sip.isdeleted(old) and not old.visibleRegion().isEmpty()
                }
            self.hits += 1
            self.parent().update(slot.geometry())
        self.active[index] = item.slot
        self.idle.start(90)
        return True

    def restore(self):
        if self.cache is not None:
            self.cache.clear()
        chat = self.owner()
        if chat is None or sip.isdeleted(chat) or chat.chat_container is not self.parent():
            self.active.clear()
            return
        if not self.parent().isVisible():
            self.active.clear()
            return
        self.restoring = True
        try:
            chat._restore_placeholders_in_viewport()
        finally:
            self.restoring = False
        for index, handle in list(self.active.items()):
            slot = handle()
            if (
                slot is None or sip.isdeleted(slot) or chat._batch_placeholders.get(index) is not slot
                or slot.visibleRegion().isEmpty()
            ):
                self.active.pop(index, None)
        if self.active:
            self.idle.start(16)

    def eventFilter(self, body, event):
        kind = event.type()
        if body is not self.parent():
            # Windows 和 Linux 也可能只给角度。只取方向，不改变原始滚轮或推算位移。
            if kind == QEvent.Wheel:
                pixels = event.pixelDelta()
                delta = event.angleDelta().y() if pixels.isNull() else pixels.y()
                if delta and pixels.isNull():
                    self.last_wheel = monotonic()
                if (
                    delta and self.hits > self._replay_start and self._replay_turns < 2
                    and self.parent().__dict__.get("_session_rows")
                ):
                    if self._replay_direction * delta < 0:
                        self._replay_turns += 1
                    self._replay_direction = delta
            return False
        if self.cache is not None:
            if kind in (QEvent.Hide, QEvent.StyleChange):
                self.cache.clear()
            if kind == QEvent.Resize and event.size().width() == event.oldSize().width():
                # 等高槽的纵向增减不改变字形、横向约束或命中区。绘制时仍检查完整几何。
                return False
        if not self.active:
            return False
        if kind in (QEvent.Resize, QEvent.MouseButtonPress, QEvent.Hide, QEvent.StyleChange):
            self.idle.start(0)
        elif kind in (QEvent.HoverMove, QEvent.MouseMove):
            for handle in self.active.values():
                slot = handle()
                if slot is not None and not sip.isdeleted(slot) and slot.geometry().contains(event.pos()):
                    self.idle.start(0)
                    break
        elif kind == QEvent.Paint:
            chat = self.owner()
            if chat is None or sip.isdeleted(chat) or chat.chat_container is not body:
                return False
            painter = None
            try:
                for index, handle in list(self.active.items()):
                    slot = handle()
                    if slot is None or sip.isdeleted(slot) or chat._batch_placeholders.get(index) is not slot:
                        self.active.pop(index, None)
                        continue
                    rect = slot.geometry().intersected(event.rect())
                    if rect.isEmpty():
                        continue
                    item = self.store.items.get(id(slot))
                    if (
                        item is None or index >= len(chat._message_batch) or len(chat._message_batch[index]) != 1
                        or chat.__dict__.get("_message_search_query")
                        or not item.matches(slot, chat._message_batch[index][0])
                    ):
                        self.idle.start(0)
                        continue
                    if painter is None:
                        painter = QPainter(body)
                    painter.save()
                    origin = QPoint(item.x, slot.y())
                    painter.translate(origin)
                    item.paint(painter, rect.translated(-origin), self.cache)
                    painter.restore()
                    self.paints += 1
            finally:
                if painter is not None:
                    painter.end()
        return False


def remember_card(chat, index, item):
    if item is None:
        return
    body = chat.chat_container
    scene = body.__dict__.get("_session_scene")
    if scene is None:
        scene = body._session_scene = SessionScene(chat)
    scene.remember(chat._batch_placeholders[index], item)
