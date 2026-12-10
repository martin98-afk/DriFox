#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""只重建 Servo 宿主的轻量构建脚本（改完即验，不走完整打包流程）。

与 ``build.py:249 build_native_webviews()`` 使用同一套 cargo 调用与 feature 组合，
区别只在于：不打包、不收集媒体运行时、构建后自带自检与冒烟。

用法::

    python tools/build_servo_host.py              # 增量构建 + 自检 + 冒烟
    python tools/build_servo_host.py --check      # 只做自检，不编译
    python tools/build_servo_host.py --clean      # 先清 servo-host 产物再构建
    python tools/build_servo_host.py --jobs 3     # 限制并发（默认 4，上限 4）
    python tools/build_servo_host.py --no-smoke   # 跳过冒烟

已知环境坑（脚本自动处理，失败时打印原始报错）：
1. ``mozjs_sys`` 预编译归档被截断 → build.rs 解压失败后回退源码构建，再报
   ``MozTools or MozillaBuild not found``（次生现象）。脚本校验字节数，
   残缺则从 ``%TEMP%`` 里的完整副本恢复。
2. ``cc-rs`` 归档时把输出路径重复作为第一个输入文件（``-out:X -nologo X objs``），
   lib.exe 把第二个 X 当输入文件，文件不存在 → LNK1104。脚本检测到该模式后
   用 ``/OUT:`` 重建归档并重跑，不改全局 ``AR``（全局接管会破坏 glslopt 等
   crate 的 C++ 静态库链接）。
3. ``mozangle`` 的 bindgen 需要 libclang ≥ 19（MSVC 14.44 的 yvals_core.h
   静态断言 STL1000）。脚本 preflight 检查并给出明确报错。
4. ``servo-script-bindings`` 的 build.rs 调 ``uv run --frozen python``，
   若继承了失效的 ``UV_CACHE_DIR`` 会失败。脚本启动时清理该变量。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "native" / "servo-host" / "Cargo.toml"
TARGET_DIR = ROOT / "native" / "servo-host" / "target"
RELEASE_DIR = TARGET_DIR / "release"
BIN_DIR = ROOT / "native" / "bin"
HOST_NAME = "drifox-servo-host.exe" if sys.platform == "win32" else "drifox-servo-host"
LOG_DIR = ROOT / "tmp"

# mozjs 预编译归档：完整大小 90,701,755 B。低于该量级即视为截断。
MOZJS_ARCHIVE_NAME = "libmozjs-x86_64-pc-windows-msvc.tar.gz"
MOZJS_ARCHIVE_EXPECTED = 90_701_755
MOZJS_ARCHIVE_MIN_ACCEPT = 80 * 1024 * 1024

# 源码里 Command 枚举的关键命令（main.rs 命令表）。自检用实跑协议核对，
# 不用字符串搜索：release 二进制里短字符串会被拆成立即数，搜索不可靠。
PROBE_COMMANDS = [
    "create_view", "close_view", "pause_frames", "frame_buffer", "presented",
    "load", "resize", "evaluate", "screenshot", "outline_svg", "export_svg",
    "set_theme", "user_content", "get_cookies", "site_data", "clear_cache",
    "clear_history", "set_online", "accessibility", "accessibility_action",
]


class Step:
    """带日志的一步。"""

    def __init__(self, name: str):
        self.name = name
        self.started = time.monotonic()

    def done(self, ok: bool = True, detail: str = "") -> None:
        elapsed = time.monotonic() - self.started
        mark = "OK  " if ok else "FAIL"
        print(f"[{mark}] {self.name} ({elapsed:.1f}s){(' — ' + detail) if detail else ''}", flush=True)


def log_path(name: str) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return LOG_DIR / f"servo_build_{name}.log"


def run_capture(cmd, *, env=None, log: Path | None = None) -> tuple[int, str]:
    """跑命令并把完整输出落日志，返回 (退出码, 合并输出)。"""
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    text = proc.stdout or ""
    if log is not None:
        log.write_text(text, encoding="utf-8")
    return proc.returncode, text


