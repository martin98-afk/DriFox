# -*- coding: utf-8 -*-
"""工具/智能体/上下文/技能页（Servo 版）的 schema 与回写逻辑回归。

这些页 2026-12-10 首次改网页时把 PluginManager 取错（
PluginHostService.plugin_manager() 不存在），列表恒为空；本套用例锁住：
1. 插件清单能读到、按系统/用户分组；
2. 组件行 meta 与 Qt 版同口径，零工具插件只标注不给开关；
3. 细项搜索索引只包含本页负责的组件；
4. 写开关失败时把界面状态拉回去；
5. 组件开关仅能使用声明的设置接口；
6. 技能页分组、开关回写、详情与配套文件读取。
"""

import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from plugins.qt_frontend.widgets.cards.settings import llm_settings_card as mod  # noqa: E402
from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard  # noqa: E402
from plugins.qt_frontend.widgets.cards.settings.web_settings_page import _committed_height_for  # noqa: E402


def test_late_height_after_page_disposal(qapp):
    from PyQt5 import sip
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsPageBridge

    page = QWidget()
    page.commit_height = page.setFixedHeight
    bridge = SettingsPageBridge(page)
    bridge.reportHeight(170)
    assert page.height() == 170
    sip.delete(page)
    bridge.reportHeight(200)


def test_height_calculation_can_outlive_page(qapp):
    from PyQt5 import sip
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage

    page = QWidget()
    page._content_height = 170
    page._content_width = page.width()
    page._applying_height = False
    page._committed_height = 0
    page._wheel_forwarder = None

    def limit():
        sip.delete(page)
        return 500

    page._height_cap = limit
    SettingsWebPage._apply_height(page)


def test_settings_loading_placeholder_explains_wait(qapp, monkeypatch):
    from PyQt5.QtGui import QPaintEvent

    from plugins.qt_frontend.widgets.cards.settings import web_settings_page

    page = web_settings_page.SettingsWebPage({}, values_provider=dict, writers={}, defer_load=True)
    page.resize(500, 320)
    page._suspended = False
    page._waiting_for_content = True
    painter = MagicMock()
    monkeypatch.setattr(web_settings_page, "QPainter", MagicMock(return_value=painter))
    page.paintEvent(QPaintEvent(page.rect()))
    assert painter.drawText.call_args.args[-1] == "正在加载设置…"
    assert painter.drawRoundedRect.call_count == 9
    painter.reset_mock()
    page._waiting_for_content = False
    page.paintEvent(QPaintEvent(page.rect()))
    painter.drawText.assert_not_called()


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

    def _card(self, monkeypatch):
        card = LLMSettingsCard.__new__(LLMSettingsCard)
        cfg = MagicMock()
        cfg.ui_theme_style.value = "midnight"
        cfg.ui_theme_mode.value = "dark"
        cfg.ui_music_volume.value = 42
        cfg.set.side_effect = lambda item, value, save: setattr(item, "value", value)
        tracks = {"forest": [("rain", "雨"), ("wind", "风")], "sun": [("birds", "鸟鸣")]}
        card.__dict__.update(
            cfg=cfg,
            _page_ready={"appearance"},
            _theme_swatch_options=MagicMock(return_value=[{"value": "midnight"}, {"value": "forest"}]),
            _font_options=lambda: [],
            _music_tracks=lambda: tracks.get(cfg.ui_theme_style.value, ()),
            _current_music_track=lambda: "wind",
            _write_track_enabled=MagicMock(),
        )
        monkeypatch.setattr("plugins.qt_frontend.startup_animation.animation_options", lambda: [])
        monkeypatch.setattr("plugins.qt_frontend.utils.theme_music_store.load_disabled", lambda _: ["rain"])
        return card

    def test_theme_switch_preserves_swatches_and_updates_tracks(self, monkeypatch):
        from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage

        card = self._card(monkeypatch)
        page = SettingsWebPage.__new__(SettingsWebPage)
        page.__dict__.update(
            _schema=card._appearance_schema(),
            _view=MagicMock(),
            _values_provider=card._appearance_values,
            _inner_scroll_top=420,
            _loading=False,
            _suspended=False,
            load=MagicMock(),
        )
        card.appearanceWebSection = page
        swatches = page.snapshot()["sections"][1]
        card._write_theme_style("midnight")
        card.cfg.set.assert_not_called()
        page._view.runJavaScript.assert_not_called()

        card._write_theme_style("forest")
        card.cfg.set.assert_called_once_with(card.cfg.ui_theme_style, "forest", save=True)
        page.load.assert_not_called()
        card._theme_swatch_options.assert_called_once()
        state = page.snapshot()
        assert state["sections"][1] is swatches
        assert state["sections"][2]["rows"][1]["items"][1]["playing"]
        assert state["values"]["track:0"] is False
        assert state["values"]["track:1"] is True
        page.apply_value("track:1", "false")
        card._write_track_enabled.assert_called_once_with("wind", "false")
        assert "swatch" not in page._view.runJavaScript.call_args.args[0]

        # 隐藏期视图已释放，切换深浅仍需更新下次加载的快照和回写目标。
        page._suspended = True
        page._view = None
        card.cfg.ui_theme_style.value = "sun"
        card.cfg.ui_theme_mode.value = "light"
        card._theme_swatch_options.return_value = [{"value": "sun"}]
        monkeypatch.setattr(mod, "apply_light", lambda _: None)
        card._on_config_changed = MagicMock()
        card._on_light_mode_changed(True)
        sections = page.snapshot()["sections"]
        assert sections[1]["rows"][0]["options"] == [{"value": "sun"}]
        assert sections[2]["rows"][1]["items"][0]["label"] == "鸟鸣"
        assert "track:1" not in page._writers
        page.apply_value("track:0", "true")
        card._write_track_enabled.assert_called_with("birds", "true")

        card._write_theme_style("midnight")
        assert page.snapshot()["sections"][2]["title"] == "排版"
        assert "track:0" not in page._writers
        page.load.assert_not_called()

    def test_set_schema_keeps_inner_scroll(self):
        from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage

        page = SettingsWebPage.__new__(SettingsWebPage)
        page.__dict__["_schema"] = {}
        page.__dict__["_inner_scroll_top"] = 420
        page.__dict__["_saved_inner_scroll"] = 0
        loaded = []
        page.__dict__["load"] = lambda: loaded.append(True)

        page.set_schema({"sections": []})
        assert page._saved_inner_scroll == 420
        assert loaded


