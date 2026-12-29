"""同一系统用户的 OAuth 缓存。配置中的原始凭据只作稳定索引，轮换不改配置。"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .app_paths import get_app_data_dir, installed_data_dir

_held = threading.local()


@contextmanager
def _exclusive(path: Path):
    # 刷新事务中的 put() 和旧缓存迁移会重入。不同实例、热重载与其他进程由 OS 锁串行化。
    held = vars(_held).setdefault("paths", set())
    if path in held:
        yield
        return
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + 65
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("等待同一账号续期超时") from None
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        held.add(path)
        try:
            yield
        finally:
            held.remove(path)
    finally:
        os.close(fd)


def _read(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError("OAuth 缓存不允许使用符号链接")
    try:
        with path.open("rb") as stream:
            entry = json.load(stream)
            modified = os.fstat(stream.fileno()).st_mtime
    except FileNotFoundError:
        return {}
    except ValueError:
        return {}
    if not isinstance(entry, dict):
        return {}
    if entry.get("access_token") or entry.get("copilot_token"):
        entry.setdefault("issued_at", modified)
    try:
        for key in ("issued_at", "expires_at", "retry_after"):
            if key in entry:
                entry[key] = float(entry[key] or 0)
                if not math.isfinite(entry[key]):
                    return {}
    except (TypeError, ValueError, OverflowError):
        return {}
    return entry


def _write(path: Path, entry: dict) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".oauth-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(json.dumps(entry, allow_nan=False).encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


class OAuthCache:
    """插件使用各自的目录名。locked() 覆盖二次读、网络续期和原子替换的整个过程。"""

    def __init__(self, namespace: str, *, directory: Path | None = None):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,80}", namespace):
            raise ValueError("OAuth 缓存目录名无效")
        local = get_app_data_dir()
        # 指定数据目录的测试、沙盒和多实例绝不能访问真实用户的登录态。
        shared = installed_data_dir() if local == Path(".drifox") and not os.getenv("DRIFOX_DATA_DIR") else local
        if directory is not None and directory != local / namespace / "cache":
            self.directory = directory.absolute()
            shared = local
        else:
            self.directory = (shared / namespace / "cache").absolute()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._legacy = (local / namespace / "cache").absolute() if local != shared else None

    def path(self, key: str) -> Path:
        if not key:
            raise ValueError("缺少 OAuth 配置密钥")
        # 保持已有磁盘索引，完整摘要防止两个配置命中相同短文件名。
        stem = hashlib.sha1(key.encode()).hexdigest()[:12]
        return self.directory / f"{stem}.json"

    def locked(self, key: str):
        return _exclusive(self.path(key).with_suffix(".lock"))

    @staticmethod
    def _checked(path: Path, key: str) -> dict:
        record = _read(path)
        digest = record.pop("_credential_id", None)
        if digest is not None and digest != hashlib.sha256(key.encode()).hexdigest():
            raise ValueError("OAuth 缓存索引冲突")
        return record

    @staticmethod
    def _save(path: Path, key: str, record: dict) -> None:
        _write(path, {**record, "_credential_id": hashlib.sha256(key.encode()).hexdigest()})

    def get(self, key: str) -> dict:
        path = self.path(key)
        current = self._checked(path, key)
        if self._legacy is None:
            return current
        legacy = self._legacy / path.name
        if not legacy.is_file():
            return current
        old = self._checked(legacy, key)
        if not old or (current and old.get("issued_at", 0) <= current.get("issued_at", 0)):
            return current
        with self.locked(key):
            current = self._checked(path, key)
            if current and old.get("issued_at", 0) <= current.get("issued_at", 0):
                return current
            # 迁移同一索引的完整记录。保留账号 / workspace 信息及轮换后的续期凭据。
            if current.get("account_id") and old.get("account_id") not in (None, current["account_id"]):
                return current
            merged = {**current, **old}
            self._save(path, key, merged)
            return merged

    def put(self, key: str, **fields) -> dict:
        with self.locked(key):
            current = self.get(key)
            if "access_token" in fields or "copilot_token" in fields:
                fields.setdefault("issued_at", time.time())
                current.pop("retry_after", None)
            current.update(fields)
            self._save(self.path(key), key, current)
            return current
