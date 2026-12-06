"""分享记录的单文件同步策略，兼容既有 Gitee 文件及本地合并基准。"""

import hashlib
import json
from pathlib import Path

from . import db

local_file = Path("share/records.json")
remote_path = "drifox/share_records.json"
base_name = "share_records.json"
legacy_sha_key = "records_sha"


def _business_fields(row: dict) -> dict:
    return {k: v for k, v in row.items() if k not in {"id", "sync_id"}}


def merge_records(
    local: list[dict], remote: list[dict], base: list[dict], deleted: set[str]
) -> list[dict]:
    """三方合并，已同步记录的单侧删除传播，首次遇到的同号记录两份都保留。"""
    ours = {db.record_key(row): row for row in local}
    theirs = {db.record_key(row): row for row in remote}
    ancestor = {db.record_key(row): row for row in base}
    result = []
    used = set()
    next_id = max((row["id"] for row in local + remote), default=0) + 1
    # 界面的删除和下载回调持有本机编号；已显示的记录保持原编号。
    for key in dict.fromkeys([*ours, *theirs]):
        if key in deleted and key not in ours:
            continue
        if key in ancestor and (key not in ours or key not in theirs):
            continue
        local_row = ours.get(key)
        if local_row is not None:
            changed = key not in ancestor or _business_fields(local_row) != _business_fields(ancestor[key])
            row = local_row if changed else theirs[key]
            row = {**row, "id": local_row["id"]}
        else:
            row = theirs[key]
        if row["id"] in used:
            row = {**row, "id": next_id}
            next_id += 1
        if db.record_key(row) != key:
            row = {**row, "sync_id": key}
        result.append(row)
        used.add(row["id"])
    return sorted(result, key=lambda r: str(r.get("created_at", "")), reverse=True)


def digest(payload: bytes) -> str:
    # 每台设备的界面编号与展示顺序可不同。指纹按跨设备标识和业务内容计算。
    business = {
        db.record_key(row): _business_fields(row)
        for row in db.parse_records(payload)
    }
    return hashlib.sha256(json.dumps(business, sort_keys=True).encode()).hexdigest()


def apply_remote(local_path: Path, content: bytes, base_content: bytes | None) -> None:
    remote = db.parse_records(content)
    base = db.parse_records(base_content) if base_content is not None else []
    with db.records_lock(local_path):
        if local_path.exists():
            local = db.parse_records(local_path.read_bytes())
            deleted = db.deleted_keys(local_path.with_name("records.deleted.json"))
            merged = merge_records(local, remote, base, deleted)
        else:
            merged = remote
        db.replace_bytes(local_path, content if merged == remote else db.encode_records(merged))
