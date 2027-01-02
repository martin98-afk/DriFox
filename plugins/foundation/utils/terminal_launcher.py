"""在用户确认后，打开一个可见的终端执行安装命令。"""

import os
import shutil
import subprocess
import sys


def launch_in_terminal(command: str):
    """以独立参数传递已显示的单行命令，避免拼入 AppleScript 或外层 shell。"""
    if not command.strip() or any(ch in command for ch in "\0\r\n"):
        raise ValueError("终端需要非空的单行命令")
    if sys.platform == "darwin":
        script = """on run argv
    tell application "Terminal"
        activate
        do script (item 1 of argv)
    end tell
end run"""
        return subprocess.Popen(["/usr/bin/osascript", "-e", script, "--", command])
    if sys.platform == "win32":
        shell = os.environ.get("COMSPEC", "cmd.exe")
        return subprocess.Popen(
            f'"{shell}" /d /k {command}', executable=shell, creationflags=subprocess.CREATE_NEW_CONSOLE
        )
    for name in ("x-terminal-emulator", "gnome-terminal", "konsole", "xterm"):
        terminal = shutil.which(name)
        if terminal:
            return subprocess.Popen([terminal, "--" if name == "gnome-terminal" else "-e", "/bin/sh", "-c", command])
    raise FileNotFoundError("未找到可用的终端程序")


def confirm_install(hint: str, confirm) -> bool:
    """只执行用户刚确认的同一条单行命令，不向显示层返回进程。"""
    if not hint.strip() or any(ch in hint for ch in "\0\r\n"):
        raise ValueError("终端需要非空的单行命令")
    command = hint
    if hint.startswith("pip "):
        if shutil.which("uv"):
            command = f"uv {hint}"
        elif not shutil.which("pip"):
            command = f'"{sys.executable}" -m {hint}'
    if confirm(command) is not True:
        return False
    launch_in_terminal(command)
    return True
