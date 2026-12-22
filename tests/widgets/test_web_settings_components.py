# -*- coding: utf-8 -*-
"""工具/智能体/上下文/技能页（Servo 版）的 schema 与回写逻辑回归。

这些页 2026-12-10 首次改网页时把 PluginManager 取错（
PluginHostService.plugin_manager() 不存在），列表恒为空；本套用例锁住：
1. 插件清单能读到、按系统/用户分组；
2. 组件行 meta 与 Qt 版同口径，零工具插件只标注不给开关；
3. 细项搜索索引只包含本页负责的组件；
4. 写开关失败时把界面状态拉回去；
5. _plugin_manager 指向 PluginManager 单例；
6. 技能页分组、开关回写、详情与配套文件读取。
"""

import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.widgets.cards.settings import llm_settings_card as mod  # noqa: E402
from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard  # noqa: E402
from app.widgets.cards.settings.web_settings_page import _committed_height_for  # noqa: E402


class TestWebHeightCap:
    """超长网页（外观主题墙实测 17019px）不得撑爆 Servo 表面。"""

    def test_normal_page_keeps_content_height(self):
        assert _committed_height_for(1475, 9288, 700) == (1475, False)

    def test_tall_page_falls_back_to_inner_scroll(self):
        assert _committed_height_for(17019, 16000, 700) == (696, True)

    def test_inner_scroll_floors_at_320(self):
        assert _committed_height_for(20000, 16000, 120) == (320, True)


class TestThemeSwitchSync:
    """切主题必须同步外观页：音乐区块挂在主题上，曲目清单随主题变。"""

    def test_write_theme_style_rebuilds_appearance(self):
        card = LLMSettingsCard.__new__(LLMSettingsCard)
        cfg = MagicMock()
        cfg.ui_theme_style.value = "midnight"
        card.cfg = cfg
        rebuilt = []
        card.__dict__["_rebuild_theme_swatches"] = lambda: rebuilt.append(True)

        card._write_theme_style("midnight")
        cfg.set.assert_not_called()
        assert not rebuilt

        card._write_theme_style("forest")
        cfg.set.assert_called_once_with(cfg.ui_theme_style, "forest", save=True)
        assert rebuilt

    def test_set_schema_keeps_inner_scroll(self):
        from app.widgets.cards.settings.web_settings_page import SettingsWebPage

        page = SettingsWebPage.__new__(SettingsWebPage)
        page.__dict__["_schema"] = {}
        page.__dict__["_inner_scroll_top"] = 420
        page.__dict__["_saved_inner_scroll"] = 0
        loaded = []
        page.__dict__["load"] = lambda: loaded.append(True)

        page.set_schema({"sections": []})
        assert page._saved_inner_scroll == 420
        assert loaded


class _Plugin:
    def __init__(self, name, is_system, description, components):
        self.name = name
        self.is_system = is_system
        self.description = description
        self.components = components


def _stub_card(plugins, enabled=None, items_enabled=None):
    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card.__dict__["_components_sig"] = {}
    pm = MagicMock()
    pm.get_enabled_plugins.return_value = plugins
    pm.is_component_enabled.side_effect = lambda p, c: (enabled or {}).get(f"{p}:{c}", True)
    pm.is_item_enabled.side_effect = lambda p, c, i: (items_enabled or {}).get(
        f"{p}:{c}:{i}", True
    )
    pm.disabled_keys.return_value = frozenset()
    pm.disabled_items.return_value = []
    return card, pm


@pytest.fixture
def fake_pm(monkeypatch):
    def _install(pm):
        monkeypatch.setattr(
            "app.plugins.managers.plugin_manager.PluginManager.get_instance",
            staticmethod(lambda: pm),
        )
        return pm

    return _install


def test_plugin_manager_points_to_singleton(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        "app.plugins.managers.plugin_manager.PluginManager.get_instance",
        staticmethod(lambda: sentinel),
    )
    assert LLMSettingsCard._plugin_manager() is sentinel


