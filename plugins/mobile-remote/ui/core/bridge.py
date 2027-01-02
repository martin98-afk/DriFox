# -*- coding: utf-8 -*-
"""宿主能力桥接层。

只经能力池（``caps_for``）访问宿主，不 import 任何 ``app.core`` / ``app.widgets``。
会话读写经设置组件的 Qt 调度器在宿主主线程执行。

实测约束（打包版宿主 v0.7.11，2026-12-08）：
- 后台线程 ``caps_for(cap_id, surface="ui")`` 全部可取，无需 ctx。
- ``conversation.activity`` 回调在 MainThread，回调内禁止阻塞。
- ``stream.subscribe`` 能绑定 backend 信号但收不到回调，事件源以 activity 为准。
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any, Dict, List

PLUGIN_NAME = "mobile-remote"

# 会话快照默认只带最后 N 条消息，避免长会话把手机端拖死
DEFAULT_TAIL = 60


def _cap(cap_id: str) -> Any:
    """取能力对象；未声明、未注册或解析失败一律返回 None。

    不做缓存：``caps_for`` 每次重新解析宿主窗口，窗口重建后不会拿到过期引用。
    """
    try:
        from drifox_zero.sdk import caps_for

        return caps_for(cap_id, plugin=PLUGIN_NAME, surface="ui")
    except Exception:  # noqa: BLE001
        return None


# ──────────────────── 窗口与会话 ────────────────────


def windows() -> List[Dict[str, Any]]:
    """按会话合并当前视图与各客户端的打开列表。活动表只提供状态，不能用来猜归属。"""
    act = _cap("conversation.activity")
    if not act:
        return []
    try:
        foreground = act["sessions"]() or []
        active = (act["states"]() or {}) if callable(act.get("states")) else {}
    except Exception:
        return []
    rows = {}
    lister = _cap("session.list")
    for front in foreground:
        wid = str(front.get("window_id") or "")
        current = str(front.get("session_id") or "")
        if not wid or not current or front.get("initializing"):
            continue
        try:
            sessions = lister(window_id=wid, metadata_only=True) if callable(lister) else []
        except TypeError:
            sessions = lister() if len(foreground) == 1 else []
        except Exception:
            sessions = []
        for item in [front, *(sessions or [])]:
            sid = str(item.get("session_id") or "")
            if not sid or (sid in rows and rows[sid]["window_id"] != wid):
                continue
            if sid != current and item.get("empty") and sid not in active and not item.get("project"):
                continue
            view = front if sid == current else {}
            row = {
                "window_id": wid,
                "session_id": sid,
                "title": str(view.get("title") or item.get("title") or "未命名会话"),
                "state": str(active.get(sid) or view.get("state") or "idle"),
                "question_id": str(view.get("question_id") or ""),
                "permission_id": str(view.get("permission_id") or ""),
            }
            if sid == current:
                row["desktop"] = True
            if item.get("thread"):
                row["thread"] = True
            if "config_id" in item:
                row.update({key: str(item.get(key) or "") for key in ("config_id", "model", "project")})
            rows[sid] = row
    return list(rows.values())


def current_window() -> Dict[str, str]:
    """只取窗口、会话与项目标识，宿主对象留在能力池内。"""
    cur = _cap("window.current")
    try:
        snap = cur() if cur else None
    except Exception:  # noqa: BLE001
        snap = None
    if isinstance(snap, dict):
        return {key: str(snap.get(key) or "") for key in ("window_id", "session_id", "project")}
    return {}


def active_window_id() -> str:
    return current_window().get("window_id", "")


def _runtime(window_id, session_id, *, include_text=True):
    read = _cap("session.read")
    if not read:
        return {}
    try:
        if include_text:
            state = read(window_id, session_id, runtime_only=True)
        else:
            try:
                state = read(window_id, session_id, runtime_only=True, runtime_text=False)
            except TypeError:
                state = read(window_id, session_id, runtime_only=True)
        return state if state and state.get("session_id") == session_id else {}
    except Exception:
        return {}


def _live_part(sid, state):
    return str(state.get("request_id") or sid), str(state.get("text") or ""), int(state.get("pending_chars") or 0)


def runtime_states(rows, chosen):
    """核对运行轮次和挂起类型，复用所选会话的同期正文。"""
    stream = None
    for row in rows:
        sid = row["session_id"]
        if sid != chosen and row.get("state") in ("", "idle") and not (row["permission_id"] or row["question_id"]):
            continue
        snap = _runtime(row["window_id"], sid, include_text=sid == chosen)
        if not snap:
            continue
        pending = snap.get("pending") or {}
        kind = pending.get("type")
        cid = str(pending.get("call_id") or "")
        if snap.get("queued"):
            row["queued"] = snap["queued"]
        if snap.get("running"):
            row["request_id"] = str(snap.get("request_id") or "")
            if sid == chosen and _cap("stream.subscribe"):
                stream = _live_part(sid, snap)
            if row.get("state") not in ("thinking", "tool_running", "question"):
                row["state"] = "streaming"
        if cid and kind in ("permission_requested", "question_requested"):
            row["state"] = "question"
            row["permission_id"] = cid if kind == "permission_requested" else ""
            row["question_id"] = cid if kind == "question_requested" else ""
    return stream


def live_text(session_ids):
    """采样各会话正文，绝不改变桌面绑定。"""
    if not _cap("stream.subscribe"):
        return {}
    output = {}
    scopes = session_ids if isinstance(session_ids, dict) else {}
    for sid in session_ids:
        state = _runtime(scopes.get(sid, ""), sid)
        if state.get("running"):
            output[sid] = _live_part(sid, state)
    return output


def history_projects(session_ids: set[str]) -> Dict[str, str]:
    """为未聚焦的窗口查已保存会话的项目，只读取历史索引。"""
    hist = _cap("session.history")
    try:
        if hist and hist.get("project_map"):
            return hist["project_map"](list(session_ids))
        rows = hist["list"](None) if hist else []
        return {
            r["session_id"]: str(r.get("project") or "")
            for r in rows
            if isinstance(r, dict) and r.get("session_id") in session_ids
        }
    except Exception:  # noqa: BLE001
        return {}


_HOOK_BLOCK = re.compile(r"<system-reminder>\s*<([a-z0-9-]+-hook)>.*?</\1>\s*</system-reminder>", re.DOTALL)


def _visible_message(message: Any) -> bool:
    """与桌面一致，独立用户轮次和普通任务邮件保留，内部 hook 通知隐藏。"""
    if not isinstance(message, dict):
        return True
    if message.get("role") == "user" and isinstance(message.get("_turn_id"), str) and message["_turn_id"]:
        return True
    event = message.get("_hook_event")
    if event == "MobileSteer" and message.get("role") == "user":
        return True
    if event and event != "TeamMail":
        return False
    content = message.get("content")
    if isinstance(content, list):
        texts = (b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text")
    else:
        texts = (content,)
    for text in texts:
        if isinstance(text, str) and "<" in text:
            if "<team-mail-hook>" in text.lower() or (not event and _HOOK_BLOCK.search(text)):
                return False
    return True


def compact_chat_snapshot(window_id, session_id, tail=DEFAULT_TAIL, before=None, known_version=""):
    """New host: one compact, owned-session RPC; None means legacy fallback."""
    read = _cap("session.read")
    if not read or not session_id or not tail:
        return None
    try:
        result = read(window_id, session_id, chat_tail=tail, chat_before=before, chat_version=known_version)
    except Exception:
        return None
    if isinstance(result, dict) and result.get("chat_page") is True and result.get("session_id") == session_id:
        return result
    return None


def snapshot(
    window_id: str = "", tail: int = DEFAULT_TAIL, before: int | None = None, session_id: str = "", chat: bool = False
) -> Dict[str, Any]:
    """会话快照：消息列表按 tail 截断，保留 total/offset 供前端对齐。

    单窗口并发会话下按 session_id 定向读目标会话（含后台会话）；session_id 为空时
    读窗口当前会话。``session.read`` 定向失败时回退 ``session.history`` 持久化记录。
    """
    if chat and session_id and tail:
        page = compact_chat_snapshot(window_id, session_id, tail=tail, before=before)
        if page is not None:
            return page
    empty = {"session_id": "", "name": "", "total": 0, "offset": 0, "messages": []}
    read = _cap("session.read")
    snap: Any = None
    if read:
        try:
            if session_id:
                try:
                    snap = read(window_id, session_id) if window_id else read("", session_id)
                except TypeError:
                    snap = read(window_id) if window_id else read()
            else:
                snap = read(window_id) if window_id else read()
        except Exception:  # noqa: BLE001
            snap = None
    if session_id and isinstance(snap, dict) and snap.get("session_id") != session_id:
        snap = None
    if not isinstance(snap, dict) or not str(snap.get("session_id") or ""):
        fallback = _snapshot_from_history(session_id or _window_session_id(window_id))
        if fallback:
            snap = fallback
    if not isinstance(snap, dict):
        return empty

    raw = [m for m in (snap.get("messages") or []) if _visible_message(m)]
    if chat:
        # 正文独立分页。连续工具调用不消耗阅读页，也不把大段参数或输出传给手机。
        raw = [
            m
            for m in raw
            if isinstance(m, dict)
            and (m.get("role") == "user" or (m.get("role") == "assistant" and _chat_text(m.get("content")).strip()))
        ]
    total = len(raw)
    limit = tail if tail and tail > 0 else total
    end = total if before is None else min(total, max(0, before))
    offset = max(0, end - limit)
    sliced = raw[offset:end]
    return {
        "session_id": str(snap.get("session_id") or ""),
        "name": str(snap.get("name") or ""),
        "project": str(snap.get("project") or ""),
        "total": total,
        "offset": offset,
        "messages": [
            _chat_message(m, offset + i) if chat else _normalize_message(m, offset + i) for i, m in enumerate(sliced)
        ],
    }


def message_version(window_id: str, session_id: str) -> str:
    read = _cap("session.read")
    if not read:
        return ""
    try:
        meta = read(window_id, session_id, version_only=True)
    except Exception:  # Older hosts lack the fast probe.
        return ""
    if isinstance(meta, dict) and meta.get("session_id") == session_id:
        return str(meta.get("message_version") or "")
    return ""


def session_effort(window_id: str, session_id: str, effort=None, provider="", model="") -> dict:
    setter = _cap("model.set")
    if not setter:
        return {"ok": False, "error": "电脑端不支持会话思考强度"}
    try:
        result = setter(
            window_id=window_id, session_id=session_id, effort_only=True, effort=effort,
            config_id=provider, model=model,
        )
    except TypeError:
        result = None
    if not isinstance(result, dict) or (result.get("ok") and "effort" not in result):
        return {"ok": False, "error": "请更新并重启电脑端以调整思考强度"}
    return result


def _window_session_id(window_id: str) -> str:
    for row in windows():
        if row["window_id"] == window_id:
            return row["session_id"]
    return ""


def _snapshot_from_history(session_id: str) -> Dict[str, Any]:
    """按会话 id 读持久化记录（``session.read`` 定向失败时的回退）。"""
    if not session_id:
        return {}
    hist = _cap("session.history")
    if not hist:
        return {}
    try:
        record = hist["session"](session_id)
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(record, dict):
        return {}
    return {
        "session_id": session_id,
        "name": str(record.get("title") or record.get("name") or ""),
        "project": str(record.get("project") or ""),
        "messages": list(record.get("messages") or []),
    }


def model_choices(window_id: str, session_id: str, provider: str, catalog: bool = False) -> Dict[str, Any]:
    """可选模型来自宿主目录，当前选择来自目标会话。"""
    row = next((r for r in windows() if r["window_id"] == window_id and r["session_id"] == session_id), None)
    if not row:
        return {"ok": False, "error": "该会话已关闭，请重新选择"}
    directory_fn = _cap("model.directory")
    providers_fn = _cap("provider.list")
    models_fn = _cap("model.enumerate")
    if (not directory_fn and (not providers_fn or not models_fn)) or not _cap("model.set"):
        return {"ok": False, "error": "宿主未提供模型切换能力，请在桌面会话中选择模型"}
    directory = directory_fn(provider, catalog=True, names_only=True) if directory_fn else None
    rows = [p for p in (directory["providers"] if directory is not None else providers_fn())
            if p.get("id") and p.get("capability_type", "chat") == "chat"]
    providers = [{"id": p["id"], "label": p.get("display_name") or p["id"]} for p in rows]
    active = current_window().get("session_id") == session_id
    ids = {p["id"] for p in rows}
    current = row.get("config_id")
    if current not in ids:
        current = next((p["id"] for p in rows if active and p.get("is_current")), "")
    if provider and not any(p["id"] == provider for p in rows):
        return {"ok": False, "error": "服务商已不可用，请重新打开模型选择器"}
    selected = provider or current or (providers[0]["id"] if providers else "")
    def model_rows(cid):
        return directory["catalog"].get(cid, []) if directory is not None else models_fn(cid)

    if catalog:
        for item in providers:
            item["models"] = list(dict.fromkeys(m["name"] for m in model_rows(item["id"]) if m.get("name")))
    models = model_rows(selected) if selected else []
    return {
        "ok": True,
        "providers": providers,
        "provider": selected,
        "models": [m["name"] for m in models if m.get("name")],
        "session_model": "config_id" in row,
        "current": (
            row.get("model")
            or next((m["name"] for m in models if active and m.get("name") and m.get("is_current")), "")
        )
        if current == selected
        else "",
    }


def change_model(window_id: str, session_id: str, provider: str, model: str) -> Dict[str, Any]:
    choices = model_choices(window_id, session_id, provider)
    if not choices["ok"]:
        return choices
    if not provider or model not in choices["models"]:
        return {"ok": False, "error": "请选择该服务商下可用的聊天模型"}
    target = {"session_id": session_id} if choices["session_model"] else {}
    if not target and _window_session_id(window_id) != session_id:
        return {"ok": False, "error": "请更新桌面端以支持后台会话切换模型"}
    result = _cap("model.set")(model=model, config_id=provider, window_id=window_id, **target)
    if not result or not result.get("ok"):
        reason = (result or {}).get("error")
        message = {
            "window_not_found": "电脑端仍在使用旧窗口接口，请重启更新后的 DriFox",
            "session_not_found": "此会话已关闭，请从历史中重新打开",
            "not_found": "模型或服务商已变更，请刷新列表后重新选择",
        }.get(reason, "电脑没有接受这次模型切换，请重新选择")
        return {"ok": False, "error": message}
    if result.get("config_id", provider) != provider or result.get("model") != model:
        return {"ok": False, "error": "电脑返回的模型与所选模型不一致，请刷新列表"}
    return {"ok": True, "model": model, "provider": provider}


def project_folder(name: str = "") -> str:
    """只借项目映射定位相对路径，是否共享由文件服务单独判断。"""
    project = _cap("project.read")
    if not project:
        return ""
    name = name or project["current"]()
    if name and project.get("directory"):
        return str((project["directory"]([name]) or {}).get(name, {}).get("root_dir") or "")
    return str((project["root_dirs"]([name]) or {}).get(name) or "") if name else ""


def session_project_folder(window_id: str, session_id: str) -> str:
    """Resolve only the actual host-owned session's configured project."""
    if not window_id or not session_id:
        return ""
    row = next((r for r in windows() if r["window_id"] == window_id and r["session_id"] == session_id), None)
    if not row:
        return ""
    name = row.get("project")
    if not name:
        current = current_window()
        if current.get("window_id") == window_id and current.get("session_id") == session_id:
            name = current.get("project")
    # Never use a historical project label as a file authorization source.
    # No fallback to the desktop current project for an unbound conversation.
    return project_folder(name) if name else ""


