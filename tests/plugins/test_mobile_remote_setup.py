"""远程对话新用户安装、授权与多平台分发回归。不修改系统或用户凭据。"""

import errno
import hashlib
import importlib
import io
import tarfile
import threading
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest

_CORE = "plugins.mobile-remote.ui.core."
setup = importlib.import_module(_CORE + "provision")
ts = importlib.import_module(_CORE + "tailscale")
service = importlib.import_module(_CORE + "service")


@pytest.mark.parametrize(
    "system,machine,mac,filename",
    [
        ("darwin", "arm64", 27, "tailscale.bottle.tgz"),
        ("darwin", "arm64", 26, "tailscale.bottle.tgz"),
        ("darwin", "arm64", 15, "tailscale.bottle.tgz"),
        ("darwin", "x86_64", 14, "-macos.pkg"),
        ("darwin", "arm64", 14, "-macos.pkg"),
        ("linux", "aarch64", 0, "_arm64.tgz"),
        ("linux", "x86_64", 0, "_amd64.tgz"),
        ("win32", "AMD64", 0, "-amd64.msi"),
        ("win32", "ARM64", 0, "-arm64.msi"),
    ],
)
def test_platforms(system, machine, mac, filename):
    pkg = setup.release(system, machine, mac)
    assert pkg.name.endswith(filename)
    assert len(bytes.fromhex(pkg.digest)) == 32
    assert pkg.url.startswith(("https://ghcr.io/", "https://pkgs.tailscale.com/stable/"))
    assert bool(pkg.prefix) == filename.endswith(".tgz")
    assert setup.release("linux", "unsupported") is None


def archive(link=False):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tg:
        for name in ("bin/tailscale", "bin/tailscaled", "../../outside"):
            item = tarfile.TarInfo(name)
            content = b"test-component"
            if link and name == "bin/tailscaled":
                item.type = tarfile.SYMTYPE
                item.linkname = "../../outside"
                content = b""
            item.size = len(content)
            tg.addfile(item, io.BytesIO(content))
    return data.getvalue()


def mock_package(monkeypatch, raw, expected=None):
    pkg = setup.Release("fixture.tgz", hashlib.sha256(expected or raw).hexdigest(), "bin/")
    monkeypatch.setattr(setup, "current_release", lambda: pkg)

    def discover(folder):
        if folder and (folder / "tailscale/bin/tailscaled").is_file():
            return str(folder / "tailscale/bin/tailscale"), folder / "tailscale"
        return "", None

    monkeypatch.setattr(setup, "executable", discover)
    opener = MagicMock()

    @contextmanager
    def response(*args, **kwargs):
        buf = io.BytesIO(raw)
        buf.headers = {"Content-Length": len(raw)}
        yield buf

    opener.open.side_effect = response
    monkeypatch.setattr(setup.request, "build_opener", lambda *a: opener)
    return opener


def test_install_and_reuse_without_overwriting_login(monkeypatch, tmp_path):
    opener = mock_package(monkeypatch, archive())
    state = tmp_path / "tailscale/state"
    state.mkdir(parents=True)
    (state / "node.state").touch()
    events = []
    installed = setup.prepare(tmp_path, threading.Event(), events.append)
    assert installed[0] and installed[1] == state.parent
    assert (state / "node.state").is_file()
    assert not (tmp_path / "outside").exists()
    assert any("100%" in item for item in events)
    assert setup.prepare(tmp_path, threading.Event(), events.append) == installed
    opener.open.assert_called_once()
    assert not list(tmp_path.glob(".download-*"))


@pytest.mark.parametrize("case", ["tampered", "symlink", "cancel"])
def test_failed_installs_never_leave_executables(monkeypatch, tmp_path, case):
    mock_package(monkeypatch, archive(case == "symlink"), b"other" if case == "tampered" else None)
    cancel = threading.Event()

    def report(status):
        if "100%" in status and case == "cancel":
            cancel.set()

    with pytest.raises(ts.RouteError):
        setup.prepare(tmp_path, cancel, report)
    assert not list(tmp_path.iterdir())


def test_untrusted_download_redirect_rejected():
    handler = setup._RegistryRedirect()
    for dest in ("http://pkgs.tailscale.com/x", "https://ghcr.io.invalid/test", "https://other.invalid@ghcr.io/"):
        with pytest.raises(ts.RouteError):
            handler.redirect_request(None, None, 302, "", {}, dest)


