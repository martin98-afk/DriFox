"""纯文本快捷路径必须和带额外字段的完整规范化保持一致。"""

from copy import deepcopy

import pytest

from plugins.conversation_engine.core.conversation.message_content import normalize_message


@pytest.mark.parametrize("role", ["user", "assistant", " user "])
@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"content": ""},
        {"content": "   ", "model_name": 1, "provider_name": 2, "params": {"x": "y"}},
        {"content": "回复", "_output_phase": "final", "model_name": "模型", "provider_name": "供应商"},
        {"content": "过程", "_output_phase": "process"},
        {"content": "续写", "_output_phase": "stop_continuation"},
        {"content": "无效阶段", "_output_phase": ["final"]},
        {"content": "带日期的正文", "timestamp": 1, "ts_ms": 3.5, "_turn_id": "id", "params": None},
        {"content": "普通 <html> 文本", "ts_ms": True, "_turn_id": 1, "params": ["旧参数"]},
        {"content": "📨 来自团队的任务邮件"},
        {"content": "📨 粘贴的任务邮件", "_turn_id": "user-1"},
        {"content": "<system-reminder><session-start-hook>note</session-start-hook></system-reminder>"},
    ],
)
def test_plain_message_matches_general_path(role, fields):
    source = {"role": role, **deepcopy(fields)}
    # 未知扩展键交给完整路径处理，最终会被白名单剔除。
    extended = {**deepcopy(source), "_extension": True}
    result = normalize_message(source)
    expected = normalize_message(extended)
    assert result == expected
    assert list(result or {}) == list(expected or {})
    extended.pop("_extension")
    assert source == extended  # 包括旧格式 hook 对原字典的回写
    if result:
        assert result is not source
        if "params" in result:
            assert result["params"] is not source.get("params")


@pytest.mark.parametrize(
    ("role", "extra"),
    [
        ("user", {"_input_attachments": ["a.txt"], "_raw_input_text": "原文"}),
        ("user", {"_hook_injected": True, "_delivery_id": "delivery"}),
        ("assistant", {"reasoning_content": "", "token_usage": {"total_tokens": 1}}),
        ("assistant", {"_partial": True, "_x_idx": 0, "_x_ref": "ref"}),
        ("assistant", {"_identity": {"name": "助手"}, "_output_phase": "final"}),
    ],
)
def test_ordinary_content_with_extra_fields_keeps_metadata(role, extra):
    result = normalize_message({"role": role, "content": "文本", **extra})
    assert result is not None
    assert {key: result[key] for key in extra} == extra
