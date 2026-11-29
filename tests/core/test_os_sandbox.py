"""命令隔离的配置、启动失败和平台集成测试。"""

import json
import sys
from pathlib import Path

import pytest

import app.tools.sandbox as sandbox_mod
from app.tools.sandbox import (
    SandboxConfig,
    _seatbelt_profile_text,
    restricted_level,
    sandbox_backend,
)

SEATBELT = Path("/usr/bin/sandbox-exec")


# ============================================================
# 配置默认值
# ============================================================


def test_default_config_has_os_sandbox():
    cfg = SandboxConfig(":memory:")
    node = cfg.get("os_sandbox")
    assert isinstance(node, dict)
    assert node.get("enabled") is False
    assert node.get("level") == "write"


def test_unavailable_backend_never_starts_shell(os_sb_enabled, monkeypatch, tmp_path):
    from app.tools.command_safety import run_with_shell

    monkeypatch.setattr(sandbox_mod, "sandbox_backend", lambda workspace: None)
    with pytest.raises(PermissionError, match="后端不可用"):
        run_with_shell("echo ok > marker", cwd=tmp_path)
    assert not (tmp_path / "marker").exists()


def test_corrupt_config_blocks_tools(tmp_path, monkeypatch):
    config = tmp_path / "sandbox.json"
    config.write_bytes(b"{")
    monkeypatch.setattr(SandboxConfig, "_instance", SandboxConfig(config))
    assert sandbox_mod.sandbox_check_tool("read", {}) == "deny"
    with pytest.raises(PermissionError):
        restricted_level()


def test_profile_deny_default_whitelist(tmp_path):
    text = _seatbelt_profile_text(tmp_path, allow_network=True)
    assert "(deny default)" in text
    # 工作区原始 + resolve 双形态都在写白名单
    assert f"(subpath {json.dumps(str(tmp_path), ensure_ascii=False)})" in text
    assert f"(subpath {json.dumps(str(tmp_path.resolve()), ensure_ascii=False)})" in text
    # 系统临时区与 /dev 放行（devfs 必须 allow，见实现注释的实测坑）
    for p in ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders", "/dev"):
        assert f'(subpath "{p}")' in text
    # write 档放行网络
    assert "(allow network*)" in text


def test_profile_no_network_level(tmp_path):
    text = _seatbelt_profile_text(tmp_path, allow_network=False)
    assert "(deny default)" in text
    # write+net 档：deny default 下网络默认已禁，无 allow network*
    assert "(allow network*)" not in text


# ============================================================
# 真沙箱集成（darwin only）
# ============================================================

pytestmark_darwin = pytest.mark.skipif(
    not (sys.platform == "darwin" and SEATBELT.exists()),
    reason="仅 macOS + sandbox-exec",
)


@pytest.fixture()
def os_sb_enabled(monkeypatch):
    cfg = SandboxConfig(":memory:")
    cfg._data["os_sandbox"]["enabled"] = True
    cfg._data["os_sandbox"]["level"] = "write"
    monkeypatch.setattr(SandboxConfig, "get_instance", classmethod(lambda cls: cfg))
    return cfg


def _run(command: str, cwd: Path, shell: bool = False):
    import subprocess

    from app.tools.command_safety import run_safe, run_with_shell

    fn = run_with_shell if shell else run_safe
    proc = fn(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(cwd))
    out = proc.communicate(timeout=30)[0].decode("utf-8", "replace").strip()
    return proc.returncode, out


@pytest.mark.skipif(
    not (sys.platform == "darwin" and SEATBELT.exists()),
    reason="仅 macOS + sandbox-exec",
)
class TestOsSandboxIntegration:
    def test_whitelist_write_allowed(self, os_sb_enabled, tmp_path):
        rc, out = _run("touch inside.txt", tmp_path)
        assert rc == 0, out
        assert (tmp_path / "inside.txt").exists()

    def test_home_write_denied(self, os_sb_enabled, tmp_path):
        target = Path.home() / "drifox_os_sb_escape_probe.txt"
        rc, out = _run(f"touch {target}", tmp_path)
        assert rc != 0
        assert not target.exists()

    def test_dev_null_write_allowed(self, os_sb_enabled, tmp_path):
        rc, out = _run("sh -c 'echo x > /dev/null'", tmp_path, shell=True)
        assert rc == 0, out

    def test_shell_pipe_in_whitelist(self, os_sb_enabled, tmp_path):
        rc, out = _run("echo hi | tr a-z A-Z > piped.txt && cat piped.txt", tmp_path, shell=True)
        assert rc == 0 and out == "HI", out

    def test_write_net_level_blocks_network(self, os_sb_enabled, tmp_path):
        os_sb_enabled._data["os_sandbox"]["level"] = "write+net"
        # socket() 在内核层被拒，不依赖外网可达性
        rc, out = _run(
            "python3 -c \"import urllib.request; urllib.request.urlopen('https://example.com', timeout=5)\"",
            tmp_path,
        )
        assert rc != 0

    def test_write_level_allows_local_shell(self, os_sb_enabled, tmp_path):
        rc, out = _run("python3 -c 'print(6*7)'", tmp_path)
        assert rc == 0 and out == "42", out

@pytest.mark.skipif(sys.platform != "win32" or not sandbox_backend(), reason="需要 Windows Codex CLI")
def test_windows_child_write_boundary(os_sb_enabled, tmp_path):
    workspace = tmp_path / "项目 space"
    workspace.mkdir()
    rc, out = _run("echo ok > inside.txt", workspace, shell=True)
    assert rc == 0, out
    assert (workspace / "inside.txt").is_file()
    rc, _ = _run("echo ok > ../outside.txt", workspace, shell=True)
    assert rc != 0
    assert not (tmp_path / "outside.txt").exists()
    os_sb_enabled.set("os_sandbox.level", "read-only")
    rc, _ = _run("echo ok > readonly.txt", workspace, shell=True)
    assert rc != 0
    assert not (workspace / "readonly.txt").exists()
    os_sb_enabled.set("os_sandbox.level", "write+net")
    with pytest.raises(PermissionError, match="禁网"):
        _run("cmd /c ver", workspace)


def test_background_cwd_cannot_expand_workspace(os_sb_enabled, tmp_path):
    from app.tools.bg_manager import BackgroundTaskManager

    workspace = tmp_path / "project"
    workspace.mkdir()
    _, message = BackgroundTaskManager().start("echo hi > marker", str(tmp_path), workspace=workspace)
    assert "超出工作区" in message
    assert not (tmp_path / "marker").exists()


def test_file_tools_apply_write_mode_at_execution(os_sb_enabled, tmp_path):
    from importlib import import_module

    files = import_module("plugins.system-core.tools.file_tools")
    workspace = tmp_path / "project"
    workspace.mkdir()
    ctx = {"workdir": workspace}
    assert files._write_impl(ctx, path="ok", content="a").success
    assert not files._write_impl(ctx, path="../outside", content="a").success
    assert not (tmp_path / "outside").exists()
    os_sb_enabled.set("os_sandbox.level", "read-only")
    assert not files._edit_impl(ctx, path="ok", oldString="a", newString="b").success
    assert not files._multi_edit_impl(ctx, path="ok", edits=[{"oldString": "a", "newString": "b"}]).success
    assert (workspace / "ok").read_bytes() == b"a"
