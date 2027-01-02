"""无 Qt 控制端与真实工作进程。只有模型端用本机 HTTP 测试服务。"""

import json
import os
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path


def _public(registry, dispatch):
    from importlib import import_module

    from jsonschema import Draft202012Validator

    root = registry.build_pool(plugin="frontend-gateway", surface="ui", host=None)
    ids = ("session.command", "session.state", "session.events")
    pool = root.branch(*ids)
    other = root.branch(*ids)
    bridge = import_module("plugins.frontend-gateway.services.protocol").Bridge(pool)

    schema = Path(__file__).resolve().parents[2] / "plugins/frontend-gateway/session-v1.schema.json"
    contract = Draft202012Validator(json.loads(schema.read_text(encoding="utf-8")))

    def validate(name, value):
        contract.evolve(schema={"$ref": f"#/$defs/{name}"}).validate(value)

    def call(method, **params):
        result = bridge._invoke("session." + method, params)
        contract.validate({"id": 1, "method": "session." + method, "params": params})
        if method == "state":
            query = params.get("query", "snapshot")
            validate("ChatPage" if query == "chat" else query.capitalize(), result)
        return result

    protocol = call("state", query="protocol")
    expected = contract.schema["$defs"]["Protocol"]["properties"]["commands"]["items"]["enum"]
    assert set(protocol["commands"]) == set(expected)
    assert set(protocol["features"]) == set(contract.schema["$defs"]["Feature"]["enum"])
    sid = call("command", action="open", title="第一轮")["session_id"]

    def command(action, **params):
        return call("command", action=action, session_id=sid, **params)

    def read(query="snapshot"):
        return call("state", session_id=sid, query=query)

    assert read("status")["seq"] == 0
    assert "providers" in call("state", query="options")
    assert read("excerpt")["session_id"] == sid
    try:
        other["session.state"](sid)
    except PermissionError:
        pass
    else:
        raise AssertionError("不同前端分支共享了已打开会话")
    other.close()
    assert command("rename", title="新名称")["accepted"]
    feed = call("events", session_id=sid)
    assert dispatch.wait_for(lambda: feed.latest > 0, 3000)
    batch = feed.read(0)
    validate("EventBatch", batch)
    assert batch["events"][-1]["action"] == "rename"
    assert read()["title"] == "新名称"
    assert command("pin", pinned=True)["accepted"]
    options = dict(text="请读附件", attachments=[{"type": "text", "data": "附件正文"}], request_id="first")
    receipt = command("send", **options)
    assert command("send", **options) == receipt
    barrier = Path(os.environ["DRIFOX_DATA_DIR"])
    assert dispatch.wait_for((barrier / "receiving").exists, 10000)
    from plugins.session_storage.connection import store

    # 模型尚未开始回复。发送回执、渲染与存储各自独立，不能等终态才写提问。
    saved = store().get_full_messages(sid)
    assert saved and "请读附件" in str(saved[-1]), saved
    assert not command("interject", request_id="old", turn_id="late", text="过期")["accepted"]
    # 真正的未消费撤回在桌面投递测试中固定消费窗口。此处在首字前就能打断，
    # 不能假定跨进程往返数次后消息仍未消费。
    assert not command("withdraw", request_id="first", turn_id="missing", text="不存在")["accepted"]
    (barrier / "resume").touch()
    assert dispatch.wait_for(lambda: any(m.get("_partial") for m in store().get_full_messages(sid)), 6000)
    assert dispatch.wait_for(lambda: not read("status")["busy"], 20000), read("status")
    snapshot = read()
    validate("EventBatch", feed.read(0))
    assert len(snapshot["messages"]) == 2, str(snapshot)[:700]
    assert "附件正文" in str(snapshot["messages"][0])
    stored = store().get_full_messages(sid)
    assert not any(m.get("_partial") for m in stored)
    assert stored[-1]["content"] == snapshot["messages"][-1]["content"]
    seq = snapshot["seq"]
    branch = command("branch", count=1, expected_seq=seq, title="分支")
    child = branch["session_id"]
    assert child != sid and child in bridge.feeds
    assert len(call("state", session_id=child)["messages"]) == 1
    truncated = command("truncate", count=1, expected_seq=seq)
    assert len(read()["messages"]) == 1
    try:
        command("truncate", count=0, expected_seq=seq)
    except ValueError:
        pass
    else:
        raise AssertionError("过期命令覆盖了新会话")
    command("undo", expected_seq=truncated["seq"])
    assert read()["messages"] == snapshot["messages"]
    command("close")
    assert feed.closed
    call("command", action="open", session_id=sid)
    restored = read()["messages"]

    # 存储可为缺失时间戳的助手消息补时间，其它公开字段必须一致。
    def canonical(items):
        return [{k: v for k, v in msg.items() if k != "timestamp"} for msg in items]

    assert canonical(restored) == canonical(snapshot["messages"])
    page = call("state", query="chat", session_id=sid, chat_tail=20)
    assert page["total"] == 2 and page["messages"][0]["role"] == "user", page
    assert call("state", query="chat", session_id=sid, chat_version=page["message_version"])["messages_unchanged"]
    request = dict(operation="delete_round", index=0, message_version=page["message_version"])
    assert command("message_action", **request)["ok"]
    assert not command("message_action", **request)["ok"]
    assert read()["messages"] == []
    command("clear")
    assert read()["messages"] == []
    command("close")
    call("command", session_id=child, action="close")

    # 正常生成中连续两轮插话，第二次不能被 Stop 钩子防重逻辑吞掉。
    initial = call("state", query="sessions")
    try:
        call("command", action="start", text=" ", request_id="invalid")
    except ValueError:
        pass
    else:
        raise AssertionError("空首问创建了会话")
    assert call("state", query="sessions") == initial
    (barrier / "normal").touch()
    start = dict(action="start", title="正常续轮", text="第一问", request_id="normal")
    opened = call("command", **start)
    sid = opened["session_id"]
    assert call("command", **start) == opened and sid in bridge.feeds
    for step, text in enumerate(("第一次插话", "第二次插话"), 1):
        assert dispatch.wait_for((barrier / f"request-{step}").exists, 10000), str(read())[:500]
        assert command("interject", request_id="normal", turn_id=f"step-{step}", text=text)["accepted"]
        # 下一请求必须在旧服务端仍挂起时到达。消费后不能误撤回或再次提交。
        assert dispatch.wait_for((barrier / f"request-{step+1}").exists, 3500), str(read())[:500]
        assert not command("withdraw", request_id="normal", turn_id=f"step-{step}", text=text)["accepted"]
        assert not command("interject", request_id="normal", turn_id=f"step-{step}", text=text)["accepted"]
        (barrier / f"resume-{step}").touch()
    assert dispatch.wait_for(lambda: not read("status")["busy"], 20000)
    assert (barrier / "request-3").exists(), str(read())[:700]
    for items in (read()["messages"], store().get_full_messages(sid)):
        # 原始历史还包含以 user 角色注入的 PreUserMessage 系统提示。
        visible = [(m["role"], m["content"]) for m in items if not m.get("_hook_event") and not m.get("_hook_injected")]
        assert visible == [
            ("user", "第一问"),
            ("user", "第一次插话"),
            ("user", "第二次插话"),
            ("assistant", "回复3"),
        ]
        assert not any(m.get("_interject_pending") for m in items)
    command("close")
    (barrier / "normal").unlink()

    # 模拟截图中的 123 → 插话 2312。首个 HTTP 请求等待插话入队后返回可重试的 503。
    sid = call("command", action="open", title="插话续轮")["session_id"]
    (barrier / "retry").touch()
    command("send", text="123", request_id="turn-123")
    assert dispatch.wait_for((barrier / "retrying").exists, 10000)
    assert command("interject", request_id="turn-123", turn_id="in-2312", text="2312")["accepted"]
    (barrier / "injected").touch()
    assert dispatch.wait_for(lambda: not read("status")["busy"], 20000)
    result = read()
    assert (barrier / "continued").exists(), str(result)[:600]
    assert [m["content"] for m in result["messages"] if m["role"] == "user"] == ["123", "2312"]
    assert result["messages"][-1]["role"] == "assistant"
    assert result["messages"][-1]["content"] == "收到插话"
    restored = store().get_full_messages(sid)
    assert sum(m.get("content") == "2312" for m in restored) == 1
    assert restored[-1]["content"] == "收到插话"
    command("close")
    bridge.close()
    pool.close()



