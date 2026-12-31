"""SQLite 会话日志。正文不可变，编辑和撤销只追加有序列表的替换区间。"""

import hashlib
from datetime import datetime
from itertools import batched
from sqlite3 import Connection, DataError, OperationalError, sqlite_version_info
from struct import Struct
from threading import Event

from loguru import logger

import orjson

from .serde import deserialize, serialize

PREFIX = "df-log-v1:"
DIGEST_SIZE = 32
_DIGEST = Struct(f"{DIGEST_SIZE}s")
FTS_TABLE = "session_search_grams"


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
        conn.execute("DROP TRIGGER IF EXISTS clear_session_message_log")
        # 当前连接的会话元数据变更计数。流式片段、统计和输入历史不影响列表。
        epoch = 0

        def mark_changed():
            nonlocal epoch
            epoch += 1

        conn.create_function("mark_history_changed", 0, mark_changed)
        conn.create_function("history_epoch", 0, lambda: epoch)
        for operation in ("INSERT", "UPDATE", "DELETE"):
            conn.execute(
                f"""CREATE TEMP TRIGGER IF NOT EXISTS history_{operation} AFTER {operation} ON main.sessions
                    BEGIN SELECT mark_history_changed(); END"""
            )
        fts_line = ""
        if _initialize_search(conn):
            fts_line = """
                DELETE FROM session_search_keys WHERE session_id=OLD.session_id;
                DELETE FROM session_search_pending WHERE session_id=OLD.session_id;
            """
        conn.execute(
            f"""CREATE TRIGGER clear_session_message_log AFTER DELETE ON sessions BEGIN
                DELETE FROM session_stream_parts WHERE session_id=OLD.session_id;
                DELETE FROM session_message_events WHERE session_id=OLD.session_id;
                DELETE FROM session_message_objects WHERE session_id=OLD.session_id;
{fts_line}            END"""
        )


def session_change_token(conn: Connection) -> tuple:
    """本连接跟踪会话行写入，跨连接提交由 SQLite 检测。"""
    row = conn.execute("SELECT data_version,history_epoch() FROM pragma_data_version").fetchone()
    return (id(conn), *row)


def revision(value) -> int:
    if isinstance(value, bytes) and value.startswith(PREFIX.encode()):
        value = value.decode("ascii")
    if isinstance(value, str) and value.startswith(PREFIX):
        rev = int(value[len(PREFIX) :])
        if rev < 1:
            raise ValueError("无效的消息日志版本")
        return rev
    return 0


def canonical_bytes(message: dict) -> bytes:
    """与持久化摘要共用同一份规范化 JSON，区分布尔、整数和浮点数。"""
    return orjson.dumps(message, option=orjson.OPT_SORT_KEYS)


def digest(message: dict) -> bytes:
    return hashlib.sha256(canonical_bytes(message)).digest()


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


def _initialize_search(conn: Connection) -> bool:
    """索引仅保存三元组和对象编号，正文仍由消息对象表提供。老库分批回填。"""
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (FTS_TABLE,)).fetchone()
    keys_exist = conn.execute("SELECT 1 FROM sqlite_master WHERE name='session_search_keys'").fetchone()
    options = ", content='', contentless_delete=1" if sqlite_version_info >= (3, 43) else ""
    try:
        conn.execute(
            f"""CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5(
                content, tokenize='trigram case_sensitive 1', detail=none{options}
            )"""
        )
        conn.execute(f"SELECT rowid FROM {FTS_TABLE} LIMIT 0")
    except OperationalError as exc:
        logger.warning(f"SQLite 不支持当前全文索引，使用分页搜索: {exc}")
        if exists:
            # 不可用的派生索引可以在下次初始化时从正文重建。
            conn.execute("DROP TRIGGER IF EXISTS remove_search_key")
            conn.execute("DROP TABLE IF EXISTS session_search_keys")
        return False
    conn.execute(
        """CREATE TABLE IF NOT EXISTS session_search_keys (
            id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, digest BLOB NOT NULL,
            UNIQUE(session_id, digest)
        )"""
    )
    conn.execute("CREATE TABLE IF NOT EXISTS session_search_pending(session_id TEXT PRIMARY KEY) WITHOUT ROWID")
    conn.execute(
        f"""CREATE TRIGGER IF NOT EXISTS remove_search_key AFTER DELETE ON session_search_keys
            BEGIN DELETE FROM {FTS_TABLE} WHERE rowid=OLD.id; END"""
    )
    if not exists or not keys_exist:
        if exists:
            conn.execute(f"DELETE FROM {FTS_TABLE}")
        conn.execute("DELETE FROM session_search_keys")
        conn.execute("INSERT OR IGNORE INTO session_search_pending SELECT session_id FROM sessions")
        # 旧索引只覆盖部分正文，且重复存储原文。迁移事务只替换派生数据。
        conn.execute("DROP TABLE IF EXISTS session_message_fts")
    return True


