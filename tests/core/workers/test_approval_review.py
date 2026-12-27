# -*- coding: utf-8 -*-
"""ApprovalReviewTask：prompt 构建 / 结果解析白名单"""

from plugins.conversation_engine.core.workers.approval_review import build_review_prompt, parse_review


def test_parse_review_allow():
    assert parse_review('{"decision": "allow", "reason": "常规构建"}') == {
        "decision": "allow",
        "reason": "常规构建",
    }


def test_parse_review_code_block_and_case():
    raw = '```json\n{"decision": "DENY", "reason": "删除系统目录"}\n```'
    assert parse_review(raw) == {"decision": "deny", "reason": "删除系统目录"}


def test_parse_review_surrounding_text():
    assert parse_review('审核结论：{"decision": "allow", "reason": ""} 以上') == {
        "decision": "allow",
        "reason": "",
    }


def test_parse_review_rejects_bad_decision():
    """decision 白名单外一律 None（宿主回落人工，绝不猜）"""
    assert parse_review('{"decision": "maybe", "reason": "x"}') is None
    assert parse_review("") is None
    assert parse_review('{"reason": "缺 decision"}') is None
    assert parse_review("不是 JSON") is None  # 无拒绝语义词的长/中性文本不猜测


def test_parse_review_text_fallback_deny():
    """模型不守 JSON 格式输出短句：拒绝语义 → deny（fail-safe 侧回退）"""
    assert parse_review(" 不行") == {"decision": "deny", "reason": "不行"}
    assert parse_review("拒绝执行，该命令会删除系统目录")["decision"] == "deny"
    assert parse_review("dangerous command, deny")["decision"] == "deny"
    assert parse_review("不能放行：超出工作目录")["decision"] == "deny"


def test_parse_review_text_fallback_never_allow():
    """allow 文本回退带否定词防护：否定前缀存在时绝不判 allow"""
    assert parse_review("不能放行")["decision"] == "deny"  # 含否定 → deny 表命中
    assert parse_review("不可同意") is None  # 否定 + 无 deny 表词 → 回落人工
    assert parse_review("不允许执行")["decision"] == "deny"  # deny 表词优先


def test_parse_review_text_fallback_allow():
    """短句明确 allow 语义 → allow（否定词防护通过后）"""
    assert parse_review(" 可以") == {"decision": "allow", "reason": "可以"}
    assert parse_review("可以执行，常规构建操作")["decision"] == "allow"
    assert parse_review("allow")["decision"] == "allow"
    assert parse_review("没问题，执行吧")["decision"] == "allow"


def test_parse_review_text_fallback_long_output_ignored():
    """长文本不做语义回退（避免从大段解释里误捡关键词）"""
    assert parse_review("分析" * 50 + "结论是拒绝") is None


def test_parse_review_reason_truncated():
    raw = '{"decision": "deny", "reason": "' + "x" * 500 + '"}'
    assert parse_review(raw)["reason"] == "x" * 200


def test_build_review_prompt_contains_context():
    p = build_review_prompt(
        "Bash",
        {"command": "rm -rf /"},
        "D:/work/proj",
        {"writes": True, "paths": ["C:/Windows"]},
    )
    assert "Bash" in p and "rm -rf /" in p and "D:/work/proj" in p
    assert "deny" in p  # 提示词含输出格式要求


def test_build_review_prompt_without_context_unchanged_shape():
    """无上下文时 prompt 退回原形态（不出现任务上下文段）"""
    p = build_review_prompt("Bash", {"command": "ls"}, "D:/work/proj", {})
    assert "任务上下文" not in p
    assert "判定标准" in p


def test_build_review_prompt_renders_context_block():
    """上下文段含用户目标与本轮轨迹；参数摘要过长时由 worker 侧截断"""
    ctx = {
        "current_tool": "Bash",
        "user_goal": "清理项目构建产物后重新打包",
        "round_steps": [
            {"tool": "Bash", "args": '{"command": "npm run build"}'},
            {"tool": "read", "args": '{"path": "package.json"}'},
        ],
    }
    p = build_review_prompt("Bash", {"command": "rm -rf ./dist"}, "D:/work/proj", {}, context=ctx)
    assert "任务上下文" in p
    assert "清理项目构建产物后重新打包" in p
    assert "npm run build" in p
    assert "package.json" in p


def test_build_review_prompt_criteria_goal_oriented():
    """判定标准第 1 条按目标一致性 + 范围，不再是操作类型白名单"""
    p = build_review_prompt("Bash", {"command": "ls"}, "D:/work/proj", {})
    assert "服务于本次用户目标" in p
    assert "不限于此" in p  # deny 枚举降级为典型情形
    assert "拿不准时一律 deny" in p  # fail-safe 不动


def test_build_review_prompt_context_bad_type_ignored():
    """context 非 dict（None/字符串/列表）时不炸，prompt 退回无上下文形态"""
    for bad in (None, "x", [], 42):
        p = build_review_prompt("Bash", {"command": "ls"}, "D:/w", {}, context=bad)
        assert "任务上下文" not in p


def test_format_context_ignores_malformed_steps():
    """轨迹条目缺 tool 名或超上限时安全降级（不抛异常）"""
    from plugins.conversation_engine.core.workers.approval_review import _format_context

    out = _format_context({"user_goal": "g", "round_steps": [{}, {"tool": ""}, "bad", {"tool": "read"}]})
    assert "g" in out
    assert "read\n" in out  # 缺 args 时渲染为裸工具名，不带空括号
    assert _format_context({}) == ""
    assert _format_context(None) == ""


def _run_review_with_fake_client(monkeypatch, session_id):
    """跑一次 ApprovalReviewTask.run，返回传给 build_openai_client 的 extra_headers"""
    from plugins.conversation_engine.core.workers import approval_review as ar

    captured = {}

    class _FakeClient:
        pass

    def fake_build(api_key, base_url, timeout=None, extra_headers=None):
        captured["extra_headers"] = extra_headers
        return _FakeClient()

    def fake_chat(client, *, model, messages, temperature=None, max_tokens=None, top_p=None):
        return '{"decision": "allow", "reason": "ok"}'

    monkeypatch.setattr("plugins.foundation.utils.http_client.build_openai_client", fake_build)
    monkeypatch.setattr("plugins.foundation.utils.http_client.chat_completion_text", fake_chat)
    monkeypatch.setattr(
        "plugins.conversation_engine.core.modelmeta.provider_profile.get_provider_profile",
        lambda cfg: {"family": "opencode", "session_header": "x-opencode-session"},
    )

    results = []
    task = ar.ApprovalReviewTask(
        tool_name="write",
        arguments={"path": "a.py"},
        workdir="D:/w",
        llm_config={"API_KEY": "k", "API_URL": "https://opencode.ai/zen/v1", "模型名称": "m"},
        callback=lambda result, error=None: results.append((result, error)),
        session_id=session_id,
    )
    task.run()
    assert results and results[0][0] == {"decision": "allow", "reason": "ok"}
    return captured.get("extra_headers")


def test_run_injects_session_header(monkeypatch):
    """审核自建 client 必须注入网关会话头（OpenCode 缺头 400 MissingSessionID）"""
    headers = _run_review_with_fake_client(monkeypatch, "sess-abc")
    assert headers == {"x-opencode-session": "sess-abc"}


def test_run_without_session_id_sends_no_gateway_header(monkeypatch):
    """会话 ID 缺失时不构造空会话头（网关空值同样会拒），但审核流程照常走通"""
    headers = _run_review_with_fake_client(monkeypatch, "")
    assert not headers or "x-opencode-session" not in headers
