# -*- coding: utf-8 -*-
"""下拉菜单在 Servo 中的可视高度、滚动区间与底部空白回归。"""

import json

import pytest

from plugins.qt_frontend.widgets.cards.settings.web_settings_page import _document
from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path


def _make_view(qtbot, options, value, bounds, extra_rows=()):
    rows = [
        {
            "type": "select",
            "key": "agent_runtime",
            "title": "主智能体运行时",
            "desc": "从下一条消息生效。可在模型参数中为当前会话单独选择",
            "options": options,
        },
        {
            "type": "switch",
            "key": "message_identity",
            "title": "消息身份行",
            "desc": "每条消息显示发送者头像与名称",
        },
        *extra_rows,
    ]
    state = {
        "sections": [{"title": "消息与输入", "rows": rows}],
        "values": {"agent_runtime": value, "message_identity": False},
        "bounds": bounds,
    }
    extra_script = f"""
Object.assign(state, {json.dumps(state, ensure_ascii=False)});
render();
bridge = {{
    menuOpen() {{}},
    setMenuOpen() {{}},
    setValue() {{}},
    menuSpace(ih, cb) {{ cb(JSON.stringify(state.bounds)); }}
}};
"""
    view = ServoView()
    qtbot.addWidget(view)
    view.resize(1000, 640)
    view.show()
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml(_document(state, extra_script=extra_script, auto_connect=False))
    qtbot.waitUntil(
        lambda: _eval(view, qtbot, "return !!document.querySelector('[data-key=\"agent_runtime\"]')") is True
    )
    return view, _eval


def _eval(view, qtbot, code):
    out = []
    view.runJavaScript("(() => {\n" + code + "\n})()", out.append)
    qtbot.waitUntil(lambda: bool(out), timeout=5000)
    return out[0]


def _open_metrics(view, qtbot, key="agent_runtime", space_bottom=600):
    return json.loads(_eval(view, qtbot, f"""
        const row = document.querySelector('[data-key="{key}"]');
        const menu = row.querySelector('.menu');
        if (!menu.hidden) row.querySelector('.select').click();
        state.bounds = {{top: 0, bottom: {space_bottom}}};
        window.__setMenuSpace(state.bounds);
        row.querySelector('.select').click();
        const mr = menu.getBoundingClientRect();
        const items = Array.from(menu.querySelectorAll('li')).map(li => {{
            const r = li.getBoundingClientRect();
            return {{text: li.textContent, top: r.top, bottom: r.bottom, h: r.height}};
        }});
        return JSON.stringify({{
            scrollTop: menu.scrollTop,
            clientHeight: menu.clientHeight,
            scrollHeight: menu.scrollHeight,
            offsetHeight: menu.offsetHeight,
            top: mr.top,
            bottom: mr.bottom,
            height: mr.height,
            items,
            activeText: document.activeElement && document.activeElement.closest('.menu') === menu
                ? document.activeElement.textContent : null,
        }});
    """))


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
@pytest.mark.parametrize(
    "options,value",
    [
        ([{"value": "builtin", "label": "DriFox 内置"}, {"value": "fox-runtime", "label": "Fox Runtime"}], "fox-runtime"),
        ([{"value": "fox-runtime", "label": "Fox Runtime"}], "fox-runtime"),
        ([{"value": "builtin", "label": "DriFox 内置"}, {"value": "fox-runtime", "label": "Fox Runtime"}], "builtin"),
    ],
)
def test_short_dropdown_has_no_phantom_scrollbar_or_blank_tail(qtbot, options, value):
    """Servo 不能因 ::before/::after 的 transform 虚报 scrollHeight，打开后只滚出末项并留空白。"""
    bounds = {"top": 0, "bottom": 600}
    view, _ = _make_view(qtbot, options, value, bounds)
    try:
        # 先测充裕可视空间：自然高度装得下，菜单绝不能有内部滚动条
        m = _open_metrics(view, qtbot, space_bottom=600)
        assert m["scrollTop"] == 0
        assert m["scrollHeight"] <= m["clientHeight"] + 1
        for item in m["items"]:
            assert item["top"] >= m["top"] - 1
            assert item["bottom"] <= m["bottom"] + 1
        # 最后一项底边应紧贴菜单内底边（只剩 padding + border，不得有大片空白）
        last_gap = (m["bottom"] - 1) - m["items"][-1]["bottom"]
        assert 0 <= last_gap <= 8

        # 再测刚好把菜单限高到略大于两张项高度的边缘情形：不溢出就不该产生内部滚动
        m2 = _open_metrics(view, qtbot, space_bottom=m["top"] + m["height"] + 12)
        assert m2["scrollTop"] == 0
        assert m2["scrollHeight"] <= m2["clientHeight"] + 1
        assert (m2["bottom"] - 1) - m2["items"][-1]["bottom"] <= 8
    finally:
        view.close()


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_long_dropdown_keyboard_end_home_reaches_real_edges(qtbot):
    """长下拉按 End / Home 跳到真实首尾，末项贴住菜单底部而非落进伪元素撑出的空白。"""
    options = [{"value": f"v{i}", "label": f"Runtime {i}"} for i in range(32)]
    view, _ = _make_view(qtbot, options, "v2", {"top": 0, "bottom": 600})
    try:
        m = _open_metrics(view, qtbot, space_bottom=600)
        assert m["clientHeight"] <= 280
        assert m["clientHeight"] < m["scrollHeight"]
        assert m["activeText"] == "Runtime 2"

        end_state = json.loads(_eval(view, qtbot, """
            document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'End', bubbles: true, cancelable: true}));
            const menu = document.querySelector('[data-key="agent_runtime"] .menu');
            const mr = menu.getBoundingClientRect();
            const lis = Array.from(menu.querySelectorAll('li'));
            const last = lis[lis.length - 1].getBoundingClientRect();
            return JSON.stringify({
                scrollTop: menu.scrollTop,
                scrollHeight: menu.scrollHeight,
                clientHeight: menu.clientHeight,
                firstText: lis[0].textContent,
                lastText: lis[lis.length - 1].textContent,
                activeText: document.activeElement.textContent,
                topGap: lis[0].getBoundingClientRect().top - (mr.top + 1),
                bottomGap: (mr.bottom - 1) - last.bottom,
            });
        """))
        assert end_state["activeText"] == "Runtime 31"
        assert end_state["bottomGap"] >= 0
        assert end_state["bottomGap"] <= 8
        assert end_state["topGap"] < -150  # 首项确实被滚出屏幕上方，是真的滚到底部

        home_state = json.loads(_eval(view, qtbot, """
            document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Home', bubbles: true, cancelable: true}));
            const menu = document.querySelector('[data-key="agent_runtime"] .menu');
            const mr = menu.getBoundingClientRect();
            const first = menu.querySelectorAll('li')[0].getBoundingClientRect();
            return JSON.stringify({scrollTop: menu.scrollTop, topGap: first.top - (mr.top + 1), activeText: document.activeElement.textContent});
        """))
        assert home_state["activeText"] == "Runtime 0"
        assert home_state["scrollTop"] <= 1
        assert 0 <= home_state["topGap"] <= 8
    finally:
        view.close()
