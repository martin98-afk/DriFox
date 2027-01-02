"""模型选择与配置合并。只在引擎内处理凭据，前端保存选择标识。"""

from __future__ import annotations

import ast
from collections import Counter

from ...dependencies import base_settings, constants
from . import model_capabilities, provider_profile, provider_save_plan
from .session_effort import (
    cycle_effort as cycle_effort,
    describe_effort as describe_effort,
    effective_session_config as effective_session_config,
    set_effort as set_effort,
)


def session_target(configs, target, requested_id):
    """Session writes must never redirect an explicit configuration to another provider."""
    cid, model = target
    if requested_id and cid != requested_id:
        return None
    return cid, model, str((configs.get(cid) or {}).get("provider_name") or "")


def provider_configs(saved: dict) -> dict:
    """多个配置可引用同一服务商。认证方式由服务商声明，其余字段以用户配置为准。"""
    result = {}
    counts = Counter()
    for cid, source in saved.items():
        config = dict(source)
        config.pop("备注", None)
        config.pop("获取地址", None)
        provider = config.get("provider_name", cid)
        for key, value in (constants.provider_default_config(provider) or {}).items():
            if key not in config or key == "认证方式":
                config[key] = value
        counts[provider] += 1
        name = config.get("name") or provider
        config["display_name"] = name if counts[provider] == 1 else f"{name} #{counts[provider]}"
        config["capability_type"] = provider_profile.resolve_capability_type(config)
        result[cid] = config
    return result


def provider_models(config: dict, cid: str) -> list[str]:
    models = config.get("模型列表", [])
    if isinstance(models, str):
        try:
            models = ast.literal_eval(models)
        except ValueError, SyntaxError:
            models = []
    if not models:
        provider = config.get("provider_name", cid)
        models = constants.get_merged_provider_models().get(provider, ())
    models = provider_save_plan.filter_disabled_models(models, config)
    current = config.get("模型名称", "")
    if current and current not in models and not provider_save_plan.is_model_disabled(current, config):
        models.insert(0, current)
    return models


def restore_frontend_selection(
    configs: dict, old_provider: str, old_model: str, old_info: dict,
    *, selected: str = "", anchor: str = "", anchored: bool = False, force_global: bool = False,
) -> tuple[str, str, str]:
    """Resolve a window's selection from an immutable configuration snapshot.

    Return provider id, model name and a diagnostic reason; no UI or settings writes.
    Config identity drift must never silently select another window's model.
    """
    if old_provider and old_provider in configs and not force_global:
        return old_provider, old_model or configs[old_provider].get("模型名称", ""), "preserve"
    if old_provider and not force_global and not configs:
        return old_provider, old_model, "pending"
    if not force_global:
        pname = str(old_info.get("provider_name", "") or "")
        if pname:
            candidates = [cid for cid, info in configs.items() if str(info.get("provider_name", "") or "") == pname]
            name = str(old_info.get("name", "") or "")
            if name and len(candidates) > 1:
                named = [cid for cid in candidates if str(configs.get(cid, {}).get("name", "") or "") == name]
                if named:
                    candidates = named
            if len(candidates) == 1:
                cid = candidates[0]
                return cid, old_model or configs[cid].get("模型名称", ""), "identity-drift"
    saved = selected if force_global else ("" if anchored else anchor)
    cid = saved if saved and saved in configs else provider_profile.chat_fallback_candidate(configs)
    return cid, configs.get(cid, {}).get("模型名称", "") if cid else "", "default"


def reload_window_selection(
    saved, previous_identity, old_provider, old_model, *, selected, anchor, anchored, force_global,
    pending, manual, aliases,
):
    """一次解析窗口重载与延迟历史恢复。只使用本窗口的标识，不写全局选择。"""
    configs = provider_configs(saved)
    cid, model, reason = restore_frontend_selection(
        configs, old_provider, old_model, previous_identity,
        selected=selected, anchor=anchor, anchored=anchored, force_global=force_global,
    )
    anchored = anchored or bool(cid)
    if pending and not manual and configs:
        name, provider, config_id = pending
        evidence = {"role": "assistant", "model_name": name, "provider_name": provider, "config_id": config_id}
        result = message_target_v1(configs, aliases, [evidence])
        if result["state"] == "resolved" and (cid, model) != (result["config_id"], result["model_name"]):
            cid, model, reason = result["config_id"], result["model_name"], "history"
            manual = True
    return {
        "configs": configs, "config_id": cid, "model_name": model, "reason": reason, "anchored": anchored,
        "pending": pending if not configs and not manual else None, "manual": manual,
    }


