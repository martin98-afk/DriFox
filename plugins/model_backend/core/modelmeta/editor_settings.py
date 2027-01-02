"""模型设置应用服务：持久化命令与展示用声明快照，不依赖前端框架。

调用方提交当前表单值，配置读改写、冲突识别和默认服务商 ID 迁移
由模型域完成。返回值只含前端需要的状态和选择标识，不返回完整配置。
"""

from copy import deepcopy

from ...dependencies import base_settings, constants
from ...inference.protocol_dispatch import RESPONSES_TRANSPORT_ID
from ...registries.transport_registry import TransportRegistry
from .model_catalog import recent_models
from .provider_presentation import (
    provider_template as provider_template,
    quota_templates as quota_templates,
    provider_icon as provider_icon,
    provider_info as provider_info,
    provider_login as provider_login,
    restore_login as restore_login,
)
from .model_declarations import (
    apply_declarations,
    apply_protocol_entry,
    describe_source,
    read_declarations,
    read_protocol_entry,
)
from .model_refresh_service import STATUS_OK, STATUS_UNREACHABLE, now_ts_str
from .provider_profile import ProviderConfigCollision, apply_provider_save


def _provider_target(settings, config_id):
    if not isinstance(config_id, str) or not config_id:
        return None
    if getattr(settings, "secrets_locked", False) or getattr(settings, "_suppress_save_reason", ""):
        return None
    saved = settings.llm_saved_providers.value
    if not isinstance(saved, dict) or not isinstance(saved.get(config_id), dict):
        return None
    return saved


def select_default_v1(config_id):
    """Set only the new-session default. Existing windows keep their own selection."""
    settings = base_settings()
    if _provider_target(settings, config_id) is None:
        return {"version": 1, "ok": False}
    changed = settings.llm_selected_model.value != config_id
    if changed:
        settings.set(settings.llm_selected_model, config_id, save=True)
    return {"version": 1, "ok": True, "changed": changed, "default_id": config_id}


def remove_provider_v1(config_id, expected_provider, expected_name):
    """Commit a confirmed removal against current settings, including legacy defaults."""
    from ...dependencies import removed_provider

    settings = base_settings()
    saved = _provider_target(settings, config_id)
    if saved is None:
        return {"version": 1, "ok": False}
    info = saved[config_id]
    provider = info.get("provider_name", config_id)
    if provider != expected_provider or (info.get("name") or "") != expected_name:
        return {"version": 1, "ok": False}
    remaining = dict(saved)
    del remaining[config_id]
    current = settings.llm_selected_model.value
    changed = current == config_id or (current == provider and current not in remaining)
    default = next(iter(remaining), "") if changed else current
    settings.set(settings.llm_saved_providers, remaining, save=not changed)
    if changed:
        settings.set(settings.llm_selected_model, default, save=True)
    try:
        removed_provider.cleanup_removed(config_id)
    except Exception as exc:
        from loguru import logger

        logger.warning("Provider cleanup unavailable: {}", type(exc).__name__)
    return {"version": 1, "ok": True, "changed": changed, "default_id": default}


def provider_choices_v1() -> dict:
    from ...registries.provider_registry import ProviderRegistry

    return ProviderRegistry.get_instance().editor_choices_v1()


def provider_status_v1() -> dict:
    from ...registries.provider_registry import ProviderRegistry

    return {"version": 1, "ready": ProviderRegistry.get_instance().is_ready()}


def on_providers_ready_v1(callback):
    from ...registries.provider_registry import ProviderRegistry

    ProviderRegistry.get_instance().add_ready_listener(
        lambda: callback({"version": 1, "event": "providers.ready"})
    )


def warm_provider_choices_v1():
    """Worker only. The registry coalesces concurrent scans."""
    from ...registries.provider_registry import ProviderRegistry

    ProviderRegistry.get_instance().ensure_loaded()


def save_provider(provider_name: str, form: dict, *, is_new: bool = False) -> dict:
    settings = base_settings()
    if getattr(settings, "secrets_locked", False):
        return {"ok": False, "reason": "locked"}
    draft = deepcopy(form)
    saved = deepcopy(settings.llm_saved_providers.value or {})
    old_id = "" if is_new else str(draft.get("config_id") or "")
    try:
        config_id = apply_provider_save(saved, draft, provider_name, is_new=is_new)
    except ProviderConfigCollision as exc:
        return {"ok": False, "reason": "collision", "existing_name": exc.existing_name}

    migrated_from = old_id if old_id and old_id != config_id and old_id not in saved else ""
    settings.set(settings.llm_saved_providers, saved, save=True)
    if migrated_from and settings.llm_selected_model.value == migrated_from:
        settings.set(settings.llm_selected_model, config_id, save=True)
    return {"ok": True, "config_id": config_id, "migrated_from": migrated_from}


