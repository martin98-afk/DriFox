"""历史正文检索。独立只读快照允许 WAL 写入和搜索同时进行。"""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from itertools import islice
from pathlib import Path

from loguru import logger

from . import message_log
from .serde import deserialize


_SEARCH_BLOCK = 16 * 1024


def _find_folded(text: str, needle: str) -> int:
    """在折叠后的文本中定位首个命中，长日志按块处理并保留跨块匹配。"""
    block = _SEARCH_BLOCK
    offset = 0
    tail = ""
    for start in range(0, len(text), block):
        part = tail + text[start : start + block].casefold()
        pos = part.find(needle)
        if pos >= 0:
            return offset + pos
        # ß 等字符折叠后会扩展，偏移与重叠长度均以折叠后的字符数计算。
        tail = part[1 - len(needle) :] if len(needle) > 1 else ""
        offset += len(part) - len(tail)
    return -1


def make_hit(sid: str, index: int, message_id: str | None, msg: dict, needle: str) -> dict | None:
    text = message_log.searchable_text(msg.get("content"))
    # ASCII 的整段折叠已有快速路径。超长查询也整段查找，避免块间重叠过大。
    if len(text) <= _SEARCH_BLOCK or text.isascii() or len(needle) > _SEARCH_BLOCK // 4:
        offset = text.casefold().find(needle)
    else:
        offset = _find_folded(text, needle)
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


def _last_aligned(packed: bytearray, key: bytes, start: int, end: int) -> int:
    """摘要必须位于消息边界，跨两条消息拼成的相同字节不算命中。"""
    size = message_log.DIGEST_SIZE
    if len(key) != size:
        return -1
    pos = packed.rfind(key, start, end)
    while pos >= 0 and pos % size:
        pos = packed.rfind(key, start, pos + size - 1)
    return pos


def _mark_prefix(bits: bytearray, key: bytes) -> None:
    bits[(key[0] << 5) | (key[1] >> 3)] |= 1 << (key[1] & 7)


def _positions(packed: bytearray, keys: set[bytes] | bytearray | None):
    """按最新位置核对候选。相同摘要的正文不可变，较早的重复项无需再次验证。"""
    size = message_log.DIGEST_SIZE
    if isinstance(keys, bytearray):
        # 只排除绝不可能命中的位置。前缀碰撞、旧版对象及三元组误匹配仍由原文复核。
        for pos in range(len(packed) - size, -1, -size):
            second = packed[pos + 1]
            if keys[(packed[pos] << 5) | (second >> 3)] & (1 << (second & 7)):
                index = pos // size
                yield index, message_log.digest_at(packed, index)
        return
    if keys is not None and len(keys) <= 4:
        if not keys:
            return
        if len(keys) == 1:
            key = next(iter(keys))
            pos = _last_aligned(packed, key, 0, len(packed))
            if pos >= 0:
                yield pos // size, key
            return
        # 少数候选用字节查找跳过无关历史。先查尾部小窗口，最新消息命中时无需遍历整段。
        remaining = keys.copy()
        end = len(packed)
        width = 128 * size
        while end and remaining:
            start = max(0, end - width)
            matches = [(_last_aligned(packed, key, start, end), key) for key in remaining]
            for pos, key in sorted(matches, reverse=True):
                if pos < 0:
                    break
                yield pos // size, key
                remaining.remove(key)
            end = start
            width *= 8
        return
    # 同一正文可能出现在数千个位置。精确候选不足 128 个，按最新位置各复核一次。
    remaining = keys
    for index in range(len(packed) // size - 1, -1, -1):
        key = message_log.digest_at(packed, index)
        if remaining is None:
            yield index, key
        elif key in remaining:
            yield index, key
            # 首项命中即结束。只有正文复核失败并继续迭代，才复制候选集。
            if remaining is keys:
                remaining = remaining.copy()
            remaining.remove(key)
            if not remaining:
                break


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
    # 前缀筛选和索引回填期间的遍历可能重复指向同一正文。只记本会话已排除的
    # 完整摘要，不缓存正文，也不在不同查询或读事务之间共享结果。
    rejected: set[bytes] | None = None
    for index, key in islice(_positions(packed, keys), tail):
        if cancelled():
            return None
        if rejected is not None and key in rejected:
            continue
        row = conn.execute(
            "SELECT body FROM session_message_objects WHERE session_id=? AND digest=?", (sid, key)
        ).fetchone()
        if row and (hit := make_hit(sid, index, None, deserialize(row[0]), needle)):
            hit["message_id"] = message_log.stable_message_id(index, key)
            return hit
        if not isinstance(keys, set):
            if rejected is None:
                rejected = set()
            if len(rejected) < 256:
                rejected.add(key)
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
    hits: dict[str, set[bytes] | bytearray] = {}
    prefix_budget = 256  # 每份 8 KiB，单次搜索最多 2 MiB，超出后仍可反向扫描。
    for n, (sid, key) in enumerate(message_log.search_candidates(conn, needle), 1):
        if n == 512:
            # 高频词优先核对前 limit 个会话的尾部，全部命中才能提前结束。
            top = ids[:limit]
            results = _collect(conn, needle, top, limit, cancelled, live, {}, tail=4)
            if len(results) == len(top) or cancelled():
                return results
        if sid in wanted and sid not in scan:
            keys = hits.get(sid)
            if keys is None:
                hits[sid] = {key}
            elif isinstance(keys, bytearray):
                _mark_prefix(keys, key)
            else:
                keys.add(key)
                if len(keys) < 128:
                    continue
                if not prefix_budget:
                    scan.add(sid)
                    del hits[sid]
                    continue
                # 旧主题可能只在会话开头密集出现。改存摘要前 16 位，避免逐条读出后续正文。
                bits = bytearray(1 << 13)
                for candidate in keys:
                    _mark_prefix(bits, candidate)
                hits[sid] = bits
                prefix_budget -= 1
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