def _fts_put(conn: Connection, sid: str, key: bytes, msg: dict) -> int:
    text = searchable_text(msg.get("content")).casefold()
    if len(text) < 3:
        return 0
    inserted = conn.execute("INSERT OR IGNORE INTO session_search_keys(session_id,digest) VALUES(?,?)", (sid, key))
    if inserted.rowcount:
        conn.execute(
            f"INSERT INTO {FTS_TABLE}(rowid,content) VALUES(?,?)",
            (inserted.lastrowid, text.replace(chr(0), " ")),
        )
    return inserted.rowcount


def packed_refs(conn: Connection, sid: str, head: int) -> bytearray:
    """在连续内存中重放引用，分页时只把请求的区间拆成独立摘要。"""
    return _replay_packed(conn, sid, head)[0]


def _replay_packed(conn: Connection, sid: str, head: int) -> tuple[bytearray, bool]:
    """同时记录是否发生过删除或替换，避免再查一次旧版本对象。"""
    refs = bytearray()
    has_removals = False
    count = 0
    for rev, pos, removed, data in conn.execute(
        """SELECT revision, position, removed, refs FROM session_message_events
           WHERE session_id=? AND revision<=? ORDER BY revision""",
        (sid, head),
    ):
        count += 1
        start = pos * DIGEST_SIZE
        end = start + removed * DIGEST_SIZE
        if rev != count or pos < 0 or removed < 0 or end > len(refs) or len(data) % DIGEST_SIZE:
            raise ValueError("消息事件序号或区间损坏")
        # 初始快照与续写都在尾部。extend 可直接从 SQLite 返回的 bytes 复制，
        # 切片赋值会先创建与整批数据等大的临时 bytearray。
        if start == len(refs):
            refs.extend(data)
        else:
            refs[start:end] = data
            if removed:
                has_removals = True
    if count != head:
        raise ValueError("消息事件缺失")
    return refs, has_removals


def digest_at(refs: bytearray, index: int) -> bytes:
    """按消息位置读取一个摘要，避免拆分整段历史。"""
    return _DIGEST.unpack_from(refs, index * DIGEST_SIZE)[0]


def replay(conn: Connection, sid: str, head: int) -> list[bytes]:
    return [key for (key,) in _DIGEST.iter_unpack(packed_refs(conn, sid, head))]


def prune_stream_parts(conn: Connection, sid: str, head: int) -> int:
    """清理已被新版本取代的流式片段，只保留当前版本的未完成回复。"""
    cursor = conn.execute(
        "DELETE FROM session_stream_parts WHERE session_id=? AND revision<?",
        (sid, head),
    )
    return max(0, cursor.rowcount)


def pack_object(msg: dict, fields: tuple[str, ...]) -> tuple[bytes, bytes | None]:
    extra = {f: msg[f] for f in fields if msg.get(f)}
    body = {k: v for k, v in msg.items() if k not in extra} if extra else msg
    return serialize(body), serialize(extra) if extra else None


