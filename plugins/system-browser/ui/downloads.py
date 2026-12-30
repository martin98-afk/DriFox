"""工作台浏览器的 HTTP(S) 链接另存和下载记录。"""

import os
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import cast

from PyQt5.QtCore import QIODevice, QSaveFile, QStandardPaths, QUrl
from PyQt5.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt5.QtWidgets import QFileDialog

from .data import update_download_state, upsert_download


def save_link(owner, address):
    url = QUrl(address)
    if not url.isValid() or url.scheme() not in {"http", "https"}:
        owner._set_status("只能另存 HTTP 或 HTTPS 链接")
        return
    directory = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
    filename = Path(url.fileName()).name or "download"
    target, _ = QFileDialog.getSaveFileName(owner, "链接另存为", str(Path(directory) / filename))
    if not target:
        return
    output = QSaveFile(target)
    if not output.open(QIODevice.OpenModeFlag.WriteOnly):
        owner._set_status(output.errorString())
        return
    manager = getattr(owner, "_network_manager", None)
    if manager is None:
        manager = owner._network_manager = QNetworkAccessManager(owner)
    request = QNetworkRequest(url)
    request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.NoLessSafeRedirectPolicy)
    reply = manager.get(request)
    if reply is None:
        output.cancelWriting()
        owner._set_status("无法创建下载请求")
        return
    # Qt 持有原生请求，Python 包装与读写回调却可能形成孤立的循环引用。
    # 下载期间由管理器持有包装，销毁时只用整数键清理，不再访问已失效的 reply。
    pending = vars(manager).setdefault("_active_downloads", {})
    token = id(reply)
    pending[token] = reply
    reply.setReadBufferSize(256 * 1024)
    download_id = upsert_download(address, target, "downloading", 0, -1)
    written = 0
    active = True

    def receive():
        nonlocal written
        data = reply.readAll()
        if output.write(data) != data.size():
            reply.abort()
            return
        written += data.size()

    def interrupted():
        pending.pop(token, None)
        if active:
            output.cancelWriting()
            update_download_state(download_id, "interrupted", written, -1)

    def finished():
        nonlocal active
        # Qt 5 的 error 同时是信号和查询方法，类型存根只声明了信号。
        error = cast(Callable[[], QNetworkReply.NetworkError], reply.error)()
        if error == QNetworkReply.NetworkError.NoError and output.commit():
            state = "finished"
        else:
            state = "interrupted"
            output.cancelWriting()
        active = False
        update_download_state(download_id, state, written, written if state == "finished" else -1)
        if state == "finished":
            owner._set_status("下载完成")
        else:
            code = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
            if code and code >= 400:
                reason = "找不到文件（404）" if code == 404 else f"服务器返回 {code}"
            elif error != QNetworkReply.NetworkError.NoError:
                reason = reply.errorString()
            else:
                reason = output.errorString()
            owner._set_status(f"下载失败，{reason}")
        owner._refresh_download_panel()
        reply.deleteLater()

    reply.readyRead.connect(receive)
    reply.finished.connect(finished)
    reply.destroyed.connect(interrupted)


def open_folder(path: str) -> bool:
    """N14 修复：跨平台打开文件夹

    Windows 用 os.startfile，其他平台用 webbrowser.open fallback。
    Returns True 成功打开。
    """
    if not path:
        return False
    try:
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        if os.path.exists(folder):
            if hasattr(os, "startfile"):
                os.startfile(folder)  # type: ignore[attr-defined]  # noqa: S606
            else:
                # Linux/macOS fallback：调用系统默认应用打开文件夹
                webbrowser.open(f"file:///{folder.replace(os.sep, '/')}")
            return True
    except Exception:
        pass
    return False
