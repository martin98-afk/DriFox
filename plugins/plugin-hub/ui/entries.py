"""插件扩展的展示列表。侧栏分组互斥，用户固定的快捷入口仍可在这里管理。"""


def hub_entries(snapshot: dict) -> list[dict]:
    if not isinstance(snapshot, dict):
        return []
    custom = list(snapshot.get("custom") or [])
    pinned = [entry for entry in snapshot.get("system") or () if entry.get("pinned")]
    if not pinned:
        return custom
    # 与未固定时相同，按优先级和名称排序。不要混入普通系统入口。
    return sorted(custom + pinned, key=lambda e: (-int(e.get("priority") or 0), str(e.get("title") or "").lower()))
