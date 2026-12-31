"""独立临时桌面。测试流量只进入本机回环服务，不读取用户模型。"""

import json
import runpy
import shutil
import threading
from pathlib import Path

import pytest

from tools.eol_guard import write_text_keep_eol as write

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "plugins/system-skills/skills/plugin-creator/scripts"
pytestmark = pytest.mark.ui


def _plugin(dest, fixture, caps):
    (dest / "ui").mkdir(parents=True)
    (dest / ".drifox-plugin").mkdir()
    write(
        dest / ".drifox-plugin/plugin.json",
        json.dumps(dict(name=dest.name, version="1.0.0", api_version=2, components=dict(ui=True), capabilities=caps)),
    )
    shutil.copy2(ROOT / "tests/ui/fixtures" / fixture, dest / "ui/__init__.py")


def test_current_while_streaming(tmp_path):
    module = runpy.run_path(str(SCRIPTS / "frontend_trial.py"))
    _plugin(tmp_path / "plugins" / "bridge-probe", "active_session_probe.py", ["session.active"])
    with module["_Server"](("127.0.0.1", 0), module["_Reply"]) as server:
        server.case = dict(text="临时会话消息", expect="测试回复1234", wait=8)
        server.received = False
        provider = dict(
            provider="openai",
            provider_name="openai",
            模型名称="loopback",
            API_URL=f"http://127.0.0.1:{server.server_port}/v1",
            API_KEY="local",
            认证方式="bearer",
        )
        module["_save"](tmp_path / "case.json", server.case)
        module["_save"](
            tmp_path / "app.config",
            {
                "General": {"UseSystemKeyring": False, "SecretMode": "none", "AutoCheckUpdate": False},
                "LLM": {"SelectedModel": "local", "SavedProviders": {"local": provider}},
            },
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = module["desktop"](tmp_path, ROOT, 36)
        finally:
            server.shutdown()
            thread.join(2)
        assert server.received
        assert result["unchanged"] and result["same_session"] and result["events"] > 0 and result["running"]


def test_generate_run_repair_and_restore(tmp_path, monkeypatch):
    from drifox_zero import sdk

    monkeypatch.setattr(sdk, "get_app_data_dir", lambda: tmp_path)
    run = runpy.run_path(str(ROOT / "plugins/system-skills/tools/plugin_workspace.py"))["_workspace"]
    draft = tmp_path / "plugin-drafts/demo-view"
    _plugin(
        draft,
        "frontend_probe.py",
        ["ui.slots", "session.active", "session.command", "session.state", "session.events", "service.desktop-studio:layout"],
    )
    entry = draft / "ui/__init__.py"
    original = entry.read_bytes()
    args = {"name": draft.name, "ui": "frontend"}
    report = run(
        "trial",
        **args,
        image=True,
        steps=[
            dict(action="type", target="prompt", text="未发草稿"),
            dict(action="contains", target="prompt", text="未发草稿"),
        ],
    )
    assert report.success, report.error
    assert "same_session" in report.data["steps"] and report.image_data["mime"] == "image/png"
    passed = Path(report.data["folder"])
    assert (passed / "wide.png").is_file() and (passed / "narrow.png").is_file()
    failed = run("trial", **args, image=True, steps=[dict(action="contains", target="prompt", text="未显示")])
    assert not failed.success and "未显示" in failed.error
    assert failed.image_data["mime"] == "image/png" and (Path(failed.data["folder"]) / "failure.png").is_file()
    assert json.loads((passed.parent / "passed.json").read_bytes())["revision"] == report.data["revision"]
    write(entry, entry.read_text().replace("super().__init__(parent)", "raise RuntimeError('preview-broken')"))
    result = run("trial", **args)
    assert not result.success and "preview-broken" in result.error
    write(
        entry,
        original.decode().replace(
            "super().__init__(parent)", "from PyQt5.QtCore import Qt\n        Qt.WA_TransparentForMouseEvent"
        ),
    )
    result = run("trial", **args)
    assert not result.success and "WA_TransparentForMouseEvents" in result.error
    assert not (tmp_path / "plugins").exists() and entry.read_bytes() != original
    assert run("restore", **args).success and entry.read_bytes() == original
    assert list(passed.parent.glob("rejected-*/ui/__init__.py"))
    write(passed / "source" / draft.name / "ui/__init__.py", "tampered")
    assert not run("restore", **args).success
    assert entry.read_bytes() == original


def test_preview_diagnostics(qapp):
    from PyQt5.QtWidgets import QLabel, QPushButton, QWidget

    driver = runpy.run_path(str(SCRIPTS / "frontend_driver.py"))
    host = QWidget()
    host.resize(380, 200)
    send = QPushButton(host)
    send.setObjectName("frontSend")
    send.setGeometry(10, 10, 150, 40)
    cover = QWidget(host)
    cover.setObjectName("sky")
    cover.setGeometry(send.geometry())
    host.show()
    try:
        with pytest.raises(ValueError, match="frontSend.*sky"):
            driver["_click"](host, send)

        area = QWidget(host)
        area.setGeometry(170, 0, 180, 40)
        canvas = QWidget(area)
        canvas.setGeometry(0, 0, 180, 128)
        canvas.setObjectName("scene")
        area.show()
        with pytest.raises(ValueError, match="scene.*父控件裁切.*180×40"):
            driver["_click"](host, canvas)

        class ShortLabel(QLabel):
            def heightForWidth(self, a0):
                return 16

        label = ShortLabel("长文字测试" * 10, host)
        label.setGeometry(12, 72, 92, max(label.fontMetrics().height(), 19))
        label.setWordWrap(True)
        label.show()
        with pytest.raises(ValueError, match="换行需要"):
            driver["_bubble"](host, label.text())
    finally:
        host.close()
        host.deleteLater()


def test_multi_design_choice_and_rollback(tmp_path, monkeypatch):
    from drifox_zero import sdk

    monkeypatch.setattr(sdk, "get_app_data_dir", lambda: tmp_path)
    run = runpy.run_path(str(ROOT / "plugins/system-skills/tools/plugin_workspace.py"))["_workspace"]
    draft = tmp_path / "plugin-drafts/demo-view"
    _plugin(
        draft,
        "frontend_probe.py",
        ["ui.slots", "session.active", "session.command", "session.state", "session.events", "service.desktop-studio:layout"],
    )
    entry = draft / "ui/__init__.py"
    write(
        entry,
        entry.read_text().replace(
            "self.api = api",
            """self.api = api
        self.setStyleSheet("background: " + api.design["paper"] + ";color:#284883;")""",
        ),
    )
    write(
        entry,
        entry.read_text().replace(
            "control.clicked.connect(fn)", "control.setFixedHeight(38); control.clicked.connect(fn)"
        ),
    )
    original = entry.read_bytes()
    write(draft / "ui/designs.json", json.dumps({"light": {"paper": "#ffffff"}, "blue": {"paper": "#a1bbfd"}}))
    args = dict(name=draft.name, ui="frontend")
    write(entry, original.decode().replace("setFixedHeight(38)", "setFixedHeight(12)"))
    first = run("compare", **args)
    assert first.success and "待选版" in run("list").content
    assert "发送热区偏小" in first.data["rows"][0]["risks"]
    write(entry, original.decode())
    match = run("trial", name=draft.name)
    assert match.success, match.error
    assert match.data["baseline"]["provisional"] and match.data["baseline"]["round_id"] == match.data["round_id"]
    assert match.image_data["mime"] == "image/png"
    assert match.data["order"] == ["light", "blue", "previous"]
    a, b = match.data["rows"][:2]
    assert a["views"]["wide"]["主色"] != b["views"]["wide"]["主色"]
    assert run("review", **args).data == match.data
    assert run("review", winner="light", **args).image_data["mime"] == "image/png"
    assert all("stop_stream" in r["steps"] for r in match.data["rows"])
    options = dict(round_id=match.data["round_id"], reason="深蓝按钮在浅蓝背景上位置更突出")
    assert not run("choose", **args, winner="bad", **options).success
    assert run("choose", **args, winner="blue", **options).success
    assert "待选版" not in run("list").content
    assert not run("choose", **args, winner="light", **options).success
    active = draft / "ui/active-design.json"
    assert json.loads(active.read_bytes())["name"] == "blue"
    write(entry, "def invalid(:")
    failed = run("trial", **args)
    assert not failed.success and failed.data["rolled_back"]
    assert (Path(failed.data["rejected"]) / "ui/__init__.py").read_text() == "def invalid(:"
    assert entry.read_bytes() == original and json.loads(active.read_bytes())["name"] == "blue"
    assert not (tmp_path / "plugins").exists()

    # 选版前追加试验应继续使用刚刚通过的新代码。
    extra = original.decode() + "\n# pending changes\n"
    write(entry, extra)
    pending = run("compare", name=draft.name)
    assert pending.success and entry.read_text() == extra
    assert run("review").data["round_id"] == pending.data["round_id"]
    options["round_id"] = pending.data["round_id"]
    write(entry, extra + "# external edit\n")
    assert not run("choose", **args, winner="blue", **options).success
    assert "external edit" in entry.read_text()
    write(entry, extra)
    assert run("choose", **args, winner="previous", **options).success
    assert entry.read_bytes() == original
    assert run("review", winner="blue", **args).data["sha256"] == b["sha256"]

    # Qt 仍能完成一轮收发，但新代码缩小了发送按钮，禁止把可操作性退化的版本选为胜者。
    write(
        entry,
        original.decode().replace(
            "control.clicked.connect(fn)",
            'control.clicked.connect(fn); control.setFixedHeight(12) if title=="发送" else None',
        ),
    )
    regressed = run("compare", name=draft.name)
    assert regressed.success, regressed.error
    assert regressed.data["order"] == ["light", "blue", "previous"]
    assert all("发送热区偏小" in row["blocked"] for row in regressed.data["rows"][:2])
    assert entry.read_bytes() == original and json.loads(active.read_bytes())["name"] == "blue"
    options["round_id"] = regressed.data["round_id"]
    assert not run("choose", **args, winner="light", **options).success
    assert run("choose", **args, winner="previous", **options).success
    # 只有隔离预览进程会执行这段故障注入。原稿和通过指针必须保持一致。
    write(entry, original.decode().replace("self.api = api", "import os; os._exit(47)"))
    crashed = run("trial", **args)
    assert not crashed.success and "子进程退出 47" in crashed.error and crashed.data["rolled_back"]
    assert entry.read_bytes() == original
    assert json.loads(active.read_bytes())["name"] == "blue"
    assert not (tmp_path / "plugins").exists()


def test_canvas_motion_and_accessible_bubble(qapp):
    from PyQt5.QtWidgets import QWidget

    driver = runpy.run_path(str(SCRIPTS / "frontend_driver.py"))

    class Radar(QWidget):
        def mousePressEvent(self, a0):
            assert a0 is not None
            ev = a0
            self.start = ev.x()

        def mouseMoveEvent(self, a0):
            assert a0 is not None
            ev = a0
            if int(ev.buttons()) and ev.x() > self.start + 50:
                self.setAccessibleDescription("已移动")

        def mouseReleaseEvent(self, a0):
            ev = a0
            if self.accessibleDescription() == "已移动":
                self.setAccessibleDescription("已移动并释放")

    host = QWidget()
    host.resize(380, 200)
    child = Radar(host)
    child.setObjectName("radar")
    child.setAccessibleName("frontBubble")
    child.setGeometry(10, 10, 170, 100)
    host.show()
    try:
        driver["_click"](host, child, [0.1, 0.2, 0.85, 0.7])
        assert driver["_bubble"](host, "已移动并释放") == [170, 100]
        with pytest.raises(ValueError, match="points"):
            runpy.run_path(str(SCRIPTS / "frontend_trial.py"))["trial"](
                None, None, [{"action": "drag", "target": "radar", "points": [0, 1, 1, 1.1]}]
            )
    finally:
        host.close()
        host.deleteLater()


def test_active_picker_and_attention(monkeypatch, qapp):
    from types import SimpleNamespace
    from PyQt5.QtWidgets import QFileDialog
    from plugins.qt_frontend.capabilities import ui_core
    from plugins.qt_frontend.capabilities.active_session import active_session

    sent = []

    def send(**params):
        sent.append(params)
        win._reply_token = object()

    backend = SimpleNamespace(selected_session_id="s", session_removal_busy=lambda sid: False)
    win = SimpleNamespace(
        _is_destroyed=False,
        _current_session_id="s",
        _on_send_clicked=send,
        _is_streaming=False,
        _deferred_send_pending=False,
        backend=backend,
        _pending_permission_id="permit",
        _attachments=["draft.png"],
    )
    monkeypatch.setattr(ui_core, "_window_active", lambda host: lambda: win)
    active = active_session(None, None)
    assert active("attention", session_id="s")
    win._pending_permission_id = None
    assert not active("attention", session_id="s")
    kwargs: dict = dict(text="正文", session_id="s", with_attachments=True)
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *a: ([], ""))
    assert not active("send", **kwargs)["accepted"] and not sent
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *a: (["selected.png"], ""))
    assert active("send", **kwargs)["accepted"]
    assert win._attachments == ["draft.png"] and sent == [
        dict(user_text="正文", preserve_input=True, attachment_paths=["selected.png"])
    ]

    def switch(*a):
        win._current_session_id = "another"
        return ["stale.png"], ""

    monkeypatch.setattr(QFileDialog, "getOpenFileNames", switch)
    with pytest.raises(PermissionError):
        active("send", **kwargs)
    assert len(sent) == 1


