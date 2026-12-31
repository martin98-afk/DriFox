"""Servo 视图进程边界与导航回归测试。"""

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import struct
import sys
import threading
from types import SimpleNamespace

from PyQt5.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QProcess, QProcessEnvironment, Qt, QTimer, QUrl
from PyQt5.QtGui import QColor, QImage, QMouseEvent, QNativeGestureEvent, QTouchDevice, QTouchEvent, QWheelEvent
import pytest

from plugins.qt_frontend.widgets.servo_view import (
    ServoView,
    _apply_servo_process_defaults,
    _canvas_options,
    _frame_buffer_capacity,
    _servo_diag_interval_ms,
    servo_host_path,
)


@pytest.mark.parametrize("platform", ("darwin", "win32", "linux", "other"))
def test_local_canvas_transport(platform):
    assert not _canvas_options(platform, "0")
    assert bool(_canvas_options(platform, None)) == (platform in ("darwin", "win32"))
    if platform == "win32":
        assert _canvas_options(platform, None) == {"canvas": True, "native_rows": False}
    options = _canvas_options(platform, "1")
    if platform == "other":
        assert not options
    else:
        assert options == {"canvas": True, "native_rows": platform == "darwin"}
        assert not _canvas_options(platform, "1", portable=True)["native_rows"]


@pytest.mark.parametrize("case", ("empty", "full", "busy", "retired", "partial", "flood"))
def test_history_pipe_drain_is_bounded(case):
    from plugins.qt_frontend.widgets.servo_view import _ChatServoProcess

    calls = []
    sizes = iter((0,) if case == "empty" else range(1000, -1, -1) if case == "flood" else (42, 17, 0))

    def publish(ms):
        calls.append(ms)
        # 处理回执时可能同步排入下一批，禁止嵌套推进。
        _ChatServoProcess._publish_handoff(proc)
        return case != "full"

    proc = SimpleNamespace(
        retiring=case == "retired", _publishing=case == "busy",
        state=lambda: QProcess.Running, bytesToWrite=lambda: next(sizes), waitForBytesWritten=publish,
    )
    _ChatServoProcess._publish_handoff(proc)
    assert calls == [0] * {"full": 1, "partial": 2, "flood": 12}.get(case, 0)
    assert proc._publishing == (case == "busy")


def test_servo_diagnostics_are_opt_in(monkeypatch):
    monkeypatch.delenv("DRIFOX_SERVO_DIAG_SECONDS", raising=False)
    assert _servo_diag_interval_ms() == 0
    monkeypatch.setenv("DRIFOX_SERVO_DIAG_SECONDS", "45")
    assert _servo_diag_interval_ms() == 45_000


def test_servo_layout_default_is_macos_only_and_respects_override():
    mac_environment = QProcessEnvironment()
    _apply_servo_process_defaults(mac_environment, "darwin")
    assert mac_environment.value("DRIFOX_SERVO_PREFS") == '{"layout_threads":2}'
    assert mac_environment.value("MallocSpaceEfficient") == "1"

    user_environment = QProcessEnvironment()
    user_environment.insert("DRIFOX_SERVO_PREFS", '{"layout_threads":4}')
    user_environment.insert("MallocSpaceEfficient", "0")
    _apply_servo_process_defaults(user_environment, "darwin")
    assert user_environment.value("MallocSpaceEfficient") == "0"
    assert user_environment.value("DRIFOX_SERVO_PREFS") == '{"layout_threads":4}'

    linux_environment = QProcessEnvironment()
    _apply_servo_process_defaults(linux_environment, "linux")
    assert not linux_environment.contains("DRIFOX_SERVO_PREFS")
    assert not linux_environment.contains("MallocSpaceEfficient")


@pytest.mark.skipif(sys.platform != "darwin", reason="Cocoa 单独派发触控板滚动与捏合")
def test_touchpad_contacts_do_not_reach_servo_or_cancel_a_touchscreen(qtbot, monkeypatch):
    view = ServoView()
    qtbot.addWidget(view)
    pad, screen = QTouchDevice(), QTouchDevice()
    pad.setType(QTouchDevice.TouchPad)
    screen.setType(QTouchDevice.TouchScreen)
    commands = []
    monkeypatch.setattr(view, "_send_pointer", lambda cmd, pos, **kw: commands.append((cmd, kw["phase"], kw["id"])))

    class Contacts(QTouchEvent):
        def touchPoints(self):
            return [
                SimpleNamespace(id=lambda: 1, pos=lambda: QPointF(40, 40), state=lambda: Qt.TouchPointPressed)
            ]

    view.event(Contacts(QEvent.TouchBegin, screen))
    view.event(Contacts(QEvent.TouchBegin, pad))
    view.event(QTouchEvent(QEvent.TouchCancel, pad))
    assert commands == [("touch", "Down", 1)]
    view.event(QTouchEvent(QEvent.TouchCancel, screen))
    assert commands[1:] == [("touch", "Cancel", 1)]


