"""会话显示、编辑与跨组件通知的共用入口。"""

from __future__ import annotations

import time
import weakref
from dataclasses import dataclass
from functools import partial
from typing import Callable

from loguru import logger
from PyQt5.QtCore import QRunnable

from ...qt.info_bar import InfoBarPosition
from ..tab_manager_window import TabManagerWindow


def _read_for_display(history, sid):
    from ...dependencies import history_edits

    return history_edits("navigation_record", sid, mode="display", history=history)


def _restore_for_display(backend, record, snapshot, prepared):
    restore = getattr(backend, "restore_history", None)
    if not callable(restore):
        return backend.resolve_session_for_runner(snapshot)
    ticket = record.get("_open_ticket")
    restored = restore(snapshot.session_id, ticket=ticket) if ticket else restore(snapshot.session_id)
    if prepared is not None:
        prepared.rebind(restored)
    return restored


def _guard_truncation(host, session, *, clear=False):
    """停止生成、写回历史均可能同步触发迟到的回复，先保护当前编辑。"""
    host._truncation_sentinel = {
        "session_id": session.session_id,
        "messages_len": 0 if clear else len(session.messages),
        "set_at": time.time(),
    }


def _edit_session(host, session, operation, **values):
    """有连接的窗口显式提交。离线预览只操作自己的展示对象。"""
    submit = getattr(_mw_attr(host, "backend"), "edit_session", None)
    if callable(submit):
        return submit(session, operation, **values)


def _commit_history(host, session, intent, *, flush_mode=None):
    """仅提供当前窗口的工作树及旧版模型显示信息，成功回执后更新缓存。"""
    from ...dependencies import history_edits

    persist = host._persist_authority()
    closing = intent == "close"
    # 空字符串是主仓库，关窗无需重复启动 Git。
    worktree = _mw_attr(host, "_last_known_worktree") if closing else None
    if worktree is None and (persist is not None or intent != "truncate"):
        worktree = host._get_current_worktree_path()
    providers = None
    if persist is None and closing:
        from ...dependencies import model_selection

        fields = ("模型名称", "模型列表", "display_name", "provider_name")
        catalog = {
            key: {field: info.get(field) for field in fields}
            for key, info in (_mw_attr(host, "_valid_configs") or {}).items()
        }
        providers = (catalog, _mw_attr(host, "_current_provider_name"), model_selection.history_target)
    receipt = history_edits(
        "commit_history", host.history_manager, session, persist=persist, project=host._current_project,
        worktree=worktree, intent=intent, flush_mode=flush_mode,
        local_team=host._team_kwargs_for_session if persist is None else None,
        providers=providers,
    )
    if receipt:
        host._current_session_id = receipt["sid"]
        host._session_dirty = False
    return receipt


def _mw_attr(widget, name, default=None):
    """安全读取 widget 实例属性（__dict__ 优先：PyQt __new__ 未初始化对象 getattr 会抛
    RuntimeError「super-class __init__() was never called」）。"""
    try:
        return widget.__dict__.get(name, default)
    except Exception:
        return default


def _bottom_notice(window, show, *args, **options):
    """多标签模式的提示统一挂在宿主底部，独立窗口使用自己的顶层窗口。"""
    parent = TabManagerWindow.get_instance() or window.window()
    return show(*args, parent=parent, position=InfoBarPosition.BOTTOM, **options)


class _WindowTask(QRunnable):
    """后台只执行计算，回传时检查窗口寿命。线程池排队期间不拥有窗口。"""

    def __init__(self, window, compute, deliver):
        super().__init__()
        self._window = weakref.ref(window)
        self._compute = compute
        self._deliver = deliver

    def _live_window(self):
        window = self._window()
        return window if window is not None and not window.__dict__.get("_is_destroyed") else None

    def start(self, pool, *priority):
        try:
            pool.start(self, *priority)
        except RuntimeError as exc:
            self._finish(None, str(exc))

    def run(self):
        if self._live_window() is None:
            return
        try:
            result = self._compute()
        except Exception as exc:
            self._finish(None, str(exc))
        else:
            self._finish(result, "")

    def _finish(self, result, error):
        window = self._live_window()
        if window is None:
            return
        try:
            self._deliver(window, result, error)
        except RuntimeError:
            pass  # Qt 已销毁信号的发送方。
        except Exception:
            logger.exception("主窗口后台任务结果投递失败")


@dataclass(slots=True, eq=False, weakref_slot=True)
class _HistoryLoadRequest:
    session_id: str
    on_ready: Callable | None
    message_id: str
    after_bind: Callable | None = None
    on_missing: Callable | None = None

    def start(self, window, prepare, deliver):
        """绑定回调可能引用整个窗口树，交给当前请求保管，线程池只保留弱引用。"""
        owner, pending = weakref.ref(window), weakref.ref(self)
        window._pending_history_load = self
        window._loading_session_id = self.session_id

        def current():
            host, request = owner(), pending()
            return host is not None and request is not None and host._pending_history_load is request

        def ready(host, result, error):
            deliver(host, pending(), result if current() else None, error)

        _WindowTask(window, partial(prepare, current), ready).start(window._gen_thread_pool, 1)


def _start_usage_snapshot(window, session, generation, session_id, *, reload=False):
    """圆环和历史卡片共用一次快照计算的输入格式。保留 API 计量来源的三态值。"""
    def deliver(host, result, error):
        signal = host._reload_ctx_ready if reload else host._ctx_usage_ready
        signal.emit(generation, session_id, result, error)

    try:
        compute = partial(
            window.backend.get_context_usage_snapshot,
            session,
            window._get_current_model_config(),
            api_prompt_tokens=int(getattr(session, "last_api_prompt_tokens", 0) or 0),
            api_message_count=int(getattr(session, "last_api_message_count", 0) or 0),
            from_api=getattr(session, "last_api_prompt_from_usage", None),
        )
    except Exception as exc:
        deliver(window, None, str(exc))
        return
    _WindowTask(window, compute, deliver).start(window._gen_thread_pool)