def provider_edit_target(identities, aliases, display, current):
    """优先使用选择卡的精确映射。失效映射不能指向另一个账号。"""
    if display:
        mapped = aliases.get(display)
        if mapped:
            return mapped if mapped in identities else ""
        for cid, names in identities.items():
            if display in names:
                return cid
    return current if current in identities else ""


def assistant_model_choices_v1():
    """复用桌面选择器的重名消歧与禁用过滤，只向工具返回公开名称。"""
    import re

    private = re.compile(
        r"://|[?&=]|#(?![0-9]+:)|(?:^|[:\s])(?:sk-|bearer\s)|api[_-]?key|password|token\s*:", re.I
    )
    choices = []
    configs = provider_configs(base_settings().llm_saved_providers.value or {})
    for cid, config in configs.items():
        name = config.get("display_name", "")
        if not name or ":" in name or config.get("capability_type", "chat") != "chat":
            continue
        if provider_id(configs, name) != cid:
            continue
        for model in provider_models(config, cid):
            value = f"{name}:{model}"
            if model and value.isprintable() and len(value) <= 160 and value == value.strip() and not private.search(value):
                choices.append(value)
    return choices


def frontend_model_options(configs: dict) -> list[dict]:
    """Command-picker projection, including capability notes and unique display names."""
    options = []
    for cid, config in configs.items():
        display = config.get("display_name", config.get("provider_name", cid))
        provider = config.get("provider_name", "")
        for model in provider_models(config, cid):
            caps = model_capabilities.get_model_capabilities(model, provider)
            options.append({"value": f"{display}:{model}", "description": (caps.get("note", "") or "").strip()})
    return sorted(options, key=lambda x: x["value"])


def frontend_selector_projection(configs: dict, current: str, *, has_saved: bool = False) -> dict:
    """Produce a single presentation snapshot; never enumerate suppliers while loading."""
    from .selector_data import build_selector_provider_data

    merged = constants.get_merged_provider_models() if configs else {}
    rows, aliases, providers = build_selector_provider_data(configs, current, merged)
    info = configs.get(current, {})
    return {
        "rows": rows, "aliases": aliases, "providers": providers,
        "current_display": (info.get("display_name") or info.get("provider_name") or current) if info else "",
        "loading": bool(not configs and has_saved),
    }



def approval_model_tree() -> list:
    """Names-only projection for the approval picker, retaining legacy fallback.

    Neither the raw provider directory nor saved provider records (with secrets)
    are sent to the frontend. The existing model directory supplies visible names.
    """
    from ...capabilities.model_meta import directory

    snapshot = directory(None)(catalog=True, names_only=True)
    tree = []
    seen = set()
    for provider in snapshot["providers"]:
        display = str(provider.get("display_name") or provider.get("id") or "").strip()
        cid = str(provider.get("id") or "").strip()
        if not display or not cid or display in seen:
            continue
        seen.add(display)
        tree.append((display, [
            (str(item["name"]).strip(), bool(item.get("is_current")))
            for item in snapshot["catalog"].get(cid, [])
            if isinstance(item, dict) and str(item.get("name") or "").strip()
        ]))
    if tree:
        return tree
    for info in (base_settings().llm_saved_providers.value or {}).values():
        if isinstance(info, dict):
            display = str(info.get("display_name") or info.get("provider_name") or "").strip()
            model = str(info.get("模型名称") or "").strip()
            if display and model:
                tree.append((display, [(model, False)]))
    return tree


def _model_overrides(overrides: dict, provider: str, model: str) -> dict:
    if not model:
        return {}
    values = overrides.get(f"{provider}||{model}")
    if values is None:
        values = overrides.get(model)
    return values if isinstance(values, dict) else {}


