# -*- coding: utf-8 -*-
"""
文件操作记录器 - 支持撤销功能

用于记录文件操作并在需要时回滚
"""

import os
import re
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from loguru import logger

from ..dependencies import session_records
from . import file_versions as versions
from .file_versions import (
    backup_info,
    continuous_history,
    file_lock,
    plan_restore,
    read_snapshot,
    release_version,
    review_change,
)

# ── P2-2b 备份配额扫描缓存 ──────────────────────────────
# 「配额走缓存/增量」落地：enforce_backup_limit 未超限时把 (目录快速签名,
# total) 记下；下次同签名直接判定未超限返回 []，免掉全量 rglob+逐文件 stat。
# 签名未捕获的变更（同路径覆盖写，备份命名含时间戳故罕见）后果是少清一轮，
# 下次任何新增即触发重扫，渐进收敛；超限场景每次全量扫描，FIFO 语义不变。
_QUOTA_SCAN_CACHE: dict[tuple, tuple] = {}
_QUOTA_SCAN_CACHE_MAX = 8
# 扫描不完整时不回收，避免清除未扫描版本仍引用的块。
_QUOTA_SCAN_ENTRY_LIMIT = 200_000

__all__ = [
    "FileOperationRecorder",
    "cleanup_backups_partitioned",
    "read_snapshot",
    "release_version",
    "backup_info",
    "continuous_history",
    "plan_restore",
    "review_change",
    "file_lock",
]


@dataclass
class RollbackResult:
    """回滚结果"""

    success_count: int = 0
    failed_count: int = 0
    failed_files: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)
    redo: list[dict] = field(default_factory=list)


