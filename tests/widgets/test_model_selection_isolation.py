# -*- coding: utf-8 -*-
"""回归：标签页/团队窗口的模型选择不被全局配置广播串改。

背景：任一切模型入口都会写全局 ``LLM.SelectedModel`` 与
``SavedProviders[config_id]["模型名称"]``，并触发
``llm_saved_providers.valueChanged`` → 所有窗口 ``_load_model_configs()``。
旧实现里，窗口自身选择锚点为空或配置视图未就绪时会回退到全局值，
导致其他标签页（尤其团队成员窗口）的模型被改成切换者刚选的模型。
"""

import types

import pytest

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

_SAVED = {
    "cid-a": {
        "provider_name": "Alpha",
        "模型名称": "model-a2",
        "模型列表": ["model-a", "model-a2"],
        "capability_type": "chat",
    },
    "cid-b": {
        "provider_name": "Beta",
        "模型名称": "model-b",
        "模型列表": ["model-b"],
        "capability_type": "chat",
    },
}


class _Item:
    def __init__(self, value):
        self.value = value


class _FakeCfg:
    def __init__(self, saved, selected):
        self.llm_saved_providers = _Item(saved)
        self.llm_selected_model = _Item(selected)


def _make_load_stub(provider, model, valid, saved=None, selected="", anchor=None, anchored=False):
    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    inst._is_destroyed = False
    inst._model_configs_waiting_provider = False
    inst._model_configs_force_pass = True
    inst._valid_configs = dict(valid)
    inst._display_to_config_id = {}
    inst._current_provider_name = provider
    inst._current_model_name = model
    inst._user_manually_selected_model = True
    inst._pending_model_restore = None
    inst._model_selection_anchor = anchor if anchor is not None else (selected, dict(saved or _SAVED))
    inst._model_selection_anchored = anchored
    inst.cfg = _FakeCfg(saved if saved is not None else _SAVED, selected)
    inst._update_model_selector_btn = lambda: None
    inst._refresh_context_usage_indicator = lambda: None
    inst._load_model_configs = OpenAIChatToolWindow._load_model_configs.__get__(inst)
    return inst


def test_open_picker_refreshes_when_initial_configs_arrive(qtbot, monkeypatch):
    """用户在启动加载完成前打开模型列表，配置就绪后无需关闭再打开。"""
    from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

    def unexpected_load():
        pytest.fail("配置未就绪时不应在点击栈里同步扫描供应商")

    monkeypatch.setattr("plugins.foundation.constants.get_merged_provider_models", unexpected_load)
    stub = _make_load_stub("", "", {}, selected="cid-a")
    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    stub._model_selector_card_content = picker
    stub._model_selector_card = types.SimpleNamespace(isVisible=lambda: True)
    stub._load_model_selector_to_card()
    assert not picker._choices
    assert picker._loading

    monkeypatch.setattr("plugins.foundation.constants.get_merged_provider_models", lambda: {})
    stub._load_model_configs()
    assert not picker._loading
    assert ("Alpha", "model-a2") in picker._choices
    assert ("Beta", "model-b") in picker._choices


def test_empty_view_keeps_own_selection():
    """配置视图未就绪时收到广播 → 保留本窗口选择，不回退全局 SelectedModel"""
    stub = _make_load_stub("cid-b", "model-b", {}, selected="cid-a")
    stub._load_model_configs()
    assert (stub._current_provider_name, stub._current_model_name) == ("cid-b", "model-b")


def test_valid_selection_keeps_model():
    """常规广播：视图已就绪且 provider 有效 → 选择不动"""
    stub = _make_load_stub("cid-b", "model-b", _SAVED, selected="cid-a")
    stub._load_model_configs()
    assert (stub._current_provider_name, stub._current_model_name) == ("cid-b", "model-b")


def test_empty_model_name_is_filled_once():
    """空模型名被固化，避免长期以「跟随全局模型名称」的方式运行"""
    stub = _make_load_stub("cid-a", "", _SAVED, selected="cid-a")
    stub._load_model_configs()
    assert (stub._current_provider_name, stub._current_model_name) == ("cid-a", "model-a2")


def test_team_window_inherits_concrete_model_name():
    """团队建窗继承构建者模型：构建者模型名为空时从其配置视图补全"""
    src = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    src._is_destroyed = False
    src._valid_configs = {"cid-a": dict(_SAVED["cid-a"])}
    src._display_to_config_id = {}
    src._current_provider_name = "cid-a"
    src._current_model_name = ""
    src._user_manually_selected_model = True
    src._apply_model_selection_to_window = OpenAIChatToolWindow._apply_model_selection_to_window.__get__(src)

    win = types.SimpleNamespace(
        _is_destroyed=False,
        _valid_configs={},
        _display_to_config_id={},
        _update_model_selector_btn=lambda: None,
    )
    src._apply_model_selection_to_window(win)

    assert (win._current_provider_name, win._current_model_name) == ("cid-a", "model-a2")


