"""Qt 桌面前端在窗口上下文中的能力。"""

from __future__ import annotations

import threading
from typing import Any

from loguru import logger

from ..dependencies import info_bar_guard
from ..session_client import session_ids
from .mounts import mount, owns_entry


def _resolve_tab_window():
    """延迟解析 TabManagerWindow 单例（测试可 monkeypatch 本函数）。"""
    try:
        from ..widgets.tab_manager_window import TabManagerWindow

        return TabManagerWindow.get_instance()
    except Exception:
        return None


def _resolve_window_by_id(window_id: str) -> Any:
    """按 _window_id 找存活聊天窗口（找不到返回 None）。

    与 window.list 同源（遍历 TabManagerWindow._windows），供 window_id
    定向能力解析目标窗口。空 id 返回 None（调用方自行回退宿主窗口）。
    """
    wid = str(window_id or "").strip()
    if not wid:
        return None
    tm = _resolve_tab_window()
    if tm is None:
        return None
    for win in getattr(tm, "_windows", None) or []:
        if str(getattr(win, "_window_id", "") or "") == wid:
            return win
    return None


class _StreamSubscription(list[str]):
    """兼容已绑定名称列表，并允许单独断开这一批连接。"""

    def __init__(self):
        super().__init__()
        self._connections = []
        self._dispose = None

    def close(self):
        dispose = self._dispose
        if dispose is not None:
            dispose()

    def _disconnect(self):
        self._dispose = None
        connections, self._connections = self._connections, []
        for signal, slot in reversed(connections):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                # Qt 在任一端销毁时自动断连，此时再次关闭订阅是正常的幂等清理。
                continue
            except Exception as exc:
                logger.debug(f"[Capability] 退订对话流事件时连接已失效: {exc}")

    def bind(self, backend, pairs, ctx, cap_id):
        from PyQt5.QtCore import QMetaObject

        from drifox_zero.capabilities.injection import BoundResource

        try:
            for name, cb in pairs:
                signal = getattr(backend, name, None)
                if not hasattr(signal, "connect") or cb is None:
                    logger.warning(f"[Capability] backend 无可用信号 {name}，跳过订阅")
                    continue
                connection = signal.connect(cb)
                # 精确移除本次连接。多个视图可以把同一个函数订阅到同一信号。
                slot = connection if isinstance(connection, QMetaObject.Connection) else cb
                self._connections.append((signal, slot))
                self.append(name)
            if self._connections:
                self._dispose = BoundResource(ctx, cap_id, self._disconnect).close
        except Exception:
            self._disconnect()
            raise


def _bind_public_stream(host, ctx, pairs, *, errors=False):
    from ..dependencies import session_activity

    client = getattr(host, "backend", None)
    if client is None:
        raise RuntimeError("backend 未就绪，无法订阅对话流事件")
    bound = _StreamSubscription()
    check = getattr(ctx, "check_access", None)
    window_id = getattr(host, "_window_id", "")

    def owns(sid):
        verify = getattr(client, "owns_session", None)
        return bool(sid and callable(verify) and verify(sid))

    def slot(project, callback):
        from inspect import Parameter, signature

        from PyQt5.QtCore import QObject

        from ..session_client import _slot

        # 保留 Qt 短槽语义和 QObject 销毁后的自动失效。只在注册时解析签名。
        limit = None
        try:
            params = signature(callback).parameters.values()
        except (ValueError, TypeError):
            pass
        else:
            if not any(p.kind == Parameter.VAR_POSITIONAL for p in params):
                limit = sum(p.kind in (Parameter.POSITIONAL_ONLY, Parameter.POSITIONAL_OR_KEYWORD) for p in params)
        if isinstance(getattr(callback, "__self__", None), QObject):
            callback = _slot(callback)

        def deliver(*values):
            # Qt 断连前已入队的调用仍可能抵达，重验订阅与来源。
            if bound._dispose is None or getattr(host, "backend", None) is not client:
                return
            try:
                if check:
                    check()
                args = project(values, window_id, owns)
            except (PermissionError, LookupError, ConnectionError, TimeoutError, RuntimeError):
                return
            if args is not None and bound._dispose is not None and getattr(host, "backend", None) is client:
                callback(*args[:limit])

        return deliver

    def public_pairs():
        for name, callback in pairs:
            project = session_activity.stream_projection(name, errors=errors) if type(name) is str else None
            if project is None or callback is None:
                logger.warning(f"[Capability] 无可用的公开流事件 {name}，跳过订阅")
                continue
            if not callable(callback):
                raise TypeError("订阅需要可调用对象")
            yield name, slot(project, callback)

    bound.bind(client, public_pairs(), ctx, "stream.errors" if errors else "stream.subscribe")
    return bound


def _stream_subscribe(host: Any, ctx: Any):
    """支持事件名、列表或回调映射，返回可 close 的已绑定名称列表。"""

    def subscribe(events, callback=None):
        if isinstance(events, dict):
            pairs = list(events.items())
        else:
            names = [events] if isinstance(events, str) else list(events)
            pairs = [(name, callback) for name in names]
        return _bind_public_stream(host, ctx, pairs)

    return subscribe


def _stream_errors(host: Any, ctx: Any):
    """仅订阅当前窗口的结构化报错，保留布尔返回值和随授权撤销的生命周期。"""

    def subscribe(callback) -> bool:
        return bool(_bind_public_stream(host, ctx, [("conversation_error", callback)], errors=True))

    return subscribe


def _window_active(host: Any):
    def current(*, view=False):
        tm = _resolve_tab_window()
        win = tm.get_current_window() if tm is not None else None
        if view and win is not None:
            return {"window_id": getattr(win, "_window_id", "")}
        return win

    return current


def _live_session(window_id, session_id, *, require_owner=False):
    """只解析当前确实承载该会话的窗口，过期动作直接失效。"""
    if not window_id or not session_id:
        return None
    win = _resolve_window_by_id(window_id)
    if win is None:
        from ..window_registry import alive_window_instances

        win = next((w for w in alive_window_instances() if w._window_id == window_id), None)
    if win is None or getattr(win, "_is_destroyed", False):
        return None
    # 独立线程不会进入 SessionManager 的前台槽位。
    owns = getattr(getattr(win, "backend", None), "owns_session", None)
    if callable(owns):
        if owns(session_id):
            return win
        if require_owner:
            # 焦点操作不能仅凭旧窗口尚未刷新的会话列表恢复已转移的会话。
            return None
    # [统一会话] 单窗口多活跃会话：目标会话可以是窗口内任意会话（含后台运行会话），
    # 不再只认窗口当前会话；会话存在（SessionManager 持有）即解析成功。
    try:
        sessions = session_ids(win.session_manager)
    except Exception:
        sessions = []
    for sid in sessions:
        if str(sid or "") == str(session_id):
            return win
    current = win.session_manager.get_current_session()
    return win if current and str(getattr(current, "session_id", "") or "") == str(session_id) else None


def _raise_main_window(top):
    if top is None:
        return False
    if top.isMinimized():
        top.showNormal()
    top.show()
    top.raise_()
    top.activateWindow()
    return True


def _window_focus_main(host: Any):
    """在点击桌面入口时恢复主壳，保留用户当前选中的标签。"""

    def focus():
        top = _resolve_tab_window()
        if top is None:
            from ..dependencies import extensions_capabilities

            win = extensions_capabilities.active_main_widget()
            top = win.window() if win is not None else None
        return _raise_main_window(top)

    return focus


def _permission_control(host: Any, ctx=None):
    """只显示当前人工审批，决定绑定后端待处理请求。"""
    from .active_session import manual_request, respond_manual

    def current(window_id, session_id):
        if getattr(ctx, "check_access", None):
            ctx.check_access()
        win = _live_session(window_id, session_id)
        if win and win.backend.selected_session_id == session_id and win._current_session_id == session_id:
            return win
        return None

    def snapshot(window_id, session_id, call_id):
        pending = manual_request(current(window_id, session_id), session_id)
        if pending and pending["type"] == "permission_requested" and pending["call_id"] == call_id:
            return pending
        return {}

    def answer(window_id, session_id, call_id, decision, *, request_id=""):
        if decision not in ("allow", "deny"):
            return False
        win = current(window_id, session_id)
        pending = snapshot(window_id, session_id, call_id)
        if not pending or not win or (request_id and request_id != pending["request_id"]):
            return False
        return respond_manual(win, pending, decision, "", lambda: current(window_id, session_id) is win)

    return {"snapshot": snapshot, "answer": answer}