def projects() -> List[str]:
    hist = _cap("session.history")
    return list(hist["projects"]()) if hist and hist.get("projects") else []


def _sidebar_value(name: str):
    service = _cap("service.history-manager:history")
    if callable(service):
        try:
            return service(name)
        except AttributeError:  # 旧版历史插件没有公开远程投影
            pass
    return None


def sidebar_script() -> str:
    return _sidebar_value("sidebar_script") or ""


def sidebar_data() -> dict:
    data = _sidebar_value("sidebar_data")
    if data is not None:
        return data
    # 精简布局可能没有挂载侧栏；仍从全局索引读取，禁止改动桌面或创建窗口。
    history = _cap("session.history")
    if not history:
        raise RuntimeError("桌面历史服务尚未就绪")
    rows = []
    for record in history["list"](None) or []:
        sid = record.get("session_id")
        if sid:
            rows.append(
                {
                    "id": sid,
                    "session_id": sid,
                    "title": record.get("title") or "未命名会话",
                    "project": record.get("project") or "默认项目",
                    "pinned": bool(record.get("pinned")),
                }
            )
    return {"rows": rows, "projects": sorted(set(projects()) | {r["project"] for r in rows}), "preferences": {}}


def focus_session(window_id: str, session_id: str) -> bool:
    """只响应用户明确的“在电脑上打开”，普通切换永不抢焦点。"""
    focus = _cap("session.focus")
    return bool(
        focus
        and any(row["window_id"] == window_id and row["session_id"] == session_id for row in windows())
        and focus(window_id, session_id)
    )


