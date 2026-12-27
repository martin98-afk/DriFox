"""根据本地检索和异步标题结果提示专用工具。不改工具快照或会话。"""

import json
import re
import threading
import time
from collections import OrderedDict

from ..dependencies import engine_messages
from .capability_delivery import action_request, non_action
from .capability_learning import offer_hint
from ..toolkit.capability_index import CapabilityIndex, remote_action
from ..toolkit.capability_semantics import coding_intent
from ..toolkit.registry import ToolRegistry
from ..toolkit.tool_loading import can_defer, can_discover
from ..toolkit.tool_name_mapper import ToolNameMapper


# 标题线程只交付工具名，不保留查询、用户输入或模型原文，也不持有 worker。
_pending = OrderedDict()
_lock = threading.Lock()


def title_job(sid, messages):
    turn = next((engine_messages.user_turn_id(m) for m in messages if engine_messages.user_turn_id(m)), None)
    if not sid or not turn:
        return None
    key = sid, turn
    slot = {"start": time.monotonic(), "names": None}
    with _lock:
        _pending[key] = slot
        _pending.move_to_end(key)
        while len(_pending) > 64:
            _pending.popitem(last=False)

    def complete(queries):
        if not isinstance(queries, list):
            return
        terms = [q.strip() for q in queries[:3] if isinstance(q, str) and 2 <= len(q.strip()) <= 48]
        if not terms:
            return
        with _lock:
            if _pending.get(key) is not slot:
                return
        reg = ToolRegistry.get_instance()
        local = CapabilityIndex.local(reg.list, reg.version())
        # 每个用途最多取两个备选，在请求线程按最新角色权限二次过滤。
        ranked = [local.rank(term, CapabilityIndex(()))[:2] for term in terms]
        names = list(dict.fromkeys(row[i][1] for i in range(2) for row in ranked if len(row) > i))
        with _lock:
            if _pending.get(key) is slot:
                slot["names"] = names

    return complete


def discard(events):
    if key := getattr(events, "_hint_key", None):
        with _lock:
            _pending.pop(key, None)


_LIVE = re.compile(r"现在|当前|实时|即时|此刻|\b(?:live|current|now)\b", re.I)
_HISTORY = re.compile(r"历史|归档|昨天|昨日|上周|上月|过去|\b(?:past|history|historical|yesterday|archive)\b", re.I)
_READ = re.compile(
    r"查询|查下|查查|查一下|获取|查看|看看|看一下|还有多少|读取|\b(?:get|read|fetch|check|query)\b", re.I
)
_CHANGE = re.compile(
    r"(?P<update>修改|更新|覆盖|\b(?:update|modify)\b)|(?P<delete>删除|\bdelete\b)"
    r"|(?P<write>写入|\bwrite\b)|(?P<create>创建|新增|新建|\bcreate\b)"
    r"|(?P<send>发送|\bsend\b)|(?P<submit>提交|\bsubmit\b)|(?P<deduct>扣减)",
    re.I,
)
_OUTPUT = re.compile(r"^(?:只|仅|最后)?(?:需)?(?:回复|输出|返回|给出|答复)|^return only\b", re.I)


def _specialists(reg, part, names):
    """相同对象的历史与即时接口仅在意图互斥时区分。未标明时间范围的仍保留为备选。"""
    live, past = bool(_LIVE.search(part)), bool(_HISTORY.search(part))
    reading = _READ.search(part) and not _CHANGE.search(part)
    for name in dict.fromkeys(names):
        if name in {"bash", "programmatic", "tool_search", "tool_execute"}:
            continue
        if (reading or live != past) and (entry := reg.get(name)):
            desc = (entry.description or entry.schema["function"].get("description") or "")[:512]
            if reading and _CHANGE.search(desc) and not _READ.search(desc):
                continue
            if live != past and (bool(_LIVE.search(desc)), bool(_HISTORY.search(desc))) == (past, live):
                continue
        yield name


