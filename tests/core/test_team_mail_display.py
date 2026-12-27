# -*- coding: utf-8 -*-
"""团队邮件消息（_hook_event="TeamMail"）显示过滤一致性测试

TeamMail 标记同时用于两种形态，显示语义相反：
- 流式 hook 注入（_inject_team_mail_as_hook）：内容被 ``<team-mail-hook>`` 包裹，
  系统投递的任务输入 —— 不渲染卡片、不进提问刻度/时间线节点、不占 user round
- 非流式普通发送（_process_team_task）：纯文本 ``📨 **来自 […] 的任务邮件：**``，
  作为真实用户消息正常渲染（卡片/刻度/节点/round 全保留）

覆盖：
- _is_hook_message：只有 hook 注入形态判为 hook
- group_messages_for_display：注入邮件不生成 batch 但保留为回复批次边界
- build_node_preview_data：注入邮件不生成节点，且节点数与
  _build_node_to_batch_mapping 一致（跳转不漂移）
- get_user_round_ranges：注入邮件不占 round，普通邮件照常占
"""

from types import MethodType, SimpleNamespace

from plugins.conversation_engine.core.conversation.message_content import (
    _is_hook_injected_team_mail,
    _is_hook_message,
    group_messages_for_display,
)
from plugins.qt_frontend.widgets.ui_helpers import build_node_preview_data


def _user(content="用户问题", ts="2026-01-01 09:00:00"):
    return {"role": "user", "content": content, "timestamp": ts}


def _mail_injected(content="📨 **来自 [leader@w0] 的任务邮件：**\n\n做点事", ts="2026-01-01 09:30:00"):
    """流式 hook 注入形态：_format_hook_output 的裸标签包裹。"""
    return {
        "role": "user",
        "content": f"<team-mail-hook>\n{content}\n</team-mail-hook>",
        "timestamp": ts,
        "_hook_event": "TeamMail",
    }


def _mail_plain(content="📨 **来自 [leader@w0] 的任务邮件：**\n\n做点事", ts="2026-01-01 09:30:00"):
    """非流式普通发送形态：纯文本，无 hook 标签。"""
    return {"role": "user", "content": content, "timestamp": ts, "_hook_event": "TeamMail"}


def _assistant(content="AI 回复", ts="2026-01-01 09:31:00"):
    return {"role": "assistant", "content": content, "timestamp": ts}


def _hook(content="<system-reminder><pre-user-message-hook>系统注入</pre-user-message-hook></system-reminder>"):
    return {"role": "user", "content": content, "_hook_event": "SessionStart"}


