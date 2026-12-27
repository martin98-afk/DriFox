"""OneDrive 个人账户：公用客户端 OAuth 与经条件更新提交的加密同步对象。"""

import base64
import hashlib
import hmac
import os
import sys
from pathlib import Path
import secrets
import threading
import re
import time
import uuid
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx

LOGIN = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
GRAPH = "https://graph.microsoft.com/v1.0"
SCOPE = "https://graph.microsoft.com/Files.ReadWrite.AppFolder offline_access"
_MAX = 64 * 1024 * 1024
_MAGIC = b"DFOX1"


class OneDriveError(RuntimeError):
    pass


class OneDriveAuthError(OneDriveError):
    pass


def default_client_id():
    """发行版只信任随包提供的公开应用标识；源码开发时读取环境变量。"""
    try:
        if getattr(sys, "frozen", False):
            value = Path(__file__).with_name("onedrive_client_id.txt").read_text(encoding="ascii")
        else:
            value = os.environ.get("DRIFOX_ONEDRIVE_CLIENT_ID", "")
        return validate_client_id(value)
    except (OSError, ValueError):
        return ""


def validate_client_id(value):
    try:
        identifier = uuid.UUID(value.strip())
        if not identifier.int:
            raise ValueError
        return str(identifier)
    except (ValueError, AttributeError):
        raise ValueError("Microsoft 登录应用配置无效。") from None


@dataclass
class Account:
    client_id: str
    root: str
    password: str = field(repr=False)
    refresh_token: str = field(repr=False)
    token: str = field(default="", repr=False)
    expires_at: float = 0


def _request_token(client, client_id, **params):
    response = client.post(f"{LOGIN}/token", data={"client_id": client_id, "scope": SCOPE, **params})
    if response.status_code != 200:
        if response.status_code == 400 and response.json().get("error") == "invalid_grant":
            raise OneDriveAuthError("Microsoft 授权已失效，请断开后重新登录。")
        raise OneDriveError(f"Microsoft 授权失败（HTTP {response.status_code}）。")
    data = response.json()
    if not data.get("access_token"):
        raise OneDriveError("Microsoft 未返回可用的访问凭据。")
    return data


