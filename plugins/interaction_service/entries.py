"""通过独立注册事务收集当前启用的入口，不缓存前端模块或暴露启动函数。"""

from drifox_zero.application import contributors
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.loaders.registration import contribute


def _collect():
    entries = {}
    registry = CapabilityRegistry.get_instance()

    def writer(owner):
        def submit(name, callback):
            if not isinstance(name, str) or not name.strip() or not callable(callback):
                raise ValueError("交互入口需要名称和启动函数")
            if name in entries:
                raise ValueError(f"{name} 已由 {entries[name][0]} 登记")
            entries[name] = (owner, callback)

        return submit

    for owner, declare in contributors("interaction.entries", required="interaction.entry.register"):
        contribute("interaction_entries", registry.scope_for(owner, "runtime"), declare, writer(owner))
    return entries


def available():
    return {key: owner for key, (owner, _) in _collect().items()}


def launch(mode, *args, **kwargs):
    entries = _collect()
    if mode not in entries:
        raise LookupError(f"未启用交互入口 {mode}")
    return entries[mode][1](*args, **kwargs)
