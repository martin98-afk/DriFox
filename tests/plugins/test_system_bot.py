"""系统 Bot 通过真实 UI 插件入口挂载。模型和数据均隔离。"""

import json
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from plugins.model_backend.contracts.stream_sink import StreamEvent
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.servo_view import servo_host_path

ROOT = Path(__file__).resolve().parents[2] / "plugins" / "system-bot"


@pytest.fixture
def bot(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    reg = UIPluginRegistry.get_instance()
    assert reg.load_plugin("system-bot", ROOT)
    ui = sys.modules["ui_plugin_system_bot"]
    monkeypatch.setattr(ui.model, "resolve", lambda bot: {"模型名称": bot["name"]})
    yield ui
    reg.unload_plugin("system-bot")


def test_bundled_avatar_inventory():
    from PIL import Image

    assets = ROOT / "web/assets/avatars"
    for filename in [*(f"{n:02}.png" for n in range(1, 36)), *(f"custom-{n:03}.webp" for n in range(1, 80))]:
        with Image.open(assets / filename) as avatar:
            assert avatar.size == (256, 256)
            avatar.verify()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_first_show_decodes_local_avatars_without_inlining_panel(bot, qtbot, monkeypatch):
    sizes = []
    web = bot.webview.WebView
    original = web.setHtml

    def record(view, html, base):
        sizes.append(len(html))
        return original(view, html, base)

    monkeypatch.setattr(web, "setHtml", record)
    c = bot.controller()
    c.current["avatar"] = {"shape": "pi-cloud"}
    c.data["bots"].append(bot.store.new_bot("B"))
    c.data["bots"][-1]["avatar"] = {"shape": "pi-custom-079"}
    side = bot.webview.Sidebar()
    qtbot.addWidget(side)
    side.resize(280, 640)
    side.show()
    wait_web(qtbot, side)
    qtbot.waitUntil(
        lambda: bool(
            evaluate(
                qtbot,
                side,
                """
            const images = [...root.querySelectorAll('img.bt-raster')];
            return ['01.png', 'custom-079.webp'].every(name => images.some(
                image => image.src.endsWith('/assets/avatars/' + name) && image.naturalWidth === 256
            ));
        """,
            )
        )
    )
    assert sizes and max(sizes) < 64 * 1024


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_web_tab(bot, qtbot, monkeypatch):
    from drifox_zero.contracts.manifest_schema import validate_manifest
    from plugins.extension_host.managers.plugin_manager import PluginInfo, PluginManager

    manifest, warnings = validate_manifest(json.loads((ROOT / ".drifox-plugin/plugin.json").read_bytes()))
    assert not warnings
    plugin = PluginInfo("system-bot", manifest, ROOT, "system")
    assert set(plugin.icon_config or {}) == {"light", "dark"}
    monkeypatch.setitem(PluginManager.get_instance()._plugins, plugin.name, plugin)
    from plugins.qt_frontend.widgets.tab_manager_window import CHAT_TAB_ID, TabManagerWindow

    TabManagerWindow._instance = None
    tm = TabManagerWindow.create_instance()
    try:
        tm.complete_construction()
        qtbot.addWidget(tm)
        tm.resize(1220, 820)
        c = bot.controller()
        c.current["name"] = "Chief"
        for name, role in [("小林", "产品设计"), ("墨墨", "技术写作"), ("阿泽", "研发工程师")]:
            c.api.invoke("team.bot.save", dict(name=name, roleLabel=role))
        c.api.invoke("team.room.save", dict(name="项目讨论组", members=[b["id"] for b in c.data["bots"]]))
        c.current["chat"].extend(
            [
                bot.store.line("User", "今天的版本有什么更新？"),
                bot.store.line(
                    "Chief",
                    "Bot 现在支持流式回复了。\n\n你可以在左边切换智能体，也可以在群聊里用 @ 指定成员回答。切换回来时，没发送的草稿会保留。",
                    botId=c.current["id"],
                ),
            ]
        )
        c.data["bots"][2]["unread"] = True
        tm.show()
        tm._sync_plugin_titlebar_tabs()
        reg = UIPluginRegistry.get_instance()
        tm.activate_registered_titlebar_tab("system-bot")
        panel = tm._tab_panel
        qtbot.waitUntil(lambda: panel.active_titlebar_list_id == "system-bot")
        chat = reg.get_floating_card_widget("system-bot")
        assert chat is not None
        qtbot.waitUntil(chat.isVisible)
        sidebar = panel._titlebar_list_widgets["system-bot"]
        assert sidebar.c is chat.c
        wait_web(qtbot, sidebar)
        wait_web(qtbot, chat)
        assert evaluate(qtbot, sidebar, "return root.querySelector('.bt-tile').textContent.includes('Chief')")
        assert evaluate(qtbot, chat, "return root.querySelector('.sidebar').offsetWidth===0")
        tm.titleBar._sidebar_btn.click()
        qtbot.waitUntil(lambda: panel.width() == panel._collapsed_min_width and not panel._animating)
        assert evaluate(
            qtbot,
            sidebar,
            """
            const tile = root.querySelector('.bt-tile').getBoundingClientRect();
            const avatars = root.querySelectorAll('#list [data-id] > :is(.bt-mark,.bt-cluster)');
            return avatars.length===5 && root.getElementById('new').getBoundingClientRect().bottom<=tile.top &&
                [...avatars].every(n=>{const r=n.getBoundingClientRect();
                    return r.width>0 && Math.abs(r.x+r.width/2-innerWidth/2)<1 && r.right<=innerWidth}) &&
                !!root.querySelector('[aria-current=page]') && root.querySelector('.bt-unread').offsetWidth>0;
        """,
        )
        evaluate(qtbot, sidebar, "root.querySelector('.bt-row').click();return true")
        qtbot.waitUntil(
            lambda: bool(evaluate(qtbot, chat, "return root.getElementById('title').textContent.includes('小林')"))
        )
        evaluate(
            qtbot, sidebar, "root.querySelector('.bt-row').dispatchEvent(new MouseEvent('contextmenu'));return true"
        )
        qtbot.waitUntil(lambda: bool(evaluate(qtbot, chat, "return !!root.querySelector('.pi-context-menu')")))
        evaluate(qtbot, sidebar, "root.querySelector('.bt-tile').click();return true")
        qtbot.waitUntil(
            lambda: bool(evaluate(qtbot, chat, "return root.getElementById('title').textContent.includes('Chief')"))
        )
        assert evaluate(
            qtbot,
            chat,
            "const btn=root.getElementById('sidebar-show');if(!btn.offsetWidth)return false;btn.click();return true",
        )
        qtbot.waitUntil(lambda: not panel._collapsed and not panel._animating)
        qtbot.waitUntil(lambda: bool(evaluate(qtbot, sidebar, "return root.getElementById('account').offsetWidth>0")))
        evaluate(
            qtbot, chat, "window.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',altKey:true}));return true"
        )
        qtbot.waitUntil(lambda: c.current["name"] == "小林")
        evaluate(qtbot, sidebar, "root.querySelector('.bt-tile').click();return true")
        qtbot.waitUntil(lambda: c.current["name"] == "Chief")
        assert tm.titleBar._tabs[CHAT_TAB_ID].accessibleName() == "编码"
        assert evaluate(qtbot, sidebar, "return root.querySelectorAll('.bt-row').length") == 4
        evaluate(qtbot, sidebar, "root.getElementById('new').click();return true")
        qtbot.waitUntil(
            lambda: bool(evaluate(qtbot, chat, "return root.querySelector('.pi-new-chat:not([hidden])')!=null"))
        )
        evaluate(qtbot, sidebar, "root.querySelector('.bt-row').click();return true")
        qtbot.waitUntil(
            lambda: bool(evaluate(qtbot, chat, "return root.getElementById('title').textContent.includes('小林')"))
        )
        evaluate(
            qtbot,
            sidebar,
            "root.getElementById('account').click();root.getElementById('general-item').click();return true",
        )
        qtbot.waitUntil(lambda: bool(evaluate(qtbot, chat, "return !!root.querySelector('dialog.pi-settings[open]')")))
        panel.set_collapsed(True)
        assert sidebar.compact and sidebar.isVisible()
        panel.set_collapsed(False)
        tm._on_titlebar_tab_clicked(CHAT_TAB_ID)
        qtbot.waitUntil(lambda: not chat.isVisible())
        assert not panel.active_titlebar_list_id
        tm.activate_registered_titlebar_tab("system-bot")
        qtbot.waitUntil(chat.isVisible)
    finally:
        reg = UIPluginRegistry.get_instance()
        reg.unload_plugin("system-bot")
        tm._sync_plugin_titlebar_tabs()
        TabManagerWindow._instance = None


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_collapse_toggle_keeps_avatar_nodes(bot, qtbot):
    c = bot.controller()
    c.current["name"] = "Chief"
    for name in ("小林", "墨墨"):
        c.api.invoke("team.bot.save", dict(name=name))
    c.api.invoke("team.room.save", dict(name="项目讨论组", members=[b["id"] for b in c.data["bots"]]))
    side = bot.webview.Sidebar()
    qtbot.addWidget(side)
    side.resize(280, 640)
    side.show()
    wait_web(qtbot, side)
    qtbot.waitUntil(
        lambda: bool(
            evaluate(
                qtbot,
                side,
                "return !!root.querySelector('.bt-tile .bt-mark') && !!root.querySelector('.pi-section-toggle')",
            )
        )
    )
    evaluate(
        qtbot,
        side,
        "window.__tileMark = root.querySelector('.bt-tile .bt-mark');"
        "window.__rowMarks = [...root.querySelectorAll('#list .bt-row > :is(.bt-mark,.bt-cluster)')];"
        "window.__rows = [...root.querySelectorAll('#list .bt-row')];return true",
    )
    kept = (
        "return root.querySelector('.bt-tile .bt-mark') === window.__tileMark"
        " && [...root.querySelectorAll('#list .bt-row > :is(.bt-mark,.bt-cluster)')].every(n => window.__rowMarks.includes(n))"
        " && [...root.querySelectorAll('#list .bt-row')].every(n => window.__rows.includes(n))"
    )
    section = "root.querySelector('.pi-sidebar-section')"
    evaluate(qtbot, side, "root.querySelector('.pi-section-toggle').click();return true")
    qtbot.waitUntil(lambda: bool(evaluate(qtbot, side, f"return {section}.hasAttribute('data-collapsed')")))
    assert evaluate(qtbot, side, kept)
    assert (
        evaluate(qtbot, side, f"return {section}.querySelector('.pi-section-toggle').getAttribute('aria-expanded')")
        == "false"
    )
    evaluate(qtbot, side, "root.querySelector('.pi-section-toggle').click();return true")
    qtbot.waitUntil(lambda: bool(evaluate(qtbot, side, f"return !{section}.hasAttribute('data-collapsed')")))
    assert evaluate(qtbot, side, kept)
    assert (
        evaluate(qtbot, side, f"return {section}.querySelector('.pi-section-toggle').getAttribute('aria-expanded')")
        == "true"
    )


def test_migration(bot, tmp_path):
    root = tmp_path / "plugin_data" / "pi-bot-lite"
    root.mkdir(parents=True)
    file = root / "team.json"
    admin = bot.store.new_bot("A", True)
    content = dict(
        bots=[admin],
        rooms=[dict(id="direct", kind="bot", members=[admin["id"]], log=[bot.store.line("User", "历史")])],
        jobs=[dict(status="running")],
        schedules=[dict(enabled=True)],
    )
    old = json.dumps(content).encode()
    file.write_bytes(old)
    s = bot.store.Store(root.parent)
    assert not s.data["rooms"] and s.data["bots"][0]["chat"][0]["text"] == "历史"
    assert not s.data["schedules"][0]["enabled"]
    assert s.data["jobs"][0]["status"] == "interrupted"
    assert file.read_bytes() == old
    s.path.write_bytes(b"bad")
    with pytest.raises(OSError):
        s.save()
    with pytest.raises(ValueError):
        bot.store.Store(root.parent)
    assert s.path.read_bytes() == b"bad"


def evaluate(qtbot, pane, code):
    result = []
    pane.view.page().runJavaScript(
        "(()=>{const root=document.querySelector('#app')?.shadowRoot;" + code + "})()", result.append
    )
    qtbot.waitUntil(lambda: bool(result), timeout=5000)
    return result[0]


def wait_web(qtbot, pane):
    qtbot.waitUntil(
        lambda: bool(evaluate(qtbot, pane, "return !!root?.querySelector('[data-dri]:not([aria-busy])')")),
        timeout=15000,
    )


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_first_show_loading_hint_hands_off_to_real_frame(bot, qtbot):
    chat, side = bot.webview.Chat(), bot.webview.Sidebar()
    for pane, width in ((chat, 780), (side, 280)):
        qtbot.addWidget(pane)
        pane.resize(width, 500)
        assert pane.view is None  # 首显之前不启动额外的 Servo
        pane.show()
        hint = pane._loading_hint
        assert hint is not None and not hint.isHidden()
        qtbot.waitUntil(hint.isVisible, timeout=1000)
        assert "正在加载" in hint.text()
        # 空白帧或 loadFinished(True) 都不代表 CSS 内容已经可见。
        pane.view.framePresented.emit()
        pane._loading_navigation(True)
        assert pane._loading_hint is hint and hint.isVisible()
        wait_web(qtbot, pane)
        qtbot.waitUntil(lambda: pane._loading_hint is None, timeout=5000)
        assert pane._presentation_ready
        view = pane.view
        pane.hide()
        pane.show()
        assert pane.view is view and pane._loading_hint is None


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_loading_hint_does_not_cover_native_navigation_error(bot, qtbot):
    pane = bot.webview.Chat()
    qtbot.addWidget(pane)
    pane.resize(780, 500)
    pane.show()
    assert pane._loading_hint is not None
    pane.view.loadFinished.emit(False)
    assert pane._loading_hint is None and not pane._loading_timer.isActive()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_selection_and_cancel(bot, qtbot, monkeypatch):
    ready = threading.Event()

    def stream(*args):
        yield StreamEvent("content_delta", text="第一段")
        ready.wait(15)
        yield StreamEvent("content_delta", text="迟到")

    monkeypatch.setattr(bot.model, "stream", stream)
    c = bot.controller()
    a = c.current
    b = bot.store.new_bot("B")
    a["agentMode"] = "agent"
    c.data["bots"].append(b)
    chat = bot.webview.Chat()
    side = bot.webview.Sidebar()
    for pane, width in [(side, 280), (chat, 840)]:
        pane.resize(width, 680)
        qtbot.addWidget(pane)
        pane.show()
    wait_web(qtbot, chat)
    wait_web(qtbot, side)

    def js(code):
        return evaluate(qtbot, chat, "const field=root.getElementById('content');" + code)

    assert js("return root.querySelector('.conversation').offsetWidth") > 700
    assert evaluate(qtbot, side, "return root.querySelector('.sidebar').offsetWidth") > 200
    js(
        "field.value='提问';field.dispatchEvent(new Event('input'));root.getElementById('send').requestSubmit();return true"
    )
    qtbot.waitUntil(lambda: len(a["chat"]) == 2 and a["chat"][-1]["text"] == "第一段")
    qtbot.waitUntil(lambda: bool(js("return root.getElementById('transcript').textContent.includes('第一段')")))
    assert not c.start(a, "重复发送")
    js("field.value='草稿';return true")
    evaluate(qtbot, side, "root.querySelector('.bt-row').click();return true")
    qtbot.waitUntil(lambda: c.current is b and js("return field.value") == "")
    js("field.value='B草稿';return true")
    evaluate(qtbot, side, "root.querySelector('.bt-tile').click();return true")
    qtbot.waitUntil(lambda: c.current is a and js("return field.value") == "草稿")
    js("root.getElementById('submit').click();return true")
    qtbot.waitUntil(lambda: not c.active)
    ready.set()
    qtbot.wait(80)
    assert not c.active
    assert a["chat"][-2]["text"] == "第一段"
    assert not b["chat"] and c.data["jobs"][-1]["status"] == "stopped"
    assert "迟到" not in c.store.path.read_text()


def test_missing_group_models_keep_partial_replies_and_aside_target(bot, monkeypatch):
    c = bot.controller()
    first, admin = c.current, bot.store.new_bot("B")
    c.data["bots"] = [first, admin]
    c.data["rooms"].append(dict(id="g", members=[first["id"], admin["id"]], adminId=admin["id"]))
    checks = []

    def resolve(member):
        checks.append(member["id"])
        if member.get("modelKey") != "working":
            raise ValueError("缺少模型")
        return {"模型名称": "working"}

    monkeypatch.setattr(bot.model, "resolve", resolve)
    monkeypatch.setattr(c.api, "models", lambda: [{"key": "working"}])
    query = "drifox.modelSetup"
    assert c.api.invoke(query, {"id": "g"}) == {"botId": first["id"], "models": []}
    assert checks == [first["id"]]
    admin["modelKey"] = "removed"
    assert not c.api.invoke(query, {"id": "g"})["models"]
    first["modelKey"] = "working"
    assert c.api.invoke(query, {"id": "g"}) is None
    assert c.api.invoke(query, {"id": "g", "content": "@B 只请你回复"}) == {
        "botId": admin["id"],
        "models": [{"key": "working"}],
    }
    assert c.api.invoke(query, {"id": "g", "aside": True}) == {
        "botId": admin["id"],
        "models": [{"key": "working"}],
    }
    assert not c.data["jobs"]


@pytest.mark.parametrize("mode", ["parallel", "serial"])
def test_group_replies(bot, qtbot, monkeypatch, mode):
    c = bot.controller()
    members = [c.current, bot.store.new_bot("B")]
    c.data["bots"] = members
    group: dict = dict(
        id="g",
        name="G",
        log=[],
        members=[b["id"] for b in members],
        adminId=members[0]["id"],
        executionMode=mode,
        replyMode="everyone",
    )
    c.data["rooms"].append(group)
    calls = []
    sync = threading.Barrier(2)

    def stream(config, history, *args):
        calls.append(len(history))
        if mode == "parallel":
            sync.wait(3)
        yield StreamEvent("content_delta", text=config["模型名称"])

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(group, "开始")
    qtbot.waitUntil(lambda: not c.active)
    assert calls == ([2, 2] if mode == "parallel" else [2, 3])
    assert {m["text"] for m in group["log"][1:]} == {"Chief", "B"}
    assert group["unread"]
    group["log"].clear()
    c.start(group, "@B 请回答")
    if mode == "parallel":
        sync.wait(3)
    qtbot.waitUntil(lambda: not c.active)
    assert len(group["log"]) == 2 and group["log"][1]["text"] == "B"


def test_planning_and_summary(bot, qtbot, monkeypatch):
    c = bot.controller()
    worker = bot.store.new_bot("B")
    c.data["bots"].append(worker)
    task = {"botId": worker["id"], "task": "分工"}
    plan = json.dumps(dict(reply="收到", assignments=[task, task, dict(botId="missing", task="未知")]))
    answers = iter([plan, "执行", "汇总"])

    def stream(*args):
        yield StreamEvent("content_delta", text=next(answers))

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(c.current, "提问")
    qtbot.waitUntil(lambda: not c.active)
    assert [m["text"] for m in c.current["chat"]] == ["提问", "收到", "执行", "汇总"]


def test_permissions_and_memory(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    t = c.current
    t.update(files=True, workDir=str(tmp_path))
    c.data["memories"]["bot:" + t["id"]] = [dict(text="我的偏好", scope="own")]
    history = []

    def stream(config, messages, *args):
        history.append(messages[0]["content"])
        if len(history) == 1:
            yield StreamEvent("tool_call_begin", tool_call_id="call", index=0, name="create_file")
            yield StreamEvent("tool_args_delta", index=0, text='{"path":"test.txt","text":"ok"}')
        else:
            yield StreamEvent("content_delta", text="完成")

    monkeypatch.setattr(bot.model, "stream", stream)
    c.start(t, "写入")
    qtbot.waitUntil(lambda: bool(c.pending.get(t["id"])))
    assert not (tmp_path / "test.txt").exists()
    req = c.pending[t["id"]][0]
    with pytest.raises(ValueError):
        c.api.invoke("team.question.answer", dict(id=req["id"], text="允许"))
    assert not req["done"].is_set()
    c.answer(t["id"], req, True)
    qtbot.waitUntil(lambda: not c.active)
    assert (tmp_path / "test.txt").read_bytes() == b"ok"
    assert "我的偏好" in history[0] and len(history) == 2
    with pytest.raises(ValueError):
        bot.model.workspace_path(tmp_path, "../no")


def test_schedule_and_template(bot, qtbot, monkeypatch):
    c = bot.controller()
    task = dict(id="1", targetId=c.current["id"], enabled=True, nextAt=1, when={"kind": "at"}, prompt="定时")
    c.data["schedules"].append(task)
    monkeypatch.setattr(bot.model, "stream", lambda *a: iter([StreamEvent("content_delta", text="回复")]))
    c.due()
    qtbot.waitUntil(lambda: not c.active)
    c.due()
    assert task["status"] == "completed" and not task["enabled"]
    assert len(c.current["chat"]) == 2
    c.current.update(workDir="/private", files=True, memory="private")
    doc = c.store.template()
    assert "private" not in json.dumps(doc)
    other = c.store.import_team(doc)
    assert other["id"] != c.current["id"] and not other["chat"] and not other.get("files")
    assert bot.store.next_due(dict(kind="daily", time="08:00"), datetime(2026, 1, 1, 9)) == int(
        datetime(2026, 1, 2, 8).timestamp() * 1000
    )


@pytest.mark.parametrize("main_entry", [False, True])
def test_openai_sse(bot, qtbot, monkeypatch, tmp_path, main_entry):
    from plugins.model_backend.registries.serializer_registry import SerializerRegistry
    from plugins.model_backend.registries.transport_registry import TransportRegistry

    requests = []
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if len(requests) == 1:
                for call in [
                    dict(index=0, id="first", type="function", function=dict(name="list", arguments='{"path":')),
                    dict(index=0, function=dict(arguments='"."}')),
                ]:
                    body = json.dumps({"choices": [{"index": 0, "delta": {"tool_calls": [call]}}]})
                    self.wfile.write(f"data: {body}\n\n".encode())
                self.wfile.write(
                    b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\ndata: [DONE]\n\n'
                )
                return
            for word in ("流式", "回复"):
                body = json.dumps({"choices": [{"index": 0, "delta": {"content": word}}]})
                self.wfile.write(f"data: {body}\n\n".encode())
                self.wfile.flush()
                release.wait(5)
            self.wfile.write(b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

    # 桌面首次直接向 Chief 发消息时，普通会话可能还没有加载协议组件。
    transports, serializers = TransportRegistry(), SerializerRegistry()
    monkeypatch.setattr(TransportRegistry, "get_instance", staticmethod(lambda: transports))
    monkeypatch.setattr(SerializerRegistry, "get_instance", staticmethod(lambda: serializers))
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            cfg = {"模型名称": "local", "API_URL": f"http://127.0.0.1:{server.server_port}/v1"}
            monkeypatch.setattr(bot.model, "resolve", lambda b: cfg)
            c = bot.controller()
            c.current["workDir"] = str(tmp_path)
            (tmp_path / "sse-check.txt").write_bytes(b"ok")
            key = c.current["id"]
            if main_entry:
                c.api.invoke("team.private.send", dict(botId=key, content="开始"))
                assert c.data["jobs"][-1]["autoTeam"] and len(c.data["bots"]) == 1
            else:
                c.start(c.current, "开始")
            qtbot.waitUntil(lambda: bool(c.pending.get(key)) or not c.active, timeout=8000)
            assert c.pending.get(key), c.current["chat"][-1]["text"]
            assert "openai_chat" in transports.transports()
            assert "openai" in serializers.serializers()
            req = c.pending[key][0]
            assert req["name"] == "list" and len(requests) == 1
            c.answer(key, req, True)
            qtbot.waitUntil(lambda: len(c.current["chat"]) >= 2 and bool(c.current["chat"][-1]["text"]), timeout=8000)
            assert c.current["chat"][-1]["text"] == "流式"
            assert c.active and requests[0]["stream"]
            result = requests[1]["messages"][-1]
            assert result["tool_call_id"] == "first" and "sse-check.txt" in result["content"]
            assert "bash" in {t["function"]["name"] for t in requests[0]["tools"]}
            release.set()
            qtbot.waitUntil(lambda: not c.active)
            assert c.current["chat"][-1]["text"] == "流式回复"
            # 用真实序列化和本地 SSE 传输确认仅对话请求没有携带工具定义。
            c.api.invoke("team.private.send", dict(botId=key, content="仅对话检查", noTools=True))
            qtbot.waitUntil(lambda: not c.active)
            assert len(requests) == 3 and not requests[-1].get("tools")
            assert c.current["chat"][-1]["text"] == "流式回复"
        finally:
            release.set()
            server.shutdown()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_long_chat_scroll_and_stream(bot, qtbot, monkeypatch):
    from queue import Queue

    from PyQt5.QtCore import QPoint, QPointF, Qt
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QApplication

    c = bot.controller()
    a = c.current
    a["chat"] = [bot.store.line(a["name"], "历史第" + str(i) + "条", botId=a["id"]) for i in range(24)]
    a["unread"] = True
    c.data["prefs"]["showThinking"] = True
    chunks = Queue()

    def stream(*args):
        while (part := chunks.get(timeout=20)) is not None:
            yield part if isinstance(part, StreamEvent) else StreamEvent("content_delta", text=part)

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    chat.resize(760, 500)
    qtbot.addWidget(chat)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(
            qtbot, chat, "const list=root.getElementById('chat'),rows=root.querySelectorAll('[data-line-id]');" + code
        )

    def gap():
        return js("return list.scrollHeight-list.clientHeight-list.scrollTop")

    def wheel(step):
        pt = QPointF(420, 265)
        QApplication.sendEvent(
            chat.view._view,
            QWheelEvent(
                pt,
                pt,
                QPoint(0, step),
                QPoint(),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.ScrollUpdate,
                False,
            ),
        )

    def bottom():
        return abs(gap()) < 3

    assert js("return list.scrollHeight") > 1200
    qtbot.waitUntil(bottom)
    js("""const t=root.getElementById('content');t.value='多行草稿\\n'.repeat(4);
        t.dispatchEvent(new Event('input',{bubbles:true}));return true""")
    qtbot.waitUntil(
        lambda: bool(
            js("""const box=root.getElementById('send').getBoundingClientRect();
        return box.height>105 && rows[23].getBoundingClientRect().bottom<=box.top""")
        )
    )
    qtbot.waitUntil(bottom)
    js("""const t=root.getElementById('content');t.value='';
        t.dispatchEvent(new Event('input',{bubbles:true}));return true""")
    js("window.firstRow=rows[0];return true")
    assert c.start(a, "长回复")
    chunks.put(StreamEvent("reasoning_delta", text="查找"))
    qtbot.waitUntil(lambda: js("return rows.length") == 26)
    js("window.reason=root.querySelector('.pi-reasoning-lines');return true")
    chunks.put(StreamEvent("reasoning_delta", text="记录"))
    qtbot.waitUntil(lambda: js("return reason.textContent==='查找记录' && reason.isConnected"))
    chunks.put("开头\n\n" + "滚动测试\n\n" * 35)
    qtbot.waitUntil(lambda: js("return rows[25].textContent.includes('开头')"))
    qtbot.waitUntil(bottom)
    assert js("return rows[0]===firstRow")
    js("window.streamRow=rows[25];window.para=streamRow.querySelector('.message-paragraph');return true")
    chunks.put("第二段\n\n" * 10)
    qtbot.waitUntil(lambda: js("return streamRow.textContent.includes('第二段')"))
    qtbot.waitUntil(bottom)
    assert js("return rows[25]===streamRow && streamRow.querySelector('.message-paragraph')===para && !!para")
    wheel(250)
    qtbot.waitUntil(lambda: gap() > 90)
    qtbot.wait(150)
    pos = js("return list.scrollTop")
    chunks.put("翻阅时不打断\n\n" * 8)
    qtbot.waitUntil(lambda: js("return streamRow.textContent.includes('翻阅时不打断')"))
    assert abs(js("return list.scrollTop") - pos) < 3
    wheel(-2400)
    qtbot.waitUntil(bottom)
    chunks.put("回到底部\n\n" * 6)
    qtbot.waitUntil(lambda: js("return streamRow.textContent.includes('回到底部')"))
    qtbot.waitUntil(bottom)
    chunks.put(None)
    qtbot.waitUntil(lambda: not c.active)
    qtbot.wait(150)
    assert bottom()
    assert js("return rows[0]===firstRow && rows[25]===streamRow && rows[25].textContent.includes('回到底部')")


def test_web_data_and_sidebar(bot, qtbot, monkeypatch):
    c = bot.controller()
    api = c.api.invoke
    b = api("team.bot.save", dict(name="产品 设计", compact=True))["bot"]
    c.data["jobs"].append(dict(id="legacy", botId=b["id"], status="completed", task="老消息"))
    b["chat"].append(bot.store.line("User", "老消息"))
    state = api("team.bootstrap", {})
    assert state["jobs"][0]["persisted"]
    assert not set(state) & {"secrets", "github", "extensions", "mcpServers"}
    p = dict(id=b["id"], kind="bot")
    section = api("team.sidebar.sections", dict(p, action="create", name="设计"))["placement"]["departmentId"]
    assert b["departmentId"] == section
    api("team.sidebar.sections", dict(action="remove", departmentId=section))
    assert "departmentId" not in b
    api("team.memory.add", dict(botId=b["id"], text="偏好"))
    assert api("team.memory.view", dict(botId=b["id"]))["entries"][0]["text"] == "偏好"
    api("team.bot.delete", dict(botId=b["id"]))
    match = api("team.history.search", dict(query="老消息"))["results"][0]
    assert match["archived"]
    assert api("team.transcript", p)["lines"][0]["id"] == match["lineId"]
    assert not c.data["jobs"]


def test_web_backup_and_restore(bot, tmp_path):
    c = bot.controller()
    backup = c.api.backup
    c.current.update(files=True, mcp=["test"])
    c.data["github"] = {"login": "not-for-export"}
    c.data["schedules"].append(dict(id="task", when=dict(kind="daily", time="08:00"), enabled=True))
    backup(dict(action="create"))
    original = c.current["id"]
    saved = backup(dict(action="status"))["items"][0]
    assert "not-for-export" not in backup(dict(action="export"))
    c.current.update(name="修改后")
    c.refresh()
    backup(dict(action="restore", id=saved["id"]))
    assert backup(dict(action="status"))["pending"]
    restored = bot.store.Store(tmp_path / "plugin_data")
    assert restored.get(original)["name"] == "Chief"
    assert not restored.get(original).get("files") and not restored.get(original).get("mcp")
    assert restored.get(original)["hostTools"] == []
    assert not restored.data["schedules"][0]["enabled"]
    assert len(backup(dict(action="status"))["items"]) == 2


def test_conditional_tasks_and_recovery(bot, tmp_path, qtbot, monkeypatch):
    c = bot.controller()
    c.current.update(workDir=str(tmp_path), agentMode="agent")
    path = tmp_path / "report.txt"
    path.write_bytes(b"v1")
    api = c.api.invoke
    monkeypatch.setattr(bot.model, "stream", lambda *a: iter([]))
    api(
        "team.fileWaits",
        dict(action="create", botId=c.current["id"], kind="changed", task="检查报告", relative=path.name, hours=1),
    )
    c.due()
    assert not c.active
    path.write_bytes(b"new")
    c.due()
    qtbot.waitUntil(lambda: not c.active)
    assert api("team.attention", dict(category="issues"))["total"] == 1
    job = api("team.recovery", dict(action="list"))["jobs"][0]
    assert api("team.recovery", dict(action="inspect", jobId=job["id"]))["canRetry"]
    monkeypatch.setattr(bot.model, "stream", lambda *a: iter([StreamEvent("content_delta", text="已检查")]))
    api("team.recovery", dict(action="retry", jobId=job["id"], confirm=True))
    qtbot.waitUntil(lambda: not c.active)
    assert c.current["chat"][-1]["text"] == "已检查"
    assert not api("team.recovery", dict(action="list"))["jobs"]
    c.due()
    assert not c.active


def test_aside_and_duplicate_submission(bot, monkeypatch, qtbot):
    c = bot.controller()
    calls = []

    def stream(cfg, messages, *args):
        calls.append(messages)
        yield StreamEvent("content_delta", text="解释")

    monkeypatch.setattr(bot.model, "stream", stream)
    payload = dict(content="/btw 词义", botId=c.current["id"], clientMessageId="unique")
    for _ in range(2):
        c.api.invoke("team.private.send", payload)
    qtbot.waitUntil(lambda: not c.sides)
    assert c.data["asides"][0]["answer"] == "解释"
    assert not c.current["chat"]
    assert len(calls) == 1
    assert c.start(c.current, "继续")
    qtbot.waitUntil(lambda: not c.active)
    assert len(calls[-1]) == 2
    assert calls[-1][-1]["content"] == "继续"


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_web_interactive_tools(bot, qtbot, monkeypatch):
    c = bot.controller()
    c.current["questions"] = True
    history = []

    def stream(cfg, messages, *args):
        history.append(messages[-1]["content"])
        if len(history) == 1:
            yield StreamEvent("tool_call_begin", tool_call_id="q", index=0, name="ask_user")
            yield StreamEvent("tool_args_delta", index=0, text='{"question":"去哪里？"}')
        elif len(history) == 2:
            yield StreamEvent("tool_call_begin", tool_call_id="v", index=0, name="ask_form")
            yield StreamEvent("tool_args_delta", index=0, text='{"title":"行程","labels":"日期\\n人数"}')
        else:
            yield StreamEvent("content_delta", text="已记录")

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(700, 640)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, code)

    c.set_skip_approval(True)
    assert c.start(c.current, "旅行", manual=True)
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('[data-question-id]')")))
    assert not c.api._snapshot_locked()["state"]["waiting"]
    js("""const input=root.getElementById('content');input.value='杭州';input.dispatchEvent(new Event('input'));
        root.getElementById('send').requestSubmit();return true""")
    qtbot.waitUntil(lambda: bool(c.data["views"]))
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('[data-view-id] input')")))
    js("""const fields=root.querySelectorAll('[data-view-id] input');
        fields.forEach((f,i)=>{f.value=['明天','2'][i];f.dispatchEvent(new Event('input'))});
        root.querySelector('[data-view-id] form').requestSubmit();return true""")
    qtbot.waitUntil(lambda: not c.active)
    assert history[1] == "杭州"
    assert json.loads(history[2]) == {"日期": "明天", "人数": "2"}
    assert c.data["views"][0]["status"] == "answered"
    assert c.current["chat"][-1]["text"] == "已记录"


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_web_side_question_during_stream(bot, qtbot, monkeypatch):
    c = bot.controller()
    main = threading.Event()
    side = threading.Event()

    def stream(cfg, messages, *args):
        if messages[-1]["content"] == "术语":
            yield StreamEvent("content_delta", text="侧问第一段")
            side.wait(10)
            yield StreamEvent("content_delta", text="过期内容")
        else:
            yield StreamEvent("content_delta", text="主任务")
            main.wait(10)
            yield StreamEvent("content_delta", text="继续执行")

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(760, 680)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, code)

    try:
        assert c.start(c.current, "主问题")
        qtbot.waitUntil(lambda: bool(js("return root.getElementById('submit').type==='button'")))
        assert js("""root.getElementById('dri-aside').click();
            return root.getElementById('content').value==='/btw ' && root.getElementById('submit').disabled""")
        js("""const input=root.getElementById('content');input.value+='术语';
            input.dispatchEvent(new Event('input'));root.getElementById('submit').click();return true""")
        qtbot.waitUntil(
            lambda: bool(js("return root.querySelector('.pi-btw-answer')?.textContent.includes('侧问第一段')"))
        )
        js("root.querySelector('.pi-btw-card .bt-soft').click();return true")
        qtbot.waitUntil(lambda: not c.sides)
        assert c.active and c.data["asides"][0]["status"] == "cancelled"
    finally:
        main.set()
        side.set()
    qtbot.waitUntil(lambda: not c.active)
    assert [row["text"] for row in c.current["chat"]] == ["主问题", "主任务继续执行"]
    assert c.data["asides"][0]["answer"] == "侧问第一段"


@pytest.mark.parametrize("approve", [True, False])
def test_review_skill_requires_confirmation(bot, qtbot, monkeypatch, approve):
    c = bot.controller()
    b = c.current
    b["chat"] = [bot.store.line("User", "整理"), bot.store.line(b["name"], "完成", botId=b["id"])]

    def stream(cfg, messages, tools, *args):
        assert not tools
        yield StreamEvent("content_delta", text='{"name":"整理术语","description":"笔记","content":"按主题整理"}')

    monkeypatch.setattr(bot.model, "stream", stream)

    def learning(action, **p):
        return c.api.invoke("team.learning", dict(action=action, **p))

    learning("review", botId=b["id"])
    assert learning("review", botId=b["id"])["busy"]
    qtbot.waitUntil(lambda: not c.reviews)
    info = c.api._snapshot_locked()["state"]["learningNews"]
    key = info["pending"][0]["id"]
    assert learning("text", id=key)["text"] == "按主题整理"
    assert not c.data["capabilities"]
    learning("answer", id=key, approve=approve)
    assert bool(c.data["capabilities"]) == approve
    assert ("整理术语" in b["capabilities"]) == approve
    assert not c.data["proposals"] and len(b["chat"]) == 2


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_start_folded_with_long_list(bot, qtbot):
    c = bot.controller()
    c.data["bots"].extend(bot.store.new_bot(f"成员{i}") for i in range(18))
    side = bot.webview.Sidebar()
    side.set_compact(True)
    side.resize(48, 310)
    qtbot.addWidget(side)
    side.show()
    wait_web(qtbot, side)

    def js(code):
        return evaluate(qtbot, side, "const list=root.getElementById('list');" + code)

    assert js("return list.scrollHeight>list.clientHeight && list.querySelectorAll('[data-id]').length===19")
    last = c.data["bots"][-1]
    c.select(last)
    qtbot.waitUntil(
        lambda: bool(
            js("""
      const row=list.querySelector('[aria-current=page]');
      const box=row?.getBoundingClientRect();
      return row?.title==="成员17" && box.top>=list.getBoundingClientRect().top-1 && box.bottom<=innerHeight+1;
    """)
        )
    )
    side.resize(260, 310)
    side.set_compact(False)
    qtbot.waitUntil(lambda: bool(js("return root.getElementById('account').offsetWidth>0")))
    qtbot.waitUntil(
        lambda: bool(
            js("""const r=list.querySelector('[aria-current=page]');
        return r.title==='成员17' && r.querySelector('.bt-row-name').offsetWidth>0 && r.getBoundingClientRect().bottom<=innerHeight+1""")
        )
    )


def test_open_browser_via_registered_command(bot, monkeypatch):
    reg = UIPluginRegistry.get_instance()
    called = []
    monkeypatch.setattr(
        reg,
        "get_ui_commands",
        lambda: {"browser-new": ("", lambda url: called.append(url) or True, "system-browser", False)},
    )
    c = bot.controller()
    for url in ("file:///tmp/x", "javascript:alert(1)", "https://user@example.com"):
        with pytest.raises(ValueError):
            c.api.invoke("team.browser", dict(action="open", url=url))
    c.api.invoke("team.browser", dict(action="open", url="https://example.com"))
    assert called == ["https://example.com"]


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_settings_preserve_icons_and_avatars(bot, qtbot):
    c = bot.controller()
    b = c.current
    c.data["bots"].append(bot.store.new_bot("B"))
    b["chat"] = [bot.store.line("User", "问题"), bot.store.line(b["name"], "回复", botId=b["id"], thinking="分析")]
    side = bot.webview.Sidebar()
    chat = bot.webview.Chat()
    for pane, width in [(side, 280), (chat, 850)]:
        qtbot.addWidget(pane)
        pane.resize(width, 640)
        pane.show()
        wait_web(qtbot, pane)

    def watch(pane, selectors):
        assert evaluate(
            qtbot,
            pane,
            """
        window.nodes="""
            + json.dumps(selectors)
            + """.map(s=>root.querySelector(s));
        return nodes.every(Boolean);
        """,
        )

    def js(code):
        return evaluate(qtbot, chat, code)

    watch(side, ["#new svg", "#account .bt-mark", ".bt-tile>.bt-mark", ".bt-row>.bt-mark"])
    js("root.getElementById('bot-settings-item').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.pi-width-control input')")))
    watch(
        chat, ["dialog[open] svg", ".pi-profile-picture .bt-mark", "#transcript .bt-mark", "#transcript .bt-tools svg"]
    )
    js(
        "const f=root.querySelector('.pi-width-control input');f.value='65';f.dispatchEvent(new Event('input'));return true"
    )
    qtbot.waitUntil(
        lambda: (
            js(
                "return getComputedStyle(root.querySelector('.pi-bot-app')).getPropertyValue('--pi-bubble-width').trim()"
            )
            == "65%"
        )
    )
    js(
        "const f=root.querySelector('select[aria-label=消息布局]');f.value='flat';f.dispatchEvent(new Event('change'));return true"
    )
    qtbot.waitUntil(
        lambda: js("return getComputedStyle(root.querySelector('.bt-bubble')).backgroundColor") == "rgba(0, 0, 0, 0)"
    )
    stable = "return nodes.every(n=>n.isConnected)"
    assert js(stable)
    js("root.querySelector('dialog[open]').close();root.querySelector('#transcript .bt-lead').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.getElementById('bot-instructions')")))
    watch(chat, ["#avatar-anchor .bt-mark", "#avatar-anchor svg", "#transcript .bt-mark", "#transcript .bt-tools svg"])
    js(
        "const f=root.getElementById('bot-instructions');f.value='更改任务';f.dispatchEvent(new Event('blur'));return true"
    )
    qtbot.waitUntil(lambda: b.get("instructions") == "更改任务")
    assert js(stable) and evaluate(qtbot, side, stable)
    js("root.getElementById('bot-tools').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.dri-dialog[open] input[name=list]')")))
    assert js(stable)


