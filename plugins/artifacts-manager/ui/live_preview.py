"""工具返回后立即在本轮卡片中展示预览。只投影到界面，不改模型文本和历史消息。"""

from pathlib import Path

from PyQt5.QtCore import Qt, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QImage, QPixmap
from PyQt5.QtWidgets import QPushButton, QSizePolicy

from .thumbnail import _ThumbnailRead

PANEL_ID = "artifact-progress"


def on_tool_result(event):
    if event.get("tool_name") not in ("capture_preview", "show_artifacts"):
        return
    card = event.get("card")
    result = event.get("result")
    if card is None or result is None:
        return
    if isinstance(result, dict):
        success, artifacts = result.get("success"), result.get("artifacts")
    else:
        success, artifacts = getattr(result, "success", False), getattr(result, "artifacts", None)
    if not success:
        return
    for item in artifacts or ():
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if isinstance(path, str) and Path(path).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            card.push_inline_items(PANEL_ID, [item])
            return


class LivePreview(QPushButton):
    """单卡只保留最新一张，点击查看原图。使用画廊的有界解码线程池。"""

    heightChanged = pyqtSignal()
    previewImageRequested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._job = None
        self._source = None
        self._pixmap = None
        self.setFlat(True)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFixedHeight(0)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("查看运行预览原图")
        self.setToolTip("运行预览 · 点击查看原图")
        self.clicked.connect(self._open)
        self.hide()

    def _open(self):
        if self._source and self._job is None:
            self.previewImageRequested.emit(self._source[0])

    def update_items(self, items):
        item = items[-1]
        source = (item["path"], item.get("size"))
        if source == self._source:
            return
        if self._job is not None:
            self._job.cancelled = True
        self._source = source
        dpr = self.devicePixelRatioF()
        self._job = _ThumbnailRead(source[0], round(700 * dpr), round(300 * dpr), fit=True)
        self._job.ready.connect(self._loaded)
        self._job.start()

    @pyqtSlot(object, QImage)
    def _loaded(self, job, image):
        if job is not self._job:
            return
        self._job = None
        if image.isNull():
            self._source = None
            self._pixmap = None
            self.hide()
            self.setFixedHeight(0)
        else:
            self._pixmap = QPixmap.fromImage(image)
            self._pixmap.setDevicePixelRatio(self.devicePixelRatioF())
            self.setFixedHeight(round(image.height() / self.devicePixelRatioF()) + 8)
            self.show()
            self.update()
        self.heightChanged.emit()

    def paintEvent(self, a0):
        if self._pixmap is None:
            return
        from PyQt5.QtGui import QPainter

        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        area = self.rect().adjusted(0, 4, 0, -4)
        size = self._pixmap.size().scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
        area.setSize(size)
        area.moveCenter(self.rect().center())
        painter.drawPixmap(area, self._pixmap)
        painter.end()
