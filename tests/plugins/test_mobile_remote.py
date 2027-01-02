"""远程对话的 HTTP 与宿主契约回归。"""

import base64
import json
import importlib
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener, urlopen

import pytest

_CORE = "plugins.mobile-remote.ui.core"
auth = importlib.import_module(_CORE + ".auth")
bridge = importlib.import_module(_CORE + ".bridge")
service = importlib.import_module(_CORE + ".service")
build_server = importlib.import_module(_CORE + ".httpd").build_server


@pytest.fixture
def remote(monkeypatch, tmp_path):
    # 回环请求必须直连测试服务器，与机器上配置的代理隔离。
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setattr(auth, "_cap", lambda cap: None)
    svc = service.RemoteService()
    monkeypatch.setattr(svc.auth, "data_dir", lambda: tmp_path)
    server = build_server("127.0.0.1", 0, svc)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    token = svc.auth.pair(svc.auth.pair_code())["token"]

    def request(path, data=None, *, upload=None, binary=False):
        body = json.dumps(data).encode() if data is not None else None
        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        if upload:
            folder, filename, body = upload
            headers.update({"X-Folder": quote(str(folder)), "X-Filename": quote(filename)})
        req = Request(
            f"http://127.0.0.1:{server.server_port}{path}",
            data=body,
            headers=headers,
        )
        try:
            response = urlopen(req, timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            if binary:
                return response.status, response.headers, response.read()
            return json.load(response)

    yield svc, request
    server.shutdown()
    server.server_close()
    thread.join()


def test_web_refresh_does_not_starve_slow_session_or_sidebar(node_for_template):
    import subprocess

    script = Path(__file__).with_name("mobile-remote-refresh.cjs")
    chat = Path(__file__).resolve().parents[2] / "plugins/mobile-remote/web/chat.js"
    subprocess.run([node_for_template("javascript"), str(script), str(chat)], check=True, timeout=10)


def test_new_session_requires_a_first_message(remote, monkeypatch):
    calls = []

    def start(wid, **kwargs):
        calls.append((wid, kwargs))
        return dict(window_id=wid, session_id="separate")

    caps = {
        "conversation.activity": {"sessions": lambda: [dict(window_id="window", session_id="current")]},
        "session.thread": {"open": start, "start": start},
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    request = remote[1]
    target = dict(window_id="window", session_id="current")
    assert not request("/api/session/new", target)["ok"]
    assert not request("/api/send-new", dict(target, text="  "))["ok"]
    assert not request("/api/send-new", dict(target, session_id="stale", text="消息"))["ok"]
    assert not request("/api/send-new-files", dict(target, files=[]))["ok"]
    assert calls == []
    assert request("/api/send-new", dict(target, text="消息"))["session_id"] == "separate"
    assert request("/api/send-new-files", dict(target, files=[{"name": "first.txt", "data": "YQ=="}]))["ok"]
    assert len(calls) == 2
    assert calls[0][1]["source_id"] == "current" and calls[0][1]["text"] == "消息"
    assert Path(calls[1][1]["attachments"][0]).read_bytes() == b"a"



def test_new_session_uses_explicit_model_without_changing_source(remote, monkeypatch):
    calls = []

    def start(wid, **kwargs):
        calls.append((wid, kwargs))
        return {"window_id": wid, "session_id": "separate"}

    rows = [{"window_id": "w", "session_id": "source", "config_id": "p1", "model": "m1"}]
    caps = {
        "conversation.activity": {"sessions": lambda: rows},
        "session.thread": {"start": start},
        "provider.list": lambda: [{"id": "p1"}, {"id": "p2"}],
        "model.enumerate": lambda p: [{"name": {"p1": "m1", "p2": "m2"}[p]}],
        "model.set": lambda **kwargs: pytest.fail("草稿不能切换来源会话模型"),
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    monkeypatch.setattr(bridge, "current_window", lambda: rows[0])
    request = remote[1]
    target = {"window_id": "w", "session_id": "source", "text": "first"}
    for invalid in (
        {"provider": "p2"}, {"provider": "p2", "model": "m1"},
        {"provider": "unknown", "model": "m2"}, {"provider": [], "model": "m2"},
    ):
        assert not request("/api/send-new", {**target, **invalid})["ok"]
    assert calls == []
    choice = {"provider": "p2", "model": "m2"}
    assert request("/api/send-new", {**target, **choice})["ok"]
    assert request("/api/send-new-files", {
        **target, **choice, "files": [{"name": "first.txt", "data": "YQ=="}],
    })["ok"]
    assert len(calls) == 2
    assert all(c[1]["provider"] == "p2" and c[1]["model"] == "m2" for c in calls)
    assert rows[0]["model"] == "m1"



def test_user_round_action_http_scoped_and_validated(remote, monkeypatch):
    calls = []
    caps = {
        "conversation.activity": {"sessions": lambda: [{"window_id": "w", "session_id": "s"}]},
        "session.message_action": lambda *args: calls.append(args) or {"ok": True, "draft": "fixture"},
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    request = remote[1]
    target = {"window_id": "w", "session_id": "s", "action": "undo", "index": 0, "message_version": "epoch:1"}
    for invalid in (
        {"session_id": "other"}, {"window_id": "other"}, {"action": "arbitrary"},
        {"index": True}, {"index": -1}, {"message_version": ""},
    ):
        assert not request("/api/message/action", {**target, **invalid})["ok"]
    assert not calls
    assert request("/api/message/action", target)["draft"] == "fixture"
    assert calls == [("w", "s", "undo", 0, "epoch:1")]


def test_closed_window_falls_back_to_live_window(remote, monkeypatch):
    row = dict(window_id="live", session_id="session", permission_id="", question_id="")
    monkeypatch.setattr(service, "list_windows", lambda: [row])
    monkeypatch.setattr(service, "current_window", lambda: {"window_id": "closed"})
    monkeypatch.setattr(service, "read_snapshot", lambda wid: {"session_id": row["session_id"]})
    assert remote[1]("/api/state?window_id=closed")["window_id"] == "live"


def test_credential_revocation_and_invite_replay(remote):
    svc, request = remote
    code = svc.auth.pair_code(renew=True)
    assert svc.auth.pair(code, "第二台手机")
    assert svc.auth.pair(code) is None
    assert request("/api/unpair", {})["ok"]
    assert not request("/api/state")["ok"]
    assert len(svc.auth.devices()) == 1


def route_fixture(monkeypatch, on_ready=None):
    from unittest.mock import MagicMock

    tunnel = importlib.import_module(_CORE + ".tunnel")
    client = MagicMock()
    client.connect.return_value = ({}, "mobile-test.example.ts.net")
    client.publish.return_value = "https://mobile-test.example.ts.net/"
    client.share.poll.return_value = None
    monkeypatch.setattr(tunnel, "Client", lambda *a: client)
    monkeypatch.setattr(tunnel, "public_probe", lambda *a: (True, ""))
    return tunnel, tunnel.RemoteRoutes(lambda: None, on_ready), client


def test_fixed_url_and_tunnel_lifecycle(monkeypatch):
    probe = importlib.import_module(_CORE + ".probe")
    assert probe.https_origin(" https://chat.example.org:8443 ") == "https://chat.example.org:8443/"
    for value in ("http://host", "https://user@host", "https://host/path", "https://host/#pair=code"):
        with pytest.raises(ValueError):
            probe.https_origin(value)
    ready = threading.Event()
    _, routes, client = route_fixture(monkeypatch, ready.set)
    routes.start(8766, "funnel")
    routes.start(8766, "funnel")
    assert ready.wait(2)
    assert routes.snapshot()[1] == "https://mobile-test.example.ts.net/"
    client.publish.assert_called_once_with("funnel", "mobile-test.example.ts.net", 8766)
    routes.stop()
    assert routes.snapshot()[:2] == (False, "")
    assert client.close.called


def test_route_selection_avoids_relays_and_protects_existing_shares():
    ts = importlib.import_module(_CORE + ".tailscale")
    data = {"Peer": {"relay": {"Online": True}, "other": {"Online": False, "OS": "ios"}}}
    assert ts.choose_route("auto", data) == "funnel"
    assert ts.choose_route("serve", data) == "serve"
    data["Peer"]["other"]["Online"] = True
    assert ts.choose_route("auto", data) == "serve"
    assert ts.choose_route("funnel", data) == "funnel"
    config = {"Foreground": {"user": {"TCP": {"443": {}}}}, "Web": {"other:8443": {}}}
    assert ts.available_port(config) == 10000
    config["AllowFunnel"] = {"other:10000": True}
    with pytest.raises(ts.RouteError):
        ts.available_port(config)
    assert not ts.login_url("https://login.tailscale.com.example.org/a/x")
    assert ts.login_url("open https://login.tailscale.com/a/test") == "https://login.tailscale.com/a/test"


def test_private_failure_never_enables_public(monkeypatch):
    ts = importlib.import_module(_CORE + ".tailscale")
    _, routes, client = route_fixture(monkeypatch)
    closed = threading.Event()
    client.close.side_effect = closed.set
    client.connect.return_value = ({"Peer": {"pc": {"Online": True, "OS": "linux"}}}, "my.example.ts.net")
    client.publish.side_effect = ts.RouteError("未授权", ts.DOWNLOAD)
    routes.start(8766, "auto")
    assert closed.wait(2)
    client.publish.assert_called_once_with("serve", "my.example.ts.net", 8766)
    assert routes.action_url == ts.DOWNLOAD and routes.snapshot()[2] == "未授权"
    routes.stop()
    assert routes.action_url == ""


def test_qt_dispatches_http_worker_to_ui_thread():
    import time

    qt = pytest.importorskip("PyQt5.QtCore")
    module = importlib.import_module("plugins.mobile-remote.ui.dispatch")
    app = qt.QCoreApplication.instance() or importlib.import_module("PyQt5.QtWidgets").QApplication([])
    dispatcher = module.HostDispatcher()
    seen = []
    worker = threading.Thread(target=lambda: seen.append(dispatcher.call(threading.get_ident)))
    worker.start()
    deadline = time.monotonic() + 3
    while worker.is_alive() and time.monotonic() < deadline:
        app.processEvents()
        worker.join(0.005)
    assert seen == [threading.get_ident()]


def test_revoking_device_closes_existing_event_stream(monkeypatch, tmp_path):
    monkeypatch.setattr(auth, "_cap", lambda cap: None)
    monkeypatch.setattr(service, "subscribe_activity", lambda callback: False)
    monkeypatch.setattr(service, "list_windows", lambda: [])
    monkeypatch.setattr(service, "active_window_id", lambda: "")
    svc = service.RemoteService()
    monkeypatch.setattr(svc.auth, "data_dir", lambda: tmp_path)
    assert svc.start(port=0)[0]
    try:
        device = svc.auth.pair(svc.auth.pair_code())
        req = Request(f"http://127.0.0.1:{svc.port}/api/events", headers={"Authorization": "Bearer " + device["token"]})
        # SSE 必须直连本用例启动的服务器，不复用其他用例或系统代理创建的全局 opener。
        client = build_opener(ProxyHandler({}))
        with client.open(req, timeout=3) as response:
            assert b'"hello"' in response.readline()
            response.readline()
            assert svc.auth.revoke(device["device_id"])
            svc.hub.publish({"type": "message", "content": "吊销后内容"})
            assert b"message" not in response.read()
        assert svc.hub.subscriber_count() == 0
    finally:
        svc.stop()


def test_library_search_pages_within_project(remote, monkeypatch):
    caps = {
        "projects": lambda: ["已有项目", "空项目"],
        "list": lambda project: (
            [{"session_id": str(i), "project": project, "title": f"Draft {i}"} for i in range(33)]
            if project == "已有项目"
            else []
        ),
    }
    monkeypatch.setattr(bridge, "_cap", lambda cap: caps)
    from urllib.parse import urlencode

    request = remote[1]
    assert request("/api/projects")["projects"] == ["已有项目", "空项目"]
    path = "/api/history?" + urlencode({"project": "已有项目", "q": "draft"})
    first = request(path)
    assert first["more"] and len(first["sessions"]) == 30
    second = request(path + "&offset=30")
    assert not second["more"] and second["sessions"][0]["session_id"] == "30"
    assert not request(path + "&offset=-1")["ok"]


def test_new_session_in_existing_project_checks_target(remote, monkeypatch):
    changes = []
    caps = {
        "session.history": {"projects": lambda: ["甲", "乙"]},
        "window.current": lambda: {"window_id": "w"},
        "conversation.activity": {"sessions": lambda: [{"window_id": "w", "session_id": "s"}]},
        "session.thread": {"start": lambda wid, **kw: changes.append(kw["project"]) or {"session_id": "new"}},
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)

    def create(**data):
        return remote[1]("/api/send-new", dict(window_id="w", text="首条消息", **data))["ok"]

    assert create(session_id="s", project="乙")
    assert not create(session_id="old", project="甲")
    assert not create(session_id="s", project="不存在")
    assert changes == ["乙"]


def test_older_messages_keep_indices_and_reject_changed_session(remote, monkeypatch):
    def read(wid):
        return {"session_id": "s", "messages": [{"content": str(i)} for i in range(135)]}

    monkeypatch.setattr(bridge, "_cap", lambda cap: read)
    request = remote[1]
    page = request("/api/messages?window_id=w&session_id=s&before=75")
    assert [m["index"] for m in page["messages"]] == list(range(15, 75))
    assert not request("/api/messages?window_id=w&session_id=old&before=75")["ok"]


def test_hook_filter_uses_visible_indices_for_live_and_history(monkeypatch):
    rows = [
        {"role": "user", "_hook_event": "SessionStart", "content": "内部通知"},
        {"role": "user", "_hook_event": "TeamMail", "content": "普通任务邮件"},
        {"role": "user", "_hook_event": "TeamMail", "content": "<team-mail-hook>内部邮件</team-mail-hook>"},
        {
            "role": "user",
            "content": [{"type": "text", "text": "<system-reminder><old-hook>旧通知</old-hook></system-reminder>"}],
        },
        {"role": "user", "_turn_id": "turn", "_hook_event": "SessionSend", "content": "独立提问"},
        {"role": "assistant", "content": "讨论 hook 的回复"},
    ]
    record = {"session_id": "s", "messages": rows}
    caps = {
        "session.read": lambda w: record,
        "session.history": {"session": lambda sid: record},
        "conversation.activity": {"sessions": lambda: [{"window_id": "w", "session_id": "s"}]},
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    for read in (lambda w: record, lambda w: {}):
        caps["session.read"] = read
        snap = bridge.snapshot("w", tail=2)
        assert (snap["offset"], snap["total"]) == (1, 3)
        assert [m["content"] for m in snap["messages"]] == ["独立提问", "讨论 hook 的回复"]
        page = bridge.snapshot("w", before=1)["messages"]
        assert [(m["index"], m["content"]) for m in page] == [(0, "普通任务邮件")]


def test_model_switch_binds_session_and_provider(remote, monkeypatch):
    calls = []

    def apply(**args):
        calls.append(args)
        return {"ok": True, "model": args["model"]}

    caps = {
        "window.current": lambda: {"window_id": "w1"},
        "conversation.activity": {"sessions": lambda: [{"window_id": "w2", "session_id": "front"}]},
        "session.list": lambda **kw: [dict(session_id="s2", config_id="", model="")],
        "provider.list": lambda: [
            {"id": "copy", "display_name": "实例", "is_current": True},
            {"id": "image", "capability_type": "image_generation"},
        ],
        "model.enumerate": lambda provider: [{"name": "chat", "is_current": True}],
        "model.set": apply,
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    request = remote[1]
    target = dict(window_id="w2", session_id="s2", provider="copy", model="chat")
    choices = request("/api/models?window_id=w2&session_id=s2")
    assert choices["current"] == "" and choices["providers"] == [{"id": "copy", "label": "实例"}]
    for override in ({"session_id": "stale"}, {"provider": "image"}, {"model": "removed"}):
        assert not request("/api/model", {**target, **override})["ok"]
    assert request("/api/model", target)["ok"]
    assert calls == [{"model": "chat", "config_id": "copy", "window_id": "w2", "session_id": "s2"}]


def test_project_belongs_to_viewed_session(remote, monkeypatch):
    rows = [{"window_id": f"w{i}", "session_id": f"s{i}"} for i in range(3)]
    current = {"window_id": "w0", "session_id": "s0", "project": "桌面项目"}
    reads = []

    def metadata(project):
        reads.append(project)
        return [{"session_id": "s1", "project": "历史项目"}]

    caps = {
        "window.current": lambda: current,
        "conversation.activity": {"sessions": lambda: rows},
        "session.read": lambda wid: {"session_id": "s" + wid[1:]},
        "session.history": {"list": metadata},
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    request = remote[1]
    assert request("/api/state")["snapshot"]["project"] == "桌面项目"
    current["project"] = "新项目"
    assert request("/api/state")["snapshot"]["project"] == "新项目"
    assert request("/api/state?window_id=w1")["snapshot"]["project"] == "历史项目"
    assert request("/api/state?window_id=w2")["snapshot"]["project"] == ""
    assert reads == [None]


def test_upload_sends_bytes_only_to_target_session(remote, monkeypatch, tmp_path):
    captured = []

    def enqueue(text, *, mode, window_id, expected_session_id, attachments, direct_background):
        assert direct_background
        assert mode == "queue"
        if (window_id, expected_session_id) != ("w", "s"):
            return False
        captured.append((text, [Path(path) for path in attachments]))
        return True

    monkeypatch.setattr(bridge, "_cap", lambda key: enqueue if key == "session.send" else None)
    blobs = [b"\x00\xff\x89", "第二份".encode()]
    files = [{"name": "手机照片.png", "data": base64.b64encode(blob).decode()} for blob in blobs]
    body = {"window_id": "w", "session_id": "s", "files": files}
    _, request = remote
    for text in ("", "请看附件"):
        assert request("/api/send-files", dict(body, text=text))["ok"]
        actual, paths = captured[-1]
        assert text == actual and all(p.is_relative_to(tmp_path / "uploads") for p in paths)
        assert [p.read_bytes() for p in paths] == blobs
        assert [p.name for p in paths] == ["手机照片.png"] * 2
    batches = set((tmp_path / "uploads").iterdir())
    for overrides in (
        {"session_id": "stale"},
        {"files": [{"name": "bad", "data": "!invalid"}]},
        {"files": files + [{"name": "../outside", "data": ""}]},
        {"files": files * 5},
        {"files": [], "attachments": [str(tmp_path)]},
    ):
        assert not request("/api/send-files", {**body, **overrides})["ok"]
        assert set((tmp_path / "uploads").iterdir()) == batches
    uploads = importlib.import_module(_CORE + ".uploads")
    monkeypatch.setattr(uploads, "MAX_BYTES", len(blobs[0]))
    assert not request("/api/send-files", body)["ok"]
    assert set((tmp_path / "uploads").iterdir()) == batches
    assert request("/api/unpair", {})["ok"]
    assert not request("/api/send-files", body)["ok"]
    assert len(captured) == 2


def test_single_window_lists_background_and_idle_sessions(remote, monkeypatch):
    """单窗口并发会话：sessions() 只列当前会话，后台与空闲会话由活动表与 session.list 补齐。"""
    rows = [
        {
            "window_id": "w",
            "session_id": "cur",
            "title": "当前",
            "state": "idle",
            "question_id": "",
            "permission_id": "",
        }
    ]
    caps = {
        "window.current": lambda: {"window_id": "w", "session_id": "cur"},
        "conversation.activity": {
            "sessions": lambda: rows,
            "states": lambda: {"bg": "streaming"},
        },
        "session.list": lambda: [
            {"session_id": "cur", "title": "当前"},
            {"session_id": "bg", "title": "后台任务"},
            {"session_id": "idle", "title": "空闲会话"},
        ],
        "session.read": lambda wid, sid="": {"session_id": sid, "messages": [{"content": sid}]},
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    data = remote[1]("/api/state?session_id=bg")
    assert data["session_id"] == "bg" and data["window_id"] == "w"
    assert [w["session_id"] for w in data["windows"]] == ["cur", "bg", "idle"]
    assert data["windows"][1]["state"] == "streaming"
    assert data["snapshot"]["messages"][0]["content"] == "bg"


def test_fixed_pairing_persists_rotates_and_never_uses_an_invite(remote, tmp_path, monkeypatch):
    import secrets

    svc, request = remote
    store = svc.auth
    invite = store.pair_code(renew=True)
    for invalid in (invite[:5], invite + "0", "a" + invite[1:], "１" + invite[1:], secrets.token_urlsafe(24)):
        with pytest.raises(ValueError):
            store.set_fixed_code(invalid)
    assert store.pairing_mode() == "once"
    secret = f"0{secrets.randbelow(100000):05d}"
    store.set_fixed_code(secret)
    assert not store.devices() and not store.pair_code(renew=True)
    assert not request("/api/state")["ok"]
    mode = request("/api/pairing")
    assert set(mode) == {"ok", "mode", "instance", "pin_digits"}
    assert mode["mode"] == "fixed" and mode["pin_digits"] == 6
    assert not request("/api/pair", {"code": invite})["ok"]
    first = request("/api/pair", {"code": secret, "mode": "fixed"})
    assert first["ok"] and store.verify(first["token"])
    saved = (tmp_path / "devices.json").read_text()
    assert json.dumps(secret) not in saved and first["token"] not in saved
    fresh = auth.AuthStore()
    monkeypatch.setattr(fresh, "data_dir", lambda: tmp_path)
    assert fresh.pairing_mode() == "fixed" and fresh.verify(first["token"])
    assert fresh.pair(secret, mode="fixed")
    assert fresh.pairing_info() == {"mode": "fixed", "pin_digits": 6}
    fresh.set_fixed_code("1" + secret[1:])
    assert not fresh.verify(first["token"]) and not fresh.pair(secret, mode="fixed")
    fresh.set_fixed_code(None)
    assert fresh.pairing_mode() == "once" and fresh.pair_code()
    assert "fixed_v1" not in json.loads((tmp_path / "devices.json").read_text())


def test_previous_fixed_passphrases_remain_usable(remote, tmp_path, monkeypatch):
    import secrets

    svc, request = remote
    old_password = secrets.token_urlsafe(24)
    salt = secrets.token_bytes(16)
    record = {"salt": salt.hex(), "digest": auth._derive(old_password, salt).hex()}
    path = tmp_path / "devices.json"
    path.write_text(json.dumps({"fixed_v1": record}))
    svc.auth = auth.AuthStore()
    monkeypatch.setattr(svc.auth, "data_dir", lambda: tmp_path)
    mode = request("/api/pairing")
    assert mode["mode"] == "fixed" and "pin_digits" not in mode
    assert request("/api/pair", {"code": old_password, "mode": "fixed"})["ok"]
    assert json.loads(path.read_text())["fixed_v1"] == record


def test_lan_invite_cannot_replace_fixed_login(remote, monkeypatch):
    import secrets

    svc, request = remote
    pin = f"{secrets.randbelow(1000000):06d}"
    svc.auth.set_fixed_code(pin)
    svc.host = "0.0.0.0"
    invitation = svc.auth.pair_code(renew=True, lan=True)
    assert len(invitation) == 6 and not svc.auth.pair_code()
    assert request("/api/pairing")["mode"] == "fixed"
    assert not request("/api/pair", {"code": invitation, "mode": "once"})["ok"]
    public = request("/api/pair", {"code": pin, "mode": "fixed"})
    assert public["ok"] and svc.auth.current_invite()[0] == invitation
    handler = importlib.import_module(_CORE + ".httpd")._Handler
    original = handler.handle

    def lan_peer(self):
        self.client_address = ("192.168.1.23", self.client_address[1])
        original(self)

    monkeypatch.setattr(handler, "handle", lan_peer)
    mode = request("/api/pairing")
    assert mode["mode"] == "once" and "pin_digits" not in mode
    assert not request("/api/pair", {"code": pin, "mode": "fixed"})["ok"]
    assert request("/api/pair", {"code": invitation, "mode": "once"})["ok"]
    assert not request("/api/pair", {"code": invitation, "mode": "once"})["ok"]
    assert svc.auth.verify(public["token"]) and svc.auth.pairing_mode() == "fixed"


def test_fixed_corrupt_record_and_failed_save_do_not_weaken_pairing(remote, tmp_path, monkeypatch):
    import secrets

    store = remote[0].auth
    original = store.devices()
    with monkeypatch.context() as patch:

        def fail(*args):
            raise OSError("写入失败")

        patch.setattr(store, "_persist", fail)
        with pytest.raises(OSError):
            store.set_fixed_code(f"{secrets.randbelow(1000000):06d}")
    assert store.devices() == original and store.pairing_mode() == "once"
    (tmp_path / "devices.json").write_text('{"fixed_v1":{}}')
    fresh = auth.AuthStore()
    monkeypatch.setattr(fresh, "data_dir", lambda: tmp_path)
    assert fresh.pairing_mode() == fresh.pairing_mode(lan=True) == "locked"
    assert not fresh.pair_code(renew=True, lan=True)
    assert not fresh.pair_code(renew=True)
    fresh.set_fixed_code(None)
    assert fresh.pair_code()


def test_fixed_rate_limit_and_rotation_during_check(remote, monkeypatch):
    import secrets

    svc, request = remote
    secret = f"0{secrets.randbelow(100000):05d}"
    svc.auth.set_fixed_code(secret)
    payload = {"mode": "fixed", "code": ""}
    for _ in range(auth.PAIR_MAX_FAILS):
        invitation = svc.auth.pair_code(renew=True, lan=True)
        result = request("/api/pair", payload)
    assert svc.auth.pair(invitation, lan=True)
    assert 0 < result["retry_after"] <= auth.LOCK_SECONDS
    assert not svc.auth.pair(secret, mode="fixed")
    monkeypatch.setattr(svc.auth, "_blocked_until", 0)
    original = auth._derive

    def change_mode(code, salt):
        svc.auth.set_fixed_code(None)
        return original(code, salt)

    monkeypatch.setattr(auth, "_derive", change_mode)
    assert not svc.auth.pair(secret, mode="fixed")
    assert not svc.auth.devices()


def test_live_reconnect_rewrite_unicode_rotation_and_stop(remote):
    svc, request = remote
    sid = "a"
    assert not request("/api/live?session_id=a")["ok"]
    svc.live.track(sid)
    svc.live.update(sid, "r1", "进度🎉")
    first = request("/api/live?session_id=a")
    assert first["text"] == "进度🎉" and first["offset"] == 3
    path = f"/api/live?session_id=a&cursor={first['cursor']}&offset={first['offset']}"
    svc.live.update(sid, "r1", "进度🎉完成")
    part = request(path)
    assert part["append"] and part["text"] == "完成"
    assert request("/api/live?session_id=a")["text"] == "进度🎉完成"
    svc.live.update(sid, "r1", "进度🎉改写")
    edited = request(path)
    assert not edited["append"] and edited["text"] == "进度🎉改写"
    svc.live.update(sid, "r2", "进度🎉新一轮")
    assert not request(path)["append"]
    assert not request("/api/live?session_id=b")["ok"]
    svc.live.update(sid, "", "")
    assert not request(path)["running"] and not svc.live.targets()
    svc.live.close()
    assert not request(path)["ok"]


def test_long_poll_exits_on_revocation(remote):
    svc, request = remote
    svc.live.track("a")
    waiting = threading.Event()
    result = []
    check = svc.auth.is_valid

    def verify(token):
        waiting.set()
        return check(token)

    svc.auth.is_valid = verify
    thread = threading.Thread(target=lambda: result.append(request("/api/live?session_id=a")))
    thread.start()
    assert waiting.wait(1)
    svc.auth.revoke_all()
    svc.live.update("a", "run", "不可送达")
    thread.join(2)
    assert result and not result[0]["ok"] and "text" not in result[0]


def test_authorized_state_etag_checked_only_after_auth(remote, monkeypatch):
    svc, _ = remote
    monkeypatch.setattr(service, "list_windows", lambda: [])
    monkeypatch.setattr(service, "current_window", lambda: {})
    server = build_server("127.0.0.1", 0, svc)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        device = svc.auth.pair(svc.auth.pair_code(renew=True))
        req = Request(
            f"http://127.0.0.1:{server.server_port}/api/state", headers={"Authorization": "Bearer " + device["token"]}
        )
        client = build_opener(ProxyHandler({}))
        with client.open(req, timeout=2) as res:
            req.add_header("If-None-Match", res.headers["ETag"])
            assert res.headers["Cache-Control"] == "no-store"
        with pytest.raises(HTTPError) as err:
            client.open(req, timeout=2)
        assert err.value.code == 304 and err.value.read() == b""
        # 旧页面仍用条件请求。隧道转发时须给它完整状态，避免空 304 被转为 520。
        req.add_header("X-Forwarded-Proto", "https")
        with client.open(req, timeout=2) as res:
            assert res.status == 200 and "snapshot" in json.load(res)
        assert err.value.headers.get("Content-Length") is None
        req.remove_header("If-none-match")
        req.add_header("X-DriFox-State", "initial")
        with client.open(req, timeout=2) as res:
            stamp = res.headers["X-DriFox-State"]
            assert stamp and json.load(res)["ok"]
        req.add_header("X-DriFox-State", stamp)
        for _ in range(3):
            with client.open(req, timeout=2) as res:
                assert res.status == 200 and res.headers["Cache-Control"] == "no-store"
                assert json.load(res) == {"ok": True, "unchanged": True}
        monkeypatch.setattr(service, "current_window", lambda: {"window_id": "changed"})
        with client.open(req, timeout=2) as res:
            assert res.headers["X-DriFox-State"] != stamp
            assert json.load(res)["active_window_id"] == "changed"
        svc.auth.revoke(device["device_id"])
        with pytest.raises(HTTPError) as err:
            client.open(req, timeout=2)
        assert err.value.code == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_chat_message_version_skips_full_read_until_changed(remote, monkeypatch):
    versions = {"a": "a:1", "b": "b:1"}
    reads = []

    def read(wid, sid, *, runtime_only=False, version_only=False):
        if runtime_only:
            return {}
        if version_only:
            return dict(session_id=sid, message_version=versions[sid])
        reads.append(sid)
        return dict(session_id=sid, messages=[dict(role="assistant", content=versions[sid])])

    caps = {
        "conversation.activity": {"sessions": lambda: [dict(window_id="w", session_id="a")]},
        "session.list": lambda **kw: [dict(session_id="b")],
        "session.read": read,
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    _, request = remote
    base = "/api/state?view=chat&session_id="
    assert request(base + "a")["snapshot"]["message_version"] == "a:1"
    unchanged = request(base + "a&message_version=a%3A1")["snapshot"]
    assert unchanged["messages_unchanged"] and "messages" not in unchanged
    assert reads == ["a"]
    assert request(base + "b&message_version=a%3A1")["snapshot"]["messages"][0]["content"] == "b:1"
    versions["a"] = "a:2"
    assert request(base + "a&message_version=a%3A1")["snapshot"]["messages"][0]["content"] == "a:2"
    assert reads == ["a", "b", "a"]


def test_effort_route_preserves_model_identity_and_default(remote, monkeypatch):
    calls = []

    def model_set(**kw):
        calls.append(kw)
        return {"ok": True, "effort": {"values": ["low", "high"], "value": "low", "override": ""}}

    monkeypatch.setattr(bridge, "_cap", {"model.set": model_set}.get)
    _, request = remote
    keys = dict(window_id="w", session_id="background")
    assert request("/api/effort?window_id=w&session_id=background")["effort"]["value"] == "low"
    assert request("/api/effort", dict(keys, provider="p", model="m", effort=""))["ok"]
    assert calls == [
        dict(keys, effort_only=True, effort=None, config_id="", model=""),
        dict(keys, effort_only=True, effort="", config_id="p", model="m"),
    ]
    assert not request("/api/effort", dict(keys, provider="p", model="m", effort=1))["ok"]


def test_effort_host_applies_only_to_next_config_and_target_session(monkeypatch):
    from types import SimpleNamespace

    from plugins.model_backend.core.modelmeta import session_effort
    from plugins.qt_frontend.capabilities import conversation

    from plugins.session_backend.services.clients import Client
    front, background = (SimpleNamespace(metadata={}, is_temp=False) for _ in range(2))
    sessions = {"front": front, "background": background}
    config = {
        "config_id": "p", "模型名称": "m", "思考等级": "low",
        "声明_支持思考": True, "声明_思考参数": "reasoning_effort", "声明_思考强度": ["low", "high"],
    }
    backend = SimpleNamespace(owns_session=sessions.__contains__, session_by_id=sessions.get,
                              _session_by_id=sessions.get, get_current_session=lambda: front, history_manager=None)
    client = Client.__new__(Client)
    client.backend = backend
    client._base_session_model_config = lambda sid: config
    backend.session_effort = client.session_effort
    host = SimpleNamespace(backend=backend, _get_session_model_config=lambda sid: session_effort.effective_session_config(
        sessions[sid], config
    ))
    monkeypatch.setattr(conversation.ui_core, "_live_session", lambda wid, sid: host if wid == "w" else None)
    set_model = conversation._model_set(host)
    keys = dict(window_id="w", session_id="background", config_id="p", model="m", effort_only=True)
    in_flight = host._get_session_model_config("background")
    assert set_model(**keys, effort="high")["effort"]["value"] == "high"
    assert in_flight["思考等级"] == host._get_session_model_config("front")["思考等级"] == "low"
    assert host._get_session_model_config("background")["思考等级"] == "high"
    assert not set_model(**dict(keys, model="stale"), effort="low")["ok"]
    assert not set_model(**keys, effort="unknown")["ok"]
    assert session_effort.effective_session_config(background, dict(config, config_id="other"))["思考等级"] == "low"
    assert set_model(**keys, effort="")["effort"]["value"] == "low"
    assert not background.metadata and not front.metadata


def test_chat_recovers_stalled_body_and_reports_pending_delivery(remote, monkeypatch):
    state = dict(session_id="a", request_id="r", running=True, text="", pending_chars=8, reasoning="私有")
    caps = {
        "conversation.activity": {"sessions": lambda: [dict(window_id="w", session_id="a", state="streaming")]},
        "session.read": lambda w, s, runtime_only=False: state if runtime_only else dict(session_id=s, messages=[]),
        "stream.subscribe": lambda *args: None,
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    svc, request = remote
    chat = "/api/state?view=chat&session_id=a"
    assert "live_part" not in request(chat)
    first = request("/api/live?session_id=a&pending_chars=0")
    assert first["pending_chars"] == 8 and not first["text"] and "私有" not in str(first)
    cursor = first["cursor"]
    state["pending_chars"] = 20
    svc._sample(svc.live, svc.live.targets())
    part = request(f"/api/live?session_id=a&cursor={cursor}&offset=0&pending_chars=8")
    assert part["pending_chars"] == 20 and not part["text"] and part["cursor"] == cursor
    state.update(text="通过🎉", pending_chars=0)
    sync = chat + f"&sync_live=1&cursor={cursor}"
    released = request(sync + "&offset=0")["live_part"]
    assert released["text"] == "通过🎉" and released["pending_chars"] == 0
    state["text"] += "后文"
    recovered = request(sync + "&offset=3")["live_part"]
    assert recovered["append"] and recovered["text"] == "后文"
    assert not request(sync + "&offset=-1")["ok"]
    assert not request("/api/live?session_id=a&pending_chars=-1")["ok"]
    caps.pop("stream.subscribe")
    assert "live_part" not in request(sync)
    state["running"] = False
    caps["stream.subscribe"] = lambda *args: None
    assert "live_part" not in request(sync)


def test_session_client_stream_and_steering_are_targeted(remote, monkeypatch):
    sent = []
    view = dict(session_id="a", request_id="r", running=True, text="生成中", reasoning="私有")
    caps = {
        "conversation.activity": {
            "sessions": lambda: [dict(window_id="w", session_id="desk", state="idle")],
            "states": lambda: {"a": "streaming"},
        },
        "session.list": lambda **kw: [dict(session_id="a")],
        "session.read": lambda w, s, runtime_only=False: view if runtime_only else dict(session_id=s, messages=[]),
        "stream.subscribe": lambda *args: None,
        "session.send": lambda text, **kw: sent.append((text, kw)) or True,
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    svc, request = remote
    assert request("/api/state?session_id=a")["live"]
    part = request("/api/live?session_id=a")
    assert part["text"] == "生成中" and "私有" not in str(part)
    assert not bridge.live_text(["b"])
    assert not request("/api/steer", dict(window_id="w", session_id="b", text="不要串话"))["ok"]
    args = dict(window_id="w", session_id="a", text="针对当前会话")
    assert request("/api/steer", args)["ok"]
    assert request("/api/send", args)["ok"]
    assert sent[0][1]["mode"] == "hook" and sent[0][1]["event_id"]
    assert sent[0][1]["expected_session_id"] == "a" and sent[1][1]["mode"] == "queue"
    caps.pop("stream.subscribe")
    assert not request("/api/state?session_id=a")["live"]


@pytest.mark.parametrize("kind", ["permission", "question"])
def test_background_request_requires_matching_session_run_and_call(kind, remote, monkeypatch):
    seen = []
    pending = {"type": kind + "_requested", "call_id": "call"}

    def read(w, sid, runtime_only=False):
        if runtime_only:
            return dict(session_id=sid, request_id="run", running=True, pending=pending if sid == "b" else None)
        return dict(session_id=sid, messages=[])

    caps = {
        "conversation.activity": {
            "sessions": lambda: [dict(window_id="w", session_id="a", state="idle")],
            "states": lambda: {"b": "question"},
        },
        "window.current": lambda: dict(window_id="w", session_id="a"),
        "session.list": lambda **kw: [{"session_id": "b"}],
        "session.read": read,
        "permission.control": {"snapshot": lambda *args: {}, "answer": lambda *args: seen.append(args) or True},
        "question.control": {
            "snapshot": lambda *args: dict(tool_call_id="call", questions=[{"question": "发布吗"}]),
            "answer": lambda text, **kw: seen.append((text, kw)) or True,
        },
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    request = remote[1]
    result = request("/api/state?session_id=b")
    assert result["windows"][1][kind + "_id"] == "call"
    if kind == "permission":
        assert result["pending"]["unavailable"] == "focus"
        caps["session.interaction"] = lambda *a, **k: {"handled_by": "review"}
        reviewing = request("/api/state?session_id=b")["pending"]
        assert reviewing == {"permission": {"reviewing": True}}
        del caps["session.interaction"]
        caps["permission.control"]["snapshot"] = lambda *args: {"tool_name": "edit"}
        assert request("/api/state?session_id=b")["pending"]["permission"]["tool_name"] == "edit"
    else:
        assert result["pending"]["question"]["questions"]
    path = "/api/" + kind
    target = dict(window_id="w", session_id="b", call_id="call", request_id="run", decision="deny", text="稍后")
    for field in ("call_id", "request_id", "session_id"):
        assert not request(path, dict(target, **{field: "expired"}))["ok"]
    assert not seen
    assert request(path, target)["ok"]
    assert seen == (
        [("w", "b", "call", "deny")]
        if kind == "permission"
        else [("稍后", {"window_id": "w", "session_id": "b", "call_id": "call"})]
    )


@pytest.mark.parametrize("kind", ["permission", "question"])
def test_remote_uses_session_protocol_without_desktop_cards(kind, remote, monkeypatch):
    state = dict(session_id="bg", request_id="run", running=True, pending=dict(type=kind + "_requested", call_id="c"))
    received = []

    def control(action, *, window_id, session_id, request_id, call_id, decision, text):
        assert (window_id, session_id) == ("client", "bg")
        if action == "pending":
            return dict(
                state["pending"], questions=[{"question": "何时"}], tool_name="read", arguments={"path": "demo"}
            )
        received.append((request_id, call_id, decision, text))
        return {"accepted": request_id == "run" and call_id == "c"}

    caps = {
        "conversation.activity": {
            "sessions": lambda: [dict(window_id="client", session_id="shown", state="idle")],
            "states": lambda: {"bg": "question"},
        },
        "session.list": lambda **kw: [{"session_id": "bg"}],
        "session.read": lambda w, s, runtime_only=False: state if runtime_only else dict(session_id=s, messages=[]),
        "session.interaction": control,
    }

    def lookup(name):
        assert name not in ("permission.control", "question.control")
        return caps.get(name)

    monkeypatch.setattr(bridge, "_cap", lookup)
    request = remote[1]
    pending = request("/api/state?session_id=bg&view=chat")["pending"]
    assert pending[kind]["call_id"] == "c"
    target = dict(window_id="client", session_id="bg", request_id="run", call_id="c", text="今天", decision="deny")
    assert not request("/api/" + kind, dict(target, request_id="old"))["ok"]
    assert request("/api/" + kind, target)["ok"]
    expected = ("deny", "") if kind == "permission" else ("answer", "今天")
    assert received == [("old", "c", *expected), ("run", "c", *expected)]


def test_tunnel_stop_discards_late_probe(monkeypatch):
    entered, release, ready, closed = (threading.Event() for _ in range(4))
    tunnel, routes, client = route_fixture(monkeypatch, ready.set)

    def delayed(url, instance):
        entered.set()
        release.wait(2)
        return True, ""

    monkeypatch.setattr(tunnel, "public_probe", delayed)
    run = routes._run

    def tracked(*args):
        run(*args)
        closed.set()

    monkeypatch.setattr(routes, "_run", tracked)
    routes.start(8766, "funnel")
    assert entered.wait(1)
    routes.stop()
    release.set()
    assert closed.wait(1) and not ready.is_set()
    client.close.assert_called_once()
    assert routes.snapshot() == (False, "", "")


def test_lifecycle_releases_activity_subscription_and_live_readers(monkeypatch, tmp_path):
    svc = service.RemoteService()
    monkeypatch.setattr(svc.auth, "data_dir", lambda: tmp_path)
    closed = []
    listeners = []
    monkeypatch.setattr(service, "subscribe_activity", lambda callback: lambda: closed.append(callback))

    def subscribe(callback):
        listeners.append(callback)
        return lambda: closed.append(callback)

    monkeypatch.setattr(service, "subscribe_states", subscribe)
    for _ in range(2):
        assert svc.start(port=0)[0]
        q = svc.hub.subscribe(chat=True)
        listeners[-1](dict(session_id="background", state="question"))
        assert q.get_nowait() == dict(type="session_state", session_id="background", state="question")
        svc.hub.unsubscribe(q)
        live = svc.live
        live.track("viewed")
        svc.stop()
        assert not live.targets() and live.read("viewed", "", 0, lambda: True) is None
    assert closed == [svc._on_activity, svc._on_session_state] * 2


def test_restart_closes_old_proxy_keepalive_connection(tmp_path, monkeypatch):
    """代理复用的旧连接不得继续访问卸载前的接口或设备表。"""
    import http.client

    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setattr(auth, "_cap", lambda cap: None)
    monkeypatch.setattr(service, "subscribe_activity", lambda callback: False)
    svc = service.RemoteService()
    monkeypatch.setattr(svc.auth, "data_dir", lambda: tmp_path)
    assert svc.start(port=0)[0]
    port = svc.port
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        client.request("GET", "/api/pairing")
        assert json.load(client.getresponse())["mode"] == "once"
        old_socket = client.sock
        assert old_socket is not None
        svc.stop()
        assert svc.start(port=port)[0]
        old_socket.settimeout(0.6)
        assert old_socket.recv(1) == b""
        with urlopen(f"http://127.0.0.1:{port}/api/pairing", timeout=2) as res:
            assert json.load(res)["ok"]
    finally:
        client.close()
        svc.stop()


def test_tunnel_probe_uses_system_proxy_without_credentials_or_redirect(monkeypatch):
    from unittest.mock import MagicMock

    tunnel = importlib.import_module(_CORE + ".probe")
    req = tunnel.request
    monkeypatch.setattr(req, "getproxies", lambda: {"no": "localhost"})
    monkeypatch.setattr(req, "getproxies_macosx_sysconf", lambda: {"https": "http://localhost:9000"}, raising=False)
    proxy = MagicMock()
    monkeypatch.setattr(req, "ProxyHandler", proxy)
    build = MagicMock()
    monkeypatch.setattr(req, "build_opener", build)
    response = build.return_value.open.return_value.__enter__.return_value
    response.status = 200
    response.read.return_value = b'{"instance":"local-test"}'
    base = "https://mobile-test.example.ts.net/"
    assert tunnel._reachable(base, "local-test")
    assert proxy.call_args.args[0]["https"] == "http://localhost:9000"
    probe = build.return_value.open.call_args.args[0]
    assert probe.full_url == base + "api/pairing"
    assert not probe.has_header("Authorization")
    assert build.call_args.args[1].redirect_request(None, None, 302, "", {}, "https://example.org") is None
    assert not tunnel._reachable(base, "other")
    response.status = 302
    assert not tunnel._reachable(base, "local-test")
    assert not tunnel._reachable("https://example.org/", "local-test")


def test_public_probe_checks_alternate_ingress_but_skips_local_addresses(monkeypatch):
    from unittest.mock import MagicMock

    probe = importlib.import_module(_CORE + ".probe")
    base = "https://mobile-test.example.ts.net:8443/"
    opener = MagicMock()
    monkeypatch.setattr(probe, "_opener", lambda: opener)
    monkeypatch.setattr(probe, "_reachable", lambda *a: False)
    response = opener.open.return_value.__enter__.return_value
    response.read.return_value = json.dumps(
        {
            "Answer": [
                {"type": 1, "data": a}
                for a in ("127.0.0.1", "100.64.0.3", "192.168.3.8", "8.8.8.8", "8.8.4.4", "8.8.4.4")
            ]
        }
    ).encode()
    endpoints = []
    barrier = threading.Barrier(2)

    def connect(target, timeout):
        endpoints.append(target)
        barrier.wait(1)
        if target[0] == "8.8.8.8":
            raise TimeoutError
        return target

    monkeypatch.setattr(probe.socket, "create_connection", connect)
    monkeypatch.setattr(probe, "_check_socket", lambda sock, url, instance: url == base and instance == "expected")
    assert not probe.public_probe("https://example.org/", "expected")[0]
    opener.open.assert_not_called()
    assert probe.public_probe(base, "expected")[0]
    assert sorted(endpoints) == [("8.8.4.4", 8443), ("8.8.8.8", 8443)]
    assert not probe.public_probe(base, "other")[0]


def test_tunnel_timeout_stops_unverified_process_and_preserves_ready(monkeypatch):
    import time

    ready = threading.Event()
    tunnel, routes, client = route_fixture(monkeypatch, ready.set)
    monkeypatch.setattr(tunnel, "_START_TIMEOUT", 0.05)
    release = threading.Event()
    closed = threading.Event()
    client.close.side_effect = closed.set
    monkeypatch.setattr(tunnel, "public_probe", lambda *args: (release.wait(3), ""))
    routes.start(8766, "funnel")
    deadline = time.monotonic() + 2
    while routes.snapshot()[0] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert closed.wait(1) and "超时" in routes.snapshot()[2] and not ready.is_set()
    release.set()
    client.close.assert_called_once()
    client.close.reset_mock()
    monkeypatch.setattr(tunnel, "public_probe", lambda *args: (True, ""))
    routes.start(8766, "funnel")
    assert ready.wait(1)
    time.sleep(0.1)
    assert routes.snapshot()[:2] == (True, "https://mobile-test.example.ts.net/")
    client.close.assert_not_called()
    routes.stop()


def test_fixed_wifi_start_creates_only_one_lan_invitation(monkeypatch, tmp_path):
    import secrets

    svc = service.RemoteService()
    monkeypatch.setattr(svc.auth, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(auth, "_cap", lambda cap: None)
    monkeypatch.setattr(service, "subscribe_activity", lambda callback: False)
    svc.auth.set_fixed_code(f"{secrets.randbelow(1000000):06d}")
    try:
        assert svc.start(port=0, lan=True)[0]
        invitation, ttl = svc.auth.current_invite()
        assert len(invitation) == 6 and 0 < ttl <= auth.PAIR_CODE_TTL
        assert not svc.auth.pair(invitation)
        assert svc.auth.pair(invitation, lan=True)
        assert not svc.auth.current_invite()[0]
        assert svc.auth.pairing_mode() == "fixed"
    finally:
        svc.dispose()


def test_parallel_session_streams_and_selection(remote, monkeypatch):
    current = dict(window_id="w", session_id="a", project="项目")
    streams = {"a": "第一段", "b": "第二段"}
    actions = []

    def read(w, sid, runtime_only=False):
        if runtime_only:
            return dict(session_id=sid, running=sid in streams, request_id="run-" + sid, text=streams.get(sid, ""))
        return dict(session_id=sid, messages=[dict(role="user", content=sid)])

    caps = {
        "window.current": lambda: current,
        "conversation.activity": {
            "sessions": lambda: [current],
            "states": lambda: {"a": "streaming", "b": "streaming", "other-client": "streaming"},
        },
        "session.list": lambda **kw: [dict(session_id=k, config_id="p", model="chat") for k in streams],
        "session.read": read,
        "session.thread": {"start": lambda wid, **kw: dict(window_id=wid, session_id="c")},
        "session.new": lambda *a, **kw: pytest.fail("新建不能走交接队列"),
        "stream.subscribe": lambda *a: None,
        "session.interrupt": lambda **kw: actions.append(kw) or True,
        "model.set": lambda **kw: actions.append(kw) or dict(ok=True, model=kw["model"]),
        "provider.list": lambda: [dict(id="p")],
        "model.enumerate": lambda p: [dict(name="chat"), dict(name="next")],
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    svc, request = remote
    for sid in ("a", "b"):
        data = request("/api/state?view=chat&session_id=" + sid)
        assert data["live"] and data["session_id"] == sid and data["active_session_id"] == "a"
        assert {r["session_id"] for r in data["windows"]} == {"a", "b"}
    streams["a"] += "更新"
    svc._sample(svc.live, svc.live.targets())
    for sid, text in streams.items():
        assert request("/api/live?session_id=" + sid)["text"] == text
    target = dict(window_id="w", session_id="b")
    assert request("/api/models?window_id=w&session_id=b")["current"] == "chat"
    assert request("/api/model", dict(target, provider="p", model="next"))["ok"]
    assert request("/api/interrupt", dict(target, request_id="run-b"))["ok"]
    assert actions == [
        dict(target, config_id="p", model="next"),
        dict(window_id="w", expected_session_id="b", request_id="run-b"),
    ]
    assert request("/api/send-new", dict(target, text="首条消息"))["session_id"] == "c"
    assert current["session_id"] == "a"
    assert request("/api/model", dict(target, session_id="a", provider="p", model="chat"))["ok"]
    assert request("/api/interrupt", dict(target, session_id="a", request_id="run-a"))["ok"]
    assert not request("/api/send-new", dict(target, session_id="stale", text="首条消息"))["ok"]


def test_chat_pages_ignore_tools_and_keep_work_accessible(remote, monkeypatch):
    rows = [dict(role="user", content=str(i)) for i in range(61)]
    rows.append(dict(role="assistant", content="先核对", tool_calls=[dict(name="edit", arguments="参数")]))
    rows.extend([dict(role="tool", content="大段输出")] * 90)
    rows.extend(
        [dict(role="assistant", content="", tool_calls=[dict(name="read")]), dict(role="assistant", content="最终正文")]
    )
    caps = {
        "conversation.activity": {"sessions": lambda: [dict(window_id="w", session_id="a")]},
        "session.read": lambda w, sid: dict(session_id=sid, messages=rows),
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    request = remote[1]
    snap = request("/api/state?view=chat")["snapshot"]
    assert snap["total"] == 63 and snap["offset"] == 3
    assert [m["content"] for m in snap["messages"][-3:]] == ["60", "先核对", "最终正文"]
    assert "大段输出" not in str(snap) and "参数" not in str(snap)
    path = "/api/messages?window_id=w&session_id=a&before="
    assert [m["index"] for m in request(path + "3&view=chat")["messages"]] == [0, 1, 2]
    assert "大段输出" in str(request("/api/messages?window_id=w&session_id=a&view=work"))


def test_new_chat_only_needs_body_stream(remote):
    hub = remote[0].hub
    chat = hub.subscribe(chat=True)
    assert not hub.needs_messages()
    legacy = hub.subscribe()
    assert hub.needs_messages()
    hub.unsubscribe(legacy)
    assert not hub.needs_messages()
    hub.unsubscribe(chat)
    assert hub.subscriber_count() == 0


def test_chat_text_excludes_embedded_tool_and_reasoning_blocks():
    content = [
        {"type": "text", "text": "开头"},
        {"type": "tool_result", "content": "调用结果"},
        {"type": "reasoning", "text": "内部过程"},
        {"type": "output_text", "text": "结尾"},
    ]
    assert bridge._chat_text(content) == "开头\n结尾"


def test_sidebar_uses_host_projection_and_never_activates_on_select(remote, monkeypatch):
    _, request = remote
    calls = []
    data = {
        "rows": [dict(id="b", title="固定", pinned=True, project="demo")],
        "preferences": {"sectionOrder": ["projects", "pins"], "aliases": {"demo": "演示"}},
        "projects": ["demo"],
    }
    caps = {
        "service.history-manager:history": lambda op: calls.append(op) or data,
        "conversation.activity": {"sessions": lambda: [dict(window_id="w", session_id="a")]},
        "session.list": lambda **kw: [dict(session_id="b")],
        "session.focus": lambda wid, sid: calls.append((wid, sid)) or True,
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    assert request("/api/sidebar") == {"ok": True, **data}
    target = dict(window_id="w", session_id="b")
    assert request("/api/session/select", target)["ok"]
    assert not request("/api/session/focus", dict(target, window_id="stale"))["ok"]
    assert calls == ["sidebar_data"]
    assert request("/api/session/focus", target)["ok"]
    assert calls[-1] == ("w", "b")


def test_browser_file_round_trip_and_stale_edit(remote, tmp_path):
    svc, request = remote
    roots = request("/api/files/list", {})["items"]
    folder = tmp_path.resolve() / "收发箱"
    assert roots == [dict(name="收发箱", path=str(folder), dir=True, write=True)]
    original = b"\xef\xbb\xbfhello\r\nworld\r\n"
    name = "分析 报告.txt"
    path = folder / name
    assert request("/api/files/upload", upload=(folder, name, original))["ok"]
    assert not request("/api/files/upload", upload=(folder, name, b"lost"))["ok"]
    listing = request("/api/files/list", {"path": str(folder)})
    assert listing["write"] and listing["items"][0]["name"] == name
    target = {"path": str(path)}
    preview = request("/api/files/preview", target)
    assert preview["text"] == "hello\r\nworld\r\n"
    change = {**target, "revision": preview["revision"], "text": "已修改\n"}
    assert request("/api/files/save", change)["ok"]
    assert not request("/api/files/save", change)["ok"]
    status, headers, raw = request("/api/files/download", target, binary=True)
    assert status == 200 and quote(name) in headers["Content-Disposition"]
    assert raw == path.read_bytes() == "已修改\r\n".encode("utf-8-sig")
    assert headers["Cache-Control"] == "no-store"
    svc.auth.revoke_all()
    for action in ("list", "download", "preview", "save"):
        assert request("/api/files/" + action, target, binary=True)[0] == 401
    assert not request("/api/files/upload", upload=(folder, "new", original))["ok"]


def test_desktop_share_permissions_and_project_download(remote, monkeypatch, tmp_path):
    svc, request = remote
    project = tmp_path.resolve() / "workspace"
    project.mkdir()
    data = project / ".drifox" / "plugin_data" / "mobile-remote"
    data.mkdir(parents=True)
    monkeypatch.setattr(svc.auth, "data_dir", lambda: data)
    monkeypatch.setattr(bridge, "_cap", {"project.read": {"root_dirs": lambda names: {names[0]: str(project)}}}.get)
    config = {"file_roots": [{"path": str(project), "write": False}]}
    monkeypatch.setattr(svc, "config", lambda: config)
    sub = project / "输出"
    sub.mkdir()
    target = sub / "报表.xlsx"
    target.write_bytes(b"PK\x03\x04")
    body = {"path": "输出/报表.xlsx", "project": "季度计划"}
    assert request("/api/files/download", body, binary=True)[2] == target.read_bytes()
    assert not request("/api/files/preview", {"path": str(target)})["ok"]
    listing = request("/api/files/list", {"path": str(sub)})
    assert not listing["write"] and listing["crumbs"][-1]["name"] == "输出"
    assert not request("/api/files/upload", upload=(sub, "draft.md", b"work"))["ok"]
    assert not request("/api/files/save", {"path": str(target), "text": "lost"})["ok"]
    config["file_roots"][0]["write"] = True
    assert request("/api/files/upload", upload=(sub, "draft.md", b"work"))["ok"]
    config["file_roots"].clear()
    assert request("/api/files/download", body, binary=True)[0] == 403


def test_browser_files_hidden_and_unshared_paths(remote, tmp_path):
    _, request = remote
    folder = Path(request("/api/files/list", {})["items"][0]["path"])
    hidden = folder / ".env"
    hidden.write_bytes(b"private")
    other = tmp_path.resolve() / "private.txt"
    other.write_bytes(b"outside")
    for path in (hidden, other, folder / ".." / other.name):
        assert request("/api/files/download", {"path": str(path)}, binary=True)[0] == 403
    for name in (".env", "../private.txt", "a/b", "a\\b", "foo:bar", "CON.txt"):
        assert not request("/api/files/upload", upload=(folder, name, b"overwrite"))["ok"]
    assert request("/api/files/list", {"path": str(folder)})["items"] == []
    assert other.read_bytes() == b"outside"
    try:
        (folder / "link").symlink_to(other)
        (folder / "nested").symlink_to(other.parent, target_is_directory=True)
    except OSError:
        pytest.skip("当前平台无法创建测试链接")
    for path in (folder / "link", folder / "nested" / other.name):
        assert request("/api/files/download", {"path": str(path)}, binary=True)[0] == 403
    assert not request("/api/files/upload", upload=(folder / "nested", "new", b"none"))["ok"]
    assert not (other.parent / "new").exists()


def test_browser_file_preview_formats_and_limits(remote, monkeypatch):
    _, request = remote
    files = importlib.import_module(_CORE + ".files")
    folder = Path(request("/api/files/list", {})["items"][0]["path"])
    monkeypatch.setattr(files, "UPLOAD_LIMIT", 4)
    assert not request("/api/files/upload", upload=(folder, "big", b"12345"))["ok"]
    assert not (folder / "big").exists()
    for name, mime in (("曲目.mp3", "audio/mpeg"), ("封面.png", "image/png"), ("合同.pdf", "application/pdf")):
        target = folder / name
        target.write_bytes(b"content")
        status, headers, raw = request("/api/files/preview", {"path": str(target)}, binary=True)
        assert status == 200 and headers["Content-Type"] == mime and raw == b"content"
    monkeypatch.setattr(files, "TEXT_LIMIT", 4)
    target = folder / "big.txt"
    target.write_bytes(b"12345")
    assert not request("/api/files/preview", {"path": str(target)})["ok"]
    assert request("/api/files/download", {"path": str(target)}, binary=True)[2] == b"12345"


@pytest.mark.parametrize("first", [TimeoutError(), {"messages": []}], ids=["timeout", "empty"])
def test_final_message_retries_transient_snapshot_failure(monkeypatch, first):
    from unittest.mock import Mock

    svc = service.RemoteService()
    svc._dirty_final.add("sid")
    svc.hub = Mock()
    svc.hub.subscriber_count.return_value = 1
    svc.hub.needs_messages.return_value = True
    monkeypatch.setattr(service, "list_windows", lambda: [])
    monkeypatch.setattr(service, "active_window_id", lambda: "win")
    snap = {"session_id": "sid", "messages": [{"text": "已完成"}]}
    monkeypatch.setattr(service, "read_snapshot", Mock(side_effect=[first, snap]))
    stop = Mock()
    stop.is_set.side_effect = [False, False, False, True]
    svc._watch_loop(stop)
    messages = [c.args[0]["message"] for c in svc.hub.publish.call_args_list if c.args[0]["type"] == "message"]
    assert messages == snap["messages"]
    assert not svc._dirty_final


def test_mobile_one_busy_stream_does_not_block_completed_session(monkeypatch):
    from unittest.mock import Mock

    svc = service.RemoteService()
    svc.hub = Mock()
    svc.hub.subscriber_count.return_value = 1
    svc.hub.needs_messages.return_value = True
    svc._streaming["busy"] = service.time.time()
    svc._dirty_final.add("done")
    monkeypatch.setattr(service, "list_windows", lambda: [])
    monkeypatch.setattr(service, "active_window_id", lambda: "win")

    def snapshot(window, count, offset, sid):
        if sid == "busy":
            raise TimeoutError
        return {"session_id": sid, "messages": [{"text": "已完成"}]}

    monkeypatch.setattr(service, "read_snapshot", snapshot)
    stop = Mock()
    stop.is_set.side_effect = [False, True]
    svc._watch_loop(stop)
    assert not svc._dirty_final
    assert any(c.args[0].get("session_id") == "done" for c in svc.hub.publish.call_args_list)


def test_missing_final_snapshot_stops_polling_and_requests_refresh(monkeypatch):
    from unittest.mock import Mock

    svc = service.RemoteService()
    svc.hub = Mock()
    svc.hub.subscriber_count.return_value = 1
    svc.hub.needs_messages.return_value = True
    svc._dirty_final.add("gone")
    monkeypatch.setattr(service, "list_windows", lambda: [])
    monkeypatch.setattr(service, "active_window_id", lambda: "win")
    read = Mock(return_value={"messages": []})
    monkeypatch.setattr(service, "read_snapshot", read)
    stop = Mock()
    stop.is_set.side_effect = [False] * 10 + [True]
    svc._watch_loop(stop)
    assert 1 < read.call_count < 10 and not svc._dirty_final
    svc.hub.publish.assert_any_call({"type": "changed", "session_id": "gone"})

def test_compact_chat_page_uses_single_owned_capability_and_matches_legacy(remote, monkeypatch):
    from types import SimpleNamespace
    from plugins.session_backend.capabilities import ui_core
    rows = [
        {"role":"user", "content":"问答"},
        {"role":"assistant", "content":[{"type":"reasoning","text":"private"}, {"type":"text","text":"答复"}]},
        {"role":"tool", "content":"tool_payload" * 1000},
        {"role":"user", "content":"auto", "_hook_event":"PreToolUse"},
        {"role":"user", "content":"file", "_input_attachments":["/tmp/example.txt"], "_raw_input_text":"看文件"},
        {"role":"assistant", "content":"最后🎉"},
    ] * 30
    session = SimpleNamespace(session_id="a", name="A", messages=rows, _messages_version=1)
    backend = SimpleNamespace(_session_by_id=lambda sid: session if sid=="a" else None, owns_session=lambda sid:sid=="a")
    host = SimpleNamespace(backend=backend)
    monkeypatch.setattr(ui_core, "_resolve_window_by_id", lambda wid: host if wid=="w" else None)
    read = ui_core._session_read(host)
    def legacy(wid, sid, *, runtime_only=False, version_only=False):
        if runtime_only:
            return {}
        return read(wid,sid,version_only=version_only)
    caps = {"session.read":legacy, "conversation.activity":{"sessions":lambda:[dict(window_id="w",session_id="a")]}}
    monkeypatch.setattr(bridge,"_cap",caps.get)
    fallback = bridge.snapshot("w",60,None,"a",chat=True)
    fallback_older = bridge.snapshot("w",60,60,"a",chat=True)
    calls=[]
    def modern(wid,sid,**kwargs):
        calls.append(kwargs)
        if kwargs.get("runtime_only"):
            return {}
        return read(wid,sid,**kwargs)
    caps["session.read"]=modern
    _,request=remote
    snap=request("/api/state?view=chat&session_id=a")["snapshot"]
    assert snap["chat_page"] and "tool_payload" not in str(snap) and "private" not in str(snap)
    assert (snap["total"],snap["offset"],snap["messages"]) == (fallback["total"],fallback["offset"],fallback["messages"])
    assert sum("chat_tail" in kw for kw in calls) == 1
    assert not any(kw.get("version_only") for kw in calls)
    version=snap["message_version"]
    assert request("/api/state?view=chat&session_id=a&message_version="+quote(version))["snapshot"]["messages_unchanged"]
    older=request("/api/messages?window_id=w&session_id=a&view=chat&before=60")
    assert older["messages"]==fallback_older["messages"]
    session._messages_version+=1
    assert not request("/api/state?view=chat&session_id=a&message_version="+quote(version))["snapshot"].get("messages_unchanged")
    assert not read("w","foreign",chat_tail=60).get("session_id")
    assert not read("w","a",chat_tail=121)
    assert not read("w","a",chat_tail=60,chat_before=-1)


def test_other_running_sessions_only_request_runtime_metadata(monkeypatch):
    reads=[]
    def read(w,s,**kw):
        reads.append((s,kw))
        return {"session_id":s,"running":True,"request_id":"req","text":"x"*20000,"pending_chars":9}
    monkeypatch.setattr(bridge,"_cap",{"session.read":read,"stream.subscribe":lambda:None}.get)
    def row(s):
        return {"window_id":"w","session_id":s,"state":"streaming","permission_id":"","question_id":""}
    bridge.runtime_states([row("a"),row("b")],"a")
    assert reads==[("a",{"runtime_only":True}),("b",{"runtime_only":True,"runtime_text":False})]


def test_public_web_assets_negotiate_gzip_without_compressing_api(remote):
    import gzip
    svc,_=remote
    server=build_server("127.0.0.1",0,svc)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    client=build_opener(ProxyHandler({}))
    try:
        url=f"http://127.0.0.1:{server.server_port}"
        with client.open(Request(url+"/chat.js",headers={"Accept-Encoding":"gzip"})) as response:
            packed=response.read()
            assert response.headers["Content-Encoding"]=="gzip"
            assert response.headers["Vary"]=="Accept-Encoding"
        with client.open(Request(url+"/chat.js",headers={"Accept-Encoding":"gzip;q=0, *;q=1"})) as response:
            plain=response.read()
            assert not response.headers.get("Content-Encoding")
        assert gzip.decompress(packed)==plain and len(packed)<len(plain)/2
        with client.open(Request(url+"/api/pairing",headers={"Accept-Encoding":"gzip"})) as response:
            assert not response.headers.get("Content-Encoding")
    finally:
        server.shutdown();server.server_close();thread.join()


def test_live_sse_delivers_multiple_deltas_in_one_authenticated_request(remote):
    svc,_ = remote
    svc.live.track("a")
    svc.live.update("a", "run", "你好🎉")
    server = build_server("127.0.0.1", 0, svc)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = build_opener(ProxyHandler({}))
    device = svc.auth.pair(svc.auth.pair_code(renew=True))
    url = f"http://127.0.0.1:{server.server_port}/api/live?session_id=a&stream=1"
    def get_part(res):
        while True:
            line = res.readline()
            if not line:
                return None
            if line.startswith(b"data: "):
                return json.loads(line[6:])
    try:
        with client.open(Request(url,headers={"Authorization":"Bearer "+device["token"]}),timeout=3) as res:
            assert res.headers["Content-Type"].startswith("text/event-stream")
            first=get_part(res)
            assert first["text"]=="你好🎉" and first["offset"]==3
            svc.live.update("a","run","你好🎉后文")
            second=get_part(res)
            assert second["append"] and second["text"]=="后文" and second["offset"]==5
            assert second["cursor"]==first["cursor"]
            svc.live.update("a","run","改写")
            third=get_part(res)
            assert third["text"]=="改写" and not third["append"] and third["cursor"]!=first["cursor"]
            svc.live.update("a","","")
            assert not get_part(res)["running"]
            assert get_part(res) is None
    finally:
        server.shutdown();server.server_close();thread.join()


def test_current_project_auto_read_only_from_owned_session(remote, monkeypatch, tmp_path):
    svc,request=remote
    data = tmp_path / "remote-data"
    data.mkdir()
    monkeypatch.setattr(svc.auth, "data_dir", lambda: data)
    projects={name:tmp_path.resolve()/name for name in ("project-a","project-b","extra")}
    for name,path in projects.items():
        path.mkdir()
        (path/"report.txt").write_text(name)
    (projects["project-a"]/".env").write_text("hidden")
    caps={
        "conversation.activity":{"sessions":lambda:[dict(window_id="w",session_id="a")]},
        "session.list":lambda **kw:[dict(session_id="a",project="A",config_id="p"),
                                    dict(session_id="b",project="B",config_id="p"),
                                    dict(session_id="none",project="",config_id="p")],
        "project.read":{"root_dirs":lambda names:{name:str(projects["project-"+name.lower()]) for name in names if name in ("A","B")}},
    }
    monkeypatch.setattr(bridge,"_cap",caps.get)
    config={"file_roots":[{"path":str(projects["extra"]),"write":True}]}
    monkeypatch.setattr(svc,"config",lambda:config)
    a={"window_id":"w","session_id":"a"}
    b={"window_id":"w","session_id":"b"}
    pa,pb=(str(projects[k]/"report.txt") for k in ("project-a","project-b"))
    rows=request("/api/files/list",a)["items"]
    assert any(r.get("project") and r["path"]==str(projects["project-a"]) and not r["write"] for r in rows)
    assert not any(r["path"]==str(projects["project-b"]) for r in rows)
    assert any(r["path"]==str(projects["extra"]) and r["write"] for r in rows)
    assert request("/api/files/download",{**a,"path":"report.txt","project":"B"},binary=True)[2]==b"project-a"
    assert request("/api/files/download",{**a,"path":pb},binary=True)[0]==403
    assert request("/api/files/download",{**b,"path":pb},binary=True)[2]==b"project-b"
    assert request("/api/files/download",{"window_id":"wrong","session_id":"a","path":pa},binary=True)[0]==403
    assert request("/api/files/download",{"path":pa,"project":"A"},binary=True)[0]==403
    assert request("/api/files/download",{**a,"path":str(projects["project-a"]/".env")},binary=True)[0]==403
    assert not request("/api/files/save",{**a,"path":pa,"text":"change"})["ok"]
    assert not request("/api/files/upload",upload=(projects["project-a"],"draft.md",b"work"))["ok"]
    assert request("/api/files/upload",upload=(projects["extra"],"draft.md",b"work"))["ok"]
    config["file_roots"].append({"path":str(projects["project-a"]),"write":True})
    preview=request("/api/files/preview",{**a,"path":pa})
    assert request("/api/files/save",{**a,"path":pa,"text":"new","revision":preview["revision"]})["ok"]
    assert projects["project-a"].joinpath("report.txt").read_text()=="new"
    no_project=request("/api/files/list",{"window_id":"w","session_id":"none"})["items"]
    assert not any(r.get("project") for r in no_project)

def test_live_sse_stops_after_revoking_paired_device(remote):
    svc,_=remote
    svc.live.track("a")
    svc.live.update("a","run","first")
    server=build_server("127.0.0.1",0,svc)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    client=build_opener(ProxyHandler({}))
    device=svc.auth.pair(svc.auth.pair_code(renew=True))
    try:
        with client.open(Request(f"http://127.0.0.1:{server.server_port}/api/live?session_id=a&stream=1",
                                 headers={"Authorization":"Bearer "+device["token"]}),timeout=3) as res:
            assert json.loads(res.readline()[6:])["text"]=="first"
            assert res.readline()==b"\n"
            svc.auth.revoke(device["device_id"])
            svc.live.update("a","run","first private")
            assert not res.read()
    finally:
        server.shutdown();server.server_close();thread.join()


def test_model_picker_prefers_one_directory_call(remote, monkeypatch):
    calls = []
    row = {"window_id": "w", "session_id": "s", "config_id": "p", "model": "m"}

    def directory(provider, **kwargs):
        calls.append((provider, kwargs))
        return {
            "providers": [{"id": "p", "display_name": "Provider"}, {"id": "img", "capability_type": "image_generation"}],
            "models": [{"name": "m"}],
            "catalog": {"p": [{"name": "m", "is_current": True}], "img": [{"name": "image"}]},
        }

    caps = {
        "conversation.activity": {"sessions": lambda: [row]},
        "model.directory": directory,
        "provider.list": lambda: pytest.fail("legacy provider list"),
        "model.enumerate": lambda p: pytest.fail("legacy per-provider enumeration"),
        "model.set": lambda **kw: {"ok": True, **kw},
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    monkeypatch.setattr(bridge, "current_window", lambda: row)
    result = bridge.model_choices("w", "s", "", catalog=True)
    assert result["ok"] and result["current"] == "m"
    assert result["providers"] == [{"id": "p", "label": "Provider", "models": ["m"]}]
    assert calls == [("", {"catalog": True, "names_only": True})]


def test_library_projection_preferred(monkeypatch):
    caps = {
        "session.history": {
            "page": lambda **kwargs: {"sessions": [{"session_id": "x"}], "more": True},
            "project_map": lambda ids: {"x": "p"},
            "list": lambda *args: pytest.fail("whole history must not be sent"),
        },
        "project.read": {
            "directory": lambda names: {"p": {"root_dir": "/durable"}},
            "root_dirs": lambda names: pytest.fail("desktop temporary directory must not be shared"),
        },
    }
    monkeypatch.setattr(bridge, "_cap", caps.get)
    assert bridge.history_page("p", "", 0) == {"sessions": [{"session_id": "x"}], "more": True}
    assert bridge.history_projects({"x"}) == {"x": "p"}
    assert bridge.project_folder("p") == "/durable"