def _window_host(host: Any):
    """宿主顶层窗口（弹窗 / InfoBar 的合适 parent）。

    插件原先自己 `from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow;
    TabManagerWindow.get_instance() or self.window()`，只为拿一个 parent。
    这里封装掉：优先 Tab 管理器（多窗口模式下的顶层），回退到卡片窗口。
    """

    def resolve():
        tm = _resolve_tab_window()
        if tm is not None:
            return tm
        try:
            return host.window()
        except Exception:
            return None

    return resolve


def _window_current(host: Any):
    """当前窗口的**语义快照**，不是窗口对象本身。

    插件原先 `tm.get_current_window()` 后再摸 `_current_session_id` /
    `_current_project` / `_current_workdir` 私有字段。这里一次性给出这些字段
    的语义副本：插件拿不到窗口对象，自然无从摸私有状态。

    **host 优先**：浮动卡 / 工作台页等调用点的 host 就是其宿主窗口；多窗口
    多项目下 TabManager 选中标签可能与卡片宿主不同，此处必须回答「宿主窗口」
    的快照（这是 window.current 与 window.active 的语义分界），host 无效
    （None / 非窗口）才退到当前选中窗口。
    """

    def snapshot(*, view=False):
        # host 必须是对话窗口（有 backend）；__global__ 容器 / popout 壳这类
        # 带 _window_id 的非窗口宿主不算，否则拿到空快照还静默回落错窗口
        win = host if (getattr(host, "_window_id", "") and getattr(host, "backend", None) is not None) else None
        if win is None:
            tm = _resolve_tab_window()
            win = tm.get_current_window() if tm is not None else None
        if win is None:
            return None
        project = getattr(win, "_current_project", "") or ""
        cache = getattr(win, "_current_workdir", None) or {}
        workdir = cache.get(project) or ""
        if not workdir:
            resolver = getattr(win, "_resolve_project_workdir", None)
            if callable(resolver):
                try:
                    workdir = resolver() or ""
                except Exception:
                    workdir = ""
        return {
            "window_id": getattr(win, "_window_id", ""),
            **({} if view else {"backend": getattr(win, "backend", None)}),
            "session_id": getattr(win, "_current_session_id", ""),
            "project": project,
            "workdir": workdir,
        }

    return snapshot


def _window_workbench(host: Any, ctx: Any):
    """打开 / 刷新右侧工作台页，管理插件自绘的动态工作台页签。

    - open/page/refresh：插件登记页（register_workbench_tab）的既有语义
    - open_tab(tab_id, title, widget, activate=True, on_close=None, opener_tab_id='')：
      在工作台打开插件自己的动态页签（一个 tab = 一个独立 widget）。
      已存在同名 tab 时只激活并更新标题（忽略新传入的 widget）；
      on_close 用于关闭前确认（返回 False 取消关闭）。
      opener_tab_id 指定本插件创建新页的来源页签，关闭新页时优先返回。
    - close_tab(tab_id)：关闭自己的动态页签
    - update_tab(tab_id, title=...)：更新页签标题（可更新本插件名下的卡片页签）
    """

    def open_page(key: str, *, receipt=False) -> bool | None:
        tm = _resolve_tab_window()
        if tm is None:
            return False if receipt else None
        fn = getattr(tm, "open_workbench_tab", None)
        if callable(fn):
            opened = fn(key)
            return bool(opened) if receipt else None
        return False if receipt else None

    def page(key: str) -> Any:
        """取工作台页实例（插件对自己的页做原位操作：预选文件 / 滚动到底等）。

        页面不存在 / 无工作台时返回 None；返回的 QWidget 只能主线程使用。
        """
        from ..ui_plugin_registry import UIPluginRegistry

        return UIPluginRegistry.get_instance().open_workbench_page(key)

    def refresh(*, receipt=False) -> bool | None:
        tm = _resolve_tab_window()
        if tm is None:
            return False if receipt else None
        fn = getattr(tm, "refresh_workbench", None)
        if callable(fn):
            refreshed = fn()
            return (refreshed is not False) if receipt else None
        return False if receipt else None

    def open_tab(
        tab_id: str,
        title: str,
        widget: Any = None,
        *,
        activate: bool = True,
        on_close: Any = None,
        opener_tab_id: str = "",
    ) -> bool:
        from ..ui_plugin_registry import UIPluginRegistry

        return UIPluginRegistry.get_instance().open_workbench_plugin_tab(
            ctx.plugin, tab_id, title, widget, activate=activate, on_close=on_close, opener_tab_id=opener_tab_id
        )

    def close_tab(tab_id: str) -> bool:
        from ..ui_plugin_registry import UIPluginRegistry

        return UIPluginRegistry.get_instance().close_workbench_plugin_tab(ctx.plugin, tab_id)

    def update_tab(tab_id: str, *, title: str = None, icon: Any = None) -> bool:
        from ..ui_plugin_registry import UIPluginRegistry

        return UIPluginRegistry.get_instance().update_workbench_plugin_tab(ctx.plugin, tab_id, title=title, icon=icon)

    def collapse_if_auto() -> bool:
        """内容关闭后请求收起工作台：仅自动展开（非手动点右侧按钮）时生效。"""
        tm = _resolve_tab_window()
        if tm is None:
            return False
        fn = getattr(tm, "collapse_workbench_if_auto", None)
        if not callable(fn):
            return False
        try:
            return bool(fn())
        except Exception:
            return False

    return {
        "open": open_page,
        "page": page,
        "refresh": refresh,
        "open_tab": open_tab,
        "close_tab": close_tab,
        "update_tab": update_tab,
        "collapse_if_auto": collapse_if_auto,
    }


def _window_list(host: Any):
    def ids():
        tm = _resolve_tab_window()
        if tm is None:
            return set()
        return {getattr(w, "_window_id", "") for w in getattr(tm, "_windows", [])}

    return ids


