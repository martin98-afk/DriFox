"""Session-local reasoning effort, scoped to the exact provider configuration and model."""

from . import model_capabilities as model_metadata

_KEY = "reasoning_effort_override"


def _identity(config):
    return str(config.get("config_id") or ""), str(config.get("模型名称") or "")


def _values(config):
    enabled = str(config.get("思考模式", True)).strip().lower() not in ("", "0", "false", "off", "no", "disabled", "none")
    if not enabled or not all(_identity(config)):
        return []
    caps = model_metadata.resolve_model_capabilities(config)
    if not caps.get("supports_thinking") or caps.get("thinking_param") != "reasoning_effort":
        return []
    return list(dict.fromkeys(str(v) for v in (caps.get("reasoning_effort_values") or []) if v))


def _override(session, config, values):
    saved = session.metadata.get(_KEY) if session is not None else None
    if not isinstance(saved, dict) or (saved.get("config_id"), saved.get("model")) != _identity(config):
        return ""
    value = saved.get("effort")
    return value if value in values else ""


def effective_session_config(session, config):
    if session is None or not session.metadata.get(_KEY):
        return config
    effort = _override(session, config, _values(config))
    return {**config, "思考等级": effort} if effort else config


def describe_effort(session, config):
    provider, model = _identity(config)
    values = _values(config)
    override = _override(session, config, values)
    raw = config.get("思考等级")
    value = override or (model_metadata.normalize_reasoning_effort(raw, values) if raw and values else "")
    return dict(provider=provider, model=model, values=values, value=value, override=override)


def set_effort(session, config, provider, model, effort):
    """Reject delayed mutations after model switches; never modify shared model defaults."""
    if not provider or not model or (provider, model) != _identity(config):
        return "模型已变更，请重新打开选择器"
    if not effort:
        session.metadata.pop(_KEY, None)
    else:
        if effort not in _values(config):
            return "该模型不支持这个思考强度"
        session.metadata[_KEY] = dict(config_id=provider, model=model, effort=effort)
    return ""


def cycle_effort(session, config):
    """Advance within the model's declared levels, using the middle level as fallback."""
    data = describe_effort(session, config)
    values, current = data["values"], data["value"]
    if not values:
        return None
    try:
        index = [value.lower() for value in values].index(current.lower())
    except ValueError:
        index = (len(values) - 1) // 2
    following = values[(index + 1) % len(values)]
    if set_effort(session, config, data["provider"], data["model"], following):
        return None
    return current, following
