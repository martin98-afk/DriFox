# -*- coding: utf-8 -*-
"""插件 pip 依赖安装器（DepsInstaller）

设计文档：docs/superpowers/specs/2026-08-27-plugin-platform-deps-design.md

职责：把 plugin.json 的 dependencies.pip 声明落盘到插件 deps/<platform>/ 目录。

安装策略（优先级）：
1. 系统 uv：`uv pip install --python <PY> --target <plugin>/deps/<platform>/ pkg...`
   uv 自管解释器下载与解析，不依赖宿主 exe 内嵌的 PyInstaller 打散 Python。
2. 回退（无 uv 或 uv 失败）：PyPI simple API 查当前平台兼容 wheel
   （win_amd64 / manylinux / macosx）→ 下载 → zipfile 解压到 deps/<platform>/。

约束：
- 宿主是 PyInstaller onedir 打包，exe 内无 pip、无完整标准库结构，
  不能向宿主环境 pip install —— 一律装进插件目录（--target 语义）。
- 失败不回滚插件本体安装（设计决策 C：自动+手动兜底），
  由调用方依据 InstallResult.missing 在 UI 显示手动重试按钮。
"""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from loguru import logger

from app.plugins.deps_loader import (  # noqa: F401 (resolve 供复用)
    current_platform_key,
    host_core_constraints,
    resolve_pip_deps,
)

# uv 安装使用的 Python 版本（与 DriFox 发版一致；uv 会按需自管下载解释器）
TARGET_PYTHON = "3.14"

PYPI_SIMPLE = "https://pypi.org/simple"
# 镜像 simple 端点约定：index_url 以 /simple 结尾直接用，否则补 /simple
DEFAULT_TIMEOUT = 120


@dataclass
class InstallResult:
    """依赖安装结果"""

    success: bool = True
    missing: List[str] = field(default_factory=list)  # 未装上的依赖规格
    log: List[str] = field(default_factory=list)  # 关键日志（UI 可展示）


def get_index_url() -> str:
    """读配置项 pip_index_url（空串回退官方源）。"""
    try:
        from app.plugins.sdk import caps_for

        read = caps_for("config.read")
        url = (read("pip_index_url") or "").strip() if read is not None else ""
        if url:
            if not url.rstrip("/").endswith("/simple"):
                url = url.rstrip("/") + "/simple"
            return url
    except Exception:
        pass
    return PYPI_SIMPLE


