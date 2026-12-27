"""命令隔离的配置、启动失败和平台集成测试。"""

import json
import sys
from pathlib import Path

import pytest

import plugins.tool_runtime.toolkit.sandbox as sandbox_mod
from plugins.tool_runtime.toolkit.sandbox import (
    SandboxConfig,
    _seatbelt_profile_text,
    restricted_level,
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
    from plugins.tool_runtime.toolkit.command_safety import run_with_shell

    monkeypatch.setattr(sandbox_mod.sys, "platform", "darwin")
    monkeypatch.setattr(sandbox_mod, "sandbox_backend", lambda: None)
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

    from plugins.tool_runtime.toolkit.command_safety import run_safe, run_with_shell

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

@pytest.mark.skipif(sys.platform != "win32", reason="Windows 旧配置兼容")
def test_windows_runs_without_sandbox_backend(os_sb_enabled, monkeypatch, tmp_path):
    os_sb_enabled.set("os_sandbox.level", "write+net")
    monkeypatch.setattr(sandbox_mod, "sandbox_backend", lambda: pytest.fail("Windows 不应探测沙箱"))
    assert restricted_level() is None
    rc, output = _run("echo ok > marker", tmp_path, shell=True)
    assert rc == 0, output
    assert (tmp_path / "marker").exists()


def test_background_cwd_cannot_expand_workspace(os_sb_enabled, tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_mod.sys, "platform", "darwin")
    from plugins.terminal.drifox_terminal.tasks import BackgroundTaskManager

    workspace = tmp_path / "project"
    workspace.mkdir()
    _, message = BackgroundTaskManager().start("echo hi > marker", str(tmp_path), workspace=workspace)
    assert "超出工作区" in message
    assert not (tmp_path / "marker").exists()


@pytest.mark.parametrize(("platform", "key"), [("win32", "windows_file_access"), ("darwin", "os_sandbox.level")])
def test_file_tools_apply_write_mode_at_execution(os_sb_enabled, tmp_path, monkeypatch, platform, key):
    monkeypatch.setattr(sandbox_mod.sys, "platform", platform)
    os_sb_enabled.set(key, "write")
    from importlib import import_module

    files = import_module("plugins.system-core.tools.file_tools")
    workspace = tmp_path / "project"
    workspace.mkdir()
    ctx = {"workdir": workspace}
    assert files._write_impl(ctx, path="ok", content="a").success
    assert not files._write_impl(ctx, path="../outside", content="a").success
    assert not (tmp_path / "outside").exists()
    assert not files._write_impl({}, path=str(workspace / "missing-root"), content="a").success
    os_sb_enabled.set(key, "read-only")
    assert not files._write_impl(ctx, path="new", content="a").success
    assert not (workspace / "new").exists()
    assert not files._edit_impl(ctx, path="ok", oldString="a", newString="b").success
    assert not files._multi_edit_impl(ctx, path="ok", edits=[{"oldString": "a", "newString": "b"}]).success
    assert (workspace / "ok").read_bytes() == b"a"


def test_windows_file_access_rejects_invalid_setting(os_sb_enabled, monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox_mod.sys, "platform", "win32")
    target = tmp_path / "file"
    assert sandbox_mod.check_restricted_write(None, target) == target
    os_sb_enabled.set("windows_file_access", "unknown")
    with pytest.raises(PermissionError, match="权限无效"):
        sandbox_mod.check_restricted_write(tmp_path, target)
