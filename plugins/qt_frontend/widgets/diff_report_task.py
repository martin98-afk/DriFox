"""文件差异只在后台读快照、对比和生成 HTML。窗口状态与页面更新留在主线程。"""

from collections.abc import Callable

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QObject, QThreadPool, pyqtSignal


class DiffReportTask(QObject):
    """单次只读任务。完成信号直接连到接收窗口，窗口销毁后由 Qt 自动断开。"""

    finished = pyqtSignal(object, object, str)

    def __init__(self, build: Callable[[], object], receive):
        super().__init__()
        self._build = build
        # 接收者是界面线程的 QObject，Qt 跨线程自动排队。
        self.finished.connect(receive)

    def start(self):
        pool = QThreadPool.globalInstance()
        assert pool is not None
        pool.start(self._run)

    def _run(self):
        try:
            html = self._build()
        except UnicodeError:
            self.finished.emit(self, None, "此文件无法显示文本差异。")
        except ValueError as exc:
            self.finished.emit(self, None, str(exc))
        except OSError:
            self.finished.emit(self, None, "文件或备份已变化，请重新打开预览。")
        except Exception:
            logger.exception("生成文件差异预览失败")
            self.finished.emit(self, None, "暂时无法生成差异预览。")
        else:
            # SnapshotReport 是带快照信息的字符串子类，跨线程不能转换成普通 str。
            self.finished.emit(self, html, "")


class DiffReportQueue(QObject):
    """单个入口按点击顺序打开不同报告。重复点击合并，退出会话时丢弃排队项目。"""

    def __init__(self, parent):
        super().__init__(parent)
        self._pending = {}

    def clear(self):
        self._pending.clear()

    def request(self, owner, session_id, operations=None, *, title="差异审阅", working_tree=False, patches=(), load_operations=None):
        from ..utils.theme_manager import is_light_theme
        from .ui_helpers import generate_multi_file_diff_html

        # 只把路径快照传给后台，不能在工作线程读取会话、主题或活动标签。
        paths = tuple((op.get("file_path"), op.get("backup_path")) for op in (operations or ()))
        key = (owner, session_id, title, working_tree, (paths, patches, load_operations is not None))
        if self._pending and next(iter(self._pending))[:2] != (owner, session_id):
            self.clear()
        if key in self._pending:
            return
        light = is_light_theme()

        def build():
            records = load_operations(session_id) if load_operations is not None else [
                {"file_path": path, "backup_path": backup} for path, backup in paths
            ]
            if not records:
                raise ValueError("当前会话没有文件修改记录")
            return generate_multi_file_diff_html(
                records,
                working_tree=working_tree,
                fallback_to_disk=not working_tree,
                light=light,
                patches=patches,
            )
        task = self._pending[key] = DiffReportTask(build, self._done)
        if len(self._pending) == 1:
            task.start()

    def _done(self, task, html, error):
        from ..qt.info_bar import InfoBar
        from .tab_manager_window import TabManagerWindow
        from .ui_helpers import show_diff_viewer

        key = next(iter(self._pending), None)
        if key is None or self._pending.get(key) is not task:
            return
        del self._pending[key]
        owner, session_id, title, _, _ = key
        host = TabManagerWindow.get_instance()
        if (
            sip.isdeleted(owner)
            or owner._current_session_id_for_extras() != session_id
            or (host is not None and (sip.isdeleted(host) or host.get_current_window() is not owner))
        ):
            self.clear()
            return
        if self._pending:
            next(iter(self._pending.values())).start()
        if not error:
            try:
                show_diff_viewer(owner, html, title=title)
                return
            except Exception:
                logger.exception("打开文件差异预览失败")
                error = "暂时无法打开差异预览。"
        InfoBar.warning("差异预览失败", error, parent=owner.window())