@pytest.mark.parametrize("name, approve", [("list", True), ("bash", True), ("bash", False)])
def test_chief_host_tools(bot, qtbot, monkeypatch, tmp_path, name, approve):
    c = bot.controller()
    b = c.current
    b["workDir"] = str(tmp_path)
    c.data["bots"].append(bot.store.new_bot("B"))
    (tmp_path / "proof.txt").write_bytes(b"ok")
    args = {"path": "."} if name == "list" else {"command": "echo bot-probe", "description": "输出测试标志"}
    requests = []

    def stream(config, messages, tools, *rest):
        requests.append(({t["function"]["name"] for t in tools}, messages[-1]))
        if len(requests) == 1:
            yield StreamEvent("tool_call_begin", tool_call_id="tool1", index=0, name=name)
            yield StreamEvent("tool_args_delta", index=0, text=json.dumps(args))
        else:
            yield StreamEvent("content_delta", text='{"reply":"完成","assignments":[]}')

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(b, "测试")
    qtbot.waitUntil(lambda: bool(c.pending.get(b["id"])) or not c.active, timeout=10000)
    assert name in requests[0][0]
    assert c.api._snapshot_locked()["state"]["waiting"] == [b["id"]]
    req = c.pending[b["id"]][0]
    assert req["name"] == name and str(tmp_path.resolve()) in req["detail"]
    assert len(requests) == 1
    c.answer(b["id"], req, approve)
    qtbot.waitUntil(lambda: not c.active, timeout=10000)
    result = requests[1][1]
    assert result["role"] == "tool" and result["tool_call_id"] == "tool1"
    expected = ("proof.txt" if name == "list" else "bot-probe") if approve else "用户已拒绝"
    assert expected in result["content"]
    assert b["chat"][-1]["text"] == "完成"
    assert b["chat"][-1]["toolEvents"][0]["status"] == ("completed" if approve else "failed")


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_web_tools_and_numbers(bot, qtbot):
    c = bot.controller()
    b = c.current
    b["chat"] = [
        bot.store.line(
            b["name"], "### macOS\n\n1. 查看磁盘用量\n2. 列出占用空间较大的目录\n3. 确认需要处理的文件", botId=b["id"]
        )
    ]
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(720, 580)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, code)

    assert js("return Array.from(root.querySelectorAll('.dri-ordinal'),n=>n.textContent)") == ["1.", "2.", "3."]
    assert js("""const tools=root.querySelector('#transcript .bt-tools').getBoundingClientRect();
           return tools.top>=root.querySelector('.bt-bubble').getBoundingClientRect().bottom && tools.right<=innerWidth""")
    js("root.getElementById('dri-tools').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.dri-dialog input[name=bash]')")))
    assert js("return root.querySelector('.dri-dialog input[name=bash]').checked")
    js("""root.querySelector('.dri-dialog input[name=bash]').checked=false;
        root.querySelector('.dri-dialog footer button:last-child').click();return true""")
    qtbot.waitUntil(lambda: "hostTools" in b)
    assert "bash" not in b["hostTools"] and "read" in b["hostTools"]


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_web_tool_review(bot, qtbot, monkeypatch, tmp_path):
    from PyQt5.QtWidgets import QDialog

    c = bot.controller()
    b = c.current
    b.update(workDir=str(tmp_path), hostTools=["list"])
    results = []
    (tmp_path / "approval-proof.txt").write_bytes(b"ok")

    def stream(config, messages, tools, *rest):
        results.append(({t["function"]["name"] for t in tools}, messages[-1]))
        if len(results) == 1:
            yield StreamEvent("tool_call_begin", tool_call_id="ls", index=0, name="list")
            yield StreamEvent("tool_args_delta", index=0, text='{"path":"."}')
        else:
            yield StreamEvent("content_delta", text="已查看目录。")

    def confirm(dialog):
        pytest.fail("工具审批不能弹出对话框")

    monkeypatch.setattr(bot.model, "stream", stream)
    monkeypatch.setattr(QDialog, "exec_", confirm)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(690, 540)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, code)

    assert c.start(b, "列出工作目录里的文件")
    qtbot.waitUntil(lambda: chat.approval is not None and chat.approval.isVisible())
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('[data-dri=chat][data-review] .pi-tool-record')")))
    assert results[0][0] == {"list"}
    assert str(tmp_path.resolve()) in chat.approval.detail.toPlainText()
    assert chat.approval.read.isVisible()
    chat.approval.once.click()
    qtbot.waitUntil(lambda: not c.active)
    assert chat.approval is None
    assert results[-1][1]["role"] == "tool"
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.pi-tool-record [data-status=completed]')")))
    assert js("return root.getElementById('dri-tools').textContent") == "工具"
    js("for(const d of root.querySelectorAll('.pi-tool-record,.pi-tool-step,.pi-tool-raw'))d.open=true;return true")
    qtbot.waitUntil(
        lambda: bool(js("return root.querySelector('.pi-tool-raw').textContent.includes('approval-proof')"))
    )