def history_page(project: str, search: str, offset: int) -> Dict[str, Any]:
    """按项目和标题筛选元数据，再分页；保留宿主的最近使用顺序。"""
    hist = _cap("session.history")
    if not hist:
        raise RuntimeError("桌面历史服务尚未就绪")
    if hist.get("page"):
        return hist["page"](project=project, search=search, offset=offset, limit=30)
    rows = hist["list"](project or None) or []
    search = search.strip().casefold()
    rows = [
        r
        for r in rows
        if isinstance(r, dict)
        and r.get("session_id")
        and search in str(r.get("title") or r.get("name") or "").casefold()
    ]
    page = rows[offset : offset + 30]
    out: List[Dict[str, Any]] = []
    for row in page:
        out.append(
            {
                "session_id": str(row.get("session_id") or ""),
                "title": str(row.get("title") or row.get("name") or ""),
                "updated_at": row.get("updated_at") or row.get("last_time") or row.get("timestamp") or "",
                "project": str(row.get("project") or ""),
            }
        )
    return {"sessions": out, "more": offset + len(page) < len(rows)}


# ──────────────────── 对话动作 ────────────────────


def send(window_id: str, session_id: str, text: str, attachments: List[str] | None = None) -> bool:
    """发消息驱动一轮对话。必须带 window_id + expected_session_id 定向。"""
    fn = _cap("session.send")
    if not fn or not (str(text or "").strip() or attachments):
        return False
    try:
        return bool(
            fn(
                text,
                mode="queue",
                direct_background=True,
                window_id=window_id,
                expected_session_id=session_id,
                **({"attachments": attachments} if attachments else {}),
            )
        )
    except Exception:  # noqa: BLE001
        return False