def test_new_session_discards_history_restore_before_providers_ready():
    stub = _make_load_stub("", "", {}, selected="cid-a")
    stub._user_manually_selected_model = False
    stub._pending_model_restore = ("model-b", "Beta", "cid-b")

    stub._select_new_session_model()
    stub._load_model_configs()

    assert (stub._current_provider_name, stub._current_model_name) == ("cid-a", "model-a2")
    assert stub._pending_model_restore is None


def test_new_session_falls_back_to_chat_when_manual_provider_was_removed():
    stub = _make_load_stub("cid-b", "model-b", _SAVED, selected="removed")

    stub._select_new_session_model()

    assert (stub._current_provider_name, stub._current_model_name) == ("cid-a", "model-a2")


def test_first_resolve_uses_creation_snapshot():
    """首次解析用建窗时刻快照的服务商，不跟实时全局（其他标签页可能已切走）"""
    stub = _make_load_stub("", "", {}, selected="cid-a", anchor=("cid-b", dict(_SAVED)))
    stub._load_model_configs()
    assert (stub._current_provider_name, stub._current_model_name) == ("cid-b", "model-b")


def test_anchored_window_ignores_live_global_selected():
    """已锚定的窗口即使 provider 失效，也不被实时全局 SelectedModel 定型"""
    # 配置顺序刻意让首项(cid-b) != 实时全局(cid-a)，才能区分「跟全局」与「首项兜底」
    saved = {"cid-b": dict(_SAVED["cid-b"]), "cid-a": dict(_SAVED["cid-a"])}
    stub = _make_load_stub(
        "gone-id", "model-old", {}, saved=saved, selected="cid-a", anchor=("cid-a", dict(saved)), anchored=True
    )
    stub._load_model_configs()
    # 不能变成实时全局 cid-a；失效且治愈无门 → 列表首项兜底
    assert stub._current_provider_name == "cid-b"


def test_anchor_set_after_resolve():
    """解析出选择后置锚定，后续广播重载不再跟随全局"""
    stub = _make_load_stub("", "", {}, selected="cid-b", anchor=("cid-b", dict(_SAVED)))
    stub._load_model_configs()
    assert stub._model_selection_anchored is True


@pytest.mark.parametrize(("provider", "model"), [("cid-a", "model-a"), ("cid-b", "model-b")])
def test_sync_keeps_team_selection_and_reloads_provider_settings(provider, model):
    """另一实例同步默认值时，团队成员保留继承的选择，同时拿到最新服务商参数。"""
    builder = _make_load_stub(provider, model, _SAVED)
    builder._user_manually_selected_model = False
    synced = {cid: dict(info, name="同步后的配置名") for cid, info in _SAVED.items()}
    member = _make_load_stub("", "", {}, saved=synced, selected="cid-a")
    builder._apply_model_selection_to_window(member)

    member._apply_synced_model_selection()

    assert (member._current_provider_name, member._current_model_name) == (provider, model)
    assert member._valid_configs[provider]["display_name"] == "同步后的配置名"


@pytest.mark.parametrize("manual,expected", [(True, "cid-a"), (False, "cid-b")])
def test_reload_publishes_only_final_window_selection(manual, expected):
    stub = _make_load_stub("cid-a", "model-a2", {}, selected="cid-a")
    stub._user_manually_selected_model = manual
    stub._pending_model_restore = ("model-b", "Beta", "cid-b")
    rendered = []
    stub._update_model_selector_btn = lambda: rendered.append(stub._current_provider_name)
    stub._load_model_configs()
    assert rendered == [expected]
    assert stub._pending_model_restore is None
    assert stub._user_manually_selected_model
    assert stub.cfg.llm_selected_model.value == "cid-a"


def test_empty_reload_retains_pending_until_catalog_ready():
    stub = _make_load_stub("", "", {}, saved={}, selected="cid-a")
    stub._user_manually_selected_model = False
    stub._pending_model_restore = ("model-b", "Beta", "cid-b")
    stub._load_model_configs()
    assert stub._pending_model_restore == ("model-b", "Beta", "cid-b")
    stub.cfg.llm_saved_providers.value = _SAVED
    stub._model_configs_force_pass = True
    stub._load_model_configs()
    assert (stub._current_provider_name, stub._current_model_name) == ("cid-b", "model-b")
    assert stub._pending_model_restore is None
