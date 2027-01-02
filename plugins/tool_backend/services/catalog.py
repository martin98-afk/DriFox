"""界面仅获得展示数据和渲染回调，不能修改注册表或取出实现。"""

from copy import deepcopy
from dataclasses import dataclass
from threading import Lock

from ..toolkit.registry import DANGER_DANGEROUS, ToolRegistry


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


catalog = Catalog()
