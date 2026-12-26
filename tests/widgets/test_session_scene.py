"""会话绘制只重放已验收的像素，状态变动后须交还原始卡片。"""

from types import SimpleNamespace

from PyQt5.QtCore import QEvent, QPoint, QRect, Qt
from PyQt5.QtGui import QImage, QPainter, QWheelEvent
from PyQt5.QtWidgets import QScrollArea, QWidget
import pytest

from app.widgets.history_frame import HistoryFrame
from app.widgets.history_span import HistorySpan
from app.widgets.session_scene import SceneStore, SessionScene, StaticCard


@pytest.fixture
def scene_data(qtbot):
    chat = QWidget()
    qtbot.addWidget(chat)
    area = chat.chat_scroll_area = QScrollArea(chat)
    body = chat.chat_container = QWidget()
    area.setWidget(body)
    body.resize(390, 600)
    message = {"role": "assistant", "content": "正文"}
    chat._message_batch = [[message]]
    slot = HistorySpan(body)
    slot.setGeometry(0, 0, 370, 230)
    chat._batch_placeholders = {0: slot}
    card = QWidget(body)
    card.setGeometry(5, 0, 360, 230)
    ratio = card.devicePixelRatioF()
    rect = QRect(6, 22, 348, 182)
    frame_image = QImage(rect.size() * ratio, QImage.Format_RGBA8888_Premultiplied)
    frame_image.setDevicePixelRatio(ratio)
    frame_image.fill(Qt.blue)
    frame_image.setPixel(4, 12, 0xFF123456)
    frame = HistoryFrame(frame_image, message["content"], replay=True, incremental=True)
    chrome = QImage(card.size() * ratio, QImage.Format_ARGB32_Premultiplied)
    chrome.setDevicePixelRatio(ratio)
    chrome.fill(Qt.yellow)

    def capture():
        return StaticCard(chrome, message, card, rect, frame)

    return SimpleNamespace(**locals())


def test_duplicate_resources_billed_once_and_evicted(scene_data):
    data = scene_data
    item = data.capture()
    twin = data.capture()
    store = SceneStore()
    store.put(data.slot, item)
    first = store.used
    assert first > item.cost
    store.budget = first + item.cost
    other = HistorySpan(data.body)
    store.put(other, twin)
    assert store.used == store.budget and len(store.items) == 2
    third = HistorySpan(data.body)
    store.put(third, data.capture())
    assert id(data.slot) not in store.items and store.used == store.budget
    store.drop(id(other))
    assert store.used == first
    store.drop(id(third))
    assert not store.users and not store.used
    store.budget = first - 1
    store.put(data.slot, data.capture())
    assert not store.items


def test_body_reuses_original_rows_and_partial_pixels(scene_data):
    data = scene_data
    item = data.capture()
    assert item.body is data.frame.data
    target = data.chrome.copy()
    expected = data.chrome.copy()
    clip = QRect(0, 20, 350, 97)
    for image in (expected, target):
        painter = QPainter(image)
        painter.setClipRect(clip)
        if image is expected:
            painter.drawImage(data.rect.topLeft(), data.frame_image)
        else:
            item.paint(painter, clip)
        painter.end()
    assert target == expected


def test_angle_wheel_and_invalidation(scene_data, monkeypatch):
    data = scene_data
    chat = data.chat
    chat._has_recent_user_scroll_input = lambda: True
    chat._is_jump_in_flight = lambda: False
    scene = SessionScene(chat)
    item = data.capture()
    scene.remember(data.slot, item)
    assert not scene.defer(chat, 0, data.slot)
    event = QWheelEvent(QPoint(), QPoint(), QPoint(), QPoint(0, 120), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
    assert not scene.eventFilter(data.area.viewport(), event)
    assert scene.defer(chat, 0, data.slot)
    assert scene.hits == 1
    chat._message_search_query = "正"
    assert not scene.defer(chat, 0, data.slot)
    chat._message_search_query = ""
    assert not item.matches(data.slot, dict(data.message))
    data.message["content"] = "已编辑"
    assert not item.matches(data.slot, data.message)
    data.message["content"] = "正文"
    data.message["tool_calls"] = [{}]
    assert not item.matches(data.slot, data.message)
    del data.message["tool_calls"]
    data.body.resize(400, 600)
    assert not item.matches(data.slot, data.message)
    data.body.resize(390, 600)
    monkeypatch.setattr("app.widgets.session_scene._style", lambda: ("新主题",))
    assert not item.matches(data.slot, data.message)
    scene.eventFilter(data.body, QEvent(QEvent.Hide))
    scene.restore()
    assert not scene.active