def append_change(
    conn: Connection,
    sid: str,
    head: int,
    previous: list[bytes],
    current: list[bytes],
    messages: list,
    fields: tuple[str, ...],
    *,
    defer_index: bool = False,
    packed: dict[bytes, tuple[bytes, bytes | None]] | None = None,
) -> int:
    """按最长公共前后缀定位变化。中部删改、重复消息和撤销不重写后缀正文。"""
    # 纯追加和末尾撤销都在 C 层核对公共前缀。
    shorter, longer = (previous, current) if len(previous) <= len(current) else (current, previous)
    limit = len(shorter)
    if longer[:limit] == shorter:
        start = limit
    elif shorter[-1] != longer[limit - 1] and shorter[:-1] == longer[: limit - 1]:
        # 最后一条回复被补齐，或补齐后又有追加。
        start = limit - 1
    else:
        start = 0
        while start < limit and previous[start] == current[start]:
            start += 1
    suffix = 0
    while suffix < limit - start and previous[-1 - suffix] == current[-1 - suffix]:
        suffix += 1
    end = len(current) - suffix
    removed = len(previous) - start - suffix
    # 仅删除时无需去重。修改一条消息时直接遍历旧索引，避免为整段历史建集合。
    if start == len(previous) or start == end:
        seen = set()
    elif end == start + 1:
        key = current[start]
        seen = {key} if key in previous else set()
    else:
        seen = set(previous)
    indexed = end > start and conn.execute("SELECT 1 FROM sqlite_master WHERE name='session_search_keys'").fetchone()
    if indexed and defer_index:
        # 正文与待办同一事务提交。回填完成前，搜索通过 session_search_pending 直接核对原文。
        conn.execute("INSERT OR IGNORE INTO session_search_pending(session_id) VALUES(?)", (sid,))
        indexed = False
    insert = """INSERT INTO session_message_objects(session_id,digest,body,extra)
                VALUES(?,?,?,?) ON CONFLICT(session_id,digest) DO NOTHING"""
    if packed is not None and not indexed and not previous:
        # 分支首写已对整份消息做过校验与去重，逐条建立索引时仍需检查 rowcount。
        conn.executemany(insert, ((sid, key, body, extra) for key, (body, extra) in packed.items()))
    else:
        for i in range(start, end):
            key = current[i]
            if key in seen:
                continue
            seen.add(key)
            msg = messages[i]
            body, extra = packed[key] if packed is not None else pack_object(msg, fields)
            inserted = conn.execute(insert, (sid, key, body, extra))
            if indexed and inserted.rowcount:
                _fts_put(conn, sid, key, msg)
    next_head = head + 1
    conn.execute(
        "INSERT INTO session_message_events(session_id,revision,position,removed,refs) VALUES(?,?,?,?,?)",
        (sid, next_head, start, removed, b"".join(current[start:end])),
    )
    # 编辑、替换、移动待消费插话不结束当前回复。只比较变化区间内正式消息的有序引用。
    pending_only = not removed and all(messages[i].get("_interject_pending") is True for i in range(start, end))
    if removed and conn.execute(
        "SELECT 1 FROM session_stream_parts WHERE session_id=? AND revision=? LIMIT 1", (sid, head)
    ).fetchone():
        kept = [current[i] for i in range(start, end) if messages[i].get("_interject_pending") is not True]
        pos = 0
        for key in previous[start : start + removed]:
            if pos < len(kept) and key == kept[pos]:
                pos += 1
                continue
            row = conn.execute(
                "SELECT body FROM session_message_objects WHERE session_id=? AND digest=?", (sid, key)
            ).fetchone()
            if not row or deserialize(row[0]).get("_interject_pending") is not True:
                break
        else:
            pending_only = pos == len(kept)
    if pending_only:
        conn.execute(
            "UPDATE session_stream_parts SET revision=? WHERE session_id=? AND revision=?", (next_head, sid, head)
        )
    # 完整回复提交时同事务清理旧片段。
    prune_stream_parts(conn, sid, next_head)
    return next_head


def _replace_tail(conn, sid, head, expected):
    """逆序核对两种增量的完整后缀。版本已前进或原文不符时不删除任何片段。"""
    pending = {"content": expected.get("text", ""), "reasoning_content": expected.get("reasoning", "")}
    ends = {k: len(v) for k, v in pending.items()}
    rows = conn.execute(
        "SELECT id,field,piece FROM session_stream_parts WHERE session_id=? AND revision=? ORDER BY id DESC",
        (sid, head),
    )
    for row_id, kind, value in rows:
        end = ends[kind]
        if not pending[kind].endswith(value, 0, end):
            return
        ends[kind] -= len(value)
        if not any(ends.values()):
            rows.close()
            conn.execute(
                "DELETE FROM session_stream_parts WHERE session_id=? AND revision=? AND id>=?", (sid, head, row_id)
            )
            return


def append_part(conn: Connection, sid: str, field: str, piece: str, model: str, config: str, replace_tail=None) -> None:
    """每个 UI 批次一行，和上一份已提交的历史绑定。下一版完整消息提交后自然失效。"""
    if field not in ("content", "reasoning_content") or not piece:
        raise ValueError("无效的流式片段")
    row = conn.execute("SELECT messages FROM sessions WHERE session_id=?", (sid,)).fetchone()
    if not row or not (head := revision(row[0])):
        raise ValueError("流式回复缺少已提交的会话")
    if replace_tail:
        _replace_tail(conn, sid, head, replace_tail)
    conn.execute(
        """INSERT INTO session_stream_parts(session_id,revision,field,piece,stamp,model,config)
           VALUES(?,?,?,?,?,?,?)""",
        (sid, head, field, piece, datetime.now().isoformat(" ", timespec="milliseconds"), model, config),
    )


