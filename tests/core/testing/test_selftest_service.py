"""后台自测的宿主边界。正常单测不启动真实 Qt 子进程。"""

import json
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock

import pytest

from tools import ui_selftest as service
from tools.eol_guard import write_text_keep_eol


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "_current", None)
    monkeypatch.setattr(service.tempfile, "tempdir", str(tmp_path))
    monkeypatch.delenv("DRIFOX_SELFTEST_OUTPUT", raising=False)
    yield
    service.shutdown()


def test_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k nothing")
    monkeypatch.setenv("DRIFOX_DATA_DIR", "host")
    env = service._environment(tmp_path, tmp_path / "report")
    assert "OPENAI_API_KEY" not in env and "PYTEST_ADDOPTS" not in env
    assert env["QT_QPA_PLATFORM"] == "offscreen"
    assert env["HOME"] == env["USERPROFILE"] == str(tmp_path)
    assert Path(env["DRIFOX_DATA_DIR"]).parent == tmp_path


def test_reject_unknown_and_nested_requests(monkeypatch):
    assert service.request("status")["status"] == "idle"
    with pytest.raises(ValueError):
        service.request("start", "../anything.py")
    with pytest.raises(ValueError):
        service.request("arbitrary")
    monkeypatch.setenv("DRIFOX_SELFTEST_OUTPUT", "child")
    with pytest.raises(RuntimeError):
        service.request("start")


@pytest.mark.parametrize("timeout", [False, True])
def test_single_job_and_termination(monkeypatch, timeout):
    proc = Mock()
    proc.poll.return_value = None
    spawn = Mock(return_value=proc)
    stop = Mock()
    monkeypatch.setattr(service.subprocess, "Popen", spawn)
    monkeypatch.setattr(service, "_stop_child", stop)
    if timeout:
        monkeypatch.setattr(service, "TIMEOUT", 0)
    first = service.request("start", "settings")
    if not timeout:
        assert service.request("run", "history")["busy"]
        assert service.request("status")["directory"] == first["directory"]
        service.request("stop")
    job = service._current
    assert job
    job.thread.join(3)
    result = service.request("status")
    assert result["status"] == ("timeout" if timeout else "stopped")
    assert Path(result["report"]).is_file()
    spawn.assert_called_once()
    stop.assert_called_once_with(proc)
    assert not Path(spawn.call_args.kwargs["env"]["HOME"]).exists()


def test_report_requires_valid_evidence():
    job = service.SelfTest("draft")
    assert job.snapshot("passed")["status"] == "failed"
    path = job.folder / "draft.json"
    write_text_keep_eol(path, "{")
    assert job.snapshot("passed")["status"] == "failed"
    write_text_keep_eol(path, '{"status":"passed","ms":7}')
    assert job.snapshot("passed")["status"] == "failed"
    (job.folder / "draft.png").write_bytes(b"fixture")
    assert job.snapshot("passed")["status"] == "passed"
    write_text_keep_eol(path, json.dumps({"status": "failed", "error": "<script>"}))
    result = job.snapshot("failed")
    service._report(result)
    page = Path(result["report"]).read_text(encoding="utf-8")
    assert "&lt;script&gt;" in page and "<script>" not in page
    assert "draft.png" in page
    assert json.loads((job.folder / "report.json").read_text(encoding="utf-8")) == result


def test_registered_command(monkeypatch):
    commands = import_module("plugins.system-core.ui.command_handler")
    handlers = {}
    monkeypatch.setattr(commands.FunctionCommandHandlers, "register", handlers.__setitem__)
    monkeypatch.setattr(commands, "_active_window", lambda: None)
    monkeypatch.setattr(commands, "_show_result", Mock())
    monkeypatch.setattr(commands, "_notify", Mock())
    request = Mock(return_value={"status": "passed", "summary": "完成"})
    monkeypatch.setattr(service, "request", request)
    registry = Mock()
    commands.register_commands(None, registry)
    assert registry.register_ui_command.call_args.args[0] == "selftest"
    assert registry.register_ui_command.call_args.kwargs["owner"] == "system-core"
    command = registry.register_ui_command.call_args.args[2]
    command("history")
    request.assert_called_once_with("start", "history")
    command("")
    request.assert_called_with("start", "all")
    command("status")
    request.assert_called_with("status")
    command("stop")
    request.assert_called_with("stop")
    monkeypatch.setenv("DRIFOX_SELFTEST_OUTPUT", "child")
    commands.register_commands(None, registry)
    registry.register_ui_command.assert_called_once()
    command("history")
    assert request.call_count == 4
    commands._notify.assert_called_once()
