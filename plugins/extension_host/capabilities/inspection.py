"""插件监控的只读数据源。只投影回执、已发布的服务和聚合计数，不取得被查插件的能力实例。"""

import re
from collections import Counter, defaultdict

from drifox_zero.capabilities import catalog
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.distribution import surfaces
from drifox_zero.plugin_deps import declared_of

from ..contracts.plugin_display import plugin_display_name
from ..managers.plugin_manager import PluginManager

_PROBLEMS = {"blocked", "failed", "degraded", "cleanup_failed"}


def _page(items, page, limit):
    start = (page - 1) * limit
    return {
        "items": items[start : start + limit],
        "total": len(items),
        "page": page,
        "has_more": start + limit < len(items),
    }


def _capabilities(registry, plugin, query, surface, page, limit):
    # 注册和声明分列。兼容期通配、临时授权、当前 host 是否就绪都不能据此推断为可调用。
    declared = set()
    legacy = False
    if plugin is not None:
        raw = plugin.manifest.get("capabilities")
        legacy = "capabilities" not in plugin.manifest and plugin.manifest.get("api_version", 1) == 1
        if isinstance(raw, list):
            declared = catalog.expand(c for c in raw if isinstance(c, str))
    registered = defaultdict(list)
    for side in sorted(surfaces()):
        for cid in registry.registered(side):
            registered[cid].append(side)
    ids = set(catalog.CATALOG) | registered.keys() | declared
    if plugin is not None and not query:
        ids = declared | (catalog.CATALOG.keys() if legacy else set())
    rows = []
    for cid in sorted(ids):
        spec = catalog.get(cid)
        if spec is None:
            if cid in declared and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]{0,127}", cid) and query in cid.casefold():
                rows.append({"id": cid, "declared": True, "registered": [], "status": "unknown"})
            continue
        owner = catalog.OWNERS.get(cid) or catalog.service_owner(cid)
        actual = registered.get(cid, [])
        # 服务 ID 的通用规格包含所有入口，并不代表它实际发布到了所有入口。
        supported = sorted(spec.surfaces) if spec.group != "service" else actual
        wrong_side = bool(surface and surface not in supported and (actual or spec.group != "service"))
        if wrong_side and (plugin is None or cid.casefold() != query):
            continue
        if query and query not in f"{cid} {owner} {spec.summary}".casefold():
            continue
        row = {
            "id": cid,
            "owner": owner,
            "level": spec.level.value,
            "summary": spec.summary,
            "surfaces": supported,
            "registered": actual,
        }
        status = "registered" if actual and (not surface or surface in actual) else "unavailable"
        if plugin is not None:
            row["declared"] = cid in declared
            if plugin.disabled_by_user or plugin.load_blocked:
                status = "disabled" if plugin.disabled_by_user else "blocked"
            elif wrong_side:
                status = "unsupported_surface"
            elif cid not in declared and cid not in registry.UNGATED and not (legacy and spec.group != "service"):
                status = "undeclared"
        row["status"] = status
        rows.append(row)
    rows.sort(key=lambda r: r["id"].casefold() != query)
    return _page(rows, page, limit)


def _metrics(sample):
    return {
        "operation": sample["operation"],
        "calls": sample["calls"],
        "max_ms": round(sample["max_ns"] / 1e6, 3),
        "avg_ms": round(sample["total_ns"] / max(1, sample["calls"]) / 1e6, 3),
        "errors": sample.get("error", 0) + sample.get("tripped", 0),
        "tripped": sample.get("tripped", 0),
        "timeouts": sample.get("timeout", 0),
        "rejected": sample.get("rejected", 0),
    }


def _group(items):
    grouped = defaultdict(list)
    for item in items:
        if item.get("plugin"):
            grouped[item["plugin"]].append(item)
    return grouped


def _row(info, status, scopes, services, bindings, samples):
    waiting = sum(b["status"] == "waiting" for b in bindings)
    failed = sum(b["status"] == "failed" for b in bindings)
    return {
        "name": info.name,
        "title": plugin_display_name(info.manifest)[:80],
        "source": info.plugin_type,
        "version": str(info.version)[:48],
        "enabled": status["enabled"],
        "state": status["state"],
        "attention": status["state"] in _PROBLEMS or bool(waiting or failed),
        "waiting": waiting,
        "binding_errors": failed,
        "services": len(services),
        "scopes": len(scopes),
        "resources": sum(s["resources"] for s in scopes),
        "calls": sum(m["calls"] for m in samples),
        "errors": sum(m["errors"] for m in samples),
        "max_ms": max((m["max_ms"] for m in samples), default=None),
    }