def _object_rows(conn: Connection, sid: str, batch: list[bytes], *, dense: bool, full: bool = False):
    """轻量历史按主键范围读。单批最多 400 个摘要，重复对象只返回一行。"""
    placeholders = ",".join("?" * len(batch))
    if dense and not full and len(batch) >= 32:
        # WITHOUT ROWID 表的扩展字段可能很大，逐键查找会反复读取相同的溢出页。
        # IN 放在 CASE 中让 SQLite 顺序扫描，跳过旧版本的正文。旧对象很多时限制扫描量。
        limit = 4 * len(batch)
        rows = conn.execute(
            f"""SELECT digest, CASE WHEN digest IN ({placeholders}) THEN body END, extra IS NOT NULL
                FROM session_message_objects
                WHERE session_id=? AND digest BETWEEN ? AND ? ORDER BY digest LIMIT ?""",
            (*batch, sid, min(batch), max(batch), limit),
        )
        count = 0
        last = b""
        for last, body, has_extra in rows:
            count += 1
            if body is not None:
                yield last, body, has_extra, None
        if count < limit:
            return
        batch = [digest for digest in batch if digest > last]
        if not batch:
            return
        placeholders = ",".join("?" * len(batch))
    yield from conn.execute(
        f"""SELECT digest,body,extra IS NOT NULL,{"extra" if full else "NULL"}
            FROM session_message_objects WHERE session_id=? AND digest IN ({placeholders})""",
        (sid, *batch),
    )


def light_keys_present(conn: Connection, sid: str, keys: dict[bytes, list[int]]) -> bool:
    """按主键顺序核对密集引用，只读摘要和扩展存在性。旧版本太多时交回分批查找。"""
    rows = conn.execute(
        "SELECT digest,extra IS NOT NULL FROM session_message_objects WHERE session_id=? LIMIT ?",
        (sid, 2 * len(keys)),
    )
    # 主键保证摘要在本会话内唯一。
    return sum(1 for key, present in rows if present and key in keys) == len(keys)


def light_bodies(conn: Connection, sid: str, keys: list[bytes], message_count: int):
    """保存时仍在事务内确认扩展字段存在。稀疏引用直接按摘要查找。"""
    dense = message_count <= 4 * len(keys)
    if dense and len(keys) > 400:
        keys.sort()
    for start in range(0, len(keys), 400):
        for key, body, has_extra, _ in _object_rows(conn, sid, keys[start : start + 400], dense=dense):
            if has_extra:
                yield key, body


def read_usage_messages(conn: Connection, sid: str, head: int) -> list[dict]:
    """按出现顺序返回只读用量记录，不保留正文、扩展字段和未提交用量的流式片段。"""
    refs = replay(conn, sid, head)
    # 同一对象可能出现多次。只解码一次，按版本引用还原次数，不能对用量去重。
    keys = sorted(set(refs))
    usage: dict[bytes, dict | None] = {}
    fields = ("role", "timestamp", "ts_ms", "model_name", "token_usage")
    for start in range(0, len(keys), 400):
        for key, body, _, _ in _object_rows(conn, sid, keys[start : start + 400], dense=True):
            msg = deserialize(body)
            if isinstance(msg, dict) and msg.get("role") == "assistant" and isinstance(msg.get("token_usage"), dict):
                usage[key] = {field: msg[field] for field in fields if field in msg}
            else:
                usage[key] = None
    # 缺失对象应使核对失败，保留原统计和待办，不能悄悄少算。
    return [record for key in refs if (record := usage[key]) is not None]


def _decode_body(body: bytes, texts: dict[str, str]) -> dict:
    """每个位置独立解码。仅在本次查询内共享完全相同的长正文，不保留跨会话缓存。"""
    message = deserialize(body)
    text = message.get("content")
    if type(text) is str and len(text) >= 512:
        if len(texts) >= 4096:
            texts.clear()
        message["content"] = texts.setdefault(text, text)
    return message


