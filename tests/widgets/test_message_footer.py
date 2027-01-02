"""开放文档页脚的布局、状态过渡和插件交互。"""

import pytest
from PyQt5.QtCore import QAbstractAnimation, QEvent, Qt

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.message_card import MessageCard


@pytest.fixture
def registry(runtime_footer):
    return runtime_footer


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
    assert group.geometry().right() < card._footer_divider.x() < card._footer_stat_labels["runtime-model"].x()
    monkeypatch.setattr(card, "_copy_footer_text", lambda button: calls.append(button))
    copy.click()
    with qtbot.waitSignal(card.branchRequested):
        branch.click()
    plugin.click()
    assert calls == [copy, "assistant"]
    with qtbot.waitSignal(card.modelLabelClicked):
        qtbot.mouseClick(card._footer_stat_labels["runtime-model"], Qt.LeftButton)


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
    initial = card._footer_stat_labels["runtime-model"].x(), card._footer_bar.height()
    card.hide()
    assert actions._animation.state() == QAbstractAnimation.Stopped
    card.show()
    assert actions._animation.state() == QAbstractAnimation.Running
    card.set_meta_info(elapsed=8.42)
    card.finish_streaming()
    actions._animation.setCurrentTime(90)
    assert 0 < actions.action_opacity < 1
    qtbot.waitUntil(lambda: actions.action_opacity == 1)
    assert copy.isVisible() and card._footer_stat_labels["runtime-elapsed"].toolTip() == "回复耗时 8.42 秒"
    assert (card._footer_stat_labels["runtime-model"].x(), card._footer_bar.height()) == initial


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
    qtbot.waitUntil(lambda: "…" in card._footer_stat_labels["runtime-model"].text())
    elapsed = card._footer_stat_labels["runtime-elapsed"]
    assert elapsed.text() == "1m 13s"
    assert elapsed.width() >= elapsed.sizeHint().width()
    assert label.toolTip() == "会话平均"
    assert label.geometry().right() < card._footer_bar.width()
    assert card._assistant_action_btns.isVisible()
    assert card._footer_stat_labels["runtime-model"].toolTip().startswith("DeepSeek-V3.2-Speciale-Long-Context")


def test_footer_compact_model_preserves_selection_and_full_name(qtbot, registry):
    full_id = "deepseek/deepseek-v4.1-flash"
    card = _card(qtbot, full_id)
    model = card._footer_stat_labels["runtime-model"]
    assert model.text() == "deepseek…flash"
    assert model.toolTip().startswith(full_id)
    assert not model.font().bold()
    with qtbot.waitSignal(card.modelLabelClicked) as signal:
        qtbot.mouseClick(model, Qt.LeftButton)
    assert signal.args[0] == full_id
    card.set_model_name("team-a/deepseek-v4.1-flash")
    qtbot.waitUntil(lambda: model.text() == "team-a/d…flash", timeout=1000)
    assert model.toolTip().startswith("team-a/deepseek-v4.1-flash")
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
    assert card._footer_stat_labels["runtime-model"].font().pixelSize() == 15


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


@pytest.mark.parametrize("motion", [False, True])
def test_user_keyboard_copy_survives_pointer_leave_and_tab_to_sibling(qtbot, qapp, registry, monkeypatch, motion):
    from PyQt5.QtWidgets import QLineEdit, QVBoxLayout, QWidget

    monkeypatch.setattr(Animations, "motion_enabled", lambda: motion)
    host = QWidget()
    qtbot.addWidget(host)
    row = QVBoxLayout(host)
    field = QLineEdit(host)
    row.addWidget(field)
    card = MessageCard("user", parent=host, animate_entry=False)
    card.set_content("回复前的问题")
    row.addWidget(card)
    host.show()
    qapp.processEvents()
    field.setFocus()
    qapp.sendEvent(card, QEvent(QEvent.Enter))
    actions = card._user_action_btns
    copy, undo = [actions.layout().itemAt(i).widget() for i in range(2)]
    QWidget.setTabOrder(field, copy)
    QWidget.setTabOrder(copy, undo)
    qapp.processEvents()
    if motion:
        actions._reveal.setCurrentTime(40)
    qtbot.keyClick(field, Qt.Key_Tab)
    assert copy.hasFocus() and actions.action_opacity == 1
    focused = copy.grab().toImage()
    qapp.sendEvent(card, QEvent(QEvent.Leave))
    assert actions.isVisible() and not actions._reveal.state() and copy.hasFocus()
    qtbot.keyClick(copy, Qt.Key_Space)
    assert qapp.clipboard().text() == "回复前的问题"
    assert copy._copy_reset_timer.isActive() and focused != copy.grab().toImage()
    qtbot.keyClick(copy, Qt.Key_Tab)
    qapp.processEvents()
    assert undo.hasFocus() and not actions._reveal.state() and actions.isVisible()
    qtbot.keyClick(undo, Qt.Key_Backtab)
    qapp.processEvents()
    assert copy.hasFocus()
    qtbot.keyClick(copy, Qt.Key_Backtab)
    qapp.processEvents()
    if motion:
        actions._reveal.setCurrentTime(actions._reveal.duration())
    assert field.hasFocus() and actions.isHidden() and actions.action_opacity == 0