@pytest.mark.parametrize("with_project", [False, True], ids=["fallback", "current-project"])
def test_tool_permission_rechecked_during_approval(bot, qtbot, monkeypatch, tmp_path, with_project):
    from types import SimpleNamespace

    c = bot.controller()
    # 同一进程先打开主窗口时已有当前项目，显式覆盖两条路径，避免依赖执行顺序。
    current = str(tmp_path.resolve()) if with_project else ""
    from plugins.tool_backend.capabilities.ui_core import _workdir_read
    import drifox_zero.sdk as sdk

    host = SimpleNamespace(_current_project="active", _last_project_ctx=("active", current)) if with_project else None
    real_caps_for = sdk.caps_for
    monkeypatch.setattr(sdk, "caps_for", lambda name, **kwargs: (
        _workdir_read(host) if name == "workdir.read" else real_caps_for(name, **kwargs)
    ))
    monkeypatch.setattr(c.api, "_workspaces_locked", lambda: pytest.fail("发送不应查询项目列表"))
    b = c.current
    b["hostTools"] = ["list"]
    settings = SimpleNamespace(
        tool_toggles=SimpleNamespace(value={}),
        tool_permission_policy=SimpleNamespace(value={}),
        tool_off_behavior=SimpleNamespace(value="deny"),
    )
    monkeypatch.setattr("plugins.tool_backend.execution.scoped.base_settings", lambda: settings)
    history = []

    def stream(config, messages, *rest):
        history.append(messages[-1])
        if len(history) == 1:
            yield StreamEvent("tool_call_begin", tool_call_id="ls", index=0, name="list")
            yield StreamEvent("tool_args_delta", index=0, text='{"path":"."}')
        else:
            yield StreamEvent("content_delta", text="已停止")

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(b, "列出目录")
    key = b["id"]
    qtbot.waitUntil(lambda: bool(c.pending.get(key)))
    req = c.pending[key][0]
    assert req["detail"].splitlines()[0] == f"工作目录  {current or c.store.workspace}"
    settings.tool_toggles.value["list"] = False
    c.answer(key, req, True)
    qtbot.waitUntil(lambda: not c.active)
    assert "未授权" in history[1]["content"]


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_settings_dropdown_inside_webview(bot, qtbot):
    from PyQt5.QtCore import QEvent, QPointF, Qt
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QApplication

    c = bot.controller()
    first = c.current
    others = [bot.store.new_bot(label) for label in ("test", "leader", "test 副本")]
    c.data["bots"].extend(others)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(770, 610)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, code)

    js("root.getElementById('bot-settings-item').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('dialog[open] [data-page=bots]')")))
    js("root.querySelector('.bt-settings-item[data-page=bots]').click();return true")
    qtbot.waitUntil(lambda: bool(js("""return !!root.querySelector('select[aria-label="添加主 Bot"]')""")))
    js("""window.field=root.querySelector('select[aria-label="添加主 Bot"]');
        field.closest('.bt-settings-scroll').scrollTop=20;return true""")
    qtbot.waitUntil(lambda: bool(js("return !root.querySelector('dialog[data-entering]')")))
    pt = QPointF(*js("const rect=field.getBoundingClientRect();return [rect.left+22,rect.top+rect.height/2]"))
    servo = chat.view._view
    for event, buttons in [
        (QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
        (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton),
    ]:
        QApplication.sendEvent(
            servo, QMouseEvent(event, pt, Qt.MouseButton.LeftButton, buttons, Qt.KeyboardModifier.NoModifier)
        )
    qtbot.waitUntil(lambda: bool(servo._dialogs) or bool(js("return !!root.getElementById('dri-select-menu')")))
    assert not servo._dialogs
    qtbot.waitUntil(
        lambda: bool(
            js("""const menu=root.getElementById('dri-select-menu')?.getBoundingClientRect();
            const r=field.getBoundingClientRect();
            return !!menu && Math.abs(menu.right-r.right)<1 && menu.top>=r.bottom && menu.top-r.bottom<5 && menu.bottom<=innerHeight""")
        )
    )
    js("root.getElementById('dri-option-2').click();return true")
    qtbot.waitUntil(lambda: others[1]["role"] == "Administrator")
    assert first["role"] == "Administrator"
    assert not js("return !!root.getElementById('dri-select-menu')")
    js("""root.querySelector('select[aria-label="主 Bot"]').click();return true""")
    js(
        """root.querySelector('select[aria-label="主 Bot"]').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));return true"""
    )
    assert not js("return !!root.getElementById('dri-select-menu')")
    assert js("return !!root.querySelector('dialog[open]')")
    js("root.querySelector('.bt-settings-item[data-page=about]').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.bt-about-hero')")))
    about = js("return root.querySelector('dialog[open]').textContent")
    assert "DriFox Bot" in about and all(s not in about for s in ("PI", "Composio", "Node.js", "GitHub"))
    chat.resize(510, 410)
    qtbot.waitUntil(lambda: js("return innerWidth") == 510)
    js("root.querySelector('.bt-settings-item[data-page=general]').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('select[aria-label=消息布局]')")))
    js("""window.layoutField=root.querySelector('select[aria-label=消息布局]');
        const pane=layoutField.closest('.bt-settings-scroll');
        pane.scrollTop += layoutField.getBoundingClientRect().bottom-pane.getBoundingClientRect().bottom+10;
        return true""")
    qtbot.waitUntil(
        lambda: bool(
            js(
                "const bottom=layoutField.getBoundingClientRect().bottom;return bottom>innerHeight-65 && bottom<=innerHeight-15"
            )
        )
    )
    js("layoutField.click();return true")
    qtbot.waitUntil(
        lambda: bool(
            js("""const drop=root.getElementById('dri-select-menu')?.getBoundingClientRect();
         const r=layoutField.getBoundingClientRect();
         return !!drop && drop.top>=0 && drop.bottom<=innerHeight && drop.bottom<=r.top && r.top-drop.bottom<5 && drop.left>=0 && drop.right<=innerWidth""")
        )
    )
    js(
        """for(const key of ['End','Enter']) layoutField.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}));return true"""
    )
    qtbot.waitUntil(lambda: c.data["prefs"].get("messageLayout") == "flat")
    assert js("return !root.getElementById('dri-select-menu') && !!root.querySelector('dialog[open]')")


def test_tool_file_snapshot_survives_between_calls(bot, qtbot, monkeypatch, tmp_path):
    # 独立加载 Bot 不会走桌面启动的插件发现。文件工具仍需从真实清单取得版本库能力。
    from plugins.extension_host.managers.plugin_manager import PluginManager

    manager = PluginManager()
    monkeypatch.setattr(PluginManager, "get_instance", classmethod(lambda cls: manager))
    assert manager._discover_and_register("system-core") is not None
    c = bot.controller()
    b = c.current
    b.update(workDir=str(tmp_path), hostTools=["read", "edit"])
    path = tmp_path / "note.txt"
    path.write_bytes(b"before\n")
    history = []

    def stream(config, messages, *rest):
        history.append(messages[-1])
        turn = len(history)
        if turn > 2:
            yield StreamEvent("content_delta", text="已修改")
            return
        args = {"path": "note.txt"}
        if turn == 2:
            args.update(oldString="before", newString="after", description="替换标志")
        yield StreamEvent("tool_call_begin", tool_call_id=str(turn), index=0, name="read" if turn == 1 else "edit")
        yield StreamEvent("tool_args_delta", index=0, text=json.dumps(args))

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(b, "按要求替换文本")
    for name in ("read", "edit"):
        qtbot.waitUntil(lambda: bool(c.pending.get(b["id"])) or not c.active)
        req = c.pending[b["id"]][0]
        assert req["name"] == name and path.read_bytes() == b"before\n"
        c.answer(b["id"], req, True)
    qtbot.waitUntil(lambda: not c.active)
    assert "before" in history[1]["content"]
    assert path.read_bytes() == b"after\n", history[2]["content"]
    assert "ref=" in history[2]["content"]


def test_attachment_followup_and_aside(bot, qtbot, tmp_path, monkeypatch):
    c = bot.controller()
    b = c.current
    file = tmp_path / "delivery.csv"
    file.write_bytes(b"apples,17\npears,38\n")
    inputs = []

    def stream(cfg, messages, *args):
        inputs.append(messages)
        yield StreamEvent("content_delta", text="55")

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(b, "总数", files=[c.store.attach(file)])
    qtbot.waitUntil(lambda: not c.active)
    assert c.start(b, "梨有多少", aside=True)
    qtbot.waitUntil(lambda: not c.sides)
    assert c.start(b, "苹果有多少")
    qtbot.waitUntil(lambda: not c.active)
    assert c.start(b, "另一件事")
    qtbot.waitUntil(lambda: not c.active)
    for history in inputs[:3]:
        assert "pears,38" in history[1]["content"][1]["text"]
        assert "pears,38" not in str(history[2:])
    assert inputs[1][-1]["content"] == "梨有多少"
    assert inputs[2][-1]["content"] == "苹果有多少"
    assert "pears,38" not in str(inputs[3])


