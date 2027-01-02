"""界面仅获得展示数据和渲染回调，不能修改注册表或取出实现。"""

import json
from copy import deepcopy
from dataclasses import dataclass
from threading import Lock

from ..toolkit.registry import DEFAULT_FALLBACK_ICON, DANGER_DANGEROUS, ToolRegistry


@dataclass(frozen=True)
class ToolView:
    name: str
    source: str
    team_only: bool
    display_group: str
    display_cn_name: str
    description: str
    danger: str
    icon_dir: str
    icon_dir_light: str
    render_mode: str
    result_view: object
    metadata: dict
    schema: dict


_lock = Lock()


def _view(entry):
    if entry is None:
        return None
    # 与注册项同寿命，消息卡用弱引用判断其视图是否已换代。
    with _lock:
        if (view := getattr(entry, "_catalog_view", None)) is None:
            view = ToolView(
                entry.name,
                entry.source,
                entry.team_only,
                entry.display_group,
                entry.display_cn_name,
                entry.description,
                entry.danger,
                entry.icon_dir,
                entry.icon_dir_light,
                entry.render_mode,
                entry.result_view,
                deepcopy(
                    {
                        k: entry.metadata[k]
                        for k in ("operation_icons", "subagent_task", "_plugin_root_kind", "reconstruct_diff")
                        if k in entry.metadata
                    }
                ),
                deepcopy(entry.schema),
            )
            entry._catalog_view = view
        return view