class FileOperationRecorder:
    """
    文件操作记录器

    在文件操作前备份，记录操作信息，支持撤销回滚
    """

    # 支持记录的文件操作类型：注册表"文件写入"分组（write/edit/multi_edit，插件声明）
    # 主程序不写死工具名——新写工具注册到该 group 即自动纳入备份跟踪。
    TRACKED_OPERATION_GROUP = "文件写入"

    def __init__(self, session_store=None):
        self._session_store = session_store or session_records.SessionStore.get_instance()
        from .app_paths import get_app_data_dir

        # 编辑类备份根目录（顶层两类：edits=编辑类，deletes=删除类，2026-10-21 起）
        self._backup_base_dir = get_app_data_dir().resolve() / "backups" / "edits"

    def is_tracked_operation(self, tool_name: str) -> bool:
        """判断是否为需要记录的操作（registry 分组驱动）"""
        try:
            from ..dependencies import tools_registry

            reg = tools_registry().get(tool_name)
            if reg is not None:
                return reg.group == self.TRACKED_OPERATION_GROUP
        except Exception:
            pass
        return False

    AFTER_BACKUP_SUFFIX = ".after.bak"

    def _index(self, session, call, tool, target, backup):
        try:
            ok = self._session_store.record_file_operation(
                session_id=session, call_id=call, tool_name=tool, file_path=str(target), backup_path=str(backup)
            )
            if ok is False:
                raise OSError("写入备份索引失败")
        except Exception:
            backup.unlink(missing_ok=True)
            raise

    def _forget(self, session, call, backup):
        remove = getattr(self._session_store, "remove_file_backups", None)
        if callable(remove):
            remove([str(backup)])
        else:
            self._session_store.remove_file_operation(session, call)

    @contextmanager
    def edit_transaction(self, session, call, tool, path, before, after):
        """在提交前持久化前后版本。只撤掉未提交的记录，工具后处理不参与事务。"""
        target = Path(path).resolve()
        with file_lock(target):
            if before == after:
                yield
                return
            state = versions.file_state(target)
            if versions.current_bytes(target, state) != before:
                raise ValueError("备份期间文件已变化，未覆盖外部修改")
            mode = state[3] if state else 0o600
            with versions.STORE_LOCK:
                backup = versions.save_version(
                    self._backup_base_dir, target, before, after, mode=mode, session=session, call=call, tool=tool
                )
                self._index(session, call, tool, target, backup)
                versions._ACTIVE.add(backup)
            try:
                yield
            except BaseException:
                # 文件可能在原子替换后才抛异常。无法确认未提交时保留凭据。
                try:
                    state = versions.file_state(target)
                    if versions.current_bytes(target, state) == before:
                        with versions.STORE_LOCK:
                            self._forget(session, call, backup)
                            release_version(backup)
                except Exception as exc:
                    logger.warning(f"[FileRecorder] 保留未确认的备份 {backup}: {exc}")
                raise
            finally:
                with versions.STORE_LOCK:
                    versions._ACTIVE.discard(backup)

    def record_operation(self, session_id: str, call_id: str, tool_name: str, file_path: str) -> Optional[str]:
        """兼容未提供提交字节的第三方工具，保留其原始 .bak 契约。"""
        if not self.is_tracked_operation(tool_name):
            return None
        target = Path(file_path).resolve()
        with versions.STORE_LOCK:
            root = self._backup_base_dir / versions.digest(session_id.encode())[:24]
            root.mkdir(parents=True, exist_ok=True)
            state = versions.file_state(target)
            original = versions.current_bytes(target, state)
            suffix = ".created.bak" if original is None else ".empty.bak" if not original else ".bak"
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            backup = root / f"{timestamp}_{uuid.uuid4().hex}{suffix}"
            try:
                versions._publish(backup, original or b"")
                if state and state[3] & 0o100:
                    backup.chmod(0o700)
                self._index(session_id, call_id, tool_name, target, backup)
            except Exception:
                backup.unlink(missing_ok=True)
                raise
            versions._ACTIVE.add(backup)
            return str(backup)

    def finish_operation(self, session, call, target, backup, success):
        """仅在确认没有写入时丢弃失败操作。后处理异常不影响已提交版本。"""
        with versions.STORE_LOCK:
            try:
                current = versions.current_bytes(target, versions.file_state(target))
                if not success and current == read_snapshot(backup):
                    self._forget(session, call, backup)
                    backup.unlink(missing_ok=True)
                elif current is not None:
                    versions._publish(backup.with_suffix(".after.bak"), current)
                else:
                    versions._publish(backup.with_suffix(".deleted"), b"")
            finally:
                versions._ACTIVE.discard(backup)

    def record_after_operation(self, session_id: str, call_id: str, tool_name: str, file_path: str) -> Optional[str]:
        """
        记录文件操作后的备份（用于差异对比）

        Args:
            session_id: 会话 ID
            call_id: 工具调用 ID
            tool_name: 工具名称
            file_path: 目标文件路径

        Returns:
            str: 编辑后备份文件路径，失败返回 None
        """
        if not self.is_tracked_operation(tool_name):
            return None

        try:
            resolved_path = Path(file_path).resolve()

            # 获取对应的备份路径
            backup_path = self._get_backup_path(session_id, call_id, str(resolved_path))
            if not backup_path:
                logger.warning(f"[FileRecorder] 未找到对应的备份路径: session={session_id}, call={call_id}")
                return None

            backup_file = Path(backup_path)
            self.finish_operation(session_id, call_id, resolved_path, backup_file, True)
            return str(
                backup_file.with_suffix(".deleted" if backup_file.with_suffix(".deleted").exists() else ".after.bak")
            )

        except Exception as e:
            logger.error(f"[FileRecorder] 编辑后备份失败: {e}")
            return None

    def _get_backup_path(self, session_id: str, call_id: str, path=None) -> Optional[str]:
        """根据 session_id 和 call_id 获取备份路径"""
        operations = self._session_store.get_file_operations_by_call_id(session_id, call_id)
        for op in reversed(operations):
            if op.get("call_id") == call_id and (not path or op.get("file_path") == path):
                return op.get("backup_path")
        return None

    def _get_after_backup_path(self, backup_path: str) -> str:
        """根据备份路径获取编辑后备份路径"""
        return str(Path(backup_path).with_suffix(self.AFTER_BACKUP_SUFFIX))

    def cleanup_on_failure(self, session_id: str, call_id: str):
        """
        编辑失败时清理备份文件

        Args:
            session_id: 会话 ID
            call_id: 工具调用 ID
        """
        rows = self._session_store.get_file_operations_by_call_id(session_id, call_id)
        for op in reversed(rows):
            if op.get("call_id") != call_id:
                continue
            backup = Path(op["backup_path"])
            if backup.suffix == ".bak" and backup in versions._ACTIVE:
                target = Path(op["file_path"])
                with file_lock(target):
                    self.finish_operation(session_id, call_id, target, backup, False)
            return

    def _cleanup_backup_files(self, backup_path: str):
        """清理备份文件及其对应的编辑后备份"""
        try:
            backup_file = Path(backup_path)
            versions._ACTIVE.discard(backup_file)
            if backup_file.suffix in (".dfx", ".pin"):
                release_version(backup_file)
                return
            backup_file.with_suffix(".deleted").unlink(missing_ok=True)
            # 删除主备份文件
            if backup_file.exists():
                backup_file.unlink()
                logger.debug(f"[FileRecorder] 已删除备份: {backup_file}")

            # 删除编辑后备份文件
            after_backup = self._get_after_backup_path(backup_path)
            after_file = Path(after_backup)
            if after_file.exists():
                after_file.unlink()
                logger.debug(f"[FileRecorder] 已删除编辑后备份: {after_file}")
        except Exception as e:
            logger.warning(f"[FileRecorder] 清理备份失败: {e}")

    def get_operations_for_preview(self, session_id: str, call_id: str) -> List[Dict]:
        """
        获取指定 call_id 的操作记录

        Args:
            session_id: 会话 ID
            call_id: 工具调用 ID

        Returns:
            List[Dict]: 操作列表
        """

        operations = self._session_store.get_file_operations_by_call_id(session_id, call_id)

        return operations

    def get_all_operations_for_session(self, session_id: str) -> List[Dict]:
        """获取指定会话的所有文件操作"""

        return self._session_store.get_all_file_operations(session_id)

    def get_operations_for_calls(self, session_id, call_ids):
        query = getattr(self._session_store, "get_file_operations_for_calls", None)
        if callable(query) and "get_operations_for_preview" not in self.__dict__:
            return query(session_id, call_ids)
        return [op for call in call_ids for op in self.get_operations_for_preview(session_id, call)]

    def rollback_operations(self, operations, *, keep_backups=False, capture_redo=False) -> RollbackResult:
        """按文件合并撤销。先验证每个版本，实际写入每个文件一次。"""
        result = RollbackResult()
        grouped = {}
        for op in operations:
            grouped.setdefault(op["file_path"], []).extend(op.get("_history") or [op])
        for name, history in grouped.items():
            target = Path(name)
            pin = current = None
            try:
                with file_lock(target), versions.STORE_LOCK:
                    backups = [Path(op["backup_path"]) for op in history]
                    state = versions.file_state(target)
                    current = versions.current_bytes(target, state)
                    reviewed = history[0].get("_reviewed")
                    if reviewed is not None and reviewed != versions.fingerprint(current):
                        raise ValueError("文件在预览后已变化")
                    desired = plan_restore(target, backups, current, legacy_review=reviewed is not None)
                    if history[0].get("_desired") not in (None, versions.fingerprint(desired)):
                        raise ValueError("还原目标在预览后已变化")
                    mode = state[3] if state else 0o600
                    if not state:
                        first = backups[0]
                        mode = (
                            versions.manifest(first)["mode"]
                            if first.suffix in (".dfx", ".pin")
                            else first.stat().st_mode & 0o777
                        )
                    if capture_redo:
                        pin = versions.save_version(
                            self._backup_base_dir, target, current, desired, mode=mode, pin=True
                        )
                    versions.atomic_restore(target, current, desired, state, mode)
                    if pin:
                        result.redo.append({"file_path": name, "backup_path": str(pin), "version_pin": True})
                    result.success_count += 1
                    if not keep_backups:
                        for op in history:
                            self._cleanup_backup_files(op["backup_path"])
                        try:
                            if remove := getattr(self._session_store, "remove_file_backups", None):
                                remove([op["backup_path"] for op in history])
                        except Exception as exc:
                            logger.warning(f"[FileRecorder] 清理已还原版本索引失败: {exc}")
            except Exception as exc:
                result.failed_count += 1
                result.failed_files.append(name)
                result.reasons[name] = str(exc)
                logger.warning(f"[FileRecorder] 保留工作区和备份 {name}: {exc}")
                if pin:
                    # 提交后回读失败时保留撤销前状态，便于离线提取。
                    try:
                        if versions.current_bytes(target, versions.file_state(target)) == current:
                            release_version(pin)
                        else:
                            result.redo.append({"file_path": name, "backup_path": str(pin), "version_pin": True})
                    except OSError, ValueError:
                        logger.warning(f"[FileRecorder] 已保留还原前版本 {pin}")
        return result

    def clear_session(self, session_id: str) -> Tuple[int, List[str]]:
        """
        清空会话的所有文件操作和备份

        Args:
            session_id: 会话 ID

        Returns:
            Tuple[int, List[str]]: (删除的记录数, 备份文件路径列表)
        """
        with versions.STORE_LOCK:
            directory = self._backup_base_dir / versions.digest(session_id.encode())[:24]
            if any(path.parent == directory for path in versions._ACTIVE):
                raise OSError("当前会话仍有文件正在写入，请稍后清理")
            deleted_count, backup_paths = self._session_store.clear_session_file_operations(session_id)
            for backup_path in backup_paths:
                self._cleanup_backup_files(backup_path)
            if any(path.endswith(".dfx") for path in backup_paths):
                _prune(self._backup_base_dir, None)
        return deleted_count, backup_paths


