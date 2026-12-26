"""源码启动的内存策略仅作用于直接启动的主进程。"""

import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main


@pytest.fixture
def direct_launch(monkeypatch):
    argv = [main.__file__, "--safe-mode", "路径 有空格"]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(sys, "orig_argv", ["python", "-X", "dev", *argv])
    monkeypatch.setattr(sys, "gettrace", lambda: None)
    # 只把模拟环境交给 Mock，断言失败时也不会输出真实环境变量。
    replace = Mock()
    monkeypatch.setattr(main, "os", SimpleNamespace(environ={}, execve=replace, path=os.path))
    return replace


def test_direct_launch_replaces_once_and_drops_injected_defaults(direct_launch):
    main._configure_macos_allocator()
    direct_launch.assert_called_once()
    executable, argv, env = direct_launch.call_args.args
    assert executable == sys.executable
    assert argv == [sys.executable, "-X", "dev", *sys.argv]
    assert "MallocSpaceEfficient" not in main.os.environ
    for key in ("MallocSpaceEfficient", "DRIFOX_BUNDLE_MALLOC_DEFAULT"):
        assert env[key] == "1"
        main.os.environ[key] = env[key]

    main._configure_macos_allocator()
    direct_launch.assert_called_once()
    assert "MallocSpaceEfficient" not in main.os.environ
    assert "DRIFOX_BUNDLE_MALLOC_DEFAULT" not in main.os.environ


@pytest.mark.parametrize("value", ["0", "1"])
def test_explicit_setting_survives(direct_launch, value):
    main.os.environ["MallocSpaceEfficient"] = value
    main._configure_macos_allocator()
    direct_launch.assert_not_called()
    assert main.os.environ["MallocSpaceEfficient"] == value


@pytest.mark.parametrize("wrapper", [["-m", "tests._desktop_isolation"], ["-c", "import runpy"], ["launcher.py"]])
def test_wrapped_launch_is_left_alone(direct_launch, monkeypatch, wrapper):
    monkeypatch.setattr(sys, "orig_argv", ["python", *wrapper, *sys.argv])
    main._configure_macos_allocator()
    direct_launch.assert_not_called()


def test_debugger_package_and_animation_skip_exec(direct_launch, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(sys, "gettrace", lambda: object())
        main._configure_macos_allocator()
    with monkeypatch.context() as patch:
        patch.setattr(sys, "frozen", True, raising=False)
        main._configure_macos_allocator()
    argv = [main.__file__, "--drifox-startup-animation", "ready"]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(sys, "orig_argv", ["python", *argv])
    main._configure_macos_allocator()
    direct_launch.assert_not_called()


def test_exec_failure_keeps_original_environment(direct_launch):
    direct_launch.side_effect = OSError("exec unavailable")
    with pytest.warns(RuntimeWarning, match="exec unavailable"):
        main._configure_macos_allocator()
    assert "MallocSpaceEfficient" not in main.os.environ
    assert "DRIFOX_BUNDLE_MALLOC_DEFAULT" not in main.os.environ
