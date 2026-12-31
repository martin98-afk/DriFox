"""更新进度、错误重试和临时文件发布，全程用内存响应，不联网、不启动安装器。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.foundation.utils import utils
from plugins.qt_frontend import update_checker as ui


@pytest.fixture
def checker(qtbot, monkeypatch):
    cfg = SimpleNamespace(
        patch_platform=SimpleNamespace(value="github"),
        github_repo="example/demo",
        github_token=SimpleNamespace(value=""),
        current_version="1.0",
        allow_beta_update=SimpleNamespace(value=False),
    )
    monkeypatch.setattr(ui, "base_settings", lambda: cfg)
    monkeypatch.setattr(ui.UpdateChecker, "_instance", None)
    parent = ui.QWidget()
    qtbot.addWidget(parent)
    window = ui.UpdateChecker(parent)
    monkeypatch.setattr(window, "create_errorbar", Mock())
    monkeypatch.setattr(window, "_run_installer", Mock())
    monkeypatch.setattr(window, "_run_macos_upgrade", Mock())
    monkeypatch.setattr(ui.InfoBar, "success", Mock())
    yield window


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("1.0b10", "1.0b9", 1),
        ("v1.0rc11", "1.0rc2", 1),
        ("1.0", "1.0.0", 0),
        ("1.0-beta.2", "1.0b2", 0),
        ("1.0", "1.0rc3", 1),
    ],
)
def test_release_order(a, b, expected):
    assert ui.UpdateChecker._compare_versions(None, a, b) == expected


def test_new_check_clears_obsolete_update(checker):
    seen = []
    checker.update_available_changed.connect(seen.append)
    checker._on_check_finished({"tag_name": "v2.0"})
    checker._on_check_finished({"tag_name": "v1.0"}, silent=True)
    assert checker.get_available_update() is None
    assert seen[-1] is None


def test_late_check_does_not_replace_newer_available_release(checker, monkeypatch):
    class Check(ui.QWidget):
        check_finished = ui.pyqtSignal(object)
        error = ui.pyqtSignal(str)

        def start(self):
            pass

    monkeypatch.setattr(ui, "base_resources", SimpleNamespace(AsyncUpdateChecker=Check))
    checker.check_update(silent=True)
    earlier = checker.async_checker
    checker.check_update()
    checker.async_checker.check_finished.emit({"tag_name": "v3.0"})
    earlier.check_finished.emit({"tag_name": "v2.0"})
    assert checker.get_available_update()["version"] == "3.0"


@pytest.mark.parametrize("reason", ["missing", "bad_asset", "start_failed"])
def test_failed_download_start_keeps_button_retryable(checker, monkeypatch, reason):
    monkeypatch.setattr(ui.platform, "system", lambda: "Darwin")
    asset = {"name": "demo.dmg", "browser_download_url": "https://example.invalid/update"}
    if reason == "bad_asset":
        asset.pop("browser_download_url")
    assets = [] if reason == "missing" else [asset]
    checker._on_check_finished({"tag_name": "v2.0", "assets": assets})
    fake = Mock()
    fake.start.side_effect = RuntimeError("busy")
    monkeypatch.setattr(ui, "base_resources", SimpleNamespace(DownloadThread=lambda *args: fake))
    monkeypatch.setattr(ui, "_update_proxy_service", SimpleNamespace(rewrite_url=lambda url: url))
    errors = []
    checker.download_failed.connect(errors.append)
    assert checker.download_available_update() is False
    assert checker.download_thread is None and len(errors) == 1


def test_failed_install_start_can_retry(checker, monkeypatch):
    def fail(**kw):
        raise RuntimeError("no threads")

    monkeypatch.setattr(ui, "threading", SimpleNamespace(Thread=fail))
    errors = []
    checker.download_failed.connect(errors.append)
    try:
        checker._start_macos_install()
        assert checker._install_thread is None and not checker._installer_started
        assert errors == ["no threads"]
    finally:
        checker._installer_started = False


@pytest.mark.parametrize(
    "scenario",
    [
        "partial",
        "empty",
        "exception",
        "cancel",
        "last_chunk",
        "pre_cancel",
        "interrupt",
        "bad_total",
        "size_mismatch",
        "ok",
        "compressed",
    ],
)
def test_download_publishes_only_complete_files(tmp_path, monkeypatch, scenario):
    import requests

    path = tmp_path / "demo.dmg"
    path.write_bytes(b"previous")
    monkeypatch.setattr(utils.update_proxy, "apply_to_session", lambda session: None)
    session = Mock()
    monkeypatch.setattr(requests, "Session", lambda: session)
    job = utils.DownloadThread("https://example.invalid/update", str(path), "")
    response = session.get.return_value
    response.headers = {"content-length": "4"}
    if scenario == "size_mismatch":
        job.expected_size = 20
    if scenario == "bad_total":
        response.headers = {"content-length": "2"}
    if scenario == "compressed":
        response.headers = {"content-length": "99", "content-encoding": "gzip"}

    def chunks(chunk_size):
        if scenario == "empty":
            return
        yield b"ab"
        if scenario == "partial":
            return
        if scenario == "exception":
            raise OSError("disconnected")
        if scenario == "cancel":
            job.is_canceled = True
        if scenario == "interrupt":
            job.requestInterruption()
        yield b"cd"
        if scenario == "last_chunk":
            job.is_canceled = True

    response.iter_content = chunks
    if scenario == "pre_cancel":
        job.is_canceled = True
    events = []
    values = []
    job.finished_signal.connect(lambda: events.append("success"))
    job.error_signal.connect(lambda: events.append("error"))
    job.canceled_signal.connect(lambda: events.append("cancel"))
    job.progress_signal.connect(values.append)
    job.run()
    if scenario in {"ok", "compressed"}:
        assert events == ["success"]
        assert path.read_bytes() == b"abcd"
        assert values and values[-1] == 100
    else:
        expected = "cancel" if scenario in {"cancel", "last_chunk", "pre_cancel", "interrupt"} else "error"
        assert events == [expected]
        assert path.read_bytes() == b"previous"
        assert all(0 <= v < 100 for v in values)
    assert list(tmp_path.iterdir()) == [path]
    session.close.assert_called_once()


def test_job_cannot_be_replaced_before_terminal_callback(checker, monkeypatch):
    from plugins.foundation.infra import dispatch

    jobs = []

    class Job:
        def __init__(self, *args):
            jobs.append(self)
            self.progress_signal = dispatch.Channel()
            self.finished_signal = dispatch.Channel()
            self.error_signal = dispatch.Channel()
            self.canceled_signal = dispatch.Channel()

        def start(self):
            pass

        def isRunning(self):
            return False

    monkeypatch.setattr(ui.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(ui, "base_resources", SimpleNamespace(DownloadThread=Job))
    monkeypatch.setattr(ui, "_update_proxy_service", SimpleNamespace(rewrite_url=lambda url: url))
    asset = {"name": "demo.dmg", "browser_download_url": "https://example.invalid/update", "size": 214}
    checker._on_check_finished({"tag_name": "v2.0", "assets": [asset]})
    assert checker.download_available_update() and jobs[0].expected_size == 214
    assert not checker.download_available_update()
    jobs[0].canceled_signal.emit()
    assert checker.download_available_update()
    jobs[1].error_signal.emit("offline")
    assert checker.download_thread is None and len(jobs) == 2
