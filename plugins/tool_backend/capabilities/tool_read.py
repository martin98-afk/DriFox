"""两个调用面共用工具数据投影，不向读取者交付执行函数和注册表。"""

from copy import deepcopy
from dataclasses import dataclass

from ._shared_policy import tool_policy_api


@dataclass(frozen=True, slots=True)
class ToolInfo:
    name: str
    source: str
    aliases: tuple[str, ...]
    team_only: bool
    cn_name: str
    group: str
    display_cn_name: str
    display_group: str
    description: str
    danger: str
    icon: str
    schema: dict
    permission_arg: str = ""


@dataclass(frozen=True, slots=True)
class DispatchInfo:
    name: str
    registration: object
    ptc_parallel: bool


def _dispatch_info(entry):
    """并发调度只读注册身份和资格，不复制 schema，也不暴露实现或回调。"""
    if entry is None:
        return None
    metadata = entry.metadata
    allowed = (
        entry.danger == "safe"
        and metadata.get("ptc_parallel") is True
        and not any(metadata.get(k) for k in ("resolve_call", "nested_tools", "interactive", "ordered_calls"))
    )
    token = vars(entry).setdefault("_dispatch_token", object())
    return DispatchInfo(entry.name, token, allowed)


def _info(entry):
    if entry is None:
        return None
    return ToolInfo(
        entry.name,
        entry.source,
        tuple(entry.aliases or ()),
        entry.team_only,
        entry.cn_name,
        entry.group,
        entry.display_cn_name,
        entry.display_group,
        entry.description,
        entry.danger,
        entry.icon,
        deepcopy(entry.schema),
        str((getattr(entry, "metadata", None) or {}).get("permission_arg", "")),
    )


def tool_read(host):
    def current():
        from ..toolkit.registry import ToolRegistry

        return ToolRegistry.get_instance()

    def api():
        return {
            "names": lambda: list(current().names()),
            "version": lambda: current().version(),
            "list": lambda: [_info(item) for item in current().list()],
            "schemas": lambda *args, **kwargs: deepcopy(current().schemas(*args, **kwargs)),
            "get": lambda name: _info(current().get(name)),
            "dispatch_info": lambda name: _dispatch_info(current().get(name)),
            "has": lambda name: current().has(name),
            "groups": lambda: {key: [_info(item) for item in rows] for key, rows in current().group_map().items()},
            "is_no_prune": lambda name: current().is_no_prune(name),
            "is_no_offload": lambda name: current().is_no_offload(name),
            "is_danger": lambda name: current().get_danger(name),
            "is_protected": lambda name: current().is_protected(name),
            "policy": tool_policy_api(),
        }

    return api
