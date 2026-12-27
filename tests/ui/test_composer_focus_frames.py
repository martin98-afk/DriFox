"""主窗输入框焦点切换不能重置子树样式，也不能把上下两半画出接缝。"""

import pytest
from PyQt5.QtCore import QEvent, QObject, QPoint

from plugins.qt_frontend.utils.design_tokens import Animations


@pytest.mark.ui
def test_focus_retains_layout_and_paints_only_surface(ui_app, qtbot, monkeypatch):
    host = ui_app["chat_window"]
    editor = host.input_area
    qtbot.waitUntil(lambda: not host._initialization_in_progress and editor.isVisible(), timeout=30000)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    top, bottom = host._input_card, host._bottom_toolbar_strip
    host._apply_bottom_input_stack_style(False)
    qtbot.wait(250)
    origin = editor.mapTo(host, QPoint())
    changes = []

    class Watch(QObject):
        def eventFilter(self, a0, a1):
            if a1 is not None and a1.type() == QEvent.Type.StyleChange:
                changes.append(a0)
            return False

    watch = Watch()
    for widget in (top, bottom, editor, host.current_model_btn):
        widget.installEventFilter(watch)
    try:
        host._apply_bottom_input_stack_style(True)
        assert not changes
        for widget in (top, bottom):
            widget._transition.setCurrentTime(40)
        assert 0 < top._transition.currentValue() == bottom._transition.currentValue() < 1
        before = top.grab().toImage()
        strip = bottom.grab().toImage()
        assert before.pixelColor(before.width() // 2, before.height() - 1) == strip.pixelColor(strip.width() // 2, 0)
        host._apply_bottom_input_stack_style(False)
        assert top.grab().toImage().pixelColor(0, before.height() - 1) == before.pixelColor(0, before.height() - 1)
        assert editor.mapTo(host, QPoint()) == origin
        monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
        host._apply_bottom_input_stack_style(True)
        assert not top._transition.state() and not bottom._transition.state()
        assert not changes
    finally:
        for widget in (top, bottom, editor, host.current_model_btn):
            widget.removeEventFilter(watch)
        host._apply_bottom_input_stack_style(editor.hasFocus())


@pytest.mark.ui
def test_system_cards_interrupt_and_restore_multiline_input(ui_app, qtbot, monkeypatch):
    from PyQt5.QtWidgets import QApplication

    host = ui_app["chat_window"]
    editor, card = host.input_area, host._input_card
    qtbot.waitUntil(lambda: not host._initialization_in_progress and editor.isVisible(), timeout=30000)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    editor.setPlainText("一行草稿\n" * 6)
    qtbot.waitUntil(lambda: card.height() == card.sizeHint().height())
    initial = card.height()
    try:
        host._on_system_card_opened("first")
        anim = host._collapse_anim
        anim.setCurrentTime(60)
        QApplication.processEvents()
        middle = card.height()
        assert 0 < middle < initial
        assert card.height() == host._input_card_wrapper.height()
        assert card.mapTo(host, QPoint(0, middle)).y() == host._bottom_toolbar_strip.y()
        # 收起完成前，两块之间仍是填充色连续的平面，工具栏不能提前露出上边框。
        strip = host._bottom_toolbar_strip.grab().toImage()
        assert strip.pixelColor(strip.width() // 2, 0) == strip.pixelColor(strip.width() // 2, 3)
        # 收到半高以下时，文字已经淡出，不能露出被切成半行的草稿。
        corner = card.mapTo(host, QPoint(19, 16))
        image = host.grab().toImage()
        scale = image.devicePixelRatio()
        x, y = round(corner.x() * scale), round(corner.y() * scale)
        bg = image.pixelColor(x, y)
        assert all(
            image.pixelColor(i, j) == bg
            for i in range(x, x + round(100 * scale))
            for j in range(y, y + round(24 * scale))
        )
        samples = []
        anim.valueChanged.connect(samples.append)
        host._on_system_card_opened("second")
        assert host._input_card_uncollapsed_h == initial
        host._on_system_card_closed("hot_reload_restore")
        assert all(abs(n - middle) <= 1 for n in samples)
        anim.setCurrentTime(anim.duration())
        qtbot.waitUntil(lambda: card.height() == initial)
        assert not editor.isHidden() and host._input_card_wrapper.maximumHeight() == 16777215

        host._on_system_card_opened("first")
        anim.setCurrentTime(55)
        monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
        host._on_system_card_closed("hot_reload_restore")
        assert not anim.state() and host._input_card_wrapper.maximumHeight() == 16777215
        assert editor.toPlainText() == "一行草稿\n" * 6

        host._on_system_card_opened("first")
        qtbot.waitUntil(lambda: editor.isHidden() and card.height() == 0)
        monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
        host._on_system_card_closed("hot_reload_restore")
        anim.setCurrentTime(45)
        QApplication.processEvents()
        assert 0 < card.height() < initial
        assert card.mapTo(host, QPoint(0, card.height())).y() == host._bottom_toolbar_strip.y()
        anim.setCurrentTime(anim.duration())
        qtbot.waitUntil(lambda: card.height() == initial)
    finally:
        monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
        host._on_system_card_closed("hot_reload_restore")
        editor.clear()


@pytest.mark.perf
def test_long_draft_focus_paint_cost(ui_app, qtbot, monkeypatch, qapp):
    """相同主窗交替跑整块刷新和边缘刷新，时间只作记录，按子控件绘制次数判定。"""
    from statistics import median
    from time import perf_counter_ns

    from plugins.qt_frontend.utils import theme_mode
    from plugins.qt_frontend.widgets import bottom_input_area, composer_surface

    host = ui_app["chat_window"]
    editor = host.input_area
    qtbot.waitUntil(lambda: not host._initialization_in_progress and editor.isVisible(), timeout=30000)
    old_text = editor.toPlainText()
    mode = theme_mode.current_mode()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    watched = (editor.viewport(), host.current_model_btn, editor.send_btn)
    counts = dict.fromkeys(watched, 0)
    samples = {"整块": [], "边缘": []}
    paints = {key: dict.fromkeys(watched, 0) for key in samples}

    class PaintWatch(QObject):
        def eventFilter(self, a0, a1):
            if a1 is not None and a1.type() == QEvent.Type.Paint:
                counts[a0] += 1
            return False

    watch = PaintWatch()
    outline = composer_surface.update_outline
    try:
        theme_mode.set_mode("light", save=False)
        editor.setPlainText("核对长草稿的输入焦点动效和高亮范围。" * 150)
        host._apply_bottom_input_stack_style(False)
        qtbot.wait(350)
        for widget in watched:
            widget.installEventFilter(watch)
        for i in range(48):
            key = "边缘" if i % 4 in (1, 2) else "整块"
            update = outline if key == "边缘" else lambda widget, bounds, radius: widget.update()
            for module in (composer_surface, bottom_input_area):
                monkeypatch.setattr(module, "update_outline", update)
            counts = dict.fromkeys(watched, 0)
            host._apply_bottom_input_stack_style(not i % 2)
            animations = (
                host._input_card._transition,
                host._bottom_toolbar_strip._transition,
                host._input_glow_underlay._glow_anim,
            )
            for anim in animations:
                if anim is not None and anim.state():
                    anim.pause()
            for step in range(1, 7):
                start = perf_counter_ns()
                for anim in animations:
                    if anim is not None:
                        anim.setCurrentTime(round(anim.duration() * step / 6))
                qapp.processEvents()
                if i >= 4:
                    samples[key].append((perf_counter_ns() - start) / 1e6)
            if i >= 4:
                for widget in watched:
                    paints[key][widget] += counts[widget]
        for key, times in samples.items():
            p95 = sorted(times)[int(0.95 * (len(times) - 1))]
            print(
                f"{key} {len(times)} 帧，中位 {median(times):.3f} ms，P95 {p95:.3f} ms，重绘 {list(paints[key].values())}"
            )
        for widget in watched:
            assert paints["边缘"][widget] < paints["整块"][widget]
    finally:
        for widget in watched:
            widget.removeEventFilter(watch)
        editor.setPlainText(old_text)
        theme_mode.set_mode(mode, save=False)
        host._apply_bottom_input_stack_style(editor.hasFocus())
