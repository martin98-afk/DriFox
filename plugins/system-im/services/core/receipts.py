"""平台去重和投递回执。待提交的消息短暂存放在收件目录，历史正文归宿主管理。"""

from __future__ import annotations

from hashlib import sha256
from time import time
from uuid import uuid4

from loguru import logger

from .inbox import Inbox

_RETENTION = 7 * 86400
_LEASE = 120


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def initialize(db):
    # 独立的附加表，不改变原路由格式，旧版仍能打开索引。
    db.execute(
        """CREATE TABLE IF NOT EXISTS receipts (
            id TEXT PRIMARY KEY, route_id TEXT NOT NULL REFERENCES routes(route_id) ON DELETE CASCADE,
            sender TEXT NOT NULL, message_id TEXT, created INTEGER NOT NULL,
            sid TEXT, state TEXT NOT NULL DEFAULT 'received', original TEXT, body TEXT,
            attempt TEXT, updated INTEGER, UNIQUE(route_id, sender, message_id))"""
    )
    columns = {row[1] for row in db.execute("PRAGMA table_info(receipts)")}
    for name in ("queued_sid", "attachments", "detail"):
        if name not in columns:
            db.execute(f"ALTER TABLE receipts ADD COLUMN {name} TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS receipt_age ON receipts(created)")
    db.execute("CREATE INDEX IF NOT EXISTS receipt_question ON receipts(route_id) WHERE state='question'")
    db.execute("CREATE INDEX IF NOT EXISTS receipt_session ON receipts(route_id,sid,created)")


class Receipts:
    def __init__(self, transaction, root):
        self.transaction = transaction
        self.inbox = Inbox(root)
        with transaction() as db:
            db.execute("DELETE FROM receipts WHERE created < ?", (int(time()) - _RETENTION,))
            db.execute(
                """UPDATE receipts SET state='interrupted', sid=COALESCE(sid, NULLIF(queued_sid,''))
                   WHERE state IN ('question','dispatching')"""
            )
            self.backlog = {
                row["id"]: row["route_id"]
                for row in db.execute(
                    "SELECT id, route_id FROM receipts WHERE state='received' AND queued_sid IS NOT NULL ORDER BY rowid"
                )
            }
            self.inbox.sweep(self.backlog)

    def restore(self, route, key):
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM receipts WHERE id=? AND route_id=? AND state='received'", (key, route.session_id)
            ).fetchone()
            if not row:
                return None
            try:
                if row["created"] < int(time()) - _RETENTION:
                    raise ValueError("已过期")
                if row["queued_sid"] != route.metadata.get("chat_session_id", ""):
                    raise ValueError("已切换会话")
                event = self.inbox.read(row, route)
            except OSError, ValueError, TypeError, KeyError:
                db.execute("UPDATE receipts SET state='interrupted', sid=NULLIF(queued_sid,'') WHERE id=?", (key,))
                logger.warning("[Gateway] 已跳过失效或无法读取的收件")
            else:
                return event, Receipt(self, key, row["queued_sid"])
        self.inbox.discard(key)
        return None

    def accept(self, db, route_id, event, key):
        now = int(time())
        expired = db.execute(
            "DELETE FROM receipts WHERE created < ? RETURNING id, state", (now - _RETENTION,)
        ).fetchall()
        for row in expired:
            if row["state"] == "received":
                self.inbox.discard(row["id"])
                self.backlog.pop(row["id"], None)
        # 无稳定平台 ID 时使用 NULL。相同文本可以是有意重复发送的两条消息。
        inserted = db.execute(
            """INSERT INTO receipts(id,route_id,sender,message_id,created) VALUES (?,?,?,?,?)
            ON CONFLICT(route_id,sender,message_id) DO NOTHING""",
            (key, route_id, event.user_id, event.message_id or None, now),
        ).rowcount

        # 命令和进行中任务的交互答案不能在重启后变成新的模型请求。
        if inserted and not event.text.lstrip().startswith("/") and (event.text or event.media_urls):
            active = db.execute(
                "SELECT 1 FROM receipts WHERE route_id=? AND state='question' LIMIT 1", (route_id,)
            ).fetchone()
            if not active:
                self.inbox.save(key, event)
                db.execute(
                    "UPDATE receipts SET queued_sid=(SELECT current_sid FROM routes WHERE route_id=?) WHERE id=?",
                    (route_id, key),
                )
        return inserted

    def pending(self, route_id, sid):
        with self.transaction() as db:
            return db.execute(
                """SELECT id, original, body, state, created, updated, detail FROM receipts
                   WHERE route_id=? AND sid=? AND state IN ('sending','failed','unknown') AND created>=?
                   ORDER BY created DESC, rowid DESC""",
                (route_id, sid, int(time()) - _RETENTION),
            ).fetchall()

    def latest(self, route_id, sid):
        with self.transaction() as db:
            return db.execute(
                """SELECT state, created, attachments, detail FROM receipts WHERE route_id=? AND sid=? AND created>=?
                   ORDER BY created DESC, rowid DESC LIMIT 1""",
                (route_id, sid, int(time()) - _RETENTION),
            ).fetchone()

    def clear(self, route_id, sid):
        with self.transaction() as db:
            queued = db.execute(
                "SELECT id FROM receipts WHERE route_id=? AND queued_sid=? AND state='received'", (route_id, sid)
            ).fetchall()
            # 保留平台消息 ID，以免清空对话后迟到的重复事件重新执行。
            db.execute(
                """UPDATE receipts SET sid=NULL, state='cleared', original=NULL, body=NULL, attempt=NULL
                   WHERE route_id=? AND (sid=? OR (state='received' AND queued_sid=?))""",
                (route_id, sid, sid),
            )
        for row in queued:
            self.inbox.discard(row["id"])


