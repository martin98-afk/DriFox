"""首次使用向导、欢迎页刷新和临时会话。"""

from __future__ import annotations

import time

from loguru import logger
from PyQt5.QtCore import QTimer

from ...dependencies import base_paths, base_settings, base_state, engine_messages, provider_profiles
from ..message_card import resolve_initial_welcome_mode
from ..tab_manager_window import TabManagerWindow
from ..ui_helpers import is_session_empty
from .message_batches_mixin import MessageBatchMixin
from .session_support import _edit_session
from .window_host import ConversationHost


class WelcomeMixin(ConversationHost):
    def enable_first_run_guide(self, fresh_install: bool):
        """仅启动首窗参与，在本机记住未完成或已跳过的指引。"""
        state = base_state.get("first_run_guide")
        self._first_run_enabled = state == "active" or (fresh_install and state is None)
        if self._first_run_enabled:
            base_state.set("first_run_guide", "active")
            self._schedule_initial_welcome()

    def _show_first_run_guide(self):
        from ..first_run_guide import FirstRunGuide

        self._set_welcome_layout(True)
        self._welcome_footer.detach()
        guide = self._first_run_guide
        if guide is None:
            guide = FirstRunGuide(self)
            self._first_run_guide = guide
            layout = self.chat_scroll_area.parentWidget().layout()
            # 引导页与滚动区互斥，保留顶卡和会话滚动区的相邻顺序。
            layout.insertWidget(layout.indexOf(self.chat_scroll_area) + 1, guide, 1)
            guide.addProvider.connect(self._open_guide_provider_picker)
            guide.chooseModel.connect(self._toggle_model_selector_card)
            from ..cards.global_card_controller import get_global_card_controller

            controller = get_global_card_controller()
            if controller is not None:
                guide.openAccount.connect(controller.open_personal_settings)
                guide.openSecrets.connect(controller.open_secret_settings)
                guide.openSecurity.connect(lambda: controller.open_settings("security"))
            guide.finished.connect(self._finish_first_run_guide)
        self._update_first_run_progress()
        self.chat_scroll_area.hide()
        guide.show()

    def _open_guide_provider_picker(self):
        from ..cards.global_card_controller import get_global_card_controller

        controller = get_global_card_controller()
        if controller is not None:
            if hasattr(controller, "open_provider_workspace"):
                controller.open_provider_workspace("wall")
            else:
                controller._show_provider_picker_card(return_to_settings=False)

    def _update_first_run_progress(self):
        guide = self._first_run_guide
        if guide is not None:
            configs = self._valid_configs
            has_provider = bool(provider_profiles.chat_fallback_candidate(configs))
            selected = configs.get(self._current_provider_name, {})
            model = self._current_model_name if selected and selected.get("capability_type", "chat") == "chat" else ""
            guide.update_progress(has_provider, model)

    def _hide_first_run_guide(self):
        guide = self._first_run_guide
        if guide is not None and not guide.isHidden():
            guide.hide()
            self.chat_scroll_area.show()

    def _finish_first_run_guide(self):
        self._first_run_enabled = False
        base_state.set("first_run_guide", "done")
        self._hide_first_run_guide()
        self._show_initial_welcome()
        self._focus_input_if_active()

    def _show_initial_welcome(self):
        """仅在UI上显示欢迎卡片，不改动Session数据

        🛡️ 异常兜底（2026-08-23 bug fix）：_get_or_create_welcome_card 内部 QWebEngineView
        初始化 / Settings 单例 / 渲染回调任何一环抛异常，会导致 welcome_card=None
        → _add_chat_widget(None) 抛 TypeError → 整个槽位回调中断 → 欢迎卡片
        永久消失（invalidate 已删旧卡）。此处捕获后回退到历史卡片，避免空白窗口。
        """
        # UI 插件装载期挂起：只记 pending，装载完成后 _release_welcome_build_hold
        # 统一补渲染（带全量 welcome_tab）。启动期 6 连发重建在此收口为 2 次
        # （首渲染 + 装载完成后一次）。
        # 🛡️ 覆盖守卫：欢迎卡的渲染槽位是延迟调度的，可能晚于新会话里的第一轮对话
        # （handoff 自动继续用 QTimer(0) 发消息，welcome 走 0/50/100ms 槽位）。
        # 若此刻已在流式或会话已有对话消息，_clear_chat_area 会把刚渲染的消息卡片
        # 从布局摘掉，表现为「停在欢迎页但状态在对话」（2026-10-27 自动继续路径复现）。
        if getattr(self, "_is_streaming", False):
            logger.debug(f"[OpenAIChatToolWindow] _show_initial_welcome: 流式中跳过（wid={self._window_id}）")
            return
        _cur = self.session_manager.get_current_session() if getattr(self, "session_manager", None) else None
        # 🛡️ hook 注入消息（_hook_event 标记，如 SessionStart/插话/流式注入的
        # 团队邮件）不算「用户已发言」，否则团队成员窗口 create_session 同步注入
        # hook 消息 → 欢迎卡永不渲染。非流式的普通任务邮件是真实用户消息，
        # 照常触发对话渲染。
        if _cur is not None and any(
            m.get("role") in ("user", "assistant") and not engine_messages.is_hook_message(m)
            for m in (getattr(_cur, "messages", None) or [])
        ):
            logger.debug(f"[OpenAIChatToolWindow] _show_initial_welcome: 会话已有消息，跳过（wid={self._window_id}）")
            # 🛡️ 兜底（2026-10-29）：守卫合法拦截（会话确有真消息）≠ 主区域有内容。
            # 迟到的 welcome 槽位可能晚于首轮对话渲染，此前只 return 会留下空白主区域。
            # 走会话渲染汇聚点 _display_current_session()（内部含前置序列与工作台刷新），
            # 不内联、不裸调 _load_message_batch。
            # _welcome_fallback_busy 防重入（_display_current_session 空 batch 分支会
            # 回调本方法，虽与守卫同口径下不可达，仍硬防）；_displayed_session_id 已是
            # 本会话 = 已渲染过，迟到槽位直接放弃，防重复重建。
            if getattr(self, "_welcome_fallback_busy", False) or self._displayed_session_id == _cur.session_id:
                return
            self._welcome_fallback_busy = True
            try:
                logger.debug(f"[OpenAIChatToolWindow] _show_initial_welcome: 兜底渲染会话（wid={self._window_id}）")
                self._display_current_session()
            except Exception as e:  # noqa: BLE001
                # 🛡️ 异常防护（2026-10-29 T7）：兜底调用方无 try 保护（如
                # _notify_history_data_changed），异常若直达 PyQt5 事件循环会
                # 触发 qFatal 进程 abort。对齐本函数 OK 路径口径：记 warning 不外泄。
                logger.warning(
                    f"[OpenAIChatToolWindow] _show_initial_welcome 兜底渲染失败（wid={self._window_id}）: {e}"
                )
            finally:
                self._welcome_fallback_busy = False
            return
        if getattr(self, "_welcome_build_hold", False):
            self._welcome_hold_pending = True
            logger.debug(f"[OpenAIChatToolWindow] _show_initial_welcome: UI 插件装载期挂起（wid={self._window_id}）")
            return
        try:
            self._clear_chat_area(delete_widgets=False)
            if self._first_run_enabled:
                self._show_first_run_guide()
                self._cancel_pending_welcome_render()
                return
            welcome_card = self._get_or_create_welcome_card()
            if welcome_card is None:
                # 缓存重建返回 None（极端：create_welcome_card 在 try/except 内全部
                # 静默失败）—— 仍要让窗口至少可见，避免空白 chat_layout。
                logger.warning(
                    f"[OpenAIChatToolWindow] _show_initial_welcome: 重建欢迎卡片返回 None（wid={self._window_id}）"
                )
                return
            self._displayed_session_id = None
            self._add_chat_widget(welcome_card)
            self._welcome_rendered_once = True
            # 🛡️ 渲染落地 = 排队中的重复渲染已过时，就地作废（否则新建会话时
            # _create_new_session 排的去抖 timer 会在 600ms 后再渲染一次，
            # 表现为欢迎卡片刷新两次）。详见 _cancel_pending_welcome_render。
            self._cancel_pending_welcome_render()
            logger.debug(f"[OpenAIChatToolWindow] _show_initial_welcome OK: wid={self._window_id}")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[OpenAIChatToolWindow] _show_initial_welcome 渲染失败（wid={self._window_id}）: {e}")

    _WELCOME_SLOT_MS = 50  # 相邻窗口 welcome 渲染的最小间隔
    _WELCOME_SLOT_COUNT = 20  # 槽位数：50ms × 20 = 1000ms 上限轮转
    # 同批判定窗（秒）：与上次调度间隔 < 该值视为同批（同一事件循环批次内的
    # 并发建窗/批量刷新，需 0/50/100ms 递增错峰）；间隔超窗 = 用户先后手动
    # 操作，计数器重置为 1 → delay=0 立即渲染。
    # 修复（2026-10-12）：原计数器类级单调递增且永不复位，单窗口顺序新建时
    # delay 一路涨到 950ms 再归零（实测日志 slot=20 delay=950ms），点击后
    # 近 1 秒才见到欢迎卡片。
    _WELCOME_SLOT_BATCH_GAP_S = 0.1
    # pending 守卫超时：slot 回调丢失（QTimer 竞态）时强制放行重建，防永久熔断
    _WELCOME_PENDING_TIMEOUT_S = 3.0
    # 启动窗口合并：进程启动后该时长内，首屏渲染之后的重复 welcome 调度
    # 不再逐次渲染，改为尾触去抖合并为一次（UI 插件逐个装载期每个带
    # welcome_tab 的插件都会 invalidate+reschedule，实测启动期欢迎卡重建 4 次）
    _WELCOME_STARTUP_MERGE_S = 20.0
    _WELCOME_STARTUP_DEBOUNCE_MS = 600
    _welcome_first_schedule_at = None  # 类级：首次 welcome 调度时刻（启动窗口基准）
    # UI 插件分帧装载期挂起欢迎卡重建（_load_all_ui_plugins 置位，装载完释放）
    _welcome_build_hold = False
    _welcome_hold_pending = False

    def _release_welcome_build_hold(self):
        """UI 插件装载完成后释放欢迎卡挂起，补渲染一次带全量 tab 的欢迎卡"""
        self._welcome_build_hold = False
        if getattr(self, "_welcome_hold_pending", False):
            self._welcome_hold_pending = False
            self._schedule_initial_welcome()

    def _schedule_initial_welcome(self):
        """QTimer 交错调度欢迎卡片渲染（C2：并发会话创建不卡 UI）

        背景：_get_or_create_welcome_card 缓存未命中时重建 QWebEngineView，
        每窗占用主线程 100-500ms。团队新建任务/恢复会并发触发 N 个
        _create_new_session，若全部用 singleShot(0) 会在同一事件循环批次内
        连续渲染 N 个 welcome，界面卡死数十秒。

        做法：类级计数器分配 0/50/100/.../950ms 槽位（模 20 轮转），让 N 个
        窗口的渲染请求均匀散开。类级而非实例级，确保不同窗口拿到递增槽位。
        计数器按「同批」语义重置：与上次调度间隔 ≥ _WELCOME_SLOT_BATCH_GAP_S
        视为用户先后独立操作 → slot 归 1，delay=0 立即渲染；仅同批次内的并发
        调度继续递增错峰（修复前计数器单调递增永不复位，单窗口顺序新建时
        delay 累积到 950ms，点击后近 1 秒才见欢迎卡片）。

        🛡️ pending 守卫：同一窗口已有待执行的 welcome 渲染时跳过本次调度。
        会话数据变更统一入口（_notify_history_data_changed）与 _create_new_session
        在同事件批次内可能连续调度，无守卫会双次重建 QWebEngineView（100-500ms×2）。
        渲染回调读 _get_or_create_welcome_card 时缓存已被 invalidate，合并调度
        仍拿到最新数据，不丢失更新。

        🛡️ pending 超时兜底（2026-09-02 bug fix）：守卫依赖 slot 回调必然执行来
        复位 pending；实测插件热重载风暴中 slot 回调可能丢失（QTimer 竞态，
        win_676 案例：21:58:01 调度后回调未 fire，pending 永久 True），此后该
        窗口所有欢迎卡片重建请求被永久拦截 → 插件启停/更新后欢迎卡片无法
        刷新出来。pending 超过 3s 未回调即视为泄漏，强制放行重建。
        """
        now = time.monotonic()
        try:
            if self._welcome_render_pending:
                since = getattr(self, "_welcome_render_pending_since", None)
                if since is not None and (now - since) < self._WELCOME_PENDING_TIMEOUT_S:
                    logger.debug(
                        f"[OpenAIChatToolWindow] _schedule_initial_welcome: 已有 pending 渲染，跳过（wid={self._window_id}）"
                    )
                    return
                # pending 超时：slot 回调丢失，强制放行（防永久熔断）
                logger.warning(
                    f"[OpenAIChatToolWindow] _schedule_initial_welcome: pending 超 "
                    f"{self._WELCOME_PENDING_TIMEOUT_S:.0f}s 未回调，视为泄漏强制重建（wid={self._window_id}）"
                )
        except AttributeError, RuntimeError:
            pass  # stub（__new__ 绕过 __init__）实例无此属性，视为未 pending
        # 启动窗口合并（性能）：首屏已渲染过、且距进程首次 welcome 调度未超
        # _WELCOME_STARTUP_MERGE_S 的重复调度，改为尾触去抖（600ms 内只渲染
        # 最后一次）；异常（stub/已销毁窗口）回退立即调度，不破坏既有语义。
        cls = type(self)
        now_m = time.monotonic()
        first_t = getattr(cls, "_welcome_first_schedule_at", None)
        if first_t is None:
            cls._welcome_first_schedule_at = now_m
            first_t = now_m
        try:
            rendered_once = bool(self._welcome_rendered_once)
        except AttributeError, RuntimeError:
            rendered_once = False
        if rendered_once and (now_m - first_t) < cls._WELCOME_STARTUP_MERGE_S:
            try:
                timer = getattr(self, "_welcome_startup_merge_timer", None)
                if timer is None:
                    from PyQt5.QtCore import QTimer as _QTimer

                    timer = _QTimer(self)
                    timer.setSingleShot(True)
                    timer.timeout.connect(lambda: self._safe_timer_call(self._on_welcome_merge_timeout))
                    self._welcome_startup_merge_timer = timer
                timer.start(cls._WELCOME_STARTUP_DEBOUNCE_MS)
                logger.debug(
                    f"[OpenAIChatToolWindow] _schedule_initial_welcome: 启动窗口合并去抖 "
                    f"{cls._WELCOME_STARTUP_DEBOUNCE_MS}ms（wid={self._window_id}）"
                )
                return
            except AttributeError, RuntimeError, TypeError:
                pass  # stub/已销毁窗口：回退立即调度
        self._welcome_render_pending = True
        self._welcome_render_pending_since = now
        cls = type(self)
        # 同批错峰：与上次调度间隔 < _WELCOME_SLOT_BATCH_GAP_S 才递增槽位
        # （同一事件循环批次的并发建窗/批量刷新）。超窗 = 用户先后独立操作，
        # 计数器归零 → 本次 delay=0 立即渲染，不再累积到 950ms。
        last_at = getattr(cls, "_welcome_last_schedule_at", None)
        if last_at is not None and (now - last_at) < cls._WELCOME_SLOT_BATCH_GAP_S:
            slot = getattr(cls, "_welcome_slot", 0) + 1
        else:
            slot = 1
        setattr(cls, "_welcome_slot", slot)
        setattr(cls, "_welcome_last_schedule_at", now)
        delay = ((slot - 1) % self._WELCOME_SLOT_COUNT) * self._WELCOME_SLOT_MS
        logger.debug(
            f"[OpenAIChatToolWindow] _schedule_initial_welcome: wid={self._window_id} slot={slot} delay={delay}ms"
        )
        QTimer.singleShot(delay, lambda: self._safe_timer_call(self._on_welcome_render_slot))

    def _on_welcome_render_slot(self):
        """交错调度槽位回调：清 pending 后实际渲染欢迎卡片

        🛡️ 消费判定：pending 为 False 说明排队期间已有别的路径完成渲染
        （_show_initial_welcome 成功即置 True 的凭证被消费掉），本次槽位
        直接作废，避免欢迎卡片刷新两次。
        """
        try:
            consumed = not self._welcome_render_pending
            self._welcome_render_pending = False
        except AttributeError, RuntimeError:
            consumed = False
        logger.debug(f"[OpenAIChatToolWindow] _on_welcome_render_slot fired: wid={self._window_id}")
        if consumed:
            logger.debug(
                f"[OpenAIChatToolWindow] _on_welcome_render_slot: 排队期间已渲染，跳过（wid={self._window_id}）"
            )
            return
        self._show_initial_welcome()

    def _on_welcome_merge_timeout(self):
        """启动窗口去抖 timer 到期：实际渲染

        不能复用 _on_welcome_render_slot：去抖分支不占 pending 凭证，而槽位回
        调带「消费判定」（pending=False 即跳过），会把自己误判成已被消费。
        """
        logger.debug(f"[OpenAIChatToolWindow] _on_welcome_merge_timeout fired: wid={self._window_id}")
        self._show_initial_welcome()

    def _cancel_pending_welcome_render(self):
        """作废排队中的欢迎卡重复渲染（渲染已落地后调用）

        _create_new_session / _notify_history_data_changed / _release_welcome_build_hold
        等多个入口都会调度渲染，同一事件循环批次内可能排两次（去抖 timer +
        立即渲染，或槽位 + 立即渲染）。渲染成功一次后，排队项渲染的内容必然
        与刚渲染的等价（都读同一份最新缓存），直接作废即可。
        """
        try:
            self._welcome_render_pending = False
            self._welcome_render_pending_since = None
            timer = getattr(self, "_welcome_startup_merge_timer", None)
            if timer is not None:
                timer.stop()
        except AttributeError, RuntimeError, TypeError:
            pass

    def _place_branch_widget(self) -> None:
        """欢迎页和会话标题栏共用插件提供的分支标签及其检测状态。"""
        branch = self.__dict__.get("_branch_widget")
        in_tray = self._welcome_layout_active and not self._is_temp_scope
        container = self.__dict__.get("_project_tray" if in_tray else "_project_branch_container")
        if branch is not None and container is not None and branch.parentWidget() is not container:
            from ...ui_plugin_registry import UIPluginRegistry

            slot = UIPluginRegistry.get_instance().get_titlebar_widget("branch")
            if slot is not None and slot.plugin_name == "worktree-manager":
                branch.installEventFilter(self)
            hidden = branch.isHidden()
            if in_tray:
                container.layout().insertWidget(1, branch)
            else:
                container.layout().addWidget(branch)
            branch.setVisible(not hidden)

    def _set_welcome_layout(self, active: bool) -> None:
        """空会话的项目选择器紧贴输入框，欢迎页占据整个聊天视口。"""
        if self._welcome_layout_active == active:
            return
        self._welcome_layout_active = active
        if (view := self.__dict__.get("_chat_viewport")) is not None:
            view.set_welcome_layout(active)
        if active:
            self._welcome_footer.prepare(home=self._initial_welcome_mode() == "sessions")
        else:
            self._welcome_footer.detach()
        self._place_branch_widget()
        bar = self.chat_scroll_area.verticalScrollBar()
        self._align_chat_messages(bar.minimum(), bar.maximum())
        session_bar = self.__dict__.get("_session_bar")
        from ..modules.title_bar_module import SessionBar

        if isinstance(session_bar, SessionBar):
            session_bar.set_welcome_mode(active)
        elif session_bar is not None:
            session_bar.setVisible(not active)
        self._project_tray.setVisible(active and not getattr(self, "_system_cards_open", False))
        if active:
            self._project_tray.refresh(self._current_project, self._is_temp_scope)
        self._sync_session_layout()

    def _sync_session_layout(self) -> None:
        """自下而上提交草稿、项目行和标题的高度，不泵全局事件，避免换绑中途重入。"""
        if self.__dict__.get("_composer_tray") is None or not self.isVisible():
            return
        session_bar = self.__dict__.get("_session_bar")
        root = self.layout()
        for layout in (
            self._input_card.layout(),
            self._input_card_wrapper.layout(),
            self._composer_tray.layout(),
            self._bottom_input_layout,
            session_bar.layout() if session_bar is not None else None,
            root,
        ):
            if layout is not None:
                layout.activate()
        if self._welcome_layout_active and root is not None:
            # 首页留白依赖输入区实际高度。
            if (footer := self._welcome_footer.layout()) is not None:
                footer.activate()
                root.activate()

    def _select_welcome_project(self, project: str) -> None:
        if self._is_temp_scope:
            # 唯一新建页草稿：项目抽屉选项目 = 退出临时态并切到该项目（不再新开标签页）
            self.set_temp_scope(False)
        if project != self._current_project:
            self._on_project_selected(project)
        self.input_area.setFocus()

    def _select_welcome_temporary(self) -> None:
        # 唯一新建页草稿：点「临时会话」把当前草稿切到临时态（不再新开标签页）。
        # 正式会话内从标题栏项目菜单点「临时会话」= 新建临时对话页，不能把当前会话转临时态
        # （那会把它指向 tmp 工作目录并让项目/分支胶囊消失）。
        if not self._is_temp_scope and not getattr(self, "_welcome_layout_active", False):
            tm = TabManagerWindow.get_instance()
            if tm is not None:
                tm.enter_new_chat(temp_scope=True)
                return
        if not self._is_temp_scope:
            self.set_temp_scope(True)
        self.input_area.setFocus()

    def set_temp_scope(self, enabled: bool) -> None:
        """动态切换临时会话态（唯一新建页草稿在普通 ↔ 临时之间切换）。

        临时态：会话不落盘、不进历史、工作目录指向 tmp-sessions/{window_id}；
        项目抽屉胶囊显示「临时会话」，项目/分支容器隐藏。
        草稿窗口复用不重建，输入框内容原样保留。
        """
        enabled = bool(enabled)
        if bool(self._is_temp_scope) == enabled:
            return
        self._is_temp_scope = enabled
        session = self.session_manager.get_current_session() if getattr(self, "session_manager", None) else None
        # 只同步空白草稿的临时属性：非空会话的 is_temp 在创建时已定，切临时态
        # 不能把正在聊的普通会话标成临时（否则切走时跳过落盘直接丢失）
        # 首问已提交但 user_added 还没回传时，空消息列表仍属于正在运行的会话。
        in_flight = session is not None and (self._is_streaming or self._session_is_running(session.session_id))
        if session is not None and not in_flight and is_session_empty(session):
            session.is_temp = enabled
            _edit_session(self, session, "temporary", enabled=enabled)
            if enabled:
                session.pin_on_first_save = False
                session.sidebar_section_draft = ""
        if not enabled:
            # 从临时态切回普通：没有保留的临时会话时清掉整页临时目录；
            # 还有保留的临时会话（历史列表可切回）时目录要留着当工作目录
            kept = bool(self.__dict__.get("_temp_sessions"))
            if not kept and session is not None and getattr(session, "is_temp", False):
                try:
                    kept = in_flight or not is_session_empty(session)
                except Exception:
                    kept = True
            if not kept:
                try:
                    import shutil

                    shutil.rmtree(
                        str(base_paths.get_app_data_dir() / "tmp-sessions" / str(getattr(self, "_window_id", ""))),
                        ignore_errors=True,
                    )
                except Exception:
                    pass
            container = getattr(self, "_project_branch_container", None)
            if container is not None:
                container.setVisible(True)
        # 强制下次同步重算工作目录（临时目录 ↔ 项目目录）
        self._last_synced_wd_key = None
        self._sync_working_directory()
        self._place_branch_widget()
        self._refresh_project_branch_style()
        self._sync_dialog_title()

    def _apply_temp_scope_projection(self, enabled, workdir=None, *, refresh_title=True):
        """执行端已绑定目标。这里不再读写会话、工作目录或清理磁盘。"""
        self._is_temp_scope = bool(enabled)
        self._projected_temp_workdir = str(workdir or "") if enabled else ""
        if enabled:
            self._has_temp_workspace = True
        container = getattr(self, "_project_branch_container", None)
        if container is not None:
            container.setVisible(not enabled)
        self._place_branch_widget()
        self._refresh_project_branch_style()
        if refresh_title:
            self._sync_dialog_title()

    def _remember_temp_session(self, session, *, running_hint=None) -> None:
        """登记临时会话到窗口保留表（切走不丢，历史列表「最近」可显示并切回）。

        空草稿不登记（没有内容，切走即弃）；临时会话不落盘，靠窗口内存保留。
        """
        if session is None or not getattr(session, "is_temp", False):
            return
        sid = str(getattr(session, "session_id", "") or "")
        if not sid:
            return
        try:
            running = self._session_is_running(sid) if running_hint is None else running_hint
            if is_session_empty(session) and not running:
                return
        except Exception:
            return
        box = self.__dict__.setdefault("_temp_sessions", {})
        box[sid] = session

    def _list_temp_sessions(self) -> list:
        """当前窗口的临时会话（不落盘、不归属任何项目），供历史列表「最近」分组显示。"""
        from ...dependencies import session_preview

        sessions = list((self.__dict__.get("_temp_sessions") or {}).values())
        cur = self.session_manager.get_current_session() if getattr(self, "session_manager", None) else None
        if cur is not None and getattr(cur, "is_temp", False):
            sessions.insert(0, cur)
        out = []
        seen = set()
        for session in sessions:
            if session is None:
                continue
            sid = str(getattr(session, "session_id", "") or "")
            if not sid or sid in seen:
                continue
            seen.add(sid)
            try:
                if is_session_empty(session):
                    continue
                messages = list(getattr(session, "messages", None) or [])
            except Exception:
                continue
            if not messages:
                continue
            title = str(getattr(session, "topic_summary", "") or getattr(session, "name", "") or "临时会话")
            out.append(
                {
                    "session_id": sid,
                    "title": title,
                    "preview": str(session_preview.get_message_preview(messages) or ""),
                    "last_time": str(getattr(session, "last_updated", "") or ""),
                    "message_count": len(messages),
                }
            )
        out.sort(key=lambda item: item["last_time"], reverse=True)
        return out

    def _close_temp_session(self, session_id: str) -> bool:
        """前后台临时会话均需空闲才能丢弃。关闭当前会话后保留页面的临时态。"""
        sid = str(session_id or "")
        if not sid:
            return False
        box = self.__dict__.setdefault("_temp_sessions", {})
        current = self.session_manager.get_current_session() if getattr(self, "session_manager", None) else None
        current_sid = str(getattr(current, "session_id", "") or "")
        is_current = bool(current is not None and current_sid == sid and getattr(current, "is_temp", False))
        if not is_current and sid not in box:
            return False
        if is_current and getattr(self, "_is_streaming", False):
            return False
        backend = self.__dict__.get("backend")
        if backend and backend.session_removal_busy(sid):
            return False
        box.pop(sid, None)
        if backend:
            self._drop_session_workspace_states([sid])
        if is_current:
            self._reset_after_chat_removal()
            # 临时对话页内新建的空白会话一律继承临时态（与 _create_new_session 同口径）
            new_session = self.session_manager.get_current_session() if getattr(self, "session_manager", None) else None
            if new_session is not None:
                new_session.is_temp = bool(self.__dict__.get("_is_temp_scope", False))
                if new_session.is_temp:
                    _edit_session(self, new_session, "temporary", enabled=True)
        self._notify_history_data_changed()
        return True

    def _promote_draft_tab(self) -> None:
        """唯一新建页草稿发出首条消息 → 转正为普通标签页（幂等）"""
        if not getattr(self, "_is_new_chat_draft", False):
            return
        self._is_new_chat_draft = False
        tm = TabManagerWindow.get_instance()
        if tm is not None and hasattr(tm, "promote_draft"):
            try:
                tm.promote_draft(self)
            except Exception:
                logger.exception("[MainWidget] 草稿转正标签页失败")

    def _new_chat_action(self) -> None:
        """「新建对话」入口：进入唯一新建页草稿（发消息前不占标签页）

        临时对话页内新建继承临时态（页内新建一律临时）：不传 temp_scope 时
        enter_new_chat 默认 False，会把临时态静默切回普通态，新会话和
        工作目录都掉回项目目录。
        """
        self._close_history_panel()
        temp_scope = bool(self.__dict__.get("_is_temp_scope", False))
        tm = TabManagerWindow.get_instance()
        if tm is not None and hasattr(tm, "enter_new_chat"):
            tm.enter_new_chat(temp_scope=temp_scope)
            return
        self._create_new_session(close_history=True)

    def _hide_welcome_cards(self):
        """从布局中移除所有欢迎卡片（widget 不删除，由 _welcome_card_cache 管理）"""
        self._set_welcome_layout(False)
        for i in range(self.chat_layout.count() - 1, -1, -1):
            item = self.chat_layout.itemAt(i)
            if item and item.widget():
                widget = item.widget()
                if getattr(widget, "_is_welcome", False):
                    self.chat_layout.removeWidget(widget)
                    widget.hide()

    @staticmethod
    def _initial_welcome_mode() -> str:
        """首页布局、缓存复用和建卡按同一套有效页签选择，保留暂时卸载的插件偏好。"""
        saved = base_settings().welcome_mode.value
        preferred = base_state.get("welcome_plugin_tab", "")
        if not preferred:
            return saved
        from ...ui_plugin_registry import UIPluginRegistry

        return resolve_initial_welcome_mode(saved, preferred, UIPluginRegistry.get_instance().get_welcome_tabs())

    def _can_restore_native_home(self) -> bool:
        """只复用已从消息列表摘下的原生首页。插件或页签设置变动后重新建卡。"""
        card = self.__dict__.get("_welcome_card_cache", {}).get(self._window_id)
        return bool(
            card is not None
            and not self._first_run_enabled
            and not self._welcome_card_tabs_stale()
            and card.isHidden()
            and self.chat_layout.indexOf(card) < 0
            and card._welcome_home
            and self._initial_welcome_mode() == "sessions"
        )

    def _can_keep_project_home(self) -> bool:
        """只保留独占聊天布局的原生首页，不复用旧项目的插件正文或消息。"""
        footer = self.__dict__.get("_welcome_footer")
        if footer is None or not footer.showing_home or self._first_run_enabled or self._displayed_session_id:
            return False
        if self.chat_layout.count() != 1 or self._welcome_card_tabs_stale():
            return False
        card = self._welcome_card_cache[self._window_id]
        return self.chat_layout.itemAt(0).widget() is card and card.isVisible()

    def _welcome_card_tabs_stale(self) -> bool:
        """缓存欢迎卡片的 tab 集合是否与当前插件注册表不一致（需重建）

        判据：卡片**已构建的按钮集合**（`_welcome_tab_ids`，创建/重建时刻的
        快照）与**当前注册表**（`_welcome_tab_specs()` 动态读取）不等即陈旧。
        插件新装/卸载会改变注册表 → 判定陈旧 → 走 invalidate + 重建补正。

        返回 True 也包含「无缓存卡片 / 卡片已销毁 / 接口异常」——这些场景无
        有效快照可比，交给重建路径兜底（与其他失效点语义一致）。
        """
        card = self._welcome_card_cache.get(self._window_id)
        if card is None or not MessageBatchMixin._qt_widget_alive(card):
            return True
        try:
            built_ids = [str(k) for k in (getattr(card, "_welcome_tab_ids", None) or [])]
            current_ids = [str(key) for key, _label in card._welcome_tab_specs()]
            # 程序可先 set_welcome_mode 再等待注册表刷新。如果选中的插件
            # 在按钮尚未同步时移除，列表快照虽相同，当前正文也必须退出失效 mode。
            mode = getattr(card, "_welcome_mode", "")
            if isinstance(mode, str) and mode and mode not in current_ids:
                return True
            # 按钮文案只在建卡时写入，热重载改 label（或重名下的 catalog 显示名）后
            # 必须判陈旧走重建，否则 tab 文案永远停在旧值。老卡片缺标签快照时
            # 退化为只比 key（保守兼容）。
            labels = getattr(card, "_welcome_tab_labels", None)
            if labels is not None:
                built_pairs = list(zip(built_ids, [str(lb) for lb in labels]))
                current_pairs = [(str(key), str(label)) for key, label in card._welcome_tab_specs()]
                if built_pairs != current_pairs:
                    return True
        except Exception:  # noqa: BLE001
            # 卡片异常（stub / API 变更）→ 保守判定陈旧，走重建路径
            return True
        return built_ids != current_ids

    def _welcome_project_context_key(self) -> tuple:
        """与 _build_ui_context 同口径的本地投影，故意不包含 session_id。"""
        state = self.__dict__
        project = state.get("_current_project") or ""
        temporary = bool(state.get("_is_temp_scope"))
        workdir = (state.get("_projected_temp_workdir") if temporary
                   else state.get("_current_workdir", {}).get(project)) or ""
        return (str(project), str(workdir), temporary)

    def _prepare_cached_welcome_card(self, card) -> bool:
        """欢迎页即将显示时，一次性收敛插件注册表及有变化的项目上下文。"""
        # 直接注册 welcome tab 以及启动期/向导期间注册可能早于刷新回执；
        # 复用已有卡片时始终核对列表快照，防止新增页签永远不可见。
        stale = self._welcome_card_tabs_stale()
        if stale or getattr(card, "_welcome_registry_dirty", False):
            if stale:
                refreshed = self._sync_welcome_card_tabs()
            else:
                refreshed = self._rerender_welcome_card()
            if not refreshed:
                return False
            card._welcome_registry_dirty = False
        return self._rerender_welcome_card(context_only=True, on_show=True)

    def _rerender_welcome_card(self, *, context_only=False, on_show=False) -> bool:
        """同 mode 重渲染欢迎卡片 body（不重建 QWebEngineView）

        场景：workdir 延迟同步（启动 2s / 项目切换）完成后，看板类 tab
        （project-dashboard）依赖 project_root，需强制重渲染才能拿到新值。
        set_welcome_mode(mode) 同 mode 也会走 _render_welcome_with_body，
        仅重写 markdown，不重建 QWebEngineView（省 100-500ms 主线程）。

        返回：True = 已重渲染或按约定跳过（内置 sessions / 无 mode，无需工作）；
        False = 无有效卡片或重渲染抛异常，调用方可回退整卡重建。
        """
        card = self._welcome_card_cache.get(self._window_id)
        if card is None:
            return False
        # 🛡️ 父链存活探测（见 _qt_widget_alive）
        if not MessageBatchMixin._qt_widget_alive(card):
            return False
        if context_only:
            signature = self._welcome_project_context_key()
            if signature == getattr(card, "_welcome_project_context", None):
                card._welcome_context_dirty = False
                return True
            if not on_show and (not card.isVisible() or getattr(self, "_displayed_session_id", None) is not None
                                or getattr(self, "_welcome_project_switch_pending", False)):
                card._welcome_context_dirty = True
                return True
        mode = getattr(card, "_welcome_mode", "")
        if not mode:
            return True
        if mode == "sessions":
            # 内置 mode 不依赖 project_root/workdir，跳过重渲染。
            # 否则每次 workdir 同步（启动 2s / 项目切换）都会全量重渲染：
            # _render_welcome_with_body 每次生成随机 greeting → markdown/HTML
            # 必然变化 → updateContent 重建 DOM → sessions 卡片进入动画
            # 重复播放一遍（stagger fade-in 出现"播两遍"）。
            if context_only:
                card._welcome_project_context = signature
                card._welcome_context_dirty = False
            return True
        try:
            card.set_welcome_mode(mode)
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[_rerender_welcome_card] re-render failed: {e}")
            return False

    def _sync_welcome_card_tabs(self) -> bool:
        """页签集合/文案变化时就地同步缓存欢迎卡片（不销毁整卡、不重建 QWebEngineView）

        场景：插件热重载/安装更新走「unload → install → load」——unload 一卸载
        插件 tab 就短暂缺席（或热重载改了 label），判定陈旧直接 invalidate 整卡
        → 稍后重建，欢迎卡片肉眼闪一下。这里改为原地重建 tab 栏：
        当前 mode 仍在 → 重渲染 body；当前 mode 的 tab 被卸载 → 切到初始/首个可用
        mode。返回 False 表示无有效卡片 / 卡片不支持重建，调用方回退整卡失效。

        Returns:
            True = 已就地同步；False = 无卡片/失败，回退整卡重建。
        """
        card = self._welcome_card_cache.get(self._window_id)
        if card is None or not MessageBatchMixin._qt_widget_alive(card):
            return False
        rebuild = getattr(card, "_rebuild_welcome_tab_buttons", None)
        if not callable(rebuild):
            return False
        try:
            mode = str(getattr(card, "_welcome_mode", "") or "")
            rebuild(current_mode=mode or None)
            ids = [str(k) for k in (getattr(card, "_welcome_tab_ids", None) or [])]
            deferred = getattr(card, "_welcome_deferred_mode", "")
            if deferred and deferred in ids:
                card.set_welcome_mode(deferred)
                card._welcome_deferred_mode = ""
                return True
            if mode and mode in ids:
                return self._rerender_welcome_card()
            # 当前 tab 被卸载：记住本窗口此前选择，待其重新注册再恢复。
            # 若当前已经是临时 fallback，保留原来的恢复目标。
            if mode and not deferred:
                card._welcome_deferred_mode = mode
            # 回退到初始 mode（仍注册）或首个可用 tab
            try:
                fallback = str(self._initial_welcome_mode() or "")
            except Exception:
                fallback = ""
            if fallback not in ids:
                fallback = ids[0] if ids else "sessions"
            card.set_welcome_mode(fallback)
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[_sync_welcome_card_tabs] sync failed: {e}")
            return False

    def _invalidate_welcome_card(self):
        """显式失效欢迎卡片缓存（pop + delete widget）

        欢迎卡片属于窗口，不属于历史会话。会话切换只停车；正常的项目切换、
        插件热更走原卡片更新。仅无法安全复用、卡片失效等场景走本销毁兜底。

        性能：失效后下次显示会重建 QWebEngineView（~100-500ms 主线程占用）。
        同窗口内无变化的重复调用仍走缓存命中路径，性能优化保留。
        之所以不能仅靠 sip.isdeleted 兜底：_clear_chat_area 之后
        QTimer.singleShot(0, _show_initial_welcome) 存在竞态——
        若 singleShot 回调先于 deleteLater 真正执行，sip.isdeleted 仍为 False，
        缓存命中即返回旧卡片，导致「新建/切项目后欢迎卡片数据不刷新」。

        调用点：插件注册表原地同步失败、欢迎卡片失效以及显式重建等兜底。
        """
        cached = self._welcome_card_cache.pop(self._window_id, None)
        if cached is None:
            return
        # 🛡️ 父链存活探测（单点 sip.isdeleted 不足以拦下「随父容器被递归删除」
        # 的悬垂 widget，实测会导致 hide() access violation 闪退）
        if not MessageBatchMixin._qt_widget_alive(cached):
            return
        # 从 chat_layout 摘除：**必须先于 setParent(None)**。
        # setParent(None) 会让 widget 从布局的 item 列表移除吗？不会——Qt 只在
        # reparent 时同步摘 item，但本处的隐患是时序：deleteLater() 只是把销毁
        # 事件排进队列，**并不立即执行**。若不同步清掉 layout item，紧随其后的
        # 重建路径（_refresh_welcome_cards → _schedule_initial_welcome →
        # _show_initial_welcome → _clear_chat_area）会用 takeAt(0) 把这个
        # "已标记待删"的 widget 再取出来并对其 hide()（delete_widgets=False 分支）
        # → 对已脱离父树的 QWebEngineView 调 hide() → access violation 闪退。
        # 实测 2026-10-15 13:41 / 13:42 连崩两次，崩点正是
        # _clear_chat_area 的 widget.hide()。
        # removeWidget 只摘 item 不动 widget 生命周期，安全。
        try:
            self.chat_layout.removeWidget(cached)
        except Exception:
            pass
        # 🛡️ 必须先 hide() 再 setParent(None)：可见卡片（含 QWebEngineView 原生
        # HWND）若直接脱离父窗口树会变成独立顶层窗口 → Chromium 弹出原生窗口
        # （白窗一闪），deleteLater 之后才销毁。先隐藏摘除可见性，再断父引用。
        try:
            cached.hide()
            cached.setParent(None)
        except Exception:
            pass
        # 🛡️ 打上待删标记：deleteLater() 只把销毁事件排进队列，不立即执行。
        # 在事件轮到之前，任何路径（_clear_chat_area 的 takeAt / 其他清理函数）
        # 再对这个已脱离父树的 QWebEngineView 调 hide()/setParent 都会
        # access violation。标记让下游能识别并跳过。
        try:
            cached._pending_delete = True
        except Exception:
            pass
        cached.deleteLater()
