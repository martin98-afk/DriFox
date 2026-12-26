"""文件差异只在后台读快照、对比和生成 HTML。窗口状态与页面更新留在主线程。"""

from collections.abc import Callable

from loguru import logger
from PyQt5.QtCore import QObject, Qt, QThreadPool, pyqtSignal


class DiffReportTask(QObject):
    """单次只读任务。完成信号直接连到接收窗口，窗口销毁后由 Qt 自动断开。"""

    finished = pyqtSignal(object, object, str)

    def __init__(self, build: Callable[[], str], receive):
        super().__init__()
        self._build = build
        self.finished.connect(receive, Qt.QueuedConnection)

    def start(self):
        QThreadPool.globalInstance().start(self._run)

    def _run(self):
        try:
            html = self._build()
        except UnicodeError:
            self.finished.emit(self, None, "此文件无法显示文本差异，勾选后将按备份还原。")
        except OSError:
            self.finished.emit(self, None, "文件或备份已变化，请重新打开预览。")
        except Exception:
            logger.exception("生成文件差异预览失败")
            self.finished.emit(self, None, "暂时无法生成差异预览。")
        else:
            # SnapshotReport 是带快照信息的字符串子类，跨线程不能转换成普通 str。
            self.finished.emit(self, html, "")
