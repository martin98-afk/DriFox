# -*- coding: utf-8 -*-
"""storage.db 的受限代理

插件拿到的是代理而不是 ``DatabaseManager`` 本身：主程序表（sessions / project_workdir /
project_notes …）与插件表共用同一个库，直接给句柄等于把所有业务表交出去。
约束两条：

1. **语句白名单**：只允许 SELECT/INSERT/UPDATE/DELETE/REPLACE/CREATE/DROP/ALTER/WITH
   开头的单段语句；ATTACH / DETACH / PRAGMA / VACUUM / LOAD_EXTENSION 一律拒绝
   （这几个能绕过表名前缀约束，甚至读写文件）。
2. **表名前缀**：语句里出现的表名必须带 ``plugin_<name>_`` 前缀，``sqlite_*`` 系统表
   一律拒绝。

表名靠正则提取（FROM/INTO/UPDATE/JOIN/TABLE/EXISTS/INDEX…ON）。这是**防手滑**而不是
防恶意：插件在本机是可信代码，能力级别 HIGH 已声明「可执行 SQL」。真要绕过的人可以直接
import sqlite3 自己开库——所以这里的目标是让正常插件写不出误伤主程序表的语句。
"""

import re
from collections.abc import Callable
from typing import Any, Dict, List, Tuple

_ALLOWED_VERBS = frozenset(
    {"select", "insert", "update", "delete", "replace", "create", "drop", "alter", "with"}
)
_FORBIDDEN = ("attach", "detach", "pragma", "vacuum", "load_extension", "reindex")
_FORBIDDEN_RE = re.compile(r"\b(" + "|".join(_FORBIDDEN) + r")\b", re.IGNORECASE)
# 表名候选提取。三处细节决定误判：
# - ``update`` 后可跟冲突动作（UPDATE OR IGNORE/REPLACE <表>），要先吃掉；
# - ``table`` 后可跟 ``IF [NOT] EXISTS``（DROP TABLE / CREATE TABLE 都要认）；
# - ``ON CONFLICT(x) DO UPDATE SET`` 里的 ``SET`` 不是表名，用负向前瞻挡掉，
#   否则 upsert 语句必被拒。不把 ``exists`` 当表名锚点：``WHERE EXISTS (...)`` 无害，
#   而 ``DROP INDEX IF EXISTS <名>`` 的索引名另由 _DROP_INDEX_RE 单独校验。
_TABLE_REF_RE = re.compile(
    r"\b(?:from|into|update|join|table)\s+"
    r"(?:if\s+(?:not\s+)?exists\s+)?"
    r"(?:or\s+(?:rollback|abort|replace|fail|ignore)\s+)?"
    r"(?!set\b)([A-Za-z_][\w]*)",
    re.IGNORECASE,
)
_INDEX_ON_RE = re.compile(
    r"\bcreate\s+(?:unique\s+)?index\s+(?:if\s+not\s+exists\s+)?[\w]+\s+on\s+([A-Za-z_][\w]*)",
    re.IGNORECASE,
)
_DROP_INDEX_RE = re.compile(
    r"\bdrop\s+index\s+(?:if\s+exists\s+)?([A-Za-z_][\w]*)",
    re.IGNORECASE,
)


def normalize_plugin_name(name: str) -> str:
    """插件名 → 合法表名片段（非字母数字折叠成下划线）。"""
    return re.sub(r"[^0-9a-zA-Z]+", "_", (name or "").strip().lower()).strip("_") or "plugin"