def declaration_snapshot(provider: str, model: str) -> dict:
    overrides = base_settings().llm_model_overrides.value or {}
    protocol = read_protocol_entry(overrides, provider, model)
    if protocol == "responses":
        protocol = f"transport:{RESPONSES_TRANSPORT_ID}"
    return {
        "declared": deepcopy(read_declarations(overrides, provider, model)),
        "protocol": protocol,
    }


def protocol_options() -> tuple:
    options = [("自动", "")]
    options.extend(
        (getattr(transport, "display_name", None) or tid, f"transport:{tid}")
        for tid, transport in TransportRegistry.get_instance().transports().items()
    )
    return tuple(options)


def save_declarations(provider: str, model: str, declared: dict, protocol: str) -> None:
    """一次命令处理六键声明 + 模型级接口，保留其余模型参数。"""
    settings = base_settings()
    overrides = settings.llm_model_overrides.value or {}
    updated = apply_declarations(overrides, provider, model, declared)
    updated = apply_protocol_entry(updated, provider, model, protocol)
    settings.set(settings.llm_model_overrides, updated, save=True)


def source_label(source) -> str:
    return describe_source(source)


def initial_models(provider: str, saved_models, current_model, template_model, *, is_new=False, custom=False,
                   selected=None, disabled=None) -> list:
    """模型编辑器初始化统一：存档优先，词典回退，保留当前选择且过滤旧版本。"""
    names = list(saved_models) if isinstance(saved_models, list) else []
    if not names and not custom:
        merged = constants.get_merged_provider_models() or {}
        if provider in merged:
            names = list(merged[provider])
        elif not is_new and template_model:
            names = [template_model]
    if current_model and current_model not in names:
        names.append(current_model)
    return recent_models([str(m) for m in names if m], selected, disabled)


def switched_models(provider: str, default_model: str, *, custom=False) -> list:
    """切换供应商后重建模型目录，而不是复用原供应商的模型。"""
    merged = {} if custom else constants.get_merged_provider_models() or {}
    names = list(merged.get(provider, []))
    if default_model and default_model not in names:
        names.append(default_model)
    return recent_models([str(m) for m in names if m])


def merge_fetched_models(existing, fetched, current_model, disabled) -> dict:
    """拉取后的模型目录同步策略，两种前端按结果增量渲染。"""
    fetched = [str(m) for m in (fetched or []) if m]
    keep = set(recent_models(list(existing) + fetched, current_model, disabled))
    return {
        "existing": [m for m in existing if m in keep],
        "fetched": [m for m in fetched if m in keep],
        "meta": {"ts": now_ts_str(), "status": STATUS_OK},
    }


def failed_fetch_status() -> dict:
    return {"ts": now_ts_str(), "status": STATUS_UNREACHABLE}


def _catalog_snapshot(result) -> dict:
    """Only status/counts cross the presentation contract, never raw metadata maps."""
    caps = getattr(result, "model_capabilities", {}) or {}
    providers = getattr(result, "provider_models", {}) or {}
    fetched_at = getattr(result, "fetched_at", None)
    from_cache = bool(getattr(result, "from_cache", False))
    return {
        "count": len(caps),
        "dynamic_count": sum(len(models) for models in providers.values()),
        "has_cache": bool(caps or providers),
        "fetched_at": fetched_at,
        "from_cache": from_cache,
        "ok": fetched_at is not None and not from_cache,
    }


def catalog_status() -> dict:
    from . import models_dev_sync

    return _catalog_snapshot(models_dev_sync.get_dynamic_models())


def refresh_catalog(on_done, *, force=False, prefer_cached=False) -> None:
    """One desktop/settings workflow; join existing work and deliver a small status.

    Only the explicit manual refresh forces a network request. A new conversation
    prefers the current cache, but joins an already running refresh first.
    The existing single-flight service owns all request/disk/cache decisions.
    """
    from . import models_dev_sync

    def finished(result):
        on_done(_catalog_snapshot(result))

    if prefer_cached and not force:
        if models_dev_sync.join_pending_refresh(finished):
            return
        snapshot = catalog_status()
        if snapshot["has_cache"]:
            on_done(snapshot)
            return
    models_dev_sync.refresh_dynamic_models_async(force=force, on_done=finished, join_if_busy=True)


def start_provider_refresh() -> None:
    from .model_refresh_service import ModelRefreshService

    ModelRefreshService.get_instance().start()


def stop_provider_refresh() -> None:
    from .model_refresh_service import ModelRefreshService

    if ModelRefreshService._instance is not None:
        ModelRefreshService._instance.stop()


