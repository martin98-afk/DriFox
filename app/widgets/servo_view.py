"""Servo 内嵌网页视图。渲染器只通过 QProcess 的匿名管道交换命令和像素。"""

import atexit
from collections.abc import Callable
from functools import cache
import mmap
import secrets
import json
import os
from pathlib import Path
import struct
import sys

from PyQt5 import sip
from PyQt5.QtCore import (
    QCoreApplication, QDir, QLibraryInfo, QPoint, QProcess, QProcessEnvironment, Qt, QTemporaryDir, QTemporaryFile, QTimer, QUrl,
    pyqtSignal, pyqtSlot,
)
from PyQt5.QtGui import QImage, QPainter
from PyQt5.QtWidgets import QWidget

from app.utils.app_paths import get_app_data_dir


@cache
def _scrollbar_script():
    return (Path(__file__).resolve().parents[1] / "resources/web/servo-scrollbars.js").read_text(encoding="utf-8")


# Servo 的光标枚举由原生宿主通过 JSON 传回。Qt 5 没有单独的缩放光标。
_CURSOR_SHAPES = {
    "Default": Qt.ArrowCursor,
    "Pointer": Qt.PointingHandCursor,
    "Text": Qt.IBeamCursor,
    "VerticalText": Qt.IBeamCursor,
    "None": Qt.BlankCursor,
    "Help": Qt.WhatsThisCursor,
    "Wait": Qt.WaitCursor,
    "Progress": Qt.BusyCursor,
    "Cell": Qt.CrossCursor,
    "Crosshair": Qt.CrossCursor,
    "Alias": Qt.DragLinkCursor,
    "Copy": Qt.DragCopyCursor,
    "Move": Qt.SizeAllCursor,
    "AllScroll": Qt.SizeAllCursor,
    "NoDrop": Qt.ForbiddenCursor,
    "NotAllowed": Qt.ForbiddenCursor,
    "Grab": Qt.OpenHandCursor,
    "Grabbing": Qt.ClosedHandCursor,
    "EResize": Qt.SizeHorCursor,
    "WResize": Qt.SizeHorCursor,
    "EwResize": Qt.SizeHorCursor,
    "NResize": Qt.SizeVerCursor,
    "SResize": Qt.SizeVerCursor,
    "NsResize": Qt.SizeVerCursor,
    "NeResize": Qt.SizeBDiagCursor,
    "SwResize": Qt.SizeBDiagCursor,
    "NeswResize": Qt.SizeBDiagCursor,
    "NwResize": Qt.SizeFDiagCursor,
    "SeResize": Qt.SizeFDiagCursor,
    "NwseResize": Qt.SizeFDiagCursor,
    "ColResize": Qt.SplitHCursor,
    "RowResize": Qt.SplitVCursor,
    "ZoomIn": Qt.CrossCursor,
    "ZoomOut": Qt.CrossCursor,
}


def servo_host_path() -> Path | None:
    override = os.environ.get("DRIFOX_SERVO_HOST")
    name = "drifox-servo-host.exe" if sys.platform == "win32" else "drifox-servo-host"
    bundle = getattr(sys, "_MEIPASS", None)
    if override:
        paths = [Path(override)]
    elif bundle:
        paths = [Path(bundle) / "native" / "bin" / name]
    else:
        native = Path(__file__).resolve().parents[2] / "native"
        target = native / "servo-host" / "target"
        paths = [target / "release" / name, native / "bin" / name, target / "debug" / name]
    return next((path.resolve() for path in paths if path.is_file()), None)


def _profile_root() -> Path:
    if sys.platform != "win32":
        return get_app_data_dir().resolve() / "servo"
    # Windows 低完整性渲染进程可以写 LocalAppDataLow；系统 TEMP 和普通应用目录可能拒绝写入。
    import ctypes
    from uuid import UUID

    folder_id = UUID("A520A1A4-1780-4FF6-BD18-167343C5AF16").bytes_le
    pointer = ctypes.c_void_p()
    result = ctypes.windll.shell32.SHGetKnownFolderPath(folder_id, 0, None, ctypes.byref(pointer))
    if result != 0:
        raise OSError(f"无法解析 Windows LocalAppDataLow 目录（HRESULT {result:#x}）")
    try:
        return Path(ctypes.wstring_at(pointer)) / "DriFox" / "Servo"
    finally:
        ctypes.windll.ole32.CoTaskMemFree(pointer)


