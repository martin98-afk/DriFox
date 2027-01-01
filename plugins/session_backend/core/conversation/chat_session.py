"""
ChatSession & SessionManager - 会话管理模块

负责 DriFox 聊天会话的创建、存储、压缩和生命周期管理。

主要组件：
- ChatSession: 单个会话的数据模型，包含消息历史、元数据和压缩状态
- SessionManager: 会话集合管理器，提供会话的增删改查、SQLite 持久化和自动压缩功能

设计要点：
- 内存缓存：SessionManager 在内存中缓存最近活跃的会话（默认最多 15 个）
- 持久化：会话通过 SQLite 数据库长期存储，加载时采用懒加载策略
- 压缩合并：支持多轮对话的历史压缩合并（保留摘要或固定尾部）
"""

import time
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from loguru import logger

from ...dependencies import activity_api
handoff_content_from_message = activity_api.handoff_content_from_message
from .message_content import (
    _is_hook_message,
    consolidate_messages,
    invalidate_consolidate_cache,
    normalize_message,
    team_mail_envelope,
)
from ...dependencies import base_tokens

# 内存泄漏修复：会话消息数软限制
MAX_SESSION_MESSAGES = 500

# 默认最大缓存会话数（内存中同时保留的会话）——与 ConversationService 的最大并发对话数（32）对齐
DEFAULT_MAX_CACHED_SESSIONS = 32

# 常驻消息体的会话数（当前会话 + 最近访问的前 N-1 个）。
# 其余会话只保留元数据，消息体释放后按需从 SQLite 重载。
# [MEM] 实测（tools/diag_session_mem_probe.py，dev 库 283MB / 1721 会话）：
#   15 个最大会话全量常驻 = RSS +126.8MB（单会话最大 +26.9MB / 228 条）；
#   单会话反序列化重载 22-56ms，用户无感。
# 保留 3 个常驻 → 稳态约 55-60MB，省 ~70MB，且会话对象与索引结构不变。
DEFAULT_KEEP_MESSAGES = 3

# 未生成真实标题时 name / topic_summary 的占位形态（"对话 MM-DD HH:MM"）。
# 唯一真相：ChatSession 初始化与 set_topic_summary 都按此前缀判定，
# 外部（标题生成守卫）也必须用同一口径，否则「非空」会把占位标题误当已有标题。
DEFAULT_TITLE_PREFIX = "对话 "


def is_default_title(text: str) -> bool:
    """标题是否为占位值（空串或 "对话 MM-DD HH:MM" 形态，即尚未生成真实标题）。"""
    value = str(text or "")
    return not value or value.startswith(DEFAULT_TITLE_PREFIX)