def _question_control(host: Any, ctx: Any):
    """提问控制面：订阅生命周期 / 读快照 / 代答 / 倒计时。

    会话级寻址：后台会话（未在窗口弹卡的会话）同样可读挂起快照、提交答案；
    倒计时只作用于当前窗口正在显示的提问卡。订阅随插件卸载自动退订。

    value_style=value：provider 直接返回 facade dict（不是需要再调一次的工厂），
    调用侧 ``pool["question.control"]["answer"](...)``。
    """
    real = host if host is not None else _resolve_active_host(None)
    signal = _QuestionSignal(real)
    subscriptions = {}

    def _alive_windows():
        out = []
        try:
            tm = _resolve_tab_window()
            for win in getattr(tm, "_windows", None) or []:
                if win not in out:
                    out.append(win)
        except Exception:  # noqa: BLE001
            pass
        try:
            from ..window_registry import alive_window_instances

            for win in alive_window_instances():
                if win not in out:
                    out.append(win)
        except Exception:  # noqa: BLE001
            pass
        return out

    def _window_session_id(win) -> str:
        if win is None:
            return ""
        try:
            sid = str(getattr(getattr(win, "backend", None), "selected_session_id", "") or "")
            if sid:
                return sid
        except Exception:  # noqa: BLE001
            pass
        try:
            sid = str(getattr(win, "_current_session_id", "") or "")
            if sid:
                return sid
        except Exception:  # noqa: BLE001
            pass
        try:
            sess = win.session_manager.get_current_session()
            return str(getattr(sess, "session_id", "") or "")
        except Exception:  # noqa: BLE001
            return ""

    def _resolve_target(window_id="", session_id=""):
        if window_id:
            return _live_session(window_id, session_id) if session_id else _resolve_window_by_id(window_id)
        if not session_id:
            return real
        for win in [real, *_alive_windows()]:
            if win is not None and not getattr(win, "_is_destroyed", False) and win.backend.owns_session(session_id):
                return win
        return None

    def _question(window_id, session_id):
        target = _resolve_target(window_id, session_id)
        if target is None or getattr(target, "_is_destroyed", False):
            return None, {}
        sid = session_id or _window_session_id(target)
        pending = target.backend.pending_interaction(session_id=sid) if sid else None
        if not pending or pending.get("type") != "question_requested":
            return None, {}
        if sid == _window_session_id(target):
            card = getattr(target, "_question_tool_call_id", "")
            if card and card != pending["call_id"]:
                return None, {}
            if not session_id and not card:
                return None, {}
        return target, pending

    def subscribe(callback):
        if real is None or not hasattr(real, "question_control_subscribe"):
            raise RuntimeError("宿主窗口不支持提问控制")
        if not getattr(ctx, "check_access", None):
            if not real.question_control_subscribe(callback):
                return False
            ctx.registry.track_subscription(ctx.plugin, signal, callback)
            return True

        from drifox_zero.capabilities.providers._subscriptions import listen

        def connect(deliver):
            if not real.question_control_subscribe(deliver):
                return None

            def disconnect():
                subscriptions.pop(callback, None)
                signal.disconnect(deliver)

            return disconnect

        if callback in subscriptions:
            return True
        close = listen(ctx, "question.control", callback, connect)
        if close is None:
            return False
        subscriptions[callback] = close
        return True

    def snapshot(window_id="", session_id="") -> dict:
        target, pending = _question(window_id, session_id)
        if not pending:
            return {}
        cid = pending["call_id"]
        questions = pending.get("questions") or []
        data = dict(pending, tool_call_id=cid, answers={}, index=0, total=len(questions))
        if pending["session_id"] == _window_session_id(target) and getattr(target, "_question_tool_call_id", ""):
            card = target.question_control_snapshot() or {}
            if card.get("tool_call_id") != cid:
                return {}
            for key in ("answers", "index", "total"):
                if key in card:
                    data[key] = card[key]
        return data

    def answer(text: str, *, window_id="", session_id="", call_id="", request_id="", interaction_seq=None) -> bool:
        if not isinstance(text, str) or ((window_id or session_id) and not call_id):
            return False
        target, pending = _question(window_id, session_id)
        if not pending or (call_id and call_id != pending["call_id"]):
            return False
        result = target.backend.respond_interaction(
            session_id=pending["session_id"], request_id=request_id or pending["request_id"],
            call_id=pending["call_id"], decision="answer", text=text,
            interaction_seq=pending.get("interaction_seq") if interaction_seq is None else interaction_seq,
        )
        return bool(result and result.get("accepted"))

    def countdown(seconds: int, *, session_id="", window_id="") -> bool:
        target = real
        sid = str(session_id or "")
        if session_id or window_id:
            target = _resolve_target(window_id, session_id)
            if target is None:
                return False
            if sid and _window_session_id(target) not in ("", sid):
                return False
            if sid and not str(getattr(target, "_question_tool_call_id", "") or ""):
                return False
        return bool(target.question_control_countdown(int(seconds or 0))) if target is not None else False

    def stop_countdown(*, session_id="", window_id="") -> bool:
        target = real
        sid = str(session_id or "")
        if session_id or window_id:
            target = _resolve_target(window_id, session_id)
            if target is None:
                return False
            if sid and _window_session_id(target) not in ("", sid):
                return False
            if sid and not str(getattr(target, "_question_tool_call_id", "") or ""):
                return False
        return bool(target.question_control_stop_countdown()) if target is not None else False

    def unsubscribe(callback) -> bool:
        if getattr(ctx, "check_access", None):
            close = subscriptions.pop(callback, None)
            if close is None:
                return False
            close()
            return True
        try:
            return bool(real.question_control_unsubscribe(callback)) if real is not None else False
        finally:
            ctx.registry.forget_subscription(ctx.plugin, signal, callback)

    return {
        "subscribe": subscribe,
        "unsubscribe": unsubscribe,
        "snapshot": snapshot,
        "answer": answer,
        "countdown": countdown,
        "stop_countdown": stop_countdown,
    }


class _QuestionSignal:
    """把「从宿主监听者列表移除」适配成 signal.disconnect 形状（供能力注册表退订）。"""

    def __init__(self, widget: Any):
        self._widget = widget

    def disconnect(self, callback) -> None:  # noqa: D401 - 与 Qt signal 同形
        try:
            self._widget.question_control_unsubscribe(callback)
        except Exception:  # noqa: BLE001 - 窗口已销毁时静默
            pass


def _window_events(host: Any, ctx: Any):
    def subscribe(callback=None, *, watch=False):
        # desktop() 只读取本连接订阅以来的最后一次切换，不代读 active 或 current。
        revision, index, closed = 0, None, False

        def changed(value):
            nonlocal revision, index
            if type(value) is int and not closed:
                revision += 1
                index = value

        if watch:
            callback = changed
        tm = _resolve_tab_window()
        if tm is None or not hasattr(tm, "activeTabChanged"):
            raise RuntimeError("TabManagerWindow 未就绪，无法订阅窗口事件")
        from PyQt5.QtCore import QMetaObject

        from drifox_zero.capabilities.injection import BoundResource

        # 保持 Qt 对槽参数数量和 QObject 寿命的处理。相同回调也只断开本次连接。
        signal = tm.activeTabChanged
        connection = signal.connect(callback)
        slot = connection if isinstance(connection, QMetaObject.Connection) else callback

        def disconnect():
            nonlocal closed
            closed = True
            try:
                signal.disconnect(slot)
            except RuntimeError, TypeError:
                pass

        try:
            resource = BoundResource(ctx, "window.events", disconnect)
        except Exception:
            disconnect()
            raise
        if not watch:
            return True

        def poll():
            resource.refresh()
            if closed:
                raise PermissionError("窗口事件订阅已失效")
            return revision, index

        return poll, resource.close

    return subscribe


def _resolve_active_host(host: Any):
    """host 可用则原样返回，否则解析一个活跃主窗口。

    工具/hook 类调用点没有 MainWidget，而模型配置只存在于主窗口内存态
    （密钥模式下磁盘 app.config 是密文）。

    ★ host 已销毁时也必须回落：能力池把建池瞬间的 host 固化进闭包，窗口
    重建后旧引用仍是具体对象（非 None），不判活就会用死对象取配置——实证为
    标题生成抛 "OpenAIChatToolWindow has been deleted" 后回退成命令前缀。
    ★ 走 ``resolve.active_main_widget``：多标签下必须取用户此刻所在标签页。
    ``UIPluginRegistry._main_widget`` 是「最后构造的窗口」，切标签页不更新。
    """
    from ..dependencies import extensions_capabilities

    if extensions_capabilities.host_alive(host):
        return host
    return extensions_capabilities.active_main_widget()


def _ui_icons(host: Any):
    from ..utils.app_icon import AppIcon

    return AppIcon


def _theme_read(host: Any):
    return host._resolve_theme_snapshot


def _draft_area(host: Any):
    """只访问绑定的、仍存活的 UI 线程控件，不切换到其他已登记窗口。"""
    from PyQt5 import sip
    from PyQt5.QtCore import QObject, QThread

    if host is None or (isinstance(host, QObject) and sip.isdeleted(host)) or getattr(host, "_is_destroyed", False):
        return None
    area = getattr(host, "input_area", None)
    if isinstance(area, QObject):
        if sip.isdeleted(area):
            return None
        if QThread.currentThread() != area.thread():
            raise RuntimeError("必须在 UI 线程访问输入框")
    return area


def _check_editable(host, area):
    if area is None:
        raise RuntimeError("输入框不可用")
    if (
        getattr(area, "isReadOnly", lambda: False)()
        or not getattr(area, "isEnabled", lambda: True)()
        or getattr(area, "_history_index", -1) >= 0
        or getattr(host, "_restoring_input_draft", False)
    ):
        raise RuntimeError("当前输入框不可编辑")


def _input_subscribe(host: Any, ctx: Any):
    """只投递事件，内容仍由 input.read 获取；关闭或撤权时精确断开。"""

    def subscribe(*, changed=None, completion=None):
        area = _draft_area(host)

        def notify(callback):
            def deliver(*_args):
                if _draft_area(host) is area:
                    callback()

            return deliver

        pairs = [("textChanged", notify(changed))] if callable(changed) else []
        if callable(completion):
            on_completion = notify(completion)
            pairs.extend((name, on_completion) for name in ("slashTriggered", "atTriggered", "slashShowHint"))
        bound = _StreamSubscription()
        bound.bind(area, [(k, cb) for k, cb in pairs if callable(cb) and hasattr(area, k)], ctx, "input.subscribe")
        return bound

    return subscribe


def _input_read(host: Any):
    """读输入框文本与附件列表。异步写回可用会话标识核对目标。"""

    def read(*, with_scope: bool = False) -> dict:
        area = _draft_area(host)
        state = {
            "text": area.toPlainText() if area is not None else "",
            "attachments": list(getattr(host, "_attachments", None) or []) if area is not None else [],
        }
        if with_scope:
            draft_key = getattr(host, "_input_draft_key", None)
            state.update(
                available=area is not None,
                window_id=getattr(host, "_window_id", ""),
                session_id=getattr(host, "_current_session_id", ""),
                draft_key=draft_key() if area is not None and callable(draft_key) else "",
            )
        return state

    return read


