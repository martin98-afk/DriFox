"""编辑备份的差异投影、撤销审阅和局部还原。仅 UI 适配器提供确认与原子提交。"""

import difflib
import hashlib
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from . import file_operation_recorder as versions
from .app_paths import get_app_data_dir
from .file_versions import backup_info


def cleanup(limit):
    if limit <= 0:
        return {"edits": 0, "snapshots": 0}
    removed = versions.cleanup_backups_partitioned(get_app_data_dir() / "backups", limit)
    return {
        "edits": len(removed.get("file_backups_removed") or []),
        "snapshots": len(removed.get("snapshots_removed") or []),
    }


def release_pin(backup):
    versions.release_version(Path(backup))


def read_pair(backup):
    return tuple((versions.read_snapshot(backup, after) or b"").decode("utf-8", "replace") for after in (False, True))


def preview_state(path, backup):
    state = file_state(Path(backup)) if backup else None
    if state is None:
        raise FileNotFoundError
    if Path(path).is_symlink() or Path(path).resolve() != Path(path):
        raise ValueError("目标已改变")
    backup_info(backup)
    return file_state(Path(path)), state


@dataclass(frozen=True)
class SnapshotPair:
    before: Path
    after: Path
    before_digest: bytes
    after_digest: bytes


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


def toggle_change(target, root, pair, reverted, index, undo, confirm, stage):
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
    commit, cancel = stage(updated)
    try:
        with versions.file_lock(target):
            _check_file(target, root, expected)
            commit()
            _check_file(target, root, updated)
    except Exception:
        cancel()
        raise
    return ""


def file_state(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_ctime_ns, stat.st_dev


def preview(target, backup, current_state, backup_state, backups):
    # 排队期间文件可能已变大或已被替换。沿用打开时的大小限制和状态快照。
    if file_state(target) != current_state or file_state(backup) != backup_state:
        raise OSError("文件状态已变化")
    current = target.read_bytes() if current_state is not None else None
    if any(p.suffix == ".dfx" for p in backups):
        before = versions.plan_restore(target, backups, current, legacy_review=True)
    else:
        before = versions.read_snapshot(backup)
    current, before = current or b"", before or b""
    if not current and not before:
        return None
    if b"\x00" in current or b"\x00" in before:
        raise UnicodeError
    return current.decode(), before.decode(), snapshot_digest(current), snapshot_digest(before)


def review_changes(histories):
    selected = []
    for path, history in histories.items():
        try:
            current, desired = versions.review_change(path, [op["backup_path"] for op in history])
        except (OSError, ValueError) as exc:
            raise ValueError(f"{Path(path).name} 无法安全还原，{exc}。可取消勾选此文件。") from exc
        first = dict(history[0], _reviewed=current, _desired=desired)
        selected.append(dict(history[0], _history=[first, *history[1:]]))
    return selected


def diff_sources(operations, working_tree, fallback_to_disk):
    # 同一文件多次修改时，用首次编辑前与末次编辑后的快照保留回合净差异。
    snapshots = {}
    for op in operations:
        if backup := op.get("backup_path"):
            before = Path(backup)
            path = str(op.get("file_path") or before.name)
            snapshots.setdefault(path, []).append(before)

    for path, history in snapshots.items():
        before, last = history[0], history[-1]
        pair = None
        try:
            original = versions.read_snapshot(before, target=path) or b""
            old = original.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
            after = last if last.suffix == ".dfx" else last.with_suffix(".after.bak")
            missing = last.suffix != ".dfx" and not after.exists() and not last.with_suffix(".deleted").exists()
            disk = working_tree or (fallback_to_disk and missing)
            destination = path
            try:
                current = Path(path).read_bytes() if disk else versions.read_snapshot(last, True, path)
                if current is None:
                    current, destination = b"", "/dev/null"
                new = current.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
                if (
                    not disk
                    and Path(path).is_absolute()
                    and (original or not versions.backup_info(before)[1])
                    and current
                    and "\0" not in old
                    and "\0" not in new
                    and "\ufffd" not in old
                    and "\ufffd" not in new
                    and versions.continuous_history(path, history)
                ):
                    pair = SnapshotPair(before, after, snapshot_digest(original), snapshot_digest(current))
            except FileNotFoundError:
                if not working_tree:
                    raise
                new, destination = "", "/dev/null"
        except (OSError, ValueError) as exc:
            logger.warning(f"[DiffViewer] 无法读取 {path} 的回合快照: {exc}")
            continue
        yield path, destination, old, new, pair