class DepsInstaller:
    """插件 pip 依赖安装器（uv 优先 / wheel 回退）"""

    def install(self, plugin_dir: Path, manifest: dict) -> InstallResult:
        """安装插件声明的 pip 依赖到 deps/<platform>/

        - 无声明 → 直接成功（零依赖插件零开销）
        - 依赖已就绪（deps 落地或可导入）→ 跳过
        """
        specs = resolve_pip_deps(manifest)
        if not specs:
            return InstallResult()

        missing = self._missing(plugin_dir, manifest)
        if not missing:
            return InstallResult()

        target = plugin_dir / "deps" / current_platform_key()
        target.mkdir(parents=True, exist_ok=True)

        # L1 配套：版本不满足触发的重装必须先清旧分发。uv/pip 的 --target 是覆盖
        # 写入，不删旧版本文件：0.20 → 0.28 会留着旧 dist-info 与旧模块文件，
        # import 可能命中旧代码。按 RECORD 精确删（只碰 target 内文件）。
        self._purge_stale_dists(target, missing)

        res = self._install_with_uv(missing, target)
        if res.success:
            return res
        logger.info(f"[DepsInstaller] uv 路径失败，回退 wheel 解压: {res.log[-1] if res.log else ''}")
        return self._install_with_wheels(missing, target, res)

    def _purge_stale_dists(self, target: Path, specs: List[str]) -> List[str]:
        """删掉 target 里这些包名对应的旧分发（dist-info + RECORD 列出的文件）。

        只删 target 目录内的文件（RECORD 路径可能带 ../ 或以 / 开头，一律判越界
        跳过）。命名空间包共享父目录时不受影响：RECORD 只列自己那份文件，
        空目录用 rmdir 回收，非空自然留下。

        Returns:
            被清掉的 dist-info 目录名（供日志/测试断言）。
        """
        try:
            from app.plugins.deps_loader import canonical_pkg_name
        except Exception:
            return []
        names = {canonical_pkg_name(s) for s in specs}
        names.discard("")
        if not target.is_dir() or not names:
            return []

        try:
            root = target.resolve()
        except OSError:
            return []

        purged: List[str] = []
        for entry in list(target.iterdir()):
            if not entry.name.endswith(".dist-info"):
                continue
            if canonical_pkg_name(entry.name.split("-")[0]) not in names:
                continue
            self._unlink_by_record(entry, root)
            shutil.rmtree(entry, ignore_errors=True)
            if not entry.exists():
                purged.append(entry.name)

        if purged:
            self._prune_empty_dirs(root)
            logger.info(f"[DepsInstaller] 重装前清理旧分发: {purged}")
        return purged

    @staticmethod
    def _unlink_by_record(dist_info: Path, root: Path) -> None:
        """按 dist-info/RECORD 删文件（越界路径跳过）。"""
        try:
            with (dist_info / "RECORD").open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.reader(fh))
        except OSError:
            return
        for row in rows:
            if not row:
                continue
            rel = (row[0] or "").strip()
            if not rel:
                continue
            try:
                p = (root / rel).resolve()
                if not p.is_relative_to(root) or p == root:
                    continue
                if p.is_dir() or not p.exists():
                    continue
                p.unlink()
            except (OSError, ValueError):
                continue

    @staticmethod
    def _prune_empty_dirs(root: Path) -> None:
        """自下而上回收空目录（rmdir 失败说明非空，忽略）。"""
        try:
            dirs = [p for p in root.rglob("*") if p.is_dir()]
        except OSError:
            return
        for d in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
            try:
                d.rmdir()
            except OSError:
                continue

    # ── 缺失检测 ──────────────────────────────────────────

    def _missing(self, plugin_dir: Path, manifest: dict) -> List[str]:
        from app.plugins.deps_loader import missing_pip_deps

        try:
            return missing_pip_deps(plugin_dir, manifest)
        except Exception as e:  # 检测失败按全部缺失处理（保守：宁可重装）
            logger.warning(f"[DepsInstaller] 缺失检测异常，按全量处理: {e}")
            return resolve_pip_deps(manifest)

    def _write_constraint_file(self) -> Optional[Path]:
        """把宿主核心包版本写成 pip constraint 文件（临时，调用方用后删）。

        为什么用文件：uv/pip 的 ``--constraint`` 只接受文件路径，不接受内联值。
        为什么只钉「已加载」的包：宿主没真正 import 的包，插件自带副本不会与
        宿主互传对象，钉死反而会挡住插件合理的新版本需求。
        """
        constraints = host_core_constraints()
        if not constraints:
            return None
        import os as _os
        import tempfile

        fd, cpath = tempfile.mkstemp(prefix="drifox-constraints-", suffix=".txt")
        try:
            with _os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("\n".join(constraints) + "\n")
        except OSError:
            try:
                _os.close(fd)
            except OSError:
                pass
            return None
        logger.debug(f"[DepsInstaller] 宿主核心包约束: {constraints}")
        return Path(cpath)

    def _install_with_uv(self, specs: List[str], target: Path) -> InstallResult:
        uv = shutil.which("uv")
        if not uv:
            return InstallResult(success=False, missing=specs, log=["未检测到系统 uv"])

        cmd = [
            uv,
            "pip",
            "install",
            "--python",
            TARGET_PYTHON,
            "--index-url",
            get_index_url(),
            "--target",
            str(target),
            "--quiet",
        ]
        # 宿主核心包版本钉死：插件声明 "httpx>=0.27"（无上限）时 uv 会拉最新
        # 0.29+，而宿主自带 0.28.1。两份 httpx 同存时，一侧的 Timeout 交给另一侧
        # 的 isinstance 判断会失配，被当数值传给 socket.settimeout → TypeError，
        # 再被 openai 包成 APIConnectionError("Connection error.")，表象是全部模型
        # 对话连接失败且只能重启恢复（2026-12-07 事故）。
        # 用 constraint 而非改插件清单：插件作者无需感知宿主版本。
        constraint_file: Optional[Path] = self._write_constraint_file()
        if constraint_file is not None:
            cmd.extend(["--constraint", str(constraint_file)])
        cmd.extend(specs)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                # 必须显式指定编码：uv 的报错含本地化中文（UTF-8），
                # Windows 默认按 cp936 解码会在 _readerthread 抛
                # UnicodeDecodeError，导致 stderr 变成 None、错误信息全丢。
                encoding="utf-8",
                errors="replace",
                timeout=DEFAULT_TIMEOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
            )
        except subprocess.TimeoutExpired:
            return InstallResult(success=False, missing=specs, log=[f"uv 安装超时(>{DEFAULT_TIMEOUT}s)"])
        except OSError as e:
            return InstallResult(success=False, missing=specs, log=[f"uv 启动失败: {e}"])
        finally:
            if constraint_file is not None:
                try:
                    constraint_file.unlink()
                except OSError:
                    pass

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip().splitlines()
            return InstallResult(
                success=False,
                missing=specs,
                log=[f"uv 退出码 {proc.returncode}: {err[-1] if err else ''}"],
            )
        logger.info(f"[DepsInstaller] uv 安装成功: {specs} -> {target}")
        return InstallResult(success=True, log=[f"uv 安装成功: {', '.join(specs)}"])

    # ── 路径 2：PyPI simple API + wheel 解压 ────────────────

    def _install_with_wheels(
        self, specs: List[str], target: Path, prev: InstallResult
    ) -> InstallResult:
        """无 uv / uv 失败时：逐包下载平台兼容 wheel 并解压（纯 zipfile，无 pip）。"""
        import urllib.request

        res = InstallResult(log=list(prev.log))
        tag_prefs = _platform_wheel_tags()
        index = get_index_url()

        for spec in specs:
            pkg, want_ver = _split_spec(spec)
            try:
                url, filename = _pick_wheel(index, pkg, want_ver, tag_prefs)
            except Exception as e:
                res.success = False
                res.missing.append(spec)
                res.log.append(f"{spec}: 解析 wheel 失败: {e}")
                continue
            if url is None:
                res.success = False
                res.missing.append(spec)
                res.log.append(f"{spec}: {index} 未找到兼容 wheel（平台 {current_platform_key()}）")
                continue
            try:
                logger.info(f"[DepsInstaller] 下载 {filename}")
                req = urllib.request.Request(url, headers={"User-Agent": "DriFox-deps-installer"})
                with urllib.request.urlopen(req, timeout=DEFAULT_TIMEOUT) as resp, tempfile_path(
                    filename
                ) as tmp:
                    while True:
                        chunk = resp.read(1 << 20)
                        if not chunk:
                            break
                        tmp.write(chunk)
                    tmp.flush()
                    with zipfile.ZipFile(tmp.name) as zf:
                        # 防路径穿越：拒绝绝对路径/.. 成员
                        for member in zf.namelist():
                            _m = Path(member)
                            if _m.is_absolute() or ".." in _m.parts:
                                raise ValueError(f"wheel 内非法路径: {member}")
                        zf.extractall(target)
                res.log.append(f"{spec}: 安装成功 ({filename})")
            except Exception as e:
                res.success = False
                res.missing.append(spec)
                res.log.append(f"{spec}: 下载/解压失败: {e}")

        if res.success:
            logger.info(f"[DepsInstaller] wheel 回退安装成功: {specs} -> {target}")
        return res


