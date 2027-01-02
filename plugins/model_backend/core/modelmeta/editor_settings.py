"""模型设置应用服务：持久化命令与展示用声明快照，不依赖前端框架。

调用方提交当前表单值，配置读改写、冲突识别和默认服务商 ID 迁移
由模型域完成。返回值只含前端需要的状态和选择标识，不返回完整配置。
"""

from copy import deepcopy

from ...dependencies import base_settings, constants
from ...inference.protocol_dispatch import RESPONSES_TRANSPORT_ID
from ...registries.transport_registry import TransportRegistry
from .model_catalog import recent_models
from .model_declarations import (
    apply_declarations,
    apply_protocol_entry,
    describe_source,
    read_declarations,
    read_protocol_entry,
)
from .model_refresh_service import STATUS_OK, STATUS_UNREACHABLE, now_ts_str
from .provider_profile import ProviderConfigCollision, apply_provider_save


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
