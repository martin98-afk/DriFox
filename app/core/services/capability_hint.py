"""根据本地检索和异步标题结果提示专用工具。不改工具快照或会话。"""

import re
import threading
import time
from collections import OrderedDict

from app.core.conversation.message_content import content_to_text, user_turn_id
from app.core.services.capability_delivery import action_request
from app.core.services.capability_learning import offer_hint
from app.tools.capability_index import CapabilityIndex, remote_action
from app.tools.capability_semantics import coding_intent
from app.tools.registry import ToolRegistry
from app.tools.tool_loading import can_defer, can_discover
from app.tools.tool_name_mapper import ToolNameMapper


# 标题线程只交付工具名，不保留查询、用户输入或模型原文，也不持有 worker。
_pending = OrderedDict()
_lock = threading.Lock()


def title_job(sid, messages):
    turn = next((user_turn_id(m) for m in messages if user_turn_id(m)), None)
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


def suggest(worker, events):
    if events.closed or events.child or not events.sid or events.allowed_tools is not None or not worker.tool_executor:
        return ""
    first = not hasattr(events, "_hint_key")
    if first:
        message = next(
            (m for m in reversed(worker.session_messages) if not m.get("_hook_event") and not m.get("_hook_injected")),
            None,
        )
        turn = user_turn_id(message)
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
    active = getattr(worker, "_live_session_messages", None) or worker.session_messages
    message = next((m for m in reversed(active) if user_turn_id(m)), None)
    if not message or user_turn_id(message) != turn:
        return ""
    tools = {ToolNameMapper.to_native(t["function"]["name"]) for t in worker.tools}
    text = content_to_text(message["content"], include_image_placeholder=False).strip()
    if not tools or not text:
        return ""
    short = text if len(text) <= 512 and "\n```" not in text else ""
    action = remote_action(short)
    if action and re.search(r"不要|不用|禁止|别连|无需|不允许|\b(?:avoid|without|don't)\b", short, re.I):
        return ""
    axes = CapabilityIndex.purposes(short)
    parts = CapabilityIndex.intents([short])[:8]
    coding = [(part, purpose) for part in parts if (purpose := coding_intent(part))]
    generic = not coding and not action and action_request(short)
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
            matches = {local.keys[i] for i, similarity in local.intents_index.similar(axes) if similarity >= 0.70}
            if matches:
                names = [
                    key[1]
                    for key in local.rank(short, CapabilityIndex(()), use_dense=False, relevance=relevance)
                    if key in matches
                ]
            if generic:
                # 使用同一代注册表的领域词及可选本地向量，候选仍须逐项复核权限。
                for part in parts:
                    domain = [name for _, name in local.specific(part)]
                    if len(domain) == 1:
                        unique_steps.append(domain[0])
                    names.extend(domain)
    if action != "connect":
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
            or (action != "connect" and name not in matched and entry.danger != "safe")
            or not can_discover(name, events.sid, denied)
            or (entry.team_only and not executor._check_team_member(events.sid))
        ):
            continue
        if action != "connect" and "ssh" in name.lower().split("_") and not action:
            continue
        candidates[name] = entry
        if len(candidates) == (12 if relevance and len(parts) == 1 else 3):
            break

    if action == "connect":
        connect = next((n for n in candidates if n.endswith("_connect")), None)
        listing = next(
            (n for n in candidates if n.endswith(("_list_connections", "_list_hosts", "_list_profiles"))), None
        )
        if not connect and not listing:
            return ""

        entries = [candidates[n] for n in (listing, connect) if n]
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
        return ""
    # 只有每一步都有唯一可见的对应工具时才学习顺序，避免把备选或残缺链条当成组合。
    serial = len(parts) > 1 and len(parts) == len(unique_steps) and list(candidates) == unique_steps
    advice = offer_hint(
        events,
        executor,
        denied,
        list(candidates.values()),
        parts if serial else [text[:512]],
        serial=serial,
        relevance=relevance,
    )
    if advice and advice.hints:
        candidates = advice.hints
    elif advice and not serial:
        candidates = sorted(candidates, key=lambda n: -advice.weights[0].get(("tool", n), 0))
    else:
        candidates = list(candidates)[:3]
    if len(candidates) == 1 and generic and not (advice and advice.reflection):
        name = next(iter(candidates))
        return (
            f'候选已定位，先单查 tool_search(tool_names=["{name}"])，核对用途与参数后用 tool_execute 调用，按返回核验。'
        )
    return (
        (advice.reflection if advice else "")
        + "本轮可用的专用工具候选："
        + (" → " if serial else "、").join(candidates)
        + "。先用 tool_search 的 tool_names 核对参数，再用 tool_execute 调用，按实际结果核验。"
    )
