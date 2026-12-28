# -*- coding: utf-8 -*-
"""
系统工具插件 — 工具搜索与中转执行（schema 懒加载）

tool_search：discover 按步骤检索工具、MCP、技能、子代理的短摘要。
search 关键词搜索或精确查定义，list 分组浏览工具目录。

tool_execute：中转执行搜到的工具。为什么需要：API 层只允许模型调用本次
请求 tools 列表里的工具，未注入 schema 的工具模型发不出调用（实测确认），
必须经本工具中转。宿主将其解析成目标工具调用，
经同一套权限、沙箱、插件上下文和执行器分发。

对齐 CodeBuddy ToolSearchTool（queries 全文搜索 + tool_names 精确查找 +
top_k 截断）；其中转执行即 CodeBuddy 的 DeferExecuteTool。
"""

import json
from functools import lru_cache
from typing import Any

from loguru import logger

from drifox_zero.sdk import ToolResult, normalize_tool_name, tool_registry_api

GROUP_TOOL_SEARCH = "工具搜索"

# 搜索页优先展示每个用途的首选定义。大参数树按 JSON Pointer 下钻，避免重复注入完整枚举。
_MAX_OUTPUT_CHARS = 6000
_DETAIL_CHARS = 3500
_BRANCH_SIZE = 12
_SELF_NAME = "tool_search"

# mode=list 名录：单条描述截断长度 / 总数超阈值降级为分组概览
_LIST_DESC_MAX = 80
_LIST_GROUP_THRESHOLD = 20


def _tool_api(kind: str = "read"):
    """工具注册表只读面 / 注入面（实现见 sdk.tool_registry_api）。

    保留模块级符号：测试经 monkeypatch 注入替身（注入点见 sdk 的
    tool_registry_api，它会优先用模块内的 ToolRegistry / 本函数）。
    """
    return tool_registry_api(kind, module_globals=globals())


