"""仅供插件测试使用。将已声明能力绑定到显式提供的测试替身。"""

import json
from pathlib import Path

import drifox_zero

_kit = Path(__file__).resolve().parent
if Path(drifox_zero.__file__).resolve().is_relative_to(_kit):
    drifox_zero.configure(_kit)

from drifox_zero.capabilities import catalog
from drifox_zero.capabilities.registry import CapabilityRegistry


def make_context(plugin_dir, *, surface, values, registry=None):
    """values 是插件取到的最终值。两个插件传入同一个 registry 即可测试跨插件服务。"""
    path = Path(plugin_dir) / ".drifox-plugin/plugin.json"
    manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    raw = manifest.get("capabilities")
    if "capabilities" in manifest and not isinstance(raw, list):
        raise ValueError("capabilities 必须是数组")
    unknown = catalog.unknown_declared(raw)
    if unknown:
        raise ValueError(f"未知能力：{unknown}")
    declared = catalog.expand(raw or []) if raw is not None or int(manifest.get("api_version", 1)) >= 2 else None
    if registry is None:
        registry = CapabilityRegistry()
    for cap_id, value in values.items():
        spec = catalog.get(cap_id)
        if spec is None:
            raise ValueError(f"未知能力：{cap_id}")
        if surface not in spec.surfaces:
            raise ValueError(f"{cap_id} 不适用于 {surface}")
        if spec.value_style == "factory" and not callable(value):
            raise TypeError(f"{cap_id} 需要可调用的测试替身")
        registry.register(cap_id, _provider(value), surface=surface)
    pool = registry.build_pool(plugin=manifest["name"], surface=surface, host=None, declared=declared)
    return {"capabilities": pool}


def _provider(value):
    def provide(host):
        return value

    return provide
