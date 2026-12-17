"""浏览器保存密码。索引留在 SQLite，密码只进入系统钥匙串。"""

from hashlib import sha256
from urllib.parse import urlsplit

from loguru import logger

from . import data

_SERVICE = "DriFox Browser"


def normalize_origin(value: str) -> str:
    """将来源限定为规范化的 HTTP(S) origin。"""
    try:
        parsed = urlsplit(str(value))
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username is not None or parsed.password is not None:
            return ""
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        port = parsed.port
        default_port = 443 if parsed.scheme.lower() == "https" else 80
        authority = f"[{host}]" if ":" in host else host
        if port and port != default_port:
            authority += f":{port}"
        return f"{parsed.scheme.lower()}://{authority}"
    except UnicodeError, ValueError:
        return ""


def _entry_id(origin: str, username: str) -> str:
    return sha256((origin + "\0" + username).encode("utf-8")).hexdigest()


def _keyring():
    try:
        import keyring
        from keyring.backends.fail import Keyring as FailKeyring

        backend = keyring.get_keyring()
        if isinstance(backend, FailKeyring) or backend.priority <= 0:
            return None
        return keyring
    except Exception:
        return None


def available() -> bool:
    return _keyring() is not None


def list_passwords(origin: str = "") -> list[dict]:
    normalized = normalize_origin(origin) if origin else ""
    if origin and not normalized:
        return []
    return data.query_saved_passwords(normalized or None)


def matching_passwords(origin: str, username: str = "") -> list[dict]:
    normalized = normalize_origin(origin)
    if not normalized or not available():
        return []
    needle = username.casefold().strip()
    rows = data.query_saved_passwords(normalized, limit=50)
    return [row for row in rows if not needle or needle in row["username"].casefold()][:20]


def save_password(origin: str, username: str, password: str) -> bool:
    normalized = normalize_origin(origin)
    username = str(username)[:512].strip()
    password = str(password)
    if not normalized or not password or len(password) > 4096:
        return False
    keyring = _keyring()
    if keyring is None:
        return False
    identifier = _entry_id(normalized, username)
    account = "password/" + identifier
    old_value = None
    try:
        old_value = keyring.get_password(_SERVICE, account)
        keyring.set_password(_SERVICE, account, password)
    except Exception as exc:
        logger.warning("[browser] 系统钥匙串无法保存网页密码: {}", type(exc).__name__)
        return False
    if data.save_password_index(identifier, normalized, username):
        return True
    try:
        if old_value is None:
            keyring.delete_password(_SERVICE, account)
        else:
            keyring.set_password(_SERVICE, account, old_value)
    except Exception:
        logger.error("[browser] 密码索引写入失败，钥匙串回滚未完成")
    return False


def get_password(identifier: str) -> tuple[dict | None, str]:
    row = data.get_saved_password_index(str(identifier))
    if row is None:
        return None, ""
    keyring = _keyring()
    if keyring is None:
        return row, ""
    try:
        value = keyring.get_password(_SERVICE, "password/" + row["id"])
        return row, value or ""
    except Exception as exc:
        logger.warning("[browser] 系统钥匙串无法读取网页密码: {}", type(exc).__name__)
        return row, ""


def remove_password(identifier: str) -> bool:
    row = data.get_saved_password_index(str(identifier))
    if row is None:
        return False
    keyring = _keyring()
    if keyring is None:
        return False
    account = "password/" + row["id"]
    try:
        keyring.delete_password(_SERVICE, account)
    except Exception as exc:
        # SecretService 对已不存在的条目会抛异常，仍允许用户清理失效的索引。
        try:
            if keyring.get_password(_SERVICE, account):
                logger.warning("[browser] 系统钥匙串无法删除网页密码: {}", type(exc).__name__)
                return False
        except Exception:
            logger.warning("[browser] 系统钥匙串无法检查网页密码: {}", type(exc).__name__)
            return False
    return data.remove_saved_password_index(row["id"])
