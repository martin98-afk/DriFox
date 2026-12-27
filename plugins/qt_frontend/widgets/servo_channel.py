"""仅用于宿主生成的本地文档的 Servo WebChannel 传输。"""

import json
import secrets

from PyQt5.QtCore import QJsonDocument
from PyQt5.QtWebChannel import QWebChannelAbstractTransport


class LocalDocumentTransport(QWebChannelAbstractTransport):
    def __init__(self, view, channel, connect_function):
        super().__init__(channel)
        self._view = view
        self._connect_function = json.dumps(connect_function)
        self._url = None
        self._prefix = ""
        channel.connectTo(self)
        view.loadFinished.connect(self._connect_document)
        view.consoleMessage.connect(self._receive)

    def bind_document(self, url):
        self._prefix = ""
        self._url = bytes(url.toEncoded()).decode("ascii")

    def _connect_document(self, loaded):
        self._prefix = ""
        if not loaded or self._view._url != self._url:
            return
        # 只将本次握手标记交给拥有相同地址的本地文档。CSP 限制脚本并禁止子框架。
        self._prefix = "drifox-document:" + secrets.token_hex(24) + ":"
        self._view.runJavaScript(
            "if (location.href === " + json.dumps(self._url) + ") {"
            "window.drifoxTransport = {send: data => console.log(" + json.dumps(self._prefix) + " + data)};"
            f"window[{self._connect_function}]?.(window.drifoxTransport);}}"
        )

    def _receive(self, text):
        if not self._prefix or self._view._url != self._url or not text.startswith(self._prefix):
            return
        try:
            message = json.loads(text[len(self._prefix) :])
        except ValueError:
            return
        if isinstance(message, dict):
            self.messageReceived.emit(message, self)

    def sendMessage(self, message):
        if self._prefix and self._view._url == self._url:
            data = bytes(QJsonDocument(message).toJson(QJsonDocument.Compact)).decode("utf-8")
            self._view.runJavaScript(
                "if (location.href === " + json.dumps(self._url) + ") "
                "window.drifoxTransport?.onmessage({data:" + json.dumps(data) + "});"
            )
