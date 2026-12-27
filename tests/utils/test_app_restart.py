# -*- coding: utf-8 -*-
"""app_restart 单元测试：重启命令构造（参数过滤 + 环境变量剥离）。

重启是「渲染配置改完能生效」的唯一途径，两个易错点即本文件的重点用例：
- 必须剥离渲染环境变量：否则子进程继承旧值，apply_render_env 的 setdefault
  语义会让新配置被忽略（点了重启却什么都没变）
- 必须剥离一次性内部参数：否则新进程走 auto-start helper 分支直接退出
"""

import os
import sys

import pytest

from plugins.qt_frontend.utils import render_env
from plugins.qt_frontend.utils.app_restart import build_restart_command


def test_source_run_command_keeps_entry_script(monkeypatch):
    """源码运行：python <exe> <入口脚本> <原参数>"""
    monkeypatch.setattr(sys, "argv", ["main.py", "--foo", "1"])
    argv, cwd, _env = build_restart_command()
    assert argv[0] == sys.executable
    assert os.path.basename(argv[1]) == "main.py"
    assert argv[2:] == ["--foo", "1"]
    assert cwd == os.getcwd()


def test_one_shot_args_are_stripped(monkeypatch):
    """一次性内部参数不重放，普通参数保留"""
    monkeypatch.setattr(
        sys,
        "argv",
        ["main.py", "--configure-auto-start=on", "--startup-error-file=x.txt", "--keep"],
    )
    argv, _, _ = build_restart_command()
    assert "--configure-auto-start=on" not in argv
    assert "--startup-error-file=x.txt" not in argv
    assert "--keep" in argv


def test_frozen_run_uses_executable_only(monkeypatch):
    """打包运行：直接复用 exe 路径，不再追加入口脚本"""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["DriFox.exe", "--x"])
    argv, _, _ = build_restart_command()
    assert argv == [sys.executable, "--x"]


def test_restart_preserves_external_render_overrides(monkeypatch, tmp_path):
    monkeypatch.setattr(render_env.sys, "platform", "win32")
    monkeypatch.setattr(render_env, "_generated_env", {})
    monkeypatch.delenv("QT_OPENGL", raising=False)
    monkeypatch.setenv("QT_ANGLE_PLATFORM", "d3d11")
    monkeypatch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", "--external")
    render_env.apply_render_env(tmp_path / "missing.config")

    _, _, env = build_restart_command()
    assert "QT_OPENGL" not in env
    assert os.environ["QT_OPENGL"] == "angle"
    assert env["QT_ANGLE_PLATFORM"] == "d3d11"
    assert env["QTWEBENGINE_CHROMIUM_FLAGS"] == "--external"


def test_extra_args_appended_without_duplication(monkeypatch):
    """安全模式重启：追加 --safe-mode；已在原参数中时不重复"""
    monkeypatch.setattr(sys, "argv", ["main.py", "--safe-mode", "--keep"])
    argv, _, _ = build_restart_command(extra_args=["--safe-mode"])
    assert argv.count("--safe-mode") == 1
    assert "--keep" in argv

    monkeypatch.setattr(sys, "argv", ["main.py", "--keep"])
    argv, _, _ = build_restart_command(extra_args=["--safe-mode"])
    assert argv[-1] == "--safe-mode"


def test_drop_args_removed(monkeypatch):
    """退出安全模式重启：从新进程命令行剥离 --safe-mode，其余参数保留"""
    monkeypatch.setattr(sys, "argv", ["main.py", "--safe-mode", "--keep"])
    argv, _, _ = build_restart_command(drop_args=["--safe-mode"])
    assert "--safe-mode" not in argv
    assert "--keep" in argv
