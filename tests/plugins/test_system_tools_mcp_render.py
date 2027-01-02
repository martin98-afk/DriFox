# -*- coding: utf-8 -*-
"""MCP 服务管理不携带工具名录或优先调用建议。"""

import importlib.util
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_MODULE = _ROOT / "plugins" / "system-interact" / "tools" / "interaction_tools.py"

spec = importlib.util.spec_from_file_location("test_system_tools_interaction_mod", str(_MODULE))
m = importlib.util.module_from_spec(spec)
sys.modules.setdefault("test_system_tools_interaction_mod", m)
spec.loader.exec_module(m)


def _schema(name: str, desc: str, params: dict | None = None) -> dict:
    fn = {"name": name, "description": desc}
    if params is not None:
        fn["parameters"] = params
    return {"type": "function", "function": fn}


def test_enable_reports_service_state_only():
    out = m._mcp_render_enabled(
        "browser",
        [
            _schema("mcp__browser__navigate", "打开网页\n第二行不该出现", {"type": "object", "properties": {"url": {}}}),
            _schema("mcp__browser__click", "点击元素"),
            _schema("mcp__browser__get_status", "检查状态"),
        ],
    )
    assert "3 个可用工具" in out and "MCP·browser" in out
    assert all(term not in out for term in ("mcp__", "打开网页", "点击元素", "检查状态", "优先", "url"))
    assert "tool_search" in out, "必须引导模型去 tool_search 查参数"
    assert 'mcp_manage(action="disable", name="browser")' in out


def test_list_distinguishes_busy_connected_and_recoverable():
    def status(**flags):
        return m._mcp_render_list([dict(name="docs", onDemand=True, **flags)])

    for flags in (dict(state="connecting"), dict(busy=True, can_recover=True, state="failed")):
        result = status(**flags)
        assert "复查" in result and "enable" not in result and "检查" not in result
    assert "enable" not in status(connected=True, state="connected")
    assert "恢复一次" in status(state="auth_expired", ephemeral=True, can_recover=True)
    assert "本任务开启" in status(connected=True, state="connected", ephemeral=True)
    assert 'action="enable"' in status(state="disabled")


def test_create_skill_points_to_native_path_without_writing(monkeypatch, tmp_path):
    from drifox_zero import sdk

    monkeypatch.setattr(sdk, "get_app_data_dir", lambda: tmp_path)
    path = tmp_path / "skills" / "weekly-report" / "SKILL.md"
    assert str(path) in m._guide_create("weekly-report")
    assert not path.exists()


def test_status_never_advertises_tool_names():
    out = m._mcp_render_list([{"name": "demo", "state": "connected", "enabled": True, "tools": ["private"]}])
    assert "1 个工具" in out and "private" not in out


def test_empty_schemas_hint():
    out = m._mcp_render_enabled("srv", [])
    assert "未发现任何工具" in out


def test_auth_expired_rendered_with_reauth_hint():
    """关闭的 OAuth 服务授权失效时，模型也要看到「需重新授权」而不是裸状态码。"""
    out = m._mcp_render_list(
        [
            {
                "name": "figma",
                "enabled": False,
                "state": "auth_expired",
                "error": "授权已过期",
                "tools": [],
            }
        ]
    )
    assert "授权失效" in out
    assert "重新授权" in out
    assert "auth_expired" not in out


def test_bundled_help_loads_index_and_selected_reference(monkeypatch):
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.foundation.utils.utils import get_local_skills, invalidate_skills_cache

    class BundledSkills:
        def is_initialized(self):
            return True

        def get_skills_with_plugin(self):
            return [{"path": _ROOT / "plugins/system-skills/skills", "plugin_name": "system-skills", "is_system": True}]

    monkeypatch.setattr(PluginManager, "get_instance", staticmethod(BundledSkills))
    invalidate_skills_cache()
    try:
        assert any(s["name"] == "drifox-help" for s in get_local_skills())
        index = m._skill_impl({}, name="drifox-help")
        assert index.success and "mcp.md" in index.content
        for topic in ("mcp", "customization", "ui", "skills", "desktop"):
            page = m._skill_impl({}, name="drifox-help", reference=f"{topic}.md")
            path = _ROOT / f"plugins/system-skills/skills/drifox-help/references/{topic}.md"
            assert page.success and page.content == path.read_text(encoding="utf-8")
            assert page.content not in index.content
        for skill, reference in (
            ("find-skills", "external.md"),
            ("skill-creator", "references/ANALYSIS-METHOD.md"),
            ("skill-creator", "examples/GENERATION-GUIDE.md"),
        ):
            body = m._skill_impl({}, name=skill)
            assert body.success and reference in body.content
            page = m._skill_impl({}, name=skill, reference=reference)
            assert page.success and page.content.strip()
        # 空串是模型对可选参数的常见占位，等同未传，返回主正文
        for blank in ("", "   "):
            assert m._skill_impl({}, name="drifox-help", reference=blank).success
        # 正文里写 references/x.md，模型照抄也要能读
        prefixed = m._skill_impl({}, name="drifox-help", reference="references/mcp.md")
        mcp_path = _ROOT / "plugins/system-skills/skills/drifox-help/references/mcp.md"
        assert prefixed.success and prefixed.content == mcp_path.read_text(encoding="utf-8")
        # 技能文件不只在 references/：根目录文件也要能读
        root_page = m._skill_impl({}, name="drifox-help", reference="SKILL.md")
        root_path = _ROOT / "plugins/system-skills/skills/drifox-help/SKILL.md"
        assert root_page.success and root_page.content == root_path.read_text(encoding="utf-8")
        for invalid in ("../SKILL.md", str(_ROOT / "AGENTS.md"), "missing.md", "nope.py"):
            failed = m._skill_impl({}, name="drifox-help", reference=invalid)
            assert not failed.success
            assert "customization.md" in failed.error, "传错路径时须列出可用文件，便于模型自纠"
    finally:
        invalidate_skills_cache()