def _as_str_list(v) -> list:
    """LLM 可能传单个字符串或 JSON 字符串，统一成 list[str]。"""
    if v is None:
        return []
    if isinstance(v, str):
        v = v.strip()
        if not v:
            return []
        if v.startswith("["):
            try:
                v = json.loads(v)
            except Exception:
                return [v]
        if isinstance(v, str):
            return [v]
    return [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []


def _clamp_top_k(v) -> int:
    try:
        k = int(v)
    except TypeError, ValueError, OverflowError:
        return 5
    return max(1, min(20, k))


def _matches_offline(tool: str, description: str, queries: list[str]) -> bool:
    """兼容 search 的短关键词提示，discover 由统一索引排序。"""
    text = f"{tool} {description}".casefold()
    return any(all(token in text for token in query.casefold().split()) for query in queries if query.strip())


def _denied_hit(name: str, denied: frozenset) -> bool:
    """工具是否被当前角色 deny（原生小写；MCP 以 "mcp" 代表全体）。"""
    if not denied:
        return False
    native = normalize_tool_name(name).lower()
    return native in denied or ("mcp" in denied and native.startswith("mcp__"))


def _visible(entry, denied, in_team, allow=None):
    return (
        entry.name not in (_SELF_NAME, "tool_execute")
        and (in_team or not getattr(entry, "team_only", False))
        and not _denied_hit(entry.name, denied)
        and (not allow or allow(entry.name))
    )


@lru_cache(maxsize=1)
def _alias_index(read, version):
    """缓存本代的名称映射，绝不缓存权限、注册项或定义。"""
    index = {}
    for entry in read():
        for alias in (entry.name, *(entry.aliases or ())):
            key = alias.casefold()
            # 绝大部分别名只有一个原名，大目录避免为每个名称都分配列表。
            previous = index.get(key)
            if previous is None:
                index[alias if alias == key else key] = entry.name
            elif isinstance(previous, str):
                if previous != entry.name:
                    index[key] = [previous, entry.name]
            elif previous[-1] != entry.name:
                previous.append(entry.name)
    return index


def _exact_local(api, names, denied, in_team, allow):
    """原生名直接走注册表。别名只复核精确候选的可见性，多义时不代选。"""
    found = {}
    if not api:
        return found
    get = api["get"] if "get" in api else None
    missing = {}
    for name in names:
        if _denied_hit(name, denied) or name.startswith("mcp__"):
            continue
        try:
            entry = get(name) if get else None
        except KeyError, StopIteration:
            entry = None
        if entry is None:
            missing.setdefault(name.casefold(), []).append(name)
        elif _visible(entry, denied, in_team, allow):
            found[name] = entry.schema
    if not missing:
        return found

    read = api["list"]
    version = api["version"] if "version" in api else None
    if get and callable(version):
        index = _alias_index(read, version())
        matches = {}
        for key in missing:
            targets = index.get(key, ())
            for target in (targets,) if isinstance(targets, str) else targets:
                matches[target] = None
        candidates = (get(name) for name in matches)
    else:
        candidates = read()
    aliases = {}
    for entry in candidates:
        if entry is None:
            continue
        # 注册表可能在取得索引后热更新。重新核对当前名称、别名和权限。
        keys = {a.casefold() for a in (entry.name, *(entry.aliases or ()))} & missing.keys()
        if not keys or not _visible(entry, denied, in_team, allow):
            continue
        if not get and entry.name in names:
            found[entry.name] = entry.schema
        for key in keys:
            aliases[key] = entry.schema if key not in aliases else None
    for key, hit in aliases.items():
        if hit is not None:
            for name in missing[key]:
                found.setdefault(name, hit)
    return found


def __getattr__(name):
    # 保留已有缓存诊断接口，工具枚举和精确名称查询无需加载语义索引。
    if name == "_local_index":
        from drifox_zero.sdk import CapabilityIndex

        return CapabilityIndex.local
    raise AttributeError(name)


@lru_cache(maxsize=1)
def _dynamic_index(rows):
    from drifox_zero.sdk import CapabilityIndex

    return CapabilityIndex(rows)


def _search_sources(ctx, schemas, denied, in_team, discover):
    from drifox_zero.sdk import CapabilityIndex

    api = _tool_api("read")
    read = api["list"] if api else lambda: []
    version = api["version"] if api and "version" in api else None
    get = api["get"] if api and "get" in api else None
    if callable(version) and get:
        local = CapabilityIndex.local(read, version())
    else:
        entries = {entry.name: entry for entry in read()}
        get = entries.get
        local = CapabilityIndex.from_entries(entries.values())

    def allowed(name):
        entry = get(name)
        return entry is not None and _visible(entry, denied, in_team, ctx.get("allow_deferred"))

    rows = []
    items = {}
    for schema in schemas:
        fn = schema.get("function") or {}
        name = fn.get("name")
        if not isinstance(name, str) or not name or ("mcp", name) in items:
            continue
        rows.append(
            (
                "mcp",
                name,
                (name.split("__", 2)[-1],),
                f"MCP·{_mcp_server_of(name)}",
                (fn.get("description") or "")[:512],
            )
        )
        items["mcp", name] = schema

    def add(kind, name, aliases, group, desc, route):
        if (
            not isinstance(name, str)
            or not name
            or len(name) > 160
            or name.casefold() in denied
            or (kind, name) in items
        ):
            return
        desc = desc if isinstance(desc, str) else ""
        rows.append((kind, name, tuple(a for a in aliases if isinstance(a, str)), group, desc[:512]))
        items[kind, name] = {"function": {"name": name, "description": desc[:160]}, "_route": route}

    if allowed("skill"):
        try:
            from drifox_zero.sdk import get_local_skills

            for skill in get_local_skills(project_dir=ctx.get("workdir") or None) or ():
                name = skill.get("qualified_name") or skill.get("name")
                if skill.get("name") not in denied:
                    add(
                        "skill",
                        name,
                        (skill.get("name"),),
                        "技能 skill",
                        skill.get("description") or "",
                        "skill(name={})",
                    )
        except Exception as exc:
            logger.debug(f"[tool_search] 技能目录暂不可用: {type(exc).__name__}")

    pool = ctx.get("capabilities") or {}
    if allowed("subagent") and "subagent_list" not in denied and "agent.read" in pool:
        try:
            manager = pool["agent.read"]
            for agent in manager.list_subagents(include_hidden=False) if manager else ():
                add(
                    "agent",
                    agent.name,
                    (getattr(agent, "display_name", ""),),
                    "子代理 agent",
                    agent.description or "",
                    "subagent(agent={}, task=任务)",
                )
        except Exception as exc:
            logger.debug(f"[tool_search] 子代理目录暂不可用: {type(exc).__name__}")

    # 待连接服务的旧工具名和摘要只参与召回，不返回参数、旧描述或连接配置。
    mcp = (ctx.get("services") or {}).get("mcp")
    if discover and mcp is not None and "mcp" not in denied and allowed("mcp_manage"):
        try:
            status = getattr(mcp, "get_discovery_status", None) or mcp.get_status
            for row in status():
                name = row.get("name")
                if not name or row.get("connected") or not (row.get("onDemand") or row.get("enabled")):
                    continue
                route = 'mcp_manage(action="list") 检查 {} 连接'
                if row.get("can_recover") or (
                    row.get("onDemand") and not row.get("busy") and row.get("state") not in ("failed", "auth_expired")
                ):
                    route = 'mcp_manage(action="enable", name={}) 后重新搜索，用完 disable'
                metadata = tuple(
                    f"{tool} {desc[:120]}"
                    for tool, desc in row.get("search_terms", ())
                    if not _denied_hit(tool, denied)
                )
                add("service", name, metadata, "MCP 服务", "", route)
        except Exception as exc:
            logger.debug(f"[tool_search] 待连接服务目录暂不可用: {type(exc).__name__}")
    return local, _dynamic_index(tuple(rows)), get, items


def _surface_alternative(ranked, relevance, learning, size, get, resolve, skip):
    """单步检索保留首选与分页顺序，只调整一个备选位置。"""

    def eligible(name):
        return name not in skip and getattr(get(name), "danger", None) == "safe" and resolve(("tool", name))

    chosen = learning.advice.unfamiliar(ranked, relevance, eligible, learning.rotation)
    if not chosen:
        return
    visible = []
    for key in ranked[:64]:
        if key[1] not in skip and resolve(key):
            visible.append(key)
            if len(visible) == size:
                break
    if len(visible) == size and chosen not in visible and visible[0] in learning.advice.weights[0]:
        ranked.remove(chosen)
        ranked.insert(ranked.index(visible[-1]), chosen)
        learning.advice.alternative = chosen


def _ranked_page(ctx, schemas, steps, denied, in_team, discover, skip, page, size, checks, *, leaders=None):
    local, dynamic, get, items = _search_sources(ctx, schemas, denied, in_team, discover)

    def resolve(key):
        kind, name = key
        if kind == "tool":
            entry = get(name)
            if entry is None or not _visible(entry, denied, in_team, ctx.get("allow_deferred")):
                return None
            return getattr(entry, "source", ""), entry.description, entry.schema.get("function")
        if kind in ("mcp", "agent", "skill") and key in items:
            return items[key]["function"]
        return None

    prepare = ctx.get("prepare_discovery")
    learning = prepare(steps, resolve, checks) if prepare else None
    if checks is not None and not learning:
        raise ValueError("本轮未启用验收，请去掉 checks 搜索并自行核验结果。")
    select = ctx.get("select_candidates") if not skip else None
    rankings = []
    scores = []
    for i, step in enumerate(steps):
        weights = learning.advice.weights[i] if learning else None
        explore = bool(
            learning and discover and weights and size >= 2 and len(steps) == 1 and not learning.advice.recipe
        )
        relevance = {} if explore or select else None
        ranked = local.rank(step, dynamic, strict=not discover, feedback=weights, relevance=relevance)
        if explore:
            _surface_alternative(ranked, relevance, learning, size, get, resolve, skip)
        # 只在没有可见结果时扩大一次。精确名不参与回退，不把近似命中当成定义。
        # 离线服务只能提示连接，不能当可执行工具交给学习器。其有效命中也不能被拼写回退丢弃。
        if discover and not any((key[0] == "service" and key in items) or resolve(key) for key in ranked):
            ranked = list(dict.fromkeys((*local.expanded(step), *dynamic.expanded(step))))
        rankings.append(ranked)
        scores.append(relevance)

    preferred = []
    if select:

        def shortlist(step, keys, relevance, limit):
            # 与普通搜索共用可见性检查，经验只给权重，不传历史任务、参数和结果。
            rows = []
            weights = learning.advice.weights[step - 1] if learning else {}
            for key in keys:
                kind, name = key
                if kind == "tool":
                    entry = get(name)
                    if not entry or not _visible(entry, denied, in_team, ctx.get("allow_deferred")):
                        continue
                    fn = entry.schema["function"]
                    risk = getattr(entry, "danger", "")
                elif key in items:
                    fn = items[key]["function"]
                    risk = ""
                else:
                    continue
                rows.append((step, kind, fn, risk, relevance.get(key, 0), weights.get(key, 0)))
                if len(rows) == limit:
                    break
            return rows

        def recall(step, query):
            # 追加检索只访问同一份索引，不能递归委派、建连或执行插件。
            relevance = {}
            keys = local.rank(query, dynamic, relevance=relevance)
            return shortlist(step, keys, relevance, 4)

        try:
            rows = []
            for i, ranked in enumerate(rankings):
                rows.extend(shortlist(i + 1, ranked, scores[i], max(1, 8 // len(steps))))
            selected = select(steps, rows, recall, page=page, discover=discover)
            if selected is None:
                ctx["selection_uncertain"] = True
            for step, kind, name in selected or ():
                key = kind, name
                if (kind == "tool" and not resolve(key)) or (kind != "tool" and key not in items):
                    continue
                preferred.append(step)
                # 放在分页前，后续翻页仍沿用同一轮的选择。去重由原来的 seen 统一处理。
                rankings[step - 1].insert(0, key)
        except Exception as exc:
            logger.debug(f"[tool_search] 保留本地候选 {type(exc).__name__}")
    rankings = [(i + 1, iter(ranked)) for i, ranked in enumerate(rankings)]
    if preferred and not discover:
        # search 的 queries 可以是同一目标的多种表述，优先把选中的候选展开为完整定义。
        rankings.sort(key=lambda pair: preferred.index(pair[0]) if pair[0] in preferred else len(preferred))
    start = (page - 1) * size
    results = []
    seen = set()

    def finish(more):
        if not learning:
            return results, more, ()
        try:
            learning.offer(results)
            if discover:
                learning.mark_suggestions(learning.advice)
            return results, more, learning.advice
        except Exception as exc:
            logger.debug(f"[tool_search] 跳过候选记录 {type(exc).__name__}")
            return results, more, ()

    first_pass = True
    # 每个任务步骤优先获得一个候选；下一圈补充备选，同一能力只展示一次。
    while rankings:
        pending = []
        for step, ranking in rankings:
            leading = first_pass
            for kind, name in ranking:
                key = kind, name
                if key in seen or (kind in ("tool", "mcp") and name in skip):
                    # 同义查询已有首选，下一条只是备选，不能膨胀成第二份参数。
                    leading = False
                    continue
                if kind == "tool":
                    entry = get(name)
                    if entry is None or not _visible(entry, denied, in_team, ctx.get("allow_deferred")):
                        continue
                    schema = entry.schema
                else:
                    schema = items[key]
                seen.add(key)
                if len(seen) > start:
                    if len(results) >= size:
                        return finish(True)
                    if leading and leaders is not None and kind in ("tool", "mcp"):
                        leaders.add(len(results))
                    results.append((step, kind, schema))
                pending.append((step, ranking))
                break
        first_pass = False
        rankings = pending
    return finish(False)


def _discover_result(matches, more, page, steps, advice=None):
    recipe = advice.recipe if advice else ()
    if not matches:
        return ToolResult(True, content="未找到可用能力。请拆分任务、换关键词或用 mode=list 查看目录。")
    lines = [
        "按步骤核对候选。已列工具直接用，按需工具有参数定义就用 tool_execute，缺定义用 tool_names 批量查。技能先读，按实际结果衔接下一步。"
    ]
    # 每步只给首选附完整短定义。不要把截断的用途或部分参数当作调用契约。
    remaining = 800 if page == 1 else 0
    additions = []
    labels = {"tool": "工具", "mcp": "MCP", "skill": "技能", "agent": "子代理", "service": "待连接"}
    visible = {(step, kind, schema["function"]["name"]) for step, kind, schema in matches}
    reuse = recipe and all((1 if len(steps) == 1 else i, *key) in visible for i, key in enumerate(recipe, 1))
    if reuse and advice:
        evidence = {"verified": "曾通过各步验收", "execution": "仅调用成功，未确认交付质量"}
        lines.append(f"★ 过往组合{evidence[advice.grade]}。本次仍须核验。")
    if advice and advice.reflection and page == 1:
        lines.append(advice.reflection)
    for i, step in enumerate(steps, 1):
        candidates = [(kind, schema) for n, kind, schema in matches if i == n]
        if len(steps) > 1:
            if not candidates and page > 1:
                continue
            lines.append(f"步骤 {i} {step[:24]}" + ("" if candidates else "（本页无独立候选）"))
        for index, (kind, schema) in enumerate(candidates):
            fn = schema["function"]
            name = fn["name"]
            route = schema.get("_route")
            target = route.format(json.dumps(name, ensure_ascii=False)) if route else name
            if len(target) > 220:
                lines.append(f"[{labels[kind]}] 名称过长，请用 search 查询")
                continue
            desc = _brief_desc(fn.get("description"))[: max(0, 220 - len(target))]
            mark = ""
            if reuse and (kind, name) in recipe:
                mark = f"★{recipe.index((kind, name)) + 1} " if len(steps) == 1 else "★ "
            if advice and (i - 1, (kind, name)) in advice.choices and not mark:
                sample = advice.choices[i - 1, (kind, name)][1]
                desc = ("人工优先 · " if sample["_mode"] == "prefer" else "多次通过验收 · ") + desc
            if advice and advice.alternative == (kind, name):
                desc = "同类经验较少 · " + desc
            lines.append(f"{mark}[{labels[kind]}] {target} {desc}".rstrip())
            params = fn.get("parameters")
            if (
                index == 0
                and remaining > 0
                and kind in ("tool", "mcp")
                and not route
                and desc == (fn.get("description") or "").strip()
                and isinstance(params, dict)
                and params.get("type") == "object"
            ):
                definition = _bounded_json(params, min(320, remaining - 6))
                if definition and "<" not in definition and ">" not in definition:
                    extra = "\n参数定义 " + definition
                    additions.append((len(lines) - 1, extra))
                    remaining -= len(extra)
    if more:
        lines.append(f"下一页 page={page + 1}")
    # 为所有步骤和翻页提示预留空间，只插入完整参数。
    if additions:
        room = 2400 - sum(map(len, lines)) - len(lines) + 1
        for index, extra in additions:
            if len(extra) <= room:
                lines[index] += extra
                room -= len(extra)
    return ToolResult(True, content="\n".join(lines))


def _mcp_schemas(services: dict, allow=None) -> list:
    return [s for s in _connected_schemas(services) if not allow or allow(_fname(s))]


def _connected_schemas(services: dict, requested=None) -> list:
    """查询当前连接（含临时开启）的工具快照，兼容旧 MCP 服务接口。"""
    mcp = services.get("mcp")
    if mcp is None:
        return []
    try:
        if requested and callable(lookup := getattr(mcp, "get_named_tool_schemas", None)):
            rows = lookup(requested, include_ephemeral=True)
            if isinstance(rows, list):
                return rows
        try:
            return mcp.get_tool_schemas(include_ephemeral=True) or []
        except TypeError:
            return mcp.get_tool_schemas() or []
    except Exception:
        return []


def _offline_hint(services: dict, terms: list, denied: frozenset) -> str:
    """离线按需服务只提示服务名；旧连接的描述只参与匹配，不能据此调用。"""
    mcp = services.get("mcp")
    if mcp is None or denied & {"mcp", "mcp_manage"}:
        return ""
    try:
        rows = (getattr(mcp, "get_discovery_status", None) or mcp.get_status)()
    except Exception:
        return ""
    tokens = [token.casefold() for term in terms for token in term.split()]
    lazy, offline, failed, recovery = [], [], [], []
    for row in rows:
        name = row.get("name")
        if not name or row.get("connected") or not (row.get("enabled", True) or row.get("onDemand")):
            continue
        if not tokens and not row.get("onDemand"):
            continue
        if tokens and not any(
            token in name.casefold() or token.startswith(f"mcp__{name}__".casefold()) for token in tokens
        ):
            if not any(
                not _denied_hit(tool, denied) and _matches_offline(tool, desc, terms)
                for tool, desc in row.get("search_terms", ())
            ):
                continue
        if row.get("can_recover"):
            recovery.append(name)
        elif row.get("state") in ("failed", "auth_expired"):
            failed.append(name)
        elif row.get("onDemand") and not row.get("busy"):
            lazy.append(name)
        else:
            offline.append(name)
    hints = []
    if lazy:
        names = "、".join(sorted(lazy)[:8])
        more = f"等 {len(lazy)} 个，可用 mcp_manage list 分页" if len(lazy) > 8 else ""
        hints.append(f"按需 MCP 服务：{names}{more}。先用 mcp_manage 的 enable 临时连接，再搜索工具，用完 disable。")
    if recovery:
        hints.append(
            "可恢复的 MCP："
            + "、".join(sorted(recovery)[:8])
            + "。需要时用 mcp_manage 的 enable 请求恢复一次，等待授权或结果。"
        )
    if failed:
        hints.append("连接异常：" + "、".join(sorted(failed)[:8]) + "。请用户检查设置并确认后再重试。")
    if offline:
        hints.append(
            "尚未连接的 MCP 服务：" + "、".join(sorted(offline)[:8]) + "。可查 mcp_manage 的 list 操作了解状态。"
        )
    return "\n".join(hints)


def _fname(schema: dict) -> str:
    return (schema.get("function", {}) or {}).get("name", "")


def _bounded_json(node, budget):
    """超过展示上限就停止编码，避免为枚举的一页展开数万个选项。"""
    if budget <= 0 or (isinstance(node, (dict, list, str)) and len(node) > budget):
        return None
    chunks = []
    try:
        for part in json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":")).iterencode(node):
            budget -= len(part)
            if budget < 0:
                return None
            chunks.append(part)
    except TypeError, ValueError, RecursionError:
        return None
    return "".join(chunks)


def _format_entry(schema: dict) -> str | None:
    fn = schema["function"]
    title = f"## {fn['name']}\n" + (fn.get("description") or "（无描述）").strip()
    params = fn.get("parameters")
    if len(title) > _DETAIL_CHARS:
        return None
    if not params:
        return title
    prefix = title + "\n\nParameters:\n```json\n"
    text = _bounded_json(params, _DETAIL_CHARS - len(prefix) - 4)
    return prefix + text + "\n```" if text is not None else None


def _brief_desc(desc: str) -> str:
    """名录用一句话描述：取首行并截断。"""
    lines = (desc or "")[: _LIST_DESC_MAX + 1].strip().splitlines()
    d = lines[0].strip() if lines else ""
    return d if len(d) <= _LIST_DESC_MAX else d[:_LIST_DESC_MAX] + "…"


def _mcp_server_of(name: str) -> str:
    """从 mcp__服务__工具 全名提取服务名，非 mcp 前缀归 mcp。"""
    return name.split("__", 2)[1] if name.startswith("mcp__") else "mcp"


def _list_impl(services: dict, denied: frozenset = frozenset(), group="", page=1, in_team=False, allow=None) -> str:
    """mode=list：列出全部可用工具名录（分组 + 名称 + 一句话描述，不含参数）。"""
    _api = _tool_api("read")
    entries = [r for r in (_api["list"]() if _api else []) if _visible(r, denied, in_team, allow)]
    mcp_schemas = (
        []
        if "mcp" in denied
        else [s for s in _mcp_schemas(services, allow) if _fname(s) and not _denied_hit(_fname(s), denied)]
    )
    if group:
        entries = [r for r in entries if (r.group or "未分组") == group]
        mcp_schemas = [s for s in mcp_schemas if f"MCP·{_mcp_server_of(_fname(s))}" == group]
    total = len(entries) + len(mcp_schemas)
    start = (page - 1) * _LIST_GROUP_THRESHOLD
    end = start + _LIST_GROUP_THRESHOLD
    header = f"共 {total} 个可用工具（名录；完整定义用 tool_search 的 tool_names 获取）："

    # 超量降级：只列分组名 + 计数，成员靠按分组名搜索找回
    if total > _LIST_GROUP_THRESHOLD and not group:
        counts: dict = {}
        for r in entries:
            counts[r.group or "未分组"] = counts.get(r.group or "未分组", 0) + 1
        for s in mcp_schemas:
            key = f"MCP·{_mcp_server_of(_fname(s))}"
            counts[key] = counts.get(key, 0) + 1
        lines = [header, "分组概览。用 mode=list、group=分组名 查看成员。"]
        lines += [f"- {g}（{n} 个）" for g, n in sorted(counts.items())[start:end]]
        if end < len(counts):
            lines.append(f"下一页 page={page + 1}")
        return "\n".join(lines)

    by_group: dict = {}
    for r in entries:
        by_group.setdefault(r.group or "未分组", []).append(
            f"- {r.name}（{r.cn_name or r.name}）：{_brief_desc(r.description)}"
        )
    for s in mcp_schemas:
        fn = s.get("function", {}) or {}
        by_group.setdefault(f"MCP·{_mcp_server_of(_fname(s))}", []).append(
            f"- {_fname(s)}：{_brief_desc(fn.get('description', ''))}"
        )
    lines = [header]
    for g, items in sorted(by_group.items()):
        if group:
            items = sorted(items)[start:end]
        lines += ["", f"## {g}", *items]
    if group and end < total:
        lines.append(f"下一页 page={page + 1}")
    return "\n".join(lines)


def _parameter_page(schema, path, page):
    """根为工具定义。大节点列子路径，叶子返回完整 JSON，超长字符串分段。"""
    fn = schema["function"]
    node: Any = {key: fn[key] for key in ("description", "parameters") if key in fn}
    if path and not path.startswith("/"):
        raise ValueError("schema_path 必须是以 / 开头的 JSON Pointer。")
    try:
        for part in path.split("/")[1:]:
            key = part.replace("~1", "/").replace("~0", "~")
            if isinstance(node, list) and key.isdecimal():
                node = node[int(key)]
            elif isinstance(node, dict):
                node = node[key]
            else:
                raise KeyError(key)
    except IndexError, KeyError, ValueError:
        raise ValueError("参数路径不存在，请用 tool_names 单查根定义。") from None

    text = (
        _bounded_json(node, _DETAIL_CHARS) if isinstance(node, (dict, list)) else json.dumps(node, ensure_ascii=False)
    )
    lines = [f"## {_fname(schema)}", _brief_desc(schema["function"].get("description")), f"定义路径 {path or '根'}"]
    if text is not None and len(text) <= _DETAIL_CHARS:
        lines.extend(["```json", text, "```"])
    elif isinstance(node, (dict, list)):
        from itertools import islice

        start = (page - 1) * _BRANCH_SIZE
        if start >= len(node):
            raise ValueError("参数页码超出范围。")
        end = start + _BRANCH_SIZE
        # 大枚举通常是列表，直接取目标切片，翻到末页也只访问当前页。
        if isinstance(node, list):
            items = enumerate(node[start:end], start)
        else:
            items = islice(node.items(), start, end)
        lines.append("以下为摘要。保留 tool_names，用 schema_path 读取所需项，换路径从第 1 页开始。")
        for key, value in items:
            pointer = path + "/" + str(key).replace("~", "~0").replace("/", "~1")
            if isinstance(value, (dict, list)):
                kind = value.get("type", "对象") if isinstance(value, dict) else "数组"
                summary = f"{kind}，{len(value)} 项"
            else:
                summary = json.dumps(value, ensure_ascii=False)
            lines.append(f"- {pointer}  {summary[:100]}" + ("…" if len(summary) > 100 else ""))
        if start + _BRANCH_SIZE < len(node):
            lines.append(f"下一页 page={page + 1}")
    else:
        assert text is not None
        start = (page - 1) * _DETAIL_CHARS
        if start >= len(text):
            raise ValueError("参数页码超出范围。")
        lines.extend(["长值片段", text[start : start + _DETAIL_CHARS]])
        if start + _DETAIL_CHARS < len(text):
            lines.append(f"下一页 page={page + 1}")
    return "\n".join(lines)


def _search_impl(tool_ctx=None, **kw):
    # schema 层已按角色裁过：搜索/名录/精确三条路径同口径过滤，
    # 避免「搜到但调不动」的误导（MCP 以 "mcp" 代表全体）。
    denied = frozenset((tool_ctx or {}).get("denied_tools") or ())
    in_team = bool((tool_ctx or {}).get("team_window_id"))
    allow = (tool_ctx or {}).get("allow_deferred")
    if allow and not allow("mcp_manage"):
        denied |= {"mcp_manage"}
    mode = str(kw.get("mode") or "search").strip().lower()
    try:
        page = max(1, int(kw.get("page") or 1))
    except TypeError, ValueError, OverflowError:
        return ToolResult(False, error="page 必须是正整数")
    discover = mode == "discover"
    # 部分模型会补齐所有可选字段。全空占位等同省略，混合数组必须保留原始步骤下标。
    checks = kw.get("checks")
    if isinstance(checks, str):
        if not checks.strip():
            checks = None
        elif checks.lstrip().startswith("["):
            try:
                checks = json.loads(checks)
            except ValueError:
                pass  # 非法格式交给原有校验，不能当作省略
    if isinstance(checks, list) and all(isinstance(item, str) and not item.strip() for item in checks):
        checks = None
    if checks is not None and not discover:
        return ToolResult(False, error="checks 仅用于 discover。")
    tool_names = _as_str_list(kw.get("tool_names"))
    path = kw.get("schema_path") or ""
    if isinstance(path, str) and not path.strip():
        path = ""
    if discover and (tool_names or path):
        return ToolResult(False, error="discover 用 queries 描述任务，精确查询请使用 search。")
    if mode == "list":
        group = str(kw.get("group") or "")
        services = (tool_ctx or {}).get("services") or {}
        listing = _list_impl(services, denied, group, page, in_team, allow)
        hint = "" if group or page > 1 else _offline_hint(services, [], denied)
        return ToolResult(True, content=listing + ("\n\n" + hint if hint else ""))
    queries = _as_str_list(kw.get("queries"))
    if len(queries) > 8 or any(len(q) > 512 for q in queries):
        return ToolResult(False, error="每次最多 8 条查询，每条不超过 512 字符，请分批搜索。")
    top_k = _clamp_top_k(kw.get("top_k"))
    if mode == "experience" or (mode == "search" and str(kw.get("experience_id") or "").strip()):
        lookup = (tool_ctx or {}).get("lookup_experience")
        if not lookup:
            return ToolResult(True, content="当前会话未开启经验检索。请按本次要求选择工具。")
        reference = str(kw.get("experience_id") or "").strip()
        if not queries and not reference:
            return ToolResult(False, error="用 queries 描述当前任务，或传入检索返回的 experience_id。")
        return ToolResult(True, content=lookup(queries, reference, page, min(top_k, 3)))
    if discover and not queries:
        return ToolResult(False, error="请用 queries 描述任务，多个步骤按顺序填写。")
    if not queries and not tool_names:
        return ToolResult(
            True,
            content=(
                '请提供搜索条件：queries（关键词数组，中英文均可，如 ["文件搜索", "file search"]）'
                '或 tool_names（精确工具名数组）；也可用 mode="list" 列出全部工具名录。'
            ),
        )
    services = (tool_ctx or {}).get("services") or {}
    if path and (not isinstance(path, str) or len(tool_names) != 1 or queries):
        return ToolResult(False, error="schema_path 仅用于单个 tool_names 精确查询。")
    names = list(dict.fromkeys(n.strip() for n in tool_names if n.strip()))
    if len(names) > 20:
        return ToolResult(False, error="每次最多查询 20 个名称，请分批查询。")
    mcp_schemas = []
    if "mcp" not in denied:
        if queries:
            mcp_schemas = [s for s in _mcp_schemas(services, allow) if not _denied_hit(_fname(s), denied)]
        elif requested := {n for n in names if n.startswith("mcp__") and not _denied_hit(n, denied)}:
            # 先缩小到精确名称，再跑宿主的逐项权限过滤。连接快照始终实时读取。
            mcp_schemas = [
                s
                for s in _connected_schemas(services, requested)
                if _fname(s) in requested and (not allow or allow(_fname(s)))
            ]
    results: list = []
    candidates: list = []
    if names:
        found = _exact_local(_tool_api("read"), names, denied, in_team, allow)
        found.update({_fname(s): s for s in mcp_schemas if _fname(s) in names})
        seen = set()
        for name in names:
            hit = found.get(name)
            if hit is None:
                if not _denied_hit(name, denied):
                    candidates.append(name)
            elif _fname(hit) not in seen:
                results.append(hit)
                seen.add(_fname(hit))

    hint = "" if discover or not (queries or candidates) else _offline_hint(services, queries + tool_names, denied)
    detail_count = len(results)
    extra_details = set()
    more = False
    caution = ""
    if queries:
        from drifox_zero.sdk import CapabilityIndex

        search_ctx = dict(tool_ctx or {})
        leaders = set() if not discover and page == 1 and len(queries) > 1 else None
        steps = CapabilityIndex.intents(queries) if discover else queries
        if len(steps) > 8:
            return ToolResult(False, error="拆分后超过 8 步，请分批搜索。")
        if discover and kw.get("top_k") is None:
            top_k = max(top_k, len(steps))
        try:
            matches, more, advice = _ranked_page(
                search_ctx,
                mcp_schemas,
                steps,
                denied,
                in_team,
                discover,
                {_fname(x) for x in results},
                page,
                min(top_k, 8) if discover else top_k,
                checks,
                leaders=leaders,
            )
        except ValueError as exc:
            return ToolResult(False, error=str(exc))
        if matches and search_ctx.get("selection_uncertain"):
            caution = "子代理未确认匹配。以下仅为本地候选，请核对用途和参数后再决定。\n"
        if discover:
            output = _discover_result(matches, more, page, steps, advice)
            return ToolResult(True, content=caution + output.content) if caution else output
        if matches:
            # 精确项优先。翻页及选择器不确定时沿用只展开首条的策略。
            if leaders and not caution:
                extra_details = {detail_count + i for i in leaders if i > 0}
            detail_count += 1
            results.extend(schema for _, _, schema in matches)
        elif not names and page == 1 and not hint:
            # 短关键词 AND 落空后，使用跨类型语义检索，只返回小页供核对。
            steps = CapabilityIndex.intents(queries)[:8]
            if steps:
                matches, more, advice = _ranked_page(
                    {**(tool_ctx or {}), "select_candidates": None},
                    mcp_schemas,
                    steps,
                    denied,
                    in_team,
                    True,
                    set(),
                    1,
                    min(top_k, 3),
                    None,
                )
                if matches:
                    output = _discover_result(matches, more, 1, steps, advice)
                    return ToolResult(
                        True,
                        content="未精确匹配，以下是扩展候选。请核对用途，翻页用 mode=discover。\n" + output.content,
                    )

    if not results:
        return ToolResult(
            True,
            content="没有找到匹配的工具。可用 queries 换中英文关键词或用 tool_names 精确查找。" + hint,
        )

    # 已经精确查全的定义无需再提示单查，避免诱导模型重复检索。
    header = caution + "已列工具直接调用，其余用 tool_execute。"
    if (queries and (len(results) > detail_count + len(extra_details) or more)) or candidates:
        header += "缺参数用 tool_names 一次查齐。"
    sections = [header, hint] if hint else [header]
    used = len(header) + len(hint) + (2 if hint else 0)
    upgrades = []
    deferred = []
    for index, schema in enumerate(results):
        fn = schema["function"]
        name = fn["name"]
        brief = f"## {name}\n{_brief_desc(fn.get('description', ''))}"
        if route := schema.get("_route"):
            brief += " → " + route.format(json.dumps(name, ensure_ascii=False))
        exact_single = len(names) == 1 and not queries and len(results) == 1
        entry = _format_entry(schema) if index < detail_count and not route and not path else brief
        if exact_single and (path or entry is None):
            try:
                entry = _parameter_page(schema, path, page)
            except ValueError as exc:
                return ToolResult(False, error=str(exc))
        elif entry is None:
            entry = brief + "（用 tool_names 单查大型定义）"
        if not exact_single and used + len(entry) + 2 > _MAX_OUTPUT_CHARS:
            deferred.append(name)
            continue
        if index in extra_details and not route:
            upgrades.append((len(sections), schema))
        sections.append(entry)
        used += len(entry) + 2
    if more:
        sections.append(f"下一页 page={page + 1}")
    if deferred:
        sections.append("用 tool_names 单独获取：" + "、".join(deferred[:10]))
    if candidates:
        sections.append("未找到：" + "、".join(candidates[:10]))
    # 先给备选、未找到项和翻页留位。额外参数只整份加入，不挤掉别的候选。
    if upgrades:
        room = _MAX_OUTPUT_CHARS - sum(map(len, sections)) - 2 * (len(sections) - 1)
        for pos, schema in upgrades:
            full = _format_entry(schema)
            if full is not None and (cost := len(full) - len(sections[pos])) <= room:
                sections[pos] = full
                room -= cost
            else:
                hint = "（用 tool_names 查参数）"
                if len(hint) <= room:
                    sections[pos] += hint
                    room -= len(hint)
    return ToolResult(True, content="\n\n".join(sections))


def _resolve_execute(arguments: dict):
    """仅解析调用意图。宿主审批、调度并执行目标工具。"""
    name = arguments.get("tool_name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("需要精确的 tool_name")
    args = arguments.get("arguments")
    if isinstance(args, str):
        args = json.loads(args) if args.strip() else {}
    if args is not None and not isinstance(args, dict):
        raise ValueError("arguments 必须是 JSON 对象")
    return name.strip(), args or {}


def _execute_impl(tool_ctx=None, **kw):
    return ToolResult(False, error="中转调用需要经宿主审批。请核对目标名称和参数。")


_EXECUTE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "tool_execute",
        "description": ("按已提供的参数定义调用未列出的工具。"),
        "parameters": {
            "type": "object",
            "properties": {
                "tool_name": {"type": "string", "description": "精确名或别名，MCP 用 mcp__服务__工具"},
                "arguments": {
                    "type": "object",
                    "description": "按目标参数定义传对象，无参可省略",
                },
            },
            "required": ["tool_name"],
        },
    },
}


_SCHEMA = {
    "type": "function",
    "function": {
        "name": _SELF_NAME,
        "description": (
            "缺定义时按用途查 queries 或批量查 tool_names。按需工具拿到参数后用 tool_execute。"
            "DriFox 用法查 drifox-help。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["search", "discover", "list", "experience"],
                    "description": "默认 search，discover 找组合，list 列目录，experience 查历史",
                },
                "experience_id": {"type": "string", "description": "按 ID 加载经验与验证依据"},
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "按序给出用途，至多8步",
                },
                "checks": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": '自动核验，接管时 discover 可补充 contains:文本、json:/status="ready"、answer:/total（回复含原值）、bash 用 exit_zero 或 write 用 written，空串跳过。',
                },
                "tool_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "精确名、别名或 MCP 全名",
                },
                "group": {"type": "string", "description": "list 只看指定分组"},
                "schema_path": {"type": "string", "description": "单查定义时按返回路径展开"},
                "page": {"type": "integer", "minimum": 1, "description": "关键词、目录或参数页码"},
                "top_k": {"type": "integer", "description": "每页候选数，默认 5，discover 至多 8"},
            },
        },
    },
}


def register(registry):
    """工具插件化注册入口（PluginToolLoader 调用）"""
    registry.register(
        _SELF_NAME,
        _SCHEMA,
        impl=_search_impl,
        metadata={"discovery_only": True, "legacy_services": ("mcp",)},
        danger="safe",
        icon="search",
        cn_name="搜索工具",
        group=GROUP_TOOL_SEARCH,
        description="用自然语言检索工具、技能、MCP 和子代理，按需展开定义",
        aliases=["工具搜索", "搜索工具", "tool search"],
    )
    registry.register(
        "tool_execute",
        _EXECUTE_SCHEMA,
        impl=_execute_impl,
        metadata={"resolve_call": _resolve_execute, "legacy_services": ()},
        danger="safe",
        icon="工具",
        cn_name="调用工具",
        group=GROUP_TOOL_SEARCH,
        description="中转执行 tool_search 搜到的工具（未注入 schema 的工具经此调用）",
        aliases=["调用工具", "中转执行", "call tool"],
    )