class Catalog:
    __slots__ = ()

    def has(self, name):
        return ToolRegistry.get_instance().has(name)

    def tools_in_group(self, group):
        return ToolRegistry.get_instance().tools_in_group(group)

    def get(self, name):
        return _view(ToolRegistry.get_instance().get(name))

    def list(self):
        return [_view(item) for item in ToolRegistry.get_instance().list()]

    def group_map(self):
        return {key: [_view(item) for item in rows] for key, rows in ToolRegistry.get_instance().group_map().items()}

    def control_snapshot(self):
        """Permission settings projection; one revision, plain display data only.

        Loading remains lazy until a settings consumer actually asks for it.
        Neither implementation callbacks nor arbitrary registration metadata leave
        the tool domain through this operation.
        """
        from ..toolkit import _ensure_plugin_tools_loaded

        _ensure_plugin_tools_loaded()
        version, entries = ToolRegistry.get_instance().versioned_entries()
        groups = {}
        for entry in entries:
            groups.setdefault(entry.display_group, []).append(entry)

        def rank(group):
            title, rows = group
            count = sum(row.danger == DANGER_DANGEROUS for row in rows)
            return (0 if count else 1, -count, title)

        result = []
        for title, rows in sorted(groups.items(), key=rank):
            ordered = sorted(rows, key=lambda row: row.danger != DANGER_DANGEROUS)
            result.append({
                "title": title,
                "tools": [
                    {
                        "name": row.name,
                        "title": row.display_cn_name or row.name,
                        "description": row.description,
                        "dangerous": row.danger == DANGER_DANGEROUS,
                        "source": row.source,
                        "root_kind": (row.metadata or {}).get("_plugin_root_kind", ""),
                    }
                    for row in ordered
                ],
            })
        return {"version": version, "groups": result, "default_toggles": {row.name: True for row in entries}}

    def prepare(self):
        """Finish the existing lazy tool catalog warm-up (no schema returned)."""
        from ..toolkit import _ensure_plugin_tools_loaded

        _ensure_plugin_tools_loaded()

    def plugin_usage(self, plugin_names):
        """Project installed plugin tools into counts for the component page.

        The schema compaction rule (including parent-only visibility) belongs
        to this domain. Never pass a schema or registration object to the UI
        merely to calculate its size.
        """
        from ..dependencies import base_tokens
        from ..toolkit import compact_tool_schemas

        self.prepare()
        _, entries = ToolRegistry.get_instance().versioned_entries()
        sources = {f"plugin:{name}": set() for name in plugin_names}
        for entry in entries:
            names = sources.get(entry.source)
            if names is not None:
                names.add(entry.name)
        wanted = set().union(*sources.values())
        counts = {}
        for schema in compact_tool_schemas([entry.schema for entry in entries]):
            name = schema["function"]["name"]
            if name in wanted:
                tokens, visible = counts.get(name, (0, 0))
                size = base_tokens.estimate_tokens(json.dumps(schema, ensure_ascii=False, sort_keys=True))
                counts[name] = tokens + size, visible + 1
        result = {}
        for plugin in plugin_names:
            names = sources[f"plugin:{plugin}"]
            tokens = visible = 0
            for name in names:
                size, count = counts.get(name, (0, 0))
                tokens += size
                visible += count
            result[plugin] = tokens, len(names), visible
        return result

    def presentation(self, tool_name: str):
        """Resolve legacy names for cards shared by native and web renderers.

        The only metadata crossing the presentation contract is the two
        declared display flags. Historical aliases identify the registration;
        render_mode retains the original-name lookup semantics.
        """
        from ..toolkit.tool_name_mapper import ToolNameMapper

        native = ToolNameMapper.to_native(tool_name) or ""
        registry = ToolRegistry.get_instance()
        entry = registry.get(native)
        metadata = entry.metadata if entry else {}
        return {
            "native_name": native,
            "registered": entry is not None,
            "subagent_task": bool(metadata and metadata.get("subagent_task")),
            "reconstruct_diff": bool(metadata and metadata.get("reconstruct_diff")),
            "render_mode": registry.get_render_mode(tool_name),
        }

    def icon_for(self, tool_name: str, operation=None):
        """Apply declared operation icon before the static registration icon."""
        registry = ToolRegistry.get_instance()
        entry = registry.get(tool_name)
        if entry is None:
            return DEFAULT_FALLBACK_ICON
        icons = (entry.metadata or {}).get("operation_icons")
        if isinstance(icons, dict) and isinstance(operation, str) and operation in icons:
            return icons[operation]
        return entry.icon

    def version(self, *args, **kwargs):
        return ToolRegistry.get_instance().version(*args, **kwargs)

    def on_change(self, *args, **kwargs):
        return ToolRegistry.get_instance().on_change(*args, **kwargs)

    def off_change(self, *args, **kwargs):
        return ToolRegistry.get_instance().off_change(*args, **kwargs)

    def get_icon(self, *args, **kwargs):
        return ToolRegistry.get_instance().get_icon(*args, **kwargs)

    def get_cn_name(self, *args, **kwargs):
        return ToolRegistry.get_instance().get_cn_name(*args, **kwargs)

    def get_meta(self, *args, **kwargs):
        return ToolRegistry.get_instance().get_meta(*args, **kwargs)

    def get_preview(self, *args, **kwargs):
        return ToolRegistry.get_instance().get_preview(*args, **kwargs)

    def get_render(self, *args, **kwargs):
        return ToolRegistry.get_instance().get_render(*args, **kwargs)

    def get_render_mode(self, *args, **kwargs):
        return ToolRegistry.get_instance().get_render_mode(*args, **kwargs)

    def is_ui_managed(self, *args, **kwargs):
        return ToolRegistry.get_instance().is_ui_managed(*args, **kwargs)

    def is_interactive(self, *args, **kwargs):
        return ToolRegistry.get_instance().is_interactive(*args, **kwargs)

    def keep_in_content_tools(self, *args, **kwargs):
        return ToolRegistry.get_instance().keep_in_content_tools(*args, **kwargs)

    def open_preview(self, *args, **kwargs):
        return ToolRegistry.get_instance().open_preview(*args, **kwargs)

    def preview_target(self, *args, **kwargs):
        return ToolRegistry.get_instance().preview_target(*args, **kwargs)


# Desktop callers need presentation and its notifications, not the result
# constructor, a raw plugin renderer, or the execution-side streaming parser.
# Keep this dedicated to the desktop grant so other Catalog consumers do not
# implicitly acquire the new reload-notice operation.
_FILE_EDIT_FALLBACK = {"write": "写入文件", "edit": "编辑文件", "multi_edit": "批量编辑文件"}