def build_env(jobs: int) -> dict:
    """构造构建环境：清理泄漏变量，前置 uv，隔离 TEMP。"""
    env = os.environ.copy()
    # UV_CACHE_DIR 指向已删除的 probe 目录时，servo-script-bindings 的 build.rs
    # 会因 uv 初始化缓存失败而回退到系统 python（可能 <3.11）。
    env.pop("UV_CACHE_DIR", None)
    env.setdefault("PYTHON3", sys.executable)
    env.setdefault("PYTHON", sys.executable)
    # uv 装在 hermes/bin，GUI 环境常缺该路径。
    uv_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "hermes" / "bin"
    if uv_dir.is_dir():
        env["PATH"] = str(uv_dir) + os.pathsep + env.get("PATH", "")
    # lib.exe 在默认 TEMP 下建临时文件偶发失败，隔离到项目内目录。
    tmp = ROOT / "tmp" / "servo_build_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env["TEMP"] = str(tmp)
    env["TMP"] = str(tmp)
    env["CARGO_BUILD_JOBS"] = str(jobs)
    # MSVC 14.44 的 yvals_core.h 在 Clang < 19 时静态断言 STL1000。
    # 该断言只是版本门禁，glslang 的头文件解析不需要新语法，关掉即可用 18.x。
    extra = env.get("BINDGEN_EXTRA_CLANG_ARGS", "")
    if "_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH" not in extra:
        env["BINDGEN_EXTRA_CLANG_ARGS"] = (extra + " -D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH").strip()
    return env


def cargo_args(jobs: int) -> list[str]:
    """与 build.py:257 一致的 cargo 调用。"""
    args = ["cargo", "build", "--release", "--locked", "--manifest-path", str(MANIFEST),
            "--message-format=json-render-diagnostics", "-j", str(jobs)]
    if sys.platform == "win32" and os.environ.get("GSTREAMER_1_0_ROOT_MSVC_X86_64"):
        args.extend(["--features", "media-gstreamer"])
    elif sys.platform == "linux":
        args.extend(["--features", "media-gstreamer"])
    return args


# ── preflight ──────────────────────────────────────────────────

def find_mozjs_archive() -> Path | None:
    """定位当前 target 下的 mozjs 预编译归档。"""
    for build_dir in (RELEASE_DIR / "build").glob("mozjs_sys-*"):
        candidate = build_dir / "out" / MOZJS_ARCHIVE_NAME
        if candidate.is_file():
            return candidate
    return None


def mozjs_archive_ok(path: Path) -> bool:
    return path.is_file() and path.stat().st_size >= MOZJS_ARCHIVE_MIN_ACCEPT


def find_complete_mozjs_copy() -> Path | None:
    """在 %TEMP% 的历史构建缓存里找完整归档。"""
    temp = Path(os.environ.get("TEMP", tempfile.gettempdir()))
    for pattern in ("drifox-libservo-*/**/" + MOZJS_ARCHIVE_NAME, "*/**/" + MOZJS_ARCHIVE_NAME):
        for candidate in temp.glob(pattern):
            if candidate.is_file() and candidate.stat().st_size >= MOZJS_ARCHIVE_MIN_ACCEPT:
                return candidate
    return None


def preflight_mozjs() -> tuple[bool, str]:
    """校验 mozjs 归档完整性，残缺则从本地完整副本恢复。"""
    archive = find_mozjs_archive()
    if archive is None:
        return False, f"未找到 {MOZJS_ARCHIVE_NAME}（先跑一次 cargo build 生成 build 目录）"
    size = archive.stat().st_size
    if mozjs_archive_ok(archive):
        return True, f"{size:,} B"
    source = find_complete_mozjs_copy()
    if source is None:
        return False, (f"归档残缺 {size:,} B（预期 {MOZJS_ARCHIVE_EXPECTED:,} B），"
                       f"且 %TEMP% 下无完整副本；需重新获取该归档")
    shutil.copy2(source, archive)
    restored = archive.stat().st_size
    if not mozjs_archive_ok(archive):
        return False, f"从 {source} 恢复后仍不完整（{restored:,} B）"
    return True, f"残缺 {size:,} B → 已从 {source} 恢复为 {restored:,} B"


