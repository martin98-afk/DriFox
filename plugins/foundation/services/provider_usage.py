"""Account-scoped usage requests and presentation events. The UI cannot supply a transport configuration."""

from math import isfinite
from weakref import WeakMethod

from ..dependencies import provider_registry
from ..infra.usage_service import UsageService


def _configured(provider, config_id):
    from ..utils.config import Settings

    if not provider or not config_id:
        return None
    settings = Settings.get_instance()
    if getattr(settings, "secrets_locked", False):
        return None
    source = (settings.llm_saved_providers.value or {}).get(config_id)
    if not isinstance(source, dict) or source.get("provider_name", config_id) != provider:
        return None
    config = dict(source)
    defaults = provider_registry.ProviderRegistry.get_instance().default_config(provider) or {}
    for key, value in defaults.items():
        if key not in config or key == "认证方式":
            config[key] = value
    return config


def supports_balance(provider):
    return provider_registry.ProviderRegistry.get_instance().has_balance_support(provider)


def request_balance(provider, config_id, *, after_reply=False):
    if after_reply and provider not in ("DeepSeek", "SiliconFlow (硅基流动)"):
        return False
    config = _configured(provider, config_id)
    if config is None or (after_reply and not config.get("API_KEY")) or not supports_balance(provider):
        return False
    UsageService.get_instance().request_balance(provider, config_id, config)
    return True


def request_plan(provider, config_id):
    config = _configured(provider, config_id)
    if config is None:
        return False
    UsageService.get_instance().request_coding_plan(provider, config_id, config)
    return True


def invalidate(config_id):
    UsageService.get_instance().invalidate(config_id)


def cleanup_removed(config_id):
    """Only retire absent accounts. Keep keyring I/O off the UI thread."""
    from threading import Thread

    from loguru import logger

    from ..utils.config import Settings
    from ..utils.secret_preferences import purge_removed_provider

    cfg = Settings.get_instance()
    providers = cfg.llm_saved_providers.value
    if not isinstance(config_id, str) or not config_id or not isinstance(providers, dict) or config_id in providers:
        return
    if getattr(cfg, "secrets_locked", False):
        return
    try:
        invalidate(config_id)
    except Exception as exc:
        logger.warning("Provider usage cleanup failed: {}", type(exc).__name__)

    def purge():
        try:
            # Rechecks membership immediately before accessing the credential store.
            if not getattr(cfg, "secrets_locked", False):
                purge_removed_provider(config_id)
        except Exception as exc:
            logger.warning("Provider credential cleanup failed: {}", type(exc).__name__)

    Thread(target=purge, name="RemovedProviderCleanup", daemon=False).start()


def release(config_id):
    UsageService.get_instance().unregister(config_id)


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _project(provider, result, balance):
    if not isinstance(result, dict):
        return None
    if balance:
        if result.get("hide") or not _number(result.get("balance")):
            return {"hide": True}
        currency = result.get("currency")
        return dict(provider=provider, balance=result["balance"],
                    currency=currency if isinstance(currency, str) and len(currency) <= 8 else "")
    data = {}
    for name in ("rolling", "weekly", "monthly"):
        layer = result.get(name)
        if isinstance(layer, dict) and _number(layer.get("percent")):
            data[name] = {k: layer[k] for k in ("percent", "reset_at", "reset_sec") if _number(layer.get(k))}
    return data or None


def _subscribe(channel, callback, balance):
    # Keep a weak reference to a bound widget slot, even when a queued signal outlives the widget.
    token = None

    def release(*_):
        if token is not None:
            channel.disconnect(token)

    try:
        resolve = WeakMethod(callback, release)
    except TypeError:
        def resolve():
            return callback

    def forward(provider, config_id, result):
        target = resolve()
        if target is not None:
            target(provider, config_id, _project(provider, result, balance))

    token = channel.connect(forward)
    return release


def subscribe_balance(callback):
    return _subscribe(UsageService.get_instance().balance_ready, callback, True)


def subscribe_plan(callback):
    return _subscribe(UsageService.get_instance().coding_plan_ready, callback, False)
