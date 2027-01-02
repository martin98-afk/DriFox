"""模型参数保存后，当前会话、输入框和参数页应读到相同的值。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtWidgets import QLabel, QWidget


@pytest.fixture
def window(qapp, monkeypatch):
    from plugins.qt_frontend import main_widget
    from plugins.foundation.infra.usage_service import UsageService
    from plugins.qt_frontend.widgets.composer_buttons import EffortButton

    def save(item, value, *, save):
        assert save
        item.value = value

    caps = {"supports_thinking": True, "thinking_param": "reasoning_effort", "reasoning_effort_values": ["low", "high"]}
    monkeypatch.setattr("plugins.model_backend.core.modelmeta.model_capabilities.resolve_capabilities_for_model", lambda *args: caps)
    monkeypatch.setattr(UsageService, "get_instance", Mock())
    win = main_widget.OpenAIChatToolWindow.__new__(main_widget.OpenAIChatToolWindow)
    QWidget.__init__(win)
    win._is_destroyed = False
    win._displayed_session_id = "local"
    from plugins.session_backend.services.clients import Client
    session = SimpleNamespace(metadata={}, is_temp=False)
    client = Client.__new__(Client)
    client.backend = SimpleNamespace(
        owns_session=lambda sid: sid == "local", _session_by_id=lambda sid: session if sid == "local" else None,
        get_current_session=lambda: session, history_manager=None,
    )
    client._base_session_model_config = lambda sid: win._get_current_model_config()
    win.backend = SimpleNamespace(session_by_id=client.backend._session_by_id, session_effort=client.session_effort)
    win._current_provider_name = "id"
    win._current_model_name = "model"
    win._valid_configs = {"id": {"provider_name": "Test"}}
    win.cfg = SimpleNamespace(
        llm_saved_providers=SimpleNamespace(value={}),
        llm_model_overrides=SimpleNamespace(
            value={"Test||model": {
                "声明_支持思考": True, "声明_思考参数": "reasoning_effort", "声明_思考强度": ["low", "high"],
            }}
        ),
        set=save,
    )
    monkeypatch.setattr("plugins.model_backend.core.modelmeta.editor_settings.base_settings", lambda: win.cfg)
    win._load_model_configs = Mock()
    win._update_balance_display = Mock()
    win.effort_btn = EffortButton(win)
    win._settings_effort_label = win.effort_btn.label
    return win


def test_apply_updates_current_config_and_input_effort(window):
    window._model_selector_card = None
    window._model_selector_card_content = None
    window._ensure_model_selector_card_content()
    picker = window._model_selector_card_content
    picker._on_params_changed('{"思考模式": true, "思考等级": "high", "温度": 0.4}')
    config = window._get_current_model_config()
    assert config["温度"] == 0.4
    assert config["思考等级"] == "high"
    assert window._settings_effort_label.text() == "深入"
    assert "high" in window.effort_btn.toolTip()

    picker._on_params_changed('{"思考模式": false}')
    assert window.effort_btn.isHidden()
    assert window._settings_effort_label.text() == ""


@pytest.mark.parametrize("fields", [{"最大Token": "500000"}, {"最大Token": 500000, "声明_上下文长度": 200000}])
def test_apply_context_from_picker_or_card(window, fields):
    from plugins.model_backend.core.modelmeta.model_capabilities import resolve_context_limit

    window.cfg.llm_model_overrides.value["Test||model"]["声明_上下文长度"] = 200000
    assert window._model_config_payload()[1]["最大Token"] == 200000
    window._on_config_applied(fields)
    config = window._get_current_model_config()
    assert resolve_context_limit(config) == 500000
    assert window._model_config_payload()[1]["最大Token"] == 500000


def test_apply_picker_fields_remains_model_scoped(window):
    window._on_config_applied({"最大Token": "200000", "最大输出": "8192", "温度": 0.7})
    assert window.cfg.llm_saved_providers.value == {}
    config = window._get_current_model_config()
    assert "声明_上下文长度" not in config
    assert config["最大输出"] == "8192"


def test_query_model_config_keeps_model_overrides(window):
    """model.config_for/按 query 取模型（子代理统一模型/档案）必须带出模型覆盖。

    漏合并 llm_model_overrides 时上下文长度回落服务商默认（CodeBuddy 8k），
    子代理预算按 8k 计算，直接触发「系统指令与工具定义已占满输入预算」。
    """
    from plugins.model_backend.core.modelmeta.model_capabilities import resolve_context_limit

    window._valid_configs["id"].update(
        {"display_name": "Test", "模型名称": "model", "最大Token": 8192, "模型列表": ["model"]}
    )
    window.cfg.llm_model_overrides.value["Test||model"].update({"最大Token": 1000000, "上下文长度": 1000000})
    for query in ("Test:model", "Test", "model"):
        cfg = window._resolve_model_config_by_query(query, show_error=False)
        assert resolve_context_limit(cfg) == 1000000, query
    assert resolve_context_limit(window._resolve_provider_config("Test", "model")) == 1000000


@pytest.mark.parametrize("raw", ["model", "provider/model", "router/team/model"])
def test_composer_shortens_only_visible_model_name(window, raw):
    window._current_model_name = raw
    window._valid_configs["id"]["模型名称"] = "fallback"
    window.cfg.llm_model_overrides.value = {f"Test||{raw}": {"温度": 0.17}}
    window.current_model_btn = QWidget(window)
    window._model_btn_text = QLabel(window.current_model_btn)
    window._update_first_run_progress = Mock()
    window._update_model_selector_btn()

    assert window._model_btn_text.text() == "model"
    assert raw in window.current_model_btn.toolTip()
    assert window._current_model_name == raw
    for config in (window._get_current_model_config(), window._get_session_model_config()):
        assert config["模型名称"] == raw
        assert config["温度"] == 0.17


def test_effort_cycle_saves_raw_model_levels(window):
    window.cfg.llm_model_overrides.value["Test||model"].update({"思考模式": True, "思考等级": "low"})
    window._update_settings_effort_btn()
    assert window._settings_effort_label.text() == "轻量"
    for raw, title in (("high", "深入"), ("low", "轻量")):
        window._cycle_effort_level()
        assert window._get_session_model_config("local")["思考等级"] == raw
        assert window._get_current_model_config()["思考等级"] == "low"
        assert window._session_dirty
        assert window._settings_effort_label.text() == title
        assert raw in window.effort_btn.toolTip()


def test_effort_meter_transitions_and_custom_levels(qtbot, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.composer_buttons import EffortButton

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    button = EffortButton(None)
    qtbot.addWidget(button)
    levels = ["none", "low", "custom", "high", "xhigh"]
    button.set_level("low", levels)
    assert button._amount == 1
    button.show()
    button.set_level("xhigh", levels)
    motion = button._transition
    motion.setCurrentTime(motion.duration() // 2)
    progress = button._amount
    assert 1 < progress < 4
    button.set_level("custom", levels)
    assert button._amount == progress
    assert button.label.text() == "custom"
    button.hide()
    assert motion.state() == motion.Stopped and button._amount == 2

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    button.show()
    button.set_level("none", levels)
    assert button._amount == 0 and motion.state() == motion.Stopped
    assert button.label.text() == "关闭"


def test_servo_session_runtime_is_immediate_and_separate_from_model(window, qtbot):
    from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    window.cfg.llm_agent_runtime = SimpleNamespace(value="builtin")
    session = SimpleNamespace(session_id="test-a", metadata={"model": {"model_name": "model"}})
    window.session_manager = SimpleNamespace(get_current_session=lambda: session)
    window._save_current_session_to_history = Mock()
    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    picker.runtimeSelected.connect(window._set_session_runtime)
    saved = []
    picker.paramsApplied.connect(saved.append)
    picker.resize(600, 450)
    picker.show()
    qtbot.waitUntil(lambda: picker._ready, timeout=10000)
    picker.show_params("Test", {"温度": 0.4}, "model", runtime=window._session_runtime_field())

    def js(code):
        results = []
        picker._view.runJavaScript("(()=>{" + code + "})()", results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        return results[0]

    try:
        assert "builtin" not in window._session_runtime_field()["labels"]
        for value in ("fox-runtime", ""):
            label = js(f"""
                const button = document.getElementById('pf_agent_runtime');
                button.click();
                button.parentNode.querySelector('[data-v="{value}"]').click();
                return button.textContent;
            """)
            qtbot.waitUntil(lambda: session.metadata.get("agent_runtime", "") == value)
            assert label == window._session_runtime_field()["labels"][value]
        assert window._save_current_session_to_history.call_count == 2
        assert window.cfg.llm_agent_runtime.value == "builtin"
        window._set_session_runtime("test-b", "fox-runtime")
        assert session.metadata == {"model": {"model_name": "model"}}
        assert not saved
        js("pset('温度', 0.5); flushParams()")
        qtbot.waitUntil(lambda: bool(saved))
        assert saved[-1]["温度"] == 0.5 and "agent_runtime" not in saved[-1]
    finally:
        picker.hide()
        picker._view.shutdownRenderer()


def test_reloading_active_runner_uses_latest_session_runtime(window):
    session = SimpleNamespace(metadata={"agent_runtime": "builtin", "_pending": "keep"})
    window._merge_record_metadata_into_session(session, {"metadata": {"agent_runtime": "fox-runtime"}})
    assert session.metadata["agent_runtime"] == "fox-runtime"
    window._merge_record_metadata_into_session(session, {"metadata": session.metadata})
    assert session.metadata["agent_runtime"] == "fox-runtime"
    window._merge_record_metadata_into_session(session, {"metadata": {}})
    assert session.metadata == {"_pending": "keep"}