class TestThemeSwatchImages:
    """主题预览图异步加载：切页只查缓存，未命中后台解码后推给页面。"""

    def _png(self, tmp_path, name):
        from PyQt5.QtGui import QColor, QImage

        path = tmp_path / name
        image = QImage(8, 8, QImage.Format_RGB32)
        image.fill(QColor("#336699"))
        assert image.save(str(path), "PNG")
        return str(path)

    def test_swatch_options_only_read_cache_and_load_async(self, tmp_path, monkeypatch, qtbot, qapp):
        entries = [
            {"id": "t1", "name": "T1", "image": self._png(tmp_path, "t1.png"), "accent": "#112233"},
            {"id": "t2", "name": "T2", "image": self._png(tmp_path, "t2.png"), "accent": "#445566"},
        ]
        monkeypatch.setattr(
            "plugins.qt_frontend.widgets.cards.settings.theme_style_card.collect_theme_entries",
            lambda _is_light: list(entries),
        )
        monkeypatch.setattr(
            "plugins.qt_frontend.widgets.cards.settings.theme_style_card._resolve_theme_image_source",
            lambda entry: entry.get("image"),
        )
        from threading import current_thread, main_thread

        from PyQt5.QtWidgets import QWidget

        monkeypatch.setattr(mod, "_THEME_PREVIEW_CACHE", {})
        decoded = []
        decode = mod._decode_theme_preview

        def track(source):
            decoded.append((source, current_thread() is main_thread()))
            return decode(source)

        monkeypatch.setattr(mod, "_decode_theme_preview", track)
        pushed = []

        class _FakePage(QWidget):
            def set_swatch_image(self, key, value, image):
                pushed.append((key, value, bool(image)))

        card = LLMSettingsCard.__new__(LLMSettingsCard)
        cfg = MagicMock()
        cfg.ui_light_mode.value = False
        card.cfg = cfg
        page = _FakePage()
        qtbot.addWidget(page)
        queue = mod._ThemePreviews(page)

        options = card._theme_swatch_options()
        assert [o["value"] for o in options] == ["t1", "t2"]
        assert all(o["image"] == "" for o in options)  # 首屏不现解码
        queue.replace(card._pending_previews)
        assert not queue._busy  # 隐藏的预热页不抢解码
        page.show()
        qtbot.waitUntil(lambda: len(pushed) == 2)
        assert decoded == [(e["image"], False) for e in entries]
        assert [v for _k, v, _ok in pushed] == ["t1", "t2"]
        assert all(key == "theme_style" and ok for key, _v, ok in pushed)
        assert len(mod._THEME_PREVIEW_CACHE) == 2

        # 二次构建直接命中缓存，不再入队
        again = card._theme_swatch_options()
        assert all(o["image"].startswith("data:image/") for o in again)
        assert not card._pending_previews

        # 仅读取新图源的订阅者。换页后同一张图的多个主题都应补图。
        pushed.clear()
        key = (entries[0]["image"], 0)
        queue.replace({key: ["old"]})
        queue.replace({key: ["light", "shared"]})
        qtbot.waitUntil(lambda: not queue._busy)
        assert pushed == [("theme_style", "light", True), ("theme_style", "shared", True)]
        assert len(decoded) == 3

    def test_set_swatch_image_updates_schema_and_pushes(self):
        from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage

        page = SettingsWebPage.__new__(SettingsWebPage)
        page.__dict__["_schema"] = {
            "sections": [
                {
                    "rows": [
                        {
                            "key": "theme_style",
                            "options": [{"value": "t1", "image": ""}, {"value": "t2", "image": ""}],
                        }
                    ]
                }
            ]
        }
        js = []
        page.__dict__["_run_js"] = lambda script: js.append(script)

        page.set_swatch_image("theme_style", "t2", "data:image/png;base64,AAA")
        opts = page._schema["sections"][0]["rows"][0]["options"]
        assert opts[1]["image"] == "data:image/png;base64,AAA"
        assert opts[0]["image"] == ""
        assert js and "__setSwatchImage" in js[0] and '"t2"' in js[0]