def test_stop_before_tool_approval(bot, qtbot, tmp_path, monkeypatch):
    c = bot.controller()
    b = c.current
    b.update(workDir=str(tmp_path), hostTools=["write"])

    def stream(*args):
        yield StreamEvent("tool_call_begin", tool_call_id="save", index=0, name="write")
        yield StreamEvent(
            "tool_args_delta", index=0, text='{"path":"blocked.txt","content":"no","description":"写测试文件"}'
        )

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(b, "发起写入")
    key = b["id"]
    qtbot.waitUntil(lambda: bool(c.pending.get(key)))
    req = c.pending[key][0]
    c.stop(key)
    c.answer(key, req, True)
    assert key not in c.pending and key not in c.active
    assert b["chat"][-2]["toolEvents"][-1]["status"] == "cancelled"
    assert not (tmp_path / "blocked.txt").exists()


@pytest.mark.parametrize("fmt", ["text", "markdown"])
def test_fetch_local_preview(bot, qtbot, monkeypatch, fmt):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=UTF-8")
            self.end_headers()
            self.wfile.write(b"<nav>skip me</nav><main>Delivery XF293017</main>")

    c = bot.controller()
    b = c.current
    b["hostTools"] = ["webfetch"]
    outputs = []
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/status"

        def stream(cfg, messages, *args):
            if messages[-1]["role"] == "tool":
                outputs.append(messages[-1]["content"])
                yield StreamEvent("content_delta", text="完成")
                return
            yield StreamEvent("tool_call_begin", tool_call_id="local", index=0, name="webfetch")
            yield StreamEvent("tool_args_delta", index=0, text=json.dumps(dict(url=url, format=fmt)))

        monkeypatch.setattr(bot.model, "stream", stream)
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
        monkeypatch.setenv("no_proxy", "")
        from plugins.tool_backend.toolkit.registry import ToolRegistry

        assert not hasattr(bot.api.hosttools.available("preview")["webfetch"][1], "impl")
        entry = ToolRegistry.get_instance().get("webfetch")
        assert entry is not None and entry.impl is not None
        monkeypatch.setitem(entry.impl.__globals__, "_tinyfish_fetch", lambda *a: pytest.fail("本机链接不应提交给远端"))
        try:
            assert c.start(b, "查看本机预览")
            key = b["id"]
            qtbot.waitUntil(lambda: bool(c.pending.get(key)))
            request = c.pending[key][0]
            assert url in request["detail"]
            c.answer(key, request, True)
            qtbot.waitUntil(lambda: not c.active)
            assert outputs == ["Delivery XF293017"]
        finally:
            server.shutdown()


@pytest.fixture
def skill_library(bot, monkeypatch, tmp_path):
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.foundation.utils.utils import invalidate_skills_cache

    # 先初始化工具，以免替换技能目录影响宿主启动。
    bot.api.hosttools.available("preview")
    pm = PluginManager.get_instance()
    sources = [dict(path=ROOT.parent / "system-skills" / "skills", plugin_name="system-skills", is_system=True)]
    # 还原单例上的绑定方法会留下同名实例属性，导致后续类更新失效。
    monkeypatch.setattr(pm, "_initialized", True)
    monkeypatch.setitem(vars(pm), "get_skills_with_plugin", lambda: sources)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    invalidate_skills_cache()
    yield sources
    invalidate_skills_cache()


def test_skill_batch_checks_each_assignment_and_loads_through_host(bot, tmp_path, skill_library):
    from plugins.tool_backend.execution.resources import open_resources

    check = bot.api.hosttools.skills.check_request
    root = skill_library[0]["path"]
    args = {"name": ["drifox-help", "diagnose"]}
    allowed = {name: str(root / name) for name in args["name"]}
    with pytest.raises(ValueError, match="未分配"):
        check(args, str(tmp_path), {"drifox-help": allowed["drifox-help"]})
    with pytest.raises(ValueError, match="来源"):
        check(args, str(tmp_path), {**allowed, "diagnose": str(tmp_path)})
    check(args, str(tmp_path), allowed)
    host = open_resources(workdir=str(tmp_path))
    try:
        out = host.bind("skill", call_id="batch")(args)
        assert out.success, out.error
        assert out.content.index("Skill loaded: drifox-help") < out.content.index("Skill loaded: diagnose")
        assert all(path in out.content for path in allowed.values())
    finally:
        host.cleanup()


def test_registered_skill_tool_and_batch(bot, qtbot, monkeypatch, tmp_path, skill_library):
    c = bot.controller()
    b = c.current
    b.update(workDir=str(tmp_path), agentMode="agent", hostTools=["skill"], capabilities=["drifox-help"])
    other = bot.store.new_bot("B")
    c.data["bots"].append(other)
    call = c.api.invoke
    call("team.capability.save", dict(name="drifox-help", kind="skill", content="本地内容"))
    view = call("team.capabilities", dict(botId=b["id"]))
    entry = next(s for s in view["skills"] if s["label"] == "drifox-help")
    key = entry["name"]
    assert entry["source"] == "system-skills" and "path" not in entry and "content" not in entry
    assert key != "drifox-help"
    change = dict(botIds=[b["id"], other["id"]], names=[key], mode="add", compact=True)
    with pytest.raises(ValueError):
        call("team.capability.attach", dict(change, botIds=[b["id"], "unknown"]))
    assert b["capabilities"] == ["drifox-help"]
    call("team.capability.attach", change)
    call("team.capability.attach", change)
    assert b["capabilities"] == ["drifox-help", key] and other["capabilities"] == [key]
    # 从已绑定的系统技能中取正文标识，文档标题调整不应破坏注入和移除检查。
    source = (skill_library[0]["path"] / "drifox-help" / "SKILL.md").read_text(encoding="utf-8")
    heading = next(line for line in source.splitlines() if line.startswith("# "))
    assert heading not in c.store.path.read_text()
    results = []

    def stream(cfg, messages, tools, *args):
        results.append((messages[0]["content"], messages[-1]["content"], [t["function"]["name"] for t in tools]))
        if len(results) == 1:
            yield StreamEvent("tool_call_begin", tool_call_id="doc", index=0, name="skill")
            yield StreamEvent("tool_args_delta", index=0, text='{"name":"drifox-help","reference":"models.md"}')
        else:
            yield StreamEvent("content_delta", text="完成")

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(b, "如何接入模型？")
    qtbot.waitUntil(lambda: bool(c.pending.get(b["id"])) or not c.active)
    assert "本地内容" in results[0][0] and heading in results[0][0]
    assert "skill" in results[0][2]
    request = c.pending[b["id"]][0]
    assert "models.md" in request["detail"]
    c.answer(b["id"], request, True)
    qtbot.waitUntil(lambda: not c.active)
    assert "接入模型并开始聊天" in results[-1][1]
    check = bot.api.hosttools.skills.check_request
    with pytest.raises(ValueError, match="未分配"):
        check({"name": "diagnose"}, str(tmp_path), {})
    with pytest.raises(ValueError, match="目录"):
        check(
            dict(name="drifox-help", reference="../other.md"),
            str(tmp_path),
            {"drifox-help": str(skill_library[0]["path"] / "drifox-help")},
        )
    call("team.capability.attach", dict(change, mode="remove"))
    assert b["capabilities"] == ["drifox-help"] and other["capabilities"] == []
    assert c.start(b, "继续")
    qtbot.waitUntil(lambda: not c.active)
    assert heading not in results[-1][0] and "skill" not in results[-1][2]


def test_registered_skill_pack_and_project(bot, qtbot, monkeypatch, tmp_path, skill_library):
    from plugins.extension_host.registries.contribution_registry import ContributionRegistry
    from tools.eol_guard import write_text_keep_eol

    c = bot.controller()
    b = c.current
    b.update(workDir=str(tmp_path), hostTools=[], agentMode="agent")
    path = tmp_path / "guide"
    path.mkdir()
    write_text_keep_eol(path / "skill.md", "---\nname: guide\n---\n项目约定 A")
    # 独立的注册表同时隔离技能源与其快照，避免后续测试读到项目里的 guide。
    registry = ContributionRegistry()
    monkeypatch.setattr(ContributionRegistry, "get_instance", staticmethod(lambda: registry))
    registry.register_skill_source(
        "demo", "project", lambda wd: [dict(name="guide", path=str(wd / "guide"), source="project", auto_enable=True)]
    )
    call = c.api.invoke
    request = dict(botId=b["id"], refresh=True)
    view = call("team.capabilities", request)
    entry = next(s for s in view["skills"] if s["label"] == "guide")
    assert entry["preferred"] and entry["source"] == "当前项目"
    key = entry["name"]
    call("team.capability.save", dict(name="入门", kind="pack", items=[key]))
    call("team.capability.attach", dict(botId=b["id"], names=["入门", key]))
    prompts = []

    def stream(cfg, messages, *args):
        prompts.append(messages[0]["content"])
        yield StreamEvent("content_delta", text="已完成")

    monkeypatch.setattr(bot.model, "stream", stream)

    def run():
        assert c.start(b, "查看项目约定")
        qtbot.waitUntil(lambda: not c.active)
        return prompts[-1]

    assert run().count("项目约定 A") == 1
    write_text_keep_eol(path / "skill.md", "项目约定 B")
    b["capabilities"] = ["入门"]
    assert "项目约定 B" in run()
    next_dir = tmp_path / "next"
    (next_dir / "guide").mkdir(parents=True)
    write_text_keep_eol(next_dir / "guide" / "skill.md", "项目约定 C")
    b["workDir"] = str(next_dir)
    assert "项目约定" not in run()
    view = call("team.capabilities", request)
    assert any(s["name"] == key and s["missing"] for s in view["skills"])


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_registered_skills_web(bot, qtbot, skill_library):
    c = bot.controller()
    b = c.current
    other = bot.store.new_bot("B")
    c.data["bots"].append(other)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(880, 700)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, code)

    js("root.getElementById('bot-settings-item').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('dialog[open] [data-page=capabilities]')")))
    js("root.querySelector('.bt-settings-item[data-page=capabilities]').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.dri-skill-list button')")))
    assert js("return root.querySelector('.dri-skill-list').textContent.includes('drifox-help')")
    js("""const search=root.querySelector('.dri-skills input');
        search.value='drifox-help';search.dispatchEvent(new Event('input'));return true""")
    visible = ".dri-skill-list .bt-set-row:not([hidden]) button"
    assert js(f"return root.querySelectorAll('{visible}').length") == 1
    js(f"root.querySelector('{visible}').click();return true")
    qtbot.waitUntil(lambda: bool(b["capabilities"]))
    assert b["capabilities"][0].endswith(":drifox-help")
    qtbot.waitUntil(lambda: js(f"return root.querySelector('{visible}').textContent") == "已分配")
    js("""const target=root.querySelector('.dri-skills select');
        target.selectedIndex=1;target.dispatchEvent(new Event('change'));return true""")
    qtbot.waitUntil(lambda: js(f"return root.querySelector('{visible}')?.textContent") == "分配")
    js("root.querySelector('.dri-skill-filter').click();return true")
    qtbot.waitUntil(lambda: js(f"return root.querySelectorAll('{visible}').length") == 0)
    js("root.querySelector('.pi-capability-toolbar button:last-child').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.pi-capability-assignment:not([hidden])')")))
    js("""root.querySelector('input[aria-label="分配能力 drifox-help"]').click();
        root.querySelector('.pi-capability-assignment .pi-action-primary').click();return true""")
    qtbot.waitUntil(lambda: other["capabilities"] == b["capabilities"])
    qtbot.waitUntil(lambda: js(f"return root.querySelector('{visible}')?.textContent") == "已分配")
    skill_library.clear()
    js("root.querySelector('.dri-skill-tools button').click();return true")
    qtbot.waitUntil(lambda: js(f"return root.querySelector('{visible}')?.textContent") == "移除")
    js(f"root.querySelector('{visible}').click();return true")
    qtbot.waitUntil(lambda: not other["capabilities"])
    assert b["capabilities"]


def test_storage_scan_metadata_only(bot, tmp_path, monkeypatch):
    folder = tmp_path / "downloads"
    folder.mkdir()
    (folder / "sub").mkdir()
    for i in range(12):
        (folder / "sub" / f"{i}.zip").write_bytes(b"x" * i)
    (folder / "empty").touch()
    (tmp_path / "outside").write_bytes(b"x" * 999)
    try:
        (folder / "shortcut").symlink_to(tmp_path / "outside")
    except OSError:
        pass

    scan = bot.webview.StorageScan(str(folder))
    monkeypatch.setattr(Path, "open", lambda *args: pytest.fail("不应打开文件"))
    scan.run()
    result = scan.snapshot()
    assert result["count"] == 13 and result["total"] == 66
    assert [f["size"] for f in result["files"]] == list(range(11, 1, -1))
    assert result["files"][0]["path"] == str(Path("sub") / "11.zip")
    assert result["skipped"] == int((folder / "shortcut").is_symlink())
    assert not result["partial"]

    limited = bot.webview.StorageScan(str(folder))
    limited.run(limit=2)
    assert limited.snapshot()["partial"]
    stopped = bot.webview.StorageScan(str(folder))
    stopped.cancelled.set()
    stopped.run()
    assert not stopped.count and not stopped.result
    missing = bot.webview.StorageScan(str(folder / "missing"))
    missing.run()
    assert missing.snapshot()["status"] == "error"


def test_bot_external_directory_and_transient_output(bot, tmp_path, qtbot, monkeypatch):
    c = bot.controller()
    b = c.current
    work = tmp_path / "work"
    work.mkdir()
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "evidence.txt").write_bytes(b"ok")
    b.update(workDir=str(work), hostTools=["list"], files=True)
    inputs = []

    def stream(config, messages, tools, *rest):
        inputs.append((messages[0]["content"], messages[-1]))
        if len(inputs) == 1:
            yield StreamEvent("tool_call_begin", tool_call_id="ls", index=0, name="list")
            yield StreamEvent("tool_args_delta", index=0, text=json.dumps({"path": str(other)}))
        else:
            yield StreamEvent("content_delta", text="检查完毕")

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(b, "检查另一个目录")
    qtbot.waitUntil(lambda: bool(c.pending.get(b["id"])))
    system = inputs[0][0]
    assert "绝对路径" in system and "list_files" in system and str(work) in system
    req = c.pending[b["id"]][0]
    assert str(other) in req["detail"]
    c.answer(b["id"], req, True)
    qtbot.waitUntil(lambda: not c.active)
    assert "evidence.txt" in inputs[-1][1]["content"]
    record = b["chat"][-1]["toolEvents"][0]
    assert "evidence.txt" in c.api.invoke("drifox.output", {"id": record["previewId"]})
    assert b"evidence.txt" not in (c.store.home / "team.json").read_bytes()
    c.tool_previews.clear()
    assert "previewId" not in c.api._snapshot_locked()["state"]["bots"][0]["chat"][-1]["toolEvents"][0]
    b["hostTools"] = []
    assert c.start(b, "只使用目录工具")
    qtbot.waitUntil(lambda: not c.active)
    assert "list_files" in inputs[-1][0] and "绝对路径" not in inputs[-1][0]
    assert c.start(b, "侧问", aside=True)
    qtbot.waitUntil(lambda: not c.sides)
    assert "没有可调用的工具" in inputs[-1][0]


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_web_storage_and_starters(bot, qtbot, tmp_path, monkeypatch):
    from PyQt5.QtWidgets import QFileDialog

    c = bot.controller()
    folder = tmp_path / "downloads"
    folder.mkdir()
    note = folder / "meeting.txt"
    note.write_bytes(b"private-file-body")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(folder))
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *args: ([str(note)], ""))
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(720, 610)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const input=root.getElementById('content');" + code)

    assert js("""const box=root.getElementById('send').getBoundingClientRect();
        const plus=root.getElementById('plus'), menu=root.getElementById('plus-menu');
        return box.height<=54 && menu.hidden && menu.contains(root.getElementById('dri-aside')) &&
          root.getElementById('submit').getBoundingClientRect().left>input.getBoundingClientRect().right &&
          plus.getBoundingClientRect().right<input.getBoundingClientRect().left""")
    js("root.getElementById('plus').click();return true")
    qtbot.waitUntil(
        lambda: bool(
            js("""const m=root.getElementById('plus-menu').getBoundingClientRect();
        return m.height>160 && m.top>=0 && m.bottom<root.getElementById('send').getBoundingClientRect().top""")
        )
    )
    assert js("return root.querySelectorAll('.dri-starters button').length") == 3
    js("input.value='已有内容';root.querySelector('.dri-starters button').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.dri-file')")))
    assert js("return root.querySelector('.dri-file').textContent.includes('meeting.txt')")
    assert js("return input.value") == "已有内容"
    qtbot.waitUntil(lambda: js("return root.getElementById('plus-menu').hidden"))
    assert chat.bridge.scan is not None
    js("root.querySelector('.dri-storage footer button:last-child').click();return true")
    qtbot.waitUntil(lambda: chat.bridge.scan is None)
    draft = js("return input.value")
    assert draft.startswith("已有内容") and "meeting.txt" in draft and "private-file-body" not in draft
    assert not c.data["jobs"] and not c.current["chat"]
    js("input.value='';root.querySelector('.dri-starters button:nth-child(2)').click();return true")
    qtbot.waitUntil(lambda: bool(js("return input.value.includes('未决问题')")))
    assert js("return root.getElementById('attachments-draft').textContent.includes('meeting.txt')")
    assert not c.data["jobs"]
    chat.resize(335, 520)
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('[data-small]')")))
    assert js("return root.getElementById('submit').getBoundingClientRect().right<=innerWidth")
    js("root.getElementById('dri-tools').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.dri-presets')")))
    js("root.querySelector('.dri-presets button').click();return true")
    assert js(
        "return root.querySelector('input[name=list]').checked && !root.querySelector('input[name=bash]').checked"
    )
    js("root.querySelector('.dri-dialog footer button:last-child').click();return true")
    qtbot.waitUntil(lambda: "hostTools" in c.current)
    assert set(c.current["hostTools"]) == {"read", "list", "grep", "glob", "scan_repo"}
    assert not c.current["files"] and not c.current["mcp"]


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_file_wait_without_worker_opens_bot_creator(bot, qtbot):
    bot.controller()
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(760, 680)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, code)

    js("root.getElementById('schedule').click();return true")
    qtbot.waitUntil(lambda: bool(js("return root.textContent.includes('新建执行 Bot')")))
    assert not js("""return !!root.querySelector('[aria-label="执行条件任务的 Bot"]')""")
    js("""Array.from(root.querySelectorAll('button')).find(b => b.textContent === '新建执行 Bot').click();
        return true""")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.pi-create-bot:not([hidden])')")))
    assert not js("return !!root.querySelector('.pi-settings[open]')")


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_file_wait_uses_selected_bot_and_shows_its_workspace(bot, qtbot, tmp_path):
    c = bot.controller()
    c.api.invoke("team.bot.save", dict(name="编辑", workDir=str(tmp_path)))
    c.api.invoke("team.bot.save", dict(name="验收"))
    worker = next(b for b in c.data["bots"] if b["name"] == "验收")
    c.select(worker)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(730, 680)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const target=root.querySelector('[aria-label^=执行条件任务]');" + code)

    js("root.getElementById('schedule').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!target")))
    assert js("target.closest('details').open=true;return target.value") == worker["id"]
    assert "固定目录" in js("return target.form.textContent")
    assert not js("return !!target.form.querySelector('button[type=submit]')")
    js("target.selectedIndex=0;target.dispatchEvent(new Event('change'));return true")
    assert str(tmp_path) in js("return target.form.textContent")
    assert js("return !!target.form.querySelector('button[type=submit]')")
    js("""target.selectedIndex=1;target.dispatchEvent(new Event('change'));
        target.form.querySelector('button').click();return true""")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.pi-settings[open] #bot-form #bot-work-dir')")))
    assert js("return root.getElementById('bot-id').value") == worker["id"]
    assert not c.data["schedules"]


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
@pytest.mark.parametrize("custom", ["", "  周末出行  "])
def test_new_schedule_title_preview_and_override(bot, qtbot, custom):
    c = bot.controller()
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(730, 640)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const form=root.querySelector('.dri-schedule-editor form');" + code)

    js("root.getElementById('schedule').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.dri-schedule-header button')")))
    js("root.querySelector('.dri-schedule-header button').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!form")))
    assert js("return !form.querySelector('input').required")
    js(f"form.querySelector('input').value={json.dumps(custom)};return true")
    js("""const prompt=form.querySelector('textarea');
        prompt.value='  \\n  整理展馆开放时间  \\n按距离排序';
        prompt.dispatchEvent(new Event('input',{bubbles:true}));
        form.querySelector('.dri-schedule-times button').click();return true""")
    assert js("return form.querySelector('input').placeholder") == "自动取名 · 整理展馆开放时间"
    assert js("return form.querySelector('input').value") == custom
    js("form.querySelector('button[type=submit]').click();return true")
    qtbot.waitUntil(lambda: bool(c.data["schedules"]))
    task = c.data["schedules"][0]
    assert task["title"] == (custom.strip() or "整理展馆开放时间")
    assert task["prompt"].endswith("按距离排序")


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_schedule_from_group_draft(bot, qtbot):
    c = bot.controller()
    c.api.invoke("team.bot.save", dict(name="编辑"))
    c.api.invoke("team.room.save", dict(name="评审", members=[b["id"] for b in c.data["bots"]]))
    room = c.data["rooms"][0]
    c.select(room)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(730, 640)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const input=root.getElementById('content');" + code)

    js("root.querySelector('.dri-starters button').click();return true")
    assert js("return input.value.startsWith('@all ')")
    js("""input.value="整理周报";input.dispatchEvent(new Event('input',{bubbles:true}));
        root.getElementById('schedule').click();return true""")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.dri-schedule-editor form')")))
    assert js("return root.querySelector('.dri-schedule-editor textarea').value") == "整理周报"
    assert js("return root.querySelector('[aria-label=定时任务接收者]').value") == "room:" + room["id"]
    assert js("return input.value") == "整理周报"
    assert not c.data["schedules"] and not c.data["jobs"]
    js("""const form=root.querySelector('.dri-schedule-editor form');
        form.querySelector('button[type=submit]').click();return true""")
    assert "日期和时间" in js("return root.querySelector('.dri-schedule-error').textContent")
    js("""const form=root.querySelector('.dri-schedule-editor form');
        form.querySelector('input[type=date]').value='2001-01-01';
        form.querySelector('input[type=time]').value='10:00';
        form.querySelector('button[type=submit]').click();return true""")
    assert "晚于现在" in js("return root.querySelector('.dri-schedule-error').textContent")
    assert not c.data["schedules"]
    js("root.querySelector('.dri-schedule-times button').click();return true")
    assert js("""const date=root.querySelector('.dri-schedule-once input[type=date]').value;
        const time=root.querySelector('.dri-schedule-once input[type=time]').value;
        const delay=new Date(date+'T'+time).getTime()-Date.now();
        return delay>8*60000 && delay<=10*60000""")
    assert js("return root.querySelector('.dri-schedule-error').textContent") == ""
    js("root.querySelector('.dri-schedule-actions button[type=button]').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !root.querySelector('.pi-settings[open]')")))
    assert js("return input.value") == "整理周报"
    assert not c.data["schedules"]
    js("root.getElementById('schedule').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.dri-schedule-editor form')")))
    js("""const form=root.querySelector('.dri-schedule-editor form');
        const kind=form.querySelectorAll('select')[1];kind.value='every';kind.dispatchEvent(new Event('change'));
        form.querySelector('button[type=submit]').click();return true""")
    qtbot.waitUntil(lambda: bool(c.data["schedules"]))
    task = c.data["schedules"][0]
    assert task["title"] == "整理周报"
    assert task["targetId"] == room["id"] and task["prompt"] == "整理周报" and task["when"]["kind"] == "every"
    qtbot.waitUntil(
        lambda: bool(
            js("""return Array.from(root.querySelectorAll('.feature-card')).some(
        card => card.textContent.includes('发送给 群聊 · 评审') && card.textContent.includes('下次执行')
    )""")
        )
    )


