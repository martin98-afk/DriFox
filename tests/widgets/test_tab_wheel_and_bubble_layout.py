"""工作台连续滚轮和聊天区调宽，均在 Qt 离屏窗口内验证。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend import dependencies
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.workbench_panel import _TabScrollArea
from tests.widgets.test_picker_window import page  # noqa: F401
from tests.widgets.test_workbench_tab_drag import _make_panel
from tools.eol_guard import write_text_keep_eol


def test_discrete_wheel_retargets_and_gives_way_to_pixels(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    area = _TabScrollArea()
    qtbot.addWidget(area)
    content = QWidget()
    content.resize(1400, 30)
    area.setWidget(content)
    area.resize(360, 60)
    area.show()
    qtbot.waitExposed(area)
    bar = area.horizontalScrollBar()
    bar.setValue(350)

    def wheel(step, pixels=0):
        event = QWheelEvent(
            QPointF(),
            QPointF(),
            QPoint(pixels, 0),
            QPoint(0, step),
            Qt.NoButton,
            Qt.NoModifier,
            Qt.NoScrollPhase,
            False,
        )
        area.wheelEvent(event)
        assert event.isAccepted()

    slide = area._glide
    wheel(-120)
    slide.setCurrentTime(30)
    assert 350 < bar.value() < 470
    wheel(-120)
    assert slide.endValue() == 590
    slide.setCurrentTime(35)
    before = bar.value()
    wheel(120)
    assert slide.startValue() == bar.value() == before and slide.endValue() == before - 120
    wheel(-120, 9)
    assert not slide.state() and bar.value() == before - 9
    wheel(15)
    assert bar.value() == before - 24 and not slide.state()
    wheel(-120)
    area.hide()
    assert not slide.state()
    area.show()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    wheel(120)
    assert not slide.state() and bar.value() == before - 144


def test_plugin_tabs_keep_icon_until_asset_changes(tmp_path, qtbot, monkeypatch):
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    path = tmp_path / "icon.svg"

    def icon(color):
        write_text_keep_eol(
            path,
            f'<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14">'
            f'<rect width="14" height="14" fill="{color}"/></svg>',
        )

    icon("red")
    plugin = SimpleNamespace(icon_config={"light": path})
    manager = SimpleNamespace(get_plugin=lambda name: plugin)
    monkeypatch.setattr("plugins.extension_host.services.ui_catalog._manager", lambda: manager)
    for i in range(3):
        panel.open_card_tab(str(i), str(i), QWidget(), activate=False, plugin_name="sample")
    old = panel._tab_icons[-1]
    assert old and panel._tab_icons[-3:] == [old] * 3
    panel._rebuild_tab_bar()
    assert panel._tab_icons[-1] == old
    icon("blue")
    panel._rebuild_tab_bar()
    assert panel._tab_icons[-1] != old
    for button in panel._tab_buttons[-3:]:
        assert button._icon_label.pixmap().toImage().pixelColor(6, 6).name() == "#0000ff"


@pytest.mark.parametrize("text", ["中英文 mixed 🐾 短句", "两行标题\n第二行说明"])
def test_short_bubble_reuses_only_unwrapped_geometry(qapp, qtbot, monkeypatch, text):
    bubble = PlainTextViewer(initial_cap=740)
    qtbot.addWidget(bubble)
    bubble.show()
    qapp.processEvents()
    bubble.set_text(text)
    size = bubble.size()
    calls = []
    original = bubble._measure_document

    def counted():
        calls.append(True)
        return original()

    monkeypatch.setattr(bubble, "_measure_document", counted)
    for width in (740, 670, 390, 580):
        bubble.set_width_cap(width)
        assert bubble.size() == size
    assert not calls
    bubble.set_width_cap(90)
    assert calls and bubble.width() <= 90 and bubble.height() > size.height()
    bubble.set_width_cap(740)
    assert bubble.size() == size
    bubble.text_edit.setStyleSheet("QTextEdit {font-size: 24px}")
    bubble.update_height()
    assert bubble.width() > size.width()
    bubble.append_chunk("更多正文" * 50)
    bubble.finish_streaming()
    assert bubble.height() > size.height()
    bubble.set_text("新消息")
    assert bubble.width() < 250


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_filter_does_not_measure_all_groups_or_lose_the_first_row(page):  # noqa: F811
    _, js = page
    assert js("""(() => {
        const original = Element.prototype.getBoundingClientRect;
        let reads = 0;
        Element.prototype.getBoundingClientRect = function() {
            if (this.classList.contains('rows')) reads++;
            return original.call(this);
        };
        try {
            for (const q of ['model-19', 'model-197', 'model-', '']) {
                input.value=q;
                input.oninput();
                if (list.scrollTop || !visible[0].node || byId('count').classList.contains('filtered') !== !!q)
                    return false;
                if (q && (active !== visible[0] || input.getAttribute('aria-activedescendant') !== active.node.id))
                    return false;
            }
            return reads === 0 && list.querySelectorAll('.model').length < 30;
        } finally { Element.prototype.getBoundingClientRect = original; }
    })()""")


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_compact_picker_keeps_count_and_model_suffix(page, qtbot):  # noqa: F811
    card, js = page
    js("input.value='model-1'; input.oninput()")
    for width in (420, 318):
        card.resize(width, 450)
        # Servo 的窗口尺寸先改变，resize 事件随后才应用对应的布局。
        qtbot.waitUntil(lambda: js("document.body.clientWidth") == width)
        qtbot.waitUntil(lambda: js("document.body.classList.contains('compact')") == (width == 318))
        qtbot.waitUntil(lambda: js("document.body.classList.contains('tight')"))
        assert js("""(() => {
            const name = visible[0].node.querySelector('.text');
            const title = byId('title');
            return name.textContent === 'model-100' && name.scrollWidth <= name.clientWidth
                && title.scrollWidth <= title.clientWidth && byId('count').textContent === '300'
                && Array.from(document.querySelectorAll('header .price')).every(el => el.offsetWidth > 0);
        })()""")
    assert js("""(() => {
        const name = visible[0].node.querySelector('.text');
        name.textContent = 'model-with-a-very-long-name-and-version-12345';
        name.dispatchEvent(new MouseEvent('mouseover', {bubbles:true}));
        return !tip.hidden && tip.textContent === name.textContent;
    })()""")


def test_member_strip_diagonal_wheel_and_keyboard_takeover(qtbot, monkeypatch):
    from PyQt5.QtCore import QSize

    from plugins.qt_frontend.widgets.team_member_tray import Member, _MemberListModel, _MemberListView

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    view = _MemberListView()
    qtbot.addWidget(view)
    view.setGridSize(QSize(96, 42))
    model = _MemberListModel(view)
    model.set_members(tuple(Member(str(i), "build", str(i), "idle") for i in range(20)), "0")
    view.setModel(model)
    view.resize(320, 70)
    view.show()
    qtbot.waitExposed(view)
    bar = view.horizontalScrollBar()
    assert bar is not None
    qtbot.waitUntil(lambda: bar.maximum() > 500)

    def wheel(pixels=QPoint()):
        event = QWheelEvent(
            QPointF(),
            QPointF(),
            pixels,
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        view.wheelEvent(event)
        assert event.isAccepted()

    wheel(QPoint(1, -28))
    assert bar.value() == 28 and not view._glide.state()
    wheel()
    slide = view._glide
    assert slide.endValue() == 124
    slide.setCurrentTime(30)
    assert 28 < bar.value() < 124
    bar.setValue(450)
    assert bar.value() == 450 and not slide.state()
    wheel()
    view.reveal_member(0)
    assert bar.value() == 0 and not slide.state()
    wheel()
    view.hide()
    assert not slide.state()
