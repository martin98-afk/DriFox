"""用离屏 Qt、HTTP 页面和真实 Servo 宿主检查外部网页输入链路。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
import threading

from PyQt5.QtCore import QObject, QEvent, QPoint, QPointF, Qt, QUrl
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QWidget
import pytest

from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")


@pytest.fixture
def remote(qtbot, qapp):
    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.end_headers()
            self.wfile.write(b"""<!doctype html><body style="margin:0">
                <button id="go" style="width:100px;height:60px">play</button>
                <canvas id="scene" width="32" height="32"></canvas>
                <input id="field"><textarea id="notes"></textarea><div contenteditable id="editor">a</div>
                <script>
                window.motion = [0, 0];
                go.onclick = () => scene.requestPointerLock();
                scene.onmousemove = e => {motion[0] += e.movementX; motion[1] += e.movementY};
                window.onkeydown = e => window.lastCode = e.code;
                </script>""")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    owner = QObject()
    window = QWidget()
    qtbot.addWidget(window)
    view = ServoView(window, remote=True, chat_owner=owner)
    try:
        window.resize(520, 320)
        view.resize(520, 320)
        window.show()
        view.setFocus()
        with qtbot.waitSignal(view.loadFinished, timeout=20000):
            view.setUrl(QUrl(f"http://127.0.0.1:{server.server_port}/"))
        qtbot.waitUntil(lambda: not view._image.isNull())

        def evaluate(script):
            results = []
            view.runJavaScript(script, results.append)
            qtbot.waitUntil(lambda: bool(results), timeout=5000)
            return results[0]

        yield view, evaluate
    finally:
        view.shutdownRenderer()
        owner.deleteLater()
        server.shutdown()
        server.server_close()
        thread.join()


def test_webgl2_frame_and_pointer_lock(remote, qtbot, qapp):
    view, evaluate = remote
    assert evaluate("""(() => {
        const gl = scene.getContext("webgl2");
        if (!gl) return false;
        gl.clearColor(0, 1, 0, 1);
        gl.clear(gl.COLOR_BUFFER_BIT);
        const rgba = new Uint8Array(4);
        gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, rgba);
        return rgba[1] === 255 && gl.getError() === 0;
    })()""") is True
    evaluate("scene.requestPointerLock().catch(e => window.denied = e.name); true")
    qtbot.waitUntil(lambda: evaluate("window.denied") == "NotAllowedError")
    qtbot.mouseClick(view, Qt.LeftButton, pos=QPoint(25, 20))
    qtbot.waitUntil(lambda: view._lock_anchor is not None)
    assert evaluate("document.pointerLockElement === scene") is True
    assert view.cursor().shape() == Qt.BlankCursor
    center = view.rect().center()
    qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(center.x() + 10, center.y() + 5),
                                     Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(center.x() + 25, center.y() + 5),
                                     Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    qtbot.waitUntil(lambda: evaluate("window.motion") == [25, 5])
    edge = view.width() - 1
    qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(edge, center.y() + 5),
                                     Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    qtbot.waitUntil(lambda: evaluate("window.motion") == [260, 5])
    qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(center),
                                     Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    qapp.sendEvent(view, QMouseEvent(QEvent.MouseMove, QPointF(center.x() + 5, center.y()),
                                     Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    qtbot.waitUntil(lambda: evaluate("window.motion") == [265, 5])
    qtbot.keyClick(view, Qt.Key_W)
    qtbot.waitUntil(lambda: evaluate("window.lastCode") == "KeyW")
    qtbot.keyClick(view, Qt.Key_Escape)
    qtbot.waitUntil(lambda: evaluate("document.pointerLockElement === null"))
    assert view._lock_anchor is None
    assert view.cursor().shape() != Qt.BlankCursor
    qtbot.mouseClick(view, Qt.LeftButton, pos=QPoint(25, 20))
    qtbot.waitUntil(lambda: view._lock_anchor is not None)
    view.hide()
    qtbot.waitUntil(lambda: view._lock_anchor is None)
    view.show()
    view.setFocus()
    qtbot.waitUntil(lambda: view.hasFocus() and not view._image.isNull())
    qtbot.waitUntil(lambda: evaluate("document.hasFocus() && !document.hidden && document.pointerLockElement === null"))
    qtbot.mouseClick(view, Qt.LeftButton, pos=QPoint(25, 20))
    qtbot.waitUntil(lambda: view._lock_anchor is not None)
    view.clearFocus()
    qtbot.waitUntil(lambda: evaluate("document.pointerLockElement === null"))
    assert view._lock_anchor is None
    assert view.cursor().shape() != Qt.BlankCursor
    assert QWidget.mouseGrabber() is not view


def test_enabled_modern_canvas_and_visibility_apis(remote, qtbot):
    _view, evaluate = remote
    assert evaluate("""(() => {
        const canvas = new OffscreenCanvas(2, 2);
        const context = canvas.getContext("2d");
        context.fillStyle = "red";
        context.fillRect(0, 0, 1, 1);
        return context.getImageData(0, 0, 1, 1).data[0] === 255 &&
            typeof IntersectionObserver === "function" &&
            typeof FontFace === "function" &&
            indexedDB !== undefined &&
            visualViewport !== null;
    })()""") is True


def test_paste_text_and_respect_cancellation(remote, qtbot, qapp):
    view, evaluate = remote
    modifier = Qt.ControlModifier
    if sys.platform == "darwin" and qapp.testAttribute(Qt.AA_MacDontSwapCtrlAndMeta):
        modifier = Qt.MetaModifier
    text = "DriFox 中文🚀"
    qapp.clipboard().setText(text)
    evaluate("field.value='ab'; field.focus(); field.setSelectionRange(1,2)")
    qtbot.keyClick(view, Qt.Key_V, modifier)
    qtbot.waitUntil(lambda: evaluate("field.value") == "a" + text)
    evaluate("notes.focus(); notes.onpaste = e => { e.preventDefault(); window.blocked = true }")
    qtbot.keyClick(view, Qt.Key_V, modifier)
    qtbot.waitUntil(lambda: evaluate("!!window.blocked"))
    assert evaluate("notes.value") == ""
    evaluate("notes.onpaste = null")
    qtbot.keyClick(view, Qt.Key_V, modifier)
    qtbot.waitUntil(lambda: evaluate("notes.value") == text)
    evaluate("editor.focus(); getSelection().collapse(editor.firstChild, 1)")
    qtbot.keyClick(view, Qt.Key_V, modifier)
    qtbot.waitUntil(lambda: evaluate("editor.textContent") == "a" + text)
