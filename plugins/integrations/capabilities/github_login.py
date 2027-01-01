"""仅用于代码审查的 GitHub 设备授权。与个人云同步、模型服务和其他插件分别保存。"""

import hashlib
import json
import uuid

import httpx

from ..sync.repository import Account, Repository, SyncError, github_device_grant, login_available, setting


class ReviewLogin:
    def __init__(self, service, plugin, check_access=None):
        self.service = service
        self.check_access = check_access
        namespace = f"{service._config_path}\n{plugin}".encode()
        self.key = "github-review/" + hashlib.sha256(namespace).hexdigest()[:32]

    @staticmethod
    def _store():
        from ..dependencies import secret_store

        return secret_store.SecretStore()

    def saved(self):
        raw = self._store().get(self.key)
        if not raw:
            return None, None
        try:
            record = json.loads(raw)
            account = Account.load(record["account"])
            if account.provider == "GitHub":
                return {"login": account.login, "local": record["binding"]}, account
        except ValueError, KeyError, TypeError, SyncError:
            pass
        raise RuntimeError("本机 GitHub 审查授权无法读取，请重新登录。")

    def sign_in(self, cancel, progress):
        store = self._store()
        if not store.available:
            raise RuntimeError("系统密钥库不可用，无法保存 GitHub 授权。")
        if not login_available("GitHub"):
            raise RuntimeError("当前发行版未启用 GitHub 设备登录。")
        if cancel.is_set():
            raise RuntimeError("已取消 GitHub 登录。")
        try:
            # 只验证本人身份，不能调用同步登录的 ensure_private 或 connect_account。
            with httpx.Client(timeout=20) as client:
                grant = github_device_grant(client, setting("GITHUB_CLIENT_ID"), cancel, progress)
                account = Account("GitHub", "", grant["access_token"])
                if cancel.is_set():
                    raise RuntimeError("已取消 GitHub 登录。")
                account.login = Repository(client, account).call("GET", "/user").json()["login"]
                Account.load(account.dump())
        except httpx.HTTPError, ValueError, KeyError, TypeError:
            raise RuntimeError("GitHub 授权或身份确认失败，请检查网络后重试。") from None
        if self.check_access:
            self.check_access()
        if cancel.is_set():
            raise RuntimeError("已取消 GitHub 登录。")
        binding = uuid.uuid4().hex
        if not store.set(self.key, json.dumps({"binding": binding, "account": account.dump()})):
            raise RuntimeError("无法将 GitHub 授权保存到系统密钥库。")
        return {"login": account.login, "local": binding}

    def sign_out(self, identity):
        store = self._store()
        if not store.available:
            raise RuntimeError("系统密钥库不可用。")
        if self.saved()[0] != identity:
            raise RuntimeError("GitHub 审查账号已变化，请刷新后重试。")
        store.delete(self.key)
        if store.get(self.key):
            raise RuntimeError("无法从系统密钥库移除 GitHub 授权。")
        return True
