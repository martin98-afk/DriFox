# -*- coding: utf-8 -*-
"""
会话存储层 - 基于 SQLite 的持久化存储

使用仓储模式重构，将职责分离到子模块：
- SessionRepository: 会话 CRUD
- MemoryRepository: 记忆 CRUD
- FileOperationRepository: 文件操作记录 CRUD

解决 issue #374：会话记录存储架构存在高风险
- 原子性写入
- 并发支持
- 损坏隔离
"""

import os
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

from .file_operation_repository import FileOperationRepository
from .input_history_repo import InputHistoryRepository
from .project_workdir_repository import ProjectWorkdirRepository

# 导入子模块
from .session_repository import SessionRepository, extract_first_user_question
from .subagent_log_repository import SubAgentLogRepository
from ..dependencies import base_paths
from ..utils.db_manager import DatabaseManager


class _SearchBackfill:
    """每个库最多一个临时回填线程。队列仅保存会话 ID，退出后由库内的待办恢复。"""

    def __init__(self, path: str, stop: threading.Event):
        self._path = path
        self._stop = stop
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._running = False

    def schedule(self, sid: str) -> None:
        with self._lock:
            if self._stop.is_set():
                return
            self._pending.add(sid)
            if not self._running:
                threading.Thread(target=self._run, name="SessionStore-search", daemon=True).start()
                self._running = True

    def _run(self) -> None:
        from contextlib import closing

        from .message_log import backfill_session

        while True:
            with self._lock:
                if not self._pending or self._stop.is_set():
                    self._running = False
                    return
                sid = self._pending.pop()
            try:
                uri = Path(self._path).resolve().as_uri() + "?mode=rw"
                with closing(sqlite3.connect(uri, uri=True)) as conn:
                    conn.set_progress_handler(lambda: int(self._stop.is_set()), 10000)
                    backfill_session(conn, sid, self._stop)
            except Exception as exc:
                if not self._stop.is_set():
                    logger.warning(f"[SessionStore] 索引回填失败，保留原文搜索: {exc}")