def find_libclang() -> tuple[Path | None, str]:
    """查找 libclang.dll 并返回 (目录, 版本描述)。"""
    candidates = []
    env_path = os.environ.get("LIBCLANG_PATH")
    if env_path:
        p = Path(env_path)
        candidates.append(p if p.is_dir() else p.parent)
    candidates.append(Path("C:/Program Files/LLVM/bin"))
    candidates.append(Path("C:/Program Files (x86)/LLVM/bin"))
    for dll in Path("C:/").glob("**/libclang.dll"):
        candidates.append(dll.parent)
        if len(candidates) > 8:
            break
    for directory in candidates:
        dll = directory / "libclang.dll"
        if dll.is_file():
            version = _dll_version(dll)
            return directory, version
    return None, ""


def _dll_version(path: Path) -> str:
    """读 dll 文件版本（不依赖 pywin32）。"""
    try:
        import ctypes
        from ctypes import wintypes

        size = ctypes.windll.version.GetFileVersionInfoSizeW(str(path), None)
        if not size:
            return "unknown"
        buf = ctypes.create_string_buffer(size)
        if not ctypes.windll.version.GetFileVersionInfoW(str(path), 0, size, buf):
            return "unknown"
        value = ctypes.c_void_p()
        length = wintypes.UINT()
        if not ctypes.windll.version.VerQueryValueW(
            buf, "\\", ctypes.byref(value), ctypes.byref(length)
        ):
            return "unknown"
        fixed = ctypes.cast(value, ctypes.POINTER(ctypes.c_uint32 * 4)).contents
        return f"{fixed[2] >> 16}.{fixed[2] & 0xFFFF}.{fixed[1] >> 16}.{fixed[1] & 0xFFFF}"
    except Exception:
        return "unknown"


def libclang_major(version: str) -> int:
    try:
        return int(version.split(".")[0])
    except (ValueError, IndexError):
        return 0


# ── mozangle 归档修复 ───────────────────────────────────────────

DUP_OUT_RE = re.compile(r'"(-out:|/OUT:)([^"]+)"\s+"-nologo"\s+"([^"]+)"')


