"""用离屏 Servo 验证浏览器外框、网页、聊天草稿与 MCP 的边界。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QPoint, Qt, QTimer

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from app.widgets.servo_view import servo_host_path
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

    monkeypatch.setattr(data, "data_dir", lambda: tmp_path)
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
    qtbot.waitUntil(lambda: not card._views[0]["loading"])
    yield card, shell
    card.deleteLater()
    qtbot.waitUntil(lambda: sip.isdeleted(card))


def _call(name, **args):
    from ui_plugin_system_browser.mcp_handler import mcp_handle

    return mcp_handle({"name": "browser_" + name, "arguments": args})


def test_web_tabs_and_private_window(browser, qtbot):
    from ui_plugin_system_browser.browser_window import _get_current_card
    from ui_plugin_system_browser.incognito import open_incognito_window

    card, shell = browser
    view = card._current_view()
    assert view.page().webChannel() is None
    assert shell("document.querySelectorAll('#tabs img').length") == 0
    assert shell("document.getElementById('address').value") == card.current_url()
    shell("document.getElementById('star').click()")
    qtbot.waitUntil(lambda: bool(card._records.get("bookmarks")))
    qtbot.waitUntil(lambda: card._header > 84)
    shell("document.querySelector('[data-act=new]').click()")
    qtbot.waitUntil(lambda: card.home and len(card._views) == 2)
    qtbot.waitUntil(lambda: shell("document.querySelectorAll('.tab').length") == 2)
    shell("document.querySelector('.tab button').click()")
    qtbot.waitUntil(lambda: card._current_view() is view)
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
    shell("document.getElementById('control').click()")
    qtbot.waitUntil(lambda: card._panel == "agent")
    qtbot.waitUntil(lambda: bool(shell("document.querySelector('#panel .primary') !== null")))
    shell("document.querySelector('#panel .primary').click()")
    qtbot.waitUntil(lambda: not card.manual)
    assert "done" in _call("read")["text"]
    assert "请求" in _call("takeover", reason="请完成登录")["text"]
    assert card.manual
    qtbot.waitUntil(lambda: "请完成登录" in (shell("document.getElementById('panel').innerText") or ""))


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
    draft = chat.input_area.toPlainText()
    assert draft == "现有问题\n请解释"
    expanded = chat._build_user_text_with_attachments(draft)
    assert "选中的一段文字" in expanded
    assert str(tmp_path / "screenshots") in expanded
    shell("document.getElementById('pick').click()")
    qtbot.waitUntil(card._design_mode.is_active)
    qtbot.mouseClick(view.focusProxy(), Qt.LeftButton, pos=QPoint(20, 20))
    qtbot.waitUntil(lambda: len(chat._attachments) == 2)
    assert chat.input_area.toPlainText() == draft
    first, second = (chat._attach_layout.itemAt(i).widget() for i in range(2))
    assert first._label.text().startswith("选文")
    assert second._label.text().startswith("元素 1")
    assert "测试按钮" in second.toolTip()
    expanded = chat._build_user_text_with_attachments(draft)
    assert "button#run" in expanded
    assert "测试按钮" in expanded
    assert str(tmp_path / "picks") in expanded
    assert "done" not in _call("read")["text"]
    card.escape()
    assert not card._design_mode.is_active()
    first._close_btn.click()
    assert len(chat._attachments) == 1
    expanded = chat._build_user_text_with_attachments(draft)
    assert "选中的一段文字" not in expanded
    assert str(tmp_path / "screenshots") not in expanded
    assert "button#run" in expanded
    chat._attach_layout.itemAt(0).widget()._close_btn.click()
    assert chat._attachments == []
    assert chat.input_area.toPlainText() == draft
    assert chat._build_user_text_with_attachments(draft) == draft
    chat.input_area.clear()


def test_context_overflow_remove_and_restore(ui_app, qtbot, tmp_path):
    from app.plugins.capabilities.providers.ui_core import _input_write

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
        page_one, more = chat._rendered_chips()
        assert len(page_one) == 12
        qtbot.mouseClick(more, Qt.LeftButton)
        page_two, more = chat._rendered_chips()
        assert page_two == chat._attachments[12:]
        chat._attach_layout.itemAt(1).widget()._close_btn.click()
        sent = chat._build_user_text_with_attachments(draft)
        assert "引用 12 [[raw]]" not in sent and "引用 11 [[raw]]" in sent
        assert area._file_mention_at(0) == str(regular)
        chat._attach_layout.itemAt(0).widget()._close_btn.click()
        assert chat._rendered_chips() == (page_one, None)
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

    from app.plugins.managers.plugin_manager import PluginManager
    from app.tools import get_builtin_tools_schema
    from app.tools.mcp_tools import MCPClientManager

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