class PluginDBProxy:
    """插件侧数据库入口：语句白名单 + 表名前缀约束。"""

    def __init__(self, plugin_name: str, *, check_access: Callable[[], None] | None = None):
        self._check_access = check_access
        self.plugin_name = plugin_name or "plugin"
        self.table_prefix = f"plugin_{normalize_plugin_name(plugin_name)}_"

    # ── 对外 API ──

    def table(self, suffix: str) -> str:
        """拼出带前缀的表名（``table("task")`` → ``plugin_<name>_task``）。"""
        return f"{self.table_prefix}{(suffix or '').strip('_')}"

    def execute(self, sql: str, params: Tuple = ()) -> Tuple[bool, Any]:
        """执行一条语句，返回 ``(success, result|error)``（同 DatabaseManager 口径）。"""
        reason = self.check_sql(sql)
        if reason:
            return False, reason
        if self._check_access is not None:
            self._check_access()
        from ..connection import uses_gateway, _request

        if uses_gateway():
            return _request("plugin", "execute", self.plugin_name, sql, params)
        from ..bindings import operation
        DatabaseManager = operation("storage.databases")("DatabaseManager")

        return DatabaseManager().execute_sql(sql, tuple(params or ()))

    def execute_immediate(self, sql: str, params: Tuple = ()) -> Tuple[bool, Any]:
        """对插件命名空间内的一条 DML 立即提交，供不可丢失的追加日志使用。"""
        reason = self.check_sql(sql)
        if reason:
            return False, reason
        if self._check_access is not None:
            self._check_access()
        from ..connection import uses_gateway, _request

        if uses_gateway():
            return _request("plugin", "execute_immediate", self.plugin_name, sql, params)
        from ..bindings import operation
        DatabaseManager = operation("storage.databases")("DatabaseManager")

        return DatabaseManager().execute_sql_immediate(sql, tuple(params or ()))

    def execute_batch_immediate(self, statements) -> Tuple[bool, Any]:
        """将一组插件命名空间内的 DML 原子提交，保证多表状态一致。"""
        normalized = [(sql, tuple(params or ())) for sql, params in statements]
        for sql, _ in normalized:
            reason = self.check_sql(sql)
            if reason:
                return False, reason
        if self._check_access is not None:
            self._check_access()
        from ..connection import uses_gateway, _request

        if uses_gateway():
            return _request("plugin", "execute_batch_immediate", self.plugin_name, normalized)
        from ..bindings import operation
        DatabaseManager = operation("storage.databases")("DatabaseManager")

        return DatabaseManager().execute_sql_batch_immediate(normalized)

    def ensure_schema(self, statements) -> Tuple[bool, str]:
        """在一次事务内按需创建本插件的表和索引。保持立即写接口仅接受 DML。"""
        statements = tuple(statements)
        name = re.escape(self.table_prefix) + r"[A-Za-z0-9_]+"
        create = re.compile(
            rf"CREATE\s+(?:TABLE\s+IF\s+NOT\s+EXISTS\s+{name}|"
            rf"(?:UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+{name}\s+ON\s+{name})\s*\(",
            re.IGNORECASE | re.ASCII,
        )
        for sql in statements:
            if not isinstance(sql, str) or ";" in sql or not create.match(sql.strip()):
                return False, "仅允许按需创建当前插件的表和索引"
            if reason := self.check_sql(sql):
                return False, reason
        if self._check_access is not None:
            self._check_access()
        from ..connection import uses_gateway, _request

        if uses_gateway():
            return _request("plugin", "ensure_schema", self.plugin_name, statements)
        from ..bindings import operation
        DatabaseManager = operation("storage.databases")("DatabaseManager")

        try:
            with DatabaseManager().atomic_write() as conn:
                for sql in statements:
                    conn.execute(sql)
        except Exception as exc:
            return False, str(exc)
        return True, ""

    def query(self, sql: str, params: Tuple = ()) -> List[Dict[str, Any]]:
        """只读便捷入口：失败返回空列表（错误原因走日志，不打断调用方）。"""
        from loguru import logger

        ok, result = self.execute(sql, params)
        if not ok:
            logger.warning(f"[storage.db:{self.plugin_name}] 查询被拒或失败: {result}")
            return []
        return result if isinstance(result, list) else []

    # ── 校验 ──

    def check_sql(self, sql: str) -> str:
        """校验语句；通过返回空串，否则返回拒绝原因。"""
        text = (sql or "").strip()
        if not text:
            return "空语句"
        for stmt in self._split_statements(text):
            reason = self._check_statement(stmt)
            if reason:
                return reason
        return ""

    @staticmethod
    def _split_statements(sql: str) -> List[str]:
        """按分号拆分（'' 结尾的分号不产生空段）。"""
        return [s.strip() for s in sql.split(";") if s.strip()]

    def _check_statement(self, stmt: str) -> str:
        head = stmt.lstrip("( \n\t").split(None, 1)
        verb = head[0].lower() if head else ""
        if verb not in _ALLOWED_VERBS:
            return f"不允许的语句类型: {verb or '(空)'}"

        hit = _FORBIDDEN_RE.search(stmt)
        if hit is not None:
            return f"不允许的关键字: {hit.group(1).upper()}"

        tables = set(m.group(1) for m in _TABLE_REF_RE.finditer(stmt))
        tables.update(m.group(1) for m in _INDEX_ON_RE.finditer(stmt))
        # DROP INDEX 的索引名同样要求前缀：索引与表同处插件命名空间，
        # 不带前缀的名字可能属于主程序（idx_updated / idx_project）。
        tables.update(m.group(1) for m in _DROP_INDEX_RE.finditer(stmt))
        for name in tables:
            lowered = name.lower()
            if lowered.startswith("sqlite_"):
                return f"不允许访问系统表: {name}"
            if not lowered.startswith(self.table_prefix):
                return f"表名必须带 {self.table_prefix} 前缀: {name}"
        return ""