def _lease_lifetime(registry):
    """一个消费作用域中的临时远端引用不应关闭其兄弟会话。"""
    import gc

    root = registry.build_pool(plugin="frontend-gateway", surface="ui", host=None)
    pool = root.branch("session.command", "session.state", "session.events")
    try:
        command = pool["session.command"]
        sid = command("open", title="租约生命周期")["session_id"]
        transient = pool.restrict("session.state")
        assert transient["session.state"](sid)["title"] == "租约生命周期"
        state = pool["session.state"]
        assert state(sid)["title"] == "租约生命周期"
        del transient
        gc.collect()
        # 写入操作会走到同一 worker，验证退役帧没有关闭仍有效的兄弟租约。
        assert state(sid)["title"] == "租约生命周期"
        assert command("rename", session_id=sid, title="继续编辑")["accepted"]
        event_view = pool.restrict("session.events")
        unsubscribe = event_view["session.events"](sid, lambda event: None)
        unsubscribe()
        del unsubscribe, event_view
        gc.collect()
        assert state(sid)["title"] == "继续编辑"
        assert command("close", session_id=sid)["accepted"]
    finally:
        pool.close()


def _embedded():
    from plugins.session_service.connection import connect

    views = connect()
    token = views.command("", "attach", scope_id="independent")

    def send(name, *args, **kwargs):
        return views.command(token, name, *args, **kwargs)

    send("initialize", workdir=str(Path.home()))
    from plugins.session_storage.connection import history, store

    records = history()
    old = [dict(role="user", content="已经保存的提问")]
    completed = old + [dict(role="assistant", content="必须保留的回复")]
    records.save_session(old, session_id="late-write")
    records.update_session_by_id("late-write", completed)
    try:
        records.update_session_by_id("late-write", old)
    except (OSError, RuntimeError) as error:
        assert "旧快照" in str(error)
    else:
        raise AssertionError("普通保存不应隐式删除回复")
    persisted = store().get_full_messages("late-write")
    assert persisted[-1]["content"] == "必须保留的回复", persisted
    view = send("create_session", trigger_hook=False)
    sid = view.session_id
    client = views.clients[token]
    assert "exchange" in client
    view.name = "不应提交"
    view.metadata["other"] = "不应提交"
    view.metadata["_pending_command"] = {"text": "本地命令"}
    view.messages.append(dict(role="user", content="不应提交"))
    send("set_project", "其他项目")
    packet = client["snapshot"]()
    assert "不应提交" not in str(packet["record"])
    views._refresh(token, packet)
    send("edit_session", sid, "location", project="其他项目")
    assert view.metadata.pop("_pending_command") == {"text": "本地命令"}
    assert "本地命令" not in str(client["snapshot"]())
    send("edit_session", sid, "rename", title="确认标题", manual=True)
    send("edit_session", sid, "temporary", enabled=True)
    messages = [dict(role="user", content="第一条")]
    send("edit_session", sid, "replace_messages", messages=messages)
    assert view.messages[0]["content"] == "第一条" and view.name == "确认标题"
    for denied in (
        lambda: client["request"]("set_project", ["错误"], {}, [], {sid: {"name": "走私标题"}}),
        lambda: send("edit_session", sid, "metadata", background_owner=["伪造"]),
        lambda: send("edit_session", "foreign", "rename", title="其他窗口"),
    ):
        try:
            denied()
        except ValueError, LookupError, RuntimeError:
            continue
        raise AssertionError("不合法的会话写入成功")
    # 有意延迟回执，令下一个请求必须从此前的游标补齐丢失的尾部。
    last = views.versions[token]
    exchange = client["exchange"]

    def edit(version, text):
        return exchange(
            kind="command",
            name="edit_session",
            args=[sid, "replace_messages"],
            kwargs={"messages": [dict(role="user", content=text)]},
            sessions=[],
            version=version,
        )

    delayed = edit(last, "第二条")[2]
    replay = exchange(kind="command", name="set_project", args=["默认项目"], kwargs={}, sessions=[], version=last)[2]
    assert replay["replay"][0] == delayed
    views._refresh(token, replay)
    views._refresh(token, delayed)
    assert view.messages[0]["content"] == "第二条"
    _, error, snapshot = edit(last, "旧版本覆盖")
    assert error == {"conflict": sid}
    assert snapshot["record"]["messages"][0]["content"] == "第二条"
    assert snapshot["record"]["name"] == "确认标题" and snapshot["record"]["is_temp"]
    views._refresh(token, snapshot)
    v = views.versions[token]
    views._refresh(
        token,
        {
            "replay": [
                dict(version=v + 1, sid=sid, changes={"name": "伪造前缀"}),
                dict(version=v + 2, sid=sid, changes={}, tail=(300, [])),
            ]
        },
    )
    assert views.versions[token] == v + 1 and views.views[token][sid][1]["name"] == "确认标题"
    assert views.state(token, "get_current_session") is view
    send("edit_session", sid, "temporary", enabled=False)
    messages = [*view.messages, dict(role="assistant", content="不能被旧窗口覆盖")]
    send("edit_session", sid, "replace_messages", messages=messages)
    view.messages.pop()
    send("persist_session", sid, project="默认项目")
    assert store().get_full_messages(sid)[-1]["content"] == "不能被旧窗口覆盖"
    send("edit_session", sid, "replace_messages", messages=messages[:1])
    send("persist_session", sid, mode="truncate")
    assert len(store().get_full_messages(sid)) == 1
    send("edit_session", sid, "replace_messages", messages=messages)
    send("persist_session", sid, mode="restore")
    assert len(store().get_full_messages(sid)) == 2
    from plugins.foundation.infra import dispatch

    barrier = Path(os.environ["DRIFOX_DATA_DIR"])
    for marker in ("injected", "retrying", "continued"):
        (barrier / marker).unlink()
    seen = []
    views.subscribe(
        token,
        "turn",
        {
            name: (lambda *values, key=name: seen.append(key))
            for name in ("user_added", "messages_updated", "stream_finished", "error", "queued_user_injected")
        },
    )
    live = send("create_session", trigger_hook=False)
    target = live.session_id
    send("select", target, live)
    assert send("send_message_to_engine", "123", _target_session_id=target)
    assert dispatch.wait_for((barrier / "retrying").exists, 10000), seen
    assert send(
        "queue_hook",
        dict(
            role="user",
            content="2312",
            _interject_text="2312",
            _interject=True,
            _turn_id="desktop-in-2312",
            _delivery_request_id=views.state(token, "session_snapshot", target)["request_id"],
            _delivery_session_id=target,
            _interject_pending=True,
        ),
    )
    assert store().get_full_messages(target)[-1]["content"] == "2312"
    send("persist_session", target)
    (barrier / "injected").touch()
    assert dispatch.wait_for(lambda: "stream_finished" in seen or "error" in seen, 15000), seen
    assert "error" not in seen and "queued_user_injected" in seen, seen
    assert dispatch.wait_for(lambda: not views.state(token, "session_removal_busy", target), 5000)
    assert (barrier / "continued").exists()
    for items in (live.messages, store().get_full_messages(target)):
        assert sum(m.get("content") == "2312" for m in items) == 1, str(items)[-300:]
        assert not any(m.get("_interject_pending") for m in items)
        assert items[-1]["content"] == "收到插话", str(items)[-300:]
    send("detach")
    views._refresh(token, delayed)
    assert token not in views.views


