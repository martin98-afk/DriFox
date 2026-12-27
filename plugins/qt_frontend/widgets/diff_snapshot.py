"""回合差异的局部还原。只从宿主保存的快照生成写入内容。"""

import difflib
import hashlib
from dataclasses import dataclass
from pathlib import Path

from PyQt5.QtCore import QIODevice, QSaveFile

from ..dependencies import file_operation_recorder as versions


@dataclass(frozen=True)
class SnapshotPair:
    before: Path
    after: Path
    before_digest: bytes
    after_digest: bytes


class SnapshotReport(str):
    """快照凭据只保留在 Python 端，不写入 HTML，也不接受网页提供的备份路径。"""

    snapshots: dict[str, SnapshotPair]

    def __new__(cls, html: str, snapshots: dict[str, SnapshotPair]):
        obj = super().__new__(cls, html)
        obj.snapshots = snapshots
        return obj


def snapshot_digest(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _lines(data):
    text = data.decode("utf-8")
    if "\0" in text or any(c in text for c in "\v\f\x1c\x1d\x1e\x85\u2028\u2029"):
        raise ValueError("此文件不能按行还原")
    lines = text.splitlines(keepends=True)
    return lines, [line.rstrip("\r\n") for line in lines]


def _check_file(target, root, expected):
    resolved = target.resolve(strict=True)
    if not target.is_absolute() or resolved != target or not resolved.is_relative_to(root.resolve(strict=True)):
        raise ValueError("仅可还原当前项目内的普通文件")
    if ".git" in resolved.parts or not target.is_file() or target.stat().st_nlink != 1:
        raise ValueError("不支持还原该文件")
    if target.read_bytes() != expected:
        raise ValueError("文件已有其他改动，已停止写入。请重新查看差异。")


def toggle_snapshot_change(target, root, pair, reverted, index, undo, confirm):
    """按回合内的原始改动序号重建文件，多次撤销时不依赖已移动的行号。"""

    def snapshots():
        before = versions.read_snapshot(pair.before, target=target)
        after = (
            versions.read_snapshot(pair.after, True, target) if pair.after.suffix == ".dfx" else pair.after.read_bytes()
        )
        if before is None or after is None:
            raise ValueError("新增和删除文件请使用文件级还原")
        return before, after

    before, after = snapshots()
    if snapshot_digest(before) != pair.before_digest or snapshot_digest(after) != pair.after_digest:
        raise ValueError("回合快照已变化，请重新查看差异")
    old, old_keys = _lines(before)
    new, new_keys = _lines(after)
    matcher = difflib.SequenceMatcher(None, old_keys, new_keys)
    changes = [op[1:] for op in matcher.get_opcodes() if op[0] != "equal"]
    if not 0 <= index < len(changes) or (index in reverted) == undo:
        raise ValueError("改动状态已变化，请重新查看差异")

    def build(indices):
        output = []
        cursor = 0
        for i in sorted(indices):
            a, b, c, d = changes[i]
            output.extend(new[cursor:c])
            output.extend(old[a:b])
            cursor = d
        output.extend(new[cursor:])
        if any(not line.endswith(("\r", "\n")) for line in output[:-1]):
            raise ValueError("还原会合并相邻行，请改用文件级还原")
        return "".join(output).encode("utf-8")

    expected = build(reverted)
    desired = reverted ^ {index}
    updated = build(desired)
    a, b, c, d = changes[index]
    _check_file(target, root, expected)
    if not confirm(target, a, b, c, d, undo):
        return "已取消"
    # 确认期间文件或快照可能已被其他应用修改。
    if snapshots() != (before, after):
        raise ValueError("回合快照已变化，已停止写入")
    output = QSaveFile(str(target))
    output.setDirectWriteFallback(False)
    if not output.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(output.errorString())
    try:
        if output.write(updated) != len(updated):
            raise OSError(output.errorString())
        with versions.file_lock(target):
            _check_file(target, root, expected)
            if not output.commit():
                raise OSError(output.errorString())
            _check_file(target, root, updated)
    except Exception:
        output.cancelWriting()
        raise
    reverted.symmetric_difference_update({index})
    return ""
