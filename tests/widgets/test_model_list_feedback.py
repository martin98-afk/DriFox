"""模型管理的批量操作、表头键盘反馈及窄窗口几何。"""

import pytest

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.settings.web_settings_page import _theme_css
from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path
from tests.widgets.test_provider_model_interactions import model_list  # noqa: F401


def test_sort_and_select_using_keyboard(model_list):  # noqa: F811
    js = model_list
    js("""
        window.sorter = document.querySelector('.model-head-name');
        window.allCheck = document.querySelector('.model-head-check');
        window.press = (target,key) => {
            target.focus();
            target.dispatchEvent(new KeyboardEvent('keydown', {key, bubbles:true, cancelable:true}));
        };
        press(sorter,'Enter');
    """)
    assert js("names()") == "alpha,beta,gamma"
    assert js("document.activeElement===sorter && sorter.getAttribute('aria-label').includes('升序')")
    js("press(sorter,' ')")
    assert js("names()") == "gamma,beta,alpha"
    assert js("sorter.getAttribute('aria-label').includes('降序')")
    js("press(beta.querySelector('.model-check'),' ')")
    assert js("allCheck.getAttribute('aria-checked')") == "mixed"
    assert js("beta.querySelector('.model-check').getAttribute('aria-checked')") == "true"
    js("press(allCheck,' ')")
    assert js("document.querySelector('.models-batch-count').textContent") == "已选 3 项"
    js("press(allCheck,'Enter')")
    assert js("allCheck.getAttribute('aria-checked')") == "false"
    assert js("document.querySelector('.models-batch-bar').hidden")
    assert js("!document.querySelector('.switch[aria-checked=false]')")


def test_sort_keeps_focus_on_reordered_switch(model_list):  # noqa: F811
    js = model_list
    js("""
        window.kept = rows()[1].querySelector('.switch');
        kept.focus();
        document.querySelector('.model-head-name').click();
    """)
    assert js("names()") == "alpha,beta,gamma"
    assert js("document.activeElement===kept && kept === rows()[0].querySelector('.switch')")


def test_shift_range_and_filter_keep_selection_local(model_list):  # noqa: F811
    js = model_list
    js("""
        beta.click();
        rows()[2].dispatchEvent(new MouseEvent('click',{bubbles:true,shiftKey:true}));
    """)
    assert js("document.querySelector('.models-batch-count').textContent") == "已选 3 项"
    js("toggle.click()")
    assert js("document.querySelector('.models-batch-bar').hidden")
    js("beta.click(); beta.querySelector('.switch').click()")
    assert js("document.querySelector('.models-batch-bar').hidden")
    assert js("names()") == "alpha,gamma"
    js("toggle.click()")
    assert js("!document.querySelector('.model-row[data-selected=true]')")


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
@pytest.mark.parametrize("width", [360, 490, 790])
def test_model_selection_does_not_move_rows(qtbot, width):
    import json

    from plugins.qt_frontend.widgets.cards.settings.web_settings_page import _document

    row = {
        "type": "models",
        "key": "pe_models",
        "add_action": "add",
        "batch_actions": [{"label": label} for label in ("启用所选", "停用所选", "删除所选")],
        "items": [{"name": "模型-很长的名称-🦊" * 8, "enabled": True, "meta": "128K 上下文 · 8K 输出"}],
    }
    state = {"sections": [{"rows": [row]}], "values": {}}
    view = ServoView()
    qtbot.addWidget(view)
    view.resize(width, 420)
    view.show()
    script = "Object.assign(state, " + json.dumps(state) + "); render();"
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml(_document(state, extra_script=script, auto_connect=False))
    result = []
    view.runJavaScript(
        """(() => {
            const line = document.querySelector('.model-row');
            const check = line.querySelector('.model-check');
            const y = () => check.getBoundingClientRect().top;
            const start = y();
            line.click();
            const delta = y() - start;
            const buttons = Array.from(document.querySelectorAll('.models-batch-bar button'));
            const reachable = buttons.every(b=> b.getBoundingClientRect().right <= innerWidth && b.offsetWidth > 0);
            const overflow = document.body.scrollWidth - innerWidth;
            const aligned = Math.abs(y() - line.querySelector('.switch').getBoundingClientRect().top) < 14;
            line.click();
            return [delta,y()-start,reachable,overflow,aligned];
        })()""",
        result.append,
    )
    qtbot.waitUntil(lambda: bool(result))
    assert result[0] == [0, 0, True, 0, True]
    view.close()


def test_theme_switch_updates_controls_without_replacing_rows(model_list):  # noqa: F811
    js = model_list
    js("""
        beta.click();
        window.rootEl = document.documentElement;
        window.schemeCss = document.getElementById('theme').textContent;
    """)
    for mode in ("light", "dark", "light"):
        js(f"window.__applyTheme(schemeCss, '{mode}')")
        assert js("rootEl.dataset.scheme") == mode
        assert js("getComputedStyle(rootEl).colorScheme") == mode
        assert js("rows()[0]===beta && beta.dataset.selected==='true'")


def test_settings_respect_native_motion_switch(monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    assert "transition-duration: 0s !important" in _theme_css()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    assert "transition-duration: 0s !important" not in _theme_css()
