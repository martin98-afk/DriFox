"""IM 只持久化路由和宿主会话索引。正文、工具调用和模型配置属于宿主。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import Any, Callable
from uuid import uuid4
from weakref import finalize

from loguru import logger

from drifox_zero.sdk import MessageEvent, get_gateway_data_dir

from . import receipts


@dataclass
class GatewaySession:
    """网关路由。session_id 是宿主校验 background_owner 所用的稳定路由 ID。"""

    session_id: str
    platform: str
    user_id: str
    chat_id: str
    chat_type: str = "dm"
    user_name: str = ""
    created_at: datetime = field(default_factory=datetime.now)
    last_active: datetime = field(default_factory=datetime.now)
    message_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    account_key: str = field(default="", repr=False)

    @property
    def display_name(self) -> str:
        platform = getattr(self.platform, "value", self.platform)
        name = self.user_name or f"{self.user_id[:8]}..."
        return f"{name} ({platform})"


class RouteStorageError(ValueError):
    """可直接向平台报告的错误，不暴露路径和路由内容。"""


def _index_key(platform: str, chat_type: str, user_id: str, chat_id: str, account_key: str = ""):
    # 仅在索引内部扩展平台命名空间，旧宿主不会把新账号的路由认成旧无账号路由。
    if "\x1f" in platform:
        raise ValueError("无效平台标识")
    # 分列区分群和私聊，避免用户 ID 恰为 group:<群号> 时串线。
    peer = chat_id if chat_type == "group" else user_id
    if not platform or not peer or chat_type not in ("dm", "group"):
        raise ValueError("平台消息缺少有效的聊天标识")
    return (f"{platform}\x1f{account_key}" if account_key else platform), chat_type, peer


def _insert(db, route: GatewaySession):
    key = _index_key(route.platform, route.chat_type, route.user_id, route.chat_id, route.account_key)
    db.execute(
        """INSERT INTO routes
           (route_id, platform, chat_type, peer, user_id, chat_id, user_name, created_at, last_active,
            message_count, current_sid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            route.session_id, *key, route.user_id, route.chat_id, route.user_name,
            route.created_at.isoformat(), route.last_active.isoformat(), route.message_count,
            route.metadata.get("chat_session_id", ""),
        ),
    )
    db.executemany(
        "INSERT INTO bindings(route_id, sid, project) VALUES (?, ?, ?)",
        ((route.session_id, sid, project) for sid, project in route.metadata.get("sessions", {}).items()),
    )


def _initialize(db, legacy: Path):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 1:
        return
    if version:
        raise RouteStorageError("网关会话索引版本过高，请升级 DriFox")
    db.execute(
        """CREATE TABLE routes (
            route_id TEXT PRIMARY KEY, platform TEXT NOT NULL, chat_type TEXT NOT NULL, peer TEXT NOT NULL,
            user_id TEXT NOT NULL, chat_id TEXT NOT NULL, user_name TEXT NOT NULL,
            created_at TEXT NOT NULL, last_active TEXT NOT NULL, message_count INTEGER NOT NULL,
            current_sid TEXT NOT NULL, UNIQUE(platform, chat_type, peer))"""
    )
    db.execute(
        """CREATE TABLE bindings (
            seq INTEGER PRIMARY KEY, route_id TEXT NOT NULL REFERENCES routes(route_id) ON DELETE CASCADE,
            sid TEXT NOT NULL, project TEXT NOT NULL, UNIQUE(route_id, sid))"""
    )
    # 版本号和导入同事务提交。旧文件原样留存，删除最后一条路由也不会二次导入。
    if legacy.exists():
        records = json.loads(legacy.read_text(encoding="utf-8"))
        if not isinstance(records, dict):
            raise ValueError("旧网关索引格式错误")
        # 旧版按文件顺序建索引，同一个聊天最后一条生效。不能把不同 owner 的历史合并。
        active = {}
        for route_id, item in records.items():
            meta = item.get("metadata") or {}
            current = meta.get("chat_session_id", "")
            saved = dict(meta.get("sessions", {}))
            if current:
                saved.setdefault(current, "")
            now = datetime.now().isoformat()
            route = GatewaySession(
                session_id=route_id,
                platform=item["platform"],
                user_id=item["user_id"],
                chat_id=item["chat_id"],
                chat_type=item.get("chat_type") or "dm",
                user_name=item.get("user_name") or "",
                created_at=datetime.fromisoformat(item.get("created_at", now)),
                last_active=datetime.fromisoformat(item.get("last_active", now)),
                message_count=int(item.get("message_count", 0)),
                metadata={"chat_session_id": current, "sessions": saved},
            )
            key = _index_key(route.platform, route.chat_type, route.user_id, route.chat_id)
            active[key] = route
        for route in active.values():
            _insert(db, route)
        logger.info("[GatewaySession] 旧索引共 {} 条，恢复 {} 条有效路由", len(records), len(active))
    db.execute("PRAGMA user_version = 1")


