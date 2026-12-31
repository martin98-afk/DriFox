"""仅供 verify_zero_reload.py 调用的本地流式对话验收场景。"""

import json
import os
import subprocess
import shutil
import threading
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

from tools.eol_guard import write_text_keep_eol as write
from tools.fake_llm import _MODEL, _build_text, _Handler, _split_chunks

_CHUNKS = 40


def _is_follow_up(request):
    """只识别续写器的完整请求形态。普通对话引用相同提示词仍须计数。"""
    messages = request.get("messages", [])
    return (
        not request.get("tools")
        and len(messages) >= 4
        and messages[0].get("role") == "system"
        and str(messages[0].get("content")).startswith("你是输入框的续写器。")
        and messages[-2].get("role") == "assistant"
        and messages[-1].get("role") == "user"
        and messages[-1].get("content") == '根据上面的对话预测下一条用户输入。仅输出 {"suggestion":"…"} 或 {"suggestion":null}。'
    )


@contextmanager
def loopback(
    project, root, *, handoff=False, subagent=False, mailbox=False, team_mail=False, team=False,
    context=False, chunks_count=_CHUNKS, handler_class=_Handler
):
    """在临时数据目录安装一个普通下游平台。仅监听本机随机端口。"""
    if team or team_mail:
        config = root / "data/plugin_data/system-team/config.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        write(config, json.dumps({"enabled": True}))
    posts, requests, follow_ups = [], [], []
    request_lock = threading.Lock()
    delegate = None
    if context:
        from tools.verify_zero_context import ContextRun

        delegate = ContextRun(project, root)
        shutil.copy2(project / "tools/verify_zero_context.py", root / "tools")
    elif team:
        from tools.verify_zero_team import TeamRun

        delegate = TeamRun(root)
        shutil.copy2(project / "tools/verify_zero_team.py", root / "tools")
    elif team_mail:
        from tools.verify_zero_team_mail import TeamMail

        delegate = TeamMail(root)
        shutil.copy2(project / "tools/verify_zero_team_mail.py", root / "tools")
    elif mailbox:
        from tools.verify_zero_mailbox import Mailbox

        delegate = Mailbox(root)
        shutil.copy2(project / "tools/verify_zero_mailbox.py", root / "tools")
    elif subagent:
        from tools.verify_zero_subagent import Delegation

        delegate = Delegation(project, root)
        shutil.copy2(project / "tools/verify_zero_subagent.py", root / "tools")

    class LocalModel(handler_class):
        chunks = chunks_count
        interval = 0.01 if subagent or context else 4.0 / chunks_count

        def tool_request(self, request):
            # 追问推荐会带上原对话，不能让它触发团队操作或覆盖压缩验证的工具回执。
            messages = request.get("messages", [])
            if _is_follow_up(request):
                follow_ups.append(self.path)
                self.reply = '{"suggestion":null}'
                self.chunks = 1
                return None
            # 等真实请求体可用后才推进同步点，避免后台续写提前放行第三条会话。
            with request_lock:
                requests.append(self.path)
                if len(requests) == 2 and delegate is None:
                    write(root / "both-started", "yes")
                if len(requests) == 3:
                    write(root / "third-started", "yes")
            if team:
                return delegate.tool_request(self, request)
            if delegate is not None:
                return delegate.tool_request(self, messages)
            return super().tool_request(request)

        def do_POST(self):
            if team and (root / "team-model-failure").exists():
                self.send_error(403, "Local model rejection for team retry test")
                self.close_connection = True
                return
            posts.append(self.path)
            return super().do_POST()

    for name in ("fake_llm.py", "verify_zero_stream.py", "verify_zero_components.py"):
        shutil.copy2(project / "tools" / name, root / "tools" / name)
    plugin = root / "data/plugins/zero-loopback"
    (plugin / ".drifox-plugin").mkdir(parents=True)
    (plugin / "services").mkdir()
    manifest = dict(
        name="zero-loopback",
        version="1.0.0",
        api_version=2,
        components=dict(services=True),
        capabilities=["service.system-im:register_platform", "service.system-im:sessions", "session.background"],
    )
    write(plugin / ".drifox-plugin/plugin.json", json.dumps(manifest))
    shutil.copy2(project / "tests/ui/fixtures/zero_loopback.py", plugin / "services/__init__.py")

    if delegate is None:
        probe = root / "data/plugins/isolated-probe"
        (probe / ".drifox-plugin").mkdir(parents=True)
        (probe / "services").mkdir()
        write(probe / ".drifox-plugin/plugin.json", json.dumps(dict(
            name="isolated-probe", version="1.0.0", api_version=2, components=dict(services=True),
            capabilities=["service.isolated-probe:pid"], service_process={"actions": ["pid"]},
        )))
        write(probe / "services/__init__.py",
              'import os\ndef register_services(pool): pool.provide("service.isolated-probe:pid", os.getpid)\n')

        native = root / "data/plugins/native-probe"
        (native / ".drifox-plugin").mkdir(parents=True)
        (native / "ui").mkdir()
        write(native / ".drifox-plugin/plugin.json", json.dumps(dict(
            name="native-probe", version="1.0.0", components=dict(ui=True), capabilities=["ui.slots"],
            ui_worker={"actions": ["probe"], "timeout_ms": 1500},
        )))
        write(native / "ui/__init__.py", """from PyQt5.QtWidgets import QWidget
import os
class Probe(QWidget):
    def bind_worker(self, port):
        self.port = port
        self.received = []
        self.pid = os.getpid()
        port.submit("probe", "ready", self.received.append)
def register_ui(registry):
    registry["ui.slots"]("register", slot="card:floating", entry_id="native-probe", widget_class=Probe, container="bottom")
""")
        write(native / "ui/worker.py", """import os, time
def probe(action):
    if action == "crash":
        os._exit(23)
    if action == "hang":
        time.sleep(20)
    if action == "error":
        raise RuntimeError("controlled failure")
    return os.getpid()
""")

    with ThreadingHTTPServer(("127.0.0.1", 0), LocalModel) as server:
        config = {
            "General": {"UseSystemKeyring": False, "SecretMode": "none", "AutoCheckUpdate": False},
            "LLM": {
                "SelectedModel": "fake",
                "SavedProviders": {
                    "fake": {
                        "provider": "openai",
                        "provider_name": "openai",
                        "模型名称": _MODEL,
                        "API_URL": f"http://127.0.0.1:{server.server_port}/v1",
                        "API_KEY": "smoke-local",
                        "认证方式": "bearer",
                    }
                },
            },
        }
        if context:
            delegate.configure(config)
        write(root / "data/app.config", json.dumps(config))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join(timeout=3)
    if delegate is None:
        assert requests == ["/v1/chat/completions"] * (5 if handoff else 3), requests
        # 额外 POST 必须逐一识别，错误路径、格式错误或非流式重试都不能静默漏过。
        assert posts == ["/v1/chat/completions"] * (len(requests) + len(follow_ups)), posts