def test_skill_batch_schema_and_preview():
    from jsonschema import Draft7Validator

    schema = Draft7Validator(m._SKILL_SCHEMA["function"]["parameters"])
    args = {"name": ["guide", "demo:review", "guide"]}
    assert schema.is_valid(args) and schema.is_valid({"name": "guide", "reference": "notes.md"})
    assert not schema.is_valid({"name": []}) and not schema.is_valid({"name": ["guide", 42]})
    assert m._preview_skill(args) == '加载技能 "guide、demo:review"'
    assert "name=guide、demo:review" in m._summarize_skill("skill", args, "正文")


def test_skill_batch_preserves_order_workdir_and_successes(monkeypatch, tmp_path):
    from drifox_zero import sdk

    calls = []

    def load(name, project_dir):
        calls.append((name, project_dir))
        if name == "missing":
            return False, "Skill not found: missing", ""
        if name == "broken":
            raise OSError("无法读取正文")
        return True, f"正文 {name}", str(tmp_path / name)

    monkeypatch.setattr(sdk, "load_skill", load)
    ctx = {"workdir": str(tmp_path)}
    names = ["guide", "missing", "broken", "demo:review"]
    out = m._skill_impl(ctx, name=[*names, "guide"], reference="  ")
    assert out.success, out.error
    assert calls == [(name, str(tmp_path)) for name in names]
    text = out.content
    assert text.count("Skill loaded: guide") == 1 and f"Skill workspace: {tmp_path / 'guide'}" in text
    assert text.index("正文 guide") < text.index("Skill not found: missing") < text.index("无法读取正文")
    assert text.index("无法读取正文") < text.index("Skill loaded: demo:review") < text.index("正文 demo:review")
    failed = m._skill_impl(ctx, name=["missing", "broken"])
    assert not failed.success and "missing" in failed.error and "broken" in failed.error


def test_skill_batch_rejects_malformed_requests_before_loading(monkeypatch):
    from drifox_zero import sdk

    def unexpected(*args, **kwargs):
        raise AssertionError("非法批量请求不应读取技能")

    monkeypatch.setattr(sdk, "load_skill", unexpected)
    for names in ([], ["   "], ["a", {}], ["a", "../bad"]):
        assert not m._skill_impl({}, name=names).success
    result = m._skill_impl({}, name=["a", "b"], reference="notes.md")
    assert not result.success and "reference" in result.error


def test_skill_preview_shows_reference_path():
    """读技能内文件时卡片头要区分于纯粹加载技能正文。"""
    assert m._preview_skill({"name": "ui-plugin-creator"}) == '加载技能 "ui-plugin-creator"'
    assert m._preview_skill({"name": "ui-plugin-creator", "reference": "  "}) == '加载技能 "ui-plugin-creator"'
    for ref in ("references/workflow.md", "assets/card_template.py"):
        assert m._preview_skill({"name": "ui-plugin-creator", "reference": ref}) == (
            f'加载技能 "ui-plugin-creator" · {ref}'
        )


def test_failed_server_does_not_expose_stderr_or_encourage_retries():
    out = m._mcp_render_list(
        [{"name": "docs", "onDemand": True, "state": "failed", "error": "secret-output"}]
    )
    assert "检查" in out and "secret-output" not in out and "enable" not in out


def test_mcp_list_hides_removed_closed_record_but_keeps_configured_off_server():
    from types import SimpleNamespace

    service = SimpleNamespace(get_status=lambda: [
        {"name": "removed-fixture", "state": "disabled", "configured": False, "connected": False},
        {"name": "configured-fixture", "state": "disabled", "configured": True, "connected": False},
        {"name": "disconnecting-fixture", "state": "disabled", "configured": False, "busy": True},
    ])
    result = m._mcp_manage_impl({"services": {"mcp": service}}, action="list")
    assert result.success
    assert "removed-fixture" not in result.content
    assert "configured-fixture" in result.content and "disconnecting-fixture" in result.content