class _ServoProcess(QProcess):
    """持有单个视图的临时文件，允许视图先于子进程销毁。"""

    instances = set()

    def __init__(self, profile):
        app = QCoreApplication.instance()
        super().__init__(app)
        self.profile = profile
        self.retiring = False
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.kill)
        self.finished.connect(self._retire_if_stopped)
        self.errorOccurred.connect(self._retire_if_stopped)
        self.instances.add(self)
        app.aboutToQuit.connect(self.finish_at_exit)
        app.destroyed.connect(self.finish_at_exit)

    @pyqtSlot()
    def finish_at_exit(self):
        # Qt 即将销毁应用的子对象，不能再依赖 finished 或超时回调收尾。
        self.blockSignals(True)
        self.retiring = True
        if self.state() != QProcess.NotRunning:
            self.kill()
            self.waitForFinished(1000)
        self._retire_if_stopped()

    @pyqtSlot()
    def close_view(self):
        if self.retiring:
            return
        self.retiring = True
        if self.state() == QProcess.NotRunning:
            self._retire_if_stopped()
            return
        self.timeout.start(1000)
        self.write(b'{"command":"close"}\n')
        self.closeWriteChannel()

    @pyqtSlot()
    def _retire_if_stopped(self):
        if self.retiring and self.state() == QProcess.NotRunning:
            self.timeout.stop()
            for document in self.findChildren(QTemporaryFile):
                document.remove()
            self.profile.remove()
            self.instances.discard(self)
            self.deleteLater()


@atexit.register
def _finish_servo_processes():
    # 解释器退出后事件循环不再运行，最后一次同步收尾只在此处执行。
    for process in list(_ServoProcess.instances):
        if sip.isdeleted(process):
            continue
        process.finish_at_exit()