class SessionStore:
    """SQLite 会话存储层，提供原子性持久化（单例模式）"""

    TABLE_NAME = "sessions"
    DB_FILENAME = "sessions.db"
    _CLEAN_SHUTDOWN_FLAG = "clean_shutdown.flag"

    _instance: Optional["SessionStore"] = None
    _instance_lock = threading.RLock()

    def __new__(cls, db_dir: str | None = None):
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
            return cls._instance

    @classmethod
    def get_instance(cls, db_dir: str | None = None) -> "SessionStore":
        """并发调用只打开一次，失败或已关闭后可重试。"""
        with cls._instance_lock:
            if cls._instance is not None and cls._instance.is_initialized:
                return cls._instance
            return cls(db_dir if db_dir is not None else str(base_paths.get_app_data_dir()))

    def __init__(self, db_dir: str):
        with self._instance_lock:
            if not self.is_initialized:
                self._open(db_dir)

    def _open(self, db_dir: str) -> None:
        from ..dependencies import require_local

        require_local()
        self._db_dir = db_dir
        self._workdirs = None
        self._db_path = str(Path(db_dir) / self.DB_FILENAME)
        self._db: Optional[DatabaseManager] = None
        self._local = threading.local()
        self._maintenance_stop = threading.Event()
        self._subagent_cleanup: threading.Thread | None = None
        # 打开时就消费旧标记。极快退出时，维护线程可能还没开始，不能误删新标记。
        self._previous_clean_shutdown = False
        try:
            (Path(db_dir) / self._CLEAN_SHUTDOWN_FLAG).unlink()
            self._previous_clean_shutdown = True
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning(f"[SessionStore] 无法清除上次退出标记: {exc}")
        self._initialized = False

        # 初始化子模块（将在 _init_schema 中完成）
        self._session_repo: Optional[SessionRepository] = None
        self._file_op_repo: Optional[FileOperationRepository] = None
        self._subagent_log_repo: Optional[SubAgentLogRepository] = None
        self._input_history_repo: Optional[InputHistoryRepository] = None
        self._init_schema()

    @classmethod
    def mark_clean_shutdown(cls, *, write_marker=True) -> bool:
        """同步提交；仅获准最终收尾的调用者可写正常退出标记。"""
        from ..utils.history_manager import flush_history_for_exit, pending_history_for_exit

        instance = cls._instance
        if instance is None or not instance.is_initialized:
            return flush_history_for_exit()
        instance._maintenance_stop.set()
        # 最后一次提交有自己的重试间隔，不能再为每条待写记录叠加 5s busy_timeout。
        with instance._db._write_lock:
            conn = instance._db._conn
            timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            conn.execute("PRAGMA busy_timeout=0")
        try:
            return instance._finish_session_writes(flush_history_for_exit, pending_history_for_exit, write_marker=write_marker)
        finally:
            with instance._db._write_lock:
                conn.execute(f"PRAGMA busy_timeout={timeout}")

    def _finish_session_writes(self, flush_history, pending_history, *, write_marker=True) -> bool:
        import time

        for delay in (0, 0.05, 0.15):
            if delay:
                time.sleep(delay)
            try:
                if not flush_history():
                    continue
                if self._db.flush():
                    break
            except Exception:
                logger.exception("[SessionStore] 退出时保存会话失败")
        else:
            logger.error("[SessionStore] 会话仍未提交，保留下次启动的完整性检查")
            if pending := pending_history(self):
                self._backup_pending(pending)
            return False

        if not write_marker:
            return True
        try:
            flag_path = Path(self._db_dir) / self._CLEAN_SHUTDOWN_FLAG
            flag_path.write_text("1", encoding="utf-8")
        except OSError as exc:
            logger.warning(f"[SessionStore] 写入正常退出标记失败: {exc}")
        return True

    def _backup_pending(self, failed: dict) -> None:
        """数据库持续忙时，独立保存未提交内容。正常退出不创建额外文件。"""
        import tempfile

        from .serde import serialize

        directory = Path(self._db_dir) / "pending-sessions"
        for sid, (record, parts) in failed.items():
            try:
                directory.mkdir(mode=0o700, exist_ok=True)
                payload = {"session_id": sid, "record": record, "parts": parts}
                try:
                    payload["version"] = self._session_repo.exit_version(sid)
                except sqlite3.Error:
                    # 连读取都受阻时仍保留原始内容。无法核对版本的文件不能自动覆盖历史。
                    payload["version"] = None
                data = serialize(payload)
                with tempfile.NamedTemporaryFile(dir=directory, delete=False) as file:
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
                path = Path(file.name)
                if payload["version"] is None:
                    path.replace(path.with_suffix(".conflict"))
                    logger.error(f"[SessionStore] 读取会话版本失败，已暂存 {sid} 供核对")
                else:
                    path.replace(path.with_suffix(".pending"))
                    logger.warning(f"[SessionStore] 已暂存未提交会话 {sid}，下次启动自动补交")
            except Exception:
                logger.exception(f"[SessionStore] 无法暂存会话 {sid}")

    def _recover_pending(self) -> None:
        from .serde import deserialize

        directory = Path(self._db_dir) / "pending-sessions"
        if not directory.is_dir():
            return
        for path in directory.glob("*.pending"):
            try:
                if self._session_repo.restore_pending(deserialize(path.read_bytes())):
                    path.unlink()
                else:
                    # 另一个实例可能已保存了后续消息，保留原文件供核对，禁止覆盖。
                    path.rename(path.with_suffix(".conflict"))
                    logger.warning(f"[SessionStore] 恢复时会话已变更，保留冲突副本 {path.stem}")
            except Exception:
                logger.exception(f"[SessionStore] 会话补交失败，保留恢复文件 {path.name}")

    def _exec(self, conn: Optional[sqlite3.Connection], sql: str, params: tuple = ()) -> Tuple[bool, Any]:
        """在指定连接执行 SQL，返回 (success, result)；conn=None 时用主连接

        后台维护线程传独立连接（非 DatabaseManager 共享连接），避免与主线程
        close() 并发操作同一连接导致 C 层崩溃；统一返回 (bool, result) 接口。
        """
        if conn is None:
            return self._db.execute_sql(sql, params)
        try:
            cursor = conn.execute(sql, params)
            rows = cursor.fetchall()
            return True, [dict(row) for row in rows] if rows else []
        except Exception as e:
            return False, str(e)

    def _check_and_repair_database(self, conn: Optional[sqlite3.Connection] = None):
        """检查并修复损坏的 SQLite 数据库

        PyInstaller 打包后运行时可能遇到数据库损坏问题：
        1. WAL 文件与主数据库文件不同步
        2. 数据库文件被不完整地复制或更新
        3. 并发写入导致文件锁定冲突

        在线检查点使用 PASSIVE，避免等待其他连接或删除正在使用的日志。

        优化：如果上次正常关闭，跳过耗时较长的 PRAGMA integrity_check
        """
        if conn is None and (not self._db or not self._db.is_connected):
            logger.warning("[SessionStore] 数据库未连接，跳过检查")
            return

        try:
            # 检查 WAL 模式
            success, result = self._exec(conn, "PRAGMA journal_mode")
            if not success:
                logger.warning("[SessionStore] 无法读取 journal_mode")
                return
            journal_mode = list(result[0].values())[0] if result else "unknown"

            if journal_mode == "wal":
                self._exec(conn, "PRAGMA wal_checkpoint(PASSIVE)")

            # 正常关闭后跳过完整行检查（PRAGMA integrity_check 在数据库较大时较慢）
            if self._previous_clean_shutdown:
                logger.debug("[SessionStore] 上次正常关闭，跳过完整性检查")
                return

            # 尝试执行完整性检查
            try:
                success, result = self._exec(conn, "PRAGMA integrity_check")
                if success and result:
                    check_result = list(result[0].values())[0] if isinstance(result[0], dict) else str(result[0])
                    if check_result != "ok":
                        logger.warning(f"[SessionStore] 数据库完整性检查失败: {check_result}")
                        self._repair_database(conn)
                    else:
                        logger.debug("[SessionStore] 数据库完整性检查通过")
            except Exception as e:
                logger.warning(f"[SessionStore] 完整性检查异常: {e}")

        except Exception as e:
            logger.warning(f"[SessionStore] 数据库检查异常（继续初始化）: {e}")

    def _repair_database(self, conn: Optional[sqlite3.Connection] = None):
        """尝试修复损坏的数据库"""
        try:
            # 切换为 DELETE 模式并执行 VACUUM
            self._exec(conn, "PRAGMA journal_mode=DELETE")
            self._exec(conn, "VACUUM")
            logger.info("[SessionStore] 数据库修复成功")
        except Exception as e:
            logger.error(f"[SessionStore] 数据库修复失败: {e}")

    def _check_auto_vacuum_status(self, conn: Optional[sqlite3.Connection] = None):
        """检测 auto_vacuum=INCREMENTAL 是否对当前数据库真正生效

        SQLite 限制: 已存在的数据库必须先 VACUUM 一次, INCREMENTAL 模式才会真正
        开始跟踪历史 freelist. 如果未生效, 启动时打印一次性提示, 引导用户跑一次
        VACUUM (例如执行 .drifox/_vacuum.py 脚本).
        """
        if conn is None and (not self._db or not self._db.is_connected):
            return
        try:
            success, result = self._exec(conn, "PRAGMA auto_vacuum")
            if not success or not result:
                return
            current = list(result[0].values())[0] if isinstance(result[0], dict) else str(result[0])
            # SQLite PRAGMA auto_vacuum 返回整数: 0=NONE, 1=FULL, 2=INCREMENTAL
            # Python sqlite3 driver 可能返回 int 2 而非字符串 'incremental'
            if str(current).lower() == "incremental" or current == 2:
                # 检查 freelist 是否还有很多 (> 50MB 提示用户首次 VACUUM)
                success2, result2 = self._exec(conn, "PRAGMA freelist_count")
                if success2 and result2:
                    freelist = list(result2[0].values())[0] if isinstance(result2[0], dict) else 0
                    page_size = 4096
                    success3, result3 = self._exec(conn, "PRAGMA page_size")
                    if success3 and result3:
                        page_size = list(result3[0].values())[0] or 4096
                    freelist_mb = freelist * page_size / 1024 / 1024
                    if freelist_mb > 50:
                        logger.warning(
                            f"[SessionStore] auto_vacuum=INCREMENTAL 已启用, "
                            f"但历史 freelist 累积 {freelist_mb:.0f}MB 尚未进入回收队列. "
                            f"建议关闭软件后执行一次 VACUUM 启用 (例如: python .drifox/_vacuum.py)"
                        )
                    else:
                        logger.info(f"[SessionStore] auto_vacuum=INCREMENTAL 已生效, 当前 freelist={freelist_mb:.1f}MB")
            else:
                logger.warning(
                    f"[SessionStore] auto_vacuum={current} (期望 incremental). "
                    f"INCREMENTAL 模式未生效, 不会自动回收空闲页."
                )
        except Exception as e:
            logger.debug(f"[SessionStore] auto_vacuum 状态检测失败: {e}")

    def _start_background_maintenance(self):
        """每次打开独立捕获路径和停止信号，避免重开后旧线程处理新库。"""
        threading.Thread(
            target=self._background_maintenance,
            kwargs={"stop": self._maintenance_stop, "path": self._db_path},
            name="SessionStore-maintenance",
            daemon=True,
        ).start()

    def _background_maintenance(self, _file_auto_vacuum=None, *, stop=None, path=None):
        """独立连接执行可中断维护，旧库沿用已有的页大小及回收模式。"""
        from contextlib import closing

        from .message_log import drain_pending_search

        stop = stop or self._maintenance_stop
        if stop.is_set():
            return
        try:
            uri = Path(path or self._db_path).resolve().as_uri() + "?mode=rw"
            with closing(sqlite3.connect(uri, uri=True)) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA synchronous=FULL")
                conn.set_progress_handler(lambda: int(stop.is_set()), 10000)
                self._check_and_repair_database(conn)
                if stop.is_set():
                    return
                self._check_auto_vacuum_status(conn)
                self._clean_empty_sessions(conn, stop)
                self._backfill_sessions(conn, stop)
                if not stop.is_set():
                    drain_pending_search(conn, stop)
                # 旧的退出维护放到可中断的独立连接，避免占用最后一次会话提交。
                if not stop.is_set() and conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2:
                    for _ in range(3):
                        if stop.is_set() or not conn.execute("PRAGMA freelist_count").fetchone()[0]:
                            break
                        conn.execute("PRAGMA incremental_vacuum(1000)").fetchall()
        except Exception as exc:
            if not stop.is_set():
                logger.warning(f"[SessionStore] 后台维护异常（下次启动继续）: {exc}")

    @staticmethod
    def _clean_empty_sessions(conn: sqlite3.Connection, stop: threading.Event) -> None:
        """只清理无状态空行。未发言的团队成员、IM 绑定及用户显式保留的会话也有独立状态。"""
        from .serde import serialize

        empty = serialize([])
        state = serialize({})
        params = (len(empty), empty, state, state)
        condition = """length(messages) <= ? AND messages IN ('[]', x'5B5D', ?)
            AND (compaction_state IS NULL OR compaction_state IN ('{}', x'7B7D', ?))
            AND (compaction_cache IS NULL OR compaction_cache IN ('{}', x'7B7D', ?))
            AND COALESCE(metadata, '') IN ('', '{}')
            AND COALESCE(team_run_id, '') = ''
            AND COALESCE(pinned, 0) = 0 AND COALESCE(user_edited_title, 0) = 0"""
        after = 0
        while not stop.is_set():
            rows = conn.execute(
                f"SELECT rowid FROM sessions WHERE rowid>? AND {condition} ORDER BY rowid LIMIT 64",
                (after, *params),
            ).fetchall()
            if not rows:
                return
            after = rows[-1][0]
            with conn:
                conn.executemany(f"DELETE FROM sessions WHERE rowid=? AND {condition}", ((r[0], *params) for r in rows))

    @staticmethod
    def _prepare_backfill(conn: sqlite3.Connection, sid: str, recompress: bool) -> tuple | None:
        """逐会话计算，解码和压缩都不占用 SQLite 写锁。"""
        from . import message_log
        from .serde import deserialize, serialize
        from .session_repository import extract_last_user_ts, extract_last_user_ts_from_log

        row = conn.execute(
            "SELECT messages, team_run_id, first_user_msg, first_user_ts, last_user_ts "
            "FROM sessions WHERE session_id=?",
            (sid,),
        ).fetchone()
        if not row or not row[0]:
            return None
        raw, team, first, stamp, last = row
        head = message_log.revision(raw)
        first_ts = question = last_ts = ""
        replacement = raw
        if head:
            if not last:
                last_ts = extract_last_user_ts_from_log(conn, sid, head)
            if team and (not first or not stamp):
                for key in message_log.replay(conn, sid, head):
                    body = conn.execute(
                        "SELECT body FROM session_message_objects WHERE session_id=? AND digest=?", (sid, key)
                    ).fetchone()
                    if body:
                        first_ts, question = extract_first_user_question([deserialize(body[0])])
                        if question:
                            break
        else:
            messages = deserialize(raw)
            if team and (not first or not stamp):
                first_ts, question = extract_first_user_question(messages)
            if not last:
                last_ts = extract_last_user_ts(messages)
            if recompress and isinstance(raw, bytes):
                packed = serialize(messages, level=19)
                if len(packed) < len(raw):
                    replacement = packed
        if replacement == raw and not (question or first_ts or last_ts):
            return None
        return replacement, question, first_ts, last_ts, sid, raw, team

    def _backfill_sessions(self, conn: sqlite3.Connection, stop: threading.Event) -> None:
        """只遍历剩余任务。写回前核验快照，任务与结果原子提交。"""
        after = ""
        while not stop.is_set():
            jobs = conn.execute(
                "SELECT session_id, recompress FROM session_maintenance_pending WHERE session_id>? "
                "ORDER BY session_id LIMIT 64",
                (after,),
            ).fetchall()
            if not jobs:
                return
            for sid, recompress in jobs:
                after = sid
                if stop.is_set():
                    return
                try:
                    params = self._prepare_backfill(conn, sid, recompress)
                except sqlite3.Error:
                    raise
                except Exception as exc:
                    logger.warning(f"[SessionStore] 会话 {sid} 回填失败，保留待办: {exc}")
                    continue
                if stop.is_set():
                    return
                with conn:
                    if params:
                        conn.execute(
                            """UPDATE sessions SET messages=?,
                               first_user_msg=coalesce(nullif(first_user_msg,''),?),
                               first_user_ts=coalesce(nullif(first_user_ts,''),?),
                               last_user_ts=coalesce(nullif(last_user_ts,''),?)
                               WHERE session_id=? AND messages=? AND team_run_id IS ?""",
                            params,
                        )
                    conn.execute("DELETE FROM session_maintenance_pending WHERE session_id=?", (sid,))

    _LOG_COMPACT_VERSION = 3

    def _compact_message_log_once(self, conn: sqlite3.Connection) -> None:
        """在仓储开放前完成日志重编号。版本号与旧正文待办一起提交。"""
        from . import message_log

        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version >= self._LOG_COMPACT_VERSION:
            return
        if version < 1:
            ids = conn.execute("SELECT DISTINCT session_id FROM session_message_events").fetchall()
            for (sid,) in ids:
                try:
                    with conn:
                        conn.execute("BEGIN IMMEDIATE")
                        row = conn.execute("SELECT messages FROM sessions WHERE session_id=?", (sid,)).fetchone()
                        if row and (head := message_log.revision(row[0])):
                            message_log.compact_session(conn, sid, head, keep=4)
                except ValueError as exc:
                    logger.warning(f"[SessionStore] 跳过损坏日志 {sid}: {exc}")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if version < 2:
                conn.execute("INSERT OR REPLACE INTO session_maintenance_pending SELECT session_id, 1 FROM sessions")
                conn.execute("DELETE FROM file_operations WHERE session_id NOT IN (SELECT session_id FROM sessions)")
            conn.execute(f"PRAGMA user_version={self._LOG_COMPACT_VERSION}")

    def compact_database(self, max_pages: int = 1000) -> bool:
        """增量回收空闲页 (PRAGMA incremental_vacuum)

        适合空闲时调用, 每次最多回收 max_pages 页 (默认 1000 页 ≈ 4MB).
        比 VACUUM 友好的地方: 分批执行, 不会长时间阻塞数据库.

        Returns:
            bool: 是否成功执行 (auto_vacuum 未启用时返回 False)
        """
        if not self._db or not self._db.is_connected:
            return False
        try:
            # 先检查 auto_vacuum 模式
            success, result = self._db.execute_sql("PRAGMA auto_vacuum")
            if not success or not result:
                return False
            current = list(result[0].values())[0] if isinstance(result[0], dict) else "none"
            if current != "incremental":
                logger.debug(f"[SessionStore] auto_vacuum={current}, 跳过 incremental_vacuum")
                return False

            self._db.execute_sql(f"PRAGMA incremental_vacuum({max_pages})")
            # 回收后查询实际归还了多少
            success2, result2 = self._db.execute_sql("PRAGMA freelist_count")
            if success2 and result2:
                remaining = list(result2[0].values())[0] if isinstance(result2[0], dict) else 0
                logger.info(
                    f"[SessionStore] 增量回收完成 (本批 {max_pages} 页), "
                    f"剩余 freelist={remaining} 页 (≈{remaining * 4 / 1024:.1f}MB)"
                )
            return True
        except Exception as e:
            logger.warning(f"[SessionStore] 增量回收失败: {e}")
            return False

    def _init_schema(self):
        """初始化数据库和表结构"""
        if self._initialized:
            return

        with self._instance_lock:
            try:
                # 确保数据库目录存在（新用户首次运行场景）
                os.makedirs(self._db_dir, exist_ok=True)
                # 使用 DatabaseManager（单例模式）
                self._db = DatabaseManager()
                self._db.connect(self._db_path)
                conn = self._db._conn
                if conn is None:
                    raise RuntimeError("会话数据库连接失败")

                # 只对空库设置页大小和自动回收模式，存量数据库保持文件布局。
                if not conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    conn.execute("PRAGMA journal_mode=DELETE")
                    conn.execute("PRAGMA page_size=65536")
                    conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
                    conn.execute("VACUUM")
                if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                    raise RuntimeError("无法启用会话数据库 WAL")
                conn.execute("PRAGMA synchronous=FULL")
                # 页缓存 15.6MB（负值单位 KB）。原 64MB 热查询收益无感知差异，
                # 大库省约 29MB 真驻留；与 db_manager.py 的 cache_size=-16000
                # 保持一致（本连接后设覆盖，两处必须同值）。
                self._db.execute_sql("PRAGMA cache_size=-16000")
                # 临时存储显式 FILE（与 db_manager.py 同口径）：实测 KB 级 temp
                # b-tree 与 MEMORY 无延迟差异；显式 FILE 防无 LIMIT 的全表排序
                # 把结果集堆进内存。
                self._db.execute_sql("PRAGMA temp_store=FILE")

                # 创建会话表
                ok, error = self._db.create_table(
                    self.TABLE_NAME,
                    [
                        {"name": "session_id", "type": "TEXT", "primary_key": True},
                        {"name": "title", "type": "TEXT"},
                        {"name": "messages", "type": "TEXT"},
                        {"name": "system_prompt", "type": "TEXT"},
                        {"name": "compaction_state", "type": "TEXT"},
                        {"name": "compaction_cache", "type": "TEXT"},
                        {"name": "message_count", "type": "INTEGER", "default": 0},
                        {"name": "project", "type": "TEXT", "default": "默认项目"},
                        {"name": "created_at", "type": "TEXT"},
                        {"name": "updated_at", "type": "TEXT"},
                        {"name": "worktree_path", "type": "TEXT", "default": ""},
                        {"name": "context_usage", "type": "INTEGER", "default": 0},
                        {"name": "last_api_prompt_tokens", "type": "INTEGER", "default": 0},
                        {"name": "last_api_message_count", "type": "INTEGER", "default": 0},
                        # 三态：1=来自 API usage / 0=本地估算 / NULL=未知（老记录）
                        {"name": "last_api_prompt_from_usage", "type": "INTEGER", "default": None},
                        {"name": "token_calibration", "type": "REAL", "default": 0},
                        {"name": "token_calibration_model", "type": "TEXT", "default": ""},
                        {"name": "team_run_id", "type": "TEXT", "default": ""},
                        {"name": "team_name", "type": "TEXT", "default": ""},
                        {"name": "agent_name", "type": "TEXT", "default": ""},
                        {"name": "team_members", "type": "TEXT", "default": ""},
                        {"name": "first_user_msg", "type": "TEXT", "default": ""},
                        {"name": "first_user_ts", "type": "TEXT", "default": ""},
                        {"name": "last_user_ts", "type": "TEXT", "default": ""},
                        {"name": "metadata", "type": "TEXT", "default": "{}"},
                    ],
                )
                if not ok:
                    raise RuntimeError(error)

                # 创建记忆表
                # （长期记忆系统已下线，记忆/经验由 assistant_hub 插件接管；
                #   不再新建 memories 表，存量表残留不读写）

                # 创建文件操作记录表
                ok, error = self._db.create_table(
                    "file_operations",
                    [
                        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                        {"name": "session_id", "type": "TEXT"},
                        {"name": "call_id", "type": "TEXT"},
                        {"name": "tool_name", "type": "TEXT"},
                        {"name": "file_path", "type": "TEXT"},
                        {"name": "backup_path", "type": "TEXT"},
                        {"name": "created_at", "type": "TEXT"},
                    ],
                )
                if not ok:
                    raise RuntimeError(error)

                # 创建子智能体日志表
                ok, error = self._db.create_table(
                    "sub_agent_logs",
                    [
                        {"name": "task_id", "type": "TEXT", "primary_key": True},
                        {"name": "agent_name", "type": "TEXT"},
                        {"name": "task_description", "type": "TEXT"},
                        {"name": "status", "type": "TEXT"},
                        {"name": "result", "type": "TEXT"},
                        {"name": "error", "type": "TEXT"},
                        {"name": "logs", "type": "TEXT"},
                        {"name": "summary", "type": "TEXT"},
                        {"name": "created_at", "type": "TEXT"},
                        {"name": "updated_at", "type": "TEXT"},
                    ],
                )
                if not ok:
                    raise RuntimeError(error)

                # 创建输入历史表
                ok, error = self._db.create_table(
                    "input_history",
                    [
                        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                        {"name": "content", "type": "TEXT", "not_null": True},
                        {"name": "created_at", "type": "TEXT"},
                    ],
                )

                if not ok:
                    raise RuntimeError(error)
                from .message_log import initialize_message_log

                initialize_message_log(self._db)
                # 剥离字段已统一存 message_log 对象 extra（与 extras 表内容逐条一致）；
                # 旧库的 session_msg_extras 表删除以省空间
                self._db.execute_sql("DROP TABLE IF EXISTS session_msg_extras")

                # 迁移逻辑
                self._migrate_add_project_column()
                self._migrate_add_user_edited_title_column()
                self._migrate_add_worktree_path_column()
                self._migrate_add_preview_column()
                self._migrate_add_context_usage_column()
                self._migrate_add_api_context_columns()
                self._migrate_add_token_calibration_columns()
                self._migrate_add_team_columns()
                self._migrate_add_team_members_column()
                self._migrate_user_columns(conn)
                self._migrate_add_pinned_column()
                self._migrate_add_metadata_column()
                if not self._db.flush():
                    raise RuntimeError("无法提交会话结构升级")
                with self._db.atomic_write():
                    # 旧迁移函数兼容重复补列。开放仓储前确认实际结构，失败交给启动页重试。
                    conn.execute(
                        """SELECT session_id, title, messages, system_prompt, compaction_state, compaction_cache,
                            message_count, created_at, updated_at, project, user_edited_title, worktree_path,
                            preview, context_usage, last_api_prompt_tokens, last_api_message_count,
                            last_api_prompt_from_usage, token_calibration, token_calibration_model,
                            team_run_id, team_name, agent_name, team_members, pinned, metadata FROM sessions LIMIT 0"""
                    )
                    # 创建索引
                    conn.execute(f"CREATE INDEX IF NOT EXISTS idx_updated ON {self.TABLE_NAME}(updated_at DESC)")
                    # idx_project 与 idx_project_updated 前缀重复，删除旧库遗留索引
                    conn.execute("DROP INDEX IF EXISTS idx_project")
                    # 复合索引：get_all_lightweight 带 project 过滤时等值+排序一次命中，
                    # 消除单列索引二选一后再排序（#A2 诊断效率结论 2）
                    conn.execute(
                        f"CREATE INDEX IF NOT EXISTS idx_project_updated ON {self.TABLE_NAME}(project, updated_at DESC)"
                    )
                    # 复合索引：团队合并条目的首问候选按 team_run_id 过滤 + updated_at 排序。
                    # 缺此索引时该查询退化为全表 SCAN（实测 527MB/2607 行库单次 15.7ms，
                    # 122 个团队 run 的 N+1 合计 1779ms，历史卡片打开卡 544ms）；
                    # 建索引后同一循环 4.3ms。
                    conn.execute(
                        f"CREATE INDEX IF NOT EXISTS idx_team_run ON {self.TABLE_NAME}(team_run_id, updated_at DESC)"
                    )
                    # file_operations 表索引：(session_id, call_id) 已覆盖按 session_id 过滤，
                    # 旧版单列 idx_file_ops_session 是重复索引，删除以省空间/写入
                    conn.execute("DROP INDEX IF EXISTS idx_file_ops_session")
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_file_ops_call ON file_operations(session_id, call_id)"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_file_ops_backup ON file_operations(backup_path)"
                    )

                self._compact_message_log_once(conn)
                try:
                    _ps = self._db._conn.execute("PRAGMA page_size").fetchone()[0] or 4096
                    self._db._conn.execute(f"PRAGMA wal_autocheckpoint={max(64, 16 * 1024 * 1024 // _ps)}")
                except Exception:
                    pass
                # 初始化子模块
                search = _SearchBackfill(self._db_path, self._maintenance_stop)
                self._session_repo = SessionRepository(self._db, schedule_index=search.schedule)
                self._recover_pending()
                self._file_op_repo = FileOperationRepository(self._db)
                self._subagent_log_repo = SubAgentLogRepository(self._db)
                self._input_history_repo = InputHistoryRepository(self._db)
                conn.execute("SELECT attachments FROM input_history LIMIT 0")

                # 同步段完成：表结构/索引/迁移就绪，UI 即可使用
                self._initialized = True
                logger.info("[SessionStore] 初始化完成（仓储模式）")

                try:
                    self._start_background_maintenance()
                except RuntimeError:
                    logger.exception("[SessionStore] 后台维护线程未启动，下次打开继续")
            except Exception:
                logger.exception("[SessionStore] 初始化失败")
                self.close()

    def _migrate_add_project_column(self):
        """迁移：添加 project 列（如果不存在）"""
        if not self._db or not self._db.is_connected:
            return
        try:
            columns = self._db.get_table_info(self.TABLE_NAME)
            col_names = [c.get("name", "") for c in columns]
            if "project" not in col_names:
                logger.info("[SessionStore] 迁移：添加 project 列")
                self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN project TEXT DEFAULT '默认项目'")
                logger.info("[SessionStore] project 列迁移完成")
        except Exception as e:
            logger.warning(f"[SessionStore] project 列迁移失败(可能已存在): {e}")

    def _migrate_add_user_edited_title_column(self):
        """迁移：添加 user_edited_title 列（如果不存在）"""
        if not self._db or not self._db.is_connected:
            return
        try:
            columns = self._db.get_table_info(self.TABLE_NAME)
            col_names = [c.get("name", "") for c in columns]
            if "user_edited_title" not in col_names:
                logger.info("[SessionStore] 迁移：添加 user_edited_title 列")
                self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN user_edited_title INTEGER DEFAULT 0")
                logger.info("[SessionStore] user_edited_title 列迁移完成")
        except Exception as e:
            logger.warning(f"[SessionStore] user_edited_title 列迁移失败(可能已存在): {e}")

    def _migrate_add_worktree_path_column(self):
        """迁移：添加 worktree_path 列（如果不存在）"""
        if not self._db or not self._db.is_connected:
            return
        try:
            columns = self._db.get_table_info(self.TABLE_NAME)
            col_names = [c.get("name", "") for c in columns]
            if "worktree_path" not in col_names:
                logger.info("[SessionStore] 迁移：添加 worktree_path 列")
                self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN worktree_path TEXT DEFAULT ''")
                logger.info("[SessionStore] worktree_path 列迁移完成")
        except Exception as e:
            logger.warning(f"[SessionStore] worktree_path 列迁移失败(可能已存在): {e}")

    def _migrate_add_preview_column(self):
        """迁移：添加 preview 列（如果不存在）

        preview 存储会话预览文本（最后一条用户消息的前 50 字符），
        使历史列表加载时无需反序列化完整 messages JSON。
        """
        if not self._db or not self._db.is_connected:
            return
        try:
            columns = self._db.get_table_info(self.TABLE_NAME)
            col_names = [c.get("name", "") for c in columns]
            if "preview" not in col_names:
                logger.info("[SessionStore] 迁移：添加 preview 列")
                self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN preview TEXT DEFAULT ''")
                logger.info("[SessionStore] preview 列迁移完成")
        except Exception as e:
            logger.warning(f"[SessionStore] preview 列迁移失败(可能已存在): {e}")

    def _migrate_add_context_usage_column(self):
        """迁移：添加 context_usage 列（如果不存在）

        context_usage 存储会话消息的估算 token 总数，
        使图表插件可直接读取聚合值，无需反序列化 messages JSON 再估算。
        """
        if not self._db or not self._db.is_connected:
            return
        try:
            columns = self._db.get_table_info(self.TABLE_NAME)
            col_names = [c.get("name", "") for c in columns]
            if "context_usage" not in col_names:
                logger.info("[SessionStore] 迁移：添加 context_usage 列")
                self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN context_usage INTEGER DEFAULT 0")
                logger.info("[SessionStore] context_usage 列迁移完成")
        except Exception as e:
            logger.warning(f"[SessionStore] context_usage 列迁移失败(可能已存在): {e}")

    def _migrate_add_api_context_columns(self):
        """迁移：添加 last_api_prompt_tokens / last_api_message_count / last_api_prompt_from_usage 列

        持久化 API 返回的精确上下文占用值，供历史会话加载时校准显示。

        ⚠️ from_usage 列是后补的（此前只落 token 值与消息数，加载后无法判断
        prompt_tokens 是否来自真实 usage，只能退回本地重新估算 —— 表现为
        "历史会话明明有 API 精确值，加载后圆环却显示本地估算值"）。老行该列
        为 NULL = 未知，按"可用"处理（详见 ChatSession.last_api_prompt_from_usage）。
        """
        if not self._db or not self._db.is_connected:
            return
        for col in ("last_api_prompt_tokens", "last_api_message_count", "last_api_prompt_from_usage"):
            try:
                columns = self._db.get_table_info(self.TABLE_NAME)
                col_names = [c.get("name", "") for c in columns]
                if col not in col_names:
                    logger.info(f"[SessionStore] 迁移：添加 {col} 列")
                    self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN {col} INTEGER DEFAULT NULL")
            except Exception as e:
                logger.warning(f"[SessionStore] {col} 列迁移失败(可能已存在): {e}")

    def _migrate_add_token_calibration_columns(self):
        """迁移：添加 token_calibration / token_calibration_model 列

        持久化 API usage 自适应校准因子（本地估算 → 真实 token 的换算系数），
        使历史会话加载后即使没有新的 API 返回值，本地估算也能贴近真实量级，
        不再差出几倍（详见 token_estimator.blend_calibration）。
        """
        if not self._db or not self._db.is_connected:
            return
        for col, decl in (
            ("token_calibration", "REAL DEFAULT 0"),
            ("token_calibration_model", "TEXT DEFAULT ''"),
        ):
            try:
                columns = self._db.get_table_info(self.TABLE_NAME)
                col_names = [c.get("name", "") for c in columns]
                if col not in col_names:
                    logger.info(f"[SessionStore] 迁移：添加 {col} 列")
                    self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN {col} {decl}")
            except Exception as e:
                logger.warning(f"[SessionStore] {col} 列迁移失败(可能已存在): {e}")

    def _migrate_add_team_columns(self):
        """迁移：添加团队元数据列 team_run_id / team_name / agent_name（如果不存在）

        为团队会话一键恢复（方案 A）打基础：标识会话属于哪个团队运行、
        哪个团队名、由哪个 agent 角色产出。三列均为 TEXT 默认空串，
        老库 ALTER ADD COLUMN 非破坏性；非团队会话保持空串。
        """
        if not self._db or not self._db.is_connected:
            return
        for col in ("team_run_id", "team_name", "agent_name"):
            try:
                columns = self._db.get_table_info(self.TABLE_NAME)
                col_names = [c.get("name", "") for c in columns]
                if col not in col_names:
                    logger.info(f"[SessionStore] 迁移：添加 {col} 列")
                    self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN {col} TEXT DEFAULT ''")
                    logger.info(f"[SessionStore] {col} 列迁移完成")
            except Exception as e:
                logger.warning(f"[SessionStore] {col} 列迁移失败(可能已存在): {e}")

    def _migrate_add_team_members_column(self):
        """迁移：添加团队成员快照列 team_members（如果不存在）

        🛡️ F3（T2-P3 第 2 层）：恢复团队会话不依赖当前 team.json（历史 run 的
        team.json 会被新 run 覆盖），成员快照随会话落库。JSON 字符串（成员
        agent 列表），老库 ALTER ADD COLUMN 非破坏性；非团队会话保持空串。
        """
        if not self._db or not self._db.is_connected:
            return
        try:
            columns = self._db.get_table_info(self.TABLE_NAME)
            col_names = [c.get("name", "") for c in columns]
            if "team_members" not in col_names:
                logger.info("[SessionStore] 迁移：添加 team_members 列")
                self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN team_members TEXT DEFAULT ''")
                logger.info("[SessionStore] team_members 列迁移完成")
        except Exception as e:
            logger.warning(f"[SessionStore] team_members 列迁移失败(可能已存在): {e}")

    def _migrate_user_columns(self, conn: sqlite3.Connection) -> None:
        """补列与登记回填任务同时提交，进程中断后仍能从待办恢复。"""
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS session_maintenance_pending(
                       session_id TEXT PRIMARY KEY, recompress INTEGER NOT NULL DEFAULT 0
                   ) WITHOUT ROWID"""
            )
            existing = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
            missing = [name for name in ("first_user_msg", "first_user_ts", "last_user_ts") if name not in existing]
            for name in missing:
                conn.execute(f"ALTER TABLE sessions ADD COLUMN {name} TEXT DEFAULT ''")
            if missing:
                conn.execute("INSERT OR IGNORE INTO session_maintenance_pending SELECT session_id, 0 FROM sessions")

    def _migrate_add_pinned_column(self):
        """迁移：添加 pinned 列（INTEGER DEFAULT 0，会话置顶标记）

        历史面板置顶分组：置顶会话聚合到列表顶部，不受日期分组影响。
        老库 ALTER ADD COLUMN 非破坏性；默认 0（未置顶）。
        """
        if not self._db or not self._db.is_connected:
            return
        try:
            columns = self._db.get_table_info(self.TABLE_NAME)
            col_names = [c.get("name", "") for c in columns]
            if "pinned" not in col_names:
                logger.info("[SessionStore] 迁移：添加 pinned 列")
                self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN pinned INTEGER DEFAULT 0")
                logger.info("[SessionStore] pinned 列迁移完成")
        except Exception as e:
            logger.warning(f"[SessionStore] pinned 列迁移失败(可能已存在): {e}")

    def _migrate_add_metadata_column(self):
        """迁移：添加 metadata 列（会话级扩展元数据 JSON，如会话模型选择）"""
        if not self._db or not self._db.is_connected:
            return
        try:
            columns = self._db.get_table_info(self.TABLE_NAME)
            col_names = [c.get("name", "") for c in columns]
            if "metadata" not in col_names:
                logger.info("[SessionStore] 迁移：添加 metadata 列")
                self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN metadata TEXT DEFAULT '{{}}'")
                logger.info("[SessionStore] metadata 列迁移完成")
        except Exception as e:
            logger.warning(f"[SessionStore] metadata 列迁移失败(可能已存在): {e}")

    @property
    def is_initialized(self) -> bool:
        return getattr(self, "_initialized", False) and self._db is not None and self._db.is_connected

    def _execute(self, sql: str, params: tuple = ()) -> Tuple[bool, Any]:
        """执行 SQL（内部使用）"""
        if not self._db:
            return False, "数据库未初始化"
        return self._db.execute_sql(sql, params)

    # ==================== 会话操作（委托给 SessionRepository）====================

    def append_stream_part(self, session_id: str, field: str, piece: str, model: str, config: str) -> bool:
        if self._session_repo is None:
            return False
        return self._session_repo.append_stream_part(session_id, field, piece, model, config)

    def save_session(self, session: Dict) -> bool:
        """保存会话"""
        if self._session_repo:
            return self._session_repo.save(session)
        return False

    def get_session_header(self, session_id: str) -> dict | None:
        return self._session_repo.get_session_header(session_id) if self._session_repo else None

    def get_session(self, session_id: str) -> Optional[Dict]:
        """获取会话"""
        if self._session_repo:
            return self._session_repo.get(session_id)
        return None

    def get_sessions(self, limit: int = 100, offset: int = 0) -> List[Dict]:
        """获取会话列表（包含完整 messages）"""
        if self._session_repo:
            return self._session_repo.get_all(limit, offset)
        return []

    def get_sessions_lightweight(
        self, limit: int = 100, offset: int = 0, project: Optional[str] = None
    ) -> Optional[List[Dict]]:
        """获取会话轻量列表（不含 messages），启动时使用避免加载大量消息数据

        Args:
            project: 非空时只取该项目（首屏快速路径按项目过滤，走 SQL）

        Returns:
            成功返回列表（空库 = []）；存储不可用 / 查询失败返回 None（调用方
            必须区分：把 None 当空列表会固化成「历史为空」，见 HistoryManager
            懒加载重试契约）。
        """
        if self._session_repo:
            return self._session_repo.get_all_lightweight(limit, offset, project)
        return None

    def get_sessions_by_team_run_id(self, run_id: str) -> List[Dict]:
        """按团队 run_id 获取全部成员会话（轻量，不含 messages）。

        恢复团队会话时使用，绕开 HistoryManager 内存 _history_limit 截断。
        """
        if self._session_repo:
            return self._session_repo.get_by_team_run_id(run_id)
        return []

    def get_team_first_question_candidates(self, run_id: str) -> List[Tuple[str, str]]:
        """取团队首问候选（纯字符串列，零反序列化）"""
        if self._session_repo:
            return self._session_repo.get_team_first_question_candidates(run_id)
        return []

    def load_msg_extras(self, session_id: str, idxs: Optional[List[int]] = None) -> Optional[Dict[int, Dict]]:
        """读取剥离的 UI 态字段（message_extras）。idxs=None 读全部。

        Returns:
            {msg_idx: {field: value}}；None=读失败（与空 {} 可区分），
            透传 SessionRepository.load_extras_for_session 契约。
        """
        if self._session_repo:
            return self._session_repo.load_extras_for_session(session_id, idxs)
        return None

    def get_full_messages(self, session_id: str) -> List[Dict]:
        """主 blob + extras 合并的全量消息（导出 / 深读用）。"""
        if self._session_repo:
            return self._session_repo.get_full_messages(session_id)
        return []

    def get_usage_messages(self, session_id: str) -> list[dict] | None:
        """按当前版本读取用量统计字段，跳过推理、工具参数和差异等扩展字段。"""
        from . import message_log

        db = self._db
        if not db or not self._session_repo:
            return None
        with db._read_lock:
            conn = db._conn
            if conn is None:
                return None
            # 日志标识是短字符串。旧库的整份压缩正文交给原有读取路径，避免取两份大 BLOB。
            row = conn.execute(
                "SELECT CASE WHEN length(messages) <= 64 THEN messages END FROM sessions WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if row is None:
                return None
            if head := message_log.revision(row[0]):
                return message_log.read_usage_messages(conn, session_id, head)
        # 旧库沿用完整读取和图片迁移。读取失败和已删除由调用方核对。
        session = self._session_repo.get_full_session(session_id)
        return session.get("messages") if session is not None else None

    def session_change_token(self) -> tuple | None:
        """同连接只跟踪 sessions 行变更，其他连接的提交由 SQLite 检测。"""
        if not self._db:
            return None
        with self._db._read_lock:
            conn = self._db._conn
            if conn is None:
                return None
            from . import message_log

            return message_log.session_change_token(conn)

    def search_session_content(self, query: str, **kwargs) -> list[dict] | None:
        from .session_search import search_database

        return search_database(self._db_path, query, **kwargs)

    def get_message_window(
        self,
        session_id: str,
        *,
        before_index: Optional[int] = None,
        limit: int = 60,
        content_limit: int = 0,
        message_around_id: str = "",
    ) -> Dict:
        """读取有限历史窗口，优先从消息日志索引只加载该窗口正文。"""
        if self._session_repo:
            return self._session_repo.get_message_window(
                session_id,
                before_index=before_index,
                limit=limit,
                content_limit=content_limit,
                message_around_id=message_around_id,
            )
        return {
            "messages": [],
            "start_index": 0,
            "end_index": 0,
            "has_more_before": False,
            "next_before_index": None,
            "message_count": 0,
            "compaction_state": {},
            "compaction_cache": {},
        }

    def get_messages_with_lazy_extras(self, session_id: str, first_idxs: List[int]):
        """[E14] 打开链懒 merge 入口（透传 repo）；导出/深读仍走 get_full_messages。"""
        if self._session_repo:
            return self._session_repo.get_messages_with_lazy_extras(session_id, first_idxs)
        return [], []

    def delete_session(self, session_id: str) -> bool:
        """删除会话"""
        if self._session_repo:
            return self._session_repo.delete(session_id)
        return False

    def read_for_archive(self, session_id: str):
        return self._session_repo.read_for_archive(session_id) if self._session_repo else None

    def cleanup_archived_project(self, project, versions):
        return self.force_cleanup_project(project, expected_ids=set(versions), archive_versions=versions)

    def delete_archived_session(self, session_id: str, version: str, project: str | None = None) -> bool:
        """只删除已写入归档文件的同版会话。"""
        if self._session_repo and version:
            return self._session_repo.delete(session_id, expected_project=project, archive_version=version)
        return False

    def delete_session_in_project(self, session_id: str, project: str) -> bool:
        """项目归档的条件删除，禁止先查归属、后无条件删除。"""
        if self._session_repo and project:
            return self._session_repo.delete(session_id, expected_project=project)
        return False

    def update_session_title(self, session_id: str, title: str) -> bool:
        """更新会话标题"""
        if self._session_repo:
            return self._session_repo.update_title(session_id, title)
        return False

    def get_projects(self) -> List[str]:
        """获取项目列表"""
        if self._session_repo:
            return self._session_repo.get_projects()
        return ["默认项目"]

    def get_session_counts(self) -> Dict[str, int]:
        """获取所有项目的会话数量（COUNT DISTINCT session_id 去重）"""
        if self._session_repo:
            return self._session_repo.get_session_counts()
        return {}

    def force_cleanup_project(self, project_name: str, *, expected_ids=None, archive_versions=None) -> bool:
        """项目清理在同一事务提交。归档期间新加入的会话不能随旧快照删除。"""
        repo = self._session_repo
        if not project_name or not repo or not self._db or not self._db.is_connected:
            return False
        try:
            with repo._cache_lock:
                with self._db.atomic_write() as conn:
                    ids = {row[0] for row in conn.execute(
                        "SELECT session_id FROM sessions WHERE project=?", (project_name,)
                    )}
                    if expected_ids is not None and ids != set(expected_ids):
                        logger.warning("[SessionStore] 项目成员发生变化，保留项目和新会话")
                        return False
                    if archive_versions is not None and (
                        ids != set(archive_versions)
                        or any(not repo.archive_version_matches(conn, sid, version) for sid, version in archive_versions.items())
                    ):
                        logger.warning("[SessionStore] 归档期间会话内容发生变化，保留原记录")
                        return False
                    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if "file_operations" in tables:
                        conn.execute(
                            "DELETE FROM file_operations WHERE session_id IN "
                            "(SELECT session_id FROM sessions WHERE project=?)", (project_name,)
                        )
                    if "project_workdir" in tables:
                        conn.execute("DELETE FROM project_workdir WHERE project=?", (project_name,))
                    if "key_documents" in tables:
                        conn.execute(
                            "DELETE FROM key_documents WHERE project=? AND is_working_dir=1", (project_name,)
                        )
                    conn.execute("DELETE FROM sessions WHERE project=?", (project_name,))
                for sid in ids:
                    repo._content_hash_cache.pop(sid, None)
                    repo._digest_snapshot.pop(sid, None)
        except Exception:
            logger.exception("[SessionStore] 项目清理失败，已回滚")
            return False
        from ..utils.token_usage_stats import record_session_deleted

        for sid in ids:
            record_session_deleted(sid)
        return True

    def legacy_tasks(self):
        return self._execute("SELECT * FROM sub_agent_logs")

    @property
    def project_workdir(self):
        with self._instance_lock:
            if self._workdirs is None:
                self._workdirs = ProjectWorkdirRepository(self._db)
            return self._workdirs

    def update_session_project(self, session_id: str, project: str) -> bool:
        """更新会话的项目归属"""
        if self._session_repo:
            return self._session_repo.update_project(session_id, project)
        return False

    def rename_project(self, old_name: str, new_name: str, *, workspaces: list[str] | None = None) -> bool:
        """重命名项目，并同步更新 SQLite 中以项目名为键的关联记录。"""
        old_name = str(old_name or "").strip()
        new_name = str(new_name or "").strip()
        if not self.is_initialized or not old_name or not new_name or old_name == new_name:
            return False

        db = self._db
        if workspaces is not None and not ProjectWorkdirRepository(db).ensure_table():
            return False
        if db is None or not db.flush():
            return False

        with db._write_lock:
            conn = db._conn
            if conn is None:
                return False
            try:
                conn.execute("BEGIN IMMEDIATE")
                exists = conn.execute("SELECT 1 FROM sessions WHERE project = ? LIMIT 1", (new_name,)).fetchone()
                workdir_table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'project_workdir'"
                ).fetchone()
                if not exists and workdir_table:
                    exists = conn.execute(
                        "SELECT 1 FROM project_workdir WHERE project = ? LIMIT 1", (new_name,)
                    ).fetchone()
                if exists:
                    conn.rollback()
                    return False

                conn.execute(
                    "UPDATE sessions SET project = ?, updated_at = ? WHERE project = ?",
                    (new_name, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), old_name),
                )
                if workdir_table:
                    conn.execute("UPDATE project_workdir SET project = ? WHERE project = ?", (new_name, old_name))
                if workspaces is not None:
                    conn.execute(*ProjectWorkdirRepository.workspace_upsert(new_name, workspaces))
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'key_documents'"
                ).fetchone():
                    columns = {row[1] for row in conn.execute("PRAGMA table_info(key_documents)")}
                    if "project" in columns:
                        conn.execute("UPDATE key_documents SET project = ? WHERE project = ?", (new_name, old_name))
                conn.commit()
                return True
            except Exception as e:
                conn.rollback()
                logger.error(f"[SessionStore] 项目重命名失败 {old_name} -> {new_name}: {e}")
                return False

    def update_session_pinned(self, session_id: str, pinned: bool) -> bool:
        """更新会话置顶标记"""
        if self._session_repo:
            return self._session_repo.update_pinned(session_id, pinned)
        return False

    def get_sessions_by_project(self, project: str, limit: int = 100) -> List[Dict]:
        """获取指定项目的会话列表"""
        if self._session_repo:
            return self._session_repo.get_by_project(project, limit)
        return []

    def get_by_ids(self, session_ids: List[str]) -> Dict[str, Dict]:
        """[I8] 按 session_id 批量取回会话（团队恢复循环读批量化）。

        委托 SessionRepository.get_by_ids（SELECT * IN 分批查询）。返回剥离态
        主 blob（不含 extras 合并），消费方（HistoryManager）自行补 extras。"""
        if self._session_repo:
            return self._session_repo.get_by_ids(session_ids)
        return {}

    def archive_sessions_by_project(self, project: str) -> int:
        """归档指定项目的所有会话"""
        if self._session_repo:
            return self._session_repo.archive_by_project(project)
        return 0

    def get_session_count(self) -> int:
        """获取会话总数"""
        if not self._db or not self._db.is_connected:
            return 0
        try:
            success, result = self._db.execute_sql(f"SELECT COUNT(*) FROM {self.TABLE_NAME}")
            if success and result:
                return result[0][0] if isinstance(result[0], tuple) else result[0].get("count", 0)
            return 0
        except Exception as e:
            logger.error(f"[SessionStore] get_session_count 异常: {e}")
            return 0

    # ==================== 子智能体任务（委托给 SubAgentLogRepository）====================

    def save_subagent_task(
        self,
        task_id: str,
        agent_name: str,
        task_description: str,
        status: str = "running",
        result: str = None,
        error: str = None,
        logs: List[Dict] = None,
        summary: Dict = None,
        session_id: str = "",
    ) -> bool:
        """保存子智能体任务"""
        if self._subagent_log_repo:
            return self._subagent_log_repo.save_task(
                task_id, agent_name, task_description, status, result, error, logs, summary, session_id
            )
        return False

    def update_subagent_task_status(
        self,
        task_id: str,
        status: str,
        result: str = None,
        error: str = None,
        logs: List[Dict] = None,
        summary: Dict = None,
    ) -> bool:
        """更新子智能体任务状态"""
        if self._subagent_log_repo:
            return self._subagent_log_repo.update_status(task_id, status, result, error, logs, summary)
        return False

    def get_subagent_task(self, task_id: str) -> Optional[Dict]:
        """获取单个子智能体任务"""
        if self._subagent_log_repo:
            return self._subagent_log_repo.get_task(task_id)
        return None




    def schedule_subagent_cleanup(self, days: int) -> None:
        """只捕获当前库的路径和停止信号，窗口和主连接都不交给清理线程。"""
        with self._instance_lock:
            if not self.is_initialized or self._maintenance_stop.is_set():
                return
            worker = getattr(self, "_subagent_cleanup", None)
            if worker is not None and worker.is_alive():
                return
            worker = threading.Thread(
                target=SubAgentLogRepository.clean_database,
                args=(self._db_path, self._maintenance_stop, days),
                name="SessionStore-subagent-cleanup",
                daemon=True,
            )
            worker.start()
            self._subagent_cleanup = worker

    def clear_old_subagent_tasks(self, days: int = 7) -> int:
        """清理旧子智能体任务"""
        if self._subagent_log_repo:
            return self._subagent_log_repo.clear_old_tasks(days)
        return 0

    # ==================== 文件操作记录（委托给 FileOperationRepository）====================

    def record_file_operation(
        self, session_id: str, call_id: str, tool_name: str, file_path: str, backup_path: str
    ) -> bool:
        """记录文件操作"""
        if self._file_op_repo:
            return self._file_op_repo.record(session_id, call_id, tool_name, file_path, backup_path)
        return False


    def get_file_operations_by_call_id(self, session_id: str, call_id: str) -> List[Dict]:
        """根据 call_id 获取文件操作记录"""
        if self._file_op_repo:
            return self._file_op_repo.get_by_call_id(session_id, call_id)
        return []

    def get_file_operations_for_calls(self, session_id, call_ids):
        return self._file_op_repo.get_for_calls(session_id, call_ids) if self._file_op_repo else []

    def remove_file_backups(self, paths):
        if self._file_op_repo:
            self._file_op_repo.remove_backups(paths)

    def get_all_file_operations(self, session_id: str) -> List[Dict]:
        """获取指定会话的所有文件操作"""
        if self._file_op_repo:
            return self._file_op_repo.get_all(session_id)
        return []


    def clear_session_file_operations(self, session_id: str) -> Tuple[int, List[str]]:
        """清空会话的所有文件操作记录"""
        if self._file_op_repo:
            return self._file_op_repo.clear_session(session_id)
        return 0, []

    def remove_file_operation(self, session_id: str, call_id: str) -> int:
        """删除指定 call_id 的文件操作记录"""
        if self._file_op_repo:
            return self._file_op_repo.delete_by_call_id(session_id, call_id)
        return 0

    # ==================== 输入历史操作（委托给 InputHistoryRepository）====================

    def add_input_history(self, content: str, attachments: Optional[list] = None, *, session_refs=None) -> bool:
        """添加输入历史"""
        if self._input_history_repo:
            return self._input_history_repo.add(content, attachments, session_refs=session_refs)
        return False

    def get_input_history(self, limit: int = 50) -> Optional[list]:
        """获取输入历史列表（最新在前）

        Returns:
            list[dict]: 每个元素含 ``text`` 和 ``attachments`` 键；
            None: 查询失败（调用方应保持现状待重试，不得当空数据覆盖）。
        """
        if self._input_history_repo:
            return self._input_history_repo.get_all(limit)
        return None

    # ==================== 生命周期 ====================

    def close(self):
        """通知独立维护线程退出，无需在 GUI 线程等待压缩结束。"""
        with self._instance_lock:
            self._maintenance_stop.set()
            if self._db:
                self._db.close()
            self._db = None
            self._initialized = False
            self._session_repo = None
            self._file_op_repo = None
            self._subagent_log_repo = None
            self._input_history_repo = None

    # ==================== 公开子模块访问 ====================

    @property
    def session_repo(self) -> Optional[SessionRepository]:
        """获取会话仓储（用于高级操作）"""
        return self._session_repo



