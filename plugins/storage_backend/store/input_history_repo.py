# -*- coding: utf-8 -*-
"""
输入历史仓储 - 管理用户输入历史记录（支持附件路径）
"""
from datetime import datetime
from typing import List, Optional

import orjson
from loguru import logger


class InputHistoryRepository:
    """用户输入历史数据仓储"""

    TABLE_NAME = "input_history"
    MAX_COUNT = 50

    def __init__(self, db_manager):
        self._db = db_manager
        self._ensure_attachments_column()

    def _ensure_attachments_column(self):
        """迁移：为旧表追加 attachments TEXT 列（JSON 数组）"""
        try:
            self._db.execute_sql(
                f"ALTER TABLE {self.TABLE_NAME} ADD COLUMN attachments TEXT DEFAULT '[]'"
            )
        except Exception:
            pass  # 列已存在，忽略

    @property
    def is_initialized(self) -> bool:
        return self._db is not None and self._db.is_connected

    def create_table(self) -> bool:
        """创建 input_history 表"""
        success, _ = self._db.create_table(self.TABLE_NAME, [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "content", "type": "TEXT", "not_null": True},
            {"name": "attachments", "type": "TEXT", "default": "[]"},
            {"name": "created_at", "type": "TEXT"},
        ])
        return success

    def add(self, content: str, attachments: Optional[List[str]] = None, *, session_refs=None) -> bool:
        """添加一条输入历史（相邻重复自动跳过）

        Args:
            content: 用户输入的文本
            attachments: 附件文件路径列表（可选）
        """
        if not isinstance(content, str) or (not content.strip() and not attachments):
            return False
        # 多行正文按原文去重和保存，避免改变首行缩进、末尾换行及会话引用坐标。
        if "\n" not in content or not content.strip():
            content = content.strip()
        # 相邻去重：最新一条完全相同则跳过
        # 旧记录维持路径数组；有会话引用才写结构化载荷，绝不把 ID 当文件路径。
        payload = {"paths": attachments or [], "refs": session_refs} if session_refs else attachments or []
        attrs_json = orjson.dumps(payload).decode("utf-8")
        latest = self._get_latest()
        if latest is not None:
            same_text = (latest.get("content") or "") == content
            latest_attrs = latest.get("attachments") or "[]"
            if same_text and latest_attrs == attrs_json:
                return True
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        success, _ = self._db.insert_data(self.TABLE_NAME, {
            "content": content,
            "attachments": attrs_json,
            "created_at": now,
        })
        if success:
            self._trim_excess()
        return success

    def _get_latest(self) -> Optional[dict]:
        """获取最新一条记录，没有则返回 None"""
        success, result = self._db.execute_sql(
            f'SELECT content, attachments FROM {self.TABLE_NAME} ORDER BY id DESC LIMIT 1'
        )
        if success and result:
            return result[0]
        return None

    def get_all(self, limit: int = 50) -> Optional[List[dict]]:
        """获取最近的输入历史（最新在前）

        Returns:
            list[dict]: 每个元素含 ``text`` 和 ``attachments`` 键。
                        旧条目（无 attachments 列）自动返回空附件列表。
            None: 查询失败（SQL 失败 / 连接异常）——区别于合法空历史的 []，
                  调用方应保持现状待重试，不得当空数据覆盖。
        """
        success, result = self._db.execute_sql(
            f'SELECT content, attachments FROM {self.TABLE_NAME} ORDER BY id DESC LIMIT ?',
            (limit,)
        )
        if not success:
            # 查询失败 ≠ 空历史：返回 None 让调用方保持可重试（启动瞬时
            # disk I/O error 曾被静默转成空列表，上下键历史直到用户发消息
            # 才恢复）。
            logger.warning(f"[InputHistoryRepository] get_all 查询失败: {result}")
            return None
        if result:
            entries = []
            for row in result:
                text = row.get("content", "")
                raw_attachments = row.get("attachments")
                attachments = []
                refs = None
                if raw_attachments:
                    try:
                        attachments = orjson.loads(raw_attachments)
                        if isinstance(attachments, dict):
                            refs = attachments.get("refs")
                            attachments = attachments.get("paths")
                        if not isinstance(attachments, list):
                            attachments = []
                    except orjson.JSONDecodeError:
                        attachments = []
                entry = {"text": text, "attachments": attachments}
                if isinstance(refs, list) and refs:
                    entry["_session_refs"] = refs
                entries.append(entry)
            return entries
        return []

    def _trim_excess(self):
        """超出 MAX_COUNT 时删除最旧的记录"""
        success, result = self._db.execute_sql(
            f'SELECT COUNT(*) as cnt FROM {self.TABLE_NAME}'
        )
        if success and result:
            count = result[0]["cnt"]
            if count > self.MAX_COUNT:
                self._db.execute_sql(
                    f'DELETE FROM {self.TABLE_NAME} WHERE id IN ('
                    f'SELECT id FROM {self.TABLE_NAME} ORDER BY id ASC LIMIT ?)',
                    (count - self.MAX_COUNT,)
                )
