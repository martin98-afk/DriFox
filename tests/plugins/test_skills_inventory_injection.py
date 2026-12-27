# -*- coding: utf-8 -*-
"""偏好技能 / 子智能体清单注入：auto_enable 免启用、enabled 过滤、去重与事件分工

清单渲染已从主程序 AgentManager 迁到 system-hooks 插件（数据经能力池自取），
这些断言随之针对 hook。
"""

import importlib.util
from pathlib import Path

import pytest

_HOOKS_DIR = Path(__file__).resolve().parents[2] / "plugins" / "system-hooks" / "hooks"

def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"_test_{name}", str(_HOOKS_DIR / f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

@pytest.fixture()
def skills_hook():
    return _load("inject_skills_content")

def _skills(*entries):
    return [
        {"name": name, "qualified_name": name, "description": desc, "auto_enable": auto}
        for name, desc, auto in entries
    ]

@pytest.fixture()
def patch_sdk(monkeypatch):
    """替换 hook 依赖的 SDK 符号：技能来源、启用名单、会话快照。"""

    def _install(skills, enabled=(), messages=None):
        import drifox_zero.sdk as sdk

        monkeypatch.setattr(sdk, "get_local_skills", lambda project_dir=None: skills)

        def caps_for(cap_id, surface=""):
            if cap_id == "config.read":
                return lambda key, default=None: list(enabled) if key == "llm_enabled_skills" else default
            if cap_id == "session.read":
                return lambda *a, **k: {"messages": messages or []}
            return None

        monkeypatch.setattr(sdk, "caps_for", caps_for)

    return _install

def test_auto_enable_skill_included_without_enabled_list(skills_hook, patch_sdk):
    patch_sdk(_skills(("normal-skill", "N", False), ("proj-skill", "P", True)), enabled=())
    out = skills_hook.hook("SessionStart", {"project_root": "/proj"})
    assert "proj-skill" in out
    assert "normal-skill" not in out

def test_enabled_list_still_respected(skills_hook, patch_sdk):
    patch_sdk(_skills(("a", "A", False)), enabled=("a",))
    assert "### a" in skills_hook.hook("SessionStart", {})

    patch_sdk(_skills(("a", "A", False)), enabled=())
    assert skills_hook.hook("SessionStart", {}) == ""

def test_skills_wrapped_with_tag(skills_hook, patch_sdk):
    patch_sdk(_skills(("a", "A", False)), enabled=("a",))
    out = skills_hook.hook("SessionStart", {})
    assert out.startswith("<enabled_skills>")
    assert out.rstrip().endswith("</enabled_skills>")

def test_build_system_prompt_skips_when_session_has_inventory(skills_hook, patch_sdk):
    """主对话（context 带 session_id）且会话消息已有清单 → 系统提示不重复注入。"""
    messages = [
        {"role": "user", "_hook_event": "SessionStart", "content": "<enabled_skills>x</enabled_skills>"}
    ]
    patch_sdk(_skills(("a", "A", False)), enabled=("a",), messages=messages)
    assert skills_hook.hook("BuildSystemPrompt", {"session_id": "s1"}) == ""

def test_build_system_prompt_injects_without_session(skills_hook, patch_sdk):
    """子智能体 / Gateway（context 无 session_id）→ 系统提示兜底注入。"""
    patch_sdk(_skills(("a", "A", False)), enabled=("a",), messages=[])
    assert "### a" in skills_hook.hook("BuildSystemPrompt", {})

def test_session_start_has_no_agent_inventory():
    import json

    hooks = json.loads((_HOOKS_DIR / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert "inject_subagent" not in json.dumps(hooks)


def test_large_skill_inventory_and_changes_have_bounded_previews(skills_hook, patch_sdk):
    entries = _skills(*[(f"skill{i}", "d" * 400, True) for i in range(500)])
    patch_sdk(entries, enabled=["skill499"])
    preview = skills_hook.hook("SessionStart", {})
    assert len(preview) < 1900 and "skill499" in preview and "manage_skill" in preview
    changes = _load("format_tool_changes").hook("PluginChanged", {"diff": {"tools_added": ["tool"] * 5000}})
    assert len(changes) < 300 and "5000" in changes and "tool_search" in changes


def test_skill_and_mcp_paging(patch_sdk, monkeypatch, tmp_path):
    from importlib import import_module

    import drifox_zero.sdk as sdk

    interaction = import_module("plugins.system-interact.tools.interaction_tools")
    entries = _skills(*[(f"skill{i}", "d" * 400, True) for i in range(50)])
    for item in entries:
        item["path"] = str(tmp_path)
    patch_sdk(entries)
    monkeypatch.setattr(sdk, "get_app_data_dir", lambda: tmp_path)
    assert "page=2" in interaction._skill_inventory()
    assert "skill49" in interaction._skill_inventory(page=4)
    servers = [{"name":f"server{i}"} for i in range(25)]
    assert "server24" not in interaction._mcp_render_list(servers)
    assert "server24" in interaction._mcp_render_list(servers, page=3)


def test_short_inventory_preserves_full_skill_description(skills_hook, patch_sdk, tmp_path):
    from plugins.foundation.utils.utils import _parse_skill_dir
    from tools.eol_guard import write_text_keep_eol

    file = tmp_path / "SKILL.md"
    write_text_keep_eol(
        file,
        "---\nname: query\ndescription: 详细的使用条件和说明\nmetadata:\n  short-description: 查询记录\n---\n# 操作步骤",
    )
    skill = _parse_skill_dir(tmp_path, "builtin")
    patch_sdk([skill], enabled=["query"])
    for event in ("SessionStart", "BuildSystemPrompt"):
        preview = skills_hook.hook(event, {})
        assert "查询记录" in preview and "使用条件" not in preview and "操作步骤" not in preview
    assert skill["description"] == "详细的使用条件和说明"
    skill["short_description"] = " "
    assert "详细的使用条件和说明" in skills_hook.hook("SessionStart", {})


def test_visualization_brief_reaches_session_and_prompt(skills_hook, patch_sdk):
    """核对真实技能包的短说明能进入两个入口，且遵守启用名单。"""
    from plugins.foundation.utils.utils import _parse_skill_dir

    path = _HOOKS_DIR.parents[1] / "system-skills/skills/visualization"
    skill = _parse_skill_dir(path, "system-skills", True)
    brief = skill["short_description"]
    assert "主动" in brief and len(brief) <= 120
    patch_sdk([skill], enabled=(skill["name"],))
    for event in ("SessionStart", "BuildSystemPrompt"):
        assert brief in skills_hook.hook(event, {})
    patch_sdk([skill], enabled=())
    assert brief not in skills_hook.hook("SessionStart", {})
