"""聊天视口左侧的提问刻度和单轮预览。"""

from hashlib import blake2s
from typing import cast

from loguru import logger
from PyQt5.QtCore import pyqtBoundSignal, pyqtSignal

from ..dependencies import engine_messages
from ..dependencies import base_state
from ..dependencies import session_preview
from .edge_navigator import EdgeNavigator


class QuestionPreview:
    __slots__ = ("_excerpt", "_format_title", "_title", "key", "_replies", "_first_reply")

    def __init__(self, title, key, replies=None, *, format_title=False):
        self._title = title
        self._format_title = format_title
        self.key = key
        self._replies = replies
        self._first_reply = None
        self._excerpt = None

    @property
    def replies(self):
        if self._replies is None:
            self._replies = [] if self._first_reply is None else [self._first_reply]
            self._first_reply = None
        return self._replies

    @replies.setter
    def replies(self, value):
        self._replies = value
        self._first_reply = None

    @property
    def title(self):
        if self._format_title:
            # 刻度只绘制线段；第一次打开这一问的预览才生成显示标题。
            text = self._title
            title = " ".join(text[:180].split()) + ("…" if len(text) > 180 else "")
            self._title = title or "附件"
            self._format_title = False
        return self._title

    @property
    def excerpt(self):
        # 有工具调用的轮次可能有多条 assistant 消息。只在首次预览时提取最后一段可读回复。
        if self._excerpt is None:
            text = ""
            replies = (self._first_reply,) if self._first_reply is not None else self._replies or ()
            for content in reversed(replies):
                text = session_preview.get_reply_preview(engine_messages.content_to_text(content), max_len=220)
                if text:
                    break
            self._excerpt = text or ""
        return self._excerpt


def question_identity(msg):
    """历史提问的时间戳、文本摘要与标题原文，兼容已有书签。"""
    content = msg.get("content")
    text = content if isinstance(content, str) else engine_messages.content_to_text(content)
    stamp = msg.get("ts_ms") or msg.get("timestamp", "")
    digest = blake2s(text.encode("utf-8", errors="replace"), digest_size=12).hexdigest()
    return f"{stamp}/{digest}", text


class QuestionBatchIndex:
    """一次遍历同时建立批次到轮号的前缀表和提问到批次的反向索引。"""

    def __init__(self, batches, *, legacy_keys: dict[int, str | None] | None = None):
        self.batch_id = id(batches)
        self.legacy: dict[str, int] = {}
        self.size = len(batches)
        prefix = [0]
        count = 0
        turns: dict[str, int | None] = {}
        stamps: dict[str, int | None] = {}
        for i, batch in enumerate(batches):
            if batch and batch[0].get("role") == "user":
                count += 1
                msg = batch[0]
                uid = msg.get("_turn_id")
                if uid and isinstance(uid, str):
                    # 带轮次 ID 的用户消息只有繁忙态注入不展示，与 _is_hook_message 一致。
                    if msg.get("_hook_injected") is not True:
                        turns[uid] = None if uid in turns else i
                elif legacy_keys and (key := legacy_keys.get(id(msg))):
                    # 后台恢复时，批次与预览引用同一份规范消息。复用已算好的书签键，不按行号猜测。
                    self.legacy[key] = i
                elif stamp := msg.get("ts_ms") or msg.get("timestamp"):
                    # 单独重建批次时只登记时间戳，不在建表时哈希整段正文。
                    stamp = str(stamp)
                    stamps[stamp] = None if stamp in stamps else i
            prefix.append(count)
        self.prefix = prefix
        self.turns = turns
        self.stamps = stamps