def normalize_thinking(config, model_name, pname):
    if model_name and config.get("声明_支持思考") in (None, ""):
        caps = model_capabilities.get_model_capabilities(model_name, pname)
        if not caps.get("supports_thinking", False):
            for key in ("思考模式", "思考等级", "思考预算"):
                config.pop(key, None)


def model_values(overrides, provider, model):
    from copy import deepcopy

    values = _model_overrides(overrides, provider, model)
    return {k: deepcopy(v) for k, v in values.items() if k in constants.MODEL_LEVEL_KEYS}


def declared_values(overrides, provider, model):
    values = model_values(overrides, provider, model)
    return {k: v for k, v in values.items() if k in model_capabilities.DECLARED_CAPABILITY_KEYS}


def parameter_snapshot(configs, overrides, cid, model):
    """Both parameter editors see the same model-only projection, including the effective budget."""
    from copy import deepcopy

    source = configs.get(cid) or {}
    provider = source.get("provider_name", cid)
    values = model_values(overrides, provider, model)
    config = finalize_config(dict(source, provider_name=provider), model, values)
    normalize_thinking(config, model, provider)
    config["最大Token"] = model_capabilities.resolve_context_limit(config)
    return provider or cid or "无", {k: deepcopy(v) for k, v in config.items() if k in constants.MODEL_LEVEL_KEYS}, model


def resolve_config(configs: dict, overrides: dict, config_id: str, model_name: str) -> dict:
    cid = config_id or provider_profile.chat_fallback_candidate(configs)
    if cid not in configs:
        return {}
    config = dict(configs[cid], config_id=cid)
    if model_name:
        config["模型名称"] = model_name
    pname = config.get("provider_name", cid)
    values = _model_overrides(overrides, pname, model_name)
    declared = {k: values[k] for k in model_capabilities.DECLARED_CAPABILITY_KEYS if k in values}
    config = model_capabilities.apply_model_defaults(config, model_name, declared=declared, provider=pname)
    config.update(values)
    normalize_thinking(config, model_name, pname)
    return config


def provider_id(configs, name, aliases=None):
    if not name or name in configs:
        return name or None
    if aliases and name in aliases and aliases[name] in configs:
        return aliases[name]
    for key in ("display_name", "provider_name"):
        for cid, config in configs.items():
            if config.get(key) == name:
                return cid
    return next(
        (cid for cid, config in configs.items() if str(config.get("provider_name") or "").lower() == name.lower()),
        None,
    )


def match_model(models, query):
    query = query.lower()
    for test in (str.__eq__, str.startswith):
        for name in models or ():
            if isinstance(name, str) and test(name.lower(), query):
                return name
    return None


def _listed(config):
    models = config.get("模型列表") or []
    if isinstance(models, str):
        try:
            models = ast.literal_eval(models)
        except (ValueError, SyntaxError):
            return []
    return models if isinstance(models, (list, tuple)) else []


def model_belongs(configs, model, cid):
    info = configs.get(cid)
    if not model or not info:
        return False
    models = _listed(info)
    return not models or info.get("模型名称") == model or model in models


def history_target(configs, model, hint="", config_id="", *, preferred=""):
    if not model or not configs:
        return None
    if config_id and model_belongs(configs, model, config_id):
        return config_id, model
    cid = provider_id(configs, hint)
    if cid and model_belongs(configs, model, cid):
        return cid, model
    # 动态供应商无列表时可以接受精确配置 ID，但不能据此推断历史来源。
    if preferred and (config := configs.get(preferred)):
        if config.get("模型名称") == model or model in _listed(config):
            return preferred, model
    matched = None
    for cid, config in configs.items():
        if config.get("模型名称") == model or model in _listed(config):
            if matched is not None:
                return None
            matched = cid
    return (matched, model) if matched is not None else None


