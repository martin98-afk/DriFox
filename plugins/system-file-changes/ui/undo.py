"""只还原卡片里的所选文件，保留会话和后续编辑。"""

from pathlib import Path

from drifox_zero.sdk import FileUndoReview, diff_file_state as _file_state


class ChangesUndoReview(FileUndoReview):
    keep_label = ""
    restore_label = "还原所选文件"

    def __init__(self, host, owner, operations):
        self.scope_id = getattr(owner, "_window_id", "")
        self.confirmed_operations = None
        self.operations = [dict(op) for op in operations]
        self.after = {op["file_path"]: Path(op["backup_path"]).with_suffix(".after.bak") for op in self.operations}
        super().__init__(host, owner, self.operations)

    def matches(self, owner, sid, operations):
        return (
            self.owner is owner
            and self.session_id == sid
            and self.scope_id == getattr(owner, "_window_id", "")
            and self.operations == operations
        )

    def sync_owner(self):
        if self.owner.__dict__.get("_pending_file_undo") is not self:
            self.close_review()
        else:
            super().sync_owner()

    def _checked_versions(self, task, selected, error):
        # 基类先关闭窗口再同步发送 confirmed。仅在本次校验交付期间允许同一组操作，
        # 避免已取消的窗口迟到的信号仍能提交。
        self.confirmed_operations = selected
        try:
            super()._checked_versions(task, selected, error)
        finally:
            self.confirmed_operations = None

    def _state(self, path):
        current, before = super()._state(path)
        backup = self.first_operations[path]["backup_path"]
        if Path(self.histories[path][-1]["backup_path"]).suffix == ".dfx":
            return current, before
        if before[0] == 0 and not str(backup).endswith((".created.bak", ".empty.bak")):
            raise ValueError("旧备份无法区分新建文件与原有空文件")
        after = _file_state(self.after[path])
        if after is None:
            raise ValueError("缺少编辑后快照")
        target = Path(path)
        if current is None or target.is_symlink() or target.resolve() != target or current[0] != after[0]:
            raise ValueError("工作区已变化")
        return current, before, after

    def _submit(self, paths):
        if self.closed or not paths or any(path not in self.states for path in paths):
            return
        # 打开预览前已改写的同尺寸文件也须保护。按块比较，避免一次载入大文件。
        try:
            for path in paths:
                if Path(self.histories[path][-1]["backup_path"]).suffix == ".dfx":
                    continue
                with Path(path).open("rb") as current, self.after[path].open("rb") as after:
                    if any(
                        a != b
                        for a, b in zip(
                            iter(lambda: current.read(65536), b""), iter(lambda: after.read(65536), b""), strict=True
                        )
                    ):
                        raise ValueError
        except OSError, ValueError:
            self._show_notice("所选文件与本轮编辑后的内容不一致，请取消勾选已变化的文件。")
            return
        super()._submit(paths)