def _authorize(client, client_id, cancel):
    if cancel.is_set():
        raise OneDriveError("已取消授权。")
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(3)

        def log_message(self, *_args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            valid = url.path == "/" and hmac.compare_digest(
                query.get("state", [""])[0].encode(), state.encode()
            ) and self.headers.get("Host") == f"localhost:{self.server.server_port}"
            if valid:
                result["code"] = query.get("code", [""])[0]
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(("可以关闭此页，返回 DriFox。" if valid else "无效的授权回调。").encode())

    try:
        server = HTTPServer(("127.0.0.1", 0), Callback)
    except OSError as exc:
        raise OneDriveError("无法启动本机 OAuth 回调服务器；请检查本机回环端口或防火墙设置。") from exc
    with server:
        server.timeout = 0.25
        redirect = f"http://localhost:{server.server_port}"
        url = f"{LOGIN}/authorize?" + urlencode({
            "client_id": client_id, "response_type": "code", "redirect_uri": redirect, "scope": SCOPE,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account",
        })
        if not webbrowser.open(url):
            raise OneDriveError("无法打开系统浏览器。")
        deadline = time.monotonic() + 180
        while not cancel.is_set() and "code" not in result and time.monotonic() < deadline:
            server.handle_request()
        if cancel.is_set():
            raise OneDriveError("已取消授权。")
    if not result.get("code"):
        raise OneDriveError("授权被拒绝或超时。")
    return _request_token(client, client_id, grant_type="authorization_code", code=result["code"],
                          code_verifier=verifier, redirect_uri=redirect)


def _key(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)


def seal(data, password, path):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(data) > _MAX:
        raise OneDriveError("单个同步项超过 64 MiB，已保留在本机。")
    salt, nonce = os.urandom(16), os.urandom(12)
    return _MAGIC + salt + nonce + AESGCM(_key(password, salt)).encrypt(nonce, data, path.encode())


def unseal(blob, password, path):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not blob.startswith(_MAGIC) or not (49 <= len(blob) <= _MAX + 49):
        raise OneDriveError("云端同步包格式无效。")
    salt, nonce = blob[5:21], blob[21:33]
    try:
        return AESGCM(_key(password, salt)).decrypt(nonce, blob[33:], path.encode())
    except InvalidTag:
        raise OneDriveError("同步密码不匹配，或云端数据已损坏。") from None


class OneDrive:
    def __init__(self, client, account, save_refresh=lambda _: True):
        self.client = client
        self.account = account
        self.save_refresh = save_refresh
        self.closed = False
        self._auth_lock = threading.Lock()

    def _token(self):
        with self._auth_lock:
            return self._refresh_if_needed()

    def _refresh_if_needed(self):
        if self.closed:
            raise OneDriveError("已断开云同步。")
        a = self.account
        if not a.token or time.time() >= a.expires_at - 60:
            data = _request_token(self.client, a.client_id, grant_type="refresh_token", refresh_token=a.refresh_token)
            replacement = data.get("refresh_token") or a.refresh_token
            if replacement != a.refresh_token and not self.save_refresh(replacement):
                raise OneDriveError("无法更新系统凭据。")
            a.refresh_token = replacement
            a.token = data["access_token"]
            a.expires_at = time.time() + int(data.get("expires_in", 3600))
        return a.token

    def _call(self, method, path, *, statuses=(200,), headers=None, **kwargs):
        headers = {**(headers or {}), "Authorization": f"Bearer {self._token()}"}
        result = self.client.request(method, GRAPH + path, headers=headers, follow_redirects=False, **kwargs)
        if result.status_code == 401:
            self.account.token = ""
            headers["Authorization"] = f"Bearer {self._token()}"
            result = self.client.request(method, GRAPH + path, headers=headers, follow_redirects=False, **kwargs)
        if result.status_code not in statuses:
            raise OneDriveError(f"OneDrive 请求未完成（HTTP {result.status_code}）。")
        return result

    def _item(self, item):
        return "/me/drive/items/" + quote(item, safe="")

    def _child(self, name):
        return self._item(self.account.root) + ":/" + quote(name, safe="") + ":"

    @staticmethod
    def _slot(path):
        return "sync-" + hashlib.sha256(path.encode()).hexdigest()

    def _find(self, name):
        result = self._call("GET", self._child(name).removesuffix(":"), statuses=(200, 404))
        return None if result.status_code == 404 else result.json()

    def _create(self, name, pointer=""):
        return self._call("POST", self._item(self.account.root) + "/children", statuses=(201, 409), json={
            "name": name, "folder": {}, "description": pointer, "@microsoft.graph.conflictBehavior": "fail",
        })

    def _patch(self, item, expected, pointer):
        return self._call("PATCH", self._item(item), statuses=(200, 412), headers={"If-Match": expected},
                          json={"description": pointer})

    def _cleanup(self, item):
        try:
            self._call("DELETE", self._item(item), statuses=(204, 404))
        except (OneDriveError, httpx.HTTPError):
            pass

    def probe(self):
        name = "probe-" + uuid.uuid4().hex
        created = self._create(name, "original")
        if created.status_code != 201:
            raise OneDriveError("无法创建测试目录。")
        item = created.json()
        try:
            version = item.get("eTag")
            if not version or item.get("description") != "original" or self._create(name).status_code != 409:
                raise OneDriveError("此 OneDrive 未通过同名创建冲突检查，未启用同步。")
            current = self._patch(item["id"], version, "current").json()
            if (current.get("description") != "current" or current.get("eTag") == version
                    or self._patch(item["id"], version, "stale").status_code != 412
                    or (self._find(name) or {}).get("description") != "current"):
                raise OneDriveError("此 OneDrive 未通过并发写入检查，未启用同步。")
        finally:
            if item.get("id"):
                self._cleanup(item["id"])

    def stat(self, path):
        item = self._find(self._slot(path))
        if item is None:
            return None
        if not item.get("eTag") or not item.get("description") or "folder" not in item:
            raise OneDriveError("OneDrive 同步指针不完整。")
        return item["eTag"]

    def read(self, path):
        item = self._find(self._slot(path))
        if item is None:
            return None, None
        name = item.get("description", "")
        if not isinstance(name, str) or len(name) != 37 or not name.startswith("blob-") or any(
            char not in "0123456789abcdef" for char in name[5:]
        ) or not item.get("eTag"):
            raise OneDriveError("OneDrive 同步指针格式无效。")
        asset = self._find(name)
        if not asset or not (49 <= asset.get("size", 0) <= _MAX + 49):
            raise OneDriveError("同步包已更改或大小不合法，请重试。")
        response = self._call("GET", self._item(asset["id"]) + "/content", statuses=(200, 302))
        if response.status_code == 302:
            location = response.headers.get("location", "")
            target = urlsplit(location)
            host = target.hostname or ""
            if target.scheme != "https" or target.username or not (
                host.endswith(".1drv.com") or host.endswith(".onedrive.com") or host.endswith(".storage.live.com")
            ):
                raise OneDriveError("OneDrive 返回了不受信任的下载地址。")
            with self.client.stream("GET", location, follow_redirects=False) as stream:
                if stream.status_code != 200:
                    raise OneDriveError(f"OneDrive 下载失败（HTTP {stream.status_code}）。")
                blob = bytearray()
                for chunk in stream.iter_bytes():
                    blob.extend(chunk)
                    if len(blob) > _MAX + 49:
                        raise OneDriveError("同步包超过大小限制。")
            content = bytes(blob)
        else:
            content = response.content
        return unseal(content, self.account.password, path), item["eTag"]

    def put(self, path, data, expected):
        slot = self._slot(path)
        old = self._find(slot)
        if (old and old.get("eTag") != expected) or bool(old) != bool(expected):
            return False, None
        if old and ("folder" not in old or not re.fullmatch(r"blob-[0-9a-f]{32}", old.get("description") or "")):
            raise OneDriveError("同步指针无效，已停止写入。")
        name = "blob-" + uuid.uuid4().hex
        sealed = seal(data, self.account.password, path)
        created = self._call("PUT", self._child(name) + "/content", statuses=(201,), content=sealed,
                             headers={"Content-Type": "application/octet-stream"}).json()
        if old:
            commit = self._patch(old["id"], expected, name)
        else:
            commit = self._create(slot, name)
        if commit.status_code in (409, 412):
            self._cleanup(created["id"])
            return False, None
        current = commit.json()
        if current.get("description") != name or not current.get("eTag"):
            raise OneDriveError("OneDrive 未确认同步写入。")
        # 不确定提交结果时不删除新载荷；确认后只清理此前确认的旧载荷。
        if old:
            try:
                previous = self._find(old["description"])
                if previous and "file" in previous and previous.get("name") == old["description"]:
                    self._cleanup(previous["id"])
            except (OneDriveError, httpx.HTTPError):
                pass
        return True, current["eTag"]


def authorize_account(client_id, cancel):
    with httpx.Client(timeout=20) as client:
        token = _authorize(client, client_id, cancel)
        if cancel.is_set():
            raise OneDriveError("已取消授权。")
        refresh = token.get("refresh_token")
        if not refresh:
            raise OneDriveError("Microsoft 未授予离线访问，未启用同步。")
        return Account(client_id, "", "", refresh, token["access_token"], time.time() + int(token.get("expires_in", 3600)))


def prepare_sync(account, password, cancel):
    """仅在用户确认同步密码之后访问应用目录。"""
    if cancel.is_set():
        raise OneDriveError("已取消授权。")
    account.password = password
    with httpx.Client(timeout=20) as client:
        backend = OneDrive(client, account)
        account.root = backend._call("GET", "/me/drive/special/approot").json()["id"]
        backend.probe()
        if backend.stat("drifox/app.config") is not None:
            backend.read("drifox/app.config")
        return account