def test_system_servo_view_ignores_user_zoom(qtbot, qapp, monkeypatch):
    view = ServoView()
    qtbot.addWidget(view)
    device = QTouchDevice()
    device.setType(QTouchDevice.TouchPad)
    point = QPointF(40, 40)
    qapp.sendEvent(view, QNativeGestureEvent(Qt.ZoomNativeGesture, device, point, point, point, 0.5, 0, 0))
    assert view._page_zoom == 1.0
    sent = []
    monkeypatch.setattr(view, "_send_pointer", lambda cmd, pos, **kw: sent.append(cmd))
    wheel = QWheelEvent(point, point, QPoint(0, 120), QPoint(), Qt.NoButton, Qt.ControlModifier, Qt.ScrollUpdate, False)
    qapp.sendEvent(view, wheel)
    assert view._page_zoom == 1.0
    assert sent == ["wheel"]


def test_system_servo_view_ignores_multi_touch_pinch(qtbot, monkeypatch):
    view = ServoView()
    qtbot.addWidget(view)
    screen = QTouchDevice()
    screen.setType(QTouchDevice.TouchScreen)
    commands = []
    monkeypatch.setattr(view, "_send_pointer", lambda cmd, pos, **kw: commands.append((cmd, kw["phase"], kw["id"])))

    class Contacts(QTouchEvent):
        def touchPoints(self):
            return [
                SimpleNamespace(id=lambda i=i: i, pos=lambda: QPointF(40, 40), state=lambda: Qt.TouchPointPressed)
                for i in (1, 2)
            ]

    view.event(Contacts(QEvent.TouchBegin, screen))
    assert commands == []


def test_plugin_page_pinch_can_back_out_of_maximum(qtbot, qapp):
    from plugins.qt_frontend.widgets.plugin_webview import WebView

    page = WebView()
    qtbot.addWidget(page)
    device = QTouchDevice()
    device.setType(QTouchDevice.TouchPad)
    point = QPointF(40, 40)

    def pinch(delta):
        qapp.sendEvent(page._view, QNativeGestureEvent(Qt.ZoomNativeGesture, device, point, point, point, delta, 0, 0))

    page.setZoomFactor(4.8)
    pinch(0.25)
    assert page.zoomFactor() == page._view._page_zoom == 5.0
    pinch(-0.2)
    assert page.zoomFactor() == page._view._page_zoom == 4.0
    handled = []
    page.controlWheel.connect(lambda *args: handled.append(args))
    pinch(0.25)
    assert handled == [(1.25, 40, 40)]
    assert page.zoomFactor() == 4.0