def steer(window_id: str, session_id: str, text: str, request_id: str = "") -> bool:
    """只投递给仍在处理的指定会话，不降级到当前窗口或自动开启下一轮。"""
    send_fn = _cap("session.send")
    if not send_fn or not text.strip():
        return False
    row = next((r for r in windows() if r["window_id"] == window_id and r["session_id"] == session_id), None)
    if not row:
        return False
    runtime_states([row], session_id)
    if not row.get("request_id") or (request_id and row["request_id"] != request_id):
        return False
    if row["state"] not in ("streaming", "thinking", "tool_running"):
        return False
    if row["permission_id"] or row["question_id"]:
        return False
    try:
        return bool(
            send_fn(
                text,
                mode="hook",
                hook_event="MobileSteer",
                event_id="mobile-" + uuid.uuid4().hex,
                request_id=row.get("request_id") or "",
                window_id=window_id,
                expected_session_id=session_id,
            )
        )
    except Exception:
        return False


def interrupt(window_id: str, session_id: str, request_id: str = "") -> bool:
    """停止当前流式输出。"""
    fn = _cap("session.interrupt")
    if not fn:
        return False
    try:
        target = {"request_id": request_id} if request_id else {}
        return bool(fn(window_id=window_id, expected_session_id=session_id, **target))
    except Exception:  # noqa: BLE001
        return False




