from typing import Dict, List, Optional


class BuiltInNoopStorageEngine:
    """内置兜底存储引擎 — 不持久化；返回安全空值，主链路不抛错。

    ⚠ 会话写入/读取都将丢失，仅在 system 插件整体被禁/加载失败的极端情况下生效。
    sqlite 系统插件正常加载时本类永远不会被构造（registry.get_active 先命中 sqlite）。
    """

    id = "__builtin_noop__"
    is_initialized = False

    def save(self, session: Dict) -> bool:
        return False  # 写入失败（不抛错）

    def get(self, session_id: str) -> Optional[Dict]:
        return None

    def get_all(self, limit: int = 100, offset: int = 0) -> List[Dict]:
        return []

    def get_by_project(self, project: str, limit: int = 100) -> List[Dict]:
        return []

    def get_projects(self) -> List[str]:
        return []

    def delete(self, session_id: str) -> bool:
        return False
