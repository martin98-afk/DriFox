"""历史记录与基础存储接口的衔接。优先使用引擎已有的专用操作。"""

import copy
from typing import TypeGuard

from ..dependencies import contracts, engine_messages

_MISSING = object()


def ready(store) -> bool:
    status = getattr(store, "is_initialized", _MISSING)
    if status is _MISSING:
        return isinstance(store, contracts.SessionStorageEngine)
    return bool(status() if callable(status) else status)


def lightweight(store, limit: int, project: str | None = None) -> list[dict] | None:
    load = getattr(store, "get_sessions_lightweight", None)
    if callable(load):
        rows = load(limit=limit, project=project) if project is not None else load(limit=limit)
        if rows is None or isinstance(rows, list):
            return rows
        raise TypeError("存储引擎未返回会话列表")
    rows = store.get_by_project(project, limit=limit) if project else store.get_all(limit=limit)
    if rows is None:
        return None
    # 有的内存引擎直接返回内部对象。列表释放消息及标题编辑均不能修改插件的原件。
    return [
        {**{k: v for k, v in row.items() if k != "messages"}, "messages": [], "_messages_released": True}
        for row in rows
    ]


def valid_messages(messages: object) -> TypeGuard[list[dict]]:
    if not isinstance(messages, list):
        return False
    # 存储先热更新时，旧会话服务尚未发布角色表。此时只接受旧协议的四种角色。
    roles = getattr(engine_messages, "VALID_MESSAGE_ROLES", ("system", "user", "assistant", "tool"))
    for item in messages:
        role = item.get("role") if isinstance(item, dict) else None
        if not isinstance(role, str) or role.strip() not in roles:
            return False
    return True


def has_complete_body(record: dict) -> bool:
    """仅完整正文可恢复、回写或归档。对话轮数和归档消息行数各有含义。"""
    messages = record.get("messages")
    if record.get("_messages_released") or not valid_messages(messages):
        return False
    if not messages and record.get("message_count") not in (None, 0, "0"):
        return False
    return record.get("archive_message_rows", len(messages)) == len(messages)


def complete(record, sid: str) -> bool:
    return isinstance(record, dict) and record.get("session_id") == sid and has_complete_body(record)


def read(store, sid: str) -> dict | None:
    load = getattr(store, "get_session", None)
    record = load(sid) if callable(load) else copy.deepcopy(store.get(sid))
    if record is None or isinstance(record, dict):
        return record
    raise TypeError("存储引擎未返回会话记录")


def save(store, record: dict) -> bool:
    write = getattr(store, "save_session", None) or store.save
    return bool(write(record))


def delete(store, sid: str) -> bool:
    remove = getattr(store, "delete_session", None) or store.delete
    return bool(remove(sid))


def edit(store, sid: str, pending: dict | None, **changes) -> bool:
    """无专用元数据写入时，从完整副本更新。不能把轻量索引作为整条会话保存。"""
    if not isinstance(store, contracts.SessionStorageEngine):
        return False
    current = pending if pending is not None else store.get(sid)
    if not complete(current, sid):
        return False
    return bool(store.save(copy.deepcopy({**current, **changes})))
