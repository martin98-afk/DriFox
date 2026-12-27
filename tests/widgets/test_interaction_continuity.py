"""跨卡片定位、列表筛选与键盘导航。使用项目的真实 Servo 文档。"""

import pytest

from plugins.qt_frontend.widgets.message_search import search_highlight_script
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.widgets.test_message_search import search_page  # noqa: F401
from tests.widgets.test_picker_window import page  # noqa: F401
from tests.widgets.test_provider_model_interactions import model_list  # noqa: F401

pytestmark = pytest.mark.usefixtures("qapp")


def test_search_move_between_cards_reuses_marks(search_page):  # noqa: F811
    load, js = search_page
    load("<p>a<b>bc</b> abc</p>")
    assert js(search_highlight_script("abc", -1)) is None
    js("window.firstPart=document.querySelector('mark');window.secondPart=document.querySelector('b mark')")
    assert js(search_highlight_script("abc", 0)) is not None
    assert js("firstPart.isConnected && secondPart.isConnected")
    assert js("document.querySelectorAll('mark[data-dfx-find-active]').length") == 2
    assert js(search_highlight_script("abc", -1)) is None
    assert js("firstPart.isConnected && !document.querySelector('[data-dfx-find-active]')")
    js("document.querySelector('p').prepend('abc ')")
    assert js(search_highlight_script("abc", 0)) is not None
    assert js("!firstPart.isConnected && !document.querySelector('b [data-dfx-find-active]')")
    js(search_highlight_script("", -1))
    assert js("document.querySelector('p').innerHTML") == "abc a<b>bc</b> abc"


def test_search_cache_never_shifts_matches_past_other_tools(search_page):  # noqa: F811
    load, js = search_page
    load('<div class="tool-block"><div class="result-row">abc</div></div><p>abc</p>')
    js(search_highlight_script("abc", -1))
    assert js(search_highlight_script("abc", 0)) is not None
    assert js("!!document.querySelector('p [data-dfx-find-active]')")
    assert js(search_highlight_script("abc", 0, 0)) is not None
    assert js("!!document.querySelector('.result-row [data-dfx-find-active]')")


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_picker_navigation_follows_results_without_scrolling_input(page, qtbot):  # noqa: F811
    card, js = page
    js("""window.key = key => input.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}));
          input.value='model-1';input.oninput();input.focus();key('PageDown')""")
    assert 0 < js("visible.indexOf(active)") < 20
    assert js("getComputedStyle(active.node).backgroundImage") != "none"
    assert js("getComputedStyle(active.node).animationName") == "none"
    js("key('PageUp')")
    assert js("visible.indexOf(active)") == 0
    # 屏内连续按键只更新焦点，不重复扫描所有供应商的可视范围。
    assert js("""(() => {
        const original = mountRows;
        let calls = 0;
        mountRows = () => { calls++; original(); };
        try {
            key('ArrowDown'); key('ArrowUp');
            return !calls && active === visible[0] && list.querySelectorAll('.pointed').length === 1;
        } finally { mountRows = original; }
    })()""")
    js("key('ArrowUp')")
    assert js("visible.indexOf(active)") == 299
    assert js("input.getAttribute('aria-activedescendant') === active.node.id")
    assert js("active.node.getBoundingClientRect().bottom <= list.getBoundingClientRect().bottom + 1")
    assert js("input.value") == "model-1"
    with qtbot.waitSignal(card.modelSelected, timeout=3000) as signal:
        js("key('Enter')")
    assert signal.args == ["C", "model-199"]


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_picker_keeps_bounded_reusable_rows_and_correct_selection(page):  # noqa: F811
    card, js = page
    js("""window.searchFor=q=>{input.value=q;input.oninput()};
          searchFor('model-096');window.saved=active.node;
          searchFor('model-095');searchFor('model-096')""")
    assert js("saved === active.node")
    assert js("active.node.classList.contains('pointed')")
    js("searchFor('not-listed')")
    assert js("!input.hasAttribute('aria-activedescendant') && !list.querySelector('.model')")
    providers = [(p, [f"model-{i:03}" for i in range(200)], p == "B") for p in ["A", "B", "C"]]
    card.set_providers_data(providers, "A", "model-096")
    js("searchFor('model-096')")
    assert js("active.node.getAttribute('aria-selected')") == "true"
    assert js("!!active.node.querySelector('.tick svg')")
    assert js("list.querySelectorAll('.model').length") == 3


def test_model_editor_keeps_header_and_unaffected_rows_connected(model_list):  # noqa: F811
    js = model_list
    js("""window.header=document.querySelector('.model-head');
          window.control=beta.querySelector('.switch');control.focus();
          toggle.click()""")
    assert js("header.isConnected && document.activeElement===control")
    js("document.querySelector('.model-head-name').click()")
    assert js("names()") == "alpha,beta,gamma"
    assert js("header.isConnected && header.querySelector('.model-head-name').dataset.order === 'asc'")
    js("header.querySelector('.model-head-name').click()")
    assert js("names()") == "gamma,beta,alpha"
    assert js("header.querySelector('.model-head-name').dataset.order") == "desc"
    js("window.__setModels([])")
    assert js("!document.querySelector('.model-head') && rows().length===0")
    js("window.__setModels([{name:'new',enabled:true}])")
    assert js("names()==='new' && document.querySelectorAll('.model-head').length===1")