def test_context_page_connects_after_its_initializer_is_defined():
    from app.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    html = ContextPipelinePage.document(None)
    initializer = html.index("window.connectSettings=function")
    connection = html.rindex("window.connectSettings(qt.webChannelTransport)")

    assert initializer < connection
    assert html.count("window.connectSettings(qt.webChannelTransport)") == 1
    assert "正在读取上下文流水线" in html
    assert "bridge.reportHeight" in html
    assert '<select data-setting="unit"' not in html
    assert '<select id="resolver"' not in html
    assert 'role="listbox"' in html
    assert "data-picker-option" in html
    assert "menu.getBoundingClientRect()" in html
    assert "整个阶段 · 消息差异" in html
    assert "data-step-select" in html
    assert "查看整个阶段" in html
    assert "撤销更改" in html
    assert "min-height:100vh" not in html
    assert "new ResizeObserver(reportHeight).observe(root)" in html
    assert "window.__reportHeightNow=()" in html
    assert "data-open-diff" not in html
    assert "处理前无此消息" not in html
    assert "处理后无此消息" not in html
    assert "查看原文" in html


def test_context_pipeline_hides_internal_plugin_and_policy_ids():
    import json
    from importlib import import_module
    from pathlib import Path

    from app.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    manifest_path = Path(__file__).resolve().parents[2] / "plugins/codex-context/.drifox-plugin/plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    visible_text = " ".join([
        manifest["display_name"]["zh"],
        manifest["config_schema"]["title"],
        manifest["description"],
        *(field["label"] + " " + field["description"] for field in manifest["config_schema"]["fields"]),
    ])
    assert "codex" not in visible_text.casefold()
    assert all(field.get("pipeline", {}).get("group") != "codex-window" for field in manifest["config_schema"]["fields"])
    assert "Codex" not in import_module("plugins.codex-context.context_tiers.codex_compact").CodexCompactTier.label
    assert "Codex" not in import_module("plugins.codex-context.context_tiers.codex_normalize").CodexNormalizeTier.label
    assert "Codex" not in import_module("plugins.codex-context.context_tiers.codex_tool_output").CodexToolOutputTier.label
    assert "Codex" not in import_module("plugins.codex-context.budget_resolvers.codex").CodexBudgetResolver.label

    labels = {
        "codex-context": "会话上下文管理",
        "codex_compact": "会话历史压缩",
        "codex": "上下文窗口预算",
    }
    text = ContextPipelinePage._friendly_runtime_text("需要 codex 策略 · codex_compact", labels)
    assert text == "需要 上下文窗口预算 策略 · 会话历史压缩"
    assert "codex" not in text.casefold()
    plugin_name = ContextPipelinePage._plugin_label("community-context", {"display_name": {"zh": "社区上下文"}})
    assert plugin_name == "社区上下文"
    assert ContextPipelinePage._source_label("plugin:community-context", {"community-context": plugin_name}) == "社区上下文"
    assert ContextPipelinePage._plugin_label(manifest["name"], manifest) == "会话上下文管理"


def test_context_message_map_colors_message_kinds():
    from app.widgets.cards.settings.context_pipeline_page import _message_cards

    items = _message_cards(
        "system prompt",
        [
            {"role": "user", "content": "question"},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "lookup", "arguments": "{}"}}]},
            {"role": "tool", "name": "lookup", "content": "result"},
            {"role": "assistant", "content": "answer"},
        ],
    )

    assert [item["kind"] for item in items] == ["system", "user", "tool-call", "tool-result", "assistant"]
    assert all(item["tokens"] > 0 for item in items)

    ingest_items = _message_cards("", [{"role": "tool", "name": "lookup", "content": "result"}])
    assert [item["kind"] for item in ingest_items] == ["tool-result"]


def test_context_preview_aligns_message_changes_without_shifting_following_messages():
    from app.widgets.cards.settings.context_pipeline_page import _message_changes

    before = [
        {"identity": "system", "kind": "system", "label": "系统提示", "tokens": 4, "text": "rules"},
        {"identity": "", "kind": "user", "label": "用户消息", "tokens": 8, "text": "question"},
        {"identity": "", "kind": "assistant", "label": "助手回复", "tokens": 10, "text": "intermediate answer"},
        {"identity": "call:call-1", "kind": "tool-call", "label": "工具调用", "tokens": 6, "text": "lookup({})"},
        {
            "identity": "tool:call-1",
            "kind": "tool-result",
            "label": "工具结果 · lookup",
            "tokens": 30,
            "text": "long result",
        },
        {"identity": "", "kind": "assistant", "label": "助手回复", "tokens": 8, "text": "final answer"},
    ]
    after = [
        before[0],
        before[1],
        before[3],
        {**before[4], "tokens": 12, "text": "shortened result"},
        before[5],
        {"identity": "", "kind": "user", "label": "用户消息", "tokens": 7, "text": "follow-up"},
    ]

    changes, counts = _message_changes(before, after)

    assert [(change["status"], (change["after"] or change["before"])["text"]) for change in changes] == [
        ("removed", "intermediate answer"),
        ("modified", "shortened"),
        ("added", "follow-up"),
    ]
    assert changes[1]["after"]["suffix"] == " result"
    assert counts == {"modified": 1, "removed": 1, "added": 1, "unchanged": 4}


