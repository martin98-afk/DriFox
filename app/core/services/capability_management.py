"""AI 接管的受限写入口。所有配置变更串行投递到 Qt 主线程。"""

import hashlib
import json
import re
from collections import deque
from concurrent.futures import Future

from loguru import logger

from app.tools.result import ToolResult
from app.tools.tool_loading import _DIRECT, pinned_names
from app.utils.config import Settings


def set_management_enabled(cfg, enabled):
    """同步切换工具注册，不重载 UI，也不改动其他工具或助手权限。"""
    from app.plugins.loaders.plugin_tool_loader import ensure_plugin_tool_watcher
    from app.tools.registry import ToolRegistry

    cfg.set(cfg.ai_capability_management, enabled, save=True)
    try:
        watcher = ensure_plugin_tool_watcher()
        if watcher and watcher.reload_plugin("capability-manager"):
            if ToolRegistry.get_instance().has("manage_capabilities") == enabled:
                return
    except Exception:
        logger.exception("[能力管理] 无法更新接管入口")
    # 注册失败时保持关闭，旧会话及已排队操作也会复核授权。
    cfg.set(cfg.ai_capability_management, False, save=True)
    registry = ToolRegistry.get_instance()
    entry = registry.get("manage_capabilities")
    if entry and entry.source == "plugin:capability-manager":
        registry.unregister(entry.name)
    logger.warning("[能力管理] 接管工具未能正常加载，已关闭 AI 接管")


def manual_override(cfg, kind, name):
    """用户手动操作优先，避免助手下一轮改回去。"""
    state = dict(cfg.ai_capability_state.value or {})
    key = f"{kind}:{name}"
    state[key] = "manual"
    cfg.set(cfg.ai_capability_state, state, save=True)


def record_use(executor, session_id, tool, args, success):
    """每个执行器只留最近 128 次结果。仅保存会话、能力名及成功标记。"""
    if not session_id or (tool in _DIRECT and tool != "skill") or tool == "manage_skill":
        return
    kind, name = ("skill", args.get("name")) if tool == "skill" else ("tool", tool)
    if not isinstance(name, str) or not name or len(name) > 160:
        return
    history = vars(executor).setdefault("_capability_history", deque(maxlen=128))
    history.append((session_id, kind, name, bool(success)))


def _review(cfg, state, denied, session_id, executor):
    history = getattr(executor, "_capability_history", None)
    pins = {"tool": pinned_names(cfg), "skill": set(cfg.llm_enabled_skills.value or [])}
    counts = {}
    for sid, kind, name, ok in history.copy() if history and session_id else ():
        key = f"{kind}:{name}"
        if sid != session_id or name in denied or (kind == "skill" and "skill" in denied) or state.get(key) == "manual":
            continue
        if ok is None:
            # 只统计最近一次实际收藏变更以后的证据。
            counts.pop(key, None)
            continue
        row = counts.setdefault(key, {"kind": kind, "name": name, "success": 0, "failed": 0})
        row["success" if ok else "failed"] += 1
    from app.core.services.capability_quality import disputed_for_review

    disputed = disputed_for_review(executor, session_id)
    suggestions = []
    for key, row in counts.items():
        pinned = row["name"] in pins[row["kind"]]
        if pinned and state.get(key) == "pinned" and row["failed"] >= 2 and row["failed"] > row["success"]:
            suggestions.append({**row, "consider": "unpin"})
        elif not pinned and key not in disputed and row["success"] >= 2 and not row["failed"]:
            suggestions.append({**row, "consider": "pin"})
    suggestions.sort(key=lambda r: r["success"] + r["failed"], reverse=True)
    return json.dumps(
        {"建议": suggestions[:5], "说明": "仅本会话近期结果。按需选一项改进，在后续真实任务验证，无新证据就停止。"},
        ensure_ascii=False,
    )


