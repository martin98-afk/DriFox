"""跨平台原图、空闲回收和启动交接边界。"""

import gc
from types import SimpleNamespace
from weakref import ref

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QImage, QPainter, QRegion, QWheelEvent
from PyQt5.QtWidgets import QWidget
import pytest

from plugins.qt_frontend.widgets.history_frame import FrameStore
from plugins.qt_frontend.widgets.history_scene import RasterScene, RowEncoder, codec
from plugins.qt_frontend.widgets.session_scene import StaticCard
from tests.widgets.test_history_first_paint import _Host, _make_gate, _state, clock  # noqa: F401
from tests.widgets.test_session_scene import scene_data  # noqa: F401


@pytest.mark.parametrize("event", ["away", "crash", "restart", "ready", "late", "timeout"])
def test_opening_launch_has_a_hard_limit(qtbot, clock, event):
    host = _Host()
    gate = _make_gate(qtbot, host)
    host.state = dict(_state(pending=1), opening_pending=True, opening_launch=True)
    gate.begin("s1")
    clock.advance_ms(4800)
    gate._tick()
    assert gate.is_waiting
    if event == "restart":
        host.state = _state(session_id="s2", pending=1)
        gate.begin("s2")
        clock.advance_ms(1510)
    elif event in ("ready", "late"):
        if event == "late":
            clock.advance_ms(2500)
        host.state["opening_ready"] = True
        gate._tick()
        clock.advance_ms(900)
        gate._tick()
        assert gate.is_waiting
        clock.advance_ms(610)
    elif event == "away":
        host.state["away"] = True
    elif event == "crash":
        host.state["opening_launch"] = False
    else:
        clock.advance_ms(2710)
    gate._tick()
    assert not gate.is_waiting and len(host.reveals) == 1
    if event == "away":
        assert host.reveals == [False]


def test_accounting_replacement_collection_and_limit():
    class Slot:
        pass

    store = FrameStore(10)
    one, two = Slot(), Slot()
    store.put(one, SimpleNamespace(data=bytes(9)))
    store.put(one, SimpleNamespace(data=bytes(3)))
    store.put(two, SimpleNamespace(data=bytes(7)))
    assert store.used == 10
    store.put(one, SimpleNamespace(data=bytes(4)))
    assert store.get(two) is None and store.used == 4
    weak = ref(one)
    del one
    gc.collect()
    assert weak() is None and store.used == 0
    store.put(two, SimpleNamespace(data=bytes(10)))
    assert store.pop(two) is None and store.used == 0


@pytest.mark.parametrize("width", [7, 64, 65, 777])
def test_shared_compressor_roundtrip(width):
    workspace = RowEncoder() if hasattr(codec, "ZstdCompressor") else None
    scenes = []
    for color in (Qt.blue, Qt.transparent, Qt.red):
        image = QImage(width, 261, QImage.Format_ARGB32_Premultiplied)
        image.fill(color)
        image.setPixel(1, 200, 0xFF123456)
        data = image.constBits()
        data.setsize(image.sizeInBytes())
        scene = RasterScene(memoryview(data), width, 261, image.format(), incremental=True, workspace=workspace)
        if workspace and width <= 64:
            assert len(scene.commands) == 1
        scenes.append((image, scene))
    if workspace:
        workspace.clear()
    for image, scene in reversed(scenes):
        assert image == scene.decode(image.size())


def test_exterior_matches_original_pixels(scene_data, monkeypatch):
    s = scene_data
    monkeypatch.setenv("DRIFOX_STAGE17", "1")
    edge = QWidget(s.card)
    edge.setGeometry(0, 0, 280, 229)
    edge.setStyleSheet("background:rgba(125,30,67,180);border:2px solid #125678;border-radius:12px")
    s.card.ensurePolished()
    s.chrome.fill(Qt.transparent)
    s.card.render(s.chrome, QPoint(), QRegion(s.card.rect()).subtracted(QRegion(s.rect)), QWidget.DrawChildren)
    direct = StaticCard(None, s.message, s.card, s.rect, s.frame)
    assert direct.size == s.chrome.size()

    def paint(item):
        image = QImage(s.chrome.size(), s.chrome.format())
        image.setDevicePixelRatio(s.ratio)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        item.paint(painter, s.card.rect())
        painter.end()
        return image

    expected = paint(s.capture())
    assert expected.pixelColor(20, 10).alpha() > 0
    assert paint(direct) == expected


