"""独立节点或已安装的 Tailscale 客户端。只管理本插件持有的前台共享进程。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

DOWNLOAD = "https://tailscale.com/download"
_PROCESS = {"stdin": subprocess.DEVNULL, "stderr": subprocess.STDOUT, "text": True, "errors": "replace"}
if os.name == "nt":
    _PROCESS["creationflags"] = subprocess.CREATE_NO_WINDOW


class RouteError(Exception):
    """可展示的状态，不向界面或日志输出命令原文。"""

    def __init__(self, message, link=""):
        super().__init__(message)
        self.link = link


def executable(folder):
    """数据目录可选安装独立用户态组件，系统客户端无需重复安装。"""
    if folder and os.name != "nt":
        runtime = Path(folder).resolve() / "tailscale"
        for binary in (runtime / "bin", runtime):
            if all(
                (binary / name).is_file() and os.access(binary / name, os.X_OK) for name in ("tailscale", "tailscaled")
            ):
                return str(binary / "tailscale"), runtime
    paths = [shutil.which("tailscale")]
    if sys.platform == "darwin":
        paths.extend(
            (
                "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                "/opt/homebrew/bin/tailscale",
                "/usr/local/bin/tailscale",
            )
        )
    elif os.name == "nt":
        paths.append(str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale/tailscale.exe"))
    else:
        paths.extend(("/usr/bin/tailscale", "/usr/local/bin/tailscale"))
    return next((p for p in paths if p and os.path.isfile(p) and os.access(p, os.X_OK)), ""), None


def choose_route(mode, status):
    if mode != "auto":
        return mode
    # 中继节点也出现在 Peer 中，不可把它们当作已登录的远端设备。
    peers = (status.get("Peer") or {}).values()
    if any(p.get("Online") and p.get("OS") and not p.get("ExitNode") for p in peers):
        return "serve"
    return "funnel"


def available_port(config):
    used = set()
    for entry in [config, *(config.get("Foreground") or {}).values()]:
        used.update(str(p) for p in entry.get("TCP") or {})
        for key in ("Web", "AllowFunnel"):
            used.update(host.rsplit(":", 1)[-1] for host in entry.get(key) or {})
    for port in (443, 8443, 10000):
        if str(port) not in used:
            return port
    raise RouteError("Tailscale 的三个 HTTPS 端口均已使用。请先关闭一个共享，或使用同一 Wi-Fi。")


def login_url(value):
    match = re.search(r"https://login\.tailscale\.com/(?:a/[\w-]+|f/(?:serve|funnel)\?node=[\w-]+)", value)
    return match.group() if match else ""


def stop_process(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=1)
    except OSError:
        pass


class Client:
    def __init__(self, folder, cancel, report):
        self.cancel = cancel
        self.report = report
        self.daemon = self.share = self.login = None
        self.data_dir = folder
        self.cli, self.folder = executable(folder)
        self.args = [self.cli]
        self.lock = threading.Lock()

    def _spawn(self, args, *, read=False):
        if self.cancel.is_set():
            raise RouteError("连接已取消")
        return subprocess.Popen(
            args, cwd=self.folder, stdout=subprocess.PIPE if read else subprocess.DEVNULL, **_PROCESS
        )

    def query(self, *args, timeout=5):
        if self.cancel.is_set():
            raise RouteError("连接已取消")
        try:
            result = subprocess.run(
                [*self.args, *args, "--json"], cwd=self.folder, timeout=timeout, stdout=subprocess.PIPE, **_PROCESS
            )
            data = json.loads(result.stdout)
            if result.returncode == 0 and isinstance(data, dict):
                return data
        except OSError, ValueError, subprocess.TimeoutExpired:
            pass
        raise RouteError("无法联系 Tailscale，请启动客户端并确认已登录。")

    def connect(self):
        installed_now = not self.cli
        if installed_now:
            from .provision import prepare

            self.cli, self.folder = prepare(self.data_dir, self.cancel, self.report)
            self.args = [self.cli]
        if self.folder:
            self.sock = self.folder / "node.sock"
            # macOS 的 Unix 套接字路径上限很短，安装版数据目录可能已超过上限。
            self.args.append("--socket=node.sock")
            self._start_node()
        elif installed_now and sys.platform == "darwin":
            subprocess.Popen(["/usr/bin/open", "-a", "Tailscale"], **_PROCESS, stdout=subprocess.DEVNULL)
        self.report("正在启动 Tailscale…")
        status = self._wait_client(installed_now)
        if status.get("BackendState") != "Running":
            status = self._login(status)
        host = (status.get("Self") or {}).get("DNSName", "").rstrip(".").lower()
        if not re.fullmatch(r"[a-z0-9-]+\.[a-z0-9-]+\.ts\.net", host):
            raise RouteError("未获得 Tailscale 域名，请确认已开启 MagicDNS。")
        return status, host

    def _wait_client(self, installed_now):
        until = time.monotonic() + (90 if installed_now else 5)
        while not self.cancel.is_set():
            try:
                return self.query("status")
            except RouteError:
                if self.folder or time.monotonic() >= until:
                    raise
                self.report("等待 Tailscale 客户端启动，请完成系统提示的权限确认。")
                self.cancel.wait(1)
        raise RouteError("连接已取消")

    def _login(self, status):
        until = time.monotonic() + 300
        while not self.cancel.is_set():
            state = status.get("BackendState")
            if state == "Running":
                return status
            auth = login_url(status.get("AuthURL") or "")
            if not self.login and not auth and (self.folder or state == "NeedsLogin"):
                options = (
                    ["--hostname=drifox-chat", "--accept-routes=false", "--accept-dns=false"] if self.folder else []
                )
                with self.lock:
                    self.login = self._spawn([*self.args, "up", *options, "--timeout=5m"])
            if time.monotonic() >= until or (self.login and self.login.poll() not in (0, None)):
                raise RouteError("等待登录超时或被取消，请重新连接。")
            if state == "NeedsMachineAuth":
                self.report("此专网要求管理员批准新设备，批准后将自动连接。")
            elif auth:
                self.report("请在浏览器中登录并授权此电脑，完成后会自动继续。", auth)
            elif not self.folder and state == "Stopped":
                self.report("请在 Tailscale 客户端打开连接，随后将自动继续。")
            else:
                self.report("正在连接 Tailscale…")
            if not self.cancel.wait(0.75):
                status = self.query("status")
        raise RouteError("连接已取消")

    def _start_node(self):
        if self.sock.exists():
            try:
                self.query("status", timeout=1)
                return
            except RouteError:
                pass
        self.folder.chmod(0o700)
        state = self.folder / "state"
        state.mkdir(mode=0o700, exist_ok=True)
        state.chmod(0o700)
        with self.lock:
            self.daemon = self._spawn(
                [
                    str(Path(self.cli).with_name("tailscaled")),
                    "--tun=userspace-networking",
                    "--state=" + str(state / "node.state"),
                    "--statedir=" + str(state),
                    "--socket=node.sock",
                    "--port=0",
                    "--no-logs-no-support",
                ]
            )
        for _ in range(60):
            if self.cancel.wait(0.1) or self.daemon.poll() is not None:
                break
            if self.sock.exists():
                try:
                    self.query("status", timeout=1)
                    return
                except RouteError:
                    pass
        raise RouteError("无法启动独立的 Tailscale 节点，请检查本机组件。")

    def publish(self, route, host, port):
        scheme_port = available_port(self.query("serve", "status"))
        url = "https://" + host + (":" + str(scheme_port) if scheme_port != 443 else "") + "/"
        with self.lock:
            # 前台模式跟随子进程生命周期，不写永久共享，也不重置别人的规则。
            self.share = proc = self._spawn(
                [*self.args, route, f"--https={scheme_port}", f"http://127.0.0.1:{port}"], read=True
            )
        ready = threading.Event()
        authorization = threading.Event()

        def read():
            with proc.stdout as lines:
                for line in lines:
                    link = login_url(line)
                    if link:
                        authorization.set()
                        self.report(
                            "需在 Tailscale 中启用 HTTPS 和公网访问。"
                            if route == "funnel"
                            else "需在 Tailscale 中启用 HTTPS。",
                            link,
                        )
                    if line.strip().rstrip("/") == url.rstrip("/"):
                        ready.set()

        threading.Thread(target=read, daemon=True, name="remote-route-output").start()
        start = time.monotonic()
        while not self.cancel.wait(0.1):
            if proc.poll() is not None:
                raise RouteError("Tailscale 未能开启共享，请检查授权或端口占用后重试。")
            if ready.is_set():
                return url
            if time.monotonic() - start > (300 if authorization.is_set() else 20):
                raise RouteError("等待 Tailscale 授权超时，请重试。")
        raise RouteError("连接已取消")

    def close(self):
        with self.lock:
            for proc in (self.share, self.login, self.daemon):
                stop_process(proc)
