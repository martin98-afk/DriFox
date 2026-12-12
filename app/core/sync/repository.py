"""Gitee / GitHub 私有配置仓库。只提供固定偏好文件的读写。"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
import webbrowser
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

API = {"Gitee": "https://gitee.com/api/v5", "GitHub": "https://api.github.com"}
REPO = "DriFox_settings"
FILE = "drifox/preferences-v1.json"
LIMIT = 128 * 1024
CALLBACK = "http://localhost:18923/callback"


class SyncError(RuntimeError):
    pass


@dataclass
class Account:
    provider: str
    login: str
    token: str = field(repr=False)
    refresh: str = field(default="", repr=False)
    expires: float = 0
    avatar: str = ""

    @property
    def key(self):
        return hashlib.sha256(f"{self.provider}/{self.login}".encode()).hexdigest()[:24]

    def dump(self):
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def load(cls, text):
        account = cls(**json.loads(text))
        if account.provider not in API or not account.token or not re.fullmatch(r"[\w-][\w.-]*", account.login):
            raise SyncError("本机账号记录无效，请重新登录。")
        return account


def setting(key):
    frozen = getattr(sys, "frozen", False)
    if not frozen:
        value = os.getenv("DRIFOX_" + key, "").strip()
        if value:
            return value
    if key not in ("GITEE_CLIENT_ID", "GITEE_EXCHANGE_URL", "GITHUB_CLIENT_ID"):
        return ""
    path = Path(__file__).with_name("sync_oauth.json")
    try:
        data = json.loads(path.read_bytes())
        value = data.get(key) if isinstance(data, dict) else None
        return value.strip() if isinstance(value, str) else ""
    except (OSError, ValueError):
        return ""


def login_available(provider):
    if provider not in API or not setting(provider.upper() + "_CLIENT_ID"):
        return False
    if provider == "GitHub":
        return True
    endpoint = setting("GITEE_EXCHANGE_URL")
    if not endpoint:
        return not getattr(sys, "frozen", False) and bool(setting("GITEE_CLIENT_SECRET"))
    try:
        url = urlsplit(endpoint)
        return bool(url.scheme == "https" and url.hostname and url.username is None and not url.fragment
                    and url.port != 0)
    except ValueError:
        return False


def _check(cancel):
    if cancel.is_set():
        raise SyncError("已取消登录。")


def _github(client, identifier, cancel, progress):
    headers = {"Accept": "application/json"}
    response = client.post("https://github.com/login/device/code", headers=headers,
                           data={"client_id": identifier, "scope": "repo"})
    if response.status_code != 200 or not response.json().get("device_code"):
        raise SyncError("GitHub 设备授权不可用，请发布方检查 OAuth 应用的设备流设置。")
    data = response.json()
    _check(cancel)
    progress(f"在 github.com/login/device 输入一次性验证码：{data['user_code']}")
    webbrowser.open("https://github.com/login/device")
    interval = max(5, int(data.get("interval", 5)))
    end = time.monotonic() + min(int(data["expires_in"]), 900)
    while time.monotonic() < end and not cancel.wait(interval):
        grant = client.post("https://github.com/login/oauth/access_token", headers=headers, data={
            "client_id": identifier, "device_code": data["device_code"],
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        }).json()
        if grant.get("access_token"):
            return grant
        if grant.get("error") == "slow_down":
            interval += 5
        elif grant.get("error") != "authorization_pending":
            break
    _check(cancel)
    raise SyncError("GitHub 授权被拒绝或已超时。")


def _exchange(client, grant):
    endpoint = setting("GITEE_EXCHANGE_URL")
    if endpoint and urlsplit(endpoint).scheme == "https":
        response = client.post(endpoint, json=grant, follow_redirects=False)
    elif not getattr(sys, "frozen", False) and setting("GITEE_CLIENT_SECRET"):
        response = client.post("https://gitee.com/oauth/token", data={
            **grant, "client_id": setting("GITEE_CLIENT_ID"), "client_secret": setting("GITEE_CLIENT_SECRET"),
        })
    else:
        raise SyncError("此版本尚未配置 Gitee 授权服务。")
    if response.status_code != 200 or not response.json().get("access_token"):
        raise SyncError("Gitee 授权失效，请重新登录。")
    return response.json()


def _gitee(client, identifier, cancel, progress):
    if not setting("GITEE_EXCHANGE_URL") and (getattr(sys, "frozen", False) or not setting("GITEE_CLIENT_SECRET")):
        raise SyncError("此版本尚未配置 Gitee 授权服务。")
    state = secrets.token_urlsafe(32)
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(3)

        def log_message(self, *_args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            q = parse_qs(url.query)
            ok = (self.headers.get("Host") == "localhost:18923" and url.path == "/callback"
                  and hmac.compare_digest(q.get("state", [""])[0].encode(), state.encode()))
            if ok:
                result["code"] = q.get("code", [""])[0]
            self.send_response(200 if ok else 400)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(("请返回 DriFox。" if ok else "无效回调。").encode())

    try:
        server = HTTPServer(("127.0.0.1", 18923), Callback)
    except OSError:
        raise SyncError("本机回调端口 18923 已占用。") from None
    with server:
        server.timeout = 0.3
        progress("请在系统浏览器中完成 Gitee 授权。")
        if not webbrowser.open("https://gitee.com/oauth/authorize?" + urlencode({
            "client_id": identifier, "redirect_uri": CALLBACK, "scope": "user_info projects",
            "response_type": "code", "state": state,
        })):
            raise SyncError("无法打开系统浏览器。")
        end = time.monotonic() + 180
        while not result and time.monotonic() < end:
            _check(cancel)
            server.handle_request()
    _check(cancel)
    if not result.get("code"):
        raise SyncError("Gitee 授权被拒绝或已超时。")
    return _exchange(client, {"grant_type": "authorization_code", "code": result["code"], "redirect_uri": CALLBACK})


def authorize(provider, cancel, progress):
    if not login_available(provider):
        raise SyncError(f"当前版本未启用 {provider} 登录。")
    identifier = setting(provider.upper() + "_CLIENT_ID")
    with httpx.Client(timeout=20) as client:
        _check(cancel)
        grant = (_github if provider == "GitHub" else _gitee)(client, identifier, cancel, progress)
        _check(cancel)
        progress("正在确认账号与私有仓库…")
        account = Account(provider, "", grant["access_token"], grant.get("refresh_token", ""),
                          time.time() + int(grant["expires_in"]) if grant.get("expires_in") else 0)
        return _verify_account(client, account, cancel)


def _verify_account(client, account, cancel):
    repo = Repository(client, account)
    _check(cancel)
    try:
        user = repo.call("GET", "/user").json()
        account.login = user["login"]
        account.avatar = user.get("avatar_url") or ""
        Account.load(account.dump())
        _check(cancel)
        repo.ensure_private(create=True)
        _check(cancel)
    except httpx.TimeoutException:
        raise SyncError(f"连接 {account.provider} 超时，请检查网络后重试。") from None
    return account


def avatar_bytes(url):
    with httpx.Client(timeout=8) as client:
        for _ in range(4):
            host = urlsplit(url).hostname or ""
            domains = ("gitee.com", "giteeusercontent.com", "githubusercontent.com", "github.com", "gitee.cn", "oschina.net")
            if urlsplit(url).scheme != "https" or not any(host == h or host.endswith("." + h) for h in domains):
                return None
            with client.stream("GET", url) as response:
                if response.is_redirect:
                    url = str(response.url.join(response.headers.get("Location", "")))
                    continue
                if response.status_code != 200:
                    return None
                data = bytearray()
                for part in response.iter_bytes(65536):
                    data.extend(part)
                    if len(data) > 2**20:
                        return None
                return bytes(data)
    return None


class Repository:
    def __init__(self, client, account, persist=None):
        self.client = client
        self.account = account
        self.persist = persist
        self.closed = False

    @property
    def root(self):
        return f"/repos/{self.account.login}/{REPO}"

    def call(self, method, path, statuses=(200,), **kwargs):
        if self.closed:
            raise SyncError("已断开同步。")
        a = self.account
        if a.provider == "Gitee" and a.expires and time.time() >= a.expires - 120:
            if not a.refresh:
                raise SyncError("Gitee 授权已过期，请重新登录。")
            data = _exchange(self.client, {"grant_type": "refresh_token", "refresh_token": a.refresh})
            a.token = data["access_token"]
            a.refresh = data.get("refresh_token") or a.refresh
            a.expires = time.time() + int(data.get("expires_in", 86400))
            if not self.persist or not self.persist(a):
                raise SyncError("无法更新系统凭据，请重新登录。")
        scheme = "Bearer" if a.provider == "GitHub" else "token"
        response = self.client.request(method, API[a.provider] + path, follow_redirects=False,
                                       headers={"Authorization": f"{scheme} {a.token}", "Accept": "application/json"}, **kwargs)
        if response.status_code not in statuses:
            if response.status_code == 401:
                raise SyncError(f"{a.provider} 凭据无效或已过期，请重新连接。")
            raise SyncError(f"{a.provider} 请求失败（HTTP {response.status_code}），请检查仓库权限或稍后重试。")
        return response

    def ensure_private(self, create=False):
        result = self.call("GET", self.root, (200, 404))
        if result.status_code == 404:
            if not create:
                raise SyncError("找不到私有配置仓库，请检查访问权限。")
            result = self.call("POST", "/user/repos", (200, 201), json={"name": REPO, "private": True, "auto_init": True})
        repo = result.json()
        if repo.get("private") is not True or repo.get("full_name", "").lower() != self.root[7:].lower():
            raise SyncError("配置仓库非本人私有仓库，已停止同步。")

    def read(self):
        self.ensure_private()
        result = self.call("GET", self.root + "/contents/" + FILE, (200, 404))
        if result.status_code == 404:
            return None, None
        info = result.json()
        if info.get("type") != "file" or not info.get("sha") or len(info.get("content", "")) > LIMIT * 2:
            raise SyncError("云端配置格式或大小异常，未覆盖配置。")
        data = base64.b64decode("".join(info["content"].split()), validate=True)
        if not data or len(data) > LIMIT:
            raise SyncError("云端配置无效或超过 128 KiB。")
        return data, info["sha"]

    def write(self, payload, expected):
        if len(payload) > LIMIT:
            raise SyncError("偏好设置超过 128 KiB，已保留在本机。")
        self.ensure_private()
        body = {"message": "更新 DriFox 个人偏好", "content": base64.b64encode(payload).decode()}
        if expected:
            body["sha"] = expected
        method = "POST" if self.account.provider == "Gitee" and not expected else "PUT"
        response = self.call(method, self.root + "/contents/" + FILE, (200, 201, 409, 422), json=body)
        if response.status_code in (409, 422):
            raise SyncError("远端配置有变化或提交被拒绝，请重新同步。")
        return response.json()["content"]["sha"]


# 双向使用同一白名单，不传账号、密钥、插件、文件路径或授权策略。
PREFS = {
    "General": "AutoCheckUpdate AllowBetaUpdate CrashNotifyOnStartup BusyEnterBehavior",
    "UI": "FontFamily FontSize ThemeStyle ThemeMode CompactToolArea MusicVolume ChatWidth MessageIdentity MotionAlwaysOn TabPanelMode WelcomeMode SidebarCollapsed WorkbenchVisible EnableTabManager WindowAlwaysOnTop",
    "LLM": "NotifyEnabled NotifySound FontFamily SubagentDefaultModel PrimaryAgent",
    "LSP": "AutoDiagnose",
}


def _portable_url(url):
    # 不跟随本地地址、代理或附带凭据的 URL。拒绝 IP 字面量及局域网常用后缀。
    import ipaddress

    if not isinstance(url, str) or not url.isascii() or "\\" in url:
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if (parts.scheme != "https" or parts.username is not None or parts.query or parts.fragment
                or not re.fullmatch(r"[a-z0-9.-]+[.][a-z]{2,}", host)
                or host.endswith((".local", ".localhost", ".lan", ".home", ".internal", ".localdomain", ".arpa"))
                or not re.fullmatch(r"[/a-zA-Z0-9._~-]*", parts.path)):
            return False
        if parts.port == 0:
            return False
    except ValueError:
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return True
    return False


def portable_providers(records):
    """从 SavedProviders 提取可迁移字段，云端标识不依赖 API Key 或本机 config_id。"""
    result = {}
    if not isinstance(records, dict):
        return result
    for info in records.values():
        if not isinstance(info, dict) or not _portable_url(info.get("API_URL")):
            continue
        row = {k: info[k] for k in ("API_URL", "provider_name", "name", "模型名称", "capability_type")
               if isinstance(info.get(k), str)}
        if not row.get("provider_name"):
            continue
        for key in ("模型列表", "模型关闭列表"):
            if isinstance(info.get(key), list):
                row[key] = [v for v in info[key] if isinstance(v, str)]
        for key in ("自动刷新模型", "健康检查"):
            if type(info.get(key)) is bool:
                row[key] = info[key]
        identity = [row.get(k, "") for k in ("provider_name", "name", "API_URL")]
        uid = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()[:24]
        if uid in result and result[uid] != row:
            raise SyncError("同地址的供应商重名，请先为它们设置不同名称。")
        result[uid] = row
    return result


def restore_providers(existing, incoming):
    """新设备使用可区分的待授权标识；不把旧设备的密钥指向新地址。"""
    result = dict(existing)
    index = {}
    for config_id, info in existing.items():
        for uid in portable_providers({config_id: info}):
            index.setdefault(uid, []).append(config_id)
    for uid, row in incoming.items():
        if portable_providers({uid: row}) != {uid: row}:
            raise SyncError("云端供应商字段无效。")
        ids = index.get(uid, [])
        if len(ids) > 1:
            continue
        key = ids[0] if ids else "pending-" + uid
        if not ids and key in existing:
            raise SyncError("本机供应商标识冲突。")
        result[key] = {**result.get(key, {"config_id": key, "API_KEY": ""}), **row}
    return result


def preferences(data):
    if not isinstance(data, dict):
        raise SyncError("偏好配置无效。")
    result = {}
    for group, names in PREFS.items():
        section = data.get(group, {})
        if not isinstance(section, dict):
            raise SyncError("偏好配置格式无效。")
        for key in names.split():
            if type(section.get(key)) in (str, int, float, bool):
                result.setdefault(group, {})[key] = section[key]
    providers = portable_providers(data.get("LLM", {}).get("SavedProviders"))
    if providers:
        result.setdefault("LLM", {})["SavedProviders"] = providers
    return result


def encode(data, blob=None):
    from app.core.sync.provider_vault import VAULT
    from app.utils.secret_store import is_ciphertext

    result = preferences(data)
    if blob is not None:
        if not is_ciphertext(blob):
            raise SyncError("禁止上传未加密的 API Key。")
        result[VAULT] = blob
    return json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def transfer(repo, local, path, vault=None):
    from app.core.sync.provider_vault import VAULT

    snapshot = json.loads(path.read_bytes()) if path.is_file() else None
    base = preferences(snapshot) if snapshot is not None else None
    payload, version = repo.read()
    remote = json.loads(payload) if payload is not None else {}
    if not isinstance(remote, dict):
        raise SyncError("云端配置无效。")
    blob = remote.pop(VAULT, None)
    merged = preferences(local)
    missing = object()
    for group, values in preferences(remote).items():
        for key, value in values.items():
            if group == "LLM" and key == "SavedProviders":
                target = merged.setdefault("LLM", {}).setdefault(key, {})
                for uid, record in value.items():
                    previous = (base or {}).get(group, {}).get(key, {}).get(uid, {})
                    dest = target.setdefault(uid, {})
                    for field_name, field_value in record.items():
                        old_field = previous.get(field_name, missing)
                        current_field = dest.get(field_name, missing)
                        if base is None or current_field is missing or current_field == old_field:
                            dest[field_name] = field_value
                        elif current_field != field_value and field_value != old_field:
                            raise SyncError(f"供应商的 {field_name} 两端均有修改，已保留两端。")
                continue
            old = (base or {}).get(group, {}).get(key, missing)
            current = local.get(group, {}).get(key, missing)
            if current is not missing and type(current) is not type(value):
                raise SyncError(f"{group}.{key} 类型不匹配，未覆盖配置。")
            if base is None or current is missing or current == old:
                merged.setdefault(group, {})[key] = value
            elif current != value and value != old:
                raise SyncError(f"{group}.{key} 两端均有修改，已保留两端。请统一该项后重试。")
    if remote != preferences(remote):
        raise SyncError("云端包含未知字段，未覆盖配置。")
    if vault is not None:
        vault.merge(blob, (snapshot or {}).get(VAULT), merged.get("LLM", {}).get("SavedProviders", {}))
    updated = vault.blob if vault is not None else blob
    if payload is None or merged != remote or updated != blob:
        repo.write(encode(merged, updated), version)
    return merged