def start_session(window_id: str, session_id: str, text: str, project: str = "", attachments=None, provider: str = "", model: str = "") -> dict:
    """首条消息与独立后台会话一并提交，不回退到先建空会话的旧宿主。"""
    if not (text.strip() or attachments):
        return {"ok": False, "error": "请先输入消息或添加附件"}
    start = (_cap("session.thread") or {}).get("start")
    if not start:
        return {"ok": False, "error": "电脑端未加载新版后台会话能力，请重启更新后的 DriFox"}
    if project and project not in projects():
        return {"ok": False, "error": "项目已不可用，请重新选择"}
    if not any(r["session_id"] == session_id and r["window_id"] == window_id for r in windows()):
        return {"ok": False, "error": "来源窗口或会话已切换，草稿已保留"}
    selection = {}
    if provider or model:
        choices = model_choices(window_id, session_id, provider)
        if not choices.get("ok"):
            return choices
        if not provider or not model or model not in choices.get("models", []):
            return {"ok": False, "error": "请选择该服务商下可用的聊天模型"}
        selection = {"provider": provider, "model": model}
    try:
        created = start(window_id, source_id=session_id, project=project, text=text, attachments=attachments, **selection)
    except TypeError:
        if selection:
            return {"ok": False, "error": "请更新并重启电脑端以支持新会话选模"}
        raise
    return {**created, "ok": bool(created.get("session_id"))}



