"""首个请求前按当前用户目标提示专用工具。只读注册表，不改工具快照或会话。"""

import re

from app.core.conversation.message_content import content_to_text, user_turn_id
from app.tools.capability_index import CapabilityIndex, remote_action
from app.tools.registry import ToolRegistry
from app.tools.tool_loading import can_defer
from app.tools.tool_name_mapper import ToolNameMapper


def suggest(worker, events):
    if events.child or not events.sid or events.allowed_tools is not None or not worker.tool_executor:
        return ""
    tools = {ToolNameMapper.to_native(t["function"]["name"]) for t in worker.tools}
    if not tools:
        return ""
    # 不能把历史对话、插件注入或某次工具的输出当成新的用户目标。
    message = next((m for m in reversed(worker.session_messages) if not m.get("_hook_event") and not m.get("_hook_injected")),None)
    if not user_turn_id(message):
        return ""
    text = content_to_text(message["content"],include_image_placeholder=False).strip()
    if not text or len(text)>512 or "\n```" in text:
        return ""
    action = remote_action(text)
    if action and re.search(r"不要|不用|禁止|别连|无需|不允许|不要使用|\b(?:avoid|without|don't)\b",text,re.I):
        return ""
    axes = CapabilityIndex.purposes(text)
    if not axes and action!="connect":
        return ""

    reg = ToolRegistry.get_instance()
    deferred = can_defer(tools) and getattr(reg.get("tool_search"),"source",None) == "plugin:assistant_hub"
    if not deferred and action!="connect":
        return ""
    executor = worker.tool_executor
    denied = executor._denied_tools_for_call(None,events.sid)
    local = CapabilityIndex.local(reg.list,reg.version())
    # 日常会话只提示明确命中用途的专用工具。跳过仅由通用动作或稠密向量猜到的工具。
    if action == "connect":
        names = [name for kind,name in local.rank(text,CapabilityIndex(())) if kind=="tool" and "ssh" in name.lower().split("_")]
    else:
        matches = {local.keys[i] for i,similarity in local.intents_index.similar(axes) if similarity>=0.70}
        if not matches:
            return ""
        names = [key[1] for key in local.rank(text,CapabilityIndex(())) if key in matches and key[1] not in tools]
    candidates = []
    for name in names:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", name) or name.lower() in denied or (not deferred and name not in tools):
            continue
        entry = reg.get(name)
        if not entry or (entry.team_only and not executor._check_team_member(events.sid)):
            continue
        candidates.append(name)
        if len(candidates) == 3:
            break

    if action=="connect":
        connect = next((n for n in candidates if n.endswith("_connect")),None)
        listing = next((n for n in candidates if n.endswith(("_list_connections","_list_hosts","_list_profiles"))),None)
        if not connect and not listing:
            return ""
        def call(name):
            return name if name in tools else f'tool_execute(tool_name="{name}")'
        steps=[]
        if listing:
            steps.append(f"用 {call(listing)} 核对已保存的连接名")
        if connect:
            route = connect if connect in tools else f'tool_execute(tool_name="{connect}", arguments={{"name":"<连接名>"}})'
            steps.append(f"目标唯一且用户要求连接时用 {route}，检查实际返回")
        return "SSH 专用工具可用。" + "。".join(steps) + "。未匹配或有歧义就询问用户。不要用 shell 翻查本地配置、历史或会话库。"
    if not candidates:
        return ""
    return "本轮可用的专用工具候选：" + "、".join(candidates) + "。先用 tool_search 的 tool_names 核对参数，再用 tool_execute 调用，按实际结果核验。"