def test_footer_duplicate_hover_and_disable_stop_pending_frames(qtbot, qapp, registry, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card = _card(qtbot)
    copy = card._assistant_action_btns.layout().itemAt(0).widget()
    qapp.sendEvent(copy, QEvent(QEvent.Enter))
    anim = copy._fade
    anim.setCurrentTime(30)
    mid = copy._hover
    qapp.sendEvent(copy, QEvent(QEvent.Enter))
    assert anim.currentTime() == 30 and copy._hover == mid
    qapp.sendEvent(copy, QEvent(QEvent.Leave))
    assert copy._hover == mid and 0 < anim.duration() < Animations.HOVER_MS
    copy.setEnabled(False)
    assert not anim.state() and copy._hover == 0


def test_stream_handoff_does_not_render_previous_time_with_new_duration(qtbot, registry, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card = _card(qtbot)
    group = card._assistant_action_btns
    group.set_streaming(True)
    anim = group._animation
    anim.setCurrentTime(800)
    phase = group._phase
    frames = []
    anim.valueChanged.connect(frames.append)
    group.set_streaming(False)
    assert group._phase == phase and group.action_opacity == 0
    assert not any(frames)
    anim.setCurrentTime(90)
    assert 0 < group.action_opacity < 1
    frames.clear()
    group.set_streaming(True)
    assert group._phase == group.action_opacity == 0 and not any(frames)
    anim.setCurrentTime(200)
    assert group._phase > 0


def test_reduced_motion_interrupts_running_wave(qtbot, registry, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    actions = _card(qtbot)._assistant_action_btns
    actions.set_streaming(True)
    anim = actions._animation
    assert anim.state() == QAbstractAnimation.Running
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    anim.setCurrentTime(400)
    assert anim.state() == QAbstractAnimation.Stopped
    assert actions.streaming and actions.action_opacity == 0 and actions.accessibleName() == "生成中"
    actions.set_streaming(False)
    assert actions.action_opacity == 1 and not anim.state()


@pytest.mark.parametrize("reverse", [False, True])
def test_user_actions_reachable_without_hover(qtbot, qapp, registry, monkeypatch, reverse):
    from PyQt5.QtWidgets import QLineEdit, QVBoxLayout, QWidget

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host = QWidget()
    qtbot.addWidget(host)
    row = QVBoxLayout(host)
    start = QLineEdit(host)
    row.addWidget(start)
    card = MessageCard("user", parent=host, animate_entry=False)
    row.addWidget(card)
    end = QLineEdit(host)
    row.addWidget(end)
    host.show()
    qapp.processEvents()
    if reverse:
        start, end = end, start
    start.setFocus()
    assert card._user_action_btns is None
    key = Qt.Key_Backtab if reverse else Qt.Key_Tab
    names = ["复制", "撤销到这里", "删除"]
    if reverse:
        names.reverse()
    for _ in range(2):
        for name in names:
            qtbot.keyClick(qapp.focusWidget(), key)
            assert qapp.focusWidget().accessibleName() == name
            assert card._user_action_btns.action_opacity == 1
        qtbot.keyClick(qapp.focusWidget(), key)
        qapp.processEvents()
        assert end.hasFocus() and card._user_action_btns.isHidden()
        start.setFocus()


def test_streaming_wave_limits_repaints_without_slowing_down(qtbot, registry, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    actions = _card(qtbot)._assistant_action_btns
    actions.set_streaming(True)
    anim = actions._animation
    anim.pause()
    updates = []
    monkeypatch.setattr(actions, "update", lambda *rect: updates.append(rect))
    # 模拟高刷新率屏幕。周期和相位保持一致，只有波形实际变化时才触发重画。
    for ms in range(0, 1051, 7):
        anim.setCurrentTime(ms)
    assert 10 <= len(updates) <= 27
    assert actions._phase == pytest.approx(0.5, abs=0.02)
    assert all(rect[2:] == (53, 23) for rect in updates)
    anim.setCurrentTime(2100)
    assert actions._phase == pytest.approx(0.0)


def test_runtime_turn_preview_uses_hover_only_and_dismisses(qtbot, registry, qapp, monkeypatch):
    from importlib import import_module
    from types import SimpleNamespace
    from unittest.mock import Mock

    insights = import_module("plugins.runtime-insights.ui")
    read = Mock(return_value=None)
    plugin = insights.Insights({"runtime.turn.metrics": read})
    registry.register_footer_stat("runtime-insights", "stats", plugin.footer, metadata={"tooltip_factory": plugin.tooltip})
    card = _card(qtbot)
    host = SimpleNamespace(_displayed_session_id="session")
    monkeypatch.setattr(card, "_resolve_footer_host", lambda: host)
    card._turn_id = "one"
    card.set_meta_info(elapsed=5, token_usage={"input": 3200, "output": 160, "generation_ms": 2000})
    card.set_meta_info(token_usage={"total": 99999})
    label = card._footer_stat_labels["stats"]
    qtbot.waitUntil(label.isVisible)
    assert label.text() == "80.0 t/s  $—"
    read.assert_not_called()
    qapp.sendEvent(label, QEvent(QEvent.Enter))
    qapp.sendEvent(label, QEvent(QEvent.Leave))
    qtbot.wait(300)
    read.assert_not_called()
    qapp.sendEvent(label, QEvent(QEvent.Enter))
    qtbot.waitUntil(lambda: label._tip is not None and label._tip.status == "消息统计")
    tip = label._tip
    assert tip.windowType() == Qt.ToolTip and tip.testAttribute(Qt.WA_ShowWithoutActivating)
    assert tip.grab().toImage().pixelColor(20, 20).alpha() == 255
    read.assert_called_once_with("session", "one")
    qapp.sendEvent(label, QEvent(QEvent.Leave))
    assert not tip.isVisible()
    qtbot.keyClick(label, Qt.Key_Space)
    assert label._tip.isVisible()
    qtbot.keyClick(label, Qt.Key_Escape)
    assert label._tip is None
    qtbot.keyClick(label, Qt.Key_Return)
    plugin.close()
    assert label._tip is None


@pytest.mark.parametrize("batch_unload", [False, True])
def test_footer_same_id_replacement_retires_preview(qtbot, registry, qapp, batch_unload):
    from PyQt5.QtWidgets import QLabel

    calls = []

    def register(version):
        def preview(ctx):
            calls.append(version)
            return QLabel(version)

        registry.register_footer_stat(
            "demo", "audit-preview", lambda ctx: {"text": version}, metadata={"tooltip_factory": preview}
        )

    register("old")
    card = _card(qtbot)
    label = card._footer_stat_labels["audit-preview"]
    qtbot.waitUntil(label.isVisible)
    qtbot.keyClick(label, Qt.Key_Space)
    old_tip = label._tip
    assert old_tip is not None and old_tip.isVisible() and old_tip.text() == "old"

    if batch_unload:
        registry.unload_plugin("demo")
    register("new")
    qtbot.waitUntil(lambda: label.text() == "new")
    assert label._tip is None
    assert calls == ["old"]
    qtbot.keyClick(label, Qt.Key_Space)
    assert label._tip is not None and label._tip.text() == "new"
    assert calls == ["old", "new"]
    qtbot.keyClick(label, Qt.Key_Escape)

    # 已进入但尚未展开的旧悬停请求也不能跨代触发新 provider。
    qapp.sendEvent(label, QEvent(QEvent.Enter))
    assert label._delay.isActive()
    register("next")
    qtbot.waitUntil(lambda: label.text() == "next")
    assert not label._delay.isActive()
    qtbot.wait(300)
    assert label._tip is None and calls == ["old", "new"]
    qapp.sendEvent(label, QEvent(QEvent.Leave))
    qtbot.keyClick(label, Qt.Key_Space)
    assert label._tip is not None and label._tip.text() == "next"


def test_runtime_stream_estimates_do_not_replace_reported_usage(qtbot):
    from importlib import import_module

    plugin = import_module("plugins.runtime-insights.ui").Insights({})
    card = _card(qtbot)
    ctx = dict(card=card, role="assistant", streaming=True, live_text="abcd", live_text_delta="abcd", live_gen_s=1)
    assert plugin.footer(ctx)["text"] == "≈1.0 t/s  $—"
    ctx.update(live_text="abcdefghi", live_text_delta="efghi")
    assert plugin.footer(ctx)["text"] == "≈3.0 t/s  $—"
    ctx.update(streaming=False, elapsed=2, token_usage={"output": 22, "input": 420})
    assert plugin.footer(ctx)["text"] == "11.0 t/s  $—"
    ctx.update(token_usage={"estimated_input": 510, "output_bytes": 60})
    assert plugin.footer(ctx)["text"] == "≈7.5 t/s  $—"

def test_no_builtin_footer_values_when_no_plugin(qtbot, monkeypatch):
    monkeypatch.setattr(UIPluginRegistry, "_instance", UIPluginRegistry())
    card = _card(qtbot)
    card.set_meta_info(elapsed=2.5, token_usage={"input": 400, "output": 20})
    assert not card._footer_stat_labels and not card._footer_meta.count()
    assert card._footer_divider.isHidden()


def test_live_footer_unmount_and_replacement(qtbot, registry):
    card = _card(qtbot)
    card.set_meta_info(elapsed=72, token_usage={"input": 23552, "output": 940, "limit": 131072})
    assert card._footer_stat_labels["runtime-insights"].text().endswith("$—")
    registry.unload_plugin("runtime-insights")
    qtbot.waitUntil(lambda: not card._footer_stat_labels)
    assert card._footer_divider.isHidden()
    registry.register_footer_stat("another", "new", lambda ctx: {"text": str(ctx["elapsed"])})
    qtbot.waitUntil(lambda: "new" in card._footer_stat_labels)
    assert card._footer_stat_labels["new"].text() == "72"


def test_runtime_narrow_layout_dark_preview_and_stream_curve(qtbot, registry, monkeypatch):
    from plugins.qt_frontend.utils.theme_manager import theme_manager

    monkeypatch.setattr(theme_manager, "is_light_theme", lambda: False)
    card = _card(qtbot, "vendor/DeepSeek-V3.2-Speciale-Long-Context")
    card.resize(360, 240)
    card.start_elapsed_tracking()
    for i, text in enumerate(("a", "bbb", "c", "dd", "e")):
        card._stream_gen_s = i * 0.3
        card.update_content(text * 40)
        card._refresh_footer_stats(streaming=True)
    card.set_meta_info(elapsed=4, token_usage={"input": 23552, "output": 160, "generation_ms": 2000, "limit": 131072})
    label = card._footer_stat_labels["runtime-insights"]
    qtbot.waitUntil(label.isVisible)
    assert label.geometry().right() < card._footer_bar.width()
    assert "…" in card._footer_stat_labels["runtime-model"].text()
    qtbot.keyClick(label, Qt.Key_Space)
    tip = label._tip
    assert label.width() <= 115
    from plugins.qt_frontend.utils.design_tokens import scale_font_size

    # 悬停卡画布按 216×224 设计并随界面字号等比缩放（基准 11px）。
    scale = scale_font_size(11) / 11
    assert tip.width() <= 220 * scale and tip.height() <= 225 * scale
    assert len(tip.stats["series"]) >= 2
    assert tip.grab().toImage().pixelColor(10, 40).lightness() < 128
    assert label.text() == "80.0 t/s  $—"
    assert tip.stats["output"] == "160"


def test_stream_footer_after_registry_hot_patch(qtbot, registry):
    # 热补丁替换方法，已经存在的注册表不会重新运行 __init__。
    vars(registry).pop("_footer_cards", None)
    vars(registry).pop("_footer_refresh_pending", None)
    card = _card(qtbot)
    card.start_elapsed_tracking()
    card.append_reasoning("检查文件", defer_render=True)
    assert card._assistant_action_btns.streaming
    assert card._footer_divider.isVisible()
    assert card._footer_stat_labels["runtime-model"].text() == "GPT-5"
    assert card._footer_stat_labels["runtime-elapsed"].isVisible()
    assert card._footer_stat_labels["runtime-insights"].text() == "— t/s"
    card.set_meta_info(token_usage={"total": 1234, "live_limit": 4096})
    assert card._footer_stat_labels["runtime-insights"].text() == "— t/s"
    registry.unload_plugin("runtime-insights")
    qtbot.waitUntil(lambda: not card._footer_stat_labels)
    assert card._footer_divider.isHidden()


def test_stream_footer_recovers_unbound_card_on_tick(qtbot, registry, monkeypatch):
    # 早期版本可能在注册表升级期间建出没有任何统计项的卡片。
    with monkeypatch.context() as patch:
        patch.setattr(UIPluginRegistry, "_instance", UIPluginRegistry())
        card = _card(qtbot)
        card.start_elapsed_tracking()
        card.append_reasoning("只有工具调用", defer_render=True)
        assert not card._footer_stat_labels
    started = card._elapsed_start_time
    card._update_elapsed_display()
    assert card._elapsed_start_time == started
    assert card._footer_divider.isVisible()
    assert card._footer_stat_labels["runtime-insights"].isVisible()
    registry.unload_plugin("runtime-insights")
    qtbot.waitUntil(lambda: not card._footer_stat_labels)


def test_runtime_percentage_uses_last_request_and_output_counts_entire_turn(qtbot):
    from importlib import import_module

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    usage = OpenAIChatToolWindow._reply_usage([
        {"role": "assistant", "token_usage": {"input": 6000, "limit": 10000, "output": 30}},
        {"role": "tool", "content": "结果"},
        {"role": "assistant", "token_usage": {"input": 4000, "limit": 20000, "output": 70, "turn_cost": {"usd": 0.021}}},
    ])
    plugin = import_module("plugins.runtime-insights.ui").Insights({})
    ctx = dict(card=_card(qtbot), role="assistant", streaming=False, elapsed=4, token_usage=usage)
    assert plugin.footer(ctx)["text"] == "25.0 t/s  $0.021"
    assert plugin.sample(ctx)["output"] == "100"
    assert plugin.sample(ctx)["context"] == 4000
    ctx["token_usage"] = {"output": 1135}
    assert plugin.sample(ctx)["output"] == "1,135"
    ctx["token_usage"] = {"output": 12345}
    assert "tok" not in plugin.footer(ctx)["text"]
    assert plugin.sample(ctx)["output"] == "12,345"

    # 缺用量的工具轮与有用量的正文混合时，输入和工具结果都不计入本轮输出。
    partial = OpenAIChatToolWindow._reply_usage([
        {"role": "assistant", "token_usage": {"input": 5500, "estimated_output": 15}},
        {"role": "tool", "content": "很长的返回值" * 1000},
        {"role": "assistant", "token_usage": {"input": 17000, "limit": 20000, "output": 85}},
    ])
    assert partial["estimated_output"] == 100 and "output" not in partial
    ctx["token_usage"] = partial
    assert plugin.footer(ctx)["text"] == "≈25.0 t/s  $—"


def test_live_context_tracks_only_output_since_latest_snapshot(qtbot):
    from importlib import import_module

    plugin = import_module("plugins.runtime-insights.ui").Insights({})
    ctx = dict(
        card=_card(qtbot), role="assistant", streaming=True, live_text="a" * 40,
        live_gen_s=1, token_usage={"total": 1234, "live_limit": 4096},
    )
    assert plugin.footer(ctx)["text"] == "≈10.0 t/s  $—"
    assert plugin.sample(ctx)["context"] == 1244
    ctx.update(live_text="a" * 40 + "中文", live_text_delta="中文")
    assert plugin.sample(ctx)["context"] == 1246
    # 再次打开预览不能重复算同一批增量。
    assert plugin.sample(ctx)["context"] == 1246
    ctx.update(token_usage={"total": 900, "live_limit": 4096}, live_text_delta="")
    assert plugin.sample(ctx)["context"] == 900
    ctx.update(live_text=ctx["live_text"] + "abcd", live_text_delta="abcd")
    assert plugin.sample(ctx)["context"] == 901
    ctx.update(streaming=False, token_usage={"input": 800, "limit": 4000, "output": 15})
    assert plugin.footer(ctx)["text"] == "$—"


def test_hover_refreshes_runtime_while_streaming_and_stops_on_leave(qtbot, monkeypatch):
    from importlib import import_module
    from threading import Event

    insights = import_module("plugins.runtime-insights.ui")
    clock = [0.0]
    monkeypatch.setattr(insights, "monotonic", lambda: clock[0])
    calls = []
    release = Event()

    def read(sid, tid):
        calls.append((sid, tid))
        number = len(calls)
        if number == 3:
            release.wait(3)
        return {
            "status": "completed" if number == 4 else "running",
            "context": {"sends": number, "last_request_tokens": 400},
            "evidence": {"failed": 0, "results": number - 1},
            "permissions": {"requested": number - 1},
        }

    plugin = insights.Insights({"runtime.turn.metrics": read})
    ctx = dict(card=_card(qtbot), role="assistant", streaming=True, session_id="a", turn_id="one")
    plugin.footer(ctx)
    assert not calls
    tip = plugin.tooltip(ctx)
    qtbot.addWidget(tip)
    tip.show()
    qtbot.waitUntil(lambda: tip.status == "运行中")
    for _ in range(5):
        plugin.footer(ctx)
    assert len(calls) == 1
    clock[0] += 1
    plugin.footer(ctx)
    qtbot.waitUntil(lambda: tip.record["evidence"]["results"] == 1)
    assert tip.record["permissions"]["requested"] == 1
    tip.hide()
    clock[0] += 1
    plugin.footer(ctx)
    assert len(calls) == 2
    tip.show()
    try:
        plugin.footer(ctx)
        qtbot.waitUntil(lambda: len(calls) == 3)
        clock[0] += 1
        plugin.footer(ctx)
        assert tip.revision == 3
        ctx.update(streaming=False, elapsed=4)
        plugin.footer(ctx)
        qtbot.waitUntil(lambda: tip.status == "已完成")
        with qtbot.waitSignal(tip.loaded, timeout=1500):
            release.set()
        assert tip.status == "已完成"
        assert tip.record["context"]["sends"] == 4
        clock[0] += 1
        plugin.footer(ctx)
        assert calls == [("a", "one")] * 4
    finally:
        release.set()
        plugin.close()


def test_footer_tracks_parallel_tool_wait_and_resumes_after_reasoning(qtbot, registry):
    card = _card(qtbot)
    card.start_elapsed_tracking()
    card.start_streaming_anim()
    card.update_tool_streaming("a", "bash", {"_args_len": 180})
    assert "running_tools" not in card._footer_stat_context(streaming=True)
    card.mark_tool_started("a", "bash", {"description": "检查测试"})
    running = card._footer_running_tools
    start, title = running["a"]
    running["a"] = start - 60, title
    card.mark_tool_started("a", "bash", {})
    card.mark_tool_started("b", "read", {})
    running["b"] = start - 10, "read"
    card._update_elapsed_display()
    label = card._footer_stat_labels["runtime-insights"]
    assert "工具×2 60s" in label.text()
    card.append_tool_result("bash", {}, "timeout", success=False, tool_call_id="a")
    card.mark_tool_started("a", "bash", {})
    card._update_elapsed_display()
    assert "工具 10s" in label.text()
    card.append_tool_result("read", {}, "ok", tool_call_id="b")
    card._last_stream_activity -= 7
    card._update_elapsed_display()
    assert "等待 7s" in label.text() and "t/s" not in label.text()
    card.append_reasoning("继续")
    card._update_elapsed_display()
    assert "等待" not in label.text()
    card.mark_tool_started("c", "read", {})
    card.finish_streaming(force_dock_off=True)
    assert "running_tools" not in card._footer_stat_context(streaming=True)


def test_footer_identifies_current_model_request_during_silence(qtbot):
    from importlib import import_module

    plugin = import_module("plugins.runtime-insights.ui").Insights({})
    card = _card(qtbot)
    ctx = dict(card=card, role="assistant", streaming=True, completed_tools=5, output_idle_s=24.6)
    plugin.footer(ctx)
    sample = plugin.samples[card]
    sample.accept(dict(status="running", revision=8, context=dict(active_request=5, results_at_send=5)))
    assert "请求#5 24s" in plugin.footer(ctx)["text"]
    ctx["output_idle_s"] = 0
    assert "请求#" not in plugin.footer(ctx)["text"]
    ctx.update(output_idle_s=8, completed_tools=6)
    assert "等待 8s" in plugin.footer(ctx)["text"]
    sample.accept(dict(status="completed", revision=9, context=dict(sends=5)))
    ctx.update(streaming=False, elapsed=42)
    assert not plugin.sample(ctx)["activity"]
    assert card not in plugin.samples
    plugin.close()


def test_sparse_text_between_tools_keeps_runtime_rate_until_new_text_is_timed(qtbot):
    from importlib import import_module

    metrics = dict(
        sends=9, results_at_send=15, last_request_tokens=20500,
        prior_output_tokens=1546, output_tokens=1546, output_is_estimate=True,
        timed_tokens=1546, generation_ms=10388, ttft_ms=4141.3,
    )

    def read(sid, tid):
        return {"status": "running", "context": metrics.copy()}

    plugin = import_module("plugins.runtime-insights.ui").Insights({"runtime.turn.metrics": read})
    card = _card(qtbot)
    ctx = dict(
        card=card, role="assistant", streaming=True, session_id="session", turn_id="turn",
        live_text="先检查。", live_gen_s=0, completed_tools=0,
    )
    plugin.footer(ctx)
    ctx.update(completed_tools=15)
    plugin.footer(ctx)
    qtbot.waitUntil(lambda: not plugin.samples[card].reading)
    assert plugin.sample(ctx)["speed"] == "≈148.8"
    # 每个请求只吐一小段正文，间隔超过卡片的出字计时上限。
    ctx["live_text"] += "继续。"
    assert plugin.sample(ctx)["speed"] == "≈148.8"
    metrics.update(
        sends=10, results_at_send=17, last_request_tokens=21542,
        prior_output_tokens=1791, output_tokens=1791, timed_tokens=1791, generation_ms=12127.7,
    )
    ctx.update(completed_tools=17)
    plugin.footer(ctx)
    qtbot.waitUntil(lambda: not plugin.samples[card].reading)
    stats = plugin.sample(ctx)
    assert stats["speed"] == "≈147.7" and stats["output"] == "≈1,791"
    assert stats["context"] == 21542
    assert len(stats["series"]) == 2
    assert plugin.footer(ctx)["text"] == "≈148 t/s  $—"
    ctx["live_text"] += "abcd"
    assert plugin.sample(ctx)["speed"] == "≈147.7"
    ctx["live_text"] += "x" * 36
    ctx["live_gen_s"] = 0.5
    stats = plugin.sample(ctx)
    assert stats["speed"] == "≈20.0" and stats["output"] == "≈1,801"
    assert len(stats["series"]) == 3
    assert plugin.sample(ctx)["series"] == stats["series"]


def test_tool_loop_updates_without_hover_or_body_and_stops_reading(qtbot, registry, monkeypatch):
    from importlib import import_module
    from types import SimpleNamespace

    insights = import_module("plugins.runtime-insights.ui")
    clock = [0.0]
    monkeypatch.setattr(insights, "monotonic", lambda: clock[0])
    calls = []

    def read(sid, tid):
        calls.append((sid, tid))
        # 第二个结果刚到时，请求尚未发出，不能把前一次读数当作第二次。
        count = 1 if len(calls) <= 2 else 2
        return {
            "status": "running",
            "context": {
                "sends": count + 1,
                "results_at_send": count,
                "last_request_tokens": 6700 + count * 40,
                "prior_output_tokens": count * 10,
                "priced_requests": count,
                "cost_usd": count * 0.01,
                "output_tokens": count * 10,
                "ttft_ms": 100,
                "generation_ms": count * 500,
                "timed_tokens": count * 10,
            },
            "evidence": {"results": 2},
        }

    plugin = insights.Insights({"runtime.turn.metrics": read})
    registry.unload_plugin("runtime-insights")
    registry.register_footer_stat("test", "loop", plugin.footer)
    card = _card(qtbot)
    host = SimpleNamespace(_displayed_session_id="session")
    monkeypatch.setattr(card, "_resolve_footer_host", lambda: host)
    card._turn_id = "one"
    card.start_elapsed_tracking()
    card.append_reasoning("检查文件", defer_render=True)
    card.set_meta_info(token_usage={"total": 8416, "live_limit": 121600})
    assert calls == []
    label = card._footer_stat_labels["loop"]
    card.append_tool_result("read", {}, "结果一", tool_call_id="one")
    card._update_elapsed_display()
    qtbot.waitUntil(lambda: plugin.samples[card].context == 6740)
    assert label.text().endswith("$0.010") and "%" not in label.text()
    assert label._tip is None and "20.0 t/s" in label.text()
    stats = plugin.sample(card._footer_stat_context(streaming=True))
    assert stats["output"] == "10" and stats["ttft_ms"] == 100
    card.append_tool_result("read", {}, "结果二", tool_call_id="two")
    card._update_elapsed_display()
    qtbot.waitUntil(lambda: not plugin.samples[card].reading)
    assert plugin.samples[card].context == 6740
    clock[0] += 1
    card._update_elapsed_display()
    qtbot.waitUntil(lambda: plugin.samples[card].context == 6780)
    assert label.text().endswith("$0.020")
    clock[0] += 1
    card._update_elapsed_display()
    assert calls == [("session", "one")] * 3
    assert tuple(plugin.rates[card]) == ((0.5, 20.0), (1.0, 20.0))
    card.update_content("abcd")
    stats = plugin.sample(card._footer_stat_context(streaming=True))
    assert stats["context"] == 6781 and stats["output"] == "≈21"
    card.set_meta_info(elapsed=8, token_usage={"input": 2000, "limit": 10000, "output": 72})
    assert label.text() == "9.0 t/s  $—"


def test_session_total_counts_current_turn_once_as_it_streams(qtbot):
    from importlib import import_module

    def session(sid, *, exclude_turn_id):
        assert (sid, exclude_turn_id) == ("s", "t")
        return {"priced_requests": 1, "cost_usd": 0.25}

    plugin = import_module("plugins.runtime-insights.ui").Insights({"runtime.session.metrics": session})
    card = _card(qtbot)
    ctx = dict(card=card, role="assistant", streaming=True, session_id="s", turn_id="t")
    plugin.footer(ctx)
    metrics = dict(priced_requests=2, cost_usd=0.1, request_output_tokens=10, output_tokens=20)
    plugin.samples[card].record = dict(context=metrics)
    tip = plugin.tooltip(ctx)
    qtbot.addWidget(tip)
    qtbot.waitUntil(lambda: tip.other_turns is not None)
    assert tip.session_total() == ("会话总额", "$0.3500")
    metrics.update(cost_usd=0.2, output_tokens=50, cost_is_estimate=True)
    tip.refresh(ctx, plugin.sample(ctx))
    assert tip.stats["output"] == "50"
    assert tip.session_total() == ("会话总额", "≈$0.4500")
    assert plugin.footer(ctx)["text"].endswith("≈$0.200")
    tip.set_session(dict(cost_usd=0.25, unpriced_requests=1))
    assert tip.session_total()[0] == "会话小计 · 部分缺价"


def test_reported_live_usage_overrides_text_estimate(qtbot):
    from importlib import import_module

    plugin = import_module("plugins.runtime-insights.ui").Insights({})
    card = _card(qtbot)
    ctx = dict(card=card, streaming=True, live_text="x" * 8000, live_gen_s=2, completed_tools=0)
    plugin.sample(ctx)
    plugin.samples[card].record = dict(
        status="running",
        context=dict(request_output_tokens=60, output_tokens=75, timed_tokens=75, generation_ms=1500,
                     measured_input_tokens=14000),
    )
    for size in (8000, 16000):
        stats = plugin.sample(dict(ctx, live_text="x" * size))
        assert stats["speed"] == "50.0" and stats["output"] == "75"
        assert stats["context"] == 14000 and not stats["projected"]


def test_runtime_subscription_updates_visible_card_and_ignores_stale_snapshot(qtbot):
    from importlib import import_module

    insights = import_module("plugins.runtime-insights.ui")
    listeners = []
    def subscribe(sid, tid, callback):
        assert (sid, tid) == ("session", "card")
        listeners.append(callback)
        return lambda: listeners.remove(callback)

    plugin = insights.Insights({"runtime.turn.subscribe": subscribe, "runtime.turn.metrics": lambda *_: None})
    card = _card(qtbot)
    ctx = dict(card=card, role="assistant", streaming=True, session_id="session", turn_id="card", completed_tools=1)
    ctx["refresh_stats"] = lambda: plugin.footer(ctx)
    plugin.footer(ctx)
    qtbot.waitUntil(lambda: len(listeners) == 1)
    tip = plugin.tooltip(ctx)
    qtbot.addWidget(tip)
    tip.show()
    row = dict(runtime_label="Another Engine", revision=3, status="running",
               context=dict(sends=2, results_at_send=1, output_tokens=20, last_request_tokens=512,
                            generation_ms=500, timed_tokens=20, ttft_ms=80),
               permissions=dict(requested=1), evidence=dict(results=1, failed=0))
    listeners[0](row)
    listeners[0](dict(row, revision=2, runtime_label="Late"))
    qtbot.waitUntil(lambda: tip.stats["speed"] == "40.0")
    assert tip.record["runtime_label"] == "Another Engine" and tip.ttft == 80
    assert tip.stats["output"] == "20" and tip.stats["context"] == 512
    assert len(listeners) == 1
    plugin.close()


@pytest.mark.parametrize("style", ["curve", "dial", "ring"])
@pytest.mark.parametrize("dark", [False, True])
def test_runtime_styles_and_footer_preferences(qtbot, style, dark):
    from importlib import import_module

    options = dict(style=style, show_speed=False, show_cost=True, show_context=True, show_tokens=True, show_ttft=True)
    plugin = import_module("plugins.runtime-insights.ui").Insights({"plugin.config.read": lambda: options})
    plugin.configure()
    ctx = dict(
        role="assistant", card=_card(qtbot), streaming=False, elapsed=4, is_dark=dark,
        token_usage=dict(input=1000, limit=5000, output=1234, ttft_ms=310, turn_cost=dict(usd=0.25)),
    )
    assert plugin.footer(ctx)["text"] == "$0.250  1234 tok  20%  首字 0.31s"
    tip = plugin.tooltip(ctx)
    qtbot.addWidget(tip)
    assert tip.visual_style == style
    assert tip.stats["output"] == "1,234" and tip.stats["speed"] != "—"
    assert not tip.grab().isNull()
    options.update(show_cost=False, show_context=False, show_tokens=False, show_ttft=False)
    plugin.configure()
    assert plugin.footer(ctx) is None
    plugin.close()


@pytest.mark.parametrize(("delta", "size"), [(0, (216, 224)), (10, (413, 428))])
def test_runtime_details_card_scales_with_ui_font(qtbot, monkeypatch, delta, size):
    """悬停统计卡画布随界面字号等比缩放，不再固定 216×224。"""
    from importlib import import_module

    from plugins.qt_frontend.utils import design_tokens

    monkeypatch.setattr(design_tokens, "_cached_font_size_key", str(delta))
    monkeypatch.setattr(design_tokens, "_cached_font_size_delta", delta)
    monkeypatch.setattr(design_tokens, "_cached_font_size_base", 14)
    plugin = import_module("plugins.runtime-insights.ui").Insights({})
    ctx = dict(role="assistant", card=_card(qtbot), streaming=False, elapsed=4)
    tip = plugin.tooltip(ctx)
    qtbot.addWidget(tip)
    assert (tip.width(), tip.height()) == size
    assert tip.ui_scale == pytest.approx((11 + delta) / 11)
    plugin.close()


def test_settings_previews_save_and_refresh_existing_footer(qtbot):
    from importlib import import_module

    mod = import_module("plugins.runtime-insights.ui")
    settings = import_module("plugins.runtime-insights.ui.settings")
    values = {}
    registered = {}

    def write(key, value):
        values[key] = value
        plugin.configure()
        return True

    plugin = mod.Insights({"plugin.config.read": lambda: dict(values), "plugin.config.write": write})
    settings.register_settings(lambda action, **kw: registered.update(kw), plugin)
    assert registered["slot"] == "settings:plugins"
    panel = registered["widget_class"]()
    qtbot.addWidget(panel)
    panel.resize(420, panel.sizeHint().height())
    panel.show()
    assert panel.choices["curve"].isChecked()
    for name in ("dial", "ring", "curve"):
        qtbot.mouseClick(panel.choices[name], Qt.LeftButton)
        assert values["style"] == plugin.style == name
        assert sum(b.isChecked() for b in panel.choices.values()) == 1
        assert not panel.grab().isNull()
    panel.switches["tokens"].setChecked(True)
    panel.switches["cost"].setChecked(False)
    ctx = dict(settings._EXAMPLE, card=_card(qtbot))
    assert plugin.footer(ctx)["text"] == "86.4 t/s  940 tok"
    plugin.pool["plugin.config.write"] = lambda *args: False
    panel.choices["dial"].click()
    assert panel.choices["curve"].isChecked()
    assert "保存失败" in panel.hint.text()
    plugin.close()


@pytest.mark.parametrize("private_copy", [False, True])
def test_tool_only_shard_without_turn_elapsed_restores_footer_and_deltas_cost(qtbot, runtime_footer, private_copy):
    """回归：插话切出的只有执行过程、没有整轮 elapsed 的批次，页脚不得只剩模型名。"""
    from types import SimpleNamespace

    from plugins.qt_frontend.widgets.conversation.message_batches_mixin import MessageBatchMixin

    turn_a, interject_b = "turn-a", "interject-b"
    batches = [
        [{"role": "user", "content": "最初任务", "_turn_id": turn_a, "ts_ms": 1000}],
        [
            {"role": "assistant", "content": "前半段结论", "elapsed": 18.3, "elapsed_ms": 6890.3, "ttft_ms": 1035,
             "token_usage": {"input": 93882, "output": 296, "limit": 997500, "turn_cost": {"usd": 0.192, "estimated": True}}},
        ],
        [{"role": "user", "content": "插话一", "_turn_id": interject_b}],  # 插话记录不带 ts_ms
        [
            {"role": "assistant", "content": "", "elapsed_ms": 6131.3, "ttft_ms": 1102.7,
             "token_usage": {"input": 95200, "output": 257, "limit": 997500,
                             "turn_cost": {"usd": 0.23, "estimated": True}}},
            {"role": "tool", "content": "结果"},
            {"role": "assistant", "content": "", "elapsed_ms": 9160.4, "ttft_ms": 5620.6,
             "token_usage": {"input": 102396, "output": 190, "limit": 997500,
                             "turn_cost": {"usd": 0.24, "estimated": True}}},
        ],
    ]
    host = SimpleNamespace(
        _message_batch=batches,
        session_manager=SimpleNamespace(get_current_session=lambda: None),
        _kick_reload_ctx_snapshot=lambda *a: None,
    )
    # Historical rendering passes a private copy and its authoritative batch index.
    from copy import deepcopy

    shard = deepcopy(batches[3]) if private_copy else batches[3][:]
    if private_copy:
        assert shard[0] is not batches[3][0]
    card = _card(qtbot)
    from plugins.qt_frontend.widgets.ui_helpers import render_batch_to_assistant_card

    render_batch_to_assistant_card(card, shard, immediate_render=False)
    MessageBatchMixin._restore_meta_from_batch(host, card, shard, batch_index=3 if private_copy else None)
    assert card._turn_id == turn_a

    label = card._footer_stat_labels["runtime-insights"]
    assert label is not None
    # 速度 = (257 + 190) / ((6131.3 - 1102.7 + 9160.4 - 5620.6) / 1000) ≈ 51.6 t/s
    assert "t/s" in label.text()
    # 费用为本段增量（0.24 - 0.192 ≈ 0.048），不能沿用整段累计 $0.24 重复计费
    # 输出 = 257 + 190 = 447 = (sum(|messages in batch content or tool...|)) —— 验证为本批精确实测计费差值
    assert abs(card._footer_usage["turn_cost"]["usd"] - 0.048) < 1e-9
    assert card._footer_stat_labels["runtime-elapsed"].text() == "15s"

