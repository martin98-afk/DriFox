"""用真实离屏 Servo 页面验证历史会话快捷切换和异步正文定位。"""

from importlib import import_module

import pytest

from app.widgets.servo_view import servo_host_path


def _reader(page, qtbot):
    def js(source):
        values = []
        page.view.page().runJavaScript(source, values.append)
        qtbot.waitUntil(lambda: bool(values), timeout=2000)
        return values[0]

    return js


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_history_switcher(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [
        {"session_id": f"s{i}", "project": "示例", "title": f"测试会话 {i}", "pinned": i == 0} for i in range(120)
    ]
    selected = []
    apis = {
        "session.history": {
            "list": lambda *args: records,
            "search_content": lambda query, **kwargs: [
                {"session_id": "s12", "message_id": "m12", "snippet": f"命中 {query}"}
            ],
        },
        "session.manage": {"select": lambda sid, message_id: selected.append((sid, message_id)) or True},
    }
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(260, 440)
    page.show()
    qtbot.waitUntil(lambda: page._ready, timeout=10000)

    js = _reader(page, qtbot)

    qtbot.waitUntil(lambda: js("!!document.querySelector('.archive-link')") is True)
    assert js("document.querySelectorAll('.tree-foot button').length") == 1
    assert js("list.items.filter(row => row.kind === 'history').length") == 120
    page.run_js("host.scrollTop = 320")
    page.open_search()
    qtbot.waitUntil(lambda: js("!!document.querySelector('.key-active')") is True)
    assert js("list.isVirtual()") is True
    page.run_js("""
        for (let i = 0; i < 20; ++i)
            search.input.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowDown'}));
    """)
    qtbot.waitUntil(lambda: js("document.querySelector('.key-active')?._item.id") == "s20")
    page.run_js("""
        search.input.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', isComposing:true}));
        search.input.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}));
    """)
    qtbot.waitUntil(lambda: js("host.scrollTop") == 320)
    assert not selected

    page.open_search()
    qtbot.waitUntil(lambda: js("!!document.querySelector('.key-active')") is True)
    page.run_js("""
        search.input.value = '正文词';
        search.input.dispatchEvent(new Event('input'));
    """)
    qtbot.waitUntil(lambda: js("document.querySelector('.result-detail mark')?.textContent") == "正文词")
    page.run_js("search.input.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}))")
    qtbot.waitUntil(lambda: bool(selected))
    assert selected == [("s12", "m12")]
    qtbot.waitUntil(lambda: js("document.querySelector('.tree-head').style.display") == "none")

    page.open_search()
    qtbot.waitUntil(lambda: js("!!document.querySelector('.key-active')") is True)
    page.run_js("setStatusFilter('waiting')")
    page.emit("state", {"rows": {"s27": "question"}})
    qtbot.waitUntil(lambda: js("document.querySelector('.key-active')?._item.id") == "s27")
    page.emit("state", {"rows": {"s27": "", "s31": "question"}})
    qtbot.waitUntil(lambda: js("document.querySelector('.key-active')?._item.id") == "s31")
    assert js("list.items.length") == 1


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_pinned_project_only_has_direct_new_chat(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    draft = []
    records = [{"session_id": "old", "project": "DriFox", "title": "当前会话"}]

    def create(project):
        draft.append((project, "new"))
        return True

    apis = {
        "session.history": {"list": lambda *args: records, "pinned_draft": lambda: draft[-1][1] if draft else ""},
        "session.manage": {"new_pinned": create, "cancel_draft_pin": lambda sid: draft.pop()[1] == sid},
        "window.current": lambda: {"session_id": "old" if not draft else "new"},
    }
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"pinned": ["DriFox"]}))
    page = web.HistoryPage(context={"embedded": True})
    page._filter = "DriFox"
    qtbot.addWidget(page)
    page.resize(285, 460)
    page.show()
    qtbot.waitUntil(lambda: page._ready, timeout=10000)

    js = _reader(page, qtbot)

    button = """document.querySelector('.label [aria-label="新建置顶会话"]')"""
    qtbot.waitUntil(lambda: js(f"!!{button}") is True)
    assert js(f"{button}.getBoundingClientRect().width") > 0
    assert js("getComputedStyle(document.querySelector('.current')).backgroundImage") == "none"
    page.run_js(f"{button}.click()")
    qtbot.waitUntil(lambda: js("!!document.querySelector('.draft')") is True)
    assert draft == [("DriFox", "new")]
    assert not records[0].get("pinned")
    assert js("list.items[1].id") == "new"
    page.run_js("document.querySelector('.draft .tool').click()")
    qtbot.waitUntil(lambda: js("!!document.querySelector('.draft')") is False)
    assert not draft

    assert page.rpc_mark_read(["old"], False)["ok"]
    assert page._history_rows()[0]["unread"]
    assert not page.rpc_mark_read(["unknown"], False)["ok"]
    assert page.rpc_mark_read(["old"])["ok"]
    assert not page._history_rows()[0]["unread"]


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_section_drag_and_project_drop(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [
        {"session_id": "a", "project": "DriFox", "title": "界面", "pinned": True},
        {"session_id": "b", "project": "Itera", "title": "插件"},
        {"session_id": "c", "project": "Itera", "title": "工具"},
    ]
    saved = {"sections": [{"id": "custom:x", "name": "发布", "items": [], "sort": "manual"}]}

    def update(sid, **patch):
        next(row for row in records if row["session_id"] == sid).update(patch)
        return True

    apis = {
        "project.read": {"list": lambda: ["DriFox", "Itera"]},
        "session.history": {"list": lambda *args: records},
        "session.history.write": {
            "move_to_project": lambda sid, project: update(sid, project=project),
            "set_pinned": lambda sid, pinned: update(sid, pinned=pinned),
        },
    }
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: saved))
    monkeypatch.setattr(web.HistoryPage, "_save_preferences", lambda self: saved.update(self._preferences) or True)
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 600)
    page.show()
    qtbot.waitUntil(lambda: page._ready, timeout=10000)
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: js("!!document.querySelector('.project')") is True)

    # 向页面派发事件，不使用系统指针。拖动前后都走页面自身的 DOM 命中、RPC 和回显。
    page.run_js("""
        window.testDrag = (from, to, pos, cancel) => {
            const nodes = [...host.querySelectorAll('.list-item')];
            const node = key => nodes.find(n => n.dataset.key === key);
            const hit = (n, kind, ratio) => {
                const b = n.getBoundingClientRect();
                n.dispatchEvent(new PointerEvent(kind, {bubbles:true, pointerId:41, button:0, buttons:1,
                    clientX:b.left+64, clientY:b.top+b.height*ratio}));
            };
            hit(node(from), 'pointerdown', .5);
            hit(node(to), 'pointermove', pos);
            if (cancel) document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}));
            hit(node(to), 'pointerup', pos);
        };
    """)

    def drag(src, dest, y=0.5, cancel=False):
        page.run_js(f"testDrag('{src}', '{dest}', {y}, {str(cancel).lower()})")
        qtbot.waitUntil(lambda: js("!drag && !placing && !Object.keys(pendingPrefs).length") is True)

    drag("project:Itera", "label:custom:x")
    assert saved["sections"][0]["items"] == ["project:Itera"]
    drag("history:pins:a", "project:Itera", 0.1)
    assert saved["sections"][0]["items"] == ["a", "project:Itera"]
    assert records[0]["project"] == "DriFox" and not records[0]["pinned"]
    drag("history:custom:x:a", "project:Itera", cancel=True)
    assert records[0]["project"] == "DriFox"
    assert js("!document.querySelector('.drag-ghost,.drag-indicator,.drop-inside')") is True
    drag("history:custom:x:a", "project:Itera")
    assert records[0]["project"] == "Itera"
    assert saved["sections"][0]["items"] == ["project:Itera"]
    drag("history:c", "history:a", 0.15)
    assert saved["orders"]["project:Itera"] == ["c", "a", "b"]
    drag("label:projects", "label:custom:x", 0.1)
    assert saved["sectionOrder"].index("projects") < saved["sectionOrder"].index("custom:x")
    assert js("!prefs.folded.length && !prefs.collapsed.length") is True

    # 同一会话也出现在最近，选区跟随具体行，转移时按会话 ID 去重。
    page.run_js("""
        for (const id of ['c', 'a']) {
            const row = [...host.querySelectorAll('.history')].find(n => n.dataset.key === 'history:' + id);
            row.querySelector('.pick').dispatchEvent(new MouseEvent('click', {bubbles:true, metaKey:true}));
        }
    """)
    assert js("marked.size") == 2
    drag("history:c", "label:custom:x")
    assert saved["sections"][0]["items"] == ["c", "a", "project:Itera"]
    assert js("marked.size") == 0
    drag("history:custom:x:c", "label:projects", 0.1)
    assert records[2]["pinned"]
    assert saved["sections"][0]["items"] == ["a", "project:Itera"]
    drag("project:Itera", "history:pins:c", 0.1)
    assert saved["pinOrder"] == ["project:Itera", "c"]
    assert saved["sections"][0]["items"] == ["a"]
    drag("project:Itera", "label:projects")
    assert saved["order"] == ["Itera", "DriFox"]
    assert saved["pinOrder"] == ["c"]