class Receipt:
    """一次入站事件最多认领一次正文发送。重发时更新原回执，迟到的发送结果不可覆盖它。"""

    def __init__(self, store, key=None, expected_sid=None):
        self.store = store
        self.key = key or uuid4().hex
        self.expected_sid = expected_sid
        self.source = None
        self.deferred = False
        self.target = None
        self.sid = None

    def dispatch(self, route):
        """在主线程执行任何命令或提交前独占认领。中断后不能再执行已认领的操作。"""
        valid = self.expected_sid is None or self.expected_sid == route.metadata.get("chat_session_id", "")
        with self.store.transaction() as db:
            changed = db.execute(
                "UPDATE receipts SET state=? WHERE id=? AND route_id=? AND state='received'",
                ("dispatching" if valid else "interrupted", self.key, route.session_id),
            ).rowcount
        self.store.inbox.discard(self.key)
        return bool(changed and valid)

    def defer(self, route):
        """接管前换绑，保留未提交的普通消息给原账号。"""
        with self.store.transaction() as db:
            if db.execute(
                "SELECT 1 FROM receipts WHERE id=? AND state='received' AND queued_sid IS NOT NULL", (self.key,)
            ).fetchone():
                self.store.backlog[self.key] = route.session_id
                self.deferred = True

    def complete_dispatch(self):
        if self.sid or self.deferred:
            return
        with self.store.transaction() as db:
            db.execute(
                "UPDATE receipts SET state='handled' WHERE id=? AND state IN ('received','dispatching')", (self.key,)
            )
        self.store.inbox.discard(self.key)

    def question(self, waiting):
        with self.store.transaction() as db:
            db.execute(
                "UPDATE receipts SET state=? WHERE id=? AND state IN ('question','processing')",
                ("question" if waiting else "processing", self.key),
            )

    def record_attachments(self, sent, total):
        with self.store.transaction() as db:
            db.execute("UPDATE receipts SET attachments=? WHERE id=?", (f"{sent}/{total}", self.key))

    def adopt_initial_binding(self, db, route_id, sid):
        """只有已认领的、确实在空会话接收的普通请求才能延续首次绑定。"""
        db.execute(
            """UPDATE receipts SET queued_sid=? WHERE state='received' AND queued_sid=''
               AND route_id=? AND EXISTS (
                   SELECT 1 FROM receipts WHERE id=? AND route_id=? AND state='dispatching' AND queued_sid=''
               )""",
            (sid, route_id, self.key, route_id),
        )

    def begin(self, sid):
        with self.store.transaction() as db:
            db.execute(
                "UPDATE receipts SET sid=?, state='processing' WHERE id=?",
                (sid, self.key),
            )
        self.sid = sid
        self.store.inbox.discard(self.key)

    def end_without_body(self, state):
        if not self.sid:
            return
        try:
            with self.store.transaction() as db:
                db.execute(
                    "UPDATE receipts SET state=?, updated=? WHERE id=? AND state IN ('processing','question')",
                    (state, int(time()), self.key),
                )
        except ValueError:
            logger.warning("[Gateway] 无法记录任务结果")

    def prepare(self, original, body):
        if not self.sid or not body.strip():
            return
        try:
            with self.store.transaction() as db:
                changed = db.execute(
                    """UPDATE receipts SET sid=?, state='sending', original=?, body=?, attempt=?, updated=?
                       WHERE id=? AND state IN ('processing','question')""",
                    (
                        self.sid,
                        digest(original),
                        digest(body),
                        self.key,
                        int(time()),
                        self.key,
                    ),
                ).rowcount
            if changed:
                self.target = self.key
        except ValueError:
            # 已有正文仍应投递，失败后可用 /last 从宿主读取。
            logger.warning("[Gateway] 无法记录正文待发状态")

    def claim(self, route_id, sid, key):
        now = int(time())
        with self.store.transaction() as db:
            claimed = db.execute(
                """UPDATE receipts SET state='sending', attempt=?, updated=?
                   WHERE route_id=? AND sid=? AND id=? AND
                   (state IN ('failed','unknown') OR (state='sending' AND updated<=?))""",
                (self.key, now, route_id, sid, key, now - _LEASE),
            ).rowcount
        if claimed:
            self.target = key
        return bool(claimed)

    def finish(self, success, *, unknown=False, partial=False):
        if not self.target:
            return
        try:
            with self.store.transaction() as db:
                db.execute(
                    """UPDATE receipts SET state=?, updated=?, attempt=NULL, detail=?,
                       original=CASE WHEN ? THEN NULL ELSE original END,
                       body=CASE WHEN ? THEN NULL ELSE body END WHERE id=? AND attempt=?""",
                    (
                        "sent" if success else "unknown" if unknown else "failed",
                        int(time()),
                        "partial" if partial else None,
                        success,
                        success,
                        self.target,
                        self.key,
                    ),
                )
        except ValueError:
            logger.warning("[Gateway] 无法记录投递结果，保留待确认状态")