def _domain_candidates(local, reg, part, relevance, generic):
    # 每个步骤独立计算用途，避免整句的“报表”误命中取数和发送步骤。
    axes = local.purposes(part)
    matches = {local.keys[i] for i, similarity in local.intents_index.similar(axes) if similarity >= 0.70}
    names = []
    if matches:
        names = [
            key[1]
            for key in local.rank(part, CapabilityIndex(()), use_dense=False, relevance=relevance)
            if key in matches
        ]
    if generic:
        # 仅凭词面匹配变更请求时，工具还要能做该动作。查最新版本不能替代更新版本。
        change = _CHANGE.search(part)
        for _, name in local.specific(part):
            if change and name.casefold() not in part.casefold():
                entry = reg.get(name)
                if not entry:
                    continue
                desc = entry.description or entry.schema["function"].get("description") or ""
                purpose = f"{name.replace('_', ' ')} {entry.cn_name} {desc[:512]}"
                if not any(match.lastgroup == change.lastgroup for match in _CHANGE.finditer(purpose)):
                    continue
            names.append(name)
    return list(_specialists(reg, part, names))


def _inline_definition(entry, forwarder):
    """仅给唯一匹配的短只读工具附上参数。第三方描述、复杂定义仍由搜索工具返回。"""
    if (
        not entry
        or entry.danger != "safe"
        or entry.team_only
        or entry.metadata.get("_plugin_root_kind") != "system"
        or entry.metadata.get("nested_tools")
        or entry.metadata.get("resolve_call")
        or not forwarder
        or forwarder.source != "plugin:assistant_hub"
        or forwarder.metadata.get("_plugin_root_kind") != "system"
        or not callable(forwarder.metadata.get("resolve_call"))
    ):
        return ""
    fn = entry.schema.get("function", {})
    params = fn.get("parameters")
    if fn.get("name") != entry.name or not isinstance(params, dict) or params.get("type") != "object":
        return ""
    try:
        schema = json.dumps(params, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except TypeError, ValueError, RecursionError:
        return ""
    if len(schema) > 280 or "<" in schema or ">" in schema:
        return ""
    return schema


def suggest(worker, events):
    if events.closed or events.child or not events.sid or events.allowed_tools is not None or not worker.tool_executor:
        return ""
    active = getattr(worker, "_live_session_messages", None) or worker.session_messages
    first = not hasattr(events, "_hint_key")
    if first:
        message = next(
            (m for m in reversed(active) if not m.get("_hook_event") and not m.get("_hook_injected")),
            None,
        )
        turn = engine_messages.user_turn_id(message)
        events._hint_key = (events.sid, turn)
        if not turn or not message:
            return ""
    else:
        _, turn = events._hint_key
        if not turn or getattr(events, "_capability_discovery", None):
            return ""
    with _lock:
        slot = _pending.get(events._hint_key)
        extra = []
        if slot and slot["names"] is not None:
            if time.monotonic() - slot["start"] < 120:
                extra = slot["names"]
            _pending.pop(events._hint_key, None)
    if not first and not extra:
        return ""
    message = next((m for m in reversed(active) if engine_messages.user_turn_id(m)), None)
    if not message or engine_messages.user_turn_id(message) != turn:
        return ""
    tools = {ToolNameMapper.to_native(t["function"]["name"]) for t in worker.tools}
    text = engine_messages.content_to_text(message["content"], include_image_placeholder=False).strip()
    if not tools or not text:
        return ""
    short = text if len(text) <= 512 and "\n```" not in text else ""
    action = remote_action(short)
    if action and re.search(r"不要|不用|禁止|别连|无需|不允许|\b(?:avoid|without|don't)\b", short, re.I):
        return ""
    axes = CapabilityIndex.purposes(short)
    parts = CapabilityIndex.intents([short])[:8]
    coding = [(part, purpose) for part in parts if not _OUTPUT.match(part) and (purpose := coding_intent(part))]
    if not coding and non_action(short):
        return ""
    generic = not coding and not action and action_request(short)
    if generic or coding:
        parts = [part for part in parts if not _OUTPUT.match(part)]
    if not extra and not axes and not coding and action != "connect" and not generic:
        return ""
    reg = ToolRegistry.get_instance()
    deferred = can_defer(tools) and getattr(reg.get("tool_search"), "source", None) == "plugin:assistant_hub"
    if not deferred and action != "connect":
        return ""
    executor = worker.tool_executor
    denied = executor._denied_tools_for_call(None, events.sid)
    names = []
    relevance = {}
    matched = []
    unique_steps = []
    if first and (axes or coding or action == "connect" or generic):
        local = CapabilityIndex.local(reg.list, reg.version())
        # 首轮只提示命中用途的专用工具，跳过仅由通用动作猜到的工具。
        if action == "connect":
            names = [
                name
                for kind, name in local.rank(short, CapabilityIndex(()), use_dense=False)
                if kind == "tool" and "ssh" in name.lower().split("_")
            ]
        elif coding:
            for part, purpose in coding:
                names.extend(name for _, name in local.phrase_names(part))
                routes = [name for _, name in local.routes.get(purpose, ())]
                if len(routes) == 1:
                    unique_steps.append(routes[0])
                matched.extend(routes)
                names.extend(routes)
        else:
            for part in parts if generic else [short]:
                domain = _domain_candidates(local, reg, part, relevance, generic)
                if len(domain) == 1 and action_request(part):
                    unique_steps.append(domain[0])
                names.extend(domain)
    # 只有用户请求本身匹配唯一目标时才核对单个工具。不能用过滤后的数量或标题建议推断。
    single = names[0] if len(parts) == 1 and len(set(names)) == 1 else None
    sequence = (
        1 < len(parts) <= 3 and len(parts) == len(unique_steps) == len(set(unique_steps)) and names == unique_steps
    )
    if sequence:
        # 阶段中已有常驻项也要核对，但不为全常驻任务额外增加提示。
        if all(n in tools for n in names):
            return ""
    elif action != "connect":
        names = [n for n in dict.fromkeys([*names, *extra]) if n not in tools]
    candidates = {}
    for name in names:
        if (
            not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", name)
            or name.lower() in denied
            or (not action and set(name.lower().split("_")) & {"remove", "delete", "destroy", "disconnect", "shutdown"})
            or (not deferred and name not in tools)
        ):
            continue
        entry = reg.get(name)
        if (
            not entry
            or (action != "connect" and name not in matched and not sequence and entry.danger != "safe")
            or not can_discover(name, events.sid, denied)
            or (entry.team_only and not executor._check_team_member(events.sid))
        ):
            continue
        if action != "connect" and "ssh" in name.lower().split("_") and not action:
            continue
        candidates[name] = entry
        if len(candidates) == (12 if relevance and len(parts) == 1 else 3):
            break

    review = getattr(events, "review", None)
    if action == "connect":
        connect = next((n for n in candidates if n.endswith("_connect")), None)
        listing = next(
            (n for n in candidates if n.endswith(("_list_connections", "_list_hosts", "_list_profiles"))), None
        )
        if not connect and not listing:
            return ""

        entries = [candidates[n] for n in (listing, connect) if n]
        if review:
            review.expected = tuple(entry.name for entry in entries)
        queries = (["列出已保存的 SSH 连接"] if listing else []) + ([text] if connect else [])
        advice = offer_hint(events, executor, denied, entries, queries, serial=True)

        def call(name):
            return name if name in tools else f'tool_execute(tool_name="{name}")'

        steps = []
        if listing:
            steps.append(f"用 {call(listing)} 核对已保存的连接名")
        if connect:
            supports_name = "name" in candidates[connect].schema["function"].get("parameters", {}).get("properties", {})
            route = (
                connect
                if connect in tools
                else f'tool_execute(tool_name="{connect}", arguments={{"name":"<连接名>"}})'
                if supports_name
                else f"tool_search 单查 {connect} 后经 tool_execute 调用"
            )
            steps.append(f"目标唯一且用户要求连接时用 {route}，检查实际返回")
        return (
            "SSH 专用工具可用。"
            + (advice.reflection if advice else "")
            + "。".join(steps)
            + "。未匹配或有歧义就询问用户。不要用 shell 翻查本地配置、历史或会话库。"
        )
    if not candidates:
        if review and review.readback and (getattr(worker, "_compaction_cache", None) or {}).get("active"):
            output = "仅输出所问原值，省略列表序号、格式标记和说明。" if review.raw else "按本次要求答复。"
            return "本轮仅回读，用可用的读取工具核实，不重做历史任务。" + output
        return ""
    # 只有每一步都有唯一可见的对应工具时才学习顺序，避免把备选或残缺链条当成组合。
    serial = sequence and list(candidates) == unique_steps
    if sequence and not serial:
        # 有步骤不可见时，不能把剩下的一项误当成整个任务。
        return ""
    if review and (serial or (len(candidates) == 1 and single in candidates)):
        review.expected = tuple(candidates)
        if serial:
            # 热重载后同名工具的语义或风险可能已变化，旧任务不得凭原提示自动补步。
            review.catalog_version = reg.version()
    advice = offer_hint(
        events,
        executor,
        denied,
        list(candidates.values()),
        parts if serial else [text[:512]],
        serial=serial,
        relevance=relevance,
    )
    # 整条链路唯一、且仅缺一个短只读定义时，随首轮提示交付，仍由宿主逐项审批。
    if (
        (serial or len(parts) == 1)
        and len(parts) == len(coding) == len(matched) == len(candidates)
        and not extra
        and not (advice and (advice.hints or advice.reflection))
        and len(missing := [name for name in matched if name not in tools]) == 1
        and (entry := candidates.get(missing[0]))
        and reg.get(entry.name) is entry
        and can_discover("tool_execute", events.sid, denied)
        and (definition := _inline_definition(entry, reg.get("tool_execute")))
    ):
        route = f'tool_execute(tool_name="{entry.name}", arguments=参数对象)'
        if not serial:
            return f"若符合请求，直接用 {route}，无需再检索。参数定义 {definition}"
        hint = " → ".join(matched) + f'。按授权用 tool_execute(tool_name="{entry.name}")，参数定义 {definition}'
        if len(hint) <= 329:
            return hint
    if advice and advice.hints:
        candidates = advice.hints
    elif advice and not serial:
        candidates = sorted(candidates, key=lambda n: -advice.weights[0].get(("tool", n), 0))
    else:
        candidates = list(candidates)[:3]
    prefer = (
        "用途匹配时优先用专用工具，已有结果无需再用终端或其他工具重做。"
        if generic and "bash" in tools and not re.search(r"终端|命令行|\b(?:bash|shell|python)\b", short, re.I)
        else ""
    )
    if coding and not serial and not (advice and advice.reflection):
        # 多于三步时仍只给候选，不把局部匹配当成完整的计划或执行授权。
        listed = ",".join(f'"{name}"' for name in candidates)
        return (
            f"按需候选用一次 tool_search(tool_names=[{listed}]) 核对，已列工具直接用。"
            "按用户要求逐步使用真实返回，前一步已得到的数据直接沿用，不重复搜索，完成即停。"
        )
    if serial:
        deferred_names = [n for n in candidates if n not in tools]
        how = "常驻项直接用，其余" if len(deferred_names) < len(candidates) else ""
        if coding and len(deferred_names) == 1:
            return (
                (advice.reflection if advice else "")
                + "依次核对 "
                + " → ".join(candidates)
                + f'。常驻项直接用，按需项用一次 tool_search(tool_names=["{deferred_names[0]}"]) 查定义。'
                + "只执行用户指定步骤，完成即停。"
            )
        return (
            prefer
            + (advice.reflection if advice else "")
            + "依次核对 "
            + " → ".join(candidates)
            + "。"
            + how
            + "用 tool_search 的 tool_names 一次查齐定义，齐全勿重复搜索。按授权逐步调用，依赖上步的参数照录原值，核验末步。"
        )
    if len(candidates) == 1 and generic and not (advice and advice.reflection):
        name = next(iter(candidates))
        return prefer + f'可用 tool_search(tool_names=["{name}"]) 核对，仅在符合请求且仍需执行时用 tool_execute。'
    return (
        prefer
        + (advice.reflection if advice else "")
        + "本轮专用工具候选："
        + "、".join(candidates)
        + "。用 tool_search 的 tool_names 核对参数，仅对符合请求且尚未完成的步骤用 tool_execute。"
    )