class _Plugin:
    def __init__(self, name, is_system, description, components):
        self.name = name
        self.is_system = is_system
        self.description = description
        self.components = components


def _stub_card(plugins, enabled=None, items_enabled=None):
    card = LLMSettingsCard.__new__(LLMSettingsCard)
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
            "plugins.extension_host.managers.plugin_manager.PluginManager.get_instance",
            staticmethod(lambda: pm),
        )
        return pm

    return _install


def test_component_switches_use_scoped_operations():
    service = LLMSettingsCard._component_switches()
    assert callable(service.apply_item_toggle)
    assert not hasattr(service, "set_item_enabled")
    assert not hasattr(service, "get_enabled_plugins")
    assert not hasattr(service, "build_item_index")
    assert not hasattr(service, "get_instance")
    assert not hasattr(service, "reload_plugin_targeted")


def test_context_page_connects_after_its_initializer_is_defined():
    from plugins.qt_frontend.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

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

    from plugins.qt_frontend.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    manifest_path = Path(__file__).resolve().parents[2] / "plugins/system-context/.drifox-plugin/plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    visible_text = " ".join([
        manifest["display_name"]["zh"],
        manifest["config_schema"]["title"],
        manifest["description"],
        *(field["label"] + " " + field["description"] for field in manifest["config_schema"]["fields"]),
    ])
    assert "codex" not in visible_text.casefold()
    assert all(field.get("pipeline", {}).get("group") != "codex-window" for field in manifest["config_schema"]["fields"])
    assert "Codex" not in import_module("plugins.system-context.context_tiers.codex_compact").CodexCompactTier.label
    assert "Codex" not in import_module("plugins.system-context.context_tiers.codex_normalize").CodexNormalizeTier.label
    assert "Codex" not in import_module("plugins.system-context.context_tiers.codex_tool_output").CodexToolOutputTier.label
    assert "Codex" not in import_module("plugins.system-context.budget_resolvers.codex").CodexBudgetResolver.label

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
    assert ContextPipelinePage._plugin_label(manifest["name"], manifest) == "上下文管理"