def query_target(configs, current, query, capability_type="chat", *, profile=False):
    """返回 (配置 ID, 模型名, 错误)。档案允许显式指定动态供应商未列出的模型。"""
    value = str(query or "").strip()
    if not value:
        return None, None, None
    name, sep, model = value.partition(":")
    cid = provider_id(configs, name.strip())
    model = model.strip()
    if not cid:
        if sep:
            return None, None, ("未知供应商", f"未找到供应商: {name}")
        if profile and (target := history_target(configs, value)):
            cid, model = target
        else:
            cid, model = current, value
    info = configs.get(cid)
    if not info or info.get("capability_type", "chat") != capability_type:
        return None, None, None
    if not model:
        return cid, info.get("模型名称") or "", None
    models = provider_models(info, cid)
    matched = match_model(models, model)
    if not matched and not (profile and sep):
        return None, None, ("模型不存在", f"未找到以「{model}」开头的模型，可用: {', '.join(models)}")
    return cid, matched or model, None


def provider_target(configs, current, current_model, provider, model):
    cid = provider_id(configs, provider) if provider else current or next(iter(configs), "")
    if cid not in configs:
        return None
    info = configs[cid]
    if model:
        return cid, match_model(provider_models(info, cid), model) or model
    return cid, (current_model if cid == current else "") or info.get("模型名称", "")


def finalize_config(config, model, values):
    provider = str(config.get("provider_name") or "")
    declared = {k: values[k] for k in model_capabilities.DECLARED_CAPABILITY_KEYS if k in values}
    config = model_capabilities.apply_model_defaults(
        dict(config, 模型名称=model), model, declared=declared, provider=provider
    )
    config.update(values)
    return config


class ContextWindow:
    """只跟踪本轮模型的窗口覆盖。流内固定连接、凭据和生成参数，续请求使用新窗口。"""

    def __init__(self, config: dict):
        self._cid = config.get("config_id", "")
        self._provider = config.get("provider_name") or self._cid
        self._model = config.get("模型名称") or config.get("model")
        self._values = self._read()

    def _read(self) -> dict:
        if not self._provider or not self._model:
            return {}
        overrides = base_settings().llm_model_overrides.value or {}
        values = _model_overrides(overrides, self._provider, self._model)
        return {key: values[key] for key in model_capabilities.CONTEXT_WINDOW_KEYS if key in values}

    def refresh(self, config: dict) -> dict:
        values = self._read()
        if values == self._values:
            return config
        # 删除覆盖时按同一服务商的默认值重算，不能从当前前台选中的模型取值。
        updated = config.copy()
        removed = self._values.keys() - values.keys()
        if removed:
            saved = (base_settings().llm_saved_providers.value or {}).get(self._cid)
            source = {"provider_name": self._provider}
            if saved is not None and saved.get("provider_name", self._cid) == self._provider:
                source = provider_configs({self._cid: saved})[self._cid]
            defaults = model_capabilities.apply_model_defaults(source, self._model, provider=self._provider)
            for key in removed:
                if key in defaults:
                    updated[key] = defaults[key]
                else:
                    updated.pop(key, None)
        updated.update(values)
        self._values = values
        return updated


class ModelSelection:
    """一次解析使用同一份配置快照。新请求能看到热更新后的服务商、模型与密钥。"""

    def __init__(self, selection=None):
        self.cfg = base_settings()
        self._valid_configs = provider_configs(self.cfg.llm_saved_providers.value or {})
        selection = selection or {}
        cid = selection.get("config_id")
        if not cid:
            if selection.get("provider_name"):
                cid = self._resolve_service_provider(selection["provider_name"])
            else:
                cid = self.cfg.llm_selected_model.value
                if self._valid_configs.get(cid, {}).get("capability_type") != "chat":
                    cid = provider_profile.chat_fallback_candidate(self._valid_configs)
        self._current_provider_name = cid
        self._current_model_name = selection.get("model_name") or self._valid_configs.get(cid, {}).get("模型名称", "")

    def _get_model_list_for_provider(self, cid):
        return provider_models(self._valid_configs.get(cid, {}), cid)

    def _resolve_service_provider(self, name):
        return provider_id(self._valid_configs, name)

    def _resolve_model_config_for(self, cid, model):
        return resolve_config(self._valid_configs, self.cfg.llm_model_overrides.value or {}, cid, model)

    def _get_current_model_config(self):
        cid = self._current_provider_name
        if self._valid_configs.get(cid, {}).get("capability_type") != "chat" or not self._current_model_name:
            return {}
        return self._resolve_model_config_for(cid, self._current_model_name)

    def _resolve_provider_config(self, provider="", model=""):
        target = provider_target(self._valid_configs, self._current_provider_name, self._current_model_name, provider, model)
        return self._resolve_model_config_for(*target) if target else {}

    def _resolve_model_config_by_query(self, query, *, show_error=False, capability_type="chat"):
        cid, model, _ = query_target(self._valid_configs, self._current_provider_name, query, capability_type)
        return self._resolve_model_config_for(cid, model) if cid and model else None