def _mail_preview_data(messages):
    """模拟 main_widget._build_node_to_batch_mapping（MethodType 绑定真实方法）。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    batches = group_messages_for_display(messages)
    fake = SimpleNamespace(_message_batch=batches, _node_batch_map_cache=None)
    fake._build_node_to_batch_mapping = MethodType(OpenAIChatToolWindow._build_node_to_batch_mapping, fake)
    return batches, fake._build_node_to_batch_mapping()


class TestIsHookMessage:
    """注入形态判 hook，普通形态不判 hook"""

    def test_injected_mail_is_hook(self):
        """带 <team-mail-hook> 包裹 → hook（不渲染）。"""
        assert _is_hook_injected_team_mail(_mail_injected()) is True
        assert _is_hook_message(_mail_injected()) is True

    def test_plain_mail_is_not_hook(self):
        """纯文本任务邮件 → 不是 hook（正常渲染为卡片）。"""
        assert _is_hook_injected_team_mail(_mail_plain()) is False
        assert _is_hook_message(_mail_plain()) is False

    def test_other_hook_filtered(self):
        """其他 hook（SessionStart）仍被过滤。"""
        assert _is_hook_message(_hook()) is True

    def test_injected_mail_without_event_still_filtered(self):
        """旧数据丢了 _hook_event 但内容仍是 <team-mail-hook> 包裹 → 兜底判 hook。"""
        msg = {"role": "user", "content": "<team-mail-hook>\n📨 任务邮件\n</team-mail-hook>"}
        assert _is_hook_message(msg) is True

    def test_no_event_not_hook(self):
        """无 _hook_event 的普通 user 消息不是 hook。"""
        assert _is_hook_message(_user()) is False


class TestGroupMessagesForDisplay:
    """渲染层：注入邮件不生成 batch，普通邮件正常生成"""

    def test_injected_mail_no_batch(self):
        """用户A + 注入邮件X + 用户B → 只有 2 个 user batch。"""
        batches = group_messages_for_display([_user("A"), _mail_injected("邮件X"), _user("B")])
        user_batches = [b[0] for b in batches if b and b[0].get("role") == "user"]
        assert len(user_batches) == 2, "注入邮件不应生成 user batch"
        assert [b.get("content") for b in user_batches] == ["A", "B"]

    def test_plain_mail_generates_batch(self):
        """普通任务邮件是真实用户消息 → 独立成 user batch。"""
        batches = group_messages_for_display([_user("A"), _mail_plain("邮件X"), _user("B")])
        user_batches = [b[0] for b in batches if b and b[0].get("role") == "user"]
        assert len(user_batches) == 3, "普通任务邮件应放行并独立成 batch"
        assert user_batches[1]["_hook_event"] == "TeamMail"

    def test_injected_mail_splits_reply_batches(self):
        """注入邮件作为回复批次边界：两轮邮件的 assistant 回复各自独立成卡。"""
        batches = group_messages_for_display(
            [
                _mail_injected("邮件1", ts="09:00:00"),
                _assistant("回复1", ts="09:01:00"),
                _mail_injected("邮件2", ts="09:02:00"),
                _assistant("回复2", ts="09:03:00"),
            ]
        )
        assert batches == [[_assistant("回复1", ts="09:01:00")], [_assistant("回复2", ts="09:03:00")]], (
            f"注入邮件必须分隔回复批次，实际：{batches}"
        )

    def test_other_hook_still_filtered(self):
        """回归：SessionStart hook 仍被过滤不生成 batch。"""
        batches = group_messages_for_display([_user("A"), _hook()])
        user_batches = [b for b in batches if b and b[0].get("role") == "user"]
        assert len(user_batches) == 1, "其他 hook 不应生成 batch"


class TestBuildNodePreviewData:
    """时间线节点不含注入邮件，普通邮件保留"""

    def test_injected_mail_not_a_node(self):
        """用户A + 注入邮件X + 回复 + 用户B + 回复：节点只来自真实 user 提问。"""
        msgs = [
            _user("A", ts="09:00:00"),
            _mail_injected("邮件X", ts="09:30:00"),
            _assistant("回复1", ts="09:31:00"),
            _user("B", ts="10:00:00"),
            _assistant("回复2", ts="10:01:00"),
        ]
        nodes = build_node_preview_data(msgs)
        assert [n[0] for n in nodes] == ["A", "B"], f"注入邮件不应生成节点：{nodes}"

    def test_plain_mail_is_a_node(self):
        """普通任务邮件是真实用户消息 → 生成节点。"""
        msgs = [_user("A", ts="09:00:00"), _mail_plain("邮件X", ts="09:30:00"), _assistant("回复", ts="09:31:00")]
        nodes = build_node_preview_data(msgs)
        # 连续 user 只保留最后一个（与 _build_node_to_batch_mapping 语义一致）
        assert [n[0] for n in nodes] == ["邮件X"]

    def test_injected_mail_only_session_has_no_node(self):
        """纯注入邮件 + 回复：没有真实提问 → 没有节点。"""
        msgs = [_mail_injected("邮件X", ts="09:30:00"), _assistant("回复", ts="09:31:00")]
        assert build_node_preview_data(msgs) == []

    def test_other_hook_not_in_node(self):
        """回归：SessionStart hook 不生成节点。"""
        msgs = [_user("A", ts="09:00:00"), _hook(), _assistant("回复", ts="09:01:00")]
        nodes = build_node_preview_data(msgs)
        assert len(nodes) == 1
        assert nodes[0][0] == "A", "hook 不应生成节点"


class TestNodeToBatchMappingAlignment:
    """节点索引 → batch 索引映射对齐（注入邮件隐藏后仍不漂移）"""

    def test_injected_mail_batch_mapped(self):
        """用户A + 注入邮件X + 用户B：节点数 = 映射数，邮件不产生节点。"""
        msgs = [
            _user("A", ts="09:00:00"),
            _mail_injected("邮件X", ts="09:30:00"),
            _assistant("回复1", ts="09:31:00"),
            _user("B", ts="10:00:00"),
            _assistant("回复2", ts="10:01:00"),
        ]
        batches, mapping = _mail_preview_data(msgs)
        nodes = build_node_preview_data(msgs)

        assert all(not (b and b[0].get("_hook_event") == "TeamMail") for b in batches), "注入邮件不应出现在 batch 中"
        assert len(nodes) == len(mapping), f"节点数 {len(nodes)} 与映射数 {len(mapping)} 不一致"
        assert [n[0] for n in nodes] == ["A", "B"]
        # 节点 A → 首个真实 user 所在 batch
        assert mapping[0] == 0

    def test_injected_mail_only_no_mapping(self):
        """纯注入邮件会话：无节点、无映射，数量一致（都为 0）。"""
        msgs = [_mail_injected("邮件X"), _assistant("回复1"), _mail_injected("邮件2"), _assistant("回复2")]
        batches, mapping = _mail_preview_data(msgs)
        nodes = build_node_preview_data(msgs)
        assert len(nodes) == len(mapping) == 0
        assert len(batches) == 2, "两轮回复各自成 batch（注入邮件为边界）"

    def test_without_team_mail_behavior_unchanged(self):
        """回归：无 TeamMail 时映射与原有行为一致（用户A+用户B 两节点）。"""
        msgs = [
            _user("A", ts="09:00:00"),
            _assistant("回复1", ts="09:01:00"),
            _user("B", ts="10:00:00"),
            _assistant("回复2", ts="10:01:00"),
        ]
        batches, mapping = _mail_preview_data(msgs)
        nodes = build_node_preview_data(msgs)
        assert len(nodes) == 2 and len(mapping) == 2


class TestGetUserRoundRangesTeamMail:
    """round 口径：注入邮件不占 round，普通邮件照常占"""

    def test_injected_mail_not_a_round(self):
        """用户A + 注入邮件X + 用户B → 2 个 round，邮件并入下一个 round 的删除范围。"""
        from plugins.conversation_engine.core.conversation.message_content import get_user_round_ranges

        msgs = [_user("A"), _mail_injected("邮件X"), _user("B")]
        ranges = get_user_round_ranges(msgs)
        assert len(ranges) == 2, f"注入邮件不应占 round，实际 {len(ranges)} 个：{ranges}"
        assert ranges[0] == (0, 1), "round 0 应为 A"
        # B 的 round 向前回溯把注入邮件一并纳入删除范围（不留游离消息）
        assert ranges[1] == (1, 3), f"round 1 应含注入邮件：{ranges}"

    def test_plain_mail_is_a_round(self):
        """普通任务邮件是真实用户消息 → 独立成 round。"""
        from plugins.conversation_engine.core.conversation.message_content import get_user_round_ranges

        msgs = [_user("A"), _mail_plain("邮件X"), _user("B")]
        ranges = get_user_round_ranges(msgs)
        assert len(ranges) == 3, f"普通邮件应占 round，实际 {len(ranges)} 个：{ranges}"
        assert ranges[1] == (1, 2), "round 1 应为普通邮件"
        assert ranges[2] == (2, 3), "round 2 应为 B"

    def test_round_index_matches_display_batches(self):
        """注入邮件场景：round 数 = user batch 数（撤回/差异定位不漂移）。"""
        from plugins.conversation_engine.core.conversation.message_content import get_user_round_ranges

        msgs = [_user("A"), _mail_injected("邮件X"), _user("B")]
        ranges = get_user_round_ranges(msgs)
        batches = group_messages_for_display(msgs)
        user_batch_count = sum(1 for b in batches if b and b[0].get("role") == "user")
        assert user_batch_count == len(ranges) == 2, "渲染 batch 与 round 口径必须一致"

    def test_leading_hook_merges_into_next_real_round(self):
        """前导 hook（PreUserMessage）随注入邮件一起并入下一个真实提问的 round。

        注意：用 PreUserMessage（非 SessionStart —— SessionStart 是会话级，
        不并入任何 round）。
        """
        from plugins.conversation_engine.core.conversation.message_content import get_user_round_ranges

        pre_hook = {"role": "user", "content": "<reminder>pre</reminder>", "_hook_event": "PreUserMessage"}
        msgs = [_user("A"), pre_hook, _mail_injected("邮件X"), _user("B")]
        ranges = get_user_round_ranges(msgs)
        assert len(ranges) == 2, f"前导 hook + 注入邮件并入 B 的 round：{ranges}"
        assert ranges[1] == (1, 4), f"B round 应含 pre_hook 与注入邮件：{ranges}"

    def test_stop_block_user_still_merged(self):
        """回归：非 TeamMail 的 hook 合成 user（StopBlock）仍并入前一个真实 round。"""
        from plugins.conversation_engine.core.conversation.message_content import get_user_round_ranges

        stop = {"role": "user", "content": "x", "_hook_event": "StopBlock"}
        msgs = [_user("A"), stop, _user("B")]
        ranges = get_user_round_ranges(msgs)
        assert len(ranges) == 2, f"StopBlock 不应独立成 round：{ranges}"

    def test_plain_session_unchanged(self):
        """回归：无 TeamMail 的普通会话 round_ranges 不变。"""
        from plugins.conversation_engine.core.conversation.message_content import get_user_round_ranges

        msgs = [_user("A"), _assistant("回复1"), _user("B"), _assistant("回复2")]
        ranges = get_user_round_ranges(msgs)
        assert len(ranges) == 2, f"普通会话应 2 个 round：{ranges}"

    def test_ast_round_ranges_filters_via_hook_helper(self):
        """AST 回归：user_indices 必须经 _is_hook_message 过滤。

        不能用 `not _hook_event` 一刀切（会连普通任务邮件的 round 一起吞掉），
        也不能放行全部 TeamMail（注入邮件会占 round，撤回按 round_index 错删）。
        """
        import ast
        import textwrap
        from pathlib import Path

        src_path = Path(__file__).resolve().parent.parent.parent / "plugins" / "conversation_engine" / "core" / "conversation" / "message_content.py"
        tree = ast.parse(src_path.read_text(encoding="utf-8"))

        target = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "get_user_round_ranges":
                target = node
                break
        assert target is not None, "未找到 get_user_round_ranges 方法"

        func_src = textwrap.dedent(ast.unparse(target))
        assert "not _is_hook_message(msg)" in func_src, (
            "get_user_round_ranges 的 user_indices 必须用 `not _is_hook_message(msg)`"
            "（区分注入邮件与普通任务邮件），不得用 `not _hook_event` 一刀切"
        )
