"""Run-local observations, one-use capabilities and verifiable context routes for a bound host."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import zlib
from collections import defaultdict, deque
from pathlib import Path
from threading import RLock

from .capabilities import CapabilityLease
from .context_audit import AuditLevel, TokenLedger, TokenRoute, TokenSpan
from .evidence import EvidenceGraph


def reference(value: str) -> str:
    return hashlib.blake2s(str(value).encode("utf-8", "replace"), digest_size=16).hexdigest()


def projection(stage, session, before, after, tools, policy, *, pool=None):
    """Match unchanged segments by digest. Never infer the authorship of opaque rewrites."""
    routes, requests = [], []
    if pool is None:
        pool = {}
    available = defaultdict(deque)
    if before is not after:
        for index, row in enumerate(before):
            available[row].append(index)
    for i, row in enumerate(after):
        role, _, _, size = row
        queue = available.get(row)
        src = i if before is after else queue.popleft() if queue else None
        key = (stage, policy, role, size, i, src)
        pair = pool.get(key)
        if pair is None:
            origin = (TokenSpan(f"src.{role}.{src}", 0, size),) if src is not None else ()
            dst = TokenSpan(f"ctx.{role}.{i}", 0, size)
            route = TokenRoute(
                str(i),
                stage,
                "kept" if origin else "projected",
                policy,
                AuditLevel.ESTIMATED if origin else AuditLevel.OPAQUE,
                origin,
                (dst,),
            )
            request = None
            if stage == "send":
                request = TokenRoute(
                    str(i),
                    stage,
                    "message",
                    policy,
                    AuditLevel.ESTIMATED,
                    (dst,),
                    (TokenSpan(f"request.{role}.{i}", 0, size),),
                )
            pair = pool[key] = (route, request)
        routes.append(pair[0])
        if pair[1] is not None:
            requests.append(pair[1])
    for (role, _, _, size), queue in available.items():
        for index in queue:
            src = TokenSpan(f"src.{role}.{index}", 0, size)
            routes.append(TokenRoute(str(len(routes)), stage, "dropped", policy, AuditLevel.ESTIMATED, (src,), ()))
    for i, (_, _, _, size) in enumerate(tools):
        key = (stage, policy, i, size)
        if key not in pool:
            pool[key] = TokenRoute(
                f"tool.{i}", stage, "schema", policy, AuditLevel.ESTIMATED, (), (TokenSpan(f"schema.{i}", 0, size),)
            )
        requests.append(pool[key])
    total = sum(row[3] for row in after)
    ledger = TokenLedger(
        session,
        stage,
        policy,
        "estimated-utf8-bytes/4",
        sum(row[3] for row in before),
        total,
        routes,
        total + sum(row[3] for row in tools),
        requests,
    )
    ledger.validate()
    return ledger


def _pack(record):
    """Repeated history has the same span layout. Store each immutable route once per run."""
    pool, indexes, ledgers = [], {}, []
    for ledger in record["ledgers"]:
        compact = dict(ledger)
        for key in ("routes", "request_routes"):
            ids = []
            for route in ledger[key]:
                token = id(route)
                if token not in indexes:
                    indexes[token] = len(pool)
                    pool.append(route)
                ids.append(indexes[token])
            compact[key] = ids
        ledgers.append(compact)
    return dict(record, ledgers=ledgers, route_table=pool)


def unpack_record(record):
    if (pool := record.pop("route_table", None)) is not None:
        for ledger in record["ledgers"]:
            for key in ("routes", "request_routes"):
                ledger[key] = [pool[idx] for idx in ledger[key]]
    return record


class RunJournal:
    """One bounded local archive. Only opaque references and measurements reach disk."""

    def __init__(self, path: Path, *, encode=None):
        self.path = path
        self.encode = encode or (lambda data: json.dumps(data, separators=(",", ":")).encode())
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.db = sqlite3.connect(path, timeout=0.25, check_same_thread=False)
        try:
            self._initialize()
        except BaseException:
            # 后台任务可能长期持有异常及其栈帧，初始化失败时立即释放文件句柄。
            self.db.close()
            raise

    def _initialize(self) -> None:
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS runs (seq INTEGER PRIMARY KEY, session TEXT, run TEXT UNIQUE, body BLOB)"
        )
        self.db.execute("CREATE INDEX IF NOT EXISTS by_session ON runs(session,seq)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS turn_metrics (session TEXT, turn TEXT, run TEXT, data BLOB, "
            "PRIMARY KEY(session, turn))"
        )

        self.db.execute(
            "CREATE TABLE IF NOT EXISTS experience (run TEXT PRIMARY KEY, profile TEXT, fast INTEGER, "
            "passed INTEGER, sends INTEGER, tokens INTEGER, elapsed INTEGER)"
        )
        self.db.execute("CREATE INDEX IF NOT EXISTS by_profile ON experience(profile)")

    def reject(self, session, run):
        """Only explicit feedback on the latest linked run may revise its provisional outcome."""
        with self.lock, self.db:
            return bool(
                self.db.execute(
                    "UPDATE experience SET passed=0 WHERE run=? AND run=(SELECT run FROM runs "
                    "WHERE session=? ORDER BY seq DESC LIMIT 1)",
                    (run, session),
                ).rowcount
            )

    def experience(self, profile):
        with self.lock:
            return self.db.execute(
                "SELECT fast,passed,sends,tokens,elapsed FROM experience JOIN runs USING(run) "
                "WHERE profile=? ORDER BY seq DESC",
                (profile,),
            ).fetchall()

    def close(self):
        with self.lock:
            self.db.close()

    def previous(self, session_id):
        with self.lock:
            row = self.db.execute(
                "SELECT run FROM runs WHERE session=? ORDER BY seq DESC LIMIT 1", (reference(session_id),)
            ).fetchone()
        return row[0] if row else ""

    @staticmethod
    def read_metrics(path, session_id, turn_id):
        """Read a small projection without opening the writer or decoding a full audit."""
        if not path.is_file():
            return None
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)
        try:
            row = db.execute(
                "SELECT data FROM turn_metrics WHERE session=? AND turn=?",
                (reference(session_id), reference(turn_id)),
            ).fetchone()
            return json.loads(row[0]) if row else None
        finally:
            db.close()

    def put(self, record, *, metrics=None):
        blob = zlib.compress(self.encode(_pack(record)), 1)
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO runs(session,run,body) VALUES(?,?,?) ON CONFLICT(run) DO UPDATE SET body=excluded.body",
                (record["session"], record["run_id"], blob),
            )
            if metrics and metrics[0] and not metrics[1]["child"]:
                self.db.execute(
                    "INSERT OR REPLACE INTO turn_metrics VALUES(?,?,?,?)",
                    (record["session"], metrics[0], record["run_id"], self.encode(metrics[1])),
                )
            learning = next((e for e in reversed(record["events"]) if e["kind"] == "learning"), None)
            if learning:
                self.db.execute(
                    "INSERT OR REPLACE INTO experience VALUES(?,?,?,?,?,?,?)",
                    (
                        record["run_id"],
                        learning["profile"],
                        learning["fast"],
                        learning["passed"],
                        learning["sends"],
                        learning["tokens"],
                        learning["elapsed_ms"],
                    ),
                )
            deleted = self.db.execute(
                "DELETE FROM runs WHERE seq <= (SELECT seq FROM runs ORDER BY seq DESC LIMIT 1 OFFSET 512)"
            )
            if deleted.rowcount:
                self.db.execute("DELETE FROM experience WHERE run NOT IN (SELECT run FROM runs)")
                self.db.execute("DELETE FROM turn_metrics WHERE run NOT IN (SELECT run FROM runs)")

    def get(self, run_id):
        with self.lock:
            row = self.db.execute("SELECT body FROM runs WHERE run=?", (run_id,)).fetchone()
        return unpack_record(json.loads(zlib.decompress(row[0]))) if row else None

    def __del__(self):
        if getattr(self, "db", None) is not None:
            self.db.close()


class BoundAudit:
    """Bound to a single native EngineEvent stream. Concurrent tools share no grants."""

    def __init__(self, session_id, turn_id="", parent=""):
        self.session = reference(session_id)
        self.turn = reference(turn_id) if turn_id else ""
        self.parent = parent
        self.run_id = self.agent_id = ""
        self.lock = RLock()
        self.graph = EvidenceGraph()
        self.events = []
        self.ledgers = []
        self.step = 0
        self.grants = {}
        self.actions = {}
        self.results = {}
        self.visible = []
        self.prior = {}
        self.scopes = {}
        self.tools_signature = None
        self._pool = {}
        self.status = "running"
        self.observer = None
        self.closed = False
        self.start = time.monotonic_ns()

    def _event(self, kind, **fields):
        self.events.append(
            dict(
                seq=len(self.events) + 1,
                kind=kind,
                step=self.step,
                us=(time.monotonic_ns() - self.start) // 1000,
                **fields,
            )
        )

        self._notify(self.events[-1])

    def _notify(self, event):
        if self.observer is not None:
            try:
                self.observer(self, event)
            except Exception:
                # A failed optional view must never prevent execution or change authorization.
                self.observer = None

    def hook(self, name):
        with self.lock:
            self._event("runtime_hook", event=name)

    def event(self, event):
        from .events import EventType

        with self.lock:
            if event.type == EventType.RUN_STARTED:
                self.run_id, self.agent_id = event.run_id, event.agent_id
            elif event.type == EventType.MODEL_STARTED:
                self.step += 1
            if event.type == EventType.CONTEXT_PROJECTED:
                self._event(event.type.value, tokens=event.data.get("context_tokens"))
            else:
                self._event(event.type.value)

    def usage(self, fields):
        with self.lock:
            self._event("usage", reported={k: v for k, v in fields.items() if isinstance(v, (int, float))})

    def project(self, stage, before, after, tools, *, policy, attempt=0):
        with self.lock:
            self.hook("before_context")
            ledger = projection(stage, self.session, before, after, tools, policy, pool=self._pool)
            self.ledgers.append((self.step, attempt, ledger))
            self._event("projection", ledger=len(self.ledgers) - 1, stage=stage, attempt=attempt)
            if stage == "send":
                self.visible = []
                for role, cid, digest, _ in after:
                    if role != "tool" or not cid:
                        continue
                    node = self.results.get(cid) or self.prior.get(cid)
                    if node is None:
                        node = self.prior[cid] = self.graph.add(
                            "history", digest, run_id=self.run_id, metadata={"call": reference(cid)}
                        )
                    self.visible.append(node)
            self.hook("after_context")

    def tier(self, stage, policy, before, after):
        with self.lock:
            self._event("context_tier", stage=stage, policy=policy, before=before, after=after)

    def request(self, cid, name, target, *, parent="", resources=()):
        with self.lock:
            if self.closed:
                raise PermissionError("expired run")
            action = self.graph.add(
                "tool", name, run_id=self.run_id, metadata={"call": reference(cid), "target": target, "step": self.step}
            )
            if parent in self.actions:
                self.graph.link(self.actions[parent], action, relation="nested", run_id=self.run_id)
            if (previous := self.actions.get(cid)) and previous.metadata["step"] == self.step:
                self.graph.link(previous, action, relation="forwarded", run_id=self.run_id)
            self.actions[cid] = action
            self.scopes[cid] = resources
            self._event(
                "permission_requested",
                call=reference(cid),
                parent=reference(parent) if parent else "",
                tool=name,
                action=action.node_id,
            )

    def decide(self, cid, name, target, state, *, deadline=None):
        with self.lock:
            key = (cid, name)
            self.grants.pop(key, None)
            lease = None
            if state == "approved" and not self.closed:
                ttl = 60.0 if deadline is None else min(60.0, deadline - time.monotonic())
                if ttl > 0:
                    lease = CapabilityLease.issue(
                        agent_id=self.agent_id,
                        run_id=self.run_id,
                        tools={name},
                        ttl=ttl,
                        metadata={"scope": target, "call": reference(cid), "step": self.step, "session": self.session},
                    )
                    self.grants[key] = lease
            self._event(
                "permission_resolved",
                call=reference(cid),
                tool=name,
                decision=state,
                lease=lease.lease_id if lease else "",
                expires_at=lease.expires_at if lease else None,
            )

    def validate(self, lease, name, target):
        with self.lock:
            valid = bool(
                not self.closed
                and lease
                and lease.metadata["session"] == self.session
                and lease.metadata["scope"] == target
                and lease.metadata["step"] == self.step
                and lease.allows(name, agent_id=self.agent_id, run_id=self.run_id)
            )
            if not valid:
                self._event("lease_denied", tool=name)
            return valid

    def consume(self, cid, name, target):
        with self.lock:
            lease = self.grants.pop((cid, name), None)
            if not self.validate(lease, name, target) or lease.metadata["call"] != reference(cid):
                raise PermissionError("tool lease unavailable or target changed")
            self._event("lease_consumed", call=reference(cid), tool=name, lease=lease.lease_id)
            return lease

    def result(self, cid, name, success, digest, artifacts, children):
        with self.lock:
            node = self.graph.add(
                "result",
                digest,
                run_id=self.run_id,
                metadata={"call": reference(cid), "tool": name, "success": success, "step": self.step},
            )
            if action := self.actions.get(cid):
                self.graph.link(action, node, relation="returned", run_id=self.run_id)
            self.results[cid] = node
            for kind, ref in self.scopes.get(cid, ()):
                resource = self.graph.add(kind, ref, run_id=self.run_id)
                self.graph.link(node, resource, relation="target", run_id=self.run_id)
            self._event("tool_result", call=reference(cid), tool=name, success=success, node=node.node_id)
            for kind, values in (("artifact", artifacts), ("subtask", children)):
                for value in values:
                    ref = self.graph.add(kind, value, run_id=self.run_id)
                    self.graph.link(node, ref, relation="references", run_id=self.run_id)
                    if kind == "subtask" and name == "subagent" and success:
                        self._event(kind, parent=reference(cid), ref=value, delegated=True)
                    else:
                        self._event(kind, parent=reference(cid), ref=value)

    def answer(self, digest):
        with self.lock:
            answer = self.graph.add("answer", digest, run_id=self.run_id)
            for result in self.visible:
                self.graph.link(result, answer, relation="in_context", run_id=self.run_id)
            self._event("answer", node=answer.node_id)

    def finish(self, status):
        with self.lock:
            self.closed = True
            self.grants.clear()
            self.status = status
            self._notify({"kind": "finished"})
            self.observer = None

    def export(self, *, native=False) -> dict:
        with self.lock:
            return dict(
                version=1,
                session=self.session,
                turn=self.turn,
                run_id=self.run_id,
                parent_run_id=self.parent,
                agent_id=self.agent_id,
                status=self.status,
                events=list(self.events),
                ledgers=[
                    dict(step=step, attempt=attempt, **(self._ledger_fields(ledger) if native else ledger.to_dict()))
                    for step, attempt, ledger in self.ledgers
                ],
                evidence=(
                    dict(nodes=list(self.graph.nodes.values()), edges=self.graph.edges)
                    if native
                    else self.graph.export()
                ),
            )

    @staticmethod
    def _ledger_fields(ledger):
        # Native dataclass encoders can visit immutable spans directly, without recursive asdict copies.
        return dict(
            session_id=ledger.session_id,
            stage=ledger.stage,
            policy_id=ledger.policy_id,
            tokenizer=ledger.tokenizer,
            input_tokens=ledger.input_tokens,
            output_tokens=ledger.output_tokens,
            request_tokens=ledger.request_tokens,
            level=ledger.level.value,
            routes=ledger.routes,
            request_routes=ledger.request_routes,
        )
