"""会话绘制只重放已验收的像素，状态变动后须交还原始卡片。"""

from types import SimpleNamespace

from PyQt5.QtCore import QEvent, QPoint, QRect, Qt
from PyQt5.QtGui import QImage, QPainter, QWheelEvent
from PyQt5.QtWidgets import QScrollArea, QWidget
import pytest

from plugins.qt_frontend.widgets.history_frame import HistoryFrame
from plugins.qt_frontend.widgets.history_span import HistorySpan
from plugins.qt_frontend.widgets.session_scene import SceneStore, SessionScene, StaticCard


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


def test_stream_surface_requires_history_and_expires(scene_data, monkeypatch):
    from PyQt5 import sip

    data = scene_data
    scene = SessionScene(data.chat)
    data.body._session_replay = data.body._servo_paired_surface = True
    monkeypatch.setenv("DRIFOX_STAGE17", "1")
    monkeypatch.delenv("DRIFOX_SEPARATE_STREAM", raising=False)
    card = SimpleNamespace(viewer=None)
    requests = []

    def render():
        requests.append(card.__dict__.get("_separate_stream", False))
        card.viewer = QWidget(data.body)
        card.viewer._separate_stream = requests[-1]

    card.ensure_rendered = render
    scene.render_stream(card)
    monkeypatch.setenv("DRIFOX_SEPARATE_STREAM", "1")
    scene.render_stream(card)
    scene.remember(data.slot, data.capture())
    monkeypatch.setenv("DRIFOX_STAGE17", "0")
    scene.render_stream(card)
    monkeypatch.setenv("DRIFOX_STAGE17", "1")
    scene.render_stream(card)
    first = card.viewer
    assert "_separate_stream" not in card.__dict__
    scene.render_stream(card)
    assert requests == [False, False, False, True, False]
    sip.delete(first)
    scene.render_stream(card)
    assert requests[-1]


def test_hidden_card_releases_stream_hint(scene_data, monkeypatch):
    data = scene_data
    scene = SessionScene(data.chat)
    scene.remember(data.slot, data.capture())
    data.body._session_replay = data.body._servo_paired_surface = True
    monkeypatch.setenv("DRIFOX_STAGE17", "1")
    monkeypatch.setenv("DRIFOX_SEPARATE_STREAM", "1")
    card = SimpleNamespace(viewer=None, ensure_rendered=lambda: None)
    scene.render_stream(card)
    assert "_separate_stream" not in card.__dict__
    assert "_live_surface" not in scene.__dict__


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


@pytest.mark.parametrize("adaptive", [False, True])
def test_exact_border_and_transient_row_cache(scene_data, monkeypatch, adaptive):
    from plugins.qt_frontend.widgets.history_scene import RowCache

    monkeypatch.setenv("DRIFOX_STAGE17", "1")
    data = scene_data
    # 四周使用不对称标记，能检测窄边行距和局部坐标错误。
    data.chrome.setPixel(4, 10, 0xFFE44831)
    data.chrome.setPixel(data.chrome.width() - 3, 104, 0xFF334455)
    data.chrome.setPixel(23, data.chrome.height() - 4, 0xFF7F2188)
    item = data.capture()
    assert len(item.layers) == 5
    assert all(not area.intersects(item.rect) for area, _, _ in item.layers[:-1])
    data.body._adaptive_rows = adaptive
    scene = SessionScene(data.chat)
    scene.remember(data.slot, item)
    other = HistorySpan(data.body)
    scene.remember(other, data.capture())
    expected = data.chrome.copy()
    painter = QPainter(expected)
    painter.drawImage(data.rect.topLeft(), data.frame_image)
    painter.end()
    for _ in range(2):
        actual = expected.copy()
        actual.fill(Qt.transparent)
        painter = QPainter(actual)
        item.paint(painter, data.card.rect(), scene.cache)
        painter.end()
        assert actual == expected
    assert scene.cache.hits and 0 < scene.cache.used <= scene.cache.budget
    if adaptive:
        assert scene.cache.image_hits
        for resource, (_, image) in scene.cache.images.items():
            raw = scene.cache.rows[resource]
            other = QImage(raw, image.width(), image.height(), image.format())
            assert int(other.constBits()) == int(image.constBits())
    scene.restore()
    assert not scene.cache.images
    assert not scene.cache.rows and not scene.cache.used
    cache = RowCache(scene.store.users, budget=64)
    _, layer, width = item.layers[0]
    top, end, stripe = layer.commands[0]
    size = (end - top) * width * 4
    cache.read(stripe, size)
    assert not cache.rows and not cache.used


def test_borrowed_image_never_pinned_by_decoding(scene_data):
    from collections import Counter
    from weakref import ref

    from plugins.qt_frontend.widgets.history_scene import RowCache

    data = scene_data
    image = data.frame.data.decode(data.frame.size, share_rows=True)
    top, end, strip = data.frame.data.commands[0]
    cache = RowCache(Counter({strip: 2}))
    size = (end - top) * image.bytesPerLine()
    assert cache.read(strip, size)[0] is image and not cache.used
    handle = ref(image)
    del image
    assert handle() is None
    original = cache.read(strip, size)[1]
    assert cache.read(strip, size)[1] is original
    assert cache.hits == 1 and cache.used == size