def test_plugin_page_multi_touch_reaches_servo(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.plugin_webview import WebView

    page = WebView()
    qtbot.addWidget(page)
    screen = QTouchDevice()
    screen.setType(QTouchDevice.TouchScreen)
    commands = []
    monkeypatch.setattr(page._view, "_send_pointer", lambda cmd, pos, **kw: commands.append((cmd, kw["phase"], kw["id"])))

    class Contacts(QTouchEvent):
        def touchPoints(self):
            return [
                SimpleNamespace(id=lambda i=i: i, pos=lambda: QPointF(40, 40), state=lambda: Qt.TouchPointPressed)
                for i in (1, 2)
            ]

    page._view.event(Contacts(QEvent.TouchBegin, screen))
    assert commands == [("touch", "Down", 1), ("touch", "Down", 2)]


def test_local_and_remote_navigation_are_separate(qapp, tmp_path):
    remote = ServoView(remote=True)
    with pytest.raises(ValueError):
        remote.setUrl(QUrl.fromLocalFile(str(tmp_path / "page.html")))
    with pytest.raises(ValueError):
        remote.setHtml("<p>local</p>")
    local = ServoView()
    with pytest.raises(ValueError):
        local.setUrl(QUrl("https://example.org/"))


def test_shared_navigation_only_probes_executable_on_start(qtbot, monkeypatch, tmp_path):
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.widgets import servo_view

    owner = QWidget()
    qtbot.addWidget(owner)
    view = ServoView(owner, transparent=True, chat_owner=owner)
    probes, commands = [], []
    url = QUrl.fromLocalFile(str(tmp_path / "page.html"))
    monkeypatch.setattr(servo_view, "servo_host_path", lambda: probes.append("probe"))
    monkeypatch.setattr(view, "_open_shared_page", lambda: commands.append("create"))
    monkeypatch.setattr(view, "_send", lambda command, **kwargs: commands.append(command))
    monkeypatch.setattr(view._process, "state", lambda: QProcess.ProcessState.Starting)
    view.setUrl(url)
    assert not probes and not commands
    monkeypatch.setattr(view._process, "state", lambda: QProcess.ProcessState.Running)
    view.setUrl(url)
    view._page_created = view._ready = True
    view.setUrl(url)
    assert not probes and commands == ["create", "load"]
    monkeypatch.setattr(view._process, "state", lambda: QProcess.ProcessState.NotRunning)
    view.setUrl(url)
    assert probes == ["probe"] and "drifox-servo-host" in view._error


def test_frame_buffer_capacity_matches_pixel_bytes():
    assert _frame_buffer_capacity(1280 * 720 * 4, 128 * 1024 * 1024) == 1280 * 720 * 4
    assert _frame_buffer_capacity(0, 128 * 1024 * 1024) == 0
    assert _frame_buffer_capacity(256 * 1024 * 1024, 128 * 1024 * 1024) == 128 * 1024 * 1024


def test_full_frames_reuse_rgba_storage_without_channel_conversion(qtbot):
    view = ServoView()
    qtbot.addWidget(view)
    view._present_frame(bytearray([255, 0, 0, 255, 0, 255, 0, 255]), 2, 1, generation=7)

    bits = view._image.bits()
    bits.setsize(8)
    address = int(bits)
    assert view._image.format() == QImage.Format_RGBA8888_Premultiplied
    assert view._image.pixelColor(0, 0).name() == "#ff0000"
    assert view._image.pixelColor(1, 0).name() == "#00ff00"

    view._present_frame(bytearray([0, 0, 255, 255, 255, 255, 255, 255]), 2, 1, generation=7)

    bits = view._image.bits()
    bits.setsize(8)
    assert int(bits) == address
    assert view._image.pixelColor(0, 0).name() == "#0000ff"
    assert view._image.pixelColor(1, 0).name() == "#ffffff"


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_hover_uses_the_page_cursor(qtbot, qapp):
    view = ServoView()
    qtbot.addWidget(view)
    view.resize(320, 100)
    view.show()
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml("""<style>body{margin:0;display:flex}a,div{display:block;width:60px;height:50px}</style>
            <a href="#test">link</a><div style="cursor:text"></div><div style="cursor:grab"></div>
            <div style="cursor:default"></div>""")
    for x, shape in [
        (15, Qt.PointingHandCursor),
        (85, Qt.IBeamCursor),
        (145, Qt.OpenHandCursor),
        (205, Qt.ArrowCursor),
        (15, Qt.PointingHandCursor),
    ]:
        qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(x, 20), Qt.NoButton, Qt.NoButton, Qt.NoModifier))
        qtbot.waitUntil(lambda: view.cursor().shape() == shape, timeout=3000)


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
@pytest.mark.parametrize("from_file", [False, True])
def test_local_page_loads_relative_assets(qtbot, tmp_path, from_file):
    from plugins.qt_frontend.widgets.plugin_webview import WebView
    from tools.eol_guard import write_text_keep_eol

    directory = tmp_path / "中文 空格"
    directory.mkdir()
    image = QImage(17, 11, QImage.Format_RGB32)
    image.fill(QColor("#112233"))
    assert image.save(str(directory / "色块.png"))
    write_text_keep_eol(directory / "主题.css", "#target{color:rgb(1,2,3)}")
    write_text_keep_eol(directory / "组件.js", "window.scriptLoaded = true")
    html = (
        '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="主题.css">'
        '<script src="组件.js"></script><img id="target" src="色块.png">'
    )
    page = directory / "预览.html"
    write_text_keep_eol(page, html)
    view = WebView()
    qtbot.addWidget(view)
    with qtbot.waitSignal(view.loadFinished, timeout=15000) as loaded:
        if from_file:
            view.load(QUrl.fromLocalFile(str(page)))
        else:
            view.setHtml(html, QUrl.fromLocalFile(str(directory) + os.sep))
    assert loaded.args == [True]
    result = []
    view.page().runJavaScript(
        "[window.scriptLoaded, target.naturalWidth, getComputedStyle(target).color]", result.append
    )
    qtbot.waitUntil(lambda: bool(result))
    assert result == [[True, 17, "rgb(1, 2, 3)"]]


def test_start_failure_is_reported_and_document_released(qtbot, tmp_path):
    view = ServoView(executable=tmp_path / "missing-helper")
    qtbot.addWidget(view)
    with qtbot.waitSignal(view.renderFailed, timeout=3000):
        view.setHtml("<p>Servo</p>")
    document = Path(view._document.fileName())
    assert document.read_text(encoding="utf-8") == "<p>Servo</p>"
    view.deleteLater()
    qtbot.waitUntil(lambda: not document.exists(), timeout=3000)


@pytest.mark.parametrize("start_fails", [False, True])
def test_dispose_during_startup(qtbot, tmp_path, start_fails):
    view = ServoView()
    profile = Path(view._profile.path())
    executable = str(tmp_path / "missing-helper") if start_fails else sys.executable
    view._process.start(executable, ["-c", "import sys; sys.stdin.read()"])
    view.shutdownRenderer()
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    qtbot.waitUntil(lambda: not profile.exists(), timeout=5000)


@pytest.mark.parametrize("explicit_cleanup", [False, True])
def test_destroying_unresponsive_host_keeps_event_loop_responsive(qapp, qtbot, explicit_cleanup):
    view = ServoView()
    profile = Path(view._profile.path())
    process = view._process
    process.start(sys.executable, ["-c", "import time; time.sleep(30)"])
    qtbot.waitUntil(lambda: process.state() == QProcess.Running)
    finished = []
    process.finished.connect(lambda code, status: finished.append(status))
    if explicit_cleanup:
        view.shutdownRenderer()
        view.shutdownRenderer()
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    heartbeat = []
    QTimer.singleShot(0, lambda: heartbeat.append(process.state()))
    qtbot.waitUntil(lambda: bool(heartbeat))
    assert heartbeat == [QProcess.Running]
    qtbot.waitUntil(lambda: bool(finished) and not profile.exists(), timeout=5000)
    assert finished == [QProcess.CrashExit]