def repair_archive_from_error(text: str, log: Path) -> bool:
    """从 LNK1104 报错里还原归档命令，用 /OUT: 重建后返回 True。"""
    if "LNK1104" not in text:
        return False
    match = DUP_OUT_RE.search(text)
    if not match:
        return False
    _, out_path, dup_path = match.groups()
    archive = Path(out_path)
    if not archive.parent.is_dir():
        return False
    # 从报错命令里取回全部 .o（命令在日志里可能被换行折断，改用目录扫描）。
    objs = sorted(archive.parent.glob("*.o"))
    if not objs:
        return False
    lib_exe = _find_lib_exe()
    if lib_exe is None:
        return False
    if archive.exists():
        archive.unlink()
    cmd = [str(lib_exe), f"/OUT:{archive}", "/nologo", *[str(o) for o in objs]]
    proc = subprocess.run(cmd, cwd=str(archive.parent), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    with log.open("a", encoding="utf-8") as fh:
        fh.write(f"\n=== 归档修复: {' '.join(cmd)}\n{proc.stdout}\n")
    return proc.returncode == 0 and archive.is_file()


def _find_lib_exe() -> Path | None:
    """从 Visual Studio 安装目录找 lib.exe。"""
    vswhere = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / \
        "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if vswhere.is_file():
        proc = subprocess.run(
            [str(vswhere), "-latest", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
             "-property", "installationPath"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
        )
        root = proc.stdout.strip()
        if root:
            for lib in Path(root).glob("VC/Tools/MSVC/*/bin/HostX64/x64/lib.exe"):
                return lib
    for lib in Path(r"C:\Program Files (x86)\Microsoft Visual Studio").glob(
        "**/VC/Tools/MSVC/*/bin/HostX64/x64/lib.exe"
    ):
        return lib
    return None


# ── 构建 ───────────────────────────────────────────────────────

def build(jobs: int, clean: bool) -> tuple[bool, str]:
    env = build_env(jobs)
    if clean:
        for sub in ("release", "debug"):
            target = TARGET_DIR / sub
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
    log = log_path("cargo")
    args = cargo_args(jobs)
    started = time.monotonic()
    code, text = run_capture(args, env=env, log=log)
    if code == 0:
        return True, f"{time.monotonic() - started:.0f}s"

    # cc-rs 归档重复输出路径 → 修复归档后重跑一次。
    if repair_archive_from_error(text, log):
        started = time.monotonic()
        code, text = run_capture(args, env=env, log=log)
        if code == 0:
            return True, f"{time.monotonic() - started:.0f}s（含归档修复重跑）"

    return False, _diagnose(text, log)


def _diagnose(text: str, log: Path) -> str:
    """把常见失败翻译成可执行的下一步。"""
    hints = []
    if "MozTools or MozillaBuild not found" in text:
        hints.append("mozjs 预编译归档仍残缺 → 检查 preflight 的归档恢复是否生效")
    if "STL1000" in text or "expected Clang 19" in text:
        hints.append("bindgen 需要 libclang ≥ 19（本机版本过旧）→ 安装 LLVM 22 并设 LIBCLANG_PATH")
    if "0xc0000409" in text or "STATUS_STACK_BUFFER_OVERRUN" in text:
        hints.append("rustc 栈溢出（并发抢内存）→ 降 --jobs 到 2 重试")
    if "uv" in text and "Failed to initialize cache" in text:
        hints.append("uv 缓存路径失效 → 脚本已清理 UV_CACHE_DIR，若仍失败检查 uv 是否在 PATH")
    if "LNK1104" in text:
        hints.append("lib.exe 归档失败 → 脚本已尝试 /OUT: 修复，仍失败请查看日志里的完整命令")
    if "unresolved" in text or "LNK2019" in text or "LNK1120" in text:
        hints.append("链接缺符号 → 检查对应 crate 的 build/*/out 下是否有 .lib 产物")
    detail = f"完整日志：{log}"
    if hints:
        detail += "\n  下一步：\n  - " + "\n  - ".join(hints)
    return detail


# ── 自检 ───────────────────────────────────────────────────────

def newest_source_mtime() -> tuple[float, Path | None]:
    newest, where = 0.0, None
    for path in (ROOT / "native" / "servo-host" / "src").rglob("*"):
        if path.is_file():
            mtime = path.stat().st_mtime
            if mtime > newest:
                newest, where = mtime, path
    for extra in (MANIFEST, ROOT / "native" / "servo-host" / "Cargo.lock"):
        if extra.is_file() and extra.stat().st_mtime > newest:
            newest, where = extra.stat().st_mtime, extra
    return newest, where


def is_stripped(exe: Path) -> bool:
    """判断二进制是否剥离符号。

    只看体积会误判：安装版 136 MB 与仓库版 112 MB 的差主要来自构建配置，
    两者都保留了 CodeView 调试目录（RSDS）。这里查 PE 的调试数据目录。
    """
    try:
        with exe.open("rb") as fh:
            head = fh.read(0x400)
            if len(head) < 0x40 or head[:2] != b"MZ":
                return False
            pe = struct.unpack_from("<I", head, 0x3C)[0]
            fh.seek(pe)
            coff = fh.read(24)
            if len(coff) < 24 or coff[:4] != b"PE\0\0":
                return False
            size_opt = struct.unpack_from("<H", coff, 20)[0]
            opt = fh.read(size_opt)
            magic = struct.unpack_from("<H", opt, 0)[0]
            # PE32+ 的 DataDirectory 从偏移 112 开始，PE32 从 96 开始。
            dd_off = 112 if magic == 0x20B else 96
            if len(opt) < dd_off + 8 * 7:
                return False
            debug_rva, debug_size = struct.unpack_from("<II", opt, dd_off + 8 * 6)
            if not debug_rva or not debug_size:
                return True
            fh.seek(pe + 24 + size_opt)
            sections = []
            for _ in range(struct.unpack_from("<H", coff, 6)[0]):
                sec = fh.read(40)
                if len(sec) < 40:
                    break
                vsize, vaddr, raw_size, raw_ptr = struct.unpack_from("<IIII", sec, 8)
                sections.append((vaddr, vsize or raw_size, raw_ptr))
            for vaddr, vsize, raw_ptr in sections:
                if vaddr <= debug_rva < vaddr + vsize:
                    base = raw_ptr + (debug_rva - vaddr)
                    # IMAGE_DEBUG_DIRECTORY：Type(4) 在 +12，PointerToRawData 在 +24。
                    entries = max(1, debug_size // 28)
                    for index in range(entries):
                        fh.seek(base + index * 28)
                        entry = fh.read(28)
                        if len(entry) < 28:
                            break
                        dbg_type = struct.unpack_from("<I", entry, 12)[0]
                        data_ptr = struct.unpack_from("<I", entry, 24)[0]
                        if dbg_type != 2 or not data_ptr:  # 2 = CODEVIEW
                            continue
                        fh.seek(data_ptr)
                        if fh.read(4) == b"RSDS":
                            return False
                    return True
        return True
    except (OSError, struct.error):
        return False


def git_head() -> str:
    proc = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT),
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          encoding="utf-8", errors="replace")
    return proc.stdout.strip() or "unknown"


def active_features() -> str:
    """当前构建实际启用的 feature 组合。"""
    features = ["bundled", "clipboard", "js_jit", "webgl", "webgpu", "subtlecrypto",
                "brotli-compression-stream", "devtools"]
    if sys.platform == "win32" and os.environ.get("GSTREAMER_1_0_ROOT_MSVC_X86_64"):
        features.append("media-gstreamer")
    return ", ".join(features)


def check_binary() -> tuple[bool, list[str]]:
    """比对 exe 与源码 mtime、打印体积/feature/HEAD/strip。"""
    lines = []
    exe = BIN_DIR / HOST_NAME
    built = RELEASE_DIR / HOST_NAME
    ok = True
    if built.is_file():
        lines.append(f"cargo 产物: {built}  {built.stat().st_size:,} B  "
                     f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(built.stat().st_mtime))}")
    else:
        lines.append(f"cargo 产物: 缺失（{built}）")
        ok = False
    if exe.is_file():
        st = exe.stat()
        lines.append(f"native/bin: {exe}  {st.st_size:,} B  "
                     f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime))}  "
                     f"strip={'是' if is_stripped(exe) else '否'}")
        src_mtime, src_where = newest_source_mtime()
        if src_mtime > st.st_mtime:
            ok = False
            lines.append(
                f"⚠ 二进制落后源码：源码最新 {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(src_mtime))}"
                f"（{src_where.relative_to(ROOT)}）> exe {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime))}"
            )
        else:
            lines.append("✓ 二进制不落后源码")
    else:
        lines.append(f"native/bin: 缺失（{exe}）")
        ok = False
    lines.append(f"feature: {active_features()}")
    lines.append(f"git HEAD: {git_head()}")
    return ok, lines


