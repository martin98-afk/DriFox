"""用真实宿主验证 Qt 输入、表单回执、Web API 和帧传输。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import select
import socket
import sys
from threading import Thread

import pytest
from PyQt5.QtCore import QPoint, QProcess, Qt, QUrl
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtWidgets import QApplication, QColorDialog, QFileDialog, QInputDialog, QLineEdit, QListWidget, QMessageBox

from plugins.qt_frontend.widgets.plugin_webview import WebView
from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要构建 Servo 宿主")


@pytest.fixture
def page(qtbot, request, monkeypatch):
    # 宿主只在启动时读取环境变量，必须在创建页面之前开启用例所需的可选能力。
    mode = getattr(request, "param", "")
    if mode == "webgpu":
        monkeypatch.setenv("DRIFOX_SERVO_PREFS", '{"dom_webgpu_enabled":true,"layout_threads":2}')
    if mode == "debugger":
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        monkeypatch.setenv("DRIFOX_SERVO_DEVTOOLS_PORT", str(port))
    widget = WebView(isolated=bool(mode))
    qtbot.addWidget(widget)
    widget.resize(360, 180)
    widget.show()
    with qtbot.waitSignal(widget.loadFinished, timeout=20000):
        widget.setHtml("<input id='field'><canvas id='canvas' width='8' height='8'></canvas>")
    return widget


def evaluate(page, qtbot, script):
    result = []
    page.page().runJavaScript(script, result.append)
    qtbot.waitUntil(lambda: bool(result), timeout=8000)
    return result[0]


def test_ready_received_before_qprocess_started(qtbot, monkeypatch):
    view = ServoView()
    qtbot.addWidget(view)
    view._url = "about:blank"
    state = QProcess.Starting
    monkeypatch.setattr(view._process, "state", lambda: state)
    monkeypatch.setattr(view, "_resize_page", lambda: None)
    sent = []
    monkeypatch.setattr(view, "_send", lambda command, **fields: sent.append((command, fields)))
    view._dispatch({"event": "ready"})
    assert not sent
    state = QProcess.Running
    view._started()
    assert [fields["url"] for command, fields in sent if command == "load"] == ["about:blank"]
    assert view._ready


def test_ime_commit_and_cancel(page, qtbot):
    view = page._view
    view.setFocus()
    evaluate(page, qtbot, "field.focus()")
    qtbot.waitUntil(lambda: view.testAttribute(Qt.WA_InputMethodEnabled))
    QApplication.sendEvent(view, QInputMethodEvent("pin", []))
    qtbot.waitUntil(lambda: evaluate(page, qtbot, "field.value") == "pin")
    commit = QInputMethodEvent()
    commit.setCommitString("拼")
    QApplication.sendEvent(view, commit)
    qtbot.waitUntil(lambda: evaluate(page, qtbot, "field.value") == "拼")
    QApplication.sendEvent(view, QInputMethodEvent("yin", []))
    QApplication.sendEvent(view, QInputMethodEvent())
    qtbot.waitUntil(lambda: evaluate(page, qtbot, "field.value") == "拼")


def test_page_dialog_answers(page, qtbot):
    view = page._view
    page.page().runJavaScript("setTimeout(() => window.answer = prompt('输入名称', '初始'), 0)")
    qtbot.waitUntil(lambda: bool(view._dialogs), timeout=5000)
    dialog = next(iter(view._dialogs.values()))
    assert isinstance(dialog, QInputDialog)
    assert dialog.textValue() == "初始"
    dialog.setTextValue("完成")
    dialog.accept()
    assert evaluate(page, qtbot, "window.answer") == "完成"


@pytest.mark.parametrize("kind", ["select", "color", "file"])
def test_form_control_roundtrip(page, qtbot, tmp_path, kind):
    from PyQt5.QtGui import QColor

    html = (
        '<select id="target"><option>A</option><option>B</option></select>'
        if kind == "select"
        else f'<input id="target" type="{kind}">'
    )
    with qtbot.waitSignal(page.loadFinished, timeout=8000):
        page.setHtml(html)
    xy = evaluate(
        page, qtbot, "(() => {const r=target.getBoundingClientRect(); return [r.x+r.width/2,r.y+r.height/2]})()"
    )
    qtbot.mouseClick(page._view, Qt.LeftButton, pos=QPoint(*map(round, xy)))
    qtbot.waitUntil(lambda: bool(page._view._dialogs), timeout=5000)
    dialog = next(iter(page._view._dialogs.values()))
    if kind == "select":
        choices = dialog.findChild(QListWidget)
        choices.setCurrentRow(1)
        dialog.accept()
        script, expected = "target.value", "B"
    elif kind == "color":
        assert isinstance(dialog, QColorDialog)
        dialog.setCurrentColor(QColor("#123456"))
        dialog.accept()
        script, expected = "target.value", "#123456"
    else:
        assert isinstance(dialog, QFileDialog)
        path = tmp_path / "document.txt"
        path.touch()
        dialog.setDirectory(str(tmp_path))
        dialog.findChild(QLineEdit, "fileNameEdit").setText(path.name)
        qtbot.waitUntil(lambda: [Path(name) for name in dialog.selectedFiles()] == [path])
        dialog.accept()
        script, expected = "target.files[0]?.name", path.name
    qtbot.waitUntil(lambda: evaluate(page, qtbot, script) == expected)


@pytest.mark.parametrize("page", ["webgpu"], indirect=True, ids=["webgpu"])
def test_graphics_crypto_and_frame_transport(page, qtbot):
    view = page._view
    qtbot.waitUntil(lambda: not view._image.isNull())
    if sys.platform != "win32":
        assert view._frame_mapping is not None
    assert evaluate(page, qtbot, "typeof crypto.subtle.digest") == "function"
    assert evaluate(page, qtbot, "typeof navigator.gpu.requestAdapter") == "function"
    assert (
        evaluate(
            page,
            qtbot,
            """(() => {
        const gl = canvas.getContext('webgl');
        if (!gl) return false;
        gl.clearColor(1, 0, 0, 1);
        gl.clear(gl.COLOR_BUFFER_BIT);
        const pixel = new Uint8Array(4);
        gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
        return pixel[0] === 255 && pixel[1] === 0;
    })()""",
        )
        is True
    )
    evaluate(
        page,
        qtbot,
        """crypto.subtle.digest("SHA-256", new Uint8Array())
        .then(result => window.digest = Array.from(new Uint8Array(result)).length)""",
    )
    qtbot.waitUntil(lambda: evaluate(page, qtbot, "window.digest") == 32)


@pytest.mark.parametrize("page", ["webgpu"], indirect=True, ids=["webgpu"])
def test_webgpu_adapter_and_device(page, qtbot):
    evaluate(
        page,
        qtbot,
        """(async () => {
        try {
            const adapter = await navigator.gpu.requestAdapter();
            if (!adapter) { window.gpuStatus = "unavailable"; return; }
            const device = await adapter.requestDevice();
            const buffer = device.createBuffer({size: 4, usage: GPUBufferUsage.COPY_DST});
            device.queue.writeBuffer(buffer, 0, new Uint32Array([42]));
            await device.queue.onSubmittedWorkDone();
            buffer.destroy();
            device.destroy();
            window.gpuStatus = "ready";
        } catch (error) { window.gpuStatus = String(error); }
    })()""",
    )
    qtbot.waitUntil(lambda: isinstance(evaluate(page, qtbot, "window.gpuStatus"), str), timeout=15000)
    status = evaluate(page, qtbot, "window.gpuStatus")
    if status == "unavailable":
        pytest.skip("本机没有可用 WebGPU 适配器")
    assert status == "ready"


def test_accessibility_update_and_screen_geometry(page, qtbot):
    with qtbot.waitSignal(page.accessibilityTreeUpdated, timeout=8000) as update:
        page.setAccessibilityActive(True)
    assert "nodes" in update.args[0]
    page.setAccessibilityActive(False)
    assert evaluate(page, qtbot, "screen.width") == page.screen().size().width()


def test_user_script_and_style_replace_on_navigation(page, qtbot):
    page.page().setUserContent(["window.userContentLoaded = true"], ["body { color: rgb(1, 2, 3); }"])
    with qtbot.waitSignal(page.loadFinished, timeout=8000):
        page.setHtml("<body>内容</body>")
    assert evaluate(page, qtbot, "window.userContentLoaded") is True
    assert evaluate(page, qtbot, "getComputedStyle(document.body).color") == "rgb(1, 2, 3)"
    page.page().setUserContent()
    with qtbot.waitSignal(page.loadFinished, timeout=8000):
        page.setHtml("<body>内容</body>")
    assert evaluate(page, qtbot, "typeof window.userContentLoaded") == "undefined"


@pytest.fixture
def local_site():
    class Site(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Set-Cookie", "visited=1; Path=/")
            self.end_headers()
            self.wfile.write(b"<title>Test site</title><p>test</p>")

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Site) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield QUrl(f"http://127.0.0.1:{server.server_port}/")
        finally:
            server.shutdown()
            thread.join()


def test_popup_hands_off_each_click_without_loading_in_servo(page, qtbot):
    # 目标端口监听但不提供 HTTP 响应。新标签的 URL 应在请求网页前交给 Qt。
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/video/"
        with qtbot.waitSignal(page.loadFinished, timeout=8000):
            page.setHtml(f'<a id="video" target="_blank" href="{url}">播放</a>')
        opened = []
        page.popupRequested.connect(opened.append)
        for count in (1, 2):
            page.page().runJavaScript("document.getElementById('video').click()")
            qtbot.waitUntil(lambda: len(opened) >= count, timeout=5000)
        assert opened == [url, url]
        assert not select.select([listener], [], [], 0)[0]


def test_site_data_and_location_denial(page, qtbot, local_site):
    with qtbot.waitSignal(page.loadFinished, timeout=8000):
        page.setUrl(local_site)
    evaluate(page, qtbot, "localStorage.setItem('visited', 'yes')")
    result = []
    page.page().siteData(result.append)
    qtbot.waitUntil(lambda: bool(result))
    site = next(site for site in result[0] if site["cookies"] and site["local"])
    cleared = []
    page.page().clearSiteData(site["name"], cleared.append)
    qtbot.waitUntil(lambda: bool(cleared))
    assert evaluate(page, qtbot, "document.cookie") == ""
    assert evaluate(page, qtbot, "localStorage.getItem('visited')") is None
    evaluate(page, qtbot, "navigator.geolocation.getCurrentPosition(() => {}, e => window.geoError = e.code)")
    view = page._view
    qtbot.waitUntil(lambda: bool(view._dialogs))
    dialog = next(iter(view._dialogs.values()))
    assert isinstance(dialog, QMessageBox)
    dialog.button(QMessageBox.Cancel).click()
    qtbot.waitUntil(lambda: evaluate(page, qtbot, "window.geoError") == 1)
    assert not view._location_sources


@pytest.mark.parametrize("page", ["debugger"], indirect=True, ids=["debugger"])
def test_native_debugger_asks_before_connecting(page, qtbot, local_site):
    import os

    port = int(os.environ["DRIFOX_SERVO_DEVTOOLS_PORT"])
    with qtbot.waitSignal(page.loadFinished, timeout=8000):
        page.setUrl(local_site)
    with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
        view = page._view
        qtbot.waitUntil(lambda: bool(view.findChildren(QMessageBox)), timeout=5000)
        confirm = view.findChildren(QMessageBox)[0]
        assert confirm.defaultButton() == confirm.button(QMessageBox.No)
        confirm.button(QMessageBox.No).click()
        qtbot.waitUntil(lambda: bool(select.select([client], [], [], 0)[0]), timeout=5000)
        assert client.recv(1) == b""
    assert evaluate(page, qtbot, "document.title") == "Test site"


def test_inspector_and_online_state(page, qtbot):
    page.attachInspector()
    with qtbot.waitSignal(page.diagnosticMessage, timeout=8000) as captured:
        evaluate(page, qtbot, "console.info('inspection-test')")
    assert "inspection-test" in captured.args[1]
    page.detachInspector()
    page.page().setNetworkOnline(False)
    qtbot.waitUntil(lambda: evaluate(page, qtbot, "navigator.onLine") is False)
    page.page().setNetworkOnline(True)
    qtbot.waitUntil(lambda: evaluate(page, qtbot, "navigator.onLine") is True)
