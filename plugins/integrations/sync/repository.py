"""Gitee / GitHub 私有配置仓库。只提供固定偏好文件的读写。"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import tempfile
import time
import webbrowser
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from loguru import logger

API = {"Gitee": "https://gitee.com/api/v5", "GitHub": "https://api.github.com"}
REPO = "DriFox_settings"
FILE = "app.config"
LIMIT = 128 * 1024
CALLBACK = "http://localhost:18923/callback"
# OAuth 公用客户端配置。按发行版现有登录方案内置 Gitee/GitHub OAuth 应用配置。
_BUILTIN_OAUTH = {
    "GITEE_CLIENT_ID": "ca694ad3df9cc4e3d091719beb3cae5dfa33dfec66a361e9f3d7b4149cf967fb",
    "GITEE_CLIENT_SECRET": "a701c1ec1393f12204eaab67a59f4a7795b6b6041a11a599b4de4a4f6c671a37",
    "GITHUB_CLIENT_ID": "Ov23li9f4Hfs1AgILDb9",
}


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
    if key == "GITEE_CLIENT_SECRET":
        return os.getenv("DRIFOX_GITEE_CLIENT_SECRET", "").strip() or _BUILTIN_OAUTH[key]
    if key not in ("GITEE_CLIENT_ID", "GITEE_EXCHANGE_URL", "GITHUB_CLIENT_ID"):
        return ""
    path = Path(__file__).with_name("sync_oauth.json")
    try:
        data = json.loads(path.read_bytes())
        value = data.get(key) if isinstance(data, dict) else None
        return value.strip() if isinstance(value, str) and value.strip() else _BUILTIN_OAUTH.get(key, "")
    except (OSError, ValueError):
        return _BUILTIN_OAUTH.get(key, "")


def login_available(provider):
    if provider not in API or not setting(provider.upper() + "_CLIENT_ID"):
        return False
    if provider == "GitHub":
        return True
    endpoint = setting("GITEE_EXCHANGE_URL")
    if not endpoint:
        return bool(setting("GITEE_CLIENT_SECRET"))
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
    def notify(code):
        progress(f"在 github.com/login/device 输入一次性验证码：{code}")

    return github_device_grant(client, identifier, cancel, notify)


def github_device_grant(client, identifier, cancel, on_code):
    """共用 GitHub 设备授权，仅在宿主内返回结果，由调用方决定是否绑定同步。"""
    headers = {"Accept": "application/json"}
    response = client.post("https://github.com/login/device/code", headers=headers,
                           data={"client_id": identifier, "scope": "repo"})
    if response.status_code != 200 or not response.json().get("device_code"):
        raise SyncError("GitHub 设备授权不可用，请发布方检查 OAuth 应用的设备流设置。")
    data = response.json()
    _check(cancel)
    on_code(data["user_code"])
    _check(cancel)
    webbrowser.open("https://github.com/login/device?" + urlencode({"user_code": data["user_code"]}))
    interval = max(5, int(data.get("interval", 5)))
    end = time.monotonic() + min(int(data["expires_in"]), 900)
    while time.monotonic() < end and not cancel.wait(interval):
        grant = client.post("https://github.com/login/oauth/access_token", headers=headers, data={
            "client_id": identifier, "device_code": data["device_code"],
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        }).json()
        _check(cancel)
        if grant.get("access_token"):
            return grant
        if grant.get("error") == "slow_down":
            interval = max(interval + 5, int(grant.get("interval", 0)))
        elif grant.get("error") != "authorization_pending":
            break
    _check(cancel)
    raise SyncError("GitHub 授权被拒绝或已超时。")


def _exchange(client, grant):
    endpoint = setting("GITEE_EXCHANGE_URL")
    if endpoint and urlsplit(endpoint).scheme == "https":
        response = client.post(endpoint, json=grant, follow_redirects=False)
    elif setting("GITEE_CLIENT_SECRET"):
        response = client.post("https://gitee.com/oauth/token", data={
            **grant, "client_id": setting("GITEE_CLIENT_ID"), "client_secret": setting("GITEE_CLIENT_SECRET"),
        })
    else:
        raise SyncError("此版本尚未配置 Gitee 授权服务。")
    if response.status_code != 200 or not response.json().get("access_token"):
        raise SyncError("Gitee 授权失效，请重新登录。")
    return response.json()


def _gitee(client, identifier, cancel, progress):
    if not setting("GITEE_EXCHANGE_URL") and not setting("GITEE_CLIENT_SECRET"):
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
        self._retry_after = 0.0

    @property
    def root(self):
        return f"/repos/{self.account.login}/{REPO}"

    def call(self, method, path, statuses=(200,), **kwargs):
        if self.closed:
            raise SyncError("已断开同步。")
        a = self.account
        if time.monotonic() < self._retry_after:
            raise SyncError(f"{a.provider} 限流中，稍后再试。")
        if a.provider == "Gitee" and a.expires and time.time() >= a.expires - 120:
            if not a.refresh:
                raise SyncError("Gitee 授权已过期，请重新登录。")
            data = _exchange(self.client, {"grant_type": "refresh_token", "refresh_token": a.refresh})
            a.token = data["access_token"]
            a.refresh = data.get("refresh_token") or a.refresh
            a.expires = time.time() + int(data.get("expires_in", 86400))
            if not self.persist or not self.persist(a):
                raise SyncError("无法更新系统凭据，请重新登录。")
        if a.provider == "Gitee":
            if method == "GET":
                headers = {"Authorization": f"Bearer {a.token}", "Accept": "application/json"}
            else:
                # Gitee 写操作采用表单，不把凭据放在写请求 URL 中。
                kwargs["data"] = {**kwargs.pop("json", {}), "access_token": a.token}
                headers = {"Accept": "application/json"}
        else:
            headers = {
                "Authorization": f"Bearer {a.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
        response = self.client.request(method, API[a.provider] + path, follow_redirects=False,
                                       headers=headers, **kwargs)
        if response.status_code == 429:
            try:
                delay = max(1, int(response.headers.get("Retry-After", "300")))
            except ValueError:
                delay = 300
            self._retry_after = time.monotonic() + delay
            raise SyncError(f"{a.provider} 限流（HTTP 429），请在 {delay} 秒后重试。")
        if response.status_code not in statuses:
            if response.status_code == 401:
                raise SyncError(f"{a.provider} 凭据无效或已过期，请重新连接。")
            detail = ""
            if a.provider == "GitHub":
                try:
                    detail = str(response.json().get("message") or "").strip()
                except (ValueError, TypeError):
                    pass
            suffix = f"：{detail}" if detail else ""
            if a.provider == "GitHub" and method == "POST" and path == "/user/repos" and response.status_code == 403:
                raise SyncError(f"GitHub 拒绝创建私有仓库（HTTP 403，POST /user/repos）{suffix}。"
                                f"请确认当前账号能创建私库，且应用获准访问 {REPO}。")
            raise SyncError(f"{a.provider} 请求失败（HTTP {response.status_code}，{method} {path}）{suffix}，请检查仓库权限或稍后重试。")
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
        return repo.get("default_branch")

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
        branch = self.ensure_private()
        body = {"message": "更新 DriFox 个人偏好", "content": base64.b64encode(payload).decode()}
        if self.account.provider == "Gitee" and branch:
            body["branch"] = branch
        if expected:
            body["sha"] = expected
        method = "POST" if self.account.provider == "Gitee" and not expected else "PUT"
        response = self.call(method, self.root + "/contents/" + FILE, (200, 201, 409, 422), json=body)
        if response.status_code in (409, 422):
            raise SyncError("远端配置有变化或提交被拒绝，请重新同步。")
        return response.json()["content"]["sha"]


LOCAL_GROUPS = {"System"}
LOCAL_KEYS = {
    ("General", "DefaultWorkspacesDir"),
    ("General", "SecretKdfSalt"),
    ("Patch", "GitHub/Token"),
    ("MCP", "Servers"),
    ("PersonalInfo", "RepoConnected"),
    ("PersonalInfo", "RepoAuto"),
    # 本机上次选中的模型：每台机器各自的选择，存 cache/app_state.json。
    # 参与同步会让两端各选一次模型就永久报「两端均有修改」。
    ("LLM", "SelectedModel"),
}


def drop_local_keys(data):
    """剔除只属于本机的字段：旧版本可能把它们留在云端，不参与比较也不上传。"""
    for group, key in LOCAL_KEYS:
        section = data.get(group)
        if isinstance(section, dict):
            section.pop(key, None)
    return data


def sync_providers(records, *, include_api_keys=True):
    """复制 SavedProviders 配置，保留完整字段和稳定 config_id。"""
    result = {}
    if not isinstance(records, dict):
        return result
    for config_id, info in records.items():
        if not isinstance(info, dict):
            continue
        row = {
            key: value
            for key, value in info.items()
            if key != "API_KEY" or include_api_keys
        }
        uid = str(info.get("config_id") or config_id).strip()
        if not uid:
            raise SyncError("供应商缺少 config_id，无法安全同步。")
        row["config_id"] = uid
        if uid in result and result[uid] != row:
            raise SyncError("供应商 config_id 冲突，请先修复本机配置。")
        result[uid] = row
    return result


def is_oauth_provider(row):
    """不在同步线程启动服务商加载。兼容旧配置与尚未完成注册的 OAuth 条目。"""
    from ..dependencies import provider_registry

    name = str(row.get("provider_name") or "").strip()
    if not name:
        return False
    if name.casefold().endswith("(oauth)"):
        return True
    provider = provider_registry.ProviderRegistry.get_instance().peek(name)
    if provider is None:
        # 旧配置没有登录方式标记。这三种历史名称也没有 OAuth 后缀，冷启动时先保护其登录。
        return name in {"CodeBuddy", "CodeBuddy International", "GitHub Copilot"}
    return callable((provider.capabilities or {}).get("login_hook"))


def note_imported_login(previous, incoming):
    """配置和密钥包可以同步，但没有本机登录的设备不能抢先消费一次性续期凭据。"""
    from drifox_zero.sdk import OAuthCache

    key = str(incoming.get("API_KEY") or "").strip()
    if not key or key.startswith("enc:") or key == (previous or {}).get("API_KEY"):
        return
    if is_oauth_provider(incoming):
        OAuthCache.mark_imported(key)


def bound_credential(row):
    """旧版随机 ID 允许原位修改密钥。新配置按 URL 和密钥派生 ID，换号必然换 ID。"""
    from ..dependencies import provider_profiles

    return bool(row.get("API_KEY") and row.get("config_id") == provider_profiles.compute_provider_config_id(row))


def check_oauth_identity(previous, incoming):
    """相同 ID 不能把本机凭据绑定到另一端点，也不能静默换密钥。"""
    if not previous or not is_oauth_provider(previous):
        return
    for field_name in ("provider_name", "API_URL", "API_KEY"):
        if not previous.get(field_name) or field_name not in incoming:
            continue
        if field_name == "API_KEY" and (not incoming[field_name] or not bound_credential(previous)):
            continue
        if previous[field_name] != incoming[field_name]:
            raise SyncError("同一 OAuth 配置 ID 对应不同凭据或地址，请分别保存两个登录。")


def retained_oauth_logins(local, incoming):
    """另一端重新登录会同时删旧 ID、增新 ID。保留独立登录，绝不把旧密钥移给新 ID。

    只有同一服务商、同一端点、同一配置名发生替换时才保护旧记录。单独删除仍然传播。
    """
    def identity(row):
        provider = str(row.get("provider_name") or "")
        return provider, str(row.get("API_URL") or "").rstrip("/"), str(row.get("name") or provider)

    added = {identity(incoming[uid]) for uid in incoming.keys() - local.keys() if isinstance(incoming[uid], dict)}
    if not added:
        return {}
    return {
        uid: row for uid, row in local.items()
        if uid not in incoming and isinstance(row, dict) and identity(row) in added and is_oauth_provider(row)
    }


def restore_providers(existing, incoming, *, remove_missing=False):
    """恢复供应商配置，沿用云端 config_id，确保模型选择和钥匙串索引一致。"""
    incoming_records = sync_providers(incoming)
    result = dict(existing)
    if remove_missing:
        incoming_ids = set(incoming_records)
        incoming_ids.update(retained_oauth_logins(sync_providers(existing), incoming_records))
        result = {
            config_id: info
            for config_id, info in result.items()
            if str((info.get("config_id") if isinstance(info, dict) else "") or config_id).strip() in incoming_ids
        }
    index = {}
    for config_id, info in existing.items():
        for uid in sync_providers({config_id: info}):
            index.setdefault(uid, []).append(config_id)
    for uid, row in incoming_records.items():
        ids = index.get(uid, [])
        if len(ids) > 1:
            continue
        key = ids[0] if ids else uid
        if not ids and key in existing:
            raise SyncError("本机供应商标识冲突。")
        previous = result.get(key, {"config_id": key, "API_KEY": ""})
        if previous.get("API_KEY") and is_oauth_provider(previous):
            check_oauth_identity(previous, row)
            if not row.get("API_KEY"):
                row = {**row, "API_KEY": previous["API_KEY"]}
        result[key] = {**previous, **row}
        note_imported_login(previous, result[key])
    return result


def preferences(data):
    """返回 app.config 的同步副本，保留本机字段隔离规则。"""
    if not isinstance(data, dict):
        raise SyncError("偏好配置无效。")
    from ..dependencies import secret_store

    mode = str((data.get("General") or {}).get("SecretMode") or "")
    include_api_keys = mode != secret_store.MODE_PASSWORD
    result = {}
    for group, section in data.items():
        if group in LOCAL_GROUPS or not isinstance(section, dict):
            continue
        clean = {}
        for key, value in section.items():
            if (group, key) in LOCAL_KEYS or key == "SyncMeta":
                continue
            if isinstance(value, (str, int, float, bool, list, dict)):
                clean[key] = value
        if group == "LLM":
            clean.pop("SavedProviders", None)
        if clean:
            result[group] = clean
    providers = sync_providers(
        data.get("LLM", {}).get("SavedProviders"),
        include_api_keys=include_api_keys,
    )
    if providers:
        result.setdefault("LLM", {})["SavedProviders"] = providers
    return result


def _merge_model_overrides(base, local, remote):
    """逐模型、逐字段合并 ModelOverrides，避免整份模型配置相互覆盖。"""
    from .lww import MISSING

    base_items = base if isinstance(base, dict) else {}
    local_items = local if isinstance(local, dict) else {}
    remote_items = remote if isinstance(remote, dict) else {}
    merged = {}
    conflicts = []

    def merge_value(path, old_value, local_value, remote_value):
        if local_value == remote_value:
            return local_value
        if old_value is MISSING:
            if local_value is MISSING:
                return remote_value
            if remote_value is MISSING:
                return local_value
        elif local_value == old_value:
            return remote_value
        elif remote_value == old_value:
            return local_value
        conflicts.append((path, None if local_value is MISSING else local_value))
        return remote_value

    model_keys = list(base_items)
    model_keys.extend(key for key in local_items if key not in base_items)
    model_keys.extend(key for key in remote_items if key not in base_items and key not in local_items)

    for model_key in model_keys:
        old_entry = base_items.get(model_key, MISSING)
        local_entry = local_items.get(model_key, MISSING)
        remote_entry = remote_items.get(model_key, MISSING)
        entries = (old_entry, local_entry, remote_entry)
        if not any(isinstance(entry, dict) for entry in entries if entry is not MISSING):
            chosen = merge_value(
                f"LLM.ModelOverrides.{model_key}", old_entry, local_entry, remote_entry
            )
            if chosen is not MISSING:
                merged[model_key] = chosen
            continue

        old_fields = old_entry if isinstance(old_entry, dict) else {}
        local_fields = local_entry if isinstance(local_entry, dict) else {}
        remote_fields = remote_entry if isinstance(remote_entry, dict) else {}
        fields = list(old_fields)
        fields.extend(key for key in local_fields if key not in old_fields)
        fields.extend(key for key in remote_fields if key not in old_fields and key not in local_fields)
        merged_fields = {}
        for field_name in fields:
            old_value = old_fields.get(field_name, MISSING)
            local_value = local_fields.get(field_name, MISSING)
            remote_value = remote_fields.get(field_name, MISSING)
            chosen = merge_value(
                f"LLM.ModelOverrides.{model_key}.{field_name}", old_value, local_value, remote_value
            )
            if chosen is not MISSING:
                merged_fields[field_name] = chosen
        if merged_fields:
            merged[model_key] = merged_fields

    return merged, conflicts


def encode(data, blob=None):
    from .provider_vault import VAULT
    from ..dependencies import secret_store

    result = preferences(data)
    if blob is not None:
        if not secret_store.is_ciphertext(blob):
            raise SyncError("禁止上传未加密的 API Key。")
        result[VAULT] = blob
    return json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def _archive_conflicts(path, conflicts):
    """冲突元素的本地值留档：合并结果采用云端值，本地值不能悄悄消失。"""
    if not conflicts:
        return
    try:
        root = path.parent / "conflicts"
        root.mkdir(parents=True, exist_ok=True)
        # 多个设备或账号可能同秒冲突，独占创建以保留每次的本地版本。
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=root, prefix=time.strftime("%Y%m%d-%H%M%S-"),
            suffix="-local.json", delete=False,
        ) as archive:
            dest = Path(archive.name)
            json.dump(dict(conflicts), archive, ensure_ascii=False, sort_keys=True, default=str)
        logger.warning(
            f"[Sync] {len(conflicts)} 个配置项两端都改过，已采用云端值，本地值留档到 {dest}"
        )
    except OSError as exc:
        raise SyncError("无法保存冲突备份，本次同步已停止。请检查磁盘空间和目录写入权限。") from exc


def transfer(repo, local, path, vault=None, *, expected_base=None):
    from .lww import COLLECTION_KEYS, MISSING, merge_collection_values
    from .provider_vault import VAULT
    from ..dependencies import secret_store

    # 重装、重绑、从备份还原 app.config 后，旧缓存不能证明用户删过配置。
    # 没有匹配的本机记录时按首次绑定合并，云端已有值优先。
    raw_base = path.read_bytes() if path.is_file() else None
    if raw_base and expected_base is not None and hashlib.sha256(raw_base).hexdigest() != expected_base:
        raw_base = None
    snapshot = json.loads(raw_base) if raw_base else None
    base = preferences(snapshot) if snapshot is not None else None
    payload, version = repo.read()
    remote = json.loads(payload) if payload is not None else {}
    if not isinstance(remote, dict):
        raise SyncError("云端配置无效。")
    blob = remote.pop(VAULT, None)
    drop_local_keys(remote)
    local_view = preferences(local)
    remote_view = preferences(remote)
    merged = local_view
    missing = object()
    conflicts = []
    base_providers = ((base or {}).get("LLM") or {}).get("SavedProviders", {})
    local_providers = (local_view.get("LLM") or {}).get("SavedProviders", {})
    remote_providers = (remote_view.get("LLM") or {}).get("SavedProviders", {})
    retained = retained_oauth_logins(local_providers, remote_providers)
    deleted_locally = set()
    deleted_remotely = set()
    for uid, previous in base_providers.items():
        local_record = local_providers.get(uid, missing)
        remote_record = remote_providers.get(uid, missing)
        if local_record is missing and remote_record is not missing:
            if remote_record == previous:
                deleted_locally.add(uid)
            else:
                conflicts.append((f"LLM.SavedProviders.{uid}", None))
        elif remote_record is missing and local_record is not missing and uid not in retained:
            deleted_remotely.add(uid)
            if local_record != previous:
                conflicts.append((f"LLM.SavedProviders.{uid}", local_record))
    if deleted_remotely:
        providers = merged.setdefault("LLM", {}).setdefault("SavedProviders", {})
        for uid in deleted_remotely:
            providers.pop(uid, None)
    if base_providers and (local_providers or remote_providers or deleted_locally or deleted_remotely):
        merged.setdefault("LLM", {}).setdefault("SavedProviders", {})
    for group, values in remote_view.items():
        for key, value in values.items():
            item_path = f"{group}.{key}"
            if item_path == "LLM.ModelOverrides":
                current_overrides = merged.get(group, {}).get(key, {})
                if not isinstance(current_overrides, dict) or not isinstance(value, dict):
                    raise SyncError("LLM.ModelOverrides 类型不匹配，未覆盖配置。")
                previous = (base or {}).get(group, {}).get(key, {})
                merged_value, override_conflicts = _merge_model_overrides(previous, current_overrides, value)
                merged.setdefault(group, {})[key] = merged_value
                conflicts.extend(override_conflicts)
                continue
            if item_path == "LLM.SavedProviders":
                target = merged.setdefault("LLM", {}).setdefault(key, {})
                for uid, record in value.items():
                    if uid in deleted_locally:
                        continue
                    previous = base_providers.get(uid, {})
                    dest = target.setdefault(uid, {})
                    check_oauth_identity(dest, record)
                    for field_name, field_value in record.items():
                        old_field = previous.get(field_name, missing)
                        current_field = dest.get(field_name, missing)
                        if (
                            field_name == "API_KEY"
                            and current_field is not missing
                            and current_field
                            and not field_value
                            and (base is None or old_field is missing or not old_field or is_oauth_provider(dest))
                        ):
                            # 首次绑定或旧基准没有记 API_KEY 时，云端遗留的空字段
                            # 不能清掉本机现有密钥。下一次同步会把本机 key 上传。
                            continue
                        if base is None or current_field is missing or current_field == old_field:
                            dest[field_name] = field_value
                        elif current_field != field_value and field_value != old_field:
                            # 两端都改过同一字段：取云端，本地值留档，不阻塞同步。
                            conflicts.append((f"LLM.SavedProviders.{uid}.{field_name}", current_field))
                            dest[field_name] = field_value
                continue
            old = (base or {}).get(group, {}).get(key, missing)
            current = local.get(group, {}).get(key, missing)
            if current is not missing and type(current) is not type(value):
                raise SyncError(f"{item_path} 类型不匹配，未覆盖配置。")
            kind = COLLECTION_KEYS.get(item_path)
            if kind in ("dict", "list"):
                # 集合型配置按元素合并：两端各改不同元素都要保留。整块比较会把
                # 「各改一个开关」误判成冲突，一次 raise 就让本机永久同步不了
                # （异常路径不推进 base，重试必然撞同一处）。
                merged_value, elem_conflicts = merge_collection_values(
                    kind,
                    MISSING if base is None or old is missing else old,
                    MISSING if current is missing else current,
                    value,
                )
                merged.setdefault(group, {})[key] = merged_value
                conflicts.extend((f"{item_path}.{ek}", lv) for ek, lv in elem_conflicts)
                continue
            if base is None or current is missing or current == old:
                merged.setdefault(group, {})[key] = value
            elif current != value and value != old:
                # 两端都改过同一项：取云端，本地值留档。抛错会让本机永久同步
                # 不了（异常路径不推进 base，重试必然撞同一处），且两端各自
                # 本地优先会来回覆盖、永不收敛；取云端才能让两端独立算出同一结果。
                conflicts.append((item_path, current))
                merged.setdefault(group, {})[key] = value
    if conflicts:
        _archive_conflicts(path, conflicts)
    if remote != preferences(remote):
        raise SyncError("云端包含未知字段，未覆盖配置。")
    if vault is not None:
        mode = str((merged.get("General") or {}).get("SecretMode") or "")
        if mode == secret_store.MODE_PASSWORD and blob and not vault.password:
            # 解锁前只拉取。此时本机可能只有部分配置或空密钥，不能反写仓库。
            vault.merge(blob, None)
            return merged
        vault.merge(blob, (snapshot or {}).get(VAULT))
        if mode != secret_store.MODE_PASSWORD and vault.keys:
            providers = merged.setdefault("LLM", {}).setdefault("SavedProviders", {})
            for uid, api_key in vault.keys.items():
                info = providers.get(uid)
                if isinstance(info, dict) and not str(info.get("API_KEY") or ""):
                    info["API_KEY"] = api_key
    updated = vault.blob if vault is not None else blob
    if payload is None or merged != remote or updated != blob:
        repo.write(encode(merged, updated), version)
    return merged
