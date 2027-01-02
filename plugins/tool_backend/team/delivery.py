"""Authoritative team-mail delivery; no optional UI/tool plugin is loaded here."""

from queue import Empty, SimpleQueue
from threading import Event, Lock, Thread

from loguru import logger


class TeamDelivery:
    def __init__(self, *, manager, lookup, owned, register, busy, send, responded, result):
        self.manager = manager
        self.lookup = lookup
        self.owned = owned
        self.register = register
        self.busy = busy
        self.send = send
        self.responded = responded
        self.result = result
        self._blocked = {}
        self._inbox = SimpleQueue()
        self._wake = Event()
        self._closed = Event()
        self._thread = None

    def start(self, schedule=None):
        if schedule is None:
            self._thread = Thread(target=self._run, daemon=True, name="team-mail-delivery")
            self._thread.start()
            return

        def tick():
            if self._closed.is_set():
                return
            try:
                self.scan()
            except Exception:
                logger.exception("[TeamMail] 后端邮箱巡检失败")
            finally:
                if not self._closed.is_set():
                    schedule(500, tick)

        schedule(0, tick)

    def close(self):
        self._closed.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=1)

    def terminal(self, sid, event, session, *, mail_id=None):
        self._inbox.put((sid, event, session, mail_id))
        self._wake.set()

    def retry(self, sid):
        self._inbox.put((sid, "retry", None))
        self._wake.set()

    def failed(self):
        return [sid for sid, (_, event) in self._blocked.copy().items() if event == "error"]

    @staticmethod
    def _mail_ids(manager, sid):
        return frozenset(mail["id"] for mail in manager.get_mailbox_mails(sid) if mail.get("id"))

    def _settle(self, sid, event, session, mail_id=None):
        if event == "retry":
            self._blocked.pop(sid, None)
            return
        manager = self.manager()
        if not manager.is_team_member(sid):
            return
        running = [mail for mail in manager.get_running_tasks(sid) if mail_id is None or mail["id"] == mail_id]
        if not running:
            return
        for mail in running:
            if session is not None and self.responded(session, mail):
                manager.mark_mail_done(mail["id"], sid, self.result(session))
            else:
                manager.mark_mail_pending(mail["id"], sid)
        if event in ("error", "stopped") and manager.get_pending_tasks(sid):
            self._blocked[sid] = (self._mail_ids(manager, sid), event)

    def scan(self):
        while not self._closed.is_set():
            try:
                self._settle(*self._inbox.get_nowait())
            except Empty:
                break
        manager = self.manager()
        members = {member["window_id"]: member for member in manager.get_members() if member.get("run_id")}
        for sid in self._blocked.copy().keys() - members.keys():
            self._blocked.pop(sid, None)
        for sid, member in members.items():
            if self._closed.is_set():
                break
            if self.busy(sid):
                continue  # Running turns consume incoming mail at model request boundaries.
            if sid in self._blocked:
                if not self._mail_ids(manager, sid) - self._blocked[sid][0]:
                    continue
                self._blocked.pop(sid, None)
            pending = manager.get_pending_tasks(sid)
            if not pending or manager.get_running_tasks(sid):
                continue
            if not self.owned(sid):
                record = self.lookup(sid)
                if not record or (record.get("team_run_id"), record.get("agent_name")) != (
                    member["run_id"], member.get("agent_name")
                ):
                    continue
                self.register(record)
                if not self.owned(sid):
                    continue
            mail = pending[0]
            if not manager.mark_mail_running(mail["id"], sid):
                continue
            accepted = False
            try:
                accepted = not self._closed.is_set() and bool(self.send(sid, mail))
            except Exception:
                logger.exception("[TeamMail] 提交团队邮件失败: {}", mail["id"])
            finally:
                if not accepted:
                    manager.mark_mail_pending(mail["id"], sid)
                    self._blocked[sid] = (self._mail_ids(manager, sid), "error")

    def _run(self):
        while not self._closed.is_set():
            self._wake.clear()
            try:
                self.scan()
            except Exception:
                logger.exception("[TeamMail] 后端邮箱巡检失败")
            self._wake.wait(1)


