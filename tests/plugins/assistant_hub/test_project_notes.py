# -*- coding: utf-8 -*-
"""test_project_notes.py — project_notes hook 开关解析测试（独立加载场景）。

回归覆盖：_enabled_for_primary 会话级临时助手 override 优先（原 bug：只读
主助手开关，@临时助手后项目笔记/项目上下文开关失效）。
"""

import importlib.util
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_MODULE = _ROOT / "plugins" / "assistant_hub" / "hooks" / "project_notes.py"

spec = importlib.util.spec_from_file_location("test_project_notes_mod", str(_MODULE))
m = importlib.util.module_from_spec(spec)
sys.modules.setdefault("test_project_notes_mod", m)
spec.loader.exec_module(m)


class _A:
    project_notes_enabled = True
    project_context_enabled = True


class _Mgr:
    """假 manager：overrides[sid]=aid → 该助手开关全关；否则主助手全开。"""

    def __init__(self):
        self.session_overrides = {}

    def active_id(self):
        return "main-1"

    def has(self, aid):
        return bool(aid)

    def get_session_override(self, sid):
        return self.session_overrides.get(sid, "")

    def get(self, aid):
        a = _A()
        if aid == "temp-1":
            a.project_notes_enabled = False
            a.project_context_enabled = False
        return a


def _patch_mgr(monkeypatch, mgr):
    monkeypatch.setattr(m, "_get_manager", lambda: mgr)


def test_subagent_always_allowed(monkeypatch):
    """子智能体始终注入，不受开关控制。"""
    _patch_mgr(monkeypatch, _Mgr())
    ctx = {"current_role": "subagent", "session_id": "s1"}
    assert m._enabled_for_primary(ctx, "project_notes_enabled") is True


def test_primary_no_session_reads_active_switch(monkeypatch):
    """无 session_id：读主助手开关（原行为保持）。"""
    mgr = _Mgr()
    _patch_mgr(monkeypatch, mgr)
    assert m._enabled_for_primary({"current_role": "primary"}, "project_notes_enabled") is True
    mgr.session_overrides["s1"] = "temp-1"  # 有 override 但无 session_id，不影响
    assert m._enabled_for_primary({"current_role": "primary"}, "project_notes_enabled") is True


def test_primary_uses_session_override_switch(monkeypatch):
    """会话 override 优先：临时助手关了开关 → 不注入（回归主 bug）。"""
    mgr = _Mgr()
    mgr.session_overrides["s1"] = "temp-1"
    _patch_mgr(monkeypatch, mgr)
    ctx = {"current_role": "primary", "session_id": "s1"}
    assert m._enabled_for_primary(ctx, "project_notes_enabled") is False
    assert m._enabled_for_primary(ctx, "project_context_enabled") is False
    # 其他会话无 override → 主助手开关，仍注入
    other = {"current_role": "primary", "session_id": "s2"}
    assert m._enabled_for_primary(other, "project_notes_enabled") is True


def test_primary_empty_override_falls_back_to_active(monkeypatch):
    """override 为空（未 @ 过 / 已清除）：回落主助手开关。"""
    mgr = _Mgr()
    _patch_mgr(monkeypatch, mgr)
    ctx = {"current_role": "primary", "session_id": "s1"}
    assert m._enabled_for_primary(ctx, "project_notes_enabled") is True


def test_mgr_unavailable_returns_false(monkeypatch):
    """manager 不可用：不允许注入，不抛异常。"""
    monkeypatch.setattr(m, "_get_manager", lambda: None)
    assert m._enabled_for_primary({"current_role": "primary"}, "project_notes_enabled") is False


def test_hook_notes_respects_override(monkeypatch, tmp_path):
    """hook_notes 端到端：@临时助手（开关关）→ 返回空串，不注入项目笔记。"""
    mgr = _Mgr()
    mgr.session_overrides["s1"] = "temp-1"
    _patch_mgr(monkeypatch, mgr)
    (tmp_path / "AGENTS.md").write_text("# 项目开发规范\n测试内容", encoding="utf-8")
    ctx = {
        "current_role": "primary",
        "session_id": "s1",
        "project_root": str(tmp_path),
        "project_name": tmp_path.name,
    }
    assert m.hook_notes("BuildSystemPrompt", ctx) == ""