# ============================================================
# 辅助函数
# ============================================================


def _platform_wheel_tags() -> List[str]:
    """当前平台的 wheel 兼容 tag 优先级列表（前缀匹配，通用在前）。

    平台裁剪是硬约束：候选集只允许出现「当前 OS 的 tag + 跨 OS 通用 tag」。
    历史缺陷：无条件放入 win_{arch} 导致 Intel Mac 上 win_amd64 排第 2 位、
    压过 macosx/manylinux，装回 Windows 原生模块（.pyd）后 import 直接炸
    （gateway-feishu 的 pycryptodome 即此案例，Crypto.Util._cpuid_c 找不到
    darwin .so）。

    通用 tag（不随 OS 变化，任何平台都可能命中）：
    - py3-none-any：纯 Python wheel
    - cp{ver}-abi3：稳定 ABI wheel（跨小版本可用，如 pycryptodome 的
      cp37-abi3-macosx_10_9_universal2）
    其余 tag 一律按 sys.platform 分发，杜绝跨 OS 串台。
    """
    import platform as _pf

    arch = _pf.machine().lower()  # amd64 / x86_64 / arm64 ...
    if arch in ("x86_64", "amd64"):
        arch64 = "amd64"
        wheel_arch = "x86_64"
        glibc = "manylinux_2_17_x86_64.manylinux2014_x86_64"
    elif arch in ("arm64", "aarch64"):
        arch64 = "arm64"
        wheel_arch = "aarch64"
        glibc = "manylinux_2_17_aarch64.manylinux2014_aarch64"
    else:
        arch64 = arch
        wheel_arch = arch
        glibc = f"manylinux_{arch}"

    ver = "".join(str(v) for v in sys.version_info[:2])  # 3.14 -> "314"
    tags = [
        "py3-none-any",  # 纯 Python 最优先
        f"cp{ver}-abi3",  # 稳定 ABI 次优先（跨小版本）
        f"cp{ver}-cp{ver}",  # 精确解释器
    ]
    if sys.platform == "win32":
        # Windows：win_amd64 / win_arm64
        tags.append(f"win_{arch64}")
    elif sys.platform == "darwin":
        # macOS：universal2 优先于单架构（PyPI 上 macosx wheel 常以 universal2
        # 分发，如 pycryptodome cp37-abi3-macosx_10_9_universal2；仅匹配
        # macosx_11_0_{arch} 会漏掉这类包 → 依赖装不上）
        tags.append(f"macosx_10_9_universal2")
        tags.append(f"macosx_11_0_{arch64}")
        tags.append(f"macosx_10_15_{arch64}")
    else:
        # Linux / 其它 POSIX
        tags.append(glibc)
        tags.append(f"manylinux2014_{wheel_arch}")
        tags.append(f"linux_{arch64}")
    return tags


