"""首次连接按需准备 Tailscale。只安装随插件版本固定并校验过的发行包。"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib import request
from urllib.parse import urlsplit

from .tailscale import DOWNLOAD, RouteError, executable

# 发行校验值来自 Homebrew formula API 与 pkgs.tailscale.com/stable 的 .sha256。
_MAC = {
    27: "4adb294560d845e9885dae9e132056e641f254e2301ada556da110446152c647",
    26: "95fc034974089609b651537758bde0874a4afe3b397352aaa89cd2c400c3d51b",
    15: "b52ac0f4713fe7d1c95e6d3528cc366194989803a58f794715c3507650aafec9",
}
_LINUX = {
    "amd64": "c5913f5e0ffe507759df6bdc318c6668b808dd798dd48ccdb085403c3b702eb7",
    "arm64": "76acc25127c51ea02241030e996e986144d8b9e1097140bba84bd37853ed0c28",
}
_WINDOWS = {
    "amd64": "9b7bef47bc3b6eb717118fc591413321eb0737c59b801c5347ec71dd25cab38b",
    "arm64": "a1eee062b29e7cb4464e212d29aa7f2c7dad526ba2ac710d1d8070515e0b0e99",
}
_STABLE = "https://pkgs.tailscale.com/stable/"
_BOTTLE = "https://ghcr.io/v2/homebrew/core/tailscale/blobs/sha256:"
_TOKEN = "https://ghcr.io/token?service=ghcr.io&scope=repository:homebrew/core/tailscale:pull"
_LIMIT = 220 * 1024 * 1024
_INSTALL = threading.Lock()


@dataclass(frozen=True)
class Release:
    name: str
    digest: str
    prefix: str = ""

    @property
    def url(self):
        return _BOTTLE + self.digest if self.name == "tailscale.bottle.tgz" else _STABLE + self.name


def release(system, machine, mac=0):
    arch = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(machine.lower())
    if not arch:
        return None
    if system == "darwin":
        if arch == "arm64" and mac >= 15:
            digest = next(v for k, v in _MAC.items() if mac >= k)
            return Release("tailscale.bottle.tgz", digest, "tailscale/1.106.7/bin/")
        return Release(
            "Tailscale-1.106.7-macos.pkg", "f780fb344d96867fea5ba880237c632748454b100d13ac0fe8785d7fedb6859d"
        )
    if system == "linux":
        name = f"tailscale_1.106.6_{arch}"
        return Release(name + ".tgz", _LINUX[arch], name + "/")
    if system == "win32":
        return Release(f"tailscale-setup-1.106.6-{arch}.msi", _WINDOWS[arch])
    return None


def current_release():
    mac = int(platform.mac_ver()[0].split(".")[0] or 0) if sys.platform == "darwin" else 0
    return release(sys.platform, platform.machine(), mac)


class _RegistryRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if (
            dest.scheme != "https"
            or dest.username is not None
            or dest.hostname
            not in (
                "ghcr.io",
                "pkg-containers.githubusercontent.com",
                "pkgs.tailscale.com",
            )
        ):
            raise RouteError("下载地址有变，请更新 DriFox 或使用已安装的 Tailscale。", DOWNLOAD)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(pkg, dest, cancel, report):
    proxies = request.getproxies()
    system = getattr(request, "getproxies_macosx_sysconf", None)
    if system and set(proxies) == {"no"}:
        proxies = {**system(), **proxies}
    opener = request.build_opener(request.ProxyHandler(proxies), _RegistryRedirect())
    req = request.Request(pkg.url)
    if pkg.url.startswith(_BOTTLE):
        # 公开容器仓库的匿名只读令牌只随首次请求发送，不能带到 CDN。
        with opener.open(_TOKEN, timeout=12) as res:
            token = json.loads(res.read(32768)).get("token")
        if not token:
            raise OSError("匿名下载授权失败")
        req.add_unredirected_header("Authorization", "Bearer " + token)
    digest = hashlib.sha256()
    start = time.monotonic()
    size = 0
    with opener.open(req, timeout=20) as res, dest.open("wb") as target:
        total = int(res.headers.get("Content-Length") or 0)
        if total > _LIMIT:
            raise RouteError("组件包大小异常，已取消安装。")
        while block := res.read(256 * 1024):
            if cancel.is_set():
                raise RouteError("连接已取消")
            if time.monotonic() - start > 1200:
                raise TimeoutError
            size += len(block)
            if size > _LIMIT:
                raise RouteError("组件包大小异常，已取消安装。")
            digest.update(block)
            target.write(block)
            amount = f"{min(100, size * 100 // total)}%" if total else f"{size / 1048576:.1f} MB"
            report(f"正在下载 Tailscale · {amount}")
    if (total and total != size) or digest.hexdigest() != pkg.digest:
        raise RouteError("组件完整性校验未通过，已丢弃下载文件。请重试。")


def _unpack(pkg, archive, dest, cancel):
    # 只读两个固定路径的普通文件和许可。归档中的路径、链接和权限不会用于写盘。
    dest.mkdir(mode=0o700)
    missing = {"tailscale", "tailscaled"}
    with tarfile.open(archive, mode="r|gz") as src:
        for member in src:
            if cancel.is_set():
                raise RouteError("连接已取消")
            name = member.name.rsplit("/", 1)[-1]
            if member.name not in (
                pkg.prefix + "tailscale",
                pkg.prefix + "tailscaled",
                pkg.prefix.removesuffix("bin/") + "LICENSE",
            ):
                continue
            if not member.isfile() or not 0 < member.size < 128 * 1024**2:
                raise RouteError("组件文件异常，安装已取消。")
            path = dest / name
            with src.extractfile(member) as reader, path.open("xb") as target:
                shutil.copyfileobj(reader, target)
            if name in missing:
                path.chmod(0o700)
                missing.remove(name)
    if missing:
        raise RouteError("下载包缺少运行组件，请重试。", DOWNLOAD)


def _launch_installer(path, cancel, report):
    report("请在系统安装窗口中确认安装，完成后会自动继续。")
    if sys.platform == "win32":
        os.startfile(str(path))
    else:
        subprocess.run(["/usr/bin/open", str(path)], check=True, timeout=15)
    until = time.monotonic() + 300
    while not cancel.wait(1):
        if executable(None)[0]:
            return
        if time.monotonic() >= until:
            raise RouteError("未检测到安装完成。安装后再次点击连接即可。", DOWNLOAD)
    raise RouteError("连接已取消")


def prepare(folder, cancel, report):
    """下载与解包在后台执行。只在全部校验完成后发布目录，不覆盖已有节点状态。"""
    pkg = current_release()
    if not pkg or not folder:
        raise RouteError("请先安装 Tailscale，或使用同一 Wi-Fi 连接。", DOWNLOAD)
    folder = Path(folder).resolve()
    while not _INSTALL.acquire(timeout=0.2):
        if cancel.is_set():
            raise RouteError("连接已取消")
    try:
        if cancel.is_set():
            raise RouteError("连接已取消")
        existing = executable(folder)
        if existing[0]:
            return existing
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder, prefix=".download-", ignore_cleanup_errors=True) as tmp:
            archive = Path(tmp) / pkg.name
            for attempt in range(2):
                report("首次连接，正在获取 Tailscale…" if not attempt else "下载暂时中断，正在重试…")
                try:
                    _download(pkg, archive, cancel, report)
                    break
                except (OSError, ValueError, http.client.HTTPException) as exc:
                    if attempt or cancel.wait(1):
                        raise RouteError("下载失败，请检查网络后重试，或手动安装 Tailscale。", DOWNLOAD) from exc
            if cancel.is_set():
                raise RouteError("连接已取消")
            if pkg.prefix:
                report("校验通过，正在准备独立节点…")
                staging = Path(tmp) / "bin"
                _unpack(pkg, archive, staging, cancel)
                target = folder / "tailscale"
                target.mkdir(mode=0o700, exist_ok=True)
                if cancel.is_set():
                    raise RouteError("连接已取消")
                if not executable(folder)[0]:
                    staging.rename(target / "bin")
            else:
                _launch_installer(archive, cancel, report)
        cli, managed = executable(folder)
        if not cli:
            raise RouteError("未找到 Tailscale，请完成安装后重试。", DOWNLOAD)
        return cli, managed
    except (OSError, tarfile.TarError, subprocess.SubprocessError) as exc:
        raise RouteError("组件安装未完成，请检查磁盘空间与权限后重试。", DOWNLOAD) from exc
    finally:
        _INSTALL.release()