class GatewaySessionManager:
    """平台线程更新活跃信息，宿主线程切换绑定。提交成功后再发布到内存。"""

    def __init__(self, data_dir: Path | None = None):
        root = data_dir if data_dir is not None else get_gateway_data_dir()
        self.data_dir = root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._sessions: dict[str, GatewaySession] = {}
        self._session_index: dict[tuple[str, str, str], str] = {}
        self._on_create_session: Callable[[GatewaySession], None] | None = None
        # 同一把锁串行化平台线程与宿主线程，WAL 避免每条消息反复建连、创建和删除回滚日志。
        self._db = sqlite3.connect(root / "routes.sqlite3", timeout=0.25, check_same_thread=False)
        self._close = finalize(self, self._db.close)
        try:
            self._db.execute("PRAGMA journal_mode = WAL")
            self._db.execute("PRAGMA synchronous = FULL")
            self._db.execute("PRAGMA foreign_keys = ON")
            self._load(root / "sessions.json")
            self.receipts = receipts.Receipts(self._locked_transaction, root)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._close()

    def _load(self, legacy: Path) -> None:
        with self._transaction() as db:
            _initialize(db, legacy)
            receipts.initialize(db)
            db.row_factory = sqlite3.Row
            for row in db.execute("SELECT * FROM routes"):
                platform, _, account = row["platform"].partition("\x1f")
                route = GatewaySession(
                    account_key=account,
                    session_id=row["route_id"],
                    platform=platform,
                    user_id=row["user_id"],
                    chat_id=row["chat_id"],
                    chat_type=row["chat_type"],
                    user_name=row["user_name"],
                    created_at=datetime.fromisoformat(row["created_at"]),
                    last_active=datetime.fromisoformat(row["last_active"]),
                    message_count=row["message_count"],
                )
                if row["current_sid"]:
                    route.metadata["chat_session_id"] = row["current_sid"]
                self._sessions[route.session_id] = route
                self._session_index[row["platform"], route.chat_type, row["peer"]] = route.session_id
            for route_id, sid, project in db.execute("SELECT route_id, sid, project FROM bindings ORDER BY seq"):
                self._sessions[route_id].metadata.setdefault("sessions", {})[sid] = project

    @contextmanager
    def _transaction(self):
        try:
            with self._db as db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        except sqlite3.Error as exc:
            logger.error("[GatewaySession] 路由索引读写失败: {}", exc)
            raise RouteStorageError("网关会话索引读写失败，请检查存储后重试") from exc

    @contextmanager
    def _locked_transaction(self):
        with self._lock, self._transaction() as db:
            yield db

    def reconcile(self, route, headers):
        """归档时解除当前选择，保留历史位置，恢复后能按原编号切回。"""
        with self._lock:
            saved = route.metadata.get("sessions", {})
            sid = route.metadata.get("chat_session_id")
            changes = {s: h["project"] for s, h in headers.items() if s in saved and saved[s] != h["project"]}
            missing = sid and sid not in headers
            if not missing and not changes:
                return
            with self._transaction() as db:
                db.executemany(
                    "UPDATE bindings SET project=? WHERE route_id=? AND sid=?",
                    [(p, route.session_id, s) for s, p in changes.items()],
                )
                if missing:
                    db.execute("UPDATE routes SET current_sid='' WHERE route_id=?", (route.session_id,))
            route.metadata = {**route.metadata, "sessions": {**saved, **changes}}
            if missing:
                route.metadata.pop("chat_session_id", None)

    def bind(self, route: GatewaySession, session_id: str, project: str, *, receipt=None) -> None:
        with self._lock:
            if self._sessions.get(route.session_id) is not route or not session_id:
                raise ValueError("平台会话已失效")
            with self._transaction() as db:
                # UPSERT 保留首次绑定的序号，切换后 /session #编号 不漂移。
                db.execute(
                    """INSERT INTO bindings(route_id, sid, project) VALUES (?, ?, ?)
                       ON CONFLICT(route_id, sid) DO UPDATE SET project=excluded.project""",
                    (route.session_id, session_id, project),
                )
                db.execute("UPDATE routes SET current_sid=? WHERE route_id=?", (session_id, route.session_id))
                # 仅创建第一个宿主会话的普通入站请求可延续此前排队的消息。
                # 与绑定同事务落盘，不能在 bind 与 begin 之间崩溃后误判为切换会话。
                if receipt and not route.metadata.get("sessions") and not route.metadata.get("chat_session_id"):
                    receipt.adopt_initial_binding(db, route.session_id, session_id)
            saved = {**route.metadata.get("sessions", {}), session_id: project}
            route.metadata = {"sessions": saved, "chat_session_id": session_id}

    def get_or_create_session(self, event: MessageEvent) -> GatewaySession:
        route = self._receive(event, None)
        assert route is not None
        return route

    def accept(self, event: MessageEvent):
        receipt = receipts.Receipt(self.receipts)
        try:
            return self._receive(event, receipt), receipt
        except Exception:
            self.receipts.inbox.discard(receipt.key)
            raise

    def recover(self, platform, account_key):
        with self._lock:
            keys = list(self.receipts.backlog.items())
        for key, route_id in keys:
            with self._lock:
                route = self._sessions.get(route_id)
                if not route or (route.platform, route.account_key) != (platform, account_key):
                    continue
                restored = self.receipts.restore(route, key)
                self.receipts.backlog.pop(key, None)
            if restored:
                event, receipt = restored
                yield event, route, receipt

    def _receive(self, event: MessageEvent, receipt) -> GatewaySession | None:
        platform = getattr(event.platform, "value", event.platform)
        chat_type = event.chat_type or "dm"
        account = event.metadata.get("account_key", "")
        key = _index_key(platform, chat_type, event.user_id, event.chat_id, account)
        with self._lock:
            route_id = self._session_index.get(key)
            now = datetime.now()
            if route_id is not None:
                route = self._sessions[route_id]
                # 私聊的投递地址可能更新；群聊不能随发言人变更归属。
                chat_id = event.chat_id or route.chat_id
                name = (event.user_name or route.user_name) if chat_type == "dm" else route.user_name
                with self._transaction() as db:
                    if receipt and not self.receipts.accept(db, route_id, event, receipt.key):
                        return None
                    updated = db.execute(
                        """UPDATE routes SET last_active=?, message_count=message_count+1, chat_id=?, user_name=?
                           WHERE route_id=?""",
                        (now.isoformat(), chat_id, name, route_id),
                    )
                    if not updated.rowcount:
                        raise RouteStorageError("平台会话已失效")
                route.last_active = now
                route.message_count += 1
                route.chat_id = chat_id
                route.user_name = name
                return route

            route = GatewaySession(
                session_id=uuid4().hex[:16],
                account_key=account,
                platform=platform,
                user_id=event.user_id,
                chat_id=event.chat_id,
                chat_type=chat_type,
                user_name=event.user_name or "",
                created_at=now,
                last_active=now,
                message_count=1,
            )
            with self._transaction() as db:
                _insert(db, route)
                if receipt:
                    self.receipts.accept(db, route.session_id, event, receipt.key)
            self._sessions[route.session_id] = route
            self._session_index[key] = route.session_id
            if self._on_create_session:
                try:
                    self._on_create_session(route)
                except Exception:
                    logger.exception("[GatewaySession] 创建回调失败")
            return route

    def get_session(self, session_id: str) -> GatewaySession | None:
        with self._lock:
            return self._sessions.get(session_id)

    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            route = self._sessions.get(session_id)
            if route is None:
                return False
            with self._transaction() as db:
                pending = db.execute("SELECT id FROM receipts WHERE route_id=? AND state='received'", (session_id,)).fetchall()
                db.execute("DELETE FROM routes WHERE route_id=?", (session_id,))
            for row in pending:
                self.receipts.inbox.discard(row["id"])
                self.receipts.backlog.pop(row["id"], None)
            del self._sessions[session_id]
            key = _index_key(route.platform, route.chat_type, route.user_id, route.chat_id, route.account_key)
            del self._session_index[key]
            return True

    def list_sessions(self, platform: str | None = None) -> list[GatewaySession]:
        with self._lock:
            routes = (s for s in self._sessions.values() if not platform or s.platform == platform)
            return sorted(routes, key=lambda s: s.last_active, reverse=True)

    @property
    def session_count(self) -> int:
        with self._lock:
            return len(self._sessions)