def enforce_backup_limit(backup_base_dir, limit_mb: float, exclude_names: tuple = (), *, session_store=None) -> list:
    """按版本时间回收。0 表示不限。旧快照成对处理，块只在最后一份引用删除后回收。"""
    base = Path(backup_base_dir)
    if float(limit_mb) <= 0 or not base.is_dir():
        return []
    with versions.STORE_LOCK:
        removed = _prune(base.resolve(), int(float(limit_mb) * 1024 * 1024), exclude_names)
    paths = [str(p) for p in removed if p.suffix in (".dfx", ".bak") and not p.name.endswith(".after.bak")]
    if paths:
        try:
            from .app_paths import get_app_data_dir

            if session_store is None and base.resolve() == get_app_data_dir().resolve() / "backups":
                session_store = session_records.SessionStore.get_instance()
            if remove := getattr(session_store, "remove_file_backups", None):
                remove(paths)
        except Exception as exc:
            logger.warning(f"[FileRecorder] 过期备份索引清理失败: {exc}")
    return removed


def _prune(base, limit, excluded=()):
    """limit=None 仅清扫不可达对象。遍历不完整时绝不根据不完整的引用表删除对象。"""
    cache_key = str(base), tuple(excluded)
    sig = _dir_quick_signature(base)
    cached = _QUOTA_SCAN_CACHE.get(cache_key)
    if limit is not None and sig and cached and cached[0] == sig and cached[1] <= limit:
        return []

    sizes, times, groups, records = {}, {}, {}, {}
    objects = set()
    references = Counter()
    total = 0

    def fail(exc):
        raise exc

    try:
        for directory, subdirs, names in os.walk(base, onerror=fail):
            folder = Path(directory)
            if folder == base:
                subdirs[:] = [name for name in subdirs if name not in excluded]
            for name in names:
                path = folder / name
                if path.is_symlink() or not path.is_file() or name.startswith(".pending-"):
                    continue
                if len(sizes) >= _QUOTA_SCAN_ENTRY_LIMIT:
                    logger.warning("[FileRecorder] 备份记录过多，跳过本次清理以保护共享版本")
                    return []
                info = path.stat()
                sizes[path] = info.st_size
                total += info.st_size
                if path.parent.parent.name == ".objects":
                    objects.add(path)
                    continue
                if path.suffix in (".dfx", ".pin"):
                    record = versions.manifest(path)
                    blocks = {
                        versions.object_path(path.parent.parent, key)
                        for side in ("before", "after")
                        for key in (record[side] or {}).get("blocks", ())
                    }
                    references.update(blocks)
                    records[path] = blocks
                    if path.suffix == ".pin" and time.time_ns() - record["created"] < 48 * 3600 * 10**9:
                        continue
                    times[path] = record["created"]
                    groups[path] = [path]
                else:
                    primary = path
                    if name.endswith(".after.bak"):
                        primary = path.with_name(name.removesuffix(".after.bak") + ".bak")
                    elif name.endswith(".deleted"):
                        primary = path.with_suffix(".bak")
                    groups.setdefault(primary, []).append(path)
                    if primary == path or primary not in times:
                        stamp = re.search(r"(\d{8}_\d{6}_\d{6})_", primary.name)
                        times[primary] = info.st_mtime_ns
                        if stamp:
                            try:
                                dt = datetime.strptime(stamp[1], "%Y%m%d_%H%M%S_%f")
                                times[primary] = int(dt.timestamp() * 1e9)
                            except ValueError:
                                pass
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning(f"[FileRecorder] 无法确认完整的版本引用，跳过清理: {exc}")
        return []

    removed = []

    def drop(path):
        nonlocal total
        try:
            path.unlink()
        except OSError as exc:
            logger.warning(f"[FileRecorder] 备份清理失败: {path} ({exc})")
            return False
        total -= sizes[path]
        removed.append(path)
        return True

    for path in objects.difference(references):
        drop(path)
    for primary in sorted(groups, key=times.__getitem__):
        if primary in versions._ACTIVE:
            continue
        if primary.suffix != ".pin" and (limit is None or total <= limit):
            continue
        # 先移除主记录。若受权限保护，仍保留完整配对和所有共享对象。
        if primary in sizes and not drop(primary):
            continue
        for path in groups[primary]:
            if path != primary:
                drop(path)
        for block in records.get(primary, ()):
            references[block] -= 1
            if not references[block] and block in objects:
                drop(block)
    if sig and not removed and limit is not None and total <= limit and not any(p.suffix == ".pin" for p in records):
        if len(_QUOTA_SCAN_CACHE) >= _QUOTA_SCAN_CACHE_MAX:
            _QUOTA_SCAN_CACHE.clear()
        _QUOTA_SCAN_CACHE[cache_key] = (sig, total)
    return removed


