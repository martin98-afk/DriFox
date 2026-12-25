"""开放文档页脚的布局、状态过渡和插件交互。"""

import pytest
from PyQt5.QtCore import QAbstractAnimation, Qt

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from app.utils.design_tokens import Animations
from app.widgets.message_card import MessageCard


@pytest.fixture
def registry(monkeypatch):
    reg = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", reg)
    return reg


def _card(qtbot, model="GPT-5"):
    card = MessageCard("assistant", model_name=model, animate_entry=False)
    qtbot.addWidget(card)
    card.resize(640, 200)
    card.show()
    return card


def test_footer_order_and_plugin_callbacks(qtbot, registry, monkeypatch):
    calls = []
    registry.register_footer_action("demo", "save", tooltip="收藏", on_click=lambda ctx: calls.append(ctx["role"]))
    card = _card(qtbot)
    group = card._assistant_action_btns
    copy, branch, plugin = [group.layout().itemAt(i).widget() for i in range(3)]
    assert [b.toolTip() for b in (copy, branch, plugin)] == ["复制", "从此条分支新对话", "收藏"]
    assert group.geometry().right() < card._footer_divider.x() < card._footer_model_label.x()
    monkeypatch.setattr(card, "_copy_footer_text", lambda button: calls.append(button))
    copy.click()
    with qtbot.waitSignal(card.branchRequested):
        branch.click()
    plugin.click()
    assert calls == [copy, "assistant"]
    with qtbot.waitSignal(card.modelLabelClicked):
        qtbot.mouseClick(card._footer_model_label, Qt.LeftButton)


def test_stream_handoff_keeps_metadata_in_place(qtbot, registry, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card = _card(qtbot)
    actions = card._assistant_action_btns
    copy = actions.layout().itemAt(0).widget()
    card.start_elapsed_tracking()
    assert card._footer_bar.isHidden()
    card._dismiss_waiting_indicator()
    card.start_streaming_anim()
    qtbot.waitUntil(lambda: actions.isVisible() and actions._animation is not None)
    assert actions.streaming and copy.isHidden()
    initial = card._footer_model_label.x(), card._footer_bar.height()
    card.hide()
    assert actions._animation.state() == QAbstractAnimation.Stopped
    card.show()
    assert actions._animation.state() == QAbstractAnimation.Running
    card.set_meta_info(elapsed=8.42)
    card.finish_streaming()
    actions._animation.setCurrentTime(90)
    assert 0 < actions.action_opacity < 1
    qtbot.waitUntil(lambda: actions.action_opacity == 1)
    assert copy.isVisible() and card._footer_elapsed_label.toolTip() == "回复耗时 8.42 秒"
    assert (card._footer_model_label.x(), card._footer_bar.height()) == initial


def test_resume_during_fade_and_stop_without_motion(qtbot, registry, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card = _card(qtbot)
    actions = card._assistant_action_btns
    card.start_streaming_anim()
    card.finish_streaming()
    card.resume_elapsed_tracking()
    assert actions.streaming and actions.action_opacity == 0
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    card.stop_streaming_anim()
    assert actions.action_opacity == 1 and not actions.streaming
    assert actions._animation.state() == QAbstractAnimation.Stopped
    card.start_streaming_anim()
    assert actions._animation.state() == QAbstractAnimation.Stopped
    card.set_error_state(True, "测试")
    assert not actions.streaming and actions.action_opacity == 1


def test_empty_and_narrow_footer(qtbot, registry):
    stats = {}
    registry.register_footer_stat("demo", "speed", lambda ctx: stats.get("value"))
    card = _card(qtbot, "")
    assert card._footer_divider.isHidden()
    stats["value"] = {"text": "35 tok/s", "tooltip": "实时速度"}
    card._refresh_footer_stats(streaming=True)
    label = card._footer_stat_labels["speed"]
    assert label.toolTip() == "实时速度" and card._footer_divider.isVisible()
    stats["value"] = {"text": "60 tok/s", "tooltip": "会话平均"}
    card.resize(330, 200)
    card.set_model_name("DeepSeek-V3.2-Speciale-Long-Context")
    card.set_meta_info(elapsed=5)
    qtbot.waitUntil(lambda: "…" in card._footer_model_label.text())
    assert label.toolTip() == "会话平均"
    assert label.geometry().right() < card._footer_bar.width()
    assert card._assistant_action_btns.isVisible()
    assert card._footer_model_label.toolTip().startswith("DeepSeek-V3.2-Speciale-Long-Context")
