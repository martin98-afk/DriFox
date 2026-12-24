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

from app.core.store.file_operation_repository import FileOperationRepository
from app.core.store.input_history_repo import InputHistoryRepository

# 导入子模块
from app.core.store.session_repository import SessionRepository, extract_first_user_question
from app.core.store.subagent_log_repository import SubAgentLogRepository
from app.utils.app_paths import get_app_data_dir
from app.utils.db_manager import DatabaseManager


class SessionStore:
    """SQLite 会话存储层，提供原子性持久化（单例模式）"""

    TABLE_NAME = "sessions"
    DB_FILENAME = "sessions.db"
    _CLEAN_SHUTDOWN_FLAG = "clean_shutdown.flag"

    _instance: Optional["SessionStore"] = None

    def __new__(cls, db_dir: str = None):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @classmethod
    def get_instance(cls, db_dir: str = None) -> "SessionStore":
        """获取单例实例"""
        if db_dir is None:
            db_dir = str(get_app_data_dir())
        if cls._instance is None:
            cls._instance = cls(db_dir)
        return cls._instance

    def __init__(self, db_dir: str):
        # 防止重复初始化
        if hasattr(self, "_initialized") and self._initialized:
            return
        self._db_dir = db_dir
        self._db_path = str(Path(db_dir) / self.DB_FILENAME)
        self._db: Optional[DatabaseManager] = None
        self._local = threading.local()
        self._init_lock = threading.Lock()
        self._initialized = False

        # 初始化子模块（将在 _init_schema 中完成）
        self._session_repo: Optional[SessionRepository] = None
        self._file_op_repo: Optional[FileOperationRepository] = None
        self._file_op_repo: Optional[FileOperationRepository] = None
        self._subagent_log_repo: Optional[SubAgentLogRepository] = None
        self._input_history_repo: Optional[InputHistoryRepository] = None

        self._init_schema()

    @classmethod
    def mark_clean_shutdown(cls):
        """标记数据库正常关闭，并增量回收剩余空闲页

        1. 写入 clean_shutdown.flag 跳过下次启动的完整性检查
        2. 调用 compact_database() 分 3 批回收剩余 freelist（每批 1000 页 ≈ 4MB）
        """
        try:
            from app.utils.app_paths import get_app_data_dir

            flag_path = Path(get_app_data_dir()) / cls._CLEAN_SHUTDOWN_FLAG
            flag_path.write_text("1", encoding="utf-8")
        except Exception:
            pass

        # 增量回收剩余空闲页（需 auto_vacuum=INCREMENTAL 已激活）
        instance = cls._instance
        if instance is not None:
            for _ in range(3):
                if not instance.compact_database(max_pages=1000):
                    break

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

        修复策略：
        1. 先尝试执行 PRAGMA wal_checkpoint(TRUNCATE) 同步 WAL
        2. 删除不匹配的 WAL/SHM 文件（如果存在）
        3. 执行 VACUUM 重建数据库

        优化：如果上次正常关闭，跳过耗时较长的 PRAGMA integrity_check
        """
        if conn is None and (not self._db or not self._db.is_connected):
            logger.warning("[SessionStore] 数据库未连接，跳过检查")
            return

        db_path = Path(self._db_path)

        # 检查是否为正常关闭后的首次启动
        clean_shutdown = False
        try:
            flag_path = Path(get_app_data_dir()) / self._CLEAN_SHUTDOWN_FLAG
            if flag_path.exists():
                clean_shutdown = True
                flag_path.unlink(missing_ok=True)
        except Exception:
            pass

        try:
            # 检查 WAL 模式
            success, result = self._exec(conn, "PRAGMA journal_mode")
            if not success:
                logger.warning("[SessionStore] 无法读取 journal_mode")
                return
            journal_mode = list(result[0].values())[0] if result else "unknown"

            # 获取数据库路径信息
            wal_path = db_path.with_suffix(".db-wal")
            shm_path = db_path.with_suffix(".db-shm")

            if journal_mode == "wal":
                # WAL 模式下检查是否需要同步
                try:
                    self._exec(conn, "PRAGMA wal_checkpoint(TRUNCATE)")
                    logger.debug("[SessionStore] WAL 检查点执行完成")
                except Exception as e:
                    logger.warning(f"[SessionStore] WAL 检查点失败: {e}")

                    # 删除 WAL/SHM 文件强制同步
                    for p in [(wal_path, "WAL"), (shm_path, "SHM")]:
                        if p[0].exists():
                            try:
                                p[0].unlink()
                                logger.info(f"[SessionStore] 已删除损坏的 {p[1]} 文件")
                            except Exception as e2:
                                logger.warning(f"[SessionStore] 无法删除 {p[1]} 文件: {e2}")

            # 正常关闭后跳过完整行检查（PRAGMA integrity_check 在数据库较大时较慢）
            if clean_shutdown:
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

    def _start_background_maintenance(self, file_auto_vacuum: Optional[str]):
        """将耗时维护移出启动关键路径，后台线程执行（不阻塞 UI 首帧）：

        1. WAL checkpoint + integrity_check（非正常关闭时全库检查，大库 100ms-1s+）
        2. 一次性 VACUUM 永久激活 INCREMENTAL（重写库文件，秒级，老库必命中）
        3. auto_vacuum 生效状态检测

        并发安全：后台维护线程使用独立 SQLite 连接（不经过 DatabaseManager 单例），
        VACUUM 持排他锁期间主线程写会阻塞——主连接已设 busy_timeout=5000（db_manager.py）
        等待锁释放后自动重试，避免 SQLITE_BUSY 偶发丢写。
        后台段失败仅记录日志，不改变 _initialized（同步段完成即可用）。
        """
        thread = threading.Thread(
            target=self._background_maintenance,
            args=(file_auto_vacuum,),
            name="SessionStore-maintenance",
            daemon=True,
        )
        thread.start()

    def _background_maintenance(self, file_auto_vacuum: Optional[str]):
        """后台维护线程体：完整性检查 → 一次性 VACUUM 激活 INCREMENTAL → 状态检测

        使用独立 sqlite3 连接（非 DatabaseManager 共享连接）：避免与主线程
        close() 并发操作同一连接导致 C 层崩溃；busy_timeout 兜底 VACUUM
        与主连接写冲突（等待而非报错）。失败仅记录日志，不改变 _initialized。
        """
        try:
            conn = sqlite3.connect(self._db_path)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA busy_timeout=5000")

                # 1. 完整性检查与自动修复（含 WAL checkpoint，非正常关闭时耗时）
                self._check_and_repair_database(conn)

                # 2. 一次性激活：若文件头 auto_vacuum 不是 INCREMENTAL，执行 VACUUM 永久写入
                #    (迁移已在同步段完成，VACUUM 基于完整 schema 重建)
                # ⚠️ PRAGMA 返回整数（0/1/2），归一化后再比较——此前 "2" != "incremental"
                # 恒为真，导致已是 INCREMENTAL 的库每次启动都白跑一次全量 VACUUM（秒级）
                _av_normalized = {"0": "none", "1": "full", "2": "incremental"}.get(
                    str(file_auto_vacuum).strip().lower(), file_auto_vacuum
                )
                if file_auto_vacuum and _av_normalized != "incremental":
                    logger.info(
                        f"[SessionStore] 文件头 auto_vacuum={file_auto_vacuum}, "
                        f"后台执行一次性 VACUUM 永久激活 INCREMENTAL..."
                    )
                    try:
                        self._exec(conn, "PRAGMA auto_vacuum=INCREMENTAL")
                        self._exec(conn, "VACUUM")
                        logger.info("[SessionStore] INCREMENTAL 模式已永久激活")
                    except Exception as _e:
                        logger.warning(f"[SessionStore] 首次激活 INCREMENTAL 失败: {_e}")

                # 3. 检测 auto_vacuum 是否对当前数据库生效
                self._check_auto_vacuum_status(conn)

                # 旧版显式清空会留下空数组。用库内正文确认，并保留压缩上下文。
                from app.core.store.serde import serialize

                empty_messages = serialize([])
                empty_state = serialize({})
                with conn:
                    conn.execute(
                        f"""DELETE FROM {self.TABLE_NAME}
                            WHERE length(messages) <= ? AND messages IN ('[]', x'5B5D', ?)
                              AND (compaction_state IS NULL OR compaction_state IN ('{{}}', x'7B7D', ?))
                              AND (compaction_cache IS NULL OR compaction_cache IN ('{{}}', x'7B7D', ?))""",
                        (len(empty_messages), empty_messages, empty_state, empty_state),
                    )
                from app.core.store.message_log import drain_pending_search

                drain_pending_search(conn)
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"[SessionStore] 后台维护异常（不影响数据库使用）: {e}")

    _LOG_COMPACT_VERSION = 3

    def _recompress_legacy_blobs(self, conn: sqlite3.Connection) -> int:
        """把旧版整表消息 blob 用 zstd 19 重压缩（只保留更小的结果）。"""
        from app.core.store import message_log
        from app.core.store.serde import deserialize, serialize

        rows = conn.execute("SELECT session_id, messages FROM sessions").fetchall()
        count = 0
        conn.execute("BEGIN IMMEDIATE")
        try:
            for row in rows:
                sid, raw = row[0], row[1]
                if message_log.revision(raw) or not isinstance(raw, (bytes, bytearray)):
                    continue
                try:
                    new = serialize(deserialize(raw), level=19)
                except Exception:
                    continue
                if len(new) < len(raw):
                    conn.execute("UPDATE sessions SET messages=? WHERE session_id=?", (new, sid))
                    count += 1
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return count

    def _compact_message_log_once(self, conn: sqlite3.Connection) -> None:
        """一次性存储迁移（PRAGMA user_version 标记进度，失败下次启动重试）。

        v1: 压缩存量消息日志（保留最近 4 个版本、回收孤儿对象）。
        v2: 旧版整表 blob 重压缩（zstd 19）+ 页大小 16384→65536（减少大对象溢出页）。
        v3: 历史搜索索引迁移。新版按 session_search_pending 队列后台回填。
        必须在 _init_schema 同步段、只有主连接时执行：WAL 模式下还有其他连接时
        SQLite 会静默忽略 page_size 变更（实测仍为 4096），需先切回 DELETE 再 VACUUM。
        """
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        except Exception:
            return
        if version >= self._LOG_COMPACT_VERSION:
            return
        try:
            from app.core.store import message_log

            if version < 1:
                events = conn.execute("SELECT count(*) FROM session_message_events").fetchone()[0]
                objects = conn.execute("SELECT count(*) FROM session_message_objects").fetchone()[0]
                if events or objects:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        stats = message_log.compact_all(conn, keep=4)
                        conn.execute("COMMIT")
                    except Exception:
                        conn.execute("ROLLBACK")
                        raise
                    logger.info(
                        f"[SessionStore] 消息日志压缩完成: sessions={stats['sessions']} "
                        f"deleted_objects={stats['deleted_objects']}"
                    )
            recompressed = 0
            if version < 2:
                recompressed = self._recompress_legacy_blobs(conn)
                # 清掉已删会话遗留的 file_operations 孤儿行（旧版 delete 未级联清理）
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "DELETE FROM file_operations WHERE session_id NOT IN (SELECT session_id FROM sessions)"
                    )
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
                page_size = conn.execute("PRAGMA page_size").fetchone()[0] or 4096
                changed_page_size = page_size < 65536
                if changed_page_size:
                    conn.execute("PRAGMA journal_mode=DELETE")
                    conn.execute("PRAGMA page_size=65536")
                try:
                    conn.execute("VACUUM")
                finally:
                    if changed_page_size:
                        try:
                            conn.execute("PRAGMA journal_mode=WAL")
                        except Exception:
                            pass
                conn.execute("ANALYZE")
            conn.execute(f"PRAGMA user_version={self._LOG_COMPACT_VERSION}")
            logger.info(
                f"[SessionStore] 存储迁移完成: v={self._LOG_COMPACT_VERSION} "
                f"recompressed={recompressed} "
                f"page_size={conn.execute('PRAGMA page_size').fetchone()[0]}"
            )
        except Exception as e:
            logger.warning(f"[SessionStore] 存储迁移跳过（下次启动重试）: {e}")

    def compact_database(self, max_pages: int = 1000) -> bool:
        """增量回收空闲页 (PRAGMA incremental_vacuum)

        适合在应用退出时调用, 每次最多回收 max_pages 页 (默认 1000 页 ≈ 4MB).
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

        with self._init_lock:
            if self._initialized:
                return

            try:
                # 确保数据库目录存在（新用户首次运行场景）
                os.makedirs(self._db_dir, exist_ok=True)
                # 使用 DatabaseManager（单例模式）
                self._db = DatabaseManager()
                self._db.connect(self._db_path)

                # 新库（没有任何表）直接采用 64K 页：WAL 下改页大小需先切回 DELETE + VACUUM
                try:
                    if not self._db._conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                        self._db._conn.execute("PRAGMA journal_mode=DELETE")
                        self._db._conn.execute("PRAGMA page_size=65536")
                        self._db._conn.execute("VACUUM")
                        self._db._conn.execute("PRAGMA journal_mode=WAL")
                except Exception as e:
                    logger.debug(f"[SessionStore] 新库页大小设置跳过: {e}")
                # ========== 读取文件头真实的 auto_vacuum 值 ==========
                # 必须在设置任何 PRAGMA 之前读取，否则读到的是当前连接的值而非文件头
                _file_auto_vacuum = None
                try:
                    _ok, _rows = self._db.execute_sql("PRAGMA auto_vacuum")
                    if _ok and _rows:
                        _file_auto_vacuum = str(list(_rows[0].values())[0]).lower()
                except Exception:
                    _file_auto_vacuum = None
                # ======================================================

                # ========== WAL 模式优化：提升并发读写性能 ==========
                self._db.execute_sql("PRAGMA journal_mode=WAL")
                ok, error = self._db.execute_sql("PRAGMA synchronous=FULL")
                if not ok:
                    raise RuntimeError(error)
                # 页缓存 15.6MB（负值单位 KB）。原 64MB 热查询收益无感知差异，
                # 大库省约 29MB 真驻留；与 db_manager.py 的 cache_size=-16000
                # 保持一致（本连接后设覆盖，两处必须同值）。
                self._db.execute_sql("PRAGMA cache_size=-16000")
                # 临时存储显式 FILE（与 db_manager.py 同口径）：实测 KB 级 temp
                # b-tree 与 MEMORY 无延迟差异；显式 FILE 防无 LIMIT 的全表排序
                # 把结果集堆进内存。
                self._db.execute_sql("PRAGMA temp_store=FILE")
                # 先设连接级 INCREMENTAL（若文件头已是 INCREMENTAL 则直接生效；
                # 若文件头是 NONE，后续 _activate_incremental_auto_vacuum 执行 VACUUM 后永久写入）
                self._db.execute_sql("PRAGMA auto_vacuum=INCREMENTAL")
                # ======================================================

                # 创建会话表
                self._db.create_table(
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

                # 创建记忆表
                # （长期记忆系统已下线，记忆/经验由 assistant_hub 插件接管；
                #   不再新建 memories 表，存量表残留不读写）

                # 创建文件操作记录表
                self._db.create_table(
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

                # 创建子智能体日志表
                self._db.create_table(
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

                # 创建输入历史表
                self._db.create_table(
                    "input_history",
                    [
                        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                        {"name": "content", "type": "TEXT", "not_null": True},
                        {"name": "created_at", "type": "TEXT"},
                    ],
                )

                from app.core.store.message_log import initialize_message_log

                initialize_message_log(self._db)
                # 剥离字段已统一存 message_log 对象 extra（与 extras 表内容逐条一致）；
                # 旧库的 session_msg_extras 表删除以省空间
                self._db.execute_sql("DROP TABLE IF EXISTS session_msg_extras")

                # 创建索引
                self._db.execute_sql(f"CREATE INDEX IF NOT EXISTS idx_updated ON {self.TABLE_NAME}(updated_at DESC)")
                # idx_project 与 idx_project_updated 前缀重复，删除旧库遗留索引
                self._db.execute_sql("DROP INDEX IF EXISTS idx_project")
                # 复合索引：get_all_lightweight 带 project 过滤时等值+排序一次命中，
                # 消除单列索引二选一后再排序（#A2 诊断效率结论 2）
                self._db.execute_sql(
                    f"CREATE INDEX IF NOT EXISTS idx_project_updated ON {self.TABLE_NAME}(project, updated_at DESC)"
                )
                # 复合索引：团队合并条目的首问候选按 team_run_id 过滤 + updated_at 排序。
                # 缺此索引时该查询退化为全表 SCAN（实测 527MB/2607 行库单次 15.7ms，
                # 122 个团队 run 的 N+1 合计 1779ms，历史卡片打开卡 544ms）；
                # 建索引后同一循环 4.3ms。
                self._db.execute_sql(
                    f"CREATE INDEX IF NOT EXISTS idx_team_run ON {self.TABLE_NAME}(team_run_id, updated_at DESC)"
                )
                # file_operations 表索引：(session_id, call_id) 已覆盖按 session_id 过滤，
                # 旧版单列 idx_file_ops_session 是重复索引，删除以省空间/写入
                self._db.execute_sql("DROP INDEX IF EXISTS idx_file_ops_session")
                self._db.execute_sql(
                    "CREATE INDEX IF NOT EXISTS idx_file_ops_call ON file_operations(session_id, call_id)"
                )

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
                self._migrate_add_first_user_columns()
                self._migrate_add_last_user_ts_column()
                self._migrate_add_pinned_column()
                self._migrate_add_metadata_column()
                # 一次性压缩存量消息日志（必须在后台维护线程启动前、只有主连接时执行：
                # WAL 下多连接会静默忽略 page_size 变更）
                # 一次性存储迁移（必须在后台维护线程启动前、只有主连接时执行：
                # WAL 下多连接会静默忽略 page_size 变更）
                self._db.flush()
                self._compact_message_log_once(self._db._conn)
                try:
                    _ps = self._db._conn.execute("PRAGMA page_size").fetchone()[0] or 4096
                    self._db._conn.execute(f"PRAGMA wal_autocheckpoint={max(64, 16 * 1024 * 1024 // _ps)}")
                except Exception:
                    pass
                # 初始化子模块
                self._session_repo = SessionRepository(self._db)
                self._file_op_repo = FileOperationRepository(self._db)
                self._subagent_log_repo = SubAgentLogRepository(self._db)
                self._input_history_repo = InputHistoryRepository(self._db)
                self._input_history_repo.create_table()

                # 同步段完成：表结构/索引/迁移就绪，UI 即可使用
                self._initialized = True
                logger.info("[SessionStore] 初始化完成（仓储模式）")

                # 耗时维护移出启动关键路径，后台线程执行：
                # 完整性检查/WAL checkpoint + 一次性 VACUUM 激活 INCREMENTAL + 状态检测
                # （失败仅记录日志，不影响 _initialized）
                self._start_background_maintenance(_file_auto_vacuum)

            except Exception as e:
                logger.error(f"[SessionStore] 初始化失败: {e}")
                self._initialized = False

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
                self._db.execute_sql(f"UPDATE {self.TABLE_NAME} SET project = '默认项目' WHERE project IS NULL")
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
                # 迁移后回填现有会话的 preview（从 messages 中提取）
                self._db.execute_sql(f"UPDATE {self.TABLE_NAME} SET preview = '' WHERE preview IS NULL")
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

    def _migrate_add_first_user_columns(self):
        """迁移：添加首问落库列 first_user_msg / first_user_ts（如果不存在）

        🛡️ T4 内存治理：历史列表的团队合并条目需要「首问预览」，旧实现为此反
        序列化该 run 下全部成员会话的完整 messages（实测 246 条约 285MB 常驻、
        放大 9.9 倍）。落库列让预览查询退化为纯字符串读取。

        新增列后对**团队会话**做一次性回填（逐条读、逐条写，任意时刻只有一条
        会话的 messages 在内存，峰值约等于最大单条会话）。普通会话不回填——
        目前无消费方，其首问会在下次 save 时随增量写入自然补齐。
        """
        if not self._db or not self._db.is_connected:
            return
        try:
            columns = self._db.get_table_info(self.TABLE_NAME)
            col_names = [c.get("name", "") for c in columns]
            missing = [c for c in ("first_user_msg", "first_user_ts") if c not in col_names]
            if not missing:
                return
            for col in missing:
                logger.info(f"[SessionStore] 迁移：添加 {col} 列")
                self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN {col} TEXT DEFAULT ''")
            logger.info("[SessionStore] first_user_* 列迁移完成，开始回填团队会话首问")
            self._backfill_first_user_columns()
        except Exception as e:
            logger.warning(f"[SessionStore] first_user_* 列迁移失败: {e}")

    def _migrate_add_last_user_ts_column(self):
        """迁移：添加 last_user_ts 列（最后真实用户消息时间，历史列表排序键）

        老库 ALTER ADD COLUMN 非破坏性；新增后一次性回填存量会话，使历史
        列表排序从「最近更新」切到「最后用户触发对话时间」，流式/工具更新
        不再让列表顺序抖动。
        """
        if not self._db or not self._db.is_connected:
            return
        try:
            columns = self._db.get_table_info(self.TABLE_NAME)
            col_names = [c.get("name", "") for c in columns]
            if "last_user_ts" not in col_names:
                logger.info("[SessionStore] 迁移：添加 last_user_ts 列")
                self._db.execute_sql(f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN last_user_ts TEXT DEFAULT ''")
                logger.info("[SessionStore] last_user_ts 列迁移完成，开始回填")
                self._backfill_last_user_ts()
        except Exception as e:
            logger.warning(f"[SessionStore] last_user_ts 列迁移失败(可能已存在): {e}")

    def _backfill_last_user_ts(self):
        """一次性回填 last_user_ts（逐条读写，内存友好）

        消息日志格式只从尾部逐条回读对象正文，旧 BLOB 格式反序列化后反向
        查找；失败仅跳过单条，不阻塞启动。
        """
        from app.core.store import message_log
        from app.core.store.serde import deserialize
        from app.core.store.session_repository import extract_last_user_ts, extract_last_user_ts_from_log

        try:
            ok, rows = self._db.execute_sql(
                f"SELECT session_id FROM {self.TABLE_NAME} "
                f"WHERE last_user_ts IS NULL OR last_user_ts = ''"
            )
            if not ok or not rows:
                return
            ids = []
            for r in rows:
                try:
                    sid = r["session_id"] if hasattr(r, "keys") else r[0]
                except Exception:
                    continue
                if sid:
                    ids.append(sid)
            if not ids:
                return
            done = 0
            with self._db.atomic_write() as conn:
                for sid in ids:
                    try:
                        row = conn.execute(
                            f"SELECT messages FROM {self.TABLE_NAME} WHERE session_id = ?", (sid,)
                        ).fetchone()
                        if not row:
                            continue
                        raw = row[0]
                        head = message_log.revision(raw)
                        if head:
                            ts = extract_last_user_ts_from_log(conn, sid, head)
                        elif isinstance(raw, (str, bytes)):
                            ts = extract_last_user_ts(deserialize(raw) or [])
                        elif isinstance(raw, list):
                            ts = extract_last_user_ts(raw)
                        else:
                            ts = ""
                        if ts:
                            conn.execute(
                                f"UPDATE {self.TABLE_NAME} SET last_user_ts = ? WHERE session_id = ?",
                                (ts, sid),
                            )
                            done += 1
                    except Exception as e:
                        logger.debug(f"[SessionStore] 回填 last_user_ts 失败 {str(sid)[:8]}: {e}")
            logger.info(f"[SessionStore] last_user_ts 回填完成: {done}/{len(ids)}")
        except Exception as e:
            logger.warning(f"[SessionStore] last_user_ts 回填失败: {e}")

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

    def _backfill_first_user_columns(self):
        """一次性回填团队会话的首问列（逐条读写，内存友好）

        只处理团队会话（team_run_id 非空）：它们是首问列的唯一消费方。逐条
        SELECT messages → 提取 → UPDATE，避免一次性加载全部 messages 造成的
        数百 MB 峰值。失败仅跳过单条，不阻塞启动。
        """
        from app.core.store import message_log
        from app.core.store.serde import deserialize

        try:
            ok, rows = self._db.execute_sql(
                f"SELECT session_id FROM {self.TABLE_NAME} "
                f"WHERE team_run_id IS NOT NULL AND team_run_id != '' "
                f"AND (first_user_msg IS NULL OR first_user_msg = '')"
            )
            if not ok or not rows:
                return
            ids = []
            for r in rows:
                try:
                    sid = r["session_id"] if hasattr(r, "keys") else r[0]
                except Exception:
                    continue
                if sid:
                    ids.append(sid)
            if not ids:
                return
            done = 0
            for sid in ids:
                try:
                    ok2, r2 = self._db.execute_sql(
                        f"SELECT messages FROM {self.TABLE_NAME} WHERE session_id = ?", (sid,)
                    )
                    if not ok2 or not r2:
                        continue
                    row0 = r2[0]
                    raw = row0["messages"] if hasattr(row0, "keys") else row0[0]
                    if message_log.revision(raw):
                        # 新日志与首问列始终同事务提交，无需回填。
                        continue
                    ts, msg = extract_first_user_question(deserialize(raw))
                    if not msg:
                        continue
                    self._db.execute_sql(
                        f"UPDATE {self.TABLE_NAME} SET first_user_msg = ?, first_user_ts = ? WHERE session_id = ?",
                        (msg, ts, sid),
                    )
                    done += 1
                except Exception as e:
                    logger.debug(f"[SessionStore] 回填首问失败 {str(sid)[:8]}: {e}")
            logger.info(f"[SessionStore] 团队会话首问回填完成: {done}/{len(ids)}")
        except Exception as e:
            logger.warning(f"[SessionStore] 团队会话首问回填异常: {e}")

    @property
    def is_initialized(self) -> bool:
        return self._initialized and self._db is not None and self._db.is_connected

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

    def session_change_token(self) -> tuple | None:
        """同连接只跟踪 sessions 行变更，其他连接的提交由 SQLite 检测。"""
        if not self._db:
            return None
        with self._db._read_lock:
            conn = self._db._conn
            if conn is None:
                return None
            row = conn.execute("SELECT data_version,history_epoch() FROM pragma_data_version").fetchone()
            return (id(conn), *row)

    def search_session_content(self, query: str, **kwargs) -> list[dict] | None:
        from app.core.store.session_search import search_database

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

    def force_cleanup_project(self, project_name: str) -> bool:
        """强制清理项目的所有关联数据（绕过 repo 层，直接 SQL 删除表记录）

        归档时调用此方法，清掉所有能让项目重新出现在列表里的数据源：
        - sessions / project_workdir：get_projects 的 UNION 两源
        - key_documents：ProjectWorkdirRepository 启动时会把 is_working_dir=1
          的行回灌进 project_workdir（见 _migrate_from_key_documents），
          不清则已归档项目在下次启动以 0 会话空壳复活
        - file_operations：会话删除后不留孤儿记录
        """
        if not self._db or not self._db.is_connected:
            logger.error(f"[SessionStore] 数据库未连接，无法清理项目 {project_name}")
            return False
        try:
            # 先快照待删会话 id（用于清理 file_operations 等按会话归属的子表）
            ids_ok, id_rows = self._execute("SELECT session_id FROM sessions WHERE project = ?", (project_name,))
            target_ids = [r["session_id"] for r in id_rows] if ids_ok and id_rows else []
            # 删除会话（直接 SQL，不经过 repo 层）
            self._execute("DELETE FROM sessions WHERE project = ?", (project_name,))
            # 删除项目工作目录
            self._execute("DELETE FROM project_workdir WHERE project = ?", (project_name,))
            # 清工作目录的历史宿主表：启动期迁移会从 key_documents 回灌
            # project_workdir，不清则归档项目必在下次启动复活（2026-11-19 实证）。
            # 极老库没有这张表（关键文档功能早期版本）→ 跳过，不拖垮整体清理。
            ok_kd, kd_err = self._execute(
                "DELETE FROM key_documents WHERE project = ? AND is_working_dir = 1", (project_name,)
            )
            if not ok_kd:
                logger.debug(f"[SessionStore] key_documents 清理跳过: {kd_err}")
            # file_operations 级联清理（最后删）：会话已不存在，孤儿行无人查询但也占空间
            for sid in target_ids:
                self._execute("DELETE FROM file_operations WHERE session_id = ?", (sid,))
            logger.info(f"[SessionStore] 已强制清理项目 {project_name} 的所有关联数据")
            return True
        except Exception as e:
            logger.error(f"[SessionStore] 强制清理项目 {project_name} 异常: {e}")
            return False

    def update_session_project(self, session_id: str, project: str) -> bool:
        """更新会话的项目归属"""
        if self._session_repo:
            return self._session_repo.update_project(session_id, project)
        return False

    def rename_project(self, old_name: str, new_name: str) -> bool:
        """重命名项目，并同步更新 SQLite 中以项目名为键的关联记录。"""
        old_name = str(old_name or "").strip()
        new_name = str(new_name or "").strip()
        if not self.is_initialized or not old_name or not new_name or old_name == new_name:
            return False

        db = self._db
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

    def add_input_history(self, content: str, attachments: Optional[list] = None) -> bool:
        """添加输入历史"""
        if self._input_history_repo:
            return self._input_history_repo.add(content, attachments)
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
        """关闭数据库连接"""
        if self._db:
            self._db.close()
            self._db = None
            self._initialized = False
            self._session_repo = None
            self._file_op_repo = None
            self._file_op_repo = None
            self._subagent_log_repo = None
            self._input_history_repo = None

    # ==================== 公开子模块访问 ====================

    @property
    def session_repo(self) -> Optional[SessionRepository]:
        """获取会话仓储（用于高级操作）"""
        return self._session_repo



