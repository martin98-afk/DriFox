"""SQLite 会话日志。正文不可变，编辑和撤销只追加有序列表的替换区间。"""

import hashlib
from datetime import datetime
from sqlite3 import Connection

import orjson

from app.core.store.serde import deserialize, serialize

PREFIX = "df-log-v1:"
DIGEST_SIZE = 32
FTS_TABLE = "session_message_fts"


def initialize_message_log(db) -> None:
    # 只有明确删除整条会话（含项目清理）才物理删除。不能对 sessions 使用 REPLACE。
    with db.atomic_write() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS session_message_objects (
                session_id TEXT NOT NULL, digest BLOB NOT NULL, body BLOB NOT NULL, extra BLOB,
                PRIMARY KEY(session_id, digest)
            ) WITHOUT ROWID"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS session_message_events (
                session_id TEXT NOT NULL, revision INTEGER NOT NULL,
                position INTEGER NOT NULL, removed INTEGER NOT NULL, refs BLOB NOT NULL,
                PRIMARY KEY(session_id, revision)
            ) WITHOUT ROWID"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS session_stream_parts (
                id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, revision INTEGER NOT NULL,
                field TEXT NOT NULL, piece TEXT NOT NULL, stamp TEXT NOT NULL, model TEXT, config TEXT
            )"""
        )
        conn.execute(
            """CREATE INDEX IF NOT EXISTS idx_session_stream
               ON session_stream_parts(session_id, revision, id)"""
        )
        # 历史内容搜索索引：只收 user/assistant 正文（工具结果占文本量 90%+，全量索引
        # 会 +150MB；正文索引实测仅 +0.1MB）。无 FTS5 编译时静默退化为旧扫描。
        fts_ok = False
        try:
            conn.execute(
                f"""CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5(
                    session_id UNINDEXED, digest UNINDEXED, role UNINDEXED, content,
                    tokenize='trigram'
                )"""
            )
            fts_ok = True
        except Exception:
            pass
        # 每次重建触发器：旧版定义里还引用已删除的 session_msg_extras 表
        conn.execute("DROP TRIGGER IF EXISTS clear_session_message_log")
        fts_line = f"                DELETE FROM {FTS_TABLE} WHERE session_id=OLD.session_id;\n" if fts_ok else ""
        conn.execute(
            f"""CREATE TRIGGER clear_session_message_log AFTER DELETE ON sessions BEGIN
                DELETE FROM session_stream_parts WHERE session_id=OLD.session_id;
                DELETE FROM session_message_events WHERE session_id=OLD.session_id;
                DELETE FROM session_message_objects WHERE session_id=OLD.session_id;
{fts_line}            END"""
        )


def revision(value) -> int:
    if isinstance(value, bytes) and value.startswith(PREFIX.encode()):
        value = value.decode("ascii")
    if isinstance(value, str) and value.startswith(PREFIX):
        rev = int(value[len(PREFIX) :])
        if rev < 1:
            raise ValueError("无效的消息日志版本")
        return rev
    return 0


def digest(message: dict) -> bytes:
    return hashlib.sha256(orjson.dumps(message, option=orjson.OPT_SORT_KEYS)).digest()


def stable_message_id(index: int, message_digest: bytes) -> str:
    """Return a transcript-occurrence ID that remains distinct for duplicates."""
    return f"{index}:{message_digest.hex()}"


def searchable_text(value) -> str:
    """把消息 content（str / 多模态 list / dict）拍平成可搜索文本。"""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(searchable_text(part) for part in value)
    if isinstance(value, dict):
        if isinstance(value.get("text"), str):
            return value["text"]
        return "\n".join(searchable_text(part) for part in value.values())
    return ""


def _fts_text(msg: dict) -> str:
    """可索引的对话正文；排除 hook 注入（占 user 文本 99%，全是技能/记忆/团队邮件噪声）。"""
    if not isinstance(msg, dict) or msg.get("role") not in ("user", "assistant"):
        return ""
    if msg.get("_hook_event") or msg.get("_hook_injected"):
        return ""
    text = searchable_text(msg.get("content"))
    stripped = text.lstrip()
    if stripped.startswith(("<system-reminder>", "<team-mail-hook>")):
        return ""
    return text


def _fts_put(conn: Connection, sid: str, digest_hex: str, msg: dict) -> None:
    """为 user/assistant 正文写一条 FTS 行（FTS 表不可用时静默跳过）。"""
    text = _fts_text(msg)
    if not text:
        return
    try:
        conn.execute(
            f"INSERT INTO {FTS_TABLE}(session_id,digest,role,content) VALUES(?,?,?,?)",
            (sid, digest_hex, msg.get("role"), text),
        )
    except Exception:
        pass


def replay(conn: Connection, sid: str, head: int) -> list[bytes]:
    refs: list[bytes] = []
    count = 0
    for rev, pos, removed, data in conn.execute(
        """SELECT revision, position, removed, refs FROM session_message_events
           WHERE session_id=? AND revision<=? ORDER BY revision""",
        (sid, head),
    ):
        count += 1
        if rev != count or pos < 0 or removed < 0 or pos + removed > len(refs) or len(data) % DIGEST_SIZE:
            raise ValueError("消息事件序号或区间损坏")
        refs[pos : pos + removed] = [data[i : i + DIGEST_SIZE] for i in range(0, len(data), DIGEST_SIZE)]
    if count != head:
        raise ValueError("消息事件缺失")
    return refs


def prune_stream_parts(conn: Connection, sid: str, head: int) -> int:
    """清理已被新版本取代的流式片段，只保留当前版本的未完成回复。"""
    cursor = conn.execute(
        "DELETE FROM session_stream_parts WHERE session_id=? AND revision<?",
        (sid, head),
    )
    return max(0, cursor.rowcount)


def append_change(
    conn: Connection,
    sid: str,
    head: int,
    previous: list[bytes],
    current: list[bytes],
    messages: list,
    fields: tuple[str, ...],
) -> int:
    """按最长公共前后缀定位变化。中部删改、重复消息和撤销不重写后缀正文。"""
    start = 0
    limit = min(len(previous), len(current))
    while start < limit and previous[start] == current[start]:
        start += 1
    suffix = 0
    while suffix < limit - start and previous[-1 - suffix] == current[-1 - suffix]:
        suffix += 1
    end = len(current) - suffix
    removed = len(previous) - start - suffix
    seen = set(previous) if start < len(previous) else set()
    for i in range(start, end):
        key = current[i]
        if key in seen:
            continue
        seen.add(key)
        msg = messages[i]
        extra = {f: msg[f] for f in fields if msg.get(f)}
        body = {k: v for k, v in msg.items() if k not in extra} if extra else msg
        conn.execute(
            """INSERT INTO session_message_objects(session_id,digest,body,extra)
               VALUES(?,?,?,?) ON CONFLICT(session_id,digest) DO NOTHING""",
            (sid, key, serialize(body), serialize(extra) if extra else None),
        )
        _fts_put(conn, sid, key.hex(), msg)
    next_head = head + 1
    conn.execute(
        "INSERT INTO session_message_events(session_id,revision,position,removed,refs) VALUES(?,?,?,?,?)",
        (sid, next_head, start, removed, b"".join(current[start:end])),
    )
    # 旧版本片段已被本次提交的完整消息取代，同事务清理避免表随流式回复无限增长。
    prune_stream_parts(conn, sid, next_head)
    return next_head


def append_part(conn: Connection, sid: str, field: str, piece: str, model: str, config: str) -> None:
    """每个 UI 批次一行，和上一份已提交的历史绑定。下一版完整消息提交后自然失效。"""
    if field not in ("content", "reasoning_content") or not piece:
        raise ValueError("无效的流式片段")
    row = conn.execute("SELECT messages FROM sessions WHERE session_id=?", (sid,)).fetchone()
    if not row or not (head := revision(row[0])):
        raise ValueError("流式回复缺少已提交的会话")
    conn.execute(
        """INSERT INTO session_stream_parts(session_id,revision,field,piece,stamp,model,config)
           VALUES(?,?,?,?,?,?,?)""",
        (sid, head, field, piece, datetime.now().isoformat(" ", timespec="milliseconds"), model, config),
    )


def read_messages(conn: Connection, sid: str, head: int, recent: int, *, full: bool = False) -> list[dict]:
    refs = replay(conn, sid, head)
    # 只读取当前可见对象，重复的正文也要反序列化为独立可编辑的字典。
    messages = []
    for start in range(0, len(refs), 400):
        batch = refs[start : start + 400]
        placeholders = ",".join("?" * len(batch))
        rows = conn.execute(
            f"""SELECT digest,body,extra IS NOT NULL,{"extra" if full else "NULL"}
                FROM session_message_objects WHERE session_id=? AND digest IN ({placeholders})""",
            (sid, *batch),
        )
        objects = {key: (body, has_extra, extra) for key, body, has_extra, extra in rows}
        for key in batch:
            body, has_extra, extra = objects[key]
            msg = deserialize(body)
            i = len(messages)
            if has_extra:
                if i < len(refs) - recent:
                    msg["_x_idx"] = i
                    if not full:
                        # 即使删除/撤销改变位置，后续保存也能定位同一个不可变字段集。
                        msg["_x_ref"] = key.hex()
                if full or i >= len(refs) - recent:
                    if extra is None:
                        extra = conn.execute(
                            "SELECT extra FROM session_message_objects WHERE session_id=? AND digest=?", (sid, key)
                        ).fetchone()[0]
                    msg.update(deserialize(extra))
            messages.append(msg)

    chunks: dict[str, list[str]] = {}
    partial = {}
    for field, piece, stamp, model, config in conn.execute(
        """SELECT field,piece,stamp,model,config FROM session_stream_parts
           WHERE session_id=? AND revision=? ORDER BY id""",
        (sid, head),
    ):
        if not partial:
            partial = {"role": "assistant", "content": "", "_partial": True, "timestamp": stamp[:19]}
            if model:
                partial.update(model_name=model, config_id=config)
        chunks.setdefault(field, []).append(piece)
    if partial:
        partial.update({field: "".join(pieces) for field, pieces in chunks.items()})
        messages.append(partial)
    return messages


def read_message_window(
    conn: Connection,
    sid: str,
    head: int,
    before_index: int | None,
    limit: int,
    recent: int,
    *,
    full: bool = True,
) -> dict:
    """Read a bounded message window from the append-only reference index.

    The reference list is replayed to preserve stable positional semantics, while
    only bodies in the requested slice are fetched and deserialized.
    """
    if limit <= 0:
        raise ValueError("limit must be positive")
    refs = replay(conn, sid, head)
    end = len(refs) if before_index is None else min(len(refs), max(0, int(before_index)))
    start = max(0, end - limit)
    selected = refs[start:end]
    messages = []
    if selected:
        placeholders = ",".join("?" * len(selected))
        rows = conn.execute(
            f"""SELECT digest,body,extra IS NOT NULL,extra FROM session_message_objects
                WHERE session_id=? AND digest IN ({placeholders})""",
            (sid, *selected),
        )
        objects = {key: (body, has_extra, extra) for key, body, has_extra, extra in rows}
        for index, key in enumerate(selected, start):
            body, has_extra, extra = objects[key]
            message = deserialize(body)
            if has_extra:
                if index < len(refs) - recent:
                    message["_x_idx"] = index
                    message["_x_ref"] = key.hex()
                if full or index >= len(refs) - recent:
                    message.update(deserialize(extra))
            message["message_index"] = index
            # Digest alone identifies shared immutable content, not a transcript
            # occurrence. Prefix the absolute position so duplicate messages remain
            # independently addressable within this transcript revision.
            message["message_id"] = stable_message_id(index, key)
            messages.append(message)

    partial = None
    if end == len(refs):
        chunks: dict[str, list[str]] = {}
        for field, piece, stamp, model, config in conn.execute(
            """SELECT field,piece,stamp,model,config FROM session_stream_parts
               WHERE session_id=? AND revision=? ORDER BY id""",
            (sid, head),
        ):
            if partial is None:
                partial = {"role": "assistant", "content": "", "_partial": True, "timestamp": stamp[:19]}
                if model:
                    partial.update(model_name=model, config_id=config)
            chunks.setdefault(field, []).append(piece)
        if partial is not None:
            partial.update({field: "".join(pieces) for field, pieces in chunks.items()})
            partial["message_index"] = len(refs)
            messages.append(partial)
    return {
        "messages": messages,
        "start_index": start,
        "end_index": end,
        "has_more_before": start > 0,
        "next_before_index": start if start > 0 else None,
        "message_count": len(refs),
    }


def compact_session(conn: Connection, sid: str, head: int, keep: int = 4) -> int:
    """把会话日志压缩为最近 keep 个版本，并回收不再被引用的对象。

    - 事件重编号为 1..n（n <= keep，首条为完整快照），sessions.messages 同步到新 head；
    - 保留最近 keep 个版本引用过的全部对象（覆盖 UI 撤销恢复所需的 _x_ref）；
    - 流式片段只保留当前版本的未完成回复并重编号。

    返回删除的对象行数。调用方负责事务。
    """
    if keep < 1:
        raise ValueError("keep must be positive")
    if not head:
        return 0
    events = conn.execute(
        """SELECT revision, position, removed, refs FROM session_message_events
           WHERE session_id=? AND revision<=? ORDER BY revision""",
        (sid, head),
    ).fetchall()
    if not events:
        raise ValueError("消息事件缺失")
    refs: list[bytes] = []
    tail_states: list[list[bytes]] = []
    for index, (rev, pos, removed, data) in enumerate(events):
        if rev != index + 1 or pos < 0 or removed < 0 or pos + removed > len(refs) or len(data) % DIGEST_SIZE:
            raise ValueError("消息事件序号或区间损坏")
        refs[pos : pos + removed] = [data[i : i + DIGEST_SIZE] for i in range(0, len(data), DIGEST_SIZE)]
        tail_states.append(list(refs))
        if len(tail_states) > keep:
            tail_states.pop(0)
    if len(events) != head:
        raise ValueError("消息事件缺失")

    if len(events) > keep:
        new_head = len(tail_states)
        conn.execute("DELETE FROM session_message_events WHERE session_id=?", (sid,))
        conn.execute(
            "INSERT INTO session_message_events(session_id,revision,position,removed,refs) VALUES(?,1,0,0,?)",
            (sid, b"".join(tail_states[0])),
        )
        for offset, (_rev, pos, removed, data) in enumerate(events[len(events) - keep + 1 :], start=2):
            conn.execute(
                "INSERT INTO session_message_events(session_id,revision,position,removed,refs) VALUES(?,?,?,?,?)",
                (sid, offset, pos, removed, data),
            )
        conn.execute(
            "UPDATE sessions SET messages=? WHERE session_id=?",
            (f"{PREFIX}{new_head}".encode("ascii"), sid),
        )
        conn.execute(
            "UPDATE session_stream_parts SET revision=? WHERE session_id=? AND revision=?",
            (new_head, sid, head),
        )
        conn.execute(
            "DELETE FROM session_stream_parts WHERE session_id=? AND revision<>?",
            (sid, new_head),
        )

    keep_set: set[bytes] = set()
    for state in tail_states:
        keep_set.update(state)
    # 用临时表做集合差：避免把整会话对象 digest 读进 Python（大库实测 2.6s → 1.9s/会话）
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _compact_keep (digest BLOB PRIMARY KEY) WITHOUT ROWID")
    conn.execute("DELETE FROM temp._compact_keep")
    if keep_set:
        conn.executemany("INSERT INTO temp._compact_keep(digest) VALUES(?)", [(digest,) for digest in keep_set])
    cursor = conn.execute(
        "DELETE FROM session_message_objects WHERE session_id=? "
        "AND digest NOT IN (SELECT digest FROM temp._compact_keep)",
        (sid,),
    )
    deleted = max(0, cursor.rowcount)
    try:
        conn.execute(
            f"DELETE FROM {FTS_TABLE} WHERE session_id=? AND digest NOT IN "
            "(SELECT lower(hex(digest)) FROM temp._compact_keep)",
            (sid,),
        )
    except Exception:
        pass
    return deleted


def compact_all(conn: Connection, keep: int = 4) -> dict:
    """压缩库内全部 message_log 会话（调用方负责事务）。"""
    from loguru import logger

    processed = 0
    deleted = 0
    skipped = 0
    for row in conn.execute("SELECT session_id, messages FROM sessions").fetchall():
        sid = row[0]
        head = revision(row[1])
        if not head:
            continue
        try:
            deleted += compact_session(conn, sid, head, keep)
            processed += 1
        except Exception as e:  # noqa: BLE001 — 单会话损坏不阻断其余会话清理
            skipped += 1
            logger.warning(f"[message_log] 跳过压缩会话 {sid[:8]}: {e}")
    return {"sessions": processed, "deleted_objects": deleted, "skipped": skipped}


def backfill_fts(conn: Connection) -> int:
    """重建 FTS 索引（user/assistant 正文，含 legacy blob 会话）。返回索引行数。"""
    try:
        conn.execute(
            f"""CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5(
                session_id UNINDEXED, digest UNINDEXED, role UNINDEXED, content,
                tokenize='trigram'
            )"""
        )
        conn.execute(f"DELETE FROM {FTS_TABLE}")
    except Exception:
        return 0
    rows: list[tuple] = []
    for sid, raw in conn.execute("SELECT session_id, messages FROM sessions").fetchall():
        head = revision(raw)
        try:
            if head:
                refs = replay(conn, sid, head)
                for start in range(0, len(refs), 400):
                    batch = refs[start : start + 400]
                    placeholders = ",".join("?" * len(batch))
                    for digest_value, body in conn.execute(
                        f"SELECT digest, body FROM session_message_objects "
                        f"WHERE session_id=? AND digest IN ({placeholders})",
                        (sid, *batch),
                    ):
                        try:
                            msg = deserialize(body)
                        except Exception:
                            continue
                        if not isinstance(msg, dict):
                            continue
                        text = _fts_text(msg)
                        if text:
                            rows.append((sid, digest_value.hex(), msg.get("role"), text))
            elif isinstance(raw, (bytes, str)):
                msgs = deserialize(raw) or []
                for msg in msgs:
                    if not isinstance(msg, dict):
                        continue
                    text = _fts_text(msg)
                    if text:
                        rows.append((sid, digest(msg).hex(), msg.get("role"), text))
        except Exception:
            continue
    if rows:
        conn.executemany(
            f"INSERT INTO {FTS_TABLE}(session_id,digest,role,content) VALUES(?,?,?,?)",
            rows,
        )
    return len(rows)


def fts_match(conn: Connection, query: str, limit: int = 20000) -> dict[str, set[str]] | None:
    """FTS 短语匹配，返回 {session_id: {digest_hex}}；FTS 表不可用返回 None。"""
    match = '"' + query.replace('"', '""') + '"'
    try:
        rows = conn.execute(
            f"SELECT session_id, digest FROM {FTS_TABLE} WHERE content MATCH ? LIMIT ?",
            (match, limit),
        ).fetchall()
    except Exception:
        return None
    out: dict[str, set[str]] = {}
    for sid, digest_hex in rows:
        out.setdefault(sid, set()).add(digest_hex)
    return out
