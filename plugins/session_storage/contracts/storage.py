# -*- coding: utf-8 -*-
"""会话存储引擎契约 — 会话持久化后端可插拔（Phase A 只交付接口与 SQLite 默认实现，
消费方迁移在 Phase B）。方法签名与 SessionRepository 对齐。

Phase B 扩展：可选能力接口（消费方 isinstance 探测使用；引擎可不实现——
不支持时消费方安全降级）。"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class SessionStorageEngine(Protocol):
    """会话存储引擎接口"""

    id: str

    def save(self, session: Dict) -> bool: ...

    def get(self, session_id: str) -> Optional[Dict]: ...

    def get_all(self, limit: int = 100, offset: int = 0) -> List[Dict]: ...

    def get_by_project(self, project: str, limit: int = 100) -> List[Dict]: ...

    def get_projects(self) -> List[str]: ...

    def delete(self, session_id: str) -> bool: ...


@runtime_checkable
class SessionBranchSaveCapability(Protocol):
    """后台准备分支首写，在创建分支的同步调用范围内使用结果。"""

    def prepare_branch_save(self, messages: list) -> Any: ...


@runtime_checkable
class SessionHeaderCapability(Protocol):
    """单条会话的项目、工作树、模型和导航信息，不读取消息和压缩快照。"""

    def get_session_header(self, session_id: str) -> dict | None: ...


@runtime_checkable
class SessionBulkFullReadCapability(Protocol):
    """批量完整读取。每条会话的正文及扩展字段需来自同一版本，缺失和失败的 ID 省略。"""

    def get_full_messages_by_ids(self, session_ids: list[str]) -> dict[str, list[dict]]: ...


@runtime_checkable
class SessionFullReadCapability(Protocol):
    """在一次读取中返回包含扩展字段的会话。"""

    def get_full_session(self, session_id: str) -> dict | None: ...


@runtime_checkable
class SessionUsageReadCapability(Protocol):
    """用量核对只需要角色、时间、模型和 token_usage。读取失败不可返回空列表。"""

    def get_usage_messages(self, session_id: str) -> list[dict] | None: ...


@runtime_checkable
class SessionWindowCapability(Protocol):
    """按绝对下标或消息标识读取历史窗口。"""

    def get_message_window(
        self,
        session_id: str,
        *,
        before_index: int | None = None,
        limit: int = 60,
        content_limit: int = 0,
        message_around_id: str = "",
    ) -> dict: ...


@runtime_checkable
class SessionSearchCapability(Protocol):
    """返回每个会话最新的正文命中。None 表示索引不可用，调用方降级扫描。"""

    def search_session_content(
        self,
        query: str,
        *,
        session_ids: list[str],
        limit: int,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> list[dict] | None: ...


@runtime_checkable
class SessionChangeCapability(Protocol):
    """同一引擎内比较会话列表是否变化。"""

    def session_change_token(self) -> tuple | None: ...


@runtime_checkable
class SessionStreamCapability(Protocol):
    """将每个已交付的正文或推理片段绑定到当前已提交版本。"""

    def append_stream_part(self, session_id: str, field: str, piece: str, model: str, config: str) -> bool: ...


@runtime_checkable
class SessionTitleCapability(Protocol):
    """可选能力：更新会话标题"""

    def update_session_title(self, session_id: str, title: str) -> bool: ...


@runtime_checkable
class SessionCountsCapability(Protocol):
    """可选能力：按项目统计会话数量"""

    def get_session_counts(self) -> Dict[str, int]: ...


@runtime_checkable
class InputHistoryCapability(Protocol):
    """可选能力：输入历史（最新在前）"""

    def get_input_history(self, limit: int = 100) -> Optional[List[Dict[str, Any]]]: ...

    def add_input_history(self, content: str, attachments: Optional[list] = None) -> bool: ...

@runtime_checkable
class SessionBulkGetCapability(Protocol):
    """可选能力：按 session_id 批量取回会话（I6 引用会话 N+1 消除）。

    与 SessionTitleCapability 同构的可选能力：引擎可不实现；消费方
    （session_reference）isinstance 探测，不支持时安全降级逐个 get()。
    本 Protocol 不进入 SessionStorageEngine 主契约，多存储插件零波及。

    约定签名：get_by_ids(session_ids) -> Dict[session_id, session_dict]，
    查不到 / 失败的 id 不出现在结果中。
    """

    def get_by_ids(self, session_ids: List[str]) -> Dict[str, Dict]: ...
