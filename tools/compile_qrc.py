"""用 PyQt5 自带编译器生成可由 Qt 直接映射的图标资源包。"""

from __future__ import annotations

import ast
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAIRS = [
    ("icons/icons.qrc", "plugins/qt_frontend/utils/icons.rcc"),
    ("icons/light/icons_light.qrc", "plugins/qt_frontend/utils/icons_light.rcc"),
]


def _archive(compiled: bytes) -> bytes:
    # PyQt5 的 wheel 只提供 pyrcc5。复用它编译好的三个表，不执行生成的 Python。
    tables = {
        node.targets[0].id: node.value.value
        for node in ast.parse(compiled).body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, bytes)
    }
    data = tables["qt_resource_data"]
    names = tables["qt_resource_name"]
    # RCC v1 不含本机文件时间，重复构建无需改写产物。
    header = struct.Struct(">4s4I")
    name_offset = header.size + len(data)
    offsets = header.pack(b"qres", 1, name_offset + len(names), header.size, name_offset)
    return offsets + data + names + tables["qt_resource_struct_v1"]


def compile_qrc(qrc: str, out: str) -> int:
    destination = ROOT / out
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        compiled = Path(tmp) / "compiled.py"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "PyQt5.pyrcc_main",
                "-compress",
                "9",
                "-threshold",
                "0",
                str(ROOT / qrc),
                "-o",
                str(compiled),
            ],
            env={**os.environ, "QT_HASH_SEED": "0"},
        )
        if result.returncode:
            return result.returncode
        data = _archive(compiled.read_bytes())
        if not destination.exists() or destination.read_bytes() != data:
            # 先写完整再替换，已启动的进程可能仍映射着旧资源。
            archive = Path(tmp) / "icons.rcc"
            archive.write_bytes(data)
            archive.replace(destination)
        print(f"[qrc] {qrc} -> {out} ({len(data):,} bytes)")
    return 0


if __name__ == "__main__":
    for source, target in PAIRS:
        if code := compile_qrc(source, target):
            sys.exit(code)
