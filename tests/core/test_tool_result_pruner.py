# -*- coding: utf-8 -*-
"""S1 验收：工具结果截断（DSH tool-result-pruner 对齐）

验收标准：
1. prune_tool_result 单元行为：>8192 截断、头 4096 + 尾 1024、省略标记含被裁字符数
2. 集成：build_messages 组装后超长 tool 结果不全量进上下文
3. 量化：同会话 token 用量可测下降（截断前后对比）
4. 边界：不超阈值 / 非字符串 / 空串不受影响
"""

import pytest

from plugins.context_pipeline.core.context.builder import (
    TOOL_RESULT_HEAD_KEEP,
    TOOL_RESULT_MAX_LEN,
    TOOL_RESULT_TAIL_KEEP,
    ContextBudgetAllocator,
    PRUNE_SKIP_TOOLS,
    prune_tool_result,
    resolve_tool_result_max_len,
)
from plugins.foundation.infra.token_estimator import count_messages_tokens


class TestPruneToolResultUnit:
    def test_short_content_untouched(self):
        s = "x" * 100
        assert prune_tool_result(s) == s

    def test_exact_threshold_untouched(self):
        s = "x" * TOOL_RESULT_MAX_LEN
        assert prune_tool_result(s) == s

    def test_over_threshold_truncated(self):
        s = "A" * 10000
        out = prune_tool_result(s)
        assert len(out) < TOOL_RESULT_MAX_LEN
        assert "已截断中间" in out
        assert "A" * TOOL_RESULT_HEAD_KEEP in out  # 头部保留
        assert out.endswith("A" * TOOL_RESULT_TAIL_KEEP)  # 尾部保留

    def test_ellipsis_reports_dropped_count(self):
        s = "x" * 20000
        out = prune_tool_result(s)
        dropped = 20000 - TOOL_RESULT_HEAD_KEEP - TOOL_RESULT_TAIL_KEEP
        assert f"{dropped} 字符" in out

    def test_head_tail_custom_params(self):
        s = "x" * 1000
        out = prune_tool_result(s, max_len=100, head_keep=40, tail_keep=10)
        assert out.startswith("x" * 40)
        assert out.endswith("x" * 10)
        assert "已截断中间" in out

    def test_non_string_untouched(self):
        assert prune_tool_result(None) is None
        assert prune_tool_result(12345) == 12345
        assert prune_tool_result("") == ""

    def test_head_tail_overlap_fallback(self):
        """head+tail 超过原文长度时保底只留 head"""
        s = "x" * 200
        out = prune_tool_result(s, max_len=10, head_keep=150, tail_keep=100)
        assert len(out) <= 150


class TestPruneStructuredHints:
    """分层截断（A/B/D）：省略标记必须可操作，避免 LLM 盲目重查"""

    def _read_output(self, start=100, end=800, total=5000, width=26):
        lines = [("def func_%04d(self, arg):  # c%04d" % (i, i))[:width] for i in range(1, total + 1)]
        return f"#File: src/main.py (Lines {start}-{end} of {total})\n" + "\n".join(lines[: end - start + 1])

    def test_read_result_gives_line_range_hint(self):
        """A: read 结果截断后标记含文件行号区间 + read 取回指引"""
        out = prune_tool_result(self._read_output())
        assert "已截断中间" in out
        assert "文件第" in out
        assert "read src/main.py startline=" in out

    def test_read_result_line_range_reasonable(self):
        """A: 行号区间应落在原始区间 (100-800) 内"""
        out = prune_tool_result(self._read_output())
        import re

        m = re.search(r"startline=(\d+) endline=(\d+)", out)
        assert m, "应给出 read 取回指引"
        start, end = int(m.group(1)), int(m.group(2))
        assert 100 <= start <= end <= 800

    def test_read_result_head_tail_intact(self):
        """A: 头部 header 与尾部内容必须保留"""
        out = prune_tool_result(self._read_output())
        assert out.startswith("#File: src/main.py (Lines 100-800")
        assert "func_0700" in out  # 尾部内容

    def test_grep_result_keeps_entry_index(self):
        """B: 行式条目结果按行保留头尾条目，标记含条目区间"""
        content = "匹配文件: src/a.py\n" + "\n".join(f"{i}:match line {i}" for i in range(1, 3000))
        out = prune_tool_result(content)
        assert "已省略中间第" in out
        assert "个条目" in out
        # 头尾条目保留（索引不丢）
        assert out.startswith("匹配文件: src/a.py\n1:match line 1")
        assert "2999:match line 2999" in out

    def test_glob_result_keeps_entry_index(self):
        """B: glob 文件列表按行保留头尾"""
        content = "找到 5000 个文件:\n" + "\n".join(f"src/mod{i}.py" for i in range(1, 5001))
        out = prune_tool_result(content)
        assert "已省略中间第" in out
        assert out.startswith("找到 5000 个文件:\nsrc/mod1.py")
        assert out.endswith("src/mod5000.py")

    def test_dynamic_threshold_scales_with_context(self):
        """D: 截断阈值随模型上下文容量动态放大"""
        assert resolve_tool_result_max_len(None) == TOOL_RESULT_MAX_LEN
        assert resolve_tool_result_max_len({"上下文长度": 32000}) == TOOL_RESULT_MAX_LEN * 1.5
        assert resolve_tool_result_max_len({"上下文长度": 64000}) == TOOL_RESULT_MAX_LEN * 2
        assert resolve_tool_result_max_len({"上下文长度": 128000}) == TOOL_RESULT_MAX_LEN * 3

    def test_dynamic_threshold_skips_truncate_for_large_context(self):
        """D: 长上下文模型下中等结果不再被截断"""
        s = "y" * 10000  # 超过基础 8192，但低于 128K 模型阈值 24576
        out = prune_tool_result(s, llm_config={"上下文长度": 128000})
        assert out == s

    def test_skip_tools_untouched(self):
        """受保护工具（question/skill/todoread）结果永不截断"""
        s = "q" * 90000
        for name in PRUNE_SKIP_TOOLS:
            assert prune_tool_result(s, tool_name=name) == s