def _notes(workdir):
    return m.hook_notes("BuildSystemPrompt", {"project_root": str(workdir), "current_role": "subagent"})


def test_notes_follow_worktree_to_cwd_order_and_override(tmp_path):
    root = tmp_path / "linked"
    leaf = root / "app" / "ui"
    leaf.mkdir(parents=True)
    (tmp_path / ".git").mkdir()
    (tmp_path / "AGENTS.md").write_bytes(b"outer repository")
    (root / ".git").write_bytes(b"gitdir: ../.git/worktrees/linked")
    (root / "AGENTS.md").write_bytes(b"root rules")
    (leaf.parent / "AGENTS.md").write_bytes(b"shadowed rules")
    (leaf.parent / "AGENTS.override.md").write_bytes(b"middle override")
    (leaf / "AGENTS.md").write_bytes(b"local rules")
    (leaf / "AGENTS.override.md").write_bytes(b"  ")
    result = _notes(leaf)
    assert result.index("root rules") < result.index("middle override") < result.index("local rules")
    assert "[app/AGENTS.override.md]" in result
    assert "outer repository" not in result and "shadowed rules" not in result


def test_notes_do_not_create_template_in_repo_subdir(tmp_path):
    (tmp_path / ".git").mkdir()
    subdir = tmp_path / "src"
    subdir.mkdir()
    _notes(subdir)
    assert not list(subdir.iterdir()) and not (tmp_path / "AGENTS.md").exists()


def test_notes_standalone_initialization_and_empty_user_file(tmp_path):
    (tmp_path / "AGENTS.md").write_bytes(b"outside")
    project = tmp_path / "standalone"
    project.mkdir()
    assert m.INITIAL_TEMPLATE in _notes(project)
    notes = project / "AGENTS.md"
    notes.write_bytes(b"  ")
    assert "outside" not in _notes(project)
    assert notes.read_bytes() == b"  "


def test_notes_generated_template_keeps_prompt_prefix_on_reload(tmp_path):
    """首次生成笔记后切走再切回，系统提示词里的项目指令应逐字相同。"""
    first = _notes(tmp_path)
    assert (tmp_path / "AGENTS.md").read_bytes() == m.INITIAL_TEMPLATE.encode("utf-8")
    assert _notes(tmp_path) == first


def test_notes_byte_budget_preserves_utf8(tmp_path):
    (tmp_path / "AGENTS.md").write_bytes(("甲" * 12000 + "尾部").encode())
    result = _notes(tmp_path)
    assert result.count("甲") == m._PROJECT_NOTES_BYTES // 3
    assert "尾部" not in result and "32 KiB" in result and "�" not in result


def test_context_dedup_cleared_after_local_message_mutation(monkeypatch, tmp_path):
    """清空/截断/删除消息后清指纹 → 下一次发送重新注入（含多工作区列表）。"""
    _patch_mgr(monkeypatch, _Mgr())
    monkeypatch.setattr(m, "_build_git_status_block", lambda cwd: "")
    state = m._dedup_state()
    with state.LOCK:
        state.FP.clear()
    try:
        from plugins.session_backend.core.conversation.backend import ChatBackend

        ctx = {
            "current_role": "primary",
            "session_id": "sid-dedup",
            "project_root": str(tmp_path),
            "additional_workspaces": ["/extra/workspace"],
        }
        first = m.hook_context("PreUserMessage", ctx)
        assert "## 项目上下文" in first and "/extra/workspace" in first
        assert m.hook_context("PreUserMessage", ctx) == ""  # 内容未变跳过

        other = dict(ctx, session_id="sid-other")
        assert "## 项目上下文" in m.hook_context("PreUserMessage", other)
        assert m.hook_context("PreUserMessage", other) == ""

        ChatBackend.reset_project_context_dedup(object(), "sid-dedup")
        again = m.hook_context("PreUserMessage", ctx)
        assert "## 项目上下文" in again and "/extra/workspace" in again
        assert m.hook_context("PreUserMessage", other) == ""  # 其他会话不受影响
    finally:
        with state.LOCK:
            state.FP.clear()