def subscribe_provider_refresh(on_changed):
    """Subscribe only to a change notification, not a mutable refresh service."""
    from weakref import WeakMethod
    from .model_refresh_service import ModelRefreshService

    channel = ModelRefreshService.get_instance().refresh_finished
    token = None

    def unsubscribe(*_):
        nonlocal token
        if token is not None:
            current, token = token, None
            channel.disconnect(current)

    try:
        # A deferred Qt destruction may follow collection of the Python owner.
        # Retire the channel token when its weak target dies, too.
        callback = WeakMethod(on_changed, unsubscribe)
    except TypeError:
        def callback():
            return on_changed

    def changed(*_):
        handler = callback()
        if handler is not None:
            handler()

    token = channel.connect(changed)
    return unsubscribe


# Settings list and editor workflows share model/profile policy.  Results are
# presentation values only; never return a saved provider definition or secret.
def _provider_group(provider_name, info, definition=None):
    from ...registries.provider_registry import ProviderRegistry

    if definition is None:
        try:
            definition = ProviderRegistry.get_instance().get(provider_name)
        except Exception:
            pass
    caps = getattr(definition, "capabilities", None) or {}
    declared = str(caps.get("list_group", "") or "")
    if declared in ("OAuth", "Coding Plan", "本地", "API"):
        return declared
    if caps.get("login_hook"):
        return "OAuth"
    if getattr(definition, "coding_plan_fetcher", None) or "-coding" in str(provider_name or "").lower():
        return "Coding Plan"
    api_url = str(info.get("API_URL", "") or "").lower()
    if str(info.get("认证方式", "") or "").lower() == "none" or "localhost" in api_url:
        return "本地"
    return "API"


def provider_group(provider_name, info):
    return _provider_group(provider_name, info)


def provider_group_key(config_id, info):
    from .provider_profile import resolve_capability_type

    capability = resolve_capability_type(info)
    if capability != "chat":
        return f"cap:{capability}"
    return _provider_group(info.get("provider_name", config_id), info)


def saved_provider_rows(providers):
    """Group/suffix each configuration without returning the configuration itself."""
    from .provider_profile import resolve_capability_type

    counts = {}
    rows = []
    for config_id, info in providers.items():
        name = info.get("provider_name", config_id)
        suffix = counts.get(name, 0)
        counts[name] = suffix + 1
        cap = resolve_capability_type(info)
        group = _provider_group(name, info) if cap == "chat" else cap
        rows.append((config_id, suffix, cap, group))
    return rows


def provider_wall_projection():
    """One registry snapshot of named display rows; no raw definition or URL secret."""
    from urllib.parse import urlparse
    from ...registries.provider_registry import ProviderRegistry

    result = []
    for p in ProviderRegistry.get_instance().all():
        capability = str(getattr(p, "capability_type", "chat") or "chat")
        info = {"认证方式": getattr(p, "auth_type", ""), "API_URL": getattr(p, "api_url", "")}
        group = _provider_group(p.name, info, p) if capability == "chat" else capability
        try:
            caption = urlparse(info["API_URL"]).hostname or ""
        except (TypeError, ValueError):
            caption = ""
        caption = caption or str(getattr(p, "family", "") or "")
        result.append((p.name, capability, group, caption))
    return result


def reorder_saved_providers(name, target, *, before=True):
    """Only a same-group move may change the authoritative configuration order."""
    settings = base_settings()
    if getattr(settings, "secrets_locked", False):
        return False
    providers = settings.llm_saved_providers.value or {}
    if not name or not target or name == target or name not in providers or target not in providers:
        return False
    if provider_group_key(name, providers[name]) != provider_group_key(target, providers[target]):
        return False
    keys = list(providers)
    keys.remove(name)
    keys.insert(keys.index(target) + (0 if before else 1), name)
    settings.set(settings.llm_saved_providers, {key: providers[key] for key in keys}, save=True)
    return True


def provider_model_rows(info):
    """Enabled state for settings search, including old current-only configurations."""
    from .provider_save_plan import filter_disabled_models, is_model_disabled

    models = info.get("模型列表")
    names = [name for name in models if isinstance(name, str) and name] if isinstance(models, list) else []
    enabled = filter_disabled_models(names, info)
    total = len(names)
    enabled_count = len(enabled)
    current = info.get("模型名称")
    if isinstance(current, str) and current and current not in names:
        names.append(current)
        if not is_model_disabled(current, info):
            enabled.append(current)
    enabled_names = set(enabled)
    return {
        "has_list": isinstance(models, list), "total": total, "enabled_count": enabled_count,
        "models": [(name, name in enabled_names) for name in names],
        "any_enabled": bool(enabled),
    }


def provider_model_counts(info):
    from .provider_save_plan import filter_disabled_models

    models = info.get("模型列表")
    if not isinstance(models, list):
        return None
    return len(models), len(filter_disabled_models(models, info))


