# -*- coding: utf-8 -*-
"""
项目工作目录管理模块

职责（很薄，只是仓储门面）：
- 项目工作目录 - 每项目一个当前 cwd（project_workdir 表）

历史：
- 「条目记忆」(Entry Memories) 与 prompt 记忆注入已随长期记忆系统下线，
  记忆/经验由 assistant_hub 插件接管；entry_memories 表不再读写。
- 「关键文档」表（项目文件/URL 关联列表 + 工作目录标记）已下线，
  工作目录改由 project_workdir 表独立承载。
- 项目笔记已交由 BuildSystemPrompt hook (read_project_notes) 从 AGENTS.md 读取注入。
"""

import os
from typing import Any, Dict, Optional

from loguru import logger


class MemoryManagerCore:
    """项目工作目录管理器核心类（全局单例，跨窗口共享）"""

    _instance = None

    @classmethod
    def get_instance(cls) -> "MemoryManagerCore":
        """获取全局唯一的 MemoryManagerCore 实例"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        self._workdir_repo = None
        self._init_storage()

    def _init_storage(self):
        """工作目录的存储实现归引擎所有，调用方只使用项目操作。"""
        from .backend import get_session_storage

        try:
            self._workdir_repo = getattr(get_session_storage(), "project_workdir", None)
        except Exception as exc:
            logger.warning(f"[MemoryManager] 工作目录服务不可用: {exc}")

    @property
    def project_workdir(self) -> Optional[Any]:
        """获取项目工作目录仓储"""
        return self._workdir_repo

    # ==================== 项目工作目录 API ====================

    def get_project_workspaces(self, project: str) -> list[str]:
        """读取项目绑定，第一项为默认工作目录。"""
        if not self._workdir_repo:
            raise RuntimeError("工作区存储不可用")
        return self._workdir_repo.get_workspaces(project)

    def additional_workspaces(self, project: str, workdir: str) -> list[str]:
        """仅当会话在主工作区中时补充绑定，独立工作树保持隔离。"""
        if not project or not workdir or not self._workdir_repo:
            return []
        try:
            roots = self.get_project_workspaces(project)
            if roots and os.path.normcase(os.path.normpath(roots[0])) == os.path.normcase(os.path.normpath(workdir)):
                return roots[1:]
        except Exception as e:
            logger.warning(f"[MemoryManager] 读取附加工作区失败: {e}")
        return []

    def set_project_workspaces(self, project: str, paths: list[str]) -> bool:
        return bool(self._workdir_repo and self._workdir_repo.set_workspaces(project, paths))

    def get_working_directory(self, project: str) -> Optional[str]:
        """获取项目工作目录；未设置返回 None"""
        if not self._workdir_repo or not project:
            return None
        return self._workdir_repo.get(project)

    def set_working_directory(self, project: str, path: str) -> bool:
        """设置项目工作目录（path 为空或 "clear" 等价于清除）"""
        if not self._workdir_repo or not project:
            return False
        return self._workdir_repo.set(project, path)

    def clear_working_directory(self, project: str) -> bool:
        """清除项目工作目录"""
        if not self._workdir_repo or not project:
            return False
        return self._workdir_repo.clear(project)

    def list_working_directories(self) -> Dict[str, str]:
        """全部项目工作目录映射 {project: path}"""
        if not self._workdir_repo:
            return {}
        return self._workdir_repo.list_all()
