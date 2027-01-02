"""绑定、加载、归档会话，协调存储写入和状态恢复。"""

from __future__ import annotations

import contextlib
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import orjson as json
from loguru import logger
from PyQt5.QtCore import QEvent, Qt, QTimer
from PyQt5.QtWidgets import QApplication, QWidget

from ...dependencies import (
    base_settings,
    base_state,
    base_tokens,
    builtin_commands,
    chat_session,
    engine_messages,
    history_edits,
)
from ...qt.info_bar import InfoBar, InfoBarPosition
from ...session_client import display_state, session_ids
from ...utils.design_tokens import Animations
from ..message_card import MessageCard
from ..servo_features import history_frames_enabled
from ..tab_manager_window import TabManagerWindow, _defer_navigation_for_send
from ..ui_helpers import (
    add_message_to_layout,
    count_user_cards_in_layout,
    create_assistant_card_widget,
    create_new_session_state,
    create_session_from_record,
    find_last_assistant_card,
    find_user_round_index,
    init_after_loading_session,
    init_new_session_after_archive,
    invalidate_session_card_cache,
    is_session_empty,
    is_short_cached_history,
    is_widget_alive,
    post_append_user_message,
    save_or_archive_session,
    setup_user_card_signals,
)
from . import message_batches_mixin
from .session_support import (
    _bottom_notice,
    _edit_session,
    _guard_truncation,
    _HistoryLoadRequest,
    _mw_attr,
    _read_for_display,
    _restore_for_display,
)
from .team_state import _mw_team_current_session_id
from .window_host import ConversationHost

ChatSession = chat_session.ChatSession


def _restore_after_failed_switch(host, exc):
    # 索引命中后记录仍可能被删除。旧卡已经摘下，按仍然绑定的会话恢复显示和流式回调。
    logger.warning(f"[History] 切换会话失败，恢复当前视图: {exc}")
    active = host.session_manager.get_current_session()
    if active is not None:
        host.set_temp_scope(bool(active.is_temp))
        host._display_current_session()
        host._resume_session_stream_ui(active.session_id)
    InfoBar.warning("无法打开会话", "请刷新历史列表后重试。", parent=host.window())


def _fill_missing_providers(host, session):
    """关窗时只扫增量，旧数据中同一模型只查一次，无法消歧则留空。"""
    from ...dependencies import model_selection

    messages = session.messages
    cursor = getattr(session, "_provider_backfill_upto", 0)
    resolved = {}
    for i in range(cursor if cursor <= len(messages) else 0, len(messages)):
        msg = messages[i]
        if msg.get("role") != "assistant" or msg.get("provider_name") or not (model := msg.get("model_name")):
            continue
        if not isinstance(model, str) or not host._valid_configs:
            continue
        if model not in resolved:
            cid = host._current_provider_name
            target = model_selection.history_target(host._valid_configs, model, preferred=cid)
            if target:
                key = target[0]
                info = host._valid_configs[key]
                resolved[model] = info.get("display_name") or (key if key == cid else info.get("provider_name") or key)
            else:
                resolved[model] = None
        if display := resolved[model]:
            msg["provider_name"] = display
    session._provider_backfill_upto = len(messages)


def _save_local_session(host, session, *, closing: bool) -> bool:
    """离线窗口统一走同一条更新或新建路径，只允许更新会话自己的记录。"""
    history = host.history_manager
    sid = getattr(session, "session_id", None)
    if sid and sid != host._current_session_id:
        logger.warning(
            f"[HistorySave] 纠正过时会话 ID: cached={str(host._current_session_id)[:8]} "
            f"session={sid[:8]} window={getattr(host, '_window_id', '')}"
        )
    host._current_session_id = sid
    # 关窗可复用最后一次工作树探测，避免在主线程启动 Git。空字符串表示主仓库。
    worktree = getattr(host, "_last_known_worktree", None) if closing else None
    if worktree is None:
        worktree = host._get_current_worktree_path()
    messages = session.messages if closing else list(session.messages)
    common = {
        "compaction_state": getattr(session, "compaction_state", {}),
        "compaction_cache": getattr(session, "compaction_cache", {}),
        "system_prompt": getattr(session, "system_prompt", "") or "",
        "metadata": host._persistable_session_metadata(session),
        "worktree_path": worktree or "",
        **host._team_kwargs_for_session(session),
        **host._api_usage_kwargs(session),
    }
    pin = (
        not closing and getattr(session, "pin_on_first_save", False) is True and not getattr(session, "is_temp", False)
    )
    if sid is not None and history.update_session_by_id(sid, messages, **common):
        # 标题生成可能先创建历史，仍要向同一条记录补写置顶位。
        if pin and not history.set_session_pinned(sid, True):
            raise RuntimeError("新会话置顶失败")
    else:
        initial = {}
        edited = getattr(session, "user_edited_title", False)
        if not closing or edited:
            initial["title"] = getattr(session, "topic_summary", "") or ""
        if edited:
            initial["user_edited_title"] = True
        if pin:
            initial["pinned"] = True
        project = host._resolve_session_project_fallback(sid, host._current_project, session=session)
        if history.save_session(messages, session_id=sid, project=project, **initial, **common) is False:
            # 归档中或内容已释放，存储端会拒绝写入。保留脏标记与首次置顶请求。
            return False
    if pin:
        session.pin_on_first_save = False
    host._session_dirty = False
    return True