def _input_attach(host: Any):
    """将本地文件加入绑定窗口的草稿，不发送、不切换窗口。"""

    def attach(paths: list[str], *, expected_session_id: str | None = None) -> list[str]:
        from pathlib import Path

        area = _draft_area(host)
        handler = getattr(host, "_on_files_dropped", None)
        current = getattr(host, "_attachments", None)
        if area is None or not callable(handler) or not isinstance(current, list):
            raise RuntimeError("输入框不支持添加附件")
        if expected_session_id is not None and (getattr(host, "_current_session_id", "") or "") != expected_session_id:
            raise RuntimeError("会话已切换，未添加附件")
        _check_editable(host, area)
        if not isinstance(paths, (list, tuple)):
            raise TypeError("附件必须是本地文件路径列表")
        seen = set(current)
        fresh = []
        for path in paths:
            if not isinstance(path, str) or not Path(path).is_absolute() or not Path(path).is_file():
                raise ValueError("附件不是有效的本地文件")
            if path not in seen:
                fresh.append(path)
                seen.add(path)
        if fresh:
            cursor = area.textCursor()
            if cursor.hasSelection():
                cursor.setPosition(cursor.selectionEnd())
                area.setTextCursor(cursor)
            handler(fresh)
        return [path for path in fresh if path in current]

    return attach


def _input_suggest(host: Any, ctx: Any):
    """为一次异步预测保留空输入框。返回只能展示建议的回调，失效后不可重用。

    永远只操作 window_id 对应窗口自己的 input_area；会话切走或窗口销毁即失效，
    避免跨窗口 / 跨会话串台。
    """
    from drifox_zero.capabilities.injection import BoundResource
    from PyQt5 import sip

    def begin(*, window_id: str, session_id: str, on_close=None, allow_draft=False, check_only=False):
        window_id = str(window_id or "")
        session_id = str(session_id or "")
        if check_only:
            # 仅判断本窗口是否需等待清空。不得借此读取文字、路径或探测其他窗口。
            if (
                not window_id
                or not session_id
                or window_id != getattr(host, "_window_id", None)
                or session_id != getattr(host, "_current_session_id", None)
            ):
                return False
            area = _draft_area(host)
            return bool(
                area is not None
                and not getattr(host, "_attachments", None)
                and (allow_draft or not area.toPlainText().strip())
            )
        target_host = host
        if not window_id:
            return None
        if str(getattr(host, "_window_id", "") or "") != window_id:
            target_host = _resolve_window_by_id(window_id)
            if target_host is None:
                tm = _resolve_tab_window()
                for w in ((getattr(tm, "_windows", None) or []) if tm is not None else ()):
                    if getattr(w, "_window_id", None) == window_id:
                        target_host = w
                        break
        if target_host is None or getattr(target_host, "_is_destroyed", False):
            return None
        area = _draft_area(target_host)

        def eligible():
            try:
                return (
                    area is not None
                    and not sip.isdeleted(area)
                    and not getattr(target_host, "_is_destroyed", False)
                    and area is getattr(target_host, "input_area", None)
                    and window_id == getattr(target_host, "_window_id", None)
                    and session_id == getattr(target_host, "_current_session_id", None)
                    and not getattr(target_host, "_attachments", None)
                )
            except RuntimeError:
                return False

        # 默认只在空输入框发起。恢复已有推荐时可以先缓存，清空草稿后再展示。
        if not session_id or not eligible():
            return None
        try:
            if not area.can_suggest() and not (allow_draft and area.can_suggest(allow_draft=True)):
                return None
        except RuntimeError:
            return None
        backend = getattr(target_host, "backend", None)
        if backend is not None:
            snapshot = backend.session_snapshot(session_id)
            if any(snapshot.get(k) for k in ("running", "queued", "pending")):
                return None
        area.dismiss_suggestion()
        rejected = False

        def release():
            if not sip.isdeleted(area) and area._suggestion_close is close:
                area._suggestion_close = None
                area.set_suggestion_text("")
                try:
                    area.destroyed.disconnect(close)
                except (TypeError, RuntimeError, ValueError):
                    pass

            if on_close is not None:
                try:
                    on_close(rejected)
                except Exception as exc:
                    logger.debug(f"[Capability] input.suggest on_close 处理异常: {exc}")

        dispose = BoundResource(ctx, "input.suggest", release).close

        def close(*_, dismissed=False):
            nonlocal rejected
            rejected = bool(dismissed)
            dispose()

        area._suggestion_close = close
        area.destroyed.connect(close)

        def show(text: str) -> bool:
            if _draft_area(target_host) is not area or not eligible() or area._suggestion_close is not close:
                close()
                return False
            text = text.strip()
            if not text or len(text) > 160 or not text.isprintable():
                close()
                return False
            area.set_suggestion_text(text)
            return True

        return show

    return begin


def _input_write(host: Any):
    """写入输入框文本并聚焦（可选追加模式）。

    Tab 模式下 host 可能解析为 TabManagerWindow（full 卡等覆盖场景），输入区
    在活跃对话窗口上：先降级解析真实输入框；写入后强制切回对话视图——
    写入语义是「让用户看到并发送」，停留在覆盖页写入不可见（magpie「让 AI
    帮我装」实测盲写）。
    """

    def _resolve_target():
        if _draft_area(host) is not None or getattr(host, "_is_destroyed", False):
            return host
        getter = getattr(host, "get_current_window", None)
        if callable(getter):
            return getter()
        wins = getattr(host, "_windows", None) or []
        idx = getattr(getattr(host, "_tab_panel", None), "_active_index", -1)
        return wins[idx] if isinstance(idx, int) and 0 <= idx < len(wins) else None

    def _back_to_chat():
        # 写入即回对话视图：full 卡覆盖时不切回，用户看不到写入结果。
        # host 常是 MainWidget（窗口级能力池 / 浮动卡宿主），覆盖页却由
        # TabManagerWindow 托管，MainWidget 上没有回对话入口 → 候选依次为
        # host 自身与全局 Tab 管理器；正规入口（含 stack 切页 + 隐藏 replace 卡）
        # 优先，退化到 titleBar 高亮复位（titleBar / _title_bar 两种属性名）。
        owners = []
        for owner in (host, _resolve_tab_window()):
            if owner is not None and all(owner is not o for o in owners):
                owners.append(owner)
        for owner in owners:
            try:
                show_conv = getattr(owner, "_show_conversation_view", None)
            except Exception:
                continue
            if callable(show_conv):
                try:
                    show_conv()
                    return
                except Exception:
                    pass
        for owner in owners:
            try:
                title_bar = getattr(owner, "titleBar", None) or getattr(owner, "_title_bar", None)
            except Exception:
                continue
            set_active = getattr(title_bar, "set_active_tab", None)
            if callable(set_active):
                try:
                    from ..widgets.tab_manager_window import CHAT_TAB_ID

                    set_active(CHAT_TAB_ID, animate=False)
                    return
                except Exception:
                    pass

    def write(
        text: str,
        append: bool = False,
        focus: bool = True,
        *,
        context_title: str = "",
        context_text: str = "",
        preserve_mentions: bool = False,
        focus_only: bool = False,
    ) -> None:
        """保留提及时只写绑定输入框，不回落到其他对话。"""
        if preserve_mentions or focus_only:
            area = _draft_area(host)
            if area is None:
                raise RuntimeError("输入框不可用")
            if focus_only:
                area.setFocus()
                return
            _check_editable(host, area)
            from .input_edit import write_input

            if context_text or not write_input(area, text, list(getattr(host, "_attachments", None) or []), append):
                raise RuntimeError("写回输入框失败")
            if focus:
                area.setFocus()
            return
        target = _resolve_target()
        area = _draft_area(target)
        _check_editable(target, area)
        if context_text:
            from PyQt5.QtGui import QTextCharFormat

            from ..utils.input_context import create_context

            if not hasattr(area, "files_dropped") or not area.receivers(area.files_dropped):
                raise RuntimeError("输入框不支持引用附件")
            path = create_context(context_title, context_text)
            if text:
                # 插入纯文本，保留原有的 @ 提及、命令胶囊和撤销栈。
                cursor = area.textCursor()
                cursor.movePosition(cursor.End)
                sep = "\n" if cursor.positionInBlock() else ""
                cursor.insertText(sep + text, QTextCharFormat())
            # 保持 /命令 在原位置；引用紧跟本次追加的内容，而不是覆盖用户选区。
            cursor = area.textCursor()
            cursor.movePosition(cursor.End)
            area.setTextCursor(cursor)
            area.files_dropped.emit([path])
        elif append:
            current = area.toPlainText()
            sep = "\n" if current.strip() and not current.endswith("\n") else ""
            from PyQt5.QtGui import QTextCharFormat

            cursor = area.textCursor()
            cursor.movePosition(cursor.End)
            cursor.insertText(sep + text, QTextCharFormat())
        else:
            area.setPlainText(text)
        # 全屏插件切回聊天时会重选焦点。等页面显示后再聚焦，避免首个按钮接走下一次按键。
        _back_to_chat()
        if focus:
            area.setFocus()
            cursor = area.textCursor()
            cursor.movePosition(cursor.End)
            area.setTextCursor(cursor)

    return write


