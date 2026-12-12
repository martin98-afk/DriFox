"""仅密码模式参与密钥交换；云文件与合并基准只持有认证密文。"""
import json

from app.core.sync.repository import SyncError, portable_providers
from app.utils.secret_store import MODE_PASSWORD, decrypt_secret, encrypt_secret, is_ciphertext

VAULT = "ProviderKeysV1"


def _eligible(row):
    from app.plugins.registries.provider_registry import ProviderRegistry

    name = row.get("provider_name", "")
    provider = ProviderRegistry.get_instance().get(name)
    return not ("oauth" in name.lower() or (provider and provider.capabilities.get("login_hook")))


def _records(records):
    seen = set()
    for key, info in records.items():
        for uid, row in portable_providers({key: info}).items():
            if not _eligible(row):
                continue
            if uid in seen:
                raise SyncError("同地址的供应商重名，请先区分名称再同步密钥。")
            seen.add(uid)
            yield uid, key, info


def _open(blob, password):
    if blob is None:
        return {}
    try:
        data = json.loads(decrypt_secret(blob, password))
        keys = data[VAULT]
        if not isinstance(keys, dict) or not all(isinstance(v, str) and v for v in keys.values()):
            raise ValueError
        return keys
    except Exception:
        raise SyncError("云端 API Key 解密失败。请检查加密密码是否一致，已保留两端数据。") from None


class ProviderVault:
    def __init__(self, cfg):
        self.password = ""
        self.local = {}
        self.restored = {}
        self.blob = None
        if cfg.secret_mode.value != MODE_PASSWORD:
            return
        if cfg.secrets_locked or not cfg._secret_password:
            raise SyncError("请先解锁 API Key，再进行同步。")
        self.password = cfg._secret_password
        for uid, _, info in _records(cfg.llm_saved_providers.value):
            value = info.get("API_KEY")
            if isinstance(value, str) and value and not is_ciphertext(value):
                self.local[uid] = value

    def merge(self, remote, base, providers):
        if remote is not None and not is_ciphertext(remote):
            raise SyncError("云端密钥格式无效，未执行覆盖。")
        self.blob = remote
        if not self.password:
            return
        cloud = _open(remote, self.password)
        previous = _open(base, self.password) if base != remote else cloud
        if cloud.keys() - providers.keys():
            raise SyncError("云端密钥与供应商不匹配，已停止同步。")
        combined = dict(cloud)
        for uid, value in self.local.items():
            current = cloud.get(uid)
            if current and value != current:
                if value == previous.get(uid):
                    continue
                if current != previous.get(uid):
                    raise SyncError("同一供应商的 API Key 在两端不同，未覆盖，请先确认密钥。")
            combined[uid] = value
        if combined != cloud:
            self.blob = encrypt_secret(json.dumps({VAULT: combined}, sort_keys=True), self.password)
        self.restored = {k: v for k, v in combined.items() if self.local.get(k) != v}

    def apply(self, cfg, records):
        if not self.restored:
            return records
        if (cfg.secret_mode.value != MODE_PASSWORD or cfg.secrets_locked or cfg._secret_password != self.password):
            raise SyncError("密钥保护方式已改变，请重新同步。")
        result = dict(records)
        for uid, key, info in _records(records):
            if uid not in self.restored:
                continue
            if (info.get("API_KEY") or "") != self.local.get(uid, ""):
                raise SyncError("同步期间本机密钥已更改，请重新同步。")
            result[key] = {**info, "API_KEY": self.restored[uid]}
        return result

    def status(self):
        if not self.password:
            return " · 密钥未同步，请选择密码加密"
        if self.restored:
            return f" · 已恢复 {len(self.restored)} 个 API Key"
        return f" · {len(self.local)} 个 API Key 已加密同步"
