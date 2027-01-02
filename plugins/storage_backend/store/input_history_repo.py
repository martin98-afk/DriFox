# -*- coding: utf-8 -*-
"""
输入历史仓储 - 管理用户输入历史记录（支持附件路径）
"""
from copy import deepcopy
from datetime import datetime
from typing import List, Optional

import orjson
from loguru import logger


def history_text(text):
    return text if "\n" in text and text.strip() else text.strip()


def _entry(text, paths=None, refs=None):
    item = {"text": history_text(text), "attachments": list(paths or [])}
    if refs:
        item["_session_refs"] = deepcopy(refs)
    return item


def _normalized(item):
    if isinstance(item, dict):
        return _entry(str(item.get("text") or ""), item.get("attachments"), item.get("_session_refs"))
    return _entry(str(item))


def merge_history(cache, text, paths=None, limit=100, *, session_refs=None):
    """与仓储共用相邻去重键。引用身份不同的同名会话不能合并。"""
    item = _entry(text or "", paths, session_refs)
    if (not item["text"] and not paths) or (cache and _normalized(cache[0]) == item):
        return cache
    return [item, *cache[:limit - 1]]


def seed_history(current, history):
    """异步读可能已经包含部分在途写入，按连续重叠段拼接，保留非相邻重复。"""
    size = InputHistoryRepository.MAX_COUNT
    left = list(map(_normalized, current[:size]))
    right = list(map(_normalized, history[:size]))
    overlap = min(len(left), len(right))
    while overlap and left[-overlap:] != right[:overlap]:
        overlap -= 1
    return (current + history[overlap:])[:size]


class InputHistoryRepository:
    """用户输入历史数据仓储"""

    TABLE_NAME = "input_history"
    MAX_COUNT = 100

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
        item = _entry(content, attachments, session_refs)
        content = item["text"]
        paths = item["attachments"]
        payload = {"paths": paths, "refs": session_refs} if session_refs else paths
        latest = self._get_latest()
        if latest is not None and _normalized(self._decode(latest)) == item:
            return True
        attrs_json = orjson.dumps(payload).decode("utf-8")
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

    def get_all(self, limit: int = 100) -> Optional[List[dict]]:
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
        return [self._decode(row) for row in result or ()]

    @staticmethod
    def _decode(row):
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
        return entry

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