def manage(request, *, denied=(), session_id="", executor=None):
    from app.core.services.plugin_host_service import run_on_main_thread

    result = Future()

    def apply():
        if not result.set_running_or_notify_cancel():
            return
        try:
            content = _apply(Settings.get_instance(), request, denied, session_id, executor)
            result.set_result(ToolResult(True, content=content))
        except ValueError as exc:
            result.set_result(ToolResult(False, error=str(exc)))
        except Exception:
            logger.exception("[能力管理] AI 调整失败")
            result.set_result(ToolResult(False, error="未完成调整，请在能力管理中检查当前状态。"))

    if not run_on_main_thread(apply, wait=True, timeout=15):
        result.cancel()
        return ToolResult(False, error="能力管理暂未响应，请检查状态后再操作。")
    return result.result()


def _apply(cfg, req, denied, session_id="", executor=None):
    if cfg.ai_capability_management.value is not True or "manage_capabilities" in denied:
        raise ValueError("AI 接管未授权。请尊重用户当前设置。")
    action, kind, name = (str(req.get(k) or "").strip() for k in ("action", "kind", "name"))
    state = dict(cfg.ai_capability_state.value or {})
    if action == "review":
        return _review(cfg, state, denied, session_id, executor)
    if action == "list":
        page = req.get("page", 1)
        if not isinstance(page, int) or page < 1:
            raise ValueError("页码必须是正整数。")
        start = (page - 1) * 8
        result = {}

        def section(title, values):
            result[title] = values[start : start + 8]
            if len(values) > start + 8:
                result["next_page"] = page + 1

        if kind in ("", "tool"):
            section("常驻工具（自选）", sorted(pinned_names(cfg) - set(denied)))
            section(
                "AI 暂停的工具",
                [
                    k[5:]
                    for k, v in state.items()
                    if k.startswith("tool:") and k[5:] not in denied and v.startswith("paused:")
                ],
            )
        if kind in ("", "skill"):
            section("常用技能", [] if "skill" in denied else cfg.llm_enabled_skills.value or [])
        if kind in ("", "hook"):
            section("自定义钩子", _hook_inventory(state, name))
            result["钩子操作"] = (
                "全局，空列表也可直接调用 manage_capabilities 保存并热加载。无需查文件或项目源码。"
                "结束提醒用 Stop（默认 completed，可能追加一轮模型调用），开始 SessionStart，"
                "用户提交 UserPromptSubmit，工具前后 PreToolUse/PostToolUse。按需替换示例正文和短名，"
                "修改用原 ID，保存后用 check 试匹配。"
            )
            result["保存示例"] = {
                "action": "save",
                "kind": "hook",
                "name": "daily-note",
                "event": "Stop",
                "body": "请简短提醒用户写日记。",
            }
        return json.dumps(result, ensure_ascii=False)
    if not name or name in denied or len(name) > 160 or any(ord(c) < 32 for c in name):
        raise ValueError("请指定获准使用的准确名称。")
    key = f"{kind}:{name}"
    if state.get(key) == "manual" and kind != "hook":
        raise ValueError("该项由用户手动设置，请保留当前选择。")
    if kind == "skill" and "skill" in denied:
        raise ValueError("当前角色不可管理技能。")
    if kind == "hook":
        message = _hook(req, name, action, state)
        if action == "check":
            return message
    elif kind == "tool" and action in ("enable", "disable"):
        message = _toggle_tool(cfg, state, name, action == "enable")
    elif kind in ("tool", "skill") and action in ("pin", "unpin"):
        message = _favorite(cfg, state, kind, name, action == "pin", session_id, executor)
    else:
        raise ValueError("工具和技能用 pin/unpin，工具和钩子用 enable/disable，保存钩子用 save。")
    state["last"] = message
    cfg.set(cfg.ai_capability_state, state, save=True)
    return message


