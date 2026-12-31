"""用离屏 Servo 验证浏览器外框、网页、聊天草稿与 MCP 的边界。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QPoint, Qt, QTimer

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tools.eol_guard import write_text_keep_eol

pytestmark = [pytest.mark.ui, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


@pytest.fixture
def browser(ui_app, qtbot, monkeypatch, tmp_path):
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    if "browser" not in registry._floating_cards:
        assert registry.load_plugin("system-browser", Path(__file__).resolve().parents[2] / "plugins/system-browser")
    from ui_plugin_system_browser import browser_window, data, paths
    from ui_plugin_system_browser.control_server import _run_js_sync

    from importlib import import_module

    service = import_module("plugins.system-browser.services")
    monkeypatch.setattr(service.library, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(data, "library", service.execute)
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(browser_window, "_CURRENT_CARD", None)
    card = browser_window.BrowserWindowCard()
    card.resize(520, 620)
    card.show()
    qtbot.waitUntil(lambda: card._shell.ready, timeout=15000)
    target = tmp_path / "example.html"
    write_text_keep_eol(
        target,
        """<!doctype html><meta charset="utf-8">
        <title>Demo &lt;img src=x&gt;</title><style>body{margin:0}button{width:120px;height:50px}</style>
        <button id="run" onclick="this.textContent='done'">测试按钮</button>
        <textarea id="editor"></textarea><select><option>one</option><option>two</option></select>
        <p>选中的一段文字</p>""",
    )

    def shell(script):
        return _run_js_sync(card._shell, script)

    shell(
        f"document.getElementById('search').value={json.dumps(target.as_uri())};document.getElementById('go').click()"
    )
    qtbot.waitUntil(lambda: card._current_view().title().startswith("Demo"), timeout=10000)
    qtbot.waitUntil(lambda: not card._entry["loading"])
    yield card, shell
    card.deleteLater()
    qtbot.waitUntil(lambda: sip.isdeleted(card))

    # 已接收的历史写入在卡片关闭后仍可能完成。必须在还原本场景的
    # data_dir / library 桩前排空，否则迟到写入会使用下一场景的数据目录。
    def writes_drained():
        with data._history_write_lock:
            return not data._history_writes and not data._history_write_running

    qtbot.waitUntil(writes_drained, timeout=5000)


def _call(name, **args):
    from ui_plugin_system_browser.mcp_handler import mcp_handle

    return mcp_handle({"name": "browser_" + name, "arguments": args})


def test_web_tabs_and_private_window(browser, qtbot):
    from ui_plugin_system_browser import browser_window
    from ui_plugin_system_browser.browser_window import _get_current_card
    from ui_plugin_system_browser.incognito import open_incognito_window

    card, shell = browser
    view = card._current_view()
    assert view.page().webChannel() is None
    # 浏览器不再自带内部标签条：DOM 里没有 #tabs / .tab
    assert shell("document.querySelectorAll('#tabs, .tab').length") == 0
    assert shell("document.getElementById('address').value") == card.current_url()
    # 收藏夹已移除：没有星标/收藏条；地址栏内改为外部浏览器打开按钮
    assert shell("document.getElementById('star') === null")
    assert shell("document.getElementById('favorites') === null")
    assert shell("document.querySelector('#omnibox #external') !== null")
    # 外框不再保留自己的新建标签页按钮；新标签 = 新工作台页签
    assert shell("document.querySelector('[data-act=new]') === null")
    card._new_tab("")
    # 新标签 = 新工作台页签（新 BrowserWindowCard），当前页切过去
    qtbot.waitUntil(lambda: len(browser_window.browser_cards()) == 2)
    second = _get_current_card()
    assert second is not card
    assert second._wb_tab_id and second._current_view() is not view
    # 关闭该工作台页签后，当前卡片回到原页
    second._close_card()
    qtbot.waitUntil(lambda: card in browser_window.browser_cards() and _get_current_card() is card)
    private = open_incognito_window(card)
    try:
        qtbot.waitUntil(lambda: private._shell.ready, timeout=15000)
        assert private._current_view()._isolated
        assert private._records == {}
        assert _get_current_card() is card
        assert "Demo" in _call("tabs")["text"]
    finally:
        private.close()
        qtbot.waitUntil(lambda: sip.isdeleted(private))


def test_ai_actions_and_takeover(browser, qtbot):
    from ui_plugin_system_browser.control_server import _run_js_sync
    from ui_plugin_system_browser.mcp_handler import MCP_TOOLS

    card, shell = browser
    view = card._current_view()
    snapshot = json.loads(_call("snapshot")["text"])
    target = snapshot["elements"][0]
    assert target["name"] == "测试按钮"
    assert _call("wait", selector=target["selector"])["text"] == "visible"
    assert _call("type", selector="#editor", text="草稿")["text"] == "updated"
    assert _call("press", key="Enter")["text"] == "Enter"
    assert _call("select", selector="select", value="two")["text"] == "updated"
    qtbot.waitUntil(lambda: _run_js_sync(view, "document.querySelector('textarea').value") == "草稿\n")
    assert _run_js_sync(view, "document.querySelector('select').value") == "two"
    assert _call("hover", selector="#run")["text"] == "hover"
    x, y = target["center"]
    assert _call("pointer", action="click", x=x, y=y)["text"] == "click"
    qtbot.waitUntil(lambda: "done" in _call("read")["text"])
    assert _call("pointer", action="drag", x=x, y=y, end_x=-10, end_y=30)["isError"]
    assert _call("click", selector="#run", index=10)["isError"]
    assert Path(_call("screenshot")["text"]).is_file()
    QTimer.singleShot(30, card.takeover)
    assert "接管" in _call("wait", selector=".missing")["text"]
    assert "接管" in _call("status")["text"]
    for tool in MCP_TOOLS:
        name = tool["name"].removeprefix("browser_")
        if name != "status":
            assert "接管" in _call(name)["text"]
    assert _call("resume")["isError"]
    assert card.manual
    shell("document.getElementById('menu').click()")
    qtbot.waitUntil(lambda: card._panel == "menu")
    shell("""(() => { const rows=[...document.querySelectorAll('#panel button')];
        const b=rows.find(x=>x.textContent.includes('恢复 AI 访问')); if(b)b.click(); return !!b; })()""")
    qtbot.waitUntil(lambda: not card.manual)
    assert "done" in _call("read")["text"]
    assert "请求" in _call("takeover", reason="请完成登录")["text"]
    assert card.manual
    qtbot.waitUntil(lambda: "请完成登录" in (shell("document.getElementById('panel').innerText") or ""))


def test_browser_status_floats_without_resizing_or_blocking_page(browser, qtbot):
    from PyQt5.QtCore import QEvent, QPointF
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QApplication

    from ui_plugin_system_browser.control_server import _run_js_sync

    card, _ = browser
    view = card._current_view()
    before = card._stack.geometry()
    _run_js_sync(view, "window.resizes=0;addEventListener('resize',()=>window.resizes++);true")
    card._set_status("已添加引用，可在输入框上方移除")
    qtbot.waitUntil(card._notice.isVisible)
    assert before.contains(card._notice.geometry())
    assert card._notice.testAttribute(Qt.WA_TransparentForMouseEvents)
    target = card.childAt(card._notice.geometry().center())
    assert target is view or view.isAncestorOf(target)
    point = card._notice.mapToGlobal(card._notice.rect().center())
    move = QMouseEvent(
        QEvent.MouseMove, QPointF(target.mapFromGlobal(point)), QPointF(point), Qt.NoButton, Qt.NoButton, Qt.NoModifier
    )
    QApplication.sendEvent(target, move)
    assert card._notice.isHidden()
    card._set_status("缩放 110%")
    qtbot.wait(150)
    assert card._notice.text() == "缩放 110%"
    assert before == card._stack.geometry()
    card._notice.timer.start(40)
    qtbot.waitUntil(card._notice.isHidden)
    assert card._stack.geometry() == before
    assert _run_js_sync(view, "window.resizes") == 0


def test_chat_context_and_picker(browser, ui_app, qtbot, tmp_path):
    from ui_plugin_system_browser.control_server import _run_js_sync

    card, shell = browser
    chat = ui_app["chat_window"]
    chat._clear_attachments()
    chat.input_area.setPlainText("现有问题")
    view = card._current_view()
    _run_js_sync(view, "getSelection().selectAllChildren(document.querySelector('p'))")
    shell("document.getElementById('share').click()")
    qtbot.waitUntil(lambda: bool(shell("document.querySelector('#panel textarea') !== null")))
    shell("""document.querySelector('textarea').value='请解释';
        document.querySelector('#panel input').checked=true;
        document.querySelector('#panel .primary').click()""")
    qtbot.waitUntil(lambda: len(chat._attachments) == 1)
    qtbot.waitUntil(card._notice.isVisible)
    assert card._stack.geometry().contains(card._notice.geometry())
    draft = chat.input_area.toPlainText()
    assert draft.startswith("现有问题\n请解释[[选文")
    assert chat.input_area.inline_file_paths() == chat._attachments
    expanded = chat._build_user_text_with_attachments(draft)
    assert "选中的一段文字" in expanded
    assert str(tmp_path / "screenshots") in expanded
    _run_js_sync(view, "document.getElementById('run').style.fontFamily='quote-cjk-patch, Inter, system-ui, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif'")
    shell("document.getElementById('pick').click()")
    qtbot.waitUntil(card._design_mode.is_active)
    qtbot.waitUntil(lambda: _run_js_sync(view, "!!window.__drifoxAnnot && !!document.getElementById('drifox-annot-host')"))
    qtbot.mouseClick(view.focusProxy(), Qt.LeftButton, pos=QPoint(20, 20))
    qtbot.waitUntil(lambda: _run_js_sync(view, "document.querySelectorAll('.drifox-annot-badge').length") == 1)
    _run_js_sync(view, "document.querySelector('.drifox-annot-save').click()")
    qtbot.waitUntil(lambda: _run_js_sync(view, "document.querySelectorAll('.drifox-annot-badge').length") == 0)
    qtbot.mouseClick(view.focusProxy(), Qt.LeftButton, pos=QPoint(20, 20))
    qtbot.waitUntil(lambda: _run_js_sync(view, "document.querySelectorAll('.drifox-annot-badge').length") == 1)
    assert _run_js_sync(view, "getComputedStyle(document.querySelector('.drifox-annot-box')).display") == "none"
    _run_js_sync(view, "document.querySelector('.drifox-annot-badge').dispatchEvent(new MouseEvent('mouseenter'))")
    assert _run_js_sync(view, "getComputedStyle(document.querySelector('.drifox-annot-box')).display") == "block"
    _run_js_sync(view, "document.querySelector('.drifox-annot-badge').dispatchEvent(new MouseEvent('mouseleave'))")
    assert _run_js_sync(view, "getComputedStyle(document.querySelector('.drifox-annot-box')).display") == "none"
    assert _run_js_sync(view, "getComputedStyle(document.querySelector('.drifox-annot-delete')).display") == "none"
    _run_js_sync(view, "document.querySelector('.drifox-annot-config-toggle').click()")
    assert _run_js_sync(view, "getComputedStyle(document.querySelector('.drifox-annot-config')).display") == "block"
    assert _run_js_sync(view, "Array.from(document.querySelectorAll('.drifox-annot-style-input, .drifox-annot-style-select')).every(function(e){return e.getBoundingClientRect().height <= 29;})")
    assert _run_js_sync(view, "document.querySelectorAll('.drifox-annot-style-input')[3].value") == "1"
    assert _run_js_sync(view, "document.querySelector('.drifox-annot-style-select').value.indexOf('quote-cjk-patch') >= 0")
    assert _run_js_sync(view, "document.querySelector('.drifox-annot-style-select').selectedOptions[0].textContent === 'quote-cjk-patch'")
    assert _run_js_sync(view, "getComputedStyle(document.querySelector('.drifox-annot-style-select')).whiteSpace") == "nowrap"
    _run_js_sync(view, "document.querySelector('.drifox-annot-input').value='按钮改大'")
    _run_js_sync(view, "document.querySelector('.drifox-annot-save').click()")
    qtbot.waitUntil(lambda: _run_js_sync(view, "getComputedStyle(document.querySelector('.drifox-annot-editor')).display") == "none")
    _run_js_sync(view, "document.querySelector('.drifox-annot-badge').click()")
    qtbot.waitUntil(lambda: _run_js_sync(view, "getComputedStyle(document.querySelector('.drifox-annot-editor')).display") == "block")
    assert _run_js_sync(view, "getComputedStyle(document.querySelector('.drifox-annot-delete')).display") != "none"
    assert _run_js_sync(view, "document.querySelector('.drifox-annot-input').value") == "按钮改大"
    toolbar_text = _run_js_sync(view, "document.querySelector('.drifox-annot-toolbar').innerText") or ""
    assert "正在批注 · 1" in toolbar_text
    _run_js_sync(view, "document.querySelector('.drifox-annot-send').click()")
    qtbot.waitUntil(lambda: len(chat._attachments) == 2)
    first, second = chat._attachments
    assert chat.input_area.inline_file_paths() == [first, second]
    assert Path(first).stem.startswith("选文") and Path(second).stem.startswith("页面批注")
    assert chat._attach_container.isHidden()
    expanded = chat._build_user_text_with_attachments(chat.input_area.toPlainText())
    assert "button#run" in expanded
    assert "测试按钮" in expanded
    assert "备注：按钮改大" in expanded
    assert "正在批注" not in expanded
    assert "done" not in _call("read")["text"]
    card.escape()
    assert not card._design_mode.is_active()
    chat._remove_attachment(first)
    assert len(chat._attachments) == 1
    expanded = chat._build_user_text_with_attachments(draft)
    assert "选中的一段文字" not in expanded
    assert str(tmp_path / "screenshots") not in expanded
    assert "button#run" in expanded
    chat._remove_attachment(second)
    assert chat._attachments == []
    assert chat.input_area.toPlainText() == "现有问题\n请解释"
    assert chat._build_user_text_with_attachments(chat.input_area.toPlainText()) == "现有问题\n请解释"
    chat.input_area.clear()


def test_context_overflow_remove_and_restore(ui_app, qtbot, tmp_path):
    from plugins.qt_frontend.capabilities.ui_core import _input_write

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    chat._clear_attachments()
    area = chat.input_area
    area.clear()
    regular = tmp_path / "regular.md"
    write_text_keep_eol(regular, "普通附件不应读取正文")
    area.insert_file_mention(str(regular))
    chat._on_files_dropped([str(regular)])
    write = _input_write(chat)
    try:
        for n in range(13):
            write("", append=True, focus=False, context_title="元素 · 同名", context_text=f"引用 {n} [[raw]]")
        assert area._file_mention_at(0) == str(regular)
        draft = area.toPlainText()
        sent = chat._build_user_text_with_attachments(draft)
        assert str(regular) in sent and "普通附件不应读取正文" not in sent
        assert "引用 12 [[raw]]" in sent
        assert len(set(chat._attachments)) == 14
        assert chat._rendered_chips() == ([], None)
        assert area.inline_file_paths() == chat._attachments
        # 同名引用按真实对象删除，不能错误移除第一份。
        cursor = area.textCursor()
        cursor.movePosition(cursor.End)
        cursor.movePosition(cursor.Left, cursor.KeepAnchor, 2)
        cursor.removeSelectedText()
        assert len(chat._attachments) == 13
        sent = chat._build_user_text_with_attachments(draft)
        assert "引用 12 [[raw]]" not in sent and "引用 11 [[raw]]" in sent
        assert area._file_mention_at(0) == str(regular)
        chat._remove_attachment(chat._attachments[-1])
        assert area.inline_file_paths() == chat._attachments
        paths = chat._attachments.copy()
        chat._clear_attachments()
        chat._on_history_attachments_restored(paths)
        assert "引用 10 [[raw]]" in chat._build_user_text_with_attachments(draft)
    finally:
        chat._clear_attachments()
        area.clear()


def test_browser_mcp_discovery_and_tool_execution(browser, qtbot, monkeypatch):
    """使用聊天端同一个客户端，覆盖配置发现、HTTP、工作线程派发和真实网页。"""
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.tool_backend.toolkit import get_builtin_tools_schema
    from plugins.tool_backend.toolkit.mcp_tools import MCPClientManager

    card, _ = browser
    root = Path(__file__).resolve().parents[2] / "plugins/system-browser"
    manager = PluginManager()
    plugin = manager._scan_one_plugin_dir(root, "system", activate=False)
    assert plugin is not None and plugin.has_component("mcp")
    manager._plugins[plugin.name] = plugin
    monkeypatch.setattr(manager, "_get_enabled_set", lambda: {plugin.name})
    (config,) = manager.get_mcp_servers()
    assert config["name"] == "browser" and config["url"] == "${LOCAL_MCP}/browser"
    # 设置面板会将本机开关写回插件目录。仅在离屏测试客户端启用，不改磁盘配置。
    config = {**config, "enabled": True}
    client = MCPClientManager.get_instance()
    # 客户端会在实际派发前重新读取开关，隔离配置要同时覆盖连接与调用两个阶段。
    monkeypatch.setattr(client, "_configured_servers", lambda: [config])
    ready = []
    if "browser" not in client.get_tool_schemas_by_server():
        client.connect_server_background("browser", config, lambda *args: ready.append(args))
        qtbot.waitUntil(lambda: bool(ready), timeout=15000)
        assert ready[0][1], ready

    schemas = get_builtin_tools_schema(agent_manager=object(), builtin_tools=SimpleNamespace(mcp_manager=client))
    names = {s["function"]["name"] for s in schemas if s["function"]["name"].startswith("mcp__browser__")}
    assert len(names) == 22
    with ThreadPoolExecutor(max_workers=1) as pool:

        def call(action, **args):
            name = "mcp__browser__browser_" + action
            assert name in names
            result = pool.submit(client.call_tool_sync, name, args, timeout=10)
            qtbot.waitUntil(result.done, timeout=15000)
            return result.result()

        assert call("click", selector="#run").success
        assert "done" in call("read").content
        assert call("takeover", reason="请手动接管").success
        assert card.manual and not call("snapshot").success
        card.resume()
        assert call("snapshot").success
        monkeypatch.setattr(client, "_configured_servers", lambda: [{**config, "enabled": False}])
        assert not call("click", selector="#run").success


def test_password_prompt_after_login_submit(browser, qtbot, monkeypatch, tmp_path):
    """登录表单提交后应出现保存提示，密码不得进入开发工具输出。"""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from ui_plugin_system_browser.control_server import _run_js_sync

    html = b"""<!doctype html><meta charset=utf-8>
    <form id=login><input id=username autocomplete=username>
    <input id=password type=password><button id=submit>Sign in</button></form>
    <script>document.querySelector('form').addEventListener('submit', event => event.preventDefault())</script>"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    card, _shell = browser
    try:
        card._navigate_to_url(f"http://127.0.0.1:{server.server_port}/login")
        qtbot.waitUntil(lambda: not card._entry["loading"])
        view = card._current_view()
        qtbot.waitUntil(lambda: "login" in view.url().toString())
        assert _run_js_sync(view, "typeof window.__drifoxFillCredentials") == "function"
        visible_fields = _run_js_sync(
            view,
            """(() => {
          const p = document.getElementById('password');
          return [p.type, p.disabled, p.getClientRects().length, p.form?.id,
                  document.getElementById('submit').type];
        })()""",
        )
        assert visible_fields == ["password", False, 1, "login", "submit"]
        _run_js_sync(
            view,
            "document.getElementById('username').value='alice';"
            "document.getElementById('password').value='secret';"
            "document.getElementById('submit').click()",
        )
        qtbot.waitUntil(lambda: card._panel == "passwordSave", timeout=5000)
        qtbot.waitUntil(
            lambda: "保存网页密码" in _run_js_sync(card._shell, "document.getElementById('panel').innerText")
        )
        assert len(card._pending_passwords) == 1
        prompt_id = next(iter(card._pending_passwords))
        pending = card._pending_passwords[prompt_id]
        assert pending["username"] == "alice" and pending["password"] == "secret"

        from ui_plugin_system_browser import credentials, data

        class FakeKeyring:
            def __init__(self):
                self.values = {}

            def get_password(self, service, account):
                return self.values.get((service, account))

            def set_password(self, service, account, secret):
                self.values[(service, account)] = secret

            def delete_password(self, service, account):
                self.values.pop((service, account), None)

        keyring = FakeKeyring()
        monkeypatch.setattr(credentials, "_keyring", lambda: keyring)
        card._save_password(prompt_id)
        rows = data.query_saved_passwords(card._origin(view.url().toString()))
        assert len(rows) == 1 and rows[0]["username"] == "alice"
        assert b"secret" not in (tmp_path / "browser.db").read_bytes()
        card._fill_password(rows[0]["id"])
        filled = _run_js_sync(
            view, "[document.getElementById('username').value,document.getElementById('password').value]"
        )
        assert filled == ["alice", "secret"]
        card.open_panel("passwords")
        qtbot.waitUntil(lambda: "alice" in _run_js_sync(card._shell, "document.getElementById('panel').innerText"))
        card._remove_password(rows[0]["id"])
        assert data.query_saved_passwords() == []
        assert keyring.values == {}
        monkeypatch.setattr(credentials, "_keyring", lambda: None)
        card.open_panel("passwords")
        qtbot.waitUntil(
            lambda: "系统钥匙串不可用" in _run_js_sync(card._shell, "document.getElementById('panel').innerText")
        )
        card.dismiss()
        assert not card._pending_passwords
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def remote_page():
    """只在回环地址提供远程网页与请求测试资源。"""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    html = b"""<!doctype html><meta charset=utf-8><title>Inspector demo</title>
    <main id=inspect-me>DOM probe content</main>"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"asset" if self.path == "/asset" else html
            self.send_response(200)
            self.send_header("Content-Type", "text/plain" if self.path == "/asset" else "text/html")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_devtools_shows_remote_dom_console_and_network(browser, qtbot, remote_page):
    """开发工具在远程页显示 DOM、控制台和请求数据。"""
    from ui_plugin_system_browser.control_server import _run_js_sync

    card, shell = browser
    card._navigate_to_url(remote_page)
    qtbot.waitUntil(lambda: not card._entry["loading"])
    view = card._current_view()
    card.open_devtools()
    qtbot.waitUntil(
        lambda: "DOM probe content" in _run_js_sync(card._shell, "document.getElementById('source').textContent"),
        timeout=5000,
    )
    _run_js_sync(view, "console.warn('devtools-probe')")
    qtbot.waitUntil(
        lambda: "devtools-probe" in _run_js_sync(card._shell, "document.getElementById('console').textContent"),
        timeout=5000,
    )
    _run_js_sync(view, "fetch('/asset').then(() => true)")
    qtbot.waitUntil(
        lambda: "/asset" in _run_js_sync(card._shell, "document.getElementById('network').textContent"),
        timeout=5000,
    )
    card.open_devtools()
    qtbot.waitUntil(lambda: not card._tools)


def test_devtools_preserves_console_and_marks_unknown_status(browser, qtbot, remote_page):
    """原生控制台只记录一次，不额外调用页面的序列化钩子。"""
    from ui_plugin_system_browser.control_server import _run_js_sync

    card, shell = browser
    card._navigate_to_url(remote_page)
    qtbot.waitUntil(lambda: not card._entry["loading"])
    view = card._current_view()
    _run_js_sync(view, "window.originalLog = console.log; true")
    card.open_devtools()
    qtbot.waitUntil(lambda: "DOM probe content" in shell("document.getElementById('source').textContent"))
    assert _run_js_sync(view, "console.log === window.originalLog") is True
    assert _run_js_sync(view, """(() => {
        let calls = 0;
        console.log('single-probe', {toJSON(){ calls++; return 'unused' }});
        return calls;
    })()""") == 0
    console = "document.getElementById('console').textContent"
    qtbot.waitUntil(lambda: "single-probe" in shell(console))
    card._inspector.diagnostic("network", "data:text/plain,inline-probe")
    card._inspector._network_item({"url": remote_page + "no-status"})
    network = "document.getElementById('network').textContent"
    qtbot.waitUntil(lambda: "no-status" in shell(network))
    assert "状态未知" in shell(network)
    assert "inline-probe" not in shell(console)
    assert shell(console).count("single-probe") == 1
    card.open_devtools()


def test_turnstile_external_keeps_route_only_on_click(browser, qtbot, monkeypatch, remote_page):
    """动态加载的验证框只提示用户，离开注册界面时还原地址栏。"""
    from ui_plugin_system_browser import external_open
    from ui_plugin_system_browser.control_server import _run_js_sync

    opened = []
    monkeypatch.setattr(external_open, "_shell_open", lambda url: opened.append(url) or True)
    card, shell = browser
    url = remote_page + "?lang=zh#/submit/q-abc"
    card._navigate_to_url(url)
    qtbot.waitUntil(lambda: not card._entry["loading"] and card.current_url() == url)
    view = card._current_view()
    button = "document.getElementById('external')"
    assert shell(button + ".textContent") == ""
    _run_js_sync(view, """
        window.turnstile = {};
        const field = document.createElement('input');
        field.type = 'hidden';
        field.name = 'cf-turnstile-response';
        Object.defineProperty(field, 'value', {get() {window.readField = true; return ''}});
        document.body.append(field);
    """)
    qtbot.waitUntil(lambda: shell(button + ".textContent") == "系统打开", timeout=3500)
    assert "登录状态" in shell(button + ".title")
    assert _run_js_sync(view, "!!window.readField") is False
    assert opened == []
    shell(button + ".click()")
    qtbot.waitUntil(lambda: opened == [url])
    card.resize(320, 500)
    qtbot.waitUntil(lambda: shell("window.innerWidth") == 320)
    assert shell("document.getElementById('menu').getBoundingClientRect().right <= innerWidth")
    assert shell("document.getElementById('address').clientWidth > 40")
    _run_js_sync(view, "document.getElementsByName('cf-turnstile-response')[0].remove()")
    qtbot.waitUntil(lambda: shell(button + ".textContent") == "")
    _run_js_sync(view, "document.body.classList.add('cf-turnstile')")
    qtbot.waitUntil(lambda: shell(button + ".textContent") == "系统打开")
    card._open_in_place()
    qtbot.waitUntil(lambda: shell(button + ".disabled") and not shell(button + ".textContent"))
    assert opened == [url]


def test_turnstile_console_explains_only_exact_error_codes(browser, qtbot, remote_page):
    from ui_plugin_system_browser.control_server import _run_js_sync

    card, shell = browser
    card._navigate_to_url(remote_page)
    qtbot.waitUntil(lambda: not card._entry["loading"])
    view = card._current_view()
    card.open_devtools()
    console = "document.getElementById('console').textContent"
    qtbot.waitUntil(lambda: "DOM probe content" in shell("document.getElementById('source').textContent"))
    _run_js_sync(view, "console.warn('[Cloudflare Turnstile] Error: 600010. extra')")
    qtbot.waitUntil(lambda: "600010. extra" in shell(console))
    assert "通用验证失败" not in shell(console)
    _run_js_sync(view, "console.warn('[Cloudflare Turnstile] Error: 600010.')")
    qtbot.waitUntil(lambda: "通用验证失败" in shell(console), timeout=3500)
    assert "600010.  通用验证失败" in shell(console)
    assert "debug.challenges.cloudflare.com" in shell(console)
    assert "系统浏览器" not in shell(console)
    assert card.current_url() == remote_page
    _run_js_sync(view, "console.warn('[Cloudflare Turnstile] Error: 110200.')")
    qtbot.waitUntil(lambda: "域名" in shell(console))
    _run_js_sync(view, "console.error('[Cloudflare Turnstile] Error: 200500')")
    qtbot.waitUntil(lambda: "challenges.cloudflare.com" in shell(console))
    assert "系统打开" not in shell("document.getElementById('external').textContent")
    card.open_devtools()


def test_narrow_browser_and_keyboard_history(browser, qtbot, monkeypatch, ui_capture):
    card, shell = browser
    card.resize(320, 500)
    qtbot.waitUntil(lambda: shell("window.innerWidth") == 320)
    assert shell("document.getElementById('menu').getBoundingClientRect().right <= innerWidth")
    card.open_panel("downloads")
    qtbot.waitUntil(lambda: shell("document.activeElement.id") == "filter")
    assert shell("document.getElementById('panel').scrollWidth <= document.getElementById('panel').clientWidth")
    ui_capture(card, "downloads-narrow")
    shell("""
        window.oldFilter = document.getElementById("filter");
        oldFilter.value = "report";
        oldFilter.setSelectionRange(2, 4);
        document.querySelector('.record-controls button').click();
    """)
    qtbot.waitUntil(lambda: shell("document.getElementById('filter') !== window.oldFilter"))
    assert shell("document.getElementById('filter').value") == "report"
    assert shell("document.getElementById('filter').selectionStart") == 2
    assert shell("document.getElementById('filter').selectionEnd") == 4
    action = "document.querySelector('.record-controls button:last-child')"
    assert shell(action + ".textContent") == "清除筛选"
    ui_capture(card, "downloads-filter")
    shell(action + ".click()")
    assert shell("document.activeElement.id") == "filter"
    assert shell("document.getElementById('filter').value") == ""
    assert shell(action + ".textContent") == "清空全部"
    card.dismiss()
    card.focus_address()
    qtbot.waitUntil(lambda: shell("document.activeElement.id") == "address")
    opened = []
    monkeypatch.setattr(card, "_navigate_to_url", opened.append)
    shell("""
        window.receive("records", ["history", [
            {title:"示例一",url:"https://first.invalid/"},
            {title:"示例二",url:"https://second.invalid/"}
        ],""]);
        document.getElementById("address").value = "示例";
        document.getElementById("address").dispatchEvent(new Event("input"));
    """)
    qtbot.waitUntil(lambda: shell("document.querySelectorAll('#panel .item').length") == 2)
    editor = card._shell.focusProxy() or card._shell
    qtbot.keyClick(editor, Qt.Key_Down)
    qtbot.waitUntil(lambda: shell("document.querySelector('.key-active')?.id") == "suggest-1")
    qtbot.keyClick(editor, Qt.Key_Up)
    qtbot.waitUntil(lambda: shell("document.querySelector('.key-active')?.id") == "suggest-2")
    assert shell("document.getElementById('address').value") == "示例"
    ui_capture(card, "history-suggestions")
    qtbot.keyClick(editor, Qt.Key_Return)
    qtbot.waitUntil(lambda: opened == ["https://second.invalid/"])
    qtbot.waitUntil(lambda: not card._panel)
    assert not shell("document.getElementById('address').hasAttribute('aria-activedescendant')")


def test_history_filter_keyboard_opens_local_page(browser, qtbot, tmp_path, ui_capture):
    from ui_plugin_system_browser import data

    card, shell = browser
    for name in ("alpha", "beta"):
        page = tmp_path / f"{name}.html"
        write_text_keep_eol(page, f"<!doctype html><title>guide-{name}</title>")
        data.record_history(page.as_uri(), f"guide-{name}")
    card.open_panel("history")
    qtbot.waitUntil(lambda: shell("document.activeElement.id") == "filter")
    qtbot.waitUntil(lambda: shell("document.getElementById('panel').textContent.includes('guide-beta')"))
    editor = card._shell.focusProxy() or card._shell
    qtbot.waitUntil(lambda: editor.testAttribute(Qt.WA_InputMethodEnabled))
    qtbot.keyClicks(editor, "guide")
    qtbot.waitUntil(lambda: shell("document.querySelectorAll('#panel .item').length") == 2)
    qtbot.keyClick(editor, Qt.Key_Down)
    qtbot.keyClick(editor, Qt.Key_Up)
    qtbot.waitUntil(lambda: shell("document.querySelectorAll('#panel .item')[1].classList.contains('key-active')"))
    ui_capture(card, "browser-history-keyboard")
    assert shell("document.getElementById('filter').value") == "guide"
    qtbot.keyClicks(editor, "-beta")
    qtbot.waitUntil(lambda: shell("document.querySelectorAll('#panel .item').length") == 1)
    assert not shell("document.getElementById('filter').hasAttribute('aria-activedescendant')")
    qtbot.keyClick(editor, Qt.Key_Return)
    qtbot.waitUntil(lambda: card._current_view().title() == "guide-beta")
    assert not card._panel


def test_retry_download_after_not_found_preserves_existing_file(browser, tmp_path, qtbot, monkeypatch):
    import gc
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from PyQt5.QtWidgets import QFileDialog, QWidget

    from ui_plugin_system_browser import data, downloads

    card, shell = browser
    target = tmp_path / "note.txt"
    target.write_bytes(b"old")
    payload = b"recovered" * 40000
    cancelled_payload = b"must-not-overwrite" * 40000
    partial_started = threading.Event()
    release_partial = threading.Event()

    class DownloadServer(ThreadingHTTPServer):
        # Qt 可以建立连接后在发送完整请求前取消。单线程 HTTPServer 会
        # 在该连接上阻塞 shutdown；每条测试连接必须自行有界退出。
        daemon_threads = False

        def get_request(self):
            conn, address = super().get_request()
            conn.settimeout(4.0)
            return conn, address

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if not self.server.available:
                self.send_error(404)
                return
            body = cancelled_payload if self.server.hold_partial else payload
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                if self.server.hold_partial:
                    self.wfile.write(body[:65536])
                    self.wfile.flush()
                    partial_started.set()
                    if not release_partial.wait(5):
                        return
                    self.wfile.write(body[65536:])
                else:
                    self.wfile.write(body)
            except OSError:
                # 被测试的取消操作允许对端在发送余下数据时关闭连接。
                pass

    server = DownloadServer(("127.0.0.1", 0), Handler)
    server.available = False
    server.hold_partial = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    owner = None
    try:
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(target), ""))
        url = f"http://127.0.0.1:{server.server_port}/note.txt"
        downloads.save_link(card, url)
        # 原生请求尚未回调时，包装和局部函数仍须存活。
        gc.collect()
        card.open_panel("downloads")
        retry = """document.querySelector('[aria-label="重新下载 note.txt"]')"""
        qtbot.waitUntil(lambda: shell("!!" + retry))
        assert target.read_bytes() == b"old"
        qtbot.waitUntil(lambda: card._notice.isVisible() and "404" in card._notice.text())
        server.available = True
        shell(retry + ".click()")
        qtbot.waitUntil(lambda: target.read_bytes() == payload)
        qtbot.waitUntil(lambda: shell("document.querySelector('.record').textContent.includes('完成')"))
        assert [row["state"] for row in data.query_downloads()] == ["finished", "interrupted"]
        qtbot.waitUntil(lambda: not card._network_manager._active_downloads)

        # 关窗取消另一个未完成的下载，不能覆盖已有文件，也不能回调已销毁的窗口。
        server.hold_partial = True
        owner = QWidget(card)
        downloads.save_link(owner, url)
        pending = owner._network_manager._active_downloads
        assert len(pending) == 1
        received = threading.Event()
        next(iter(pending.values())).readyRead.connect(received.set)
        qtbot.waitUntil(lambda: partial_started.is_set() and received.is_set(), timeout=3000)
        assert target.read_bytes() == payload
        sip.delete(owner)
        assert not pending and target.read_bytes() == payload
        rows = data.query_downloads()
        assert [row["state"] for row in rows] == ["interrupted", "finished", "interrupted"]
        assert 0 < rows[0]["bytes_received"] < len(cancelled_payload)
    finally:
        if owner is not None and not sip.isdeleted(owner):
            sip.delete(owner)
        release_partial.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()