def test_preview_timeout_is_confined(tmp_path):
    module = runpy.run_path(str(SCRIPTS / "frontend_trial.py"))
    host = tmp_path / "host"
    host.mkdir()
    write(host / "main.py", "import time\ntime.sleep(30)\n")
    with pytest.raises(ValueError, match="预览超时"):
        module["desktop"](tmp_path, host, 0.5)


def test_publish_conflicts_and_write_failures_preserve_source(tmp_path, monkeypatch):
    review = runpy.run_path(str(SCRIPTS / "frontend_review.py"))
    draft = (tmp_path / "plugin-drafts/demo-view").resolve()
    draft.mkdir(parents=True)
    file = draft / "source.py"
    write(file, "before")
    out = review["_archive"](draft)
    src = out / "rev-123456" / "source" / draft.name
    src.mkdir(parents=True)
    write(src / "source.py", "after")
    entry = dict(revision="123456", sha256=review["_digest"](src))
    publish = review["_commit"]
    expected = review["_digest"](draft)
    write(file, "parallel edit")
    with pytest.raises(ValueError, match="并行"):
        publish(draft, expected, {}, entry, reason="并行修改")
    assert file.read_text() == "parallel edit"
    expected = review["_digest"](draft)
    original = Path.replace

    def fail_pointer(self, target):
        if target == out / "passed.json":
            raise OSError("写入失败")
        return original(self, target)

    monkeypatch.setattr(Path, "replace", fail_pointer)
    with pytest.raises(OSError, match="写入失败"):
        publish(draft, expected, {}, entry, reason="提交失败")
    assert file.read_text() == "parallel edit"
    assert not (out / "passed.json").exists() and not (out / ".publishing").exists()


