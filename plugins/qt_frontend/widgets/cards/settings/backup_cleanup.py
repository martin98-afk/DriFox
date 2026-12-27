"""两个设置入口共用的后台配额清理。"""

from loguru import logger
from PyQt5.QtCore import QObject, QThreadPool, pyqtSignal

from ....dependencies import base_paths, file_operation_recorder
from ....qt.info_bar import InfoBar, InfoBarPosition


class _Cleanup(QObject):
    finished = pyqtSignal(object, str)

    def __init__(self, owner, limit):
        super().__init__(owner)
        self.root = base_paths.get_app_data_dir() / "backups"
        self.limit = limit
        self.owner = owner
        self.finished.connect(self._done)

    def run(self):
        try:
            result = file_operation_recorder.cleanup_backups_partitioned(self.root, self.limit)
            error = ""
        except Exception as exc:
            logger.warning(f"清理备份失败 {exc}")
            result, error = {}, str(exc)
        try:
            self.finished.emit(result, error)
        except RuntimeError:
            pass  # 工作线程返回前设置窗口已经销毁

    def _done(self, result, error):
        owner = self.owner
        owner._backup_cleanup = None
        if hasattr(owner, "_sync_clean_btn_enabled"):
            owner._sync_clean_btn_enabled()
            owner._refresh_snapshot_stats()
        edits = len(result.get("file_backups_removed") or [])
        snapshots = len(result.get("snapshots_removed") or [])
        notify = InfoBar.warning if error else InfoBar.success
        notify(
            "清理失败" if error else "清理完成",
            error or f"已清理 {edits} 个编辑备份文件、{snapshots} 个删除快照文件。",
            duration=3000,
            parent=owner.window(),
            position=InfoBarPosition.BOTTOM,
        )
        self.deleteLater()


def start_cleanup(owner, limit):
    if limit <= 0 or getattr(owner, "_backup_cleanup", None) is not None:
        return
    owner._backup_cleanup = _Cleanup(owner, limit)
    if hasattr(owner, "clean_btn"):
        owner.clean_btn.setEnabled(False)
    pool = QThreadPool.globalInstance()
    assert pool is not None
    pool.start(owner._backup_cleanup.run)