def test_context_preview_detects_changes_beyond_the_visible_excerpt():
    from app.widgets.cards.settings.context_pipeline_page import _message_cards, _message_changes

    before = _message_cards("", [{"role": "assistant", "content": "x" * 5000 + "A"}])
    after = _message_cards("", [{"role": "assistant", "content": "x" * 5000 + "B"}])

    changes, counts = _message_changes(before, after)

    assert changes[0]["before"]["text"] == "A"
    assert changes[0]["after"]["text"] == "B"
    assert len(changes[0]["before"]["prefix"]) <= 71
    assert counts["modified"] == 1
    assert changes[0]["status"] == "modified"


def test_context_summary_is_not_user_input():
    from app.widgets.cards.settings.context_pipeline_page import _message_cards, _message_changes

    user = {"role": "user", "content": "保留兼容性"}
    latest = {"role": "user", "content": "接下来呢？"}
    summary = {"role": "user", "content": "已检查接口", "_compaction_summary": True}
    original = _message_cards("", [user, {"role": "assistant", "content": "检查中"}, latest])
    projected = _message_cards("", [user, summary, latest])
    retained = []
    changes, counts = _message_changes(original, projected, retained_users=retained)
    assert retained == ["保留兼容性", "接下来呢？"]
    assert counts == {"modified": 0, "removed": 1, "added": 1, "unchanged": 2}
    added = next(c["after"] for c in changes if c["status"] == "added")
    assert added["label"] == "历史摘要（自动生成）"
    assert added["kind"] == "summary"
    assert added["identity"] == "compaction_summary"

    # 即使摘要替换了用户消息，也不能显示成用户改写了自己的输入。
    changes, _ = _message_changes(_message_cards("", [user]), _message_cards("", [summary]))
    assert [change["status"] for change in changes] == ["removed", "added"]


def test_context_preview_keeps_distinct_tool_ids_separate():
    from app.widgets.cards.settings.context_pipeline_page import _message_cards, _message_changes

    item = {"role": "tool", "name": "search", "content": "ok"}
    before = _message_cards("", [{**item, "tool_call_id": "one"}])
    after = _message_cards("", [{**item, "tool_call_id": "two"}])
    changes, counts = _message_changes(before, after)
    assert [c["status"] for c in changes] == ["removed", "added"]
    assert counts["modified"] == 0


def test_context_stage_and_step_use_actual_pipeline_outputs(tmp_path):
    from app.plugins.contracts.context_policy import TierOutcome
    from app.plugins.registries.context_policy_registry import ContextPolicyRegistry
    from app.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    class Step:
        stages = {"ingest"}
        preview_safe = True

        def __init__(self, name, order):
            self.id = self.label = name
            self.order = order

        def should_apply(self, view):
            return True

        def apply(self, view):
            assert len(view.messages) == 1 and view.messages[0]["role"] == "tool"
            return TierOutcome([{**view.messages[0], "content": self.id}], note=self.id)

    page = ContextPipelinePage.__new__(ContextPipelinePage)
    registry = ContextPolicyRegistry()
    registry.register(Step("first", 1))
    registry.register(Step("second", 2))
    unsafe = Step("unsafe", 3)
    unsafe.preview_safe = False
    registry.register(unsafe)
    page.__dict__.update(
        stage="ingest",
        page="steps",
        selected_tier="",
        registry=registry,
        draft=registry.layout,
        _view=None,
        _preview_temp_dir=None,
        _new_preview_artifact_root=lambda: tmp_path,
        _llm_config=lambda: {"context_limit": 8192},
        _sample_context=lambda: (
            "rules",
            [{"role": "user", "content": "ask"}, {"role": "tool", "tool_call_id": "test", "content": "raw"}],
        ),
    )
    plan = registry.describe("ingest")
    whole = page._project_sample(plan)
    assert whole["selected_changes"][0]["before"]["text"] == "raw"
    assert whole["selected_changes"][0]["after"]["text"] == "second"
    assert whole["change_counts"]["unchanged"] == 0
    assert whole["metrics"][-1]["preview_skipped"]
    assert whole["selected_changes"][0]["steps"] == ["first", "second"]
    page._action("select:second")
    step = page._project_sample(plan)
    assert step["selected_changes"][0]["before"]["text"] == "first"
    assert step["selected_before_tokens"] == whole["metrics"][0]["after"]
    assert step["selected_after_tokens"] == whole["output_tokens"]
    page._action("page:budget")
    assert page.stage == "send"
    assert page._project_sample(registry.describe("send"))["change_counts"]["unchanged"] == 3


