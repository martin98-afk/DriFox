"""发行包精简不能删掉渲染、字体或有效的本机库。"""

from contextlib import nullcontext
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest

import build
from tools import windows_servo_media as media


def test_web_preview_is_not_bundled():
    assert "playwright" in build._exclude_modules
    assert not any(name.split(".")[0] == "playwright" for name in build._hidden_imports)
    assert not list((Path(build.base_dir) / "plugins").glob("*/tools/capture_preview.py"))


def test_file_tree_video_bindings_are_bundled():
    # 文件树只作为源码分发，不依赖其他插件间接导入播放器。
    required = {"PyQt5.QtMultimedia", "PyQt5.QtMultimediaWidgets"}
    assert required <= set(build._hidden_imports)
    assert required.isdisjoint(build._exclude_modules)


def test_qt_hook_filters_only_remote_webgl_platform(monkeypatch):
    qt = pytest.importorskip("PyInstaller.utils.hooks.qt")
    disabled = ["libqwebgl.dylib", "libqwebgl.so", "qwebgl.dll"]
    kept = ["libqcocoa.dylib", "libqwayland-egl.so", "libqxcb.so", "qwindows.dll", "libqoffscreen.so", "libqminimal.so"]
    files = [(f"/qt/plugins/platforms/{name}", "platforms") for name in disabled + kept]
    monkeypatch.setattr(qt, "add_qt5_dependencies", lambda file: (["QtCore"], files, ["data"]))
    hook = Path(build.base_dir) / "tools/pyinstaller_hooks/hook-PyQt5.QtGui.py"
    result = runpy.run_path(str(hook))
    assert result["binaries"] == files[len(disabled) :]
    assert result["hiddenimports"] == ["QtCore"]
    assert result["datas"] == ["data"]


def test_katex_only_drops_redundant_formats(tmp_path):
    fonts = tmp_path / "qt_frontend/resources/web/vendor/katex/fonts"
    fonts.mkdir(parents=True)
    for name in ["KaTeX_A.woff2", "KaTeX_A.woff", "KaTeX_A.ttf", "KaTeX_B.ttf", "Other.ttf", "Other.woff2"]:
        (fonts / name).write_bytes(b"font")
    (fonts / "KaTeX_B.woff2").touch()
    for _ in range(2):
        build._trim_katex_fonts(tmp_path)
    assert {p.name for p in fonts.iterdir()} == {
        "KaTeX_A.woff2",
        "KaTeX_B.ttf",
        "KaTeX_B.woff2",
        "Other.ttf",
        "Other.woff2",
    }


def test_windows_cleanup_matches_contents_and_does_not_require_llvm(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "_find_llvm_strip", lambda: None)
    native = tmp_path / "native/bin"
    win32 = tmp_path / "win32"
    native.mkdir(parents=True)
    win32.mkdir()
    for folder in (native, win32):
        (folder / "avcodec.dll").write_bytes(b"same")
    (native / "different.dll").write_bytes(b"123")
    (win32 / "different.dll").write_bytes(b"456")
    (win32 / "win32api.pyd").write_bytes(b"keep")
    media.compact_windows_media(tmp_path)
    assert (win32 / "avcodec.dll").exists()
    (native / "drifox-servo-host.exe").touch()
    for _ in range(2):
        media.compact_windows_media(tmp_path)
    assert not (win32 / "avcodec.dll").exists()
    assert (native / "avcodec.dll").read_bytes() == b"same"
    assert (win32 / "different.dll").read_bytes() == b"456"
    assert (win32 / "win32api.pyd").read_bytes() == b"keep"


@pytest.mark.parametrize("signed, changed", [(True, ""), (False, ""), (False, "code"), (False, "directory")])
def test_windows_debug_strip_validates_before_replacing(tmp_path, monkeypatch, signed, changed):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    dll = tmp_path / "avcodec.dll"
    dll.write_bytes(b"code+debug")
    debug = SimpleNamespace(Name=b"/4", IMAGE_SCN_MEM_DISCARDABLE=True)

    def parse(path, fast_load):
        original = Path(path) == dll
        data = b"bad!" if changed == "code" and not original else b"code"
        text = SimpleNamespace(
            Name=b".text", VirtualAddress=4096, Misc_VirtualSize=4, Characteristics=32, get_data=lambda **kw: data
        )
        directory = SimpleNamespace(VirtualAddress=int(changed == "directory" and not original), Size=int(signed))
        header = SimpleNamespace(AddressOfEntryPoint=4096, ImageBase=0x180000000, DATA_DIRECTORY=[directory])
        return nullcontext(
            SimpleNamespace(
                FILE_HEADER=SimpleNamespace(NumberOfSymbols=2),
                OPTIONAL_HEADER=header,
                sections=[text, debug] if original else [text],
            )
        )

    def strip(args, check):
        assert check and args == ["llvm-strip", "--strip-all", "-o", str(scratch / dll.name), str(dll)]
        (scratch / dll.name).write_bytes(b"code")

    fake = SimpleNamespace(PE=parse, DIRECTORY_ENTRY={"IMAGE_DIRECTORY_ENTRY_SECURITY": 0})
    monkeypatch.setitem(sys.modules, "pefile", fake)
    monkeypatch.setattr(media.subprocess, "run", strip)
    if changed:
        with pytest.raises(ValueError, match="运行段"):
            media._strip_debug(dll, "llvm-strip", scratch)
    else:
        assert media._strip_debug(dll, "llvm-strip", scratch) == (0 if signed else 6)
    assert dll.read_bytes() == (b"code+debug" if signed or changed else b"code")
    if signed:
        assert not list(scratch.iterdir())
