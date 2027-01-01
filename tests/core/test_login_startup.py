"""登录项只写入临时目录，不触碰真实登录环境。"""

import os
import plistlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.foundation.utils import startup_manager as startup


@pytest.fixture
def login(monkeypatch, tmp_path):
    monkeypatch.setattr(startup, "_is_windows", lambda: False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("APPIMAGE", raising=False)
    runtime = SimpleNamespace(platform="darwin", executable=str(tmp_path / "项目 1/.venv/bin/python"))
    monkeypatch.setattr(startup, "sys", runtime)
    return runtime


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_login_registration_round_trip(login, tmp_path, platform):
    login.platform = platform
    assert startup.get_registered_command() is None
    startup.request_auto_start_update(True)
    entry = startup.get_registered_command()
    assert entry == startup.build_startup_command()
    if platform == "darwin":
        data = plistlib.loads(entry.encode())
        assert data["ProgramArguments"] == [login.executable, str(startup._main_py_path())]
        assert data["WorkingDirectory"] == str(startup._main_py_path().parent)
        assert data["RunAtLoad"] and data["LimitLoadToSessionType"] == "Aqua"
        assert startup._login_path() == tmp_path / "Library/LaunchAgents" / (data["Label"] + ".plist")
    else:
        assert startup._login_path() == tmp_path / ".config/autostart/drifox.desktop"
        assert (
            "Exec=" + startup._desktop_arg(login.executable) + " " + startup._desktop_arg(str(startup._main_py_path()))
            in entry
        )
    login.executable += "3"
    assert startup.get_registered_command() != startup.build_startup_command()
    startup.request_auto_start_update(False)
    startup.request_auto_start_update(False)
    assert startup.get_registered_command() is None


def test_mac_bundle_login_launches_app(login, tmp_path):
    bundle = tmp_path / "DriFox & Co.app"
    login.frozen = True
    login.executable = str(bundle / "Contents/MacOS/Drifox")
    data = plistlib.loads(startup.build_startup_command().encode())
    assert data["ProgramArguments"] == ["/usr/bin/open", str(bundle)]
    assert data["WorkingDirectory"] == str(tmp_path)


@pytest.mark.skipif(os.name == "nt", reason="POSIX 路径")
def test_appimage_login_uses_real_path_and_escapes_exec(login, monkeypatch, tmp_path):
    login.platform = "linux"
    login.frozen = True
    login.executable = "/tmp/.mount_dr1f0x/Drifox"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("APPIMAGE", '/opt/飘狐 100% "$".AppImage')
    startup.request_auto_start_update(True)
    entry = (tmp_path / "xdg/autostart/drifox.desktop").read_text()
    assert r'Exec="/opt/飘狐 100%% \\"\\$\\".AppImage"' in entry
    assert "Path=/opt" in entry and ".mount_" not in entry
