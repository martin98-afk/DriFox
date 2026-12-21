"""不创建原生窗口或 GL 上下文，检查帧传输协议和降级行为。"""

from types import SimpleNamespace

import pytest

from app.widgets import servo_view
from app.widgets.servo_view import ServoView


@pytest.fixture
def surface_view(qtbot, monkeypatch):
    view = ServoView()
    qtbot.addWidget(view)
    calls = []
    view._surface_receiver = SimpleNamespace(
        receive=lambda w, h: calls.append(("receive", w, h)) or 42,
        release=lambda ref: calls.append(("release", ref)),
        close=lambda: calls.append(("close",)),
    )
    view._surface_widget = SimpleNamespace(
        present=lambda *args: calls.append(("blit", *args)),
        hide=lambda: None,
        deleteLater=lambda: None,
    )
    view._last_resize = (100, 50, 2)
    monkeypatch.setattr(view, "_send", lambda command, **fields: calls.append((command, fields)))
    monkeypatch.setattr(view, "isVisible", lambda: True)
    monkeypatch.setattr(view, "_resize_page", lambda: calls.append(("remap",)))
    view.framePresented.connect(lambda: calls.append(("display",)))
    yield view, calls
    view.shutdownRenderer()


def test_offscreen_and_legacy_hosts_keep_raster(qtbot, monkeypatch):
    assert not servo_view._allow_shared_surfaces()
    view = ServoView()
    qtbot.addWidget(view)
    monkeypatch.setattr(servo_view, "_allow_shared_surfaces", lambda: True)
    view._dispatch({"event": "ready"})
    assert not view._surface_capable


@pytest.mark.parametrize(
    "key,value",
    [("DRIFOX_SERVO_SHARED_TEXTURE", "0"), ("DRIFOX_SERVO_GRAPHICS", "warp"), ("QT_OPENGL", "software")],
)
def test_software_settings_disable_texture(monkeypatch, key, value):
    monkeypatch.setattr(servo_view, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(servo_view, "QGuiApplication", SimpleNamespace(platformName=lambda: "cocoa"))
    monkeypatch.setenv(key, value)
    assert not servo_view._allow_shared_surfaces()


def test_presented_only_after_blit(surface_view):
    view, calls = surface_view
    view._paint_y = 700
    view._dispatch({"event": "surface_frame", "width": 100, "height": 50})
    assert calls == [
        ("receive", 100, 50),
        ("blit", 42, 100, 50, 700),
        ("presented", {}),
        ("display",),
        ("release", 42),
    ]
    assert view._image.isNull()


@pytest.mark.parametrize("paused,width", [(True, 100), (False, 99)])
def test_paused_or_resized_frame_drains_port_and_acks(surface_view, paused, width):
    view, calls = surface_view
    view._frames_paused = paused
    view._dispatch({"event": "surface_frame", "width": width, "height": 50})
    assert calls == [("receive", width, 50), ("presented", {}), ("release", 42)]


def test_import_failure_restores_baseline_before_ack(surface_view):
    view, calls = surface_view

    def unavailable(*args):
        raise OSError("GL context lost")

    view._surface_widget.present = unavailable
    view._image_generation = 7
    view._dispatch({"event": "surface_frame", "width": 100, "height": 50})
    assert view._image_generation is None
    assert view._surface_widget is view._surface_receiver is None
    assert calls == [
        ("receive", 100, 50),
        ("release", 42),
        ("close",),
        ("remap",),
        ("surface_stream", {"service": None}),
        ("presented", {}),
    ]


def test_send_failure_has_no_frame_to_ack(surface_view):
    view, calls = surface_view
    view._dispatch({"event": "surface_failed"})
    assert calls == [("close",), ("remap",), ("surface_stream", {"service": None})]