def frontend_new_session_selection(configs, preferred):
    cid = preferred if preferred in configs else provider_profile.chat_fallback_candidate(configs)
    return cid, configs.get(cid, {}).get("模型名称", "")


def frontend_has_chat_provider(configs):
    return bool(provider_profile.chat_fallback_candidate(configs))


def frontend_send_model_status(config, known_provider_ids):
    """One decision for missing/disabled models and empty configured providers."""
    name = str(config.get("模型名称") or "").strip()
    if name and not provider_save_plan.is_model_disabled(name, config):
        return {"ready": True, "model": name, "setup_id": "", "disabled": False}
    cid = str(config.get("config_id") or "")
    models = config.get("模型列表")
    if (
        cid and cid in known_provider_ids and isinstance(models, list)
        and not provider_save_plan.filter_disabled_models(
            [item for item in models if isinstance(item, str) and item], config
        )
    ):
        return {"ready": False, "model": name, "setup_id": cid, "disabled": False}
    return {"ready": False, "model": name, "setup_id": "", "disabled": bool(name)}


def matching_providers(configs, model):
    return [cid for cid in configs if model_belongs(configs, model, cid)]


def disambiguate(configs, aliases, model_name, candidates, saved_model, messages, current=None):
    """Prefer session identity and recent assistant evidence. Window state is opt-in."""
    if not model_name or not candidates:
        return ""
    if len(candidates) == 1:
        return candidates[0]
    if isinstance(saved_model, dict) and str(saved_model.get("model_name") or "") == model_name:
        cid = str(saved_model.get("config_id") or "")
        if cid in candidates:
            return cid
    if messages:
        for msg in reversed(messages):
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            if str(msg.get("model_name") or "") != model_name:
                continue
            cid = str(msg.get("config_id") or "")
            if cid in candidates:
                return cid
            hint = str(msg.get("provider_name") or "")
            if hint:
                cid = provider_id(configs, hint, aliases) or ""
                if cid in candidates:
                    return cid
    if current and current[1] == model_name:
        cur_cid = current[0]
        if cur_cid in candidates:
            return cur_cid
    return ""


def message_target_v1(configs, aliases, messages, saved_model=None, *, clicked=None, current=None, partial=False):
    """Resolve a footer click or restore history without inheriting another window's choice.

    Only identity fields are accepted from the view. A click may use the current
    selection as final evidence. A restore may never use it, even if supplied.
    """
    source = clicked
    if source is None:
        source = next(
            (m for m in reversed(messages) if isinstance(m, dict) and m.get("role") == "assistant"
             and m.get("model_name")), None
        )
    none = {"version": 1, "state": "unresolved"}
    if partial and source is None:
        return {"version": 1, "state": "need_history"}
    if not isinstance(source, dict) or not source.get("model_name"):
        return none
    model = str(source["model_name"])
    hint = str(source.get("provider_name") or "")
    cid = str(source.get("config_id") or "")
    if not configs:
        if clicked is not None:
            return none
        return {"version": 1, "state": "pending", "model_name": model, "provider_name": hint, "config_id": cid}
    target = history_target(configs, model, hint, cid)
    if target:
        selected = target[0]
    else:
        candidates = matching_providers(configs, model)
        if partial and len(candidates) > 1:
            return {"version": 1, "state": "need_history"}
        fallback = None
        if clicked is not None and isinstance(current, dict):
            fallback = current.get("config_id"), current.get("model_name")
        selected = disambiguate(
            configs, aliases, model, candidates, saved_model, messages, fallback
        )
    if not selected:
        return none
    return {"version": 1, "state": "resolved", "config_id": selected, "model_name": model}