def test_pending_approval_returns_to_original_window(qapp):
    from collections.abc import Callable
    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.capabilities.frontend_binding import register_chat_frontend

    host = QWidget()
    active = []
    events = []

    class Registry:
        widget: QWidget
        health: Callable[[], bool]

        def __getitem__(self, key):
            assert key == "ui.slots"
            return self.slots

        def slots(self, action, *, slot, handler, **kwargs):
            assert action == "register" and slot == "command"
            self.toggle = handler

        def inject(self, needs, setup):
            assert "session.active" in needs

            def mount(action, steps, widgets, health):
                self.widget = widgets["front_view"](host, {})
                self.widget.show()
                self.health = health
                return lambda: events.append("undo")

            def session(action, **kwargs):
                if action == "open":
                    return {"session_id": "x"}
                assert action == "attention"
                return bool(active)

            return setup({"session.active": session, "service.desktop-studio:layout": mount})

    fake = Registry()
    register_chat_frontend(fake, fake, "demo", "demo", lambda parent, api: QWidget(parent), attach=True)
    try:
        fake.toggle()
        assert fake.health() and not events
        active.append("waiting for user")
        assert fake.health()
        qapp.processEvents()
        assert events == ["undo"]
    finally:
        # 在本轮挂载回调仍存活时，处理这个测试窗口及子控件的销毁信号。
        host.deleteLater()
        QCoreApplication.sendPostedEvents(host, QEvent.Type.DeferredDelete)
