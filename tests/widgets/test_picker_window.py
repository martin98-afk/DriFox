"""真实 Servo 选模，覆盖长列表、滚动、切换参数与减少动效。"""

import pytest
from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.cards.settings import model_selector_card as picker
from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


@pytest.fixture
def page(qtbot, monkeypatch):
    monkeypatch.setattr(
        "plugins.conversation_engine.core.modelmeta.model_capabilities.resolve_capabilities_for_model",
        lambda *args: {"supports_vision": True},
    )
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    card = picker.ModelSelectorCardContent()
    qtbot.addWidget(card)
    card.resize(562, 450)
    rows = [(p, [f"model-{i:03}" for i in range(200)], p == "B") for p in ["A", "B", "C"]]
    card.set_providers_data(rows, "B", "model-166")
    card.show()
    qtbot.waitUntil(lambda: card._ready and card._web_height > 0, timeout=10000)

    def js(script):
        result = []
        card._view.runJavaScript(script, result.append)
        qtbot.waitUntil(lambda: bool(result), timeout=5000)
        return result[0]

    yield card, js
    card.hide()
    card._release()


def test_scroll_and_keyboard_use_same_rows(page, qtbot):
    card, js = page
    assert js("visible.length") == 600
    assert js("document.querySelector('[aria-selected=true]').id") == "row-366"
    before = js("list.scrollTop")
    for _ in range(4):
        pos = QPointF(180, 160)
        event = QWheelEvent(pos, pos, QPoint(0, -180), QPoint(), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
        QApplication.sendEvent(card._view, event)
        qtbot.wait(30)
    qtbot.waitUntil(lambda: js("list.scrollTop") > before + 400)
    assert js("document.elementFromPoint(130,180).closest('.model')!==null")
    assert js("list.querySelectorAll('.model').length") < 80
    js("list.scrollTop=list.scrollHeight")
    qtbot.waitUntil(lambda: js("!!byId('row-599')"))
    assert js("byId('row-599').getBoundingClientRect().bottom <= list.getBoundingClientRect().bottom")
    with qtbot.waitSignal(card.modelSelected, timeout=3000) as signal:
        js("byId('row-599').click()")
    assert signal.args == ["C", "model-199"]
    js("input.value='model-099';input.oninput()")
    assert js("visible.length") == 3
    with qtbot.waitSignal(card.modelSelected, timeout=3000) as signal:
        js("""for (const key of ['ArrowUp','Enter'])
              input.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}))""")
    assert signal.args == ["C", "model-099"]


def test_param_keys_and_instant_return(page, qtbot):
    card, js = page
    js("input.value='model-1';input.oninput()")
    card.show_params("B", {"温度": 0.6}, "model-166")
    assert js("!ppage.hidden && !ppage.classList.contains('enter')")
    js("""pbody.querySelector('input').focus();
          document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true}))""")
    assert js("ppage.contains(document.activeElement)")
    with qtbot.waitSignal(card.paramsApplied, timeout=3000):
        js("""const field = pbody.querySelector('input');
              field.value='0.8'; field.dispatchEvent(new Event('input'));
              field.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))""")
    qtbot.waitUntil(lambda: not card.showing_params)
    assert js("ppage.hidden && document.activeElement===input && input.value==='model-1'")


def test_escape_menu_then_return_and_reverse_transition(page, qtbot, monkeypatch):
    card, js = page
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card.refresh_style()
    config = {"上下文长度": 200000, "温度": 0.6}
    card.show_params("B", config, "model-166")
    qtbot.waitUntil(lambda: js("!ppage.hidden && !ppage.classList.contains('enter')"))
    js("pbody.querySelector('.pcaret').click()")
    assert js("!!pbody.querySelector('.pmenu:not([hidden])')")
    qtbot.keyClick(card._view, Qt.Key_Escape)
    qtbot.waitUntil(lambda: js("!pbody.querySelector('.pmenu:not([hidden])')"))
    assert card.showing_params and js("document.activeElement.classList.contains('pcaret')")
    qtbot.keyClick(card._view, Qt.Key_Escape)
    qtbot.waitUntil(lambda: not card.showing_params)
    card.show_params("C", config, "model-042")
    qtbot.wait(260)
    assert js("!ppage.hidden && psub.textContent.includes('model-042')")
    card.hide()
    card.show()
    qtbot.waitUntil(lambda: js("ppage.hidden && !document.body.classList.contains('in-params')"))
    assert not card.showing_params


def test_list_visible_until_parameter_frame_arrives(page, qtbot, monkeypatch):
    card, js = page
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card.refresh_style()
    # 故意不交付下一帧，验证切入参数页不依赖另一个动画回调。
    js("window.realFrame=window.requestAnimationFrame; window.requestAnimationFrame=()=>0")
    try:
        card.show_params("B", {"温度": 0.6}, "model-166")
        qtbot.waitUntil(lambda: js("!ppage.hidden"))
        qtbot.wait(220)
        assert js("getComputedStyle(list).opacity==='1'")
        assert js("list.querySelectorAll('.model').length>0")
        assert js("!ppage.classList.contains('enter')")
    finally:
        js("window.requestAnimationFrame=window.realFrame")


def test_slider_updates_track_and_saved_value(page, qtbot):
    card, js = page
    card.show_params("B", {"温度": 0.6}, "model-166")
    qtbot.waitUntil(lambda: js("!!pbody.querySelector('.pslider')"))
    x, y = js("""(() => {
        const rect = pbody.querySelector('input[type=range]').getBoundingClientRect();
        return [rect.left+rect.width*.8, rect.top+rect.height/2];
    })()""")
    with qtbot.waitSignal(card.paramsApplied, timeout=3000) as signal:
        qtbot.mouseClick(card._view, Qt.LeftButton, pos=QPoint(round(x), round(y)))
    fraction, value = js("""[parseFloat(pbody.querySelector('.ptrack').style.getPropertyValue('--value')),
                             Number(pbody.querySelector('.prange b').textContent)]""")
    assert 74 < fraction < 86
    assert value == pytest.approx(signal.args[0]["温度"], abs=0.005)


def test_filter_roundtrip_reuses_rows_and_resets_selection(page, qtbot):
    card, js = page
    js("""
        window.beforeRow = selected.node;
        window.setQuery = text => { input.value = text; input.oninput(); };
        setQuery('model-166');
    """)
    assert js("visible.length === 3 && active.node.classList.contains('pointed')")
    js("setQuery('nothing');")
    assert js("!beforeRow.isConnected && !input.hasAttribute('aria-activedescendant')")
    card.set_providers_data([(p, [f"model-{i:03}" for i in range(200)], p == "B") for p in "ABC"], "B", "model-165")
    js("setQuery('model-16'); point(visible[16])")
    assert js("byId('row-366') === beforeRow && !beforeRow.querySelector('.tick svg')")
    assert js("byId('row-365').getAttribute('aria-selected') === 'true'")
    with qtbot.waitSignal(card.modelSelected) as signal:
        js("beforeRow.click()")
    assert signal.args == ["B", "model-166"]
    js("setQuery(''); list.scrollTop=list.scrollHeight")
    qtbot.waitUntil(lambda: js("!!byId('row-599')"))
    assert js("list.querySelectorAll('.model').length < 80")


def test_small_scroll_uses_buffer_and_far_jumps_keep_limits(page):
    _, js = page
    assert js("""(() => {
        const observer = new MutationObserver(() => {});
        observer.observe(list,{childList:true,subtree:true});
        const step = selected.node.getBoundingClientRect().height;
        list.scrollTop += step * 2;
        list.onscroll();
        const unchanged = !observer.takeRecords().some(record => record.target.className === 'rows');
        observer.disconnect();
        return unchanged;
    })()""")
    assert js("""(() => {
        for (const n of [0, 149, 311, 502, 32, 599]) {
            point(visible[n]);
            const box = active.node.getBoundingClientRect();
            const area = list.getBoundingClientRect();
            if (box.top < area.top - 1 || box.bottom > area.bottom + 1 ||
                list.querySelectorAll('.model').length > 44 || recentRows.size > 96 ||
                list.querySelectorAll('.pointed').length !== 1) return false;
        }
        return true;
    })()""")


def test_picker_scroll_keeps_row_creation_close_to_distance(page):
    _, js = page
    burst = js("""(() => {
        input.value = 'model-';
        input.oninput();
        const observer = new MutationObserver(() => {});
        observer.observe(list,{childList:true,subtree:true});
        const height = visible[0].node.getBoundingClientRect().height;
        let most = 0;
        for (let step=0; step<18; step++) {
            list.scrollTop += height * 4;
            list.onscroll();
            const added = observer.takeRecords().reduce((n, m) =>
                n + (m.target.className === 'rows' ? m.addedNodes.length : 0), 0);
            most = Math.max(added, most);
        }
        observer.disconnect();
        return most;
    })()""")
    # 允许非整数行高产生一行舍入差，不把两次滚动的建行工作挤到同一帧。
    assert 0 < burst <= 5


def test_repeated_filter_and_fold_keep_matches_and_keyboard_hint(page):
    _, js = page
    assert js("""(() => {
        input.value = 'model-16';
        input.oninput();
        const matches = groups.map(g => g.matches);
        const first = active.node;
        const hint = first.querySelector('.info');
        const noMotion = getComputedStyle(hint).animationName === 'none';
        const height = first.offsetHeight;
        point(visible[1]);
        const stable = first.offsetHeight === height && !first.classList.contains('pointed');
        fold(groups[1]);
        if (visible.length !== 20 || active) return false;
        input.oninput();
        return noMotion && stable && groups.every((g, i) => g.matches === matches[i])
            && active.node === first && visible.length === 30 && list.querySelectorAll('.pointed').length === 1;
    })()""")


def test_fold_pinned_provider_and_return_to_reading_position(page):
    _, js = page
    assert js("""(() => {
        point(visible[335]);
        const group = groups[1], area = list.getBoundingClientRect();
        const top = () => group.head.getBoundingClientRect().top - area.top;
        const before = list.scrollTop;
        if (Math.abs(top()) > 1 || before < 1000) return false;
        group.head.click();
        return group.body.hidden && Math.abs(top()) <= 1 &&
            !active && !input.hasAttribute('aria-activedescendant') &&
            group.head.getAttribute('aria-expanded') === 'false' &&
            groups[2].rows[0].node?.isConnected && visible.length === 400;
    })()""")
    # 浮层仍在原分组时反向展开，回到阅读行。滚动到别处后不再跳回旧位置。
    assert js("""(() => {
        const group = groups[1];
        group.head.click();
        const row = visible[335].node?.getBoundingClientRect();
        const area = list.getBoundingClientRect();
        if (!row || row.bottom > area.bottom+1 || row.top < area.top+group.head.offsetHeight-1) return false;
        group.head.click();
        list.scrollTop -= 90;
        list.onscroll();
        const before = list.scrollTop;
        group.head.click();
        return list.scrollTop === before && !group.body.hidden && visible.length === 600;
    })()""")


def test_picker_refining_same_results_does_not_repeat_layout(page, qtbot):
    card, js = page
    result = js("""(() => {
        const search = q => { input.value = q; input.oninput(); };
        search('m');
        const first = active.node, hits = visible;
        const report = reportHeight, mount = mountRows;
        let reports = 0, mounts = 0;
        reportHeight = () => { reports++; report(); };
        mountRows = (...args) => { mounts++; mount(...args); };
        try {
            for (const q of ['mo', 'mod', 'model', 'MODEL-', 'model']) search(q);
        } finally { reportHeight = report; mountRows = mount; }
        return [reports, mounts, first === active.node, visible === hits, visible.length];
    })()""")
    assert result == [0, 0, True, True, 600]
    assert js("""(() => {
        point(visible[414]);
        input.value='model-'; input.oninput();
        return active===visible[0] && active.node?.isConnected && list.scrollTop===0;
    })()""")
    # 相同条数也可能是完全不同的结果，切换查询必须重新挂载。
    assert js("""(() => {
        input.value='model-166'; input.oninput();
        const before = active.node;
        input.value='model-167'; input.oninput();
        return !before.isConnected && visible.length===3 && active.node.id==='row-167';
    })()""")
    with qtbot.waitSignal(card.modelSelected, timeout=3000) as signal:
        js("input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    assert signal.args == ["A", "model-167"]


def test_empty_catalog_after_filter_clears_height_and_selection(page, qtbot):
    card, js = page
    assert js("input.value='model'; input.oninput(); !!active")
    before = card._web_height
    card.set_providers_data([], "", "")
    qtbot.waitUntil(lambda: js("groups.length===0 && visible.length===0 && !active"))
    qtbot.waitUntil(lambda: card._web_height < before, timeout=3000)
    assert js("!input.hasAttribute('aria-activedescendant') && !byId('empty').hidden")


def test_sticky_hover_keeps_solid_surface(page, qtbot):
    from PyQt5.QtCore import QEvent
    from PyQt5.QtGui import QMouseEvent

    card, js = page
    x, y, paper = js("""(() => {
        point(visible[335]);
        const box = groups[1].head.getBoundingClientRect();
        return [box.left + 50, box.top + box.height / 2, getComputedStyle(groups[1].head).backgroundColor];
    })()""")
    # 通过离屏 Qt 把悬停事件送进 Servo，不移动系统指针。
    pos = QPointF(x, y)
    QApplication.sendEvent(card._view, QMouseEvent(QEvent.MouseMove, pos, pos, Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    qtbot.waitUntil(lambda: js("groups[1].head.matches(':hover')"))
    assert js("getComputedStyle(groups[1].head).backgroundColor") == paper
    assert js("getComputedStyle(groups[1].head).backgroundImage !== 'none'")


def test_compact_price_spacing_and_alignment(page, qtbot):
    card, js = page
    card.resize(375, 450)
    qtbot.waitUntil(lambda: js("document.body.clientWidth === 375 && document.body.classList.contains('compact')"))
    assert js("""(() => {
        const labels = document.querySelectorAll('header .price');
        const costs = selected.node.querySelectorAll('.price');
        return labels.length === 3 && Array.from(labels).every((label, i) => {
            const box = label.getBoundingClientRect();
            const price = costs[i].getBoundingClientRect();
            return box.width >= 41 && Math.abs(box.right - price.right) < 1;
        });
    })()""")
