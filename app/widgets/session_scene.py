"""滚动期间，将已验收的静态消息交给会话内容区统一绘制。"""

from collections import Counter, OrderedDict
from time import monotonic
from weakref import ref

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PyQt5.QtGui import QImage, QPainter, QRegion
from PyQt5.QtWidgets import QApplication, QWidget

from app.widgets.history_frame import MAX_HISTORY_IMAGE_BYTES, _style
from app.widgets.history_scene import RasterScene, can_reserve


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
        for _, _, resource in item.scene.commands:
            self.users[resource] -= 1
            if not self.users[resource]:
                self.used -= len(resource.data)
                del self.users[resource]

    def put(self, slot, item):
        key = id(slot)
        self.drop(key)
        if len(item.scene) + item.cost > self.budget:
            return
        item.slot = ref(slot, lambda _: self.drop(key))
        self.items[key] = item
        self.used += item.cost
        for _, _, resource in item.scene.commands:
            if not self.users[resource]:
                self.used += len(resource.data)
            self.users[resource] += 1
        while self.used > self.budget:
            self.drop(next(iter(self.items)))


class StaticCard:
    def __init__(self, image, message, card):
        self.x = card.x()
        self.body_width = card.parentWidget().width()
        self.style = _style()
        self.ratio = image.devicePixelRatioF()
        self.size = image.size()
        self.message = message
        self.text = message["content"]
        pixels = image.constBits()
        pixels.setsize(image.sizeInBytes())
        self.scene = RasterScene(
            memoryview(pixels), image.width(), image.height(), image.format(), incremental=True
        )
        self.cost = 256 + 128 * len(self.scene.commands)

    def matches(self, slot, message):
        return (
            message is self.message and message.get("content") == self.text and self.style == _style()
            and slot.devicePixelRatioF() == self.ratio
            and slot.parentWidget().width() == self.body_width
            and slot.x() <= self.x and self.x + self.size.width() / self.ratio <= slot.x() + slot.width()
            and round(slot.height() * self.ratio) == self.size.height()
        )


def capture_card(chat, index, cards, frame):
    if len(cards) != 1 or len(chat._message_batch[index]) != 1 or chat.__dict__.get("_message_search_query"):
        return None
    message = chat._message_batch[index][0]
    card = cards[0]
    if (
        card.role != "assistant" or frame is None or not can_reserve(message)
        or card.error or card._streaming or card.underMouse() or card.hasFocus()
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
    image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(scale)
    image.fill(Qt.transparent)
    card.render(image, QPoint(), QRegion(card.rect()).subtracted(QRegion(rect)), QWidget.DrawChildren)
    painter = QPainter(image)
    painter.drawImage(rect.topLeft(), frame.decode(view))
    painter.end()
    return StaticCard(image, message, card)


class SessionScene(QObject):
    """以会话内容区为坐标系。只把正在穿越的占位加入绘制集合，不扫描全部历史。"""

    def __init__(self, chat):
        body = chat.chat_container
        super().__init__(body)
        self.owner = ref(chat)
        self.store = SceneStore()
        self.active = {}
        self.paints = self.hits = self.saved = 0
        self.idle = QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.timeout.connect(self.restore)
        self.restoring = False
        body.installEventFilter(self)

    def remember(self, slot, item):
        self.store.put(slot, item)
        self.saved += 1

    def defer(self, chat, index, slot):
        item = self.store.items.get(id(slot))
        if (
            item is None or self.restoring or item.slot() is not slot
            or chat.__dict__.get("_message_search_query") or chat._is_jump_in_flight()
            or QApplication.mouseButtons() or not chat._has_recent_user_scroll_input()
            or monotonic() - chat.__dict__.get("_history_motion", (0, 0))[0] > 0.1
            or not item.matches(slot, chat._message_batch[index][0])
        ):
            return False
        # 输入指针下方始终由原始控件负责，移动或停滚也立即归还。
        if slot.underMouse():
            return False
        self.store.items.move_to_end(id(slot))
        if index not in self.active:
            self.hits += 1
            self.active[index] = item.slot
            self.parent().update(slot.geometry())
        self.idle.start(90)
        return True

    def restore(self):
        chat = self.owner()
        if chat is None or sip.isdeleted(chat) or chat.chat_container is not self.parent():
            self.active.clear()
            return
        self.restoring = True
        try:
            chat._restore_placeholders_in_viewport()
        finally:
            self.restoring = False
        for index, handle in list(self.active.items()):
            slot = handle()
            if slot is None or sip.isdeleted(slot) or slot.visibleRegion().isEmpty():
                self.active.pop(index, None)
        if self.active:
            self.idle.start(16)

    def eventFilter(self, body, event):
        if not self.active:
            return False
        kind = event.type()
        if kind in (QEvent.Resize, QEvent.MouseMove, QEvent.MouseButtonPress, QEvent.Hide, QEvent.StyleChange):
            self.idle.start(0)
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
                    if item is None or not item.matches(slot, chat._message_batch[index][0]):
                        self.idle.start(0)
                        continue
                    if painter is None:
                        painter = QPainter(body)
                    painter.save()
                    origin = QPoint(item.x, slot.y())
                    painter.translate(origin)
                    item.scene.paint(painter, rect.translated(-origin), item.size.width(), item.ratio)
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
