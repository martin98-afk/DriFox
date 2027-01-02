"""更新进度、错误重试和临时文件发布，全程用内存响应，不联网、不启动安装器。"""

from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from plugins.foundation.utils import desktop_updates, update_proxy, utils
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
    monkeypatch.setattr(desktop_updates, "Settings", SimpleNamespace(get_instance=lambda: cfg))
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
    assert desktop_updates.compare_versions(a, b) == expected


def test_new_check_clears_obsolete_update(checker, monkeypatch):
    seen = []
    checker.update_available_changed.connect(seen.append)
    offer(checker, monkeypatch, [])
    monkeypatch.setattr(utils.AsyncUpdateChecker, "start", lambda self: self.check_finished.emit({"tag_name": "v1.0"}))
    checker.check_update(silent=True)
    assert checker.get_available_update() is None
    assert seen[-1] is None


def test_late_check_does_not_replace_newer_available_release(checker, monkeypatch):
    checks = []
    monkeypatch.setattr(utils.AsyncUpdateChecker, "start", lambda self: checks.append(self))
    checker.check_update(silent=True)
    earlier = checks[-1]
    checker.check_update()
    checks[-1].check_finished.emit({"tag_name": "v3.0"})
    earlier.check_finished.emit({"tag_name": "v2.0"})
    assert checker.get_available_update()["version"] == "3.0"


def test_late_upgrade_and_mutable_listeners(checker, monkeypatch):
    checks = []
    monkeypatch.setattr(utils.AsyncUpdateChecker, "start", lambda self: checks.append(self))
    checker.finished.connect(lambda release: release.clear())
    checker.update_available_changed.connect(lambda state: state["release"].clear())
    checker.check_update(silent=True)
    checker.check_update()
    checks[1].check_finished.emit({"tag_name": "v2.0"})
    checks[0].check_finished.emit({"tag_name": "v3.0"})
    assert checker.get_available_update() == {"version": "3.0", "release": {"tag_name": "v3.0"}}
    assert not hasattr(checker, "cfg")


def offer(checker, monkeypatch, assets):
    def start(self):
        self.check_finished.emit({"tag_name": "v2.0", "assets": assets})

    monkeypatch.setattr(utils.AsyncUpdateChecker, "start", start)
    checker.check_update()


@pytest.mark.parametrize("reason", ["missing", "bad_asset", "start_failed"])
def test_failed_download_start_keeps_button_retryable(checker, monkeypatch, reason):
    monkeypatch.setattr(ui.platform, "system", lambda: "Darwin")
    asset = {"name": "demo.dmg", "browser_download_url": "https://example.invalid/update"}
    if reason == "bad_asset":
        asset.pop("browser_download_url")
    assets = [] if reason == "missing" else [asset]
    offer(checker, monkeypatch, assets)
    fake = Mock()
    fake.start.side_effect = RuntimeError("busy")
    monkeypatch.setattr(utils, "DownloadThread", lambda *args: fake)
    monkeypatch.setattr(update_proxy, "rewrite_url", lambda url: url)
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
    import httpx

    path = tmp_path / "demo.dmg"
    path.write_bytes(b"previous")
    monkeypatch.setattr(utils.update_proxy, "httpx_kwargs", lambda: {})
    client = MagicMock()
    client.__aenter__.return_value = client
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    job = utils.DownloadThread("https://example.invalid/update", str(path), "")
    response = client.stream.return_value.__aenter__.return_value
    response.raise_for_status = Mock()
    response.headers = {"content-length": "4"}
    if scenario == "size_mismatch":
        job.expected_size = 20
    if scenario == "bad_total":
        response.headers = {"content-length": "2"}
    if scenario == "compressed":
        response.headers = {"content-length": "99", "content-encoding": "gzip"}

    async def chunks(chunk_size):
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

    response.aiter_bytes = chunks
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
    if scenario != "pre_cancel":
        client.__aexit__.assert_awaited_once()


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
    monkeypatch.setattr(utils, "DownloadThread", Job)
    monkeypatch.setattr(update_proxy, "rewrite_url", lambda url: url)
    asset = {"name": "demo.dmg", "browser_download_url": "https://example.invalid/update", "size": 214}
    offer(checker, monkeypatch, [asset])
    assert checker.download_available_update() and jobs[0].expected_size == 214
    assert not checker.download_available_update()
    jobs[0].canceled_signal.emit()
    assert checker.download_available_update()
    jobs[1].error_signal.emit("offline")
    assert checker.download_thread is None and len(jobs) == 2