def _split_spec(spec: str):
    """'pkg>=1.2' -> ('pkg', '1.2')；'pkg' -> ('pkg', None)。"""
    for sep in ("==", ">=", "<=", "~=", "!=", ">", "<"):
        if sep in spec:
            pkg, ver = spec.split(sep, 1)
            return pkg.strip(), ver.strip()
    return spec.strip(), None


def _pick_wheel(
    index: str, pkg: str, want_ver: Optional[str], tag_prefs: List[str]
) -> tuple[Optional[str], str]:
    """从 simple API 选版本最新且平台兼容的 wheel。

    Returns:
        (下载 URL, 文件名)；无兼容 wheel → (None, "")
    """
    import re
    import urllib.request

    ver_cls = _version_cls()

    url = f"{index}/{pkg}/"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    files = data.get("files", [])
    best = None  # (Version, tag_rank, url, filename)
    for f in files:
        fn = f.get("filename", "")
        if not fn.endswith(".whl"):
            continue
        m = re.match(r"^[^-]+-[^-]+-[^-]+\.whl$", fn)
        if not m:
            continue
        parts = fn[:-4].split("-")
        if len(parts) < 3:
            continue
        ver_str, tag = parts[1], parts[-1]
        try:
            ver = ver_cls(ver_str)
        except Exception:
            continue
        if want_ver and not _ver_satisfies(ver_cls, ver_str, want_ver):
            continue
        rank = next((i for i, pref in enumerate(tag_prefs) if tag.startswith(pref)), None)
        if rank is None:
            continue
        if best is None or (ver, -rank) > (best[0], -best[1]):
            best = (ver, rank, f["url"], fn)
    if best is None:
        return None, ""
    return best[2], best[3]


def _version_cls():
    """packaging.version.Version（缺 packaging 时退化为字符串比较类）。"""
    try:
        from packaging.version import Version as _V

        return _V
    except ImportError:

        class _StrVer(str):
            # 字符串序近似版本序（仅排序用途，不精确不拦截）

            def __lt__(self, other):
                return str.__lt__(self, other)

            def __gt__(self, other):
                return str.__gt__(self, other)

            def __ge__(self, other):
                return not self.__lt__(other)

            def __eq__(self, other):
                return str.__eq__(self, other)

        return _StrVer


def _ver_satisfies(ver_cls, ver_str: str, want: str) -> bool:
    """宽松版本满足判断（wheel 回退路径专用，仅支持 == / >= 语义）。"""
    try:
        if want.startswith("=="):
            return ver_cls(ver_str) == ver_cls(want[2:])
        if want.startswith(">="):
            return ver_cls(ver_str) >= ver_cls(want[2:])
    except Exception:
        pass
    return True  # 无法解析的约束不拦（宁可多试）


def tempfile_path(filename: str):
    """wheel 临时文件上下文（退出自动删除）。"""
    import tempfile

    class _Ctx:
        def __init__(self):
            self._fd = tempfile.NamedTemporaryFile(
                suffix=".whl", prefix="drifox-dep-", delete=False
            )
            self.name = self._fd.name

        def __enter__(self):
            return self._fd

        def __exit__(self, *exc):
            try:
                self._fd.close()
                Path(self.name).unlink(missing_ok=True)
            except Exception:
                pass

    return _Ctx()