def _favorite(cfg, state, kind, name, pin, session_id, executor):
    from app.tools.registry import ToolRegistry
    from app.utils.utils import get_local_skills

    if kind == "skill":
        skills = get_local_skills()
        match = next((s for s in skills if name in (s["name"], s.get("qualified_name"))), None)
        if not match:
            raise ValueError("仅可收藏已安装的全局技能，请通过 manage_skill 查询准确名称。")
        name = match["name"]
        if state.get(f"skill:{name}") == "manual":
            raise ValueError("该技能由用户手动设置，请保留当前选择。")
        item, label = cfg.llm_enabled_skills, "常用技能"
    else:
        reg = ToolRegistry.get_instance().get(name)
        if not reg or reg.team_only or name in _DIRECT:
            raise ValueError("仅可收藏已启用的非常驻工具。")
        if pin and len(json.dumps(reg.schema, ensure_ascii=False)) > 2000:
            raise ValueError("工具定义过大，请保留按需加载。")
        item, label = cfg.pinned_tools, "常驻工具"
    values = list(item.value or [])
    key = f"{kind}:{name}"
    if pin == (name in values):
        return f"「{name}」已符合要求，无需更改。"
    if pin:
        limit = 4 if kind == "tool" else 8
        if sum(state.get(f"{kind}:{n}") == "pinned" for n in values) >= limit:
            raise ValueError(f"AI 最多添加 {limit} 个{label}，请保留按需加载或先 unpin 低收益项。")
        values.append(name)
        state[key] = "pinned"
    elif state.get(key) == "pinned":
        values.remove(name)
        state.pop(key)
    else:
        raise ValueError("只能移除 AI 自己添加的常用项。")
    cfg.set(item, values, save=True)
    history = getattr(executor, "_capability_history", None)
    if history is not None and session_id:
        history.append((session_id, kind, name, None))
    return f"已将「{name}」{'加入' if pin else '移出'}{label}，新对话生效。"


def _toggle_tool(cfg, state, name, enable):
    from app.core.services.plugin_host_service import PluginHostService
    from app.plugins.managers.plugin_manager import PluginManager
    from app.tools.registry import ToolRegistry

    key = "tool:" + name
    pm = PluginManager.get_instance()
    reg = ToolRegistry.get_instance().get(name)
    if name in _DIRECT or name in pinned_names(cfg):
        raise ValueError("请保留基础工具和常驻工具。")
    if enable:
        source = state.get(key, "")
        if not source.startswith("paused:") or reg:
            raise ValueError("只能恢复由 AI 暂停的工具。")
        plugin = source.removeprefix("paused:")
    else:
        if not reg or reg.team_only or not reg.source.startswith("plugin:"):
            raise ValueError("仅可暂停已启用的普通插件工具。")
        plugin = reg.source.removeprefix("plugin:")
    if not pm.is_enabled(plugin) or not pm.is_component_enabled(plugin, "tools"):
        raise ValueError("不能更改已关闭的插件和分组。")
    if pm.is_item_enabled(plugin, "tools", name) == enable:
        raise ValueError("工具状态已改变，请重新查询。")
    host = PluginHostService.get_instance()
    pm.set_item_enabled(plugin, "tools", name, enable)
    try:
        host.on_plugin_item_toggled(plugin, "tools", name, enable)
        if ToolRegistry.get_instance().has(name) != enable:
            raise ValueError("工具注册未更新，已回退开关。")
    except Exception:
        pm.set_item_enabled(plugin, "tools", name, not enable)
        host.on_plugin_item_toggled(plugin, "tools", name, not enable)
        raise
    if enable:
        state.pop(key, None)
    else:
        state[key] = "paused:" + plugin
    return f"已{'恢复' if enable else '暂停'}工具「{name}」。"


def _read_hooks():
    from app.plugins.managers.plugin_manager import PluginManager

    path = PluginManager.get_instance().get_global_hooks_file()
    if path.is_symlink():
        raise ValueError("无法自动更新链接的钩子文件。")
    raw = path.read_bytes() if path.exists() else None
    data = json.loads(raw.decode("utf-8-sig")) if raw is not None else {"hooks": {}}
    if not isinstance(data, dict) or not isinstance(data.get("hooks", data), dict):
        raise ValueError("用户钩子配置格式异常，已保留原文件。")
    return path, raw, data


def _entries(data):
    for event, rules in data.get("hooks", data).items():
        if isinstance(rules, list):
            for rule in rules:
                for entry in rule.get("hooks", []):
                    yield event, rule, entry


