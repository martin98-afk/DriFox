from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import check_linux_abi


def test_uses_required_versions_not_definitions():
    text = """Version definition section '.gnu.version_d' contains 1 entry:
  0x0000: Rev: 1 Flags: none Index: 2 Cnt: 1 Name: GLIBC_2.43
Version needs section '.gnu.version_r' contains 1 entry:
  0x0000: Version: 1 File: libc.so.6 Cnt: 3
  0x0020: Name: GLIBC_2.2.5 Flags: none Version: 2
  0x0030: Name: GLIBC_2.39 Flags: none Version: 3
  0x0040: Name: GLIBCXX_3.4.32 Flags: none Version: 4
"""
    assert check_linux_abi.parse_required_versions(text) == {(2, 2, 5), (2, 39, 0)}


def test_fails_on_nested_elf_and_ignores_non_elf(tmp_path, monkeypatch):
    internal = tmp_path / "_internal"
    internal.mkdir()
    (tmp_path / "Drifox").write_bytes(b"\x7fELF")
    (internal / "extension.so").write_bytes(b"\x7fELF")
    (internal / "data.txt").write_text("GLIBC_2.43")
    monkeypatch.setattr(check_linux_abi.shutil, "which", lambda _: "/usr/bin/readelf")

    seen = []

    def inspect(args, **kwargs):
        path = Path(args[-1])
        seen.append(path)
        version = "2.43" if path.name == "extension.so" else "2.39"
        return SimpleNamespace(
            stdout=f"Version needs section '.gnu.version_r' contains 1 entry:\n  Name: GLIBC_{version}\n"
        )

    monkeypatch.setattr(check_linux_abi.subprocess, "run", inspect)
    assert check_linux_abi.audit(tmp_path) == [(Path("_internal/extension.so"), (2, 43, 0))]
    assert len(seen) == 2


def test_empty_directory_is_not_a_success(tmp_path, monkeypatch):
    monkeypatch.setattr(check_linux_abi.shutil, "which", lambda _: "/usr/bin/readelf")
    with pytest.raises(RuntimeError, match="未找到 ELF"):
        check_linux_abi.audit(tmp_path)