class DesktopCatalog:
    __slots__ = ()

    has = Catalog.has
    get = Catalog.get
    list = Catalog.list
    group_map = Catalog.group_map
    tools_in_group = Catalog.tools_in_group
    prepare = Catalog.prepare
    control_snapshot = Catalog.control_snapshot
    plugin_usage = Catalog.plugin_usage
    presentation = Catalog.presentation
    icon_for = Catalog.icon_for
    version = Catalog.version
    on_change = Catalog.on_change
    off_change = Catalog.off_change
    get_icon = Catalog.get_icon
    get_cn_name = Catalog.get_cn_name
    get_meta = Catalog.get_meta
    get_render_mode = Catalog.get_render_mode
    is_ui_managed = Catalog.is_ui_managed
    is_interactive = Catalog.is_interactive
    keep_in_content_tools = Catalog.keep_in_content_tools
    open_preview = Catalog.open_preview
    preview_target = Catalog.preview_target

    def preview_text(self, tool_name: str, arguments: dict | None = None):
        """Return the registered preview text, without handing UI a callback."""
        try:
            render = ToolRegistry.get_instance().get_preview(tool_name)
            if render is not None:
                return render(arguments or {}) or ""
        except Exception:
            pass
        return ""

    def render_output(self, tool_name: str, arguments: dict, content: str, success: bool,
                      *, diff=None, echarts=None):
        """Invoke only the already registered result renderer, with the original
        output and existing legacy ToolResult semantics. Never invoke a tool's
        implementation or return the renderer itself.
        """
        from ..toolkit.result import ToolResult

        renderer = ToolRegistry.get_instance().get_render(tool_name)
        if renderer is None:
            return None
        result = ToolResult(True, content=content, diff=diff, echarts=echarts)
        return renderer(result, tool_name, arguments, success)

    def primary_result_image(self, image_data):
        """Current configuration-card result view displays its first valid image."""
        from ..toolkit.result import as_image_list

        images = as_image_list(image_data)
        return images[0] if images else None

    def parameter_preview(self, tool_name: str, arguments: dict | None, *, completed=False,
                          previous_snapshot=None):
        """Resolve streamed or completed parameter display from the same rules.

        Only caller-owned current arguments and the UI's previous count enter;
        the returned fields contain no registration object or tool callback.
        """
        from orjson import dumps
        from ..execution.tool_arg_lines import estimate_parsed_lines

        preview, chars, added, deleted = "", 0, 0, 0
        snapshot = previous_snapshot
        if not arguments:
            return preview, chars, added, deleted, snapshot
        visible = {key: value for key, value in arguments.items() if not key.startswith("_")}
        if not completed:
            current = arguments.get("_snapshot_lines")
            if (isinstance(current, (tuple, list)) and len(current) == 2
                    and all(type(value) is int for value in current)):
                snapshot = current[0], current[1]
        if visible:
            try:
                natural = self.preview_text(tool_name, visible)
                if natural:
                    preview = natural if completed else natural + "中"
                    chars = len(preview) if completed else 0
                else:
                    serialized = dumps(visible).decode("utf-8")
                    preview = serialized[:100] + "..." if len(serialized) > 100 else serialized
                    chars = len(serialized) if completed else 0
            except Exception:
                preview = "..."
        elif completed:
            # Completion with only hidden progress keys changes status, not text.
            return None, 0, 0, 0, snapshot
        else:
            path = arguments.get("_path", "")
            natural = self.preview_text(tool_name, {"path": path} if path else {})
            fallback = _FILE_EDIT_FALLBACK.get(tool_name)
            preview = natural + "中" if natural else (fallback + "中" if fallback else "准备中...")
            chars = 0 if fallback else arguments.get("_args_len", 0) or len(preview)
            added = int(arguments.get("_add_lines") or 0)
            deleted = int(arguments.get("_del_lines") or 0)
        if not completed:
            if snapshot is not None:
                added, deleted = snapshot
            elif visible:
                added, deleted = estimate_parsed_lines(tool_name, visible)
        return preview, chars, added, deleted, snapshot

    def is_parameter_placeholder(self, tool_name: str, text: str, char_count: int):
        """Initial generic progress is not a real, path-specific preview."""
        if text == "准备中...":
            return True
        if not char_count and tool_name not in _FILE_EDIT_FALLBACK:
            return False
        generic = self.preview_text(tool_name, {}) or _FILE_EDIT_FALLBACK.get(tool_name)
        return bool(generic and text == generic + "中")

    def subscribe_reload_notice(self, listener):
        """Subscribe to watcher changes only (not intentional startup scans)."""
        from ..loaders.plugin_tool_loader import subscribe_reloads

        return subscribe_reloads(listener)


catalog = Catalog()

desktop_catalog = DesktopCatalog()
