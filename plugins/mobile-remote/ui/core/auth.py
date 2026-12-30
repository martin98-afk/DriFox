# -*- coding: utf-8 -*-
"""配对与设备凭证。

- 固定安全码只供本机和本机代理使用，同一 Wi-Fi 直连单独使用一次性邀请。
- 设备 token：优先存系统密钥库（``secret.write``），密钥库不可用时只存 sha256 摘要，
  明文永不落盘。
- 设备元数据：``<app_data>/plugin_data/mobile-remote/devices.json``。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import tempfile
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

PLUGIN_NAME = "mobile-remote"
PAIR_CODE_TTL = 300
PAIR_MAX_FAILS = 5
LOCK_SECONDS = 60
_DEVICES_FILE = "devices.json"


def _derive(code: str, salt: bytes) -> bytes:
    value = unicodedata.normalize("NFC", code).encode("utf-8")
    return hashlib.pbkdf2_hmac("sha256", value, salt, 600_000)


def _cap(cap_id: str) -> Any:
    try:
        from drifox_zero.sdk import caps_for

        return caps_for(cap_id, plugin=PLUGIN_NAME, surface="ui")
    except Exception:  # noqa: BLE001
        return None


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthStore:
    """配对码与设备 token 的唯一入口，线程安全。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._code = ""
        self._code_at = 0.0
        self._fails = 0
        self._invite_fails = 0
        self._blocked_until = 0.0
        self._checking = threading.Lock()
        self._fixed = None
        self._devices: List[Dict[str, Any]] = []
        self._loaded = False

    # ── 存储 ──

    def data_dir(self) -> Path:
        fn = _cap("storage.data_dir")
        try:
            root = fn() if fn else None
        except Exception:  # noqa: BLE001
            root = None
        if not root:
            from drifox_zero.sdk import get_app_data_dir

            root = get_app_data_dir()
        path = Path(root) / "plugin_data" / PLUGIN_NAME
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _load(self) -> None:
        if self._loaded:
            return
        try:
            raw = (self.data_dir() / _DEVICES_FILE).read_text(encoding="utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("设备记录格式错误")
            if not isinstance(data.get("devices", []), list):
                raise ValueError("设备清单格式错误")
            if "fixed_v1" in data:
                record = data["fixed_v1"]
                salt, digest = bytes.fromhex(record["salt"]), bytes.fromhex(record["digest"])
                if len(salt) != 16 or len(digest) != 32:
                    raise ValueError("安全码记录格式错误")
                self._fixed = (salt, digest, record.get("pin_digits") == 6)
        except FileNotFoundError:
            data = {}
        except OSError, KeyError, TypeError, ValueError:
            # 损坏的记录不能静默退回随机码模式。只允许在电脑上重设。
            self._fixed = ()
            data = {}
        rows = data.get("devices")
        self._devices = [r for r in (rows or []) if isinstance(r, dict) and r.get("device_id")]
        self._loaded = True

    def _persist(self, devices, fixed) -> None:
        path = self.data_dir() / _DEVICES_FILE
        data = {"devices": devices}
        if fixed is not None:
            salt, digest, numeric = fixed
            data["fixed_v1"] = {"salt": salt.hex(), "digest": digest.hex()}
            if numeric:
                data["fixed_v1"]["pin_digits"] = 6
        out = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
        tmp = Path(out.name)
        try:
            with out:
                out.write(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def _save(self) -> None:
        if self._fixed == ():
            return
        try:
            self._persist(self._devices, self._fixed)
        except OSError, ValueError:
            pass

    # ── 配对码 ──

    def pairing_mode(self, *, lan: bool = False) -> str:
        with self._lock:
            self._load()
            if self._fixed == ():
                return "locked"
            return "fixed" if self._fixed and not lan else "once"

    def pairing_info(self, *, lan: bool = False) -> dict:
        """旧口令没有长度标记，手机端继续提供完整键盘。"""
        with self._lock:
            mode = self.pairing_mode(lan=lan)
            if mode == "fixed" and self._fixed[2]:
                return {"mode": mode, "pin_digits": 6}
            return {"mode": mode}

    def set_fixed_code(self, code: Optional[str]) -> None:
        """仅由电脑设置页调用。先原子写入新规则和空设备表，再撤销旧凭证。"""
        fixed = None
        if code is not None:
            if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdigit():
                raise ValueError("请输入 6 位数字安全码")
            salt = secrets.token_bytes(16)
            fixed = (salt, _derive(code, salt), True)
        with self._lock:
            self._load()
            self._persist([], fixed)
            self._fixed = fixed
            self._code = ""
            self._fails = 0
            self._blocked_until = 0.0
            self._clear_devices()

    def retry_after(self) -> int:
        with self._lock:
            return max(0, math.ceil(self._blocked_until - time.monotonic()))

    def tunnel_ready(self) -> None:
        """等待远程地址时可换新未使用的邀请，不恢复已配对或已作废的码。"""
        with self._lock:
            if self._code and not self._invite_fails and self.pair_code_left() < 240:
                self.pair_code(renew=True)

    def pair_code(self, renew: bool = False, *, lan: bool = False) -> str:
        """当前有效配对码；过期、已用或 renew=True 时重新生成。"""
        with self._lock:
            if self.pairing_mode(lan=lan) != "once":
                return ""
            expired = not self._code or (time.time() - self._code_at) > PAIR_CODE_TTL
            if renew or expired:
                self._code = f"{secrets.randbelow(1000000):06d}"
                self._code_at = time.time()
                self._invite_fails = 0
            return self._code

    def current_invite(self):
        """读取配对码与剩余时长，刷新设置页不会续期或生成新邀请。"""
        with self._lock:
            left = self.pair_code_left()
            return (self._code if left > 0 else ""), left

    def pair_code_left(self) -> int:
        with self._lock:
            if not self._code:
                return 0
            return max(0, int(PAIR_CODE_TTL - (time.time() - self._code_at)))

    # ── 配对 ──

    def pair(
        self, code: str, device_name: str = "", *, mode: str = "once", lan: bool = False
    ) -> Optional[Dict[str, Any]]:
        """慢校验不持有设备锁，限制并行验证，换码期间作废旧请求。"""
        if not self._checking.acquire(blocking=False):
            return None
        try:
            with self._lock:
                if mode != self.pairing_mode(lan=lan) or mode == "locked" or (mode == "fixed" and self.retry_after()):
                    return None
                fixed = self._fixed
                if mode == "once":
                    if not self._code or (time.time() - self._code_at) > PAIR_CODE_TTL:
                        self._code = ""
                        return None
                    if not secrets.compare_digest(str(code or "").strip().encode(), self._code.encode()):
                        self._invite_fails += 1
                        if self._invite_fails >= PAIR_MAX_FAILS:
                            self._code = ""
                        return None
                    return self._issue(device_name, once=True)
            valid = 1 <= len(code) <= 256 and secrets.compare_digest(_derive(code, fixed[0]), fixed[1])
            with self._lock:
                if fixed is not self._fixed:
                    return None
                if not valid:
                    self._fails += 1
                    if self._fails >= PAIR_MAX_FAILS:
                        self._blocked_until = time.monotonic() + LOCK_SECONDS
                        self._fails = 0
                    return None
                self._fails = 0
                return self._issue(device_name)
        finally:
            self._checking.release()

    def _issue(self, device_name: str, *, once: bool = False) -> Dict[str, Any]:
        """持有设备锁时签发。"""
        with self._lock:
            token = secrets.token_urlsafe(32)
            device_id = secrets.token_hex(8)
            name = str(device_name or "").strip()[:40] or "远程设备"
            record = {
                "device_id": device_id,
                "name": name,
                "created_at": int(time.time()),
                "last_seen": int(time.time()),
                "token_hash": _hash(token),
            }
            writer = _cap("secret.write")
            stored = False
            if writer:
                try:
                    stored = bool(writer(f"device:{device_id}", token))
                except Exception:  # noqa: BLE001
                    stored = False
            record["in_keychain"] = stored
            self._persist([*self._devices, record], self._fixed)
            self._devices.append(record)
            if once:
                self._code = ""
            return {"token": token, "device_id": device_id, "name": name}

    # ── 校验 ──

    def verify(self, token: str) -> Optional[Dict[str, Any]]:
        token = str(token or "").strip()
        if not token:
            return None
        with self._lock:
            self._load()
            digest = _hash(token)
            for record in self._devices:
                device_id = str(record.get("device_id") or "")
                if record.get("token_hash"):
                    if secrets.compare_digest(str(record["token_hash"]), digest):
                        return record
                    continue
                if record.get("in_keychain"):
                    reader = _cap("secret.read")
                    try:
                        stored = reader(f"device:{device_id}") if reader else ""
                    except Exception:  # noqa: BLE001
                        stored = ""
                    if stored and secrets.compare_digest(stored, token):
                        return record
        return None

    def is_valid(self, token: str) -> bool:
        """长连接复核本地摘要，避免每个事件都访问密钥库。"""
        with self._lock:
            digest = _hash(token)
            return any(secrets.compare_digest(str(r.get("token_hash", "")), digest) for r in self._devices)

    def invalidate_code(self):
        with self._lock:
            self._code = ""

    def touch(self, device_id: str) -> None:
        with self._lock:
            self._load()
            for record in self._devices:
                if str(record.get("device_id") or "") == device_id:
                    if time.time() - record.get("last_seen", 0) < 30:
                        return
                    record["last_seen"] = int(time.time())
                    self._save()
                    return

    # ── 设备管理 ──

    def devices(self) -> List[Dict[str, Any]]:
        with self._lock:
            self._load()
            return [
                {
                    "device_id": str(r.get("device_id") or ""),
                    "name": str(r.get("name") or ""),
                    "created_at": r.get("created_at") or 0,
                    "last_seen": r.get("last_seen") or 0,
                    "in_keychain": bool(r.get("in_keychain")),
                }
                for r in self._devices
            ]

    def revoke(self, device_id: str) -> bool:
        with self._lock:
            self._load()
            kept = [r for r in self._devices if str(r.get("device_id") or "") != device_id]
            if len(kept) == len(self._devices):
                return False
            self._persist(kept, self._fixed)
            self._devices = kept
            writer = _cap("secret.write")
            if writer:
                try:
                    writer(f"device:{device_id}", "")
                except Exception:  # noqa: BLE001
                    pass
            return True

    def revoke_all(self) -> int:
        with self._lock:
            self._load()
            if self._devices:
                self._persist([], self._fixed)
            return self._clear_devices()

    def _clear_devices(self) -> int:
        with self._lock:
            ids = [str(r.get("device_id") or "") for r in self._devices]
            self._devices = []
            writer = _cap("secret.write")
            for device_id in ids:
                if writer and device_id:
                    try:
                        writer(f"device:{device_id}", "")
                    except Exception:  # noqa: BLE001
                        pass
            return len(ids)
