"""Scoped configuration of a plugin's own registered loopback provider."""

from urllib.parse import urlsplit

from ...dependencies import base_settings
from ...registries import provider_registry
from . import provider_profile


def local_profile(plugin, definition, models):
    if not plugin or definition is None or definition.source != f"plugin:{plugin}":
        raise PermissionError("只能连接自己注册的服务商")
    url = definition.api_url
    parts = urlsplit(url)
    if (
        definition.capability_type != "chat"
        or parts.scheme not in {"http", "https"}
        or parts.hostname != "127.0.0.1"
        or not parts.port
        or parts.username is not None
        or parts.query
        or parts.fragment
        or parts.netloc != f"127.0.0.1:{parts.port}"
    ):
        raise ValueError("仅支持固定指向本机端口的聊天服务商")
    if not isinstance(models, (list, tuple)) or not 1 <= len(models) <= 8192:
        raise ValueError("需要有效的模型列表")
    if not all(isinstance(m, str) and m.isprintable() and m.strip() and len(m) <= 512 for m in models):
        raise ValueError("模型名称不正确")
    names = list(dict.fromkeys(m.strip() for m in models))
    return {
        "API_URL": url,
        "API_KEY": "",
        "provider_name": definition.name,
        "name": definition.name,
        "capability_type": "chat",
        "认证方式": definition.auth_type,
        "模型列表": names,
        "模型名称": names[0],
        "local_provider_owner": plugin,
    }


def sync_profile(cfg, info):
    if cfg.secrets_locked:
        raise PermissionError("请先解锁 DriFox 服务商配置")
    saved = cfg.llm_saved_providers.value or {}
    name = info["provider_name"]
    cid = provider_profile.compute_provider_config_id(info)
    old = saved.get(cid)
    if old is None:
        if any(entry.get("provider_name") == name for entry in saved.values()):
            return "manual"
        changed = dict(saved)
        provider_profile.apply_provider_save(changed, info, name, is_new=True)
        status = "created"
    else:
        identity = ("provider_name", "local_provider_owner", "API_URL", "API_KEY")
        if any(old.get(key) != info[key] for key in identity):
            return "manual"
        if old.get("模型列表") == info["模型列表"]:
            return "unchanged"
        changed = {**saved, cid: {**old, "模型列表": info["模型列表"]}}
        status = "updated"
    cfg.set(cfg.llm_saved_providers, changed, save=True)
    return status


def sync_local_provider(plugin, provider_name, models):
    """Resolve authoritative plugin ownership, loopback address, and stored identity.

    This is an internal desktop-only command. The UI capability checks its
    caller's access and supplies the trusted plugin scope; no private record or
    connection credential is returned.
    """
    definition = provider_registry.ProviderRegistry.get_instance().get(provider_name)
    return sync_profile(base_settings(), local_profile(plugin, definition, models))
