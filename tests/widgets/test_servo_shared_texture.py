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


def test_windows_shared_texture_is_enabled_by_default(monkeypatch):
    monkeypatch.setattr(servo_view, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(servo_view, "QGuiApplication", SimpleNamespace(platformName=lambda: "windows"))
    monkeypatch.delenv("DRIFOX_SERVO_SHARED_TEXTURE", raising=False)
    assert servo_view._allow_shared_surfaces()

    monkeypatch.setenv("DRIFOX_SERVO_SHARED_TEXTURE", "1")
    assert servo_view._allow_shared_surfaces()


def test_windows_surface_receiver_reuses_imported_handles():
    from app.widgets import servo_iosurface

    class FakeEgl:
        def __init__(self):
            self.created = []
            self.destroyed = []

        def eglCreatePbufferFromClientBuffer(self, display, kind, handle, config, attrs):
            self.created.append(int(handle.value))
            return len(self.created)

        def eglDestroySurface(self, display, surface):
            self.destroyed.append(surface)

    receiver = servo_iosurface.SurfaceReceiver.__new__(servo_iosurface.SurfaceReceiver)
    receiver._kind = "win32"
    receiver._egl = FakeEgl()
    receiver._display = 1
    receiver._config = 2
    receiver._windows_surfaces = servo_iosurface.OrderedDict()

    first = receiver._receive_windows(100, 50, {"handle": 17})
    again = receiver._receive_windows(100, 50, {"handle": 17})
    assert first is again
    assert receiver._egl.created == [17]

    receiver.release(first)
    assert receiver._egl.destroyed == []
    receiver.close()
    assert receiver._egl.destroyed == [1]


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


def test_paused_frame_drains_port_and_acks(surface_view):
    view, calls = surface_view
    view._frames_paused = True
    view._dispatch({"event": "surface_frame", "width": 100, "height": 50})
    assert calls == [("receive", 100, 50), ("presented", {}), ("release", 42)]


def test_resized_frame_scales_to_current_view(surface_view):
    """拖拽 resize 中到达的旧尺寸帧：全页视图按当前控件尺寸缩放呈现，不再丢弃。"""
    view, calls = surface_view
    view._dispatch({"event": "surface_frame", "width": 99, "height": 50})
    assert calls == [
        ("receive", 99, 50),
        ("blit", 42, 99, 50, 0, view.width(), view.height()),
        ("presented", {}),
        ("display",),
        ("release", 42),
    ]


def test_resized_frame_on_band_view_still_drains_port(surface_view):
    """长卡片分段视图的帧高随宽度变化，旧尺寸帧拉伸会错位，仍丢弃等匹配帧。"""
    view, calls = surface_view
    view._paint_y = 700
    view._dispatch({"event": "surface_frame", "width": 99, "height": 50})
    assert calls == [("receive", 99, 50), ("presented", {}), ("release", 42)]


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


def test_blit_texture_scales_to_destination():
    """共享纹理合成支持目标尺寸：源 100×50 铺到 200×100 的 FBO。"""
    from app.widgets import servo_iosurface

    blits = []

    class FakeGL:
        def glGenFramebuffers(self, count, out):
            pass

        def glBindFramebuffer(self, target, name):
            pass

        def glFramebufferTexture2D(self, target, attachment, texture_target, texture, level):
            pass

        def glCheckFramebufferStatus(self, target):
            return 0x8CD5

        def glDeleteFramebuffers(self, count, out):
            pass

        def glDisable(self, cap):
            pass

        def glBlitFramebuffer(self, *args):
            blits.append(args)

        def glFinish(self):
            pass

        def glGetError(self):
            return 0

    servo_iosurface._blit_texture(7, 100, 50, 1, 0x0DE1, FakeGL(), 200, 100)
    assert blits == [(0, 0, 100, 50, 0, 0, 200, 100, 0x4000, 0x2600)]


def test_surface_widget_present_scales_to_target(qtbot, monkeypatch):
    """旧尺寸帧：控件铺到目标逻辑尺寸，合成按目标物理尺寸缩放。"""
    from PyQt5.QtWidgets import QWidget
    from app.widgets import servo_iosurface

    parent = QWidget()
    parent._transparent = False
    qtbot.addWidget(parent)
    widget = servo_iosurface.SurfaceWidget(parent)
    calls = []
    monkeypatch.setattr(widget, "isValid", lambda: True)
    monkeypatch.setattr(widget, "makeCurrent", lambda: None)
    monkeypatch.setattr(widget, "doneCurrent", lambda: None)
    monkeypatch.setattr(widget, "update", lambda: None)
    monkeypatch.setattr(widget, "show", lambda: None)
    monkeypatch.setattr(servo_iosurface, "blit_surface", lambda *args: calls.append(args))
    ratio = widget.devicePixelRatioF()
    widget.present(42, 200, 100, 0, 300, 150)
    assert (widget.width(), widget.height()) == (300, 150)
    assert calls == [(42, 200, 100, widget.defaultFramebufferObject(), round(300 * ratio), round(150 * ratio))]