def test_retain_decoded_rows_only_if_image_is_identical(scene_data):
    data = scene_data
    view = QWidget(data.card)
    view.setGeometry(data.rect)
    view._shared_script_thread = view._scene_replay = True
    view._streaming = view._image_y = False
    view._band_pending = None
    view._frame_generation = view._image_generation = 1
    view._image = data.frame_image
    view.page = SimpleNamespace
    view._canvas_visibility = SimpleNamespace(has_snapshot=lambda: True, _decoded=(view._image.cacheKey(), data.frame))
    data.card.viewer = view
    data.card.is_layout_height_settled = lambda: True
    frame = HistoryFrame.capture([data.card], [data.message])
    assert frame is not data.frame and frame.data is data.frame.data
    view._image.setPixel(10, 10, 0xFF987654)
    changed = HistoryFrame.capture([data.card], [data.message])
    assert changed.data is not frame.data and changed.decode(view) == view._image


def test_initial_run_respects_quota_and_complex_cards(scene_data, monkeypatch):
    from plugins.qt_frontend.widgets.history_prefetch import initial_run

    monkeypatch.setenv("DRIFOX_SERVO_SHARED_CANVAS", "1")
    monkeypatch.setenv("DRIFOX_SESSION_SCENE", "1")
    monkeypatch.delenv("DRIFOX_FIRST_PAINT_BATCHES", raising=False)
    monkeypatch.setattr("plugins.qt_frontend.widgets.card_render_core._qt_renderer_enabled", lambda: False)
    chat = scene_data.chat
    chat._initial_visible_batch_count = 12
    chat._is_lazy_render_page_active = lambda: True
    chat._effective_max_rendered_cards = lambda: 5
    chat._message_batch = [[{"role": role, "content": "问题或答复"}] for role in ["user", "assistant"] * 20]
    from plugins.qt_frontend.widgets import history_prefetch

    with monkeypatch.context() as platform:
        platform.setattr(history_prefetch, "sys", SimpleNamespace(platform="darwin"))
        assert initial_run(chat) == 10
        platform.setattr(history_prefetch, "sys", SimpleNamespace(platform="win32"))
        assert initial_run(chat) == 8
        platform.setitem(chat._message_batch[-1][0], "content", "长段落" * 100)
        assert not initial_run(chat)
    chat._message_batch[-7][0]["tool_calls"] = [{}]
    assert initial_run(chat) == 6
    chat._message_batch[-2][0]["_image_attachments"] = ["图"]
    assert not initial_run(chat)
    del chat._message_batch[-2][0]["_image_attachments"]
    chat._message_batch[-1][0]["_image_attachments"] = ["图"]
    assert not initial_run(chat)
    del chat._message_batch[-1][0]["_image_attachments"]
    chat._effective_max_rendered_cards = lambda: 0
    assert not initial_run(chat)
    chat._effective_max_rendered_cards = lambda: 5
    monkeypatch.setenv("DRIFOX_FIRST_PAINT_BATCHES", "2")
    assert not initial_run(chat)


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
    monkeypatch.setattr("plugins.qt_frontend.widgets.session_scene._style", lambda: ("新主题",))
    assert not item.matches(data.slot, data.message)
    scene.eventFilter(data.body, QEvent(QEvent.Hide))
    scene.restore()
    assert not scene.active


def test_windows_prefetch_waits_for_nearby_pages_and_yields_to_input(scene_data, monkeypatch):
    from plugins.qt_frontend.widgets import history_prefetch

    pending = []
    monkeypatch.setattr(history_prefetch, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(history_prefetch, "QTimer", SimpleNamespace(singleShot=lambda ms, f: pending.append(f)))
    chat = scene_data.chat
    chat.chat_container._servo_paired_surface = True
    chat._history_drag_full = True
    chat._is_lazy_render_page_active = chat._is_view_at_bottom = lambda: True
    chat._has_recent_user_scroll_input = chat._is_jump_in_flight = lambda: False
    chat._loading_session = chat._is_virtual_recycling = False
    chat._pending_lazy_cards = []
    chat._history_first_paint_gate = lambda: SimpleNamespace(is_waiting=False)
    chat._effective_max_rendered_cards = lambda: 10
    chat._rendered_card_count = 4
    chat._message_batch *= 5
    chat._batch_cards = [None] + [[object()] for _ in range(4)]
    chat._viewport_batch_range = lambda: (4, 4)
    chat._batch_fully_rendered = lambda cards: cards is not chat._batch_cards[1]
    chat._virtual_buffer_batches = lambda: 8
    restored = []
    chat._expand_history_at = restored.append
    chat._is_widget_alive = lambda slot: False

    history_prefetch.seed_history(chat)
    pending.pop()()
    assert not restored and len(pending) == 1
    chat._batch_fully_rendered = lambda cards: True
    pending.pop()()
    assert restored == [0]
    history_prefetch.seed_history(chat)
    chat._has_recent_user_scroll_input = lambda: True
    pending.pop()()
    assert restored == [0] and not pending


def test_replay_can_return_verified_rows_after_frame_eviction(scene_data):
    data = scene_data
    scene = SessionScene(data.chat)
    item = data.capture()
    scene.remember(data.slot, item)
    assert scene.retained_body(data.slot, data.message) is data.frame
    assert scene.retained_body(data.slot, dict(data.message)) is None
    data.slot.resize(200, 230)
    assert scene.retained_body(data.slot, data.message) is None
    data.slot.resize(370, 230)
    data.message["content"] = "已更新"
    assert scene.retained_body(data.slot, data.message) is None
    scene.store.drop(id(data.slot))
    assert scene.retained_body(data.slot, data.message) is None