def prepare_provider_edit(form_values, old_info, disabled_models=None):
    """Return a non-secret edit plan; the UI already owns its directly entered fields.

    The outgoing plan cannot echo API_KEY, extra credentials, or an entire saved
    provider record. The caller supplies only the old model list/config id for
    clear confirmation and identity preservation.
    """
    from .provider_save_plan import build_provider_save_plan

    plan = build_provider_save_plan(form_values, old_info, {}, disabled_models=disabled_models)
    plan["payload"].pop("API_KEY", None)
    return plan


def editor_recent_models(models, selected=None, disabled=None):
    return recent_models(models, selected, disabled)


def sync_local_provider(plugin, provider_name, models):
    from .local_provider import sync_local_provider as sync

    return sync(plugin, provider_name, models)


def _model_discovery_hook(provider_name):
    from ...registries.provider_registry import ProviderRegistry

    provider = ProviderRegistry.get_instance().get(provider_name)
    return provider.capabilities.get("models_hook") if provider else None


def model_discovery_missing_field(provider_name, api_url, has_key, auth):
    """Form validation based on the provider's authoritative discovery mode."""
    if _model_discovery_hook(provider_name) is not None:
        return ""
    if not api_url:
        return "API URL"
    if not has_key and auth.lower() != "none":
        return "API Key"
    return ""


def normalize_model_discovery(result):
    """A hook may return a list or the built-in (models, filtered, status) tuple."""
    models, removed = result, ()
    if isinstance(result, tuple):
        models = result[0]
        if len(result) > 1:
            removed = result[1]
    if any(isinstance(items, (str, bytes, dict)) for items in (models, removed)):
        raise ValueError("模型接口未返回有效列表")
    return list(models), list(removed)


def fetch_model_preview(api_url, api_key, provider_name, auth, capability, current_model):
    """Explicit desktop form preview. Resolve and invoke hooks here, never return them."""
    hook = _model_discovery_hook(provider_name)
    if hook is not None:
        result = hook({
            "API_URL": api_url, "API_KEY": api_key, "模型名称": current_model, "认证方式": auth,
        })
    else:
        missing = model_discovery_missing_field(provider_name, api_url, bool(api_key), auth)
        if missing:
            raise ValueError(missing)
        result = fetch_provider_models(api_url, api_key, provider_name, auth, capability)
    return normalize_model_discovery(result)


def fetch_provider_models(api_url, api_key, provider_name, auth_type="bearer", capability_type="chat"):
    """Existing desktop compatibility entry for the built-in direct discovery."""
    from .provider_models import fetch_provider_models as fetch

    return fetch(api_url, api_key, provider_name, auth_type, capability_type)


def filter_fetched_models(models, capability_type="chat"):
    from .provider_models import filter_fetched_models as filter_models

    return filter_models(models, capability_type)


def _sync_context_declaration(existing: dict, model_fields: dict) -> None:
    """同步参数页的上下文长度和已有的高优先级声明，未声明的模型保持自动。"""
    # 网页回传数字字符串，底部卡片回传整数及隐藏的旧「上下文长度」。
    value = model_fields.get("最大Token", model_fields.get("上下文长度"))
    try:
        limit = int(value)
    except TypeError, ValueError:
        return
    if limit <= 0:
        return
    existing["最大Token"] = existing["上下文长度"] = limit
    if existing.get("声明_上下文长度") not in (None, ""):
        existing["声明_上下文长度"] = limit


def save_parameters(config_id, provider, model, fields):
    """Parameter editors can never write provider settings or redirect a stale edit."""
    if not config_id or not provider or not model or not isinstance(fields, dict):
        return False
    settings = base_settings()
    if getattr(settings, "secrets_locked", False):
        return False
    saved = (settings.llm_saved_providers.value or {}).get(config_id)
    if saved is not None and saved.get("provider_name", config_id) != provider:
        return False
    allowed = {k: deepcopy(v) for k, v in fields.items() if k in constants.MODEL_LEVEL_KEYS}
    if not allowed:
        return False
    overrides = deepcopy(settings.llm_model_overrides.value or {})
    key = f"{provider}||{model}"
    current = overrides.setdefault(key, {})
    current.update(allowed)
    _sync_context_declaration(current, allowed)
    settings.set(settings.llm_model_overrides, overrides, save=True)
    return True


def remember_selection(config_id, model, provider):
    """Only a manual selection can change the new-session default. Preserve all unrelated entries."""
    settings = base_settings()
    saved = deepcopy(settings.llm_saved_providers.value or {})
    if not config_id or not model or config_id not in saved or getattr(settings, "secrets_locked", False):
        return False
    entry = saved[config_id]
    if provider and entry.get("provider_name", config_id) != provider:
        return False
    entry["模型名称"] = model
    settings.set(settings.llm_saved_providers, saved, save=True)
    settings.set(settings.llm_selected_model, config_id, save=True)
    return True