class ChatSession:
    def __init__(self, name: str = None, messages: Optional[List[Dict]] = None):
        self.session_id: str = uuid.uuid4().hex
        self.name = name or f"{DEFAULT_TITLE_PREFIX}{datetime.now().strftime('%m-%d %H:%M')}"
        # 消息体惰性重载器：由 SessionManager 注入（按 session_id 从 SQLite 重读）
        self._messages_loader: Optional[Callable[[str], Optional[List[Dict]]]] = None
        self._messages_released: bool = False
        # 赋值走 property setter（不加类型注解，避免与 property 声明冲突）
        self.messages = self._normalize_session_history(messages or [])
        # topic_summary 初始化为 name 的副本，确保首次保存时 title 字段不为空
        self.topic_summary: str = self.name
        self.user_edited_title: bool = False  # 用户是否手动编辑过标题
        self.created_at: str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.last_updated: str = self.created_at
        self.message_count: int = len(self.messages)
        self.compaction_state: Dict = self._default_compaction_state()
        self.compaction_cache: Dict = self._default_compaction_cache()
        self.system_prompt: str = ""
        self._system_prompt_workdir: Optional[str] = None  # 恢复旧会话后首次发送时重新确认项目指令
        self._system_prompt_agent: str = ""  # 缓存 system prompt 对应的 agent 名
        self.metadata: Dict[str, Any] = {}  # 扩展元数据（如模型/Agent 覆盖）
        self.context_usage: int = 0  # 消息列表估算 token 总数，保存时计算
        self.last_api_prompt_tokens: int = 0  # 最近一次 API 返回的 prompt_tokens，作为上下文占用权威值
        self.last_api_message_count: int = 0  # 上次 API 调用时的 session.messages 长度，用于增量估算
        # last_api_prompt_tokens 是否来自真实 API usage（非本地估算）。
        # 三态语义（⚠️ 不能用 bool + 默认 False，否则老记录会被误判为"本地估算"而丢弃权威值）：
        #   True  = 来自 API usage，可直接作为权威占用值
        #   False = 来自本地估算（口径与全量消息数不匹配，不能当权威值）
        #   None  = 未知（老数据无此列 / 未记录）→ 按"可用"处理，与 True 同
        self.last_api_prompt_from_usage: Optional[bool] = None
        # API usage 自适应校准因子：真实 token = 本地原始估算 * 该值（详见
        # token_estimator.blend_calibration）。按模型隔离，换模型即失效。
        self.token_calibration: float = 0.0  # <=0 表示尚未校准（回退 1.0）
        self.token_calibration_model: str = ""
        # 🛡️ 首发项目快照：用户在哪个项目下首发的对话。
        # 用于"对话进行中切换项目导致落盘错存"bug 的兜底：
        # 一旦锁定不再改变，即使后续切换项目，会话仍归属首发项目。
        self.originating_project: str = ""
        # 临时会话标记：临时对话页内新建的会话不落盘、不进历史
        self.is_temp: bool = False
        # 本轮是否逐批回传工具结果，仅供执行时使用，不持久化。
        self.checkpoint_tools: bool = False
        # 仅当前空白草稿有效，首次保存后以历史库中的 pinned 为准。
        self.pin_on_first_save: bool = False
        self.sidebar_section_draft: str = ""
        # [PERF T33] 发送前处理缓存版本号：消息列表内容/顺序任何变化都自增，
        # 供 ContextBudgetAllocator 的 consolidate+token 估算缓存做失效判定。
        # 缓存本身不持久化（to_dict 不输出），进程内复用。
        self._messages_version: int = 0
        self._send_prep_cache: Optional[Dict] = None

    @staticmethod
    def _default_compaction_state() -> Dict:
        return {
            "active": False,
            "source": "",
            "kind": "",
            "original_count": 0,
            "summarized_count": 0,
            "kept_count": 0,
            "summary_count": 0,
            "note": "",
        }

    @staticmethod
    def _default_compaction_cache() -> Dict:
        return {
            "active": False,
            "kind": "",
            "cutoff_index": 0,
            "source_message_count": 0,
            "summarized_count": 0,
            "tail_count": 0,
            "budget_tokens": 0,
            "summary_message": None,
            "generated_at": "",
        }

    # ── 消息体：惰性重载（内存治理）──────────────────────────────
    @property
    def messages(self) -> List[Dict[str, str]]:
        """消息列表。已释放时经 loader 自动重载，对调用方透明。"""
        if self._messages_released:
            self._reload_messages()
        return self._messages

    @messages.setter
    def messages(self, value: Optional[List[Dict]]) -> None:
        if hasattr(self, "_messages"):
            self._discard_message_caches()
        self._messages = value or []
        self._messages_released = False
        # [PERF T33] 赋值路径统一失效（覆盖 set_messages 之外的直写点，
        # 如 main_widget 分支会话创建）。__init__ 首次赋值时版本字段尚未创建，
        # 用 hasattr 防御（该路径必然冷启动，缓存本就是 None）。
        if hasattr(self, "_messages_version"):
            self.bump_messages_version()

    @property
    def messages_released(self) -> bool:
        """消息体是否已释放（仅保留元数据，访问时重载）。"""
        return self._messages_released

    def _reload_messages(self) -> None:
        """从 loader 重载消息体。失败或 loader 不可用时保持 released，不静默变空。"""
        loader = self._messages_loader
        if loader is None:
            return
        try:
            loaded = loader(self.session_id)
            if loaded is None:
                return
            if not isinstance(loaded, list):
                raise ValueError("重载器未返回消息列表")
            # 整段解析成功后才替换。否则下一次追加或保存会永久丢掉坏行及其上下文。
            self._messages = self._normalize_session_history(loaded, strict=True)
        except Exception as e:
            logger.warning(f"[ChatSession] 重载会话消息失败 {self.session_id[:8]}: {e}")
            return
        self.message_count = len(self._messages)
        self._messages_released = False
        self.bump_messages_version()

    def ensure_messages(self, *, required: bool = False) -> None:
        """读视图可等待下次重载，写入与发送不能把释放时的空列表当成真实历史。"""
        if self._messages_released:
            self._reload_messages()
            if required and self._messages_released:
                raise RuntimeError("暂时无法读取会话历史，请稍后重试")

    def _discard_message_caches(self) -> None:
        """完整替换或释放后，旧列表的增量游标和首问判断都已失效。"""
        self.__dict__.pop("_provider_backfill_upto", None)
        self.__dict__.pop("_has_user_message_cached", None)
        if self._messages:
            invalidate_consolidate_cache(self._messages, release=True)
        self._send_prep_cache = None

    def release_messages(self) -> int:
        """释放消息体（保留元数据与 message_count），返回释放的条数。

        前置条件：已注入 loader，否则拒绝释放（数据不可恢复就不释放）。
        临时会话不落盘、loader 重载不到，释放即丢消息，一律拒绝。
        """
        if self._messages_released or not self._messages:
            return 0
        if self._messages_loader is None or getattr(self, "is_temp", False):
            return 0
        released = len(self._messages)
        self.message_count = released
        # 失效旧列表投影，但不递增内容版本。释放后从 SQLite 重载的是同一份内容。
        self._discard_message_caches()
        self._messages = []
        self._messages_released = True
        return released

    def _normalize_session_history(self, messages: list[dict], *, strict: bool = False) -> list[dict]:
        """会话可追加消息，不能直接持有规范化缓存的列表。读入时修复旧版重复的输入段。"""
        owned = []
        previous_user = None
        # 只在本次重建期间索引长工具输出。等长的不同结果交替出现时也可复用。
        tool_texts: dict[str, str] = {}
        # 输入来自读库或 worker 快照，只使用一次。直接写入会话自己的列表，
        # 避免缓存一个在释放会话时无法通过 self._messages 找到的临时投影。
        for raw in messages:
            msg = normalize_message(raw)
            if not msg:
                if strict:
                    raise ValueError("重载的会话包含无法识别的消息")
                continue
            if msg["role"] == "tool":
                text = msg["content"]
                if type(text) is str and len(text) >= 512:
                    if len(tool_texts) >= 4096:
                        tool_texts.clear()
                    msg["content"] = tool_texts.setdefault(text, text)
            # 规范化只为用户消息保留有效的非空轮次 ID。
            if msg.get("_turn_id"):
                if previous_user is not None and msg == owned[previous_user]:
                    # 旧快照会重放一段完全相同的「提问前 hook + 带 ID 的提问」。
                    # 只折叠可逐条核对的副本；有回复、不同 ID 或内容冲突时保留原记录。
                    hooks = owned[previous_user + 1 :]
                    start = previous_user - len(hooks)
                    if (
                        start >= 0
                        and all(_is_hook_message(m) for m in hooks)
                        and hooks == owned[start:previous_user]
                    ):
                        del owned[previous_user + 1 :]
                        continue
                previous_user = len(owned)
            owned.append(msg)
        handoff_index = -1
        handoff_content = ""
        for index, msg in enumerate(owned):
            if msg.get("_handoff_received") and msg.get("_hook_event") == "SessionStart":
                handoff_content = handoff_content_from_message(msg)
                if handoff_content:
                    handoff_index = index
                    break
        if handoff_content:
            for msg in owned[handoff_index + 1 :]:
                events = msg.get("_context_activity")
                if not isinstance(events, list):
                    continue
                filled = False
                for event in events:
                    if isinstance(event, dict) and event.get("kind") == "handoff" and not event.get("content"):
                        event["content"] = handoff_content
                        filled = True
                        break
                if filled:
                    break
        return owned

    def get_context_messages(self) -> List[Dict[str, str]]:
        # 待消费的插话和子代理来信仍需持久化，但不能提前发给模型。
        return consolidate_messages(self.messages, owner=self, exclude_pending=True)

    def set_messages(self, messages: List[Dict], preserve_compaction: bool = False):
        # 赋值经 property setter，已自带 bump_messages_version（T33）
        # 整体提交也可能只改动中间一条，不能命中只检查尾部的追加缓存。
        invalidate_consolidate_cache(messages)
        self.messages = self._normalize_session_history(messages or [])
        checkpoint = self.compaction_cache
        if not checkpoint.get("prefix_digest"):
            checkpoint = checkpoint.get("clips") or {}
        if not preserve_compaction and checkpoint.get("prefix_digest"):
            # worker 始终回传完整历史。只有摘要覆盖的原文仍完全相同时才能重放。
            from ...dependencies import requests
            request_history = requests.request_history
            from ...dependencies import context_policy_api
            checkpoint_matches = context_policy_api.checkpoint_matches

            if original := self.compaction_cache.get("session_digest"):
                checkpoint = {
                    **checkpoint,
                    "prefix_digest": original,
                    "cutoff_index": self.compaction_cache.get("session_cutoff", checkpoint["cutoff_index"]),
                }
            preserve_compaction = checkpoint_matches(request_history(self.messages), checkpoint)
        if self.last_api_message_count > len(self.messages) or (
            not preserve_compaction and self.compaction_cache.get("active")
        ):
            self._reset_prompt_usage()
        if not preserve_compaction:
            self.reset_compaction_cache()
            self.reset_compaction_state()
        self._update_timestamp()

    def bump_messages_version(self) -> None:
        """消息版本自增 + 发送前缓存失效（消息写入路径统一调用）。"""
        self._messages_version += 1
        self._send_prep_cache = None

    def add_assistant_message(self, content: str, model_name: str = None, provider_name: str = None):
        msg = {
            "role": "assistant",
            "content": content,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            # 毫秒级时间戳：``timestamp`` 只有秒级精度，同秒连发的多条消息
            # 排不出先后（轨迹/耗时分析需要）。消费方：agent_trace 插件。
            "ts_ms": int(time.time() * 1000),
        }
        if model_name:
            msg["model_name"] = model_name
        if provider_name:
            msg["provider_name"] = provider_name
        self.ensure_messages(required=True)
        self.messages.append(msg)
        # 追加操作不走全量 consolidate，由持久化层在 save 时统一做
        self.bump_messages_version()
        self._update_timestamp()

    def add_user_message(self, content, **kwargs):
        """添加用户消息，支持 str 和 list（multimodal content）"""
        hook_injected = kwargs.get("_hook_injected") is True
        msg = {
            "role": "user",
            "content": content,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ts_ms": int(time.time() * 1000),  # 毫秒级，同秒连发时用于排序（见上）
        }
        if not hook_injected:
            msg["_turn_id"] = kwargs.get("_turn_id") or uuid.uuid4().hex
        delivery_id = kwargs.get("_delivery_id")
        if isinstance(delivery_id, str) and delivery_id:
            msg["_delivery_id"] = delivery_id
        if kwargs.get("_hook_injected") is True:
            msg["_hook_injected"] = True
        if kwargs.get("_interject_pending") is True:
            msg["_interject_pending"] = True
        if kwargs.get("params"):
            msg["params"] = kwargs["params"]
        hook_event = kwargs.get("_hook_event")
        if hook_event:
            msg["_hook_event"] = hook_event
        if hook_event == "TeamMail" and kwargs.get("_team_mail"):
            msg["_team_mail"] = team_mail_envelope(kwargs["_team_mail"])
        sm_meta = kwargs.get("_subagent_mail")
        if isinstance(sm_meta, dict) and sm_meta:
            msg["_subagent_mail"] = dict(sm_meta)
        # 用户主动添加的媒体路径供 UI 恢复缩略图，视觉请求序列化时也用于标注图片来源。
        atts = kwargs.get("_image_attachments")
        if isinstance(atts, list) and atts:
            msg["_image_attachments"] = [str(p) for p in atts if p]
        # 原始输入元数据：全量附件路径 + 占位符形式正文（发送构建前的 toPlainText），
        # 供「撤销到这里」回填时保真还原 chips 与胶囊（消息级字段，不泄漏给 API）
        input_atts = kwargs.get("_input_attachments")
        if isinstance(input_atts, list) and input_atts:
            msg["_input_attachments"] = [str(p) for p in input_atts if p]
        if refs := kwargs.get("_session_refs"):
            msg["_session_refs"] = refs
            if isinstance(kwargs.get("_session_snapshots"), dict):
                msg["_session_snapshots"] = kwargs["_session_snapshots"]
        raw_text = kwargs.get("_raw_input_text")
        if isinstance(raw_text, str) and (raw_text or msg.get("_input_attachments")):
            msg["_raw_input_text"] = raw_text
        self.ensure_messages(required=True)
        self.messages.append(msg)
        # 追加操作不走全量 consolidate，由持久化层在 save 时统一做
        self.bump_messages_version()
        self._update_timestamp()

    def _update_timestamp(self):
        self.last_updated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        messages = self.messages
        self.message_count = len(messages)
        # 后续追加的用量在保存时统一计算，清空时立即解除旧估算。
        if not messages:
            self.context_usage = 0
        elif self.context_usage == 0:
            self.context_usage = base_tokens.count_messages_tokens(messages)

    def set_topic_summary(self, summary: str):
        self.topic_summary = summary
        # 同步更新 name，使 DB 保存时 title 字段一致
        if summary and not summary.startswith(DEFAULT_TITLE_PREFIX):
            self.name = summary

    def record_prompt_usage(self, token_count: int, from_api: bool) -> None:
        """记录发起请求的会话及计量边界，与前端当前选中的标签页无关。"""
        self.last_api_prompt_tokens = token_count
        self.last_api_message_count = len(self.messages)
        self.last_api_prompt_from_usage = from_api

    def _reset_prompt_usage(self) -> None:
        self.last_api_prompt_tokens = self.last_api_message_count = 0
        self.last_api_prompt_from_usage = None

    def install_context_checkpoint(self, checkpoint: Dict) -> None:
        """在发起请求的会话上安装检查点，避免切换标签时写入其他会话。"""
        # 新摘要生效至本轮 API 返回之间，旧输入用量已不适用于当前前缀。
        if not checkpoint.get("prompt_usage") and checkpoint != self.compaction_cache:
            self._reset_prompt_usage()
        self.set_compaction_cache(checkpoint)
        self.set_compaction_state(checkpoint.get("state"))
        self._send_prep_cache = None

    def set_compaction_state(self, state: Optional[Dict] = None):
        merged = self._default_compaction_state()
        if state:
            merged.update(state)
        self.compaction_state = merged

    def reset_compaction_state(self):
        self.compaction_state = self._default_compaction_state()

    def set_compaction_cache(self, cache: Optional[Dict] = None):
        merged = self._default_compaction_cache()
        if cache:
            merged.update(cache)
        self.compaction_cache = merged

    def reset_compaction_cache(self):
        self.compaction_cache = self._default_compaction_cache()

    def invalidate_compaction(self):
        self.reset_compaction_cache()
        self.reset_compaction_state()

    def get_recent_messages(self, count: int = 10) -> List[Dict]:
        return self.messages[-count:] if self.messages else []

    def clear(self):
        # 清空无需把已经释放的历史重新读回，也不能让工作线程继续缓存旧正文。
        self._discard_message_caches()
        self._messages.clear()
        self._messages_released = False
        self.bump_messages_version()
        self.topic_summary = ""
        self.invalidate_compaction()
        self._reset_prompt_usage()
        self._update_timestamp()

    def to_dict(self, consolidated: bool = True) -> Dict:
        """转换为字典

        Args:
            consolidated: 是否在导出时调用 consolidate_messages。
                          save 路径传 True，临时读取传 False 以节省性能。
        """
        if consolidated:
            self.ensure_messages(required=True)
        # [B1] owner=self：save 路径投影同样挂探针
        msgs = consolidate_messages(self.messages, owner=self) if consolidated else self.messages
        return {
            "session_id": self.session_id,
            "name": self.name,
            "messages": msgs,
            "topic_summary": self.topic_summary,
            "created_at": self.created_at,
            "last_updated": self.last_updated,
            "message_count": len(msgs),
            "compaction_state": self.compaction_state,
            "compaction_cache": self.compaction_cache,
            "system_prompt": self.system_prompt,
            "user_edited_title": self.user_edited_title,
            "metadata": self.metadata,
            "context_usage": self.context_usage,
            "last_api_prompt_tokens": self.last_api_prompt_tokens,
            "last_api_message_count": self.last_api_message_count,
            "last_api_prompt_from_usage": self.last_api_prompt_from_usage,
            "token_calibration": self.token_calibration,
            "token_calibration_model": self.token_calibration_model,
            "originating_project": self.originating_project,
            "is_temp": self.is_temp,
        }

    def api_usage_dict(self) -> Dict[str, Any]:
        """导出「API 权威上下文占用」字段，供所有保存链透传。

        保存路径（history_manager.save_session / update_session）对这些字段
        一律按「None → 保留现值」处理，因此调用方必须显式带上，否则每保存
        一次就会把 API 返回的精确 prompt_tokens 清零 —— 历史会话加载后只能
        退回本地估算（与真实值差几倍）。
        """
        return {
            "last_api_prompt_tokens": self.last_api_prompt_tokens,
            "last_api_message_count": self.last_api_message_count,
            "last_api_prompt_from_usage": self.last_api_prompt_from_usage,
            "token_calibration": self.token_calibration,
            "token_calibration_model": self.token_calibration_model,
        }

    @classmethod
    def from_dict(cls, data: Dict) -> "ChatSession":
        # 使用 data 中的 name 或 topic_summary 初始化（两者在 DB 层已统一）
        raw_name = data.get("name") or data.get("topic_summary") or data.get("name", "")
        session = cls(name=raw_name, messages=data.get("messages", []))
        session.session_id = data.get("session_id") or session.session_id
        # 通过 set_topic_summary 同步 name 和 topic_summary
        summary = data.get("topic_summary", "")
        if summary:
            session.set_topic_summary(summary)
        session.created_at = data.get("created_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        session.last_updated = data.get("last_updated", session.created_at)
        session.message_count = len(session.messages)
        session.set_compaction_state(data.get("compaction_state"))
        session.set_compaction_cache(data.get("compaction_cache"))
        session.system_prompt = data.get("system_prompt", "") or ""
        session.metadata = data.get("metadata", {}) or {}
        session.user_edited_title = data.get("user_edited_title", False)
        session.context_usage = data.get("context_usage", 0)
        session.last_api_prompt_tokens = data.get("last_api_prompt_tokens", 0)
        session.last_api_message_count = data.get("last_api_message_count", 0)
        # 三态：键缺失（老记录）→ None（"未知"，按可用处理），不能用 False
        measured = data.get("last_api_prompt_from_usage")
        session.last_api_prompt_from_usage = None if measured is None else bool(measured)
        session.token_calibration = float(data.get("token_calibration", 0) or 0)
        session.token_calibration_model = str(data.get("token_calibration_model", "") or "")
        session.originating_project = data.get("originating_project", "") or ""
        # 旧记录无此字段时默认 False，兼容
        session.is_temp = bool(data.get("is_temp", False))
        return session

    def set_user_edited_title(self, edited: bool = True):
        """标记标题已被用户编辑，后续不会自动覆盖"""
        self.user_edited_title = edited


class SessionManager:
    # 类默认值兼容热更新前已存在、仍使用逐条回调的会话管理器。
    _history_release: Callable[[set[str]], object] | None = None

    def __init__(self, max_cached: int = DEFAULT_MAX_CACHED_SESSIONS,
                 keep_messages: int = DEFAULT_KEEP_MESSAGES):
        super().__init__()
        self.sessions: List[ChatSession] = []
        self._last_access: Dict[str, float] = {}  # session_id -> last access time (timestamp)
        self.max_cached_sessions: int = max_cached
        self.keep_messages: int = keep_messages
        self._messages_loader: Optional[Callable[[str], Optional[List[Dict]]]] = None
        # [MEM] 批 IV：淘汰回调（evict 时整会话被丢弃，由宿主注入全局释放钩子）
        self._on_evict: Optional[Callable[[str], None]] = None
        # 运行中会话的 pin 谓词：返回 True 的会话不淘汰、不释放消息体（并发对话安全）
        self._pin_predicate: Optional[Callable[[str], bool]] = None
        self.current_index = -1

    # ── 消息体惰性重载（内存治理）──────────────────────────────
    def set_messages_loader(self, loader) -> None:
        """注入消息体重载器。未注入时一律不释放（数据不可恢复就不释放）。"""
        self._messages_loader = loader
        for s in self.sessions:
            s._messages_loader = loader

    def set_on_evict(self, hook: Callable[[str], None]) -> None:
        """保留逐条通知的契约，按原 LRU 次序在移除后传入对应的会话 ID。"""
        self._on_evict = hook
        self._history_release = None

    def set_history_release(self, release: Callable[[set[str]], object]) -> None:
        """宿主按剩余会话集合统一释放历史，整批淘汰只需遍历一次历史表。"""
        self._history_release = release
        self._on_evict = None

    def set_pin_predicate(self, predicate: Optional[Callable[[str], bool]]) -> None:
        """注入会话 pin 谓词：返回 True 的会话（如运行中）既不淘汰也不释放消息体。"""
        self._pin_predicate = predicate

    def _is_pinned(self, session_id: str) -> bool:
        pred = self._pin_predicate
        if pred is None:
            return False
        try:
            return bool(pred(session_id))
        except Exception as e:  # noqa: BLE001 - 谓词异常按未 pin 处理
            logger.warning(f"[SessionManager] pin 谓词异常 (sid={str(session_id)[:8]}): {e}")
            return False

    def _attach_loader(self, session: ChatSession) -> None:
        session._messages_loader = self._messages_loader

    def _release_stale_messages(self) -> None:
        """释放非活跃会话的消息体，只保留当前会话与最近 keep_messages 个。"""
        if self._messages_loader is None:
            return
        current = self.get_current_session()
        current_id = current.session_id if current else None
        candidates = [
            s for s in self.sessions
            if s.session_id != current_id and not s.messages_released and s._messages
            and not self._is_pinned(s.session_id)
        ]
        if len(candidates) <= self.keep_messages:
            return
        # 按最后访问时间升序：最久未访问的先释放
        candidates.sort(key=lambda s: self._last_access.get(s.session_id, 0.0))
        for s in candidates[: len(candidates) - self.keep_messages]:
            released = s.release_messages()
            # 防御性双写：release_messages 内部已清 _send_prep_cache，但其
            # 「已释放/_messages 为空」早退路径清不到；cascade 投影缓存与
            # 消息体同生命周期，这里无条件清一次兜底。
            s._send_prep_cache = None
            if released:
                logger.debug(f"[Memory] 释放非活跃会话消息 {s.session_id[:8]} ({released} 条)")

    def create_new_session(self) -> ChatSession:
        session = ChatSession()
        self._attach_loader(session)
        self.sessions.append(session)
        self.current_index = len(self.sessions) - 1
        self._touch_session(session.session_id)
        self._evict_if_needed()
        self._release_stale_messages()

        return session

    def get_current_session(self) -> Optional[ChatSession]:
        if 0 <= self.current_index < len(self.sessions):
            session = self.sessions[self.current_index]
            self._touch_session(session.session_id)
            return session
        return None

    def _touch_session(self, session_id: str):
        """更新会话最后访问时间（限制 last_access 字典防无限增长）"""
        import time

        self._last_access[session_id] = time.time()
        # 防内存泄漏：只保留活跃记录（最多 max_cached 的 2 倍）
        if len(self._last_access) > self.max_cached_sessions * 2:
            # 运行中的会话都被保护时，访问表可能长期高于阈值。只遍历一次会话列表。
            live = {s.session_id for s in self.sessions}
            for sid in self._last_access.keys() - live:
                self._last_access.pop(sid, None)

    def _evict_if_needed(self):
        """如果超过最大缓存数，淘汰最久未访问的非当前会话（O(n) 优化版）"""
        n_sessions = len(self.sessions)
        if n_sessions <= self.max_cached_sessions:
            return

        # 获取当前会话ID，不淘汰当前会话
        current_session = self.get_current_session()
        current_id = current_session.session_id if current_session else None

        # 建立 session_id → index 的快速映射（O(n)）
        session_index = {s.session_id: i for i, s in enumerate(self.sessions)}

        # 找出所有非当前会话，按访问时间排序（最久未访问在前）
        candidates = [
            (sid, t)
            for sid, t in self._last_access.items()
            if sid != current_id and sid in session_index and not self._is_pinned(sid)
        ]
        if not candidates:
            return

        # 按访问时间升序排列，最早的排前面
        candidates.sort(key=lambda x: x[1])

        # 淘汰最久未访问的，直到满足最大缓存限制
        to_remove = n_sessions - self.max_cached_sessions
        if self._on_evict is None:
            # 一批并发任务结束后可同时解除多条保护。保持列表身份及幸存会话的顺序。
            indices = {session_index[sid] for sid, _ in candidates[:to_remove]}
            for index in indices:
                session = self.sessions[index]
                session._discard_message_caches()
                self._last_access.pop(session.session_id, None)
            self.current_index -= sum(index < self.current_index for index in indices)
            if len(indices) == 1:
                self.sessions.pop(indices.pop())
            else:
                self.sessions[:] = [s for index, s in enumerate(self.sessions) if index not in indices]
            if self._history_release is not None:
                try:
                    self._history_release({s.session_id for s in self.sessions})
                except Exception as exc:
                    logger.warning(f"[SessionManager] 释放历史消息失败: {exc}")
            return

        # 自定义回调可能在每次淘汰期间观察或修改会话表，仍逐条按访问时间处理。
        removed = 0
        for sid, _ in candidates:
            if removed >= to_remove:
                break
            idx = session_index.get(sid)
            if idx is None:
                continue
            self.sessions.pop(idx)._discard_message_caches()
            self._last_access.pop(sid, None)
            removed += 1
            if self._on_evict:
                try:
                    self._on_evict(sid)
                except Exception as e:
                    logger.warning(f"[SessionManager] evict 回调异常 (sid={sid[:8]}): {e}")
            # 调整当前索引
            if idx <= self.current_index and self.current_index > 0:
                self.current_index -= 1
            # 通常只淘汰一个会话。只有后续还会查表时才重建索引。
            if removed < to_remove and removed < len(candidates):
                session_index = {s.session_id: i for i, s in enumerate(self.sessions)}

    def switch_to_session(self, index: int, *, expected_session_id: str | None = None) -> bool:
        """目标仍在原位置、正文就绪后才交接当前会话。失败可原地重试。"""
        if not 0 <= index < len(self.sessions):
            return False
        session = self.sessions[index]
        if expected_session_id is not None and session.session_id != expected_session_id:
            return False
        session.ensure_messages()
        # 重载期间可能发生删除、换位或同 ID 重建。不能把原索引上的另一个对象设为当前。
        if session.messages_released or index >= len(self.sessions) or self.sessions[index] is not session:
            return False
        self.current_index = index
        self._touch_session(session.session_id)
        self._evict_if_needed()
        self._release_stale_messages()
        return True

    def get_session_names(self) -> List[str]:
        return [s.name for s in self.sessions]

    def set_current_session(self, session: ChatSession):
        self._attach_loader(session)
        if self.current_index < 0 or self.current_index >= len(self.sessions):
            self.sessions.append(session)
            self.current_index = len(self.sessions) - 1
        else:
            previous = self.sessions[self.current_index]
            if previous is not session:
                previous._discard_message_caches()
            self.sessions[self.current_index] = session
        # 重开历史会话可能重建同 ID 对象。移除旧副本，确保按 ID 取到新对象的模型与消息。
        for index in range(len(self.sessions) - 1, -1, -1):
            if index != self.current_index and self.sessions[index].session_id == session.session_id:
                duplicate = self.sessions.pop(index)
                if duplicate is not session:
                    duplicate._discard_message_caches()
                if index < self.current_index:
                    self.current_index -= 1
        self._touch_session(session.session_id)
        self._evict_if_needed()
        self._release_stale_messages()

    def delete_session(self, index: int) -> bool:
        if 0 <= index < len(self.sessions):
            session = self.sessions[index]
            # 从访问记录中移除
            self._last_access.pop(session.session_id, None)
            session._discard_message_caches()
            self.sessions.pop(index)
            if index < self.current_index:
                self.current_index -= 1
            elif self.current_index >= len(self.sessions):
                self.current_index = len(self.sessions) - 1
            return True
        return False

    def get_all_sessions(self) -> List[ChatSession]:
        return self.sessions.copy()


class BoundSessionManager:
    """单会话 SessionManager 视图：``get_current_session()`` 恒返回绑定会话。

    会话级引擎（每会话一份 UIEngine，P2b）复用现有引擎实现时以本代理作为
    ``session_manager`` 参数，让引擎只看到自己的会话，并行会话互不串台。
    """

    __slots__ = ("_session",)

    def __init__(self, session: ChatSession) -> None:
        self._session = session

    def bind(self, session: ChatSession) -> None:
        """Replace the bound object after its runner has become idle."""
        self._session = session

    @property
    def sessions(self) -> List[ChatSession]:
        return [self._session]

    @property
    def current_index(self) -> int:
        return 0

    def get_current_session(self) -> Optional[ChatSession]:
        return self._session

    def get_all_sessions(self) -> List[ChatSession]:
        return [self._session]

    def set_messages_loader(self, loader) -> None:
        self._session._messages_loader = loader
