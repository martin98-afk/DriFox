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
        ["session.active", "session.command", "session.state", "session.events", "service.desktop-studio:layout"],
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