def _ui_session_preview(host: Any):
    """列表提供行坐标与会话信息，预览由宿主绘制，可跨出 Web 视口。"""

    def create(owner):
        from ..widgets.tab_hover_card import TabHoverCard

        card = TabHoverCard()
        owner.destroyed.connect(card.deleteLater)
        return card

    return create


def _ui_edge_navigator(host: Any):
    def create(viewport, *, item_unit="项", accessible_name="条目刻度"):
        from ..widgets.edge_navigator import EdgeNavigator

        return EdgeNavigator(viewport, item_unit=item_unit, accessible_name=accessible_name)

    return create


def _ui_dialog(host: Any):
    """标准对话框（跟随主题，parent 由主程序解析）。

    返回 dict of callable：
    - confirm(title, content)                  -> bool
    - prompt(title, hint, default)             -> str | None（取消返回 None）
    - pick_file(title, start_dir, filter)      -> str | ""
    - pick_dir(title, start_dir)               -> str | ""
    - save_file(title, start_dir, filter)      -> str | ""

    对话框是**同步模态**（exec_），因此直接返回结果；这与 UI 事件总线那类
    异步回调不同，插件不用自己接信号。
    """

    def _parent():
        return _resolve_tab_window() or (host.window() if host is not None else None)

    def confirm(title: str, content: str = "", confirm_text: str = "确认") -> bool:
        from ..widgets.common_dialogs import ConfirmDialog

        dlg = ConfirmDialog(title, content, confirm_text=confirm_text, parent=_parent())
        result = {"ok": False}
        dlg.confirmed.connect(lambda: result.__setitem__("ok", True))
        dlg.exec_()
        return bool(result["ok"])

    def prompt(title: str, hint: str = "", default_text: str = "") -> object:
        from ..widgets.common_dialogs import SingleInputDialog

        dlg = SingleInputDialog(title, hint=hint, default_text=default_text, parent=_parent())
        box = {}
        dlg.confirmed.connect(lambda text: box.__setitem__("text", text))
        dlg.exec_()
        return box.get("text")

    def pick_file(title: str = "选择文件", start_dir: str = "", filter: str = "") -> str:
        from PyQt5.QtWidgets import QFileDialog

        path, _ = QFileDialog.getOpenFileName(_parent(), title, start_dir, filter)
        return str(path or "")

    def pick_dir(title: str = "选择目录", start_dir: str = "") -> str:
        from PyQt5.QtWidgets import QFileDialog

        path = QFileDialog.getExistingDirectory(_parent(), title, start_dir)
        return str(path or "")

    def save_file(title: str = "保存文件", start_dir: str = "", filter: str = "") -> str:
        from PyQt5.QtWidgets import QFileDialog

        path, _ = QFileDialog.getSaveFileName(_parent(), title, start_dir, filter)
        return str(path or "")

    def api() -> dict:
        return {
            "confirm": confirm,
            "prompt": prompt,
            "pick_file": pick_file,
            "pick_dir": pick_dir,
            "save_file": save_file,
        }

    return api


def _local_display_path(path: Any) -> bool:
    """本机绝对路径，不接受 URL、网络共享或设备路径。"""
    from pathlib import Path

    return (
        isinstance(path, str)
        and path == path.strip()
        and "\x00" not in path
        and not path.replace("\\", "/").startswith("//")
        and Path(path).is_absolute()
    )


def _presentation_allowed(ctx: Any) -> bool:
    """入队后或报告生成期间授权可能被撤回。"""
    check = getattr(ctx, "check_access", None)
    if check is not None:
        try:
            check()
        except PermissionError:
            return False
    return True


def _file_open(host: Any, ctx: Any):
    """打开文件或查询接管顺序。接管项统一由 ui.slots 的 file:opener 注册。"""
    def _reg():
        from ..ui_plugin_registry import UIPluginRegistry

        return UIPluginRegistry.get_instance()

    def openers() -> list:
        """当前全部接管项（plugin / opener_id / priority），排查「为什么没接管」用。"""
        try:
            return [
                {"plugin": i.plugin_name, "opener_id": i.opener_id, "priority": i.priority}
                for i in _reg().get_file_openers()
            ]
        except Exception as e:
            logger.debug(f"[Capability] file.open 读取接管项失败: {e}")
            return []

    def open_path(path: str, fallback: bool = True, meta: dict = None) -> bool:
        if not _local_display_path(path):
            return False
        target = path

        def _apply() -> bool:
            if not _presentation_allowed(ctx):
                return False
            try:
                if _reg().try_open_local_file(target, meta):
                    return True
            except Exception as e:
                logger.warning(f"[Capability] file.open 接管链异常，按降级处理: {e}")
            if not fallback or not _presentation_allowed(ctx):
                return False
            try:
                from PyQt5.QtCore import QUrl
                from PyQt5.QtGui import QDesktopServices

                return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(target)))
            except Exception as e:
                logger.warning(f"[Capability] file.open 交系统程序失败 {target}: {e}")
                return False

        if threading.current_thread() is threading.main_thread():
            return _apply()
        # 后台线程：接管项都是 QWidget 操作，只能在主线程碰；投递成功即返回
        return bool(info_bar_guard.post_to_main(_apply))

    return {
        "open": open_path,
        "openers": openers,
    }


def _ui_clipboard_write(host: Any):
    """仅写纯文本，无剪贴板读取权限。"""

    def write(text: str) -> bool:
        if not isinstance(text, str) or threading.current_thread() is not threading.main_thread():
            return False
        from PyQt5.QtWidgets import QApplication

        if QApplication.instance() is None:
            return False
        QApplication.clipboard().setText(text)
        return True

    return write


def _ui_url_open(host: Any):
    """只允许打开有效网页地址，不执行本地文件和其他协议。"""

    def open_url(url: str) -> bool:
        if not isinstance(url, str) or threading.current_thread() is not threading.main_thread():
            return False
        from PyQt5.QtCore import QUrl
        from ..links import open_link

        target = QUrl(url, QUrl.StrictMode)
        if not target.isValid() or target.scheme() not in ("https", "http") or not target.host():
            return False
        return open_link(target)

    return open_url


def _ui_settings_open(host: Any, ctx: Any):
    """跳转目标绑定调用插件，不能用 tab 参数传入其他插件或系统页面。"""
    plugin = str(ctx.plugin or "")

    def open_page(tab: str = "", *, section: str = "") -> bool:
        if not plugin or not isinstance(tab, str) or not isinstance(section, str):
            return False
        if threading.current_thread() is not threading.main_thread():
            return False
        from ..widgets.cards.global_card_controller import get_global_card_controller

        controller = get_global_card_controller()
        return controller is not None and controller.open_plugin_settings(
            plugin, tab=tab, section=section, check_access=getattr(ctx, "check_access", None)
        )

    return open_page


def _ui_settings_close(host: Any, ctx: Any):
    plugin = str(ctx.plugin or "")

    def close_page() -> bool:
        if not plugin or threading.current_thread() is not threading.main_thread():
            return False
        from ..widgets.cards.global_card_controller import get_global_card_controller

        controller = get_global_card_controller()
        return controller is not None and controller.close_plugin_settings(plugin)

    return close_page