def user_message_action(window_id, session_id, action, index, version):
    change = _cap("session.message_action")
    if not change:
        return {"ok": False, "error": "请更新并重启电脑端以支持用户消息操作"}
    if not any(r["session_id"] == session_id and r["window_id"] == window_id for r in windows()):
        return {"ok": False, "error": "会话已切换，请刷新"}
    try:
        result = change(window_id, session_id, action, index, version)
    except Exception:  # capability revoked or worker restarted
        return {"ok": False, "error": "电脑端未确认消息操作，请刷新后重试"}
    return result if isinstance(result, dict) else {"ok": False, "error": "未收到消息操作确认"}


def select_session(window_id: str, session_id: str) -> bool:
    """只读打开已有会话或从历史恢复后台 runner，绝不聚焦桌面。"""
    if any(row["session_id"] == session_id for row in windows()):
        return True
    threads = _cap("session.thread")
    return bool(threads and threads["open"](window_id, session_id=session_id))


# ──────────────────── 授权与提问卡 ────────────────────


def _interaction(window_id, session_id, request_id, call_id, *, decision="", text=""):
    """当前宿主直接使用会话协议。旧宿主保留原生卡片路径。"""
    control = _cap("session.interaction")
    if not control:
        return None
    try:
        result = control(
            "respond" if decision else "pending",
            window_id=window_id,
            session_id=session_id,
            request_id=request_id,
            call_id=call_id,
            decision=decision,
            text=text,
        )
        # 仅当宿主明确接管审核时，检查是否已有人工回退卡。
        if result and result.get("handled_by") == "host":
            return None
        return result or {}
    except Exception:  # noqa: BLE001
        return {}


def permission_snapshot(window_id: str, session_id: str, call_id: str, request_id: str = "") -> Dict[str, Any]:
    card = _interaction(window_id, session_id, request_id, call_id)
    if card is not None:
        if card.get("handled_by") == "review":
            return {"reviewing": True}
        return card if card.get("type") == "permission_requested" else {}
    ctrl = _cap("permission.control")
    if not ctrl or not call_id:
        return {}
    try:
        return dict(ctrl["snapshot"](window_id, session_id, call_id) or {})
    except Exception:  # noqa: BLE001
        return {}


def _pending_matches(window_id, session_id, call_id, field, request_id):
    """在 Qt 线程提交前再次核对目标，过期按钮不操作后续请求。"""
    if not call_id:
        return False
    row = next((r for r in windows() if r["window_id"] == window_id and r["session_id"] == session_id), None)
    if not row:
        return False
    runtime_states([row], session_id)
    if request_id and request_id != row.get("request_id"):
        return False
    if field == "question_id" and not row[field]:
        row[field] = question_snapshot(window_id, session_id).get("tool_call_id")
    return row[field] == call_id


def permission_answer(window_id: str, session_id: str, call_id: str, decision: str, request_id: str = "") -> bool:
    """代用户提交工具授权决定（allow / deny）。"""
    if decision not in ("allow", "deny"):
        return False
    result = _interaction(window_id, session_id, request_id, call_id, decision=decision)
    if result is not None:
        return bool(result.get("accepted"))
    ctrl = _cap("permission.control")
    if not ctrl:
        return False
    try:
        if not _pending_matches(window_id, session_id, call_id, "permission_id", request_id):
            return False
        if not ctrl["snapshot"](window_id, session_id, call_id):
            return False
        return bool(ctrl["answer"](window_id, session_id, call_id, decision))
    except Exception:  # noqa: BLE001
        return False