def locate_question_batch(batches, key, *, batch_index: QuestionBatchIndex | None = None):
    """按刻度行 key 在展示批次里定位 user 批次下标；找不到返回 None。

    计数口径与 ``question_previews`` 完全一致（跳过 hook 消息、按
    ``指纹/出现序号`` 区分重复提问），但不依赖两条序列的序号对齐。
    """
    if batch_index and (batch_index.batch_id != id(batches) or batch_index.size != len(batches)):
        batch_index = None
    user_turn_id = engine_messages.user_turn_id
    is_hook = engine_messages.is_hook_message
    if key.startswith("turn:"):
        turn_id = key[5:]
        if batch_index:
            index = batch_index.turns.get(turn_id)
            if index is None:
                return None
            batch = batches[index]
            if batch and user_turn_id(batch[0]) == turn_id and not is_hook(batch[0]):
                return index
        # 未建前缀表或批次已替换时，仍按消息身份找，绝不按旧位置跳转。
        found = None
        for i, batch in enumerate(batches):
            if batch and user_turn_id(batch[0]) == turn_id and not is_hook(batch[0]):
                if found is not None:
                    return None
                found = i
        return found
    target, _, ordinal = key.rpartition("/")
    stamp = target.rpartition("/")[0]
    if batch_index:
        index = batch_index.legacy.get(key)
        if index is None and ordinal == "1":
            index = batch_index.stamps.get(stamp)
        if index is not None and (batch := batches[index]):
            msg = batch[0]
            if msg.get("role") == "user" and not user_turn_id(msg) and not is_hook(msg):
                identity, _ = question_identity(msg)
                if identity == target:
                    return index
    # 同秒连发或没有时间戳的旧记录，仅统计目标指纹，不保存沿途所有提问。
    occurrence = 0
    for index, batch in enumerate(batches):
        if not batch or batch[0].get("role") != "user":
            continue
        message = batch[0]
        # 先按时间戳排除，避免为整段历史检查内容标签和重算哈希。
        if str(message.get("ts_ms") or message.get("timestamp", "")) != stamp:
            continue
        if user_turn_id(message) or is_hook(message):
            continue
        identity, _ = question_identity(message)
        if identity == target:
            occurrence += 1
            if str(occurrence) == ordinal:
                return index
    return None


def question_previews(messages, *, legacy_keys: dict[int, str | None] | None = None):
    rows = []
    occurrences = {}
    current = None
    # 一次快照只解析一次服务成员，下次刷新仍从能力池取最新实现。
    is_hook = engine_messages.is_hook_message
    user_turn_id = engine_messages.user_turn_id
    for msg in messages:
        role = msg.get("role")
        if role == "user":
            if is_hook(msg):
                # 流式 hook 注入的团队邮件不进刻度；它触发的回复也不得挂到
                # 上一个真实提问的预览里（否则预览显示的是邮件轮次的回复）。
                # 非流式的普通任务邮件不走此分支，照常生成刻度行。
                if engine_messages.is_hook_injected_team_mail(msg):
                    current = None
                continue
            content = msg.get("content")
            turn_id = user_turn_id(msg)
            if turn_id:
                text = content if isinstance(content, str) else engine_messages.content_to_text(content)
                key = f"turn:{turn_id}"
            else:
                identity, text = question_identity(msg)
                occurrence = occurrences.get(identity, 0) + 1
                occurrences[identity] = occurrence
                key = f"{identity}/{occurrence}"
                if legacy_keys is not None:
                    # 同一个字典被多次引用时不能唯一定位，保留逐条核验路径。
                    marker = id(msg)
                    legacy_keys[marker] = None if marker in legacy_keys else key
            # 纯文本沿用消息中的字符串；多模态转换出的临时长文本只保留标题所需前缀。
            source = text if isinstance(content, str) else text[:181]
            current = QuestionPreview(source, key, format_title=True)
            rows.append(current)
        elif role == "assistant" and current is not None and (reply := msg.get("content")):
            # 单段回复无需列表。第二段到来时再分配，复合内容也只算一段。
            if current._replies is not None:
                current._replies.append(reply)
            elif current._first_reply is None:
                current._first_reply = reply
            else:
                current._replies = [current._first_reply, reply]
                current._first_reply = None
    return rows


class QuestionEdgeNavigator(EdgeNavigator):
    """将聊天轮次、消息跳转和会话书签接到通用刻度上。"""

    questionClicked = pyqtSignal(int)
    refreshRequested = pyqtSignal()
    _keep_open_on_mouse_activation = True

    def __init__(self, viewport, scroll_area=None):
        self.scroll_area = scroll_area
        super().__init__(viewport, native_overlay=True, item_unit="问", accessible_name="历史问题刻度")
        self.session_id = None
        cast(pyqtBoundSignal, self.itemActivated).connect(cast(pyqtBoundSignal, self.questionClicked))

    def _anchor_panel(self):
        for panel in self._ancestors:
            if panel.objectName() == "chatWrapper":
                return panel
        return self.scroll_area or self.viewport

    def set_questions(self, previews, session_id):
        changed = self.session_id != session_id
        if changed:
            self.session_id = session_id
            self.bookmarks = set(base_state.get(self._bookmark_state_key(), []))
        self._set_rows(previews, reset=changed)

    def _bookmark_state_key(self):
        return f"question_bookmarks/{self.session_id}"

    def toggle_bookmark(self):
        if not self.opened or not self.rows:
            return
        # 同一会话可从多个窗口打开，切换时先合并其他窗口最近的改动。
        self.bookmarks = set(base_state.get(self._bookmark_state_key(), self.bookmarks))
        super().toggle_bookmark()
        try:
            base_state.set(self._bookmark_state_key(), sorted(self.bookmarks))
        except OSError as error:
            logger.warning(f"问题书签暂时仅保存在内存中：{error}")
