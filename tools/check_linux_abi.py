"""检查 Linux 发行目录内所有 ELF 的 glibc 版本需求，防止构建机 ABI 泄漏。"""

import argparse
import os
import re
import shutil
import subprocess
from pathlib import Path

BASELINE = (2, 39, 0)  # Ubuntu 24.04；兼容 Debian 13 等更新系统。
_GLIBC = re.compile(r"\bName:\s+GLIBC_(\d+\.\d+(?:\.\d+)?)\b")


def parse_required_versions(output: str) -> set[tuple[int, ...]]:
    """只统计 .gnu.version_r（引用），不把 .gnu.version_d（定义）误判为依赖。"""
    needs = False
    versions = set()
    for line in output.splitlines():
        if line.startswith("Version ") and " section " in line:
            needs = line.startswith("Version needs section ")
        if needs:
            for match in _GLIBC.finditer(line):
                parts = tuple(map(int, match.group(1).split(".")))
                versions.add(parts + (0,) * (3 - len(parts)))
    return versions


def audit(root: Path, baseline: tuple[int, ...] = BASELINE) -> list[tuple[Path, tuple[int, ...]]]:
    readelf = shutil.which("readelf")
    if not readelf:
        raise RuntimeError("缺少 readelf（binutils），无法验证 Linux 发行包 ABI")
    if not root.is_dir():
        raise FileNotFoundError(root)
    failures = []
    count = 0
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                continue
        count += 1
        output = subprocess.run(
            [readelf, "--wide", "--version-info", str(path)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=dict(os.environ, LC_ALL="C"),
        ).stdout
        versions = parse_required_versions(output)
        if versions and max(versions) > baseline:
            failures.append((path.relative_to(root), max(versions)))
    if not count:
        raise RuntimeError(f"发行目录未找到 ELF：{root}")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="解包后的 Drifox 目录")
    args = parser.parse_args()
    failures = audit(args.root)
    if failures:
        print("Linux 发行包超出 glibc 2.39 基线：")
        for path, version in failures:
            print(
                f"  {path}: GLIBC_{'.'.join(str(part) for part in version[:2])}"
                + (f".{version[2]}" if version[2] else "")
            )
        return 1
    print("Linux 发行包 ELF glibc 需求未超出 2.39 基线。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
