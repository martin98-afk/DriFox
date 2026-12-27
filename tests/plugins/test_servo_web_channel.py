"""使用发行版 servoshell 的离屏 WebDriver 验证内部页面与 WebChannel。"""

import os
from pathlib import Path
import socket
import subprocess
import time
from types import SimpleNamespace

from PyQt5.QtCore import QJsonDocument, QObject, pyqtSignal
from PyQt5.QtWidgets import QTextEdit, QWidget
from PyQt5.QtWebChannel import QWebChannel, QWebChannelAbstractTransport
import pytest
import requests

from plugins.qt_frontend.utils.diff_html import DiffHtmlGenerator
from plugins.qt_frontend.utils.diff_review_html import review_document
from plugins.qt_frontend.utils.input_context import read_context
from plugins.qt_frontend.widgets.diff_review_bridge import ReviewBridge
from plugins.terminal.ui.document import terminal_document_url
from plugins.terminal.ui.page import TaskBridge


class Transport(QWebChannelAbstractTransport):
    def __init__(self, parent):
        super().__init__(parent)
        self.outgoing = []

    def sendMessage(self, message):
        self.outgoing.append(bytes(QJsonDocument(message).toJson(QJsonDocument.Compact)).decode())


@pytest.fixture
def servo():
    if not os.environ.get("DRIFOX_TEST_SERVO"):
        pytest.skip("需要指定 servoshell 可执行文件")
    exe = Path(os.environ["DRIFOX_TEST_SERVO"]).resolve(strict=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (
        requests.Session() as client,
        subprocess.Popen(
            [str(exe), "--headless", "--temporary-storage", f"--webdriver={port}", "about:blank"],
            cwd=exe.parent,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process,
    ):
        client.trust_env = False

        def request(method, route, data=None):
            response = client.request(method, f"http://127.0.0.1:{port}{route}", json=data, timeout=8)
            response.raise_for_status()
            return response.json()["value"]

        try:
            deadline = time.monotonic() + 12
            while True:
                assert process.poll() is None, "servoshell 提前退出"
                assert time.monotonic() < deadline, "WebDriver 启动超时"
                try:
                    if request("GET", "/status")["ready"]:
                        break
                except requests.ConnectionError:
                    pass
                time.sleep(0.1)
            sid = request("POST", "/session", {"capabilities": {"alwaysMatch": {}}})["sessionId"]
            session = f"/session/{sid}"

            def load(url):
                request("POST", session + "/url", {"url": url})

            def evaluate(script, *args):
                return request("POST", session + "/execute/sync", {"script": script, "args": args})

            yield load, evaluate
            request("DELETE", session)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()


def pump_until(qapp, evaluate, transport, predicate):
    deadline = time.monotonic() + 8
    while not predicate():
        assert time.monotonic() < deadline, "页面未完成 WebChannel 请求"
        qapp.processEvents()
        for message in evaluate("return queue.splice(0)"):
            transport.messageReceived.emit(message, transport)
        outgoing, transport.outgoing = transport.outgoing, []
        for message in outgoing:
            evaluate("pipe.onmessage({data:arguments[0]})", message)
        time.sleep(0.02)


def bind_page(channel, evaluate, object_name, bridge, connect):
    transport = Transport(channel)
    channel.registerObject(object_name, bridge)
    channel.connectTo(transport)
    # WebDriver 只负责测试中的消息投递；文档、Qt 握手和方法调用都走实际实现。
    evaluate("window.queue=[]; window.pipe={send:s=>queue.push(JSON.parse(s))}; window[arguments[0]](pipe)", connect)
    return transport


def test_servo_terminal_transcript(qapp, servo):
    load, evaluate = servo
    owner = QObject()
    channel = QWebChannel(owner)
    appearance = {
        "monospace": ["monospace"],
        "family": "monospace",
        "terminalFontSize": 13,
        "dark": True,
        "background": "#111111",
        "foreground": "#ffffff",
    }
    sizes = []
    task = SimpleNamespace(
        cwd=".",
        status="finished",
        returncode=0,
        resize=lambda cols, rows: sizes.append((cols, rows)),
        transcript=lambda: iter(["drifox-servo-bridge-ok"]),
    )
    bridge = TaskBridge(channel, task, appearance)

    load(terminal_document_url(owner).toString())
    evaluate(
        "const Original=window.Terminal; window.Terminal=class extends Original {"
        "constructor(...args){super(...args); window.testTerm=this;}}"
    )
    transport = bind_page(channel, evaluate, "terminal", bridge, "connectTerminal")
    pump_until(
        qapp,
        evaluate,
        transport,
        lambda: evaluate(
            "return window.testTerm?.buffer.active.getLine(0)?.translateToString(true) === 'drifox-servo-bridge-ok'"
        ),
    )
    assert sizes and all(cols > 0 and rows > 0 for cols, rows in sizes)


def test_servo_review_draft(qapp, servo, tmp_path):
    class ContextInput(QTextEdit):
        files_dropped = pyqtSignal(list)

    load, evaluate = servo
    host = QWidget()
    owner = QWidget(host)
    owner.input_area = ContextInput(owner)
    added = []
    owner.input_area.files_dropped.connect(added.extend)
    owner._current_session_id = "current"
    host.get_current_window = lambda: owner
    channel = QWebChannel(host)
    bridge = ReviewBridge(host, owner, "current", channel)
    diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+new\n"
    doc = tmp_path / "review.html"
    doc.write_bytes(review_document(DiffHtmlGenerator.generate_html_report(diff, light=True)).encode())
    load(doc.as_uri())
    transport = bind_page(channel, evaluate, "review", bridge, "connectDiffReview")
    pump_until(qapp, evaluate, transport, lambda: evaluate("return !!document.querySelector('.line-action')"))
    evaluate(
        "document.querySelector('.line-action').click();"
        "const note=document.querySelector('.review-note textarea'); note.value='servo-review-ok';"
        "note.dispatchEvent(new Event('input')); document.querySelector('.review-note [type=submit]').click()"
    )
    pump_until(qapp, evaluate, transport, lambda: evaluate("return !!document.querySelector('.note-body')"))
    assert owner.input_area.toPlainText() == ""
    assert len(added) == 1
    content = read_context(added[0]) or ""
    assert "servo-review-ok" in content
    assert "a.py" in content
