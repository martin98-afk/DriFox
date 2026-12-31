"""用同一份离屏 Servo 文档验证四个列表的搜索、增量刷新和插件懒加载。"""

import pytest

from plugins.qt_frontend.widgets.cards.settings.web_pages import build_document_parts
from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage
from plugins.qt_frontend.widgets.servo_view import servo_host_path


def test_search_list_loaded_once_and_only_when_needed():
    def parts(*types):
        return build_document_parts({"sections": [{"rows": [{"type": kind} for kind in types]}]})

    kinds = ("hooks", "mcp", "groups", "plugins")
    assert "makeSearchList" not in parts("providers", "input", "models", "switch")[1]
    for types in (("hooks",), ("mcp",), ("groups",), ("plugins",), kinds):
        style, script = parts(*types)
        assert script.count("function makeSearchList(") == 1
        assert ("function makeGroups(" in script) == ("groups" in types)
        assert ("function makePlugins(" in script) == ("plugins" in types)
        assert (".skill-preview-body" in style) == ("groups" in types)


@pytest.fixture
def lists(qtbot, request):
    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    calls = []
    rows = []
    for kind in ("hooks", "mcp", "groups"):
        items = [dict(key=kind + name, label=name, name=name, search=name) for name in ("alpha", "beta")]
        rows.append(dict(type=kind, key=kind, groups=[dict(label="both", items=items)]))
    rows[0].update(add_action="add-hook")
    rows[1].update(add_action="add-server", global_key="global", summary="原摘要")
    rows[2]["groups"][0]["items"][1]["detail"] = "description"
    plugins = [
        dict(label=key, components=[dict(key=key, label=key, component="tools", items_supported=True)])
        for key in ("first", "second", "third")
    ]
    rows.append(dict(type="plugins", key="plugins", items=plugins, page_size=1, search_page_size=2))
    if getattr(request, "param", None):
        rows = [row for row in rows if row["type"] == request.param]
    index = {"third": {"tools": [{"id": "sub", "label": "needle"}]}}
    page = SettingsWebPage(
        {"sections": [{"rows": rows}]},
        values_provider=dict,
        writers={"global": calls.append},
        actions={"*": calls.append},
        index_providers={"plugins": lambda: calls.append("index") or index},
        detail_providers={"groups": lambda name: {"html": f"<p>{name} description</p>"}},
    )
    qtbot.addWidget(page)
    page.resize(850, 700)
    page.show()
    qtbot.waitUntil(lambda: bool(page._view and page._committed_height), timeout=15000)

    view = page._view
    assert view is not None

    def js(code):
        out = []
        view.runJavaScript("(()=>{" + code + "})()", out.append)
        qtbot.waitUntil(lambda: bool(out), timeout=5000)
        return out[0]

    js("""
        window.boxFor = key => document.querySelector('.plugins[data-key="'+key+'"]');
        window.fieldFor = key => boxFor(key).querySelector('.plugins-search input');
        window.searchFor = (key, value) => {
            const field = fieldFor(key);
            field.value = value;
            field.dispatchEvent(new Event('input'));
        };
    """)
    yield page, js, calls
    view.shutdownRenderer()


def test_escape_and_clear_cancel_pending_search_and_restore_hint(lists, qtbot):
    _, js, calls = lists
    assert js("""
        const keys = ['hooks','mcp','groups','plugins'];
        const delays = [], start = window.setTimeout;
        window.setTimeout = (fn, delay) => { delays.push(delay); return start(fn, delay); };
        for (const key of keys) searchFor(key, 'pending');
        window.setTimeout = start;
        for (const key of keys.slice(0,3)) {
            const event = new KeyboardEvent('keydown', {key:'Escape', cancelable:true});
            if (fieldFor(key).dispatchEvent(event)) return false;
        }
        boxFor('plugins').querySelector('.plugins-clear').click();
        boxFor('plugins').querySelector('.plugin-more').click();
        const rows = [...document.querySelectorAll('.plugin-group')];
        setTimeout(() => { window.retained = rows.every(r => r.isConnected); }, 300);
        return delays;
    """) == [150, 150, 150, 220]
    qtbot.waitUntil(lambda: js("return window.retained !== undefined"))
    assert js("return window.retained && document.querySelectorAll('.plugin-group').length === 5")
    assert js("return document.activeElement === fieldFor('plugins')")
    assert js("return [...document.querySelectorAll('.field-hint')].every(h => h.style.display !== 'none')")
    assert not calls


def test_active_filter_survives_incremental_replacement(lists, qtbot):
    page, js, calls = lists
    js("for (const key of ['hooks','mcp','groups']) searchFor(key, ' BETA ');")
    qtbot.waitUntil(lambda: js("return document.querySelectorAll('.plugin-row,.mcp-row').length === 4"))
    for kind, update in (("hooks", "__setHookList"), ("mcp", "__setMcpList")):
        page.call_js(update, kind, {"groups": [], "summary": "新摘要"})
    qtbot.waitUntil(lambda: js("return document.querySelectorAll('.plugins-empty:not([hidden])').length === 2"))
    assert js("return fieldFor('mcp').value") == " BETA "
    assert js("return document.querySelector('[data-mcp-summary]').textContent") == "新摘要"
    js("for (const button of document.querySelectorAll('.plugins-toolbar button:not(.plugins-clear)')) button.click();")
    qtbot.waitUntil(lambda: len(calls) == 3)
    assert calls == ["add-hook", "true", "add-server"]


@pytest.mark.parametrize("lists", ["groups"], indirect=True)
def test_skills_only_supports_detail_search_and_keyboard(lists, qtbot):
    _, js, _ = lists
    js("searchFor('groups','description')")
    qtbot.waitUntil(lambda: js("return document.querySelectorAll('.skill-name').length === 1"))
    js("document.querySelector('.plugin-row').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}))")
    qtbot.waitUntil(lambda: js("return document.querySelector('.skill-md mark')?.textContent === 'description'"))
    assert js("return document.querySelector('.skill-md').textContent") == "beta description"
    js("document.querySelector('.plugin-row').dispatchEvent(new KeyboardEvent('keydown',{key:' '}))")
    assert js("return document.querySelector('.skill-detail').hidden")


@pytest.mark.parametrize("lists", ["plugins", None], indirect=True, ids=["plugins", "mixed"])
def test_plugin_index_and_children_reach_plugin_list(lists, qtbot):
    page, js, calls = lists
    js("searchFor('plugins','i')")
    qtbot.waitUntil(lambda: js("return boxFor('plugins').querySelectorAll('.plugin-group').length === 2"))
    assert not calls
    js("searchFor('plugins','needle')")
    qtbot.waitUntil(lambda: "tree:third" in calls)
    assert calls == ["index", "tree:third"]
    page.set_children("third", [{"id": "sub", "label": "needle", "key": "child"}])
    qtbot.waitUntil(lambda: js("return !!boxFor('plugins').querySelector('.plugin-item[data-key=child]')"))
    assert js("""
        const row = boxFor('plugins').querySelector('.plugin-row');
        return ['Enter', ' '].map(key => {
            row.dispatchEvent(new KeyboardEvent('keydown', {key}));
            return row.getAttribute('aria-expanded');
        });
    """) == ["false", "true"]
    assert calls == ["index", "tree:third"]