def _ui_card_show(host: Any, ctx: Any):
    """原单参调用保留开关语义。reveal 只展开自己的卡片，可在显示后传入业务数据。"""

    def show(card_id: str, *, reveal: bool = False, payload: dict | None = None) -> bool:
        try:
            from ..ui_plugin_registry import UIPluginRegistry

            registry = UIPluginRegistry.get_instance()
            if not reveal:
                if payload is not None:
                    return False
                registry.toggle_floating_card(card_id, main_widget=host)
                return True
            info = registry.get_floating_cards().get(card_id)
            if not owns_entry(ctx, info):
                return False
            registry.reveal_floating_card(card_id, main_widget=host)
            widget = registry.get_floating_card_widget(card_id, main_widget=host)
            # reveal 可同步触发重载，旧请求不能把数据交给同名的新卡片。
            if widget is None or registry.get_floating_cards().get(card_id) is not info or not owns_entry(ctx, info):
                return False
            if payload is not None:
                return widget.on_card_revealed(dict(payload)) is not False
            return True
        except Exception as e:
            logger.warning(f"[Capability] 显示浮动卡 {card_id} 失败: {e}")
            return False

    return show


def _ui_notify(host: Any, ctx: Any = None):
    from .presentation import KINDS

    resolve_parent = _window_host(host)

    def notify(title: str, message: str, kind: str = "success", duration: int = 5000) -> None:
        from PyQt5 import sip

        from ..qt.info_bar import InfoBar, InfoBarPosition

        def _show() -> None:
            # 后台任务排队后窗口可能已经关闭。不要创建无主通知或访问已销毁的 Qt 对象。
            if ctx is not None and not _can_deliver(ctx):
                return
            parent = resolve_parent()
            if parent is None or sip.isdeleted(parent):
                return
            bar_cls = getattr(InfoBar, kind if kind in KINDS else "success")
            bar_cls(
                str(title),
                str(message),
                parent=parent,
                duration=int(duration),
                position=InfoBarPosition.BOTTOM,
            )

        if threading.current_thread() is threading.main_thread():
            _show()
            return
        # 后台线程（cron-tasks 等后台任务通道）：InfoBar 的构造/show/manager
        # 注册必须落主线程，跨线程创建会在 manager 列表留死壳（详见
        # info_bar_guard 模块注释，2026-10-24 崩溃根因）
        if not info_bar_guard.post_to_main(_show):
            logger.warning("[Capability] notify 丢弃：QApplication 未就绪，无法投递主线程")

    return notify


def _ui_artifacts_show(host: Any, ctx: Any = None):
    """向当前窗口最新 assistant 卡片的成果栏推送成果条目。

    返回 ``show(items, target="latest", call_id="") -> int``：
    返回投递的条目数；未找到目标卡片返回 0。线程安全——后台线程调用经
    ``post_to_main`` 投递主线程执行（面板/QWidget 只能主线程碰）。

    target="call" 时按 ``call_id`` 经宿主 ``_tool_card_map`` 定位发起轮次的卡片，
    供异步任务（生成完成晚于轮次结束）回填原卡。
    """

    def show(items, target: str = "latest", call_id: str = "") -> int:
        if target not in ("latest", "call") or (target == "call" and (not isinstance(call_id, str) or not call_id)):
            return 0
        session = getattr(host, "_current_session_id", None)
        try:
            payload = [
                dict(x) for x in (items or []) if isinstance(x, dict) and _local_display_path(x.get("path"))
            ]
        except TypeError, ValueError:
            return 0
        if not payload:
            return 0

        def _apply() -> int:
            if not _presentation_allowed(ctx) or getattr(host, "_current_session_id", None) != session:
                return 0
            if target == "call":
                card = (getattr(host, "_tool_card_map", None) or {}).get(call_id)
            else:
                card = getattr(host, "_current_assistant_card", None)
                if card is None:
                    finder = getattr(host, "_find_latest_assistant_card", None)
                    card = finder() if callable(finder) else None
            if card is None:
                logger.warning("[Capability] artifacts.show 未找到目标卡片，丢弃")
                return 0
            pusher = getattr(card, "push_inline_items", None)
            if not callable(pusher):
                return 0
            try:
                return int(pusher("artifacts", payload) or 0)
            except RuntimeError:
                # deleted wrapper：卡片已销毁，静默丢弃（P029 教训）
                logger.warning("[Capability] artifacts.show 目标卡片已销毁")
                return 0

        if threading.current_thread() is threading.main_thread():
            # 主线程直跑：返回实际挂载数（未找到卡片 → 0，契约可测）
            return _apply()
        if not info_bar_guard.post_to_main(_apply):
            logger.warning("[Capability] artifacts.show 丢弃：QApplication 未就绪")
            return 0
        # 后台投递：真实结果在主线程落地，返回预期条目数（失败场景见日志）
        return len(payload)

    return show


def _ui_card_hide(host: Any, ctx: Any):
    def hide(card_id, *, global_scope=False):
        if global_scope:
            from ..ui_plugin_registry import UIPluginRegistry

            registry = UIPluginRegistry.get_instance()
            info = registry.get_floating_cards().get(card_id)
            if not owns_entry(ctx, info):
                return False
            if registry.hide_floating_card_globally(card_id):
                return True
            if host is None:
                return False
        return host._card_manager.hide_card(card_id, host._window_id)

    return hide


def _can_deliver(ctx: Any) -> bool:
    if ctx.scope is not None and ctx.scope.closed:
        return False
    try:
        if ctx.check_access is not None:
            ctx.check_access()
        return True
    except PermissionError:
        return False


def _ui_post(host: Any, ctx: Any):
    """后台任务只投递自己的工作。已排队的旧回调随入口卸载失效。"""
    from .ui_bridge import _dispatch

    def post(callback):
        if not callable(callback):
            raise TypeError("需要可调用的 UI 回调")

        def run():
            if _can_deliver(ctx):
                callback()

        _dispatch(run, wait=False)

    return post


def _tray_notify(host: Any, ctx: Any):
    from .ui_bridge import _dispatch

    def notify(title: str, message: str):
        from ..tray_manager import TrayManager

        def show():
            if _can_deliver(ctx):
                TrayManager.get_instance().notify(title, message)

        _dispatch(show, wait=False)

    return notify


def _project_roots(host: Any):
    def roots():
        from ..ui_plugin_registry import UIPluginRegistry

        registry = UIPluginRegistry.get_instance()
        active = registry._resolve_active_window_provider()
        providers = (active, *registry._context_providers.values(), registry._context_provider)
        from .history_core import _history

        paths = []
        for provider in providers:
            if provider is None:
                continue
            try:
                root = (provider() or {}).get("project_root")
                paths.append(root)
            except Exception:
                # 窗口可能在提供上下文前关闭。
                continue
        return _history().open_window_roots(paths)

    return roots


def _welcome_refresh(host: Any, ctx: Any):
    def refresh(mode_key: str) -> int:
        from ..ui_plugin_registry import UIPluginRegistry

        registry = UIPluginRegistry.get_instance()
        info = registry.get_welcome_tabs().get(mode_key)
        if not owns_entry(ctx, info):
            return 0
        count = 0
        for window in list(registry._window_main_widgets.values()):
            if registry.get_welcome_tabs().get(mode_key) is not info or not owns_entry(ctx, info):
                break
            try:
                wid = getattr(window, "_window_id", None)
                card = getattr(window, "_welcome_card_cache", {}).get(wid)
                if card is not None and getattr(card, "_welcome_mode", None) == mode_key:
                    defer = getattr(card, "_defer_welcome_registry_refresh", None)
                    if not callable(defer) or defer(window) is not True:
                        card.set_welcome_mode(mode_key)
                    count += 1
            except RuntimeError:
                continue
        return count

    return refresh


def _ui_exclusive(host: Any, ctx: Any):
    from .resources import _main

    def exclusive(source_id: str, enabled: bool = True) -> None:
        scope = ctx.scope
        if scope is None:
            # 无插件身份的宿主保留直接调用。
            if ctx.plugin:
                raise PermissionError("独占模式需要有效的插件作用域")
            (host.enter_exclusive_ui_mode if enabled else host.exit_exclusive_ui_mode)(source_id)
            return
        locks = host.__dict__.setdefault("_plugin_exclusive_modes", {})
        key = (scope, source_id)
        if not enabled:
            if release := locks.get(key):
                release()
            return
        if key in locks:
            return

        # 主窗口按字符串去重。不同插件及热重载前后即使使用同名来源也要独立退出。
        from uuid import uuid4

        token = f"{ctx.plugin}:{uuid4().hex}"

        def detach():
            locks.pop(key, None)
            host.exit_exclusive_ui_mode(token)

        with mount(scope, _main, detach) as unmount:
            locks[key] = unmount
            host.enter_exclusive_ui_mode(token)

    return exclusive


def _enter_exclusive(host: Any, ctx: Any):
    exclusive = _ui_exclusive(host, ctx)
    return lambda source_id: exclusive(source_id)