def test_cancel_ignores_late_success_and_does_not_replace_job(checker, monkeypatch):
    from plugins.foundation.infra import dispatch

    jobs = []

    class Job:
        def __init__(self, *args):
            jobs.append(self)
            self.progress_signal = dispatch.Channel()
            self.finished_signal = dispatch.Channel()
            self.error_signal = dispatch.Channel()
            self.canceled_signal = dispatch.Channel()
            self.requestInterruption = Mock()

        def start(self):
            pass

    monkeypatch.setattr(ui.platform, "system", lambda: "Windows")
    monkeypatch.setattr(utils, "DownloadThread", Job)
    monkeypatch.setattr(update_proxy, "rewrite_url", lambda url: url)
    asset = {"name": "demo.exe", "browser_download_url": "https://example.invalid/update"}
    offer(checker, monkeypatch, [asset])
    assert checker.download_available_update()
    jobs[0].progress_signal.emit(18)
    assert checker.get_download_state() == {"status": "downloading", "version": "2.0", "progress": 18}
    assert checker.cancel_download()
    jobs[0].requestInterruption.assert_called_once()
    assert checker.get_download_state()["status"] == "cancelling"
    assert not checker.cancel_download() and not checker.download_available_update()
    jobs[0].progress_signal.emit(100)
    assert checker.get_download_state()["progress"] == 18
    jobs[0].finished_signal.emit("demo.exe")
    checker._run_installer.assert_not_called()
    assert checker.get_download_state()["status"] == "idle"
    assert checker.download_available_update()
    current_cancel = checker.download_thread
    jobs[0].error_signal.emit("late response")
    jobs[0].canceled_signal.emit()
    jobs[0].progress_signal.emit(99)
    assert checker.download_thread is current_cancel and current_cancel is not None
    assert checker.get_download_state()["progress"] == 0
    jobs[1].finished_signal.emit("demo.exe")
    checker._run_installer.assert_called_once()
    assert not checker.cancel_download()


@pytest.mark.parametrize("stall", ["headers", "body"])
def test_cancel_stalled_loopback_download_and_retry(qtbot, tmp_path, monkeypatch, stall):
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    first = threading.Event()
    release = threading.Event()
    payload = b"x" * (512 * 1024)
    monkeypatch.setattr(utils.update_proxy, "httpx_kwargs", lambda: {"trust_env": False})

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                if self.path == "/stall" and stall == "headers":
                    first.set()
                    release.wait(5)
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if self.path == "/stall" and stall == "body":
                    self.wfile.write(payload[:128 * 1024])
                    self.wfile.flush()
                    first.set()
                    release.wait(5)
                    self.wfile.write(payload[128 * 1024:])
                else:
                    self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    target = tmp_path / "package.exe"
    target.write_bytes(b"previous")
    try:
        job = utils.DownloadThread(url + "/stall", str(target), "")
        cancel, progress, success = [], [], []
        job.canceled_signal.connect(lambda: cancel.append(True), mode="direct")
        job.progress_signal.connect(progress.append, mode="direct")
        job.finished_signal.connect(lambda: success.append(True), mode="direct")
        job.start()
        qtbot.waitUntil(first.is_set, timeout=4000)
        if stall == "body":
            qtbot.waitUntil(lambda: bool(progress), timeout=4000)
        started = time.monotonic()
        job.requestInterruption()
        qtbot.waitUntil(lambda: job.isFinished(), timeout=1500)
        assert time.monotonic() - started < 1.5
        assert cancel == [True] and not success
        assert target.read_bytes() == b"previous"
        assert list(tmp_path.iterdir()) == [target]
        retry = utils.DownloadThread(url + "/ok", str(target), "")
        done = []
        retry.finished_signal.connect(lambda: done.append(True), mode="direct")
        retry.start()
        qtbot.waitUntil(retry.isFinished, timeout=4000)
        assert done == [True]
        assert target.read_bytes() == payload
        assert list(tmp_path.iterdir()) == [target]
    finally:
        release.set()
        server.shutdown()
        server.server_close()


def test_cancel_before_start_survives_worker_start_reset(qtbot, tmp_path, monkeypatch):
    import httpx

    factory = Mock(side_effect=AssertionError("cancelled job must not open a connection"))
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    job = utils.DownloadThread("http://127.0.0.1:9/never", str(tmp_path / "update.exe"), "")
    canceled = []
    job.canceled_signal.connect(lambda: canceled.append(True), mode="direct")
    job.requestInterruption()
    job.start()
    qtbot.waitUntil(job.isFinished)
    assert canceled == [True] and not list(tmp_path.iterdir())
    factory.assert_not_called()


@pytest.mark.parametrize("name", ["../other.exe", "dir\\other.exe", "C:other.exe"])
def test_invalid_installer_name_never_reaches_transport(checker, monkeypatch, name):
    monkeypatch.setattr(ui.platform, "system", lambda: "Windows")
    transport = Mock()
    monkeypatch.setattr(utils, "DownloadThread", transport)
    offer(checker, monkeypatch, [{"name": name, "browser_download_url": "https://example.invalid/test"}])
    assert not checker.download_available_update()
    transport.assert_not_called()


def test_download_target_pinned_and_proxy_gets_no_credentials(checker, monkeypatch):
    monkeypatch.setattr(ui.platform, "system", lambda: "Windows")
    desktop_updates.Settings.get_instance().github_token.value = "synthetic"
    transport = Mock()
    monkeypatch.setattr(utils, "DownloadThread", transport)
    monkeypatch.setattr(update_proxy, "rewrite_url", lambda url: "https://example.invalid/" + url)
    asset = {"name": "demo.exe", "browser_download_url": "https://github.com/example/demo"}
    offer(checker, monkeypatch, [asset])
    asset["name"] = "changed.exe"
    assert checker.download_available_update()
    url, path, token = transport.call_args.args
    assert path.endswith("demo.exe") and url.startswith("https://example.invalid/") and not token
    assert not hasattr(checker, "token")