@pytest.mark.parametrize("tree", [True, False])
def test_open_tab_hover_does_not_move_labels(qapp, qtbot, tree, monkeypatch):
    from PyQt5.QtCore import QEvent, QPoint

    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.tab_panel import TabItem

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    item = TabItem("一段很长的标题" * 8, project_initials="DF", project_color="#3283ab")
    qtbot.addWidget(item)
    item.set_tree_row(tree)
    item.set_tree_subtitle("最近一条消息" * 10, "12 分钟前")
    item.resize(232, item.height())
    item.show()
    qapp.processEvents()

    def positions():
        labels = [item._title_label]
        if tree:
            labels += [item._sub_label, item._sub_time]
        return [(label.mapTo(item, QPoint()), label.size()) for label in labels]

    original = positions()
    for _ in range(3):
        item.enterEvent(QEvent(QEvent.Enter))
        qapp.processEvents()
        assert positions() == original
        assert item._close_btn.isVisible()
        if tree:
            assert item._pin_btn.isVisible()
            assert not item._pin_btn.geometry().intersects(item._close_btn.geometry())
            item.set_pinned(True)
        item.leaveEvent(QEvent(QEvent.Leave))
        qapp.processEvents()
        assert positions() == original
        assert not item._close_btn.isVisible()
        if tree:
            assert item._pin_btn.isVisible()
            item.set_pinned(False)
    item.set_tree_row(False)
    item.set_compact(True)
    item.resize(46, item.height())
    qapp.processEvents()
    assert not item._close_btn.isVisible()
    assert abs(item._icon_widget.geometry().center().x() - item.rect().center().x()) <= 1


def test_hover_leaving_never_restyles_an_idle_close_button(qapp, qtbot):
    from unittest.mock import patch

    from PyQt5.QtCore import QEvent

    from plugins.qt_frontend.widgets.tab_panel import TabItem

    item = TabItem("常规会话")
    qtbot.addWidget(item)
    item.show()
    item.enterEvent(QEvent(QEvent.Enter))
    with patch.object(item._close_btn, "setStyleSheet") as restyle:
        item.leaveEvent(QEvent(QEvent.Leave))
        restyle.assert_not_called()
    item.set_streaming(True)
    item.enterEvent(QEvent(QEvent.Enter))
    item._close_btn.click()
    assert item._confirming_close
    assert item._close_btn.accessibleName() == "确认关闭"
    item.hide()
    assert item._close_btn.accessibleName() == "关闭会话"
    assert not item._confirming_close and not item._close_timer.isActive()
    assert item._close_btn.text() == "" and item._close_btn.width() == 20


@pytest.mark.parametrize("kind", ["tab", "plugin"])
def test_quick_hover_reversal_only_animates_remaining_distance(qtbot, monkeypatch, kind):
    from PyQt5.QtCore import QEvent

    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.tab_panel import TabItem, UIPluginRow

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    row = TabItem("工作区") if kind == "tab" else UIPluginRow("插件扩展")
    qtbot.addWidget(row)
    row.show()
    row.enterEvent(QEvent(QEvent.Enter))
    anim = row._tint_anim
    assert anim.duration() == Animations.HOVER_MS
    anim.setCurrentTime(16)
    partial = row._tint_alpha
    assert 0 < partial < anim.endValue()
    row.leaveEvent(QEvent(QEvent.Leave))
    assert anim is row._tint_anim
    assert row._tint_alpha == pytest.approx(partial)
    assert 0 < anim.duration() < Animations.HOVER_MS
    anim.setCurrentTime(anim.duration())
    assert row._tint_alpha == 0
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    row.enterEvent(QEvent(QEvent.Enter))
    assert anim.state() == anim.Stopped and row._tint_alpha > 0
    row.leaveEvent(QEvent(QEvent.Leave))
    assert row._tint_alpha == 0


def test_delayed_scroll_check_cannot_restart_a_stopped_follow(monkeypatch):
    from plugins.qt_frontend.widgets.conversation import scroll_follow_mixin as follow
    from tests.widgets.test_main_widget_scroll_anchor import _make_sticky_window

    win = _make_sticky_window()
    callbacks = []
    monkeypatch.setattr(follow.QTimer, "singleShot", lambda delay, callback: callbacks.append(callback))
    win._ensure_ab_active = True
    follow._schedule_bottom_recheck(win, 150, retries=8)
    win._ensure_ab_active = False
    bar = win.chat_scroll_area.verticalScrollBar()
    bar._max = 1456
    callbacks.pop()()
    assert bar.value() == 1000 and not win._ensure_ab_active
    assert win._bottom_recheck is None
    # 此后明确发起的置底操作仍能到达当前上界。
    win._scroll_to_bottom()
    win._do_scroll_to_bottom()
    assert bar.value() == bar.maximum()