class DeliveryRegistry:
    """One mailbox consumer per execution process; use an owning client when available."""

    def __init__(self):
        self._lock = Lock()
        self._clients = {}
        self._worker = None

    def _invoke(self, operation, sid, *args):
        with self._lock:
            clients = tuple(self._clients.values())
        if not clients:
            return False
        if operation == "busy":
            return any(client["busy"](sid) for client in clients)
        candidates = [client for client in clients if client["owned"](sid)]
        if operation == "owned":
            return bool(candidates)
        if operation == "register":
            sid = sid["session_id"]
            return clients[0][operation]({"session_id": sid})
        return (candidates or clients)[0][operation](sid, *args)

    def attach(self, key, *, manager, responded, result, schedule=None, **client):
        with self._lock:
            self._clients[key] = client
            if self._worker is None:
                self._worker = TeamDelivery(
                    manager=manager, responded=responded, result=result,
                    lookup=lambda sid: self._invoke("lookup", sid),
                    owned=lambda sid: self._invoke("owned", sid),
                    register=lambda record: self._invoke("register", record),
                    busy=lambda sid: self._invoke("busy", sid),
                    send=lambda sid, mail: self._invoke("send", sid, mail),
                )
                self._worker.start(schedule)
            return self._worker

    def detach(self, key):
        with self._lock:
            self._clients.pop(key, None)
            if self._clients:
                return
            worker, self._worker = self._worker, None
        if worker:
            worker.close()


_registry = DeliveryRegistry()


class DeliveryLease:
    """Only a client's live delivery operations, not the shared registry itself.

    Capture the generation's registry for cleanup even after a service reload.
    """

    def __init__(self, registry, key, worker):
        self._registry = registry
        self._key = key
        self._worker = worker

    def terminal(self, *args, **kwargs):
        if worker := self._worker:
            worker.terminal(*args, **kwargs)

    def retry(self, sid):
        if worker := self._worker:
            worker.retry(sid)

    def failed(self):
        worker = self._worker
        return worker.failed() if worker is not None else []

    def close(self):
        if self._worker is not None:
            self._worker = None
            registry, key = self._registry, self._key
            self._registry = self._key = None
            registry.detach(key)


def attach(key, **callbacks):
    """Allocate a backend-local lease. Never export the shared registry."""
    return DeliveryLease(_registry, key, _registry.attach(key, **callbacks))


def team_view(manager, service, sid, failures):
    rid = (manager.get_member_run_id(sid) or "") if sid else ""
    links = manager.origin_runs(sid) if sid and not rid else {}
    runs = {}
    for key in ([rid] if rid else links):
        members = manager.get_members(run_id=key)
        states = {}
        for member in members:
            mid = member["window_id"]
            snapshot = service.snapshot(mid)
            if mid in failures:
                state = "error"
            elif snapshot.get("pending"):
                state = "question"
            elif snapshot.get("running") or snapshot.get("queued"):
                state = "streaming"
            else:
                state = "idle"
            states[mid] = state
        runs[key] = {
            "members": members, "states": states, "leader": manager.get_leader_window_id(run_id=key) or "",
            "origin": manager.origin_session(key) or "", "info": links.get(key, {}),
        }
    snapshot = {"run_id": rid, "runs": runs, "progress": manager.get_team_progress(sid) if rid else None,
                "failed": list(failures)}
    # Additive, curated feature state. Existing clients keep their legacy fields.
    from .presentation import project

    snapshot["presentation"] = project(snapshot, sid)
    return snapshot


def management_view(manager, service, sid, failures, templates):
    run = manager.get_member_run_id(sid) or ""
    if not run:
        if manager.is_team_member(sid):
            raise ValueError("当前成员尚未关联团队，请用 /team --leave 离开。")
        return {"run_id": "", "templates": [
            {"name": item["name"], "description": item.get("description", ""), "roles": list(item["agent_names"])}
            for item in templates().list_templates()
        ]}
    members = {member["window_id"]: member["agent_name"] for member in manager.get_members(run_id=run)}
    failed = set(members).intersection(failures)
    board = manager.get_team_tasks(sid, include_history=False)
    busy = []
    for member in members:
        state = service.snapshot(member)
        if state.get("running") or state.get("queued") or (
            member not in failed and manager.get_member_busy_status(member) == "busy"
        ):
            busy.append(member)
    return {"run_id": run, "task_version": board["version"], "retry": sorted(failed),
            "members": members, "leader": manager.get_leader_window_id(run_id=run), "busy": busy,
            "unfinished": sum(item["status"] != "completed" for item in board["items"])}

def inject_pending(manager, member, session_id, *, content, envelope, wrap, append):
    """Claim and transactionally inject one mail at the busy session's model boundary."""
    if not member or (session_id and not manager.is_team_member(member)):
        return
    if not (pending := manager.get_pending_tasks(member)):
        return
    mail = pending[0]
    msg = {
        "role": "user",
        "content": wrap("TeamMail", content(mail, injected=True), wrap_system_reminder=False),
        "_hook_event": "TeamMail",
        "_team_mail": envelope(mail),
        "_hook_injected": True,
        "_delivery_id": f"team-mail:{mail['id']}",
        "_delivery_session_id": session_id,
    }
    if not manager.mark_mail_running(mail["id"], member):
        return
    try:
        append(msg)
    except Exception:
        manager.mark_mail_pending(mail["id"], member)
        raise
    logger.info("[TeamMail] Worker 注入团队邮件: #{} → {}", mail["id"], member[:8])