def _detail(row, status, info, plugins, graph, services, bindings, samples, tasks, page, limit, scopes):
    provided = {(s["surface"], s["id"]) for s in services}
    consumers = {
        b["plugin"]
        for b in graph["bindings"]
        if b.get("status") == "active" and any((b["surface"], cid) in provided for cid in b["required"] + b["optional"])
    }
    # 清单前置关系与当前实际注入是两件事。输出只包含固定字段，不拷贝清单和配置。
    sections = {
        "active_tool_entries": [
            {"entry": s["tool_entry"], "generation": s["generation"], "resources": s["resources"]}
            for s in sorted(scopes, key=lambda item: item["generation"])
            if s.get("tool_entry")
        ],
        "dependencies": [
            {"name": d.name, "version": d.constraint, "optional": d.optional}
            for d in sorted(declared_of(info).values(), key=lambda d: d.name)
        ],
        "dependents": sorted(p.name for p in plugins if info.name in declared_of(p)),
        "published": [{"id": cid, "surface": side} for side, cid in sorted(provided)],
        "consumers": sorted(consumers),
        "bindings": sorted(bindings, key=lambda b: (b["status"] == "active", b["surface"], b["required"])),
        "metrics": sorted(samples, key=lambda m: (-m["max_ms"], m["operation"])),
    }
    detail = {**row, **status, "overrides": info.overridden_by, "tasks": tasks, "page": page}
    from drifox_zero.loaders.live_source import reload_status

    detail["reload"] = reload_status(info.name) if info.is_system else {}
    detail["has_more"] = any(len(items) > page * limit for items in sections.values())
    for key, items in sections.items():
        detail[key] = items[(page - 1) * limit : page * limit]
    return detail


def inspect_plugins(action="overview", *, plugin="", query="", surface="", issues_only=False, page=1, limit=20):
    """单次查询复用一份注册表快照；不触发扫描、安装、重载或网络操作。"""
    if action not in ("overview", "detail", "capabilities", "impact"):
        raise ValueError("只支持 overview、detail、capabilities、impact")
    if type(page) is not int or page < 1 or type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("page 必须为正整数，limit 范围为 1–50")
    if not isinstance(plugin, str) or not isinstance(query, str) or type(issues_only) is not bool:
        raise ValueError("请检查插件名、查询词和筛选条件")
    if surface not in ("", "tool", "ui", "runtime"):
        raise ValueError("入口必须是 tool、ui 或 runtime")
    plugin, query = plugin.strip(), query.strip()
    if action in ("detail", "impact") and not plugin:
        raise ValueError(f"{action} 需要插件名 plugin")
    pm = PluginManager._instance
    if pm is None or not pm.is_initialized():
        raise RuntimeError("插件宿主尚未就绪")
    selected = pm.get_plugin(plugin) if plugin else None
    if plugin and selected is None:
        raise ValueError("未发现该插件，请用 overview 按名称查询")
    registry = CapabilityRegistry.get_instance()
    if action == "impact":
        edges = registry.dependency_impact(plugin, surface=surface, cap_id=query)
        return {
            "plugin": plugin,
            "consumers": len({row["consumer"] for row in edges}),
            "depth": max((row["depth"] for row in edges), default=0),
            **_page(edges, page, limit),
        }
    query = query.casefold()
    if action == "capabilities":
        return _capabilities(registry, selected, query, surface, page, limit)

    plugins = pm.list_plugins()
    graph = registry.dependency_snapshot()
    runtime = registry.runtime_snapshot(plugin if action == "detail" else "")
    services = _group(graph["services"])
    bindings = _group(graph["bindings"])
    scopes = _group(s for s in runtime["scopes"] if not s["trial"])
    metrics = _group(runtime["metrics"])
    tasks = list(runtime["tasks"] or [])
    rows = []
    enabled = {p.name for p in pm.get_enabled_plugins()}
    disabled = pm.disabled_keys()
    for info in (selected,) if selected else plugins:
        name = info.name
        status = info.runtime.snapshot(info, name in enabled and not info.disabled_by_user, disabled)
        samples = [_metrics(m) for m in metrics[name]]
        row = _row(info, status, scopes[name], services[name], bindings[name], samples)
        if action == "detail":
            return _detail(
                row,
                status,
                info,
                plugins,
                graph,
                services[name],
                bindings[name],
                samples,
                tasks,
                page,
                limit,
                scopes[name],
            )
        rows.append(row)
    summary = {
        "plugins": len(rows),
        "attention": sum(r["attention"] for r in rows),
        "states": dict(Counter(r["state"] for r in rows)),
        "resources": sum(r["resources"] for r in rows),
    }
    filtered = [
        r for r in rows if (not issues_only or r["attention"]) and query in f"{r['name']} {r['title']}".casefold()
    ]
    filtered.sort(key=lambda r: (not r["attention"], r["name"]))
    return {"summary": summary, "tasks": tasks, **_page(filtered, page, limit)}
