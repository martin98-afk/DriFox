# -*- coding: utf-8 -*-
"""
SQLite 数据库管理器 - 单例模式

提供 SQLite 数据库连接管理和 CRUD 操作封装。
每个数据库文件只有一个 DatabaseManager 实例。

性能设计：
- 同一连接的读取、写入、切换和关闭共用可重入锁
- WAL 模式：已通过 PRAGMA journal_mode=WAL 启用并发读
- 写缓存去重：同一内容的重复写入自动跳过（由上层 SessionRepository 负责）
"""
import sqlite3
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger


class DatabaseManager:
    _instance = None
    _write_lock: Any
    _read_lock: Any
    _commit_timer: threading.Timer | None

    # 🛡️ P4（T4-TOP6）：写路径批量事务——延迟提交攒批窗口（秒）。
    # SQLite 同步写每次 commit 是主线程卡顿源（WAL+NORMAL 已缓解未消除）。
    # 写操作挂起 commit，攒批窗口内多次写合并为一次 commit（批量事务），
    # 窗口 ≤1s 保证崩溃丢失范围合理；flush()/close()/backup_to() 同步落盘。
    COMMIT_DELAY_SECONDS = 0.5

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._conn = None
            cls._instance._db_path = None
            # 同一连接的读写必须共用锁，禁止其他线程读到日志事务的一半。
            cls._instance._write_lock = threading.RLock()
            cls._instance._read_lock = cls._instance._write_lock
            cls._instance._in_atomic_write = False
            cls._instance._wal_mode_enabled = False
            # P4：延迟提交状态（_pending_commit=True 表示存在未提交写；
            # _commit_timer 为攒批提交定时器，到期批量 commit）
            cls._instance._pending_commit = False
            cls._instance._commit_timer = None
        return cls._instance

    def connect(self, db_path: str) -> bool:
        from ..dependencies import require_local

        require_local()
        with self._write_lock:
            if not self._close_locked():
                raise RuntimeError("原数据库有未提交的写入，暂时无法切换")
            return self._open_locked(db_path)

    def _open_locked(self, db_path: str) -> bool:
        try:
            abs_db_path = str(Path(db_path).resolve())
            self._conn = sqlite3.connect(abs_db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._db_path = abs_db_path
            # 启用关键优化
            self._apply_performance_pragmas()
            # [审查 #8r] 主连接写锁等待超时：后台独立连接 VACUUM 持排他锁期间，
            # 主线程写若立即失败会抛 SQLITE_BUSY（写路径有 try/except 不崩溃但丢一次
            # 保存）。5s 等待让主线程写事务在锁释放后自动重试，避免偶发丢写。
            try:
                cursor = self._conn.cursor()
                cursor.execute("PRAGMA busy_timeout=5000")
                cursor.close()
            except Exception as e:
                logger.debug(f"[DatabaseManager] busy_timeout 设置异常（非致命）: {e}")
            return True
        except Exception as e:
            self._conn = None
            self._db_path = None
            raise e

    def _apply_performance_pragmas(self):
        """应用 SQLite 性能优化 PRAGMA"""
        if not self._conn:
            return
        try:
            cursor = self._conn.cursor()
            # WAL 模式：读不阻塞写，写不阻塞读
            cursor.execute("PRAGMA journal_mode=WAL")
            # 同步模式改为 NORMAL（比 FULL 快 10-100x，仅丢失最近一次事务）
            cursor.execute("PRAGMA synchronous=NORMAL")
            # 页缓存 15.6MB（负值单位 KB，-16000 = 15.6MB）。原 64MB 的热查询
            # 收益与 15.6MB 无感知差异，大库省约 29MB 真驻留。
            # 与 session_store.py 的 cache_size=-16000 保持一致：后设连接覆盖
            # 先设值，两处必须同值。
            cursor.execute("PRAGMA cache_size=-16000")
            # 临时存储显式 FILE：实测 KB 级 temp b-tree 与 MEMORY 无延迟差异；
            # 显式 FILE 防未来无 LIMIT 的全表排序把结果集堆进内存。
            # ⚠️ 已知依赖：FILE 模式写系统临时目录（TMPDIR）——目录不可写的
            # 极端环境（只读根/沙箱白名单）会 SQLITE_ERROR 报错而非降级。
            # 权衡：极端环境罕见，不在 connect 路径加探测 I/O；遇到时以
            # TMPDIR/TMP 环境变量指向可写目录解决。
            cursor.execute("PRAGMA temp_store=FILE")
            # 启用 mmap 读取（减少系统调用）
            # 🔧 T5 内存治理：256MB(268435456) → 64MB(67108864) → 16MB(16777216)。
            # sessions.db 实测 236MB 时，256MB 上限会让整个数据文件映射进 RSS
            # （实测独占 235.8MB，是当时进程 USS 788MB 的最大单项）。
            # 64MB→16MB：240MB 库实测 RSSΔ 58.1MB→12.8MB，全量读延迟 +16% 无感知。
            # 分工：mmap 视图承载「随机点查」的零拷贝读（上限即最坏映射量），
            # 超出 16MB 的部分改走 read() + 页缓存（15.6MB，见本文件上方
            # cache_size=-16000 与 session_store.py 同值项）——双低档避免
            # 「mmap 全量映射 + 页缓存再拷一份」的双重缓存驻留。
            cursor.execute("PRAGMA mmap_size=16777216")
            # WAL 自动 checkpoint 阈值按页大小换算成约 16MB（64K 页 → 256 页），
            # 防止大页下默认 1000 页把 WAL 撑到 64MB
            page_size = cursor.execute("PRAGMA page_size").fetchone()[0] or 4096
            cursor.execute(f"PRAGMA wal_autocheckpoint={max(64, 16 * 1024 * 1024 // page_size)}")
            cursor.execute("PRAGMA foreign_keys=ON")
            self._wal_mode_enabled = True
        except Exception as e:
            logger.debug(f"[DatabaseManager] PRAGMA 配置异常（非致命）: {e}")

    def close(self) -> bool:
        """提交与关闭共用写锁。提交失败时保留同一连接，允许修复后重试。"""
        with self._write_lock:
            return self._close_locked()

    def _close_locked(self) -> bool:
        conn = self._conn
        if conn is None:
            return True
        if getattr(self, "_in_atomic_write", False) or not self._commit_now():
            logger.error("[DatabaseManager] 仍有未提交的写入，保留原连接")
            return False
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").close()
        except sqlite3.Error as exc:
            logger.warning(f"[DatabaseManager] 关闭前检查点失败: {exc}")
        conn.close()
        self._conn = None
        self._db_path = None
        self._wal_mode_enabled = False
        return True

    @property
    def is_connected(self) -> bool:
        return self._conn is not None

    @property
    def db_path(self) -> Optional[str]:
        return self._db_path


    def get_table_info(self, table_name: str) -> List[Dict[str, Any]]:
        conn = self._conn
        with self._read_lock:
            if conn is None or conn is not self._conn:
                return []
            rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        columns = []
        for row in rows:
            columns.append(
                {
                    "cid": row[0],
                    "name": row[1],
                    "type": row[2],
                    "notnull": row[3],
                    "default_value": row[4],
                    "pk": row[5],
                }
            )
        return columns



    @contextmanager
    def atomic_write(self):
        """消息日志专用事务。成功返回代表 COMMIT 完成，失败只回滚本次写入。"""
        conn = self._conn
        with self._write_lock:
            if conn is None or conn is not self._conn or self._in_atomic_write:
                raise RuntimeError("无法启动消息事务")
            if self._pending_commit and not self._commit_now():
                raise RuntimeError("前序事务提交失败")
            conn.execute("BEGIN IMMEDIATE")
            self._in_atomic_write = True
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                self._in_atomic_write = False

    def execute_sql_immediate(self, sql: str, params: tuple = ()) -> Tuple[bool, Any]:
        """以 FULL 同步和单条原子事务立即提交一条 DML 写入。"""
        ok, result = self.execute_sql_batch_immediate([(sql, params)])
        return (True, result[0]) if ok else (False, result)

    def execute_sql_batch_immediate(self, statements: list[tuple[str, tuple]]) -> Tuple[bool, Any]:
        """将一组 DML 在同一个 FULL 同步事务中立即提交。"""
        conn = self._conn
        if conn is None:
            return False, "未连接数据库"
        if not statements:
            return True, []
        for sql, _ in statements:
            verb = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
            if verb not in {"INSERT", "UPDATE", "DELETE", "REPLACE"}:
                return False, "立即提交仅允许 DML 语句"

        with self._write_lock:
            try:
                # 清空旧的延迟事务后设置连接级 FULL。锁持有期间不会插入其他写入。
                if self._conn is not conn:
                    return False, "数据库连接已切换"
                if not self._commit_now():
                    return False, "前序事务提交失败"
                previous = int(conn.execute("PRAGMA synchronous").fetchone()[0])
                try:
                    if previous < 2:
                        conn.execute("PRAGMA synchronous=FULL")
                    with self.atomic_write() as conn:
                        affected = [int(conn.execute(sql, params).rowcount) for sql, params in statements]
                finally:
                    if previous < 2:
                        # FULL 只覆盖本次提交，避免一条编辑记录永久改变整个会话库的写入成本。
                        try:
                            conn.execute(f"PRAGMA synchronous={previous}")
                        except sqlite3.Error as exc:
                            logger.warning(f"恢复数据库同步模式失败，继续使用 FULL {exc}")
                return True, affected
            except Exception as e:
                return False, str(e)

    def execute_sql(self, sql: str, params: tuple = (), *, row_factory=None) -> Tuple[bool, Any]:
        """
        执行 SQL 并返回 (success, result)。
        可选 row_factory 只用于当前读游标，在连接锁内逐行转换，不能执行慢操作。

        同一连接内串行执行。等待锁期间连接被替换时，本次操作失败。

        🛡️ P4（T4-TOP6）：写路径批量事务——DML（INSERT/UPDATE/DELETE/REPLACE）
        执行后不再立即 commit，而是挂起（_pending_commit=True）并启动攒批
        timer（≤1s），攒批窗口内多次写合并为一次 commit，减少 SQLite 提交
        - 每条 DML 用 SAVEPOINT 包裹：单条失败只回滚该条，不丢攒批内已成功写
        - flush() / close() / backup_to() 同步落盘（硬约束：退出不丢数据）
        - 非 DML 写（CREATE/DROP/ALTER/VACUUM 等）保持立即 commit
          （DDL 低频且部分语句（如 VACUUM）不能在事务中执行）
        - SELECT/PRAGMA 读路径不变（同连接可读到自身未提交写，语义一致）

        result 类型取决于语句:
          - SELECT / PRAGMA: List[Dict] （fetchall）
          - INSERT / UPDATE / DELETE: int （cursor.rowcount）
        """
        conn = self._conn
        if conn is None:
            return False, "未连接数据库"

        stripped_sql = sql.strip().upper()
        is_read = stripped_sql.startswith("SELECT") or stripped_sql.startswith("PRAGMA")
        # 仅高频 DML 走延迟提交攒批；DDL/其他写立即 commit（保持原语义）
        is_deferrable_write = (
            not is_read
            and (
                stripped_sql.startswith("INSERT")
                or stripped_sql.startswith("UPDATE")
                or stripped_sql.startswith("DELETE")
                or stripped_sql.startswith("REPLACE")
            )
        )
        # 🛡️ P4：VACUUM / incremental_vacuum 等语句不能在事务内执行
        # （攒批窗口可能有未提交写）。执行前先同步提交挂起事务。
        needs_clean_tx = "VACUUM" in stripped_sql or "INCREMENTAL_VACUUM" in stripped_sql
        lock = self._read_lock if is_read else self._write_lock
        with lock:
            if self._conn is not conn:
                return False, "数据库连接已切换"
            # 立即提交的语句失败时会 rollback，先隔离此前已受理的延迟写入。
            if needs_clean_tx or (not is_read and not is_deferrable_write):
                if getattr(self, "_in_atomic_write", False) or (self._pending_commit and not self._commit_now()):
                    return False, "前序事务尚未提交"
            cursor = None
            try:
                cursor = conn.cursor()
                if not is_read:
                    if is_deferrable_write:
                        # SAVEPOINT：单条失败只回滚本条，不影响攒批内其他已成功写
                        cursor.execute("SAVEPOINT sp_exec")
                cursor.execute(sql, params)
                if not is_read:
                    if is_deferrable_write:
                        # 🐛 修复：必须在 RELEASE 前捕获 rowcount。RELEASE SAVEPOINT
                        # 是 DML 之外的语句，执行后会重置 cursor.rowcount 为 -1，
                        # 导致 DML 实际影响行数丢失（如 UPDATE 0 行变成 -1），
                        # 依赖 rowcount==0 做兜底判断的调用方（upsert / 自动插入）
                        # 永不触发。
                        affected = int(cursor.rowcount)
                        cursor.execute("RELEASE sp_exec")
                        # 最外层 SAVEPOINT 的 RELEASE 已经提交。仅外层还有事务时才需定时提交，
                        # 否则频繁写入和 flush 会在 GUI 线程不断创建空跑的 Timer 线程。
                        if conn.in_transaction:
                            self._schedule_commit()
                        return True, affected
                    # DDL / VACUUM 等：立即提交（部分语句不能留在事务中）
                    conn.commit()
                    return True, int(cursor.rowcount)
                if row_factory is not None:
                    # 仅当前查询使用专用行转换，保持连接和其他游标的 sqlite3.Row 语义。
                    cursor.row_factory = row_factory
                    return True, cursor.fetchall()
                rows = cursor.fetchall()
                return True, [dict(row) for row in rows]
            except Exception as e:
                if not is_read:
                    if is_deferrable_write and cursor is not None:
                        # 只回滚当前语句，保留攒批内其他已成功写
                        try:
                            cursor.execute("ROLLBACK TO sp_exec")
                            cursor.execute("RELEASE sp_exec")
                        except Exception:
                            conn.rollback()
                    else:
                        conn.rollback()
                return False, str(e)

    # ── P4：延迟提交（批量事务）────────────────────────

    def _schedule_commit(self):
        """挂起一次批量提交：标记 pending + 启动攒批 timer（若未在运行）。

        攒批窗口：COMMIT_DELAY_SECONDS（0.5s ≤ 1s）。窗口内所有写合并为
        一次 commit；timer 已运行时复用（不重置窗口），到期统一提交。
        """
        if getattr(self, "_in_atomic_write", False):
            return
        self._pending_commit = True
        timer = self._commit_timer
        if timer is not None and timer.is_alive():
            return  # 已有 timer 在跑，复用攒批窗口
        self._start_timer()

    def _start_timer(self):
        new_timer = threading.Timer(self.COMMIT_DELAY_SECONDS, self._commit_pending)
        new_timer.daemon = True
        self._commit_timer = new_timer
        new_timer.start()

    def _commit_pending(self):
        """timer 回调：持写锁批量提交挂起的写事务（幂等）"""
        try:
            with self._write_lock:
                # 显式提交可能已撤销此计时器。旧回调即使早已唤醒，也不能接管新事务。
                if self._commit_timer is not threading.current_thread():
                    return
                self._commit_now()
                # 🛡️ 竞态保险：timer 提交完成瞬间又有新写挂起（schedule 因
                # timer is_alive 被跳过）时，重新启动 timer 保证这批新写
                # 也在攒批窗口内提交，不被无限挂起。
                if self._pending_commit and self._conn is not None:
                    self._start_timer()
        except Exception:
            pass

    def _commit_now(self) -> bool:
        """立即提交挂起的写事务（须持写锁调用）。

        Returns:
            bool: True=提交成功（或无 pending）；False=commit 失败，挂起写保留。

        🛡️ P4-C1（devil-advocate 挑刺）：commit 失败时**不得清除 pending**、
        不得静默丢弃——execute_sql 的 DML 路径早已返回 True，调用方无法感知
        异步落盘失败。失败保留 pending + 升级 error 日志，由下一次
        flush()/timer 重试；若重试仍失败则持续 error 暴露，绝不静默丢数据。
        """
        timer = self._commit_timer
        self._commit_timer = None
        if timer is not None and timer is not threading.current_thread():
            timer.cancel()
        if self._pending_commit and self._conn is not None:
            try:
                self._conn.commit()
            except Exception as e:
                logger.error(f"[DatabaseManager] 批量提交失败，挂起写保留待重试: {e}")
                return False
            self._pending_commit = False
        return True

    def flush(self) -> bool:
        """立即同步提交所有挂起的写事务（幂等，无 pending 时为空操作）。

        🛡️ P4 硬约束：任何显式 flush() / 连接关闭 / 应用退出路径必须同步
        落盘——本方法保证攒批窗口内的写立即持久化，flush 后数据立即可读。

        Returns:
            bool: True=全部提交成功；False=commit 失败（挂起写保留待重试）。
            返回 False 供调用方感知落盘失败（旧调用不检查返回值，兼容）。
        """
        if self._conn is None:
            return True
        with self._write_lock:
            return self._commit_now()

    def create_table(
        self, table_name: str, columns: List[Dict[str, str]]
    ) -> Tuple[bool, str]:
        col_defs = []
        for col in columns:
            col_name = col.get("name", "").strip()
            col_type = col.get("type", "TEXT").upper()
            if not col_name:
                continue
            col_def = f'"{col_name}" {col_type}'
            if col.get("primary_key"):
                col_def += " PRIMARY KEY"
            if col.get("not_null"):
                col_def += " NOT NULL"
            if col.get("unique"):
                col_def += " UNIQUE"
            default = col.get("default")
            if default is not None:
                col_def += f" DEFAULT {repr(default)}"
            col_defs.append(col_def)

        if not col_defs:
            return False, "至少需要定义一个列"

        sql = f'CREATE TABLE IF NOT EXISTS "{table_name}" ({", ".join(col_defs)})'
        return self.execute_sql(sql)


    def insert_data(self, table_name: str, data: Dict[str, Any]) -> Tuple[bool, str]:
        if not data:
            return False, "没有数据"
        columns = [f'"{k}"' for k in data.keys()]
        placeholders = ["?"] * len(columns)
        sql = f"INSERT INTO {table_name} ({', '.join(columns)}) VALUES ({', '.join(placeholders)})"
        return self.execute_sql(sql, tuple(data.values()))

    def update_data(
        self,
        table_name: str,
        data: Dict[str, Any],
        where: str,
        where_params: tuple = (),
    ) -> Tuple[bool, str]:
        if not data:
            return False, "没有数据"
        set_clause = ", ".join([f'"{k}" = ?' for k in data.keys()])
        sql = f'UPDATE "{table_name}" SET {set_clause} WHERE {where}'
        return self.execute_sql(sql, tuple(data.values()) + where_params)


    def backup_to(self, target_path: str) -> Tuple[bool, str]:
        conn = self._conn
        with self._write_lock:
            if conn is None or self._conn is not conn:
                return False, "数据库未连接或已切换"
            try:
                # 源连接仍在写事务中、或目标与源文件相同时，SQLite 备份可能一直等待。
                target = Path(target_path)
                if self._db_path and target.exists() and target.samefile(self._db_path):
                    return False, "备份目标不能与当前数据库相同"
                if not self._commit_now() or conn.in_transaction:
                    return False, "尚有未提交的事务，备份已中止"
                with closing(sqlite3.connect(target_path)) as backup_conn:
                    conn.backup(backup_conn)
                return True, f"备份成功: {target_path}"
            except Exception as e:
                return False, str(e)
