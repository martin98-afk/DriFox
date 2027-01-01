"""用当前公开的 UI 与引擎接口验收提示词工坊，所有模型输出和剪贴板写入均由测试接管。"""

import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.qt_frontend.loaders.webview_imports import ui_package

PLUGIN_NAME = "prompt-enhancer"


@pytest.fixture
def copied_plugin(community_plugins_dir, tmp_path):
    explicit = os.environ.get("DRIFOX_TEST_PROMPT_ENHANCER")
    source = Path(explicit).expanduser() if explicit else community_plugins_dir / PLUGIN_NAME
    if not explicit and not os.environ.get("DRIFOX_COMMUNITY_SOURCE") and not source.is_dir():
        source = Path.home() / ".drifox" / "plugins" / PLUGIN_NAME
    if not source.is_dir():
        pytest.skip(f"没有本地提示词工坊源码，可用 DRIFOX_TEST_PROMPT_ENHANCER 指定目录: {source}")
    target = tmp_path / PLUGIN_NAME
    for part in (".drifox-plugin", "ui"):
        shutil.copytree(source / part, target / part, ignore=shutil.ignore_patterns("__pycache__"))
    return target


@pytest.fixture
def workshop(qapp, fresh_registry, copied_plugin):
    registry = fresh_registry
    assert registry.load_plugin(PLUGIN_NAME, copied_plugin) is True
    try:
        name, modules = ui_package(PLUGIN_NAME)
        yield modules[name]
    finally:
        if registry.is_loaded(PLUGIN_NAME):
            registry.unload_plugin(PLUGIN_NAME)


def test_preview_button_and_unload(workshop, fresh_registry):
    buttons = fresh_registry.get_input_buttons()
    assert [b.button_id for b in buttons] == ["enhance"]
    button = buttons[0]
    assert "预览" in button.tooltip
    opened = []
    button.on_click({"window_id": "w1", "capabilities": {"ui.card.show": lambda card: opened.append(card) or True}})
    assert opened == ["prompt-enhancer-workshop"]
    assert opened[0] in fresh_registry.get_floating_cards()
    assert fresh_registry.unload_plugin(PLUGIN_NAME) is True
    assert fresh_registry.get_input_buttons() == []
    assert opened[0] not in fresh_registry.get_floating_cards()


def test_settings_and_model_choice(workshop, copied_plugin, fresh_registry, monkeypatch):
    manifest = json.loads((copied_plugin / ".drifox-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert {"enhance_provider", "enhance_model", "workshop_state"} <= set(manifest["config_keys"])
    assert [t.title for t in fresh_registry.get_settings_tabs() if t.plugin_name == PLUGIN_NAME] == ["提示词工坊"]
    values = {"enhance_provider": "local", "enhance_model": "local:demo"}
    monkeypatch.setattr(workshop, "capability", lambda name: values.get if name == "plugin.config.read" else None)
    assert workshop._model_choice(workshop.WorkshopConfig()) == ("local", "demo")


def test_explicit_model_uses_only_the_requested_provider(workshop):
    queries = []
    config = {"provider_name": "local", "模型名称": "demo"}

    def resolve(query):
        queries.append(query)
        return config if query == "local:demo" else None

    def caps(name):
        assert name == "model.config_for"
        return resolve

    selected = workshop._get_llm_config("local", "demo", caps=caps)
    assert selected == config and selected is not config
    assert workshop._get_llm_config("missing", "demo", caps=caps) is None
    assert queries == ["local:demo", "missing:demo"]


@pytest.mark.parametrize("scenario", ["replace", "append", "edited", "switched", "timeout", "error", "unloaded"])
def test_direct_command_preserves_drafts(workshop, fresh_registry, qtbot, monkeypatch, scenario):
    """运行真实工坊调度与 Qt 排队回调，用本地会话替身隔离对话、插件配置、剪贴板。"""
    draft = {"available": True, "window_id": "w1", "session_id": "s1", "text": "帮我整理工作计划"}
    base = {"模型名称": "local"}
    jobs, turns, cleanups, writes, clipboard = [], [], [], [], []

    class Session:
        def turn(self, **kwargs):
            turns.append(kwargs)
            return SimpleNamespace(
                text="优化后的提示词",
                timed_out=scenario == "timeout",
                error="本地模拟错误" if scenario == "error" else "",
            )

        def cleanup(self):
            cleanups.append(True)

    def create(name, *, model_config_override, hook_policy_id):
        assert name == PLUGIN_NAME and hook_policy_id == "none"
        assert model_config_override["模型名称"] == "local"
        return Session()

    caps = {
        "input.read": lambda *, with_scope: draft.copy() if with_scope else {},
        "input.write": lambda text, **opts: writes.append((text, opts)),
        "model.config": lambda: base,
        "plugin.config.read": lambda key, default=None: default,
        "engine.session": create,
        "task.background": lambda job, **opts: jobs.append(job),
        "ui.clipboard.write": lambda text: clipboard.append(text) or True,
        "ui.notify": lambda *args, **kwargs: None,
    }
    monkeypatch.setattr(workshop, "active_pool", lambda: caps)
    original = workshop.capability
    monkeypatch.setattr(
        workshop, "capability", lambda name, context=None: original(name, context or {"capabilities": caps})
    )
    args = "append" if scenario == "append" else ""
    workshop._on_slash_enhance_now(args)
    workshop._on_slash_enhance_now(args)
    assert len(jobs) == 1
    jobs[0]()
    assert len(turns) == 1 and turns[0]["user"] == draft["text"]
    assert turns[0]["system"] and turns[0]["tools"] == []
    assert cleanups == [True] and base == {"模型名称": "local"}
    assert writes == [] and clipboard == []
    if scenario == "edited":
        draft["text"] += "，加上时间表"
    elif scenario == "switched":
        draft["session_id"] = "s2"
    elif scenario == "unloaded":
        assert fresh_registry.unload_plugin(PLUGIN_NAME) is True
    qtbot.waitUntil(lambda: not workshop._direct_jobs, timeout=2000)
    if scenario in ("replace", "append"):
        assert writes == [("优化后的提示词", {"append": scenario == "append", "preserve_mentions": True})]
        assert clipboard == []
    else:
        assert writes == []
        assert clipboard == ([] if scenario in ("error", "unloaded") else ["优化后的提示词"])
