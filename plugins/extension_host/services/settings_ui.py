"""Desktop settings operations, not a registry or configuration-store handle.

This service is restricted to qt_frontend's existing trusted desktop settings
surface. Untrusted plugin/assistant routes still check their own field and
caller permissions. Form reads are separate from public-field operations, so
password/environment values never enter public reads or the catalogue.
"""

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4
from threading import Lock
from weakref import ref

from loguru import logger

from . import _manager
from . import desktop_plugins
from .preferences import assistant_keys, assistant_row, preferences, save_assistant
from ..contracts.plugin_display import plugin_display_name
from ..managers import plugin_config_store

_DISPLAY_KEYS = (
    "display_name", "keywords", "version", "description", "capabilities", "icon", "license",
    "author", "homepage", "repository", "api_version", "min_host_version",
)
_MODEL_USE_CAPS = frozenset(
    {"model.config", "model.config_for", "model.complete", "model.set", "provider.list", "model.enumerate"}
)
_STATE_RANK = {"missing": 0, "unconfigured": 1, "ok": 1, "none": 3}
_GENERATION_LOCK = Lock()
_SCHEMA_TOKENS = {}


def _generation(info):
    """Unique token; replacing a PluginInfo cannot accidentally reuse its old id."""
    with _GENERATION_LOCK:
        token = getattr(info, "_settings_catalog_generation", None)
        if token is None:
            token = uuid4().hex
            info._settings_catalog_generation = token
        return token


def schema_for(plugin):
    """Current declarative form metadata, not a registry or mutable registration API."""
    return desktop_plugins.get_schema(plugin)


def schemas():
    return desktop_plugins.list_schemas()


def _status(plugin, schema):
    if schema is None:
        return "none", []
    fields = schema.form_fields
    required = [f for f in fields if f.required and f.type not in ("bool", "link", "action")]
    checked = required or [f for f in fields if f.type in ("text", "password", "textarea")]
    if not checked:
        return "ok", []
    try:
        values = plugin_config_store.PluginConfigStore().effective_values(plugin)
    except Exception as exc:
        logger.debug(f"[PluginSettings] {plugin} 配置状态判定失败: {exc}")
        return "ok", []
    missing = [f.label for f in checked if values.get(f.key) is None or not str(values[f.key]).strip()]
    if required and missing:
        return "missing", missing
    if len(missing) == len(checked):
        return "unconfigured", []
    return "ok", []


def config_status(plugin):
    """Only return completeness, never the values used to determine it."""
    return _status(plugin, schema_for(plugin))


def _field(plugin, key, *, public=False):
    schema = schema_for(plugin)
    field = schema.get_field(key) if schema is not None else None
    if field is None or field.hidden or field.type in ("link", "action"):
        raise ValueError("配置字段未声明或不在设置表单中")
    if public and (field.env or field.type == "password"):
        raise ValueError("公共设置字段不包含密码或环境变量")
    return field


def form_values(plugin):
    """Local user form only: existing visible fields, excluding hidden/action/link."""
    schema = schema_for(plugin)
    if schema is None:
        return {}
    values = plugin_config_store.PluginConfigStore().effective_values(plugin)
    return {f.key: values[f.key] for f in schema.form_fields
            if f.type not in ("link", "action") and f.key in values}


def save_form_field(plugin, key, value, *, expected_field):
    """Persist and re-read a visible desktop form field; refuse stale controls."""
    field = _field(plugin, key)
    if field != expected_field:
        return False, None
    store = plugin_config_store.PluginConfigStore()
    saved = store.set_values(plugin, {key: value})
    return saved, store.get(plugin, key)


def public_value(plugin, key):
    """Public settings readers may not access environment, hidden or password fields."""
    _field(plugin, key, public=True)
    return plugin_config_store.PluginConfigStore().get(plugin, key)


def save_public_fields(plugin, changes, *, expected=None, expected_schema=None):
    """Explicit public fields only, preserving the existing store's atomic CAS."""
    if expected_schema is not None and schema_for(plugin) is not expected_schema:
        return False
    for key in changes.keys() | (expected or {}).keys():
        _field(plugin, key, public=True)
    return plugin_config_store.PluginConfigStore().set_values(plugin, changes, expected=expected)


def pipeline_groups():
    """Only enabled context threshold declarations; no unrelated plugin configuration."""
    groups = []
    for plugin in _manager().get_enabled_plugins():
        if getattr(plugin, "load_blocked", False):
            continue
        schema = schema_for(plugin.name)
        if schema is None:
            continue
        grouped = {}
        for field in schema.form_fields:
            if isinstance(field.pipeline, dict) and field.type not in ("password", "link", "action") and not field.env:
                group = str(field.pipeline.get("group") or plugin.name)
                grouped.setdefault(group, []).append(field)
        display = plugin.manifest.get("display_name")
        label = (str(display.get("zh") or next(iter(display.values()), plugin.name))
                 if isinstance(display, dict) else str(display or schema.title or plugin.name))
        for group, fields in grouped.items():
            groups.append({"id": f"{plugin.name}:{group}", "plugin": plugin.name,
                           "label": label if len(grouped) == 1 else f"{label} · {group}",
                           "source": label, "fields": fields})
    return groups


def pipeline_values():
    values = {}
    store = plugin_config_store.PluginConfigStore()
    for group in pipeline_groups():
        plugin = group["plugin"]
        try:
            raw = store.effective_values(plugin)
        except Exception:
            raw = {}
        for field in group["fields"]:
            values[f"{plugin}::{field.key}"] = raw.get(field.key, field.default)
    return values