def test_application_teardown_reaps_live_host(tmp_path):
    import subprocess
    from textwrap import dedent

    # QApplication 销毁会结束整个 Qt 会话，用独立解释器验证宿主和临时目录都收尾。
    script = dedent("""
        import sys
        from pathlib import Path
        from PyQt5 import sip
        from PyQt5.QtWidgets import QApplication
        from plugins.qt_frontend.widgets.servo_view import ServoView

        app = QApplication([])
        view = ServoView()
        profile = Path(view._profile.path())
        view._process.start(sys.executable, ["-c", "import time; time.sleep(30)"])
        assert view._process.waitForStarted(3000)
        sip.delete(app)
        assert not profile.exists()
    """)
    result = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "DRIFOX_DATA_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "Destroyed while process" not in result.stderr


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_batch_dispose_preserves_live_view(qtbot):
    views = [ServoView() for _ in range(3)]
    for view in views:
        with qtbot.waitSignal(view.loadFinished, timeout=15000) as loaded:
            view.setHtml("<title>still live</title>")
        assert loaded.args == [True]
    live, *closed = views
    qtbot.addWidget(live)
    profiles = [Path(view._profile.path()) for view in closed]
    finished = []
    for view in closed:
        view._process.finished.connect(lambda code, status: finished.append(status))
        view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    results = []
    live.runJavaScript("document.title", results.append)
    qtbot.waitUntil(lambda: bool(results) and len(finished) == 2, timeout=10000)
    assert results == ["still live"]
    assert finished == [QProcess.NormalExit, QProcess.NormalExit]
    assert all(not profile.exists() for profile in profiles)


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_remote_redirect_does_not_forward_console_to_host(qtbot):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/document")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<!doctype html><title>remote page</title><body style='height:1800px'>"
                b"<script>console.log('host-action')</script></body>"
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever)
    worker.start()
    try:
        view = ServoView(remote=True)
        qtbot.addWidget(view)
        view.resize(320, 180)
        view.show()
        messages = []
        view.consoleMessage.connect(messages.append)
        with qtbot.waitSignal(view.loadFinished, timeout=30000) as loaded:
            view.setUrl(QUrl(f"http://127.0.0.1:{server.server_port}/redirect"))
        assert loaded.args == [True]
        result = []
        view.runJavaScript("[location.pathname, document.title]", result.append)
        qtbot.waitUntil(lambda: bool(result), timeout=5000)
        assert result == [["/document", "remote page"]]

        def has_thumb():
            ratio = view.devicePixelRatioF()
            return (
                not view._image.isNull()
                and view._image.pixelColor(round(314 * ratio), round(10 * ratio)).name() == "#777f8b"
            )

        qtbot.waitUntil(has_thumb)
        view.runJavaScript("window.scrollTo(0, 1200)")
        qtbot.waitUntil(lambda: not has_thumb())
        assert messages == []
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


@pytest.mark.skipif(sys.platform != "win32" or servo_host_path() is None, reason="需要 Windows Servo 宿主")
def test_gui_host_subsystem():
    with servo_host_path().open("rb") as binary:
        binary.seek(0x3C)
        (pe_offset,) = struct.unpack("<I", binary.read(4))
        binary.seek(pe_offset)
        assert binary.read(4) == b"PE\0\0"
        binary.seek(pe_offset + 24 + 68)
        assert struct.unpack("<H", binary.read(2)) == (2,)  # IMAGE_SUBSYSTEM_WINDOWS_GUI