class HistorySessionMixin(ConversationHost):
    def _run_deferred_session_start_hook(self, session, ready):
        try:
            self.backend.trigger_session_start_hook(session)
        except Exception:
            logger.exception("后台执行 SessionStart hook 失败")
        finally:
            ready.set()

    def _schedule_session_send(self, session, assistant_card, user_card, callback):
        """下一拍发送；新页启动 hook 尚未完成时，仅延后这一轮的引擎调用。"""
        pending = self.__dict__.get("_session_start_hook_ready")
        if not pending or session is None or pending[0] != session.session_id or pending[1].is_set():
            QTimer.singleShot(0, callback)
            return

        ready = pending[1]
        token = self._reply_token
        deadline = time.monotonic() + 15

        def check():
            if self._is_destroyed:
                return
            if token is not self._reply_token:
                self._discard_deferred_cards(assistant_card, user_card)
                return
            if ready.is_set():
                callback()
            elif time.monotonic() >= deadline:
                logger.warning("SessionStart hook 仍未完成，放行本轮发送")
                callback()
            else:
                QTimer.singleShot(30, check)

        QTimer.singleShot(0, check)

    def _create_new_session(
        self,
        close_history: bool = False,
        force_in_place: bool = False,
        defer_session_start_hook: bool = False,
        keep_worktree: bool = False,
        handoff: dict | None = None,
        project_switch: bool = False,
        *,
        interactive: bool = False,
        target_scope: tuple[str, bool] | None = None,
        settled=None,
    ):
        """新建会话

        Args:
            close_history: 用户动作触发的新建会话（按钮/命令/历史页签/项目切换）
                          传 True：新建后收起工作台「历史会话」页签（新建 = 真切换，
                          页签让位；启动恢复路径不传，保持页签原状）。
            force_in_place: 流式中也强制**就地**新建（跳过 spawn_tab 流式保护）。
                          团队框「新建任务」专用：语义是全员就地清空当前窗口并留在
                          团队分组内，走 spawn_tab 会在团队外多出普通标签页，且新
                          run_id 只回写旧窗口（成员与分组错位）。
            defer_session_start_hook: [R5] 启动路径专用——create_session 用
                         trigger_hook=False 先建会话（可交互判定点不等 hook 同步段
                         实测 575ms），SessionStart hook 由后台线程补触发；用户
                         手动新建不传（保持同步 hook 原语义）。
            keep_worktree: 继承当前工作树（不显式回主仓库）——交接（handoff）
                         自动新建会话专用，否则上下文交接后会话跑到主树。
            handoff: 仅本次创建的目标会话可领取的交接正文。
            project_switch: 切项目时保留可见的原生首页，绑定新会话后再刷新项目相关内容。
            interactive: 用户新建入口；后台回执后再安装新会话。
        """
        import time as _time

        _t0 = _time.perf_counter()
        # 检查窗口是否仍然有效，防止在初始化期间窗口被关闭后继续执行
        if getattr(self, "_is_destroyed", False):
            logger.debug("[OpenAIChatToolWindow] Window destroyed before session creation, skipping")
            return
        try:
            from PyQt5 import sip

            if sip.isdeleted(self):
                logger.debug("[OpenAIChatToolWindow] C++ object deleted before session creation, skipping")
                return
        except Exception:
            pass

        # 🆕 用户动作触发的新建会话：历史页签让位。
        # 放在流式分支之前：流式下 spawn_tab 开新标签同样算「新建会话」动作，
        # 页签同样让位（启动恢复路径 close_history=False 不受影响）。
        # _close_history_panel 幂等：页签不是「历史会话」时为 no-op。
        if activation := self.__dict__.get("_history_activation_pending"):
            activation["next"] = lambda: self._create_new_session(
                close_history, force_in_place, defer_session_start_hook, keep_worktree, handoff, project_switch,
                interactive=interactive, target_scope=target_scope, settled=settled,
            )
            return
        if close_history:
            self._close_history_panel()

        # 🆕 流式保护：当前标签页正在流式输出时，新建会话改进入唯一新建页草稿，
        # 不强行停止当前对话（由 TabManagerWindow.enter_new_chat 承载；发消息后才出标签页）。
        # 例外：force_in_place（团队「新建任务」）——必须就地打断并清空，
        # 否则流式中的成员窗口都会跳去新建页。
        if self._is_streaming and not force_in_place:
            tm = TabManagerWindow.get_instance()
            if tm is not None:
                # 临时页内流式中新建会话：草稿继承临时属性（页内新建一律临时）
                new = tm.enter_new_chat(temp_scope=self.__dict__.get("_is_temp_scope", False))
                if new is not None:
                    return
            # TabManagerWindow 未就绪则降级原行为（原地停流新建）

        self._pending_history_load = None
        self._loading_session_id = ""
        self.__dict__.pop("_pending_history_message_id", None)
        # 原生首页只含狐狸和问候语。切回时可重新挂载，插件正文仍按新会话重建。
        keep_home = (project_switch or defer_session_start_hook) and self._can_keep_project_home()
        if not keep_home and not self._can_restore_native_home():
            self._invalidate_welcome_card()

        # 独占模式拦截已移除（用户决策 2026-08-21）：autoloop 运行卡（full 覆盖层）
        # 已物理替换发起 tab 的对话框，其他标签页不应被软件级限制阻断。
        # [统一会话] 旧会话正在流：新建会话不打断它——旧会话转后台（无头）跑完，
        # 事件照常进统一服务（活动条可选回切）；这里只复位窗口级流式展示状态。
        # 清空历史后窗口缓存可能为空。按 stop_streaming 实际作用的后端绑定判断，避免误停重发的轮次。
        previous_sid = getattr(self.backend, "selected_session_id", None) or self._current_session_id
        async_create = getattr(self.backend, "create_session_async", None) if interactive else None
        async_bind = getattr(self.backend, "bind_ui_session_async", None) if interactive else None
        async_new = callable(async_create) and callable(async_bind) and not handoff
        if async_new and previous_sid:
            # 显示态随服务事件更新；未知时不主动停止一个可能正运行的后端轮次。
            running = self.backend.display_state(previous_sid).get("pinned", self._is_streaming)
        else:
            running = bool(previous_sid and self._session_is_running(previous_sid))
        if running:
            self._set_ai_state("idle")
            try:
                self._dismiss_pending_overlay_cards()
            except Exception as exc:  # noqa: BLE001 - 收卡失败不拦新建会话
                logger.debug(f"[UnifiedSession] 新建会话收起等待浮层失败: {exc}")
        elif self._is_streaming and self.backend.engine_state:
            # 🐛 修复（切换项目/新建会话打断对话）：
            # 1) stop_streaming 返回的中断消息（partial 回复快照）必须应用回 session，
            #    否则被打断的会话缺最后部分回复（对齐 _stop_stream_for_actions /
            #    _on_stop_clicked 的成熟写法）。
            # 2) 主动复位 AI 状态为 idle：stop 后 worker 的 stream_finished 会被
            #    _on_worker_finished 因 is_streaming=False 忽略，_on_stream_finished
            #    永不触发 → _set_ai_state("idle") 永不执行 → TabPanel 边框动画
            #    停留在 streaming（"正在对话"模式不消失）。
            try:
                interrupted = self.backend.stop_streaming(timeout_ms=500)
                if interrupted:
                    self._apply_interrupted_messages_to_session(interrupted)
                    # 中断消息已应用到 session，确保后续 _auto_save_current_session 不跳过
                    self._session_dirty = True
            except Exception as e:
                logger.warning(f"[MainWidget] 新建会话停止流式失败: {e}")
            self._set_ai_state("idle")

        # 🛡️ 标记会话切换：stop_streaming 后 worker 仍可能在跨线程事件循环里
        # 投递 _on_messages_updated / _on_stream_finished / _do_post_stream_cleanup
        # 等旧回调。此时 _current_session_id 已被下方 create_session 更新到新会话，
        # 这些回调若继续执行会把旧会话的消息写到新会话，再被 _do_post_stream_cleanup
        # 错误地保存到切换后的新项目下，出现「同一对话在两个项目下都出现」的副本 bug。
        # 哨兵一直保持 True，直到下一次 _on_send_clicked 真正发起新会话的 AI 请求时清零。
        self._session_switched = True

        self._is_streaming = False
        self._toggle_send_stop(False)

        try:
            # [PERF H1] flush_mode="async"：主线程同步 flush 大会话 700ms+，
            # 后台非 daemon 线程写盘（退出 join + aboutToQuit sync flush 兑底）。
            self._auto_save_current_session(flush_mode="async")
        except Exception:
            logger.exception("Failed to auto-save current session before creating a new session")
        _t1 = _time.perf_counter()

        previous_session = self.session_manager.get_current_session()
        # 临时会话不落盘：新建会话前登记到保留表，切走后历史列表仍能显示与切回
        if async_new and target_scope is not None:
            self._remember_temp_session(previous_session, running_hint=running)
        else:
            self._remember_temp_session(previous_session)
        had_messages = bool(previous_session and previous_session.messages)
        if async_new:
            # 两次回执共享同一导航闸门；绑定成功前，输入和卡片仍归旧会话。
            from types import SimpleNamespace
            from weakref import ref

            from PyQt5 import sip
            from PyQt5.QtCore import QTimer

            pending = {"previous": previous_session, "next": None, "request": SimpleNamespace(session_id=None)}
            self._history_activation_pending = pending
            self._session_start_hook_ready = None
            self._pending_session_hook = True
            owner = ref(self)
            _t2 = _time.perf_counter()

            def live_view():
                view = owner()
                if (view is not None and not sip.isdeleted(view) and not view.__dict__.get("_is_destroyed")
                        and view.__dict__.get("_history_activation_pending") is pending):
                    return view
                return None

            def finish(view):
                view._history_activation_pending = None
                if next_action := pending["next"]:
                    QTimer.singleShot(0, next_action)

            def fail(view, error):
                try:
                    logger.warning(f"新建会话失败: {error}")
                    InfoBar.error("新建会话失败", "请重试。", parent=view.window())
                finally:
                    finish(view)
                    if settled is not None:
                        settled(None, error or RuntimeError("新建会话失败"))

            def created(session, error):
                if (view := live_view()) is None:
                    return
                view._pending_session_hook = False
                if error is not None or session is None:
                    fail(view, error)
                    return

                def selected(projection, select_error):
                    if (view := live_view()) is None:
                        return
                    # select 返回的 bool 是 runner 是否就绪，并非会话 ID 是否选中。
                    if (select_error is not None or not isinstance(projection, dict)
                            or view.backend.selected_session_id != session.session_id):
                        fail(view, select_error or "执行端未选中新会话")
                        return
                    try:
                        if defer_session_start_hook and target_scope is None:
                            import threading

                            ready = threading.Event()
                            view._session_start_hook_ready = (session.session_id, ready)
                            threading.Thread(
                                target=view._run_deferred_session_start_hook, args=(session, ready), daemon=True,
                            ).start()
                        view._reset_cards_for_new_session(
                            keep_home, previous_session=previous_session, running_hint=projection["old_pinned"],
                            known_ids=projection["session_ids"],
                        )
                        view._finish_new_session(
                            session, keep_home, had_messages, keep_worktree, handoff, project_switch,
                            (_t0, _t1, _t2, _time.perf_counter()), binding_projection=projection,
                        )
                        host = TabManagerWindow.get_instance()
                        if host and host.get_current_window() is view and (strip := getattr(host, "_activity_strip", None)):
                            strip.set_active_session(session.session_id)
                    except Exception as exc:
                        finish(view)
                        if settled is not None:
                            settled(None, exc)
                        logger.exception("新建会话投影失败")
                    else:
                        newer_navigation = pending["next"] is not None
                        finish(view)
                        if settled is not None:
                            settled(session, RuntimeError("已选择其他会话") if newer_navigation else None)

                try:
                    setup = {
                        "default_agent": base_settings().llm_primary_agent.value or "build",
                        "release_history": had_messages,
                        "previous_sid": previous_sid or "",
                    }
                    if target_scope is None:
                        view._mark_new_session_temporary(session)
                        view._prepare_new_session_model(session, keep_worktree, handoff, persist=False)
                        setup["model"] = session.metadata.get("model")
                    else:
                        project, temporary = target_scope
                        view._select_new_session_model()
                        view._store_window_model_for_session(session, persist=False)
                        setup.update(project=project or "默认项目", temporary=temporary,
                                     workdir_hint=view._current_workdir.get(project), model=session.metadata.get("model"))
                        if (not temporary and project != view._current_project
                                and view.__dict__.get("_team_agent_name")):
                            setup["shared_project_run"] = view.__dict__.get("_team_run_id") or ""
                            setup["shared_project_team"] = view.__dict__.get("_team_name") or "default"
                    async_bind(session.session_id, session, selected, new_session_setup=setup)
                except Exception as exc:
                    if live_view() is not None:
                        fail(view, exc)

            try:
                if target_scope is None and not defer_session_start_hook:
                    async_create(created)
                else:
                    async_create(created, trigger_hook=False)
            except Exception as exc:
                created(None, exc)
            return
        self._reset_cards_for_new_session(keep_home)
        _t2 = _time.perf_counter()
        # 🛡️ 标记待注入：create_session 内部会同步触发 SessionStart hook 并
        # 通过 _hook_messages_updated → _on_messages_updated 回传，此时
        # _session_switched=True 会误拦截合法输出。置此标记让 _on_messages_updated 放行。
        try:
            import threading as _threading

            if defer_session_start_hook and not handoff:
                session = self.backend.create_session(trigger_hook=False)
                ready = _threading.Event()
                self._session_start_hook_ready = (session.session_id, ready)
                _threading.Thread(
                    target=self._run_deferred_session_start_hook, args=(session, ready), daemon=True
                ).start()
            else:
                self._session_start_hook_ready = None
                self._pending_session_hook = True
                session = self.backend.create_session(handoff=handoff) if handoff else self.backend.create_session()
        finally:
            self._pending_session_hook = False
        self._finish_new_session(session, keep_home, had_messages, keep_worktree, handoff, project_switch,
                                 (_t0, _t1, _t2, _time.perf_counter()))
        if settled is not None:
            settled(session, None)

    def _reset_cards_for_new_session(self, keep_home, *, previous_session=None, running_hint=None, known_ids=None):
        if keep_home:
            # 布局里只有首页，摘下再挂回会打断狐狸动画和页签状态。
            self._reset_search_on_session_leave()
        elif previous_session is not None or known_ids is not None:
            self._park_or_cache_current_session_cards(previous_session=previous_session, running_hint=running_hint, known_ids=known_ids)
        else:
            self._park_or_cache_current_session_cards()
        # 清空批量渲染索引，避免虚拟滚动定时器触发时遍历到已移出布局的旧卡片产生虚假警告
        self._batch_cards = []
        self._message_batch = []
        # 旧的等高占位已经随卡片销毁或驻留。残留索引会让新卡误判该批已占用，
        # 下一次按角色补登记时把两张回复挤进同一批，离屏后也无法独立卸载。
        self._batch_placeholders = {}
        self._batch_placeholder_overhead = {}
        self._visible_batch_start = 0
        self._visible_batch_end = 0
        # 停止虚拟滚动定时器，防止 processEvents 或其他时机触发回收旧卡片
        self._virtual_scroll_timer.stop()


    def _mark_new_session_temporary(self, session):
        # 临时对话页：页内新建的会话标记临时（自动保存守卫链据此跳过落库）
        session.is_temp = bool(self.__dict__.get("_is_temp_scope", False))
        if session.is_temp:
            _edit_session(self, session, "temporary", enabled=True)


    def _prepare_new_session_model(self, session, keep_worktree, handoff, *, persist=True):
        # 交接延续原任务，包括只有 keep_worktree 标记的旧版交接。
        if not handoff and not keep_worktree:
            self._select_new_session_model()
        self._store_window_model_for_session(session, persist=persist)

    def _finish_new_session(
        self, session, keep_home, had_messages, keep_worktree, handoff, project_switch, timing, *, binding_projection=None,
    ):
        import time as _time

        _t0, _t1, _t2, _t3 = timing
        backend_bound = binding_projection is not None
        if not backend_bound:
            self._mark_new_session_temporary(session)
        # 💡 内存优化：释放旧会话在 HistoryManager 中的消息数据（可被 SQLite 恢复）
        # 在 create_session 之后执行，确保 _evict_if_needed 已淘汰旧会话
        self._current_session_id = session.session_id
        if binding_projection and "workdir" in binding_projection:
            self._apply_new_session_scope(session, binding_projection)
        self._interject_withdrawn_texts = set()
        # 团队会话化：新建会话 = 普通对话（团队投影/角色/权限在绑定引擎后恢复）
        # 输入框草稿按会话隔离：新会话无草稿则清空，已有草稿则恢复
        self._restore_input_draft_for_session(session.session_id)
        # [并发] 排队消息按 session_id 归属：切走不清（旧会话后台流结束自动续发），
        # 新会话不显示旧会话的排队（_refresh_queue_card 按当前会话过滤）。
        # 必须在 _current_session_id 更新之后刷新，否则过滤的仍是旧会话 id。
        self._refresh_queue_card()
        # 同步入口仍立即绑定；交互入口已获得执行端回执。
        if not backend_bound:
            self._prepare_new_session_model(session, keep_worktree, handoff)
        try:
            if not backend_bound:
                self.backend.bind_ui_session(session.session_id, session)
            self._publish_session_bound(session.session_id)
        except Exception as exc:  # noqa: BLE001 - 保持同步入口的原有降级行为
            logger.warning(f"[UnifiedSession] 新建会话绑定 UI 失败: {exc}")
        # 普通会话：清团队投影并恢复用户权限/默认智能体（引擎已绑定）
        if backend_bound:
            self._restore_normal_session_context(projected_agent=binding_projection["agent"])
        else:
            self._restore_normal_session_context()
        # 新会话无工作树关联：显式回主仓库。否则会继承上一会话的 cwd
        # （session scope 只改窗口缓存 + executor），新会话直接落在别人的
        # 独立工作树里。不在工作树中时本调用零开销直接返回。
        # 交接自动新建（keep_worktree）例外：上下文交接是同一任务延续，
        # 必须留在原子工作树，否则交接会话跑到主树。
        _wt_svc = self._worktree_service()
        if _wt_svc is not None and not keep_worktree and not (binding_projection and "workdir" in binding_projection):
            _wt_svc.on_session_loaded(self, {})
        self._history_preview_messages = None
        # 首次绑定助手可能同步创建首页。按此刻的布局判断，不能把刚装上的狐狸排入销毁队列。
        keep_home = self._can_keep_project_home() and is_session_empty(session)
        self._clear_chat_area(keep_home=keep_home)
        self._set_welcome_layout(True)
        self.title_edit.setText("新对话")
        self.node_preview.clear_nodes()
        # 新会话无用户消息，徽章应隐藏（clear_nodes 绕过了 _update_node_preview）
        self._update_history_questions_badge()
        if not backend_bound:
            self.backend.set_session_context(self._current_session_id)
        if self._question_floating_widget:
            self._question_floating_widget.clear()
        self._question_tool_call_id = None
        if self._permission_floating_widget:
            self._permission_floating_widget.clear()
        self._pending_permission_id = None
        if not backend_bound:
            self._load_agent_list()
            if had_messages:
                self._release_inactive_session_messages()
        _t4 = _time.perf_counter()

        logger.info(
            f"[Perf-CreateSession] "
            f"auto_save={(_t1 - _t0) * 1000:.0f}ms "
            f"cache_cards={(_t2 - _t1) * 1000:.0f}ms "
            f"backend_create={(_t3 - _t2) * 1000:.0f}ms "
            f"ui_cleanup={(_t4 - _t3) * 1000:.0f}ms "
            f"total={(_t4 - _t0) * 1000:.0f}ms"
        )

        # 同步对话框窗口标题（新会话默认名称如"对话 07-25 14:19"）
        self._sync_dialog_title()
        if keep_home:
            self._cancel_pending_welcome_render()
        elif (project_switch or self.__dict__.get("_welcome_rendered_once")) and self.isVisible():
            # 单窗口内新建必须在返回前补齐首页，不能走启动期去抖或多窗口错峰。
            self._show_initial_welcome()
        else:
            # 并发建窗仍错峰渲染，避免同一批创建多个网页。
            self._schedule_initial_welcome()
        self._refresh_context_usage_indicator()
        self._notify_history_data_changed(broadcast=had_messages or project_switch)
        if (host := TabManagerWindow.get_instance()) and host.get_current_window() is self:
            host._activate_new_session(self)

    def _apply_new_session_scope(self, session, projection):
        from .project_mixin import _refresh_project_icon

        previous = self._current_project
        project, workdir, temporary = projection["project"], projection["workdir"], projection["temporary"]
        self._new_session_context = (session.session_id, projection)
        self._current_project = project
        if not temporary:
            self._current_workdir[project] = workdir
        elif not self.__dict__.get("_is_temp_scope"):
            self._write_temp_owner(str(self._window_id))
        self._apply_temp_scope_projection(temporary, workdir, refresh_title=False)
        self._last_synced_wd_key = (project, workdir)
        self._project_label.setText(project)
        self._invalidate_welcome_card()
        self._update_branch(workspace_roots=projection["workspace_roots"])
        self._push_workbench_project(project, workdir)
        self._publish_project_changed(project, workdir)
        if project != previous:
            from ...dependencies import base_state

            base_state.set("current_project", project)
            if self._history_popup_card is not None:
                self._history_popup_card.set_current_project(project)
            _refresh_project_icon(self, project)
            if group := projection.get("shared_project"):
                self._notify_shared_project_receivers(previous, project, group)

    def _release_inactive_session_messages(self):
        """释放非活跃会话在 HistoryManager 中的消息数据。

        从长对话新建会话后，旧会话的消息数据仍缓存在 HistoryManager._history_sessions
        中占用内存。将其标记为可释放（messages 置空），后续访问时从 SQLite 按需重载。

        [MEM] 批 IV：实现委托给 HistoryManager.release_messages_except（唯一
        权威释放入口，pending 竞态守卫 / 释放态标记均内聚在那里），本方法只
        负责「活跃集合 = 本窗口 SessionManager 当前持有」的调用适配。
        """
        if not hasattr(self, "session_manager") or not self.session_manager:
            return
        hm = getattr(self, "history_manager", None)
        if hm is None or not hasattr(hm, "release_messages_except"):
            return
        active_ids = set(session_ids(self.session_manager))
        released = hm.release_messages_except(active_ids)
        if released:
            logger.debug(f"[Memory] 已释放 {released} 个非活跃会话的消息数据")

    def _publish_session_bound(self, session_id: str) -> None:
        """新建、切换、分支及移除后的重置共享同一绑定通知。"""
        previous = self.__dict__.get("_last_bound_session_id", "")
        if not session_id or previous == session_id or self.backend.selected_session_id != session_id:
            return
        from ...dependencies import base_events, event_bus

        self._last_bound_session_id = session_id
        event_bus().publish(
            base_events.EV_SESSION_BOUND,
            session_id=session_id,
            prev_session_id=previous,
            window_id=str(self.__dict__.get("_window_id") or ""),
        )

    def _display_current_session(
        self, *, history_first_paint: bool = False, prepared_history=None, previous_frame=None, backend_bound=False
    ):
        self._pending_history_load = None
        self._loading_session_id = ""
        # 驻留恢复标记只在本次切换内有效：清掉上一轮遗留（随后由
        # _restore_kept_session 按本次命中重新写入）。
        self._pending_kept_restore = None
        # 会话切换：撤销条目绑定在具体 session 上，跨会话一律失效
        # （本方法是所有会话加载路径的汇聚点，在此兜底即可覆盖全部调用方）
        self._clear_undo_store_for_session_switch()
        self._hide_first_run_guide()
        # [首屏一次显示] 上一轮等待（若有）立即撤罩作废：旧回调不得揭示新会话。
        # 放在本方法入口 = 覆盖缓存恢复 / 空会话 / 保留会话等全部早退分支。
        self._cancel_history_first_paint()

        session = self.session_manager.get_current_session()
        if not session:
            self._clear_chat_area()
            # 🐛 修复（工作台刷新不及时）：会话显示出口同步刷新工作台，
            # 否则切换会话后各页仍显示上一会话的数据。
            # _push_workbench_updates 自带活跃窗口隔离（非活跃窗口跳过）与
            # 面板不可见零开销（refresh_workbench 首行 return），可安全调用。
            self._push_workbench_updates()
            self._refresh_cache_stats()
            return

        if self.__dict__.get("_displayed_session_id") not in (None, session.session_id):
            self._reset_search_on_session_leave()

        self.title_edit.setText(self._get_session_display_title(session))
        # 同步对话框窗口标题（便于 Windows 任务栏区分各窗口）
        self._sync_dialog_title()

        # 关键修复：同步 _current_session_id 与实际显示的会话
        self._current_session_id = session.session_id
        # 输入框草稿按会话隔离：切到本会话时恢复其缓存文本（无草稿清空）
        self._restore_input_draft_for_session(session.session_id)
        withdrawn = self.__dict__.setdefault("_withdrawn_by_session", {})
        self._interject_withdrawn_texts = withdrawn.get(session.session_id, set())
        # Only the async navigation's current, explicitly idle view may avoid
        # querying an empty stash. Presence/unknown still uses the authoritative
        # recovery command; stop/terminal handling keeps the original path.
        idle = display_state(self.backend, session.session_id).get("idle_restore") if backend_bound else None
        if not isinstance(idle, dict) or idle.get("recovered") is not False:
            self._restore_recovered_interjects()
        # 排队消息按会话归属：切会话后按新会话重建队列卡（条目/显隐都按当前会话过滤）
        self._refresh_queue_card()
        # [并发] 模型选择按会话：切会话优先按会话元数据恢复，不沿用上一个会话的模型
        try:
            self._follow_session_meta_model(session)
        except Exception as exc:  # noqa: BLE001 - 模型恢复失败不拦会话显示
            logger.debug(f"[UnifiedSession] 会话模型恢复失败: {exc}")
        # [统一会话] UI 绑定当前会话：组件就绪时切/建该会话 runner 引擎；
        # 切走会话由 backend 自动转无头继续流（不停止其 run）。
        try:
            if not backend_bound:
                self.backend.bind_ui_session(session.session_id, session)
            self._publish_session_bound(session.session_id)
        except Exception as exc:  # noqa: BLE001 - 绑定失败不拦会话显示
            logger.warning(f"[UnifiedSession] 绑定 UI 会话失败: {exc}")
        # 会话切换后同步刷新缓存命中统计（按会话隔离，无数据归零，防串台/残留）
        self._refresh_cache_stats()
        # 会话级角色同步（引擎已就绪）：团队会话按会话 metadata.agent；
        # 普通会话消费引擎未就绪期的暂存切换（_pending_agent_switch）。
        try:
            from ...dependencies import tools_team_members

            _sess_agent = tools_team_members.session_agent(session)
        except Exception:  # noqa: BLE001
            _sess_agent = ""
        try:
            if _sess_agent:
                if self.__dict__.get("_current_agent", "") != _sess_agent:
                    self._on_agent_changed(_sess_agent, defer=False)
            else:
                self._apply_pending_agent_switch()
        except Exception:  # noqa: BLE001
            logger.exception("[UnifiedSession] 会话角色同步失败")
        if (host := TabManagerWindow.get_instance()) and host.get_current_window() is self:
            host._sync_team_tray()

        if self._welcome_layout_active and any(
            m.get("role") in ("user", "assistant") and not engine_messages.is_hook_message(m) for m in session.messages
        ):
            self._hide_welcome_cards()
        elif not self._welcome_layout_active:
            # 历史间切换仍可能恢复不同高度的草稿或附件。先取得真实视口再恢复阅读位置。
            self._sync_session_layout()

        if self.__dict__.get("_displayed_session_id") != session.session_id:
            self._save_session_reading_position()
        if self._restore_cached_session_cards(session):
            self._update_node_preview()
            self._refresh_context_usage_indicator()
            # 恢复缓存卡片后，多次滚动确保在底部
            self._scroll_to_bottom(sticky_ms=900)
            # 🐛 修复（工作台刷新不及时）：缓存恢复也是一次会话切换，同步刷新工作台
            self._push_workbench_updates()
            return

        # [A3-C] 方案 C：切回保留期未过期的会话 → 零重建恢复
        # 驻留恢复会把保留卡片前置插回布局；若当前布局还停在上一会话（如
        # 历史合并条目直连 _load_session_from_record，不经
        # _switch_to_session_by_id 的停车/销毁步骤），旧会话卡片会留在新会话
        # 下方一起显示（切到 B 却同时看到 A 的消息）。命中驻留前先按既有链路
        # 把上一会话停车/清理，保证恢复时布局只属于目标会话。
        if session.session_id in (self.__dict__.get("_kept_session_tabs") or {}) and self.__dict__.get(
            "_displayed_session_id"
        ) not in (None, session.session_id):
            self._park_or_cache_current_session_cards()
        if self._restore_kept_session(session.session_id):
            position = self._saved_session_reading_position(session.session_id)
            if not self._restore_session_reading_position(position):
                # 没有可恢复的离底阅读位置（切走时贴底跟随）或位置已失效：
                # 驻留树恢复后滚动条 value 仍是上一个会话的残留值，补一次贴底
                # 校准，不等下一次高度事件（后台静默时可能永远不来）。
                self._reset_bottom_follow()
                self._calibrate_scroll_on_reshow()
            if self._batch_placeholders:
                # 驻留时可能还没补齐首屏。切回后滚动值未必变化，布局更新后主动检查一次。
                self._scroll_sync_timer.start(0)
            if previous_frame is not None:
                self._history_first_paint_gate().transition_to_ready(previous_frame)
            self._update_node_preview()
            self._refresh_context_usage_indicator()
            self._push_workbench_updates()
            return

        # [A3-C] 方案 C：切走时保留最近一个会话的卡片（keep>0 才生效）。
        # 返回 False = 未保留（keep=0 或无可保留内容）→ 走原销毁链，逐字节等价。
        if not self._keep_previous_session_tab():
            self._clear_chat_area()
        self._history_window_active = False
        self._history_loaded_start = 0
        self._history_has_more_before = False
        # 项目/团队切换回调可能已替换会话或更新消息，只接收同一快照的结果。
        if prepared_history is not None and prepared_history.matches(session):
            self._message_batch = prepared_history.batches
            self._prepared_history = prepared_history
            self._update_history_questions_badge(previews=prepared_history.previews)
        else:
            self._prepared_history = None
            # 阅读位置、历史刻度和滚动占位都使用全会话批次序号。先从内存中的
            # 同一份会话建立索引，再按可见窗口建卡，避免按原始消息数切断工具轮次。
            self._message_batch = engine_messages.group_messages_for_display(
                session.messages, compaction_cache=getattr(session, "compaction_cache", None)
            )
        # 新会话的布局已清空。先前的占位可能已析构，或属于保留中的另一会话。
        self._batch_placeholders = {}
        self._batch_placeholder_overhead = {}
        self._history_drag_full = False
        self._thumb_dragging = False
        self.__dict__.pop("_history_thumb_grip", None)
        self.__dict__.pop("_held_thumb_value", None)
        # 初始化 batch_cards：每个batch对应一个卡片列表，None表示已回收
        self._batch_cards = [None] * len(self._message_batch)
        # 已校验的历史快照连同轮次索引一起接管，避免主线程再次遍历整段历史。
        if self._prepared_history is not None:
            self._question_batch_index = self._prepared_history.batch_index
            self._user_prefix_cache = self._question_batch_index.prefix
        else:
            self._build_user_prefix_cache()
        self._visible_batch_end = len(self._message_batch)
        self._visible_batch_start = max(0, self._visible_batch_end - self._initial_visible_batch_count)

        if not self._message_batch:
            # 🛡️ 关键修复：切到空会话（含撤销至空 / _switch_to_session_by_id 切到空会话）
            # 时，卡片内的 recent_sessions 列表可能已变化（如刚新建的会话尚未进入旧快照）。
            # 必须主动失效缓存，否则 _get_or_create_welcome_card 命中旧缓存返回陈旧
            # 「最近会话」列表（见 _invalidate_welcome_card 契约）。
            # 该分支是所有「显示欢迎卡片」路径的汇聚点，在此失效即可覆盖
            # _switch_to_session_by_id 等全部调用方，无需在每处重复失效。
            self._invalidate_welcome_card()
            self._show_initial_welcome()
            # 🐛 修复（工作台刷新不及时）：切到空会话也需刷新工作台（清掉上一会话数据）
            self._push_workbench_updates()
            return

        # [首屏一次显示] 历史重建：先在聊天区上罩，等屏内正文落地 + 几何稳定 +
        # 贴底后一次揭示（缓存恢复 / 空会话 / 保留会话在上面已早退，不受影响）。
        position = self._saved_session_reading_position(session.session_id) if history_first_paint else None
        if position is not None and position[0] < self._visible_batch_start:
            # 阅读点在远处：整段先占位，首批网页预算留给真正要显示的内容。
            self._visible_batch_start = self._visible_batch_end
        if history_first_paint:
            self._begin_history_first_paint(session.session_id, previous_frame)
        first_run = 0
        if history_first_paint and position is None and history_frames_enabled():
            from ..history_prefetch import initial_run

            first_run = initial_run(self)
        if first_run:
            self._visible_batch_start = min(self._visible_batch_start, self._visible_batch_end - first_run)
            self._load_message_batch(initial=True, first_run=first_run)
        else:
            self._load_message_batch(initial=True)
        self._restore_session_reading_position(position)
        # 🐛 修复（工作台刷新不及时）：会话显示完成的统一出口，按新 session_id
        # 重拉工作台数据（_load_session_from_record / _create_new_session /
        # _switch_to_session_by_id 等所有加载路径都经过本方法，无需逐处补刷）
        self._push_workbench_updates()

    def _get_current_user_round_index(self) -> int:
        """获取当前 user message 应该是第几个 user（从 0 开始）
        基于session消息计算，而非布局中渲染的卡片数量，避免动态加载导致索引错误

        口径：与 _is_hook_message 一致——流式 hook 注入的团队邮件不算 round（
        它不渲染卡片/刻度）；非流式的普通任务邮件是真实用户消息，照常占 round。
        必须与 get_user_round_ranges / _message_batch 的 user 批次数严格一致。
        """
        session = self.session_manager.get_current_session()
        if session:
            return sum(
                1 for msg in session.messages if msg.get("role") == "user" and not engine_messages.is_hook_message(msg)
            )
        # fallback: 从布局计数
        return count_user_cards_in_layout(self.chat_layout)

    def _find_user_round_index_for_card(self, card: MessageCard) -> Optional[int]:
        """定位 user card 对应的 round_index（虚拟滚动安全）

        ⚠️ 唯一可信数据源是 ``_message_batch`` + ``card._message_index``：
        卡片所属批次被虚拟滚动回收后，``_batch_cards[batch_idx]`` 变成 None
        （只留等高占位），此时按布局遍历数 user 卡会漏掉全部已回收批次，
        算出的 round_index 严重偏小。

        2026-11-05 真机事故（会话 c9b78296）：23:16:28 一次性回收 14 个离屏
        批次后，撤销 23:17 的 user 卡，布局遍历只数到 5（真实 22），
        ``_truncate_session_from_user_round`` 从第 5 轮起截断 → 172 条消息
        （含整段团队汇报与会话产出）被静默删除且无二次确认。

        定位顺序：
        1. ``card._message_index`` 直接命中（渲染/重建路径都会写该字段）
        2. ``_batch_cards`` 反查（覆盖 _message_index 缺失的老卡片）
        均失败返回 None —— 调用方按「无法定位」处理，**不得**再降级按布局计数。
        """
        # 路径 1：卡片自带的批次下标（虚拟滚动不影响该字段）
        batch_idx = getattr(card, "_message_index", None)
        if isinstance(batch_idx, int) and 0 <= batch_idx < len(self._message_batch):
            batch = self._message_batch[batch_idx]
            if batch and batch[0].get("role") == "user":
                return self._get_user_round_index_for_batch_index(batch_idx)

        # 路径 2：_batch_cards 反查（仅覆盖仍持有卡片对象的批次）
        for batch_idx, cards in enumerate(self._batch_cards):
            if not cards:
                continue
            if batch_idx >= len(self._message_batch):
                continue
            for widget in cards:
                if widget is card:
                    return self._get_user_round_index_for_batch_index(batch_idx)
        return None

    def _find_user_round_index_from_session(
        self,
        session,
        user_text: str,
        timestamp: str,
        source_message: Optional[dict] = None,
    ) -> Optional[int]:
        """
        从 session 数据中找到 user 消息对应的 round_index。

        通过在 session.messages 中定位 user 消息，然后计算它是第几个 user。

        Args:
            session: ChatSession 对象
            user_text: 卡片上显示的文本
            timestamp: 卡片时间戳
            source_message: 卡片持有的消息源（提供 ts_ms 时做毫秒级精确定位）

        Returns:
            round_index 或 None
        """
        found = find_user_round_index(session, user_text, timestamp, source_message)
        return found if isinstance(found, int) and found >= 0 else None

    def _invalidate_current_session_card_cache(self):
        invalidate_session_card_cache(self.session_manager.get_current_session(), self._session_card_cache)

    def _discard_empty_session_history(self, session):
        """移除空会话的历史记录，保留当前草稿及撤销栈。"""
        session._has_user_message_cached = False
        removed = not self.history_manager or self.history_manager.delete_history_by_id(
            session.session_id, missing_ok=True
        )
        session._empty_history_cleanup_pending = not removed
        self._session_dirty = not removed
        if not removed:
            logger.warning(f"[History] 空会话清理失败，保存时重试: {session.session_id}")
            return
        self._current_session_id = None
        if not getattr(self, "_is_destroyed", False):
            self._notify_history_data_changed()
            self._refresh_chat_tree()

    def _persist_session_after_mutation(self):
        session = self.session_manager.get_current_session()
        if not session:
            return

        _guard_truncation(self, session)
        self._session_dirty = True
        session.set_messages(session.messages, preserve_compaction=False)
        _edit_session(self, session, "replace_messages", messages=session.messages)
        if is_session_empty(session):
            self._discard_empty_session_history(session)
            return
        try:
            if self.history_manager and self._persist_authority(session, mode="truncate") is None:
                self._current_session_id = save_or_archive_session(
                    self.history_manager, session, self._current_session_id, project_fallback=self._current_project
                )
                self._session_dirty = False
        except OSError as error:
            logger.warning(f"[History] 截断保存失败，保留编辑以便重试: {session.session_id} {error}")
            if not getattr(self, "_is_destroyed", False):
                self._report_history_write_failure()

    def _sync_current_assistant_card_ref(self):
        self._current_assistant_card = find_last_assistant_card(self.chat_layout)

    def _finalize_local_session_mutation(self, *, reset_backend=True):
        self._invalidate_current_session_card_cache()
        self._history_preview_messages = None
        session = self.session_manager.get_current_session()
        # 清空/截断/删除/撤销消息后，历史里的项目上下文注入随之消失，
        # 清掉该会话的去重指纹，下一次发送才会重新注入（含多工作区列表）。
        backend = getattr(self, "backend", None)
        reset_dedup = getattr(backend, "reset_project_context_dedup", None)
        if reset_backend and session and getattr(session, "session_id", "") and callable(reset_dedup):
            reset_dedup(session.session_id)

        # [DEBUG-diagnose-welcome] 诊断欢迎卡片显示问题
        _diag_session_empty = is_session_empty(session)
        _diag_msg_count = len(session.messages) if session else 0
        logger.info(
            f"[DEBUG-diagnose-welcome] _finalize_local_session_mutation: session_empty={_diag_session_empty}, msg_count={_diag_msg_count}"
        )

        if _diag_session_empty:
            logger.info("[DEBUG-diagnose-welcome] Session is empty, will show welcome card")
            self._clear_chat_area()
            self.node_preview.clear_nodes()
            self._current_assistant_card = None
            # 🛡️ 失效欢迎卡片缓存：会话被改空（撤销/截断）后历史数据已变化，
            # 否则 _get_or_create_welcome_card 命中旧缓存 → "最近会话" 停留在旧快照。
            self._invalidate_welcome_card()
            logger.info("[DEBUG-diagnose-welcome] Before _show_initial_welcome")
            self._show_initial_welcome()
            logger.info("[DEBUG-diagnose-welcome] After _show_initial_welcome")
            self._refresh_context_usage_indicator()
            # 会话被删/撤销至空：此分支不经过 _update_node_preview，需显式刷新
            # 历史问题徽章，否则徽章会残留删除前的旧计数（count=0 时应隐藏）。
            self._update_history_questions_badge()
            return

        logger.info("[DEBUG-diagnose-welcome] Session is NOT empty, skipping welcome card")
        self._sync_current_assistant_card_ref()
        self._update_node_preview()
        self._refresh_context_usage_indicator()

    def _on_clear_shortcut(self):
        if getattr(self, "_is_destroyed", False):
            return
        session = self.session_manager.get_current_session()
        if not session:
            return
        if self._is_streaming:
            _guard_truncation(self, session, clear=True)
            self._on_stop_clicked()
        session.clear()
        self._message_batch = []
        self._batch_cards = []
        self._build_user_prefix_cache()
        self._persist_session_after_mutation()
        self._finalize_local_session_mutation()

    def _fade_in_new_card(self, card) -> None:
        """[ANIM #A1] 新轮次首卡淡入（ENTER_MS/OutCubic），消灭「凭空出现」。

        仅追加路径的每轮首卡调用（节流见 _add_chat_widget）；动画结束移除
        opacity effect——常驻 effect 会禁用部分渲染优化，且对 WebEngine 卡
        有合成限制。全程吞 RuntimeError：卡片在动画启动前被回收不致命。
        """
        try:
            from ...utils.design_tokens import fade_in_widget

            # 原生消息创建时已经开始淡入。仅给没有效果的卡片补入场，
            # 不覆盖插件效果，也不让 finished 闭包把已回收的卡片留到下一轮。
            if card.graphicsEffect() is None:
                fade_in_widget(card, Animations.ENTER_MS)
        except RuntimeError:
            pass  # 卡片在动画启动前被回收/销毁

    def _on_chat_viewer_ready(self) -> None:
        card = self.sender()
        if isinstance(card, MessageCard) and not card._viewer_async_height and self.chat_container.isVisible():
            self.chat_layout.activate()
            QApplication.sendEvent(self.chat_scroll_area, QEvent(QEvent.LayoutRequest))

    def _add_chat_widget(self, widget: QWidget, insert_index: Optional[int] = None):
        if getattr(self, "_is_destroyed", False):
            return
        self._hide_first_run_guide()
        if isinstance(widget, MessageCard):
            if widget.role == "welcome":
                self._set_welcome_layout(True)
                self._welcome_footer.attach(widget)
            elif self._welcome_layout_active:
                self._hide_welcome_cards()
        add_message_to_layout(widget, self.chat_layout, is_widget_alive, insert_index=insert_index)
        if isinstance(widget, MessageCard):
            try:
                widget.heightChanged.disconnect(self._on_message_card_height_changed)
            except Exception:
                pass
            widget.heightChanged.connect(self._on_message_card_height_changed)
            if widget.role == "assistant":
                with contextlib.suppress(TypeError):
                    widget.lazyRenderCompleted.connect(self._on_chat_viewer_ready, Qt.UniqueConnection)
            try:
                widget.groupToggleRequested.connect(self._on_message_group_toggle, Qt.UniqueConnection)
            except TypeError:
                pass  # 卡片重新插入列表时已连接
            # 🐛 修复：只在 resize 周期**真的在飞行**时才把新卡片置为占位。
            # 仅凭 _resize_preview_active（可能泄漏）会让新卡片永久空白。
            if self._resize_preview_active and self._is_resize_cycle_active():
                widget.set_resize_preview_mode(True)
            # 🐛 修复：新增卡片宽度同样用 viewport 直接推算，避免 parent.width()
            # 被 chat_container 撑大后返回旧大值（与 _sync_visible_cards_on_scroll 一致）。
            self._sync_single_card_width(widget)

        # 🔧 内存修复：添加新卡片后触发虚拟滚动回收，
        # 否则离屏的旧 MessageCard（含 QWebEngineView）仅在手动滚动时才被回收，
        # 长时间主动聊天会导致大量卡片堆积在布局中，WebEngine 内存持续增长
        self._virtual_scroll_timer.start()

        # [ANIM #A1] 新消息卡淡入：仅「追加路径 + 每轮首卡」——显式 insert_index
        # 是历史批次重建/占位重插，整批淡入反而怪；同轮后续卡（user+assistant
        # 共享 _message_index=轮次号）直插防连环闪。
        if insert_index is None and isinstance(widget, MessageCard):
            round_key = getattr(widget, "_message_index", None)
            if round_key is not None and round_key != getattr(self, "_last_fade_round_key", object()):
                self._last_fade_round_key = round_key
                self._fade_in_new_card(widget)

        # [PERF] 非懒渲染卡片加入懒渲染队列（如欢迎卡片 P0 优化后走此路径）
        if isinstance(widget, MessageCard) and not getattr(widget, "_lazy_rendered", True):
            if widget not in self._pending_lazy_cards:
                self._pending_lazy_cards.append(widget)
            if not self._lazy_batch_timer_active:
                self._lazy_batch_timer_active = True
                gate = self.__dict__.get("_history_first_paint_controller")
                if self._loading_session or (gate is not None and gate.is_waiting):
                    # 尾批出队后首屏可能还没填满。视口内占位补建也不能走普通追加的 200ms 延时。
                    # 零延时回调会和切换会话的同步建卡挤在同一次事件分发中。
                    # 让已排队的输入与绘制先有机会执行，再渲染第一批正文。
                    delay = 1
                elif self.__dict__.get("_seeding_history") or self._has_recent_user_scroll_input():
                    delay = 0
                else:
                    delay = 200
                message_batches_mixin._schedule_lazy_batch(self, delay)

    def _archive_history_session(self, index: int):
        """兼容入口：``index`` = 历史卡片列表（插件页签）内的位置。

        🛡️ 卡片列表经项目筛选 / 团队合并 / 置顶重排，与 HistoryManager 全量
        列表不同源；index 只在此层解析成 session_id，真实归档走
        ``_archive_session_by_id``。跨层传 index 会归档到错误会话。
        """
        card = self._history_popup_card
        session_record = card.get_history_at_index(index) if card is not None else None
        if not session_record:
            return
        self._archive_session_by_id(session_record.get("session_id"))

    def _remove_current_chat(self, session_id: str, *, permanent: bool):
        """从标题栏移除当前会话。弹窗期间可能已切换会话或开始生成。"""
        if permanent:
            from ..common_dialogs import ConfirmDialog

            dialog = ConfirmDialog(
                title="删除聊天",
                content=f"确定永久删除「{self.title_edit.text()}」吗？此操作无法撤销。",
                confirm_text="删除",
                parent=self.window(),
            )
            dialog.confirmed.connect(lambda: self._finish_removing_current_chat(session_id, permanent=True))
            dialog.exec_()
            dialog.deleteLater()
        else:
            self._finish_removing_current_chat(session_id, permanent=False)

    def _finish_removing_current_chat(self, session_id: str, *, permanent: bool):
        session = self.session_manager.get_current_session()
        if not session or session.session_id != session_id or self._is_streaming:
            return
        if permanent:
            removed = self.history_manager.delete_history_by_id(session_id)
            if removed:
                if self.backend.file_recorder:
                    self.backend.file_recorder.clear_session(session_id)
                self._drop_session_workspace_states([session_id])
                self._reset_after_chat_removal()
                self._notify_history_data_changed()
        else:
            self._auto_save_current_session()
            removed = self._archive_session_by_id(session_id)
        if not removed:
            InfoBar.error("操作失败", "无法移除当前对话，请重试。", parent=self.window())
        else:
            self._refresh_chat_tree()

    def _drop_session_workspace_states(self, session_ids) -> None:
        """归档、删除或丢弃临时会话后统一释放，保留其余会话和项目草稿。"""
        manager = TabManagerWindow.get_instance()
        for sid in set(session_ids or ()):
            if not sid:
                continue
            self._discard_session_requests(sid)
            self._expire_kept_session(sid)
            for name in (
                "_temp_sessions",
                "_input_draft_texts",
                "_input_draft_attachments",
                "_input_draft_refs",
                "_session_reading_positions",
                "_session_card_cache",
                "_team_stop_times",
                "_withdrawn_by_session",
            ):
                self.__dict__.get(name, {}).pop(sid, None)
            self.__dict__.get("_team_pending_recheck", set()).discard(sid)
            self.backend.forget_session(sid)
            if manager is not None:
                manager._drop_session_workspace_state(sid)

    def _discard_session_requests(self, sid: str) -> None:
        from ...dependencies import action_queue

        action_queue.get_action_queue().clear_for_session(
            self._window_id, sid, include_unbound=sid == self._current_session_id
        )
        self._pending_message_queue = [e for e in self._pending_message_queue if e.get("session_id") != sid]
        self._refresh_queue_card()

    def _refresh_chat_tree(self):
        manager = TabManagerWindow.get_instance()
        if manager is not None:
            manager.refresh_workspace_tree()

    def _reset_after_chat_removal(self):
        self._session_switched = True
        self._reply_token = object()
        self._session_dirty = False
        self._history_preview_messages = None
        self._clear_pending_message_queue()
        self._message_batch = []
        self._batch_cards = []
        new_state = create_new_session_state(self.session_manager, self.backend.engine_state)
        init_new_session_after_archive(self, new_state, self.backend, self._clear_chat_area, self._show_initial_welcome)
        # 归档/删除的是团队成员会话时，新会话必须是普通会话：清窗口团队投影、
        # 恢复用户权限与默认智能体（否则残留标记会在下一条消息保存时把新会话
        # 写成旧团队成员）。
        self._restore_normal_session_context()
        self._select_new_session_model()
        try:
            self._store_window_model_for_session(self.session_manager.get_current_session())
        except Exception:  # noqa: BLE001
            pass
        try:
            host = TabManagerWindow.get_instance()
            if host is not None and host.get_current_window() is self:
                host._sync_team_tray()
        except Exception:  # noqa: BLE001
            pass
        self._restore_input_draft_for_session(self._current_session_id)
        self._publish_session_bound(self._current_session_id or "")
        self._sync_dialog_title()

    def _archive_session_by_id(self, session_id: Optional[str]) -> bool:
        """按 session_id 归档单个历史会话（唯一实现）。

        归档写盘/删库在后台线程（大历史会话在主线程归档会卡死 UI），完成后
        由回调在主线程清理文件记录、切换新会话并通知所有窗口刷新。
        返回值 = 是否受理（找到该会话并已派发归档）。
        """
        if not session_id or self.history_manager is None:
            return False
        if self.backend.session_removal_busy(session_id):
            InfoBar.warning("暂时无法归档", "请等待该会话生成、排队和保存结束。", parent=self.window())
            return False
        # 全量列表 index 在本方法内解析、消费，不向调用方泄露
        full_index = self.history_manager.find_index_by_session_id(session_id)
        if full_index is None:
            # 会话不存在（并发归档 / 已被删除）
            return False

        def _on_archived(archived_ids: list):
            if getattr(self, "_is_destroyed", False):
                return
            if not archived_ids:
                InfoBar.error(
                    "归档失败",
                    "会话归档未完成，请重试。",
                    parent=TabManagerWindow.get_instance() or self.window(),
                )
                return
            if self.backend.tool_resources and self.backend.file_recorder:
                self.backend.file_recorder.clear_session(session_id)
                logger.info(f"[FileRecorder] 已清理归档会话的文件操作记录: {session_id}")
            self._drop_session_workspace_states(archived_ids)
            self._forget_archived_team_members(archived_ids)
            if self._current_session_id in archived_ids:
                self._reset_after_chat_removal()
            self._notify_history_data_changed()
            self._refresh_chat_tree()

        return bool(self.history_manager.archive_session_ids_async([session_id], on_done=_on_archived))

    def _on_team_archive_requested(self, run_id: str):
        """归档团队会话（合并条目「归档」按钮）

        按 run_id 收集全部成员会话 → 后台逐条写归档 JSON + 删库（归档区逐条
        显示成员会话）。若当前会话属于该团队，归档完成后由回调切换新会话。
        """
        if not run_id or not self.history_manager:
            return

        try:
            members = self.history_manager.get_team_sessions_by_run_id(run_id)
        except Exception:
            members = []
        if not members:
            _bottom_notice(self, InfoBar.warning, "归档失败", "未找到该团队的会话记录", duration=3000)
            return

        def _on_archived(archived_ids: list):
            if getattr(self, "_is_destroyed", False):
                return
            count = len(archived_ids)
            self._drop_session_workspace_states(archived_ids)
            self._forget_archived_team_members(archived_ids)
            if self.backend.file_recorder:
                for sid in archived_ids:
                    self.backend.file_recorder.clear_session(sid)
            if self._current_session_id in archived_ids:
                self._reset_after_chat_removal()

            # 会话数据变更统一通知：刷新历史面板（团队合并条目消失 / 成员卡片移除）
            # + 欢迎卡片失效 + 跨窗口广播
            self._notify_history_data_changed()

            if count > 0:
                _bottom_notice(self, InfoBar.success, "团队已归档", f"已归档 {count} 个成员会话", duration=4000)
            else:
                _bottom_notice(self, InfoBar.warning, "归档失败", "没有可归档的成员会话", duration=3000)

        accepted = self.history_manager.archive_sessions_by_run_id_async(run_id, on_done=_on_archived)
        if not accepted:
            self._notify_history_data_changed()
            _bottom_notice(self, InfoBar.warning, "归档失败", "成员会话仍在运行、排队、保存或已被移除。", duration=3000)

    def _rename_history_session_by_id(self, session_id: str, new_title: str) -> bool:
        """原生历史卡和 Web 侧栏共用稳定 ID，避免排序变化时改错标题。"""
        new_title = new_title.strip()
        # 与后端 rename 的长度约束保持一致，避免先写入历史再被会话服务拒绝。
        if not session_id or not new_title or len(new_title) > 512 or not self.history_manager:
            return False
        if not self.history_manager.rename_session(session_id, new_title):
            return False
        current = self.session_manager.get_current_session() if self.session_manager else None
        is_current = current is not None and current.session_id == session_id
        lookup = getattr(getattr(self, "backend", None), "session_by_id", None)
        target = current if is_current else lookup(session_id) if callable(lookup) else None
        if target is not None:
            target.set_topic_summary(new_title)
            target.set_user_edited_title(True)
            _edit_session(self, target, "rename", title=new_title, manual=True)
        if is_current:
            self.title_edit.setText(new_title)
            self._publish_team_title(new_title, overwrite=True)
            self._sync_dialog_title()
        self._notify_history_data_changed()
        return True

    def _on_session_imported(self, data: dict):
        """处理导入的会话文件"""
        if not self.history_manager:
            return

        file_path = data.get("file_path")
        if not file_path:
            return

        imported_session = self.history_manager.import_from_json(file_path)
        if imported_session:
            # 会话数据变更统一通知：刷新历史卡片 + 失效欢迎卡片（新导入会话
            # 应出现在 recent_sessions/top_by_count）+ 跨窗口广播
            self._notify_history_data_changed()
            # 显示提示信息
            _bottom_notice(
                self,
                InfoBar.success,
                title="导入成功",
                content=f"已导入会话：{imported_session.get('title', '新对话')}",
                duration=3000,
            )
            logger.info(f"[导入会话] 成功: {file_path}")
        else:
            _bottom_notice(
                self, InfoBar.error, title="导入失败", content="无法解析会话文件，请确认文件格式正确", duration=3000
            )
            logger.warning(f"[导入会话] 失败: {file_path}")

    def _on_archived_session_restored(self, file_path: str, *, notify: bool = True) -> bool:
        """恢复归档会话到历史会话"""
        if not self.history_manager:
            return False

        path = Path(file_path)

        def file_version():
            try:
                info = path.stat()
            except OSError:
                return None
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

        # 读取或写入期间，其他窗口可能刚把同名归档改写或替换。不能把新版一并清掉。
        before = file_version()
        imported_session = self.history_manager.import_from_json(file_path)
        if imported_session:
            kept = imported_session.get("_keep_source", False) or before is None or file_version() != before
            if not kept:
                try:
                    path.unlink()
                    logger.info(f"[恢复会话] 已删除归档文件: {file_path}")
                except Exception as e:
                    kept = True
                    logger.warning(f"[恢复会话] 删除归档文件失败: {e}")

            # 刷新归档列表（归档 tab 下立即生效；历史 tab 下由 notify 兜底）
            self._refresh_history_page_if_active()
            # 会话数据变更统一通知：刷新历史卡片（恢复的会话重新出现在
            # 历史列表）+ 失效欢迎卡片（recent_sessions 变化）+ 跨窗口广播
            self._notify_history_data_changed()

            # Web 历史页会就地更新返回按钮，避免再弹一条遮挡导航的通知。
            if notify:
                show = InfoBar.warning if kept else InfoBar.success
                show(
                    title="已保留原归档文件" if kept else "恢复成功",
                    content=f"已恢复会话「{imported_session.get('title', '新对话')}」",
                    position=InfoBarPosition.TOP,
                    duration=3000,
                    parent=TabManagerWindow.get_instance() or self.window(),
                )
            logger.info(f"[恢复会话] 成功: {file_path}")
            return True
        if notify:
            InfoBar.error(
                title="恢复失败",
                content="无法完整读取或保存会话，已保留原归档文件",
                position=InfoBarPosition.TOP,
                duration=3000,
                parent=TabManagerWindow.get_instance() or self.window(),
            )
        return False

    def _on_archived_session_deleted(self, file_path: str):
        """彻底删除归档会话"""
        from ..common_dialogs import ConfirmDialog

        # 确认对话框
        _confirmed: list[bool] = [False]

        def _on_delete_confirm():
            _confirmed[0] = True

        _dialog = ConfirmDialog(
            title="确认删除",
            content="确定要彻底删除这个归档会话吗？此操作不可恢复。",
            confirm_text="删除",
            cancel_text="取消",
            # parent 取顶层主窗口（Tab 模式下为 TabManagerWindow），而非 self 这个
            # 嵌入 QStackedWidget 的子 widget——MaskDialogBase 用 parent 尺寸铺遮罩，
            # 传子 widget 会导致遮罩只覆盖聊天区、弹窗层级/定位异常。
            parent=self.window(),
        )
        _dialog.confirmed.connect(_on_delete_confirm)
        _dialog.exec_()
        if not _confirmed[0]:
            return

        try:
            import os

            os.remove(file_path)
            logger.info(f"[彻底删除] 成功: {file_path}")

            # 刷新归档列表
            self._refresh_history_page_if_active()
            # 会话数据变更统一通知：失效欢迎卡片（归档删除会让 recent_sessions
            # / top_by_count 顺序变化）+ 历史卡片刷新 + 跨窗口广播
            self._notify_history_data_changed()

            _bottom_notice(self, InfoBar.success, title="删除成功", content="归档会话已彻底删除", duration=2000)
        except Exception as e:
            logger.error(f"[彻底删除] 失败: {e}")
            _bottom_notice(self, InfoBar.error, title="删除失败", content=f"无法删除文件：{str(e)}", duration=3000)

    def _on_archived_session_renamed(self, file_path: str, new_title: str):
        """重命名归档会话"""
        try:
            # 读取文件
            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()
                data = json.loads(content)

            # 更新标题
            data["title"] = new_title

            # 写回文件
            with open(file_path, "wb") as f:
                f.write(json.dumps(data, option=json.OPT_INDENT_2))

            logger.info(f"[归档会话重命名] 成功: {file_path} -> {new_title}")

            # 刷新归档列表
            self._refresh_history_page_if_active()
            # 会话数据变更统一通知：失效欢迎卡片（归档重命名会让 recent_sessions
            # 标题变化）+ 历史卡片刷新 + 跨窗口广播
            self._notify_history_data_changed()

            _bottom_notice(self, InfoBar.success, title="重命名成功", content=f"已更名为：{new_title}", duration=2000)
        except Exception as e:
            logger.error(f"[归档会话重命名] 失败: {e}")
            _bottom_notice(self, InfoBar.error, title="重命名失败", content=str(e), duration=3000)

    def _restore_normal_session_context(self, *, projected_agent=None):
        """普通会话上下文：清窗口团队投影，恢复用户工具权限与默认智能体（幂等）。

        单窗口化下 controller / _ui_agent / _current_agent 是窗口级的，团队会话的
        角色与权限（leader 等角色 permission 多为 "*": deny）会覆盖它们；离开团队
        会话（切历史会话 / 新建会话 / 分支 / 内存在册兜底路径）必须显式恢复。
        """
        had_team = bool(
            self.__dict__.get("_team_run_id")
            or self.__dict__.get("_team_name")
            or self.__dict__.get("_team_agent_name")
        )
        self._team_run_id = ""
        self._team_name = ""
        self._team_agent_name = ""
        if had_team:
            try:
                self._refresh_team_ui(is_team=False)
            except Exception:  # noqa: BLE001
                pass
        try:
            _ctrl = self.__dict__.get("_tool_permission_controller")
            if _ctrl is not None and _ctrl.is_agent_active():
                _ctrl.restore_user()
        except Exception:  # noqa: BLE001
            logger.exception("[TeamMarkers] 恢复用户工具权限失败")
        if projected_agent is not None:
            if self.__dict__.get("_current_agent") != projected_agent:
                self._invalidate_welcome_card()
            self._current_agent = projected_agent
            self._pending_agent_switch = None
            return
        try:
            default_agent = base_settings().llm_primary_agent.value or "build"
            # 本次激活已确认同一角色，不必再向执行端询问角色存在性。
            if self.__dict__.get("_history_activation_pending") and (
                self.__dict__.get("_current_agent") == default_agent
                and self.backend and self.backend.selected_agent == default_agent
            ):
                return
            if self.backend and not self.backend.get_agent(default_agent):
                agents = self.backend.get_primary_agents()
                default_agent = agents[0].name if agents else default_agent
            if self.__dict__.get("_current_agent", "") != default_agent:
                if self.__dict__.get("_history_activation_pending"):
                    # 激活收尾会渲染；欢迎页重入会丢失已绑定投影并再次 select。
                    self._on_agent_changed(default_agent, skip_welcome=True)
                else:
                    self._on_agent_changed(default_agent)
            elif self.backend and getattr(self.backend, "selected_agent", "") != default_agent:
                self.backend.switch_agent(default_agent)
        except Exception:  # noqa: BLE001
            logger.exception("[TeamMarkers] 恢复默认智能体失败")

    def _apply_team_activation_projection(self, projected):
        """只应用执行端已确认的角色、许可和身份，不重复登记或切换引擎。"""
        identity = projected["identity"]
        had_team = bool(self.__dict__.get("_team_run_id"))
        self._team_run_id = identity.get("run_id", "")
        self._team_name = identity.get("name", "")
        self._team_agent_name = identity.get("agent", "")
        self._activation_team_title = (self._team_run_id, projected["title"])
        controller = self.__dict__.get("_tool_permission_controller")
        if controller is not None:
            controller.restore_snapshot(projected["permissions"])
        if self.__dict__.get("_current_agent") != projected["agent"]:
            self._pending_agent_switch = None
            self._current_agent = projected["agent"]
            self._invalidate_welcome_card()
        if self._team_run_id or had_team:
            self._refresh_team_ui(self._team_agent_name, is_team=bool(self._team_run_id))

    def _sync_team_markers_from_record(self, session_record: Dict, *, projected_agent=None):
        """从会话记录同步当前会话的团队身份（F4 公共逻辑，两个加载路径共用）

        会话化：成员身份 = session_id（记录里的 session_id，而不是窗口 id）。
        - 团队会话 → 设置窗口投影标记（run_id/team_name/agent_name）+ 会话
          metadata 团队身份（引擎角色/工具上下文用）+ 补登记 TeamManager 成员
        - 普通会话 → 清空投影标记与会话团队身份
        """
        from ...dependencies import teams, tools_team_members

        sid = str((session_record.get("session_id") or "").strip() or _mw_team_current_session_id(self) or "")
        session_obj = None
        try:
            backend = getattr(self, "backend", None)
            if backend is not None and sid and hasattr(backend, "get_current_session"):
                session_obj = backend.get_current_session(sid)
            if session_obj is None and self.session_manager is not None:
                cur = self.session_manager.get_current_session()
                if cur is not None and (not sid or getattr(cur, "session_id", "") == sid):
                    session_obj = cur
        except Exception:  # noqa: BLE001
            session_obj = None

        record_run_id = (session_record.get("team_run_id") or "").strip()
        if record_run_id:
            self._team_run_id = record_run_id
            self._team_name = (session_record.get("team_name") or "").strip()
            self._team_agent_name = (session_record.get("agent_name") or "").strip()
            # 会话 metadata 团队身份（引擎角色 / 工具上下文按会话解析）
            if session_obj is not None:
                try:
                    tools_team_members.set_session_team_meta(
                        session_obj,
                        run_id=record_run_id,
                        name=self._team_name,
                        agent=self._team_agent_name,
                    )
                except Exception:  # noqa: BLE001
                    pass
            # 补登记成员（恢复/打开历史团队会话 = 回到团队上下文；成员 id = session_id）
            if sid and self._team_agent_name:
                tm = teams()
                _existing = None
                try:
                    for _m in tm.get_members() or []:
                        if _m.get("window_id") == sid:
                            _existing = _m
                            break
                except Exception:  # noqa: BLE001
                    _existing = None
                if _existing is None or _existing.get("agent_name") != self._team_agent_name:
                    tm.join_team(
                        window_id=sid,
                        agent_name=self._team_agent_name,
                        run_id=self._team_run_id,
                        team_label=self._team_name,
                    )
                    self._sync_active_windows_to_team_manager()
                elif not _existing.get("run_id"):
                    tm.update_member_team(sid, self._team_run_id, self._team_name)
                # 🛡️ 权限/角色对齐（幂等）
                _ctrl = self.__dict__.get("_tool_permission_controller")
                try:
                    if _ctrl is not None and _ctrl.get_active_agent_name() != self._team_agent_name:
                        self._apply_agent_command_permissions(self._team_agent_name)
                except Exception:
                    logger.exception(f"[TeamMarkers] 补应用成员工具权限失败: {self._team_agent_name}")
                try:
                    if self.__dict__.get("_current_agent", "") != self._team_agent_name:
                        self._on_agent_changed(self._team_agent_name, defer=False)
                except Exception:
                    logger.exception(f"[TeamMarkers] 补切换引擎角色失败: {self._team_agent_name}")
        else:
            # 普通会话：清空投影标记与会话团队身份（成员身份随会话走）
            if projected_agent is None:
                self._restore_normal_session_context()
            else:
                self._restore_normal_session_context(projected_agent=projected_agent)
            if session_obj is not None:
                try:
                    if (getattr(session_obj, "metadata", None) or {}).get("team"):
                        tools_team_members.set_session_team_meta(session_obj, run_id="")
                except Exception:  # noqa: BLE001
                    pass

    def _ensure_team_session_start_hooks(self, session=None) -> bool:
        if self._is_destroyed or not self._team_run_id:
            return False
        session = session or self.session_manager.get_current_session()
        return bool(session and self.backend.ensure_team_start(session.session_id))

    def _load_session_from_record(self, session_record: Dict):
        """从 session_record 加载历史会话（公共逻辑，供面板 index 与成员直选复用）

        提取自 _load_history_session_from_popup：面板 index 定位 session_record 后
        的加载逻辑（哨兵、reset、消息加载、create_session、project/worktree 同步、
        显示刷新）。成员进入会话（_on_team_member_selected）直传 record 调用，
        不依赖面板 index，规避合并条目 index 漂移。
        """
        if not session_record:
            return
        if activation := self.__dict__.get("_history_activation_pending"):
            # 旧历史弹窗入口也不能越过在途权威选择。保留最后一次打开请求。
            activation["next"] = lambda: self._load_session_from_record(session_record)
            return
        session_id = session_record.get("session_id")
        if not session_id:
            return

        message_id = self.__dict__.get("_pending_history_message_id", "")

        def open_after_send():
            self._pending_history_message_id = message_id
            self._load_session_from_record(session_record)

        if _defer_navigation_for_send(self, open_after_send):
            return
        # 等目标记录可用再离开当前会话。读盘期间原会话仍接收消息、审批和停止操作。
        self._pending_history_load = None
        self._loading_session_id = session_id

        # 通过 session_id 获取会话消息，确保即使列表顺序变化也能加载正确的会话
        # 短会话内存命中可即时显示。上千轮即使已经在内存，规范化也会阻塞输入。
        cached = self.history_manager.peek_session_record(session_id)
        if cached and is_short_cached_history(cached):
            record = {**session_record, **cached}
            title = record.get("title") or record.get("name") or "历史对话"
            restored = create_session_from_record(record, cached["messages"], title)
            self._apply_loaded_history(record, restored)
            return
        self._kick_load_history_messages(session_record, session_id)

    def _kick_load_history_messages(
        self,
        session_record: Dict,
        session_id: str,
        *,
        on_ready=None,
        message_id: str = "",
        after_bind=None,
        guard_archive=False,
        on_missing=None,
    ) -> None:
        """后台读取完整快照，规范化后回主线程创建控件。"""
        from ...dependencies import session_queries

        # 每次请求独立持有切换动作。窗口只保留最新请求，连点和发送会使旧结果失效。
        request = _HistoryLoadRequest(session_id, on_ready, message_id, after_bind, on_missing)
        history = self.history_manager

        def read(current):
            # 只检查 Python 请求标识，不从工作线程读取控件。
            if not current():
                return None
            # 历史列表只持元数据；完整记录由此次打开持有，工具参数和思考一并恢复。
            if guard_archive and history.is_archiving(session_id):
                return None
            record = _read_for_display(history, session_id)
            if not current():
                return None
            if record is None or (not record.get("messages") and record.get("_messages_released")):
                # 只实现基础存储契约的插件通过 get 提供完整记录；内存态已释放
                # 消息体的记录也回存储补读。真正 0 条消息的会话（如团队新成员）
                # 保留 record 继续加载，否则点成员会静默不切换。
                fallback = session_queries().get(session_id)
                if fallback is not None:
                    record = fallback
            if record is None:
                return False if on_missing is not None else None
            if not current():
                return None
            metadata = {**session_record, **record}
            messages = metadata.pop("messages", None) or []
            title = metadata.get("title") or metadata.get("name") or "历史对话"
            restored = create_session_from_record(metadata, messages, title)
            if not current():
                return None
            from ..ui_helpers import prepare_history_display

            prepared = prepare_history_display(restored, consolidated=True)
            if guard_archive and (not current() or history.is_archiving(session_id)):
                return None
            return metadata, restored, prepared

        def ready(host, request, result, error):
            if error:
                logger.warning(f"[History] 后台读取会话失败 {session_id}: {error}")
            # 保留完成通知，但不要让 Qt 事件队列继续持有已经被替换的长会话。
            host._history_load_ready.emit(request, result)

        # 用户正在等待跳转，优先于排队中的上下文估算和已取消的历史请求。
        request.start(self, read, ready)

    def _on_history_load_ready(self, request, result):
        if self._is_destroyed or request is None or request is not self._pending_history_load:
            return
        self._pending_history_load = None
        self._loading_session_id = ""
        if result is False and request.on_missing is not None:
            request.on_missing(request)
            return
        if result is None or result is False or result[1].session_id != request.session_id:
            self.__dict__.pop("_pending_history_message_id", None)
            InfoBar.warning("无法打开会话", "请刷新历史列表后重试。", parent=self.window())
            return
        if request.on_ready is None:
            self._apply_loaded_history(*result)
        else:
            request.on_ready(result, request)

    def _apply_loaded_history(self, session_record: Dict, restored, prepared_history=None):
        """在主线程切换会话并恢复首屏。"""
        self._loading_session_id = ""
        previous = self.session_manager.get_current_session()
        try:
            self._auto_save_current_session(flush_mode="async")
        except Exception:
            logger.exception("加载历史前保存当前会话失败")

        restore = getattr(self.backend, "restore_history", None)
        try:
            if callable(restore):
                restored = _restore_for_display(self.backend, session_record, restored, prepared_history)
            elif self.backend:
                restored = self.backend.resolve_session_for_runner(restored)
        except (LookupError, OSError) as exc:
            self.__dict__.pop("_pending_history_message_id", None)
            logger.warning(f"[History] 绑定历史会话失败: {exc}")
            InfoBar.warning("无法打开会话", "请刷新历史列表后重试。", parent=self.window())
            return

        self._promote_draft_tab()
        self._remember_temp_session(previous)
        self.set_temp_scope(False)
        self._session_switched = True
        if self._is_streaming or self._ai_state != "idle":
            self._set_ai_state("idle")
            self._is_streaming = False
            self._toggle_send_stop(False)
            try:
                self._dismiss_pending_overlay_cards()
            except Exception as exc:
                logger.debug(f"[UnifiedSession] 切会话收起等待浮层失败: {exc}")
        base_tokens.clear_session_token_caches(keep_text_estimates=True)
        if not callable(restore):
            self._merge_record_metadata_into_session(restored, session_record)
        session_id, title = restored.session_id, restored.name
        messages = restored.messages

        previous_frame = self._capture_session_frame(session_id)
        self._cancel_history_first_paint()
        # 使用辅助函数初始化
        init_after_loading_session(self, restored, session_id, title, self.backend, bound=callable(restore))

        # 跟随该会话最后使用的模型（解析不到则不切，保持当前窗口选择）
        self._follow_session_model(messages)

        # 如果会话有自己的项目，显示在标题上；默认项目跟随更新（下次启动落在该会话项目）
        session_project = session_record.get("project", "默认项目") or "默认项目"
        self._current_project = session_project
        base_state.set("current_project", session_project)
        self.backend.current_project = session_project
        self._project_label.setText(session_project)
        self._refresh_project_branch_style()
        # 同步当前项目到 tool_resources
        if self.backend and self.backend.tool_resources:
            self.backend.tool_resources.set_current_project(session_project)
        # 🐛 修复（跨项目会话加载后 workdir 不跟随）：按会话所属项目同步工作
        # 目录（实例缓存 → DB → 临时目录），同时刷新分支标签并推送工作台
        # 项目/工作树数据。否则加载其他项目的历史会话后，工作树页仍指向
        # 加载前项目的工作目录。
        self._sync_working_directory()

        # 🛡️ F4：加载历史会话后同步窗口团队标记，防止普通/团队会话互相污染。
        # 判定依据：team_run_id 非空 = 团队会话（权威字段；普通会话恒为空串）。
        # - 团队会话 → 设置团队上下文（run_id/team_name/agent_name），后续
        #   保存（_save_current_session_to_history team_kwargs 守卫）继续保留团队分组
        # - 普通会话 → 清空团队标记，避免团队窗口加载普通会话后 _team_run_id
        #   残留，导致保存时普通会话被写入团队字段、混入团队合并条目
        self._sync_team_markers_from_record(session_record)
        self._ensure_team_session_start_hooks(restored)
        # 自动切换到该会话关联的 worktree（规则内聚在 WorktreeService.on_session_loaded）
        _wt_svc = self._worktree_service()
        if _wt_svc is not None:
            _wt_svc.on_session_loaded(self, session_record)

        self._display_current_session(
            history_first_paint=True,
            prepared_history=prepared_history,
            previous_frame=previous_frame,
        )
        target_message_id = self.__dict__.pop("_pending_history_message_id", "")
        if target_message_id:
            QTimer.singleShot(0, lambda mid=target_message_id: self._jump_to_history_message(mid))
        self._resume_session_stream_ui(session_id)
        self._release_inactive_session_messages()
        from ... import session_events

        session_events.schedule(self)

        # 会话数据变更统一通知：加载历史会话后当前会话高亮/最近列表变化
        # （P0-1：卡片懒创建，需判空；notify 内部已判空）
        self._notify_history_data_changed()

        # 刷新 UI 插件命令卡片缓存（插件可能注册了新命令）
        try:
            # #25 问题 4：原 CommandManager.reload_all_commands 是 AttributeError
            # （CommandManager 无此方法，模块级函数在 builtin_commands），被 except
            # 静默吞掉——保守对齐原意图改调模块级函数
            # [PERF] only_if_changed=True：加载历史会话与命令/智能体定义无关，
            # 源文件签名（路径+mtime）未变时直接 return，省掉全量重解析 60+ .md
            # + YAML + 写 commands_cache.json（实测 30~150ms 主线程）。
            # UI 插件命令的 re_register_all_commands 已由 reload_all_commands
            # 内部完成，此处不再重复调用；但签名未变时它不会跑，故仍需单独补一次
            # （UI 插件命令走独立注册表，与内置命令缓存无关，开销仅内存重放）。
            from ...ui_plugin_registry import UIPluginRegistry

            if not builtin_commands.reload_all_commands(only_if_changed=True):
                UIPluginRegistry.get_instance().re_register_all_commands()
        except Exception:
            pass

    def _jump_to_history_message(self, message_id: str) -> bool:
        """按持久化稳定 ID 定位历史消息所在的显示批次。"""
        message_id = str(message_id or "")
        if not message_id:
            return False
        for batch_index, batch in enumerate(getattr(self, "_message_batch", ())):
            if any(
                str(message.get("message_id") or "") == message_id for message in batch if isinstance(message, dict)
            ):
                if batch_index < int(self.__dict__.get("_visible_batch_start", 0) or 0):
                    # 较早批次尚未进入滚动布局时复用既有分拍加载与落点收敛链。
                    self._pending_scroll_to_index = 0
                    self._pending_scroll_to_batch = batch_index
                    self.__dict__.pop("_pending_question_key", None)
                    self._load_history_to_index(batch_index)
                else:
                    self._scroll_to_batch_index(batch_index)
                return True
        return False

    def _on_team_member_selected(self, member_record: dict, message_id: str = ""):
        """团队合并条目成员行被点击 → 进入该成员会话（不依赖面板 index）。

        快照成员（无 session_id，无历史会话记录）点击 = 恢复整个团队并进入该成员的新会话。
        """
        if not member_record:
            return
        session_id = member_record.get("session_id")
        if not session_id:
            run_id = str(member_record.get("team_run_id") or "")
            if run_id:
                self._on_team_restore_requested(
                    run_id,
                    target_agent=str(member_record.get("agent_name") or ""),
                    target_window_id=str(member_record.get("window_id") or ""),
                )
            return
        # 复用历史加载器的内存命中和后台读取，避免先在主线程解压成员消息。
        self.__dict__["_pending_history_message_id"] = message_id
        self._load_session_from_record(member_record)
        # ★ 页签保持：成员会话加载后不强制切页签（原跳工作树已移除）

    def _load_history_session_from_popup(self, index: int):
        # 🛡️ 使用历史面板缓存的 _all_history 列表来查找 session_id，
        # 而非重新调用 get_history_list()。原因是：流式对话结束时当前会话被保存
        # 到历史列表头部，若在此处重新获取列表，保存的 index 会因新会话插入而
        # 偏移指向错误的会话（点击会话 C 却加载了会话 B）。
        # 使用面板内缓存的列表保证 index 与渲染时一致，再通过 session_id
        # 从 history_manager 获取完整数据。
        session_record = self._history_popup_card.get_history_at_index(index)
        if not session_record:
            return
        self._load_session_from_record(session_record)

    def _stamp_message_identities(self, messages) -> None:
        """为缺 `_identity` 的消息补写身份快照（主线程调用）。

        worker 线程构造消息时拿不到 UI 状态（团队成员角色名、插件 manager 调用
        可能跨线程），故身份在此统一补写。已带 `_identity` 的消息跳过——
        历史快照优先，切换助手不改写旧消息。

        Args:
            messages: 消息 dict 列表（就地修改；非法输入静默跳过）
        """
        if not isinstance(messages, list):
            return
        try:
            from ...dependencies import identities

            session = self.session_manager.get_current_session() if self.session_manager else None
            session_id = getattr(session, "session_id", "") if session else ""
            team_agent = getattr(self, "_team_agent_name", "") or ""
            window_id = getattr(self, "_window_id", "") or ""
            # 每个 role 只解析一次（解析链内部有会话级缓存，这里再省一次 dict 构造）
            cache: Dict[str, Any] = {}
            for msg in messages:
                if not isinstance(msg, dict) or msg.get("_identity"):
                    continue
                role = msg.get("role")
                if role not in ("user", "assistant"):
                    continue
                # 团队任务邮件：发送者是成员而非用户，按其名落快照
                sender = identities.team_mail_sender(msg)
                if sender:
                    msg["_identity"] = {"name": sender}
                    continue
                if role not in cache:
                    cache[role] = identities.resolve_identity(
                        role, session_id=session_id, team_agent=team_agent, window_id=window_id
                    )
                data = cache[role].to_dict()
                if data:
                    msg["_identity"] = data
        except Exception as e:
            logger.debug(f"[Identity] 身份快照补写跳过: {e}")

    def _append_user_message(
        self,
        content: str,
        timestamp: str = None,
        scroll: bool = True,
        insert_index: Optional[int] = None,
        user_round_index: Optional[int] = None,
        update_preview: bool = True,
        image_attachments: Optional[list] = None,
        identity=None,
        source_message: Optional[dict] = None,
        input_meta: Optional[dict] = None,
        submit_location: Optional[dict] = None,
    ):
        live = user_round_index is None
        session = self.session_manager.get_current_session() if self.session_manager else None
        if session:
            self._displayed_session_id = session.session_id
        # 历史滚动只补建控件。探测工作树可能访问磁盘，还会用当前目录覆盖旧会话的快照。
        if live and session:
            # 🛡️ 锁定首发项目快照：用户首次发消息时记录当前项目。
            # 一旦锁定，后续即使切换项目，落盘时仍归属首发项目，
            # 避免"对话完成后立即切换项目导致会话错存到切换后项目"bug。
            if not session.originating_project and self._current_project:
                session.originating_project = self._current_project
            session.metadata["project"] = str(session.originating_project or self._current_project or "默认项目")
            try:
                session.metadata["worktree_path"] = self._get_current_worktree_path() or ""
                session.metadata["workdir"] = self._get_current_workdir() or ""
            except Exception:
                pass
            location = dict(
                project=session.metadata["project"],
                workdir=session.metadata.get("workdir"),
                worktree_path=session.metadata.get("worktree_path"),
            )
            if submit_location is None:
                _edit_session(self, session, "location", **location)
            else:
                submit_location.update(location)

        # 计算当前 user message 的 round_index
        if live:
            user_round_index = self._get_current_user_round_index()

        if input_meta and input_meta.get("_team_mail"):
            source_message = {
                **(source_message or {}),
                "role": "user",
                "content": content,
                "_hook_event": "TeamMail",
                "_team_mail": input_meta["_team_mail"],
            }
        card = MessageCard(
            parent=self.chat_container,
            chat_host=self,
            role="user",
            timestamp=timestamp,
            identity=identity,
            source_message=source_message,
            animate_entry=live,
        )
        card._round_index = user_round_index
        if live:
            card._question_live_round = user_round_index
        if isinstance(content, str) and not image_attachments and not card._user_quote:
            # 新提问和回放都先按视口限宽，避免先按无限宽排版再折行。入列后仍按实况校正。
            self._sync_single_card_width(card)
        # 图片附件预览：正文下方缩略图条（恢复会话时 content 为 multimodal list，
        # 传入作路径失效兑底；发送当下 content 是纯文本，路径必然有效）
        # 不再以 image_attachments 非空为前提：修复前落库的历史消息（插话等）
        # 缺 _image_attachments 标记，但 content 里有 image_ref 块，仍应出图。
        meta = input_meta or source_message or {}
        if meta.get("_session_refs"):
            card._session_refs = meta["_session_refs"]
            card._session_snapshots = meta.get("_session_snapshots")
            card._reference_owner_id = session.session_id if session else ""
        if card._user_quote:
            card.set_content([card._user_quote])
            card.contextActionRequested.connect(self._on_assistant_context_action)
        elif (meta.get("_input_attachments") or meta.get("_session_refs")) and isinstance(
            meta.get("_raw_input_text"), str
        ):
            visible_input = meta["_raw_input_text"]
            if visible_input.startswith("/ui-plugin-studio ") and visible_input.endswith(
                "\n只在灵感位试制，等我确认后再安装。"
            ):
                visible_input = visible_input.removeprefix("/ui-plugin-studio ").removesuffix(
                    "\n只在灵感位试制，等我确认后再安装。"
                )
                visible_input = visible_input.removeprefix("帮我制作一个 DriFox UI 插件，").removeprefix(
                    "继续修改试制版，"
                )
            card.set_input_attachments(visible_input, meta.get("_input_attachments") or [], image_attachments, content)
        else:
            card.set_image_attachments(image_attachments, fallback_content=content)
            card.update_content(content)
        card.finish_streaming()

        # 设置卡片信号
        setup_user_card_signals(card, self._delete_message, self._undo_from_message, self._on_code_action)

        self._add_chat_widget(card, insert_index=insert_index)
        if card._user_quote:
            card.ensure_rendered()
        # 🐛 补 away 守卫：此前只看 _suspend_auto_scroll，用户正在阅读历史时
        # 任何一次新卡片插入（含团队成员消息回填）都会把视口拽到底。
        if scroll and not self._suspend_auto_scroll and self._should_follow_bottom():
            self._scroll_to_bottom()

        # 使用辅助函数后处理
        post_append_user_message(
            self,
            user_round_index,
            self._update_node_preview if update_preview else None,
        )
        return card

    def _on_assistant_context_action(self, action, context):
        self.handle_recommended_question(action, context)
        self.contextActionRequested.emit(action, context)

    def _append_assistant_message(
        self,
        timestamp: str = None,
        scroll: bool = True,
        insert_index: Optional[int] = None,
        round_index: Optional[int] = None,
        model_name: str = None,
        provider_name: str = None,
        config_id: Optional[str] = None,
        source_message: Optional[dict] = None,
    ) -> MessageCard:
        session = self.session_manager.get_current_session()
        if session:
            self._displayed_session_id = session.session_id

        # 保留已知配置。旧消息没有 ID 时按历史提示或唯一模型反查，不借用当前窗口的选择。
        if not config_id or config_id not in self._valid_configs:
            from ...dependencies import model_selection

            hint = self._resolve_service_provider(provider_name) if provider_name and self._valid_configs else ""
            target = model_selection.history_target(self._valid_configs, model_name, hint)
            config_id = target[0] if target else None

        # ===== UI 插件消息工厂钩子 =====
        # 让插件工厂先尝试处理这条消息（高优先级先尝试）
        custom_widget = self._create_message_widget(
            role="assistant",
            content=None,
            timestamp=timestamp,
            round_index=(round_index if round_index is not None else self._current_assistant_round_index),
            model_name=model_name,
            provider_name=provider_name,
        )
        if custom_widget is not None:
            if round_index is None:
                custom_widget._question_live_round = self._current_assistant_round_index
            self._add_chat_widget(custom_widget, insert_index=insert_index)
            if scroll and not self._suspend_auto_scroll and self._should_follow_bottom():
                self._scroll_to_bottom()
            return custom_widget

        card = create_assistant_card_widget(
            parent=self.chat_container,
            chat_host=self,
            timestamp=timestamp,
            round_index=(round_index if round_index is not None else self._current_assistant_round_index),
            model_name=model_name,
            provider_name=provider_name,
            config_id=config_id,
            on_action=self._on_code_action,
            on_context_action=self._on_assistant_context_action,
            on_open_file=self._on_open_file_requested,
            on_save_file=self._on_save_file_requested,
            on_branch=self._on_branch_from_card_requested,
            animate_entry=round_index is None,
            immediate_render=scroll,  # 流式(scroll=True)立即渲染，加载(scroll=False)走懒渲染队列
            source_message=source_message,
        )

        if round_index is None:
            card._question_live_round = self._current_assistant_round_index
        # 连接模型标签点击信号到切换逻辑
        card.modelLabelClicked.connect(self._on_footer_model_label_clicked)
        card.retryRequested.connect(self._on_error_retry_requested)

        self._add_chat_widget(card, insert_index=insert_index)
        # 🐛 这是流式输出期间最热的强制滚底点（`_append_assistant_message`）：
        # 每个工具轮次都会新建 assistant 卡片。此前无条件置底，用户上滚读历史时
        # 只要后台有工具回调就会被拽回。纳入统一守卫。
        if scroll and not self._suspend_auto_scroll and self._should_follow_bottom():
            self._scroll_to_bottom()
        return card

    def _update_assistant_message(self, card: MessageCard, new_content: str):
        card.update_content(new_content)
        # [PERF] 流式中合并滚底调用：仅在 _scroll_bottom_timer 未激活时调度，
        # 避免高频 content_received 信号导致大量 singleShot(0) 堆积在事件队列中。
        # timer 激活后会在 50ms 后自动滚底，合并期间所有 content_received 的请求。
        # 卡片高度变化到 layout 更新有至少 1-2 帧延迟，用 timer 合并足够。
        # 🐛 away 守卫（T9 重构）：用户主动滚离底部（阅读历史）时不再强制拽回。
        # 原实现经 scroll_to_bottom_if_streaming 直写 scrollbar.value，suppress
        # 判定与统一守卫割裂；现收口到 _scroll_to_bottom 单点裁决，提前短路，
        # 不再绕过主窗口的 sticky/同步逻辑。
        # [F4] 贴底短路：视口已贴底（_is_view_at_bottom 唯一权威判定）时，
        # 高度锚定补偿通道已负责跟随，无需每条内容都走兜底强制滚底；仅离底
        # 超 tolerance 才兜底。away 守卫与 _scroll_to_bottom 内部
        # _programmatic_scroll 豁免原样保留。
        if (
            self._is_streaming
            and not self._scroll_bottom_timer.isActive()
            and not self._user_intentionally_away_from_bottom
            and not self._is_view_at_bottom()
        ):
            self._scroll_to_bottom()

    def _report_history_write_failure(self):
        if getattr(self, "_history_write_warning", False):
            return
        from ...qt.info_bar import InfoBar

        self._history_write_warning = True
        InfoBar.error(
            title="消息尚未写入磁盘",
            content="保存失败，正在自动重试。请检查磁盘空间和写入权限。",
            duration=10000,
            parent=self.window(),
        )

    def _commit_message_change(self):
        self._session_dirty = True
        if getattr(getattr(self, "history_manager", None), "writes_message_log", False) is True:
            self._save_current_session_to_history()

        # 注：mode 切换由 MessageCard.welcomeModeChanged（PyQt 层）触发，不走 contextActionRequested

    def _switch_to_session_by_id(self, session_id: str, *, prepared=None, activation=None):
        """按 ID 同步绑定。历史导航可以传入后台刚读好的记录，避免再次解压和分组。"""
        if not session_id or self.history_manager is None or self.session_manager is None:
            return
        if activation is None and self.__dict__.get("_history_activation_pending"):
            logger.debug("[History] 同步绑定暂缓：已有交互绑定回执在途")
            return

        memory_index = -1
        try:
            temporary_activation = bool(activation and activation.get("temporary"))
            session_record = None if temporary_activation else (
                _read_for_display(self.history_manager, session_id) if prepared is None else prepared[0]
            )
            live_session = self.session_manager.get_current_session() if temporary_activation else (
                self.__dict__.get("_temp_sessions") or {}
            ).get(session_id)
            if not session_record and live_session is None:
                # 不取全量会话列表，否则仅为定位下标就会重载所有已释放的历史。
                ids = session_ids(self.session_manager)
                if session_id in ids:
                    memory_index = ids.index(session_id)
                else:
                    # 首问写入前切页，当前槽已被新会话替换，原会话仍由运行中的引擎持有。
                    if self._session_is_running(session_id):
                        live_session = self.backend.session_by_id(session_id)
                    if live_session is None:
                        raise LookupError("找不到会话")
        except (LookupError, OSError) as exc:
            logger.warning(f"[History] 读取目标会话失败: {exc}")
            InfoBar.warning("无法打开会话", "请刷新历史列表后重试。", parent=self.window())
            return

        # [统一会话] 切走不停止旧会话的 run：UI 绑定切走后旧会话自动转无头继续流
        # （事件照常发布到统一服务与活动表 + 无头落盘），切回时由
        # _resume_session_stream_ui 重挂 UI 回调并重建流式卡片状态。
        # 这里只复位本窗口的流式展示状态（旧会话引擎保持运行）。
        current_session = activation["previous"] if activation else (self.session_manager.get_current_session() if self.session_manager else None)
        # 临时会话不落盘：切走前登记到窗口保留表，历史列表「最近」可显示并切回
        if activation:
            self._remember_temp_session(current_session, running_hint=activation.get("previous_running"))
        else:
            self._remember_temp_session(current_session)
        current_sid = str(getattr(current_session, "session_id", "") or self._current_session_id or "")
        was_streaming = bool(activation.get("previous_running")) if activation else (
            self._is_streaming or (current_sid and self._session_is_running(current_sid))
        )
        if self._is_streaming or self._ai_state != "idle":
            self._set_ai_state("idle")
            self._is_streaming = False
            self._toggle_send_stop(False)
        # 旧会话的审批/提问等待浮层不得留在新会话上（切回时由服务快照重建）
        try:
            self._dismiss_pending_overlay_cards()
        except Exception as exc:  # noqa: BLE001 - 收卡失败不拦切会话
            logger.debug(f"[UnifiedSession] 切会话收起等待浮层失败: {exc}")

        # 🛡️ 切换前保存当前会话：防止流式刚结束时用户立即切换会话，
        # _do_post_stream_cleanup 的延迟保存尚未触发导致 AI 回复丢失。
        # （此时已应用中断消息，保存的是完整会话）
        # [PERF H1] flush()→flush_async()：主线程同步 flush 是 serialize+zstd+SQL
        # 大会话 700ms+，是切会话卡顿主因（T33 P95 634ms 基线）。改异步后写盘转
        # 后台线程（非 daemon，退出 join 保证写完）；失败自动回填 pending，
        # 退出路径仍由 aboutToQuit 的同步 flush 兜底（_on_app_about_to_quit）。
        # 下方 get_session_by_session_id 读的是目标会话，与本次 save 的当前会话
        # 无读写竞态。
        if self.history_manager and activation is None:
            # 活跃流的消息源属于 runner/worker。此时用 UI 的旧内存列表全量
            # 保存会覆盖刚由 append_stream_part 写入的正文，runner 会在切走后
            # 接管增量与终态持久化。
            if not was_streaming:
                self._save_current_session_to_history()
            self.history_manager.flush_async()

        # 🛡️ 标记会话切换：stop_streaming 后 old worker 的 finished_with_messages
        # 信号虽已断开再连接，但 Qt 事件队列中可能仍有已投递的旧回调。
        # 设置哨兵防止这些迟到回调将旧会话消息写入新加载的会话。
        # 哨兵在 _on_send_clicked 发起新 AI 请求时清零。
        self._session_switched = True
        # [并发] 切会话不清排队（条目按 session_id 归属，旧会话后台流结束自动续发）；
        # 队列卡在 _display_current_session 更新 _current_session_id 后按新会话刷新

        # 这条路径在显示前就摘除旧卡，快照只随本次同步调用传递。
        previous_frame = self._capture_session_frame(session_id) if current_sid else None
        # 离开旧会话：运行中会话驻留卡片树（切回零重建），否则走原销毁链
        if activation:
            if activation.get("previous_saved") and current_session is not None:
                current_session.pin_on_first_save = False
                self._session_dirty = False
            self._reset_search_on_session_leave()
            kept = self._keep_previous_session_tab(
                running_hint=bool(activation.get("previous_running")),
                stream_snapshot=activation.get("previous_worker_messages"),
                known_ids=activation.get("session_ids"),
            )
            if not kept:
                self._cache_current_session_cards(
                    previous_session=current_session, known_ids=activation.get("session_ids")
                )
            elif activation.get("previous_running"):
                # 运行可能恰好在 Worker 回执和 UI 挂活动监听之间结束；异步对账一次。
                QTimer.singleShot(0, lambda sid=current_sid: self._retire_kept_running_if_idle(sid))
        else:
            self._park_or_cache_current_session_cards()

        if session_record:
            # 切到历史会话：退出临时态（保留的临时会话还在，不删临时目录）
            if activation and not activation.get("partial"):
                if self._is_temp_scope:
                    self._apply_temp_scope_projection(False)
            else:
                self.set_temp_scope(False)
            messages = session_record.get("messages") or []
            title = session_record.get("title") or session_record.get("name") or "历史对话"
            from ..ui_helpers import (
                create_session_from_record,
                init_after_loading_session,
            )

            if prepared is None:
                snapshot = create_session_from_record(session_record, messages, title)
                prepared_history = None
            else:
                _, snapshot, prepared_history = prepared
            restore = getattr(self.backend, "restore_history", None)
            try:
                if activation:
                    restored = self.session_manager.get_current_session()
                    if restored is None or restored.session_id != session_id:
                        raise LookupError("异步绑定会话不一致")
                    if prepared_history is not None:
                        prepared_history.rebind(restored)
                else:
                    restored = _restore_for_display(self.backend, session_record, snapshot, prepared_history)
            except (LookupError, OSError, RuntimeError) as exc:
                _restore_after_failed_switch(self, exc)
                return
            if (
                prepared is None
                and (restored is snapshot or restored.messages == snapshot.messages)
                and messages
                and not is_short_cached_history(session_record)
                and session_id not in self.__dict__.get("_kept_session_tabs", {})
            ):
                # 只索引需要重建的规范快照。驻留卡片直接复用，运行中的会话以 runner 为准。
                # 项目或团队回调若追加消息，显示入口的 matches 会丢弃旧索引。
                from ..ui_helpers import prepare_history_display

                prepared_history = prepare_history_display(restored, consolidated=True, scan_tool_args=False)
            if not callable(restore):
                self._merge_record_metadata_into_session(restored, session_record)
            session_id, title = restored.session_id, restored.name
            messages = restored.messages
            context_bound = bool(activation and not activation.get("partial"))
            init_after_loading_session(
                self, restored, session_id, title, self.backend, bound=callable(restore), context_bound=context_bound
            )
            # 跟随该会话最后使用的模型（解析不到则不切，保持当前窗口选择）
            self._follow_session_model(messages)
            if not context_bound:
                self._release_inactive_session_messages()
            # 同步项目；默认项目跟随更新（下次启动落在该会话项目）
            session_project = (activation.get("project") if context_bound else session_record.get("project")) or "默认项目"
            self._current_project = session_project
            base_state.set("current_project", session_project)
            if not context_bound:
                self.backend.current_project = session_project
            self._project_label.setText(session_project)
            # 同步当前项目到 tool_resources
            if not context_bound and self.backend and self.backend.tool_resources:
                self.backend.tool_resources.set_current_project(session_project)
            # 🐛 修复（跨项目会话加载后 workdir 不跟随）：按会话所属项目同步
            # 工作目录（实例缓存 → DB → 临时目录）。缺这一步时 tool_resources
            # 仍停在上一个会话项目的目录，前台会话 get_session_workdir 直接取
            # executor._workdir → 上下文 project_root/工具 cwd 串到旧项目，
            # 且发消息时 metadata["workdir"] 被写成旧项目目录（对齐
            # _apply_loaded_history 的同款同步）。
            if context_bound and "workdir" in activation:
                # 执行端已提交项目、cwd 和会话；桌面仅应用投影并通知本地界面。
                workdir = activation["workdir"]
                previous_workdir = self._current_workdir.get(session_project)
                self._current_workdir[session_project] = workdir
                self._last_synced_wd_key = (session_project, workdir or None)
                self._last_known_worktree = activation.get("worktree") or ""
                if previous_workdir != workdir:
                    self._rerender_welcome_card()
                self._update_branch(workspace_roots=activation.get("workspace_roots"))
                self._push_workbench_project(session_project, workdir)
                self._publish_project_changed(session_project, workdir)
            else:
                self._sync_working_directory()
            # 工作目录定稿后再刷新托盘，避免插件先读到上个会话的路径。
            self._refresh_project_branch_style()
            # 🐛 修复（团队标记同步）：加载团队会话后必须恢复 _team_run_id /
            # _team_name / _team_agent_name（对齐 _load_session_from_record 的
            # F4 逻辑）。否则后续 _auto_save_current_session 的 team_kwargs 守卫
            # （仅 _team_run_id 非空才传团队字段）会把团队会话当成普通会话保存，
            # 团队元数据被清空 → 会话从团队分组消失 / 恢复时漏成员。
            if context_bound and activation.get("team_context") is not None:
                self._apply_team_activation_projection(activation["team_context"])
            else:
                if context_bound and activation.get("ordinary_agent") is not None:
                    self._sync_team_markers_from_record(session_record, projected_agent=activation["ordinary_agent"])
                else:
                    self._sync_team_markers_from_record(session_record)
                self._ensure_team_session_start_hooks(restored)
            # 自动切换到该会话关联的 worktree（规则内聚在 WorktreeService.on_session_loaded）
            _wt_svc = self._worktree_service()
            if _wt_svc is not None and not (context_bound and "workdir" in activation):
                _wt_svc.on_session_loaded(self, session_record)
            self._display_current_session(
                history_first_paint=True, prepared_history=prepared_history, previous_frame=previous_frame,
                backend_bound=context_bound,
            )
            self._resume_session_stream_ui(session_id)
            if not context_bound:
                self._release_inactive_session_messages()
            # 历史页刷新：切走后临时会话行仍在「最近」、选中态跟随新会话
            self._notify_history_data_changed()
        else:
            # 临时会话和首问尚未落库的运行中会话都从内存恢复。
            if temporary_activation and live_session is not None:
                from ..ui_helpers import init_after_loading_session

                init_after_loading_session(self, live_session, session_id, live_session.name, self.backend,
                                           bound=True, context_bound=True)
                self._apply_temp_scope_projection(True, activation["workdir"])
                self._last_synced_wd_key = (self._current_project, activation["workdir"])
                self._last_known_worktree = ""
                self._update_branch(workspace_roots=activation.get("workspace_roots"))
                if activation.get("team_context") is not None:
                    self._apply_team_activation_projection(activation["team_context"])
                else:
                    self._sync_team_markers_from_record({"session_id": session_id})
                self._display_current_session(history_first_paint=True, previous_frame=previous_frame, backend_bound=True)
                self._resume_session_stream_ui(session_id)
                self._notify_history_data_changed()
                return
            if live_session is not None:
                self.set_temp_scope(bool(live_session.is_temp))
                self.backend.set_current_session(live_session)
                self._sync_team_markers_from_record({"session_id": session_id})
                self._display_current_session(history_first_paint=True, previous_frame=previous_frame)
                self._resume_session_stream_ui(session_id)
                self._release_inactive_session_messages()
                self._notify_history_data_changed()
                return
            try:
                switched = self.backend.switch_session(memory_index, expected_session_id=session_id)
                session = self.session_manager.get_current_session()
                if switched is False or session is None or session.session_id != session_id:
                    raise LookupError("目标会话已变化或正文不可用")
            except (LookupError, OSError) as exc:
                _restore_after_failed_switch(self, exc)
                return
            self.set_temp_scope(bool(getattr(session, "is_temp", False)))
            # 同步团队上下文：未落库会话同样要走标记同步，否则从团队会话
            # 切过来会残留成员角色/权限（普通会话恢复用户权限与默认智能体）
            _fb_rec = {"session_id": session_id}
            try:
                from ...dependencies import tools_team_members

                _fb_meta = tools_team_members.session_team_meta(session)
                if _fb_meta:
                    _fb_rec.update(
                        team_run_id=_fb_meta.get("run_id", ""),
                        team_name=_fb_meta.get("name", ""),
                        agent_name=_fb_meta.get("agent", ""),
                    )
            except Exception:  # noqa: BLE001
                pass
            self._sync_team_markers_from_record(_fb_rec)
            self._display_current_session(history_first_paint=True, previous_frame=previous_frame)
            self._resume_session_stream_ui(session_id)
            self._release_inactive_session_messages()

    def _resolve_session_project_fallback(
        self,
        session_id: str,
        current_project: str,
        session: Optional["ChatSession"] = None,
    ) -> str:
        """解析会话的项目归属兜底值：优先沿用已有归属，避免被默认项目覆盖。

        策略（优先级从高到低）：
        1. session.originating_project：会话级「首发项目」快照。
           用户首次发消息时锁定（即使用户切换项目也不变），
           避免"对话完成后立即切换项目导致会话错存到切换后项目"bug。
        2. 通过 history_manager 查询该 session_id 在内存/SQLite 中的现有 project
           （保护"项目切换不影响老会话归属"）
        3. 查不到则使用 current_project（仅适用于真正的新会话）

        Args:
            session_id: 会话 ID
            current_project: 当前项目（兜底值）
            session: 可选 ChatSession 对象，若提供则优先用其 originating_project 字段

        Returns:
            解析后的项目名
        """
        return history_edits("project", self.history_manager, session_id, current_project, session)

    @staticmethod
    def _api_usage_kwargs(session) -> Dict[str, Any]:
        """导出会话的「API 权威上下文占用」字段，供保存链透传。

        history_manager 对这些字段按「None → 保留现值」处理，所以保存时必须
        显式带上（带 None 也不行：会让旧值被保留，而不是更新）。漏传的后果是
        每一次保存都把 API 返回的精确 prompt_tokens 清零 → 历史会话加载后只能
        退回本地重新估算，与真实占用差出几倍。
        """
        return history_edits("usage", session)

    def _session_has_history_to_save(self, session) -> bool:
        if not session:
            return False
        if getattr(session, "_has_user_message_cached", False) and session.messages:
            return True
        # Codex 风格 mailbox 投递是会话数据的一部分，即使当前会话还没有
        # 真实用户轮次也必须保留 delivery，后续元数据/团队状态变更才能继续落库。
        if any(
            isinstance(message, dict) and message.get("_hook_injected") is True and message.get("_delivery_id")
            for message in session.messages
        ):
            return True
        if is_session_empty(session):
            if getattr(session, "_empty_history_cleanup_pending", False):
                self._discard_empty_session_history(session)
            return False
        session._empty_history_cleanup_pending = False
        if any(map(engine_messages.counts_as_session_input, session.messages)):
            session._has_user_message_cached = True
            return True
        return bool((getattr(session, "metadata", None) or {}).get("_ephemeral_session"))

    def _save_current_session_to_history(self):
        session = self.session_manager.get_current_session()
        if getattr(session, "is_temp", False) or not self._session_has_history_to_save(session) or not self._session_dirty:
            return

        try:
            if self._write_session_history(session):
                self._history_write_warning = False
                return
        except OSError:
            self._session_dirty = True
        if not getattr(self, "_is_destroyed", False):
            self._report_history_write_failure()

    @staticmethod
    def _persistable_session_metadata(session) -> Dict:
        """只持久化会话元数据的长期键（模型选择等），_ 前缀临时态不落库。"""
        return history_edits("metadata", session)

    @staticmethod
    def _merge_record_metadata_into_session(session, session_record) -> None:
        """把历史记录里最新的 metadata 合并进会话对象（模型选择以记录为准）。

        runner 运行中 ``resolve_session_for_runner`` 返回旧会话对象，其 metadata
        可能落后于 DB（用户后来选的模型）；不合并则恢复/补 hook 落盘会用旧
        metadata 覆盖记录，表现为团队会话恢复后各成员模型选择丢失。
        """
        if session is None or not isinstance(session_record, dict):
            return
        db_meta = session_record.get("metadata")
        if not isinstance(db_meta, dict):
            return
        cur = getattr(session, "metadata", None)
        if not isinstance(cur, dict):
            cur = {}
            session.metadata = cur
        # 活动 runner 可能仍持有旧选择。历史中已移除覆盖时也要恢复为跟随全局。
        if cur is not db_meta:
            from ...dependencies import agent_runtimes

            agent_runtimes.inherit(cur, agent_runtimes.session_choice(db_meta), replace=True)
        for key, value in db_meta.items():
            if key == "model" and isinstance(value, dict) and str(value.get("model_name") or ""):
                cur["model"] = dict(value)
            elif key not in cur:
                cur[key] = value

    def _persist_authority(self, session, *, mode="save", worktree=None):
        backend = _mw_attr(self, "backend")
        if not callable(getattr(type(backend), "persist_session", None)):
            return None
        pinned = getattr(session, "pin_on_first_save", False) is True
        try:
            sid, created = backend.persist_session(
                session.session_id,
                mode=mode,
                project=self._current_project,
                worktree_path=(self._get_current_worktree_path() if worktree is None else worktree) or "",
                team_members=self._team_kwargs_for_session(session).get("team_members"),
                pinned=pinned,
            )
        except (RuntimeError, LookupError) as error:
            raise OSError(str(error)) from error
        self._current_session_id = sid
        if pinned:
            session.pin_on_first_save = False
        self._session_dirty = False
        return created

    def _write_session_history(self, session):
        if self._persist_authority(session) is None and not _save_local_session(self, session, closing=False):
            return False
        self._update_node_preview()
        self._notify_history_data_changed()
        return True

    @staticmethod
    def _count_user_messages(messages: List[Dict]) -> int:
        """统计用户消息数量（用于截断后新旧 worker 识别）

        🛡️ R7 修复：team 邮件（_hook_event="TeamMail"）视为真实用户消息
        → worker 截断后新旧消息识别不再错位（mail 计入比对基数）
        """
        return sum(map(engine_messages.counts_as_session_input, messages))

    @staticmethod
    def _contains_user_text(messages: List[Dict], text: str) -> bool:
        """检查消息列表中是否包含指定文本的用户消息（用于文本指纹比对）

        🛡️ R7 修复：team 邮件（_hook_event="TeamMail"）参与文本指纹比对
        """
        for msg in messages:
            if not engine_messages.counts_as_session_input(msg):
                continue
            content = msg.get("content", "")
            if isinstance(content, str) and content == text:
                return True
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text" and part.get("text") == text:
                        return True
        return False

    def _get_team_members_snapshot_json(self, run_id: str = "") -> str:
        """获取团队成员快照 JSON 字符串（供会话落库，F3 第 2 层）。

        仅团队模式有值；非团队窗口返回空串（避免普通会话写入团队字段）。
        会话化：成员 id = session_id；run_id 缺省取当前会话投影的 _team_run_id。
        """
        rid = str(run_id or getattr(self, "_team_run_id", "") or "")
        if not rid:
            return ""
        try:
            tm = self._get_team_manager()
            snapshot = tm.get_team_member_snapshot(run_id=rid)
            import json as _json

            return _json.dumps(snapshot, ensure_ascii=False)
        except Exception:
            return ""

    def _team_kwargs_for_session(self, session) -> Dict:
        """窗口标记仅供显示，保存只认会话自身的团队身份。"""
        from ...dependencies import tools_team_members

        meta = tools_team_members.session_team_meta(session)
        if not meta:
            return {}
        return {
            "team_run_id": meta["run_id"],
            "team_name": meta["name"],
            "agent_name": meta["agent"],
            "team_members": self._get_team_members_snapshot_json(meta["run_id"]),
        }

    def _auto_save_current_session(self, flush_mode: str = "sync") -> Optional[str]:
        """自动保存当前会话。

        Returns:
            async 模式：返回本次交给后台 flush 的 session_id，供关窗释放循环
                跳过，防 TOCTOU 写空窗口（常态关窗 save timer 已消费旧 pending，
                提前读 _pending_save_session_id 拿不到值，返回值方案无此缺口）；
                早退（空会话/临时页/无脏标记）返回 None。
            sync 模式：保持原行为，返回会话标题（无人消费，兼容保留）。
        """
        session = self.session_manager.get_current_session()
        if getattr(session, "is_temp", False) or not self._session_has_history_to_save(session):
            return None

        if not self._session_dirty:
            return None

        if self._persist_authority(session, worktree=_mw_attr(self, "_last_known_worktree")) is None:
            _fill_missing_providers(self, session)
            if not _save_local_session(self, session, closing=True):
                return None

        # 关窗只返回本次交给后台的会话 ID，退出则同步写完再取标题。
        if flush_mode == "async":
            flushed_id = self.history_manager.flush_pending_async()
            self._notify_history_data_changed()
            return flushed_id
        self.history_manager.flush()
        self._notify_history_data_changed()
        if self._current_session_id:
            idx = self.history_manager.find_index_by_session_id(self._current_session_id)
            if idx is not None:
                return self.history_manager.get_current_title(idx)
        return None

    # ── 会话写回（插件长任务结果并入当前会话）────────────────

    def _save_messages_to_session(self, messages: List[Dict], task_prompt: str = "") -> None:
        """将插件执行产生的消息保存到当前会话（供 autoloop 等插件调用）

        Args:
            messages: 完整消息列表（含 user + assistant + tool_calls）
            task_prompt: 任务描述；消息列表缺 user 消息时补插首条
        """
        session = self.session_manager.get_current_session()
        if not session:
            return

        auto_loop_messages = list(messages or [])

        # 确保 user 消息存在（第一条 user 消息，排除 hook 消息）
        # team 邮件（_hook_event="TeamMail"）视为真实用户问题 → 避免重复插入
        has_user = any(map(engine_messages.counts_as_session_input, auto_loop_messages))
        if not has_user and task_prompt:
            from datetime import datetime

            user_msg = {
                "role": "user",
                "content": task_prompt,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            auto_loop_messages.insert(0, user_msg)

        # 更新会话（preserve_compaction=True 避免压缩状态被破坏）
        session.set_messages(auto_loop_messages, preserve_compaction=True)
        _edit_session(self, session, "replace_messages", messages=auto_loop_messages, preserve_compaction=True)
        self._session_dirty = True

        logger.info(f"[PluginSession] 保存 {len(auto_loop_messages)} 条消息到会话: {self._current_project}")

        # 标题生成决策由宿主统一判定
        session = self.session_manager.get_current_session()
        self._publish_title_request()

        # 同步保存到历史记录
        self._save_current_session_to_history()