def test_custom_send_tier_is_previewed_from_its_registered_output():
    from app.plugins.contracts.context_policy import TierOutcome
    from app.plugins.registries.context_policy_registry import ContextPolicyRegistry
    from app.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    class CustomRewriteTier:
        id = "community_rewriter"
        label = "社区内容整理"
        description = "删除自定义标记并添加处理说明"
        order = 40
        stages = {"send"}
        preview_safe = True

        def should_apply(self, view):
            return any("[private]" in message.get("content", "") for message in view.messages)

        def apply(self, view):
            output = [
                {**message, "content": message["content"].replace("[private]", "").strip()}
                for message in view.messages
            ]
            return TierOutcome(output, note="移除了社区标记")

    registry = ContextPolicyRegistry()
    registry.register(CustomRewriteTier(), source="plugin:community-context")
    page = ContextPipelinePage.__new__(ContextPipelinePage)
    page.__dict__.update(
        stage="send",
        selected_tier="community_rewriter",
        registry=registry,
        draft=registry.layout,
        _llm_config=lambda: {"context_limit": 8192},
        _sample_context=lambda: (
            "样例系统消息",
            [{"role": "user", "content": "用户原文 [private]"}],
        ),
    )

    preview = page._project_sample(registry.describe("send"))

    before = preview["selected_changes"][0]["before"]
    after = preview["selected_changes"][0]["after"]
    assert before["prefix"] + before["text"] + before["suffix"] == "用户原文 [private]"
    assert after["prefix"] + after["text"] + after["suffix"] == "用户原文"
    assert preview["metrics"][0]["note"] == "移除了社区标记"


def test_context_reorder_defers_preview_refresh_until_animation_finishes():
    from app.plugins.registries.context_policy_registry import ContextPolicyRegistry
    from app.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    class Tier:
        stages = {"send"}
        preview_safe = True

        def __init__(self, name, order):
            self.id = self.label = name
            self.order = order

        def should_apply(self, view):
            return False

        def apply(self, view):
            raise AssertionError("此测试不应运行样例")

    registry = ContextPolicyRegistry()
    registry.register(Tier("first", 1))
    registry.register(Tier("second", 2))
    page = ContextPipelinePage.__new__(ContextPipelinePage)
    timer = MagicMock()
    updates = []
    page.__dict__.update(
        registry=registry,
        draft=registry.layout,
        stage="send",
        selected_tier="first",
        _message="",
        _reorder_refresh_timer=timer,
        _update_js=lambda: updates.append(True),
    )

    page._action("reorder:second|first")

    assert [tier.id for tier in registry.describe("send", page.draft).chain] == ["second", "first"]
    assert timer.start.call_args.args == (220,)
    assert page.selected_tier == "first"
    assert updates == []


def test_schema_groups_plugins_and_component_meta(fake_pm, monkeypatch):
    plugins = [
        _Plugin("sys-tools", True, "系统工具插件", {"tools": True}),
        _Plugin("user-tools", False, "用户工具插件", {"tools": True}),
    ]
    card, pm = _stub_card(plugins)
    fake_pm(pm)
    monkeypatch.setattr(
        mod,
        "estimate_component_tokens",
        lambda p, c: (1234, 5, 4) if p == "sys-tools" else (0, 0, 0),
    )
    monkeypatch.setattr(mod, "supports_items", lambda c: True)

    schema = card._components_schema("tools", ("tools",), "工具启用", "按插件控制其工具的启停")
    row = schema["sections"][0]["rows"][0]
    assert row["type"] == "plugins"
    assert row["search_placeholder"] == "搜索插件名 / 工具名"
    groups = {item["label"]: item for item in row["items"]}
    assert groups["sys-tools"]["badge"] == "系统"
    assert groups["user-tools"]["badge"] == "用户"

    sys_comp = groups["sys-tools"]["components"][0]
    assert sys_comp["key"] == "comp:sys-tools:tools"
    assert sys_comp["meta"] == "已注册 5 项 · 默认主对话 4 项 · ≈1,234 tokens"
    assert sys_comp["tokens"] == 1234
    assert sys_comp["items_supported"] is True
    # 零工具插件（启用中）只标注、不给开关
    user_comp = groups["user-tools"]["components"][0]
    assert user_comp["note"]
    assert user_comp["meta"] == ""


