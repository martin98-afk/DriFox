"""将命令和空闲事件映射到当前桌面会话。"""

import logging
import threading
from contextlib import contextmanager
from functools import partial
from weakref import ref

from .dependencies import action_queue, engine_session_events, event_bus

log = logging.getLogger(__name__)


def sid_of(window):
    manager = getattr(window, "session_manager", None)
    return getattr(manager.get_current_session(), "session_id", "") if manager else ""


def notice(window, text):
    if text:
        from .qt import info_bar

        info_bar.InfoBar.info(
            "会话", str(text), parent=window.window(), duration=6500, position=info_bar.InfoBarPosition.BOTTOM
        )


def dispatch_command(window, command, args):
    cb = engine_session_events.command_listener(command)
    if not cb:
        return False
    out = engine_session_events.invoke(cb, "command", command=command, session_id=sid_of(window), args=args)
    notice(window, out.get("notice"))
    if out.get("wake"):
        schedule(window)
    return bool(out.get("handled"))


def schedule(window):
    from PyQt5.QtCore import QTimer

    available = [(name, cb) for name, cb, caps in engine_session_events.listeners() if "session.send" in caps]
    if not available or not (sid := sid_of(window)):
        return
    token = getattr(window, "_reply_token", None)
    candidates = []
    for name, cb in available:
        out = engine_session_events.invoke(cb, "pending", session_id=sid)
        notice(window, out.get("notice"))
        if out.get("key") is not None:
            candidates.append((name, cb, sid, out["key"]))
    if not candidates:
        return

    # 同一窗口只保留一次重试。新请求可提前结束等待，销毁窗口时由 Qt 一起取消。
    timer = getattr(window, "_session_idle_timer", None)
    if timer is None:
        timer = window._session_idle_timer = QTimer(window)
        timer.setSingleShot(True)
        timer.timeout.connect(partial(_attempt_idle, ref(window)))
    window._pending_session_idle = token, sid, candidates
    if not timer.isActive() or timer.interval():
        timer.start(0)


def _attempt_idle(owner):
    window = owner()
    if window is None:
        return
    timer = window._session_idle_timer
    token, sid, candidates = window._pending_session_idle
    window._pending_session_idle = None
    if getattr(window, "_is_destroyed", False) or token is not window._reply_token or sid != sid_of(window):
        return
    entries_for = getattr(window, "_pending_entries_for", None)
    own_pending = entries_for(sid) if callable(entries_for) else window._pending_message_queue
    if window._is_streaming or window._deferred_send_pending or own_pending:
        return
    if getattr(window, "_pending_history_load", None) or getattr(window, "_pending_close_after_leave", False):
        return
    for ticket in candidates:
        if not engine_session_events.valid(ticket, sid):
            continue
        if window._worker_actually_busy() or any(
            item["payload"].get("expected_session_id") in (None, "", sid)
            for item in action_queue.get_action_queue().peek(window._window_id)
        ):
            # 校验期间可能再次唤醒，不要覆盖更新的票据。
            if window._pending_session_idle is None:
                window._pending_session_idle = token, sid, candidates
                timer.start(100)
            return
        name, cb, _, key = ticket
        out = engine_session_events.invoke(cb, "idle", session_id=sid, key=key)
        if not out.get("text"):
            continue
        try:
            window._on_send_clicked(
                "SessionIdle",
                hook_event="SessionIdle",
                preserve_input=True,
                ephemeral=True,
                session_ticket=ticket,
                session_input=engine_session_events.context_messages(name, out["text"], out.get("untrusted")),
            )
        except Exception:
            log.exception("空闲会话动作启动失败: %s", name)
        if not window._is_streaming:
            engine_session_events.invoke(cb, "rejected", session_id=sid, key=key)
        break


_shortcut_batch = threading.local()


@contextmanager
def batch_command_shortcuts():
    """命令变更事件仍逐条交付，最外层批次退出前同步更新 Qt 绑定。"""
    if hasattr(_shortcut_batch, "pending"):
        yield
        return
    _shortcut_batch.pending = False
    try:
        yield
    finally:
        pending = _shortcut_batch.pending
        del _shortcut_batch.pending
        if pending:
            _rebind_command_shortcuts(None)


def _rebind_command_shortcuts(_):
    """命令重载后重建全部窗口快捷键绑定 + 全局热键

    抽自 reload_all_commands 尾部，供全量/局部命令重载共用：
    - reload_all_commands（命令定义含 shortcut 变更时）
    - reload_agent_commands（agent 命令删除/更新后，保证移除残留快捷键绑定）
    """
    if hasattr(_shortcut_batch, "pending"):
        _shortcut_batch.pending = True
        return
    # 无 GUI 进程（测试/headless）守卫：TrayManager.get_instance() 会构造
    # QSystemTrayIcon，无 QApplication 时是 **native crash**（C 层直接崩进程），
    # try/except 拦不住——必须在任何 Qt 对象构造前返回。
    from PyQt5.QtWidgets import QApplication

    if not isinstance(QApplication.instance(), QApplication):
        log.debug("[Commands] 无 QApplication（headless 环境），跳过快捷键重绑定")
        return
    try:
        from . import main_widget as ui_chat_window
        from . import window_registry as ui_windows

        # ⚠️ 不能只 clear() 去重缓存：那只丢 Python 引用，QShortcut 的 Qt 父对象是
        # 顶层窗口，C++ 对象仍留在 QShortcutMap 中；重新注册即产生同键序列多套
        # QShortcut → Qt 判 ambiguous → activated() 永不触发 → 命令快捷键全灭。
        ui_chat_window.OpenAIChatToolWindow._destroy_all_command_shortcuts()

        # 同一顶层窗口的所有标签共享 QShortcut，激活时由窗口查找当前标签。
        rebuilt = set()
        for win in ui_windows.alive_window_instances():
            if win._is_destroyed:
                continue
            try:
                parent = win.window() or win
                if id(parent) in rebuilt:
                    continue
                win._register_command_shortcuts(force=True)
                rebuilt.add(id(parent))
            except (RuntimeError, AttributeError):
                pass
    except Exception:
        pass
    # toggle-window 等全局热键可能被用户插件覆盖，也要同步更新
    try:
        from .tray_manager import TrayManager

        tray = TrayManager.get_instance()
        tray._setup_global_hotkey()
    except Exception:
        pass


def _register_commands(_):
    from .ui_plugin_registry import UIPluginRegistry

    UIPluginRegistry.get_instance().re_register_all_commands()


def _reload_models(_):
    from .window_registry import alive_window_instances

    for window in alive_window_instances():
        if not window._is_destroyed:
            window._load_model_configs()


def _drop_workspace(payload):
    from .widgets.tab_manager_window import TabManagerWindow

    manager = TabManagerWindow.get_instance()
    if manager is not None:
        manager._drop_session_workspace_state(payload["session_id"])


def bind_notifications():
    bus = event_bus()
    listeners = {
        "command.definitions.changed": _register_commands,
        "command.bindings.changed": _rebind_command_shortcuts,
        "model.configs.changed": _reload_models,
        "session.workspace.removed": _drop_workspace,
    }
    for event, callback in listeners.items():
        bus.subscribe(event, callback)

    def dispose():
        for event, callback in listeners.items():
            bus.unsubscribe(event, callback)

    return dispose