def _exit_exclusive(host: Any, ctx: Any):
    exclusive = _ui_exclusive(host, ctx)
    return lambda source_id: exclusive(source_id, False)


def _send_studio(host, session, prompt, title, context, feedback, interrupted):
    """用户在灵感位明确点发送时，只发送本次需求和引用，保留主输入区。"""
    from ..utils.input_context import create_context
    from ..widgets.context_review import confirm_input

    tm = _resolve_tab_window()
    chat = getattr(tm, "get_current_window", lambda: None)() or _resolve_active_host(host)
    if not chat or not getattr(chat, "_get_current_model_config", lambda: None)():
        raise ValueError("请先在聊天区选择模型，或先放入对话。")
    if not prompt.startswith("/ui-plugin-studio ") or not confirm_input(chat, prompt):
        raise ValueError("已取消发送，想法已保留。")
    question = getattr(chat, "_question_floating_widget", None)
    card = getattr(chat, "_current_assistant_card", None)
    if question is not None and question.isVisible() and getattr(question, "_questions", None):
        if not feedback or getattr(card, "_studio_folder", None) != session.folder:
            raise ValueError("请先回答聊天区里的问题，再继续制作。")
        card._studio_interrupted = interrupted
        question.submit_answer_text(feedback)
        return
    if getattr(chat, "_is_streaming", False) or getattr(chat, "_deferred_send_pending", 0):
        raise ValueError("AI 还在回复，意见已保留，等它完成后再发送。")
    reference = create_context(title, context)
    chat._on_send_clicked(prompt, preserve_input=True, attachment_paths=[reference])
    current = getattr(chat, "_current_assistant_card", None)
    if not current or current is card:
        raise ValueError("消息未发出，请检查当前对话。")
    current._studio_folder = session.folder
    current._studio_interrupted = interrupted
    show = getattr(tm, "_show_conversation_view", None)
    if callable(show):
        show()


def _plugin_trial(host: Any, ctx: Any):
    """仅由插件扩展持有，不能从被试用的页面请求安装。"""

    def check_access():
        if ctx.plugin != "plugin-hub":
            raise PermissionError("只有插件扩展可创建试制区")
        if ctx.check_access:
            ctx.check_access()

    def create(plugin: str = "", *, restore: bool = False, submit=None, trash=None, review=None):
        from ..ui_trial import UITrial

        check_access()
        if review is not None:
            if plugin or restore or submit is not None or trash is not None or not isinstance(review, UITrial):
                raise ValueError("一次只能审核一个试制版本")
            return review._prepare_install(check_access)
        if submit is not None:
            return _send_studio(host, *submit)
        if trash is not None:
            if trash == "list":
                return UITrial.deleted()
            key, erase = trash
            return UITrial.recover(key, erase=erase)
        return UITrial.restore_all() if restore else UITrial(plugin)

    return create


def _plugin_entries(host: Any):
    """侧栏插件条目快照（已分组）+ 激活 / 迁移 / 弹出 + 固定标记读写。

    分组口径与 TabPanel 侧栏同源（registries/sidebar_entries），插件据此自行
    渲染「插件扩展」入口时不得重算 is_system / pin。
    """

    def api() -> dict:
        from ..sidebar_entries import (
            activate_sidebar_entry,
            collect_sidebar_entries,
            get_pinned_plugins,
            set_plugin_pinned,
        )

        def entries() -> list:
            """全量条目（常驻在前、组内已排序）；字段见 collect_sidebar_entries"""
            return collect_sidebar_entries()["entries"]

        def grouped() -> dict:
            """{"system": [...], "custom": [...]} 分组切片"""
            snap = collect_sidebar_entries()
            return {"system": snap["system"], "custom": snap["custom"]}

        def catalog() -> dict:
            """界面插件及其界面位置清单（带界面入口或声明布局服务的插件）。

            「位置」聚合全部 UI 扩展点、布局服务挂载（如聊天区浮层/桌面覆盖）
            与显式 UI 命令。插件扩展用它补全没有标准入口的界面改造/UI 插件。
            """
            from ..dependencies import ui_settings
            from ..plugin_places import collect_catalog

            return collect_catalog(ui_settings)

        def _run_ui_command(name: str) -> bool:
            """执行插件显式登记的 UI 命令（如 /orion），用于无独立入口的界面改造插件。"""
            if not name:
                return False
            try:
                from ..ui_plugin_registry import UIPluginRegistry

                from ..dependencies import ui_settings
                from ..plugin_places import collect_plugin_places

                registry = UIPluginRegistry.get_instance()
                spec = registry.get_ui_commands().get(name)
                if not isinstance(spec, tuple) or len(spec) < 3:
                    return False
                places = collect_plugin_places(registry).get(spec[2], [])
                if not ui_settings.layout_allowed_v1(spec[2], name, places):
                    return False
                if registry.get_ui_commands().get(name) is not spec:
                    return False
                handler = spec[1]
                if not callable(handler):
                    return False
                handler("")
                return True
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[plugin.entries] 执行 UI 命令 {name} 失败：{exc}")
                return False

        def activate(kind: str, key: str, context: Any = None) -> bool:
            """按条目类型激活（sidebar 回调 / window 开关 / card 开关 / layout 界面动作）"""
            if kind == "layout":
                return _run_ui_command(str(key or ""))
            base = {
                "window_id": getattr(host, "_window_id", None),
                "main_widget": host,
            }
            if isinstance(context, dict):
                base.update(context)
            return activate_sidebar_entry(kind, key, base)

        def icon_path(plugin_name: str) -> str:
            """插件当前主题图标路径（与 TabPanel 侧栏同源解析）"""
            try:
                from ..dependencies import ui_settings
                from ..qt.config import isDarkTheme

                icon_config = ui_settings.icon_paths(plugin_name)
                if not icon_config:
                    return ""
                return str(icon_config.get("dark" if isDarkTheme() else "light") or "")
            except Exception:  # noqa: BLE001
                return ""

        def pinned() -> list:
            return sorted(get_pinned_plugins())

        def popout(kind: str, key: str) -> bool:
            """浮动卡弹出独立窗口，已有窗口前置，重复调用不会把窗口关掉。"""
            if kind not in ("card", "window") or not key:
                return False
            try:
                from ..ui_plugin_registry import UIPluginRegistry

                registry = UIPluginRegistry.get_instance()
                window = registry.popout_card(key) if kind == "card" else registry.open_window(key)
                return window is not None
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[plugin.entries] 条目 {key} 弹出失败：{e}")
                return False

        def move(kind: str, key: str, container: str) -> bool:
            """位置菜单和拖放使用同一路径，侧栏项按明确的绑定查卡片。"""
            if kind not in ("card", "sidebar", "window"):
                return False
            try:
                from ..ui_plugin_registry import UIPluginRegistry

                registry = UIPluginRegistry.get_instance()
                if kind == "window":
                    return registry.move_window_to(key, container)
                card_id = registry.sidebar_card_id(key) if kind == "sidebar" else key
                return bool(card_id and registry.move_and_reveal_card(card_id, container))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[plugin.entries] 条目 {key} 迁移方位失败：{e}")
                return False

        def set_pinned(plugin_name: str, value: bool = True) -> list:
            """写固定标记并刷新主程序侧栏（返回新集合）"""
            fresh = set_plugin_pinned(plugin_name, value)
            try:
                from ..ui_plugin_registry import UIPluginRegistry

                UIPluginRegistry.get_instance().refresh_sidebar_launcher()
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[plugin.entries] 固定标记后刷新侧栏失败：{e}")
            return fresh

        def begin_drag(kind: str, key: str) -> bool:
            from PyQt5.QtCore import Qt
            from PyQt5.QtGui import QCursor
            from PyQt5.QtWidgets import QApplication

            from ..ui_plugin_registry import UIPluginRegistry

            if not QApplication.mouseButtons() & Qt.LeftButton:
                return False
            return UIPluginRegistry.get_instance().begin_entry_drag(_resolve_tab_window(), kind, key, QCursor.pos())

        return {
            "entries": entries,
            "grouped": grouped,
            "catalog": catalog,
            "activate": activate,
            "move": move,
            "begin_drag": begin_drag,
            "popout": popout,
            "icon_path": icon_path,
            "pinned": pinned,
            "set_pinned": set_pinned,
        }

    return api


def _host_raw(host: Any):
    return host