def test_zero_tool_component_keeps_switch_when_disabled(fake_pm, monkeypatch):
    plugins = [_Plugin("zero-tools", True, "", {"tools": True})]
    card, pm = _stub_card(plugins, enabled={"zero-tools:tools": False})
    fake_pm(pm)
    monkeypatch.setattr(mod, "estimate_component_tokens", lambda p, c: (0, 0, 0))
    monkeypatch.setattr(mod, "supports_items", lambda c: True)

    schema = card._components_schema("tools", ("tools",), "工具启用", "")
    comp = schema["sections"][0]["rows"][0]["items"][0]["components"][0]
    assert comp["note"] == ""


def test_component_search_index_only_managed_components(fake_pm, monkeypatch):
    plugins = [_Plugin("p1", True, "", {"tools": True, "hooks": True})]
    card, pm = _stub_card(plugins)
    fake_pm(pm)

    from app.plugins.component_items import ComponentItem

    index = {
        "p1": {
            "tools": [ComponentItem(id="tool_a", label="工具 A", description="d")],
            "hooks": [ComponentItem(id="hook_a", label="钩子 A")],
            "agents": [ComponentItem(id="agent_a", label="智能体 A")],
        }
    }
    monkeypatch.setattr("app.plugins.component_items.build_item_index", lambda: index)

    payload = card._component_search_index(("tools",))
    assert payload == {"p1": {"tools": [{"id": "tool_a", "label": "工具 A", "desc": "d"}]}}


def test_write_failure_rolls_switch_back(fake_pm):
    plugins = [_Plugin("p1", True, "", {"tools": True})]
    card, pm = _stub_card(plugins, enabled={"p1:tools": False})
    pm.set_component_enabled.side_effect = RuntimeError("write failed")
    fake_pm(pm)
    section = MagicMock()
    card.__dict__["toolsWebSection"] = section

    card._write_component_value("tools", ("tools",), "comp:p1:tools", "true")
    section.push_value.assert_called_once_with("comp:p1:tools", False)


def test_refresh_page_skips_reload_when_signature_unchanged(fake_pm, monkeypatch):
    plugins = [_Plugin("p1", True, "", {"tools": True})]
    card, pm = _stub_card(plugins)
    fake_pm(pm)
    section = MagicMock()
    card.__dict__["toolsWebSection"] = section
    card.__dict__["_components_sig"] = {"tools": ("same",)}
    monkeypatch.setattr(card, "_components_schema", lambda *a: {"sections": []})

    monkeypatch.setattr(card, "_components_signature", lambda tab: ("same",))
    card._refresh_components_page("tools")
    section.set_schema.assert_not_called()

    monkeypatch.setattr(card, "_components_signature", lambda tab: ("changed",))
    card._refresh_components_page("tools")
    section.set_schema.assert_called_once()

    section.set_schema.reset_mock()
    monkeypatch.setattr(card, "_components_signature", lambda tab: ("changed",))
    card._refresh_components_page("tools", force=True)
    section.set_schema.assert_called_once()


def test_item_toggle_enables_component_first(fake_pm):
    plugins = [_Plugin("p1", True, "", {"tools": True})]
    card, pm = _stub_card(
        plugins,
        enabled={"p1:tools": False},
        items_enabled={"p1:tools:tool_a": False},
    )
    fake_pm(pm)
    section = MagicMock()
    card.__dict__["toolsWebSection"] = section
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(card, "_defer_plugin_hot_reload", lambda key, value: None)
        card._write_component_value("tools", ("tools",), "item:p1:tools:tool_a", "true")
    finally:
        monkeypatch.undo()
    pm.set_component_enabled.assert_any_call("p1", "tools", True)
    pm.set_item_enabled.assert_called_once_with("p1", "tools", "tool_a", True)
    section.push_value.assert_called_once_with("comp:p1:tools", True)


class _SkillCfg:
    class _Item:
        value = ["brainstorming"]

    llm_enabled_skills = _Item()


