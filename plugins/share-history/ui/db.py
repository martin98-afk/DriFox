"""分享历史的本地存储。导出事件、工作台和同步共用同一个存储层。"""

import json
import logging
import os
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def get_app_data_dir() -> Path:
    override = os.environ.get("DRIFOX_DATA_DIR")
    if override:
        return Path(override)
    if not getattr(sys, "frozen", False) and not hasattr(sys, "_MEIPASS"):
        return Path(".drifox")
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Drifox" / ".drifox"
    return Path.home() / ".drifox"


def get_share_dir() -> Path:
    """获取分享根目录 ~/.drifox/share/"""
    return get_app_data_dir() / "share"


def get_records_path() -> Path:
    """获取分享记录文件路径 ~/.drifox/share/records.json"""
    return get_share_dir() / "records.json"


@contextmanager
def records_lock(records_path: Path):
    """锁定独立的固定文件；原子替换 records.json 不会改变锁的对象。"""
    records_path.parent.mkdir(parents=True, exist_ok=True)
    with records_path.with_suffix(".lock").open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield  # 关闭句柄即释放锁，进程异常退出也会释放。


# ── 内部读写 ──────────────────────────────────────────────


def parse_records(payload: bytes) -> list[dict]:
    rows = json.loads(payload)
    if not isinstance(rows, list) or any(not isinstance(row, dict) or type(row.get("id")) is not int for row in rows):
        raise ValueError("分享记录格式无效")
    return rows


def encode_records(rows: list[dict]) -> bytes:
    return json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8")


def replace_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as stream:
        stream.write(payload)
        stream.close()
        Path(stream.name).replace(path)


def record_key(row: dict) -> str:
    if row.get("sync_id"):
        return str(row["sync_id"])
    # 老数据只含本机整数编号。路径会随下载而更新，其余创建字段区分不同设备的同号记录。
    identity = {k: v for k, v in row.items() if k != "file_path"}
    return uuid.uuid5(uuid.NAMESPACE_OID, json.dumps(identity, sort_keys=True)).hex


def _load_records() -> list[dict] | None:
    try:
        return parse_records(get_records_path().read_bytes())
    except FileNotFoundError:
        return []
    except (ValueError, OSError) as e:
        logger.error(f"[ShareRecords] 读取失败: {e}")
        return None


def _save_records(records: list[dict]) -> bool:
    try:
        replace_bytes(get_records_path(), encode_records(records))
        return True
    except OSError as e:
        logger.error(f"[ShareRecords] 保存失败: {e}")
        return False


def _next_id(records: List[Dict[str, Any]]) -> int:
    """获取下一个自增 ID"""
    if not records:
        return 1
    return max(r.get("id", 0) for r in records) + 1


# ── CRUD API ──────────────────────────────────────────────


def insert_record(
    type_: str,
    title: str,
    format_: str,
    file_path: str = "",
    upload_url: str = "",
    ref_id: str = "",
    extra_info: Optional[Dict[str, Any]] = None,
) -> bool:
    """插入一条分享记录"""
    with records_lock(get_records_path()):
        records = _load_records()
        if records is None:
            return False
        record = {
            "id": _next_id(records),
            "sync_id": uuid.uuid4().hex,
            "type": type_,
            "title": title,
            "format": format_,
            "file_path": file_path or "",
            "upload_url": upload_url or "",
            "ref_id": ref_id or "",
            "extra_info": extra_info or {},
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        records.insert(0, record)  # 最新在最前面
        ok = _save_records(records)
        if ok:
            logger.debug(f"[ShareRecords] 插入记录 id={record['id']} type={type_} title={title}")
        return ok


def deleted_keys(path: Path) -> set[str]:
    if not path.exists():
        return set()
    keys = json.loads(path.read_bytes())
    if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
        raise ValueError("分享删除记录格式无效")
    return set(keys)


def _delete_records(records: list[dict], removed: list[dict]) -> bool:
    # 先记显式删除，再写记录列表。第二步失败时仍在列表的记录不会被过滤。
    try:
        path = get_share_dir() / "records.deleted.json"
        keys = deleted_keys(path) | {record_key(row) for row in removed}
        replace_bytes(path, json.dumps(sorted(keys)).encode())
        return _save_records(records)
    except (OSError, ValueError) as e:
        logger.error(f"[ShareRecords] 删除失败: {e}")
        return False


def _matching_index(records: list[dict], record_id: int, expected: dict | None) -> int | None:
    # 同步可能复用编号。删除和下载都只能更新仍与原快照一致的唯一记录。
    matched = None
    for index, row in enumerate(records):
        if row["id"] == record_id:
            if matched is not None or (expected is not None and _display_record(row) != expected):
                return None
            matched = index
    return matched


def delete_record(record_id: int, *, expected: dict | None = None) -> bool:
    """删除单条分享记录"""
    with records_lock(get_records_path()):
        records = _load_records()
        if records is None:
            return False
        index = _matching_index(records, record_id, expected)
        if index is None:
            return False
        removed = records.pop(index)
        ok = _delete_records(records, [removed])
        if ok:
            logger.debug(f"[ShareRecords] 删除记录 id={record_id}")
        return ok


def _display_record(record: dict) -> dict:
    """旧版 extra_info 是 JSON 字符串，读取和清空前使用同一份显示格式。"""
    extra = record.get("extra_info")
    if not isinstance(extra, str):
        return record
    try:
        extra = json.loads(extra)
    except ValueError:
        extra = {}
    return {**record, "extra_info": extra}


def get_records(limit: int | None = 500) -> List[Dict[str, Any]]:
    """按时间倒序读取。工作台传 None 以显示并搜索全部记录。"""
    records = _load_records()
    if records is None:
        raise OSError("无法读取分享记录")
    return [_display_record(row) for row in (records if limit is None else records[:limit])]


def clear_all_records(*, expected: list[dict] | None = None) -> bool:
    """在文件锁内复核确认范围，避免误删确认期间同步进来或复用了旧编号的记录。"""
    with records_lock(get_records_path()):
        records = _load_records()
        if records is None:
            return False
        if expected is not None and [_display_record(row) for row in records] != expected:
            return False
        return _delete_records([], records)


def update_record_file_path(record_id: int, file_path: str, *, expected: dict | None = None) -> bool:
    with records_lock(get_records_path()):
        records = _load_records()
        if records is None:
            return False
        index = _matching_index(records, record_id, expected)
        if index is None:
            return False
        records[index]["file_path"] = file_path
        return _save_records(records)


def records_signature() -> tuple[int, int] | None:
    try:
        stat = get_records_path().stat()
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None