def test_context_message_map_colors_message_kinds():
    from plugins.context_pipeline.services.context_preview import _message_cards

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
    from plugins.context_pipeline.services.context_preview import _message_changes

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
    from plugins.context_pipeline.services.context_preview import _message_cards, _message_changes

    before = _message_cards("", [{"role": "assistant", "content": "x" * 5000 + "A"}])
    after = _message_cards("", [{"role": "assistant", "content": "x" * 5000 + "B"}])

    changes, counts = _message_changes(before, after)

    assert changes[0]["before"]["text"] == "A"
    assert changes[0]["after"]["text"] == "B"
    assert len(changes[0]["before"]["prefix"]) <= 71
    assert counts["modified"] == 1
    assert changes[0]["status"] == "modified"


def test_context_summary_is_not_user_input():
    from plugins.context_pipeline.services.context_preview import _message_cards, _message_changes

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
    from plugins.context_pipeline.services.context_preview import _message_cards, _message_changes

    item = {"role": "tool", "name": "search", "content": "ok"}
    before = _message_cards("", [{**item, "tool_call_id": "one"}])
    after = _message_cards("", [{**item, "tool_call_id": "two"}])
    changes, counts = _message_changes(before, after)
    assert [c["status"] for c in changes] == ["removed", "added"]
    assert counts["modified"] == 0


def test_context_stage_and_step_use_actual_pipeline_outputs(tmp_path):
    from plugins.context_pipeline.contracts.context_policy import TierOutcome
    from plugins.context_pipeline.registries.context_policy_registry import ContextPolicyRegistry
    from plugins.qt_frontend.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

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
    from plugins.context_pipeline.contracts.context_policy import TierOutcome
    from plugins.context_pipeline.registries.context_policy_registry import ContextPolicyRegistry
    from plugins.qt_frontend.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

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


def test_context_reorder_defers_preview_refresh_until_animation_finishes(monkeypatch):
    from plugins.context_pipeline.registries.context_policy_registry import ContextPolicyRegistry
    from plugins.qt_frontend.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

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
    monkeypatch.setattr(ContextPolicyRegistry, "get_instance", staticmethod(lambda: registry))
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