def save_pipeline_fields(plugin, changes):
    allowed = {f.key for group in pipeline_groups() if group["plugin"] == plugin for f in group["fields"]}
    if not changes.keys() <= allowed:
        return False
    return save_public_fields(plugin, changes)


def plugin_label(plugin, *, fallback=None):
    pm = _manager()
    info = pm.get_plugin(plugin) if pm.is_initialized() else None
    label = plugin_display_name(info.manifest) if info else ""
    return label or (plugin if fallback is None else fallback)


def manifest_label(manifest):
    """Resolve existing display-only input; does not look up arbitrary metadata."""
    return plugin_display_name(manifest)


def skill_display(plugin):
    pm = _manager()
    info = pm.get_plugin(plugin)
    if info is None:
        return {"plugin_title": plugin}, {}
    manifest = info.manifest
    menu = manifest.get("skill_menu")
    description = manifest.get("description")
    icons = info.icon_config or {}
    return {
        "plugin_title": plugin_display_name(manifest) or plugin,
        "plugin_desc": description.strip() if isinstance(description, str) else "",
        "icon_light": str(icons.get("light") or ""),
        "icon_dark": str(icons.get("dark") or ""),
    }, deepcopy(menu) if isinstance(menu, dict) else {}


@dataclass(frozen=True)
class SettingsPlugin:
    """Explicit UI catalogue metadata, with no PluginInfo methods or raw manifest."""
    name: str
    title: str
    version: str
    description: str
    path: Path
    is_system: bool
    overridden_by: str
    deps_conflict_reason: str
    generation: str
    manifest: dict


@dataclass(frozen=True)
class CatalogueField:
    key: str
    label: str
    description: str
    collapsed_group: str


@dataclass(frozen=True)
class CatalogueSchema:
    title: str
    form_fields: tuple[CatalogueField, ...]
    generation: str


def _catalogue_schema(schema):
    """List/search metadata only: no defaults, action arguments or hidden fields."""
    if schema is None:
        return None
    identity = id(schema)
    with _GENERATION_LOCK:
        current = _SCHEMA_TOKENS.get(identity)
        if current is None or current[0]() is not schema:
            def released(reference):
                with _GENERATION_LOCK:
                    old = _SCHEMA_TOKENS.get(identity)
                    if old is not None and old[0] is reference:
                        _SCHEMA_TOKENS.pop(identity, None)

            current = (ref(schema, released), uuid4().hex)
            _SCHEMA_TOKENS[identity] = current
        token = current[1]
    return CatalogueSchema(schema.title, tuple(CatalogueField(f.key, f.label, f.description, f.collapsed_group)
                         for f in schema.form_fields), token)


def catalogue():
    """The owner determines visible entries, state, ordering and model declaration flags."""
    from drifox_zero.capabilities.catalog import expand

    pm = _manager()
    if not pm.is_initialized():
        return []
    plugins = pm.list_plugins()
    snapshots = pm.runtime_snapshots(plugins)
    declared = {schema.plugin_name: schema for schema in schemas()}
    result = []
    for plugin in plugins:
        manifest = {key: deepcopy(plugin.manifest[key]) for key in _DISPLAY_KEYS if key in plugin.manifest}
        info = SettingsPlugin(plugin.name, plugin_display_name(plugin.manifest) or plugin.name,
                              plugin.version, plugin.description, plugin.path, plugin.is_system,
                              getattr(plugin, "overridden_by", ""), getattr(plugin, "deps_conflict_reason", ""),
                              _generation(plugin), manifest)
        schema = declared.get(plugin.name)
        state, missing = _status(plugin.name, schema)
        runtime = snapshots.get(plugin.name) or {}
        result.append(dict(info=info, state=state, missing=missing, schema=_catalogue_schema(schema),
                           enabled=runtime["enabled"] if runtime else pm.is_enabled(plugin.name), runtime=deepcopy(runtime),
                           has_schema=schema is not None, components=sorted(k for k, v in (plugin.components or {}).items() if v),
                           uses_model=bool(expand(manifest.get("capabilities") or []) & _MODEL_USE_CAPS)))
    result.sort(key=lambda row: (_STATE_RANK.get(row["state"], 3), not row["info"].is_system, row["info"].name.lower()))
    return result


def icon_paths(plugin, *, generation=None):
    """Resolve icons lazily for the current plugin, never stale catalogue generations."""
    pm = _manager()
    info = pm.get_plugin(plugin) if pm.is_initialized() else None
    if info is None or (generation is not None and generation != _generation(info)):
        return {}
    return dict(info.icon_config or {})


def runtime_overview(*, query="", issues_only=False, page=1):
    """Fixed monitor page size and page recovery; calculate task counts at the source."""
    from ..capabilities.inspection import inspect_plugins

    params = dict(query=query, issues_only=issues_only, limit=30)
    report = inspect_plugins("overview", page=page, **params)
    if page > 1 and not report["items"]:
        page = 1
        report = inspect_plugins("overview", page=page, **params)
    return {"summary": report["summary"], "items": report["items"], "total": report["total"],
            "page": page, "pages": max(1, (report["total"] + 29) // 30), "has_more": report["has_more"],
            "active": sum(task["active"] for task in report["tasks"]),
            "queued": sum(task["queued"] for task in report["tasks"])}


def runtime_detail(plugin, *, page=1):
    """Dedicated detail query; no raw inspect action dispatcher exposed to settings."""
    from ..capabilities.inspection import inspect_plugins

    return inspect_plugins("detail", plugin=plugin, page=page, limit=30)
