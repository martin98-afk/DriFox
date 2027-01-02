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
from .skill_catalog import command_catalog_v1 as command_catalog_v1, skill_detail_v1 as skill_detail_v1
from .ui_catalog import (
    command_options as command_options_v1,
    edit_metadata as edit_metadata_v1,
    entry_group as entry_group_v1,
    directory_v1 as directory_v1,
    layout_allowed_v1 as layout_allowed_v1,
    navigation_v1 as navigation_v1,
)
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


def _field(schema, key, *, public=False):
    matches = [f for f in schema.fields if f.key == key] if schema else []
    field = matches[0] if len(matches) == 1 else None
    if field is None or field.hidden or field.type in ("link", "action"):
        raise ValueError("配置字段未声明或不在设置表单中")
    if public and (field.env or field.type == "password"):
        raise ValueError("公共设置字段不包含密码或环境变量")
    return field


def form_values(plugin, *, expected_schema=None):
    """Local user form only: existing visible fields, excluding hidden/action/link."""
    schema = schema_for(plugin)
    if schema is None or (expected_schema is not None and schema is not expected_schema):
        return {}
    values = plugin_config_store.PluginConfigStore().effective_values(plugin)
    if schema_for(plugin) is not schema:
        return {}
    return {f.key: values[f.key] for f in schema.form_fields
            if f.type not in ("link", "action") and f.key in values}


def save_form_field(plugin, key, value, *, expected_field, expected_schema=None):
    """Persist and re-read a visible desktop form field; refuse stale controls."""
    schema = schema_for(plugin)
    if expected_schema is not None and schema is not expected_schema:
        return False, None
    field = _field(schema, key)
    if field is not expected_field:
        return False, None
    store = plugin_config_store.PluginConfigStore()
    try:
        saved = store.set_values(plugin, {key: value}, expected_schema=schema)
    except ValueError:
        return False, None
    if saved:
        from ..dependencies import event_bus

        event_bus().publish("plugin.config.changed", plugin_name=plugin, key=key)
    actual = store.get(plugin, key)
    return (saved, actual) if schema_for(plugin) is schema else (False, None)


def public_value(plugin, key):
    """Public settings readers may not access environment, hidden or password fields."""
    schema = schema_for(plugin)
    _field(schema, key, public=True)
    value = plugin_config_store.PluginConfigStore().get(plugin, key)
    if schema_for(plugin) is not schema:
        raise ValueError("声明已变化，请重新查询")
    return value


def save_public_fields(plugin, changes, *, expected=None, expected_schema=None):
    """Explicit public fields only, preserving the existing store's atomic CAS."""
    schema = schema_for(plugin)
    if expected_schema is not None and schema is not expected_schema:
        return False
    for key in changes.keys() | (expected or {}).keys():
        _field(schema, key, public=True)
    return plugin_config_store.PluginConfigStore().set_values(plugin, changes, expected=expected, expected_schema=schema)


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


def _schema_generation(schema):
    """Opaque identity for a live schema or field. Discard its token on collection."""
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
    return token


def search_versions_v1():
    return {schema.plugin_name: _schema_generation(schema) for schema in schemas()}


def _catalogue_schema(schema):
    if schema is None:
        return None
    token = _schema_generation(schema)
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
    if generation is None:
        return desktop_plugins.icon_paths(plugin)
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


def discover_skills():
    from .skill_inventory import discover_skills as discover

    return discover()


def hooks_file():
    from ..dependencies import base_paths

    try:
        pm = _manager()
        if pm.is_initialized():
            return pm.get_global_hooks_file()
    except Exception:
        pass
    return Path(base_paths.get_app_data_dir()) / "plugins" / "user-custom" / "hooks" / "hooks.json"


def save_server_key(name, source, value):
    """仅供本机用户表单。再次定位本轮来源，写入时不返回凭据内容。"""
    from ..dependencies import mcp
    from .mcp_settings import _current, source_owner

    row = _current(_manager()).get(name)
    if not row or not source or row.get("_source") != source or not row.get("credential"):
        return False
    plugin = source_owner(row)
    return bool(plugin and mcp.set_credential(plugin, name, value.strip()))


def retry_failed_v1(name, generation):
    """A queued retry cannot target an installation that replaced the displayed one."""
    info = _manager().get_plugin(name)
    if info is None or not generation or _generation(info) != generation:
        return {"version": 1, "state": "stale"}
    result = desktop_plugins.retry_plugin(name)
    return {"version": 1, "state": "attempted" if result else "unchanged"}


_FORM_ATTRIBUTES = (
    "key", "label", "type", "placeholder", "description", "min", "max", "step", "rows", "required",
    "collapsed_group", "compact",
)


def form_description_v1(plugin):
    """Display declarations only. Actions, effective values and defaults stay off the descriptor."""
    schema = schema_for(plugin)
    if schema is None:
        return None
    fields = []
    for field in schema.form_fields:
        row = {key: getattr(field, key) for key in _FORM_ATTRIBUTES}
        row["revision"] = _schema_generation(field)
        if field.type == "link":
            row["url"] = field.url
        elif field.type == "select":
            row["options"] = [list(option) for option in field.options]
        fields.append(row)
    return {"version": 1, "generation": _schema_generation(schema), "title": schema.title, "fields": fields}


def _current_form(plugin, generation):
    schema = schema_for(plugin)
    return schema if generation and _schema_generation(schema) == generation else None


def local_form_values_v1(plugin, generation, revisions):
    """Trusted local desktop only. Never publish effective values in search or change notifications."""
    schema = _current_form(plugin, generation)
    if schema is None or [_schema_generation(field) for field in schema.form_fields] != revisions:
        return {}
    return form_values(plugin, expected_schema=schema)


def _current_control(schema, key, revision):
    if schema is not None:
        matches = [field for field in schema.fields if field.key == key]
        if len(matches) == 1 and not matches[0].hidden and _schema_generation(matches[0]) == revision:
            return matches[0]
    return None


def matches_local_field(plugin, generation, revision, field):
    """Bridge legacy assistant notifications only when the exact registered control is still live."""
    return field is not None and _current_control(_current_form(plugin, generation), field.key, revision) is field


def local_form_action(plugin, generation, key, revision):
    """Local adapter for the existing tool dialog. Clients cannot supply tool names or arguments."""
    field = _current_control(_current_form(plugin, generation), key, revision)
    return field.action if field and field.type == "action" else None


def save_local_control_v1(plugin, generation, key, revision, value):
    schema = _current_form(plugin, generation)
    field = _current_control(schema, key, revision)
    if not field or field.type in ("link", "action"):
        return {"version": 1, "saved": False, "actual": None}
    if field.type == "number":
        value = str(value)
    elif field.type not in ("select", "model", "bool") and isinstance(value, str):
        value = value.strip()
    saved, actual = save_form_field(plugin, key, value, expected_field=field, expected_schema=schema)
    return {"version": 1, "saved": saved, "actual": actual}