def _revision(event, rule, entry):
    # 人工从文件修改过内容、开关、事件或匹配器后，助手不能覆盖这次编辑。
    blob = json.dumps([event, rule.get("matcher", ""), entry], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def _owned(state, event, rule, entry):
    key = "hook:" + str(entry.get("id", ""))
    return entry.get("type") == "prompt" and state.get(key) == _revision(event, rule, entry)


def _hook_inventory(state, name=""):
    items = []
    for event, rule, entry in _entries(_read_hooks()[2]):
        if name and entry.get("id") not in (name, "ai-" + name):
            continue
        owned = _owned(state, event, rule, entry)
        item = {
            "id": entry.get("id"),
            "event": event,
            "type": entry.get("type"),
            "enabled": entry.get("enabled", True),
            "title": str(entry.get("statusMessage") or "")[:100],
            "editable": owned,
        }
        if owned:
            item.update(matcher=rule.get("matcher", ""), body=entry.get("prompt", "")[: 1200 if name else 100])
        items.append(item)
    return items


def _check_prompt(event, rule, entry, req):
    """调用真实匹配器，只试匹配，不触发事件和执行回调。"""
    from app.core.hooks.hook_manager import HookManager, HookMatchRule

    sample = str(req.get("sample") or "")[:2048]
    context = {
        "event_name": req.get("event", event),
        "tool_name": sample,
        "message": sample if event == "UserPromptSubmit" else "",
        "state": sample or "startup",
        "reason": sample or "completed",
    }
    matches = context["event_name"] == event and HookMatchRule(matcher=rule.get("matcher")).matches(context)
    disabled = HookManager._disabled_component_keys() or ()
    allowed = "user-custom:hooks" not in disabled and f"user-custom:hooks:{entry['id']}" not in disabled
    return json.dumps({"matched": matches, "would_run": matches and allowed and entry.get("enabled", True)})


def _hook(req, name, action, state):
    from app.utils.safe_mode import is_safe_mode
    from app.widgets.cards.settings.hook_setting_card import HOOK_EVENT_ORDER

    if is_safe_mode():
        raise ValueError("安全模式下不加载或修改自定义钩子。")

    if action not in ("save", "enable", "disable", "check", "remove") or not re.fullmatch(
        r"[a-zA-Z0-9_-]{1,100}", name
    ):
        raise ValueError("钩子请提供英文短名或 ID，支持 save、enable、disable、check 和 remove。")
    path, raw, data = _read_hooks()
    entries = {}
    for item in _entries(data):
        uid = item[2].get("id")
        if uid and uid in entries:
            raise ValueError("钩子 ID 重复，已停止自动修改。")
        if uid:
            entries[uid] = item
    hook_id = name if name in entries or name.startswith("ai-") else "ai-" + name
    previous, rule, entry = entries.get(hook_id, ("", {}, {}))
    key = "hook:" + hook_id
    if not entry and key in state:
        raise ValueError("请保留用户手动移除的钩子。")
    if not entry and action != "save":
        raise ValueError("该自定义钩子不存在。")
    owned = _owned(state, previous, rule, entry)
    if action in ("check", "remove"):
        if not owned:
            raise ValueError("只能试匹配或移除 AI 自己创建且未被用户改过的提示钩子。")
        if action == "check":
            return _check_prompt(previous, rule, entry, req)
        rule["hooks"].remove(entry)
        if not rule["hooks"]:
            data.get("hooks", data)[previous].remove(rule)
        _save_hooks(path, raw, data)
        state.pop(key)
        return f"已移除提示钩子「{hook_id}」。"

    event = req.get("event", previous or "SessionStart")
    matcher = str(req.get("matcher", rule.get("matcher", "") if previous == event else "")).strip()
    if event == "Stop" and not matcher:
        matcher = "completed"
    kind = req.get("hook_type", entry.get("type", "prompt"))
    if event not in HOOK_EVENT_ORDER or kind not in ("prompt", "command", "python", "http"):
        raise ValueError("请用 list 查看事件，正常结束用 Stop。无需查文件。")
    body = str(req.get("body") or "").strip()
    if action == "save" and not body:
        raise ValueError("保存钩子必须提供正文。")
    enabled = action == "enable" if action != "save" else entry.get("enabled", True)
    if action != "save" and any(k in req for k in ("event", "matcher", "body", "hook_type")):
        raise ValueError("启停时只提供钩子名，修改内容请使用 save。")
    # 可执行内容、已有用户规则和高级匹配均带入编辑器，由用户核对后保存。
    if (
        kind != "prompt"
        or (entry and not owned)
        or event not in ("Stop", "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse")
        or (event == "Stop" and matcher != "completed")
        or (matcher and not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", matcher))
        or body.startswith(("{", "["))
    ):
        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        registry = UIPluginRegistry.get_instance()
        registry.reveal_floating_card("capability-manager")
        page = registry.get_floating_card_widget("capability-manager")
        if page is None:
            raise ValueError("无法打开钩子草稿，未修改配置。")
        draft = {"type": kind, "event": event, "matcher": matcher, "enabled": enabled}
        if action == "save":
            draft["body"] = body
        page.open_hook_draft(hook_id if entry else "", draft)
        return "已提交钩子草稿，等待用户检查并保存，尚未生效。"

    if enabled:
        active = [
            other
            for ev, r, other in _entries(data)
            if other is not entry and other.get("enabled", True) and _owned(state, ev, r, other)
        ]
        size = len(body if action == "save" else entry["prompt"])
        if len(active) >= 6 or sum(len(h["prompt"]) for h in active) + size > 2400:
            raise ValueError("AI 最多启用 6 条提示，共 2400 字。请合并或停用低收益规则。")
    if action == "save":
        if len(body) > 1200:
            raise ValueError("提示钩子最多 1200 个字符。")
        if event == "SessionStart" and matcher not in ("", "startup", "resume", "clear", "compact"):
            raise ValueError("会话开始的匹配条件仅支持 startup、resume、clear、compact 或留空。")
        if any(
            other is not entry
            and ev == event
            and (r.get("matcher") or "") == matcher
            and other.get("type") == "prompt"
            and (other.get("prompt") or other.get("command")) == body
            for ev, r, other in _entries(data)
        ):
            raise ValueError("已有相同提示钩子，请使用 list 核对现有规则。")
        if entry:
            rule["hooks"].remove(entry)
            if not rule["hooks"]:
                data.get("hooks", data)[previous].remove(rule)
        rules = data.get("hooks", data).setdefault(event, [])
        entry = {
            "id": hook_id,
            "type": "prompt",
            "prompt": body,
            "command": body,
            "add_output_to_context": True,
            "statusMessage": "AI · " + hook_id[3:],
        }
        rule = {"matcher": matcher, "hooks": [entry]}
        rules.append(rule)
    entry["enabled"] = enabled
    _save_hooks(path, raw, data)
    state[key] = _revision(event, rule, entry)
    if action == "save" and event == "Stop":
        return f"已保存全局提示钩子「{hook_id}」。Stop / completed，仅每轮正常结束时触发，可能追加一轮模型调用。当前{'已启用' if enabled else '已暂停'}。"
    return f"已{'保存' if action == 'save' else '启用' if enabled else '暂停'}提示钩子「{hook_id}」。"


def _save_hooks(path, raw, data):
    from PyQt5.QtCore import QIODevice, QSaveFile

    from app.core.infra import window_registry

    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    if (path.read_bytes() if path.exists() else None) != raw:
        raise ValueError("钩子配置已被修改，请重新读取。")
    out = QSaveFile(str(path))
    if not out.open(QIODevice.OpenModeFlag.WriteOnly) or out.write(payload) != len(payload) or not out.commit():
        raise ValueError("保存钩子失败。")
    for win in window_registry.alive_window_instances():
        manager = getattr(getattr(win, "backend", None), "hook_manager", None)
        if manager:
            manager.reload_global_hooks(str(path))