# ==================== 集成测试 ====================
class _FakeAgentManager:
    def get_agent_system_prompt(self, *a, **k):
        return "system prompt"


class _FakeSession:
    system_prompt = ""
    _system_prompt_agent = None
    compaction_cache = None

    def __init__(self, messages):
        self.messages = messages

    def get_context_messages(self):
        return self.messages

    def set_compaction_state(self, s):
        pass

    def set_compaction_cache(self, c):
        pass


def _allocator():
    return ContextBudgetAllocator(_FakeAgentManager())


def _tool_history(long_content: str):
    return [
        {"role": "user", "content": "请执行命令"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "call_1", "name": "bash", "content": long_content, "success": True},
        {"role": "assistant", "content": "完成"},
    ]


class TestBuildMessagesPrune:
    def test_long_tool_result_not_truncated_in_context(self):
        """send 投影不再裁剪历史 tool 结果（P0-1：裁剪只在 ingest 生效）。

        旧断言是「超长结果被截断到 TOOL_RESULT_MAX_LEN 以下」。P0-1 后
        send 阶段不碰历史（否则每轮按运行时窗口重裁会击穿前缀缓存），
        未定稿存量靠一次性回填处理。本用例守住「消息仍保留且内容原样」。
        """
        long_content = "R" * 30000
        session = _FakeSession(_tool_history(long_content))
        messages = _allocator().build_messages(session, {"max_tokens": 8000}, current_agent="build")
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        assert tool_msgs, "应保留 tool 消息"
        assert tool_msgs[0]["content"] == long_content, "send 投影不应改写历史 tool 结果"

    def test_short_tool_result_untouched_in_context(self):
        short_content = "ok"
        history = _tool_history(short_content)
        # 消息条数故意与 long 测试不同，规避 consolidate_messages (id,len) 缓存脏命中
        history.append({"role": "user", "content": "附加消息避免缓存撞键"})
        session = _FakeSession(history)
        messages = _allocator().build_messages(session, {"max_tokens": 8000}, current_agent="build")
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        assert tool_msgs[0]["content"] == "ok"

    def test_token_usage_not_dropped(self):
        """量化：send 不再裁剪后，组装前后 token 应相等（不再下降）。

        P0-1 前该用例断言「裁剪省一半以上 token」；现在省 token 的职责在
        ingest（落盘 + 截断），send 链路只做投影，不应改变 token 总量。
        """
        long_content = "T" * 50000
        session = _FakeSession(_tool_history(long_content))
        allocator = _allocator()
        raw_msgs = _tool_history(long_content)
        raw_tokens = count_messages_tokens(raw_msgs)
        projected_msgs = allocator.build_messages(session, {"max_tokens": 8000}, current_agent="build")
        projected_tokens = count_messages_tokens(projected_msgs)
        assert projected_tokens >= raw_tokens, (
            f"send 投影不应削减 tool 内容: raw={raw_tokens}, projected={projected_tokens}"
        )
        tool_msgs = [m for m in projected_msgs if m.get("role") == "tool"]
        assert tool_msgs and tool_msgs[0]["content"] == long_content


@pytest.mark.parametrize("prefix", ["", "#File: demo.txt (Lines 1-502 of 502)\n", "匹配文件: demo.txt\n"])
@pytest.mark.parametrize("keep", [0, -1])
def test_nonpositive_keep_excludes_requested_side(prefix, keep):
    content = prefix + "HEAD\n" + "line\n" * 500 + "TAIL"
    head = prune_tool_result(content, max_len=200, head_keep=100, tail_keep=keep)
    tail = prune_tool_result(content, max_len=200, head_keep=keep, tail_keep=100)
    assert head.startswith(prefix + "HEAD")
    assert "TAIL" not in head
    assert tail.endswith("TAIL")
    assert "HEAD" not in tail
    assert max(len(head), len(tail)) < len(content)
