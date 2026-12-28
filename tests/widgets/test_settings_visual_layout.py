"""设置页真实 Servo 排版与键盘交互，使用合成配置，避免写用户设置。"""

import json
import sys

import pytest

from plugins.qt_frontend.widgets.cards.settings.web_settings_page import _document
from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path


@pytest.fixture
def settings_dom(qtbot):
    if servo_host_path() is None:
        pytest.skip("需要 drifox-servo-host")
    options = [{"label": f"选项 {i}", "value": str(i)} for i in range(6)]
    rows = [
        {"type": "switch", "key": "flag", "title": "开关"},
        {"type": "select", "key": "mode", "title": "模式", "options": options},
        {"type": "swatch", "key": "theme", "title": "主题", "options": options},
    ]
    state = {"sections": [{"rows": rows}], "values": {"mode": "0", "theme": "1"}}
    view = ServoView()
    qtbot.addWidget(view)
    view.resize(950, 620)
    view.show()
    script = "Object.assign(state, " + json.dumps(state) + "); render();"
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml(_document(state, extra_script=script, auto_connect=False))

    def js(code):
        response = []
        view.runJavaScript(code, response.append)
        qtbot.waitUntil(lambda: bool(response), timeout=5000)
        return response[0]

    qtbot.waitUntil(lambda: js("document.querySelectorAll('.swatch').length") == 6)
    yield view, js
    view.close()


@pytest.mark.skipif(sys.platform != "darwin", reason="只在 macOS 开启设置页映射短暂保留")
def test_hidden_page_releases_mapping_and_restores_selection(settings_dom, qtbot):
    view, js = settings_dom
    js("document.querySelector('.switch').click()")
    qtbot.waitUntil(lambda: view._frame_capacity > 0 and not view._image.isNull())
    mapping = view._frame_mapping
    generation = view._frame_generation
    view.hide()
    assert view._frames_paused and view._frame_capacity == 0
    assert mapping.closed and view._frame_file is None
    view.show()
    qtbot.waitUntil(lambda: view._image_generation == view._frame_generation > generation)
    assert view._frame_mapping is not mapping
    assert js("state.values.flag")


def test_collapsed_viewport_does_not_publish_wrapped_height(settings_dom, qtbot):
    view, js = settings_dom
    js("window.heights = []; bridge = {reportHeight: h => window.heights.push(h)}; window.__reportHeightNow()")
    assert js("window.heights.length") == 1
    view.resize(1, 1)
    qtbot.waitUntil(lambda: js("window.innerWidth") == 1)
    js("window.__reportHeightNow()")
    assert js("window.heights.length") == 1
    view.resize(600, 620)
    qtbot.waitUntil(lambda: js("window.innerWidth") == 600)
    js("window.__reportHeightNow()")
    assert js("window.heights.length") >= 2


def test_theme_grid_and_grouped_rows_reflow(settings_dom, qtbot):
    view, js = settings_dom
    assert js("document.querySelector('.group-next').nextElementSibling.classList.contains('group-prev')")
    assert js("document.querySelector('.switch').getBoundingClientRect().width") == 38
    for width, lines in [(950, 1), (600, 2), (350, 3), (950, 1)]:
        view.resize(width, 620)
        qtbot.waitUntil(
            lambda: js("new Set(Array.from(document.querySelectorAll('.swatch'),s=>s.offsetTop)).size") == lines
        )
        assert js("document.body.scrollWidth <= window.innerWidth + 1")
    assert js("state.values.theme") == "1"


def test_setting_reveal_survives_rebuild_without_reusing_removed_rows(settings_dom):
    _, js = settings_dom
    assert js("""(() => {
        const key = 'plugin["选项"]';
        const rows = state.sections[0].rows;
        rows[0].key = key;
        render();
        if (!window.__revealSetting(key, false)) return false;
        const old = document.querySelector('.search-target');
        render();
        const active = document.querySelector('.search-target');
        if (active === old || active?.dataset.setting !== key) return false;
        window.__revealSetting('mode', false);
        if (active.classList.contains('search-target')) return false;
        const [removed] = rows.splice(1, 1);
        render();
        rows.push(removed);
        render();
        return !document.querySelector('.search-target') && window.__revealSetting('absent', false) === null;
    })()""")


def test_dropdown_keyboard_and_anchor(settings_dom, qtbot):
    view, js = settings_dom
    view.resize(350, 620)
    qtbot.waitUntil(lambda: js("window.innerWidth") == 350)
    js("document.querySelector('.select').click()")
    assert js("!document.querySelector('.menu').hidden")
    assert js("""(() => {
        const rect = document.querySelector('.menu').getBoundingClientRect();
        const btn = document.querySelector('.select').getBoundingClientRect();
        return rect.left >= 0 && rect.right <= innerWidth && Math.abs(rect.top - btn.bottom - 6) < 2;
    })()""")
    for key in ["End", "Enter"]:
        js(f"document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {{key: '{key}'}}))")
    assert js("state.values.mode") == "5"
    assert js("document.querySelector('.menu').hidden")
    js("document.querySelector('.select').click()")
    for key in ["Home", "Escape"]:
        js(f"document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {{key: '{key}'}}))")
    assert js("state.values.mode") == "5"
    assert js("document.activeElement === document.querySelector('.select')")