@pytest.mark.parametrize("text", ["短问题", "换行与中文标点。\n第二行", "长气泡" * 500, "https://example.org/" * 16])
def test_first_measurement_matches_original_bubble(qtbot, text):
    from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer

    regular = PlainTextViewer()
    early = PlainTextViewer(initial_cap=397)
    for viewer in (regular, early):
        qtbot.addWidget(viewer)
        viewer.append_chunk(text)
        viewer.finish_streaming()
        viewer.set_width_cap(397)
        assert viewer.get_plain_text() == text
    for cap in (397, 630, 242):
        for viewer in (regular, early):
            viewer.set_width_cap(cap)
        assert regular.size() == early.size()
        assert regular.text_edit.verticalScrollBarPolicy() == early.text_edit.verticalScrollBarPolicy()


@pytest.mark.parametrize("population,active,force,separate", [
    (7, 2, None, False), (7, 5, None, True), (8, 2, None, True), (7, 2, "1", True), (8, 6, "0", False),
])
def test_stream_admission_preserves_overrides(scene_data, monkeypatch, population, active, force, separate):
    from plugins.qt_frontend.widgets.session_scene import SessionScene

    data = scene_data
    monkeypatch.setenv("DRIFOX_STAGE17", "1")
    if force is None:
        monkeypatch.delenv("DRIFOX_SEPARATE_STREAM", raising=False)
    else:
        monkeypatch.setenv("DRIFOX_SEPARATE_STREAM", force)
    scene = SessionScene(data.chat)
    scene.hits = 1
    data.body._session_replay = data.body._servo_paired_surface = True
    data.body._session_rows = data.body._adaptive_rows = True
    scene.remember(data.slot, data.capture())
    views = [QWidget(data.body) for _ in range(population)]
    for i, view in enumerate(views):
        view._paired_surface = True
        view._frames_paused = i >= active
    data.body._servo_scroll_watch = SimpleNamespace(members=[SimpleNamespace(_view=ref(v)) for v in views])
    card = SimpleNamespace(viewer=None)
    requests = []
    card.ensure_rendered = lambda: requests.append(card.__dict__.get("_separate_stream", False))
    scene.render_stream(card)
    assert requests == [separate]
    assert "_separate_stream" not in card.__dict__


@pytest.mark.parametrize("pixels", [False, True])
def test_repeat_replay_isolates_only_the_next_reply(scene_data, monkeypatch, pixels):
    from plugins.qt_frontend.widgets.session_scene import SessionScene

    data = scene_data
    monkeypatch.setenv("DRIFOX_STAGE17", "1")
    monkeypatch.delenv("DRIFOX_SEPARATE_STREAM", raising=False)
    scene = SessionScene(data.chat)
    data.body._session_replay = data.body._servo_paired_surface = True
    data.body._session_rows = data.body._adaptive_rows = True
    scene.remember(data.slot, data.capture())
    view = QWidget(data.body)
    view._paired_surface = view._frames_paused = True
    data.body._servo_scroll_watch = SimpleNamespace(members=[SimpleNamespace(_view=ref(view))])
    card = SimpleNamespace(viewer=None)
    requests = []
    card.ensure_rendered = lambda: requests.append(card.__dict__.get("_separate_stream", False))

    def wheel(*directions):
        for delta in directions:
            motion = QPoint(0, delta)
            event = QWheelEvent(
                QPoint(), QPoint(), motion if pixels else QPoint(), QPoint() if pixels else motion,
                Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
            )
            assert not scene.eventFilter(data.area.viewport(), event)

    wheel(120, -120, 120)
    scene.hits += 1
    wheel(120, 0, -120)
    scene.render_stream(card)
    scene.hits += 1
    wheel(120, -120, -120, 120)
    scene.render_stream(card)
    wheel(120, -120, 120)
    scene.render_stream(card)
    assert requests == [False, True, False]


def test_only_verified_offscreen_slot_can_skip_idle_creation(scene_data):
    from plugins.qt_frontend.widgets.session_scene import SessionScene

    data = scene_data
    scene = SessionScene(data.chat)
    slot = data.slot
    assert not scene.can_stay_parked(data.chat, 0, slot)
    scene.remember(slot, data.capture())
    assert scene.can_stay_parked(data.chat, 0, slot)
    data.message["content"] = "编辑之后"
    assert not scene.can_stay_parked(data.chat, 0, slot)
    data.message["content"] = "正文"
    data.chat._message_search_query = "正文"
    assert not scene.can_stay_parked(data.chat, 0, slot)
    data.chat._message_search_query = ""
    scene.active[0] = ref(slot)
    assert not scene.can_stay_parked(data.chat, 0, slot)
    scene.active.clear()
    data.chat.show()
    assert not slot.visibleRegion().isEmpty()
    assert not scene.can_stay_parked(data.chat, 0, slot)