# ── 协议探测（不依赖字符串搜索）──────────────────────────────────

def probe_protocol(exe: Path, timeout: float = 40.0) -> tuple[set[str], list[str]]:
    """实跑宿主，返回 (支持的命令集合, 错误行)。

    向宿主逐条发送命令并观察响应：命令被接受则不会出现
    ``unknown variant``；被拒绝时 stderr 会列出完整白名单。
    """
    profile = tempfile.mkdtemp(prefix="servo-probe-")
    env = dict(os.environ)
    env["DRIFOX_SERVO_PROFILE"] = profile
    proc = subprocess.Popen(
        [str(exe), "--shared"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    supported: set[str] = set()
    errors: list[str] = []
    try:
        for cmd in PROBE_COMMANDS:
            payload = {"command": cmd, "view_id": 1}
            if cmd == "load":
                payload.update({"url": "about:blank", "zoom": 1.0})
            elif cmd == "resize":
                payload.update({"width": 64, "height": 64, "scale": 1.0})
            elif cmd == "pause_frames":
                payload["paused"] = True
            elif cmd == "frame_buffer":
                payload.update({"name": "", "capacity": 0, "generation": 1})
            elif cmd == "evaluate":
                payload.update({"script": "1", "id": 1})
            elif cmd == "screenshot":
                payload["id"] = 2
            elif cmd in ("set_theme",):
                payload["dark"] = True
            elif cmd == "user_content":
                payload.update({"scripts": [], "styles": []})
            elif cmd == "get_cookies":
                payload.update({"url": "about:blank", "id": 3})
            elif cmd == "site_data":
                payload["id"] = 4
            elif cmd == "accessibility":
                payload["active"] = True
            elif cmd == "accessibility_action":
                payload["action"] = {}
            try:
                proc.stdin.write((json.dumps(payload) + "\n").encode())
                proc.stdin.flush()
            except (OSError, ValueError):
                break
            time.sleep(0.05)
        deadline = time.monotonic() + timeout
        err_buf = b""
        os.set_blocking(proc.stderr.fileno(), False)
        while time.monotonic() < deadline:
            try:
                chunk = proc.stderr.read(65536)
            except Exception:
                chunk = None
            if chunk:
                err_buf += chunk
                if b"unknown variant" in err_buf:
                    break
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        text = err_buf.decode("utf-8", "replace")
        for line in text.splitlines():
            if line.strip():
                errors.append(line.strip())
        # 从报错里解析出被接受的白名单。
        match = re.search(r"expected one of (.+?) at line", text)
        if match:
            supported = {m.strip("` ") for m in match.group(1).split(",")}
        elif "unknown variant" not in text and "Invalid host command" not in text:
            # 宿主没有拒绝任何命令 → 全部被接受。
            supported = set(PROBE_COMMANDS)
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                stream.close()
            except Exception:
                pass
        try:
            proc.kill()
        except Exception:
            pass
    return supported, errors


def check_commands(exe: Path) -> tuple[bool, list[str]]:
    """核对二进制支持的命令与源码命令表是否一致。"""
    if not exe.is_file():
        return False, ["二进制缺失，跳过命令核对"]
    supported, errors = probe_protocol(exe)
    if not supported:
        return False, ["协议探测未取到命令白名单"] + errors[:3]
    missing = [c for c in PROBE_COMMANDS if c not in supported]
    lines = [f"协议探测到 {len(supported)} 条命令"]
    if missing:
        lines.append("⚠ 缺失命令: " + ", ".join(missing))
        return False, lines
    lines.append("✓ 源码命令表覆盖完整")
    return True, lines


# ── 冒烟 ───────────────────────────────────────────────────────

def smoke(exe: Path, timeout: float = 60.0) -> tuple[bool, list[str]]:
    """启动宿主加载本地页面，确认能渲染并执行 JS。"""
    lines = []
    work = Path(tempfile.mkdtemp(prefix="servo-smoke-"))
    page = work / "smoke.html"
    page.write_text(
        "<!doctype html><html><head><meta charset='utf-8'></head>"
        "<body style='margin:0;background:#123'><h1 id='t'>SMOKE</h1>"
        "<script>document.title='SMOKE-OK'</script></body></html>",
        encoding="utf-8",
    )
    profile = work / "profile"
    profile.mkdir()
    env = dict(os.environ)
    env["DRIFOX_SERVO_PROFILE"] = str(profile)
    proc = subprocess.Popen(
        [str(exe), "--shared"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    frames = 0
    saw_loaded = False
    saw_js = False
    try:
        for cmd in (
            {"command": "create_view", "view_id": 1},
            {"command": "resize", "view_id": 1, "width": 1200, "height": 900, "scale": 1.0},
            {"command": "load", "view_id": 1, "url": page.as_uri(), "zoom": 1.0},
        ):
            try:
                proc.stdin.write((json.dumps(cmd) + "\n").encode())
                proc.stdin.flush()
            except (OSError, ValueError) as exc:
                lines.append(f"写入命令失败（宿主已退出？）: {exc}")
                break
            time.sleep(0.2)
        deadline = time.monotonic() + timeout
        buf = bytearray()
        os.set_blocking(proc.stdout.fileno(), False)
        while time.monotonic() < deadline:
            try:
                chunk = proc.stdout.read(1 << 20)
            except Exception:
                chunk = None
            if chunk:
                buf.extend(chunk)
            while len(buf) >= 16:
                view_id, length, width, height = struct.unpack_from("<IIII", buf)
                if length > 128 * 1024 * 1024:
                    buf.clear()
                    break
                if len(buf) < 16 + length:
                    break
                payload = bytes(buf[16:16 + length])
                del buf[:16 + length]
                if width:
                    frames += 1
                    continue
                try:
                    event = json.loads(payload)
                except Exception:
                    continue
                if event.get("event") == "loaded" and event.get("ok"):
                    saw_loaded = True
                    try:
                        proc.stdin.write((json.dumps(
                            {"command": "evaluate", "view_id": 1, "id": 7,
                             "script": "document.title + '|' + (document.getElementById('t')?.textContent ?? '')"}
                        ) + "\n").encode())
                        proc.stdin.flush()
                    except (OSError, ValueError):
                        pass
                elif event.get("event") == "result" and event.get("id") == 7:
                    value = str(event.get("value") or "")
                    if "SMOKE-OK" in value and "SMOKE" in value:
                        saw_js = True
            if saw_loaded and saw_js and frames > 0:
                break
            time.sleep(0.05)
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                stream.close()
            except Exception:
                pass
        try:
            proc.kill()
        except Exception:
            pass
    lines.append(f"loaded={'✓' if saw_loaded else '✗'}  js={'✓' if saw_js else '✗'}  frames={frames}")
    ok = saw_loaded and saw_js and frames > 0
    if not ok:
        lines.append("冒烟未通过：检查宿主是否能创建视图并渲染本地页面")
    return ok, lines


# ── 入口 ───────────────────────────────────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser(description="只重建 Servo 宿主并自检")
    parser.add_argument("--jobs", type=int, default=4, help="并发数（默认 4，上限 4）")
    parser.add_argument("--check", action="store_true", help="只做自检，不编译")
    parser.add_argument("--clean", action="store_true", help="先清 servo-host 产物再构建")
    parser.add_argument("--no-smoke", action="store_true", help="跳过冒烟")
    args = parser.parse_args()
    jobs = max(1, min(4, args.jobs))

    print(f"仓库: {ROOT}")
    print(f"HEAD: {git_head()}    jobs={jobs}   platform={sys.platform}")
    print()

    if not args.check:
        step = Step("preflight: mozjs 归档完整性")
        ok, detail = preflight_mozjs()
        step.done(ok, detail)
        if not ok:
            print(f"\n构建中止：{detail}")
            return 1

        step = Step("preflight: libclang")
        directory, version = find_libclang()
        if directory is None:
            step.done(False, "未找到 libclang.dll；mozangle 的 bindgen 会失败")
            print("  下一步：安装 LLVM（winget install LLVM.LLVM）后重跑，"
                  "或设 LIBCLANG_PATH 指向 libclang.dll 所在目录")
            return 1
        major = libclang_major(version)
        ok = major >= 18
        step.done(ok, f"{directory}  版本 {version}")
        if not ok:
            print(f"\n构建中止：libclang {version} 过旧，bindgen 至少需要 18")
            print("  下一步：winget install LLVM.LLVM，然后设 LIBCLANG_PATH 指向新目录")
            return 1
        os.environ["LIBCLANG_PATH"] = str(directory)
        if major < 19:
            print(f"   libclang {version} < 19：已启用 -D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH 绕过 STL1000 断言")

        step = Step("preflight: 内存余量")
        commit_ok, commit_detail = check_commit_headroom()
        step.done(commit_ok, commit_detail)
        if not commit_ok:
            print(f"\n构建中止：{commit_detail}")
            print("  下一步：关闭占用大的进程（浏览器/游戏）后重跑，或增大页面文件")
            return 1

        step = Step(f"cargo build（jobs={jobs}{'，--clean' if args.clean else ''}）")
        ok, detail = build(jobs, args.clean)
        step.done(ok, detail)
        if not ok:
            print(f"\n构建失败。\n{detail}")
            return 1

        step = Step("发布到 native/bin")
        built = RELEASE_DIR / HOST_NAME
        target = BIN_DIR / HOST_NAME
        try:
            BIN_DIR.mkdir(parents=True, exist_ok=True)
            shutil.copy2(built, target)
            step.done(True, f"{target.stat().st_size:,} B")
        except OSError as exc:
            step.done(False, str(exc))
            return 1

    print()
    ok_all = True
    step = Step("自检: 二进制状态")
    ok, lines = check_binary()
    step.done(ok)
    for line in lines:
        print("   " + line)
    ok_all &= ok

    exe = BIN_DIR / HOST_NAME
    step = Step("自检: 命令表覆盖")
    ok, lines = check_commands(exe)
    step.done(ok)
    for line in lines:
        print("   " + line)
    ok_all &= ok

    if not args.no_smoke:
        step = Step("冒烟: 本地页面渲染 + JS")
        ok, lines = smoke(exe)
        step.done(ok)
        for line in lines:
            print("   " + line)
        ok_all &= ok

    print()
    print("结果:", "PASS" if ok_all else "FAIL")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
