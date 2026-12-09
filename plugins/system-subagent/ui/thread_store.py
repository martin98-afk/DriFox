"""子线程存储。一次派发对应一个 turn，续聊沿用 thread_id。"""

import threading
import uuid
import time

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

    def __init__(self, db, owner):
        self.db = db
        self.turns = db.table("agent_turns")
        self.closed = db.table("closed_threads")
        self.events = db.table("agent_events")
        self.inbox = db.table("parent_inbox")
        self.owner = owner
        self.ready = False

    def execute(self, sql, params=()):
        ok, result = self.db.execute(sql, params)
        if not ok:
            raise RuntimeError(f"子线程存储失败: {result}")
        return result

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
        # 容忍度与 app/main_widget.py 的 pid 复用判据一致（2s）：宁可比对偏松
        # 放过一个遗留轮次，也不要把活着的进程判死。
        return abs(live_started - started) <= 2.0

    def ensure(self):
        if self.ready:
            return
        self.execute(
            f"CREATE TABLE IF NOT EXISTS {self.turns} ("
            "turn_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, session_id TEXT NOT NULL, "
            "parent_id TEXT NOT NULL, source_turn TEXT NOT NULL, agent TEXT NOT NULL, "
            "prompt TEXT NOT NULL, cwd TEXT NOT NULL, model TEXT NOT NULL, owner TEXT NOT NULL, "
            "initial_size INTEGER NOT NULL DEFAULT 0, input_cursor INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, checkpoint TEXT NOT NULL DEFAULT '[]', "
            "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        self.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {self.turns}_active ON {self.turns} (thread_id) "
            "WHERE status IN ('running','paused','stopping')"
        )
        self.execute(f"CREATE INDEX IF NOT EXISTS {self.turns}_history ON {self.turns} (session_id,thread_id)")
        self.execute(
            f"CREATE TABLE IF NOT EXISTS {self.events} ("
            "seq INTEGER PRIMARY KEY AUTOINCREMENT, turn_id TEXT NOT NULL, kind TEXT NOT NULL, "
            "payload TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        self.execute(f"CREATE INDEX IF NOT EXISTS {self.events}_turn ON {self.events} (turn_id,seq)")
        self.execute(
            f"CREATE TABLE IF NOT EXISTS {self.inbox} (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
            "event_id TEXT NOT NULL UNIQUE, session_id TEXT NOT NULL, thread_id TEXT NOT NULL, "
            "turn_id TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, terminal TEXT NOT NULL DEFAULT '', "
            "answer TEXT, acknowledged INTEGER NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0, "
            "lease_owner TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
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
        self.execute(f"CREATE INDEX IF NOT EXISTS {self.inbox}_pending ON {self.inbox} (session_id,acknowledged,seq)")
        self.execute(f"CREATE INDEX IF NOT EXISTS {self.inbox}_turn ON {self.inbox} (turn_id,seq)")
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
        self.execute(f"CREATE TABLE IF NOT EXISTS {self.closed} (thread_id TEXT PRIMARY KEY, reason TEXT NOT NULL)")
        self.ready = True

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
        rows = self.execute(
            f"INSERT INTO {self.turns} (turn_id,thread_id,session_id,parent_id,source_turn,agent,"
            "prompt,cwd,model,owner,status) SELECT ?,?,?,?,?,?,?,?,?,?,'running' "
            f"WHERE NOT EXISTS (SELECT 1 FROM {self.closed} WHERE thread_id=?) "
            f"AND (NOT EXISTS (SELECT 1 FROM {self.turns} WHERE thread_id=?) "
            f"OR ? = (SELECT turn_id FROM {self.turns} WHERE thread_id=? ORDER BY rowid DESC LIMIT 1))",
            (
                turn_id,
                thread_id,
                session_id,
                parent_id,
                source_turn,
                agent,
                prompt,
                cwd,
                model,
                self.owner,
                thread_id,
                thread_id,
                source_turn,
                thread_id,
            ),
        )
        if rows != 1:
            raise ValueError("子线程已有更新，请重新查看最新轮次")

        self.event(turn_id, "status", "running")

    def status(self, turn_id, status):
        rows = self.execute(
            f"UPDATE {self.turns} SET status=? WHERE turn_id=? AND status IN ('running','paused','stopping')",
            (status, turn_id),
        )

        if rows:
            self.event(turn_id, "status", status)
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
            f"AND seq>(SELECT input_cursor FROM {self.turns} WHERE turn_id=?) ORDER BY seq",
            (turn_id, turn_id),
        )
        return ([{"role": "user", "content": orjson.loads(r["payload"])} for r in rows], rows[-1]["seq"] if rows else 0)

    def finish_if_drained(self, turn_id, result=""):
        return self.finish(turn_id, "finished", result, require_drained=True)

    def finish(self, turn_id, status, result, *, require_drained=False):
        condition = ""
        if require_drained:
            condition = (
                f" AND status IN ('running','paused') AND input_cursor >= "
                f"(SELECT COALESCE(MAX(seq),0) FROM {self.events} WHERE turn_id=? AND kind='input')"
            )
        rows = self.execute(
            f"INSERT OR IGNORE INTO {self.inbox} (event_id,session_id,thread_id,turn_id,kind,body,terminal,created_at) "
            f"SELECT 'final-'||turn_id,session_id,thread_id,turn_id,'final',?,?,datetime('now') FROM {self.turns} "
            f"WHERE turn_id=?{condition}",
            (str(result or ""), status, turn_id) + ((turn_id,) if condition else ()),
        )
        if rows:
            self.status(turn_id, status)
        return bool(rows)

    def publish(self, turn_id, kind, message):
        if kind not in ("report", "question") or not isinstance(message, str) or not message.strip():
            raise ValueError("请提供有效的汇报或问题")
        event_id = uuid.uuid4().hex
        rows = self.execute(
            f"INSERT INTO {self.inbox} (event_id,session_id,thread_id,turn_id,kind,body,created_at) "
            f"SELECT ?,session_id,thread_id,turn_id,?,?,datetime('now') FROM {self.turns} WHERE turn_id=? "
            f"AND status IN ('running','paused') AND NOT EXISTS "
            f"(SELECT 1 FROM {self.inbox} WHERE event_id='final-'||{self.turns}.turn_id)",
            (event_id, kind, message.strip(), turn_id),
        )
        if not rows:
            raise ValueError("该轮次已关闭")
        self.notify()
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

    def deliveries(self, session_id):
        self.ensure()
        return self.execute(
            f"SELECT n.*,t.agent,t.prompt, "
            "CAST(strftime('%s',n.created_at) AS INTEGER) AS created_ts "
            f"FROM {self.inbox} n JOIN {self.turns} t ON t.turn_id=n.turn_id "
            "WHERE n.session_id=? AND n.acknowledged=0 ORDER BY n.seq",
            (session_id,),
        )

    def claim(self, event_id):
        now = time.time()
        return (
            self.execute(
                f"UPDATE {self.inbox} SET lease_owner=?,lease_until=? WHERE event_id=? AND acknowledged=0 "
                "AND (lease_owner<>? OR lease_until<=?)",
                (self.owner, now + 15, event_id, self.owner, now),
            )
            == 1
        )

    def hold_live(self, event_id):
        # 当前会话内存里已收到。持久化可能等长工具调用结束；抑制其他窗口重投。
        now = time.time()
        self.execute(
            f"UPDATE {self.inbox} SET lease_owner=?,lease_until=? WHERE event_id=? AND acknowledged=0 "
            "AND (lease_owner<>? OR lease_until<?)",
            (self.owner, now + 15, event_id, self.owner, now + 5),
        )

    def acknowledge(self, event_id):
        self.execute(f"UPDATE {self.inbox} SET acknowledged=1 WHERE event_id=?", (event_id,))

    def checkpoint(self, turn_id, messages, cursor=0):
        self.execute(
            f"UPDATE {self.turns} SET checkpoint=?,input_cursor=MAX(input_cursor,?), "
            "initial_size=CASE WHEN initial_size=0 THEN ? ELSE initial_size END WHERE turn_id=?",
            (orjson.dumps(messages).decode(), cursor, len(messages), turn_id),
        )

    def event(self, turn_id, kind, payload):
        self.execute(
            f"INSERT INTO {self.events} (turn_id,kind,payload) VALUES (?,?,?)",
            (turn_id, kind, orjson.dumps(payload).decode()),
        )

    def lookup(self, session_id, thread_id, turn_id=""):
        self.ensure()
        columns = (
            "turn_id,thread_id,parent_id,source_turn,session_id,agent,prompt,cwd,model,status,created_at,initial_size"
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
        rows = self.execute(f"SELECT checkpoint FROM {self.turns} WHERE turn_id=?", (turn_id,))
        return orjson.loads(rows[0]["checkpoint"]) if rows else []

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
