"""让 WebEngine 消息截图逐帧执行，PNG 压缩与文件写入交给后台线程。"""

from concurrent.futures import Executor, Future
from enum import Enum, auto
from typing import TYPE_CHECKING, Any, Generator

from PyQt5 import sip
from PyQt5.QtCore import QIODevice, QObject, QSaveFile, QTimer, pyqtSignal
from PyQt5.QtGui import QImage

if TYPE_CHECKING:
    from app.widgets.card_viewers import CodeWebViewer


class CaptureStep(Enum):
    FRAME = auto()


def _write_png(image: QImage, path: str) -> None:
    output = QSaveFile(path)
    if not output.open(QIODevice.WriteOnly):
        raise OSError(output.errorString())
    if not image.save(output, "PNG"):
        output.cancelWriting()
        raise OSError(f"无法写入图片文件 {path}")
    if not output.commit():
        raise OSError(output.errorString())


class MessagePngExport(QObject):
    finished = pyqtSignal(str, str)

    def __init__(self, view: "CodeWebViewer", path: str, capture: Generator[str | CaptureStep | None, Any, QImage], pool: Executor):
        super().__init__(view)
        self.view = view
        self.path = path
        self.capture = capture
        self.pool = pool
        self.writer: Future | None = None
        self.active = True
        self.reply = None
        self.resume = QTimer(self)
        self.resume.setSingleShot(True)
        self.resume.timeout.connect(self._advance)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(lambda: self._finish("等待消息页面响应超时"))

    def start(self) -> None:
        self.resume.start(0)

    def _advance(self) -> None:
        try:
            if self.writer is not None:
                if self.writer.done():
                    self.writer.result()
                    self._finish("")
                else:
                    self.resume.start(40)
                return
            try:
                script = self.capture.send(self.reply)
            except StopIteration as done:
                self.writer = self.pool.submit(_write_png, done.value, self.path)
                self.resume.start(0)
                return
            if script is CaptureStep.FRAME:
                self.timeout.start(5000)
                self.view.captureFrame(self._on_reply)
            elif script is None:
                self.resume.start(16)
            else:
                self.timeout.start(2500)
                self.view.page().runJavaScript(script, self._on_reply)
        except Exception as exc:
            self._finish(str(exc))

    def _on_reply(self, value) -> None:
        if sip.isdeleted(self) or not self.active:
            return
        self.timeout.stop()
        self.reply = value
        # 抓取窗口像素必须在 Chromium 回调返回后运行。
        self.resume.start(0)

    def cancel_capture(self) -> None:
        if self.writer is None:
            self._finish("消息卡片已关闭，导出已取消")

    def _finish(self, error: str) -> None:
        if not self.active:
            return
        self.active = False
        self.resume.stop()
        self.timeout.stop()
        self.capture.close()
        self.finished.emit(self.path, error)
        self.deleteLater()
