# -*- coding: utf-8 -*-
"""普通团队邮件计入历史保存、归档、提问导航和用户轮次，流式注入不另起一轮。

团队邮件正文可以触发标题生成，带信封前缀的投递头不能作为标题。
"""

import json
from types import SimpleNamespace
from unittest.mock import Mock

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow as Window
from plugins.qt_frontend.widgets.question_edge_navigator import question_previews
from plugins.session_backend.core.conversation.message_content import counts_as_session_input


# ── 测试辅助 ─────────────────────────────────────────


def _user_msg(role: str = "user", content: str = "", hook_event=None, **extra) -> dict:
    """构造 session 消息（默认 role=user）"""
    msg = {
        "role": role,
        "content": content,
        "timestamp": "2026-08-02 10:00:00",
    }
    if hook_event is not None:
        msg["_hook_event"] = hook_event
    msg.update(extra)
    return msg


def _mail_msg(body: str = "请完成登录功能", hook_event: str = "TeamMail") -> dict:
    """构造任务邮件消息（默认已打标 TeamMail）"""
    return _user_msg(
        content=f"📨 **来自 [leader@w0] 的任务邮件：**\n\n{body}",
        hook_event=hook_event,
    )


def _has_history(messages):
    return Window._session_has_history_to_save(SimpleNamespace(), SimpleNamespace(messages=messages))


def _request_title(monkeypatch, messages):
    from plugins.qt_frontend import dependencies

    bus, commit, extensions = Mock(), Mock(), Mock()
    extensions.pool_for.return_value = {"session.title.commit": commit}
    monkeypatch.setattr(dependencies, "extensions_capabilities", extensions)
    monkeypatch.setattr(dependencies, "event_bus", lambda: bus)
    Window._publish_title_request(
        SimpleNamespace(_window_id="window"), SimpleNamespace(session_id="session", messages=messages)
    )
    return bus.publish, commit


class TestOnSendClickedMailCount:
    """普通任务邮件和用户提问均记入用户轮次。"""

    def test_mail_only_session_count_is_one(self):
        """纯邮件会话：1 条 TeamMail → user_msg_count 应为 1"""
        messages = [_mail_msg()]
        user_msg_count = Window._count_user_messages(messages)
        assert user_msg_count == 1, "TeamMail 应计入用户问题数（标题生成触发条件）"

    def test_real_user_question_only(self):
        """纯真实用户问题（无 _hook_event）→ count == 1（基线行为不变）"""
        messages = [_user_msg(content="真实问题")]
        user_msg_count = Window._count_user_messages(messages)
        assert user_msg_count == 1

    def test_non_mail_hook_skipped(self):
        """非 TeamMail 的 hook（如 SessionStart）→ 不计数"""
        messages = [
            _user_msg(content="系统消息", hook_event="SessionStart"),
            _user_msg(content="vision", hook_event="vision_inject"),
            _user_msg(content="SubAgent", hook_event="SubAgentFinished"),
        ]
        user_msg_count = Window._count_user_messages(messages)
        assert user_msg_count == 0, "非 TeamMail hook 必须被排除"

    def test_mail_plus_real_question(self):
        """邮件 + 真实用户问题 → count == 2"""
        messages = [
            _mail_msg(),
            _user_msg(content="真实问题"),
        ]
        user_msg_count = Window._count_user_messages(messages)
        assert user_msg_count == 2


# ── ② 标题生成守卫：mail 会话 user_messages 非空 ─────


class TestMaybeGenerateTopicSummaryMailPath:
    """标题生成守卫对 mail-only 会话：user_messages 非空（不提前 return）"""

    def test_mail_only_yields_user_messages(self, monkeypatch):
        """mail-only 会话 → user_messages 应非空（避免'No user messages found, skipping'）"""
        messages = [_mail_msg()]
        user_messages = [m for m in messages if counts_as_session_input(m)]
        assert len(user_messages) == 1, "mail-only 会话应能找到用户消息（否则跳过标题生成）"
        assert user_messages[0]["_hook_event"] == "TeamMail"

        # 普通邮件正文应触发标题请求，带信封前缀的投递头另有防污染规则。
        messages = [_user_msg(content="请检查登录请求产生超时的具体原因", hook_event="TeamMail")]
        publish, commit = _request_title(monkeypatch, messages)
        publish.assert_called_once()
        assert publish.call_args.args == ("title.request",)
        assert publish.call_args.kwargs["messages"] == messages
        commit.assert_not_called()

    def test_non_mail_hook_yields_empty(self, monkeypatch):
        """非邮件 hook 仍应被排除 → user_messages 为空 → 触发跳过"""
        messages = [
            _user_msg(content="系统消息", hook_event="SessionStart"),
            _user_msg(content="vision", hook_event="vision_inject"),
        ]
        user_messages = [m for m in messages if counts_as_session_input(m)]
        assert len(user_messages) == 0
        publish, commit = _request_title(monkeypatch, messages)
        publish.assert_not_called()
        commit.assert_not_called()