def test_write_failure_rolls_switch_back(fake_pm):
    plugins = [_Plugin("p1", True, "", {"tools": True})]
    card, pm = _stub_card(plugins, enabled={"p1:tools": False})
    pm.set_component_enabled.side_effect = RuntimeError("write failed")
    fake_pm(pm)
    section = MagicMock()
    card.__dict__["toolsWebSection"] = section

    card._write_component_value("tools", ("tools",), "comp:p1:tools", "true")
    section.push_value.assert_called_once_with("comp:p1:tools", False)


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
        from plugins.extension_host import dependencies as host_dependencies
        queued = []
        monkeypatch.setattr(host_dependencies, "dispatch", MagicMock(post=queued.append))
        card._write_component_value("tools", ("tools",), "item:p1:tools:tool_a", "true")
    finally:
        monkeypatch.undo()
    assert len(queued) == 1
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

    def test_skill_files_prunes_hidden_and_pycache(self, tmp_path):
        """隐藏目录/文件与 __pycache__ 不进入清单（os.walk 剪枝）"""
        (tmp_path / "SKILL.md").write_text("# x", encoding="utf-8")
        (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
        (tmp_path / ".secret").write_text("x", encoding="utf-8")
        for hidden in (".git", "__pycache__"):
            sub = tmp_path / hidden
            sub.mkdir()
            (sub / "junk.txt").write_text("junk", encoding="utf-8")
        sub = tmp_path / "refs"
        sub.mkdir()
        (sub / "doc.md").write_text("doc", encoding="utf-8")
        card = self._card([{"name": "demo", "description": "", "path": str(tmp_path)}])
        files = card._skill_detail("demo")["files"]
        paths = {f["path"] for f in files}
        assert paths == {"SKILL.md", "notes.txt", "refs/doc.md"}

    def test_skill_files_cache_hit_and_root_mtime_invalidation(self, tmp_path):
        """重复打开同一技能命中缓存（同一对象）；根目录变更后重扫"""
        (tmp_path / "SKILL.md").write_text("# x", encoding="utf-8")
        (tmp_path / "a.txt").write_text("a", encoding="utf-8")
        card = self._card([{"name": "demo", "description": "", "path": str(tmp_path)}])
        first = card._skill_files(tmp_path)
        second = card._skill_files(tmp_path)
        assert second is first, "同目录重复扫描应命中 5s 缓存"
        (tmp_path / "b.txt").write_text("b", encoding="utf-8")
        third = card._skill_files(tmp_path)
        assert third is not first
        assert {f["path"] for f in third} == {"SKILL.md", "a.txt", "b.txt"}

    def test_skill_detail_1000_files_under_50ms(self, tmp_path):
        """1000 文件技能目录：冷扫描（同步段即主线程最大阻塞）保持 <50ms"""
        import time

        (tmp_path / "SKILL.md").write_text("# demo\n\n正文", encoding="utf-8")
        for d in range(100):
            sub = tmp_path / f"dir{d:03d}"
            sub.mkdir()
            for f in range(10):
                (sub / f"file{f}.txt").write_text("x" * 50, encoding="utf-8")
        for hidden in (".git", "__pycache__"):
            sub = tmp_path / hidden
            sub.mkdir()
            for f in range(200):
                (sub / f"junk{f}.pyc").write_text("x" * 50, encoding="utf-8")
        card = self._card([{"name": "demo", "description": "D", "path": str(tmp_path)}])
        card._skill_detail("demo")  # 预热 markdown 渲染与导入，只测文件扫描主线程成本
        card.__dict__["_skill_files_cache"] = {}
        t0 = time.perf_counter()
        detail = card._skill_detail("demo")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert len(detail["files"]) == 1000
        assert elapsed_ms < 50.0, f"技能详情主线程阻塞超标: {elapsed_ms:.1f}ms"


class TestWidthChangeHeight:
    """宽度变化后不得用旧宽度量出的高度撑控件（下方留白 + 桥回执被拖慢）。

    回归背景（2026-12-14）：窄模式滚动到底再恢复宽窗口，控件仍按窄模式
    测得的 12772px 撑开，实际内容只有 7524px，底部成片空白；等 JS 报来
    新高度要 2.2s（旧高度逼 Servo 合成与内容不符的大表面，实测回执
    53ms -> 1170ms）。
    """

    @pytest.fixture(autouse=True)
    def _require_app(self, qapp):
        pass

    def _page(self):
        from PyQt5.QtWidgets import QWidget

        from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage

        page = SettingsWebPage.__new__(SettingsWebPage)
        QWidget.__init__(page)
        page.__dict__.update(_resume_until=0.0, _placeholder_height=0, _deferred_height=None, _height_timer=MagicMock())
        page.__dict__.update(_waiting_for_content=True, _placeholder_timer=MagicMock())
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
        page._placeholder_timer.start.assert_called_once_with(500)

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
        from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage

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

        from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import _ProviderListBridge

        card = SimpleNamespace(providerWebSection=page)
        card._provider_schema = MagicMock(return_value=self._schema(1))
        bridge = _ProviderListBridge.__new__(_ProviderListBridge)
        timer = MagicMock()
        timer.isActive.return_value = False
        bridge.__dict__.update(_is_deleting=False, _card=card, _icon_timer=timer)
        return bridge

    def test_ready_page_pushes_list_without_reload(self):
        page, pushed = self._page(ready=True)
        bridge = self._bridge(page)
        bridge._refresh_items()
        bridge._card._provider_schema.assert_called_once_with(include_wall=False)
        bridge._icon_timer.start.assert_called_once()
        assert page._schema["sections"][0]["rows"][0]["total_text"] == "共 1 个"
        assert pushed and pushed[0][0] == "__setProviderList"
        assert pushed[0][1][0] == "provider_list"
        assert pushed[0][1][1]["total_text"] == "共 1 个"
        page.set_schema.assert_not_called()

    def test_wall_view_refreshes_without_deferred_icons(self):
        page, pushed = self._page(ready=True)
        bridge = self._bridge(page)
        bridge._card._provider_view_request = "wall"
        bridge._refresh_items()
        bridge._card._provider_schema.assert_called_once_with(include_wall=True)
        bridge._icon_timer.start.assert_not_called()
        assert pushed and pushed[0][0] == "__setProviderList"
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
        from plugins.qt_frontend.widgets.cards.settings.web_pages import providers

        assert "window.__setProviderList" in providers.SCRIPT
        assert "PROVIDER_RENDERERS[row.key]" in providers.SCRIPT


class TestHookMcpListIncrementalRefresh:
    """Hooks/MCP 增删改后同样只增量重渲染列表，不整页 setHtml 重建。"""

    @staticmethod
    def _page(row):
        from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage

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

        from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import _McpListBridge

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

        from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import _HookListBridge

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
        from plugins.qt_frontend.widgets.cards.settings.web_pages import hooks, mcp

        assert "window.__setHookList" in hooks.SCRIPT
        assert "HOOK_RENDERERS[row.key]" in hooks.SCRIPT
        assert "window.__setMcpList" in mcp.SCRIPT
        assert "MCP_RENDERERS[row.key]" in mcp.SCRIPT


class TestDropdownVisibleSpace:
    """下拉方向必须按外层 QScrollArea 视口而不是整页 window.innerHeight 决定。

    回归背景：设置页 ServoView 被撑成整页内容高度（外观页可达 2600px），JS 里
    ``window.innerHeight`` 返回 2600，导致屏幕底部只剩几十像素时仍误判下方充足，
    菜单朝下弹出被窗口下边缘裁掉（界面字体下拉）。
    """

    def test_compute_menu_space_maps_outer_viewport_to_css_coords(self, qapp):
        from types import SimpleNamespace

        from PyQt5.QtCore import QPoint
        from PyQt5.QtWidgets import QAbstractScrollArea

        from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage

        page = SettingsWebPage.__new__(SettingsWebPage)
        page.__dict__["_suspended"] = False
        page.__dict__["_last_inner_h"] = 2600.0
        page.__dict__["_inner_scroll"] = False
        vp = SimpleNamespace(
            height=lambda: 800,
            mapToGlobal=lambda pt: QPoint(50, 500) + QPoint(0, 0),
        )
        area = SimpleNamespace(
            isVisible=lambda: True,
            viewport=lambda: vp,
        )
        page.__dict__["isVisible"] = lambda: True
        page.__dict__["_view"] = SimpleNamespace(
            height=lambda: 2600,
            mapToGlobal=lambda pt: QPoint(100, 200),
        )
        page.__dict__["_outer_area"] = lambda: area

        # innerHeight=2600 = view.height=2600（比例 1:1）；视口屏幕 y=500..1300、文档顶部屏幕 y=200
        space = page.compute_menu_space(2600)
        assert space == {"top": 300.0, "bottom": 1100.0}

        # 未向下滚动（文档顶部在屏幕 700 > 视口顶 500）：top 收为 0，bottom=500+600-700=400
        page.__dict__["_view"] = SimpleNamespace(
            height=lambda: 2600,
            mapToGlobal=lambda pt: QPoint(100, 700),
        )
        vp.height = lambda: 600
        space2 = page.compute_menu_space(2600)
        assert space2 == {"top": 0.0, "bottom": 400.0}

    def test_js_place_menu_flips_up_and_caps_height_by_outer_space(self, tmp_path):
        import json as _json
        import shutil
        import subprocess

        from plugins.qt_frontend.widgets.cards.settings.web_pages import base

        node = shutil.which("node") or shutil.which("node.exe")
        if not node:
            pytest.skip("node 不可用")

        cut_src = base.SCRIPT
        start = cut_src.index("let __menuSpaceCache = null;")
        end = cut_src.index("function makeSwitch(")
        helper_js = cut_src[start:end]

        harness = r"""
const helperSrc = __HELPER__;
const window = { innerHeight: 2600 };
let bridge = { menuSpace: (_ih, cb) => cb(JSON.stringify({ top: -280, bottom: 780 })) };
eval(helperSrc);

let r = { top: 700, bottom: 734, height: 34, left: 600, right: 720 };
let hr = { top: 650.0, bottom: 760.0 };
const host = { getBoundingClientRect: () => hr };
const anchor = { isConnected: true, getBoundingClientRect: () => r };
let lastPlace = '';
function makeMenu() {
  lastPlace = '';
  const classes = new Set();
  const attrs = {};
  return {
    hidden: false, scrollHeight: 220, offsetHeight: 200, offsetParent: host, parentElement: host,
    style: { top: '', bottom: '', maxHeight: '' },
    get place() { return attrs['data-place']; },
    classList: { remove: (...xs) => xs.forEach(x => classes.delete(x)), add: (...xs) => xs.forEach(x => classes.add(x)) },
    setAttribute: (k, v) => { attrs[k] = v; },
  };
}

// 案例 1：下方只剩 46px、上方 974px -> 向上弹，相对 host 底偏移 = 760 - 700 + 6 = 66px
const m1 = makeMenu();
window.placeMenuInVisibleSpace(anchor, m1, { maxHeight: 280, gap: 6 });
if (m1.place !== 'up' || m1.style.top !== 'auto' || Math.abs(Number.parseFloat(m1.style.bottom) - 66) > 1) {
  throw new Error('case1 failed: ' + JSON.stringify({ b: m1.style.bottom, t: m1.style.top, p: m1.place }));
}

// 案例 2：按钮贴近可见顶部（-230..-196），上方仅 44px、下方有 976px -> 向下弹
r = { top: -230, bottom: -196, height: 34, left: 600, right: 720 };
hr = { top: -280.0, bottom: -160.0 };
const m2 = makeMenu();
m1.hidden = true; m1.release && m1.release();
window.placeMenuInVisibleSpace(anchor, m2, { maxHeight: 280, gap: 6 });
if (m2.place !== 'down' || m2.style.bottom !== 'auto') {
  throw new Error('case2 failed: ' + m2.style.top + ' p=' + m2.place);
}

// 案例 3：上方 120px、下方 44px（均不够 280） -> 选较大侧（上方）并把 maxHeight 限到 120px
bridge.menuSpace = (_ih, cb) => cb(JSON.stringify({ top: 580, bottom: 790 }));
r = { top: 706, bottom: 740, height: 34, left: 600, right: 720 };
hr = { top: 690.0, bottom: 760.0 };
m2.hidden = true;
const m3 = makeMenu();
const pl = window.placeMenuInVisibleSpace(anchor, m3, { maxHeight: 280, gap: 6 });
pl.cleanup();
if (m3.place !== 'up' || Number.parseFloat(m3.style.maxHeight) > 120.5) {
  throw new Error('case3 failed: mh=' + m3.style.maxHeight + ' p=' + m3.place);
}
console.log('OK');
"""
        script = harness.replace("__HELPER__", _json.dumps(helper_js))
        f = tmp_path / "dropdown_space_harness.js"
        f.write_text(script, encoding="utf-8")
        r = subprocess.run(
            [node, str(f)], capture_output=True, encoding="utf-8", errors="replace", timeout=30
        )
        assert r.returncode == 0, r.stderr[:1200]
        assert "OK" in r.stdout

    def test_siblings_use_visible_placement_helpers(self):
        from plugins.qt_frontend.widgets.cards.settings import context_pipeline_page
        from plugins.qt_frontend.widgets.cards.settings.web_pages import model_selector, models

        assert "window.placeMenuInVisibleSpace" in models.SCRIPT
        assert "placePickerMenu(button,menu)" in context_pipeline_page._SCRIPT
        assert "bridge.menuSpace" in context_pipeline_page._SCRIPT
        assert "placePmenu(cur, menu)" in model_selector._SCRIPT
        assert "placePmenu(btn, menu)" in model_selector._SCRIPT