def test_bot_theme_migration(bot):
    def load(prefs):
        return bot.store.normalize(dict(bots=[], rooms=[], prefs=prefs))["prefs"]

    assert load(dict(theme="deepseek", motion="normal"))["theme"] == "drifox"
    assert load(dict(theme="paper"))["theme"] == "paper"
    assert load(dict(theme="deepseek", appearanceMode="independent"))["theme"] == "deepseek"
    assert load(dict(theme="deepseek", accent="#182234"))["accent"] == "#182234"
    legacy = dict(theme="deepseek", appearanceMode="independent", appearance="light", accent="#4D6BFE")
    assert load(dict(legacy, appearance="dark"))["theme"] == "deepseek"
    assert load(dict(legacy, accent="#113355"))["theme"] == "deepseek"
    migrated = load(legacy.copy())
    assert migrated["theme"] == "drifox" and migrated["appearanceMode"] == "host" and migrated["accent"] is None
    migrated.update(legacy)
    assert load(migrated)["theme"] == "deepseek"
    prefs = load({})
    prefs["theme"] = "deepseek"
    assert load(prefs)["theme"] == "deepseek"


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_web_host_palette_live(bot, qtbot, monkeypatch):
    from plugins.qt_frontend.utils.theme_manager import ThemeManager

    # 重载测试会切换插件根目录。用独立的管理器读取真实系统主题，避免复用临时目录的主题索引。
    monkeypatch.setattr(ThemeManager, "_instance", None)
    manager = ThemeManager()
    monkeypatch.setattr(manager, "_theme_source_dirs", lambda: [ROOT.parent / "system-themes" / "themes"])
    monkeypatch.setattr(bot.webview, "theme_manager", manager)
    current = "lumia"
    monkeypatch.setattr(manager, "get_current_theme_id", lambda: current)
    c = bot.controller()
    b = c.current
    b["chat"] = [bot.store.line("User", "问题"), bot.store.line(b["name"], "回复", botId=b["id"])]
    side, chat = bot.webview.Sidebar(), bot.webview.Chat()
    for pane, width in ((side, 268), (chat, 740)):
        qtbot.addWidget(pane)
        pane.resize(width, 630)
        pane.show()
        wait_web(qtbot, pane)

    def js(code, pane=chat):
        return evaluate(qtbot, pane, "const app=root.querySelector('[data-dri]');" + code)

    def accent(pane):
        return js("return getComputedStyle(app).getPropertyValue('--bt-accent').trim()", pane)

    def switch(theme):
        nonlocal current
        current = theme
        bot.webview.UIEventBus.get_instance().publish(bot.webview.EV_THEME_CHANGED, theme_id=current)

    js("""window.saved=root.querySelector('.bt-bubble');root.getElementById('content').value='测试草稿';
        root.getElementById('dri-tools').click();return true""")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('dialog[open]')")))
    for name in ("crema", "graphite", "true-black"):
        switch(name)
        expected = manager.get_current_colors()["accent"].lower()
        qtbot.waitUntil(lambda: accent(chat) == expected and accent(side) == expected)
        assert js("return saved.isConnected && root.getElementById('content').value==='测试草稿'")
        assert js("return !!root.querySelector('dialog[open]')")
    assert js("return getComputedStyle(root.querySelector('#submit svg')).filter") == "brightness(0)"
    assert js("return getComputedStyle(root.querySelector('.dri-dialog')).backgroundColor") == "rgb(0, 0, 0)"
    js("root.querySelector('dialog[open]').close();root.getElementById('bot-settings-item').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('select[aria-label=主题]')")))
    js("""const theme=root.querySelector('select[aria-label=主题]');
        theme.value='paper';theme.dispatchEvent(new Event('change'));return true""")
    qtbot.waitUntil(lambda: accent(chat) == "#e08a6d" and accent(side) == "#e08a6d")
    switch("ocean")
    assert accent(chat) == "#e08a6d" and accent(side) == "#e08a6d"
    js("""const theme=root.querySelector('select[aria-label=主题]');
        theme.value='drifox';theme.dispatchEvent(new Event('change'));return true""")
    qtbot.waitUntil(lambda: accent(chat) == "#3498db" and accent(side) == "#3498db")
    side.hide()
    switch("lumia")
    side.show()
    qtbot.waitUntil(lambda: accent(side) == "#2563eb")


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_web_message_actions(bot, qtbot, monkeypatch):
    manager = bot.webview.theme_manager
    monkeypatch.setattr(manager, "get_current_theme_id", lambda: "lumia")
    monkeypatch.setattr(
        manager, "get_theme_backgrounds", lambda *args: {"window": {"enabled": True, "image": "test.png"}}
    )
    c = bot.controller()
    b = c.current
    b["chat"] = [
        bot.store.line("User", "问题"),
        bot.store.line(b["name"], "第一条回复", botId=b["id"]),
        bot.store.line(b["name"], "第二条回复", botId=b["id"]),
    ]
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(335, 520)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(
            qtbot,
            chat,
            """
            const rows = [...root.querySelectorAll('#transcript .bt-tools')];
            const tools = rows[2], area = root.getElementById('chat').getBoundingClientRect();
            const inside = el => {
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0 && r.left >= area.left && r.right <= area.right &&
                    r.top >= area.top && r.bottom <= area.bottom;
            };
        """
            + code,
        )

    assert js("return !!root.querySelector('[data-dri=chat][data-art]')")
    assert js("""return rows.length === 3 && rows.every(row => {
        const icons = [...row.querySelectorAll('.bt-tool > svg')], style = getComputedStyle(row);
        return style.visibility === 'visible' && style.opacity === '1' && icons.length === 4 &&
            icons.every(icon => icon.getBoundingClientRect().width > 0 && getComputedStyle(icon).visibility === 'visible');
    })""")
    assert js("""return rows[1].getBoundingClientRect().bottom <=
        root.querySelectorAll('.bt-group-name')[1].getBoundingClientRect().top""")
    js("""window.driCopy = async text => {window.copied = text};
        tools.querySelector('[aria-label=复制消息]').click();return true""")
    assert js("return window.copied") == "第二条回复"
    assert js("""return root.getElementById('notice').hidden && !!tools.querySelector('[aria-label=消息已复制]')""")
    js("""root.querySelector('[title=查找消息]').click();return true""")
    assert js("""return !root.querySelector('.pi-chat-find').hidden && root.getElementById('notice').hidden""")
    js("""root.querySelector('[title=关闭聊天查找]').click();return true""")
    assert js("""tools.querySelector('[aria-label=添加反应]').click();
        return inside(tools.querySelector('.bt-react-strip'))""")
    assert js("""tools.querySelector('[aria-label=更多消息操作]').click();
        return tools.querySelector('.bt-react-strip').hidden && inside(tools.querySelector('.bt-menu'))""")
    js("""tools.querySelector('[aria-label=回复这条消息]').click();return true""")
    assert js("return root.getElementById('content').value") == "> 第二条回复\n\n"


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_task_read_grant(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    b = c.current
    work = tmp_path / "work"
    work.mkdir()
    (work / "note.txt").write_bytes(b"check-this-result")
    (tmp_path / "outside.txt").write_bytes(b"private-data")
    b.update(workDir=str(work), hostTools=["list", "read", "write"])
    key = b["id"]
    calls = [
        ("list", dict(path=".")),
        ("read", dict(path="note.txt")),
        ("read", dict(path="../outside.txt")),
        ("write", dict(path="blocked.txt", content="no", description="测试写入")),
    ]
    outputs = []

    def stream(config, messages, *rest):
        if messages[-1]["role"] == "tool":
            outputs.append(messages[-1]["content"])
        if len(outputs) == len(calls):
            yield StreamEvent("content_delta", text="完成")
            return
        name, args = calls[len(outputs)]
        yield StreamEvent("tool_call_begin", tool_call_id=str(len(outputs)), index=0, name=name)
        yield StreamEvent("tool_args_delta", index=0, text=json.dumps(args))

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(480, 540)
    chat.show()
    wait_web(qtbot, chat)
    assert c.start(b, "测试授权")
    qtbot.waitUntil(lambda: chat.approval is not None)
    assert chat.approval.read.isVisible()
    other = bot.store.new_bot("B")
    c.data["bots"].append(other)
    c.select(other)
    assert chat.approval is None and c.pending[key]
    c.select(b)
    chat.approval.read.click()
    qtbot.waitUntil(lambda: chat.approval is not None)
    assert len(outputs) == 2 and "check-this-result" in outputs[-1]
    assert "outside.txt" in chat.approval.detail.toPlainText()
    assert chat.approval.read.isHidden()
    chat.approval.deny.click()
    qtbot.waitUntil(lambda: chat.approval is not None)
    assert chat.approval.request["name"] == "write" and chat.approval.read.isHidden()
    chat.approval.deny.click()
    qtbot.waitUntil(lambda: not c.active)
    assert all("拒绝" in output for output in outputs[2:]) and not (work / "blocked.txt").exists()
    outputs.clear()
    assert c.start(b, "另一次任务")
    qtbot.waitUntil(lambda: chat.approval is not None)
    assert chat.approval.request["name"] == "list"
    chat.approval.stop()
    assert not c.active and chat.approval is None


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_composer_drag_selection(bot, qtbot):
    from PyQt5.QtCore import QEvent, QPointF, Qt
    from PyQt5.QtGui import QKeyEvent, QMouseEvent
    from PyQt5.QtWidgets import QApplication

    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(690, 540)
    chat.show()
    wait_web(qtbot, chat)
    view = chat.view._view

    def js(code):
        return evaluate(qtbot, chat, "const t=root.getElementById('content');" + code)

    js("""t.focus();t.value='一二三四五六七八九十 ABCDEF\\n第二行文字测试';
        t.dispatchEvent(new Event('input',{bubbles:true}));return true""")
    qtbot.waitUntil(lambda: bool(js("return t.clientHeight>=48")))
    x, y = js("const box=t.getBoundingClientRect();return [box.left+4,box.top+12]")

    def drag(start, end):
        for kind, point in [
            (QEvent.Type.MouseButtonPress, start),
            (QEvent.Type.MouseMove, end),
            (QEvent.Type.MouseButtonRelease, end),
        ]:
            button = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else Qt.MouseButton.LeftButton
            held = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else Qt.MouseButton.LeftButton
            QApplication.sendEvent(
                view,
                QMouseEvent(kind, QPointF(x + point[0], y + point[1]), button, held, Qt.KeyboardModifier.NoModifier),
            )

    def selected():
        return js("return t.value.slice(t.selectionStart,t.selectionEnd)")

    drag((15, 0), (105, 0))
    qtbot.waitUntil(lambda: selected() == "二三四五六七")
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(view, QKeyEvent(kind, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier))
    qtbot.waitUntil(lambda: selected() == "二三四五六七八")
    QApplication.sendEvent(view, QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Shift, Qt.KeyboardModifier.NoModifier))
    drag((45, 24), (120, 0))
    qtbot.waitUntil(lambda: selected() == "九十 ABCDEF\n第二行")
    assert js("return t.selectionDirection") == "backward"

    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(view, QKeyEvent(kind, Qt.Key.Key_X, Qt.KeyboardModifier.NoModifier, "x"))
    qtbot.waitUntil(lambda: js("return t.value") == "一二三四五六七八x文字测试")


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_bot_interactive_routine_tools_and_exceptions(bot, qtbot, monkeypatch, tmp_path):
    from plugins.extension_host.managers.plugin_manager import PluginInfo, PluginManager

    # 单插件测试不走桌面清单扫描。加载真实文件工具声明，让编辑事务使用宿主版本库。
    core = ROOT.parent / "system-core"
    manifest = json.loads((core / ".drifox-plugin/plugin.json").read_bytes())
    plugin = PluginInfo("system-core", manifest, core, "system")
    monkeypatch.setitem(PluginManager.get_instance()._plugins, plugin.name, plugin)
    c = bot.controller()
    b = c.current
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"untouched")
    b.update(workDir=str(work), hostTools=["list", "bash", "write", "read"])
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(480, 610)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const mode=root.getElementById('dri-skip-approval');" + code)

    assert js("return mode.getAttribute('aria-checked')==='false' && !mode.closest('#send')")
    js("mode.click();return true")
    qtbot.waitUntil(lambda: chat.skip_panel is not None)
    assert not c.skip_approval
    chat.close_skip()
    assert not c.skip_approval
    js("mode.click();return true")
    qtbot.waitUntil(lambda: chat.skip_panel is not None)
    chat.skip_panel.enable.click()
    qtbot.waitUntil(lambda: js("return mode.getAttribute('aria-checked')==='true'"))
    assert bot.store.Store(c.store.home.parent).skip_approval()

    calls = [
        ("list", dict(path=".")),
        ("write", dict(path="new.txt", content="one", description="创建测试文件")),
        ("bash", dict(command="echo hello", description="测试命令")),
        ("write", dict(path="new.txt", content="two", description="覆盖")),
        ("read", dict(path="../outside.txt")),
        ("bash", dict(command="rm new.txt", description="删除")),
        ("list", dict(path=".")),
    ]
    outputs = []

    def stream(cfg, messages, *rest):
        if messages[-1]["role"] == "tool":
            outputs.append(messages[-1]["content"])
        if len(outputs) == len(calls):
            yield StreamEvent("content_delta", text="完成")
            return
        name, args = calls[len(outputs)]
        yield StreamEvent("tool_call_done", tool_call_id=str(len(outputs)), name=name, arguments=json.dumps(args))

    monkeypatch.setattr(bot.model, "stream", stream)
    js("""const input=root.getElementById('content');input.value='测试';
          input.dispatchEvent(new Event('input'));root.getElementById('submit').click();return true""")
    qtbot.waitUntil(lambda: chat.approval is not None)
    assert len(outputs) == 5 and "hello" in outputs[2] and "untouched" in outputs[4]
    assert "rm new.txt" in chat.approval.detail.toPlainText()
    assert (work / "new.txt").read_text().strip() == "two"
    js("mode.click();return true")
    qtbot.waitUntil(lambda: not c.skip_approval)
    chat.approval.deny.click()
    qtbot.waitUntil(lambda: chat.approval is not None)
    assert chat.approval.request["name"] == "list"
    chat.approval.once.click()
    qtbot.waitUntil(lambda: not c.active)
    assert len(outputs) == len(calls)
    assert outside.read_bytes() == b"untouched" and (work / "new.txt").read_text().strip() == "two"
    assert not bot.store.Store(c.store.home.parent).skip_approval()
    assert "skipApproval" not in c.store.path.read_text()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_bot_interactive_group_routine_tools(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    room = review_room(bot)
    room["workDir"] = str(tmp_path)
    for member in c.members(room):
        member.update(hostTools=["list", "bash"])
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(460, 570)
    chat.show()
    wait_web(qtbot, chat)
    outputs = []

    def stream(cfg, messages, *rest):
        i = sum(m["role"] == "tool" for m in messages)
        if i >= 2:
            outputs.append(messages[-1]["content"])
            yield StreamEvent("content_delta", text="完成")
            return
        name = "bash" if i else "list"
        args = dict(command="echo team-ok", description="测试") if i else dict(path=".")
        yield StreamEvent("tool_call_done", tool_call_id=str(i), name=name, arguments=json.dumps(args))

    monkeypatch.setattr(bot.model, "stream", stream)
    c.api.invoke("team.group.send", dict(roomId="g", content="@all 检查"))
    qtbot.waitUntil(lambda: len(c.pending["g"]) == 4)
    evaluate(qtbot, chat, "root.getElementById('dri-skip-approval').click();return true")
    qtbot.waitUntil(lambda: chat.skip_panel is not None)
    chat.skip_panel.enable.click()
    assert c.skip_approval and not c.pending["g"]
    qtbot.waitUntil(lambda: not c.active)
    assert len(outputs) == 4 and all("team-ok" in text for text in outputs)
    # 非前台发送的调用不继承自动执行。
    assert c.start(room, "@文档 再查")
    qtbot.waitUntil(lambda: chat.approval is not None)
    assert chat.approval.request["name"] == "list"
    chat.approval.stop()


def test_bot_skip_approval_is_local_and_rechecks_policy(bot, qtbot, monkeypatch, tmp_path):
    from plugins.tool_backend.execution import scoped

    c = bot.controller()
    b = c.current
    b.update(workDir=str(tmp_path), hostTools=["list"])
    c.api.invoke("team.prefs", {"skipApproval": True})
    assert not c.skip_approval and not c.store.skip_approval()
    assert not c.api._snapshot_locked()["state"]["skipApproval"]
    (c.store.home / "approval.json").write_bytes(b'{"enabled":1}')
    assert not c.store.skip_approval()
    history = []
    verdict = "allow"

    def stream(cfg, messages, *rest):
        if messages[-1]["role"] == "tool":
            history.append(messages[-1]["content"])
            yield StreamEvent("content_delta", text="结束")
        else:
            yield StreamEvent("tool_call_done", tool_call_id="ls", name="list", arguments='{"path":"."}')

    monkeypatch.setattr(bot.model, "stream", stream)
    monkeypatch.setattr(scoped.sandbox, "sandbox_check_tool", lambda *args, **kwargs: verdict)
    assert c.start(b, "列出文件", manual=True)
    qtbot.waitUntil(lambda: bool(c.pending.get(b["id"])))
    verdict = "deny"
    c.set_skip_approval(True)
    qtbot.waitUntil(lambda: not c.active)
    assert "权限已变更" in history[0]
    verdict = "confirm"
    assert c.start(b, "再次查看", manual=True)
    qtbot.waitUntil(lambda: bool(c.pending.get(b["id"])))
    request = c.pending[b["id"]][0]
    assert not request["optional"] and request["readScope"] is None
    c.answer(b["id"], request, False)
    qtbot.waitUntil(lambda: not c.active)
    assert "拒绝" in history[-1]


def test_terminal_grant_per_member_and_turn(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    a, b = c.current, bot.store.new_bot("B")
    c.data["bots"].append(b)
    for member in (a, b):
        member.update(workDir=str(tmp_path), hostTools=["bash", "list"])
    group = dict(id="g", name="G", log=[], members=[a["id"], b["id"]], adminId=a["id"], replyMode="everyone")
    c.data["rooms"].append(group)
    calls = {"Chief": ["list"] + ["bash"] * 5, "B": ["bash"]}
    results = {}

    def stream(config, messages, *rest):
        name = config["模型名称"]
        outputs = [m["content"] for m in messages if m["role"] == "tool"]
        i = len(outputs)
        if i == len(calls[name]):
            results[name] = outputs
            yield StreamEvent("content_delta", text="完成")
            return
        tool = calls[name][i]
        args = dict(path=".") if tool == "list" else dict(command=f"echo probe-{i}", description="检查环境")
        yield StreamEvent("tool_call_done", tool_call_id=str(i), name=tool, arguments=json.dumps(args))

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(group, "查找资料")
    prompts = []
    while c.active:
        qtbot.waitUntil(lambda: bool(c.pending.get("g")) or not c.active)
        if c.active:
            req = c.pending["g"][0]
            prompts.append((req["bot"], req["name"]))
            c.answer("g", req, "terminal-task" if req["name"] == "bash" else "read-task")
    assert sorted(prompts) == [("B", "bash"), ("Chief", "bash"), ("Chief", "list")]
    assert "probe-0" in results["B"][0]
    assert all(f"probe-{i}" in results["Chief"][i] for i in range(1, 6))
    assert c.start(group, "@B 继续")
    qtbot.waitUntil(lambda: bool(c.pending.get("g")) or not c.active)
    assert c.pending["g"][0]["name"] == "bash"
    c.stop("g")


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_terminal_buttons_and_disabled_batch(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    b = c.current
    b.update(workDir=str(tmp_path), hostTools=["bash", "list"])
    marker = tmp_path / "keep.txt"
    marker.write_bytes(b"keep")
    results = []

    def stream(config, messages, tools, *rest):
        if messages[-1]["role"] == "user":
            for i, command in enumerate(("echo first", "echo second", "rm keep.txt", "echo last")):
                args = dict(command=command, description="测试终端审批")
                yield StreamEvent(
                    "tool_call_done", tool_call_id=str(i), index=i, name="bash", arguments=json.dumps(args)
                )
        elif messages[-1]["tool_call_id"] == "3":
            results.extend(m["content"] for m in messages if m["role"] == "tool")
            assert {s["function"]["name"] for s in tools} == {"list"}
            yield StreamEvent("tool_call_done", tool_call_id="4", name="list", arguments='{"path":"."}')
        else:
            results.append(messages[-1]["content"])
            yield StreamEvent("content_delta", text="改用文件工具完成")

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(480, 540)
    chat.show()
    wait_web(qtbot, chat)
    assert c.start(b, "测试终端授权")
    qtbot.waitUntil(lambda: chat.approval is not None)
    panel = chat.approval
    assert panel.terminal.isVisible() and panel.read.isHidden()
    assert panel.terminal_off.isVisible() and panel.once.isVisible()
    assert chat.width() == 480
    chat.sync_approval()
    assert chat.approval is panel
    with pytest.raises(ValueError):
        c.api.invoke("team.question.answer", dict(id=panel.request["id"], text="terminal-task"))
    panel.terminal.click()
    qtbot.waitUntil(lambda: chat.approval is not None)
    panel = chat.approval
    assert "rm keep.txt" in panel.detail.toPlainText()
    assert panel.terminal.isHidden() and panel.terminal_off.isVisible()
    panel.decide("terminal-task")
    assert chat.approval is panel
    panel.terminal_off.click()
    qtbot.waitUntil(lambda: chat.approval is not None)
    panel = chat.approval
    assert panel.request["name"] == "list" and panel.read.isVisible()
    assert panel.terminal.isHidden() and panel.terminal_off.isHidden()
    panel.read.click()
    qtbot.waitUntil(lambda: not c.active)
    assert "first" in results[0] and "second" in results[1]
    assert all("停用终端" in text for text in results[2:4])
    assert marker.name in results[4] and marker.read_bytes() == b"keep"
    assert b["chat"][-1]["text"] == "改用文件工具完成"


def test_terminal_policy_rechecked_for_each_command(bot, qtbot, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from plugins.tool_backend.execution import scoped as ht

    c = bot.controller()
    b = c.current
    b.update(workDir=str(tmp_path), hostTools=["bash"])
    toggles = {}
    settings = SimpleNamespace(
        tool_toggles=SimpleNamespace(value=toggles),
        tool_permission_policy=SimpleNamespace(value={}),
        tool_off_behavior=SimpleNamespace(value="ask"),
    )
    monkeypatch.setattr(ht, "base_settings", lambda: settings)
    verdict = "allow"

    def check(name, args, *, workdir):
        assert name == "bash" and workdir == tmp_path.resolve()
        return verdict

    monkeypatch.setattr(ht, "sandbox", SimpleNamespace(sandbox_check_tool=check, is_delete_command=lambda cmd: False))
    outputs = []

    def stream(config, messages, *rest):
        nonlocal verdict
        if messages[-1]["role"] == "tool":
            outputs.append(messages[-1]["content"])
        i = len(outputs)
        if i == 4:
            yield StreamEvent("content_delta", text="结束")
            return
        verdict = ["allow", "confirm", "deny", "allow"][i]
        toggles["bash"] = i != 3
        args = dict(command=f"echo probe-{i}", description="测试")
        yield StreamEvent("tool_call_done", tool_call_id=str(i), name="bash", arguments=json.dumps(args))

    monkeypatch.setattr(bot.model, "stream", stream)
    key = b["id"]
    assert c.start(b, "检查授权")
    for index, policy in [(0, "allow"), (1, "confirm"), (3, "confirm")]:
        qtbot.waitUntil(lambda: bool(c.pending.get(key)) or not c.active)
        req = c.pending[key][0]
        assert f"probe-{index}" in req["detail"] and req["terminal"] == policy
        c.answer(key, req, "terminal-task" if index == 0 else False)
    qtbot.waitUntil(lambda: not c.active)
    assert "probe-0" in outputs[0] and "拒绝" in outputs[1] and "拦截" in outputs[2] and "拒绝" in outputs[3]


def test_terminal_denial_survives_new_description_and_grant(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    b = c.current
    b.update(workDir=str(tmp_path), hostTools=["bash"])

    def stream(config, messages, *rest):
        if messages[-1]["role"] == "user":
            for i, command in enumerate(("echo denied", "echo allowed", "echo denied")):
                args = dict(command=command, description=f"说明 {i}")
                yield StreamEvent(
                    "tool_call_done", tool_call_id=str(i), index=i, name="bash", arguments=json.dumps(args)
                )
        else:
            yield StreamEvent("content_delta", text=messages[-1]["content"])

    monkeypatch.setattr(bot.model, "stream", stream)
    key = b["id"]
    assert c.start(b, "检查拒绝记录")
    for index, decision in enumerate((False, "terminal-task")):
        qtbot.waitUntil(lambda: bool(c.pending.get(key)))
        request = c.pending[key][0]
        assert f"说明 {index}" in request["detail"]
        c.answer(key, request, decision)
    qtbot.waitUntil(lambda: not c.active)
    assert "已跳过重复请求" in b["chat"][-1]["text"]


def test_read_grant_bounds(bot, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from plugins.tool_backend.execution import scoped as ht

    settings = SimpleNamespace(tool_toggles=SimpleNamespace(value={}))
    monkeypatch.setattr(ht, "base_settings", lambda: settings)
    work = tmp_path / "work"
    work.mkdir()
    (work / "doc").write_bytes(b"test")
    outside = tmp_path / "outside"
    outside.write_bytes(b"other")
    host = {"read", "list", "scan_repo", "glob", "grep", "bash", "websearch", "write", "skill"}

    def scope(name, path=".", **args):
        return ht.read_scope(name, dict(path=path, **args), work, host)

    for name in ("list", "scan_repo", "list_files", "glob"):
        assert scope(name) == work.resolve()
    for name in ("read", "read_file", "grep"):
        assert scope(name, "doc") == work.resolve()
        assert scope(name, str(outside)) is None
    for name in ("bash", "write", "websearch", "skill", "create_file", "mcp_test", "grep"):
        assert scope(name) is None
    assert scope("glob", pattern="dir/*") is None
    settings.tool_toggles.value["read"] = False
    assert scope("read", "doc") is None
    settings.tool_toggles.value.clear()
    try:
        (work / "link").symlink_to(outside)
    except OSError:
        return
    assert scope("read", "link") is None


def make_plan(c, names, dependencies):
    ids = {}
    for name in names:
        worker = sys.modules["ui_plugin_system_bot.store"].new_bot(name)
        c.data["bots"].append(worker)
        ids[name] = worker["id"]
    return json.dumps(
        dict(
            reply="按分工处理",
            assignments=[
                dict(botId=ids[n], task=n + "的任务", dependsOn=[ids.get(d, d) for d in dependencies.get(n, [])])
                for n in names
            ],
        ),
        ensure_ascii=False,
    )


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_planner_handoff_progress(bot, qtbot, monkeypatch):
    c = bot.controller()
    plan = make_plan(c, ["复核", "统计", "独立"], {"复核": ["统计"]})
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(360, 660)
    chat.show()
    wait_web(qtbot, chat)
    review = threading.Event()
    release = threading.Event()
    first = threading.Barrier(2)
    seen = {}

    def stream(cfg, history, tools, *args):
        name = cfg["模型名称"]
        if name == "Chief":
            if len(history) == 2:
                yield StreamEvent("content_delta", text=plan)
                return
            assert not tools
        if name in ("统计", "独立"):
            first.wait(5)
        if name == "独立":
            release.wait(10)
        if name == "复核":
            review.set()
        seen[name] = json.dumps(history, ensure_ascii=False)
        yield StreamEvent("content_delta", text="交付-" + name)

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        assert c.start(c.current, "并行评审")
        qtbot.waitUntil(review.is_set)
        qtbot.waitUntil(
            lambda: (
                evaluate(qtbot, chat, """return root.querySelectorAll('.dri-step[data-status=completed]').length""")
                == 2
            )
        )
        assert evaluate(
            qtbot,
            chat,
            """const b=root.querySelector('.dri-assignments');
            return root.querySelector('.pi-working-status').textContent.includes('独立') &&
                b.textContent.includes('上游 · 统计') && b.textContent.includes('复核的任务') &&
                b.querySelector('[data-status=running]').textContent.includes('独立') &&
                b.getBoundingClientRect().right <= innerWidth && b.scrollWidth <= b.clientWidth+1""",
        )
    finally:
        release.set()
    qtbot.waitUntil(lambda: not c.active)
    assert c.data["jobs"][-1]["status"] == "completed"
    assert "交付-统计" in seen["复核"] and "交付-独立" not in seen["复核"]
    assert all("交付-" + n in seen["Chief"] for n in ["统计", "独立", "复核"])
    assert "复核的任务" in seen["复核"] and "复核的任务" not in seen["统计"]
    qtbot.waitUntil(
        lambda: evaluate(
            qtbot,
            chat,
            """return root.querySelectorAll(
        '.dri-step[data-status=completed]').length === 3 && root.getElementById('transcript').textContent.includes('· 汇总')""",
        )
    )


def test_planner_partial_failure_and_cycles(bot, qtbot, monkeypatch):
    c = bot.controller()
    plan = make_plan(c, ["依赖", "上游", "独立", "循环", "缺席"], {"依赖": ["上游"], "循环": ["循环"], "缺席": ["X"]})
    calls = []

    def stream(cfg, history, tools, *args):
        name = cfg["模型名称"]
        calls.append(name)
        if name == "上游":
            yield StreamEvent("content_delta", text="不完整的数据")
            raise ValueError("上游离线")
        if name == "Chief" and len(calls) > 1:
            body = json.dumps(history, ensure_ascii=False)
            assert not tools and "上游离线" in body and "不完整的数据" not in body and "独立已完成" in body
            yield StreamEvent("content_delta", text="部分交付")
        else:
            yield StreamEvent("content_delta", text=plan if name == "Chief" else "独立已完成")

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(c.current, "处理")
    qtbot.waitUntil(lambda: not c.active)
    assert sorted(calls) == sorted(["Chief", "上游", "独立", "Chief"])
    log = c.current["chat"]
    assert [s["status"] for s in log[1]["assignments"]] == ["blocked", "failed", "completed", "blocked", "blocked"]
    assert log[-2]["text"] == "部分交付"
    assert c.data["jobs"][-1]["status"] == "error" and "上游离线" in log[-1]["text"]
    assert all("durationMs" in m for m in log if m["text"] in ("部分交付", "独立已完成"))


def test_planner_stop_keeps_pending_work_closed(bot, qtbot, monkeypatch):
    c = bot.controller()
    plan = make_plan(c, ["复核", "执行"], {"复核": ["执行"]})
    release = threading.Event()
    calls = []

    def stream(cfg, *args):
        calls.append(cfg["模型名称"])
        if cfg["模型名称"] != "Chief":
            release.wait(4)
        yield StreamEvent("content_delta", text=plan)

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        c.start(c.current, "测试停止")
        qtbot.waitUntil(lambda: len(c.current["chat"]) == 3)
        c.stop(c.current["id"])
    finally:
        release.set()
    assert [s["status"] for s in c.current["chat"][1]["assignments"]] == ["cancelled", "cancelled"]
    assert calls == ["Chief", "执行"]


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_memory_suggestion_correct_and_recall(bot, qtbot, monkeypatch):
    c = bot.controller()
    b = c.current
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(355, 615)
    chat.show()
    wait_web(qtbot, chat)
    prompts = []

    def stream(cfg, messages, *args):
        prompts.append(messages[0]["content"])
        yield StreamEvent("content_delta", text="记住：模型说的话不能触发保存")

    def send(text):
        assert c.start(b, text)
        qtbot.waitUntil(lambda: not c.active)

    def js(code):
        return evaluate(qtbot, chat, "const card = root.querySelector('.dri-memory-suggestion');" + code)

    def click(action):
        qtbot.waitUntil(lambda: bool(js("return card && card.getBoundingClientRect().width > 0")))
        js(f"card.querySelector('[data-memory={action}]').click()")
        qtbot.waitUntil(lambda: js("return !card"))

    monkeypatch.setattr(bot.model, "stream", stream)
    send("记住：周报格式：按天列出")
    assert not c.data["memories"]
    click("save")
    key = "bot:" + b["id"]
    saved = c.data["memories"][key][0]
    assert saved["text"] == "按天列出" and saved["evidence"] == "记住：周报格式：按天列出"
    send("更正：周报格式改为按项目归类")
    assert "周报格式：按天列出" in prompts[-1]
    qtbot.waitUntil(lambda: js("return card?.querySelector('del')?.textContent") == "按天列出")
    assert js("return card.textContent.includes('确认更新') && card.getBoundingClientRect().right <= innerWidth")
    click("save")
    assert len(c.data["memories"][key]) == 1
    assert c.data["memories"][key][0]["id"] == saved["id"]
    send("以后请用英文回复")
    click("dismiss")
    send("写周报")
    assert len(prompts) == 4 and "周报格式：按项目归类" in prompts[-1]
    assert "按天列出" not in prompts[-1] and "英文" not in prompts[-1]
    assert js("return !card")
    assert bot.store.Store(c.store.home.parent).data["memories"] == c.data["memories"]


def test_memory_suggestion_boundaries_and_budget(bot, qtbot, monkeypatch):
    c = bot.controller()
    b = c.current
    key = "bot:" + b["id"]
    room = dict(id="g", name="群", adminId=b["id"], members=[b["id"]], log=[])
    c.data["rooms"].append(room)
    prompts = []

    def stream(cfg, messages, *args):
        prompts.append(messages[0]["content"])
        yield StreamEvent("content_delta", text="以后模型输出也不保存")

    monkeypatch.setattr(bot.model, "stream", stream)
    for text, extra in [
        ("记住：密码是xyz", {}),
        ("记住：API_KEY=secret", {}),
        ("记住：文字", dict(refs=[{"text": "其他"}])),
        ("记住：文字", dict(task={"id": "scheduled"})),
        ("记住：第一行\n第二行", {}),
        ("以后要这样做吗？", {}),
    ]:
        assert c.start(b, text, **extra)
        qtbot.waitUntil(lambda: not c.active)
    c.data["prefs"]["memoryReview"] = False
    assert c.start(b, "记住格式偏好")
    qtbot.waitUntil(lambda: not c.active)
    assert not any(m.get("suggestMemory") for m in b["chat"])
    c.data["prefs"]["memoryReview"] = True
    c.data["memories"][key] = [{"text": "私聊专属", "scope": "own"}, {"text": "团队规则", "scope": "team"}]
    assert c.start(room, "记住：评审：给出依据")
    qtbot.waitUntil(lambda: not c.active)
    assert "私聊专属" not in prompts[-1] and "团队规则" in prompts[-1]
    state = c.api.invoke("team.bootstrap", {})
    row = state["rooms"][0]["log"][0]
    payload = dict(targetId="g", lineId=row["id"], suggestion=row["memorySuggestion"], action="save")
    with pytest.raises(ValueError):
        c.api.invoke("team.memory.decide", dict(payload, suggestion={"text": "伪造"}))
    c.api.invoke("team.memory.decide", payload)
    with pytest.raises(ValueError):
        c.api.invoke("team.memory.decide", payload)
    assert c.data["memories"]["room:g"][0]["scope"] == "group"
    c.data["memories"][key].append(dict(topic="月报", text="优先项目进展", scope="own"))
    c.data["memories"][key].extend(dict(text=str(i) + "无关" * 3000, scope="own") for i in range(10))
    assert c.start(b, "现在整理月报")
    qtbot.waitUntil(lambda: not c.active)
    assert "优先项目进展" in prompts[-1] and "给出依据" not in prompts[-1] and len(prompts[-1]) < 22_000


def test_resume_only_missing_members_and_summary(bot, qtbot, monkeypatch):
    c = bot.controller()
    b = c.current
    plan = make_plan(c, ["统计", "核查", "跟进"], {"核查": ["统计"], "跟进": ["核查"]})
    calls = []
    histories = []

    def stream(cfg, history, tools, *args):
        name = cfg["模型名称"]
        calls.append(name)
        histories.append(json.dumps(history, ensure_ascii=False))
        if calls == ["Chief"]:
            yield StreamEvent("content_delta", text=plan)
            return
        if name == "核查" and calls.count("核查") == 1:
            raise ValueError("核查暂不可用")
        if name == "Chief" and calls.count("Chief") == 3:
            raise ValueError("汇总暂不可用")
        yield StreamEvent("content_delta", text=name + "交付了")

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(b, "整理报告")
    qtbot.waitUntil(lambda: not c.active)
    assert calls == ["Chief", "统计", "核查", "Chief"]
    api = c.api.invoke
    job_id = c.data["jobs"][-1]["id"]
    assert api("team.recovery", dict(action="inspect", jobId=job_id))["resumeCount"] == 2
    b["chat"].append(bot.store.line("User", "新对话不要混入恢复"))
    with pytest.raises(ValueError):
        api("team.recovery", dict(action="continue", jobId=job_id, confirm=False))
    api("team.recovery", dict(action="continue", jobId=job_id, confirm=True))
    qtbot.waitUntil(lambda: not c.active)
    assert calls[4:] == ["核查", "跟进", "Chief"]
    assert "统计交付了" in histories[4] and "核查交付了" in histories[5]
    assert all("新对话不要混入恢复" not in messages for messages in histories[4:])
    assert c.data["jobs"][-1]["status"] == "error"
    with pytest.raises(ValueError):
        api("team.recovery", dict(action="continue", jobId=job_id, confirm=True))
    job_id = c.data["jobs"][-1]["id"]
    assert api("team.recovery", dict(action="inspect", jobId=job_id))["resumeCount"] == 0
    api("team.recovery", dict(action="continue", jobId=job_id, confirm=True))
    qtbot.waitUntil(lambda: not c.active)
    assert calls[7:] == ["Chief"]
    assert c.data["jobs"][-1]["status"] == "completed"
    assert all(name + "交付了" in histories[-1] for name in ("统计", "核查", "跟进"))
    assert not api("team.recovery", dict(action="list"))["jobs"]
    assert all(s["reused"] for s in b["chat"][-2]["assignments"])


def test_recovery_receipt_and_attention(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    b = c.current
    b.update(files=True, workDir=str(tmp_path))
    api = c.api.invoke
    calls = []

    def stream(cfg, messages, *args):
        calls.append(messages)
        if len(calls) == 1:
            yield StreamEvent("tool_call_begin", tool_call_id="read", index=0, name="read_file")
            yield StreamEvent("tool_args_delta", index=0, text='{"path":"sample.txt"}')
        elif len(calls) == 2:
            raise ValueError("模拟失败")
        else:
            yield StreamEvent("content_delta", text="已收到")

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(b, "执行任务")
    qtbot.waitUntil(lambda: bool(c.pending.get(b["id"])))
    pending = api("team.attention", {})["rows"][0]
    assert pending["category"] == "needs"
    with pytest.raises(ValueError):
        api("team.attention", dict(action="seen", id=pending["id"]))
    c.answer(b["id"], c.pending[b["id"]][0], False)
    qtbot.waitUntil(lambda: not c.active)
    issue = api("team.attention", {"category": "issues"})["rows"][0]
    report = api("team.recovery", dict(action="receipt", jobId=issue["id"]))
    assert report["tools"] == [dict(name="read_file", calls=1, failures=1, cancelled=0)]
    assert report["observedEvents"] == 4 and "read_file" in report["events"][2]["label"]
    assert "sample.txt" not in json.dumps(report)
    with pytest.raises(ValueError):
        api("team.attention", dict(action="seen", id=issue["id"], version="old"))
    api("team.attention", dict(action="seen", id=issue["id"], version=issue["version"]))
    assert api("team.attention", {"category": "issues"})["total"] == 0
    assert api("team.recovery", dict(action="list"))["jobs"]
    b["chat"].append(bot.store.line("User", "另一个任务"))
    api("team.recovery", dict(action="continue", jobId=issue["id"], confirm=True))
    qtbot.waitUntil(lambda: not c.active)
    assert "另一个任务" not in json.dumps(calls[-1], ensure_ascii=False)
    assert "执行任务" in calls[-1][-1]["content"]
    assert api("team.attention", {"category": "done"})["total"] == 1
    c.select(b)
    assert c.start(b, "单独的新任务")
    qtbot.waitUntil(lambda: not c.active)
    assert api("team.attention", {"category": "done"})["total"] == 1


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_web_preset_team_to_summary(bot, qtbot, monkeypatch):
    c = bot.controller()
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(650, 715)
    chat.show()
    wait_web(qtbot, chat)
    calls = {}
    ready = threading.Barrier(2)

    def js(code):
        return evaluate(qtbot, chat, "const input=root.getElementById('content');" + code)

    def stream(cfg, history, tools, *args):
        name = cfg["模型名称"]
        assert not tools
        calls[name] = json.dumps(history, ensure_ascii=False)
        if name != "评审主持":
            ready.wait(5)
        yield StreamEvent("content_delta", text="交付-" + name)

    monkeypatch.setattr(bot.model, "stream", stream)
    js("root.getElementById('new').click();return true")
    qtbot.waitUntil(lambda: js("""return !!root.querySelector('[data-id="组建工作组"]')"""))
    js("""root.querySelector('[data-id="组建工作组"]').click();return true""")
    qtbot.waitUntil(lambda: js("return !!root.querySelector('[data-create-team=review]')"))
    js("root.querySelector('.dri-team-options [data-preset=project]').click();return true")
    assert js("return root.querySelector('.dri-team-preview').textContent.includes('只读文件')")
    assert len(c.data["bots"]) == 1 and not c.data["rooms"]
    js("root.querySelector('.dri-team-options [data-preset=review]').click();return true")
    js("root.querySelector('[data-create-team=review]').click();return true")
    qtbot.waitUntil(lambda: js("return !!root.querySelector('#dri-run-team') && !root.querySelector('dialog[open]')"))
    assert c.current["name"] == "方案评审"
    js("input.value='是否分批上线';root.getElementById('dri-run-team').click();return true")
    qtbot.waitUntil(lambda: js("return input.value") == "/team 是否分批上线")
    assert not c.data["jobs"]
    js("root.getElementById('submit').click();return true")
    qtbot.waitUntil(lambda: bool(c.data["jobs"]) and not c.active)
    assert c.data["jobs"][-1]["status"] == "completed"
    assert len(calls) == 3 and "交付-风险审查" in calls["评审主持"] and "交付-可行性分析" in calls["评审主持"]
    assert c.current["log"][-1]["kind"] == "summary"
    qtbot.waitUntil(lambda: js("return root.querySelectorAll('.dri-step[data-status=completed]').length") == 2)


def test_preset_restrictions_and_handoffs(bot, qtbot, monkeypatch):
    c = bot.controller()
    with pytest.raises(ValueError):
        c.api.invoke("team.presets", dict(key="project", action="create"))
    assert not c.data["rooms"]
    c.api.invoke("team.presets", dict(key="project", action="create", confirm=True))
    room = c.current
    people = c.members(room)
    assert not people[0]["hostTools"] and set(people[1]["hostTools"]) == {"read", "list", "grep", "scan_repo", "glob"}
    requests = []

    def stream(cfg, messages, tools, *args):
        requests.append(
            (cfg["模型名称"], json.dumps(messages, ensure_ascii=False), [t["function"]["name"] for t in tools])
        )
        yield StreamEvent("content_delta", text="交付-" + cfg["模型名称"])

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(room, "/team 检查项目")
    qtbot.waitUntil(lambda: not c.active)
    assert [r[0] for r in requests] == ["代码走查", "回归复核", "巡检负责人"]
    assert "交付-代码走查" in requests[1][1] and "交付-回归复核" in requests[2][1]
    assert all(not set(r[2]) - set(people[1]["hostTools"]) for r in requests)
    room["members"].pop()
    with pytest.raises(ValueError, match="成员已变化"):
        c.start(room, "/team 重新检查")
    c.api.invoke("team.presets", dict(key="research", action="create", confirm=True))
    assert set(c.members(c.current)[1]["hostTools"]) == {"websearch", "webfetch"}
    assert len(c.data["jobs"]) == 1 and len(c.data["rooms"]) == 2


def test_repeated_denial_finishes_without_another_prompt(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    b = c.current
    b.update(files=True, workDir=str(tmp_path))
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append(bool(tools))
        if tools:
            params = '{"path":"x","text":"data"}' if len(calls) == 1 else '{"text":"data", "path":"x"}'
            yield StreamEvent("tool_call_done", tool_call_id=str(len(calls)), name="create_file", arguments=params)
        else:
            assert "连续失败" in messages[0]["content"] and "已跳过重复请求" in messages[-1]["content"]
            yield StreamEvent("content_delta", text="没有写入文件")

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(b, "测试")
    qtbot.waitUntil(lambda: bool(c.pending.get(b["id"])))
    c.answer(b["id"], c.pending[b["id"]][0], False)
    qtbot.waitUntil(lambda: not c.active)
    assert calls == [True, True, False] and not (tmp_path / "x").exists()
    assert b["chat"][-1]["text"] == "没有写入文件" and "停止重试" in b["chat"][-1]["toolStop"]
    assert c.start(b, "再次测试")
    qtbot.waitUntil(lambda: bool(c.pending.get(b["id"])))
    c.stop(b["id"])


def test_ten_rounds_end_in_a_tool_free_delivery(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    b = c.current
    b.update(files=True, workDir=str(tmp_path))
    for i in range(10):
        (tmp_path / f"{i}.txt").write_bytes(str(i).encode())
    requests = []

    def stream(cfg, messages, tools, *args):
        i = len(requests)
        requests.append(bool(tools))
        if i < 10:
            yield StreamEvent(
                "tool_call_done", tool_call_id=str(i), name="read_file", arguments=json.dumps(dict(path=f"{i}.txt"))
            )
        else:
            assert [m["content"] for m in messages if m["role"] == "tool"] == list("0123456789")
            yield StreamEvent("content_delta", text="十份材料核对完毕")

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(b, "逐份核对")
    qtbot.waitUntil(lambda: bool(c.pending.get(b["id"])))
    c.answer(b["id"], c.pending[b["id"]][0], "read-task")
    qtbot.waitUntil(lambda: not c.active)
    assert requests == [True] * 10 + [False]
    assert b["chat"][-1]["text"] == "十份材料核对完毕"
    assert c.data["jobs"][-1]["status"] == "completed"


def test_bot_progress_batch_cost(bot, monkeypatch, qtbot):
    from queue import SimpleQueue
    from types import SimpleNamespace

    c = bot.controller()
    b = c.current
    key = b["id"]
    user = bot.store.line("User", "背景" * 10240)
    stable = [bot.store.line("成员", "数据" * 8192, botId=str(i), durationMs=100) for i in range(8)]
    row = bot.store.line("Chief", "", botId=key)
    b["chat"] = [user, *stable, row]
    job = dict(userId=user["id"], toolCalls=0, status="running")
    turn = SimpleNamespace(job=job, events=SimpleQueue())
    c.active[key] = turn
    c.pending[key] = []
    writes, payloads = [], []
    save = c.store.write_snapshot
    pane = SimpleNamespace(c=c, isVisible=lambda: True, emit_web=lambda event, data: payloads.append(data))
    c.progress.connect(lambda *args: bot.webview.Pane.progress(pane, *args))
    def write(snapshot):
        save(snapshot)
        writes.append(snapshot[0])

    monkeypatch.setattr(c.store, "write_snapshot", write)
    try:
        for _ in range(30):
            turn.events.put(("delta", row["id"], "测" * 24))
            c.drain()
        assert len(payloads) == 30 and sum(len(json.dumps(p).encode()) for p in payloads) < 12_000
        assert all([r["id"] for r in p["rows"]] == [row["id"]] for p in payloads)
        assert "".join(p["rows"][0]["appendText"] for p in payloads) == row["text"]
        assert not writes
        for i in range(10):
            turn.events.put(("usage", dict(id=str(i))))
            turn.events.put(("tool", row["id"], "list"))
            turn.events.put(("tool_end", row["id"], dict(status="completed", detail="返回结果")))
        c.drain()
        qtbot.waitUntil(lambda: len(writes) == 1)
        assert len(row["toolEvents"]) == 10
        assert json.loads(c.store.path.read_bytes())["bots"][0]["chat"][-1]["toolEvents"] == row["toolEvents"]
        # 同名工具交错完成时，失败和预览均须归到原调用。
        for cid in ("one", "two"):
            turn.events.put(("tool", row["id"], dict(name="read", callId=cid)))
        turn.events.put(("tool_end", row["id"], dict(callId="two", status="failed", detail="missing")))
        turn.events.put(("tool_end", row["id"], dict(callId="one", status="completed", preview="value")))
        c.drain()
        first, second = row["toolEvents"][-2:]
        assert first["status"] == "completed" and c.tool_previews[first["previewId"]] == "value"
        assert second["status"] == "failed" and second["detail"] == "missing"
    finally:
        c.active.clear()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_stream_resync_after_missed_patch(bot, qtbot, monkeypatch):
    from queue import Queue

    c = bot.controller()
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(510, 610)
    chat.show()
    wait_web(qtbot, chat)
    chunks = Queue()
    received = []
    emit = chat.emit_web

    def stream(*args):
        while (part := chunks.get(timeout=10)) is not None:
            yield StreamEvent("content_delta", text=part)

    def intercept(event, data):
        if event == "progress" and "appendText" in data["rows"][-1]:
            received.append(data["rows"][-1])
            if data["rows"][-1]["appendText"] == "中段":
                return
        emit(event, data)

    def visible(text):
        script = "return root.getElementById('transcript').textContent.includes(" + json.dumps(text) + ")"
        return bool(evaluate(qtbot, chat, script))

    monkeypatch.setattr(bot.model, "stream", stream)
    monkeypatch.setattr(chat, "emit_web", intercept)
    try:
        assert c.start(c.current, "断帧")
        chunks.put("起点🦊")
        qtbot.waitUntil(lambda: visible("起点🦊"))
        received.clear()
        chunks.put("中段")
        qtbot.waitUntil(lambda: bool(received))
        assert not visible("中段")
        chunks.put("后段")
        qtbot.waitUntil(lambda: visible("起点🦊中段后段"))
        chunks.put("继续")
        qtbot.waitUntil(lambda: visible("起点🦊中段后段继续"))
        assert [r["appendText"] for r in received] == ["中段", "后段", "继续"]
    finally:
        chunks.put(None)
    qtbot.waitUntil(lambda: not c.active)


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_web_recovery_needs_confirmation(bot, qtbot, monkeypatch):
    c = bot.controller()
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(640, 680)
    chat.show()
    wait_web(qtbot, chat)
    api = c.api.invoke
    api("team.presets", dict(action="create", key="project", confirm=True))
    calls = []

    def stream(cfg, *args):
        calls.append(cfg["模型名称"])
        if len(calls) == 3:
            raise ValueError("汇总中断")
        yield StreamEvent("content_delta", text="交付完成")

    def js(code):
        return evaluate(qtbot, chat, "const b=root.querySelector('[data-recovery=continue]');" + code)

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(c.current, "/team 检查入口")
    qtbot.waitUntil(lambda: js("return !!root.querySelector('.dri-system button')"))
    js("root.querySelector('.dri-system button').click();return true")
    qtbot.waitUntil(lambda: js("return b?.textContent") == "仅重新汇总")
    assert js("b.click();return b.textContent.includes('确认')")
    assert len(calls) == 3
    js("b.click();return true")
    qtbot.waitUntil(lambda: len(calls) == 4 and not c.active)
    qtbot.waitUntil(lambda: js("return !root.querySelector('dialog[open],.dri-system button')"))
    assert calls == ["代码走查", "回归复核", "巡检负责人", "巡检负责人"]


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_web_reference_shares_only_confirmed_excerpt(bot, qtbot, monkeypatch):
    c = bot.controller()
    origin = bot.store.new_bot("复核")
    origin["chat"] = [
        bot.store.line("User", "未选中的私聊"),
        bot.store.line("复核", "交付物正文和内部编号", botId=origin["id"], thinking="不应带入思考内容"),
        bot.store.line("System", "执行异常"),
        bot.store.line("User", "侧问隐私", aside=True),
    ]
    c.data["bots"].append(origin)
    c.current["agentMode"] = "agent"
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(460, 620)
    chat.show()
    wait_web(qtbot, chat)
    histories = []

    def stream(cfg, messages, *args):
        histories.append(json.dumps(messages, ensure_ascii=False))
        yield StreamEvent("content_delta", text="已收到材料")

    monkeypatch.setattr(bot.model, "stream", stream)

    def js(code):
        return evaluate(qtbot, chat, "const panel=root.querySelector('.dri-quote-picker[open]');" + code)

    js("root.getElementById('plus').click();root.getElementById('reference').click();return true")
    qtbot.waitUntil(lambda: js("return panel?.querySelector('textarea').value") == "交付物正文和内部编号")
    assert js("return panel.querySelectorAll('select')[1].options.length") == 2
    js("""panel.querySelector('textarea').value='交付物正文';
        panel.querySelector('footer button:last-child').click();return true""")
    qtbot.waitUntil(lambda: js("return !!root.querySelector('.dri-reference-chip')"))
    assert not c.data["jobs"]
    js("""const t=root.getElementById('content');t.value='依据引用检查结论';
        t.dispatchEvent(new Event('input',{bubbles:true}));root.getElementById('submit').click();return true""")
    qtbot.waitUntil(lambda: bool(histories) and not c.active)
    assert "复核" in histories[0] and "交付物正文" in histories[0]
    assert all(t not in histories[0] for t in ("内部编号", "未选中的私聊", "思考内容", "执行异常", "侧问隐私"))
    qtbot.waitUntil(lambda: js("return root.querySelector('.dri-reference>div')?.textContent") == "交付物正文")
    origin["chat"][1]["text"] = "已更新的原文"
    assert c.start(c.current, "再核对")
    qtbot.waitUntil(lambda: not c.active)
    assert "交付物正文" in histories[-1] and "已更新的原文" not in histories[-1]


def review_room(bot) -> dict[str, Any]:
    c = bot.controller()
    people = [c.current, *(bot.store.new_bot(name) for name in ("文档", "分析", "核查"))]
    c.data["bots"] = people
    ids = [b["id"] for b in people]
    room = dict(
        id="g", name="方案讨论", log=[], members=ids, adminId=ids[0], replyMode="admin", executionMode="parallel"
    )
    c.data["rooms"].append(room)
    c.select(room)
    return room


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_review_starter_needs_material_and_never_uses_tools(bot, qtbot, monkeypatch):
    c = bot.controller()
    room = review_room(bot)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(510, 590)
    chat.show()
    wait_web(qtbot, chat)
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append((cfg["模型名称"], messages, tools))
        yield StreamEvent("content_delta", text="风险与建议")

    def js(code):
        return evaluate(
            qtbot, chat, "const input=root.getElementById('content'),send=root.getElementById('submit');" + code
        )

    monkeypatch.setattr(bot.model, "stream", stream)
    js("root.querySelector('.dri-starters button').click();return true")
    prefix = js("return input.value")
    assert prefix.startswith("@all ") and js("return send.disabled")
    js("root.querySelector('.dri-starters button').click();root.getElementById('send').requestSubmit();return true")
    assert js("return input.value") == prefix
    assert js("return root.querySelector('.dri-material:not([hidden])').textContent.includes('方案')")
    with pytest.raises(ValueError, match="方案"):
        c.api.invoke("team.group.send", dict(roomId="g", content=prefix))
    assert not c.data["jobs"] and not calls and not room["log"]
    js("""input.value="下周试运行两天";input.dispatchEvent(new Event('input'));
        root.querySelector('.dri-starters button').click();return true""")
    assert js("return input.value") == prefix + "下周试运行两天"
    assert js("return !send.disabled && root.querySelector('.dri-material').textContent.includes('不调用工具')")
    js("send.click();return true")
    qtbot.waitUntil(lambda: len(calls) == 4 and not c.active)
    assert all(not tools and "下周试运行两天" in messages[-1]["content"] for _, messages, tools in calls)
    assert all("hostTools" not in b for b in c.members(room))
    assert c.start(room, "@文档 请查看项目")
    qtbot.waitUntil(lambda: not c.active)
    assert len(calls) == 5 and calls[-1][2]


@pytest.mark.parametrize("mode", ["parallel", "serial"])
def test_direct_recovery_reuses_only_settled_replies(bot, qtbot, monkeypatch, mode):
    c = bot.controller()
    room = review_room(bot)
    room["executionMode"] = mode
    calls = []
    histories = []
    phase = 0

    def stream(cfg, messages, *rest):
        name = cfg["模型名称"]
        calls.append(name)
        histories.append(json.dumps(messages, ensure_ascii=False))
        if (phase == 0 and name == "文档") or (phase < 2 and name == "核查"):
            yield StreamEvent("content_delta", text="未完成的草稿")
            raise ValueError("模拟中断")
        yield StreamEvent("content_delta", text=name + "交回")

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(room, "@all 核查本次方案")
    qtbot.waitUntil(lambda: not c.active)
    assert len(calls) == 4
    first = c.data["jobs"][-1]
    room["log"].append(bot.store.line("User", "无关任务"))
    invoke = c.api.invoke
    check = dict(action="inspect", jobId=first["id"])
    members = room["members"]
    room["members"] = members[:-1]
    assert not invoke("team.recovery", check)["canContinue"]
    room["members"] = members
    room["executionMode"] = "parallel" if mode == "serial" else "serial"
    assert not invoke("team.recovery", check)["canContinue"]
    room["executionMode"] = mode
    for phase, missing in [(1, ["文档", "核查"]), (2, ["核查"])]:
        job = c.data["jobs"][-1]
        report = invoke("team.recovery", dict(action="inspect", jobId=job["id"]))
        assert report["resumeMembers"] == missing
        assert report["resumeCount"] == len(missing) and report["canContinue"]
        start = len(calls)
        invoke("team.recovery", dict(action="continue", jobId=job["id"], confirm=True))
        qtbot.waitUntil(lambda: not c.active)
        assert sorted(calls[start:]) == sorted(missing)
        if mode == "serial" and phase == 1:
            assert "分析交回" not in histories[start]
            assert "分析交回" in histories[start + 1] and "文档交回" in histories[start + 1]
        for history in histories[start:]:
            assert "无关任务" not in history and "未完成的草稿" not in history and "核查本次方案" in history
    assert c.data["jobs"][-1]["status"] == "completed" and first["dismissed"]
    assert not any(row.get("kind") == "summary" for row in room["log"])


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_one_message_chat_only_draft_and_retry(bot, qtbot, monkeypatch):
    c = bot.controller()
    room = review_room(bot)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(360, 540)
    chat.show()
    wait_web(qtbot, chat)
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append((cfg["模型名称"], bool(tools)))
        if cfg["模型名称"] == "文档" and len(calls) <= 4:
            raise ValueError("模拟中断")
        yield StreamEvent("content_delta", text="已收到")

    def js(code):
        return evaluate(
            qtbot,
            chat,
            """const input=root.getElementById('content'),mode=root.getElementById('dri-chat-only'),
                send=root.getElementById('submit');"""
            + code,
        )

    monkeypatch.setattr(bot.model, "stream", stream)
    assert js("return !!mode && !mode.hidden")
    js("""input.value="@all 一起讨论";input.dispatchEvent(new Event('input'));mode.click();return true""")
    assert js("return mode.getAttribute('aria-pressed')==='true' && send.getBoundingClientRect().right<=innerWidth")
    c.select(c.data["bots"][1])
    qtbot.waitUntil(lambda: js("return !input.value && mode.getAttribute('aria-pressed')==='false'"))
    c.select(room)
    qtbot.waitUntil(lambda: js("return !!input.value && mode.getAttribute('aria-pressed')==='true'"))
    js("send.click();return true")
    qtbot.waitUntil(lambda: len(calls) == 4 and not c.active)
    assert not any(has_tools for _, has_tools in calls)
    assert js("return mode.getAttribute('aria-pressed')==='false'")
    job = c.data["jobs"][-1]
    assert job["noTools"] and job["status"] == "error"
    c.api.invoke("team.recovery", dict(action="continue", jobId=job["id"], confirm=True))
    qtbot.waitUntil(lambda: not c.active)
    assert calls[4:] == [("文档", False)]
    qtbot.waitUntil(lambda: js("return send.dataset.action==='send' && !root.querySelector('.dri-system button')"))
    js("""input.value="@文档 正常任务";input.dispatchEvent(new Event('input'));send.click();return true""")
    qtbot.waitUntil(lambda: len(calls) == 6 and not c.active)
    assert calls[-1] == ("文档", True)


def test_parallel_approval_refresh_and_writes(bot, monkeypatch):
    from queue import SimpleQueue
    from types import SimpleNamespace

    c = bot.controller()
    room = review_room(bot)
    user = bot.store.line("User", "@all 检查")
    room["log"].append(user)
    job = dict(userId=user["id"], toolCalls=0, status="running")
    queue = SimpleQueue()
    c.active["g"] = SimpleNamespace(job=job, events=queue)
    c.pending["g"] = []
    writes, changes = [], []
    c.changed.connect(lambda: changes.append(len(c.pending["g"])))
    monkeypatch.setattr(c.store, "save", lambda: writes.append(True))
    try:
        for member in c.members(room):
            row = bot.store.line(member["name"], "", botId=member["id"])
            queue.put(("begin", row))
            queue.put(("tool", row["id"], "list"))
            queue.put(("ask", dict(name="list", botId=member["id"], done=threading.Event())))
        c.drain()
        assert changes == [4] and len(writes) == 1
        for req in list(c.pending["g"]):
            c.answer("g", req, False)
            assert req["done"].is_set() and req["answer"] is False
        assert changes == [4, 3, 2, 1, 0] and len(writes) == 1
    finally:
        c.active.clear()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_old_empty_review_repair_with_attachment(bot, qtbot, monkeypatch, tmp_path):
    from PyQt5.QtWidgets import QFileDialog

    c = bot.controller()
    room = review_room(bot)
    msg = bot.store.line("User", bot.api.presets.REVIEW_PROMPT)
    room["log"].extend(
        [
            msg,
            bot.store.line("核查", "旧回复不能当作材料", botId=room["members"][3]),
            bot.store.line("System", "已停止生成", recoveryId="old"),
        ]
    )
    old = dict(
        id="old",
        task=msg["text"],
        at=msg["at"],
        status="stopped",
        targetId="g",
        roomId="g",
        botId=room["adminId"],
        userId=msg["id"],
        persisted=True,
        toolCalls=7,
    )
    c.data["jobs"].append(old)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(335, 580)
    chat.show()
    wait_web(qtbot, chat)
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append((json.dumps(messages, ensure_ascii=False), tools))
        yield StreamEvent("content_delta", text="完成评审")

    def js(code):
        return evaluate(
            qtbot,
            chat,
            """const input=root.getElementById('content'),send=root.getElementById('submit');
            const refill=Array.from(root.querySelectorAll('button')).find(b=>b.textContent==='补充方案');"""
            + code,
        )

    file = tmp_path / "plan.txt"
    file.write_bytes(b"trial for two days")
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *args: ([str(file)], ""))
    monkeypatch.setattr(bot.model, "stream", stream)
    js("root.querySelector('.dri-system button').click();return true")
    qtbot.waitUntil(lambda: js("return !!refill"))
    assert not js("return !!root.querySelector('[data-recovery]')")
    with pytest.raises(ValueError):
        c.api.invoke("team.recovery", dict(action="retry", jobId="old", confirm=True))
    js("refill.click();return true")
    qtbot.waitUntil(lambda: js("return input.value.trim().startsWith('@all ') && send.disabled"))
    assert not calls
    js("root.querySelector('.dri-material button').click();return true")
    qtbot.waitUntil(lambda: js("return !send.disabled && !root.getElementById('attachments-draft').hidden"))
    js("send.click();return true")
    qtbot.waitUntil(lambda: len(calls) == 4 and not c.active)
    assert all("trial for two days" in text and "旧回复" not in text and not tools for text, tools in calls)
    assert room["log"][0] is msg


def test_review_uses_only_submitted_material(bot, qtbot, monkeypatch):
    c = bot.controller()
    room = review_room(bot)
    room["log"].append(bot.store.line("User", "之前的草案"))
    for member in c.members(room):
        c.data["memories"]["bot:" + member["id"]] = [dict(text="旧偏好", scope="own")]
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append((json.dumps(messages, ensure_ascii=False), tools))
        yield StreamEvent("content_delta", text="已收到")

    monkeypatch.setattr(bot.model, "stream", stream)
    presets = bot.api.presets
    for template in presets.MATERIAL_PROMPTS:
        with pytest.raises(ValueError, match="请先补充"):
            c.start(room, template + "：  ", refs=[dict(text=" ")])
    prompt = presets.REVIEW_PROMPT
    assert c.start(room, prompt, refs=[dict(text="确认引用的新草案")])
    qtbot.waitUntil(lambda: not c.active)
    assert len(calls) == 4
    for history, tools in calls:
        assert "确认引用的新草案" in history and not tools
        assert "旧偏好" not in history and "之前的草案" not in history
    path = c.store.home / "attachments" / "sample.bin"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(bytes([255, 0, 1]))
    assert c.start(room, prompt, files=[dict(name=path.name, path=str(path))])
    qtbot.waitUntil(lambda: not c.active)
    assert len(calls) == 4 and "评审附件" in c.data["jobs"][-1]["error"]


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_switch_running_group_to_chat_only(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    room = review_room(bot)
    room["workDir"] = str(tmp_path)
    for member in c.members(room):
        member.update(hostTools=["bash", "list"])
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(480, 540)
    chat.show()
    wait_web(qtbot, chat)
    delayed = threading.Event()
    calls = []
    results = []

    def stream(cfg, messages, tools, *args):
        name = cfg["模型名称"]
        calls.append((name, bool(tools)))
        if not tools:
            results.append([r["content"] for r in messages if r["role"] == "tool"])
            yield StreamEvent("content_delta", text="根据已有材料回复")
            return
        if name == "核查":
            delayed.wait(5)
        for i in range(2):
            yield StreamEvent(
                "tool_call_done",
                tool_call_id=str(i),
                index=i,
                name="bash",
                arguments=json.dumps(dict(command="echo blocked", description="测试命令")),
            )

    monkeypatch.setattr(bot.model, "stream", stream)
    assert c.start(room, "@all 讨论")
    try:
        qtbot.waitUntil(lambda: len(c.pending.get("g", [])) == 3 and len(calls) == 4)
        panel = chat.approval
        requests = c.pending["g"][:]
        assert panel.chat_only.isVisible() and chat.width() == 480
        panel.chat_only.click()
        assert not c.pending["g"] and chat.approval is None
        assert all(req["done"].is_set() and req["answer"] is False for req in requests)
    finally:
        delayed.set()
    qtbot.waitUntil(lambda: not c.active)
    assert len(calls) == 8 and len(results) == 4
    assert all(len(outputs) == 2 and all("blocked" not in o for o in outputs) for outputs in results)
    job = c.data["jobs"][-1]
    assert job["noTools"] and job["status"] == "completed"
    events = [e for m in room["log"] for e in m.get("toolEvents", [])]
    assert len(events) == 8 and all(e["status"] == "cancelled" for e in events)
    report = c.api.invoke("team.recovery", dict(action="receipt", jobId=job["id"]))
    assert report["tools"] == [dict(name="bash", calls=8, failures=0, cancelled=8)]
    assert c.start(room, "@文档 下一轮")
    qtbot.waitUntil(lambda: bool(c.pending.get("g")))
    assert calls[-1] == ("文档", True)
    c.stop("g")


def test_bot_checkpoints_use_zero_pool_and_coalesce_without_gui_wait(bot, qtbot, monkeypatch):
    """真实插件能力池：慢盘不能阻塞 GUI，保存顺序不能倒退。"""
    import time

    from PyQt5.QtCore import QTimer

    c = bot.controller()
    assert c._checkpoint_tasks is not None
    started, release = threading.Event(), threading.Event()
    writes, ticks, captures = [], [], []
    write_json = bot.store.write_json
    capture = c.store.capture

    def count_capture():
        snapshot = capture()
        captures.append(snapshot[0])
        return snapshot

    monkeypatch.setattr(c.store, "capture", count_capture)

    def slow_write(path, data):
        if path == c.store.path:
            writes.append(data["bots"][0]["chat"][-1]["text"])
            if len(writes) == 1:
                started.set()
                assert release.wait(4)
        write_json(path, data)

    monkeypatch.setattr(bot.store, "write_json", slow_write)
    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start()
    try:
        row = bot.store.line("User", "snapshot-0")
        c.current["chat"].append(row)
        assert c.checkpoint()
        qtbot.waitUntil(started.is_set)
        for i in range(1, 31):
            row["text"] = f"snapshot-{i}"
            assert c.checkpoint()
        qtbot.wait(900)
        assert len(ticks) >= 20 and writes == ["snapshot-0"] and len(captures) == 1
        release.set()
        qtbot.waitUntil(lambda: not c._checkpoint_inflight and not c._checkpoint_pending, timeout=5000)
        assert writes == ["snapshot-0", "snapshot-30"] and len(captures) == 2
        assert json.loads(c.store.path.read_bytes())["bots"][0]["chat"][-1]["text"] == "snapshot-30"
    finally:
        release.set()
        timer.stop()


def test_bot_late_checkpoint_cannot_overwrite_critical_save(bot):
    c = bot.controller()
    row = bot.store.line("User", "old")
    c.current["chat"].append(row)
    stale = c.store.capture()
    row["text"] = "new"
    assert c.save()
    c.store.write_snapshot(stale)
    assert json.loads(c.store.path.read_bytes())["bots"][0]["chat"][-1]["text"] == "new"


def test_bot_checkpoint_detects_external_write(bot, qtbot):
    c = bot.controller()
    external = {"externally_modified": True}
    c.store.path.write_text(json.dumps(external))
    assert c.checkpoint()
    qtbot.waitUntil(lambda: bool(c.fault))
    assert json.loads(c.store.path.read_bytes()) == external