def _read_dense_snapshot(
    conn: Connection, sid: str, packed: bytearray, recent: int, full: bool = True
) -> list[dict] | None:
    """当前历史覆盖所有对象时，顺序读取不可变正文并按原位置回填。"""
    count = len(packed) // DIGEST_SIZE
    # 从紧凑索引直接建位置表。每次 pop 后即可释放该摘要，不再同时保留整份摘要列表。
    positions = {key: i for i, (key,) in enumerate(_DIGEST.iter_unpack(packed))}
    # 字典已记录每个摘要最后一次出现的位置。只为重复项保存其余位置，不共享解码结果。
    repeats: dict[int, list[int]] = {}
    if len(positions) != count:
        for i, (key,) in enumerate(_DIGEST.iter_unpack(packed)):
            last = positions[key]
            if i != last:
                repeats.setdefault(last, []).append(i)
    # 在同一个 SQLite 快照里检查是否还有历史版本的对象。多出一条就改用按键读取，
    # 避免为已删除的大附件、旧思考或已撤销的工具结果加载正文。
    cutoff = count - recent
    full = full or cutoff <= 0
    column = "extra" if full else "extra IS NOT NULL"
    rows = conn.execute(
        f"""SELECT digest,body,{column} FROM session_message_objects WHERE session_id=?
           AND NOT EXISTS (SELECT 1 FROM session_message_objects WHERE session_id=? LIMIT 1 OFFSET ?)""",
        (sid, sid, len(positions)),
    )
    messages: list[dict] = [{}] * count
    texts: dict[str, str] = {}
    for key, body, extra in rows:
        last = positions.pop(key, None)
        if last is None:
            return None
        indices = repeats.pop(last, None) if repeats else None
        if indices is not None:
            indices.append(last)
        for index in indices or (last,):
            msg = _decode_body(body, texts)
            if full:
                if extra is not None:
                    if index < cutoff:
                        msg["_x_idx"] = index
                    msg.update(deserialize(extra))
            elif extra:
                # 旧记录仅保留不可变引用，最近几条才读扩展正文。
                if index < cutoff:
                    msg["_x_idx"] = index
                    msg["_x_ref"] = key.hex()
                else:
                    data = conn.execute(
                        "SELECT extra FROM session_message_objects WHERE session_id=? AND digest=?", (sid, key)
                    ).fetchone()[0]
                    msg.update(deserialize(data))
            messages[index] = msg
    return messages if not positions else None


def _read_contiguous(
    conn: Connection,
    sid: str,
    packed: bytearray,
    start: int,
    end: int,
    recent: int,
    *,
    full: bool,
    with_ids: bool,
) -> list[dict]:
    """按位置连续读取整份正文或一页消息，每批至多保留 400 个摘要及其位置。"""
    messages: list[dict] = [{}] * (end - start)
    texts: dict[str, str] = {}
    refs = memoryview(packed)
    first_recent = len(packed) // DIGEST_SIZE - recent
    offset = start
    while offset < end:
        # 轻量分页在新旧边界处分批。旧记录只读扩展字段是否存在，不读大块内容。
        with_extra = full or offset >= first_recent
        stop = min(offset + 400, end)
        if not with_extra:
            stop = min(stop, first_recent)
        window = refs[offset * DIGEST_SIZE : stop * DIGEST_SIZE]
        positions: dict[bytes, list[int]] = {}
        for index, (key,) in enumerate(_DIGEST.iter_unpack(window), offset):
            positions.setdefault(key, []).append(index)

        # 逐行解码，避免同时持有整页的压缩字节和已展开正文。重复位置仍须独立解码。
        rows = _object_rows(conn, sid, list(positions), dense=not with_ids, full=with_extra)
        for key, body, has_extra, extra in rows:
            for index in positions.pop(key):
                message = _decode_body(body, texts)
                if has_extra:
                    if index < first_recent:
                        message["_x_idx"] = index
                        if with_ids or not full:
                            message["_x_ref"] = key.hex()
                    if with_extra:
                        message.update(deserialize(extra))
                if with_ids:
                    message["message_index"] = index
                    message["message_id"] = stable_message_id(index, key)
                messages[index - start] = message
        if positions:
            raise KeyError(next(iter(positions)))  # 缺失对象不能当作空消息返回。
        offset = stop
    return messages


