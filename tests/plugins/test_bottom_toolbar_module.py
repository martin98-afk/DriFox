# -*- coding: utf-8 -*-
r"""BottomToolbarModule：工具栏条/模型按钮/capsule/光晕——属性契约 + compose 端到端

契约集提取命令（段内 self.x = 赋值全集）：
python -X utf8 -c "import re; lines=open('app/main_widget.py',encoding='utf-8').read().split(chr(10)); pat=re.compile(r'self\.([\w]+)\s*(?::[\w\[\], ]+)?\s*='); attrs=[pat.match(l.strip()).group(1) for l in lines[3416:3450] if pat.match(l.strip())]; print(chr(10).join(sorted(set(attrs))))"
"""


def test_bottom_toolbar_module_id():
    from app.widgets.modules.bottom_toolbar_module import BottomToolbarModule

    assert BottomToolbarModule.module_id == "bottom_toolbar"


def test_compose_builds_bottom_toolbar(fresh_registry, qapp):
    from PyQt5.QtWidgets import QToolButton, QVBoxLayout, QWidget

    from app.widgets.modules.bottom_toolbar_module import BottomToolbarModule
    from app.widgets.ui_composition import compose

    fresh_registry.register_ui_module("bottom_toolbar", BottomToolbarModule, plugin_name="system")

    class _Host(QWidget):
        pass

    host = _Host()
    # 预置 build 读取的 host 属性（主程序在 input_card 段 / 其他方法已创建）
    host._bottom_input_container = QWidget(host)
    QVBoxLayout(host._bottom_input_container)
    host._input_card = QWidget(host)
    host._input_card_wrapper = QWidget(host)
    host.balance_display = QWidget(host)
    host.coding_plan_ring = QWidget(host)
    host.context_usage_ring = QWidget(host)
    # host 方法桩（build 尾调用 / lambda 连接，真实 MainWidget 提供）
    for _m in (
        "_get_model_btn_text_style",
        "_show_soul_memory",
        "_toggle_history_card",
        "_build_plugin_input_buttons",
        "_apply_bottom_input_stack_style",
        "_position_bottom_toolbar",
    ):
        setattr(host, _m, lambda *a, **k: "")

    clicks = []
    host._toggle_model_selector_card = lambda: clicks.append("model")
    host._new_chat_action = lambda: clicks.append("new_session")
    host._cycle_effort_level = lambda: clicks.append("effort")
    report = compose(host, ["bottom_toolbar"], root_layout_factory=lambda h: None)

    assert report["bottom_toolbar"] == "system"
    _CONTRACT_ATTRS = [
        "_bottom_toolbar_strip",
        "_model_btn_container",
        "current_model_btn",
        "effort_btn",
        "_toolbar_capsule",
        "memory_btn",
        "history_btn",
        "new_session_btn",
        "_input_glow_underlay",
        "_model_btn_icon",
        "_model_btn_text",
        "_model_sep_name",
        "_model_sep_usage",
        "_settings_effort_label",
        "_bottom_toolbar_shadow",
        "_input_card_primary_shadow",
        "_input_card_ambient_shadow",
        "_current_provider_name",
        "_current_model_name",
        "_user_manually_selected_model",
        "_input_card_focused",
        "_input_area_collapsed",
        "_plugin_input_buttons",
    ]
    for _attr in _CONTRACT_ATTRS:
        assert hasattr(host, _attr), f"missing host attribute: {_attr}"

    for removed in ("_tool_toggle_btn", "_tool_count_label", "_tool_restore_btn"):
        assert not hasattr(host, removed)

    assert isinstance(host.current_model_btn, QToolButton)
    assert isinstance(host.new_session_btn, QToolButton)
    assert host.new_session_btn.objectName() == "new_session"
    host.current_model_btn.click()
    host.new_session_btn.click()
    host.effort_btn.click()
    assert clicks == ["model", "new_session", "effort"]


def test_composer_hover_reverses_and_respects_reduced_motion(qtbot, monkeypatch):
    from PyQt5.QtCore import QEvent
    from PyQt5.QtWidgets import QApplication

    from app.utils.design_tokens import Animations
    from app.widgets.composer_buttons import ComposerButton

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    button = ComposerButton(None)
    qtbot.addWidget(button)
    motion = button._hover
    QApplication.sendEvent(button, QEvent(QEvent.Enter))
    motion.setCurrentTime(motion.duration() // 3)
    progress = motion.progress
    assert 0 < progress < 1
    QApplication.sendEvent(button, QEvent(QEvent.Leave))
    assert motion.progress == progress
    motion.setCurrentTime(motion.duration() // 2)
    assert 0 < motion.progress < progress
    QApplication.sendEvent(button, QEvent(QEvent.Hide))
    assert motion.progress == 0 and motion.state() == motion.Stopped

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    QApplication.sendEvent(button, QEvent(QEvent.Enter))
    assert motion.progress == 1 and motion.state() == motion.Stopped