def _run():
    from drifox_zero import configure

    configure(Path.cwd(), mode="cli")
    from drifox_zero.capabilities.bootstrap import ensure_runtime
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.process_pool import start_process
    from plugins.foundation.infra import dispatch

    attempted = []

    def audit(event, args):
        if event == "sqlite3.connect":
            attempted.append(event)
            raise AssertionError("前端打开了数据库")

    sys.addaudithook(audit)
    ensure_runtime()
    hub = start_process(entry="main.py", flag="--backend-worker", post=dispatch.post)
    try:
        assert hub.process.pid != os.getpid()
        before = hub.channel.metrics()["calls"]
        _public(CapabilityRegistry.get_instance(), dispatch)
        _lease_lifetime(CapabilityRegistry.get_instance())
        assert hub.channel.metrics()["calls"] > before + 15
        _embedded()
        assert not any(name.startswith(("PyQt", "PySide", "plugins.qt_frontend")) for name in sys.modules)
    finally:
        hub.close()
    assert not attempted, attempted


def test_session_protocol_in_two_processes(tmp_path):
    from tools.eol_guard import write_text_keep_eol
    from tools.fake_llm import _Handler, _MODEL

    root = Path(__file__).resolve().parents[2]
    data = tmp_path / "data"
    data.mkdir()

    class Model(_Handler):
        def do_POST(self):
            if (data / "retry").exists() and not (data / "retrying").exists():
                import time

                self.rfile.read(int(self.headers["Content-Length"]))
                (data / "retrying").touch()
                deadline = time.monotonic() + 10
                while not (data / "injected").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self._json(503, {"error": {"message": "service temporarily unavailable"}})
                return
            super().do_POST()

        def tool_request(self, request):
            import time

            if (data / "retry").exists():
                users = [m.get("content") for m in request["messages"] if m.get("role") == "user"]
                if "2312" in str(users):
                    (data / "continued").touch()
                self.chunks, self.reply = 1, "收到插话"
                return
            if (data / "normal").exists():
                users = [m.get("content") for m in request["messages"] if m.get("role") == "user"]
                step = 1 + sum(text in str(users) for text in ("第一次插话", "第二次插话"))
                (data / f"request-{step}").touch()
                deadline = time.monotonic() + 8
                while step < 3 and not (data / f"resume-{step}").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.chunks, self.reply = 1, f"回复{step}"
                return
            (data / "receiving").touch()
            deadline = time.monotonic() + 15
            while not (data / "resume").exists() and time.monotonic() < deadline:
                time.sleep(0.01)

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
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
                        "API_KEY": "local-test",
                        "认证方式": "bearer",
                    }
                },
            },
        }
        write_text_keep_eol(data / "app.config", json.dumps(config))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            run = subprocess.run(
                [sys.executable, __file__],
                cwd=root,
                env={
                    **os.environ,
                    "HOME": str(tmp_path),
                    "USERPROFILE": str(tmp_path),
                    "DRIFOX_DATA_DIR": str(data),
                    "QT_QPA_PLATFORM": "offscreen",
                    "DRIFOX_NO_CODEBUDDY_REFRESH": "1",
                    "DRIFOX_SERVO_SWEEP": "0",
                    "NO_PROXY": "localhost,127.0.0.1",
                    "PYTHONPATH": os.pathsep.join(map(str, (root, root / "drifox-zero"))),
                },
                capture_output=True,
                timeout=90,
                text=True,
            )
        finally:
            server.shutdown()
            thread.join(3)
    assert run.returncode == 0, run.stderr[-3500:]


if __name__ == "__main__":
    _run()