def _read_objects(conn: Connection, sid: str, head: int, recent: int, full: bool) -> list[dict]:
    packed, has_removals = _replay_packed(conn, sid, head)
    count = len(packed) // DIGEST_SIZE
    # 删改后通常仍有旧对象，直接按键取。超长记录继续分批，限制额外位置表的峰值内存。
    if not has_removals and 400 < count <= 16384:
        snapshot = _read_dense_snapshot(conn, sid, packed, recent, full)
        if snapshot is not None:
            return snapshot
    if full or count <= 400:
        return _read_contiguous(conn, sid, packed, 0, count, recent, full=full, with_ids=False)

    # 超过一批的轻量整表按摘要划分不重叠的查询区间，仍按原位置独立解码。
    refs = [key for (key,) in _DIGEST.iter_unpack(packed)]
    del packed
    positions = sorted(range(count), key=refs.__getitem__)
    messages: list[dict] = [{}] * count
    texts: dict[str, str] = {}
    cutoff = count - recent
    while positions:
        # 位置表只持有摘要与下标。正文可能是大块压缩数据，随 SQLite 游标逐条释放。
        batch: dict[bytes, list[int]] = {}
        for i in positions[-400:]:
            batch.setdefault(refs[i], []).append(i)
            refs[i] = b""
        del positions[-400:]
        for key, body, has_extra, extra in _object_rows(conn, sid, list(batch), dense=True):
            for i in batch.pop(key):
                msg = _decode_body(body, texts)
                if has_extra:
                    if i < cutoff:
                        msg["_x_idx"] = i
                        # 即使删除/撤销改变位置，后续保存也能定位同一个不可变字段集。
                        msg["_x_ref"] = key.hex()
                    else:
                        if extra is None:
                            extra = conn.execute(
                                "SELECT extra FROM session_message_objects WHERE session_id=? AND digest=?", (sid, key)
                            ).fetchone()[0]
                        msg.update(deserialize(extra))
                messages[i] = msg
        if batch:
            raise KeyError(next(iter(batch)))
    return messages


def _read_partial(conn: Connection, sid: str, head: int) -> dict | None:
    """按写入顺序拼接未结束的回复。首行决定时间、模型和配置。"""
    # 有序子查询走 idx_session_stream。SQLite 单个 min(id) 同行返回首条记录的元数据。
    # 两个通道独立合并，避免为每个片段创建五个 Python 字符串并长期持有正文列表。
    try:
        row = conn.execute(
            """SELECT min(id), stamp, model, config,
                      group_concat(CASE WHEN field='content' THEN piece END, ''),
                      group_concat(CASE WHEN field='reasoning_content' THEN piece END, ''),
                      count(CASE WHEN field NOT IN ('content','reasoning_content') THEN 1 END)
               FROM (SELECT id,field,piece,stamp,model,config FROM session_stream_parts
                     WHERE session_id=? AND revision=? ORDER BY id)""",
            (sid, head),
        ).fetchone()
    except DataError:
        # 自定义 SQLite 长度上限可能小于拼接后的正文，仍按逐行路径完整恢复。
        row = None
    if row is not None and row[0] is None:
        return None
    if row is not None and not row[6]:
        _, stamp, model, config, content, reasoning, _ = row
        fields = {"content": content or ""}
        if reasoning is not None:
            fields["reasoning_content"] = reasoning
    else:
        # 兼容含额外字段的历史记录。
        parts = conn.execute(
            """SELECT field,piece,stamp,model,config FROM session_stream_parts
               WHERE session_id=? AND revision=? ORDER BY id""",
            (sid, head),
        )
        first = parts.fetchone()
        if first is None:
            return None
        field, piece, stamp, model, config = first
        chunks = {field: [piece]}
        for field, piece, _, _, _ in parts:
            chunks.setdefault(field, []).append(piece)
        fields = {field: "".join(pieces) for field, pieces in chunks.items()}
    partial = {"role": "assistant", "content": "", "_partial": True, "timestamp": stamp[:19]}
    if model:
        partial.update(model_name=model, config_id=config)
    partial.update(fields)
    return partial