def cleanup_backups_partitioned(backups_dir, limit_mb: float) -> dict:
    """分治清理两类备份（启动期与 UI「立即清理」共用同一入口）

    两类备份**分治配额**，不可改回统算：
    - 编辑类备份（每次编辑一条，高频产物）：配额 = limit_mb，排除 deletes/
      （2026-10-21 起目录顶层分两类，本函数兼容旧布局：直接扫 backups_dir
      顶层但排除 deletes/，旧 session_id 目录与新 edits/ 都能被清到）
    - 删除类备份（用户误删后唯一恢复手段）：配额 = max(100, limit_mb // 4)
      下限 100MB 是保底，避免总配额很小时快照被挤成 0

    共享一个 FIFO 配额会让日常编辑把快照挤干净 —— 安全功能静默失效，不可接受。

    Args:
        backups_dir: 备份根目录（其下 `deletes/` 为删除类备份）
        limit_mb: 总配额；<= 0 表示不限（两个分支都不清理）

    Returns:
        {"file_backups_removed": [...], "snapshots_removed": [...], "snapshot_limit_mb": int}
    """
    base = Path(backups_dir)
    limit = int(float(limit_mb or 0))
    # 快照配额派生规则：总配额 1/4，下限 100MB
    snapshot_limit = max(100, limit // 4) if limit > 0 else 0
    removed_files = enforce_backup_limit(base, limit, exclude_names=("deletes", "deleted", "trash"))
    removed_snaps = enforce_backup_limit(base / "deletes", snapshot_limit)
    return {
        "file_backups_removed": removed_files,
        "snapshots_removed": removed_snaps,
        "snapshot_limit_mb": snapshot_limit,
    }


def _dir_quick_signature(base: Path) -> tuple:
    """备份目录快速签名：全树**目录**条目的 (相对路径, mtime_ns) 集。

    为什么只收目录：新建文件必刷新其所在目录的 mtime（NTFS 上父目录 mtime
    只在直接子项增删时刷新，深层新增不向上传导——顶层签名会漏检，实测
    edits/<sid>/ 新增文件时 backups 顶层 mtime 不变），因此必须收到每个
    目录层。目录数 ≪ 文件数（备份是高频小文件），签名成本 = 全树 scandir
    + 每目录一次 stat，省掉文件级 stat（实测占扫描开销大头）。
    已知漏检窗口：文件**原地覆盖写**（同路径替换内容）不刷任何目录 mtime——
    备份命名含时间戳，覆盖写罕见；漏检后果是少清一轮，下次任何新增即触发
    重扫，渐进收敛，不会静默永久超限。目录不存在/不可读返回 ()（视为无效
    签名，调用方跳过缓存判定）。
    """
    sig: list = []
    try:
        for dirpath, _dirnames, _filenames in os.walk(base):
            dp = Path(dirpath)
            try:
                rel = dp.relative_to(base).as_posix()
                sig.append((rel, dp.stat().st_mtime_ns))
            except OSError, ValueError:
                continue
    except OSError:
        return ()
    return tuple(sorted(sig))