class TestSkillsPage:
    """技能页：分组 schema、开关回写、详情与配套文件。"""

    def _card(self, skills):
        card = LLMSettingsCard.__new__(LLMSettingsCard)
        card.cfg = _SkillCfg()
        card.__dict__["_skills_cache"] = skills
        card.__dict__["_skills_sig"] = None
        return card

    def test_schema_groups_and_checked(self, monkeypatch):
        card = self._card([{"name": "brainstorming", "description": "d"}])
        monkeypatch.setattr(
            mod,
            "build_skill_groups",
            lambda skills: [
                ("system-skills", True, [{"name": "brainstorming", "description": "d"}])
            ],
        )
        monkeypatch.setattr(mod, "estimate_enabled_skills_tokens", lambda enabled: 123)
        schema = card._skills_schema()
        rows = schema["sections"][0]["rows"]
        assert rows[0]["type"] == "badge"
        assert rows[0]["text"] == "1/1 · ~123 tokens"
        groups = rows[1]
        assert groups["type"] == "groups"
        assert groups["groups"][0]["badge"] == "系统"
        assert groups["groups"][0]["items"][0]["checked"] is True

    def test_write_skill_value_updates_list_and_summary(self, monkeypatch):
        card = self._card([{"name": "a", "description": ""}, {"name": "b", "description": ""}])
        card.cfg = MagicMock()
        card.cfg.llm_enabled_skills.value = ["a"]
        card.cfg.set.side_effect = lambda item, value, save=False: setattr(item, "value", value)
        section = MagicMock()
        card.__dict__["skillsWebSection"] = section
        monkeypatch.setattr(card, "_skills_save_timer", lambda: MagicMock())
        monkeypatch.setattr(
            card,
            "_refresh_skills_summary",
            lambda: section.set_badge("skills_summary", "x", "ok"),
        )
        card._write_skill_value("skill:b", "true")
        card.cfg.set.assert_called_once()
        assert card.cfg.set.call_args[0][1] == ["a", "b"]
        card._write_skill_value("skill:a", "false")
        assert card.cfg.set.call_args[0][1] == ["b"]

    def test_detail_renders_markdown_and_lists_files(self, tmp_path):
        (tmp_path / "SKILL.md").write_text(
            "---\nname: demo\n---\n# 标题\n\n正文", encoding="utf-8"
        )
        (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
        (tmp_path / "notes.md").write_text("# 子文件", encoding="utf-8")
        card = self._card([{"name": "demo", "description": "D", "path": str(tmp_path)}])
        detail = card._skill_detail("demo")
        assert detail["name"] == "demo"
        assert detail["skill_md"] == "SKILL.md"
        assert "<h1>" in detail["html"] and "标题" in detail["html"]
        assert "name: demo" not in detail["html"]
        assert any(f["path"] == "notes.txt" for f in detail["files"])
        assert card._skill_file("demo", "notes.txt")["text"] == "hello"
        md_preview = card._skill_file("demo", "notes.md")
        assert md_preview["text"].startswith("# 子文件")
        assert "<h1>" in md_preview["html"]

    def test_detail_rejects_path_traversal(self, tmp_path):
        (tmp_path / "SKILL.md").write_text("# x", encoding="utf-8")
        card = self._card([{"name": "demo", "description": "", "path": str(tmp_path)}])
        assert "error" in card._skill_file("demo", "../outside.txt")

    def test_sync_skill_states_pushes_values(self, monkeypatch):
        card = self._card([{"name": "a", "description": ""}, {"name": "b", "description": ""}])
        card.cfg = MagicMock()
        card.cfg.llm_enabled_skills.value = ["a"]
        section = MagicMock()
        card.__dict__["skillsWebSection"] = section
        monkeypatch.setattr(card, "_refresh_skills_summary", lambda: None)
        card._sync_skill_states()
        section.push_values.assert_called_once_with({"skill:a": True, "skill:b": False})


class TestWidthChangeHeight:
    """宽度变化后不得用旧宽度量出的高度撑控件（下方留白 + 桥回执被拖慢）。

    回归背景（2026-12-14）：窄模式滚动到底再恢复宽窗口，控件仍按窄模式
    测得的 12772px 撑开，实际内容只有 7524px，底部成片空白；等 JS 报来
    新高度要 2.2s（旧高度逼 Servo 合成与内容不符的大表面，实测回执
    53ms -> 1170ms）。
    """

    def _page(self):
        from app.widgets.cards.settings.web_settings_page import SettingsWebPage

        page = SettingsWebPage.__new__(SettingsWebPage)
        page.__dict__.update(_resume_until=0.0, _placeholder_height=0, _deferred_height=None, _height_timer=MagicMock())
        page.__dict__["_content_height"] = 12772
        page.__dict__["_content_width"] = 470
        page.__dict__["_committed_height"] = 12772
        page.__dict__["_applying_height"] = False
        page.__dict__["_width_sync_pending"] = False
        requested = []
        page.__dict__["_request_height"] = lambda: requested.append(True)
        page.__dict__["width"] = lambda: 1100
        page.__dict__["_height_cap"] = lambda: 16000
        page.__dict__["_outer_area"] = lambda: None
        page.__dict__["_wheel_forwarder"] = None
        page.__dict__["_scroll_restore"] = None
        page.__dict__["_inner_scroll"] = False
        page.__dict__["_sync_render_visibility"] = lambda *a: None
        page.__dict__["mapTo"] = lambda *a: None
        page.__dict__["height"] = lambda: 0
        page.__dict__["setFixedHeight"] = lambda h: requested.append(("height", h))
        return page, requested

    def test_width_change_requests_height_instead_of_committing_stale(self):
        page, requested = self._page()
        page._apply_height()
        assert requested == [True], "宽度变了必须索取新高度，不能提交旧宽度的高度"

    def test_same_width_commits_normally(self):
        page, requested = self._page()
        page.__dict__["width"] = lambda: 470
        page._apply_height()
        assert ("height", 12772) in requested

    def test_commit_height_records_measured_width(self):
        page, _ = self._page()
        page.__dict__["_deferred_height"] = None
        page.__dict__["_placeholder_height"] = 0
        page.__dict__["_resume_until"] = 0.0
        page.__dict__["_apply_height"] = lambda: None
        page.commit_height(7524)
        assert page._content_height == 7524
        assert page._content_width == 1100, "高度必须绑定测量时的宽度"

    def test_resume_applies_shorter_content_after_placeholder(self):
        import time

        page, requested = self._page()
        page.__dict__.update(_content_height=0, _placeholder_height=12772, _resume_until=time.monotonic() + 1)
        page.commit_height(12)
        page.commit_height(7524)
        assert requested == []
        assert page._height_timer.start.call_count == 2
        page._flush_deferred_height()
        assert ("height", 7524) in requested
        assert page._placeholder_height == 0

    def test_deferred_height_discarded_after_width_change(self):
        page, requested = self._page()
        page.commit_height(20)
        page.__dict__["width"] = lambda: 700
        page._flush_deferred_height()
        assert requested == [True]

    def test_same_height_cancels_transient_empty_frame(self):
        page, requested = self._page()
        page.__dict__["width"] = lambda: 470
        page.commit_height(12)
        page.commit_height(12772)
        page._flush_deferred_height()
        assert requested == []

    def test_second_measurement_after_initial_width_ack(self):
        page, requested = self._page()
        page.__dict__.update(_view=object(), _content_width=1100, _run_js=requested.append)
        page._finish_width_sync()
        assert "__reportHeightNow" in requested[0]


class TestProviderListIncrementalRefresh:
    """删除供应商后只增量重渲染列表，不得整页 setHtml 重建（整页闪一下）。"""

    @staticmethod
    def _schema(count=2):
        return {
            "sections": [
                {
                    "rows": [
                        {
                            "type": "providers",
                            "key": "provider_list",
                            "total_text": f"共 {count} 个",
                            "groups": [{"key": "api", "items": [{"key": "provider:a", "id": "a"}]}],
                        }
                    ]
                }
            ]
        }

    def _page(self, ready=True):
        from app.widgets.cards.settings.web_settings_page import SettingsWebPage

        page = SettingsWebPage.__new__(SettingsWebPage)
        page.__dict__.update(
            _schema=self._schema(2),
            _view=object() if ready else None,
            _loading=False,
            _suspended=False,
        )
        pushed = []
        page.__dict__["call_js"] = lambda fn, *args: pushed.append((fn, args))
        page.__dict__["set_schema"] = MagicMock()
        return page, pushed

    def _bridge(self, page):
        from types import SimpleNamespace

        from app.widgets.cards.settings.llm_settings_card import _ProviderListBridge

        card = SimpleNamespace(providerWebSection=page)
        card._provider_schema = lambda: self._schema(1)
        bridge = _ProviderListBridge.__new__(_ProviderListBridge)
        bridge.__dict__.update(_is_deleting=False, _card=card)
        return bridge

    def test_ready_page_pushes_list_without_reload(self):
        page, pushed = self._page(ready=True)
        self._bridge(page)._refresh_items()
        assert page._schema["sections"][0]["rows"][0]["total_text"] == "共 1 个"
        assert pushed and pushed[0][0] == "__setProviderList"
        assert pushed[0][1][0] == "provider_list"
        assert pushed[0][1][1]["total_text"] == "共 1 个"
        page.set_schema.assert_not_called()

    def test_unready_page_falls_back_to_set_schema(self):
        page, pushed = self._page(ready=False)
        self._bridge(page)._refresh_items()
        assert pushed == []
        page.set_schema.assert_called_once()

    def test_push_row_ignores_unknown_key(self):
        page, pushed = self._page(ready=True)
        assert page.push_row({"key": "no_such_row"}, "__setProviderList") is False
        assert pushed == []

    def test_providers_script_registers_incremental_updater(self):
        from app.widgets.cards.settings.web_pages import providers

        assert "window.__setProviderList" in providers.SCRIPT
        assert "PROVIDER_RENDERERS[row.key]" in providers.SCRIPT


class TestHookMcpListIncrementalRefresh:
    """Hooks/MCP 增删改后同样只增量重渲染列表，不整页 setHtml 重建。"""

    @staticmethod
    def _page(row):
        from app.widgets.cards.settings.web_settings_page import SettingsWebPage

        page = SettingsWebPage.__new__(SettingsWebPage)
        page.__dict__.update(
            _schema={"sections": [{"rows": [dict(row)]}]},
            _view=object(),
            _loading=False,
            _suspended=False,
        )
        pushed = []
        page.__dict__["call_js"] = lambda fn, *args: pushed.append((fn, args))
        page.__dict__["set_schema"] = MagicMock()
        return page, pushed

    def test_mcp_refresh_pushes_list(self):
        from types import SimpleNamespace

        from app.widgets.cards.settings.llm_settings_card import _McpListBridge

        new_row = {"type": "mcp", "key": "mcp_list", "groups": [], "summary": "1/1"}
        page, pushed = self._page({"type": "mcp", "key": "mcp_list", "groups": [], "summary": "2/2"})
        card = SimpleNamespace(mcpWebSection=page)
        card._mcp_schema = lambda: {"sections": [{"rows": [new_row]}]}
        bridge = _McpListBridge.__new__(_McpListBridge)
        bridge.__dict__.update(_card=card)
        bridge.__dict__["_refresh_status_dots"] = MagicMock()
        bridge.__dict__["_update_mcp_token_count"] = MagicMock()

        bridge._refresh()

        assert pushed and pushed[0][0] == "__setMcpList"
        assert pushed[0][1] == ("mcp_list", new_row)
        page.set_schema.assert_not_called()
        bridge._refresh_status_dots.assert_called_once()
        bridge._update_mcp_token_count.assert_called_once()

    def test_hook_refresh_pushes_list(self):
        from types import SimpleNamespace

        from app.widgets.cards.settings.llm_settings_card import _HookListBridge

        new_row = {"type": "hooks", "key": "hooks_list", "groups": [], "total_text": "共 0 个 · 停用 0 个"}
        page, pushed = self._page(
            {"type": "hooks", "key": "hooks_list", "groups": [], "total_text": "共 1 个 · 停用 0 个"}
        )
        card = SimpleNamespace(hooksWebSection=page)
        card._hooks_schema = lambda: {"sections": [{"rows": [new_row]}]}
        bridge = _HookListBridge.__new__(_HookListBridge)
        bridge.__dict__.update(_card=card)

        bridge._refresh()

        assert pushed and pushed[0][0] == "__setHookList"
        assert pushed[0][1] == ("hooks_list", new_row)
        page.set_schema.assert_not_called()

    def test_scripts_register_incremental_updaters(self):
        from app.widgets.cards.settings.web_pages import hooks, mcp

        assert "window.__setHookList" in hooks.SCRIPT
        assert "HOOK_RENDERERS[row.key]" in hooks.SCRIPT
        assert "window.__setMcpList" in mcp.SCRIPT
        assert "MCP_RENDERERS[row.key]" in mcp.SCRIPT
