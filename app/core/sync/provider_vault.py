"""密码模式的 API Key 加密包；其他模式将 key 随完整配置同步。"""

import json

from app.core.sync.repository import SyncError
from app.utils.secret_store import MODE_PASSWORD, decrypt_secret, encrypt_secret, is_ciphertext

VAULT = "ProviderKeysV1"


def _records(records):
    seen = set()
    if not isinstance(records, dict):
        return
    for key, info in records.items():
        if not isinstance(info, dict):
            continue
        uid = str(info.get("config_id") or key).strip()
        if not uid:
            raise SyncError("供应商缺少 config_id，无法安全同步密钥。")
        if uid in seen:
            raise SyncError("供应商 config_id 重复，无法安全同步密钥。")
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
        self.mode = str(cfg.secret_mode.value or "")
        self.password = ""
        self.local = {}
        self.restored = {}
        self.keys = {}
        self.blob = None
        self.plain_count = 0
        if self.mode != MODE_PASSWORD:
            providers = getattr(getattr(cfg, "llm_saved_providers", None), "value", {})
            self.plain_count = sum(
                1
                for _, _, info in _records(providers)
                if str(info.get("API_KEY") or "") and not is_ciphertext(str(info.get("API_KEY") or ""))
            )
            return
        if cfg.secrets_locked or not cfg._secret_password:
            # 新设备可能尚未解锁云端密钥包。仍允许先同步偏好并取得密文，
            # ConfigSyncService 随后会要求输入密码，再次同步时恢复全部 API Key。
            return
        self.password = cfg._secret_password
        for uid, _, info in _records(cfg.llm_saved_providers.value):
            value = info.get("API_KEY")
            if isinstance(value, str) and value and not is_ciphertext(value):
                self.local[uid] = value

    def merge(self, remote, base):
        if remote is not None and not is_ciphertext(remote):
            raise SyncError("云端密钥格式无效，未执行覆盖。")
        self.blob = remote
        if not self.password:
            return
        cloud = _open(remote, self.password)
        previous = _open(base, self.password) if base != remote else cloud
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
        self.keys = dict(combined)
        self.restored = {k: v for k, v in combined.items() if self.local.get(k) != v}

    def apply(self, cfg, records):
        if not self.restored:
            return records
        if cfg.secret_mode.value != MODE_PASSWORD or cfg.secrets_locked or cfg._secret_password != self.password:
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
        if self.mode != MODE_PASSWORD:
            return f" · {self.plain_count} 个 API Key 随配置同步"
        if not self.password:
            if self.blob is not None:
                return " · 已下载加密 API Key，请输入云端密码恢复"
            return " · 密钥未同步，请选择密码加密"
        if self.restored:
            return f" · 已恢复 {len(self.restored)} 个 API Key"
        return f" · {len(self.local)} 个 API Key 已加密同步"
