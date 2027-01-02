"""Qt 只负责本地确认和 QSaveFile 原子提交，差异身份与内容由编辑审阅服务校验。"""

from PyQt5.QtCore import QIODevice, QSaveFile

from ..dependencies import edit_review


class SnapshotReport(str):
    """快照凭据只保留在 Python 端，不写入 HTML，也不接受网页提供的备份路径。"""

    snapshots: dict[str, object]

    def __new__(cls, html: str, snapshots: dict[str, object]):
        obj = super().__new__(cls, html)
        obj.snapshots = snapshots
        return obj


def toggle_snapshot_change(target, root, pair, reverted, index, undo, confirm):
    def stage(updated):
        output = QSaveFile(str(target))
        output.setDirectWriteFallback(False)
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(output.errorString())
        if output.write(updated) != len(updated):
            output.cancelWriting()
            raise OSError(output.errorString())

        def commit():
            if not output.commit():
                raise OSError(output.errorString())

        return commit, output.cancelWriting

    message = edit_review.toggle_change(target, root, pair, set(reverted), index, undo, confirm, stage)
    if not message:
        reverted.symmetric_difference_update({index})
    return message
