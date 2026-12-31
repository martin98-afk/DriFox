"""通过独立注册事务收集当前启用的入口，不缓存前端模块或暴露启动函数。"""

from drifox_zero.application import contribute_all


def _collect():
    entries = {}

    def submit(owner, name, callback):
        if not isinstance(name, str) or not name.strip() or not callable(callback):
            raise ValueError("交互入口需要名称和启动函数")
        if name in entries:
            raise ValueError(f"{name} 已由 {entries[name][0]} 登记")
        entries[name] = (owner, callback)

    contribute_all("interaction_entries", "interaction.entries", submit)
    return entries


def available():
    return {key: owner for key, (owner, _) in _collect().items()}


def launch(mode, *args, **kwargs):
    entries = _collect()
    if mode not in entries:
        raise LookupError(f"未启用交互入口 {mode}")
    return entries[mode][1](*args, **kwargs)
