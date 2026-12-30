"""远程线路。按用户选择开启专网或公网，校验完成后才允许分享。"""

from __future__ import annotations

import secrets
import threading
import time
from http.client import HTTPException

from .probe import private_probe, public_probe
from .tailscale import Client, RouteError, choose_route, executable

_START_TIMEOUT = 90


class RemoteRoutes:
    def __init__(self, folder, on_ready=None):
        self.instance = secrets.token_hex(16)
        self._folder = folder
        self._on_ready = on_ready
        self._lock = threading.RLock()
        self._job = None
        self._request = None
        self._client = None
        self._url = self._status = self.route = self.action_url = ""
        self.automatic = False

    def installed(self):
        return bool(executable(self._folder())[0])

    def snapshot(self):
        with self._lock:
            return self._job is not None, self._url, self._status

    def start(self, port, mode):
        if mode not in ("auto", "serve", "funnel"):
            raise ValueError("未知连接方式")
        with self._lock:
            if self._job is not None and self._request == (port, mode) and not (self._url and mode == "auto"):
                return
        self.stop()
        with self._lock:
            self._request = (port, mode)
            job = self._job = threading.Event()
            self.route = mode
            self.automatic = mode == "auto"
            self._status = "正在检查 Tailscale 和在线设备…"
        threading.Thread(target=self._run, args=(job, port, mode), name="remote-route", daemon=True).start()

    def _run(self, job, port, mode):
        def report(message, link=""):
            with self._lock:
                if self._job is job:
                    self._status, self.action_url = message, link

        client = None
        try:
            client = Client(self._folder(), job, report)
            with self._lock:
                if self._job is not job:
                    return
                self._client = client
            status, host = client.connect()
            route = choose_route(mode, status)
            with self._lock:
                if self._job is not job:
                    return
                self.route = route
            report("正在建立 Tailscale 专网…" if route == "serve" else "正在建立 Funnel 公网…")
            url = client.publish(route, host, port)
            # 系统 DNS 查询可能不遵守套接字超时。用独立计时器确保未通过验证的共享及时结束。
            deadline = threading.Timer(_START_TIMEOUT, self._expire, args=(job,))
            deadline.daemon = True
            deadline.start()
            try:
                self._verify(client, job, route, url, report)
            finally:
                deadline.cancel()
            while not job.wait(1):
                if client.share.poll() is not None:
                    raise RouteError("共享已结束，请重新连接。")
        except RouteError as exc:
            report(str(exc), exc.link)
        except Exception:
            report("线路启动失败，请检查 Tailscale 客户端或切换到同一 Wi-Fi。")
        finally:
            with self._lock:
                owned = self._job is job
                if owned:
                    self._client = self._job = None
                    self._url = ""
            if owned and client:
                client.close()

    def _expire(self, job):
        with self._lock:
            if self._job is not job or self._url:
                return
            job.set()
            client = self._client
            self._client = self._job = None
            self._status, self.action_url = "验证超时，已关闭共享。请检查网络或改用同一 Wi-Fi。", ""
        if client:
            client.close()

    def _verify(self, client, job, route, url, report):
        start = time.monotonic()
        while not job.is_set():
            if client.share.poll() is not None:
                raise RouteError("共享已关闭，请重新连接。")
            elapsed = int(time.monotonic() - start)
            report(f"正在验证 HTTPS 地址 · {elapsed} 秒，首次签发证书可能需要约一分钟。")
            try:
                if route == "serve":
                    ready, note = private_probe(client.args, url, self.instance, client.folder), ""
                else:
                    ready, note = public_probe(url, self.instance)
            except OSError, ValueError, HTTPException:
                ready = False
            if ready:
                with self._lock:
                    if self._job is not job or job.is_set():
                        return
                    if self._on_ready:
                        self._on_ready()
                    self._url, self._status = url, note
                return
            job.wait(2)

    def stop(self):
        with self._lock:
            if self._job:
                self._job.set()
            client = self._client
            self._client = self._job = None
            self._url = self._status = self.route = self.action_url = ""
            self.automatic = False
        if client:
            client.close()