class ServoView(QWidget):
    loadStarted = pyqtSignal()
    loadFinished = pyqtSignal(bool)
    urlChanged = pyqtSignal(QUrl)
    titleChanged = pyqtSignal(str)
    consoleMessage = pyqtSignal(str)
    controlWheel = pyqtSignal(float, float, float)
    renderFailed = pyqtSignal(str)
    renderProcessTerminated = pyqtSignal(int, int)
    _header = struct.Struct("<III")
    _max_bytes = 128 * 1024 * 1024

    def __init__(self, parent=None, *, executable: Path | None = None, remote: bool = False, transparent: bool = False):
        super().__init__(parent)
        self._executable = executable
        self._remote = remote
        self._transparent = transparent
        self._page_zoom = 1.0
        self.can_go_back = False
        self.can_go_forward = False
        self._document: QTemporaryFile | None = None
        profile_root = _profile_root()
        profile_root.mkdir(parents=True, exist_ok=True)
        self._profile = QTemporaryDir(str(profile_root / "view-XXXXXX"))
        self._process = _ServoProcess(self._profile)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("DRIFOX_SERVO_PROFILE", self._profile.path())
        if sys.platform == "win32":
            directory = QLibraryInfo.location(QLibraryInfo.BinariesPath)
            environment.insert("DRIFOX_ANGLE_LIBRARY", str(Path(directory, "libEGL.dll").resolve()))
        self._process.setProcessEnvironment(environment)
        self.destroyed.connect(self._process.close_view)
        self._process.readyReadStandardOutput.connect(self._read)
        self._process.readyReadStandardError.connect(self._read_error)
        self._process.started.connect(self._started)
        self._process.errorOccurred.connect(self._process_error)
        self._process.finished.connect(self._finished)
        self._buffer = bytearray()
        self._image = QImage()
        self._url = ""
        self._committed_url = QUrl()
        self._title = ""
        self._error = ""
        self._stderr = ""
        self._request_id = 0
        self._screenshot_id = None
        self._callbacks: dict[int, Callable] = {}
        self._frame_mapping = None
        self._frame_name = ""
        self._frame_capacity = 0
        self._frame_generation = 0
        self._frame_pending = False
        self._paint_y = 0
        self._image_y = 0
        self._last_resize = None
        self._frames_paused = False
        self._ready = False
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

    def setHtml(self, html: str):
        if self._process.retiring:
            return
        if self._remote:
            raise ValueError("远程网页视图只接受 HTTP 或 HTTPS 地址")
        if not html:
            self.clear()
            return
        document = QTemporaryFile(QDir(self._profile.path()).filePath("document-XXXXXX.html"), self._process)
        content = html.encode("utf-8")
        if not document.open() or document.write(content) != len(content) or not document.flush():
            self._fail(document.errorString())
            document.deleteLater()
            return
        document.close()
        self.setUrl(QUrl.fromLocalFile(document.fileName()))
        self._document = document

    def setUrl(self, url: QUrl):
        if self._process.retiring:
            return
        encoded = bytes(url.toEncoded()).decode("ascii")
        allowed = url.scheme() in {"http", "https"} if self._remote else url.isLocalFile()
        if not url.isValid() or (not allowed and encoded != "about:blank"):
            raise ValueError("当前 Servo 视图不允许加载此地址")
        if self._document is not None:
            self._document.deleteLater()
            self._document = None
        self._url = encoded
        self._error = ""
        executable = self._executable or servo_host_path()
        if not self._profile.isValid():
            self._fail("无法创建 Servo 临时存储目录：" + self._profile.errorString())
            return
        if executable is None:
            self._fail("缺少 drifox-servo-host，请先构建 native/servo-host。")
            return
        if self._process.state() == QProcess.NotRunning:
            self._ready = False
            self._buffer.clear()
            self._stderr = ""
            arguments = ["--remote"] if self._remote else []
            if self._transparent:
                arguments.append("--transparent")
            self._process.start(str(executable), arguments)
        elif self._ready and self._process.state() == QProcess.Running:
            self._send("load", url=self._url, zoom=self._page_zoom)

    def url(self) -> QUrl:
        return QUrl(self._url)

    def title(self) -> str:
        return self._title

    def setPageZoom(self, factor: float):
        self._page_zoom = factor
        if self._ready:
            self._send("set_zoom", factor=factor)

    def back(self):
        if self.can_go_back:
            self._send("back")

    def forward(self):
        if self.can_go_forward:
            self._send("forward")

    def reload(self):
        if self._ready:
            self._send("reload")

    def _commit_url(self, url):
        address = QUrl(url)
        self._url = url
        if self._committed_url != address:
            self._committed_url = address
            self.urlChanged.emit(QUrl(address))

    def clear(self):
        if self._url:
            self.setUrl(QUrl("about:blank"))
        self._image = QImage()
        self.update()

    def runJavaScript(self, script: str, callback: Callable | None = None):
        self._request("evaluate", callback, script=script)

    def captureFrame(self, callback: Callable):
        self._request("screenshot", callback)

    def outlineSvg(self, svg: str, callback: Callable):
        self._request("outline_svg", callback, svg=svg)

    def exportSvg(self, svg: str, background: list[int], callback: Callable):
        self._request("export_svg", callback, svg=svg, background=background)

    def _request(self, command, callback, **fields):
        if self._process.retiring or self._process.state() != QProcess.Running:
            if callback is not None:
                callback(None)
            return
        self._request_id += 1
        if callback is not None:
            self._callbacks[self._request_id] = callback
        self._send(command, id=self._request_id, **fields)

    def _send(self, command: str, **fields):
        if not self._process.retiring and self._process.state() == QProcess.Running:
            self._process.write(json.dumps({"command": command, **fields}, ensure_ascii=False).encode() + b"\n")

    def _started(self):
        self._last_resize = None
        self._release_frame_mapping()
        self._resize_page()
        self._send("focus", focused=self.hasFocus())

    def _read_error(self):
        self._stderr = (self._stderr + bytes(self._process.readAllStandardError()).decode(errors="replace"))[-2000:]

    def _process_error(self, error):
        if error == QProcess.FailedToStart:
            self._fail(self._process.errorString())

    def _finished(self, code, status):
        self._frame_pending = False
        termination = 2 if status == QProcess.CrashExit else int(code != 0)
        self.renderProcessTerminated.emit(termination, code)
        if not self._error:
            self._fail(self._stderr.strip() or f"Servo 渲染进程退出（{code}）")

    def _fail(self, error):
        self.can_go_back = self.can_go_forward = False
        self._error = error
        self._image = QImage()
        callbacks, self._callbacks = self._callbacks, {}
        self.update()
        self.loadFinished.emit(False)
        self.renderFailed.emit(error)
        for callback in callbacks.values():
            callback(None)

    def _read(self):
        self._buffer.extend(self._process.readAllStandardOutput())
        while len(self._buffer) >= self._header.size:
            length, width, height = self._header.unpack_from(self._buffer)
            if (
                length > self._max_bytes
                or (width or height)
                and (not width or not height or width * height * 4 != length)
            ):
                self._fail("Servo 返回的画面尺寸无效")
                self._process.kill()
                return
            end = self._header.size + length
            if len(self._buffer) < end:
                return
            if width:
                # 转换/截图在此作用域内完成深拷贝，随后可直接释放协议缓冲。
                screenshot = None
                callback = None
                with memoryview(self._buffer)[self._header.size:end] as pixels:
                    if self._screenshot_id is not None:
                        callback = self._callbacks.pop(self._screenshot_id, None)
                        self._screenshot_id = None
                        screenshot = QImage(pixels, width, height, width * 4, QImage.Format_RGBA8888_Premultiplied).copy()
                    elif not self._frames_paused:
                        self._present_frame(pixels, width, height)
                    else:
                        self._send("presented")
                del self._buffer[:end]
                if screenshot is not None and callback is not None:
                    callback(screenshot)
            else:
                payload = self._buffer[self._header.size:end]
                del self._buffer[:end]
                try:
                    self._dispatch(json.loads(payload))
                except (ValueError, TypeError, KeyError) as exc:
                    self._fail(f"Servo 渲染协议错误（{exc}）")
                    self._process.kill()
                    return

    def _dispatch(self, event):
        match event["event"]:
            case "ready":
                self._ready = True
                if self._frames_paused:
                    self._send("pause_frames", paused=True)
                self._send("load", url=self._url, zoom=self._page_zoom)
            case "load_started":
                self.loadStarted.emit()
            case "cursor":
                self.setCursor(_CURSOR_SHAPES.get(event["shape"], Qt.ArrowCursor))
            case "title":
                if self._title != event["title"]:
                    self._title = event["title"]
                    self.titleChanged.emit(self._title)
            case "url":
                self.can_go_back = event.get("can_back", False)
                self.can_go_forward = event.get("can_forward", False)
                address = QUrl(event["url"])
                if self._remote or address.matches(self.url(), QUrl.RemoveFragment):
                    self._commit_url(event["url"])
            case "loaded":
                if event["url"] == self._url or (
                    self._remote and QUrl(event["url"] or "").scheme() in {"http", "https"}
                ):
                    if event["ok"]:
                        self._commit_url(event["url"])
                        self.runJavaScript(_scrollbar_script())
                    self.loadFinished.emit(event["ok"])
            case "frame":
                width, height = event["width"], event["height"]
                length = width * height * 4
                if self._frames_paused or event["generation"] != self._frame_generation:
                    self._send("presented")
                elif min(width, height) < 1 or length > self._frame_capacity:
                    raise ValueError("共享帧尺寸无效")
                else:
                    # 回执前由本进程独占该帧。复制到 Qt 持有的图像，再允许宿主复用映射。
                    if self._frame_mapping is None:
                        try:
                            self._frame_mapping = mmap.mmap(
                                -1, self._frame_capacity, tagname=self._frame_name, access=mmap.ACCESS_READ
                            )
                        except OSError:
                            self._release_frame_mapping()
                            self._send("frame_buffer", name="", capacity=0, generation=self._frame_generation)
                            self._send("presented")
                            return
                    self._present_frame(self._frame_mapping, width, height)
            case "console":
                self.consoleMessage.emit(event["text"])
            case "screenshot":
                self._screenshot_id = event["id"]
            case "result":
                callback = self._callbacks.pop(event["id"], None)
                if callback is not None:
                    callback(event["value"])
            case "error":
                self._fail(event["text"])

    def _present_frame(self, pixels, width, height):
        # 一帧只做一次格式转换，外层聊天滚动区重绘时可直接按设备像素复制。
        image = QImage(pixels, width, height, width * 4, QImage.Format_RGBA8888_Premultiplied)
        self._image_y = self._paint_y
        self._image = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        self._image.setDevicePixelRatio(self.devicePixelRatioF())
        self._frame_pending = True
        self.update()

    def shutdownRenderer(self):
        process = self._process
        if process.retiring:
            return
        self._callbacks.clear()
        self._release_frame_mapping()
        process.readyReadStandardOutput.disconnect(self._read)
        process.readyReadStandardError.disconnect(self._read_error)
        process.started.disconnect(self._started)
        process.errorOccurred.disconnect(self._process_error)
        process.finished.disconnect(self._finished)
        process.close_view()

    def setFramesPaused(self, paused):
        if paused == self._frames_paused:
            return
        self._frames_paused = paused
        self._resize_page()
        self._send("pause_frames", paused=paused)
        if paused:
            self._image = QImage()
            if self._frame_pending:
                self._frame_pending = False
                self._send("presented")

    def _release_frame_mapping(self):
        if self._frame_mapping is not None:
            self._frame_mapping.close()
            self._frame_mapping = None
        self._frame_capacity = 0
        self._frame_name = ""

    def _resize_frame_mapping(self, size):
        if sys.platform != "win32" or self._process.retiring or self._process.state() != QProcess.Running:
            return
        if self._frames_paused:
            size = 0
        capacity = min(self._max_bytes, ((size + 1048575) // 1048576) * 1048576)
        if capacity == self._frame_capacity or self._frame_capacity >= capacity > self._frame_capacity // 2:
            return
        name = ""
        self._release_frame_mapping()
        if capacity and size <= capacity:
            name = "DriFox-Servo-" + secrets.token_hex(16)
            self._frame_name = name
            self._frame_capacity = capacity
        self._frame_generation += 1
        self._send("frame_buffer", name=name, capacity=self._frame_capacity, generation=self._frame_generation)

    def _surface_height(self):
        return self.height()

    def _resize_page(self):
        scale = self.devicePixelRatioF()
        width = max(1, round(self.width() * scale))
        height = max(1, round(self._surface_height() * scale))
        self._resize_frame_mapping(width * height * 4)
        size = (width, height, scale)
        if size == self._last_resize:
            return
        self._last_resize = size
        self._send(
            "resize",
            width=width,
            height=height,
            scale=scale,
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_page()

    def paintEvent(self, event):
        painter = QPainter(self)
        if self._error:
            painter.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap, self._error)
        elif not self._image.isNull():
            painter.drawImage(QPoint(0, self._image_y), self._image)
        painter.end()
        if self._frame_pending:
            self._frame_pending = False
            self._send("presented")

    def _send_pointer(self, command, point, **fields):
        scale = self.devicePixelRatioF()
        self._send(command, x=point.x() * scale, y=(point.y() - self._paint_y) * scale, **fields)

    def mouseMoveEvent(self, event):
        self._send_pointer("move", event.localPos())

    def _mouse_button(self, event, down):
        buttons = {Qt.LeftButton: 0, Qt.MiddleButton: 1, Qt.RightButton: 2}
        if event.button() in buttons:
            self._send_pointer("button", event.localPos(), button=buttons[event.button()], down=down)

    def mousePressEvent(self, event):
        self._mouse_button(event, True)

    def mouseReleaseEvent(self, event):
        self._mouse_button(event, False)

    def mouseDoubleClickEvent(self, event):
        self._mouse_button(event, True)

    def zoomPage(self, factor: float):
        self._send("zoom_page", factor=factor)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier and self.receivers(self.controlWheel):
            steps = event.angleDelta().y() / 120 or event.pixelDelta().y() / 40
            if steps:
                pos = event.posF()
                self.controlWheel.emit(1.15 ** max(-8, min(8, steps)), pos.x(), pos.y())
                event.accept()
                return
        delta = event.pixelDelta()
        if delta.isNull():
            delta = event.angleDelta() / 3
        scale = self.devicePixelRatioF()
        self._send_pointer("wheel", event.posF(), dx=delta.x() * scale, dy=delta.y() * scale)
        event.accept()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._send("focus", focused=True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._send("focus", focused=False)

    def _key(self, event, down):
        named = {
            Qt.Key_Return: "Enter",
            Qt.Key_Enter: "Enter",
            Qt.Key_Escape: "Escape",
            Qt.Key_Tab: "Tab",
            Qt.Key_Backspace: "Backspace",
            Qt.Key_Delete: "Delete",
            Qt.Key_Left: "ArrowLeft",
            Qt.Key_Right: "ArrowRight",
            Qt.Key_Up: "ArrowUp",
            Qt.Key_Down: "ArrowDown",
            Qt.Key_Control: "Control",
            Qt.Key_Shift: "Shift",
            Qt.Key_Alt: "Alt",
            Qt.Key_Meta: "Meta",
        }
        key = named.get(event.key(), event.text())
        if key:
            modifiers = event.modifiers()
            self._send(
                "key",
                key=key,
                down=down,
                repeat=event.isAutoRepeat(),
                ctrl=bool(modifiers & Qt.ControlModifier),
                shift=bool(modifiers & Qt.ShiftModifier),
                alt=bool(modifiers & Qt.AltModifier),
                meta=bool(modifiers & Qt.MetaModifier),
            )

    def keyPressEvent(self, event):
        self._key(event, True)

    def keyReleaseEvent(self, event):
        self._key(event, False)