# ── ③ 历史问题卡片：含 TeamMail 邮件 ────────────────


class TestHistoryQuestionsPopupContainsMail:
    """历史提问导航应显示普通团队邮件，跳过内部事件。"""

    def test_mail_in_questions_list(self):
        questions = question_previews([_mail_msg()])
        assert len(questions) == 1
        assert "📨" in questions[0].title or "任务邮件" in questions[0].title

    def test_non_mail_hook_still_skipped(self):
        events = ("SessionStart", "vision_inject", "SubAgentFinished")
        assert not question_previews([_user_msg(content=event, hook_event=event) for event in events])

    def test_mail_mixed_with_real_question(self):
        questions = question_previews([_mail_msg(), _user_msg(content="真实的用户提问")])
        assert len(questions) == 2
        assert questions[1].title == "真实的用户提问"


class TestBadgeCountContainsMail:
    """_update_history_questions_badge：徽章计数应包含 TeamMail"""

    def test_mail_only_badge_count_one(self):
        """mail-only 会话 → badge count == 1（之前误伤为 0，徽章不显示）"""
        messages = [_mail_msg()]
        count = len(question_previews(messages))
        assert count == 1, "TeamMail 应计入徽章"

    def test_badge_count_zero_when_only_non_mail_hook(self):
        """只有非邮件 hook → count == 0（徽章隐藏，与基线一致）"""
        messages = [_user_msg(content="系统消息", hook_event="SessionStart")]
        count = len(question_previews(messages))
        assert count == 0

    def test_badge_mixed_count(self):
        """邮件 + 真实问题 + 非邮件 hook → count == 2（仅 mail + real）"""
        messages = [
            _mail_msg(),
            _user_msg(content="真实问题"),
            _user_msg(content="系统消息", hook_event="SessionStart"),
        ]
        count = len(question_previews(messages))
        assert count == 2


# ── ⑤ 端到端一致性：全量过滤点行为一致 ────────────────


class TestConsistencyAcrossAllFourSites:
    """对照真实会话计数、可保存状态和提问导航。"""

    def test_question_edge_uses_displayable_users_and_version_cache(self, qapp):
        from plugins.qt_frontend.widgets.question_edge_navigator import QuestionEdgeNavigator
        from PyQt5.QtWidgets import QWidget

        viewport = QWidget()
        edge = QuestionEdgeNavigator(viewport)
        session = SimpleNamespace(
            session_id="s",
            _messages_version=1,
            messages=[
                {"role": "user", "content": "第一问"},
                {"role": "user", "content": "内部通知", "_hook_event": "SessionStart"},
                {"role": "user", "content": "团队邮件", "_hook_event": "TeamMail"},
            ],
        )
        host = SimpleNamespace(_question_edge=edge, session_manager=Mock())
        host.session_manager.get_current_session.return_value = session
        Window._update_history_questions_badge(host)
        assert [row.title for row in edge.rows] == ["第一问", "团队邮件"]
        before = edge.rows
        Window._update_history_questions_badge(host)
        assert edge.rows is before
        host._message_batch = [[session.messages[0]], [session.messages[2]]]
        host.chat_layout = Mock()
        host.chat_layout.count.return_value = 0
        host._visible_batch_start = len(host._message_batch)
        host._locate_and_scroll_to_batch = Mock(return_value=False)
        host._scroll_to_target_node_index = Mock()
        Window._jump_to_history_question(host, 1)
        host._scroll_to_target_node_index.assert_called_once_with(1, 1, question_key=edge.rows[1].key)

    def test_no_bare_hook_event_filter_remains(self):
        """检查窗口和所有前端 mixin，防止裸 hook 过滤条件漏掉 TeamMail。"""
        import inspect
        import re
        from pathlib import Path

        from tests.main_window_source import method_path

        paths = {
            Path(inspect.getfile(cls)) for cls in Window.__mro__ if cls.__module__.startswith("plugins.qt_frontend.")
        }
        assert method_path("_update_history_questions_badge") in paths
        assert method_path("_publish_title_request") in paths
        bare_filter = re.compile(
            r"""(\w+)\.get\(["']role["']\)\s*==\s*["']user["']\s+and\s+not\s+\1\.get\(["']_hook_event["']\)"""
        )
        for path in paths:
            assert not bare_filter.search(path.read_text(encoding="utf-8")), f"{path} 过滤了所有带 hook 的用户消息"

    def test_all_four_sites_agree_on_mail_session(self):
        messages = [_mail_msg()]
        assert Window._count_user_messages(messages) == 1
        assert Window._contains_user_text(messages, messages[0]["content"])
        assert len(question_previews(messages)) == 1
        assert _has_history(messages)

    def test_all_four_sites_agree_on_non_mail_session(self):
        messages = [_user_msg(content="SessionStart", hook_event="SessionStart")]
        assert Window._count_user_messages(messages) == 0
        assert not Window._contains_user_text(messages, "SessionStart")
        assert not question_previews(messages)
        assert not _has_history(messages)

    def test_streaming_injection_does_not_add_a_user_turn(self):
        messages = [dict(_mail_msg(), _hook_injected=True)]
        assert Window._count_user_messages(messages) == 0
        assert not Window._contains_user_text(messages, messages[0]["content"])
        assert not question_previews(messages)


