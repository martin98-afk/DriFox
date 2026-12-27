"""不创建原生窗口或 GL 上下文，检查帧传输协议和降级行为。"""

import ctypes as c
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from plugins.qt_frontend.widgets import servo_view
from plugins.qt_frontend.widgets.servo_view import ServoView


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


@pytest.mark.parametrize(
    "platform,window",
    [("darwin", "cocoa"), ("linux", "xcb"), ("win32", "windows")],
)
def test_shared_texture_is_disabled(monkeypatch, platform, window):
    monkeypatch.setattr(servo_view, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(servo_view, "QGuiApplication", SimpleNamespace(platformName=lambda: window))
    monkeypatch.delenv("DRIFOX_SERVO_SHARED_TEXTURE", raising=False)
    assert not servo_view._allow_shared_surfaces()

    monkeypatch.setenv("DRIFOX_SERVO_SHARED_TEXTURE", "1")
    assert not servo_view._allow_shared_surfaces()


@pytest.fixture
def windows_receiver(monkeypatch):
    from plugins.qt_frontend.widgets import servo_iosurface as surfaces

    egl, gl = Mock(), Mock()
    egl.eglGetCurrentDisplay.return_value = 0x100000001
    egl.eglQueryString.return_value = b"EGL_ANGLE_d3d_share_handle_client_buffer"
    egl.eglGetError.return_value = 0x300C
    egl.eglCreatePbufferFromClientBuffer.return_value = 0x100000003

    def choose(display, attrs, configs, capacity, count):
        assert display == 0x100000001
        assert list(attrs)[-1] == 0x3038
        options = dict(zip(attrs[:-1:2], attrs[1::2], strict=True))
        assert 0x3031 not in options and 0x303A not in options
        c.cast(count, c.POINTER(c.c_int))[0] = 2
        if configs is not None:
            assert capacity == 2
            configs[:] = (0x100000002, 0x100000004)
        return 1

    egl.eglChooseConfig.side_effect = choose
    monkeypatch.setattr(c, "WinDLL", lambda path: egl if path.endswith("libEGL.dll") else gl, raising=False)
    monkeypatch.setattr(surfaces, "_blit_texture", Mock())
    receiver = surfaces.SurfaceReceiver.__new__(surfaces.SurfaceReceiver)
    receiver._kind = "win32"
    receiver._windows_surfaces = surfaces.OrderedDict()
    receiver._init_windows()
    yield receiver
    receiver.close()


def test_windows_surface_receiver_reuses_imported_handles(windows_receiver):
    from plugins.qt_frontend.widgets import servo_iosurface as surfaces

    receiver = windows_receiver
    egl = receiver._egl
    create = egl.eglCreatePbufferFromClientBuffer
    assert create.restype is c.c_void_p
    assert create.argtypes == [c.c_void_p, c.c_uint, c.c_void_p, c.c_void_p, c.POINTER(c.c_int)]
    for function in (egl.eglBindTexImage, egl.eglReleaseTexImage, egl.eglDestroySurface):
        assert function.argtypes[:2] == [c.c_void_p, c.c_void_p]

    event = {"handle": 0xC00021C2, "pixel": [1, 2, 3, 4]}
    first = receiver.receive(100, 50, event)
    egl.eglGetCurrentDisplay.assert_not_called()
    create.assert_not_called()
    surfaces.blit_surface(first, 100, 50, 7)
    receiver.release(first)
    again = receiver.receive(100, 50, event)
    assert first is again
    surfaces.blit_surface(again, 100, 50, 7)
    assert create.call_count == 1
    display, kind, handle, config, attrs = create.call_args.args
    assert (display, kind, handle.value, config) == (0x100000001, 0x3200, 0xC00021C2, 0x100000002)
    assert list(attrs) == [0x3057, 100, 0x3056, 50, 0x3080, 0x305E, 0x3081, 0x305F, 0x3038]
    expected = [call(display, 0x100000003, 0x3084)] * 2
    assert egl.eglBindTexImage.call_args_list == egl.eglReleaseTexImage.call_args_list == expected
    egl.eglDestroySurface.assert_not_called()
    receiver.close()
    egl.eglDestroySurface.assert_called_once_with(display, 0x100000003)


def test_windows_import_remembers_matching_config(windows_receiver):
    receiver = windows_receiver
    create = receiver._egl.eglCreatePbufferFromClientBuffer
    create.side_effect = [None, 11, 12]
    for handle in (0x80000A82, 0x400008C2):
        receiver._import_windows(receiver.receive(100, 50, {"handle": handle}))
    assert [args.args[3] for args in create.call_args_list] == [0x100000002, 0x100000004, 0x100000004]
    assert [args.args[2].value for args in create.call_args_list] == [0x80000A82, 0x80000A82, 0x400008C2]


def test_windows_failed_import_reports_egl_error_and_does_not_cache(windows_receiver):
    receiver = windows_receiver
    receiver._egl.eglCreatePbufferFromClientBuffer.return_value = None
    ref = receiver.receive(100, 50, {"handle": 0x80000A82})
    with pytest.raises(OSError, match="eglCreatePbufferFromClientBuffer.*0x300c.*0x80000a82"):
        receiver._import_windows(ref)
    assert not receiver._windows_surfaces


def test_windows_blit_releases_texture_and_keyed_mutex_on_error(windows_receiver, monkeypatch):
    from plugins.qt_frontend.widgets import servo_iosurface as surfaces

    receiver = windows_receiver
    egl = receiver._egl
    events = []
    # 用本机 C 回调模拟 IDXGIKeyedMutex 的两个方法，不依赖 Windows 或驱动。
    monkeypatch.setattr(c, "WINFUNCTYPE", c.CFUNCTYPE, raising=False)
    acquire = c.CFUNCTYPE(c.c_int32, c.c_void_p, c.c_uint64, c.c_uint32)(
        lambda ptr, key, timeout: events.append(("acquire", key, timeout)) or 0
    )
    release = c.CFUNCTYPE(c.c_int32, c.c_void_p, c.c_uint64)(lambda ptr, key: events.append(("release", key)) or 0)
    methods = (c.c_void_p * 10)()
    methods[8], methods[9] = c.cast(acquire, c.c_void_p), c.cast(release, c.c_void_p)
    mutex = c.pointer(c.cast(methods, c.c_void_p))

    @c.CFUNCTYPE(c.c_uint, c.c_void_p, c.c_void_p, c.c_int, c.POINTER(c.c_void_p))
    def query(display, surface, attr, out):
        events.append(("query", attr))
        out[0] = c.cast(mutex, c.c_void_p)
        return 1

    egl.eglQueryString.return_value += b" EGL_ANGLE_keyed_mutex"
    egl.eglGetProcAddress.return_value = c.cast(query, c.c_void_p).value
    egl.eglBindTexImage.side_effect = lambda *args: events.append("bind") or 1
    egl.eglReleaseTexImage.side_effect = lambda *args: events.append("unbind") or 1
    surfaces._blit_texture.side_effect = OSError("blit failed")
    with pytest.raises(OSError, match="blit failed"):
        surfaces.blit_surface(receiver.receive(100, 50, {"handle": 17}), 100, 50, 7)
    assert events == [("query", 0x33A2), ("acquire", 0, 16), "bind", "unbind", ("release", 0)]
    receiver._gles.glDeleteTextures.assert_called_once()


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


def test_resized_frame_scales_to_current_view(surface_view, monkeypatch):
    """非 Windows：拖拽 resize 中到达的旧尺寸帧按当前控件尺寸缩放呈现，不再丢弃。"""
    monkeypatch.setattr(servo_view.sys, "platform", "darwin")
    view, calls = surface_view
    view._dispatch({"event": "surface_frame", "width": 99, "height": 50})
    assert calls == [
        ("receive", 99, 50),
        ("blit", 42, 99, 50, 0, view.width(), view.height()),
        ("presented", {}),
        ("display",),
        ("release", 42),
    ]


def test_resized_frame_dropped_on_windows_angle(surface_view, monkeypatch):
    """Windows ANGLE 的 glBlitFramebufferANGLE 不支持缩放 blit，旧尺寸帧丢弃等匹配帧。"""
    monkeypatch.setattr(servo_view.sys, "platform", "win32")
    view, calls = surface_view
    view._dispatch({"event": "surface_frame", "width": 99, "height": 50})
    assert calls == [("receive", 99, 50), ("presented", {}), ("release", 42)]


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
    from plugins.qt_frontend.widgets import servo_iosurface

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

def test_blit_texture_prefers_angle_blit_extension():
    """Qt 的 ANGLE 是 ES2 上下文：核心 glBlitFramebuffer 会 GL_INVALID_OPERATION，优先扩展入口。"""
    from plugins.qt_frontend.widgets import servo_iosurface

    calls = []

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
            calls.append("core")

        def glBlitFramebufferANGLE(self, *args):
            calls.append("angle")

        def glFinish(self):
            pass

        def glGetError(self):
            return 0

    servo_iosurface._blit_texture(7, 100, 50, 1, 0x0DE1, FakeGL(), 200, 100)
    assert calls == ["angle"]



def test_blit_texture_ignores_stale_gl_errors():
    """调用方遗留在上下文里的旧 GL 错误不能误判成共享纹理合成失败。"""
    from plugins.qt_frontend.widgets import servo_iosurface

    calls = []
    queue = [0x502, 0]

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

        def glBlitFramebufferANGLE(self, *args):
            calls.append(args)

        def glFinish(self):
            pass

        def glGetError(self):
            return queue.pop(0) if queue else 0

    servo_iosurface._blit_texture(7, 100, 50, 1, 0x0DE1, FakeGL(), 200, 100)
    assert calls == [(0, 0, 100, 50, 0, 0, 200, 100, 0x4000, 0x2600)]


def test_surface_widget_present_scales_to_target(qtbot, monkeypatch):
    """旧尺寸帧：控件铺到目标逻辑尺寸，合成按目标物理尺寸缩放。"""
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.widgets import servo_iosurface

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
