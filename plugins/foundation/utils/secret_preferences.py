"""桌面密钥设置。只返回偏好状态和命令结果，不提供凭据读写句柄。"""

from . import secret_store
from .config import Settings
from .secret_store import MODE_KEYRING, MODE_NONE, MODE_PASSWORD


def available():
    return bool(secret_store.SecretStore().available)


def _has_password(cfg):
    return bool(cfg._secret_password or cfg._cipher_backup)


def mode_state():
    """只投影模式与交互条件。解锁后仍可能保留密文备份，不能据此判定锁定。"""
    cfg = Settings.get_instance()
    mode = str(cfg.secret_mode.value or MODE_KEYRING)
    encrypted = mode != MODE_NONE
    return {
        "mode": mode,
        "encrypted": encrypted,
        "locked": bool(cfg.secrets_locked),
        "has_password": _has_password(cfg),
        "toggle_target": MODE_NONE if encrypted else MODE_KEYRING,
    }


def claim_unlock_prompt():
    cfg = Settings.get_instance()
    if not cfg.secrets_locked or cfg._unlock_prompt_claimed:
        return False
    cfg._unlock_prompt_claimed = True
    return True


def unlock(password, remember):
    cfg = Settings.get_instance()
    if not cfg.unlock_secrets(password):
        return False
    if remember is True and available():
        cfg.remember_secret_password(password)
    return True


def switch_mode(target, password):
    cfg = Settings.get_instance()
    if cfg.secrets_locked:
        return False, "请先解锁密钥"
    if target not in (MODE_KEYRING, MODE_NONE, MODE_PASSWORD):
        return False, "未知加密方式"
    ok, message = cfg.switch_secret_mode(target, password)
    if ok and target == MODE_PASSWORD and available():
        cfg.remember_secret_password(password)
    return ok, message


def change_password(old, new):
    cfg = Settings.get_instance()
    if cfg.secrets_locked:
        return False, "请先解锁密钥"
    if _has_password(cfg) and (not old or old != cfg._secret_password):
        return False, "旧密码不正确"
    if not new or not cfg.set_secret_password(new):
        return False, "无法完成重新加密"
    if available():
        cfg.remember_secret_password(new)
    return True, ""


def forget_password():
    Settings.get_instance().forget_secret_password()


def reset_after_confirmation():
    Settings.get_instance().reset_locked_secrets()


def purge_removed_provider(config_id):
    if not isinstance(config_id, str) or not config_id:
        return False
    providers = Settings.get_instance().llm_saved_providers.value
    if not isinstance(providers, dict) or config_id in providers:
        return False
    return secret_store.SecretStore().delete(secret_store.provider_account(config_id))