@pytest.mark.parametrize("system", ["darwin", "win32"])
def test_system_installer_requires_os_interaction_and_waits_for_cli(monkeypatch, tmp_path, system):
    package = tmp_path / ("setup.msi" if system == "win32" else "setup.pkg")
    monkeypatch.setattr(setup.sys, "platform", system)
    launch = MagicMock()
    monkeypatch.setattr(setup.os, "startfile", launch, raising=False)
    monkeypatch.setattr(setup.subprocess, "run", launch)
    wait = MagicMock()
    wait.wait.return_value = False
    detect = MagicMock(side_effect=[("", None), ("installed", None)])
    monkeypatch.setattr(setup, "executable", detect)
    setup._launch_installer(package, wait, lambda status: None)
    assert detect.call_count == 2
    if system == "win32":
        launch.assert_called_once_with(str(package))
    else:
        launch.assert_called_once_with(["/usr/bin/open", str(package)], check=True, timeout=15)


def test_os_login_does_not_change_existing_dns_routes(monkeypatch):
    reported = []
    cancel = MagicMock()
    cancel.is_set.return_value = cancel.wait.return_value = False
    client = ts.Client(None, cancel, lambda text, url="": reported.append(url))
    client.args = ["tailscale"]
    proc = MagicMock()
    proc.poll.return_value = None
    launch = MagicMock(return_value=proc)
    monkeypatch.setattr(client, "_spawn", launch)
    running = {"BackendState": "Running"}
    auth = "https://login.tailscale.com/a/test"
    monkeypatch.setattr(
        client, "query", MagicMock(side_effect=[{"BackendState": "NeedsLogin", "AuthURL": auth}, running])
    )
    assert client._login({"BackendState": "NeedsLogin"}) == running
    launch.assert_called_once_with(["tailscale", "up", "--timeout=5m"])
    assert auth in reported


def test_startup_only_restores_explicitly_enabled_route(monkeypatch):
    from unittest.mock import Mock

    package = importlib.import_module("plugins.mobile-remote.ui")
    svc = Mock()
    svc.start.return_value = (True, "started")
    svc.auth.pairing_mode.return_value = "once"
    svc.tunnel.installed.return_value = True
    monkeypatch.setattr(package, "_service", svc)
    config = dict(enabled=True, auto_start=False, connection_mode="funnel", port=8766,
                  lan_access=False, poll_ms=200, auto_port=False, public_url="")
    svc.config.return_value = config
    svc.running.return_value = False
    package._boot()
    svc.start.assert_not_called()
    svc.open_tunnel.assert_not_called()
    config.update(auto_start=True, enabled=False)
    package._boot()
    svc.start.assert_not_called()
    config["enabled"] = True
    svc.auth.pairing_mode.return_value = "locked"
    package._boot()
    svc.start.assert_not_called()
    svc.auth.pairing_mode.return_value = "once"
    for mode in ("auto", "serve", "funnel", "lan", "custom", "local"):
        svc.reset_mock()
        config.update(connection_mode=mode, lan_access=mode == "lan")
        package._boot()
        svc.start.assert_called_once_with(8766, mode == "lan", 200, auto_port=False)
        if mode in ("auto", "serve", "funnel"):
            svc.open_tunnel.assert_called_once_with(mode)
        else:
            svc.open_tunnel.assert_not_called()
    svc.reset_mock()
    config.update(connection_mode="serve")
    svc.tunnel.installed.return_value = False
    package._boot()
    svc.open_tunnel.assert_not_called()


def test_new_profile_port_conflict_keeps_custom_bindings(monkeypatch):
    svc = service.RemoteService()
    busy = OSError(errno.EADDRINUSE, "占用")
    server = MagicMock(server_port=41234)
    server.serve_forever.return_value = None
    builder = MagicMock(side_effect=[busy, busy, server])
    monkeypatch.setattr(service, "build_server", builder)
    monkeypatch.setattr(service, "_cap", lambda key: None)
    monkeypatch.setattr(service, "subscribe_activity", lambda cb: False)
    monkeypatch.setattr(svc.auth, "pair_code", lambda **kw: "")
    assert not svc.start(8000)[0]
    assert svc.config()["auto_port"]
    try:
        assert svc.start(auto_port=True)[0]
        assert svc.config()["port"] == svc.port == 41234
        assert builder.call_args.args[1] == 0
    finally:
        svc.stop()


def test_new_domain_empty_answer_retries_without_client_subnet(monkeypatch):
    probe = importlib.import_module(_CORE + "probe")
    opener = MagicMock()
    monkeypatch.setattr(probe, "_opener", lambda: opener)
    monkeypatch.setattr(probe, "_reachable", lambda *a: False)
    response = opener.open.return_value.__enter__.return_value
    response.read.side_effect = [b'{"Status":0}', b'{"Answer":[{"type":1,"data":"8.8.8.8"}]}']
    monkeypatch.setattr(probe.socket, "create_connection", lambda *a, **kw: object())
    monkeypatch.setattr(probe, "_check_socket", lambda *a: True)
    assert probe.public_probe("https://test.example.ts.net/", "current")[0]
    assert opener.open.call_count == 2
    assert "edns_client_subnet=0.0.0.0/0" in opener.open.call_args.args[0].full_url