def resume_in_js(project, root, env, python):
    node = shutil.which("node")
    if not node:
        raise RuntimeError("验收独立前端需要 Node.js")
    (root / "data/inbox").unlink(missing_ok=True)
    shutil.copy2(project / "cli.py", root / "cli.py")
    scripts = root / "tests/fixtures"
    scripts.mkdir(parents=True)
    shutil.copy2(project / "tests/fixtures/frontend_client.mjs", scripts)
    run = subprocess.run(
        [node, "tests/fixtures/frontend_client.mjs", "handoff"], cwd=root,
        env={**env, "PYTHON": os.path.abspath(python), "PYTHONUTF8": "1"},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=72,
    )
    assert run.returncode == 0, run.stderr.decode(errors="replace")[-3500:]
    assert json.loads(run.stdout.splitlines()[-1]) == {"http": True, "turns": 3}


def drive_stream(app, root):
    """实际点击发送，等原消息卡收到第一段时再保存 Qt 源码。"""
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.loaders.live_source import _sources

    from plugins.extension_host.host import PluginHostService
    from plugins.extension_host.managers.plugin_manager import PluginManager

    def trace(*args):
        print("STREAM", *args, flush=True)

    target = root / "plugins/qt_frontend/widgets/bottom_input_area.py"
    source = target.read_text(encoding="utf-8")
    registry = CapabilityRegistry.get_instance()
    count = int((root / "probe_chunks").read_text()) if (root / "probe_chunks").exists() else _CHUNKS
    expected = "".join(_split_chunks(_build_text(count), count))
    data = root / "data"

    def wait(fn, tag, duration=12):
        start = time.monotonic()
        while not fn():
            if time.monotonic() - start > duration:
                raise TimeoutError(tag)
            yield 25
        trace(tag, round(time.monotonic() - start, 2))

    while True:
        windows = {type(w).__name__: w for w in app.allWidgets() if w.isVisible()}
        tm, chat = windows.get("TabManagerWindow"), windows.get("OpenAIChatToolWindow")
        im = registry._service_scopes.get("system-im")
        if (
            tm
            and chat
            and getattr(chat, "backend", None)
            and im
            and not im.closed
            and target in _sources
            and PluginHostService.get_instance()._plugin_watcher_started
            and not PluginHostService.get_instance()._watcher_suppressed()
        ):
            break
        yield 150
    manager = PluginManager.get_instance()
    blocked = [p.name for p in manager.list_plugins() if getattr(p, "load_blocked", False)]
    adapter = registry._service_scopes["zero-loopback"]
    assert not blocked, blocked
    yield from wait(lambda: (data / "connected").exists(), "adapter connected")
    box, backend = chat.input_area, chat.backend
    yield from wait(lambda: chat._current_model_name == "fake-llm", "model ready")
    if (root / "tools/verify_zero_context.py").exists():
        from tools.verify_zero_context import drive_context

        yield from drive_context(app, root, chat, tm, wait)
        return
    if (root / "tools/verify_zero_team.py").exists():
        from tools.verify_zero_team import drive_team

        yield from drive_team(root, chat, tm, wait)
        return
    if (root / "tools/verify_zero_team_mail.py").exists():
        from tools.verify_zero_team_mail import drive_team_mail

        yield from drive_team_mail(root, chat, tm, wait)
        return
    if (root / "tools/verify_zero_mailbox.py").exists():
        from tools.verify_zero_mailbox import drive_mailbox

        yield from drive_mailbox(app, root, chat, tm, wait)
        return
    if (root / "tools/verify_zero_subagent.py").exists():
        from tools.verify_zero_subagent import drive_subagent

        yield from drive_subagent(app, root, chat, tm, wait)
        return
    if (root / "handoff.json").exists():
        sid = (root / "sid").read_text().strip()
        record = chat.history_manager.get_session_by_session_id(sid, cache_messages=False)
        assert record, "未找到原桌面会话"
        chat._load_session_from_record(record)
        yield from wait(lambda: backend.selected_session_id == sid, "resume desktop")
        messages = backend.get_current_session().messages
        assert [m["content"] for m in messages if m["role"] == "user" and not m.get("_hook_event")] == [
            "请回复本地验收消息", "跨进程继续", "移动端继续"
        ]
        assert [m["content"] for m in messages if m["role"] == "assistant"] == [expected] * 3
        yield 500
        tm.grab().save(str(root / "stage-handoff.png"))
        report = json.loads((root / "handoff.json").read_bytes())
        report.update(handoff=["qt", "stdio", "http", "qt"], turns=3)
        write(root / "result.json", json.dumps(report))
        return
    box.insertPlainText("请回复本地验收消息")
    assert box.send_btn.isEnabled()
    import sys

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    frozen = getattr(sys, "frozen", False)
    ui = UIPluginRegistry.get_instance()
    yield from wait(lambda: "native-probe" in ui._native_views, "native UI registered")
    probes = {mode: ui._floating_cards["native-probe"].widget_class() for mode in ("error", "crash", "hang")}
    yield from wait(lambda: all(view.received for view in probes.values()), "native workers ready")
    assert all(view.pid == os.getpid() != view.received[0] for view in probes.values())
    if frozen:
        from PyQt5.QtCore import QEvent, QPointF, Qt
        from PyQt5.QtGui import QMouseEvent

        def click(widget):
            for kind, buttons in ((QEvent.MouseButtonPress, Qt.LeftButton), (QEvent.MouseButtonRelease, Qt.NoButton)):
                event = QMouseEvent(kind, QPointF(widget.rect().center()), Qt.LeftButton, buttons, Qt.NoModifier)
                app.sendEvent(widget, event)

        yield from wait(lambda: "pack-ui" in ui._isolated_ui, "independent UI registered")
        verified_community = []
        if names := os.getenv("DRIFOX_PROBE_COMMUNITY"):
            for name in names.split(","):
                yield from wait(lambda: name in ui._isolated_ui or name in ui._native_views, f"{name} registered")
                if name in ui._native_views:
                    group = ui._native_views[name]
                    assert not group.ports
                    view = ui._floating_cards[name].widget_class()
                    view.show_card()
                    port = next(iter(group.ports))
                    yield from wait(lambda: port.active is None and not port.pending, f"{name} native")
                    assert not port.error and port.supervisor._current.process.pid != os.getpid()
                    assert not hasattr(view, "_frame") and not view.grab().isNull()
                    view.hide()
                    view.deleteLater()
                    verified_community.append(name)
                    continue
                controller = ui._isolated_ui[name]
                assert not controller.snapshot()["generation"] and not controller.snapshot()["pending"]
                if name in ui._floating_cards:
                    proxy = ui._floating_cards[name].widget_class()
                    proxy.resize(600, 460)
                    proxy.show_card()
                    yield from wait(lambda: proxy._frame is not None, f"{name} first frame")
                    proxy.hide()
                    proxy.deleteLater()
                else:
                    render = ui.get_welcome_tabs()[name].render_func
                    render({"is_dark": False})
                    yield from wait(lambda: not render.jobs, f"{name} rendered")
                    assert render({"is_dark": False}) not in ("", "加载中…", "插件进程不可用")
                assert controller._current.process.pid != os.getpid()
                verified_community.append(name)
        remote = ui._windows["probe-remote"].widget_class()
        remote.resize(120, 40)
        remote.show()
        yield from wait(lambda: remote._frame is not None, "independent UI rendered")
        assert remote.controller._current.process.pid != os.getpid()
        write(root / "stream_start", str(time.monotonic()))
        click(box.send_btn)
    else:
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest

        QTest.mouseClick(box.send_btn, Qt.LeftButton)
    yield from wait(
        lambda: (
            chat._is_streaming and chat._current_assistant_card and chat._current_assistant_card._stream_text_snapshot()
        ),
        "first piece",
    )
    card = chat._current_assistant_card
    model, config_id = chat._round_model_snapshot()
    assert model == _MODEL and config_id
    session = backend.selected_session_id
    before = card._stream_text_snapshot()
    assert before and expected.startswith(before) and len(before) < len(expected)
    assert not box.toPlainText()
    box.insertPlainText("第二条草稿，尚未发送")
    tm.grab().save(str(root / "stage-stream.png"))
    write(data / "inbox", "yes")
    # 保持 Python 语法和注册函数合法，只漏掉已声明的会话命令，验证跨入口原子拒绝。
    from drifox_zero.loaders.live_source import reload_status

    engine = "session_service"
    entry = root / "plugins" / engine / "services/__init__.py"
    original = entry.read_text(encoding="utf-8")
    incomplete = original.replace('        services.provide("session_command", _command)', "")
    assert incomplete != original and entry in _sources
    previous = registry._service_modules[engine]
    generation = reload_status(engine).get("generation", 0)
    yield from wait(lambda: (root / "both-started").exists(), "both requests in flight")
    for mode, view in probes.items():
        assert view.port.submit("probe", mode, view.received.append)
    if frozen:
        click(remote)
        yield from wait(lambda: not remote.controller.snapshot()["ready"], "UI crash contained")
        remote.close()
        assert chat._is_streaming
    worker = registry._service_scopes["isolated-probe"].worker
    yield from wait(lambda: worker.snapshot()["ready"], "isolated process started")
    pid = worker._current.process.pid
    assert pid and pid != os.getpid()
    # 在两个真实回合内保存会导致进程直接退出的服务模块。
    probe_entry = root / "data/plugins/isolated-probe/services/__init__.py"
    clean_probe = probe_entry.read_text()
    write(probe_entry, "import os\nos._exit(37)\n")
    background = registry._entries["session.background", "ui"]
    write(entry, incomplete)
    yield from wait(lambda: reload_status(engine).get("error_type") == "ServiceContractError", "partial entry rejected")
    assert registry._service_modules[engine] is previous and chat._is_streaming
    assert reload_status(engine)["generation"] == generation
    assert reload_status(engine)["symbol"] == "service.session_service:session_command"
    write(
        entry,
        original.replace(
            '        services.provide("session_command", _command)',
            '        services.provide("session_command", _command)\n'
            '        services.provide("stream_probe", lambda: 42)',
        ),
    )
    yield from wait(lambda: reload_status(engine).get("generation", 0) > generation, "service recovered")
    receipt = reload_status(engine)
    assert receipt["services"] and receipt["prepared"] and registry._service_modules[engine] is not previous
    assert registry._entries["session.background", "ui"] is background
    assert registry.has("service.session_service:stream_probe", "runtime")
    assert chat._is_streaming and chat._current_assistant_card is card and not (data / "delivered").exists()
    bridge = "runtime_bridge"
    def bridge_status():
        return registry.process_pool.channel.call("verify_bridge")

    assert registry.process_pool.process.pid != os.getpid()
    bridge_generation = bridge_status()["version"]
    business = root / "plugins" / bridge / "connection.py"
    business_body = business.read_text(encoding="utf-8")
    marker = "    def _close(self, error=\"\"):"
    assert marker in business_body
    write(business, business_body.replace(marker, marker + "\n        VERSION_PROOF.add(self.session_id)"))
    yield from wait(lambda: bridge_status()["version"] > bridge_generation, "business changed")
    if frozen:
        import multiprocessing

        compiler_seen = any(child.name == "source-analysis" and child.is_alive() for child in multiprocessing.active_children())
    assert chat._is_streaming and not (data / "delivered").exists()
    migrated = False
    if frozen and os.getenv("DRIFOX_PROBE_MIGRATE"):
        from drifox_zero import live as managed

        runtime = sys.modules["plugins.session_backend.core.conversation.runtime"]
        stream_path = root / "plugins/session_backend/core/conversation/runtime.py"
        assert stream_path in _sources
        streams = [h for h in list(managed._handles) if type(h._value) is runtime.SessionStream]
        pinned = [(h, h.invoke("snapshot")) for h in streams]
        assert any(data.get("text") for _, data in pinned), pinned
        content = stream_path.read_text(encoding="utf-8")
        write(stream_path, content.replace("LIVE_SCHEMA = 1", "LIVE_SCHEMA = 2").replace("_chunks", "_segments"))
        yield from wait(lambda: runtime.SessionStream.LIVE_SCHEMA == 2, "stream migration")
        for handle, fragment in pinned:
            assert type(handle._value) is runtime.SessionStream and hasattr(handle._value, "_segments")
            current = handle.invoke("snapshot")
            assert all(current[key].startswith(text) for key, text in fragment.items())
        migrated = True
    pool = registry.build_pool(host=chat, surface="ui", plugin="zero-loopback", declared={"session.background"})
    extra = pool["session.background"]("version-check")
    extra_id = extra["info"]()["session_id"]
    updates = []
    disconnect = extra["send"]("新版并行验收", updates.append)
    yield from wait(lambda: (root / "third-started").exists(), "parallel request started")
    assert chat._is_streaming and not (data / "delivered").exists()
    if not frozen:
        from tools.verify_zero_components import invoke_tool

        previous_tree = tm._shell_content
        info = yield from invoke_tool(chat, "qt_preview", {"target": "frontend"})
        assert info.success, info.error
        report = yield from invoke_tool(chat, "qt_rebuild", dict(
            target="frontend", generation=info.data["revision"]["generation"],
            frontend_generation=info.data["frontend_generation"],
        ))
        assert report.success, report.error
        assert tm._shell_content is not previous_tree and tm._content_area.currentWidget() is chat
        assert chat._is_streaming and chat._current_assistant_card is card
        assert not (data / "delivered").exists() and im is registry._service_scopes["system-im"]
        assert worker._current.process.pid == pid and chat.backend is backend and box is chat.input_area
        assert tm._activity_strip._panel is tm._tab_panel and chat.isVisible()
    updated = (
        source.replace("发送（Enter）", "运行中热更")
        .replace("new_height = max(44, min(300, content_height))", "new_height = max(77, min(300, content_height))")
        .replace("self._agent_combo.setFixedSize(75, 28)", "self._agent_combo.setFixedSize(125, 32)")
    )
    write(target, updated)
    yield from wait(lambda: box._agent_combo.width() == 125, "live edit")
    partial = card._stream_text_snapshot()
    assert partial.startswith(before) and chat._is_streaming and len(partial) < len(expected)
    assert box.height() == 77 and chat._current_assistant_card is card
    yield from wait(lambda: len(card._stream_text_snapshot()) > len(partial), "next piece")
    yield from wait(lambda: worker.snapshot()["error"], "isolated candidate died")
    assert worker._current.process.pid == pid and worker._current.process.is_alive() and chat._is_streaming
    write(probe_entry, clean_probe)
    yield from wait(lambda: all(view.port.error for view in probes.values()), "native failures contained")
    assert chat._is_streaming and chat._current_assistant_card is card
    for view in probes.values():
        assert len(view.received) == 1
        view.deleteLater()
    assert session not in set(bridge_status()["proof"])
    trace("progress", len(partial), len(card._stream_text_snapshot()), box.height())
    tm.grab().save(str(root / "stage-stream-live.png"))
    yield from wait(lambda: not chat._is_streaming, "finish", 18)
    assert card.get_plain_text().strip() == expected
    yield from wait(lambda: worker.snapshot()["generation"] > 1, "isolated service recovered")
    yield from wait(lambda: (data / "delivered").exists(), "IM complete", 18)
    yield from wait(lambda: extra_id in set(bridge_status()["proof"]), "new session used new implementation")
    assert set(bridge_status()["proof"]) == {extra_id}, set(bridge_status()["proof"])
    # 工作线程进入收尾方法时可能还未投递终态。提前断开订阅会取消尚未完成的请求。
    yield from wait(lambda: any(e["type"] in ("run_finished", "run_stopped") for e in updates), "parallel completion")
    assert updates[-1]["type"] == "run_finished" and updates[-1]["ok"], updates[-1]
    disconnect()
    response = (data / "outbox").read_text(encoding="utf-8")
    assert response.strip() == expected
    storage = backend.session_store
    im_session = (data / "delivered").read_text(encoding="utf-8")
    assert im_session and im_session != session

    def stored(sid):
        messages = storage.get_full_messages(sid)
        return any(m["role"] == "assistant" and m["content"] == expected for m in messages)

    yield from wait(lambda: stored(session) and stored(im_session) and stored(extra_id), "persisted")

    def check_turn(sid, prompt):
        messages = [
            m
            for m in storage.get_full_messages(sid)
            if m.get("role") in ("user", "assistant") and not m.get("_hook_event")
        ]
        assert [m["role"] for m in messages] == ["user", "assistant"]
        question, answer = messages
        assert question["content"] == prompt and question["_turn_id"]
        assert answer["content"] == expected and answer["model_name"] == _MODEL
        assert answer["config_id"] == config_id and answer["elapsed_ms"] > 0
        return question["_turn_id"]

    write(root / "sid", session)
    write(root / "expected.txt", expected)
    desktop_turn = check_turn(session, "请回复本地验收消息")
    im_turn = check_turn(im_session, "测试后台独立会话")
    parallel_turn = check_turn(extra_id, "新版并行验收")
    assert len({desktop_turn, im_turn, parallel_turn}) == 3
    assert registry._service_scopes.get("zero-loopback") is adapter and not adapter.closed
    assert box is chat.input_area and chat.backend is backend and backend.selected_session_id == session
    assert registry._service_scopes.get("system-im") is im and not im.closed
    assert box.toPlainText() == "第二条草稿，尚未发送"
    assert box.send_btn.toolTip() == "运行中热更"
    yield 150
    tm.grab().save(str(root / "stage-stream-finished.png"))
    # 新进程没有当前 Qt 进程的验收变量。交给 stdio/HTTP 前恢复临时注入的探针。
    write(business, business_body)
    write(target, source)
    yield from wait(lambda: box.height() == 44 and box._agent_combo.width() == 75, "restore")
    write(
        root / "result.json",
        json.dumps(
            dict(
                **({"community": verified_community} if frozen and verified_community else {}),
                **({"stream_migrated": True} if migrated else {}),
                **({"ui_process_crash_contained": True, "compiler_process": compiler_seen} if frozen else {}),
                frontend_rebuilt=not frozen,
                before=len(before),
                at_reload=len(partial),
                delivered=len(expected),
                stored=stored(session),
                im=len(response),
                im_stored=stored(im_session),
                parallel_stored=stored(extra_id),
                service_recovered_while_streaming=True,
                parallel_versions=True,
                service_process_crash_contained=True,
                native_worker_failures_contained=list(probes),
                distinct_sessions=True,
                distinct_turns=True,
                reply_metadata_preserved=True,
                draft_preserved=True,
            ),
            indent=2,
        ),
    )
