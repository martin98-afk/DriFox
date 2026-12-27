# -*- coding: utf-8 -*-
"""引用会话浓缩：工具轮摘要与助手文本保留。

回归场景：长任务会话几乎全是 assistant(tool_calls)+tool 循环、没有最终
回答，旧逻辑把带 tool_calls 的消息整条剔除，引用后只剩用户第一条问题。
"""

from plugins.conversation_engine.core.context.session_reference import condense_history_session


def _call(name: str, arguments):
    return {"function": {"name": name, "arguments": arguments}, "id": f"call_{name}", "type": "function"}


def test_tool_rounds_are_summarized_instead_of_dropped():
    session = {
        "messages": [
            {"role": "user", "_hook_event": "PreUserMessage", "content": "<system-reminder>hook</system-reminder>"},
            {"role": "user", "content": "搞个 3D 场景"},
            {
                "role": "assistant",
                "content": "<plan>\n先摸清工作区\n</plan>",
                "tool_calls": [_call("programmatic", '{"code": "x", "description": "查看工作区结构"}')],
            },
            {"role": "tool", "tool_call_id": "call_programmatic", "name": "programmatic", "content": "工具结果原文"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    _call("write", '{"path": "package.json", "description": "创建项目 package.json", "content": "x"}')
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_write",
                "name": "write",
                "content": "已写入 package.json (502 字符)",
            },
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [_call("bash", '{"command": "npm run build", "description": "构建项目"}')],
            },
            {"role": "tool", "tool_call_id": "call_bash", "name": "bash", "content": "Exit code: 0"},
        ]
    }
    out = condense_history_session(session)
    assert out.startswith("用户: 搞个 3D 场景")
    # 带 tool_calls 的 assistant 正文仍保留
    assert "助手: <plan>\n先摸清工作区\n</plan>" in out
    # 纯工具轮压成一行摘要
    assert "助手: [工具] programmatic（查看工作区结构）" in out
    assert "助手: [工具] write（创建项目 package.json）" in out
    assert "助手: [工具] bash（构建项目）" in out
    # 工具结果明细与 hook 注入仍剔除
    assert "工具结果原文" not in out and "已写入 package.json" not in out and "Exit code" not in out
    assert "hook" not in out


def test_tool_args_hint_fallbacks():
    session = {
        "messages": [
            {"role": "user", "content": "查一下"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    # 无 description，取 pattern
                    _call("grep", '{"pattern": "缓存命中", "include": "*.py"}'),
                    # arguments 直接是 dict
                    {"function": {"name": "read", "arguments": {"path": "app/main.py"}}},
                    # 非 JSON 字符串：截断原文兜底
                    _call("raw_tool", "not-json-" + "x" * 200),
                ],
            },
        ]
    }
    out = condense_history_session(session)
    assert "助手: [工具] grep（缓存命中）" in out
    assert "read（app/main.py）" in out
    assert "raw_tool（not-json-" in out
    # 单条要点截断，不把整段参数原文灌进上下文
    assert len(out) < 400


def test_plain_dialog_unchanged():
    session = {
        "messages": [
            {"role": "user", "content": "问题"},
            {"role": "assistant", "content": "回答"},
        ]
    }
    assert condense_history_session(session) == "用户: 问题\n\n助手: 回答"


def test_multipart_excerpt_keeps_whitespace_at_boundaries():
    from plugins.conversation_engine.core.context.session_reference import _content_to_text

    for size in (0, 1, 1598, 1599, 1600, 1601, 3200):
        for tail in ("", " \n ", "🦊", "  \t末尾", "空白\n" * 500):
            parts = [
                "  ",
                {"type": "reasoning", "text": "不可见"},
                {"type": "TEXT", "text": "  " + "字" * size},
                "",
                {"text": " "},
                tail,
            ]
            full = _content_to_text(parts).strip()
            expected = full[:1600] + " …" if len(full) > 1600 else full
            session = {"messages": [{"role": "assistant", "content": parts}]}
            assert condense_history_session(session) == ("助手: " + expected if expected else "")


def test_reference_hint_whitespace_and_ellipsis():
    from plugins.conversation_engine.core.context.session_reference import _tool_args_hint

    for text in ("ab  cd\tEF" * 800, " " * 500 + "短命令", "🦊" * 60 + " \n", "a" * 60 + "\n\n后续"):
        flat = " ".join(text.split())
        expected = flat[:60] + " …" if len(flat) > 60 else flat
        assert _tool_args_hint({"description": "   ", "command": text}) == expected
