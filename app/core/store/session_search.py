"""历史正文检索。独立只读快照允许 WAL 写入和搜索同时进行。"""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from itertools import islice
from pathlib import Path

from loguru import logger

from app.core.store import message_log
from app.core.store.serde import deserialize


def make_hit(sid: str, index: int, message_id: str | None, msg: dict, needle: str) -> dict | None:
    text = message_log.searchable_text(msg.get("content"))
    offset = text.casefold().find(needle)
    if offset < 0:
        return None
    start = max(0, offset - 80)
    end = min(len(text), offset + len(needle) + 120)
    return {
        "session_id": sid,
        "message_index": index,
        "message_id": message_id,
        "role": msg.get("role", ""),
        "snippet": ("…" if start else "") + text[start:end] + ("…" if end < len(text) else ""),
        "match_offset": offset,
    }


def _positions(packed: bytearray, keys: set[bytes] | None):
    """单候选用 C 层反向查找。多候选只需从尾部遍历到最新有效命中。"""
    size = message_log.DIGEST_SIZE
    if keys is not None and len(keys) == 1:
        key = next(iter(keys))
        pos = packed.rfind(key)
        while pos >= 0 and pos % size:
            pos = packed.rfind(key, 0, pos + size - 1)
        if pos >= 0:
            yield pos // size, key
        return
    for pos in range(len(packed) - size, -1, -size):
        key = bytes(packed[pos : pos + size])
        if keys is None or key in keys:
            yield pos // size, key


def _latest(conn, sid, raw, keys, streaming, needle, cancelled, *, tail=None):
    head = message_log.revision(raw)
    if not head:
        messages = deserialize(raw) or []
        for index in islice(range(len(messages) - 1, -1, -1), tail):
            msg = messages[index]
            if isinstance(msg, dict) and (hit := make_hit(sid, index, None, msg, needle)):
                hit["message_id"] = message_log.stable_message_id(index, message_log.digest(msg))
                return hit
        return None
    packed = message_log.packed_refs(conn, sid, head)
    if streaming:
        pieces = conn.execute(
            """SELECT piece FROM session_stream_parts
               WHERE session_id=? AND revision=? AND field='content' ORDER BY id""",
            (sid, head),
        )
        msg = {"role": "assistant", "content": "".join(row[0] for row in pieces)}
        if hit := make_hit(sid, len(packed) // message_log.DIGEST_SIZE, None, msg, needle):
            return hit
    for index, key in islice(_positions(packed, keys), tail):
        if cancelled():
            return None
        row = conn.execute(
            "SELECT body FROM session_message_objects WHERE session_id=? AND digest=?", (sid, key)
        ).fetchone()
        if row and (
            hit := make_hit(sid, index, message_log.stable_message_id(index, key), deserialize(row[0]), needle)
        ):
            return hit
    return None


def _collect(conn, needle, candidates, limit, cancelled, live, hits, *, tail=None):
    results = []
    for start in range(0, len(candidates), 100):
        batch = candidates[start : start + 100]
        placeholders = ",".join("?" * len(batch))
        rows = dict(
            conn.execute(f"SELECT session_id,messages FROM sessions WHERE session_id IN ({placeholders})", batch)
        )
        for sid in batch:
            if cancelled():
                return results
            if sid not in rows:
                continue
            hit = _latest(conn, sid, rows[sid], hits.get(sid), sid in live, needle, cancelled, tail=tail)
            if hit:
                results.append(hit)
                if len(results) >= limit:
                    return results
            elif tail:
                # 高频词探测有缺口，不能越过较早的候选会话，继续完整索引查询。
                return []
    return results


def _search(conn, needle, ids, limit, cancelled):
    wanted = set(ids)
    live = {row[0] for row in conn.execute("SELECT DISTINCT session_id FROM session_stream_parts")}
    scan = {row[0] for row in conn.execute("SELECT session_id FROM session_search_pending")}
    hits: dict[str, set[bytes]] = {}
    for n, (sid, key) in enumerate(message_log.search_candidates(conn, needle), 1):
        if n == 512:
            # 高频词优先核对前 limit 个会话的尾部，全部命中才能提前结束。
            top = ids[:limit]
            results = _collect(conn, needle, top, limit, cancelled, live, {}, tail=4)
            if len(results) == len(top) or cancelled():
                return results
        if sid in wanted and sid not in scan:
            keys = hits.setdefault(sid, set())
            keys.add(key)
            if len(keys) >= 128:
                # 高密度会话改用尾部逆序验证，避免为每条历史命中常驻一份摘要。
                scan.add(sid)
                del hits[sid]
    for sid in live - scan:
        hits.setdefault(sid, set())
    candidates = [sid for sid in ids if sid in hits or sid in scan]
    return _collect(conn, needle, candidates, limit, cancelled, live, hits)


def search_database(
    path: str, query: str, *, session_ids: list[str], limit: int, is_cancelled: Callable[[], bool] | None = None
) -> list[dict] | None:
    """限定候选范围并按调用方的会话顺序截断。取消只中断自己的 SQLite 连接。"""
    needle = query.strip().casefold()
    if len(needle) < 3:
        return []
    ids = list(dict.fromkeys(sid for sid in session_ids if sid))
    cancelled = is_cancelled or (lambda: False)
    if not ids or limit <= 0 or cancelled():
        return []
    try:
        with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            if is_cancelled:
                conn.set_progress_handler(is_cancelled, 1000)
            conn.execute("BEGIN")
            return _search(conn, needle, ids, limit, cancelled)
    except Exception as exc:
        if cancelled():
            return []
        logger.debug(f"历史索引不可用，降级分页搜索: {exc}")
        return None