def _ui_diff_review(host: Any, ctx: Any):
    """在请求发起时绑定当前窗口、会话与主题。后台只处理统一补丁，不接收插件 HTML。"""

    def begin():
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("请在主线程发起差异审阅")
        import weakref
        from html import escape

        from PyQt5 import sip

        from ..utils.diff_html import DiffHtmlGenerator, _detect_light_theme

        manager = _resolve_tab_window()
        if host is None or manager is None or getattr(manager, "workbench_panel", None) is None:
            raise RuntimeError("当前窗口没有可用的工作台")
        if manager.get_current_window() is not host:
            raise RuntimeError("请切回原窗口查看差异")
        owner_ref, manager_ref = weakref.ref(host), weakref.ref(manager)
        session = host._current_session_id
        slot = ctx.plugin
        light = _detect_light_theme()

        def prepare(diff_text: str, *, title: str, project_root: str, details: str = ""):
            report = DiffHtmlGenerator.generate_html_report(diff_text, light=light)
            if details:
                # Git 提交信息等均为不可信文本。折叠详情，长提交消息不挤占代码区。
                summary, _, body = details.partition("\n")
                header = (
                    '<details style="padding:5px 12px;max-height:28vh;overflow:auto;flex:none">'
                    f'<summary style="cursor:pointer">{escape(summary)}</summary>'
                    f'<pre style="white-space:pre-wrap;user-select:text">{escape(body)}</pre></details>'
                )
                container = '<div class="content">'
                report = report.replace(container, container + header, 1)

            def present() -> bool:
                if threading.current_thread() is not threading.main_thread() or not _presentation_allowed(ctx):
                    return False
                owner, tm = owner_ref(), manager_ref()
                if owner is None or tm is None or sip.isdeleted(owner) or sip.isdeleted(tm):
                    return False
                if tm.get_current_window() is not owner or owner._current_session_id != session:
                    return False
                from ..widgets.diff_review_tab import DiffReviewTab

                DiffReviewTab.open_report(tm, owner, report, title, project_root, preview_slot=slot)
                return True

            return present

        return prepare

    return begin


def _app_restart(host: Any, ctx: Any = None):
    """重启宿主程序：拉起新进程并退出当前实例。

    返回 ``restart(message="") -> bool``：

    - 成功：当前实例随后退出，返回值一般来不及被插件读取
    - 失败：返回 False，调用方应恢复 UI 并自己提示用户

    必须**在主线程**调用（``restart_application`` 内部要拿 QApplication 并
    走 ``app.quit()``）。插件从后台线程请求时走 ui_bridge 的 ``run_on_main``
    投递，这里直接拒绝并记日志，避免 Qt 对象跨线程访问。
    """

    def restart(message: str = "") -> bool:
        from PyQt5.QtCore import QThread

        app = None
        try:
            from PyQt5.QtWidgets import QApplication

            app = QApplication.instance()
        except Exception:
            app = None

        if app is not None and QThread.currentThread() is not app.thread():
            logger.warning(
                f"[Capability:app.restart] plugin={getattr(ctx, 'plugin', '?')} "
                "在非主线程请求重启，已拒绝（需经 ui_bridge.run_on_main 投递）"
            )
            return False

        try:
            from ..utils.app_restart import restart_application

            ok = restart_application()
        except Exception as e:
            logger.error(f"[Capability:app.restart] 重启失败: {e}")
            return False

        if ok:
            logger.info(
                f"[Capability:app.restart] plugin={getattr(ctx, 'plugin', '?')} "
                f"已重启{('：' + message) if message else ''}"
            )
        return ok

    return restart


def register(registry) -> None:
    registry.register("app.restart", _app_restart, surface="ui", owner="qt_frontend")
    registry.register("stream.subscribe", _stream_subscribe, surface="ui", owner="qt_frontend")
    registry.register("stream.errors", _stream_errors, surface="ui", owner="qt_frontend")
    registry.register("window.focus_main", _window_focus_main, surface="ui", owner="qt_frontend")
    from .active_session import active_session, session_approval
    from .frontend_panels import panels, preferences
    from drifox_zero.capabilities import catalog

    from .slots import slots

    registry.register("plugin.preferences", preferences, surface="ui", owner="qt_frontend")

    # 旧进程在启动时冻结能力目录，新槽位随下次启动发布，不阻断其它服务的热更新。
    if catalog.get("ui.surfaces") is not None:
        from .surfaces import surfaces

        registry.register("ui.surfaces", surfaces, surface="ui", owner="qt_frontend")
    if catalog.get("ui.slots") is not None:
        registry.register("ui.slots", slots, surface="ui", owner="qt_frontend")
    registry.register("ui.panels", panels, surface="ui", owner="qt_frontend")
    registry.register("session.approval", session_approval, surface="ui", owner="qt_frontend")

    registry.register("session.active", active_session, surface="ui", owner="qt_frontend")
    registry.register("window.active", _window_active, surface="ui", owner="qt_frontend")
    registry.register("permission.control", _permission_control, surface="ui", owner="qt_frontend")
    registry.register("window.host", _window_host, surface="ui", owner="qt_frontend")
    registry.register("window.current", _window_current, surface="ui", owner="qt_frontend")
    registry.register("window.list", _window_list, surface="ui", owner="qt_frontend")
    registry.register("window.workbench", _window_workbench, surface="ui", owner="qt_frontend")
    registry.register("window.events", _window_events, surface="ui", owner="qt_frontend")
    registry.register("theme.read", _theme_read, surface="ui", owner="qt_frontend")
    registry.register("ui.icons", _ui_icons, surface="ui", owner="qt_frontend")
    registry.register("ui.session_preview", _ui_session_preview, surface="ui", owner="qt_frontend")
    registry.register("input.subscribe", _input_subscribe, surface="ui", owner="qt_frontend")
    registry.register("input.read", _input_read, surface="ui", owner="qt_frontend")
    registry.register("input.suggest", _input_suggest, surface="ui", owner="qt_frontend")
    registry.register("input.write", _input_write, surface="ui", owner="qt_frontend")
    registry.register("input.attach", _input_attach, surface="ui", owner="qt_frontend")
    registry.register("ui.notify", _ui_notify, surface="ui", owner="qt_frontend")
    registry.register("ui.widgets.edge_navigator", _ui_edge_navigator, surface="ui", owner="qt_frontend")
    registry.register("ui.diff.review", _ui_diff_review, surface="ui", owner="qt_frontend")
    registry.register("ui.dialog", _ui_dialog, surface="ui", owner="qt_frontend")
    registry.register("ui.clipboard.write", _ui_clipboard_write, surface="ui", owner="qt_frontend")
    registry.register("ui.url.open", _ui_url_open, surface="ui", owner="qt_frontend")
    from .local_provider import connect_local

    registry.register("ui.provider.connect_local", connect_local, surface="ui", owner="qt_frontend")
    registry.register("ui.settings.open", _ui_settings_open, surface="ui", owner="qt_frontend")
    registry.register("ui.settings.close", _ui_settings_close, surface="ui", owner="qt_frontend")
    registry.register("ui.post", _ui_post, surface="ui", owner="qt_frontend")
    registry.register("ui.tray.notify", _tray_notify, surface="ui", owner="qt_frontend")
    registry.register("project.roots", _project_roots, surface="ui", owner="qt_frontend")
    registry.register("ui.welcome.refresh", _welcome_refresh, surface="ui", owner="qt_frontend")
    registry.register("ui.card.show", _ui_card_show, surface="ui", owner="qt_frontend")
    registry.register("ui.card.hide", _ui_card_hide, surface="ui", owner="qt_frontend")
    registry.register("ui.artifacts.show", _ui_artifacts_show, surface="ui", owner="qt_frontend")
    registry.register("file.open", _file_open, surface="ui", owner="qt_frontend")
    registry.register("question.control", _question_control, surface="ui", owner="qt_frontend")
    registry.register("plugin.entries", _plugin_entries, surface="ui", owner="qt_frontend")
    registry.register("plugin.trial", _plugin_trial, surface="ui", owner="qt_frontend")
    registry.register("ui.exclusive", _ui_exclusive, surface="ui", owner="qt_frontend")
    registry.register(
        "ui.exclusive", _enter_exclusive, surface="ui", owner="qt_frontend", legacy_key="enter_exclusive_ui_mode"
    )
    registry.register(
        "ui.exclusive", _exit_exclusive, surface="ui", owner="qt_frontend", legacy_key="exit_exclusive_ui_mode"
    )
    registry.register("host.raw", _host_raw, surface="ui", owner="qt_frontend")

    try:
        from .ui_bridge import preheat_main_thread_dispatcher

        preheat_main_thread_dispatcher()
    except RuntimeError:
        pass
