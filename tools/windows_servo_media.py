"""为 Windows Servo 媒体宿主收集独立运行所需的 GStreamer DLL 和许可证。"""

import filecmp
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def collect_media_runtime(host: Path, sdk: Path, servo_source: Path):
    import pefile

    files = {host}
    plugins = sdk / "lib" / "gstreamer-1.0"
    # 使用与本次编译同一版 Servo 的插件清单；上游格式是带行注释和末尾逗号的数组。
    for platform in ("common", "windows"):
        manifest = servo_source / "gstreamer_plugin_lists" / f"{platform}.rs.in"
        lines = (line.partition("//")[0].strip() for line in manifest.read_text(encoding="utf-8").splitlines())
        names = json.loads("".join(lines).replace(",]", "]"))
        files.update(plugins / f"{name}.dll" for name in names)

    pending = list(files)
    imports = [
        pefile.DIRECTORY_ENTRY[key] for key in ("IMAGE_DIRECTORY_ENTRY_IMPORT", "IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT")
    ]
    while pending:
        with pefile.PE(str(pending.pop()), fast_load=True) as pe:
            pe.parse_data_directories(directories=imports)
            for group in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT"):
                for entry in getattr(pe, group, ()):
                    dependency = sdk / "bin" / entry.dll.decode("ascii")
                    if dependency.is_file() and dependency not in files:
                        files.add(dependency)
                        pending.append(dependency)

    # 同目录部署让 Windows 按宿主自身的位置加载库，避免改变主程序 DLL 搜索路径。
    runtime = [(f"native/bin/{file.name}", str(file), "DATA") for file in sorted(files)]
    licenses = sdk / "share" / "licenses"
    if not licenses.is_dir():
        raise FileNotFoundError(licenses)
    runtime.extend(
        (f"native/bin/licenses/{file.relative_to(licenses).as_posix()}", str(file), "DATA")
        for file in sorted(licenses.rglob("*"))
        if file.is_file()
    )
    return runtime


def _find_llvm_strip() -> str | None:
    clang = os.environ.get("CLANG_PATH")
    if clang:
        sibling = Path(clang).with_name("llvm-strip.exe")
        if sibling.is_file():
            return str(sibling)
    return shutil.which("llvm-strip")


def _runtime_image(pe):
    header = pe.OPTIONAL_HEADER
    directories = [(item.VirtualAddress, item.Size) for item in header.DATA_DIRECTORY]
    # MinGW 的 DWARF 段使用 COFF 长名称，文件对齐的填充字节不属于加载内容。
    sections = [
        (
            section.Name,
            section.VirtualAddress,
            section.Misc_VirtualSize,
            section.Characteristics,
            section.get_data(ignore_padding=True),
        )
        for section in pe.sections
        if not (section.Name.startswith(b"/") and section.IMAGE_SCN_MEM_DISCARDABLE)
    ]
    return header.AddressOfEntryPoint, header.ImageBase, directories, sections


def _strip_debug(dll: Path, tool: str, scratch: Path) -> int:
    """只处理带 COFF 调试段的未签名运行库，原文件在校验完成后才替换。"""
    import pefile

    output = scratch / dll.name
    with pefile.PE(str(dll), fast_load=True) as original:
        security = pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_SECURITY"]
        if original.OPTIONAL_HEADER.DATA_DIRECTORY[security].Size or not original.FILE_HEADER.NumberOfSymbols:
            return 0
        if not any(s.Name.startswith(b"/") and s.IMAGE_SCN_MEM_DISCARDABLE for s in original.sections):
            return 0
        subprocess.run([tool, "--strip-all", "-o", str(output), str(dll)], check=True)
        saving = dll.stat().st_size - output.stat().st_size
        if saving <= 0:
            return 0
        with pefile.PE(str(output), fast_load=True) as stripped:
            if _runtime_image(original) != _runtime_image(stripped):
                raise ValueError(f"清理调试信息改变了 {dll.name} 的运行段")
    output.replace(dll)
    return saving


def compact_windows_media(internal: Path) -> None:
    """只修改发行副本。Servo 独立进程从自身所在的 native/bin 加载媒体库。"""
    media = internal / "native/bin"
    if not (media / "drifox-servo-host.exe").is_file() or media.is_symlink():
        return
    libraries = [p for p in media.glob("*.dll") if p.is_file() and not p.is_symlink()]
    duplicate_bytes = 0
    for dll in libraries:
        # PyInstaller 在解析间接依赖时可能将同一 DLL 再放进 pywin32 的目录。
        duplicate = internal / "win32" / dll.name
        if duplicate.parent.is_symlink() or duplicate.is_symlink():
            continue
        if duplicate.is_file() and filecmp.cmp(dll, duplicate, shallow=False):
            duplicate_bytes += duplicate.stat().st_size
            duplicate.unlink()
    print(f"  [Servo] 移除重复 DLL {duplicate_bytes / 2**20:.2f} MiB")

    tool = _find_llvm_strip()
    if not tool:
        print("  [Servo] 未找到 llvm-strip，保留 DLL 调试信息")
        return
    with tempfile.TemporaryDirectory(dir=internal) as tmp:
        saving = sum(_strip_debug(dll, tool, Path(tmp)) for dll in libraries)
    print(f"  [Servo] 移除调试信息和 COFF 符号 {saving / 2**20:.2f} MiB")