class TestAutoSaveCurrentSessionMailPath:
    def test_mail_only_has_user_message_true(self):
        assert _has_history([_mail_msg()])

    def test_only_session_start_hook_has_user_message_false(self):
        assert not _has_history([_user_msg(content="系统消息", hook_event="SessionStart")])

    def test_mail_plus_real_has_user_message_true(self):
        assert _has_history([_mail_msg(), _user_msg(content="真实问题")])


class TestArchiveMessageCountContainsMail:
    @staticmethod
    def _archived_count(tmp_path, message):
        from plugins.storage_backend.utils.history_manager import _ArchiveScanTask

        path = tmp_path / "session.json"
        path.write_bytes(json.dumps({"messages": [message]}).encode())
        return _ArchiveScanTask._read_and_parse(path)["message_count"]

    def test_mail_only_archive_count_one(self, tmp_path):
        assert self._archived_count(tmp_path, _mail_msg()) == 1

    def test_archive_count_zero_for_only_hook(self, tmp_path):
        assert self._archived_count(tmp_path, _user_msg(content="系统消息", hook_event="SessionStart")) == 0


class TestWorkerUserMessageIdentification:
    def test_count_user_messages_includes_mail(self):
        assert Window._count_user_messages([_mail_msg(), _user_msg(content="真实问题")]) == 2

    def test_contains_user_text_includes_mail(self):
        mail = _mail_msg(body="请完成登录功能")
        assert Window._contains_user_text([mail], mail["content"])
        assert not Window._contains_user_text([mail], "其他用户问题")

    def test_contains_user_text_skips_non_mail_hook(self):
        messages = [_user_msg(content="系统消息", hook_event="SessionStart")]
        assert not Window._contains_user_text(messages, "系统消息")


class TestFallbackUserQuestionMailPath:
    """短标题直接提交，前缀为投递头的团队邮件应避免污染标题。"""

    def test_mail_envelope_is_not_used_for_title(self, monkeypatch):
        publish, commit = _request_title(monkeypatch, [_mail_msg()])
        publish.assert_not_called()
        commit.assert_not_called()

    def test_real_question_fallback_works(self, monkeypatch):
        publish, commit = _request_title(monkeypatch, [_user_msg(content="如何优化登录性能")])
        publish.assert_not_called()
        commit.assert_called_once_with("window", "如何优化登录性能", session_id="session")

    def test_non_mail_hook_still_skipped(self, monkeypatch):
        publish, commit = _request_title(monkeypatch, [_user_msg(content="系统消息", hook_event="SessionStart")])
        publish.assert_not_called()
        commit.assert_not_called()

    def test_mail_without_envelope_commits_short_title(self, monkeypatch):
        publish, commit = _request_title(monkeypatch, [_user_msg(content="完成代码审查", hook_event="TeamMail")])
        publish.assert_not_called()
        commit.assert_called_once_with("window", "完成代码审查", session_id="session")