def test_long_dropdown_visible_rows_follow_keyboard_and_value(settings_dom):
    _, js = settings_dom
    js("""
        window.choices = Array.from({length:1000}, (_,i)=>({label:'候选 '+i, value:i}));
        window.wrap = makeSelect({key:'long-menu',local:true,options:choices}, 0, '');
        document.getElementById('root').prepend(wrap);
        window.btn = wrap.querySelector('button');
        window.menu = wrap.querySelector('ul');
        window.keys = key => document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}));
        window.inMenu = () => {
            const a = document.activeElement.getBoundingClientRect(), b = menu.getBoundingClientRect();
            return a.top>=b.top && a.bottom<=b.bottom+1;
        };
        window.__setValue('long-menu', 876);
    """)
    assert js("btn.title==='候选 876' && !menu.childElementCount")
    js("btn.click()")
    assert js("inMenu() && document.activeElement.dataset.value==='876'")
    assert js("""(() => {
        const height = document.activeElement.offsetHeight;
        return menu.scrollTop % height === 0 && (menu.clientHeight - 10) % height === 0;
    })()""")
    assert js("document.activeElement.getAttribute('aria-selected')==='true' && menu.children.length < 48")
    js("keys('PageDown')")
    assert js("inMenu() && Number(document.activeElement.dataset.value)>876")
    js("keys('End')")
    assert js("inMenu() && document.activeElement.dataset.value==='999'")
    js("keys('ArrowDown')")
    assert js("inMenu() && document.activeElement.dataset.value==='0'")
    js("keys('ArrowUp');keys('Enter')")
    assert js("menu.hidden && document.activeElement===btn && state.values['long-menu']===999")
    js("btn.click();keys('Home');keys('PageDown');keys('Escape')")
    assert js("menu.hidden && btn.title==='候选 999' && !__menuOpenRepositioners.size")


def test_font_menu_scroll_and_external_update(settings_dom, qtbot):
    _, js = settings_dom
    js("""
        window.wrap = makeSelect({key:'font-list',font:true,local:true,options:
            Array.from({length:300},(_,i)=>({label:'字体 '+i, value:'Font '+i}))}, 'Font 0', '');
        document.getElementById('root').prepend(wrap);
        window.menu = wrap.querySelector('ul');
        window.btn = wrap.querySelector('button');
        window.__setValue('font-list','Font 8');
        btn.click();
    """)
    assert js("btn.style.fontFamily.includes('Font 8') && document.activeElement.textContent==='字体 8'")
    js("menu.scrollTop=menu.scrollHeight")
    qtbot.waitUntil(lambda: js("!!menu.querySelector('[data-value=\"Font 299\"]')"))
    assert js("menu.querySelectorAll('li').length < 48 && menu.contains(document.activeElement)")
    js("menu.querySelector('[data-value=\"Font 299\"]').click()")
    assert js("menu.hidden && btn.title==='字体 299' && btn.style.fontFamily.includes('Font 299')")
    js("window.__setValue('font-list','Font 4');btn.click()")
    assert js("document.activeElement.dataset.value==='Font 4' && !menu.scrollTop")
    js("render()")
    assert js("!__activeDropdownCloser && !__menuOpenRepositioners.size")


def test_choice_focus_commit_and_rollback(settings_dom, qtbot):
    view, js = settings_dom
    view.resize(600, 620)
    qtbot.waitUntil(lambda: js("window.innerWidth") == 600)
    assert js("""(() => {
        const keys = (node,key) => node.dispatchEvent(new KeyboardEvent('keydown', {key, bubbles:true}));
        const items = document.querySelectorAll('.swatch');
        items[1].focus();
        keys(items[1], 'ArrowDown');
        if (document.activeElement !== items[4] || state.values.theme !== '1') return false;
        if (items[4].tabIndex !== 0 || items[1].tabIndex !== -1) return false;
        items[4].blur();
        if (items[1].tabIndex !== 0 || items[4].tabIndex !== -1) return false;
        items[1].focus();
        keys(items[1], 'ArrowDown');
        keys(items[4], 'Enter');
        if (state.values.theme !== '4' || items[4].tabIndex !== 0 || items[1].tabIndex !== -1) return false;
        window.__setValue('theme','2');
        return items[2].tabIndex === 0 && items[4].tabIndex === -1
            && items[2].getAttribute('aria-checked') === 'true'
            && document.querySelectorAll('.swatch[tabindex="0"]').length === 1;
    })()""")
    assert js("""(() => {
        const key = e => new KeyboardEvent('keydown', {key:e,bubbles:true,cancelable:true});
        const list = makeRadioGroup({key:'opt',options:[{value:'a',input:{key:'text'}},{value:'b'}]},'');
        document.body.append(list);
        list.firstChild.click();
        const field = list.querySelector('input');
        field.focus();
        return field.dispatchEvent(key(' ')) && field.dispatchEvent(key('ArrowRight'))
            && document.activeElement === field && state.values.opt === 'a';
    })()""")
