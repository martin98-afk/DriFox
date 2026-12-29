"""开放文档页脚的布局、状态过渡和插件交互。"""

import pytest
from PyQt5.QtCore import QAbstractAnimation, Qt

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.message_card import MessageCard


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


def test_copy_empty_reply_preserves_clipboard_and_reports_reason(qtbot, registry, monkeypatch):
    from PyQt5.QtWidgets import QApplication

    from plugins.qt_frontend.widgets import message_card

    card = _card(qtbot)
    copy = card._assistant_action_btns.layout().itemAt(0).widget()
    notices = []
    monkeypatch.setattr(message_card, "show_immediate_tooltip", lambda button, text: notices.append((button, text)))
    clipboard = QApplication.clipboard()
    clipboard.setText("保留原内容")
    qtbot.mouseClick(copy, Qt.LeftButton)
    assert clipboard.text() == "保留原内容"
    assert notices == [(copy, "这条回复没有可复制的文字")]
    assert not hasattr(copy, "_copy_reset_timer")

    card.set_content("回复正文")
    qtbot.mouseClick(copy, Qt.LeftButton)
    assert clipboard.text() == "回复正文"
    assert copy._copy_reset_timer.isActive()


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
    card.set_meta_info(elapsed=73)
    qtbot.waitUntil(lambda: "…" in card._footer_model_label.text())
    elapsed = card._footer_elapsed_label
    assert elapsed.text() == "1m 13s"
    assert elapsed.width() >= elapsed.sizeHint().width()
    assert label.toolTip() == "会话平均"
    assert label.geometry().right() < card._footer_bar.width()
    assert card._assistant_action_btns.isVisible()
    assert card._footer_model_label.toolTip().startswith("DeepSeek-V3.2-Speciale-Long-Context")


def test_footer_shortens_only_repeated_namespace(qtbot, registry):
    full_id = "deepseek/deepseek-v4.1-flash"
    card = _card(qtbot, full_id)
    model = card._footer_model_label
    assert model.text() == "deepseek-v4.1-flash"
    assert model.toolTip().startswith(full_id)
    assert not model.font().bold()
    with qtbot.waitSignal(card.modelLabelClicked) as signal:
        qtbot.mouseClick(model, Qt.LeftButton)
    assert signal.args[0] == full_id
    card.set_model_name("team-a/deepseek-v4.1-flash")
    qtbot.waitUntil(lambda: model.text() == "team-a/deepseek-v4.1-flash", timeout=1000)
    card.set_model_name("Qwen/qwen-3")
    assert model.text() == "qwen-3"
    assert model.toolTip().startswith("Qwen/qwen-3")


def test_footer_large_text_keeps_small_icons_and_full_hit_area(qtbot, registry, monkeypatch):
    from plugins.qt_frontend.utils import design_tokens

    card = _card(qtbot)
    monkeypatch.setattr(design_tokens, "_cached_font_size_key", "7")
    monkeypatch.setattr(design_tokens, "_cached_font_size_delta", 7)
    card.refresh_theme()
    for i in range(2):
        button = card._assistant_action_btns.layout().itemAt(i).widget()
        assert button.iconSize().width() == 15
        assert button.width() == button.height() == 35
    assert card._footer_model_label.font().pixelSize() == 15


def test_wave_is_seamless_and_keeps_screen_reader_status(qtbot, registry, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card = _card(qtbot)
    actions = card._assistant_action_btns
    bounds = actions.geometry()
    card.start_streaming_anim()
    actions._animation.pause()
    assert actions.accessibleName() == "生成中"

    def frame(phase):
        actions._frame(phase)
        return actions.grab().toImage()

    start = frame(0.0)
    assert frame(0.25) != start
    assert frame(1.0) == start
    assert actions.geometry() == bounds
    frame(0.42)
    card.stop_streaming_anim()
    assert actions._phase == pytest.approx(0.42)
    assert actions.accessibleName() == "回复操作"


def test_footer_releases_reloaded_callbacks_and_resets_slow_provider(qtbot, registry):
    import weakref

    from PyQt5.QtWidgets import QToolButton

    calls = []

    def register(version):
        registry.register_footer_stat("demo", "speed", lambda ctx: {"text": version})
        registry.register_footer_action(
            "demo", "action", tooltip="插件", role="both", on_click=lambda ctx: calls.append(version)
        )

    register("old")
    old_stat = weakref.ref(registry.get_footer_stat("speed"))
    old_action = weakref.ref(registry.get_footer_action("action"))
    card = _card(qtbot)
    user = MessageCard("user")
    qtbot.addWidget(user)
    card._refresh_footer_stats()
    card._footer_provider_blocked.add("speed")
    (button,) = [b for b in card.findChildren(QToolButton) if b.toolTip() == "插件"]
    register("new")
    assert old_stat() is None and old_action() is None
    card._refresh_footer_stats()
    label = card._footer_stat_labels["speed"]
    assert label is not None and label.text() == "new"
    button.click()
    user._ensure_user_actions()
    (user_button,) = [b for b in user.findChildren(QToolButton) if b.toolTip() == "插件"]
    user_button.click()
    assert calls == ["new", "new"]
    registry.unload_plugin("demo")
    card._refresh_footer_stats()
    assert label.isHidden()
    registry.register_footer_action("other", "action", role="both", on_click=lambda ctx: calls.append("wrong"))
    button.click()
    user_button.click()
    assert calls == ["new", "new"]
