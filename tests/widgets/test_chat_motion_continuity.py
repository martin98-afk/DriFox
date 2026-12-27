"""交互快路径的内容、时序和中间帧。"""

from PyQt5.QtGui import QIcon

from plugins.qt_frontend.utils.design_tokens import Animations


def test_stream_skips_closed_fences_and_hides_split_chart(qapp, monkeypatch):
    from plugins.qt_frontend.widgets import card_render_core as core
    from tests.widgets.test_v2_stream_reveal_slice import _make_viewer

    monkeypatch.setenv("DRIFOX_STREAM_SCAN_BLOCK", "0")
    scanned = []
    scan = core._scan_chart_fences

    def track(text):
        scanned.append(len(text))
        return scan(text)

    monkeypatch.setattr(core, "_scan_chart_fences", track)
    chunk = "一段正常回复。" * 12 + "\n\n```python\nprint(42)\n```\n\n"
    block = {"type": "text", "text": chunk * 8}
    viewer = _make_viewer(monkeypatch, [block])
    viewer._perform_update_v2()
    for _ in range(24):
        block["text"] += chunk
        viewer._perform_update_v2()
    assert viewer._v2_live_formalized_len == len(block["text"])
    assert viewer._v2_live_sent == block["text"]
    assert sum(scanned) < len(block["text"]) * 4
    safe = block["text"]
    for part in ("``", "`ech", "arts\n", "private-chart-data\n\n"):
        block["text"] += part
        viewer._perform_update_v2()
        assert "private-chart-data" not in viewer._v2_live_sent
    assert viewer._v2_live_sent == safe
    block["text"] += "```\n\n" + chunk
    viewer._perform_update_v2()
    assert viewer._v2_live_sent == block["text"]

    # 同长度前缀改写，旧切点不得绕过新的开栏。
    block["text"] = "```mermaid\n" + "旧" * len(safe)
    viewer._perform_update_v2()
    assert viewer._v2_live_sent == ""


def test_footer_hover_can_reverse_without_intermediate_flash(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.message_footer import FooterActions

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    actions = FooterActions(None)
    qtbot.addWidget(actions)
    button = actions.add_button(QIcon(), "复制")
    actions.show()
    button._hover_to(1.0)
    assert button._fade is not None
    button._fade.setCurrentTime(40)
    start = button._hover
    frames = []
    button._fade.valueChanged.connect(frames.append)
    button._hover_to(0.0)
    assert 0 < start < 1 and all(abs(frame - start) < 0.001 for frame in frames)
    button._fade.setCurrentTime(30)
    assert 0 < button._hover < start
    actions.hide()
    assert button._hover == 0 and not button._fade.state()
    actions.show()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    button._hover_to(1.0)
    assert button._hover == 1 and not button._fade.state()


def test_glow_redundant_request_keeps_time_and_hide_settles(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.bottom_input_area import InputGlowUnderlay

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    glow = InputGlowUnderlay()
    qtbot.addWidget(glow)
    glow.show()
    glow.animate_glow_to(0, 0, 40, 4)
    assert glow._glow_anim is not None
    glow._glow_anim.setCurrentTime(60)
    midpoint = glow._ambient_alpha
    assert 0 < midpoint < 40
    glow.animate_glow_to(0, 0, 40, 4)
    assert glow._glow_anim.currentTime() == 60 and glow._ambient_alpha == midpoint
    glow.animate_glow_to(0, 0, 0, 0)
    assert glow._ambient_alpha == midpoint
    glow.hide()
    assert not glow._glow_anim.state() and glow._ambient_alpha == 0


def test_new_message_reuses_existing_fade_and_releases_dropped_card(qapp, monkeypatch):
    import gc
    import weakref

    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.utils.design_tokens import fade_in_widget

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    card = QWidget()
    fade_in_widget(card)
    initial = card.graphicsEffect()
    host._fade_in_new_card(card)
    assert card.graphicsEffect() is initial
    other = QWidget()
    host._fade_in_new_card(other)
    ref = weakref.ref(other)
    del other
    gc.collect()
    assert ref() is None
