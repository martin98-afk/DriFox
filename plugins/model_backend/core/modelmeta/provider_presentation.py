"""Provider editor data. Do not copy plugin capabilities, account configuration or callbacks."""

from dataclasses import dataclass
from inspect import Parameter, signature
from urllib.parse import urlsplit

from ...registries.provider_registry import ProviderRegistry


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    placeholder: str


@dataclass(frozen=True)
class Template:
    name: str
    default_model: str
    capability_type: str
    extra_quota_fields: tuple[Field, ...]
    has_login: bool
    has_models: bool
    login_hint: str


def _provider(name):
    return ProviderRegistry.get_instance().get(name)


def _template(provider):
    caps = getattr(provider, "capabilities", {}) or {}
    fields = tuple(Field(str(f.key), str(f.label), str(f.placeholder)) for f in
                   (getattr(provider, "extra_quota_fields", None) or ()))
    return Template(str(provider.name), str(getattr(provider, "default_model", "") or ""),
                    str(getattr(provider, "capability_type", "") or "chat"), fields,
                    callable(caps.get("login_hook")), callable(caps.get("models_hook")),
                    str(caps.get("login_hint") or ""))


def provider_template(name):
    provider = _provider(name)
    return _template(provider) if provider else None


def quota_templates():
    return [_template(p) for p in ProviderRegistry.get_instance().all() if getattr(p, "extra_quota_fields", None)]


def provider_icon(name):
    provider = _provider(name)
    if provider:
        return tuple(str(getattr(provider, key, "") or "") for key in ("icon", "icon_dir", "icon_dir_light"))
    return None


def provider_info(name, saved_auth="", *, has_url=False):
    try:
        provider = _provider(name)
    except Exception:
        provider = None
    auth = str(getattr(provider, "auth_type", "") or "").strip() or str(saved_auth or "").strip() or "bearer"
    urls = [str(u).strip() for u in getattr(provider, "preset_urls", ()) or () if str(u or "").strip()]
    if not urls:
        urls = [str(getattr(provider, "api_url", "") or "").strip()]
    public = []
    for url in dict.fromkeys(urls):
        try:
            parsed = urlsplit(url)
        except ValueError:
            continue
        if url and not (parsed.username or parsed.password or parsed.query or parsed.fragment):
            public.append(url)
    caps = getattr(provider, "capabilities", {}) or {}
    models = callable(caps.get("models_hook"))
    chat = callable(caps.get("health_probe")) or (
        not models and str(saved_auth or "").lower() in ("bearer", "none", "anthropic")
    )
    return dict(auth=auth, urls=public, family=str(getattr(provider, "family", "") or ""),
                can_refresh=bool(has_url or models), probe="chat" if chat else "list")


def provider_login(name, *, cancel_event=None):
    """Invoke only a registered login for the selected provider, exactly once."""
    provider = _provider(name)
    hook = (provider.capabilities or {}).get("login_hook") if provider else None
    if not callable(hook) or (cancel_event is not None and cancel_event.is_set()):
        return {}
    try:
        params = signature(hook).parameters
    except (TypeError, ValueError):
        params = {}
    accepts = "cancel_event" in params or any(p.kind == Parameter.VAR_KEYWORD for p in params.values())
    result = (hook(cancel_event=cancel_event) if accepts else hook()) or {}
    return {"api_key": str(result.get("api_key") or ""), "info": str(result.get("info") or "")}


def restore_login(name, original, payload, login_key):
    old = str(original.get("API_KEY") or "").strip()
    if not old or not login_key or login_key != payload.get("API_KEY") or old == login_key:
        return False
    if name != original.get("provider_name") or original.get("API_URL") != payload.get("API_URL"):
        return False
    provider = _provider(name)
    hook = (provider.capabilities or {}).get("recover_login_hook") if provider else None
    return bool(callable(hook) and hook(old, login_key))
