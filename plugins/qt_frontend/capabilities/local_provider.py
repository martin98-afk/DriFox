"""将插件发现的本机模型同步到模型选择器，不开放整个服务商配置。"""

from __future__ import annotations

import threading
from urllib.parse import urlsplit


def _local_profile(plugin, definition, models):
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


def _sync(controller, profiles, info):
    cfg = controller.cfg
    if cfg.secrets_locked:
        raise PermissionError("请先解锁 DriFox 服务商配置")
    saved = cfg.llm_saved_providers.value or {}
    name = info["provider_name"]
    cid = profiles.compute_provider_config_id(info)
    old = saved.get(cid)
    if old is None:
        if any(entry.get("provider_name") == name for entry in saved.values()):
            return "manual"
        changed = dict(saved)
        profiles.apply_provider_save(changed, info, name, is_new=True)
        status = "created"
    else:
        identity = ("provider_name", "local_provider_owner", "API_URL", "API_KEY")
        if any(old.get(key) != info[key] for key in identity):
            return "manual"
        if old.get("模型列表") == info["模型列表"]:
            return "unchanged"
        # 不替换名称、手选模型、停用项或用户自定义参数。
        changed = {**saved, cid: {**old, "模型列表": info["模型列表"]}}
        status = "updated"
    cfg.set(cfg.llm_saved_providers, changed, save=True)
    for window in controller._all_windows():
        window._load_model_configs()
    return status


def connect_local(host, ctx):
    """调用方只能传入服务商名和模型名，目的地址取当前注册定义。"""
    from ..dependencies import provider_profiles, provider_registry
    from ..widgets.cards.global_card_controller import get_global_card_controller

    def sync(provider_name, models):
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("请在界面线程接入服务商")
        if ctx.check_access:
            ctx.check_access()
        definition = provider_registry.ProviderRegistry.get_instance().get(provider_name)
        info = _local_profile(ctx.plugin, definition, models)
        controller = get_global_card_controller()
        if controller is None:
            raise RuntimeError("对话窗口尚未就绪")
        return _sync(controller, provider_profiles, info)

    return sync
