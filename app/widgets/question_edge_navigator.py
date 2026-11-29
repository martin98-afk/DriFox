"""聊天视口左侧的提问刻度和单轮预览。"""

from collections import Counter
from hashlib import blake2s
from typing import cast

from loguru import logger
from PyQt5.QtCore import pyqtBoundSignal, pyqtSignal

from app.core.conversation.message_content import (
    _is_hook_injected_team_mail,
    _is_hook_message,
    content_to_text,
    user_turn_id,
)
from app.utils import app_state
from app.utils.session_preview import get_reply_preview
from app.widgets.edge_navigator import EdgeNavigator


class QuestionPreview:
    __slots__ = ("_excerpt", "_format_title", "_title", "key", "replies")

    def __init__(self, title, key, replies=None, *, format_title=False):
        self._title = title
        self._format_title = format_title
        self.key = key
        self.replies = [] if replies is None else replies
        self._excerpt = None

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
            for content in reversed(self.replies):
                text = get_reply_preview(content_to_text(content), max_len=220)
                if text:
                    break
            self._excerpt = text or ""
        return self._excerpt


def question_identity(msg):
    """历史提问的时间戳、文本摘要与标题原文，兼容已有书签。"""
    content = msg.get("content")
    text = content_to_text(content)
    stamp = msg.get("ts_ms") or msg.get("timestamp", "")
    digest = blake2s(text.encode("utf-8", errors="replace"), digest_size=12).hexdigest()
    return f"{stamp}/{digest}", text


def locate_question_batch(batches, key):
    """按刻度行 key 在展示批次里定位 user 批次下标；找不到返回 None。

    计数口径与 ``question_previews`` 完全一致（跳过 hook 消息、按
    ``指纹/出现序号`` 区分重复提问），但不依赖两条序列的序号对齐。
    """
    if key.startswith("turn:"):
        turn_id = key[5:]
        found = None
        for i, batch in enumerate(batches):
            if batch and user_turn_id(batch[0]) == turn_id and not _is_hook_message(batch[0]):
                if found is not None:
                    return None
                found = i
        return found
    occurrences = Counter()
    for index, batch in enumerate(batches):
        if not batch or batch[0].get("role") != "user":
            continue
        message = batch[0]
        if user_turn_id(message) or _is_hook_message(message):
            continue
        # 指纹带时间戳前缀：先按前缀排除，避免为整段历史重算内容哈希。
        if not key.startswith(f"{message.get('ts_ms') or message.get('timestamp', '')}/"):
            continue
        identity, _ = question_identity(message)
        occurrences[identity] += 1
        if f"{identity}/{occurrences[identity]}" == key:
            return index
    return None


def question_previews(messages):
    rows = []
    occurrences = Counter()
    orphan = False
    for msg in messages:
        role = msg.get("role")
        if role == "user":
            if _is_hook_message(msg):
                # 流式 hook 注入的团队邮件不进刻度；它触发的回复也不得挂到
                # 上一个真实提问的预览里（否则预览显示的是邮件轮次的回复）。
                # 非流式的普通任务邮件不走此分支，照常生成刻度行。
                if _is_hook_injected_team_mail(msg):
                    orphan = True
                continue
            orphan = False
            content = msg.get("content")
            turn_id = user_turn_id(msg)
            if turn_id:
                text = content_to_text(content)
                key = f"turn:{turn_id}"
            else:
                identity, text = question_identity(msg)
                occurrences[identity] += 1
                key = f"{identity}/{occurrences[identity]}"
            # 纯文本沿用消息中的字符串；多模态转换出的临时长文本只保留标题所需前缀。
            source = text if isinstance(content, str) else text[:181]
            rows.append(QuestionPreview(source, key, format_title=True))
        elif role == "assistant" and rows and not orphan and msg.get("content"):
            rows[-1].replies.append(msg["content"])
    return rows


class QuestionEdgeNavigator(EdgeNavigator):
    """将聊天轮次、消息跳转和会话书签接到通用刻度上。"""

    questionClicked = pyqtSignal(int)
    refreshRequested = pyqtSignal()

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
            self.bookmarks = set(app_state.get(self._bookmark_state_key(), []))
        self._set_rows(previews, reset=changed)

    def _bookmark_state_key(self):
        return f"question_bookmarks/{self.session_id}"

    def toggle_bookmark(self):
        if not self.opened or not self.rows:
            return
        # 同一会话可从多个窗口打开，切换时先合并其他窗口最近的改动。
        self.bookmarks = set(app_state.get(self._bookmark_state_key(), self.bookmarks))
        super().toggle_bookmark()
        try:
            app_state.set(self._bookmark_state_key(), sorted(self.bookmarks))
        except OSError as error:
            logger.warning(f"问题书签暂时仅保存在内存中：{error}")
