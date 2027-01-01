"""子线程存储。一次派发对应一个 turn，续聊沿用 thread_id。"""

import hashlib
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Callable, cast

import orjson


class AgentThreadStore:
    changed = threading.Condition()
    revision = 0

    @classmethod
    def notify(cls):
        with cls.changed:
            cls.revision += 1
            cls.changed.notify_all()

    def wait_change(self, revision, timeout):
        with self.changed:
            self.changed.wait_for(lambda: self.revision != revision, timeout)

    def __init__(self, db, owner, *, on_mail=None):
        self._on_mail = on_mail
        self.db = db
        self.turns = db.table("agent_turns")
        self.closed = db.table("closed_threads")
        self.events = db.table("agent_events")
        self.inbox = db.table("parent_inbox")
        self.checkpoints = db.table("agent_checkpoints")
        self.parts = db.table("agent_stream_parts")
        self._baselines = OrderedDict()
        self._checkpoint_lock = threading.RLock()
        self.owner = owner
        self.ready = False
        self._schema_created = False

    def execute(self, sql: str, params: tuple = ()) -> Any:
        verb = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
        write = getattr(self.db, "execute_immediate", None)
        if verb in {"INSERT", "UPDATE", "DELETE", "REPLACE"} and callable(write):
            writer = cast(Callable[[str, tuple], tuple[bool, Any]], write)
            ok, result = writer(sql, params)
        else:
            ok, result = self.db.execute(sql, params)
        if not ok:
            raise RuntimeError(f"子线程存储失败: {result}")
        return result

    def execute_many(self, statements: list[tuple[str, tuple]]) -> Any:
        batch = getattr(self.db, "execute_batch_immediate", None)
        if callable(batch):
            writer = cast(Callable[[list[tuple[str, tuple]]], tuple[bool, Any]], batch)
            ok, result = writer(statements)
            if not ok:
                raise RuntimeError(f"子线程存储失败: {result}")
            return result
        return [self.execute(sql, params) for sql, params in statements]

    @staticmethod
    def _owner_alive(owner):
        """owner 进程是否仍在运行。

        owner 形如 ``<pid>@<启动时刻>``（见 ``SubAgentExecutor.process_id``）。
        启动时刻参与判定是为了防 pid 复用：进程号会被系统回收再分配，创建时刻不会。
        旧版 owner 是没有进程信息的随机串，无法校验，按遗留轮次处理（与原语义一致）。
        任何取不到证据的情况都判为存活：误杀正在执行的任务比少恢复一条轮次代价大。
        """
        pid_text, _, started_text = str(owner or "").partition("@")
        try:
            pid = int(pid_text)
            started = float(started_text)
        except ValueError:
            return False
        if pid <= 0:
            return False
        try:
            import psutil
        except Exception:  # noqa: BLE001 - 缺 psutil 时无法校验
            return True
        try:
            live_started = psutil.Process(pid).create_time()
        except psutil.NoSuchProcess:
            return False
        except Exception:  # noqa: BLE001 - 权限不足等：保守视为存活
            return True
        if started <= 0:
            return True  # 记录时未取到启动时刻，只能验到进程存在
        # 容忍度与 plugins/qt_frontend/main_widget.py 的 pid 复用判据一致（2s）：宁可比对偏松
        # 放过一个遗留轮次，也不要把活着的进程判死。
        return abs(live_started - started) <= 2.0

    def _schema(self) -> list[str]:
        schema: list[str] = []
        add = schema.append
        add(
            f"CREATE TABLE IF NOT EXISTS {self.turns} ("
            "turn_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, session_id TEXT NOT NULL, "
            "parent_id TEXT NOT NULL, source_turn TEXT NOT NULL, agent TEXT NOT NULL, "
            "prompt TEXT NOT NULL, cwd TEXT NOT NULL, model TEXT NOT NULL, owner TEXT NOT NULL, "
            "initial_size INTEGER NOT NULL DEFAULT 0, input_cursor INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, checkpoint TEXT NOT NULL DEFAULT '[]', "
            "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        add(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {self.turns}_active ON {self.turns} (thread_id) "
            "WHERE status IN ('running','paused','stopping')"
        )
        add(f"CREATE INDEX IF NOT EXISTS {self.turns}_history ON {self.turns} (session_id,thread_id)")
        add(
            f"CREATE TABLE IF NOT EXISTS {self.events} ("
            "seq INTEGER PRIMARY KEY AUTOINCREMENT, turn_id TEXT NOT NULL, kind TEXT NOT NULL, "
            "payload TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        add(f"CREATE INDEX IF NOT EXISTS {self.events}_turn ON {self.events} (turn_id,seq)")
        # 老 checkpoint 保留为只读基线。增量与输入游标放同一行，提交时不可分割。
        add(
            f"CREATE TABLE IF NOT EXISTS {self.checkpoints} ("
            "turn_id TEXT NOT NULL, revision INTEGER NOT NULL, position INTEGER NOT NULL, "
            "removed INTEGER NOT NULL, payload BLOB NOT NULL, input_cursor INTEGER NOT NULL, "
            "initial_size INTEGER NOT NULL, PRIMARY KEY(turn_id,revision)) WITHOUT ROWID"
        )
        add(
            f"CREATE TABLE IF NOT EXISTS {self.parts} ("
            "seq INTEGER PRIMARY KEY, turn_id TEXT NOT NULL, revision INTEGER NOT NULL, "
            "attempt TEXT NOT NULL, field TEXT NOT NULL, piece TEXT NOT NULL)"
        )
        add(
            f"CREATE INDEX IF NOT EXISTS {self.parts}_turn ON {self.parts} (turn_id,revision,seq)"
        )
        add(
            f"CREATE TABLE IF NOT EXISTS {self.inbox} (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
            "event_id TEXT NOT NULL UNIQUE, session_id TEXT NOT NULL, thread_id TEXT NOT NULL, "
            "turn_id TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, terminal TEXT NOT NULL DEFAULT '', "
            "answer TEXT, acknowledged INTEGER NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0, "
            "lease_owner TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        add(f"CREATE INDEX IF NOT EXISTS {self.inbox}_pending ON {self.inbox} (session_id,acknowledged,seq)")
        add(f"CREATE INDEX IF NOT EXISTS {self.inbox}_turn ON {self.inbox} (turn_id,seq)")
        add(f"CREATE TABLE IF NOT EXISTS {self.closed} (thread_id TEXT PRIMARY KEY, reason TEXT NOT NULL)")
        return schema

    def prepare_with_tasks(self, tasks):
        # 只合并建表。旧任务导入、补列、在途轮次恢复仍按原先顺序执行。
        # 旧版存储或合并建表失败时，交由后续两个 ensure 分别处理。
        if not self.ready and not self._schema_created and callable(getattr(self.db, "ensure_schema", None)):
            self._schema_created = tasks.ensure(extra_schema=self._schema())

    def ensure(self):
        if self.ready:
            return
        if not self._schema_created:
            schema = self._schema()
            create = getattr(self.db, "ensure_schema", None)
            if callable(create):
                create_schema = cast(Callable[[list[str]], tuple[bool, str]], create)
                ok, reason = create_schema(schema)
                if not ok:
                    raise RuntimeError(f"子线程存储失败: {reason}")
            else:
                for statement in schema:
                    self.execute(statement)
        # 旧库补列：ALTER 不能带 CURRENT_TIMESTAMP 默认值，新写入在 INSERT 里显式给定。
        # 补列前的旧行 created_at 为 NULL，投递侧按「历史」处理（只标记已读，不补发）。
        # PRAGMA 在插件 SQL 白名单外，用一次 SELECT 探测列是否存在。
        try:
            self.execute(f"SELECT created_at FROM {self.inbox} LIMIT 1")
        except RuntimeError:
            try:
                self.execute(f"ALTER TABLE {self.inbox} ADD COLUMN created_at TEXT")
            except RuntimeError:
                # 多窗口/多实例同时升级：另一实例抢先补列。再探测一次确认
                # 属「列已存在」而非真实失败（否则本窗口 store 整体不可用）。
                self.execute(f"SELECT created_at FROM {self.inbox} LIMIT 1")
        # 收件箱中的最终事件先落库。若更新轮次前进程退出，在重启时恢复终态。
        self.execute(
            f"UPDATE {self.turns} SET status=(SELECT terminal FROM {self.inbox} WHERE event_id='final-'||{self.turns}.turn_id) "
            "WHERE status IN ('running','paused','stopping') "
            f"AND EXISTS (SELECT 1 FROM {self.inbox} WHERE event_id='final-'||{self.turns}.turn_id)"
        )
        # 崩溃遗留恢复：只给「确认已退出」的进程留下的活动轮次收尾。
        # 不能只比对 owner 字面量——多实例共用同一个库时，另一实例的 owner 同样不等，
        # 它正在执行的轮次会被误判成崩溃遗留：父会话收到「进程退出，轮次已中断」，
        # 而 execution 线程照跑，又因收件箱已封口失去全部交付通道（send_parent 报
        # 「该轮次已关闭」），只能空转到窗口关闭。
        stale = [
            row["owner"]
            for row in self.execute(
                f"SELECT DISTINCT owner FROM {self.turns} WHERE owner<>? "
                "AND status IN ('running','paused','stopping')",
                (self.owner,),
            )
            if not self._owner_alive(row["owner"])
        ]
        if stale:
            marks = ",".join("?" for _ in stale)
            self.execute(
                f"INSERT OR IGNORE INTO {self.inbox} (event_id,session_id,thread_id,turn_id,kind,body,terminal,created_at) "
                f"SELECT 'final-'||turn_id,session_id,thread_id,turn_id,'final','进程退出，轮次已中断','interrupted',"
                f"datetime('now') FROM {self.turns} WHERE owner IN ({marks}) AND status IN ('running','paused','stopping')",
                tuple(stale),
            )
            self.execute(
                f"UPDATE {self.turns} SET status='interrupted' WHERE owner IN ({marks}) "
                "AND status IN ('running','paused','stopping')",
                tuple(stale),
            )
        self.ready = True

    def recover_retired_service(self, task_store):
        """仅在新服务第一次绑定时执行。旧服务撤权后无法用旧连接记录取消状态。"""
        self.ensure()
        rows = self.execute(
            f"SELECT turn_id FROM {self.turns} WHERE owner=? AND status IN ('running','paused','stopping')",
            (self.owner,),
        )
        reason = "子代理服务已停用，原任务已取消"
        for row in rows:
            turn_id = row["turn_id"]
            if self.finish(turn_id, "cancelled", reason):
                task_store.update_status(turn_id, "cancelled", error=reason)

    def is_closed(self, thread_id):
        return bool(self.execute(f"SELECT 1 FROM {self.closed} WHERE thread_id=?", (thread_id,)))

    def close(self, thread_id, turn_id, reason):
        rows = self.execute(
            f"INSERT OR IGNORE INTO {self.closed} (thread_id,reason) SELECT ?,? WHERE ? = "
            f"(SELECT turn_id FROM {self.turns} WHERE thread_id=? ORDER BY rowid DESC LIMIT 1)",
            (thread_id, reason, turn_id, thread_id),
        )
        if not rows and not self.is_closed(thread_id):
            raise ValueError("子线程已有更新，请重试")


    def start(self, turn_id, thread_id, session_id, parent_id, source_turn, agent, prompt, cwd, model):
        self.ensure()
        # 单条 INSERT 同时检查续聊基线与活动轮次唯一约束，避免并发追问覆盖上下文。
        rows = self.execute_many(
            [
                (
                    f"INSERT INTO {self.turns} (turn_id,thread_id,session_id,parent_id,source_turn,agent,"
                    "prompt,cwd,model,owner,status) SELECT ?,?,?,?,?,?,?,?,?,?,'running' "
                    f"WHERE NOT EXISTS (SELECT 1 FROM {self.closed} WHERE thread_id=?) "
                    f"AND (NOT EXISTS (SELECT 1 FROM {self.turns} WHERE thread_id=?) "
                    f"OR ? = (SELECT turn_id FROM {self.turns} WHERE thread_id=? ORDER BY rowid DESC LIMIT 1))",
                    (
                        turn_id, thread_id, session_id, parent_id, source_turn, agent, prompt, cwd,
                        model, self.owner, thread_id, thread_id, source_turn, thread_id,
                    ),
                ),
                (
                    f"INSERT INTO {self.events} (turn_id,kind,payload) "
                    "SELECT ?, 'status', ? WHERE changes()=1",
                    (turn_id, orjson.dumps("running").decode()),
                ),
            ]
        )
        if rows[0] != 1:
            raise ValueError("子线程已有更新，请重新查看最新轮次")

    def status(self, turn_id, status):
        rows, _ = self.execute_many(
            [
                (
                    f"UPDATE {self.turns} SET status=? WHERE turn_id=? AND status<>? "
                    "AND status IN ('running','paused','stopping')",
                    (status, turn_id, status),
                ),
                (
                    f"INSERT INTO {self.events} (turn_id,kind,payload) "
                    "SELECT ?, 'status', ? WHERE changes()=1",
                    (turn_id, orjson.dumps(status).decode()),
                ),
            ]
        )

        if rows:
            self.notify()

    def enqueue(self, turn_id, message):
        rows = self.execute(
            f"INSERT INTO {self.events} (turn_id,kind,payload) SELECT turn_id,'input',? "
            f"FROM {self.turns} WHERE turn_id=? AND status IN ('running','paused') "
            f"AND NOT EXISTS (SELECT 1 FROM {self.inbox} WHERE event_id='final-'||{self.turns}.turn_id)",
            (orjson.dumps(message).decode(), turn_id),
        )
        return rows == 1

    def settle_final(self, turn_id):
        rows = self.execute(f"SELECT terminal FROM {self.inbox} WHERE event_id=?", ("final-" + turn_id,))
        if rows:
            self.status(turn_id, rows[0]["terminal"])

    def pending(self, turn_id):
        rows = self.execute(
            f"SELECT seq,payload FROM {self.events} WHERE turn_id=? AND kind='input' "
            f"AND seq>(SELECT {self._latest('input_cursor')} FROM {self.turns} WHERE turn_id=?) ORDER BY seq",
            (turn_id, turn_id),
        )
        return ([{"role": "user", "content": orjson.loads(r["payload"])} for r in rows], rows[-1]["seq"] if rows else 0)

    def finish_if_drained(self, turn_id, result=""):
        return self.finish(turn_id, "finished", result, require_drained=True)

    def finish(self, turn_id, status, result, *, require_drained=False):
        condition = ""
        if require_drained:
            condition = (
                f" AND status IN ('running','paused') AND {self._latest('input_cursor')} >= "
                f"(SELECT COALESCE(MAX(seq),0) FROM {self.events} WHERE turn_id=? AND kind='input')"
            )
        inserted, changed, _ = self.execute_many(
            [
                (
                    f"INSERT OR IGNORE INTO {self.inbox} "
                    "(event_id,session_id,thread_id,turn_id,kind,body,terminal,created_at) "
                    f"SELECT 'final-'||turn_id,session_id,thread_id,turn_id,'final',?,?,strftime('%Y-%m-%d %H:%M:%f','now') "
                    f"FROM {self.turns} WHERE turn_id=?{condition}",
                    (str(result or ""), status, turn_id) + ((turn_id,) if condition else ()),
                ),
                (
                    f"UPDATE {self.turns} SET status=? WHERE turn_id=? AND status<>? "
                    "AND status IN ('running','paused','stopping') AND changes()=1",
                    (status, turn_id, status),
                ),
                (
                    f"INSERT INTO {self.events} (turn_id,kind,payload) "
                    "SELECT ?, 'status', ? WHERE changes()=1",
                    (turn_id, orjson.dumps(status).decode()),
                ),
            ]
        )
        if changed:
            self.notify()
        if inserted and self._on_mail:
            self._on_mail()
        return bool(inserted)

    def publish(self, turn_id, kind, message):
        if kind not in ("report", "question") or not isinstance(message, str) or not message.strip():
            raise ValueError("请提供有效的汇报或问题")
        event_id = uuid.uuid4().hex
        rows = self.execute(
            f"INSERT INTO {self.inbox} (event_id,session_id,thread_id,turn_id,kind,body,created_at) "
            f"SELECT ?,session_id,thread_id,turn_id,?,?,strftime('%Y-%m-%d %H:%M:%f','now') "
            f"FROM {self.turns} WHERE turn_id=? "
            f"AND status IN ('running','paused') AND NOT EXISTS "
            f"(SELECT 1 FROM {self.inbox} WHERE event_id='final-'||{self.turns}.turn_id)",
            (event_id, kind, message.strip(), turn_id),
        )
        if not rows:
            raise ValueError("该轮次已关闭")
        self.notify()
        if self._on_mail:
            self._on_mail()
        return event_id

    def answer_question(self, session_id, turn_id, question_id, answer):
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("答复不能为空")
        rows = self.execute(
            f"UPDATE {self.inbox} SET answer=? WHERE session_id=? AND turn_id=? AND event_id=? "
            "AND kind='question' AND answer IS NULL AND EXISTS "
            f"(SELECT 1 FROM {self.turns} WHERE turn_id=? AND status IN ('running','paused','interrupted'))",
            (answer.strip(), session_id, turn_id, question_id, turn_id),
        )
        if not rows:
            raise ValueError("该问题不存在、已结束或已回答")
        self.notify()

    def question_answer(self, event_id):
        return self.execute(f"SELECT answer FROM {self.inbox} WHERE event_id=?", (event_id,))[0]["answer"]

    def questions(self, turn_id):
        return self.execute(
            f"SELECT event_id,body,answer FROM {self.inbox} WHERE turn_id=? AND kind='question' ORDER BY seq",
            (turn_id,),
        )

    def notifications(self, turn_ids, after):
        markers = ",".join("?" for _ in turn_ids)
        return self.execute(
            f"SELECT seq,event_id,thread_id,turn_id,kind,body,terminal,answer FROM {self.inbox} "
            f"WHERE turn_id IN ({markers}) AND seq>? ORDER BY seq LIMIT 100",
            (*turn_ids, after),
        )

    def _eligible(self, rows):
        """同一会话可在多个进程打开。发起进程存活期间只有它能收件，包括任务结束后。"""
        live = {"": False, self.owner: False}
        now = time.time()

        def occupied(owner):
            if owner not in live:
                live[owner] = self._owner_alive(owner)
            return live[owner]

        for row in rows:
            if occupied(row["turn_owner"]):
                continue
            if row["lease_until"] > now and occupied(row["lease_owner"]):
                continue
            yield row

    def deliveries(self, session_id):
        self.ensure()
        rows = self.execute(
            f"SELECT n.*,t.agent,t.prompt,t.owner AS turn_owner, "
            "ROUND((julianday(n.created_at)-2440587.5)*86400.0,3) AS created_ts "
            f"FROM {self.inbox} n JOIN {self.turns} t ON t.turn_id=n.turn_id "
            "WHERE n.session_id=? AND n.acknowledged=0 ORDER BY n.seq",
            (session_id,),
        )
        return list(self._eligible(rows))

    def pending_session_ids(self):
        """覆盖后台会话，排除其他运行中实例的投递。"""
        self.ensure()
        rows = self.execute(
            f"SELECT DISTINCT n.session_id,t.owner AS turn_owner,n.lease_owner,n.lease_until "
            f"FROM {self.inbox} n JOIN {self.turns} t ON t.turn_id=n.turn_id "
            "WHERE n.acknowledged=0 AND n.session_id<>'' ORDER BY n.session_id"
        )
        return list(dict.fromkeys(row["session_id"] for row in self._eligible(rows)))

    def update_deliveries(self, rows, *, acknowledge=(), hold=(), retry=()):
        """按收件快照逐条比对租约，一次同步提交。本轮只发送确实抢到的事件。"""
        now = time.time()
        statements = []
        keys = []
        for row in self._eligible(rows):
            key = row["event_id"]
            previous = row["lease_owner"]
            until = row["lease_until"]
            if key in acknowledge:
                update, params = "acknowledged=1", ()
            else:
                # 已预写但未消费的来信由空闲父会话直接接管，不留先释放再领取的空窗。
                if key not in retry and previous == self.owner and until > now + (5 if key in hold else 0):
                    continue
                update, params = "lease_owner=?,lease_until=?", (self.owner, now + 15)
            keys.append(key)
            statements.append((
                f"UPDATE {self.inbox} SET {update} WHERE event_id=? AND acknowledged=0 "
                "AND lease_owner=? AND lease_until=?",
                (*params, key, previous, until),
            ))
        if not statements:
            return set()
        return {key for key, changed in zip(keys, self.execute_many(statements), strict=True) if changed == 1}

    def _update_delivery(self, event_id, *, acknowledge=False, hold=False):
        rows = self.execute(
            f"SELECT n.event_id,n.lease_owner,n.lease_until,t.owner AS turn_owner "
            f"FROM {self.inbox} n JOIN {self.turns} t ON t.turn_id=n.turn_id "
            "WHERE n.event_id=? AND n.acknowledged=0",
            (event_id,),
        )
        return event_id in self.update_deliveries(
            rows, acknowledge={event_id} if acknowledge else (), hold={event_id} if hold else (),
        )

    def claim(self, event_id):
        return self._update_delivery(event_id)

    def hold_live(self, event_id):
        self._update_delivery(event_id, hold=True)

    def settle_delivery_leases(self, keys, *, accepted, seconds=90):
        """已入队的等待保存，拒绝的允许立即重试。只改当前进程仍持有的租约。"""
        if not keys:
            return
        owner, until = (self.owner, time.time() + max(15, int(seconds))) if accepted else ("", 0)
        markers = ",".join("?" for _ in keys)
        self.execute(
            f"UPDATE {self.inbox} SET lease_owner=?,lease_until=? WHERE event_id IN ({markers}) "
            "AND acknowledged=0 AND lease_owner=?",
            (owner, until, *keys, self.owner),
        )

    def release(self, event_id):
        self.settle_delivery_leases([event_id], accepted=False)

    def extend_lease(self, event_id, seconds=90):
        self.settle_delivery_leases([event_id], accepted=True, seconds=seconds)

    def acknowledge(self, event_id):
        self._update_delivery(event_id, acknowledge=True)

    def _latest(self, field):
        """同一查询中优先取日志头的游标或初始长度，未升级时回落旧轮次列。"""
        return (
            f"COALESCE((SELECT c.{field} FROM {self.checkpoints} c WHERE c.turn_id={self.turns}.turn_id "
            f"ORDER BY c.revision DESC LIMIT 1),{self.turns}.{field})"
        )

    @staticmethod
    def _digests(messages):
        return [hashlib.sha256(orjson.dumps(m, option=orjson.OPT_SORT_KEYS)).digest() for m in messages]

    def _replay(self, turn_id, revision):
        rows = self.execute(f"SELECT checkpoint FROM {self.turns} WHERE turn_id=?", (turn_id,))
        if not rows:
            return []
        messages = orjson.loads(rows[0]["checkpoint"])
        if not isinstance(messages, list):
            raise ValueError("子代理旧检查点格式错误")
        changes = self.execute(
            f"SELECT revision,position,removed,payload FROM {self.checkpoints} "
            "WHERE turn_id=? AND revision<=? ORDER BY revision", (turn_id, revision)
        )
        if len(changes) != revision:
            raise ValueError("子代理检查点缺失")
        for number, change in enumerate(changes, 1):
            start, removed = change["position"], change["removed"]
            items = orjson.loads(change["payload"])
            if (change["revision"] != number or start < 0 or removed < 0
                    or start + removed > len(messages) or not isinstance(items, list)):
                raise ValueError("子代理检查点顺序或范围错误")
            messages[start:start + removed] = items
        return messages

    def _head(self, turn_id):
        rows = self.execute(
            f"SELECT revision,input_cursor,initial_size FROM {self.checkpoints} "
            "WHERE turn_id=? ORDER BY revision DESC LIMIT 1", (turn_id,)
        )
        if not rows:
            rows = self.execute(
                f"SELECT 0 AS revision,input_cursor,initial_size FROM {self.turns} WHERE turn_id=?", (turn_id,)
            )
        return rows[0] if rows else None

    def checkpoint(self, turn_id, messages, cursor=0):
        """只写发生变更的区间。缓存仅包含摘要，重启时从不可变日志还原。"""
        self.ensure()
        with self._checkpoint_lock:
            head = self._head(turn_id)
            if head is None:
                raise ValueError("找不到子代理轮次")
            revision = head["revision"]
            baseline = self._baselines.get(turn_id)
            if baseline and baseline[0] == revision:
                old = baseline[1]
            else:
                old = self._digests(self._replay(turn_id, revision))
            new = self._digests(messages)
            cursor = max(cursor, head["input_cursor"])
            if old == new and cursor == head["input_cursor"]:
                return
            start = 0
            limit = min(len(old), len(new))
            while start < limit and old[start] == new[start]:
                start += 1
            suffix = 0
            while suffix < limit - start and old[-1 - suffix] == new[-1 - suffix]:
                suffix += 1
            # 版本为复合主键。并发插入同一版本时必须报错，不能发布错误的基线。
            self.execute(
                f"INSERT INTO {self.checkpoints} "
                "(turn_id,revision,position,removed,payload,input_cursor,initial_size) VALUES (?,?,?,?,?,?,?)",
                (turn_id, revision + 1, start, len(old) - start - suffix,
                 orjson.dumps(messages[start:len(new) - suffix]), cursor, head["initial_size"] or len(new)),
            )
            # 旧版本的流式片段已无读者（partial_reply 只读 head 版本），随新版本提交清理
            self.execute(
                f"DELETE FROM {self.parts} WHERE turn_id=? AND revision<?",
                (turn_id, revision + 1),
            )
            self._baselines[turn_id] = (revision + 1, new)
            self._baselines.move_to_end(turn_id)
            if len(self._baselines) > 32:
                self._baselines.popitem(last=False)

    def append_part(self, turn_id, attempt, field, piece):
        """每个非空片段独立提交。重复文字是有效输入，网络重试则另起一条流。"""
        if not piece:
            return
        if field not in ("content", "reasoning_content"):
            raise ValueError("未知的子代理片段类型")
        count = self.execute(
            f"INSERT INTO {self.parts} (turn_id,revision,attempt,field,piece) "
            f"SELECT turn_id,COALESCE((SELECT MAX(revision) FROM {self.checkpoints} WHERE turn_id=?),0),?,?,? "
            f"FROM {self.turns} WHERE turn_id=? AND status IN ('running','paused','stopping')",
            (turn_id, attempt, field, piece, turn_id),
        )
        if not count:
            raise RuntimeError("子代理轮次已关闭，无法记录片段")

    def partial_reply(self, turn_id):
        """仅供历史查看。残缺回复不作为完成的 assistant 消息发回模型。"""
        self.ensure()
        head = self._head(turn_id)
        if head is None:
            return None
        rows = self.execute(
            f"SELECT field,piece FROM {self.parts} WHERE turn_id=? AND revision=? AND attempt=("
            f"SELECT attempt FROM {self.parts} WHERE turn_id=? AND revision=? ORDER BY seq DESC LIMIT 1) "
            "ORDER BY seq",
            (turn_id, head["revision"], turn_id, head["revision"]),
        )
        if not rows:
            return None
        chunks = {"content": [], "reasoning_content": []}
        for row in rows:
            chunks[row["field"]].append(row["piece"])
        return {"role": "assistant", "_partial": True, **{k: "".join(v) for k, v in chunks.items()}}

    def event(self, turn_id, kind, payload):
        self.execute(
            f"INSERT INTO {self.events} (turn_id,kind,payload) VALUES (?,?,?)",
            (turn_id, kind, orjson.dumps(payload).decode()),
        )

    def lookup(self, session_id, thread_id, turn_id=""):
        self.ensure()
        columns = (
            "turn_id,thread_id,parent_id,source_turn,session_id,agent,prompt,cwd,model,status,created_at,"
            f"{self._latest('initial_size')} AS initial_size"
        )
        sql = f"SELECT {columns} FROM {self.turns} WHERE session_id=? AND thread_id=?"
        params = (session_id, thread_id)
        if turn_id:
            sql += " AND turn_id=?"
            params += (turn_id,)
        rows = self.execute(sql + " ORDER BY rowid DESC LIMIT 1", params)
        return rows[0] if rows else None

    def find_turn(self, session_id, turn_id):
        self.ensure()
        rows = self.execute(
            f"SELECT thread_id,status FROM {self.turns} WHERE session_id=? AND turn_id=?", (session_id, turn_id)
        )
        return rows[0] if rows else None

    def thread_for_turn(self, turn_id):
        rows = self.execute(f"SELECT thread_id FROM {self.turns} WHERE turn_id=?", (turn_id,))
        return rows[0]["thread_id"] if rows else ""

    def owner_session(self, thread_id, turn_id):
        rows = self.execute(
            f"SELECT session_id FROM {self.turns} WHERE thread_id=? AND turn_id=?", (thread_id, turn_id)
        )
        return rows[0]["session_id"] if rows else None

    def messages(self, turn_id):
        self.ensure()
        head = self._head(turn_id)
        return self._replay(turn_id, head["revision"]) if head else []

    def turn_headers(self, session_id, thread_id):
        """按派发顺序读取轮次信息，包含尚未产生日志的任务。"""
        self.ensure()
        return self.execute(
            f"SELECT turn_id, prompt, status FROM {self.turns} WHERE session_id=? AND thread_id=? ORDER BY rowid",
            (session_id, thread_id),
        )

    def log_headers(self, session_id, thread_id):
        """事件表只追加。用已有的 (turn_id, seq) 索引取各轮边界，状态和标题每次从库中刷新。"""
        self.ensure()
        return self.execute(
            f"SELECT t.turn_id, t.prompt, t.status, "
            f"(SELECT MIN(seq) FROM {self.events} WHERE turn_id=t.turn_id) AS first_seq, "
            f"(SELECT MAX(seq) FROM {self.events} WHERE turn_id=t.turn_id) AS last_seq "
            f"FROM {self.turns} t WHERE t.session_id=? AND t.thread_id=? ORDER BY t.rowid",
            (session_id, thread_id),
        )

    def log_page(self, session_id, thread_id, after, end, limit, turn_id):
        """日志卡不展示事件创建时间。直接解码 UTF-8 字节，避免大段中文在 SQLite 和 JSON 间往返转码。"""
        scope = " AND e.turn_id=?" if turn_id else ""
        params = (session_id, thread_id, after, end)
        rows = self.execute(
            f"SELECT e.seq, e.turn_id, e.kind, CAST(e.payload AS BLOB) AS payload "
            f"FROM {self.events} e JOIN {self.turns} t ON t.turn_id=e.turn_id "
            f"WHERE t.session_id=? AND t.thread_id=? AND e.seq>? AND e.seq<=?{scope} ORDER BY e.seq LIMIT ?",
            (*params, turn_id, limit) if turn_id else (*params, limit),
        )
        for row in rows:
            row["payload"] = orjson.loads(row["payload"])
        return rows

    def history(self, session_id, thread_id, after, limit, *, turn_id=""):
        self.ensure()
        scope = " AND t.turn_id=?" if turn_id else ""
        params = (session_id, thread_id, after, turn_id, limit) if turn_id else (session_id, thread_id, after, limit)
        rows = self.execute(
            f"SELECT e.* FROM {self.events} e JOIN {self.turns} t ON t.turn_id=e.turn_id "
            f"WHERE t.session_id=? AND t.thread_id=? AND e.seq>?{scope} ORDER BY e.seq LIMIT ?",
            params,
        )
        return [dict(row, payload=orjson.loads(row["payload"])) for row in rows]