def read_messages(conn: Connection, sid: str, head: int, recent: int, *, full: bool = False) -> list[dict]:
    messages = _read_objects(conn, sid, head, recent, full)
    if (partial := _read_partial(conn, sid, head)) is not None:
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
    packed: bytearray | None = None,
) -> dict:
    """Read a bounded message window from the append-only reference index.

    The reference list is replayed to preserve stable positional semantics, while
    only bodies in the requested slice are fetched and deserialized.
    """
    if limit <= 0:
        raise ValueError("limit must be positive")
    if packed is None:
        packed = packed_refs(conn, sid, head)
    count = len(packed) // DIGEST_SIZE
    end = count if before_index is None else min(count, max(0, int(before_index)))
    start = max(0, end - limit)
    messages = _read_contiguous(conn, sid, packed, start, end, recent, full=full, with_ids=True)

    if end == count and (partial := _read_partial(conn, sid, head)) is not None:
        partial["message_index"] = count
        messages.append(partial)
    return {
        "messages": messages,
        "start_index": start,
        "end_index": end,
        "has_more_before": start > 0,
        "next_before_index": start if start > 0 else None,
        "message_count": count,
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
    )
    # 逐行验证，只保留新基线及后续增量，避免大段删改的旧版本一直占用内存。
    refs = bytearray()
    baseline = max(1, head - keep + 1)
    tail = []
    has_removals = False
    count = index = 0
    for index, (rev, pos, removed, data) in enumerate(events, 1):
        if rev != index or pos < 0 or removed < 0 or pos + removed > count or len(data) % DIGEST_SIZE:
            raise ValueError("消息事件序号或区间损坏")
        count += len(data) // DIGEST_SIZE - removed
        if removed:
            has_removals = True
        if index > baseline:
            tail.append((pos, removed, data))
        elif pos * DIGEST_SIZE == len(refs):
            refs.extend(data)
        else:
            refs[pos * DIGEST_SIZE : (pos + removed) * DIGEST_SIZE] = data
    if index != head:
        raise ValueError("消息事件缺失")

    if head > keep:
        new_head = keep
        conn.execute("DELETE FROM session_message_events WHERE session_id=?", (sid,))
        conn.execute(
            "INSERT INTO session_message_events(session_id,revision,position,removed,refs) VALUES(?,1,0,0,?)",
            (sid, refs),
        )
        for offset, (pos, removed, data) in enumerate(tail, start=2):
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

    if not has_removals:
        return 0
    # 保留基线和其后每个事件引入的对象；该并集恰好等于所有保留版本的引用并集。
    # 用临时表做集合差：避免把整会话对象 digest 读进 Python（大库实测 2.6s → 1.9s/会话）
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _compact_keep (digest BLOB PRIMARY KEY) WITHOUT ROWID")
    conn.execute("DELETE FROM temp._compact_keep")
    # 分批解包，临时表主键负责跨批次去重，不再同时持有全量集合和所有 SQL 参数。
    for block in (refs, *(row[2] for row in tail)):
        for batch in batched((key for (key,) in _DIGEST.iter_unpack(block)), 400):
            keys = tuple(dict.fromkeys(batch))
            placeholders = ",".join(["(?)"] * len(keys))
            conn.execute(f"INSERT OR IGNORE INTO temp._compact_keep(digest) VALUES {placeholders}", keys)
    cursor = conn.execute(
        "DELETE FROM session_message_objects WHERE session_id=? "
        "AND digest NOT IN (SELECT digest FROM temp._compact_keep)",
        (sid,),
    )
    deleted = max(0, cursor.rowcount)
    if deleted and conn.execute("SELECT 1 FROM sqlite_master WHERE name='session_search_keys'").fetchone():
        conn.execute(
            "DELETE FROM session_search_keys WHERE session_id=? "
            "AND digest NOT IN (SELECT digest FROM temp._compact_keep)",
            (sid,),
        )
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


def _index_session(conn: Connection, sid: str, raw) -> int:
    """回填所有仍可撤销的对象，逐条解码，避免全库正文驻留内存。"""
    count = 0
    if revision(raw):
        for key, body in conn.execute("SELECT digest,body FROM session_message_objects WHERE session_id=?", (sid,)):
            count += _fts_put(conn, sid, key, deserialize(body))
    elif raw:
        for msg in deserialize(raw) or []:
            if isinstance(msg, dict):
                count += _fts_put(conn, sid, digest(msg), msg)
    conn.execute("DELETE FROM session_search_pending WHERE session_id=?", (sid,))
    return count


def backfill_fts(conn: Connection) -> int:
    """显式重建，调用方负责提交或回滚。"""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (FTS_TABLE,)).fetchone():
        return 0
    conn.execute("DELETE FROM session_search_keys")
    return sum(_index_session(conn, sid, raw) for sid, raw in conn.execute("SELECT session_id,messages FROM sessions"))


def _backfill_legacy(conn: Connection, sid: str, raw, stop: Event) -> None:
    """旧库每个 BLOB 包含整段对话。先解码，再分批写入，直至最后一批才解除搜索回退。"""
    messages = deserialize(raw) or []
    start = 0
    while not stop.is_set():
        batch = []
        size = 0
        while start < len(messages) and len(batch) < 128 and size < 512 * 1024:
            msg = messages[start]
            start += 1
            if isinstance(msg, dict):
                batch.append((digest(msg), msg))
                size += len(searchable_text(msg.get("content")).encode("utf-8"))
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute(
                """SELECT 1 FROM sessions JOIN session_search_pending USING(session_id)
                   WHERE session_id=? AND messages IS ?""",
                (sid, raw),
            ).fetchone():
                # 并发保存会在同一事务中为新日志建立索引。旧快照作废，保留待办。
                return
            for key, msg in batch:
                _fts_put(conn, sid, key, msg)
            if start == len(messages):
                conn.execute("DELETE FROM session_search_pending WHERE session_id=?", (sid,))
                return