@pytest.mark.skipif(sys.platform != "win32" or servo_host_path() is None, reason="需要 Windows Servo 宿主")
@pytest.mark.parametrize("graphics", ["auto", "warp"])
def test_chinese_fallback_renders_distinct_glyphs(qtbot, monkeypatch, graphics):
    if graphics == "warp":
        monkeypatch.setenv("DRIFOX_SERVO_GRAPHICS", "warp")
    else:
        monkeypatch.delenv("DRIFOX_SERVO_GRAPHICS", raising=False)
    fonts = Path(os.environ["WINDIR"]) / "Fonts"
    if not any((fonts / file).exists() for file in ("msyh.ttc", "simsun.ttc", "NotoSansSC-VF.ttf")):
        pytest.skip("系统未安装测试所需的简体中文字体")
    chars = "现状按钮撤销图标查看差异快速复制降噪宽度"
    view = ServoView()
    qtbot.addWidget(view)
    view.resize(len(chars) * 32, 96)
    view.show()
    css = (
        "body{margin:0;background:white;color:black}div{height:32px}"
        "span,button{display:inline-block;width:32px;height:32px;margin:0;padding:0;"
        "border:0;background:white;color:black;text-align:center;font:24px/32px Arial}"
        ".bold span{font-weight:bold}"
    )
    rows = "".join(
        f'<div class="{mode}">' + "".join(f"<{tag}>{c}</{tag}>" for c in chars) + "</div>"
        for tag, mode in (("span", "normal"), ("span", "bold"), ("button", "button"))
    )
    with qtbot.waitSignal(view.loadFinished, timeout=10000):
        view.setHtml(f'<meta charset="utf-8"><style>{css}</style>{rows}')

    def all_glyphs_are_distinct():
        picture = view.grab().toImage()
        scale = view.devicePixelRatioF()
        for row in range(3):
            glyphs = set()
            for col in range(len(chars)):
                image = picture.copy(
                    round(col * 32 * scale), round(row * 32 * scale), round(32 * scale), round(32 * scale)
                )
                glyphs.add(hashlib.sha256(image.constBits().asstring(image.byteCount())).digest())
            if len(glyphs) < len(chars):
                return False
        return True

    qtbot.waitUntil(all_glyphs_are_distinct, timeout=5000)


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
@pytest.mark.parametrize("nested", [False, True])
def test_scrollbar_draws_and_drags(qtbot, qapp, nested):
    view = ServoView()
    qtbot.addWidget(view)
    view.resize(320, 180)
    view.show()
    style = "width:200px;height:120px;overflow:auto" if nested else ""
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml(
            f'<!doctype html><body style="margin:0;background:white"><section style="{style}">'
            '<div style="height:1200px;width:700px;background:#fff"></div></section></body>'
        )
    x, y = (194, 12) if nested else (314, 12)

    def move(x, y, buttons):
        qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(x, y), Qt.NoButton, buttons, Qt.NoModifier))

    def color_at(x, y):
        ratio = view.devicePixelRatioF()
        return (
            not view._image.isNull() and view._image.pixelColor(round(x * ratio), round(y * ratio)).name() == "#777f8b"
        )

    move(x - 20, y, Qt.NoButton)
    qtbot.waitUntil(lambda: color_at(x, y), timeout=7000)
    qtbot.mousePress(view, Qt.LeftButton, pos=QPoint(x, y))
    # Qt 会把拖动期间的视口外事件送回按下时的控件。
    outside_x = view.width() + 30
    move(outside_x, y + 30, Qt.LeftButton)
    qtbot.waitUntil(lambda: color_at(x, y + 30) and not color_at(x, y))
    move(outside_x, y + 60, Qt.LeftButton)
    qtbot.waitUntil(lambda: color_at(x, y + 60) and not color_at(x, y + 30))
    qtbot.mouseRelease(view, Qt.LeftButton, pos=QPoint(outside_x, y + 60))
    target = "document.querySelector('section')" if nested else "document.scrollingElement"
    result = []
    view.runJavaScript(f"{target}.scrollTop", result.append)
    qtbot.waitUntil(lambda: bool(result))
    assert result[0] > 200

    # 回到页面后，等 DOM 实际收到移动，再检查按键和滚动位置。
    view.runJavaScript("window.addEventListener('mousemove', e => window.returnButtons = e.buttons, {once:true})")
    move(x, y, Qt.NoButton)
    returned = []

    def read_return():
        view.runJavaScript(f"[window.returnButtons, {target}.scrollTop]", returned.append)
        qtbot.waitUntil(lambda: bool(returned))
        buttons, offset = returned.pop()
        if buttons is None:
            return False
        assert (buttons, offset) == (0, result[0])
        return True

    qtbot.waitUntil(read_return)

    x, y = (12, 114) if nested else (12, 174)
    qtbot.waitUntil(lambda: color_at(x, y))
    qtbot.mousePress(view, Qt.LeftButton, pos=QPoint(x, y))
    move(x + 65, -20, Qt.LeftButton)
    qtbot.mouseRelease(view, Qt.LeftButton, pos=QPoint(x + 65, -20))
    qtbot.waitUntil(lambda: color_at(x + 65, y) and not color_at(x, y))
    result.clear()
    view.runJavaScript(f"{target}.scrollLeft", result.append)
    qtbot.waitUntil(lambda: bool(result))
    assert result[0] > 100

    view.runJavaScript(f"{target}.scrollTop = 0")
    x, y = (194, 12) if nested else (314, 12)
    qtbot.waitUntil(lambda: color_at(x, y))
    point = QPointF(80, 58)
    move(point.x(), point.y(), Qt.NoButton)
    for _ in range(4):
        qapp.sendEvent(
            view,
            QWheelEvent(point, point, QPoint(), QPoint(0, -120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False),
        )
    qtbot.waitUntil(lambda: not color_at(x, y))
    result.clear()
    view.runJavaScript(f"{target}.scrollTop", result.append)
    qtbot.waitUntil(lambda: bool(result))
    assert result[0] > 0


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_welcome_glyph_repaints_in_theme_color(qtbot):
    from collections import Counter
    from plugins.qt_frontend.utils.theme_refresh import welcome_icon_css

    view = ServoView()
    qtbot.addWidget(view)
    view.resize(80, 60)
    view.show()
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml(
            "<style>body{margin:0;background:white}span{display:block;width:40px;height:40px}</style>"
            "<style id='icons'></style><span class='welcome-session-glyph'></span>"
        )
    import json

    for color in ("#112233", "#ddbb99"):
        done = []
        css = welcome_icon_css(color, color)
        view.runJavaScript("document.getElementById('icons').textContent=" + json.dumps(css), done.append)
        qtbot.waitUntil(lambda: bool(done))

        def has_stroke():
            frames = []
            view.captureFrame(frames.append)
            qtbot.waitUntil(lambda: bool(frames))
            image = frames[0]
            colors = Counter(image.pixelColor(x, y).name() for x in range(40) for y in range(40))
            return colors[color] > 5

        qtbot.waitUntil(has_stroke, timeout=8000)


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_shared_chat_host_routes_frames_and_isolates_navigation(qtbot, qapp, tmp_path):
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.widgets.servo_view import chat_servo_owner

    class ChatOwner(QWidget):
        _shares_chat_servo = True

    owner = ChatOwner()
    qtbot.addWidget(owner)
    owner.resize(560, 120)
    viewers = [ServoView(owner, transparent=True, chat_owner=chat_servo_owner(owner)) for _ in range(4)]
    for index, viewer in enumerate(viewers):
        viewer.setGeometry(index * 135, 0, 128, 100)
        viewer.show()
    owner.show()

    for index, viewer in enumerate(viewers):
        with qtbot.waitSignal(viewer.loadFinished, timeout=15000) as loaded:
            viewer.setHtml(
                f'<html><body style="margin:0;background:rgb({40 * index},23,41)">'
                f"<span>shared view {index}</span></body></html>"
            )
        assert loaded.args == [True]

    expected_pixels = [(40 * index, 23, 41) for index in range(4)]
    qtbot.waitUntil(
        lambda: all(
            not viewer._image.isNull() and viewer._image.pixelColor(10, 90).getRgb()[:3] == expected
            for viewer, expected in zip(viewers, expected_pixels)
        ),
        timeout=8000,
    )
    process_ids = {viewer._process.processId() for viewer in viewers}
    assert len(process_ids) == 1

    viewers[1].runJavaScript("document.body.style.color = 'red'")
    result = []
    viewers[1].runJavaScript("getComputedStyle(document.body).color", result.append)
    qtbot.waitUntil(lambda: bool(result))
    assert result == ["rgb(255, 0, 0)"]
    untouched = []
    viewers[2].runJavaScript("getComputedStyle(document.body).color", untouched.append)
    qtbot.waitUntil(lambda: bool(untouched))
    assert untouched == ["rgb(0, 0, 0)"]

    shared_process = viewers[0]._process
    viewers[1].deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    remaining = []
    viewers[2].runJavaScript("document.body.innerText", remaining.append)
    qtbot.waitUntil(lambda: bool(remaining))
    assert remaining == ["shared view 2"]
    assert viewers[0]._process is viewers[2]._process is viewers[3]._process is shared_process
    assert shared_process.state() == QProcess.Running


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_shared_host_restart_and_window_isolation(qtbot):
    from PyQt5.QtWidgets import QWidget

    owners = [QWidget(), QWidget()]
    for owner in owners:
        qtbot.addWidget(owner)
    views = [ServoView(owner, transparent=True, chat_owner=owner) for owner in (owners[0], owners[0], owners[1])]
    loaded = [[] for _ in views]
    for index, view in enumerate(views):
        view.loadFinished.connect(loaded[index].append)
        view.setHtml(f"<title>卡片{index}</title>")
    qtbot.waitUntil(lambda: all(events == [True] for events in loaded), timeout=15000)
    shared = views[0]._process
    assert shared is views[1]._process and shared.processId() != views[2]._process.processId()
    pid = shared.processId()
    shared.kill()
    qtbot.waitUntil(lambda: loaded == [[True, False], [True, False], [True]])
    views[0].setHtml("<title>重新加载</title>")
    qtbot.waitUntil(lambda: loaded == [[True, False, True], [True, False, True], [True]], timeout=15000)
    assert shared.processId() != pid
    results = {}
    for index, view in enumerate(views):
        view.runJavaScript("document.title", lambda value, key=index: results.update({key: value}))
    qtbot.waitUntil(lambda: len(results) == 3)
    assert results == {0: "重新加载", 1: "卡片1", 2: "卡片2"}


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_shared_frame_updates_only_changed_rows_and_preserves_pixels(qtbot, monkeypatch):
    view = ServoView(transparent=True)
    qtbot.addWidget(view)
    view.resize(200, 160)
    view.show()
    rows = []
    present = view._present_frame

    def record(pixels, width, height, first=0, end=None, generation=None, first_col=0, end_col=None):
        present(pixels, width, height, first, end, generation, first_col, end_col)
        if generation is not None:
            rows.append((first, end, first_col, end_col))

    monkeypatch.setattr(view, "_present_frame", record)
    view.setHtml(
        "<style>*{margin:0}#stripe{width:12px;height:12px;background:red}"
        "header{height:90px;background:blue}</style>"
        '<header></header><div id="stripe"></div>'
    )
    dpr = view.devicePixelRatioF()
    x, y = round(5 * dpr), round(96 * dpr)
    qtbot.waitUntil(lambda: view._image.height() > y and view._image.pixelColor(x, y).name() == "#ff0000")
    rows.clear()
    view.runJavaScript("document.getElementById('stripe').style.background='transparent'")
    qtbot.waitUntil(lambda: view._image.pixelColor(x, y).alpha() == 0)
    assert view._image.pixelColor(x, round(40 * dpr)).name() == "#0000ff"
    assert any(round(90 * dpr) - 1 <= first < end <= round(102 * dpr) + 1 for first, end, _, _ in rows)
    assert any(first_col > 0 or end_col < view._image.width() for _, _, first_col, end_col in rows)
    view.setFramesPaused(True)
    view.setFramesPaused(False)
    qtbot.waitUntil(lambda: view._image.height() > y and view._image.pixelColor(x, round(40 * dpr)).name() == "#0000ff")
    assert view._image.pixelColor(x, y).alpha() == 0


def test_shared_frame_is_acknowledged_after_copy_without_waiting_for_paint(qtbot, monkeypatch):
    view = ServoView()
    qtbot.addWidget(view)
    acknowledgements = []
    monkeypatch.setattr(view, "_send", lambda command, **fields: acknowledgements.append(command))

    pixels = bytes((255, 0, 0, 255)) * 16
    view._present_frame(pixels, 4, 4, generation=1)

    assert acknowledgements == ["presented"]
    assert view._image.pixelColor(1, 1).name() == "#ff0000"
    assert view._image.format() == QImage.Format_RGBA8888_Premultiplied


def test_resume_resends_unchanged_viewport_before_unpausing(qtbot, monkeypatch):
    view = ServoView()
    qtbot.addWidget(view)
    view.resize(320, 180)
    scale = view.devicePixelRatioF()
    width, height = round(view.width() * scale), round(view.height() * scale)
    view._frames_paused = True
    view._last_resize = (width, height, scale)
    commands = []
    monkeypatch.setattr(view, "_send", lambda command, **fields: commands.append((command, fields)))
    monkeypatch.setattr(view, "_resize_frame_mapping", lambda size: None)

    view.setFramesPaused(False)

    resize_index = next(index for index, (command, _) in enumerate(commands) if command == "resize")
    unpause_index = next(
        index
        for index, (command, fields) in enumerate(commands)
        if command == "pause_frames" and fields["paused"] is False
    )
    assert commands[resize_index][1] == {"width": width, "height": height, "scale": scale}
    assert resize_index < unpause_index


@pytest.mark.parametrize(("ratio", "region"), [(1.0, (2, 0, 1, 3)), (1.25, (1, 0, 2, 3)), (2.0, (1, 0, 1, 2))])
def test_dirty_rectangle_updates_only_the_changed_pixel_region(qtbot, monkeypatch, ratio, region):
    view = ServoView()
    qtbot.addWidget(view)
    # 映射按物理像素更新，Qt 刷新范围按逻辑坐标向外取整。
    monkeypatch.setattr(view, "devicePixelRatioF", lambda: ratio)
    acknowledgements = []
    updates = []
    monkeypatch.setattr(view, "_send", lambda command, **kwargs: acknowledgements.append(command))
    monkeypatch.setattr(view, "update", lambda *args: updates.append(args))
    full_frame = bytes((0, 0, 0, 255)) * (4 * 3)
    view._present_frame(full_frame, 4, 3, generation=9)
    updates.clear()
    changed = bytearray(full_frame)
    changed[(1 * 4 + 2) * 4 : (1 * 4 + 3) * 4] = bytes((255, 0, 0, 255))

    view._present_frame(changed, 4, 3, first=0, end=3, generation=9, first_col=2, end_col=3)

    assert view._image.pixelColor(2, 1).name() == "#ff0000"
    assert view._image.pixelColor(1, 1).name() == "#000000"
    assert updates == [region]
    assert acknowledgements == ["presented", "presented"]


def test_native_rows_switch_back_to_rgba_without_stale_columns(qtbot, monkeypatch):
    view = ServoView()
    qtbot.addWidget(view)
    acknowledgements = []
    monkeypatch.setattr(view, "_send", lambda command, **kwargs: acknowledgements.append(command))
    pixels = bytearray([11, 40, 220, 255] * 2)
    monkeypatch.setattr(view, "_frame_mapping", pixels)
    view._native_rows = True
    view._present_frame(pixels, 2, 1, generation=8)
    pixels[:4] = bytes([0, 0, 0, 255])
    assert view._image.pixelColor(0, 0).getRgb() == (220, 40, 11, 255)
    view._present_frame(pixels, 2, 1, 0, 1, 8, 0, 1)
    assert view._image.pixelColor(0, 0).name() == "#000000"
    assert view._image.pixelColor(1, 0).getRgb() == (220, 40, 11, 255)
    # 同代次切回 RGBA 时，脏区之外的列也必须按新格式重新读入。
    view._native_rows = False
    view._present_frame(pixels, 2, 1, 0, 1, 8, 0, 1)
    assert view._image.pixelColor(1, 0).getRgb() == (11, 40, 220, 255)
    assert acknowledgements == ["presented"] * 3
    view._frame_mapping = None


def test_full_frame_copy_keeps_rgba_format_and_owns_pixels(qtbot, monkeypatch):
    view = ServoView()
    qtbot.addWidget(view)
    acknowledgements = []
    monkeypatch.setattr(view, "_send", lambda command, **fields: acknowledgements.append(command))

    pixels = bytearray((12, 34, 56, 255)) * 4
    view._present_frame(pixels, 2, 2)
    pixels[:] = bytes(len(pixels))

    assert view._image.format() == QImage.Format_RGBA8888_Premultiplied
    assert view._image.pixelColor(0, 0).getRgb() == (12, 34, 56, 255)
    assert acknowledgements == ["presented"]


def test_chat_servo_owner_is_shared_across_windows(qapp, monkeypatch):
    """全局消息共用同一个 Servo 宿主属主：跨窗口返回同一实例。"""
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.widgets import servo_view

    monkeypatch.delenv("DRIFOX_SHARED_SERVO", raising=False)
    monkeypatch.setattr(servo_view, "_global_chat_servo_owner", None)

    class ChatOwner(QWidget):
        _shares_chat_servo = True

    first, second = ChatOwner(), ChatOwner()
    owner = servo_view.chat_servo_owner(first)
    assert owner is not None
    assert servo_view.chat_servo_owner(second) is owner
    monkeypatch.setenv("DRIFOX_SHARED_SERVO", "0")
    assert servo_view.chat_servo_owner(first) is None


def test_shared_remote_process_closes_last_view_before_idle_reuse(qapp, tmp_path):
    """最后一个视图销毁后 5s 内重建会复用宿主进程，旧视图必须已发 close_view。"""
    import json

    from PyQt5.QtCore import QObject
    from plugins.qt_frontend.widgets.servo_view import _ChatServoProcess

    profile = SimpleNamespace(path=lambda: str(tmp_path), remove=lambda: None, isValid=lambda: True)
    process = _ChatServoProcess(profile, remote=True)
    writes = []
    process.state = lambda: QProcess.Running
    process.write = lambda data: writes.append(json.loads(data)) or len(data)

    views = [QObject(), QObject()]
    for view in views:
        view._profile = profile
    view_ids = [process.attach(view) for view in views]
    try:
        process.detach(view_ids[0], profile)
        assert writes == [{"command": "close_view", "view_id": view_ids[0]}]
        assert not process._idle_close.isActive()

        process.detach(view_ids[1], profile)
        assert writes[-1] == {"command": "close_view", "view_id": view_ids[1]}
        assert process._idle_close.isActive()
    finally:
        process._idle_close.stop()
        process.retiring = True
        process.deleteLater()


def test_parent_deletion_detaches_each_shared_view_once(qapp, tmp_path):
    """父控件连带销毁共享视图时，已显式关闭的页面不得重复发送关闭命令。"""
    import json

    from PyQt5 import sip
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.widgets.servo_view import _ChatServoProcess

    parent = QWidget()
    profile = SimpleNamespace(path=lambda: str(tmp_path), remove=lambda: None, isValid=lambda: True)
    process = _ChatServoProcess(profile, remote=True)
    writes = []
    process.state = lambda: QProcess.Running
    process.write = lambda data: writes.append(json.loads(data)) or len(data)
    first, second = [process.attach(QWidget(parent)) for _ in range(2)]
    try:
        process.detach(first)
        sip.delete(parent)
        assert not process.views
        assert writes == [{"command": "close_view", "view_id": key} for key in (first, second)]
    finally:
        process._idle_close.stop()
        process.retiring = True
        process.deleteLater()


def test_shared_process_diag_polls_debug_stats(qapp, monkeypatch, tmp_path):
    """诊断轮询向 live view 发 debug_stats 并把摘要写入日志。"""
    from PyQt5.QtCore import QObject
    from plugins.qt_frontend.widgets import servo_view
    from plugins.qt_frontend.widgets.servo_view import _ChatServoProcess

    profile = SimpleNamespace(path=lambda: str(tmp_path), remove=lambda: None, isValid=lambda: True)
    process = _ChatServoProcess(profile, remote=True)
    process.state = lambda: QProcess.Running
    view = QObject()
    view._profile = profile
    view._closed = False
    view._url = ""
    process.attach(view)
    calls = []
    infos = []

    def fake_request(callback):
        calls.append(1)
        callback(
            {
                "pid": os.getpid(),
                "views": [
                    {
                        "view_id": 1,
                        "shared_texture": "dxgi",
                        "readback_bytes": 2 * 1048576,
                        "frame_buffer_bytes": 3 * 1048576,
                        "document": "file:///card.html",
                    }
                ],
            }
        )

    view.requestDebugStats = fake_request
    monkeypatch.setattr(servo_view, "logger", SimpleNamespace(info=lambda msg: infos.append(str(msg))))
    try:
        process._log_diag()
        assert calls == [1]
        assert any(
            "views=1" in line and "readback=2.0MiB" in line and "frame=3.0MiB" in line for line in infos
        )
        assert any("attached_total=1 handles=" in line for line in infos)
        assert any("view=1" in line and "shared_texture=dxgi" in line and "file:///card.html" in line for line in infos)
        process._on_debug_stats(
            {
                "pid": os.getpid(),
                "canvas_scratch_bytes": 1048576,
                "views": [{"readback_bytes": 1048576}, {"readback_bytes": 1048576}],
            }
        )
        assert any("views=2" in line and "readback=3.0MiB" in line for line in infos)
    finally:
        process._diag_timer.stop()
        process.retiring = True
        process.deleteLater()


def test_late_hide_and_focus_out_after_wrapper_cleanup(qapp):
    """Qt 销毁父窗口期间仍可能对只剩 QWidget 的 Python 包装发送事件。"""
    from PyQt5.QtGui import QFocusEvent, QHideEvent
    from PyQt5.QtWidgets import QWidget

    view = ServoView.__new__(ServoView)
    QWidget.__init__(view)
    view.focusOutEvent(QFocusEvent(QEvent.FocusOut))
    view.hideEvent(QHideEvent())
    view.deleteLater()
