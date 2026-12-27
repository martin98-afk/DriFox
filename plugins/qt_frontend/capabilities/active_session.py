"""只借用当前窗口的会话。切换、卸载或撤权不接管后端生命周期。"""

from PyQt5.QtCore import QThread
from PyQt5.QtWidgets import QApplication, QFileDialog

from drifox_zero.capabilities.providers._subscriptions import listen


def active_session(host, ctx):
    from .ui_core import _window_active

    resolve = _window_active(host)

    def invoke(
        action, *, session_id="", callback=None, text=None, expected=None, request_id="", with_attachments=False
    ):
        app = QApplication.instance()
        if app is None or app.thread() is not QThread.currentThread():
            raise RuntimeError("session.active 只在 Qt 主线程使用")
        win = resolve()
        sid = getattr(win, "_current_session_id", "")
        if win is None or not sid or getattr(win, "_is_destroyed", False) or (action != "open" and session_id != sid):
            raise PermissionError("活动会话已变化，请重新打开")
        backend = win.backend
        if backend.selected_session_id != sid:
            raise PermissionError("正在切换会话")
        if action == "attention":
            return bool(getattr(win, "_pending_permission_id", None) or getattr(win, "_question_tool_call_id", None))
        if action in ("state", "open"):
            return dict(
                backend.active_view(sid),
                model_name=win._current_model_name,
                draft=win.input_area.toPlainText(),
                attachments=len(win._attachments),
            )
        if action == "events":
            if not callable(callback):
                raise TypeError("需要可调用的事件接收函数")

            def connect(deliver):
                def notice(source, event):
                    if source == sid and resolve() is win and win._current_session_id == sid:
                        # 原始事件可能带有内部对象，只发送重新读取快照所需的标识。
                        deliver({"session_id": sid, "type": event.get("type"), "seq": event.get("seq")})

                signal = backend.ui_session_event
                connection = signal.connect(notice)

                def disconnect():
                    try:
                        signal.disconnect(connection)
                    except TypeError, RuntimeError:
                        pass

                return disconnect

            return listen(ctx, "session.active", callback, connect)
        if action == "stop":
            snap = backend.session_snapshot(sid)
            if not request_id or request_id != snap.get("request_id") or not snap.get("running"):
                return {"accepted": False}
            win._on_stop_clicked()
            return {"accepted": True}
        if action not in {"draft", "send"} or not isinstance(text, str):
            raise ValueError("需要有效操作和正文")
        if action == "draft":
            if expected != win.input_area.toPlainText():
                raise ValueError("原草稿已变化，请重新读取")
            win.input_area.setPlainText(text)
            return {"accepted": True}
        if not text.strip() or text.lstrip().startswith("/"):
            raise ValueError("仅支持普通聊天正文")
        if win._is_streaming or win._deferred_send_pending or backend.session_removal_busy(sid):
            raise BlockingIOError("会话正在生成或保存")
        paths = []
        if with_attachments:
            paths, _ = QFileDialog.getOpenFileNames(win, "选择要随本条消息发送的附件")
            if not paths:
                return {"accepted": False}
            # 模态事件循环中可能切换会话或收到其他请求。
            if (
                resolve() is not win
                or win._is_destroyed
                or win._current_session_id != sid
                or win.backend is not backend
                or backend.selected_session_id != sid
            ):
                raise PermissionError("活动会话已切换，未发送附件")
            if win._is_streaming or win._deferred_send_pending or backend.session_removal_busy(sid):
                raise BlockingIOError("会话正在生成或保存")
        # 复用桌面发送链，保留原输入、附件和授权交互，不在隐藏的输入区模拟按键。
        token = getattr(win, "_reply_token", None)
        win._on_send_clicked(user_text=text, preserve_input=True, attachment_paths=paths)
        return {"accepted": win._current_session_id == sid and getattr(win, "_reply_token", None) is not token}

    return invoke


def decision_payload(request):
    """以调用参数生成待确认的差异。无磁盘读取，与最终执行结果分开。"""
    from difflib import unified_diff
    import json

    data = dict(request)
    args = data.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return data
        data["arguments"] = args
    if not isinstance(args, dict) or data.get("type") != "permission_requested":
        return data
    edits = args.get("edits", [args])
    if not isinstance(edits, list) or len(edits) > 100:
        return data
    preview = []
    remaining = 30000
    for edit in edits:
        if not isinstance(edit, dict):
            return data
        old = edit.get("oldString", edit.get("old_string", edit.get("oldText")))
        new = edit.get("newString", edit.get("new_string", edit.get("newText")))
        if not isinstance(old, str) or not isinstance(new, str):
            continue
        remaining -= len(old) + len(new)
        if remaining < 0:
            return data
        if old != new:
            before, after = old.splitlines(), new.splitlines()
            if before == after:
                preview.extend(
                    [
                        "-" + old.replace("\r", "\\r").replace("\n", "\\n"),
                        "+" + new.replace("\r", "\\r").replace("\n", "\\n"),
                    ]
                )
            else:
                preview.extend(list(unified_diff(before, after, lineterm=""))[2:])
    if preview:
        data["proposal"] = "\n".join(preview)
    return data


def manual_request(owner, sid):
    if not owner or not (
        getattr(owner, "_manual_permission_id", None) or getattr(owner, "_question_tool_call_id", None)
    ):
        return None
    snap = owner.backend.session_snapshot(sid)
    pending = snap.get("pending") or {}
    rid = snap.get("request_id")
    cid = pending.get("call_id")
    kind = pending.get("type")
    if not rid or not cid:
        return None
    if kind == "permission_requested":
        if (
            getattr(owner, "_manual_permission_id", None) != cid
            or getattr(owner, "_pending_permission_id", None) != cid
        ):
            return None
        tool = getattr(owner, "_pending_permission_tool", None) or {}
        pending = dict(
            pending, workdir=tool.get("workdir", ""), arguments=tool.get("arguments", pending.get("arguments", {}))
        )
    elif kind != "question_requested" or getattr(owner, "_question_tool_call_id", None) != cid:
        return None
    return dict(pending, session_id=sid, request_id=rid)


def session_approval(host, ctx):
    from .ui_core import _window_active

    resolve = _window_active(host)

    def invoke(action, *, session_id, request_id="", call_id="", decision="", text=""):
        app = QApplication.instance()
        if app is None or app.thread() is not QThread.currentThread():
            raise RuntimeError("审批只在 Qt 主线程使用")
        owner = resolve()
        if (
            not session_id
            or owner is None
            or getattr(owner, "_is_destroyed", False)
            or owner._current_session_id != session_id
            or owner.backend.selected_session_id != session_id
        ):
            raise PermissionError("活动会话已切换")
        pending = manual_request(owner, session_id)
        if action == "pending":
            return decision_payload(pending) if pending else None
        if action != "respond" or not isinstance(text, str):
            raise ValueError("无效的审批响应")
        if not pending or pending["call_id"] != call_id or pending["request_id"] != request_id:
            return {"accepted": False}
        if pending["type"] == "permission_requested" and decision in ("allow", "deny"):
            owner._on_permission_decided(decision, "", text if decision == "deny" else "")
        elif pending["type"] == "question_requested" and decision == "answer":
            return {"accepted": bool(owner.question_control_answer(text, session_id))}
        else:
            raise ValueError("决定与请求不匹配")
        return {"accepted": True}

    return invoke