def question_snapshot(window_id: str = "", session_id: str = "") -> Dict[str, Any]:
    card = _interaction(window_id, session_id, "", "")
    if card is not None:
        return card if card.get("type") == "question_requested" else {}
    ctrl = _cap("question.control")
    if not ctrl:
        return {}
    try:
        return dict(ctrl["snapshot"](window_id, session_id) or {})
    except Exception:  # noqa: BLE001
        return {}


def question_answer(window_id: str, session_id: str, call_id: str, text: str, request_id: str = "") -> bool:
    """代用户回答提问卡。"""
    result = _interaction(window_id, session_id, request_id, call_id, decision="answer", text=text)
    if result is not None:
        return bool(result.get("accepted"))
    ctrl = _cap("question.control")
    if not ctrl:
        return False
    try:
        if not _pending_matches(window_id, session_id, call_id, "question_id", request_id):
            return False
        snapshot = ctrl["snapshot"](window_id, session_id) or {}
        if not snapshot or str(snapshot.get("tool_call_id") or snapshot.get("call_id") or call_id) != call_id:
            return False
        return bool(ctrl["answer"](str(text or ""), window_id=window_id, session_id=session_id, call_id=call_id))
    except Exception:  # noqa: BLE001
        return False


# ──────────────────── 事件订阅 ────────────────────


def subscribe_activity(callback):
    """订阅跨窗口对话活动。回调在 MainThread，禁止阻塞。"""
    act = _cap("conversation.activity")
    if not act:
        return False
    try:
        return act["subscribe"](callback)
    except Exception:  # noqa: BLE001
        return False


def subscribe_states(callback):
    act = _cap("conversation.activity")
    try:
        return act["subscribe_states"](callback) if act else False
    except Exception:
        return False


def activity_snapshot(limit: int = 20) -> List[Dict[str, Any]]:
    act = _cap("conversation.activity")
    if not act:
        return []
    try:
        return list(act["snapshot"](limit) or [])
    except Exception:  # noqa: BLE001
        return []


# ──────────────────── 消息规范化 ────────────────────


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text") or block.get("content") or ""
                if isinstance(text, str) and text:
                    parts.append(text)
        return "\n".join(parts)
    if isinstance(content, dict):
        text = content.get("text") or content.get("content")
        return text if isinstance(text, str) else str(content)
    return str(content)


def _tool_calls(message: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = message.get("tool_calls")
    if not raw:
        params = message.get("params")
        if isinstance(params, dict):
            raw = params.get("tool_calls")
    out: List[Dict[str, Any]] = []
    for call in raw or []:
        if not isinstance(call, dict):
            continue
        fn = call.get("function") if isinstance(call.get("function"), dict) else {}
        args = fn.get("arguments") or call.get("arguments") or ""
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False, default=str)
        out.append(
            {
                "id": str(call.get("id") or ""),
                "name": str(fn.get("name") or call.get("name") or ""),
                "arguments": args[:2000],
                "truncated": len(args) > 2000,
            }
        )
    return out


def _chat_text(content):
    """混合内容中只读正文块，跳过推理、工具结果及内嵌媒体。"""
    if isinstance(content, str):
        return content
    blocks = content if isinstance(content, list) else [content]
    parts = []
    for block in blocks:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") in (None, "text", "input_text", "output_text"):
            value = block.get("text") or block.get("content")
            if isinstance(value, str):
                parts.append(value)
    return "\n".join(parts)


def _chat_message(message, index):
    text = _chat_text(message.get("content"))
    if message["role"] == "user":
        paths = message.get("_input_attachments") or message.get("_image_attachments") or []
        if paths:
            names = [str(path).replace("\\", "/").rsplit("/", 1)[-1] for path in paths]
            text = str(message.get("_raw_input_text", text) or "")
            text = "\n".join(filter(None, [text, "附件 · " + "、".join(names)]))
        if not text.strip():
            text = "附件消息"
    return {"role": message["role"], "content": text, "index": index}


def _normalize_message(message: Any, index: int) -> Dict[str, Any]:
    if not isinstance(message, dict):
        return {"index": index, "role": "unknown", "content": str(message)[:4000]}
    return {
        "index": index,
        "role": str(message.get("role") or ""),
        "content": _content_to_text(message.get("content")),
        "name": str(message.get("name") or ""),
        "tool_call_id": str(message.get("tool_call_id") or ""),
        "tool_calls": _tool_calls(message),
        "ts_ms": message.get("ts_ms") or message.get("timestamp") or 0,
    }
