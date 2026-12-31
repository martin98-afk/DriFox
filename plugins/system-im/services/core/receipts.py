"""平台去重和正文投递回执。聊天原文只保存在宿主历史中。"""

from __future__ import annotations

from hashlib import sha256
from time import time
from uuid import uuid4

from loguru import logger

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
    db.execute("CREATE INDEX IF NOT EXISTS receipt_age ON receipts(created)")
    db.execute("CREATE INDEX IF NOT EXISTS receipt_session ON receipts(route_id,sid,created)")


class Receipts:
    def __init__(self, transaction):
        self.transaction = transaction

    def accept(self, db, route_id, event, key):
        now = int(time())
        db.execute("DELETE FROM receipts WHERE created < ?", (now - _RETENTION,))
        # 无稳定平台 ID 时使用 NULL。相同文本可以是有意重复发送的两条消息。
        return db.execute(
            """INSERT INTO receipts(id,route_id,sender,message_id,created) VALUES (?,?,?,?,?)
            ON CONFLICT(route_id,sender,message_id) DO NOTHING""",
            (key, route_id, event.user_id, event.message_id or None, now),
        ).rowcount

    def pending(self, route_id, sid):
        with self.transaction() as db:
            return db.execute(
                """SELECT id, original, body, state, created, updated FROM receipts
                   WHERE route_id=? AND sid=? AND state IN ('sending','failed') AND created>=?
                   ORDER BY created DESC, rowid DESC""",
                (route_id, sid, int(time()) - _RETENTION),
            ).fetchall()

    def latest(self, route_id, sid):
        with self.transaction() as db:
            return db.execute(
                """SELECT state, created FROM receipts WHERE route_id=? AND sid=? AND created>=?
                   ORDER BY created DESC, rowid DESC LIMIT 1""",
                (route_id, sid, int(time()) - _RETENTION),
            ).fetchone()

    def clear(self, route_id, sid):
        with self.transaction() as db:
            # 保留平台消息 ID，以免清空对话后迟到的重复事件重新执行。
            db.execute(
                """UPDATE receipts SET sid=NULL, state='cleared', original=NULL, body=NULL, attempt=NULL
                   WHERE route_id=? AND sid=?""",
                (route_id, sid),
            )


class Receipt:
    """一次入站事件最多认领一次正文发送。重发时更新原回执，迟到的发送结果不可覆盖它。"""

    def __init__(self, store):
        self.store = store
        self.key = uuid4().hex
        self.target = None
        self.sid = None

    def begin(self, sid):
        self.sid = sid
        with self.store.transaction() as db:
            db.execute(
                "UPDATE receipts SET sid=?, state='processing' WHERE id=?",
                (sid, self.key),
            )

    def end_without_body(self, state):
        if not self.sid:
            return
        try:
            with self.store.transaction() as db:
                db.execute(
                    "UPDATE receipts SET state=?, updated=? WHERE id=? AND state='processing'",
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
                       WHERE id=? AND state='processing'""",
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
                   (state='failed' OR (state='sending' AND updated<=?))""",
                (self.key, now, route_id, sid, key, now - _LEASE),
            ).rowcount
        if claimed:
            self.target = key
        return bool(claimed)

    def finish(self, success):
        if not self.target:
            return
        try:
            with self.store.transaction() as db:
                db.execute(
                    """UPDATE receipts SET state=?, updated=?, attempt=NULL,
                       original=CASE WHEN ? THEN NULL ELSE original END,
                       body=CASE WHEN ? THEN NULL ELSE body END WHERE id=? AND attempt=?""",
                    (
                        "sent" if success else "failed",
                        int(time()),
                        success,
                        success,
                        self.target,
                        self.key,
                    ),
                )
        except ValueError:
            logger.warning("[Gateway] 无法记录投递结果，保留待确认状态")
