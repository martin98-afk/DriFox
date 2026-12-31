"""用真实离屏 Servo 页面验证历史会话快捷切换和异步正文定位。"""

from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path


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
    # 长列表按可视页移动；输入法组字、带修饰键和普通文本编辑不触发翻页。
    assert js("""(() => {
        const press = (key, extra = {}) => search.input.dispatchEvent(new KeyboardEvent('keydown', {key, ...extra}));
        const before = activePosition, rows = Math.floor(host.clientHeight / rowHeight());
        press('PageDown', {isComposing:true});
        press('PageDown', {shiftKey:true});
        if (activePosition !== before || rows <= 1) return false;
        press('PageDown');
        if (activePosition !== before + rows) return false;
        press('PageUp');
        return activePosition === before && document.activeElement === search.input;
    })()""")
    # 部分宿主只派发组字起止事件，方向键和 Esc 不一定带 isComposing。
    assert js("""(() => {
        const field = search.input, seq = contentSearchSeq, key = activeKey;
        field.dispatchEvent(new Event('compositionstart'));
        field.value = 'hui';
        field.dispatchEvent(new Event('input'));
        for (const k of ['ArrowDown', 'Enter', 'Escape'])
            field.dispatchEvent(new KeyboardEvent('keydown', {key:k, bubbles:true}));
        if (field.value !== 'hui' || !search.classList.contains('composing')) return false;
        field.value = '';
        field.dispatchEvent(new Event('compositionend'));
        field.dispatchEvent(new Event('input'));
        return query === '' && key === activeKey && contentSearchSeq === seq
            && !search.classList.contains('composing') && document.activeElement === field;
    })()""")
    from PyQt5.QtCore import Qt

    # 从 Qt 键盘入口穿过 Servo 宿主，不只验证 JS 分发的合成事件。
    target = page.view.focusProxy() or page.view
    qtbot.keyClick(target, Qt.Key_PageDown)
    qtbot.waitUntil(lambda: js("activePosition > 21"))
    qtbot.keyClick(target, Qt.Key_PageUp)
    qtbot.waitUntil(lambda: js("activePosition === 20"))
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

    # 未读和运行状态交叉更新。筛选集合未变时，保留其余行、光标及滚动位置。
    assert js("""(() => {
        applyStatePatch({unreadRows:Object.fromEntries(state.rows.map(row => [row.id, true]))});
        setStatusFilter('unread');
        for (let i = 0; i < 20; ++i)
            search.input.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowDown'}));
        const first = list.items[0], key = activeKey, top = host.scrollTop;
        applyStatePatch({rows:{s20:'thinking'}, unreadRows:{s20:true}});
        return [list.items[0] === first, list.items[20].state, activeKey === key, top > 0 && host.scrollTop === top];
    })()""") == [True, "thinking", True, True]
    qtbot.waitUntil(lambda: js("!!host.querySelector('.key-active .run-state.running')"))
    assert js("""(() => {
        applyStatePatch({unreadRows:{s0:false}});
        const shifted = list.items[activePosition].id;
        setStatusFilter('running');
        applyStatePatch({rows:{s20:'streaming', s19:'error'}, unreadRows:{s20:false}});
        return [shifted, list.items.length, list.items[0].id, list.items[0].state, list.items[0].unread];
    })()""") == ["s20", 1, "s20", "streaming", False]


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
    # 标题操作只在悬停或焦点进入后显示，不能依赖离屏指针的初始位置。
    page.run_js(f"{button}.closest('.label').querySelector('.section-toggle').focus()")
    qtbot.waitUntil(lambda: js(f"{button}.getBoundingClientRect().width") > 0)
    assert js("getComputedStyle(document.querySelector('.current')).backgroundImage") == "none"
    page.run_js(f"{button}.click()")
    # 空白草稿仅保留首次保存时要置顶的标记，不提前插入历史行。
    qtbot.waitUntil(lambda: js("state.pinnedDraft") == "new")
    assert draft == [("DriFox", "new")]
    assert not records[0].get("pinned")
    assert js("!list.items.some(row => row.id === 'new') && !document.querySelector('.draft')")
    page.run_js("act('cancel_draft_pin', {session_id:'new'})")
    qtbot.waitUntil(lambda: js("state.pinnedDraft") == "")
    assert not draft

    assert page.rpc_mark_read(["old"], False)["ok"]
    assert page._history_rows()[0]["unread"]
    assert not page.rpc_mark_read(["unknown"], False)["ok"]
    assert page.rpc_mark_read(["old"])["ok"]
    assert not page._history_rows()[0]["unread"]

    page.run_js(f"{button}.click()")
    qtbot.waitUntil(lambda: js("state.pinnedDraft") == "new")
    records.insert(0, {"session_id": "new", "project": "DriFox", "title": "首条消息", "pinned": True})
    draft.clear()
    page.refresh()
    qtbot.waitUntil(lambda: js("state.pinnedDraft === '' && stateRowById.get('new')?.pinned"))
    assert js("list.items.filter(row => row.id === 'new' && row.zone === 'pins').length") == 1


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


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_sidebar_click_keeps_list_and_updates_all_projections(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": f"s{i}", "project": "示例", "title": f"会话 {i}"} for i in range(500)]
    current = {"session_id": "s0", "window_id": "w"}
    fetches = []

    def select(sid, **kwargs):
        current["session_id"] = sid
        page.refresh()  # 宿主切换时也会主动广播
        return True

    apis = {"session.history": {"list": lambda *a: list(records)}, "session.manage": {"select": select}}
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(lambda: current.copy()))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 640)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!document.querySelector('.history')"), timeout=10000)
    original = page.rpc_data
    monkeypatch.setattr(page, "rpc_data", lambda: fetches.append(1) or original())
    js("""(()=>{window.originalHistory=state.rows;
        host.querySelector('[data-key="history:recent:s1"] .pick').click();return true})()""")
    qtbot.waitUntil(lambda: js('stateRowById.get("s1").selected'))
    assert js("Array.from(host.querySelectorAll('.history.current'), n => n._item.id)") == ["s1", "s1"]
    assert not fetches
    records[1] = dict(records[1], title="改过的标题", preview="摘要")
    page.refresh()
    current["session_id"] = "s2"
    page.refresh()
    qtbot.waitUntil(lambda: js("host.querySelectorAll('.pick[aria-label=改过的标题]').length") == 2)
    assert js("state.rows === window.originalHistory")
    assert js("stateRowById.get('s2').selected")
    page.run_js("act('mark_read',{session_ids:['s1'],read:false})")
    qtbot.waitUntil(lambda: js("stateRowById.get('s1').unread"))
    assert not fetches
    assert js("list.items.filter(r=>r.id==='s1' && r.unread).length") == 2
    # 旧的点击回包不能覆盖新标题或选中项。
    js("applyDelta({rev:state.rev-1,id:'s1',edits:{s1:{title:'旧标题'}}})")
    assert js("stateRowById.get('s2').selected && stateRowById.get('s1').title === '改过的标题'")
    # 选中项目中尚未展开的项必须顶替末行，再切回来要恢复原来的第四条。
    for sid, last in (("s499", "s499"), ("s2", "s3")):
        current["session_id"] = sid
        page.refresh()
        qtbot.waitUntil(lambda: js("list.items.filter(r=>r.kind==='history'&&!r.zone).pop()?.id") == last)
    assert js("state.rows === window.originalHistory")


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_virtual_scroll_rebinds_actions_and_selection(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": f"s{i}", "project": "示例", "title": f"会话 {i}"} for i in range(500)]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: list(records)}}.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(lambda: {"session_id": "s209"}))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 640)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!document.querySelector('.history')"), timeout=10000)
    js("host.scrollTop = 90 * rowHeight()")
    qtbot.waitUntil(lambda: js("!!host.querySelector('[data-key=\"history:s96\"]')"))
    js("""(()=>{ window.firstNodes=new Set(host.querySelectorAll('.pick'));
        window.actions=[];
        act=(method,args)=>actions.push([method,args.session_id]);
        togglePin=item=>actions.push(['pin',item.id]);
        host.scrollTop=205*rowHeight(); return true })()""")
    qtbot.waitUntil(lambda: js("!!host.querySelector('[data-key=\"history:s209\"]')"))
    assert js("""(()=>{
        const row=host.querySelector('.history.current');
        if(!row || row._item.id!=='s209')return false;
        const pick=row.querySelector('.pick');
        pick.click();
        for (const button of row.querySelectorAll('.row-action')) button.click();
        return firstNodes.has(pick) && pick.getAttribute('aria-label')==='会话 209';
    })()""")
    assert js("actions") == [["select", "s209"], ["pin", "s209"], ["archive", "s209"]]
    assert js("host.querySelectorAll('.list-item').length") < 42


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_search_refreshes_text_and_patches_offscreen_rows(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": f"s{i}", "title": f"Test {i}", "preview": "QA"} for i in range(160)]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *args: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 440)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    page.open_search()
    qtbot.waitUntil(lambda: js("!!host.querySelector('.key-active')"))
    js("""(() => {
        window.typeTerm = value => {
            search.input.value = value;
            search.input.dispatchEvent(new Event('input'));
        };
        typeTerm('qa');
        list.scrollToIndex(120);
        return true;
    })()""")
    qtbot.waitUntil(lambda: js("host.scrollTop > 0"))
    assert js("typeTerm('TE'); [host.scrollTop, list.items.length]") == [0, 160]
    # 搜索中原位修改标题和摘要，旧查询应立即排除它，新查询应命中。
    records[0] = dict(records[0], title="新标题", preview="ZX")
    page.refresh()
    qtbot.waitUntil(lambda: js("list.items.length === 159"))
    assert js("typeTerm('QA'); list.items.length") == 159
    assert js("typeTerm('zx'); list.items.map(row => row.id)") == ["s0"]
    assert js("typeTerm('Te'); list.items[158].id") == "s159"
    page.emit("state", {"rows": {"s159": "question"}})
    qtbot.waitUntil(lambda: js("list.items[158].state === 'question'"))
    assert js("host.querySelector('.key-active')._item.id") == "s1"


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_search_composition_keeps_results_until_commit(qtbot, monkeypatch):
    from PyQt5.QtGui import QInputMethodEvent
    from PyQt5.QtWidgets import QApplication

    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": f"s{i}", "title": title} for i, title in enumerate(("周报", "文档", "周末安排"))]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *args: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 440)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    page.open_search()
    qtbot.waitUntil(lambda: js("document.activeElement === search.input && list.items.length === 3"))
    js("window.current = host.querySelector('.key-active'); window.seq = contentSearchSeq")
    target = page.view.focusProxy() or page.view
    for term in ("zh", "zhou"):
        QApplication.sendEvent(target, QInputMethodEvent(term, []))
        qtbot.waitUntil(lambda: js(f"search.input.value === '{term}'"))
        assert js("query === '' && current.isConnected && seq === contentSearchSeq && list.items.length === 3")
    event = QInputMethodEvent()
    event.setCommitString("周")
    QApplication.sendEvent(target, event)
    qtbot.waitUntil(lambda: js("query === '周' && list.items.length === 2"))
    assert js("!search.classList.contains('composing') && contentSearchSeq === seq + 1")


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_search_button_toggles_embedded_search(qtbot, monkeypatch):
    """侧栏搜索按钮：一次点击打开，再点关闭；/ 打开后按钮同样按当前态收起。"""
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": "s0", "title": "会话 0", "preview": "摘要"}]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *args: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 440)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history')"), timeout=10000)
    assert js("[searchTop === null, head.style.display]") == [True, "none"]

    page.open_search()
    qtbot.waitUntil(lambda: js("searchTop !== null && head.style.display === ''"))

    page.open_search()
    qtbot.waitUntil(lambda: js("searchTop === null && head.style.display === 'none'"))

    # `/` 直接打开搜索后，再触发侧栏按钮（open-search）应按当前态收起。
    js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'/'}))")
    qtbot.waitUntil(lambda: js("searchTop !== null && head.style.display === ''"))
    page.open_search()
    qtbot.waitUntil(lambda: js("searchTop === null && head.style.display === 'none'"))


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_history_web_elastic_edges(qapp, qtbot, monkeypatch):
    """在真实 WebView 上滚动，虚拟列表、搜索栏和归档入口各自保持原来的坐标。"""
    from PyQt5.QtCore import QPoint, Qt
    from PyQt5.QtGui import QWheelEvent

    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [{"session_id": f"s{i}", "project": "示例", "title": f"会话 {i}"} for i in range(500)]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *a: list(records)}}.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.resize(300, 540)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("list.isVirtual() && !!host.querySelector('.history')"), timeout=10000)
    view = page.view.focusProxy()
    pos = view.rect().center()

    def wheel(dy, phase=Qt.ScrollUpdate, *, mouse=False):
        pixel, angle = (QPoint(), QPoint(0, dy)) if mouse else (QPoint(0, dy), QPoint())
        event = QWheelEvent(pos, view.mapToGlobal(pos), pixel, angle, Qt.NoButton, Qt.NoModifier, phase, False)
        qapp.sendEvent(view, event)

    def geometry():
        return js(
            "[host.scrollTop, host.scrollHeight, head.getBoundingClientRect().top, foot.getBoundingClientRect().top]"
        )

    def top():
        return view._wheel_spring.shift

    js("openSearch(); host.scrollTop=0")
    qtbot.waitUntil(lambda: js("head.getBoundingClientRect().height > 0 && host.scrollHeight > 5000"))
    qtbot.wait(180)
    start, origin = geometry(), top()
    fixed = js("host.getBoundingClientRect().top")
    overlay = page._run_state_overlay
    page.emit("state", {"rows": {"s2": "thinking", "s5": "question"}})
    qtbot.waitUntil(lambda: len(overlay._items) == 2)
    # 同一 JS 任务内回位后立即再拉，保证上一次恢复坐标的 RPC 还没回执。
    # 右栏随页面平移时，Qt 不能在原位同时保留运行环和等待点。
    js("""
        host.dispatchEvent(new Event('drifox-elastic-start'));
        host.dispatchEvent(new Event('drifox-elastic-end'));
        host.dispatchEvent(new Event('drifox-elastic-start'));
    """)
    wheel(60)
    qtbot.waitUntil(lambda: top() > origin)
    assert not overlay._items
    assert geometry() == start
    assert js("host.getBoundingClientRect().top") == fixed
    assert view._wheel_spring.rect.top() == round(fixed)
    assert view._wheel_spring.rect.bottom() < start[-1]
    wheel(0, Qt.ScrollEnd)
    qtbot.waitUntil(lambda: top() == origin and len(overlay._items) == 2)
    wheel(-60)
    qtbot.waitUntil(lambda: js("host.scrollTop") == 60)
    js("host.scrollTop=host.scrollHeight")
    qtbot.wait(200)
    end = geometry()
    assert js("host.scrollTop + host.clientHeight >= host.scrollHeight - 1")
    wheel(-64)
    qtbot.waitUntil(lambda: top() < origin)
    assert geometry() == end
    assert js("host.classList.contains('run-state-scrolling')")
    pulled = top()
    wheel(6)
    qtbot.waitUntil(lambda: top() == pulled + 6)
    assert geometry() == end
    wheel(0, Qt.ScrollEnd)
    qtbot.waitUntil(lambda: top() == origin and js("!host.classList.contains('run-state-scrolling')"))
    assert top() == origin and geometry() == end
    wheel(-120, Qt.NoScrollPhase, mouse=True)
    qtbot.waitUntil(lambda: top() < origin)
    qtbot.waitUntil(lambda: top() == origin)
    assert geometry() == end
    wheel(-50)
    qtbot.waitUntil(lambda: top() < origin)
    js("closeSearch()")
    qtbot.waitUntil(lambda: top() == origin and view._wheel_spring.rect.isEmpty())