def backfill_session(conn: Connection, sid: str, stop: Event) -> None:
    """对象按主键有序续读。后续追加的对象仍在保存事务内建索引。"""
    from time import perf_counter

    row = conn.execute("SELECT messages FROM sessions WHERE session_id=?", (sid,)).fetchone()
    if row and not revision(row[0]):
        _backfill_legacy(conn, sid, row[0], stop)
        return
    after = b""
    while not stop.is_set():
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT messages FROM sessions JOIN session_search_pending USING(session_id) WHERE session_id=?",
                (sid,),
            ).fetchone()
            if not row:
                return
            if not revision(row[0]):
                return
            deadline = perf_counter() + 0.004
            for key, body in conn.execute(
                """SELECT digest,body FROM session_message_objects
                   WHERE session_id=? AND digest>? ORDER BY digest LIMIT 128""",
                (sid, after),
            ):
                _fts_put(conn, sid, key, deserialize(body))
                after = key
                if stop.is_set() or perf_counter() >= deadline:
                    break
            else:
                if not conn.execute(
                    "SELECT 1 FROM session_message_objects WHERE session_id=? AND digest>? LIMIT 1", (sid, after)
                ).fetchone():
                    conn.execute("DELETE FROM session_search_pending WHERE session_id=?", (sid,))
                    return
        # 事务之间给前台保存和流式片段写入留出时间，避免连续抢占写锁。
        stop.wait(0.002)


def drain_pending_search(conn: Connection, stop: Event | None = None) -> None:
    """后台分批提交。中断后从待办会话恢复，已索引对象由唯一键去重。"""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='session_search_keys'").fetchone():
        return
    stop = stop or Event()
    ids = conn.execute("SELECT session_id FROM session_search_pending").fetchall()
    for (sid,) in ids:
        if stop.is_set():
            return
        try:
            backfill_session(conn, sid, stop)
        except Exception as exc:
            logger.warning(f"会话 {sid} 索引回填失败，保留分页查询: {exc}")


def search_candidates(conn: Connection, query: str, *, session_ids: set[str] | None = None):
    """无位置索引只做必要条件筛选，长词均匀取样，最终以原文校验。"""
    needle = query.casefold().replace(chr(0), " ")
    step = max(1, (len(needle) - 2 + 15) // 16)
    grams = dict.fromkeys(needle[i : i + 3] for i in range(0, len(needle) - 2, step))
    match = " AND ".join('"' + word.replace('"', '""') + '"' for word in grams)
    sql = f"""SELECT k.session_id,k.digest FROM {FTS_TABLE} AS f
              JOIN session_search_keys AS k ON k.id=f.rowid WHERE {FTS_TABLE} MATCH ?"""
    if session_ids is None:
        return conn.execute(sql, (match,))
    # 小范围高频词查询用覆盖索引确定行号区间。交错写入的其他会话仍须按 ID 过滤。
    marks = ",".join("?" * len(session_ids))
    first, last = conn.execute(
        f"SELECT min(id),max(id) FROM session_search_keys WHERE session_id IN ({marks})", tuple(session_ids)
    ).fetchone()
    if first is None:
        return ()
    return conn.execute(
        f"{sql} AND f.rowid BETWEEN ? AND ? AND k.session_id IN ({marks})", (match, first, last, *session_ids)
    )


def fts_match(conn: Connection, query: str, limit: int | None = None) -> dict[str, set[str]] | None:
    """诊断用短语查询，包含尚未压缩的旧版本对象。"""
    out: dict[str, set[str]] = {}
    try:
        for sid, key in search_candidates(conn, query):
            row = conn.execute(
                "SELECT body FROM session_message_objects WHERE session_id=? AND digest=?", (sid, key)
            ).fetchone()
            if row:
                msgs = [deserialize(row[0])]
            else:
                raw = conn.execute("SELECT messages FROM sessions WHERE session_id=?", (sid,)).fetchone()[0]
                msgs = [m for m in deserialize(raw) if isinstance(m, dict) and digest(m) == key]
            if any(query.casefold() in searchable_text(m.get("content")).casefold() for m in msgs):
                out.setdefault(sid, set()).add(key.hex())
                if limit is not None:
                    limit -= 1
                    if limit <= 0:
                        break
    except OperationalError:
        return None
    return out
