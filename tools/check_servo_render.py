"""在临时配置目录验证独立 Servo 宿主确实能加载 HTML 并回传画面。"""

import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile


def check_servo_render(host: Path) -> None:
    """使用独立进程的 12 字节帧头，无需启动 Qt 或访问网络。"""
    with tempfile.TemporaryDirectory() as directory:
        page = Path(directory).resolve() / "check.html"
        page.write_bytes(b"<!doctype html><body style='background:#12ab34'>")
        commands = [
            {"command": "resize", "width": 64, "height": 64, "scale": 1.0},
            {"command": "load", "url": page.as_uri()},
        ]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "GST_"))}
        env["DRIFOX_SERVO_PROFILE"] = directory
        env["GST_REGISTRY"] = str(page.parent / "registry.bin")
        env["GST_PLUGIN_SYSTEM_PATH_1_0"] = ""
        with subprocess.Popen(
            [str(host.resolve())], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=directory, env=env
        ) as process:
            assert process.stdin and process.stdout
            try:
                while header := process.stdout.read(12):
                    size, width, height = struct.unpack("<III", header)
                    if size > 16 * 1024 * 1024:
                        raise RuntimeError(f"宿主协议返回异常长度 {size}")
                    payload = process.stdout.read(size)
                    if width and height:
                        if (width, height) == (64, 64) and payload.count(bytes.fromhex("12ab34ff")) > 2048:
                            print(f"Servo 已回传测试页画面 {host}")
                            return
                        process.stdin.write(b'{"command":"presented"}\n')
                        process.stdin.flush()
                    elif json.loads(payload).get("event") == "ready":
                        for command in commands:
                            process.stdin.write(json.dumps(command).encode() + b"\n")
                        process.stdin.flush()
                raise RuntimeError(f"Servo 画面验证失败，进程退出码 {process.poll()}")
            finally:
                if process.poll() is None:
                    process.kill()


if __name__ == "__main__":
    import sys

    check_servo_render(Path(sys.argv[1]))
