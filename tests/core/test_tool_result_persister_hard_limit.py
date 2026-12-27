# -*- coding: utf-8 -*-
"""工具结果落盘双层兜底（needs_persist）+ tool_offload 完整链路。

背景（T-025 实测）：is_command_failure 只认 bash 的「[Error] Command exited with code 」，
powershell 的「[Error] PowerShell 退出码 1:」不被识别，叠加「失败结果直接跳过」后
459 万 / 168,583 字符的失败输出会原样进入历史。

三档语义：
- bash 类失败 > command_error_threshold(4000) → 落盘（保住既有 820 条）
- 非 bash 失败 > _FAILURE_PERSIST_LIMIT(50K) → 落盘（本次新增）
- 任意结果 > _HARD_PERSIST_LIMIT(200K) → 无条件落盘
- 成功结果 → 原 single 阈值
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from plugins.conversation_engine.core.context.view import ContextView
from plugins.tool_runtime.execution import tool_result_persister as trp
from plugins.tool_runtime.execution.tool_result_persister import ToolResultPersister

PS_FAIL_HEAD = "[Error] PowerShell 退出码 1:\n"
BASH_FAIL_HEAD = "[Error] Command exited with code 1:\n"

@pytest.fixture
def persister(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: Path(tempfile.mkdtemp(dir=tmp_path)))
    return ToolResultPersister("persist-hard")

def _run(persister, name, success, content, tc_id="call_1", single=50_000):
    msg = {"role": "tool", "tool_call_id": tc_id, "name": name, "content": content, "success": success}
    out, stats = persister.process(
        [msg], single_threshold=single, total_threshold=200_000, command_error_threshold=4_000
    )
    return out[0], stats

def _ps_fail(size: int) -> str:
    return PS_FAIL_HEAD + "P" * (size - len(PS_FAIL_HEAD))

def test_powershell_failure_4m_persisted_with_diagnostic_preview(persister):
    """非 bash 失败 459 万字符 → 落盘，且走智能摘录预览（不是普通前 2000 字节）"""
    content = _ps_fail(4_592_584)
    out, stats = _run(persister, "powershell", False, content)
    assert stats.persisted_count == 1
    assert len(out["content"]) < 3_000
    assert "完整日志" in out["content"]
    meta = json.loads(open(stats.file_paths[0].replace(".txt", ".meta.json"), encoding="utf-8").read())
    assert meta["original_chars"] == len(content)

def test_powershell_failure_168k_persisted(persister):
    """真实样本量级 168,583（落在 50K~200K 区段，双层方案的核心增量）"""
    content = _ps_fail(168_583)
    out, stats = _run(persister, "powershell", False, content, tc_id="call_168k")
    assert stats.persisted_count == 1
    assert "完整日志" in out["content"]
    assert len(out["content"]) < 3_000

def test_powershell_success_300k_uses_block_preview(persister):
    """成功结果 > hard → 落盘，走普通 persisted-output 块（行为不回归）"""
    out, stats = _run(persister, "powershell", True, "O" * 300_000, tc_id="call_ok")
    assert stats.persisted_count == 1
    assert out["content"].lstrip().startswith("<persisted-output>")

def test_powershell_success_60k_not_persisted(persister):
    """成功结果 60K + single=100K → 不落盘：失败兜底阈值不得套到成功结果上"""
    out, stats = _run(persister, "powershell", True, "O" * 60_000, tc_id="call_60k", single=100_000)
    assert stats.persisted_count == 0
    assert len(out["content"]) == 60_000

def test_bash_failure_10k_still_persisted(persister):
    """守 820 条：bash 失败 4K~50K 必须仍走 command_error 路径落盘"""
    content = BASH_FAIL_HEAD + "B" * 10_000
    out, stats = _run(persister, "bash", False, content, tc_id="call_bash")
    assert stats.persisted_count == 1
    assert "Command exited with code 1" in out["content"] and "完整日志" in out["content"]

def test_needs_persist_failure_boundary(persister):
    """失败兜底阈值严格大于：恰好不落、+1 落"""
    limit = trp._FAILURE_PERSIST_LIMIT
    at, stats_at = _run(persister, "powershell", False, _ps_fail(limit), tc_id="call_at")
    assert stats_at.persisted_count == 0 and len(at["content"]) == limit
    over, stats_over = _run(persister, "powershell", False, _ps_fail(limit + 1), tc_id="call_over")
    assert stats_over.persisted_count == 1

def test_needs_persist_hard_boundary(persister):
    """绝对上限严格大于：成功结果恰好不落、+1 落（single 调大隔离变量）"""
    limit = trp._HARD_PERSIST_LIMIT
    at, stats_at = _run(persister, "read", True, "R" * limit, tc_id="call_hard_at", single=10**9)
    assert stats_at.persisted_count == 0 and len(at["content"]) == limit
    over, stats_over = _run(persister, "read", True, "R" * (limit + 1), tc_id="call_hard_over", single=10**9)
    assert stats_over.persisted_count == 1

def test_tier_entry_persists_168k_failure(monkeypatch):
    """完整链路：tool_offload.should_apply → apply → process 真被调用并落盘"""
    mod = _load_tier()

    content = _ps_fail(168_583)
    msg = {
        "role": "tool",
        "name": "powershell",
        "content": content,
        "success": False,
        "tool_call_id": "call_tier",
    }
    view = ContextView(messages=[msg], budget=1_000_000, target_tokens=500_000, llm_config={}, stage="ingest")
    view.session_id = "tier-probe"

    tier = mod.ToolOffloadTier()
    assert tier.should_apply(view) is True

    calls = []
    orig = ToolResultPersister.process
    monkeypatch.setattr(
        ToolResultPersister,
        "process",
        lambda self, batch, **kw: (calls.append(len(batch)) or orig(self, batch, **kw)),
    )
    monkeypatch.setattr(ToolResultPersister, "_persist", lambda self, r, c: "/tmp/fake.txt")

    outcome = tier.apply(view)
    assert calls == [1], "process 必须被调用一次"
    assert "落盘 1 个工具结果" in outcome.note
    assert len(outcome.messages[0]["content"]) < 3_000

def _load_tier():
    spec = importlib.util.spec_from_file_location(
        "tool_offload_probe",
        str(Path(__file__).resolve().parents[2] / "plugins/system-context/context_tiers/tool_offload.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_tier_should_apply_on_total_budget():
    """多条小结果合计 > 200K：靠 acc > total 触发（process 第二轮补落盘入口）"""
    mod = _load_tier()
    msgs = [
        {"role": "tool", "name": "read", "content": "r" * 30_000, "success": True, "tool_call_id": f"c{i}"}
        for i in range(10)
    ]
    view = ContextView(messages=msgs, budget=1_000_000, target_tokens=500_000, llm_config={}, stage="ingest")
    view.session_id = "total-probe"
    assert mod.ToolOffloadTier().should_apply(view) is True

def test_tier_warns_when_exempt_tool_exceeds_hard_limit(monkeypatch):
    """豁免工具（question）返回 >200K：should_apply 不放行但要告警留痕"""
    mod = _load_tier()
    warnings = []
    monkeypatch.setattr(mod.logger, "warning", warnings.append)
    msg = {
        "role": "tool",
        "name": "question",
        "content": "Q" * 250_000,
        "success": True,
        "tool_call_id": "call_q",
    }
    view = ContextView(messages=[msg], budget=1_000_000, target_tokens=500_000, llm_config={}, stage="ingest")
    view.session_id = "warn-probe"
    assert mod.ToolOffloadTier().should_apply(view) is False
    assert len(warnings) == 1
    assert "question" in warnings[0] and "250000" in warnings[0]
