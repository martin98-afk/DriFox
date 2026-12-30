"""验证自有实例标识。禁止携带登录信息、跟随跳转或关闭证书校验。"""

import http.client
import ipaddress
import json
import os
import queue
import re
import socket
import ssl
import subprocess
import threading
from urllib import request
from urllib.parse import urlsplit

from .tailscale import stop_process

_TS_URL = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net(?::(?:443|8443|10000))?/")


def https_origin(value: str) -> str:
    """固定公网入口须为 HTTPS 根地址，避免路径、用户信息被带入配对链接。"""
    value = value.strip()
    if not value:
        return ""
    try:
        url = urlsplit(value)
        if (
            url.scheme == "https"
            and url.hostname
            and url.username is None
            and url.password is None
            and url.path in ("", "/")
            and not url.query
            and not url.fragment
            and not re.search(r"[\s\\#?]", value)
        ):
            _ = url.port  # 拒绝无效端口
            return "https://" + url.netloc + "/"
    except ValueError:
        pass
    raise ValueError("请输入 HTTPS 根地址，例如 https://chat.example.com")


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener():
    proxies = request.getproxies()
    # 仅设置 NO_PROXY 时 urllib 不会再读取 macOS 系统代理。仍由 ProxyHandler 判断绕行规则。
    system = getattr(request, "getproxies_macosx_sysconf", None)
    if system and set(proxies) == {"no"}:
        proxies = {**system(), **proxies}
    return request.build_opener(request.ProxyHandler(proxies), _NoRedirect())


def _reachable(url, instance, timeout=5):
    """经系统网络配置回连，只读公开实例标识，不跟随重定向。"""
    if not _TS_URL.fullmatch(url):
        return False
    try:
        opener = _opener()
        probe = request.Request(url.rstrip("/") + "/api/pairing", headers={"Cache-Control": "no-store"})
        with opener.open(probe, timeout=timeout) as response:
            if response.status != 200:
                return False
            data = json.loads(response.read(1024))
            return isinstance(data, dict) and data.get("instance") == instance
    except OSError, ValueError, http.client.HTTPException:
        return False


def _check_socket(sock, url, instance):
    target = urlsplit(url)
    host = target.hostname
    conn = http.client.HTTPConnection(host, target.port or 443, timeout=5)
    with sock:
        sock.settimeout(6)
        try:
            conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            conn.request("GET", "/api/pairing", headers={"Connection": "close", "Cache-Control": "no-store"})
            with conn.getresponse() as r:
                if r.status != 200:
                    return False
                info = json.loads(r.read(1024))
                return isinstance(info, dict) and info.get("instance") == instance
        finally:
            conn.close()


def private_probe(args, url, instance, cwd=None):
    if not _TS_URL.fullmatch(url):
        return False
    if os.name == "nt":
        return _reachable(url, instance)
    target = urlsplit(url)
    # 独立节点不会改系统路由，专网回连必须通过同一 Tailscale 客户端。
    local, child = socket.socketpair()
    with local, child:
        proc = subprocess.Popen(
            [*args, "nc", target.hostname, str(target.port or 443)],
            cwd=cwd,
            stdin=child,
            stdout=child,
            stderr=subprocess.DEVNULL,
        )
        child.close()
        try:
            return _check_socket(local, url, instance)
        finally:
            stop_process(proc)


def public_probe(url, instance):
    if not _TS_URL.fullmatch(url):
        return False, ""
    if _reachable(url, instance):
        return True, ""
    # 只对已经公开的 Funnel 地址复核公网 DNS。不改系统配置，不让代理返回的内网地址成为目标。
    target = urlsplit(url)
    # 负缓存可能导致首次查询没有地址，第二次查询不附带客户端子网。
    for suffix in ("", "&edns_client_subnet=0.0.0.0/0"):
        dns = request.Request(
            "https://dns.google/resolve?type=A&name=" + target.hostname + suffix,
            headers={"Accept": "application/dns-json"},
        )
        with _opener().open(dns, timeout=4) as response:
            answers = json.loads(response.read(16384)).get("Answer", [])
        if any(record.get("type") == 1 for record in answers):
            break
    addresses = set()
    for record in answers[:6]:
        if record.get("type") == 1:
            ip = ipaddress.IPv4Address(record["data"])
            if ip.is_global and not ip.is_multicast:
                addresses.add(str(ip))
                if len(addresses) == 3:
                    break
    if not addresses:
        return False, ""

    # 各公网入口可达性可能不同，仅在第一个可信的 HTTPS 回应后结束等待。
    results = queue.SimpleQueue()

    def probe(address):
        try:
            sock = socket.create_connection((address, target.port or 443), timeout=4)
            valid = _check_socket(sock, url, instance)
        except OSError, ValueError, http.client.HTTPException:
            valid = False
        results.put(valid)

    for address in addresses:
        threading.Thread(target=probe, args=(address,), name="remote-public-verify", daemon=True).start()
    for _ in addresses:
        try:
            ready = results.get(timeout=12)
        except queue.Empty:
            break
        if ready:
            return True, "公网已验证。本机回连不稳定，可从其他网络打开。"
    return False, ""
