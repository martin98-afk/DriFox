"""使用本地 Servo 验证选模页面的滚动、搜索和真实桥接。"""

import pytest

from plugins.qt_frontend.widgets.cards.settings import model_selector_card as picker
from plugins.qt_frontend.widgets.servo_view import servo_host_path


def test_snapshot(qtbot, monkeypatch):
    monkeypatch.setattr(picker, "_provider_icon_uri", lambda name: "")
    monkeypatch.setattr("plugins.conversation_engine.core.modelmeta.model_capabilities.resolve_capabilities_for_model", lambda model, provider: {"note": provider})
    card = picker.ModelSelectorCardContent()
    qtbot.addWidget(card)
    rows = [("A", ["m", " M ", "n"], False), ("B", ["m"], True)]
    for _ in range(2):
        card.set_providers_data(rows, "B", "m", {"B": "actual"})
    assert card._revision == 1
    assert card._choices == [("A", "m"), ("A", "n"), ("B", "m")]
    assert card._groups[1]["models"][0]["selected"]
    assert "actual" in card._groups[1]["models"][0]["tip"]
    card.set_providers_data(rows, "A", "n")
    assert card._revision == 2
    assert card._groups[0]["models"][1]["selected"]


@pytest.fixture
def popup(qtbot, monkeypatch):
    anchor = picker.QWidget()
    qtbot.addWidget(anchor)
    popup = picker.ModelSelectorPopup(anchor)
    qtbot.addWidget(popup)
    monkeypatch.setattr(popup, "activateWindow", lambda: None)
    monkeypatch.setattr(popup, "raise_", lambda: None)
    monkeypatch.setattr(picker.Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(picker, "_provider_icon_uri", lambda name: "")
    monkeypatch.setattr("plugins.conversation_engine.core.modelmeta.model_capabilities.resolve_capabilities_for_model", lambda *args: {})
    popup.attach_content(picker.ModelSelectorCardContent())
    return popup


@pytest.mark.parametrize("count", [3, 40])
def test_reveal_uses_final_height_once(popup, qtbot, count):
    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    card = popup.content
    card.set_providers_data([("A", [f"model-{i}" for i in range(count)], True)], "A", "model-0")
    popup.prepare_view()
    qtbot.waitUntil(lambda: card._ready, timeout=15000)
    assert not popup.isVisible() and card._sent == -1
    adjustments = []
    popup._full_anim.valueChanged.connect(adjustments.append)
    heights = []
    frames = []
    footer = []

    def capture_reveal(progress):
        heights.append(card._view.height())
        if not popup.is_closing and progress > 0:
            clip = popup.surface.mask().boundingRect()
            # 起步只露出底部几像素；在整个底栏首次可见时检查内容。
            frames.append((clip.top(), popup.geometry()))
            if not footer and popup.height() - clip.top() >= 40:
                footer.append(popup.grab().toImage())

    popup._reveal.valueChanged.connect(capture_reveal)
    reports = []
    card.heightChanged.connect(reports.append)

    def open_once():
        heights.clear()
        reports.clear()
        frames.clear()
        footer.clear()
        popup.show_at()
        qtbot.waitUntil(lambda: popup._reveal_progress == 1)
        first = footer[0]
        scale = first.devicePixelRatioF()
        colors = {
            first.pixel(x, y)
            for y in range(max(0, first.height() - round(32 * scale)), first.height() - round(4 * scale), 2)
            for x in range(round(16 * scale), first.width() - round(16 * scale), 3)
        }
        assert len(colors) > 8
        # 整个原生窗口都不能移动或缩放，分数缩放下 y 和高度分别取整会抖动。
        assert all(rect == popup.geometry() for _, rect in frames)
        assert popup.surface.mask().isEmpty()
        assert first.pixelColor(first.width() // 2, 0).alpha() == 0
        tops = [top for top, _ in frames]
        assert tops[0] > tops[-1] and tops == sorted(tops, reverse=True)
        assert reports == [popup._content_height]
        assert set(heights) == {card._view.height()}
        assert not adjustments
        assert not popup._height_timer.isActive()

    open_once()
    full = popup.height()
    popup.dismiss()
    qtbot.waitUntil(lambda: not popup.isVisible())
    assert card._view._frames_paused
    card._on_web_height(card._web_height - 22)
    assert reports == [popup._content_height]
    open_once()
    assert popup.height() == full

    # 搜索中收起后，重开必须先清空搜索再量高。
    card._view.runJavaScript("input.value='no-match';input.oninput()")
    qtbot.waitUntil(lambda: popup.height() < full)
    popup.dismiss()
    qtbot.waitUntil(lambda: not popup.isVisible())
    adjustments.clear()
    open_once()
    assert popup.height() == full


def test_dismiss_while_waiting_and_timeout(popup, monkeypatch, qtbot):
    # 用不回报高度的内容模拟页面启动失败。
    monkeypatch.setattr(picker.ModelSelectorCardContent, "showEvent", lambda self, event: None)
    popup.show_at()
    assert popup._open_timer.isActive()
    assert popup.grab().toImage().pixelColor(popup.width() // 2, popup.height() - 1).alpha() == 0
    popup.dismiss()
    assert not popup.isVisible() and not popup._open_timer.isActive()
    popup.show_at()
    popup._open_timer.start(1)
    qtbot.waitUntil(lambda: popup._reveal_progress == 1)
    assert popup.height() == popup.surface.height()


@pytest.mark.parametrize("closing", [False, True])
def test_live_popup_releases_history_clicks_and_reopens(popup, monkeypatch, qtbot, closing):
    import ast

    from PyQt5.QtWidgets import QPushButton
    from drifox_zero.loaders.live_source import Change, ReloadTransaction
    from plugins.qt_frontend import live_ui

    history = QPushButton("历史会话")
    qtbot.addWidget(history)
    history.move(700, 100)
    history.show()
    monkeypatch.setattr(picker.ModelSelectorCardContent, "showEvent", lambda self, event: None)
    popup.show_at()
    popup._open_timer.stop()
    popup._frame_timer.deleteLater()
    del popup._frame_timer, popup._frame_clock
    popup._dismissing = closing
    assert popup.isVisible() and popup._reveal_progress == 0
    node = ast.parse("def migrate_live(self, *, changes, undo): return True").body[0]
    change = Change(picker, type(popup), "migrate_live", None, node)
    with ReloadTransaction() as undo:
        live_ui.refresh([change], undo)
        undo.commit()
    assert not popup.isVisible() and not popup.is_closing
    with qtbot.waitSignal(history.clicked, timeout=500):
        qtbot.mouseClick(history, picker.Qt.LeftButton)
    timer = popup._frame_timer
    popup.show_at()
    popup._start_reveal()
    qtbot.waitUntil(lambda: popup._reveal_progress == 1)
    with ReloadTransaction() as undo:
        live_ui.refresh([change], undo)
        undo.commit()
    assert popup.isVisible() and popup._frame_timer is timer
    popup.dismiss()
    qtbot.waitUntil(lambda: not popup.isVisible())


@pytest.mark.parametrize("closing", [False, True])
def test_failed_animation_does_not_block_application(popup, monkeypatch, qtbot, closing):
    from PyQt5.QtWidgets import QPushButton

    def fail(target):
        raise RuntimeError("reveal failed")

    button = QPushButton("其他窗口")
    qtbot.addWidget(button)
    button.show()
    monkeypatch.setattr(picker.ModelSelectorCardContent, "showEvent", lambda self, event: None)
    popup.show_at()
    monkeypatch.setattr(popup, "_animate_reveal", fail)
    with pytest.raises(RuntimeError, match="reveal failed"):
        popup.dismiss() if closing else popup._start_reveal()
    assert not popup.isVisible() and not popup.is_closing
    with qtbot.waitSignal(button.clicked, timeout=500):
        qtbot.mouseClick(button, picker.Qt.LeftButton)


def test_reveal_starts_without_large_jump(popup, monkeypatch):
    monkeypatch.setattr(picker.ModelSelectorCardContent, 'showEvent', lambda self, event: None)
    popup.show_at()
    popup._start_reveal()
    # 按 60Hz 第一拍取样，不依赖 CI 调度快慢。
    popup._reveal.setCurrentTime(17)
    assert 0 < popup._reveal_progress < 0.05
    popup.dismiss()
    popup.show_at()
    popup._reveal.setCurrentTime(popup._reveal.duration())
    assert popup._reveal_progress == 1 and not popup.is_closing


@pytest.fixture
def page(qtbot, monkeypatch):
    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    monkeypatch.setattr(picker, "_provider_icon_uri", lambda name: "")
    monkeypatch.setattr("plugins.conversation_engine.core.modelmeta.model_capabilities.resolve_capabilities_for_model", lambda *args: {})
    card = picker.ModelSelectorCardContent()
    qtbot.addWidget(card)
    card.resize(940, 460)
    rows = [(p, [f"model-{i}" for i in range(40)], p == "B") for p in ["A", "B"]]
    card.set_providers_data(rows, "B", "model-13")
    card.show()
    qtbot.waitUntil(lambda: card._ready, timeout=15000)

    def js(script):
        result = []
        card._view.runJavaScript(script, result.append)
        qtbot.waitUntil(lambda: bool(result), timeout=4000)
        return result[0]

    return card, js


def test_search_and_choose(page, qtbot):
    card, js = page
    assert js("document.activeElement.id") == "search"
    assert js("visible.length") == 80
    js("window.firstRow = visible[0]; input.value='MODEL-13';input.oninput()")
    assert js("visible.length") == 2
    js("input.value='xyz';input.oninput()")
    assert js("!byId('empty').hidden && groups.every(g=>g.section.hidden)")
    js("input.value='b';input.oninput()")
    assert js("visible.length") == 40
    js("byId('clear').click()")
    assert js("visible[0] === window.firstRow")
    with qtbot.waitSignal(card.modelSelected, timeout=3000) as chosen:
        js(
            "input.value='model-13';input.oninput();"
            "for (const key of ['ArrowDown','Enter']) input.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}))"
        )
    assert chosen.args == ["B", "model-13"]
    with qtbot.waitSignal(card.editRequested, timeout=3000) as edited:
        js("groups[1].head.querySelector('.gedit').click()")
    assert edited.args == ["B"]
    assert js("!groups[1].body.hidden")
    for key, signal in [("add", card.addRequested), ("close", card.closeRequested)]:
        with qtbot.waitSignal(signal, timeout=3000):
            js(f"byId('{key}').click()")


def test_sticky_header_and_reopen(page, qtbot):
    card, js = page
    first = js("list.scrollTop")
    assert first > 0
    assert js("getComputedStyle(groups[1].head).position === 'sticky'")
    bottom = js("input.getBoundingClientRect().top")
    js("list.scrollTop=groups[0].head.offsetHeight*.7;syncHeader()")
    assert js("pinned.hidden && getComputedStyle(groups[0].head).visibility === 'visible'")
    assert js("input.getBoundingClientRect().top") == bottom
    js("groups[0].head.click()")
    assert js("visible.length") == 40
    card.hide()
    card.show()
    qtbot.waitUntil(lambda: js("list.scrollTop") == first, timeout=3000)
    assert js("visible.length") == 80


@pytest.mark.parametrize(("width", "size"), [(940, 23), (640, 16)])
def test_desktop_picker_keeps_columns(page, qtbot, width, size):
    card, js = page
    card.resize(width, 460)
    qtbot.waitUntil(lambda: js("document.body.clientWidth") == width)
    js(f"document.body.style.fontSize='{size}px'; layout()")
    assert js("document.querySelector('header .price').offsetWidth > 0")
    # 图标化后按钮不再有可见文字，标题挂在 title/aria-label 上
    assert js("groups[0].head.querySelector('.gedit').getAttribute('title') === '编辑供应商'")
    assert js("document.querySelector('label svg') !== null")
    assert js("document.querySelector('.model').scrollWidth <= list.clientWidth")
    assert js(
        "Math.abs(document.querySelector('.model .price').getBoundingClientRect().right - "
        "document.querySelector('header .price').getBoundingClientRect().right) < 2"
    )
    assert js(
        "Math.abs(document.querySelector('.name').getBoundingClientRect().top - "
        "document.querySelector('.model .price').getBoundingClientRect().top) < 5"
    )


def test_search_provider_and_model_together(page, qtbot):
    card, js = page
    js("input.value='  B  MODEL-13 ';input.oninput()")
    assert js("visible.length === 1 && active === visible[0]")
    with qtbot.waitSignal(card.modelSelected, timeout=3000) as chosen:
        js("input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    assert chosen.args == ["B", "model-13"]
    js("input.value='model-15 a';input.oninput()")
    assert js("visible.length === 1 && visible[0].group.name === 'a'")
    js("byId('clear').click()")
    assert js("visible.length === 80 && document.activeElement === input")


def test_cold_open_feedback_waits_for_content_and_cancels(popup, monkeypatch, qtbot):
    # 模拟已经开始加载但还没有首帧的网页。
    monkeypatch.setattr(picker.ModelSelectorCardContent, "showEvent", lambda self, event: None)
    popup.content._view = picker.QWidget(popup.content)
    for dismiss in (True, False):
        popup.show_at()
        assert popup._loading_hint is None
        popup._open_timer.start(1)
        qtbot.waitUntil(lambda: popup._loading_hint is not None)
        hint = popup.findChild(picker.QLabel, "pickerLoading")
        assert hint is not None and hint.isVisible() and popup._reveal_progress == 0
        assert popup.rect().contains(hint.geometry())
        if dismiss:
            popup.dismiss()
            qtbot.waitUntil(popup.isHidden)
        else:
            popup._open_timer.start(1)
            qtbot.waitUntil(lambda: popup._reveal_progress == 1)
        assert popup._loading_hint is None and not popup._open_timer.isActive()


@pytest.mark.parametrize("measured_first", [True, False])
def test_measured_picker_waits_for_painted_frame(popup, qtbot, monkeypatch, measured_first):
    """高度回报、慢帧提示可能以任意顺序到达。空帧不能揭开底栏。"""
    from PyQt5.QtGui import QImage

    class View(picker.QWidget):
        framePresented = picker.pyqtSignal()

    monkeypatch.setattr(picker.ModelSelectorCardContent, "showEvent", lambda self, event: None)
    card = popup.content
    view = card._view = View(card)
    view.resize(320, 220)
    scale = view.devicePixelRatioF()
    image = view._image = QImage(round(320 * scale), round(220 * scale), QImage.Format_ARGB32)
    image.fill(0)
    for cancel in (True, False):
        card._web_height = 0
        popup.show_at()
        if measured_first:
            card._on_web_height(220)
        popup._open_timer.start(1)
        qtbot.waitUntil(lambda: popup._loading_hint is not None or popup._reveal_progress > 0)
        assert popup._loading_hint is not None and popup._loading_hint.isVisible()
        if not measured_first:
            card._on_web_height(220)
            assert popup._open_timer.interval() == 1200
        view.framePresented.emit()
        assert popup._reveal_progress == 0 and popup._waiting_frame
        if cancel:
            qtbot.keyClick(popup, picker.Qt.Key_Escape)
            assert popup.isHidden()
            view.framePresented.emit()
            assert popup._reveal_progress == 0
        else:
            image.setPixel(image.width() // 2, image.height() - 1, 0xFFFFFFFF)
            view.framePresented.emit()
            qtbot.waitUntil(lambda: popup._reveal_progress == 1)
        assert not popup._waiting_frame and not popup._open_timer.isActive() and popup._loading_hint is None
