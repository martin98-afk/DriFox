"""个人账户桌面契约。帐号、仓库令牌与同步服务均不跨越此接口。"""

import threading

from ..dependencies import base_settings, dispatch, secret_store
from . import repository
from .config_sync import ConfigSyncService


def _service():
    return ConfigSyncService.get_instance()


def identity():
    cfg = base_settings()
    service = _service()
    connected = bool(cfg.personal_cloud_connected.value)
    account = service.profile if connected else None
    return {
        "connected": connected,
        "nickname": str(cfg.personal_nickname.value or ""),
        "login": account.login if account else "",
        "provider": account.provider if account else "",
        "avatar": service.avatar if account else None,
        "status": service._state,
    }


def login_options():
    return {name: repository.login_available(name) for name in ("Gitee", "GitHub")}


def profile():
    cfg = base_settings()
    providers = cfg.llm_saved_providers.value
    try:
        count = len(repository.sync_providers(providers, include_api_keys=False))
    except repository.SyncError:
        count = None
    keys = sum(
        bool(info.get("API_KEY"))
        for info in (providers.values() if isinstance(providers, dict) else ())
        if isinstance(info, dict)
    )
    return {
        **identity(),
        "auto": bool(cfg.personal_cloud_auto.value),
        "secretMode": cfg.secret_mode.value,
        "secretsLocked": bool(cfg.secrets_locked),
        "hasSecretPassword": bool(cfg._secret_password or cfg._cipher_backup),
        "cipherCount": len(cfg._cipher_backup or {}),
        "secretKeyCount": keys,
        "providerCount": count,
    }


def subscribe(*, changed=None, done=None, restored=None):
    service = _service()
    subscriptions = []

    def stop():
        while subscriptions:
            channel, handle = subscriptions.pop()
            channel.disconnect(handle)

    try:
        for channel, callback in (
            (service.stateChanged, changed),
            (service.profileChanged, changed),
            (service.syncDone, done),
            (service.settingsRestored, restored),
        ):
            if callback is not None:
                subscriptions.append((channel, channel.connect(callback)))
    except Exception:
        stop()
        raise
    return stop


def login(provider, cancel, progress, finished):
    """仅显式选择的可用提供方可发起授权，提交前再次检查取消和绑定状态。"""
    if base_settings().personal_cloud_connected.value or cancel.is_set():
        finished("已取消登录。")
        return
    if not login_options().get(provider):
        finished(f"当前版本尚未启用 {provider} 浏览器授权。")
        return
    if not secret_store.SecretStore().available:
        finished("系统凭据库不可用，未开始授权。")
        return
    service = _service()

    def commit(account, error):
        if cancel.is_set():
            finished("已取消登录。")
        elif error or account is None:
            finished(error or "登录未完成。")
        elif base_settings().personal_cloud_connected.value or not service.connect_account(account):
            finished("无法保存凭据或其他窗口正在同步。")
        else:
            finished("已登录。")

    def work():
        account, error = None, ""
        try:
            account = repository.authorize(provider, cancel, progress)
        except repository.SyncError as exc:
            error = str(exc)
        except Exception:
            error = f"{provider} 授权未完成，请检查网络和仓库权限。"
        dispatch.post(lambda: commit(account, error))

    threading.Thread(target=work, name="AccountOAuth", daemon=True).start()


def save_nickname(text):
    cfg = base_settings()
    cfg.set(cfg.personal_nickname, text.strip()[:40], save=True)


def set_auto(enabled):
    if type(enabled) is not bool:
        raise ValueError("无效的同步偏好")
    cfg = base_settings()
    cfg.set(cfg.personal_cloud_auto, enabled, save=True)
    _service().set_auto(enabled)


def request_sync(*, after_change=False):
    if not base_settings().personal_cloud_connected.value:
        return False
    if after_change:
        _service().request_sync(after_change=True)
    else:
        _service().request_sync()
    return True


def disconnect():
    cfg = base_settings()
    if not cfg.personal_cloud_connected.value:
        return False
    _service().disconnect_account()
    return not cfg.personal_cloud_connected.value


def resume():
    return bool(_service().resume_if_bound())


def shutdown():
    # 退出只停监听，保留 SHA 和合并基准，避免下次按新设备覆盖本地设置。
    _service().disable(clear_state=False)
