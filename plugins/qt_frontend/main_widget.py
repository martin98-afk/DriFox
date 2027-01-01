# -*- coding: utf-8 -*-
from __future__ import annotations

import contextlib
import copy
import os
import sys
import tempfile
import threading
import time
import weakref
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import orjson as json
from PyQt5 import sip
from loguru import logger
from PyQt5.QtCore import (
    QElapsedTimer,
    QEvent,
    QEventLoop,
    QFileSystemWatcher,
    QPoint,
    Qt,
    QThreadPool,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
    pyqtSlot,
)
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QHBoxLayout,
    QSizePolicy,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)
from .qt.controls import PushButton, SingleDirectionScrollArea, TransparentToolButton
from .qt.info_bar import InfoBar, InfoBarPosition
from .utils.app_icon import AppIcon

from .dependencies import constants
from .dependencies import chat_session
ChatSession = chat_session.ChatSession
from .dependencies import builtin_commands
from .dependencies import command_parser
from .dependencies import model_metadata
get_model_capabilities = model_metadata.get_model_capabilities
from .utils import memory_governor
_cleanup_global_lru_caches = memory_governor._cleanup_global_lru_caches
from .dependencies import tool_permission_controller
from . import window_registry
from .session_client import session_ids


from .dependencies import base_state
from .dependencies import base_settings, base_configuration
from .utils.design_tokens import (
    Animations,
    Colors,
    opaque_surface_color,
    qcolor_from_token,
    scale_font_size,
    set_style_sheet_if_changed,
)
from .utils.theme_manager import theme_manager
from .utils.scroll_tuning import ScrollIdleTimer
from .dependencies import base_paths
from .utils.appearance import get_icon

# ── App Widget 导入 ──
# Note: 保留模块级导入而非方法内导入，因为 widget 类型在 100+ 方法中通过 isinstance 引用，
# 方法级导入无法跨方法共享。仅将重型导入 plugins.tool_backend.toolkit.tool_classifier 移入方法。
from .widgets.bottom_input_area import (
    InputGlowUnderlay,
)
from .widgets.chat_viewport import ChatViewport, reading_bounds
from .widgets.composer_buttons import ComposerButton
from .widgets.composer_surface import ComposerSurface
from .widgets.file_drop import FILE_DRAG_EVENTS

from .widgets.tab_manager_window import TabManagerWindow
from .widgets import tool_window
from .widgets.tool_window import ToolWindow, _ToolReloadNoticeBridge
from .widgets.cards import (
    BottomCardContainer,
    CardManager as CardManager,
    CompletionCardContainer,
    ContainerType,
    TopCardContainer,
)
from .widgets.question_edge_navigator import (
    QuestionEdgeNavigator,
)

# [PERF] 设置卡导入纪律：顶层仅保留 __init__/setup_ui 直线构造的卡片；
# 延迟构建（_ensure_*）与运行时回调使用的卡片全部在使用点函数内导入，
# 避免启动链拉起 mcp(~750ms)/requests/engines 等重依赖。
from .widgets.cards.settings.base_settings_card import (
    BaseSettingsCard,
)
from .widgets.conversation_node_preview import (
    ConversationNodePreview,
)
from .widgets.height_commit_batch import HeightCommitBatch
from .widgets.conversation.history_first_paint_mixin import HistoryFirstPaintMixin
from .widgets.conversation.reading_position_mixin import ReadingPositionMixin, _chat_layout_geometry
from .widgets.conversation.scroll_follow_mixin import ScrollFollowMixin
from .widgets.conversation.attachment_input_mixin import (
    AttachmentInputMixin,
    _image_path_to_data_uri as _image_path_to_data_uri,
)
from .widgets.resize_orchestrator import ResizeOrchestrator
from .widgets.servo_view import chat_servo_owner
from .widgets.message_card import (
    MessageCard as MessageCard,
    user_bubble_target_width,
)

# [T15] clear_global_render_cache 源头直取：message_card 已删 per-card 转发，
# 主窗口清缓存提升（消息卡循环前一次）直接从 card_render_core 导入
from .widgets.ui_helpers import (
    CHAT_SCROLL_STYLE,
)


# 滚动/贴底相关共享常量已抽到 plugins.qt_frontend.widgets.conversation.constants（同名 re-export 供本模块使用）
from .widgets.conversation.constants import (  # noqa: E402, F401
    AT_BOTTOM_TOLERANCE,
    JUMP_SCROLL_LOCK_HARD_CAP_MS,
    JUMP_SCROLL_LOCK_TAIL_MS,
    JUMP_SETTLE_INTERVAL_MS,
    JUMP_SETTLE_MAX_TRIES,
    SCROLL_DIAG,
    SCROLL_JUMP_SHOW_THRESHOLD,
    SCROLL_MAX_CACHE_TTL,
    STREAM_BOTTOM_EVENT_DRIVEN,
)
from .widgets.conversation.appearance_mixin import ConversationAppearanceMixin
from .widgets.conversation.history_navigation_mixin import HistoryNavigationMixin
from .widgets.conversation.history_sessions_mixin import HistorySessionMixin
from .widgets.conversation.message_actions_mixin import MessageActionsMixin
from .widgets.conversation.message_batches_mixin import (
    MessageBatchMixin,
    _QUOTA_UNLOAD_BUDGET_S as _QUOTA_UNLOAD_BUDGET_S,
    _IDLE_RECYCLE_CARD_LIMIT as _IDLE_RECYCLE_CARD_LIMIT,
    _IDLE_RENDER_BUDGET_S as _IDLE_RENDER_BUDGET_S,
    _SCROLL_RENDER_BUDGET_S as _SCROLL_RENDER_BUDGET_S,
    _MAX_ESTIMATED_CARD_H as _MAX_ESTIMATED_CARD_H,
    _short_reply_height as _short_reply_height,
    _chat_message_cards,
    _schedule_lazy_batch as _schedule_lazy_batch,
    _LazyCardQueue,
    _clear_lazy_queue,
    _defer_placeholder_layout,
    _measure_recycled_batch as _measure_recycled_batch,
    _still_owns_batch as _still_owns_batch,
    _rendered_web_pages as _rendered_web_pages,
)
from .widgets.conversation.model_selection_mixin import ModelSelectionMixin
from .widgets.conversation.project_mixin import (
    ProjectMixin,
    _ProjectUrlImportThread,
    _ProjectExportThread as _ProjectExportThread,
    _ProjectImportOptionDialog as _ProjectImportOptionDialog,
)
from .widgets.conversation.reply_mixin import ReplyMixin, resolve_busy_behavior as resolve_busy_behavior
from .widgets.conversation.session_events_mixin import (
    SessionEventsMixin,
    _TITLE_TRIGGER_HOOK_EVENTS as _TITLE_TRIGGER_HOOK_EVENTS,
    _TITLE_FALLBACK_MAX_CHARS as _TITLE_FALLBACK_MAX_CHARS,
    _title_placeholder_for_message as _title_placeholder_for_message,
    _round_msg_equal as _round_msg_equal,
    _round_msg_without_stream_text as _round_msg_without_stream_text,
    _round_append_ops as _round_append_ops,
    _round_delta_ops as _round_delta_ops,
    _card_round_snapshot_texts as _card_round_snapshot_texts,
    _card_matches_round_snapshot as _card_matches_round_snapshot,
    _apply_round_delta_to_card as _apply_round_delta_to_card,
)
from .widgets.conversation.session_support import (
    _read_for_display as _read_for_display,
    _restore_for_display as _restore_for_display,
    _edit_session,
    _mw_attr,
    _bottom_notice,
    _HistoryLoadRequest,
)
from .widgets.conversation.team_mixin import TeamConversationMixin
from .widgets.conversation.team_state import (
    _mw_team_current_session_id as _mw_team_current_session_id,
    _mw_team_runtime as _mw_team_runtime,
    _mw_team_member_id,
    _mw_team_is_bound_member as _mw_team_is_bound_member,
    _mw_team_known_ids as _mw_team_known_ids,
    _mw_team_injected_list as _mw_team_injected_list,
    _mw_team_member_ids as _mw_team_member_ids,
    _mw_member_id_from_mailbox_path as _mw_member_id_from_mailbox_path,
)
from .widgets.conversation.welcome_mixin import WelcomeMixin

# 宽度同步分帧批大小：实测 sync_width 约 1.4ms/张（setMin/MaxWidth 布局失效
# + update_height 的 runJavaScript IPC），8 张 ≈ 11ms，低于单帧预算（16ms），
# 保证批间让出主线程后 UI 无冻结感。
# ⚠️ 故意放模块级而非类属性：热重载会把新方法应用到旧实例上，
# 新增的类常量不在旧类里（self._SYNC_WIDTH_BATCH 会 AttributeError），
# 模块级常量经函数 __globals__ 查找，新旧实例都安全。
_SYNC_WIDTH_BATCH = 8
# 给同一帧的输入、布局与绘制留出时间。单张卡不可中断，每张完成后检查。
_RESIZE_WORK_MS = 8

# [PERF] 卡片恢复（set_resize_preview_mode(False) → viewer.show()）按时间预算分批。
# 实测 show 是恢复阶段唯一大头：约 6.4ms/张（短消息）~12ms/张（长回复 1800px），
# 而 update_height 的 runJavaScript 只占 ~1ms（12 张共 1ms），可忽略。
# 旧实现「视口±400px 一次性全量 + 离屏 20 张/批」在视口内 11 张时单帧冻结
# 70~130ms。改为按实测耗时自适应批大小，把单帧压进 ~20ms。
_RESTORE_BATCH_INIT = 4  # 首批：4 张 ≈ 27ms，卡片少时一次收尾、不额外延迟
_RESTORE_BATCH_MAX = 8
_RESTORE_BATCH_MIN = 1
_RESTORE_BATCH_FAST_MS = 8  # 本批快于此 → 下一批扩容
_RESTORE_BATCH_SLOW_MS = 20  # 本批慢于此 → 下一批缩容
_RESTORE_INTERVAL_VISIBLE_MS = 16  # 视口内未恢复完：让出一帧
_RESTORE_INTERVAL_OFFSCREEN_MS = 30  # 已进入离屏段：沿用旧节奏

# 聊天区、输入框和消息卡片共用窗口过滤器。绘制及子控件增删无需读取滚动或拖放状态。
_CHAT_FILTER_EVENTS = frozenset(
    {
        QEvent.WindowActivate,
        QEvent.Move,
        QEvent.Resize,
        QEvent.Hide,
        QEvent.ParentChange,
        QEvent.DeferredDelete,
        QEvent.LayoutRequest,
        QEvent.Wheel,
        QEvent.MouseButtonPress,
        QEvent.MouseMove,
        *FILE_DRAG_EVENTS,
    }
)

def _mount_bottom_card(window, name: str, card, *, system=False):
    """首次构造时完成注册。关闭回调不延长宿主的生命周期。"""
    card.setVisible(False)
    if system:
        card.setMinimumHeight(250)
        owner = weakref.ref(window)

        def closed():
            host = owner()
            if host is not None and not getattr(host, "_is_destroyed", False):
                host._card_manager.hide_card(name, host._window_id)
                host._restore_after_system_close()

        card.closed.connect(closed)
    window._card_manager.register_card(window._window_id, ContainerType.BOTTOM, name, card, system_card=system)
    window._bottom_card_container.add_card(name, card)


def _primary_screen_dpr() -> float:
    """主屏 devicePixelRatio（取不到回落 1.0）。

    只用于启动期计算并发渲染配额（``memory_governor.effective_render_quota``）：
    QWidget 尚未上屏时 ``self.devicePixelRatioF()`` 会回落 1.0，用主屏值更准。
    """
    try:
        from PyQt5.QtWidgets import QApplication

        scr = QApplication.primaryScreen()
        return float(scr.devicePixelRatio()) if scr is not None else 1.0
    except Exception:
        return 1.0


_test_assume_active_warned = False  # [MEM] 测试态告警哨兵（DRIFOX_TEST_ASSUME_ACTIVE 只告警一次）


def _is_current_tab_active(win) -> bool:
    """[MEM] 窗口「是否当前标签」判据：Tab 场景下 isActiveWindow() 恒 False，不可用。

    所有 OpenAIChatToolWindow 都嵌在唯一顶层 TabManagerWindow 的 QStackedWidget
    里（子 widget），Qt 的 isActiveWindow() 对子 widget 恒返回 False：旧
    ``_is_active_window_for_recycle`` 因此恒 False，强回收从未走保守分支
    （阈值/keep/离屏护栏的保守档全部未生效），反复 kill 当前窗口造成
    RSS 锯齿（实测 −242 / +280MB 级跳变）。

    ⚠️ 判的是「标签激活」而**非 OS 焦点**，两者必须分离：用户 alt-tab 到
    别的应用时 activeWindow() 变 None，若把「OS 失焦」也判成非活动，则
    包括用户正在看的当前标签在内全部窗口都被判非活动，配额分档与强回收
    的保守护栏对当前标签全部失效，频繁 alt-tab 的工作流每次切回都卡。

    判据分层：
    0) 残骸兜底：sip.isdeleted / _is_destroyed（alive_window_instances 不过滤）
    1) 顶层窗口级：顶层隐藏 / 最小化 → 非当前标签（可见性不依赖 OS 焦点）
    2) 多标签级：读 _tab_panel.active_index（TabManagerWindow.get_current_window），
       不受覆盖层保活页「不 hide」不变式与 300ms 滑动期两页同时 show 的影响
       —— 事件与 isVisible() 都不能当状态用，只有这个读数可靠。
    3) 兜底：单窗口 / 非 Tab 模式回退 isVisible 判定。
    异常一律降级 False（回收安全侧）。

    测试钩子：``DRIFOX_TEST_ASSUME_ACTIVE=1`` 仅用于隔离测试（CI / 无头 / 出屏
    窗口拿不到 OS 前台，事件时序与生产不同），跳过可见性前置检查后仍走标签级
    判据；生产环境无意义，命中时打一条 WARNING 便于从日志识别测试态。
    """
    global _test_assume_active_warned
    test_mode = os.environ.get("DRIFOX_TEST_ASSUME_ACTIVE") == "1"
    if test_mode and not _test_assume_active_warned:
        _test_assume_active_warned = True
        try:
            logger.warning(
                "[MEM] DRIFOX_TEST_ASSUME_ACTIVE=1：活跃度判据进入测试态"
                "（跳过可见性/焦点前置检查）。仅用于隔离测试，生产环境无意义。"
            )
        except Exception:
            pass
    try:
        from PyQt5 import sip

        if sip.isdeleted(win):
            return False
    except Exception:
        pass
    if getattr(win, "_is_destroyed", False):
        return False
    try:
        top = win.window() or win
        if not test_mode and (not top.isVisible() or top.isMinimized()):
            return False
    except (RuntimeError, AttributeError):
        return False
    try:
        from .widgets.tab_manager_window import TabManagerWindow

        tm = TabManagerWindow.get_instance()
        if tm is not None and tm.isVisible():
            return tm.get_current_window() is win
    except Exception:
        pass
    try:
        # 单窗口 / 非 Tab 模式兑底：可见即可（无焦点语义）
        if test_mode:
            return True
        return bool(win.isVisible())
    except (RuntimeError, AttributeError):
        return False


# ── 应用级共享线程池（标题生成等窗口后台任务的宿主）──
# 历史：每个窗口自建 QThreadPool 承载标题生成任务。关闭窗口时 closeEvent 的
# waitForDone(1000) 会同步等满 1 秒（实测 1000.2ms，占关页耗时 94%），且池
# 随窗口回收时析构会再次同步等待任务跑完（实测按任务剩余时长阻塞）。标题
# 生成是 LLM HTTP 往返（常 3-10s），"刚对话完就关页"必然撞上 → 关闭卡 1s+。
# 改为应用级共享池：任务生命周期脱离窗口，窗口销毁不再等待、池析构不再
# 拖累关页（任务取消由各调用方自行处理）。
_gen_thread_pool_shared: Optional[QThreadPool] = None


def _get_gen_thread_pool() -> QThreadPool:
    """获取应用级共享线程池（懒建；maxThreadCount=2 与原窗口池口径一致）"""
    global _gen_thread_pool_shared
    if _gen_thread_pool_shared is None:
        _gen_thread_pool_shared = QThreadPool()
        _gen_thread_pool_shared.setMaxThreadCount(2)
    return _gen_thread_pool_shared

def _pressure_targets():
    """沿用窗口注册表的弱引用，避免定时器额外持有关闭的会话。"""
    for win in window_registry.alive_window_instances():
        if memory_governor._is_sip_deleted(win) or getattr(win, "_is_destroyed", False) or not win._batch_cards:
            continue
        if win._is_virtual_recycling or win._is_loading_history_batches or win._is_jump_in_flight():
            continue
        yield win, _is_current_tab_active(win)


def _check_renderer_pressure():
    memory_governor.enforce_renderer_pressure_for_windows(_pressure_targets())


def _ensure_pressure_timer():
    """一个应用共享一次 15 秒检查。定时器随 QApplication 销毁。"""
    app = QApplication.instance()
    if app is None or getattr(app, "_drifox_pressure_timer", None) is not None:
        return
    timer = QTimer(app)
    timer.timeout.connect(_check_renderer_pressure)
    timer.start(15_000)
    app._drifox_pressure_timer = timer


def _warmup_qt_renderer_if_enabled() -> None:
    """启动空闲预热：头像字体（所有通道）+ 纯 Qt 渲染器控件（仅该通道，WebEngine 不建）。"""
    # 个人账号行字母头像的字体/度量缓存与渲染通道无关，启动空闲期统一预热一次
    # （构造期已预热；此处覆盖未构造侧栏或字号变化后的场景，命中缓存几乎零成本）
    try:
        from .widgets.cards.settings.personal_account_row import warmup_avatar_text

        warmup_avatar_text()
    except Exception:  # noqa: BLE001 - 预热失败不影响功能
        logger.debug("[MainWidget] 头像字体预热失败", exc_info=True)
    try:
        from .widgets.card_render_core import _qt_renderer_enabled

        if not _qt_renderer_enabled():
            return
        from .widgets.markdown_block_viewer import warmup_qt_renderer

        warmup_qt_renderer()
    except Exception:  # noqa: BLE001 - 预热失败不影响功能
        logger.debug("[MainWidget] Qt 渲染器预热失败", exc_info=True)


# ── 临时页归属：psutil 首次调用后台预热 ─────────────────────────
# macOS 首次 psutil.Process(...).create_time() 会冷初始化解进程信息（实测
# 55~156ms，栈 psutil._psosx._get_kinfo_proc），不得在 UI 线程调用。
_self_create_time: float | None = None
_self_create_time_lock = threading.Lock()
_temp_owner_pending_windows: set[str] = set()
_temp_owner_write_lock = threading.Lock()
_temp_owner_warmup_thread: threading.Thread | None = None
# 本进程正在使用/刚创建临时页目录的窗口 id：启动清扫后台并发时保护
_live_temp_window_ids: set[str] = set()


def _atomic_write_text(path: Path, text: str) -> None:
    """同目录临时文件 + os.replace 原子替换（防并发读方读到半写 json）；失败清理临时文件。"""
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _prepare_temp_owner_create_time(window_id: str) -> float | None:
    """返回已缓存的进程启动时间；未就绪时登记 window_id 并启动后台预热。"""
    global _temp_owner_warmup_thread
    thread = None
    with _self_create_time_lock:
        value = _self_create_time
        if value is None:
            _temp_owner_pending_windows.add(window_id)
            if _temp_owner_warmup_thread is None:
                thread = threading.Thread(
                    target=_fill_temp_owner_create_time,
                    name="temp-owner-create-time",
                    daemon=True,
                )
                _temp_owner_warmup_thread = thread
    if thread is not None:
        thread.start()
    return value


def _fill_temp_owner_create_time() -> None:
    """后台线程：取本进程启动时间并回填待补写的归属文件（仅文件系统，不碰 Qt）。"""
    global _self_create_time, _temp_owner_warmup_thread
    try:
        import psutil

        value = float(psutil.Process(os.getpid()).create_time())
    except Exception:
        value = 0.0
    with _self_create_time_lock:
        _self_create_time = value
        pending = list(_temp_owner_pending_windows)
        _temp_owner_pending_windows.clear()
        _temp_owner_warmup_thread = None
    if not pending or value <= 0.0:
        return
    try:
        import json

        owner_dir = OpenAIChatToolWindow._temp_owner_dir()
        with _temp_owner_write_lock:
            for window_id in pending:
                path = owner_dir / f"{window_id}.json"
                if not path.is_file():
                    continue
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if int(data.get("pid") or 0) != os.getpid():
                    continue
                data["create_time"] = value
                _atomic_write_text(path, json.dumps(data))
    except Exception:
        pass


class OpenAIChatToolWindow(
    ToolWindow,
    HistoryFirstPaintMixin,
    ReadingPositionMixin,
    ScrollFollowMixin,
    AttachmentInputMixin,
    TeamConversationMixin,
    ModelSelectionMixin,
    ConversationAppearanceMixin,
    WelcomeMixin,
    MessageBatchMixin,
    HistorySessionMixin,
    HistoryNavigationMixin,
    MessageActionsMixin,
    ReplyMixin,
    SessionEventsMixin,
    ProjectMixin,
):
    name = "飘狐"
    icon = get_icon("drifox")
    # 所有窗口实例列表（用于广播事件）已外提到 plugins.qt_frontend.window_registry.window_instances
    session_manager = None
    _valid_configs: Dict[str, Dict[str, Any]] = {}
    history_manager = None
    _current_agent: str = "build"
    _current_session_id: Optional[str] = None
    _is_welcome = False
    _welcome_layout_active = False
    _first_run_enabled = False
    _first_run_guide = None
    _is_searching: bool = False
    _search_results: List[int] = []
    _current_search_index: int = -1
    _is_continuing: bool = False
    _processed_tool_ids: set = set()
    _current_assistant_card = None
    _tool_call_depth: int = 0
    _pending_tool_calls: int = 0
    _first_tool_result: bool = True
    _question_floating_widget = None
    _question_tool_call_id = None
    # 权限审批浮动卡（懒创建；与提问卡解耦，走结构化决策回传）
    _permission_floating_widget = None
    # 待决审批的 tool_call_id（宿主自持：决策到达时 worker 可能已结束或 pending 已清空）
    _pending_permission_id = None
    _system_cards_open: bool = False  # 是否有系统卡片正在打开（用于 _do_hide_input_area 做竞态保护）
    _window_active: bool = True
    # 插件热重载窗口级去重（D 修复）：
    # plugin_changed 信号广播到全部 backend 实例（多窗口），同一事件
    # 每个窗口各执行一遍 _on_plugin_hot_reload。类级指纹 + 短窗抑制，
    # 只让首个窗口执行完整刷新链路，其余窗口直接 return。
    # 指纹 = result 序列化（同一次广播 result 相同）；10s 短窗内同指纹只执行一次。
    # _last_hot_reload_fingerprint 已外提到 plugins.qt_frontend.window_registry.last_hot_reload_fingerprint
    _last_hot_reload_at: float = 0.0
    # 工具热重载风险通知：进程级注册标记（多窗口只注册一次 listener）
    _tool_reload_notice_registered: bool = False
    # 团队模板加载延迟（ms）：会话化后成员会话同步创建，仅保留常量供历史引用/测试
    _TEMPLATE_JOIN_DELAY_MS: int = 300
    # 团队 join 就绪轮询间隔（历史窗口模型常量，会话化后不再使用）
    _TEAM_JOIN_MAX_RETRIES: int = 30
    _TEAM_JOIN_RETRY_INTERVAL_MS: int = 50
    # resize 防抖间隔（（ms）：80ms 已足够覆盖感知刷新率，减少慢速 resize
    # 拖拽场景下的冗余布局重算（每帧比 16ms/32ms 少一次）。
    _RESIZE_DEBOUNCE_MS: int = 80
    # 判定"视口内卡片"的上下缓冲（px）：resize 结束后该范围内的卡片一次性
    # 恢复真实内容，其余离屏卡片分批恢复。缓冲略大于一屏可避免滚动时
    # 立刻撞上尚未恢复的占位卡片。
    _RESTORE_VISIBLE_BUFFER: int = 400
    # 新建任务：相邻成员窗口会话创建的交错间隔（C3，避免 N 窗同步链冻结 UI）
    _TEAM_NEW_TASK_STAGGER_MS: int = 50
    # 模板加载时待排列的新窗口计数（延迟 join 完成后递减，归零时触发自动排列）
    _pending_arrange_count: int = 0
    # 系统配置卡片 ID 列表 — 这些卡片打开时自动隐藏输入区域。
    # 列表可由 register_system_card() 动态扩展（UI 插件注册浮动卡片时调用）。
    # 单一真相源：_on_system_card_opened/_on_system_card_closed 通过 instance 属性访问，
    # 避免两处硬编码列表漂移。
    # aboutToQuit 全局注册守卫（仅首个窗口连接一次）
    _about_to_quit_connected: bool = False
    # 子智能体日志全局清理 timer 已外提到
    # plugins.qt_frontend.window_registry.subagent_log_cleanup_timer（类级单例，不随窗口销毁）

    _BASE_SYSTEM_CARD_IDS = (
        # 模型选择已改为悬浮窗（ModelSelectorPopup），不占卡片槽位、不隐藏输入区
        "model_config",
        "memory",
        "history",
        "tool_control",
        "share",
    )
    # AutoLoop 状态（已插件化：运行状态由插件管理，主程序仅维护独占模式计数）
    _exclusive_ui_modes: set = set()
    _history_preview_messages: Optional[List[dict]] = None
    _history_preview_title: str = ""
    # Tab 模式下延迟刷新的标记（主题变更时非可见窗口跳过刷新，激活时补刷）
    _theme_needs_refresh: bool = False
    # P5b：延迟刷新时记录的待刷 scope（theme/font_family/font_size/None），
    # 切回 tab 补刷时按此精确执行，避免漏刷字体字号（V2 方案 A）
    _theme_needs_refresh_scope: str | None = None
    # 内置 function 命令 → 方法名（类级映射；实例 dict 只承载动态注册如 UI 插件命令）
    # 查找顺序：实例 dict（动态）→ 本类级表（getattr 解析）→ FunctionCommandHandlers 全局 → 硬编码
    _BUILTIN_COMMAND_HANDLER_NAMES: Dict[str, str] = {
        # subagents/todos 已迁插件（handler 走 FunctionCommandHandlers 全局表）
        "team": "_handle_team_command",
        "toggle-window": "_handle_toggle_window_command",
        "clear": "_handle_clear_command",
        "toggle-sidebar": "_handle_toggle_sidebar_command",
        "toggle-workbench": "_handle_toggle_workbench_command",
    }
    # git 分支缓存已随工作树插件化迁入 plugins/worktree-manager（WorktreeService._branch_cache）
    # perf: (#6a-fix2) waiting/force_pass 两标记已移入 __init__ 实例化：
    # 类级作用域会让 A 窗的 pend 被 B 窗装配置抹掉（跨窗互踩，review #8c）
    # 与 _valid_configs 的多窗口隔离口径对齐
    insertResponse = pyqtSignal(str)
    createResponse = pyqtSignal(str)
    contextActionRequested = pyqtSignal(str, str)
    # 上下文占用快照后台化桥接（A 优化）：快照线程池 → 主线程画圆环
    _ctx_usage_ready = pyqtSignal(int, str, object, str)
    # [PERF] 重载上下文快照后台化桥接（P1）：_restore_meta_from_batch 首算
    # 移出主线程，gen/sid 双校验回填缓存后补刷可见 assistant 卡
    _reload_ctx_ready = pyqtSignal(int, str, object, str)
    # 冷打开在后台读完正文和工具附加字段，一次交给主线程。
    _history_load_ready = pyqtSignal(object, object)
    _branch_ready = pyqtSignal(object, object, str)
    _interrupt_complete = pyqtSignal(object, object)  # 中断完成后主线程回调
    # [PERF] 图片附件后台编码完成回主线程：上下文打包 dict（含 user_content）
    _deferred_send_ready = pyqtSignal(object)
    toolStartUiSyncRequested = pyqtSignal(str, str, object, str)
    ai_state_changed = pyqtSignal(str)
    # models.dev 动态模型数据后台刷新完成（后台线程 → 主线程）
    _models_dev_ready = pyqtSignal(object)
    # 工具注册表变更桥接（registry.on_change 回调可能来自后台 watcher 线程 → 主线程）
    _tool_registry_changed = pyqtSignal(int)
    # 动作队列入队桥接（enqueue 回调线程 → 主线程）：空闲期入队的动作立即 drain。
    # 原契约只在 _on_stream_finished 末尾 drain，空闲期入队（如定时器 session.send）
    # 无人消费会永久滞留。
    _action_enqueued = pyqtSignal(str)
    # 团队开窗实时桥接（worker 线程 → 主线程）：create/add 的窗口创建不等
    # 本轮对话结束，流式期间就拉起（用户要求创建即生效）。
    _team_spawn_now = pyqtSignal(str, object)
    # 团队退出实时桥接：工具 leave 后主线程立即清胶囊/分组/权限（不等流结束）
    _team_leave_now = pyqtSignal(str)
    # perf: (#6a) provider 就绪补刷桥接（registry 回调线程 → 主线程）：
    # 未就绪挂起的 _load_model_configs 由就绪回调经此信号回主线程补刷
    _providers_ready = pyqtSignal()

    _shares_chat_servo = True

    def __init__(self, homepage, source_window=None):
        # 标记是否为复制/分支窗口，必须在 super().__init__() 之前设置：
        # 父类 __init__ 会触发 setup_ui，其中 _update_branch 需根据此标志
        # 决定是否直接复制源窗口分支状态。复制/分支窗口与源窗口共享同一
        # 项目与工作目录，git 分支必然一致，无需重复检测（分支检测已迁
        # worktree-manager 插件后台化：QThreadPool 后台执行 + 完成后
        # signal 回主线程刷 UI，见 plugins/worktree-manager/ui/service.py
        # update_branch，不再阻塞主线程）。
        self._is_duplicate_window = source_window is not None
        self._source_window = source_window
        # 临时对话页标记：页内新建会话不落盘、不进历史，工作目录指向独立临时目录，
        # 关闭时整页目录删除（由 TabManagerWindow.enter_new_chat(temp_scope=True) / set_temp_scope 置位）
        self._is_temp_scope: bool = False
        # 临时会话保留表（session_id → ChatSession）：切到其他会话后仍留在窗口内存，
        # 历史列表「最近」分组可显示并切回；不落盘、不属于任何项目
        self._temp_sessions: dict = {}
        # 唯一新建页草稿标记：尚未发送消息、不占标签页；首条消息发送时转正为标签页
        self._is_new_chat_draft: bool = False
        # perf: (#6a) provider 未就绪挂起/放行标记（实例级：多窗口隔离，review #8c）。
        # waiting：_load_model_configs 入口就绪门用，回调/5s 兜底双保险消费；
        # force_pass：fire/兜底触发路径置位，就绪门消费即清——异常路径 is_ready()
        # 恒 False，无放行标记则补刷被门再次 re-pend → 永不执行 → 空表（#6a-fix）
        self._model_configs_waiting_provider: bool = False
        self._model_configs_force_pass: bool = False
        # 批4：per-window 延迟任务队列（必须在 super().__init__ 触发 setup_ui
        # 之前创建：setup_ui 内 N9/N10/N11 的注册依赖此实例）
        from .dependencies import deferred_task_queue

        self._deferred_queue = deferred_task_queue.DeferredTaskQueue()
        self._pending_agent_switch = None
        # 慢刷新卡打点（_safe_refresh 累计；每周期在 _apply_runtime_ui_settings 重置）
        self._slow_refresh_cards: list = []
        # ★ singleton 信号连接跟踪（销毁时统一断开，防泄漏）
        # 注意：self._singleton_connections 是纯 Python 属性，可先于 super().__init__()
        # 设置；但 self.destroyed 是 QObject 内置信号，其 .connect() 必须在父类
        # QObject.__init__() 执行之后调用，否则触发
        # "super-class __init__() of type ... was never called" RuntimeError。
        self._singleton_connections: list = []
        # 调用父类（会触发 setup_ui -> _create_agent_switch_buttons）
        super().__init__(homepage)
        # 父类 QObject.__init__ 已执行，此时连接 destroyed 信号安全
        self.destroyed.connect(self._disconnect_singleton_connections)
        # 批4：窗口销毁 → 队列停止（未执行 critical 丢弃 + warning）
        self.destroyed.connect(self._deferred_queue.stop)
        self.cfg = base_settings()
        # 多窗口隔离：窗口创建时刻的模型选择快照。
        # 回退链只能用这份快照，不能读实时全局 —— llm_selected_model 的语义是
        # 「最近一次在任意标签页选中的服务商」，实时读取会把本窗口串成其他
        # 标签页的选择（团队成员窗口在别处切模型后集体跳变）。
        # _model_selection_anchored：本窗口完成过一次选择解析后置位，此后广播
        # 重载不再跟随全局，只保持/治愈自身选择。
        try:
            self._model_selection_anchor = (
                str(self.cfg.llm_selected_model.value or ""),
                dict(self.cfg.llm_saved_providers.value or {}),
            )
        except Exception:
            self._model_selection_anchor = ("", {})
        self._model_selection_anchored = False
        # 初始化当前项目（在 backend.initialize 之前）
        self._current_project = base_state.get("current_project") or "默认项目"  # 当前项目
        # 上次广播的项目上下文 (project, workdir)：EV_PROJECT_CHANGED 去重用
        self._last_project_ctx: Optional[tuple] = None
        # 多窗口隔离：实例级工作目录缓存（{project: workdir_path}）
        # 优先级：实例缓存 > DB；DB 写入仅作为新窗口的默认恢复值
        self._current_workdir: Dict[str, str] = {}
        # 标记窗口是否已销毁，防止异步回调访问已销毁的 widget
        # 多窗口隔离：实例级模型配置缓存（必须覆盖类变量，防止多窗口共享）
        self._valid_configs: Dict[str, Dict[str, Any]] = {}
        # 加载历史会话时待跟随的模型：(model_name, provider_hint, config_id)。
        # 窗口初始化早期 _valid_configs 尚未加载，此时先暂存，配置就绪后补应用。
        self._pending_model_restore: Optional[tuple] = None
        self._is_destroyed = False
        # 多窗口隔离：窗口唯一标识（持久化 ID，跨重启稳定）
        from .dependencies import teams

        self._window_id = teams().generate_window_id()
        # 注册由 _rxmb_zbshud_vhmcnvr_sn_sdzl_lzmzfdq() 触发
        self._sync_active_windows_to_team_manager()

        # 系统卡片 ID 集合 — 显示时自动隐藏输入区。
        # 初始化为类常量 _BASE_SYSTEM_CARD_IDS，运行时由 register_system_card()
        # 动态扩展（UI 插件注册浮动卡片时调用）。instance 属性而非类属性，
        # 保证多窗口之间互不影响。
        self._system_card_ids: set = set(self._BASE_SYSTEM_CARD_IDS)

        # 🛡️ 工具权限控制器（per-window 多窗口隔离）
        # 必须在 backend.initialize 之前创建并注入,engine 启动时会读取
        self._tool_permission_controller = tool_permission_controller.ToolPermissionController(self)

        # 消息卡通过该信号响应工具渲染器的热更新。
        from .dependencies import tools_registry

        tools_registry().on_change(self._on_tool_registry_changed)

        # perf: (#6a) provider 就绪监听：未就绪挂起的模型配置补刷由 registry
        # 就绪 fire 触发。弱引用判活照抄 _enqueue_observer 模式：回调只做
        # 判活 + 信号发射（fire 可能来自后台 warmup 线程，不可持锁直改 UI）
        from .dependencies import provider_catalog

        _mw_weak2 = weakref.ref(self)

        def _providers_ready_observer():
            mw = _mw_weak2()
            if mw is None or getattr(mw, "_is_destroyed", False):
                return
            mw._providers_ready.emit()

        if not provider_catalog.is_ready():
            self._providers_ready_observer = _providers_ready_observer  # 保活引用
            self._providers_ready.connect(self._on_providers_ready, Qt.QueuedConnection)
            # 注册时可能已经就绪并同步回调，必须先连接本地信号。
            provider_catalog.add_ready_listener(_providers_ready_observer)
        # perf: (#6a) 已就绪则不注册（第二窗/晚启动窗口走原同步路径，零额外开销）

        # 动作队列观察者：enqueue 可能来自任意线程（工具 worker / 主线程定时器），
        # 回调里只做弱引用判活 + 信号发射（自动排队到主线程）；槽里 wid 匹配 +
        # 判忙守卫后 drain。busy 期入队维持「本轮结束 drain」原契约（interrupt/new
        # 语义依赖本轮结束后才执行），空闲期入队立即消费，否则永久滞留。
        from .dependencies import action_queue

        _mw_weak = weakref.ref(self)

        def _enqueue_observer(wid: str):
            mw = _mw_weak()
            if mw is None or getattr(mw, "_is_destroyed", False):
                return
            mw._action_enqueued.emit(str(wid))

        action_queue.add_enqueue_observer(_enqueue_observer)
        self._enqueue_observer = _enqueue_observer  # 保活引用（destroyed 时反注册）
        self.destroyed.connect(lambda: action_queue.remove_enqueue_observer(_enqueue_observer))
        # 信号 → 槽接线：观察者只在入队线程 emit，真正 drain 在主线程槽内做
        # （缺这条接线 = 信号空操作 = 空闲期入队仍无人消费，回到挂死现场）
        self._action_enqueued.connect(self._on_action_enqueued, Qt.ConnectionType.QueuedConnection)

        # 团队开窗实时处理器：worker 线程调用 submit_immediate → 这里只做
        # 弱引用判活 + 信号发射（自动排队主线程），窗口创建在槽内立即执行，
        # 不受 busy 守卫限制（create/add 要创建即生效）。

        def _team_spawn_handler(wid: str, payload: dict) -> bool:
            mw = _mw_weak()
            if mw is None or getattr(mw, "_is_destroyed", False):
                return False
            if str(wid) != str(getattr(mw, "_window_id", "") or ""):
                return False
            mw._team_spawn_now.emit(str(wid), dict(payload or {}))
            return True

        action_queue.register_immediate_handler("team_spawn", _team_spawn_handler)
        self._team_spawn_handler = _team_spawn_handler  # 保活引用
        self.destroyed.connect(lambda: action_queue.unregister_immediate_handler("team_spawn", _team_spawn_handler))
        self._team_spawn_now.connect(self._on_team_spawn_now)

        # 团队退出实时处理器：team_manage(action=leave) 由工具层提交，
        # 主线程立即走完整 UI 退出（停 watcher / 清标记 / 胶囊与分组移除 /
        # 权限恢复 / 默认智能体回切），避免"离开后左侧团队框还在"。
        def _team_leave_handler(wid: str, payload: dict) -> bool:
            mw = _mw_weak()
            if mw is None or getattr(mw, "_is_destroyed", False):
                return False
            wid_s = str(wid or "")
            if wid_s != str(getattr(mw, "_window_id", "") or ""):
                # 会话化：成员身份 = session_id，仅处理归属本窗口的会话
                owned = False
                try:
                    backend = getattr(mw, "backend", None)
                    owned = bool(backend is not None and backend.owns_session(wid_s))
                except Exception:
                    owned = False
                if not owned:
                    return False
            mw._team_leave_now.emit(wid_s)
            return True

        action_queue.register_immediate_handler("team_leave", _team_leave_handler)
        self._team_leave_handler = _team_leave_handler  # 保活引用
        self.destroyed.connect(lambda: action_queue.unregister_immediate_handler("team_leave", _team_leave_handler))
        self._team_leave_now.connect(self._on_team_leave_now)

        # 创建后端（后端自己创建所有组件）- 需要在 super() 之前创建并初始化
        # 因为 setup_ui() 中会用到 self.backend.get_primary_agents()
        from .session_client import SessionClient

        self.backend = SessionClient(self._window_id, self)
        # 注入工具权限控制器（在 initialize 之前,engine 创建时会用到）
        self.backend.set_tool_permission_controller(self._tool_permission_controller)
        # 在 PyInstaller (frozen) 环境中不传默认 workdir，
        # 避免把 _internal 临时目录误当作项目根目录。
        # 实际 workdir 由 _sync_working_directory() 在 showEvent 中设置。
        if getattr(sys, "frozen", False):
            initial_workdir = None
        else:
            initial_workdir = str(Path(__file__).resolve().parents[2])
        self.backend.initialize(workdir=initial_workdir, prepare_attachments=self._prepare_background_attachments)
        # ── 批4：backend 延迟创建迁移至队列（N16-N19）+ 前置保护任务（4-0a/N21）──
        q = self._deferred_queue
        q.register(
            "create_memory_manager",
            lambda: self._safe_timer_call(self.backend.prepare_memory),
            priority="idle",
            delay_ms=0,
        )
        q.register(
            "create_tool_resources",
            lambda: self._safe_timer_call(self.backend.prepare_tools),
            priority="critical",
            delay_ms=200,
        )
        # a1（#F22）：60ms 批预热 LSP 重链 import，把 N17 的 523ms import 锁拆两段
        q.register(
            "prewarm_import_lsp",
            lambda: self._safe_timer_call(self.backend.warm_lsp),
            priority="critical",
            delay_ms=60,
        )
        q.register(
            "create_engines",
            lambda: self._safe_timer_call(self.backend.prepare_engines),
            priority="critical",
            delay_ms=400,
        )
        q.register(
            "warm_git_cache",
            lambda: self._safe_timer_call(self.backend.warm_git),
            priority="idle",
            delay_ms=600,
        )
        # 4-0a：ChatEngine(N18) 就绪后补执行暂存的智能体切换（O8）
        q.register(
            "apply_pending_agent",
            lambda: self._safe_timer_call(self._apply_pending_agent_switch),
            priority="critical",
            delay_ms=0,
        )
        # N21：executor 就绪后 workdir 再同步（非复制/复制窗共用；O9）。
        # T7 的 tool_resources_ready 信号兜底保留（双通道，showEvent 处连接）。
        q.register(
            "resync_workdir_after_executor",
            lambda: self._safe_timer_call(self._sync_working_directory),
            priority="critical",
            delay_ms=0,
        )
        q.add_order_constraint("create_memory_manager", "create_tool_resources")  # O2
        q.add_order_constraint("create_tool_resources", "create_engines")  # O3
        q.add_order_constraint("create_engines", "apply_pending_agent")  # O8
        q.add_order_constraint("create_tool_resources", "resync_workdir_after_executor")  # O9
        q.add_order_constraint("prewarm_import_lsp", "create_tool_resources")  # a1：预热先于 N17
        # [T7 H1] 插件工具全量注册移出 preheat（启动关键路径热态 -300~700ms），
        # 改在首窗延迟泵内执行：idle 优先级天然排在 critical 链之后，另加约束
        # 排 create_new_session（含 openai 包 import ~1.9s 重活，T2 画像）之后，
        # 不抢主线程。三个会话分支都会触发 openai import，约束对全部分支名声明
        # （未注册的分支名约束自动失效）。
        from .dependencies import schemas

        q.register(
            "register_plugin_tools",
            lambda: self._safe_timer_call(schemas.ensure_plugin_tools_loaded),
            priority="idle",
            delay_ms=0,
        )
        q.add_order_constraint("create_new_session", "register_plugin_tools")
        q.start()
        # 🛡️ 将 controller 绑定到工具控制卡片(批1 懒创建后卡片通常尚未创建，
        # ensure 内为主绑定路径；此处仅兜底极端时序——卡片已建而 controller 后到)
        if hasattr(self, "_tool_control_card") and self._tool_control_card is not None:
            self._tool_control_card.set_controller(self._tool_permission_controller)
        # 连接插件热更新信号
        from .dependencies import ui_control

        self._release_plugin_changes = ui_control.subscribe(self._on_plugin_hot_reload)
        self.destroyed.connect(self._release_plugin_changes)
        # 注册工具热重载风险通知监听（进程级一次）
        self._register_tool_reload_notice()
        self.backend.current_project = self._current_project
        # 同步项目到 tool_resources，确保 BuiltinTools 使用正确项目名
        if self.backend.tool_resources:
            self.backend.tool_resources.set_current_project(self._current_project)
        # 从后端获取组件（前端只负责 UI 逻辑）
        self.history_manager = self.backend.history_manager
        if subscribe := getattr(self.history_manager, "subscribe", None):
            subscribe(self._on_history_revision)
        self.session_store = self.backend.session_store
        self.session_manager = self.backend.session_manager
        # 会话卡片缓存只保存轻量状态快照，不再保存整组 QWidget / QWebEngineView 对象
        self._session_card_cache: Dict[str, Dict[str, Any]] = {}
        # [A3-2] tool_call_id -> 拥有其运行折叠框的卡片（原在 _on_stream_started
        # 路径内懒初始化：未流过式的窗口无此属性，切会话必经的 _clear_chat_area
        # 触达即 AttributeError → 会话加载失败、欢迎卡不渲染。提升到 __init__）
        self._tool_card_map: dict = {}
        self._welcome_card_cache: Dict[str, MessageCard] = {}
        self._displayed_session_id: Optional[str] = None
        # 输入框文本/附件按会话缓存：切会话各自恢复未发送草稿，不互相串台
        self._input_draft_texts: Dict[str, str] = {}
        self._input_draft_attachments: Dict[str, list] = {}
        self._restoring_input_draft = False
        self._initial_visible_batch_count = 12
        self._incremental_visible_batch_count = 8
        self._history_load_threshold = 48
        # 历史窗口状态：session.messages 仍保留完整数据，消息区只投影最近窗口。
        self._history_window_active = False
        self._history_loaded_start = 0
        self._history_has_more_before = False
        self._history_window_limit = 120
        # 虚拟滚动：可见范围外前后保留多少个增量批次（缓冲区）
        # 增加缓冲区：保留 1 倍可视区域批次数量的额外卡片，减少 WebEngine 重建
        # 值越大回收越保守（减少 WebEngine 重建），值越小内存越低
        #
        # 保留圈只覆盖紧邻视口的一屏批次。更大的圈会让不可见消息继续持有
        # Servo WebView，尤其在高 DPI Windows 上会明显抬高宿主工作集。
        # `_restore_batch_margins` 仍按像素高度给视口附近留出恢复空间，滚回时
        # 不会依赖这里额外保留大量页面。
        self._virtual_scroll_buffer = 1
        self._message_batch: List[List[Dict[str, Any]]] = []
        # [T5-5] 节点→batch 映射缓存：(指纹, mapping)。指纹变化自动失效，
        # 无需在各 _message_batch 变更点手动清理
        self._node_batch_map_cache = None
        # 存储每个batch对应的UI卡片：None表示已回收（只存数据不存UI）
        self._batch_cards: List[Optional[List[MessageCard]]] = []
        # 卸载批次后留在原位的等高空白占位：batch_idx → spacer。
        # 见 `_install_batch_placeholder` —— 没有它，回收会让容器高度瞬间塌陷，
        # 随后卡片高度再异步上报，与滚底重试链叠加成长对话滚动期抖动。
        self._batch_placeholders: Dict[int, QWidget] = {}
        # 占位批次 → 卸载时量出的「viewer 之外的卡片固定开销」K
        # （= card.height() - card.viewer.height()，含页脚/内边距/身份行）。
        # 重建时随占位高度一起还给新卡，否则新卡只能按「viewer 从 40 起步」的口径
        # 上报增量 → 外层锚定补偿把视口拽走数百 px（滚轮乱飞）。见
        # `MessageCard.pin_layout_height(content_overhead=...)`。
        self._batch_placeholder_overhead: Dict[int, int] = {}
        # 前缀和缓存：_user_prefix[i] = 前 i 个 batch 中有多少个 user（用于 O(1) 的 round_index 计算）
        self._user_prefix_cache: List[int] = []
        self._visible_batch_start = 0
        self._visible_batch_end = 0
        self._is_loading_history_batches = False
        self._is_virtual_recycling = False
        self._quota_waiting_for_height = False
        # [T-006] 配额硬约束：批次 -> 最近一次卸载时刻（2s 冷却，防卸载-重建抖动）
        self._recent_unload_at: Dict[int, float] = {}
        # 滚动停止后延迟回收
        self._virtual_scroll_timer = ScrollIdleTimer(self, 500)  # 停滚后再回收，避免连续滚动反复重建
        self._virtual_scroll_timer.timeout.connect(self._recycle_out_of_view_batches)
        self._chat_page_hidden = False
        self._reshow_token = None
        self._hidden_release_timer = QTimer(self)
        self._hidden_release_timer.setSingleShot(True)
        self._hidden_release_timer.setInterval(500)
        self._hidden_release_timer.timeout.connect(self._release_hidden_batches)
        self._suspend_auto_scroll = False
        # 后台任务池：应用级共享（上下文快照 / AI 审核等）。不再每窗口自建——窗口私有池
        # 在关页时会双重等待（closeEvent waitForDone + 池析构等任务跑完）。
        # 属性名保留 _gen_thread_pool：插件仓有 getattr(main_widget, "_gen_thread_pool")
        # 兼容读取（chinese-chess / git-panel / prompt-enhancer），测试也注入此属性。
        self._gen_thread_pool = _get_gen_thread_pool()
        # 上下文占用快照桥接：快照后台线程 → 主线程画圆环（A 优化）
        self._ctx_usage_ready.connect(self._on_ctx_usage_ready)
        self._reload_ctx_ready.connect(self._on_reload_ctx_ready)

        self._history_load_ready.connect(self._on_history_load_ready)
        self._branch_ready.connect(self._on_branch_ready)
        self._pending_history_load = None
        # 正在异步加载的目标会话 id（重复点击同会话时据此识别已在本窗口加载中）
        self._loading_session_id = ""
        # 线程安全桥接：中断完成后回到主线程保存会话
        self._interrupt_complete.connect(self._on_finalize_complete)
        # [T4-4] diff 统计后台计算完成 → 主线程校验卡片存活后落数字
        self._deferred_send_ready.connect(self._on_deferred_send_ready)
        self._reply_token = object()
        self._finalized_reply = None
        # ★ B4 温和层：WebEngine 并发页上限（本窗口已渲染未卸载卡片数）
        self._rendered_card_count: int = 0
        # [MEM] 配额按本机 dpr 收缩：单卡合成表面成本 ∝ 宽×高×dpr²（实测
        # 9.2MB/百万物理像素），固定 12 页在 225% 缩放的 4K 屏上等于把内存
        # 预算放大 5 倍。dpr=1 的机器行为不变（见 effective_render_quota）。
        base_quota = memory_governor._MAX_RENDERED_CARDS
        if sys.platform == "darwin" and chat_servo_owner(self) is not None:
            # macOS 共享宿主的离屏实测覆盖 24 页，16 页留出图表与图片余量。
            base_quota = 16
        self._max_rendered_cards: int = memory_governor.effective_render_quota(base_quota, _primary_screen_dpr())
        self._recycle_lru_call_count: int = 0  # 计数校准（每 20 次重算实际计数）
        # ★ 用量聚合（T6）：套餐用量结果由进程级单例 UsageService 广播
        # （全局缓存 + 单例轮询，N tab × 同 provider 只发 1 路请求），
        # 替代旧的 per-window _coding_plan_result_ready 信号桥接。
        from .dependencies import base_usage

        self._reg_sig(base_usage().coding_plan_ready, self._on_coding_plan_result)
        # ★ 模型列表定时刷新（P1-12 / 波7）：进程级单例，跨窗口共一份 active 集。
        # 首次调用须在主线程（QTimer 归属主线程）；active 集由配置重建。
        from .dependencies import model_refresh

        model_refresh().start()
        # 线程安全桥接：models.dev 动态数据后台刷新结果回主线程
        self._models_dev_ready.connect(self._on_models_dev_ready)
        # 分支检测信号/缓存已随工作树插件化迁入 plugins/worktree-manager（BranchChip per-window 状态）
        self._pending_scroll_to_bottom = False
        self._bottom_anchor_deadline = 0.0
        # [PERF] 滚底定时器：24ms → 50ms，减少冗余布局重算
        # 50ms 已足够覆盖最快的内容到达速度（约 30 chars/80ms 批处理）
        self._scroll_bottom_timer = QTimer(self)
        self._scroll_bottom_timer.setSingleShot(True)
        self._scroll_bottom_timer.setInterval(50)
        self._scroll_bottom_timer.timeout.connect(self._do_scroll_to_bottom)
        # [P1 步骤6] 事件驱动贴底窗口状态：_ensure_at_bottom 链活跃期间
        # rangeChanged 即时贴底（until 为 2.4s 保险丝，与原 8×300ms 同窗）。
        # ⚠️ rangeChanged 接线不在 __init__ 早期：chat_scroll_area 在 _setup_ui
        # 深处（兜底装配 / chat_area_module.build 两分支）才创建，提前访问
        # AttributeError（真机弹窗路径 P0 崩溃）。由 _wire_scroll_range_changed
        # 在两分支收尾时接线。
        self._ensure_ab_active = False
        self._ensure_ab_active_until = 0.0
        # 团队模式：文件系统监听器（检测新邮件到达）
        self._team_fs_watcher = QFileSystemWatcher(self)
        self._team_fs_watcher.directoryChanged.connect(self._on_team_mailbox_changed)
        self._team_watch_paths: set = set()
        # 团队会话化：邮件处理状态按成员会话（session_id）隔离
        self._team_processing_sessions: set = set()  # 正在处理邮件的成员会话 id
        self._team_mail_errors: set[str] = set()  # 模型最终失败，等用户重试或下一次投递
        self._team_mail_ctx: dict = {}  # session_id → {"mail":..., "from_agent":...}
        self._team_injected_by_session: dict = {}  # session_id → [{% mail_id, mail, injected_at}]
        self._team_known_ids: dict = {}  # session_id → set(mail_id)（区分新邮件/状态写回）
        self._team_pending_recheck: set = set()  # 冷却期内待重检的成员会话 id
        self._team_stop_times: dict[str, float] = {}
        self._injected_team_mails: list = []  # 当前绑定会话流式中注入的团队邮件
        self._team_agent_name: str = ""  # 团队模式下的 agent 名称（当前会话投影），空=非团队模式
        self._team_name: str = ""  # 团队名（TeamManager 模板名，当前会话投影），空=非团队模式
        self._team_run_id: str = ""  # 团队运行标识（当前会话投影），空=非团队模式

        # ── 繁忙时排队消息（内存态，按会话隔离）──
        self._pending_message_queue: list = []  # [{id, text, image_paths, session_id}]
        self._pending_message_seq: int = 0
        # 已登记 defer、尚未进入发送收尾的 send 条数（UI 已置 _is_streaming=True，
        # 但 engine 还没启动 worker）。批式触发（多个定时任务同一 drain 出队）时
        # 后一条若只看 engine.is_streaming 会把「前一条待启动」误判成「worker 已结束」。
        self._deferred_send_pending: int = 0
        # 已撤回的插话文本（撤回兜底登记，停止回填链路去重，一次性消费）
        self._interject_withdrawn_texts: set = set()

        # [PERF] 底部锚定定时器：100ms 已足够维持粘性滚底
        self._bottom_anchor_timer = QTimer(self)
        self._bottom_anchor_timer.setSingleShot(True)
        self._bottom_anchor_timer.setInterval(100)
        self._bottom_anchor_timer.timeout.connect(self._maintain_bottom_anchor)
        # 「程序性滚动」深度：>0 表示当前 setValue 由程序发起（滚底 / 高度锚定补偿 /
        # 滚动上界校正），不是用户意图。`_on_scroll_changed` 据此豁免 away 置位 ——
        # 否则终渲染那几百毫秒里「补偿落点 < 真实 maximum」会被记成用户上滚，
        # 而 away 一旦置位又因 value 不再变化而永不复位 → 视口永久停在列表中段。
        self._programmatic_scroll_depth = 0
        # 跟随态贴底任务在队列中标志：同一轮内多次高度回调只投递一次
        # （见 _schedule_bottom_snap）。
        self._bottom_snap_queued = False
        # 简洁流式卡的高度变化先落到 WebView，再异步传播到外层容器。
        # queued snap 首拍只等待布局传播，避免读取到上一拍的 container 底。
        self._bottom_snap_retries_left = 0
        # 🛡️ 会话切换哨兵：_create_new_session 中置 True，丢弃 stop_streaming 后
        # 仍可能跨线程到达的 worker 旧回调（_on_messages_updated / _do_post_stream_cleanup
        # / _on_finalize_complete），防止把旧会话消息写到新会话再被 save 到新项目。
        # 在 _on_send_clicked 发起新 AI 请求时清零。
        self._session_switched = False
        # 🛡️ 会话脏标记：会话 messages 自上次保存后是否有过变更。
        # 用于跳过无实际变更的重复持久化（如：流式完成后 _do_post_stream_cleanup
        # 再次调用 _save_current_session_to_history、或新建会话/关闭窗口时
        # _auto_save_current_session 对已保存的无变更会话做无意义保存）。
        # 在 _on_send_clicked / _on_messages_updated / _on_finalize_complete
        # 等会修改会话内容的地方置 True；在成功保存后置 False。
        self._session_dirty: bool = False
        # 🛡️ 会话钩子注入标记：_create_new_session / _clear_session 触发 SessionStart hook
        # 在触发 SessionStart hook 前置 True，让 _on_messages_updated 能识别出这是
        # 合法的新会话 hook 输出而非旧 worker 的过期回调，避免被 _session_switched 误拦截。
        self._pending_session_hook = False
        self._loading_session = False  # 加载会话标志，用于懒渲染期间保持滚动位置
        self._initial_scroll_to_bottom = False  # 首次滚底标记：只在首次强制滚底，后续只有用户在底部才继续
        # 自动跟底由 _should_follow_bottom 统一裁决；滚轮方向保留到下一次方向或导航变化。
        self._history_wheel_up = False
        self._user_intentionally_away_from_bottom = False
        # 真实用户滚动输入的时间窗（monotonic 截止时刻，0 = 无最近输入）。
        # away 置位只认这里：Qt 自己也会挪滚动条（切回标签页重算上界、分栏 /
        # 宽度重排、卡片收缩后的钳制），这些不是用户意图，却会被「非程序
        # valueChanged」的旧判据记成「用户滚离底部」→ 此后所有自动置底被
        # `_should_follow_bottom()` 静默拦下（症状：切回标签页停在旧位置，
        # 必须手动滚到底）。
        self._user_scroll_input_until = 0.0
        # 跳转锁（monotonic 截止时刻；0 = 无锁）。点历史问题 / 时间线跳转后，
        # 目标批次重建会进懒渲染队列，队列排空时 `_process_next_lazy_batch`
        # 无条件 `_scroll_to_bottom(sticky_ms=900)` —— 把刚落好的视口拽回底部
        # （「跳转后一帧看到目标，加载完又跑到底」的直接成因）。跳转本身是程序
        # 滚动，`away` 永远置不上，所以 follow 守卫拦不住。
        # 这里用带过期时间的显式锁压住所有「滚到最下面」请求，用户一旦真实
        # 滚动（非程序滚动）立即释放（见 `_on_scroll_changed`）。
        self._jump_scroll_lock_until = 0.0
        self._pending_lazy_cards = _LazyCardQueue()  # 待处理的懒渲染卡片队列
        self._lazy_batch_timer_active = False  # 包括正在执行的回调，避免建卡期间重入
        self._lazy_batch_timer = QTimer(self)
        self._lazy_batch_timer.setSingleShot(True)
        self._lazy_batch_timer.timeout.connect(self._process_next_lazy_batch)
        # resize 防抖定时器 - 性能优化：32ms（~30fps）已足够覆盖感知刷新率
        # 每帧比 16ms 少一次布局重算，在慢速 resize 拖拽场景下人眼不会感知差异
        self._resize_debounce_timer = QTimer(self)
        self._resize_debounce_timer.setSingleShot(True)
        self._resize_debounce_timer.setInterval(self._RESIZE_DEBOUNCE_MS)
        self._resize_debounce_timer.timeout.connect(self._do_debounced_resize)
        # resize 完成后更新所有卡片的定时器（延迟更新非可见区域卡片）
        self._resize_complete_timer = QTimer(self)
        self._resize_complete_timer.setSingleShot(True)
        self._resize_complete_timer.setInterval(100)  # resize 结束后尽快恢复真实内容
        self._resize_complete_timer.timeout.connect(self._sync_all_cards_width)
        self._last_resize_host_width = self.window().width()
        self._sidebar_drag_live = False
        self._sidebar_drag_resized = False
        self._resize_preview_active = False
        # [L1] 高度批量提交器：惰性创建（依赖 chat_scroll_area 就绪）
        self._height_batch: HeightCommitBatch | None = None
        # #31 侧栏/工作台宽度动画期间由宿主置 True：动画每帧 resize 对话区，
        # 但不应把卡片 WebView 藏进静态预览（用户要求中间区域原样实时显示）。
        # 宽度同步仍由上方防抖定时器在动画结束后一次完成。
        self._suppress_resize_preview = False
        # 🐛 恢复链代次：每轮 resize 递增，用于作废旧的单次恢复链。
        # 没有它时连续拖拽会并存多条链，互相清空 _restore_queue，
        # 导致部分卡片永久停留在 placeholder 空白态。
        self._restore_epoch = 0
        self._restore_queue = []
        self._restore_batch_idx = 0
        # [PERF] 恢复链自适应批大小与「视口内段」边界（见 _process_restore_batch）
        self._restore_batch_size = _RESTORE_BATCH_INIT
        self._restore_visible_count = 0
        # ⚡ 宽度同步分帧链状态（见 _sync_all_cards_width 注释）
        self._sync_width_queue: list = []
        self._sync_width_idx = 0
        # [PERF #resize-long-list] 队列按「视口±buffer 内优先」排序，
        # _sync_visible_boundary = 视口内段长度；越过边界即流水线启动恢复链，
        # 离屏段同步在后台继续，不再把用户看得见的内容挡在全量同步之后。
        self._sync_visible_boundary = 0
        self._restore_chain_started = False
        # [PERF] 滚动同步定时器：100ms 已足够跟踪滚动停止
        self._scroll_sync_timer = QTimer(self)
        self._scroll_sync_timer.setSingleShot(True)
        self._scroll_sync_timer.setInterval(100)
        self._scroll_sync_timer.timeout.connect(self._sync_visible_cards_on_scroll)
        # [T23 改动2] 上拍已在视口内的卡片 id 集合：滚动同步是 100ms 拍，
        # 常驻视口内的卡片（读取历史时占大多数）无需每拍重跑 sync_width
        # （1.4ms/张：setMin/MaxWidth 布局失效 + runJavaScript IPC）。
        self._last_visible_card_ids: set = set()
        # [#viewport-scan] 滚动拍扫描快照：仅 `_sync_visible_cards_on_scroll`
        # 调用期间非 None（同拍内 `_viewport_batch_range` 复用），拍结束即置
        # None——布局传播是异步的，快照只在同拍内可信，拍外一律实时遍历。
        self._last_layout_scan: Optional[dict] = None
        # [A3-C] 方案 C：非活动标签卡片延迟销毁（DRIFOX_TAB_KEEP_SECS，默认 0）。
        # 0 = 非运行会话切走即走 _clear_chat_area 销毁链；>0 = 保留最近一个未运行会话的卡片。
        # [运行中驻留] 运行中会话（backend pin 判据）不受 keep 限制：切走时保留整棵
        # 卡片树、不设过期，可同时驻留多个；运行结束后退役。
        self._kept_session_tabs: Dict[str, dict] = {}
        # 切回驻留的运行中会话时交给 _resume_session_stream_ui 做流式卡差量补水。
        self._pending_kept_restore: Optional[dict] = None
        self.toolStartUiSyncRequested.connect(self._handle_tool_start_ui_sync, type=Qt.QueuedConnection)
        self._is_streaming = False
        self._ai_state = "idle"  # 当前 AI 状态（驱动 Tab 边框动画）
        self._response_start_time = None
        self._stop_elapsed = None  # 手动停止时暂存的耗时
        # 🛡️ 流式中途周期落盘（P1）：流式期间正文只活在 worker 私有状态和卡片 DOM 里，
        # session.messages 连 assistant 条目都还没有 —— 进程在这段时间被杀，整轮内容
        # 无从恢复。这里按时间节流把「当前已有的部分回复」写进 session 尾部一条
        # 带 _partial 标记的 assistant 消息并落盘，崩溃后最多丢一个间隔的内容。
        # 正常结束时这条会被 worker 的完整消息整体替换（见 _on_messages_updated）。
        # 节流判据放 _on_content_received（流式心跳，天然 80ms 批一次），不额外起 timer。
        self._last_partial_flush_ts: float = 0.0
        self._partial_flush_interval_s: float = 25.0
        # 使用 try-except 保护 homepage 操作，防止 C++ 对象已删除错误
        try:
            from PyQt5 import sip

            if not sip.isdeleted(homepage):
                homepage.installEventFilter(self)
                self._window_active = homepage.isActiveWindow()
            else:
                self._window_active = False
        except Exception:
            self._window_active = False
        # 初始化属性
        self._pending_permission_id: Optional[str] = None
        # 人工审批卡展示的上下文
        self._pending_permission_tool: Optional[dict] = None
        self._question_tool_call_id: Optional[str] = None
        # 提问生命周期监听者（question.control 能力）：插件订阅后拿到
        # asked / page / closed 事件，自行实现超时策略
        self._question_listeners: list = []
        self._current_assistant_round_index: Optional[int] = None  # 跟踪当前应分配给 assistant 的 round_index
        self._pending_scroll_to_index: Optional[int] = None  # 时间线节点滚动目标索引
        self._pending_scroll_to_batch: Optional[int] = None  # 时间线节点滚动目标 batch 索引
        # 跳转落点收敛链（见 _locate_and_scroll_to_batch）：目标卡引用 + 剩余拍数
        # + 上一拍落点。目标卡销毁/会话切换时链自行终止（_jump_settle_step 内判活）。
        self._jump_target_card = None
        self._jump_reading_card = None
        self._jump_token = None
        self._jump_realign_timer = QTimer(self)
        self._jump_realign_timer.setSingleShot(True)
        self._jump_realign_timer.timeout.connect(self._realign_history_question)
        self._jump_settle_left: int = 0
        self._jump_settle_last_geom: Optional[tuple] = None
        # 撤销删除功能：回退条目栈由 input_card_module 创建（_undo_delete_store），
        # 这里不再声明 —— 旧字段 _undo_delete_stack 是「声明为缓存栈但全仓零引用」
        # 的死代码，单步缓存 _undo_delete_cache 也已被类型化栈取代。

        self._current_session_id = self.session_manager.get_current_session().session_id

        # 初始化卡片管理器（注册当前窗口）
        self._card_manager = CardManager.get_instance()
        self._card_manager.register_window(self._window_id)

        # 初始化 UI
        self.setup_ui()

        # 初始化 UI 相关的回调
        self._setup_engine_callbacks()

        # 初始化历史管理器
        self._project_label.setText(self._current_project)

        # 应用退出时自动保存（仅首个窗口注册一次，遍历所有实例批量保存）
        cls = type(self)
        if not cls._about_to_quit_connected:
            app = QApplication.instance()
            if app is not None:
                try:
                    app.aboutToQuit.connect(cls._on_app_about_to_quit)
                    cls._about_to_quit_connected = True
                except Exception:
                    pass
            # 启动清扫：删除上次崩溃残留的临时页目录（此刻无存活临时页，全删安全）
            # 清扫要调 psutil 判活，首次调用阻塞 55~156ms，放后台线程避免卡首窗；
            # skip_ids 保护本窗口随后可能创建的临时页目录不被并发清扫误删。
            threading.Thread(
                target=cls._cleanup_orphan_temp_pages,
                kwargs={"skip_ids": {str(self._window_id)}},
                name="temp-page-cleanup",
                daemon=True,
            ).start()

        # 设置文件操作记录的会话上下文
        if self.backend.tool_resources:
            self.backend.set_session_context(self._current_session_id)

        # 自动检查更新（启动时静默检查，全局仅首次窗口触发）
        if not OpenAIChatToolWindow._global_auto_update_checked:
            OpenAIChatToolWindow._global_auto_update_checked = True
            self._init_auto_update_check()
        else:
            logger.debug("[AutoUpdate] 已检查过更新，跳过")

        # 注册到全局实例列表（用于多窗口事件广播）
        window_registry.register_window(self)
        _ensure_pressure_timer()

    # 全局标志：自动更新检查在整个应用生命周期内只触发一次
    _global_auto_update_checked = False
    # ── singleton 信号连接管理 ──────────────────────────
    def _reg_sig(self, signal, slot) -> None:
        """注册 singleton 信号连接，自动跟踪以便销毁时统一断开"""
        signal.connect(slot)
        self._singleton_connections.append((signal, slot))

    def _disconnect_singleton_connections(self) -> None:
        """断开所有 _singleton_connections 中的连接（destroyed 信号触发）"""
        for signal, slot in self._singleton_connections:
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self._singleton_connections.clear()

    def __del__(self) -> None:
        """析构兜底：再次清理 singleton 连接"""
        try:
            self._disconnect_singleton_connections()
        except Exception:
            pass

    def _init_auto_update_check(self):
        """启动时静默检查更新（使用延迟确保窗口完全就绪）"""

        # 检查是否启用自动更新
        if not self.cfg.auto_check_update.value:
            return

        # 延迟 500ms 确保 ToolPopupDialog 完全显示后再检查更新
        # 这样 InfoBar 能正确显示在已就绪的窗口上
        QTimer.singleShot(500, lambda: self._do_auto_update_check())

    def _do_auto_update_check(self):
        """执行自动更新检查"""
        from .update_checker import UpdateChecker

        # 检查窗口是否已销毁（防止多窗口切换时的问题）
        if getattr(self, "_is_destroyed", False):
            return

        # 更新单例的 parent，确保 InfoBar 显示在正确的父窗口上
        checker = UpdateChecker.get_instance(self)
        checker.check_update(silent=True)
    # ── Tab 模式焦点守卫 ──

    def _is_tab_active(self) -> bool:
        """判断当前窗口是否为 Tab 管理器中的活动标签页

        在 Tab 模式下，非活动标签页不应该通过 setFocus 抢夺输入焦点。
        非 Tab 模式始终返回 True（独立窗口正常聚焦）。

        Returns:
            True — 可以安全调用 setFocus（非 Tab 模式 或 是当前活动标签页）
            False — 当前窗口不是活动标签页，应跳过焦点操作
        """
        try:
            tm = TabManagerWindow.get_instance()
            if tm is not None and tm.isVisible():
                return tm.get_current_window() is self
        except Exception:
            pass
        return True  # 非 Tab 模式：始终允许

    def _focus_input_if_active(self, reason=Qt.OtherFocusReason):
        """仅在活动窗口时聚焦输入框，避免 Tab 模式下焦点被后台窗口劫持"""
        if self._is_tab_active() and self.input_area:
            self.input_area.setFocus(reason)

    def _setup_engine_callbacks(self):
        """设置 ChatEngine 的回调"""
        callbacks = {
            "content_received": self._on_content_received,
            "reasoning_content_received": self._on_reasoning_content_received,
            "thinking_started": self._on_thinking_started,
            "output_phase_finished": self._on_output_phase_finished,
            "tool_call_started": self._on_tool_call_started,
            "tool_args_updated": self._on_tool_args_updated,
            "tool_call_sync_requested": self._request_tool_start_ui_sync,
            "tool_result_received": self._on_tool_result_received,
            "stream_started": self._on_stream_started,
            "stream_finished": self._on_stream_finished,
            "user_added": self._on_user_added,
            "messages_updated": self._on_messages_updated,
            "queued_user_injected": self._on_queued_user_injected,
            "error": self._on_engine_error,
            "skill_requested": self._on_skill_requested,
            "question_asked": self._on_question_asked,
            "agent_switched": self._on_agent_switched,
            "retry_status": self._on_retry_status,
            "retry_resolved": self._on_retry_resolved,
            "permission_approval_requested": self._on_permission_approval_requested,
            "context_updated": self._on_context_updated,
            "context_activity": self._on_context_activity,
        }
        self.backend.set_all_callbacks(callbacks)
        # 团队邮件会话化：后台成员会话 run 终态（stream_finished/error）回调 → 收尾该会话邮件
        try:
            self.backend.set_session_terminal_hook(self._on_team_session_terminal, include_request_id=True)
        except Exception:  # noqa: BLE001 - 测试桩/旧后端正无该方法时不拦
            pass
        # [并发] 统一服务 UI 会话事件（挂起审批/提问状态变化）：跨线程 Queued 回主线程刷新浮层
        try:
            self.backend.ui_session_event.connect(self._on_ui_service_event)
            self.backend.session_run_finished.connect(self._on_session_run_finished, Qt.ConnectionType.QueuedConnection)
            self.backend.background_session_created.connect(
                self._notify_history_data_changed, Qt.ConnectionType.QueuedConnection
            )
        except Exception:  # noqa: BLE001 - 信号已连接/缺失不拦回调注册
            pass
        # [并发] 会话级提问生命周期（含后台会话）：转给 question.control 订阅者（超时策略）
        try:
            self.backend.service_question_event.connect(self._on_service_question_lifecycle)
        except Exception:  # noqa: BLE001 - 测试桩/旧后端无此信号时不拦
            pass
        # [并发] 后台会话工具结果（无头流式）：转发为卡片事件，供更改栏等按会话收集
        try:
            self.backend.background_tool_result.connect(self._on_background_tool_result)
        except Exception:  # noqa: BLE001 - 测试桩/旧后端无该信号时不拦回调注册
            pass

    def _register_cards_to_manager(self):
        """绑定容器。卡片在首次打开时注册，避免为每个窗口构造隐藏控件。"""
        for container in (self._top_card_container, self._bottom_card_container, self._completion_container):
            container.bind_card_manager(self._card_manager, self._window_id)

    def _history_service(self):
        """取 history-manager 插件服务（未加载 / 未实现时 None）"""
        try:
            from .ui_plugin_registry import UIPluginRegistry

            return UIPluginRegistry.get_instance().get_service("service.history-manager:history")
        except Exception:
            return None

    def _is_active_window(self) -> bool:
        """本窗口是否为 Tab 管理器当前活跃窗口（单例工作台的投影源）"""
        try:
            tm = TabManagerWindow.get_instance()
            if tm is None:
                return True  # 无 Tab 管理器（单窗口场景）视为活跃
            return tm.get_current_window() is self
        except Exception:
            return True

    @property
    def _history_card(self):
        """历史会话页（插件工作台页）；插件未加载时为 None

        ★ 只读代理：页面归工作台面板所有（单例，跟随活跃窗口投影），
        窗口不再持有自己的 HistoryPage。
        """
        svc = self._history_service()
        return svc.page if svc is not None else None

    @property
    def _history_popup_card(self):
        """会话列表卡片（插件页面自带）；插件未加载时为 None"""
        svc = self._history_service()
        return svc.card if svc is not None else None

    def _ensure_share_card(self):
        """首次分享时创建框架和内容，之后仅替换消息。"""
        if self._share_card is not None:
            return
        from .widgets.cards.floating.share_card import ShareCardContent

        self._share_card = BaseSettingsCard("分享当前对话", icon_svg="邮件-发送", parent=self)
        self._share_card.set_height_mode("content")
        self._share_card.setVisible(False)
        self._share_card_content = ShareCardContent(self, header_label=self._share_card.title_label)
        self._share_card.content_layout.addWidget(self._share_card_content)
        self._share_card.closed.connect(lambda: self._card_manager.hide_card("share", self._window_id))
        self._card_manager.register_card(
            self._window_id, ContainerType.TOP, "share", self._share_card, system_card=True
        )
        self._top_card_container.add_card("share", self._share_card)

    def _ensure_tool_control_card(self):
        if getattr(self, "_tool_control_card", None) is not None:
            return
        from .widgets.cards.settings.tool_control_card import ToolControlCardFrame

        card = self._tool_control_card = ToolControlCardFrame(self)
        card.setObjectName("toolControlCard")
        if getattr(self, "_tool_permission_controller", None) is not None:
            card.set_controller(self._tool_permission_controller)
        _mount_bottom_card(self, "tool_control", card, system=True)

    def _ensure_question_floating_widget(self):
        if getattr(self, "_question_floating_widget", None) is not None:
            return
        from .widgets.cards.floating.question_floating_widget import QuestionFloatingWidget

        card = self._question_floating_widget = QuestionFloatingWidget(self)
        card.answered.connect(self._on_question_answered)
        card.cancelled.connect(self._on_question_cancelled)
        card.previewRequested.connect(self._on_question_preview_requested)
        card.questionChanged.connect(self._on_question_page_changed)
        card.userFocusChanged.connect(self._on_question_user_focus_changed)
        _mount_bottom_card(self, "question", card)

    def _ensure_permission_approval_widget(self):
        """审批卡与提问卡互斥，但不使用提问卡的全局覆盖规则。"""
        if getattr(self, "_permission_floating_widget", None) is not None:
            return
        from .widgets.cards.floating.permission_approval_widget import PermissionApprovalWidget

        card = self._permission_floating_widget = PermissionApprovalWidget(self)
        card.answered.connect(self._on_permission_decided)
        card.cancelled.connect(self._on_permission_cancelled)
        card.previewRequested.connect(self._on_question_preview_requested)
        _mount_bottom_card(self, "permission", card)

    def _ensure_model_config_card(self):
        if self._model_config_card is not None:
            return
        card = self._model_config_card = BaseSettingsCard("模型配置", icon_svg="大模型", parent=self)
        card.set_height_mode("content")
        _mount_bottom_card(self, "model_config", card, system=True)

    def _ensure_model_config_popup(self):
        """首次打开时创建模型配置卡片内容并连接信号。"""
        if self._model_config_popup is not None:
            return
        from .widgets.cards.settings.model_config_card import ModelConfigCard

        self._ensure_model_config_card()
        self._model_config_popup = ModelConfigCard()
        self._model_config_popup.configApplied.connect(self._on_config_applied)
        self._model_config_card.content_layout.addWidget(self._model_config_popup)

    def _ensure_model_selector_card(self):
        """确保模型选择浮层已创建。"""
        if self._model_selector_card is not None:
            return
        from .widgets.cards.settings.model_selector_card import ModelSelectorPopup

        popup = self._model_selector_card = ModelSelectorPopup(getattr(self, "current_model_btn", None), self)
        popup.setVisible(False)

    def _model_selector_visible(self) -> bool:
        """模型选择浮层是否正在显示（替代原卡片管理器的可见性查询）"""
        try:
            popup = getattr(self, "_model_selector_card", None)
            return bool(popup is not None and popup.isVisible())
        except RuntimeError:  # C++ 对象已销毁
            return False

    def _ensure_model_selector_card_content(self):
        """首次打开时创建模型选择卡片内容并连接信号。"""
        if self._model_selector_card_content is not None:
            return
        from .widgets.cards.settings.model_selector_card import ModelSelectorCardContent

        self._ensure_model_selector_card()
        content = self._model_selector_card_content = ModelSelectorCardContent()
        content.providersRequested.connect(self._load_model_selector_to_card)
        content.modelSelected.connect(self._on_model_selected_from_popup)
        content.editRequested.connect(self._on_configure_providers_from_card)
        content.addRequested.connect(self._on_add_provider_from_card)
        content.paramsRequested.connect(self._show_model_params_in_picker)
        content.paramsApplied.connect(self._on_config_applied)
        content.runtimeSelected.connect(self._set_session_runtime)
        content.closeRequested.connect(self._model_selector_card.dismiss)
        self._model_selector_card.attach_content(content)

    def _setup_title_bar(self):
        """设置标题栏按钮"""
        title_bar = self.get_title_bar()
        # 创建复制窗口按钮
        self._copy_btn = TransparentToolButton(get_icon("新建窗口"), self)
        self._copy_btn.setFixedSize(28, 28)
        self._copy_btn.setToolTip("新建窗口")
        self._copy_btn.clicked.connect(lambda: self._safe_duplicate_window(branch=False))
        title_bar.insert_button(0, self._copy_btn)

        # 创建分支按钮
        self._branch_btn = TransparentToolButton(get_icon("分支"), self)
        self._branch_btn.setFixedSize(28, 28)
        self._branch_btn.setToolTip("分支当前对话")
        self._branch_btn.clicked.connect(lambda: self._safe_duplicate_window(branch=True))
        title_bar.insert_button(1, self._branch_btn)
        # 创建设置按钮
        self._settings_btn = TransparentToolButton(AppIcon.SETTING, self)
        self._settings_btn.setFixedSize(28, 28)
        self._settings_btn.setToolTip("设置")
        # 设置弹窗已改为懒构建（1500ms 后），
        # 使用 _open_settings_popup 确保若弹窗尚未构建则先构建再切换
        self._settings_btn.clicked.connect(self._open_settings_popup)
        title_bar.insert_button(2, self._settings_btn)

    def _toggle_settings_card(self):
        """切换设置卡片的显示（委托全局卡片控制器）"""
        from .widgets.cards.global_card_controller import get_global_card_controller

        cc = get_global_card_controller()
        if cc is not None:
            cc.toggle_settings()

    def _safe_duplicate_window(self, branch: bool = False):
        """安全包装 _duplicate_window，确保任何异常都不会传播到 PyQt5 信号槽链

        PyQt5 中信号槽内的未捕获异常会调用 pyqt5_err_print() → qFatal() → abort()，
        导致整个进程崩溃（macOS 上的经典崩溃模式）。
        此方法在最外层用 BaseException 兜底，确保异常不会逃逸到 PyQt5 的信号调度器。

        调用链：分支/复制窗口按钮的 clicked 信号直接连接 lambda，lambda 内部通过
        本方法用 BaseException 兜底。如果连本方法都进不去（信号来自已析构的 widget
        等极端情况），异常会由 PyQt5 内部的 C++ 异常处理器捕获 → pyqt5_err_print，
        其中部分 PyQt5 版本会不可阻止地调用 qFatal → abort。
        头尾通过日志确认入口/出口状态。
        """
        logger.debug(f"[_safe_duplicate_window] ENTER branch={branch}")
        try:
            if not branch or not self._prepare_large_branch():
                self._duplicate_window(branch=branch)
        except BaseException:
            import traceback

            logger.error(f"[_safe_duplicate_window] 复制窗口时发生异常: {traceback.format_exc()}")
            # 强制刷新日志缓冲区，确保异常信息写入磁盘
            try:
                logger.complete()
            except BaseException:
                pass
            try:
                from .qt.info_bar import InfoBar

                _bottom_notice(self, InfoBar.error, "复制失败", "创建窗口时发生异常，请重试")
            except BaseException:
                pass  # InfoBar 也失败时彻底放弃
        logger.debug(f"[_safe_duplicate_window] LEAVE branch={branch}")

    def _duplicate_window(self, branch: bool = False):
        """标题栏与命令都复用唯一视图的新建、分支入口。"""
        from .widgets.tab_manager_window import TabManagerWindow

        tm = TabManagerWindow.get_instance() or TabManagerWindow.create_instance()
        tm.complete_construction()
        return tm.spawn_tab(self, new_session=not branch, branch=branch)

    def _request_tool_start_ui_sync(self, tool_call_id: str, tool_name: str, arguments: dict, round_id: str = None):
        self.toolStartUiSyncRequested.emit(tool_call_id, tool_name, arguments or {}, round_id or "")

    def _handle_tool_start_ui_sync(self, tool_call_id: str, tool_name: str, arguments: object, round_id: str):
        """工具开始时的 UI 同步处理"""
        self._on_tool_call_started(tool_call_id, tool_name, arguments or {}, round_id)
        # 🔧 处理等待的信号：确保排在前面的 content_received 信号（文本内容）
        # 在工具执行前被主线程处理并渲染到 DOM，避免文本延迟到工具执行完毕才显示
        # 注意：此处的 processEvents 在主线程运行，不会阻塞后台 worker
        # [PERF] 限量版：最多处理 5ms 事件（全量 processEvents 会无界扫描 pending
        # 事件队列，拖慢主线程；5ms 上限足以 flush content_received 等 posted 信号，
        # 同时避免鼠标/动画等高频事件长时间占住主线程）。
        QApplication.processEvents(QEventLoop.AllEvents, 5)

    def _model_declared_capabilities(self, config_id: str = "", model_name: str = "") -> dict:
        """读取指定模型的「声明_*」六键子集（来自 model_overrides，P1-9 批 b）。

        供 apply_model_defaults(declared=...) 在 overrides 灌入 config 之前
        感知声明（思考摘除/补值判定需要它）。键缺失 = 未声明，原行为。
        缺省取窗口当前选择；会话级解析传 config_id/model_name。
        """

        config_id = config_id or self._current_provider_name
        model_name = model_name or self._current_model_name
        declared: dict = {}
        model_overrides = getattr(self.cfg, "llm_model_overrides", None)
        if not model_overrides or not model_name:
            return declared
        override_data = model_overrides.value or {}
        overrides = None
        if config_id:
            pname = self._valid_configs.get(config_id, {}).get("provider_name", config_id)
            overrides = override_data.get(f"{pname}||{model_name}")
        # 向后兼容：旧格式（纯模型名）兜底
        if overrides is None:
            overrides = override_data.get(model_name, {})
        if overrides:
            for key in model_metadata.DECLARED_CAPABILITY_KEYS:
                if key in overrides:
                    declared[key] = overrides[key]
        return declared

    def _current_model_declared_capabilities(self) -> dict:
        return self._model_declared_capabilities()

    def _provider_def_name(self, config_id: str = "") -> str:
        """配置的 ProviderDef.name（llm_config["provider_name"] 同源）。

        供 get_model_capabilities 走 L-1 插件 per-model 层：服务商私有模型 ID
        （如 CodeBuddy 的 claude-opus-4.8 带点命名）在 models.dev 不存在，
        不带 provider 查会全链落空——思考胶囊不显示、等级不可轮换。
        """
        config_id = config_id or self._current_provider_name
        if not config_id:
            return ""
        return self._valid_configs.get(config_id, {}).get("provider_name", config_id)

    def _current_provider_def_name(self) -> str:
        return self._provider_def_name()

    def _ensure_thinking_fields(self, config: dict, model_name: str = "", config_id: str = ""):
        """以声明层 / 模型能力为准，确保思考字段与实际能力一致（effective 判定）。

        effective 规则（P1-9 批 b）：config["声明_支持思考"] 非空 → 以声明为准
        （不摘不补）；未声明 → 查 caps（带 provider 走分区精确查，防同名模型串味）。
        在 model_overrides 叠加后调用，防止旧覆盖数据回补思考字段。
        """
        model_name = model_name or self._current_model_name
        if not model_name:
            return
        if config.get("声明_支持思考") not in (None, ""):
            return  # 声明优先：用户显式声明思考能力，caps 不得反向覆盖

        caps = model_metadata.get_model_capabilities(model_name, self._provider_def_name(config_id))
        if not caps.get("supports_thinking", False):
            config.pop("思考模式", None)
            config.pop("思考等级", None)
            config.pop("思考预算", None)

    def _resolve_model_config_for(self, config_id: str, model_name: str) -> Dict:
        from .dependencies import model_selection

        overrides = getattr(self.cfg, "llm_model_overrides", None)
        return model_selection.resolve_config(
            self._valid_configs, (overrides.value or {}) if overrides else {}, config_id, model_name
        )

    def _get_current_model_config(self):
        """获取当前选中的模型配置，实时从系统配置读取

        多窗口隔离：使用 _current_model_name 覆盖全局配置中的模型名称，
        确保每个窗口使用自己选中的模型，而非其他窗口最后选择的模型。
        """
        return self._resolve_model_config_for(self._current_provider_name, self._current_model_name)

    def _get_session_model_config(self, session_id: str = "") -> Dict:
        """按会话解析模型配置：session.metadata["model"] 优先，缺失/失效回退窗口当前模型。

        会话级 runner 引擎、发送/续发/错误上报都按会话取模型，切窗口模型不影响
        其他会话已发起或待续发的请求。
        """
        sid = str(session_id or "")
        session = None
        if sid:
            try:
                session = self.backend.session_by_id(sid) if self.backend else None
            except Exception:  # noqa: BLE001 - 查找失败按无会话处理
                session = None
            if session is None and self.session_manager is not None:
                try:
                    for s in self.session_manager.get_all_sessions():
                        if str(getattr(s, "session_id", "") or "") == sid:
                            session = s
                            break
                except Exception:  # noqa: BLE001
                    session = None
        if session is not None:
            meta = getattr(session, "metadata", None)
            m = meta.get("model") if isinstance(meta, dict) else None
            if isinstance(m, dict):
                config_id = str(m.get("config_id") or "")
                model_name = str(m.get("model_name") or "")
                if model_name:
                    target = None
                    if (
                        config_id
                        and config_id in self._valid_configs
                        and self._model_belongs_to_provider(model_name, config_id)
                    ):
                        target = (config_id, model_name)
                    else:
                        target = self._resolve_history_model_target(
                            model_name, str(m.get("provider_name") or ""), config_id
                        )
                    if target:
                        cfg = self._resolve_model_config_for(*target)
                        if cfg:
                            return cfg
        return self._get_current_model_config()

    def _model_overrides_for(self, provider_name: str, model_name: str) -> Dict:
        """按「provider_name||模型名」取 llm_model_overrides（兼容旧纯模型名 key）。"""
        cfg = getattr(self, "cfg", None)
        model_overrides = getattr(cfg, "llm_model_overrides", None) if cfg is not None else None
        if not model_overrides or not model_name:
            return {}
        override_data = model_overrides.value or {}
        overrides = override_data.get(f"{provider_name}||{model_name}") if provider_name else None
        if overrides is None:
            overrides = override_data.get(model_name, {})
        return overrides or {}

    def _finalize_model_config(self, config: Dict, model_name: str) -> Dict:
        from .dependencies import model_selection

        overrides = self._model_overrides_for(str(config.get("provider_name") or ""), model_name)
        return model_selection.finalize_config(config, model_name, overrides)

    def _resolve_provider_config(self, provider: str = "", model: str = "") -> Dict[str, Any]:
        from .dependencies import model_selection

        target = model_selection.provider_target(
            self._valid_configs, self._current_provider_name, self._current_model_name, provider, model
        )
        return self._finalize_model_config(self._valid_configs[target[0]], target[1]) if target else {}

    def hideEvent(self, event):
        area = getattr(self.window(), "_chat_wrapper", self)
        if overlay := area.__dict__.get("_file_drop_overlay"):
            overlay.hide()
        self._input_preview_target = None
        super().hideEvent(event)
        if getattr(self, "_session_initialized", False) and not getattr(self, "_is_destroyed", False):
            # 快速切换保留原卡片，持续隐藏才释放页面。切回会取消本次回收及其重试。
            self._chat_page_hidden = True
            self._reshow_token = None
            self._virtual_scroll_timer.stop()
            self._scroll_sync_timer.stop()
            self._hidden_release_timer.start()

    def _release_hidden_batches(self):
        """隐藏窗口时卸载可卸载批次（保数据），让 Servo 宿主空闲退出。"""
        if self.isVisible() or self.__dict__.get("_is_destroyed", False):
            return
        if self._is_virtual_recycling or self._is_loading_history_batches or self._is_jump_in_flight():
            self._hidden_release_timer.start()
            return
        if self._batch_cards:
            self._is_virtual_recycling = True
            try:
                for batch_idx, cards in enumerate(self._batch_cards):
                    if not cards or self._batch_must_stay_loaded(batch_idx):
                        continue
                    self._unload_batch(batch_idx)
            finally:
                self._is_virtual_recycling = False
        self._release_idle_pool_if_all_hidden()
        # 未落定批次（高度未 settle）会被 _unload_batch 跳过；隐藏后没有滚动事件，
        # 补排最多 3 次重试，避免它们永远不卸。
        if not self.isVisible() and getattr(self, "_hidden_release_attempt", 0) < 3:
            remaining = any(
                cards
                for idx, cards in enumerate(self._batch_cards)
                if cards and not self._batch_must_stay_loaded(idx)
            )
            if remaining:
                self._hidden_release_attempt = getattr(self, "_hidden_release_attempt", 0) + 1
                self._hidden_release_timer.start()

    @staticmethod
    def _release_idle_pool_if_all_hidden():
        """全部聊天窗口不可见时清空复用池：空闲页是宿主进程退出的最后阻碍。

        只在没有任何可见窗口时执行，用户看不到重建成本；有窗口可见时保留
        短时复用窗口，命中率不受影响。
        """
        try:
            for window in window_registry.alive_window_instances():
                if window.isVisible():
                    return
            from .widgets.webview_pool import WebViewPool

            WebViewPool.get_instance().clear()
        except Exception:
            pass

    def showEvent(self, event):
        if getattr(self, "_session_initialized", False):
            self._chat_page_hidden = False
            self._hidden_release_attempt = 0
            self._hidden_release_timer.stop()
            super().showEvent(event)
            self._connect_opacity_signal()
            # Qt 切回时尚未重算滚动条。把重建和校准串在同一拍，A→B→A 只执行最新一次。
            token = self._reshow_token = object()

            def restore_visible_page():
                if self._reshow_token is not token or not self.isVisible() or not self._is_tab_active():
                    return
                self._reshow_token = None
                # showEvent 可能早于标签选中状态更新。只在确认本页激活后唤醒延期的正文。
                self._resume_pending_lazy_cards()
                self._recycle_out_of_view_batches()
                self._calibrate_scroll_on_reshow()

            QTimer.singleShot(0, lambda: self._safe_timer_call(restore_visible_page))
            return
        self._session_initialized = True
        # 标记正在初始化，防止窗口在初始化完成前被关闭导致竞态条件
        self._initialization_in_progress = True

        # 判断是否为复制/分支窗口（__init__ 中通过 source_window 参数设置）
        is_duplicate = getattr(self, "_is_duplicate_window", False)
        q = self._deferred_queue

        # 🐛 修复（启动时工作目录未定义）：workdir 同步提前到会话创建之前执行。
        # 原先非复制窗口延迟 2000ms，而会话创建 QTimer(0) 先跑：0~2s 窗口内
        # _current_workdir 缓存为空 + frozen 环境 initial_workdir=None，欢迎卡/
        # 工作台/插件 UI 读 project_root 全拿到空串（"workdir unset" 警告），
        # 手动切换项目后才恢复。_sync_working_directory 在团队/项目切换路径本就
        # 被同步调用（内部全量判空，安全性已验证）；singleShot(0) 在下一轮
        # 事件循环执行，不阻塞首帧绘制。singleShot 同延迟按注册顺序执行，
        # 故此调用必须先于下方会话加载定时器注册。
        if not is_duplicate:
            # 批4 N1：早同步（executor 未就绪时判空空转，真正同步由 N21 承担）
            q.register(
                "sync_working_directory",
                lambda: self._safe_timer_call(self._sync_working_directory),
                priority="critical",
                delay_ms=0,
            )
            # 信号兜底（批4 附言：与 N21 双通道，sync 幂等无害）
            self.backend.tool_resources_ready.connect(self._on_tool_resources_ready_for_sync)

        # 工作目录同步完成后再恢复现场，避免迟到的新建任务覆盖已恢复的对话。
        q.register(
            "create_new_session",
            lambda: self._safe_timer_call(self._open_initial_session),
            priority="critical",
            delay_ms=0,
        )

        # 性能优化：复制窗口已从源窗口复制了 _valid_configs 和 workdir，
        # 跳过从磁盘重载模型配置和工作目录，直接进入完成状态
        if is_duplicate:
            q.register(
                "initialization_complete",
                lambda: self._safe_timer_call(self._on_initialization_complete),
                priority="critical",
                delay_ms=0,
            )
            # 【按项目定义】复制窗口 workdir 同步：
            # _duplicate_window 不再复制源窗口 workdir（tool_resources 延迟创建
            # 时 set_workdir 也会被跳过），需等 tool_resources 就绪后由
            # _sync_working_directory 按当前项目从 DB 读取项目定义的工作目录
            # （_current_workdir 为空 → get_working_directory 兜底 → 临时目录），
            # 保证 project_root 与项目一致，且复制链不传播错误路径。
            # 批4 N6：复制窗 workdir 同步由 N21（resync_workdir_after_executor，
            # O9 保证 executor 已就绪）承担，不再有独立定时注册；T7 信号兜底保留。
            self.backend.tool_resources_ready.connect(self._on_tool_resources_ready_for_sync)
        else:
            # [PERF] 延迟非关键初始化到窗口首帧绘制之后，让用户先看到可交互的 UI
            # _load_model_configs 遍历所有服务商配置（50-200ms），
            # _sync_working_directory 文件系统检测（20-50ms），
            # 均匀分散到 1.5s-2.5s 窗口内，避免同时爆发导致 UI 冻结
            q.register(
                "load_model_configs",
                lambda: self._safe_timer_call(self._load_model_configs),
                priority="idle",
                delay_ms=1500,
            )
            # 工作目录同步已提前到上方 N1（先于会话创建，修复启动时
            # workdir 未定义），此处不再重复调度。
            # 初始化完成后解除保护（N8 屏障：critical 全完成后执行）
            q.register(
                "initialization_complete",
                lambda: self._safe_timer_call(self._on_initialization_complete),
                priority="critical",
                delay_ms=2500,
            )
        # ── 批4：保序约束（O1/O5）+ 屏障（O7）+ 启动（幂等）──
        q.add_order_constraint("sync_working_directory", "create_new_session")  # O1
        q.add_order_constraint("models_dev_sync", "load_model_configs")  # O5
        # Qt 渲染器冷启动预热：首个代码块/正文标签的 pygments/QTextEdit/图标
        # 首次构造 ~53ms（实测），放启动空闲期做，避免首帧计入长任务。
        q.register(
            "qt_renderer_warmup",
            lambda: self._safe_timer_call(_warmup_qt_renderer_if_enabled),
            priority="idle",
            delay_ms=1500,
        )
        q.set_barrier("initialization_complete")  # O7
        q.start()

        self._connect_opacity_signal()
        super().showEvent(event)

    def _on_tool_resources_ready_for_sync(self):
        """tool_resources 延迟创建完成后：执行复制窗口的 workdir 同步。

        原 QTimer(500) 固定等待的事件驱动替代。singleShot(0) 排到下一轮事件
        循环，让创建批收尾（set_llm_config_getter 等后续装配）先行完成。
        receiver=self，窗口销毁时 Qt 自动断开连接。
        """
        QTimer.singleShot(0, lambda: self._safe_timer_call(self._sync_working_directory))

    def _open_initial_session(self):
        window = TabManagerWindow.get_instance()
        state = getattr(window, "_desktop_state", None)
        if state is not None and window.get_current_window() is self:
            state.open_initial_session(self)
        else:
            self._create_new_session(defer_session_start_hook=True)

    def _on_initialization_complete(self):
        """初始化完成后调用，解除保护标志"""
        self._initialization_in_progress = False
        logger.debug("[OpenAIChatToolWindow] Initialization complete")

        # 启动子智能体日志自动清理（每6小时清理一次，保留14天）
        self._start_subagent_log_cleanup()

        # 启动闲置会话自动归档检查（全局单 timer，10 分钟一轮）
        self._start_auto_archive_timer()

        # 团队成员窗口：角色工具权限覆盖补应用（幂等）。
        # 背景：apply_agent 只在 /team --load 的延迟 join 与 /agent 命令路径执行；
        # 重启恢复/重建的成员窗口不会经过这两条路径，controller 停留在用户模式
        # （全量工具放开、无覆盖高亮），与成员角色应有的权限裁剪不符。
        # 屏障时机保证 load_model_configs 已完成，AgentManager 就绪，可安全解析。
        _team_agent = getattr(self, "_team_agent_name", "") or ""
        if _team_agent and not self._tool_permission_controller.is_agent_active():
            try:
                self._apply_agent_command_permissions(_team_agent)
            except Exception:  # noqa: BLE001
                logger.exception(f"[InitComplete] 补应用成员工具权限覆盖失败: {_team_agent}")

        # 🛡️ 引擎角色对齐（幂等）：join 重试耗尽路径只补了 controller 权限，
        # 引擎角色可能仍停在 build——执行层模板检查查错对象。此时延迟组件
        # 已全部就绪（屏障），_on_agent_changed 不再走暂存分支。
        # ⚠️ 判据取引擎真实状态而非窗口 _current_agent：后者可能被
        # set_current_agent 单独写成目标角色（engine.set_current_agent 只赋值、
        # 不清 system_prompt 缓存、不切角色），窗口字段与引擎会分叉，
        # 用窗口字段比较会误判「已对齐」而永远不补切。
        if _team_agent:
            _engine_agent = ""
            try:
                _engine = getattr(self.backend, "engine_state", None)
                _engine_agent = (_engine.current_agent if _engine is not None else "") or ""
            except Exception:  # noqa: BLE001
                _engine_agent = ""
            if _engine_agent != _team_agent:
                try:
                    self._on_agent_changed(_team_agent)
                except Exception:  # noqa: BLE001
                    logger.exception(f"[InitComplete] 补切换引擎角色失败: {_team_agent}")

        # 复制/分支窗口的 _valid_configs（含模型列表）已在 _duplicate_window 中
        # 从源窗口直接复制，不需要再重新拉取模型列表，避免冗余网络请求和日志
        if not getattr(self, "_is_duplicate_window", False):
            # 密码加密模式：本机无记住的密码 → 弹窗解锁（早于模型列表刷新）
            self._deferred_queue.register(
                "secret_unlock",
                lambda: self._safe_timer_call(self._check_secret_unlock),
                priority="idle",
                delay_ms=2500,
            )
        # 批4 N13：models.dev 动态数据后台预热（内存缓存未填充才发网络，模块级
        # 单飞去重；早于 1500ms _load_model_configs 的首次主线程读取，UI 零阻塞）
        self._deferred_queue.register(
            "models_dev_sync",
            lambda: self._safe_timer_call(self._start_models_dev_sync),
            priority="idle",
            delay_ms=1000,
        )

    @classmethod
    def _on_class_cleanup_timer(cls):
        """类级清理 timer 回调：找任意存活窗口执行清理"""
        for win in window_registry.alive_window_instances():
            if not getattr(win, "_is_destroyed", False):
                win._do_clean_subagent_logs()
                return

    @classmethod
    def _start_subagent_log_cleanup(cls):
        """定期清理子智能体日志，避免无限堆积（全局仅一个 timer）"""
        if window_registry.subagent_log_cleanup_timer is not None:
            return  # 已有全局 timer
        # 找任意一个存活窗口执行首次清理
        for win in window_registry.alive_window_instances():
            if not getattr(win, "_is_destroyed", False):
                win._do_clean_subagent_logs()
                break
        window_registry.subagent_log_cleanup_timer = QTimer()
        window_registry.subagent_log_cleanup_timer.setInterval(6 * 60 * 60 * 1000)  # 6小时
        window_registry.subagent_log_cleanup_timer.timeout.connect(cls._on_class_cleanup_timer)
        window_registry.subagent_log_cleanup_timer.start()

    @classmethod
    def stop_subagent_log_cleanup(cls):
        """修 #3 timer：显式停止并释放全局子智能体日志清理 timer（应用退出/单例重建前调用）"""
        timer = getattr(window_registry, "subagent_log_cleanup_timer", None)
        if timer is not None:
            try:
                timer.stop()
                timer.deleteLater()
            except RuntimeError:
                pass
            window_registry.subagent_log_cleanup_timer = None

    def _do_clean_subagent_logs(self):
        """执行子智能体日志清理（保留14天）"""
        try:
            store = self.backend.session_store if self.backend else None
            if store:
                # 由存储插件决定线程模型，保留仅提供同步接口的插件。
                schedule = getattr(store, "schedule_subagent_cleanup", None)
                if callable(schedule):
                    schedule(14)
                    return
                deleted = store.clear_old_subagent_tasks(14)
                if deleted > 0:
                    logger.info(f"[Cleanup] 已清理 {deleted} 条子代理日志（保留14天）")
        except Exception as e:
            logger.warning(f"[Cleanup] 子代理日志清理异常: {e}")
    # ── 闲置会话自动归档 ────────────────────────────────────

    @classmethod
    def _on_class_auto_archive_timer(cls):
        """类级自动归档 timer 回调：找任意存活窗口执行扫描"""
        for win in window_registry.alive_window_instances():
            if not getattr(win, "_is_destroyed", False):
                try:
                    win._do_auto_archive_scan()
                except Exception as e:
                    logger.warning(f"[AutoArchive] 扫描异常: {e}")
                return

    @classmethod
    def _start_auto_archive_timer(cls):
        """启动闲置会话自动归档定时器（全局仅一个，10 分钟一轮）"""
        if getattr(window_registry, "auto_archive_timer", None) is not None:
            return
        timer = QTimer()
        timer.setInterval(10 * 60 * 1000)
        timer.timeout.connect(cls._on_class_auto_archive_timer)
        timer.start()
        window_registry.auto_archive_timer = timer
        # 启动后延迟首扫：错开启动期装配，不拖慢首帧
        QTimer.singleShot(5000, cls._on_class_auto_archive_timer)

    @classmethod
    def stop_auto_archive_timer(cls):
        """退出前停止自动归档 timer，避免悬空回调"""
        timer = getattr(window_registry, "auto_archive_timer", None)
        if timer is not None:
            try:
                timer.stop()
                timer.deleteLater()
            except RuntimeError:
                pass
            window_registry.auto_archive_timer = None

    @classmethod
    def trigger_auto_archive_check(cls):
        """配置变更后立即跑一次自动归档检查（设置页写配置时调用）"""
        cls._on_class_auto_archive_timer()

    def _do_auto_archive_scan(self):
        """闲置会话自动归档：读配置 → 排除各窗口当前会话 → 派发后台归档。

        写盘与删库在 HistoryManager 后台线程完成；完成回调里清理状态并通知
        历史/欢迎卡片刷新。
        """
        hm = self.history_manager
        if hm is None:
            return
        try:
            from .dependencies import base_settings
            from .dependencies import session_auto_archive

            days = session_auto_archive.resolve_auto_archive_days(base_settings().session_auto_archive_days.value)
        except Exception as e:
            logger.warning(f"[AutoArchive] 读取自动归档配置失败: {e}")
            return
        if not days:
            return
        exclude: set = set()
        for win in window_registry.alive_window_instances():
            if getattr(win, "_is_destroyed", False):
                continue
            for attr in ("_current_session_id", "_displayed_session_id"):
                sid = getattr(win, attr, None)
                if sid:
                    exclude.add(sid)
        owner = self

        def _on_archived(archived_ids: list):
            if getattr(owner, "_is_destroyed", False):
                return
            ids = [sid for sid in (archived_ids or []) if sid]
            if not ids:
                return
            try:
                if owner.backend.tool_resources and owner.backend.file_recorder:
                    for sid in ids:
                        owner.backend.file_recorder.clear_session(sid)
            except Exception:
                pass
            try:
                owner._drop_session_workspace_states(ids)
            except Exception as e:
                logger.warning(f"[AutoArchive] 清理归档会话工作区状态失败: {e}")
            if owner._current_session_id in set(ids):
                # 前置排除已挡住当前会话；竞态下真被归档时切新会话
                owner._reset_after_chat_removal()
            owner._notify_history_data_changed()
            logger.info(f"[AutoArchive] 已自动归档 {len(ids)} 个闲置会话")

        try:
            candidates = hm.auto_archive_scan(days, exclude_ids=exclude, on_done=_on_archived)
        except Exception as e:
            logger.warning(f"[AutoArchive] 扫描失败: {e}")
            return
        if candidates:
            logger.info(f"[AutoArchive] 派发自动归档 {len(candidates)} 个闲置会话（>{days} 天）")

    def _safe_timer_call(self, func):
        """安全执行 QTimer.singleShot 回调，在 widget 已销毁时自动跳过

        防止 QTimer 回调在窗口关闭(deleteLater)后执行导致 segfault。
        必须在所有通过 QTimer.singleShot 调度的回调中使用。
        """
        if getattr(self, "_is_destroyed", False):
            logger.debug(f"[OpenAIChatToolWindow] Skipping timer callback {func.__name__}: widget destroyed")
            return
        try:
            from PyQt5 import sip

            if sip.isdeleted(self):
                logger.debug(f"[OpenAIChatToolWindow] Skipping timer callback {func.__name__}: C++ object deleted")
                return
        except Exception:
            pass
        try:
            func()
        except RuntimeError as e:
            # PyQt5 在访问已删除 C++ 对象时抛出 RuntimeError
            if "C++" in str(e) or "wrapped C/C++" in str(e):
                logger.debug(f"[OpenAIChatToolWindow] Skipping timer callback {func.__name__}: {e}")
                return
            raise

    def eventFilter(self, obj, event):
        """处理阅读位置、输入区布局及附件拖放。"""
        etype = event.type()
        if etype not in _CHAT_FILTER_EVENTS:
            return super().eventFilter(obj, event)
        # 从其他应用切回时，聊天页可能从未隐藏，不会经过 showEvent。
        if (
            etype == QEvent.Type.WindowActivate
            and obj is self.__dict__.get("chat_container")
            and self.__dict__.get("_session_initialized")
            and not self.__dict__.get("_reshow_token")
            and self.isVisible()
            and self._is_tab_active()
            and (self._is_streaming or not self._is_view_at_bottom(tolerance=0))
        ):
            self._calibrate_scroll_on_reshow()
        reading = self.__dict__.get("_viewport_reading_anchor")
        if reading and obj is reading[0]:
            if etype in (QEvent.Move, QEvent.Resize):
                self._restore_reading_offset()
            elif etype in (QEvent.Hide, QEvent.ParentChange, QEvent.DeferredDelete):
                self._forget_reading_offset()
        pinned = self.__dict__.get("_jump_reading_card")
        if pinned is not None:
            if obj is pinned and etype == QEvent.Move:
                # 卡片已经移动，绘制前在同一事件内补回其阅读位置。
                self._realign_history_question()
            elif obj is self.chat_container and etype in (QEvent.LayoutRequest, QEvent.Resize):
                # 等 QScrollArea 更新可滚动范围，再复核被旧上界钳住的目标。
                if not self._jump_realign_timer.isActive():
                    self._jump_realign_timer.start(0)
        if (
            etype == QEvent.Resize
            and obj is self.__dict__.get("chat_container")
            and event.oldSize().width() == event.size().width()
        ):
            # 上界可能已被预抬，实际高度落地时不会再次发出 rangeChanged。
            self._follow_landed_bottom()
        # ── 真实滚动输入标记 ──
        # away 状态机只认滚轮、拖滑块和点击页槽等真实输入。
        if etype == QEvent.Wheel and (event.pixelDelta().y() or event.angleDelta().y()):
            if (
                obj is self.__dict__.get("_bottom_input_container")
                and not self._welcome_layout_active
                and self.__dict__.get("_chat_viewport") is not None
                and not obj.contentsRect().marginsRemoved(obj.layout().contentsMargins()).contains(event.pos())
            ):
                from .utils.scroll_tuning import scroll_wheel_to

                if scroll_wheel_to(self.chat_scroll_area, event):
                    return True
            self._mark_user_scroll_input_if_scroll_bar(obj)
        elif etype == QEvent.MouseButtonPress:
            if obj is self.__dict__.get("_branch_widget") and event.button() == Qt.LeftButton:
                from .ui_plugin_registry import UIPluginRegistry

                registry = UIPluginRegistry.get_instance()
                page = registry.get_floating_card_widget("worktree-manager", main_widget=self)
                if page is not None and page.isVisible():
                    registry.toggle_floating_card("worktree-manager", main_widget=self)
                    return True
            # 点击只认滚动条本体（拖滑块 / 点页槽）；viewport 上的普通点击
            # 不标记，否则“点空白处”会被当成滚动输入。
            self._mark_user_scroll_input_if_scroll_bar(obj, include_viewport=False)
            if event.button() == Qt.LeftButton and self.__dict__.get("_user_scroll_input_wired"):
                bar = self.chat_scroll_area.verticalScrollBar()
                if obj is bar:
                    option = QStyleOptionSlider()
                    bar.initStyleOption(option)
                    handle = bar.style().subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarSlider, bar)
                    if handle.contains(event.pos()):
                        self._history_thumb_grip = (bar, event.globalPos(), event.pos().y() - handle.top())
                    else:
                        self.__dict__.pop("_history_thumb_grip", None)
        elif etype in (QEvent.MouseMove, QEvent.Resize, QEvent.Move):
            grip = self.__dict__.get("_history_thumb_grip")
            if grip and obj is grip[0] and self.__dict__.get("_thumb_dragging"):
                if etype == QEvent.MouseMove:
                    self.__dict__.pop("_held_thumb_value", None)
                    self._history_thumb_grip = (obj, event.globalPos(), grip[2])
                elif self.__dict__.get("_thumb_drag_range") is not None:
                    self._align_held_history_thumb(obj, grip)
        # 欢迎页切换可只移动输入容器而不改变大小，工具栏和发送按钮必须一起跟随。
        if etype in (QEvent.Move, QEvent.Resize, QEvent.ParentChange):
            if obj is self.__dict__.get("_bottom_input_container"):
                self._position_bottom_toolbar()
            elif obj is self.__dict__.get("_input_card_wrapper"):
                self._position_input_glow_underlay()

        if etype in FILE_DRAG_EVENTS and self._handle_attachment_drag(obj, event):
            return True

        return super().eventFilter(obj, event)

    def _connect_opacity_signal(self):
        """连接父窗口的透明度变化信号"""
        if getattr(self, "_opacity_signal_connected", False):
            return
        parent = self.parent()
        if parent and hasattr(parent, "globalOpacityChanged"):
            parent.globalOpacityChanged.connect(self._on_global_opacity_changed)
            self._opacity_signal_connected = True

    def _on_global_opacity_changed(self, opacity: float):
        """响应全局透明度变化，更新所有子组件的透明度"""
        self._update_widgets_opacity(opacity)

    def _update_widgets_opacity(self, opacity: float):
        """更新所有需要响应透明度变化的组件"""
        # 更新模型配置卡片
        if self._model_config_card:
            self._model_config_card.set_opacity(opacity)
        # 更新历史会话卡片
        if self._history_card:
            self._history_card.set_opacity(opacity)
        # 更新设置卡片
        if self._settings_popup:
            self._settings_popup.set_opacity(opacity)
        # 更新问题悬浮框
        if self._question_floating_widget:
            self._question_floating_widget.set_opacity(opacity)
        # 更新权限审批悬浮框
        if self._permission_floating_widget:
            self._permission_floating_widget.set_opacity(opacity)
        # 更新服务商卡（卡内含卡片墙/编辑表单两级视图）
        if self._provider_edit_card:
            self._provider_edit_card.set_opacity(opacity)
        if self._provider_picker_card:
            self._provider_picker_card.set_opacity(opacity)
        # 更新主窗口背景透明度
        self._update_window_bg_opacity(opacity)

    def _update_window_bg_opacity(self, opacity: float):
        """更新窗口背景透明度

        对话框背景已完全透明，由外层容器兜底，故此处直接设为透明。
        """
        # [T15] 同串短路：透明度滑条拖动高频进入本方法，同串重写会触发
        # QStyleSheetStyle 全树 repolish（同病同修，见 design_tokens helper）
        set_style_sheet_if_changed(self, "background: transparent;")
        self.setAutoFillBackground(False)

    def _prepare_large_branch(self, messages=None, name="") -> bool:
        """只延后界面操作。同步调用方和短对话仍在返回前完成创建。"""
        source = self.session_manager.get_current_session()
        if not source or source.is_temp or self.__dict__.get("_is_temp_scope"):
            return False
        rows = source.messages if messages is None else messages
        if len(rows) < 500 and sum(len(m["content"]) for m in rows if isinstance(m.get("content"), str)) < 256 * 1024:
            return False

        # 源会话可能仍在流式输出。点击时隔离全部可变字段，后台不读取窗口或活动会话。
        snapshot = copy.deepcopy(rows)
        sid = source.session_id
        title = name or f"{source.name or '对话'} [分支]"
        project = self._current_project
        history = self.history_manager
        # 复用导航的取消机制。目标会话尚未创建，不能和任何历史记录合并。
        request = _HistoryLoadRequest("", None, "")

        def prepare(current):
            from .widgets.ui_helpers import prepare_history_display

            if not current():
                return None
            detached = ChatSession()
            detached.messages = snapshot
            display = prepare_history_display(detached)
            if not current():
                return None
            return display, history.prepare_branch_save(snapshot)

        def ready(host, request, result, error):
            if request is not None and request is host._pending_history_load:
                host._branch_ready.emit(request, (sid, title, project, snapshot, result), error)

        request.start(self, prepare, ready)
        return True

    def _on_branch_ready(self, request, payload, error):
        if self._is_destroyed or request is not self._pending_history_load:
            return
        self._pending_history_load = None
        sid, title, project, snapshot, prepared = payload
        tm = TabManagerWindow.get_instance()
        if not tm or tm._single_view() is not self or tm._current_view_session_id() != sid:
            return
        if error:
            logger.warning(f"[Branch] 后台准备失败，改用同步分支: {error}")
        tm.spawn_tab(
            self, branch=True, branch_messages=snapshot, branch_name=title, project=project, prepared_branch=prepared
        )

    def _create_branched_session(self, messages: List[Dict], name: str, project: str = "", *, prepared_branch=None):
        """创建分支会话并渲染消息

        Args:
            messages: 分支会话消息列表
            name: 会话标题
            project: 分支会话所属项目（空串则回落当前项目 _current_project）
        """
        # 检查窗口是否仍然有效，防止在初始化期间窗口被关闭后继续执行
        if getattr(self, "_is_destroyed", False):
            logger.debug("[OpenAIChatToolWindow] Window destroyed before branched session creation, skipping")
            return
        try:
            from PyQt5 import sip

            if sip.isdeleted(self):
                logger.debug("[OpenAIChatToolWindow] C++ object deleted before branched session creation, skipping")
                return
        except Exception:
            pass

        source = self.session_manager.get_current_session() if self.session_manager else None
        if self.__dict__.get("_is_temp_scope") or getattr(source, "is_temp", False) is True:
            return
        logger.info("[Branch] 开始创建分支会话")

        # 🛡️ 与 _create_new_session 对齐：切换前先保存被分支的旧会话，
        # 否则旧会话可能未落库，历史面板刷新后仍缺失该条目。
        # [PERF H1] flush_mode="async"：主线程同步 flush 大会话 700ms+，
        # 后台非 daemon 线程写盘（退出 join + aboutToQuit sync flush 兑底）。
        try:
            self._auto_save_current_session(flush_mode="async")
        except Exception:
            logger.exception("Failed to auto-save current session before creating a branched session")

        # [统一会话] 流式保护：被分支的会话正在运行时不得打断它——旧会话转后台
        # （无头）继续跑，事件照常进统一服务，切回由 _resume_session_stream_ui
        # 恢复；这里只复位本窗口的流式展示状态（与 _create_new_session /
        # _switch_to_session_by_id 同口径）。仅当旧流程无统一 runner（不在运行）
        # 才保留原 stop/cleanup 兜底。
        previous_sid = getattr(self.backend, "selected_session_id", None) or self._current_session_id
        if previous_sid and self._session_is_running(previous_sid):
            self._set_ai_state("idle")
            self._is_streaming = False
            self._toggle_send_stop(False)
        elif self._is_streaming and self.backend.engine_state:
            # 停止当前对话并清理（UI 主线程：短超时预算，防 Stop hook 拖死界面）
            self.backend.stop_streaming(timeout_ms=500)
            self._is_streaming = False
            self._toggle_send_stop(False)
        elif self.backend.engine_state:
            # 即使不在流式输出，也要清理 worker
            self.backend.cleanup_worker()
        # 旧会话的审批/提问等待浮层不得留在分支会话上（切回时由服务快照重建）
        try:
            self._dismiss_pending_overlay_cards()
        except Exception as exc:  # noqa: BLE001 - 收卡失败不拦分支会话
            logger.debug(f"[UnifiedSession] 分支会话收起等待浮层失败: {exc}")
        # 🛡️ 标记会话切换：旧会话后台流的迟到回调不得写入新分支会话
        self._session_switched = True

        # 离开当前会话：运行中会话驻留卡片树（切回零重建），否则走原销毁链
        self._park_or_cache_current_session_cards()
        # 清空批量渲染索引，防止虚拟滚动定时器触发的回收访问已移出布局的旧卡片
        self._batch_cards = []
        self._message_batch = []
        self._node_batch_map_cache = None  # [T5-5] 指纹自动失效，此处显式重置双保险
        self._visible_batch_start = 0
        self._visible_batch_end = 0
        self._virtual_scroll_timer.stop()
        session = self.backend.create_session()
        # 深拷贝隔离：源会话后台流式会继续写入其消息 dict，浅拷贝会串改分支快照
        if prepared_branch is None:
            session.messages = copy.deepcopy(messages)
            display, write = None, contextlib.nullcontext()
        else:
            display, write = prepared_branch
            # 只接管本次请求独有的快照。后续绑定若改变消息，显示入口会拒绝旧版本。
            session.messages = display.session.messages
            display.session = session
            display.version = session._messages_version
        session.name = name
        session.topic_summary = name  # 同步 topic_summary，避免 _display_current_session 覆盖 title_edit
        # 记录分支所属项目(走 metadata 而非新增字段,保持核心数据模型不变)
        # 🛡️ 支持 project 透传：恢复团队会话时用会话记录的 project；
        # 无透传（空串）回落当前项目。
        resolved_project = project or self._current_project
        session.metadata["project"] = resolved_project
        _edit_session(self, session, "branch", messages=session.messages, title=name, project=resolved_project)
        self._current_project = resolved_project
        base_state.set("current_project", resolved_project)
        self.backend.current_project = resolved_project
        if self.backend.tool_resources:
            try:
                self.backend.tool_resources.set_current_project(resolved_project)
            except Exception:
                pass
        # 🛡️ 同步标题栏项目显示（与 _load_history_session_from_popup 一致），
        # 否则恢复团队会话后 UI 仍显示旧项目名
        if hasattr(self, "_project_label"):
            self._project_label.setText(resolved_project)
        self._current_session_id = session.session_id
        self._store_window_model_for_session(session)

        try:
            self.backend.bind_ui_session(session.session_id, session)
            self._publish_session_bound(session.session_id)
        except Exception as exc:  # noqa: BLE001 - 绑定失败不拦分支会话
            logger.warning(f"[UnifiedSession] 分支会话绑定 UI 失败: {exc}")
        # 分支会话是普通会话：清团队投影并恢复用户权限/默认智能体（引擎已绑定）
        self._restore_normal_session_context()
        self._load_agent_list()

        # 清空聊天区域
        self._clear_chat_area()
        self.title_edit.setText(name)
        self.node_preview.clear_nodes()

        # 重置输入框高度
        if hasattr(self, "input_area"):
            self.input_area.setFixedHeight(72)
            self.input_area._initializing = False

        # 复用现有的会话显示逻辑
        self._display_current_session(prepared_history=display)

        # 分支创建即为一次变更，不能等到关窗才持久化。
        if session.messages:
            with write:
                self._commit_message_change()

        # 🆕 会话数据变更统一通知：分支创建新会话后历史面板 UI 需同步最新数据
        # （被分支的旧会话已 autosave 入库）+ 欢迎卡片失效 + 跨窗口广播
        self._notify_history_data_changed()

    def _refresh_cache_stats(self):
        """刷新缓存统计显示

        优先级：活 worker 实时数据（工具循环中每轮 usage 已记录）→ backend 缓存
        （worker 已清理）。⚠️ 不能倒过来：backend 里存的是上一轮对话的旧快照，
        worker 活着时优先读它会工具循环期间永远显示旧值（不及时 Bug）。
        """
        ring = self.__dict__.get("context_usage_ring")
        if not ring:
            return

        # 统计按会话隔离：取当前显示会话的 id，切会话后只读该会话的数据
        sid = ""
        sm = self.__dict__.get("session_manager")
        if sm is not None:
            try:
                session = sm.get_current_session()
            except Exception:
                session = None
            session_sid = getattr(session, "session_id", "") if session is not None else ""
            if isinstance(session_sid, str):
                sid = session_sid

        backend = self.__dict__.get("backend")
        stats_dict = None
        pending = live = False
        if sid and backend is not None:
            try:
                stats_dict = backend.worker_state(sid, details="cache")
            except Exception:
                stats_dict = None
            # 新 worker 的全零计数不是一次未命中；等真实首包时沿用同会话上一轮。
            pending = isinstance(stats_dict, dict) and not stats_dict.get("requests")
            live = isinstance(stats_dict, dict) and not pending
            if stats_dict is None or pending:
                try:
                    stats_dict = backend.get_last_cache_stats(sid)
                except Exception:
                    stats_dict = None
                if isinstance(stats_dict, dict) and stats_dict.get("requests", 0) == 0:
                    stats_dict = None

        if not isinstance(stats_dict, dict) or not stats_dict:
            # 无数据时也要归零：切到没有缓存记录的会话时，不能让上一个会话的水填/tooltip 残留
            try:
                ring.set_cache_stats()
            except Exception as e:
                logger.debug(f"[CacheStats] Failed to reset: {e}")
            return

        try:
            cost_savings = 0.0
            cost_with = stats_dict.get("cost_usd", 0.0)
            cost_without = stats_dict.get("cost_without_cache_usd", 0.0)
            if cost_without > 0:
                cost_savings = cost_without - cost_with

            hit_rate = stats_dict.get("hit_rate", 0.0)
            per_request_hit_rate = stats_dict.get("per_request_hit_rate", 0.0)
            total_input_hit_rate = stats_dict.get("total_input_hit_rate", 0.0)
            read_tokens = stats_dict.get("cache_read_tokens", 0)
            write_tokens = stats_dict.get("cache_creation_5m_tokens", 0) + stats_dict.get("cache_creation_1h_tokens", 0)
            cache_hits = stats_dict.get("cache_hits", 0)
            cache_misses = stats_dict.get("cache_misses", 0)

            # 每次 UI 刷新都会打一条，面板本身已展示同样的数字，降到 TRACE。
            logger.trace(
                f"[CacheStats] hit_rate={hit_rate:.1%}"
                f" per_req={per_request_hit_rate:.1%}"
                f" total_input={total_input_hit_rate:.1%}"
                f" read={read_tokens} write={write_tokens}"
                f" hits={cache_hits} misses={cache_misses}"
                f" saved=${cost_savings:.4f}"
            )

            ring.set_cache_stats(
                hit_rate=hit_rate,
                read_tokens=read_tokens,
                write_tokens=write_tokens,
                cost_savings=cost_savings,
                per_request_hit_rate=per_request_hit_rate,
                total_input_hit_rate=total_input_hit_rate,
                cache_hits=cache_hits,
                cache_misses=cache_misses,
                cache_unknown=stats_dict.get("cache_unknown", 0),
                requests=stats_dict.get("requests", 0),
                session_id=sid,
                pending=pending,
                live=live,
            )
        except Exception as e:
            logger.debug(f"[CacheStats] Failed to refresh: {e}")

    def setup_ui(self):
        Colors.refresh()
        # 注册自身为 ThemeManager 的刷新目标，热重载时自动级联
        theme_manager.register_refresh_target(self)
        # 动态更新主题选项
        base_configuration.update_theme_options()
        # T5-2R：插件全量加载已移出首帧（首帧后 _init_ui_plugins_deferred 统一执行：
        # 加载 + 命令重注册 + 浮动卡 handler + 输入区按钮 + 共享 Launcher 刷新补挂）。
        # setup_ui 期间 compose 仅消费系统模块（_register_system_ui_modules 注册），
        # 侧边栏/顶部 tab 的插件项由补挂的 _update_shared_launcher 延迟刷新。
        # 已知边界：①插件欢迎卡首启不生效（构建期读取+按窗口缓存，切会话/软刷新恢复）；
        # ②用户自定义插件若走 register_ui_module override 协议，延迟后 override 失效
        # （compose 一次性），项目自带插件不受影响。
        # Phase F：注册 5 个系统 UI 模块（瘦版占位）
        _register_system_ui_modules()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)

        # 创建卡片容器
        self._top_card_container = TopCardContainer()
        self._bottom_card_container = BottomCardContainer()
        # L1 输入补全容器（命令卡/文件提及卡）：由本窗口持有，装配点在
        # setup_ui 末尾与 _bottom_input_container 相邻，保证"补全浮层紧贴输入框上方"
        # 在 chat_area 默认实现与插件 override 两条路径下都成立。
        self._completion_container = CompletionCardContainer()

        # ── 对话框背景完全透明 ──
        # 不再为 OpenAIChatToolWindow 叠加独立背景层（palette window_bg +
        # setAutoFillBackground），由外层容器兜底：Tab 内嵌时由
        # TabManagerWindow 的 #chatFrame 半透明背景（+全局背景图）透出；
        # 独立弹窗时由承载者背景垫底。保留 _window_bg_color 字段兼容旧引用。
        colors = theme_manager.get_current_colors()
        window_bg = colors.get("window_bg", "rgba(102, 198, 255, 0.04)")
        self.setAutoFillBackground(False)

        # 字体样式
        self.setStyleSheet("")

        # ── 会话栏装配（Phase F：已迁移到 TitleBarModule，由 compose 驱动）──
        from .ui_plugin_registry import UIPluginRegistry
        from .widgets.ui_composition import compose

        compose(host=self, module_ids=["title_bar"], root_layout_factory=lambda h: None)

        # 默认使用右侧提问刻度。旧时间线被显式显示时再生成节点。
        self.node_preview = ConversationNodePreview(self)
        self.node_preview.nodeClicked.connect(self._on_node_preview_clicked)
        self.node_preview.refreshRequested.connect(self._update_node_preview)
        self.node_preview.setVisible(False)

        # 监听服务商配置变更，确保多窗口同步（全局监听，需尽早连接）
        self._reg_sig(self.cfg.llm_saved_providers.valueChanged, self._on_providers_config_changed)
        # 监听模型级参数/能力声明变更（LLM.ModelOverrides）：上下文长度、声明_* 六键、
        # 温度等模型级参数都写在这张表里——不监听会让其他标签页的圆环、参数卡停在
        # 旧值（2026-11-16 用户实测「改完上下文要新建标签页才刷新」）。
        self._reg_sig(self.cfg.llm_model_overrides.valueChanged, self._on_model_overrides_changed)

        # 云同步完成后刷新服务商配置，尚无选择的窗口可取得同步后的默认模型。
        # 不用 valueChanged 监听（llm_selected_model 全项目无监听器，且直接监听会破坏
        # 多窗口各自选择独立模型），改为同步服务在配置全部写回内存后一次性通知。
        # ★ 关键：PyQt 不会自动断开 singleton → window 的跨对象连接（widget 销毁
        # 只断开 parent-owned 信号），必须用 _reg_sig 跟踪并在 destroyed 时清理。
        try:
            from .dependencies import sync

            self._reg_sig(
                sync().settingsRestored,
                self._apply_synced_model_selection,
            )
            self._reg_sig(sync().syncDone, self._on_cloud_sync_done)
            # 启动恢复：设置大卡懒构建（3500ms 预热已移除），云同步不能等
            # 用户打开设置卡片；延迟 1.5s 后台取 token 后自动 enable
            _sync_svc = sync()
            QTimer.singleShot(1500, _sync_svc.resume_if_bound)
        except Exception:
            pass

        # ── 全局卡片（settings/provider/hook/mcp）已迁移到 Tab 窗口层 ──
        # 实例由 GlobalCardController 持有，本类通过下方只读 property 兼容旧读取点
        # （透明度调节、主题刷新、字体缩放等仍按旧属性名访问）

        # 子智能体运行区已迁入 system-subagent 插件（消息卡内嵌面板槽位）：
        # 本窗口不再持有浮动运行卡，面板由插件桥接层按窗口绑定 manager 后投影。

        # 多窗口隔离的 function 命令处理器（每个窗口独立，不被新窗口覆盖）。
        # 内置 7 项已上提类级 _BUILTIN_COMMAND_HANDLER_NAMES，实例 dict 只存动态注册
        # （系统卡片 toggle 方法、UI 插件命令等）。
        self._function_command_handlers: Dict[str, Callable] = {}

        # ── 对话区装配（Phase F：已迁移到 ChatAreaModule，由 compose 驱动）──
        from .widgets.modules.chat_area_module import (
            ChatAreaModule,
            ChatMessageLayout,
            install_chat_scrolling,
            overlay_session_bar,
        )
        from .widgets.ui_composition import mount

        chat_area_module = UIPluginRegistry.get_instance().get_ui_module("chat_area")
        if isinstance(chat_area_module, ChatAreaModule) and not _is_plugin_override("chat_area"):
            # 系统默认实现：调用 ChatAreaModule.build
            mount(self, chat_area_module)
        else:
            # 插件 override：让插件模块接管；保留 _top/_bottom_card_container 的 layout 位置
            # （但实际插件模块会自行 addWidget；这里仅在插件没接管时才走兜底）
            if chat_area_module is not None and not isinstance(chat_area_module, ChatAreaModule):
                mount(self, chat_area_module)
            else:
                # 兜底：原 setup_ui 装配代码（保持向后兼容）
                layout.addWidget(self._top_card_container)
                from PyQt5.QtGui import QKeySequence
                from PyQt5.QtWidgets import QShortcut

                self._message_search_bar = None
                self.chat_scroll_area = SingleDirectionScrollArea(self)
                # 与 ChatAreaModule 同口径：1px 下限，宽度随视口收缩
                self.chat_scroll_area.setMinimumSize(1, 1)
                self.chat_scroll_area.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
                self.chat_scroll_area.setStyleSheet(CHAT_SCROLL_STYLE)
                self.chat_scroll_area.setWidgetResizable(True)
                self.chat_scroll_area.setViewportMargins(2, 0, 10, 2)
                self.chat_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

                self.chat_container = QWidget()
                self.chat_container.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                self.chat_container.setMinimumWidth(1)
                self.chat_container.setStyleSheet("background: transparent;")
                self.chat_container.setAcceptDrops(True)
                self.chat_container.installEventFilter(self)
                self.chat_layout = ChatMessageLayout(self.chat_container, self.chat_scroll_area)
                self.chat_layout.setContentsMargins(6, 8, 6, 6)
                self.chat_layout.setSpacing(8)
                self.chat_layout.setAlignment(Qt.AlignBottom)
                self.chat_scroll_area.setWidget(self.chat_container)
                install_chat_scrolling(self.chat_scroll_area)
                # [PERF #I2] 与 chat_area_module 同口径：纯色主题刷等价实底启用 blit
                from .widgets.modules.chat_area_module import apply_chat_surface_opaque

                apply_chat_surface_opaque(self)

                # 连接滚动事件，触发虚拟滚动回收
                scroll_bar = self.chat_scroll_area.verticalScrollBar()
                scroll_bar.valueChanged.connect(self._on_chat_scrolled)

                layout.addWidget(self.chat_scroll_area, 1)
                # 下方卡片容器
                layout.addWidget(self._bottom_card_container)
                overlay_session_bar(self)
                self._message_search_shortcut = QShortcut(QKeySequence.StandardKey.Find, self)
                self._message_search_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
                self._message_search_shortcut.activated.connect(self._toggle_message_search)

                # [P1 步骤6] chat_scroll_area 就绪后接 rangeChanged 事件驱动贴底
                self._wire_scroll_range_changed()

        self._question_edge = QuestionEdgeNavigator(self.chat_scroll_area.viewport(), self.chat_scroll_area)
        self._question_edge.questionClicked.connect(self._jump_to_history_question)
        self._question_edge.refreshRequested.connect(self._update_history_questions_badge, Qt.QueuedConnection)

        # ── 六张系统卡片框架懒创建（Phase F：已迁移到 SystemCardsModule，由 compose 驱动）──
        from .ui_plugin_registry import UIPluginRegistry
        from .widgets.modules.system_cards_module import SystemCardsModule

        system_cards_module = UIPluginRegistry.get_instance().get_ui_module("system_cards")
        # 统一由胜出模块 build 完成契约属性初始化（系统默认 / 插件 override 同一路径）。
        # 关键修复：override 模块可能是 SystemCardsModule 子类（如 demo-override-system-cards
        # 的 DemoSystemCardsModule），其 build 会调 super().build 初始化 _model_selector_card
        # 等契约属性。原 isinstance + _is_plugin_override 双判据在「子类 override」场景下两分支
        # 均跳过 build，导致契约属性永不初始化，点击模型按钮时 _ensure_model_selector_card
        # 触发 AttributeError: '...' object has no attribute '_model_selector_card'。
        #
        # 🛡️ 兜底（2026-08-23 bug fix）：get_ui_module / build 任一抛异常 → 窗口契约属性
        # 全部缺失 → 后续 _notify_history_data_changed 访问 self._history_card 等抛
        # AttributeError → 新建会话中断 → 欢迎卡片不再渲染（重建链路同步失败）。
        # 此处捕获后回退到 SystemCardsModule.build(self) 直接设置契约属性，确保
        # _ensure_xxx_card 兜底链永远能拿到占位 None（即使 build 内容渲染失败）。
        if system_cards_module is not None:
            try:
                mount(self, system_cards_module)
            except Exception as e:
                logger.warning(f"[MainWidget] system_cards build 失败，回退 SystemCardsModule 默认契约: {e}")
                try:
                    mount(self, SystemCardsModule())
                except Exception as e2:
                    logger.error(f"[MainWidget] system_cards 兜底 build 也失败，契约属性将缺失: {e2}")

        # ===== 内置命令先注册（UI 插件命令依赖 CommandManager） =====
        # [PERF] 延迟 100ms 到首帧之后注册，节省 ~200ms 关键路径时间。
        # 为什么是 100ms 而非 singleShot(0)：Qt QTimer 按到期时间排序，
        # singleShot(0) 到期时间 ≈ 创建时间，早于 main.py 中 _show_popup 的
        # singleShot(0)（创建更晚），导致 BuiltinCommands 仍在窗口显示前执行。
        # 100ms 延迟确保到期时间晚于所有 singleShot(0)，在窗口第一次绘制后注册。
        # ⚠️ 2026-09-04 修复：f3da81c0 抽 SystemCardsModule 时误删本调用且未迁移，
        # 此后 register_all_commands / _register_command_shortcuts 启动期零调用——
        # 命令表仅剩 UI 卡片命令（无 shortcut），全部命令快捷键失效且不自愈，
        # 只能靠插件热重载事件偶然补救（症状：干净启动后快捷键全灭）。
        # 批4 N10：迁移至队列（idle 100ms；N12 双注册中 module 侧已物理删除）
        self._deferred_queue.register(
            "init_builtin_commands",
            lambda: self._safe_timer_call(self._init_builtin_commands),
            priority="idle",
            delay_ms=100,
        )

        # ===== UI 插件系统集成（轻量：仅注册 registry 上下文） =====
        # 性能优化：插件加载 + 命令注册 + 浮动卡片处理器注册延迟到首帧后，
        # 让窗口外壳尽快出现，压缩首次启动感知耗时
        try:
            from .ui_plugin_registry import UIPluginRegistry

            ui_registry = UIPluginRegistry.get_instance()
            ui_registry.set_main_widget(self)
            # 设置上下文提供者：UI 插件首次显示时通过 set_context() 获取当前项目信息
            ui_registry.set_context_provider(self._build_ui_context, self._window_id)
            # 批4 N11：迁移至队列（idle 0ms）
            self._deferred_queue.register(
                "init_ui_plugins_deferred",
                lambda: self._safe_timer_call(self._init_ui_plugins_deferred),
                priority="idle",
                delay_ms=0,
            )
        except Exception as e:
            logger.error(f"[MainWidget] UI plugin registry init failed: {e}")

        self.chat_scroll_area.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)
        # away 置位依赖真实输入证据：插件 override chat_area 时不保证调用
        # `_wire_scroll_range_changed`，这里在通用路径上兜一层（幂等）。
        self._wire_user_scroll_input()

        # ── 底部输入区域（Phase F 模块化：装配代码已迁 plugins/qt_frontend/widgets/modules/input_card_module.py）──
        from .widgets.ui_composition import compose

        compose(host=self, module_ids=["input_card"], root_layout_factory=lambda h: None)
        # 输入框草稿按会话隔离：每次文本变更同步记入当前会话的草稿缓存
        if getattr(self, "input_area", None) is not None:
            # QTextEdit 的视口会先于输入卡收到拖放。仅接管本地文件，正文仍走原生编辑器。
            if isinstance(self.input_area, QAbstractScrollArea):
                self.input_area.installEventFilter(self)
                self.input_area.viewport().installEventFilter(self)
            self.input_area.draftTextChanged.connect(self._on_input_draft_text_changed)
            if hasattr(self.input_area, "historyPositionChanged"):
                self.input_area.historyPositionChanged.connect(self._on_input_history_position)

        # ── 底部工具栏（Phase F 模块化：装配代码已迁 plugins/qt_frontend/widgets/modules/bottom_toolbar_module.py）──
        from .widgets.ui_composition import compose

        compose(host=self, module_ids=["bottom_toolbar"], root_layout_factory=lambda h: None)

        # L1 输入补全层：夹在 BOTTOM 卡容器与输入区之间 —— 补全浮层始终紧贴输入框，
        # 状态卡（子智能体/排队/撤销）在其上方堆叠。放在此处（而非 chat_area 模块内）
        # 是为了让插件 override chat_area 时该层同样存在。
        layout.addWidget(self._completion_container)
        # 横向布局平分输入区达到首页宽度上限后剩余的空间，窄窗仍可自由缩小。
        composer_row = QHBoxLayout()
        composer_row.addWidget(self._bottom_input_container)
        layout.addLayout(composer_row)
        from .widgets.project_tray import ComposerTray, ProjectTray
        from .widgets.welcome_footer import WelcomeFooter

        self._welcome_footer = WelcomeFooter(self, self._bottom_input_container)
        layout.addWidget(self._welcome_footer)

        self._project_tray = ProjectTray(
            self._current_project,
            lambda: self.history_manager.get_projects(),
            self._bottom_input_container,
            host=self,
        )
        self._project_tray.projectSelected.connect(self._select_welcome_project)
        self._project_tray.temporarySelected.connect(self._select_welcome_temporary)
        # 等输入框处理完回车、浮层关闭后再进入模态循环，避免销毁仍在处理按键的控件。
        self._project_tray.createRequested.connect(self._on_project_open_folder_btn, Qt.QueuedConnection)
        self._project_tray.createNamedRequested.connect(self._create_project_from_search, Qt.QueuedConnection)
        self._composer_tray = ComposerTray(
            self._bottom_input_layout,
            self._input_card_wrapper,
            (self._queue_message_card, self._undo_delete_card, self._project_tray),
        )
        # 仅接管内置布局。自定义模块可以继续自行安排视口和输入区。
        if not any(_is_plugin_override(key) for key in ("chat_area", "title_bar", "input_card", "bottom_toolbar")):
            self._chat_viewport = ChatViewport(self)
        self._set_welcome_layout(True)

    def _position_bottom_toolbar(self):
        """工具栏覆盖输入容器预留的底部条带，在首页和正式会话中共用同一个锚点。"""
        if not hasattr(self, "_bottom_toolbar_strip"):
            return
        container = self._bottom_input_container
        # 原布局和新布局都让同一组原生控件共用坐标系。移交期间不能向已经脱离的祖先 mapTo。
        parent = container.parentWidget()
        if parent is None or parent.window() is not self.window():
            return
        send_btn = getattr(getattr(self, "input_area", None), "send_btn", None)
        if self._bottom_toolbar_strip.parentWidget() is not parent:
            previous = self._bottom_toolbar_strip.parentWidget()
            for item in (self._bottom_toolbar_strip, send_btn, getattr(self, "_input_glow_underlay", None)):
                if item is not None and item.parentWidget() is previous:
                    hidden = item.isHidden()
                    item.setParent(parent)
                    item.setVisible(not hidden)
                    item.raise_()
        if not container.property("drifoxMovable"):
            container.setProperty("drifoxMovable", True)
        slot = container.geometry().marginsRemoved(container.layout().contentsMargins())
        toolbar_h = self._bottom_toolbar_strip.height()
        toolbar_x = slot.x()
        toolbar_y = max(0, slot.bottom() + 1 - toolbar_h)
        toolbar_w = max(0, slot.width())
        self._bottom_toolbar_strip.setGeometry(toolbar_x, toolbar_y, toolbar_w, toolbar_h)
        # 发送按钮横跨条带和输入区。按共同父控件坐标同步，避免被条带裁剪。
        if send_btn is not None and send_btn.parentWidget() is parent:
            send_btn.move(toolbar_x + toolbar_w - 10 - send_btn.width(), toolbar_y + toolbar_h - 6 - send_btn.height())
        # 工具栏位置 / 大小变了 → 胶囊光晕底层也需要同步
        self._position_input_glow_underlay()

    def _position_input_glow_underlay(self):
        """同步光晕底层的几何到当前输入卡 + 工具栏组合的胶囊轮廓。

        胶囊 = 输入卡 wrapper 的 顶部 ─→ 工具栏条 的 底部，宽度同两者一致。
        underlay 自身比胶囊四周再大出 ``margin`` px，给柔光留出绘制空间，
        否则 paintEvent 里画的 expansion 会被 underlay 自己的边界裁掉。
        """
        if not hasattr(self, "_input_glow_underlay"):
            return
        if not hasattr(self, "_input_card_wrapper") or not hasattr(self, "_bottom_toolbar_strip"):
            return
        wrapper = self._input_card_wrapper
        toolbar = self._bottom_toolbar_strip
        if wrapper.width() <= 0 or toolbar.width() <= 0:
            return

        # Qt5 的 mapTo 要求目标仍是祖先，否则会在 C++ 内崩溃，Python 异常无法拦截。
        parent = toolbar.parentWidget()
        if parent is None or not parent.isAncestorOf(wrapper) or self._input_glow_underlay.parentWidget() is not parent:
            return
        try:
            wrapper_top_left = wrapper.mapTo(parent, wrapper.rect().topLeft())
        except Exception:
            return
        wrapper_top = wrapper_top_left.y()
        toolbar_geo = toolbar.geometry()
        toolbar_bottom = toolbar_geo.bottom() + 1  # geometry().bottom() 是含端点的最后像素
        if isinstance(toolbar, ComposerSurface):
            toolbar.set_upper_height(toolbar_geo.top() - wrapper_top)

        pill_left = wrapper_top_left.x()
        pill_top = wrapper_top
        pill_width = wrapper.width()
        pill_height = max(0, toolbar_bottom - pill_top)
        if pill_width <= 0 or pill_height <= 0:
            return

        # 给光晕留 margin（要 >= 最大 blur，避免被 underlay 自己的矩形边界裁掉）
        margin = 12
        underlay_x = pill_left - margin
        underlay_y = pill_top - margin
        underlay_w = pill_width + 2 * margin
        underlay_h = pill_height + 2 * margin
        self._input_glow_underlay.setGeometry(underlay_x, underlay_y, underlay_w, underlay_h)
        # 胶囊在 underlay 局部坐标中的位置
        self._input_glow_underlay.set_pill_geometry(margin, margin, pill_width, pill_height)
    # ========== 内置命令初始化 ==========

    def _apply_bottom_input_stack_style(self, focused: bool | None = None):
        """输入卡与固定工具栏共用实色表面，折叠时工具栏独立显示。"""
        if focused is not None:
            self._input_card_focused = focused
        if not hasattr(self, "_input_card") or not hasattr(self, "_bottom_toolbar_strip"):
            return

        Colors.refresh()
        collapsed = bool(getattr(self, "_input_area_collapsed", False))
        focused = bool(getattr(self, "_input_card_focused", False)) and not collapsed

        # 浅色取输入渐变的亮端，深色取暗色主题的底端。两段均使用实色，避免接缝。
        light = theme_manager.is_light_theme()
        if light:
            surface = Colors.INPUT_FOCUS_BG_START if focused else Colors.INPUT_BG_START
        else:
            surface = Colors.INPUT_FOCUS_BG_END if focused else Colors.INPUT_BG_END
        input_bg = qcolor_from_token(surface).name()
        border = opaque_surface_color(Colors.INPUT_BORDER, 155 if light else 220, input_bg).name()
        input_border = opaque_surface_color(Colors.INPUT_FOCUS_BORDER, 160, border).name() if focused else border
        radius = InputGlowUnderlay.DEFAULT_RADIUS

        # 只对聚焦和失焦过渡。切主题、折叠和首次显示直接采用最终颜色。
        key = (input_bg, input_border, collapsed, focused)
        previous = self.__dict__.get("_bottom_input_stack_qss_key")
        self._bottom_input_stack_qss_key = key
        if isinstance(self._input_card, ComposerSurface) and isinstance(self._bottom_toolbar_strip, ComposerSurface):
            if key != previous:
                animate = previous is not None and previous[2] == collapsed and previous[3] != focused
                for part in (self._input_card, self._bottom_toolbar_strip):
                    part.set_surface(input_bg, input_border, radius, animate=animate)
        elif key != previous:
            # 兼容通过 UI 模块替换输入卡或工具栏的插件。

            self._input_card.setStyleSheet(f"""
                QWidget#_input_card {{
                    background: {input_bg};
                    border: 1px solid {input_border};
                    border-bottom: none;
                    border-top-left-radius: {radius}px;
                    border-top-right-radius: {radius}px;
                }}
            """)

            toolbar_top_radius = radius if collapsed else 0
            strip_border_top = f"1px solid {input_border}" if collapsed else "none"
            self._bottom_toolbar_strip.setStyleSheet(f"""
                QWidget#bottomToolbarStrip {{
                    background: {input_bg};
                    border: 1px solid {input_border};
                    border-top: {strip_border_top};
                    border-top-left-radius: {toolbar_top_radius}px;
                    border-top-right-radius: {toolbar_top_radius}px;
                    border-bottom-left-radius: {radius}px;
                    border-bottom-right-radius: {radius}px;
                }}
            """)

        if hasattr(self, "_input_glow_underlay"):
            self._input_glow_underlay.set_color(
                qcolor_from_token(Colors.INPUT_FOCUS_BORDER), dark=not light, surface=input_bg
            )
            # 保留主题预设之间的强弱差异，彩色焦点环最多向外扩展 4px。
            alpha = Colors.INPUT_GLOW_AMBIENT_ALPHA if focused else Colors.INPUT_GLOW_UNFOCUSED_AMBIENT_ALPHA
            blur = Colors.INPUT_GLOW_AMBIENT_BLUR if focused else Colors.INPUT_GLOW_UNFOCUSED_AMBIENT_BLUR
            self._input_glow_underlay.animate_glow_to(
                primary_alpha=0,
                primary_blur=0,
                ambient_alpha=min(42, round(alpha * 0.65)),
                ambient_blur=min(4, round(blur / 6)),
                duration=Animations.HOVER_MS,
            )
            self._position_input_glow_underlay()
        # 工具栏阴影已不再挂载（原因见 bottom_toolbar_module：其 blur 四周对称扩散，
        # 会向上渗透进 _input_card 底部形成接缝暗带），故此处无需再按焦点态切换参数。

    def _init_builtin_commands(self):
        """注册并初始化所有内置命令"""

        builtin_commands.register_all_commands()
        self._register_system_card_commands()
        self._register_command_shortcuts()
        # ⚠️ register_all_commands() 清空并重建了所有命令定义，
        # 各插件命令的参数描述由插件在注册时自行回填（/subagents 在 system-subagent 内）。

        # ── 全局热键同步 ──
        # TrayManager.__init__() 在命令加载前已调用 _setup_global_hotkey()，
        # 当时 CommandManager 为空，回退读取了系统默认快捷键，未感知 user-custom 的自定义覆盖。
        # 此处重新同步，与 reload_all_commands / _on_plugin_hot_reload 保持一致。
        try:
            from .tray_manager import TrayManager

            tray = TrayManager.get_instance()
            tray._setup_global_hotkey()
        except Exception:
            pass

    def _register_system_card_commands(self):
        """为顶层系统设置卡片注册 FUNCTION 命令，使其出现在快捷键管理中

        这些卡片原本只能通过按钮打开，注册为命令后：
        - 用户可以在快捷键管理器中为它们分配全局快捷键
        - 也可以通过 /settings、/history 等斜杠命令打开
        """
        from .dependencies import engine_commands, command_parser

        cmd_mgr = engine_commands()

        # card_id → (中文描述, 实际 toggle 方法引用)
        # 直接用 toggle 方法而非裸 toggle_card，确保命令路径与按钮路径行为一致
        # （按钮路径的 toggle 方法会同时刷新卡片数据——如 history 刷新列表、
        #   model_selector 加载模型数据、project_selector 加载项目列表等）
        _SYSTEM_CARD_COMMANDS = {
            "settings": ("打开设置面板", self._toggle_settings_card),
            "history": ("打开对话历史", self._open_workbench_history),
            "diff": ("审阅当前会话修改的文件", self._open_diff_viewer),
            "model_selector": ("选择模型", self._toggle_model_selector_card),
            "tool_control": ("打开工具控制面板", self._toggle_tool_control_card),
            "project_selector": ("选择项目", self._open_project_selector_panel),
            "share": ("分享对话", self._on_share_clicked),
        }

        for card_id, (description, toggle_method) in _SYSTEM_CARD_COMMANDS.items():
            # 注册 handler：忽略 args 参数，直接调用 toggle 方法
            self._function_command_handlers[card_id] = lambda _args, m=toggle_method: m()
            if cmd_mgr.has_command(card_id):
                continue
            cmd_mgr.register(
                name=card_id,
                command_type=command_parser.CommandType.FUNCTION,
                description=description,
                argument_hint="",
                source="",
            )

    def _open_workbench_history(self):
        """快捷键/命令入口：打开会话历史（对话区左侧停靠区常驻浮动卡）

        历史会话已从右侧工作台页签迁为左侧 ``card_id="history-manager"``
        浮动卡，故直接复用 ``TabManagerWindow.open_workbench_history``
        （入口内部的定位目标已切到浮动卡显示通道）。
        """
        tm = TabManagerWindow.get_instance()
        if tm is not None:
            tm.open_workbench_history()

    def _toggle_message_search(self):
        """切换消息列表内搜索条，Ctrl+F 重复按下时保留当前查询。"""
        bar = getattr(self, "_message_search_bar", None)
        if bar is None:
            # 仅内置聊天区声明此槽位，第三方覆盖布局仍可自管搜索。
            if "_message_search_bar" not in self.__dict__:
                return
            from .widgets.modules.chat_area_module import create_message_search_bar

            bar = create_message_search_bar(self)
        # 独立 Tool 窗口先就位再显示，避免首帧在默认位置闪现。
        self._position_message_search_bar()
        if bar.isVisible():
            bar.input.setFocus()
            bar.input.selectAll()
        else:
            bar.show_search(getattr(self, "_message_search_query", ""))
        bar.raise_()

    def _position_message_search_bar(self):
        bar = getattr(self, "_message_search_bar", None)
        area = getattr(self, "chat_scroll_area", None)
        if bar is None or area is None:
            return
        top = getattr(self.__dict__.get("_chat_viewport"), "top", 0)
        point = area.mapToGlobal(QPoint(10, top + 6))
        bar.setGeometry(point.x(), point.y(), max(180, area.width() - 20), 42)

    def _close_message_search(self):
        bar = getattr(self, "_message_search_bar", None)
        if bar is not None:
            bar.reset_search()
        if (view := self.__dict__.get("_chat_viewport")) is not None:
            view.set_search_gap(0)
        elif (margins := self.__dict__.pop("_message_search_margins", None)) is not None:
            self.chat_layout.setContentsMargins(margins)
        self._message_search_query = ""
        self._message_search_hits = []
        self._message_search_hit_index = -1
        self._message_search_active_card = None
        self._apply_message_search_highlight("")

    def _on_message_search_query(self, query: str):
        from .widgets.message_search import MessageSearchIndex

        query = str(query or "").strip()
        self._message_search_query = query
        self._message_search_hits = []
        self._message_search_hit_index = -1
        self._message_search_active_card = None
        bar = getattr(self, "_message_search_bar", None)
        if not query:
            if bar is not None:
                bar.result_label.clear()
            self._apply_message_search_highlight("")
            return

        def search():
            if getattr(self, "_history_window_active", False):
                yield from self._load_all_history_for_search()
            batches = getattr(self, "_message_batch", [])
            hits = MessageSearchIndex(query)
            for progress in hits.scan(batches):
                yield progress
                if batches is not self._message_batch:
                    return
            self._message_search_hits = hits.results()
            if bar is not None:
                bar.set_result_count(len(hits))
            if hits:
                # 查询期间的连按共用一次定位，负下标从末尾回绕。
                initial = getattr(bar, "initial_match", None) or 0
                self._message_search_hit_index = (initial - 1) % len(hits)
                self._navigate_message_search(1)
            self._apply_message_search_highlight(query)

        if bar is not None and callable(getattr(bar, "run_search", None)):
            bar.run_search(search())
        else:
            for _ in search():
                pass

    def _load_all_history_for_search(self):
        """每读取一个历史窗口就让出事件循环。游标未向前推进时停止。"""
        if not getattr(self, "_history_window_active", False):
            return
        while self._history_has_more_before:
            start = self._history_loaded_start
            self._load_more_history_window()
            if self._history_loaded_start >= start:
                break
            yield True

    def _apply_message_search_highlight(self, query: str, *, scroll: bool = False):
        for cards in getattr(self, "_batch_cards", ()) or ():
            for card in cards or ():
                # 定位本身已高亮目标卡，重复投递会作废尚未落地的 JS 定位回调。
                if query and card is self._message_search_active_card:
                    continue
                try:
                    card.apply_search_highlight(query, scroll=scroll)
                except (AttributeError, RuntimeError):
                    continue

    def _navigate_message_search(self, direction: int = 1):
        hits = getattr(self, "_message_search_hits", [])
        if not hits:
            return
        current = self._message_search_hit_index
        if current == -1 and direction < 0:
            current = 0
        self._message_search_hit_index = (current + (1 if direction >= 0 else -1)) % len(hits)
        batch_index, message_index, occurrence = hits[self._message_search_hit_index]
        bar = getattr(self, "_message_search_bar", None)
        if bar is not None:
            bar.set_result_count(len(hits), self._message_search_hit_index + 1)
        if batch_index >= len(self._batch_cards) or batch_index >= len(self._message_batch):
            return
        batch = self._message_batch[batch_index]
        if message_index >= len(batch):
            return
        role = "user" if batch[message_index].get("role") == "user" else "assistant"
        if self._batch_cards[batch_index] is None:
            self._restore_batch_ui(batch_index)
        cards = self._batch_cards[batch_index] or ()
        target = next((card for card in cards if card.role == role), None)
        if target is None:
            if role == "user":
                self._scroll_to_batch_index(batch_index)
            return
        query = self._message_search_query
        previous = getattr(self, "_message_search_active_card", None)
        if previous is not None and previous is not target:
            try:
                previous.apply_search_highlight(query)
            except RuntimeError:
                pass  # 已被虚拟滚动回收
        self._message_search_active_card = target
        # 第一条消息上方没有可滚动的空间，需给悬浮搜索栏留出位置，否则命中会被挡住。
        if batch_index == 0 and isinstance(target, MessageCard) and bar is not None and bar.isVisible():
            if (view := self.__dict__.get("_chat_viewport")) is not None:
                view.set_search_gap(bar.height() + 6)
            elif "_message_search_margins" not in self.__dict__:
                margins = self._message_search_margins = self.chat_layout.contentsMargins()
                self.chat_layout.setContentsMargins(
                    margins.left(), margins.top() + bar.height() + 6, margins.right(), margins.bottom()
                )
        # 回复已经露出时保留当前视口，等正文返回位置再决定是否滚动。
        # 同一卡片连续定位也不必重新挂载跳转定时器。
        if role == "user" or target is not self.__dict__.get("_jump_reading_card"):
            offset = getattr(self.__dict__.get("_chat_viewport"), "top", 0) + 60
            if role == "assistant" and isinstance(target, MessageCard) and target.isVisible():
                top, bottom = reading_bounds(self)
                current = target.y() - self.chat_scroll_area.verticalScrollBar().value()
                if top + 54 - target.height() < current < bottom:
                    offset = current
            self._start_question_card_jump(target, offset=offset)
        target.ensure_rendered()
        hit_message = batch[message_index]
        tool_call_id = None
        tool_text = ""
        if hit_message.get("role") == "tool":
            from .widgets.message_search import searchable_message_text

            tool_text = searchable_message_text(hit_message)
            # 旧会话可能没有调用 ID，按本条回复里的工具顺序定位。
            tool_call_id = hit_message.get("tool_call_id") or sum(
                message.get("role") == "tool" for message in batch[:message_index]
            )
        target.apply_search_highlight(
            query,
            scroll=True,
            occurrence_index=occurrence,
            tool_call_id=tool_call_id,
            tool_text=tool_text,
            on_position=lambda y, jump_target=target: self._position_search_match(jump_target, y),
        )

    def _position_search_match(self, card, y):
        # 用户接管滚动后已解除跳转锚点，迟到的正文回调不能再抢回视口。
        if card is not self.__dict__.get("_message_search_active_card") or card is not self._jump_reading_card:
            return
        try:
            area = self.chat_scroll_area
            if card.viewer is None or not card.isAncestorOf(card.viewer):
                return
            offset = card.viewer.mapTo(card, QPoint()).y() + int(y)
            current = card.y() - area.verticalScrollBar().value()
            top, bottom = reading_bounds(self)
            margin = min(80, max(0, bottom - top) // 3)
            if top + margin <= current + offset <= bottom - margin:
                self._jump_reading_offset = current
                return
            # 后续落高和跳转复核也要沿用命中位置，否则下一帧会重新对齐卡片顶部。
            self._jump_reading_offset = top + margin - offset
            self._realign_history_question()
        except AttributeError, RuntimeError, TypeError, ValueError:
            pass

    def _clear_command_shortcuts(self):
        """清空本实例对命令快捷键的引用

        共享 QShortcut 自归属权修复起由窗口级缓存统一持有
        （_window_shortcut_cache，Qt 父对象为顶层窗口），生命周期跟随窗口，
        与单个 MainWidget 实例解耦；此处不再 deleteLater 共享对象。
        """
        if memory_governor._is_sip_deleted(self):
            return
        # 兼容修复前的旧实例字段：仅断开 Python 引用，不触碰窗口共享的 QShortcut
        self._command_shortcuts = []

    def _disconnect_command_shortcut_cleanup(self):
        """关闭路径兼容钩子（保留签名供 closeEvent 调用）。

        历史：_register_command_shortcuts 曾将 per-instance destroyed 钩子接到
        _clear_command_shortcuts，并在 C++ 析构后访问已删除对象抛 RuntimeError。
        归属权改窗口级后快捷键由 shortcut_parent.destroyed 钩子统一清理，
        本方法退化为尽力断开历史连接 + 清空自身残留引用，均无副作用可失败静默。
        """
        try:
            if getattr(self, "_cmd_shortcuts_destroy_connected", False):
                slot = getattr(self, "_cmd_shortcuts_destroy_slot", None)
                if slot is not None:
                    self.destroyed.disconnect(slot)
                else:
                    self.destroyed.disconnect()
                self._cmd_shortcuts_destroy_connected = False
        except (TypeError, RuntimeError):
            pass
        try:
            self._clear_command_shortcuts()
        except RuntimeError:
            pass

    def _init_ui_plugins_deferred(self):
        """延迟加载 UI 插件（首帧渲染后执行，避免阻塞窗口出现）"""
        try:
            from .ui_plugin_registry import UIPluginRegistry

            ui_registry = UIPluginRegistry.get_instance()
        except Exception as e:
            logger.error(f"[MainWidget] UI plugin registry 获取失败: {e}")
            return

        def _after_plugins_loaded():
            """插件全部装载完成后执行（装载可能跨多帧，见 _load_all_ui_plugins）"""
            try:
                # 标题栏 slot 补装：首窗 build 早于 UI 插件注册（首帧后延迟加载），
                # build 时 slot 查空 → 无分支标签；此处注册表已就绪，补装一次
                self._install_titlebar_widgets()
                # 托盘条目补挂：首窗 build 时区域尚无条目（插件延迟加载）
                tray = self.__dict__.get("_composer_tray")
                if tray is not None:
                    tray.mount_plugin_entries()
                # 确保 UI 插件命令在 CommandManager 中（覆盖 register_all_commands 的清理）
                ui_registry.re_register_all_commands()
                # 多窗口隔离：为每个 UI 插件浮动卡片注册当前窗口的实例级处理器
                for card_id, card_info in ui_registry.get_floating_cards().items():
                    if ":" in card_id:
                        cmd_name = card_id
                    elif card_info.plugin_name in ("system",) or card_id == card_info.plugin_name:
                        cmd_name = card_id
                    else:
                        cmd_name = f"{card_info.plugin_name}:{card_id}"
                    if cmd_name in self._function_command_handlers:
                        continue

                    def _make_handler(cid=card_id, mw=self):
                        return lambda args: ui_registry._show_floating_card(cid, main_widget=mw)

                    self._function_command_handlers[cmd_name] = _make_handler()
                # Phase D：插件加载完成后构建输入区插件按钮（首帧时注册表为空不渲染）
                try:
                    self._build_plugin_input_buttons()
                except Exception as e:
                    logger.error(f"[MainWidget] 输入区插件按钮初始化失败: {e}")

                # T5-2R: UI plugins load deferred; sidebar/titlebar built with empty
                # registry during setup_ui, refresh here (idempotent chain)
                try:
                    from .widgets.tab_manager_window import TabManagerWindow

                    _tm = TabManagerWindow.get_instance()
                    if _tm is not None:
                        _tm._update_shared_launcher()
                except Exception:
                    logger.exception("[UIPluginDeferred] Failed to refresh shared launcher")

                # 启动装载完成：收口 watcher 启动基线期（插件装载期自身写文件
                # 不再触发即时热重载；窗口内累积变更由合并兑底重载消费）
                try:
                    from .dependencies import ui_startup

                    ui_startup.finish_watcher_baseline()
                except Exception as e:
                    logger.debug(f"[MainWidget] watcher 基线期收口失败（不影响启动）: {e}")

                # 自动设置卡回放：PluginManager 扫描期只登记 schema（不能 import
                # UI 链，否则把 Qt 级联拖进 initialize 同步段），
                # 此处 UI 栈已就绪，统一注册（幂等；失败项留 pending 待下次）
                try:
                    from .dependencies import ui_startup

                    ui_startup.replay_config_cards()
                except Exception as e:
                    logger.warning(f"[MainWidget] 插件设置卡回放失败: {e}")

                # [修复 2026-09-14] UI 插件装载完成后按最终注册表强制刷新欢迎卡。
                # 背景：启动去抖合并渲染（_schedule_initial_welcome 600ms 尾触）
                # 可能发生在部分 welcome_tab 插件注册之前，而后续注册路径的
                # _refresh_welcome_cards 在缓存缺失（被历史变更广播/项目同步
                # invalidate pop）时走 skipped_no_cache 分支不再触发重渲染，
                # 导致欢迎卡上插件 tab 缺失。此处失效 + 重建一次保证最终一致。
                # [修复 2026-10-12] 加精确判据：仅在卡片 tab 集合与当前注册表
                # 不一致时才重建。新窗口场景（registry.list_loaded_plugins() 非空
                # → _load_all_ui_plugins 直接 on_done）卡片创建时读的就是完整注册
                # 表，无条件 invalidate+重建 = 每次新建对话页白付一次 QWebEngineView
                # 重建（100-500ms/窗口），实测单窗欢迎卡被重建 4-5 次。
                try:
                    if self._welcome_card_tabs_stale():
                        self._invalidate_welcome_card()
                        if getattr(self, "_displayed_session_id", None) is None:
                            self._show_initial_welcome()
                    else:
                        logger.debug(f"[MainWidget] 欢迎卡 tab 集合同步，跳过装载完成重建（wid={self._window_id}）")
                except Exception as e:
                    logger.warning(f"[MainWidget] 装载完成刷新欢迎卡失败: {e}")
            except Exception as e:
                logger.error(f"[MainWidget] UI plugin deferred init failed: {e}")

        # 加载所有已启用的 UI 插件（慢插件会让出事件循环，完成后回调继续）
        self._load_all_ui_plugins(on_done=_after_plugins_loaded)

    def _plugin_input_button_context(self, info):
        """工具栏左右键与命令入口使用同一份按插件裁剪的能力池。"""
        from .ui_plugin_registry import callback_context

        context = callback_context(info.plugin_name, self, {"button_id": info.button_id})
        if not context["session_id"]:
            context["session_id"] = getattr(self, "_current_session_id", "") or ""
        return context

    def _on_plugin_input_button_clicked(self, info):
        try:
            if info.on_click is not None:
                info.on_click(self._plugin_input_button_context(info))
        except Exception as e:
            logger.error(f"[MainWidget] 输入区插件按钮 {info.button_id} 回调失败：{e}")

    def _on_plugin_input_button_right_clicked(self, info):
        try:
            if getattr(info, "on_right_click", None) is not None:
                info.on_right_click(self._plugin_input_button_context(info))
        except Exception as e:
            logger.error(f"[MainWidget] 输入区插件按钮 {info.button_id} 右键回调失败：{e}")

    def _build_plugin_input_menu(self, menu) -> None:
        """向输入框右键菜单追加插件项（Phase E：target=input_area）

        context 约定：window_id / main_widget / selected_text
        """
        try:
            from .ui_plugin_registry import UIPluginRegistry

            actions = UIPluginRegistry.get_instance().get_context_actions("input_area")
        except Exception:
            return
        if not actions:
            return
        try:
            cursor = self.input_area.textCursor()
            selected_text = cursor.selectedText() if cursor.hasSelection() else ""
        except Exception:
            selected_text = ""
        context = {
            "window_id": getattr(self, "_window_id", None),
            "session_id": getattr(self, "_current_session_id", "") or "",
            "main_widget": self,
            "selected_text": selected_text,
        }
        first = True
        for info in actions:
            try:
                if info.enabled_func is not None and not info.enabled_func(context):
                    continue
                if first:
                    menu.addSeparator()
                    first = False
                if info.separator_before:
                    menu.addSeparator()
                act = menu.addAction(info.label)
                act.triggered.connect(lambda checked=False, a=info: a.action_func(context))
            except Exception as e:
                logger.error(f"[MainWidget] 输入框菜单项 {info.action_id} 失败: {e}")

    def _build_plugin_input_buttons(self):
        """重建输入区插件按钮（Phase D + E 扩展点，幂等）

        每次按当前注册表重新排布锚点。只有注册对象未变的按钮才可复用，
        同 ID 重新注册必须换掉旧图标和绑定的插件回调。

        Phase E：按 info.position 决定插入位置：
        - "start"        插入 capsule_layout 首位
        - "end"          默认：末尾追加
        - "before:<id>"  锚定到 objectName=<id> 的 widget 左侧
        - "after:<id>"   锚定到 objectName=<id> 的 widget 右侧
        锚点缺失（含已迁出的 memory/history/new_session）时追加到末尾。
        """
        if not hasattr(self, "_toolbar_capsule"):
            return
        try:
            from .ui_plugin_registry import UIPluginRegistry

            buttons = UIPluginRegistry.get_instance().get_input_buttons()
        except Exception:
            return
        capsule_layout = self._toolbar_capsule.layout()
        current = {info.button_id: info for info in buttons}
        reusable = {}
        for w in getattr(self, "_plugin_input_buttons", []):
            try:
                info = getattr(w, "_plugin_input_info", None)
                if (
                    capsule_layout is not None
                    and info is not None
                    and current.get(info.button_id) is info
                    and w.parentWidget() is self._toolbar_capsule
                ):
                    # 先摘掉所有插件锚点，避免插入时匹配到尚未排到的旧按钮。
                    capsule_layout.removeWidget(w)
                    reusable[info.button_id] = w
                else:
                    w.setParent(None)
                    w.deleteLater()
            except RuntimeError:
                pass
        self._plugin_input_buttons = []
        if not buttons or capsule_layout is None:
            return
        has_recipient = bool(getattr(self.__dict__.get("input_area"), "_team_recipient", ""))

        def _make_btn(info):
            if (btn := reusable.get(info.button_id)) is not None:
                btn.sync_plugin_caption(has_recipient)
                return btn
            btn = ComposerButton(self._toolbar_capsule)
            btn.setIcon(self._resolve_input_button_icon(info))
            btn.setToolTip(info.tooltip or info.button_id)
            btn.setAccessibleName(info.tooltip or info.button_id)
            btn.setObjectName(info.button_id)  # 供其他插件锚点匹配
            btn._plugin_input_info = info  # 供主题切换时刷新图标
            btn.sync_plugin_caption(has_recipient)
            btn.clicked.connect(lambda checked=False, i=info: self._on_plugin_input_button_clicked(i))
            if getattr(info, "on_right_click", None) is not None:
                from PyQt5.QtCore import Qt

                btn.setContextMenuPolicy(Qt.CustomContextMenu)
                btn.customContextMenuRequested.connect(
                    lambda pos, i=info: self._on_plugin_input_button_right_clicked(i)
                )
            return btn

        def _find_anchor_index(anchor_id: str) -> int:
            """按 objectName 匹配 capsule_layout 中已存在的 widget 索引"""
            for i in range(capsule_layout.count()):
                w = capsule_layout.itemAt(i).widget()
                if w is not None and w.objectName() == anchor_id:
                    return i
            return -1

        # 按 position 分组：start / end / anchored (before/after)
        start_buttons = [b for b in buttons if b.position == "start"]
        end_buttons = [b for b in buttons if b.position == "end"]
        anchored = [b for b in buttons if b.position not in ("start", "end")]

        # 1) start：插入 capsule_layout 首位（按 priority desc）
        for info in sorted(start_buttons, key=lambda b: -b.priority):
            try:
                btn = _make_btn(info)
                self._plugin_input_buttons.append(btn)
                capsule_layout.insertWidget(0, btn)
            except Exception as e:
                logger.warning(f"[MainWidget] 输入区插件按钮 {info.button_id} 构建失败：{e}")

        # 2) anchored：按 before/after 锚定到现有 widget
        for info in sorted(anchored, key=lambda b: -b.priority):
            try:
                btn = _make_btn(info)
                self._plugin_input_buttons.append(btn)
                rel, _, anchor_id = info.position.partition(":")
                idx = _find_anchor_index(anchor_id)
                if idx < 0:
                    capsule_layout.addWidget(btn)
                elif rel == "before":
                    capsule_layout.insertWidget(idx, btn)
                else:  # after
                    capsule_layout.insertWidget(idx + 1, btn)
            except Exception as e:
                logger.warning(f"[MainWidget] 输入区插件按钮 {info.button_id} 构建失败：{e}")

        # 3) end：末尾追加
        for info in sorted(end_buttons, key=lambda b: -b.priority):
            try:
                btn = _make_btn(info)
                self._plugin_input_buttons.append(btn)
                capsule_layout.addWidget(btn)
            except Exception as e:
                logger.warning(f"[MainWidget] 输入区插件按钮 {info.button_id} 构建失败：{e}")

    @staticmethod
    def _resolve_input_button_icon(info) -> "QIcon":
        """按当前主题解析插件输入按钮图标（浅色优先 icon_light_path，回退 icon_path）"""
        from PyQt5.QtGui import QIcon

        try:
            is_light = theme_manager.is_light_theme()
        except Exception:
            is_light = False
        if is_light and info.icon_light_path:
            icon = QIcon(str(info.icon_light_path))
            if not icon.isNull():
                return icon
        icon = QIcon(str(info.icon_path)) if info.icon_path else QIcon()
        return icon

    def _refresh_plugin_input_button_icons(self):
        """主题切换时刷新输入区插件按钮图标（不重建按钮，保留控件引用）"""
        for w in getattr(self, "_plugin_input_buttons", []):
            info = getattr(w, "_plugin_input_info", None)
            if info is None:
                continue
            try:
                w.setIcon(self._resolve_input_button_icon(info))
            except Exception as e:
                logger.warning(f"[MainWidget] 输入区插件按钮 {info.button_id} 图标刷新失败：{e}")

    def _install_titlebar_widgets(self):
        """按当前注册项补装分支标签。同一代复用，重新注册后释放旧实例。"""
        try:
            from .ui_plugin_registry import UIPluginRegistry

            info = UIPluginRegistry.get_instance().get_titlebar_widget("branch")
            current = self.__dict__.get("_branch_widget")
            if current is not None:
                if not sip.isdeleted(current) and self.__dict__.get("_branch_widget_info") is info and info is not None:
                    return
                self._detach_branch_widget()
            if info is None:
                return
            self._branch_widget = info.widget_factory(self)
            self._branch_widget_info = info
            self._place_branch_widget()
            # 立即触发一次分支检测（workdir 未就绪时保持隐藏，后续变更事件再刷）
            self._update_branch()
        except Exception as e:
            logger.warning(f"[MainWidget] 标题栏分支标签补装失败: {e}")

    def _detach_branch_widget(self):
        """标签可能已经从标题栏移到欢迎页托盘，从当前布局移除。"""
        current = self.__dict__.get("_branch_widget")
        self._branch_widget = None
        self._branch_widget_info = None
        if current is None or sip.isdeleted(current):
            return
        container = current.parentWidget()
        if container is not None and container.layout() is not None:
            container.layout().removeWidget(current)
        current.hide()
        current.setParent(None)
        current.deleteLater()

    def _rebuild_titlebar_widgets(self):
        """重新装配标题栏和托盘，卸载后不再持有旧插件的类与闭包。"""
        try:
            self._install_titlebar_widgets()
            tray = self.__dict__.get("_composer_tray")
            if tray is not None:
                tray.mount_plugin_entries()
        except Exception as e:
            logger.warning(f"[MainWidget] 标题栏/托盘插件 widget 重建失败: {e}")
    # 单帧 UI 插件装载预算：本帧累计装载耗时达到预算即让出事件循环一帧。
    # 快插件（几十 ms）打包在同一帧连续装载，避免逐个让帧引入的调度间隙
    # （实测 25 个插件因此拖出 4.7s 总窗口）；慢插件独占一帧后仍会让出。
    _UI_PLUGIN_FRAME_BUDGET_MS = 8

    def _load_all_ui_plugins(self, on_done=None):
        """加载所有已启用的 UI 插件

        Args:
            on_done: 全部装载完成后调用（无参）。装载走「逐个 + 慢插件让出一帧」
                的分批链，完成时机可能是若干事件循环之后，因此后续依赖插件就绪
                的步骤（标题栏 slot / 命令重放 / 输入区按钮）必须挂在这个回调上，
                不能假设本方法返回即就绪。
        """
        from .ui_plugin_registry import UIPluginRegistry
        from .dependencies import ui_startup

        registry = UIPluginRegistry.get_instance()

        # 🛡️ 多窗口隔离：如果注册表中已有插件（被其他窗口加载），跳过重复加载。
        # UIPluginRegistry 是单例，所有窗口共享同一注册表。第一个窗口已加载的
        # 插件在后续窗口无需重新 load_plugin —— 调用 load_plugin 会触发
        # "先卸载旧版本"逻辑（if self.is_loaded: unload_plugin），导致所有窗口
        # 的浮动卡片 widget 被 deleteLater()，造成界面闪烁 / 状态丢失。
        # 窗口实例级的命令注册由 setup_ui 中后续的 for 循环处理，不受此影响。
        if registry.list_loaded_plugins():
            if on_done:
                on_done()
            return

        plugin_dirs = ui_startup.plan()
        logger.info(f"[MainWidget] Found {len(plugin_dirs)} UI-enabled plugins: {[p[0] for p in plugin_dirs]}")
        # 欢迎卡挂起：分帧装载期每个带 welcome_tab 的插件都会 invalidate+reschedule，
        # 实测启动期欢迎卡整卡重建 6 次（每次 _clear_chat_area+WebView 重建）。
        # hold 期间 _show_initial_welcome 只记 pending，装载完成后统一渲染一次。
        if plugin_dirs:
            self._welcome_build_hold = True
            ready = self._hold_deferred_for_plugin_load()
            if ready is not None and not ready.is_set():
                self._wait_for_plugin_context(ready, plugin_dirs, on_done)
                return
        self._load_ui_plugins_step(plugin_dirs, 0, 0, on_done)

    def _wait_for_plugin_context(self, ready, plugin_dirs, on_done):
        """等待后台上下文策略注册时继续处理绘制与输入，禁止在 Qt 线程等待锁。"""
        if ready.is_set():
            self._load_ui_plugins_step(plugin_dirs, 0, 0, on_done)
            return
        QTimer.singleShot(
            8, lambda: self._safe_timer_call(lambda: self._wait_for_plugin_context(ready, plugin_dirs, on_done))
        )

    def _hold_deferred_for_plugin_load(self) -> threading.Event | None:
        """窗口中途关闭时也要释放后台预热。"""
        from .dependencies import ui_startup

        try:
            ready = threading.Event()
            release = ui_startup.hold(ready=ready)
            self._release_ui_load = release
            self.destroyed.connect(lambda *_: release())
            return ready
        except Exception as exc:
            self._release_deferred_after_plugin_load()
            logger.warning(f"[MainWidget] 暂停延迟队列失败（继续装载）: {exc}")

    def _release_deferred_after_plugin_load(self) -> None:
        release = getattr(self, "_release_ui_load", None)
        self._release_ui_load = None
        if release:
            release()

    def _load_ui_plugins_step(
        self, plugin_dirs, idx: int, loaded: int, on_done=None, frame_spent: float = 0.0, yield_at: float = 0.0
    ):
        """分帧装载 UI 插件：单帧累计装载耗时超预算时让出事件循环一帧

        装载顺序不变；快插件（几十 ms）在同一帧内连续跑完不产生额外调度，
        累计耗时达 _UI_PLUGIN_FRAME_BUDGET_MS 才让帧，把连续数秒的主线程
        冻结切成可响应碎片的同时，避免逐个插件让帧的调度间隙。

        [PERF] yield_at：上一次让帧的时刻。让帧后到本帧之间的间隔等于主线程被其他
        任务（延迟队列里的主题刷新/服务商预热/warmup 等）占用的时间——它不会出现在
        任何「本帧累计」里，却直接拉长用户感知的启动时长，超 500ms 必须能指名。
        """
        if idx >= len(plugin_dirs):
            if loaded > 0:
                logger.info(f"[MainWidget] Loaded {loaded}/{len(plugin_dirs)} UI plugins")
            self._release_deferred_after_plugin_load()
            self._release_welcome_build_hold()
            if on_done:
                on_done()
            return

        name, path = plugin_dirs[idx]
        if yield_at > 0:
            wait_ms = (time.perf_counter() - yield_at) * 1000
            if wait_ms >= 500:
                logger.warning(
                    f"[MainWidget] UI 插件装载让帧后等待 {wait_ms:.0f}ms（下一个: {name}，idx={idx}），"
                    f"主线程被其他启动任务占用"
                )
        t0 = time.perf_counter()
        ok = False
        try:
            from .dependencies import ui_startup

            ok = ui_startup.load(name, path)
        except Exception as e:
            logger.error(f"[MainWidget] UI 插件 {name} 装载失败: {e}")
        cost_ms = (time.perf_counter() - t0) * 1000
        if ok:
            loaded += 1
        frame_spent += cost_ms

        if frame_spent >= self._UI_PLUGIN_FRAME_BUDGET_MS:
            logger.info(
                f"[MainWidget] UI 插件 {name} 装载耗时 {cost_ms:.0f}ms（本帧累计 {frame_spent:.0f}ms，让出事件循环）"
            )
            yield_mark = time.perf_counter()
            QTimer.singleShot(
                0,
                lambda: self._safe_timer_call(
                    lambda: self._load_ui_plugins_step(plugin_dirs, idx + 1, loaded, on_done, 0.0, yield_mark)
                ),
            )
        else:
            self._load_ui_plugins_step(plugin_dirs, idx + 1, loaded, on_done, frame_spent)

    def _build_ui_context(self) -> Dict[str, Any]:
        """构建 UI 插件的上下文 dict

        UIPluginRegistry 在首次显示浮动卡片时调用此方法，
        将结果通过 ``widget.set_context(context)`` 注入卡片。

        Returns:
            dict 包含以下字段：
            - project_root: 当前工作目录（git 工作树根）
            - project_name: 当前项目名
            - is_temp_scope: 临时对话不提供项目工作区设置
            - session_id:   当前会话 ID
            - window_id:    当前窗口 ID
            - theme_id:     当前主题 ID
            - theme_name:   当前主题名称
            - is_dark:      当前是否为深色模式
            - font_family:  全局字体
            - font_size:    UI 基础字号（px）
            - colors:       主题色字典，可直接用: colors["card_bg"]、colors["accent"]、colors["text_primary"] 等
            - main_widget:  本窗口 MainWidget 引用（与输入区按钮 context 一致）
            - services:     对话服务门面（save_messages_to_session /
                            enter_exclusive_ui_mode 等，
                            见 _build_ui_services；供 autoloop 等对话类插件驱动
                            自建 ConversationCore 执行栈；模型/工具数据类服务
                            已迁能力池 model.config / model.schema）
        """
        # ── 工作目录取值优先级 ──
        # 1. tool_resources.get_workdir() — 用户显式设置的项目根目录（最优先）
        # 2. _current_workdir 实例缓存 — 本窗口最后一次设置的工作目录
        # 3. 空串 — 未设置时返回空，绝不回退 os.getcwd()。
        #    【修复】os.getcwd() 是软件启动目录（源码根/exe 目录），若恰好是 git
        #    仓库（如 D:/work/DriFox），UI 插件会把启动目录误当项目根展示其 git 信息。
        #    与 backend._build_worktree_context 修复模式一致：未设置 → 空串。
        from loguru import logger

        workdir = ""
        try:
            if self.backend and self.backend.tool_resources:
                workdir = self.backend.tool_resources.get_workdir() or ""
        except Exception as e:
            logger.warning(f"[_build_ui_context] get_workdir failed: {e}")

        if not workdir:
            project = getattr(self, "_current_project", "")
            workdir = self._current_workdir.get(project, "")
            if workdir:
                logger.debug(f"[_build_ui_context] workdir from _current_workdir cache: {workdir}")
            elif project and self.backend and self.backend.memory_manager:
                # 启动早期（首帧渲染早于 singleShot(0) 的 _sync_working_directory）
                # 实例缓存与 tool_resources 尚未同步，从项目 DB 兜底恢复，
                # 与 _resolve_project_workdir 的三级取值链一致。
                try:
                    workdir = self.backend.memory_manager.get_working_directory(project) or ""
                except Exception:
                    workdir = ""
                if workdir:
                    self._current_workdir[project] = workdir
                    logger.debug(f"[_build_ui_context] workdir from project DB: {workdir}")

        if not workdir:
            logger.warning(
                f"[_build_ui_context] workdir unset for project '{getattr(self, '_current_project', '')}'; "
                f"returning empty project_root (avoid injecting software startup dir)"
            )

        # 主题信息
        theme_id = ""
        theme_name = ""
        is_dark = True
        font_family = "Segoe UI"
        font_size = 14
        theme_colors = {}
        try:
            from .utils.theme_manager import theme_manager
            from .utils.design_tokens import get_ui_font_size, _get_global_font
            from .qt.config import isDarkTheme

            theme_id = theme_manager.get_current_theme_id()
            theme_data = theme_manager.get_current_theme()
            theme_name = theme_data.get("name", "") if theme_data else ""
            is_dark = isDarkTheme()
            font_family = _get_global_font()
            # ctx.font_size 取"实际已应用 delta 缩放后的像素值"，与旧 FONT_SIZE_OPTIONS
            # 中 base 字段（small=13/medium=14/large=16/superlarge=18）语义一致。
            # 旧插件按 ctx.font_size 为基准派生子字号（标题 +1、描述 -1 等）继续可用；
            # delta=2 时新旧映射：旧 large=16 ↔ 新 ctx=16（delta=2 → 14+2）。
            font_size = scale_font_size(get_ui_font_size())
            theme_colors = theme_manager.get_current_colors()
        except Exception:
            pass

        return {
            "project_root": workdir,
            "project_name": getattr(self, "_current_project", ""),
            "is_temp_scope": bool(self.__dict__.get("_is_temp_scope", False)),
            "session_id": getattr(self, "_current_session_id", ""),
            "window_id": getattr(self, "_window_id", ""),
            "theme_id": theme_id,
            "theme_name": theme_name,
            "is_dark": is_dark,
            "font_family": font_family,
            "font_size": font_size,
            "colors": theme_colors,
            "main_widget": self,
            "backend": self.backend,
            "services": self._build_ui_services(),
            "capabilities": self._build_ui_capabilities(),
        }

    def _create_message_widget(self, role: str, content, timestamp=None, **kwargs):
        """统一的创建消息 widget 入口：先让插件工厂尝试处理

        Returns:
            QWidget 实例（可能是 MessageCard 或插件自定义 widget），
            无工厂处理时返回 None（调用方应使用默认逻辑）
        """
        from .ui_plugin_registry import UIPluginRegistry

        message_data = {
            "role": role,
            "content": content,
            "timestamp": timestamp,
            **kwargs,
        }
        registry = UIPluginRegistry.get_instance()
        for factory in registry.get_message_factories():
            try:
                if factory.condition_func(message_data):
                    widget = factory.factory_func(message_data, self)
                    if widget is not None:
                        return widget
            except Exception as e:
                logger.error(f"[MainWidget] Message factory {factory.name} failed: {e}")
        return None
    # ── 快捷键窗口级归属（幂等 ensure） ──────────────────────
    # Tab 模式下多个 MainWidget 共享同一个顶层窗口（TabManagerWindow）。
    # 历史 bug：QShortcut 由"第一个注册的 tab"私有持有，其余 tab 全跳过；
    # 持有者 tab 关闭时 deleteLater 全部快捷键，后续清理判据 off-by-one
    # pop 掉去重缓存却无人重建 → 存活 tab 快捷键全灭且不自愈；关非持有者
    # 又会放行新 tab 重复注册 → 同窗口同键序列多套 QShortcut（undefined 行为，
    # 开关型命令被执行两次）。
    # 修复：QShortcut 的 Qt 父对象本来就是顶层窗口，生命周期天然跟随窗口；
    # 缓存直接持有 QShortcut 对象本身，_register_command_shortcuts 退化为
    # 幂等 ensure——缓存内对象存活则跳过，否则清死引用重建。任何实例的
    # 创建/销毁都不再影响快捷键可用性。
    _window_shortcut_cache: Dict[int, list] = {}
    # 命令快捷键标记（用于按标记扫描残留，兜住缓存之外的孤儿）
    _COMMAND_SHORTCUT_MARKER = "drifox_command_shortcut"

    @classmethod
    def _prune_marked_shortcuts(cls, parent) -> None:
        """按标记摘除窗口上残留的命令 QShortcut（自愈缓存之外的孤儿）

        _window_shortcut_cache 只能管住「它自己登记过」的对象。历史代码路径、
        未来新增路径、以及本修复落地前已经产生的孤儿都不在缓存里，但同样会
        与新建快捷键撞键序列触发 ambiguous。统一打标记后，任何一次 force
        重建都会把窗口上所有带标记的旧快捷键清干净。
        """
        try:
            from PyQt5.QtWidgets import QShortcut
        except ImportError:
            return
        try:
            candidates = parent.findChildren(QShortcut)
        except RuntimeError:
            return
        for qs in candidates:
            try:
                if memory_governor._is_sip_deleted(qs):
                    continue
                if not qs.property(cls._COMMAND_SHORTCUT_MARKER):
                    continue
                qs.setProperty(cls._COMMAND_SHORTCUT_MARKER, False)
                qs.setEnabled(False)
                try:
                    qs.activated.disconnect()
                    qs.activatedAmbiguously.disconnect()
                except (RuntimeError, TypeError):
                    pass
                qs.deleteLater()
            except (RuntimeError, AttributeError):
                continue

    @classmethod
    def _destroy_window_command_shortcuts(cls, win_id: int) -> None:
        """彻底销毁某窗口已注册的命令快捷键（含 C++ 对象）

        ⚠️ 只做 `cls._window_shortcut_cache.clear()`（旧实现）是不够的：QShortcut 的
        Qt 父对象是顶层窗口，Python wrapper 被回收并不会带走 C++ 对象，旧 QShortcut
        仍注册在 Qt 的 QShortcutMap 中。此时重新注册会产生「同窗口 + 同键序列」的
        多套 QShortcut → Qt 判定 ambiguous，只发 activatedAmbiguously()，
        而处理器只连了 activated() → 全部命令快捷键静默失效（2026-09-08 故障：
        任何一次命令热重载 / 快捷键管理器改绑之后，程序内快捷键全灭，只能重启恢复）。
        """
        cached = cls._window_shortcut_cache.pop(win_id, None)
        if not cached:
            return
        for qs in cached:
            try:
                if memory_governor._is_sip_deleted(qs):
                    continue
                # setEnabled(False) 同步把条目从 QShortcutMap 摘除；
                # 只调 deleteLater() 不行（延迟删除，同一轮事件内新快捷键仍会撞上旧条目）
                qs.setEnabled(False)
                try:
                    qs.activated.disconnect()
                    qs.activatedAmbiguously.disconnect()
                except (RuntimeError, TypeError):
                    pass
                qs.deleteLater()
            except (RuntimeError, AttributeError):
                continue

    @classmethod
    def _destroy_all_command_shortcuts(cls) -> None:
        """销毁全部窗口的命令快捷键（命令表整体重建前调用）"""
        for win_id in list(cls._window_shortcut_cache):
            cls._destroy_window_command_shortcuts(win_id)

    def _register_command_shortcuts(self, force: bool = False):
        """为所有有 shortcut 配置的命令注册 QShortcut

        force=True 时先销毁该窗口已缓存的 QShortcut 再重建（命令表或快捷键
        绑定变更后的正确姿势）；force=False 为幂等 ensure，缓存内对象存活即跳过。

        父对象取顶层窗口（self.window()）而非 self(MainWidget)：
        "替换(full)" 类卡片打开时 TabManagerWindow 会切换 QStackedWidget 隐藏对话区
        （MainWidget 位于对话区第 0 页内），Qt 的 QShortcutMap 会跳过父对象不可见的
        快捷键，导致第二次按快捷键无法触发关闭。顶层窗口在覆盖层打开时仍可见，
        快捷键得以持续生效。

        有参数的命令：无论类型，插入 /command 文本到输入框，自动弹出参数卡片。
        无参数的 FUNCTION 命令：有处理器时直接执行，无处理器时回退到插入文本。
        无参数的 PROMPT/AGENT 命令：回退到插入 /command 文本，用户按 Enter 后走正常发送流程。

        handler 在运行时解析当前激活的 MainWidget（Tab 模式取选中的会话），
        不捕获 self，避免命中被隐藏或已关闭的标签页。
        """
        from PyQt5.QtGui import QKeySequence
        from PyQt5.QtWidgets import QShortcut

        from .dependencies import engine_commands

        def _resolve_target(parent):
            # 工作区页面与对话共用内容栈，命令始终由当前会话执行。
            current = getattr(parent, "get_current_window", None)
            if callable(current):
                return current()
            return parent if hasattr(parent, "_execute_command") else None

        # 顶层窗口在覆盖层打开时仍可见，确保快捷键持续可触发
        shortcut_parent = self.window() or self
        win_id = id(shortcut_parent)

        # ── 强制重建：命令/快捷键绑定变更后必须先销毁旧 QShortcut ──
        if force:
            OpenAIChatToolWindow._destroy_window_command_shortcuts(win_id)
            # 二次兜底：按标记清理缓存之外的残留孤儿
            OpenAIChatToolWindow._prune_marked_shortcuts(shortcut_parent)

        # ── 幂等 ensure：窗口已有存活的命令快捷键集合则直接复用 ──
        cached = OpenAIChatToolWindow._window_shortcut_cache.get(win_id)
        if cached is not None:
            alive = []
            for qs in cached:
                try:
                    if not memory_governor._is_sip_deleted(qs):
                        alive.append(qs)
                except RuntimeError:
                    continue
            if len(alive) != len(cached):
                cached[:] = alive
            if alive:
                return
            # 全部死引用（理论上不会发生：父窗口销毁时窗口自身 destroyed 钩子已 pop）
            OpenAIChatToolWindow._window_shortcut_cache.pop(win_id, None)

        self._clear_command_shortcuts()

        # 窗口销毁时同步移除缓存条目：QShortcut 是 shortcut_parent 的 Qt 子对象，
        # 随父自动销毁；此处只防类级 dict 中死 wrapper 堆积与 win_id 复用串扰。
        try:
            if getattr(shortcut_parent, "_shortcut_cache_cleanup_connected", False) is False:
                shortcut_parent._shortcut_cache_cleanup_connected = True

                def _pop_shortcut_cache(*_a, _parent=shortcut_parent):
                    OpenAIChatToolWindow._window_shortcut_cache.pop(id(_parent), None)

                shortcut_parent.destroyed.connect(_pop_shortcut_cache)
        except (RuntimeError, AttributeError):
            pass

        cache: list = OpenAIChatToolWindow._window_shortcut_cache.setdefault(win_id, [])

        cmd_mgr = engine_commands()
        # 同键序列冲突预检：同一窗口内多条命令共用同一快捷键时，Qt 的
        # QShortcutMap 判定 ambiguous，只发 activatedAmbiguously（无人监听 →
        # 表现是按键完全无反应且无任何报错）。这里在建 QShortcut 前先统计，
        # 冲突则明确告警并列出全部占用者，避免用户面对「按了没反应」无从下手。
        _key_owners: Dict[str, list] = {}
        for entries in cmd_mgr._commands.values():
            for cmd_def in entries.values():
                if not cmd_def.shortcut:
                    continue
                _key_owners.setdefault(cmd_def.shortcut.lower(), []).append(cmd_def.name)
        _conflict_keys: set = set()
        for _key, _names in _key_owners.items():
            if len(_names) > 1:
                _conflict_keys.add(_key)
                logger.warning(
                    f"[Shortcut] 快捷键冲突 '{_key}' 被 {len(_names)} 条命令共用: "
                    f"{sorted(_names)} —— 该键将完全不触发，请在快捷键管理器中改绑"
                )

        for entries in cmd_mgr._commands.values():
            for cmd_type, cmd_def in entries.items():
                if not cmd_def.shortcut:
                    continue
                key_seq = cmd_def.shortcut

                qs = QShortcut(QKeySequence(key_seq), shortcut_parent)
                qs.setProperty(OpenAIChatToolWindow._COMMAND_SHORTCUT_MARKER, True)

                name = cmd_def.name

                def _on_shortcut(n=name, parent=shortcut_parent):
                    try:
                        target = _resolve_target(parent)
                        if target is None:
                            return
                        # 命令有参数 → 插入 /cmd 到输入框，自动触发参数卡片
                        if target._command_has_params(n):
                            logger.debug(f"[Shortcut] '{n}' → 插入文本（有参数）")
                            target._insert_command_text_fallback(n)
                        elif target._has_command_handler(n):
                            logger.debug(f"[Shortcut] '{n}' → 直接执行（无参数+有handler）")
                            target._execute_command(n)
                        else:
                            logger.debug(f"[Shortcut] '{n}' → 插入文本（无handler）")
                            target._insert_command_text_fallback(n)
                    except Exception:
                        logger.warning(f"[Shortcut] '{n}' 处理异常", exc_info=True)

                def _on_ambiguous(k=key_seq, n=name):
                    # 兜底诊断：预检之外仍出现的 ambiguous（如其他组件注册了同键
                    # QShortcut）也留痕，不然现象就是「按键毫无反应」。
                    logger.warning(
                        f"[Shortcut] 快捷键 '{k}' 命中多条绑定（命令 /{n} 未能触发）—— "
                        f"请在快捷键管理器中为冲突命令改绑不同按键"
                    )

                qs.activated.connect(_on_shortcut)
                qs.activatedAmbiguously.connect(_on_ambiguous)
                cache.append(qs)

    def _command_has_params(self, name: str) -> bool:
        """检查命令是否定义了参数（用于快捷键触发的参数卡片决策）

        命令定义了 parameters（如 --flag、--key=value）时返回 True，
        快捷键触发时走插入文本路径，让参数卡片自动弹出。
        """
        from .dependencies import engine_commands

        cmd_def = engine_commands().get_command(name)
        return bool(cmd_def and cmd_def.parameters)

    def _has_command_handler(self, name: str) -> bool:
        """检查命令名是否有对应的 Python 处理器

        用于区分系统内置 function 命令（有 handler）和用户插件 function 命令（无 handler）。
        后者通过快捷键触发时回退到插入命令文本。
        """
        # 窗口级处理器（动态注册：UI 插件命令 / 卡片 toggle 等）
        handlers = getattr(self, "_function_command_handlers", {})
        if name in handlers:
            return True
        # 类级内置命令表（7 项无实例方法的轻量 handler）
        if name in self._BUILTIN_COMMAND_HANDLER_NAMES:
            return True
        # 全局注册的处理器
        if builtin_commands.FunctionCommandHandlers.has(name):
            return True
        from .dependencies import engine_session_events
        if engine_session_events.command_listener(name):
            return True
        # 硬编码内置命令
        if name in ("new", "new-window", "branch"):
            return True
        return False

    def _insert_command_text_fallback(self, command_name: str):
        """在输入框插入 /command 文本并聚焦，自动弹出参数卡片

        适用场景：
        1. 用户插件命令（type: function + shortcut）无处理器时
        2. 命令有参数（parameters 非空）时，插入后自动弹出参数卡片

        关键：setPlainText 后光标在0位，需 blockSignals 阻止过早的 textChanged，
        移动光标到末尾后再手动触发 _on_slash_trigger_check 进入 detail 参数模式。
        """
        insert = f"/{command_name} "
        self.input_area.blockSignals(True)
        self.input_area.setPlainText(insert)
        cursor = self.input_area.textCursor()
        cursor.movePosition(cursor.End)
        self.input_area.setTextCursor(cursor)
        self.input_area.blockSignals(False)
        self.input_area.setFocus()
        self.input_area._on_slash_trigger_check()

    def _execute_command(self, command_name: str, args: str = "") -> bool:
        """执行内置函数型命令

        优先从 FunctionCommandHandlers 获取处理器，回退到内置处理器。
        处理器执行过程中可抛 `CommandNeedDegrade` 表示需要降级到 prompt 注入
        （如团队模板加载遇缺失成员 / --create= 无 Python handler / 插件命令
        无处理器注册）；本方法捕获后调 select_prompt 取 prompt_sections 对应段、
        写 `_pending_command` 并置 `_team_load_degraded=True`，由 _on_send_clicked
        继续走 engine.send_message 完成注入。

        Args:
            command_name: 命令名（不含 /）
            args: 命令后的参数字符串

        Returns:
            True: handler 实际执行成功（命令消费了输入语义，调用方可清理输入/附件）
            False: 降级到 prompt 注入（命令未真正执行，调用方应保留附件等输入，
                由后续普通发送流程把附件文本拼入 user_text，避免附件静默丢失）
        """

        try:
            # 多窗口隔离：优先使用当前窗口自己的处理器（动态注册）
            handlers = getattr(self, "_function_command_handlers", {})
            handler = handlers.get(command_name)
            if handler:
                handler(args)
                return True

            # 回退到类级内置命令表（7 项轻量 handler，方法名查 getattr）
            method_name = self._BUILTIN_COMMAND_HANDLER_NAMES.get(command_name)
            if method_name:
                method = getattr(self, method_name, None)
                if method is not None:
                    method(args)
                    return True

            from . import session_events

            if session_events.dispatch_command(self, command_name, args):
                return True

            # 回退到全局注册的处理器（兼容旧代码路径）
            handler = builtin_commands.FunctionCommandHandlers.get(command_name)
            if handler:
                handler(args)
                return True

            # 回退到内置处理器（用于兼容旧命令或未注册的 function 命令）
            if command_name == "new":
                self._new_chat_action()
                return True
            elif command_name in ("new-window", "branch"):
                self._duplicate_window(branch=command_name == "branch")
                return True
            else:
                # 无 Python 处理器注册 → 降级到 prompt 注入（缺处理器语义）
                raise command_parser.CommandNeedDegrade(command_name, args)
        except command_parser.CommandNeedDegrade as exc:
            # 🆕 业务/故障降级统一入口：handler 抛 CommandNeedDegrade →
            # select_prompt 按 remainder 中的参数匹配 prompt_sections 对应段
            # （如 --create= → create 段、--load= → load_missing 段），写
            # _pending_command 由 inject_command_prompt hook 注入，置
            # _team_load_degraded=True 让 _on_send_clicked 继续 send_message。
            _cmd_name = exc.command_name or command_name
            _remainder = exc.remainder or args
            from .dependencies import engine_commands

            _cmd_mgr = engine_commands()
            # 🛡️ 兜底：select_prompt 匹配不到对应 section 时（如 --create 无等号、
            # 空参数、未知参数）返回空字符串，回退到完整 body，避免注入空提示词。
            # 与 PROMPT/AGENT 分支（`if not selected_text: selected_text = replacement`）一致。
            _selected = _cmd_mgr.select_prompt(_cmd_name, _remainder) or ""
            if not _selected:
                # CommandNeedDegrade 均来自 FUNCTION 命令，取 FUNCTION 类型定义回退

                _cmd_def = _cmd_mgr._commands.get(_cmd_name, {}).get(command_parser.CommandType.FUNCTION)
                if _cmd_def:
                    _selected = _cmd_def.prompt_text
            _session = self.session_manager.get_current_session()
            if _session:
                _session.metadata.pop("_pending_skill", None)
                _session.metadata.pop("_pending_command", None)
                _session.metadata["_pending_command"] = {
                    "prompt_text": _selected,
                    "command_name": _cmd_name,
                    "remainder": _remainder,
                }
            self._team_load_degraded = True
            return False

    @pyqtSlot(object)
    def _on_models_dev_ready(self, _result):
        """models.dev 动态数据后台刷新完成（主线程）：刷新依赖动态数据的 UI。"""
        if getattr(self, "_is_destroyed", False):
            return
        # 模型选择按钮 tooltip（价格/多模态/思考开关）依赖动态能力数据
        self._update_model_selector_btn()
        # 模型选择浮层可见则刷新内容（模型列表可能新增动态模型）
        if self._model_selector_visible():
            self._load_model_selector_to_card()

    def _open_settings_popup(self):
        """打开设置卡片（委托全局卡片控制器）"""
        from .widgets.cards.global_card_controller import get_global_card_controller

        cc = get_global_card_controller()
        if cc is not None:
            cc.open_settings()

    def _check_secret_unlock(self):
        """密码加密模式下密钥未解锁 → 弹窗要求输入密码（启动后一次性）"""
        if not self.cfg.secrets_locked or self.cfg._unlock_prompt_claimed:
            return
        self.cfg._unlock_prompt_claimed = True
        self._prompt_secret_unlock()

    def _prompt_secret_unlock(self):
        from .dependencies import secret_store
        from .widgets.secret_unlock_dialog import SecretUnlockDialog

        # parent 取顶层主窗口（Tab 模式下为 TabManagerWindow），而非 self 这个
        # 嵌入 QStackedWidget 的子 widget——MaskDialogBase 用 parent 尺寸铺遮罩，
        # 传子 widget 会导致遮罩只覆盖聊天区、弹窗层级/定位异常。
        dialog = SecretUnlockDialog(can_remember=secret_store.SecretStore().available, parent=self.window())
        dialog.unlocked.connect(lambda password, remember: self._on_secret_unlocked(dialog, password, remember))
        dialog.forgotPassword.connect(self._on_secret_password_forgotten)
        dialog.exec_()

    def _on_secret_unlocked(self, dialog, password: str, remember: bool):
        if not self.cfg.unlock_secrets(password):
            dialog.set_error("密码不正确，请重试")
            return
        if remember:
            self.cfg.remember_secret_password(password)
        # 明文就绪后刷新模型配置，让需要 key 的服务商立即可用
        try:
            self._load_model_configs()
        except Exception:
            logger.exception("[SecretUnlock] 刷新模型配置失败")
        if self.cfg.personal_cloud_connected.value:
            try:
                from .dependencies import sync

                sync().request_sync()
            except Exception:
                logger.exception("[SecretUnlock] 解锁后恢复云端 API Key 失败")

    def _on_secret_password_forgotten(self):
        """忘记密码：二次确认后清空所有已保存密钥并转明文模式（不可恢复）"""
        from .widgets.common_dialogs import ConfirmDialog

        dialog = ConfirmDialog(
            title="忘记密码",
            content="密码无法找回。继续将清空所有已保存的 API Key，并把加密方式切换为不加密。\n确定继续吗？",
            confirm_text="清空并继续",
            parent=self.window(),
        )
        dialog.confirmed.connect(self._do_reset_locked_secrets)
        dialog.exec_()

    def _do_reset_locked_secrets(self):
        self.cfg.reset_locked_secrets()
        logger.warning("[SecretUnlock] 用户选择忘记密码：已清空所有已保存 API Key")
        try:
            self._load_model_configs()
        except Exception:
            logger.exception("[SecretUnlock] 重置后刷新模型配置失败")

    def _on_cloud_sync_done(self, success: bool, message: str):
        if success and getattr(self.cfg, "secrets_locked", False):
            QTimer.singleShot(500, lambda: self._safe_timer_call(self._check_secret_unlock))

    def register_system_card(self, card_id: str) -> None:
        """将一个卡片 ID 注册为"系统卡片" — 显示时自动隐藏输入区域

        用于 UI 插件的浮动卡片（plugin-marketplace 等）。
        首次调用时同时绑定 on_card_shown/on_card_hidden 回调。

        Args:
            card_id: 卡片唯一 ID（与 CardManager / FloatingCardInfo.card_id 一致）

        Side Effects:
            - 幂等：重复注册不会重复绑定回调
            - 须在 _card_manager 已初始化后调用（即 MainWidget.__init__ 后期）
        """
        # 确保 instance 属性已初始化（防御性：极端情况下 __init__ 未跑完）
        if not hasattr(self, "_system_card_ids"):
            self._system_card_ids = set(self._BASE_SYSTEM_CARD_IDS)
        if card_id in self._system_card_ids:
            return  # 幂等保护
        self._system_card_ids.add(card_id)
        # 注册 CardManager 回调，触发输入区域隐藏/恢复
        self._card_manager.on_card_shown(self._window_id, card_id, lambda cid: self._on_system_card_opened(cid))
        self._card_manager.on_card_hidden(self._window_id, card_id, lambda cid: self._on_system_card_closed(cid))

    def _on_system_card_opened(self, card_id: str):
        """系统卡片打开时隐藏文本输入框（保留按钮栏），腾出空间

        关键修复：工具栏已移出 _input_card，独立放在主 layout 最底部的
        _bottom_toolbar_strip 里。_input_card 缩小或隐藏都不会影响工具栏
        相对窗口的绝对位置——它永远钉死在窗口底部 34px。
        """
        # 窗口拖拽中跳过，防止布局重算干扰窗口管理器
        from .utils.window_drag_state import any_window_dragging

        if any_window_dragging:
            return
        if hasattr(self, "input_area"):
            # 同时打开第二张卡时保持当前进度，不把半途高度记成原始高度。
            if self.__dict__.get("_input_area_collapsed"):
                return
            # 标记系统卡片处于打开状态
            self._system_cards_open = True
            if footer := self.__dict__.get("_welcome_footer"):
                footer.set_suspended(True)
            if composer := self.__dict__.get("_composer_tray"):
                composer.set_suspended(True)

            # 项目托盘（项目名 + 分支 chip）挂在输入框上沿的 ComposerTray 里，
            # 不在 _input_card 内部，收起输入卡不会带走它；卡片打开期间它会
            # 悬在卡片下方单独露出（用户实测：模型选择卡打开时「DriFox dev」
            # 仍在）。随输入区一起让位，关闭时按欢迎布局状态恢复。
            tray = self.__dict__.get("_project_tray")
            if tray is not None:
                tray.setVisible(False)

            self.input_area.setFocusPolicy(Qt.NoFocus)
            self._input_area_collapsed = True
            self._apply_bottom_input_stack_style(False)
            card = self._input_card
            start_h = card.height()
            anim = self.__dict__.get("_collapse_anim")
            if anim is None or anim.state() != QVariantAnimation.Running:
                self._input_card_uncollapsed_h = max(start_h, 1)
            card.setMinimumHeight(0)
            self._input_card_wrapper.setMaximumHeight(start_h)
            self._start_input_collapse_anim(float(start_h), 0.0)

    def _start_input_collapse_anim(self, start_h: float, end_h: float):
        """从当前实测高度续接。反向时撤销前一次的隐藏或解除限高回调。"""
        from .utils.motion import retarget

        anim = self.__dict__.get("_collapse_anim")
        if anim is None:
            anim = self._collapse_anim = QVariantAnimation(self)
            anim.valueChanged.connect(self._on_input_collapse_value)
        opening = end_h > 0
        if not retarget(
            anim,
            start_h,
            end_h,
            duration=Animations.ENTER_MS if opening else Animations.EXIT_MS,
            curve=Animations.EASE_ENTER if opening else Animations.EASE_EXIT,
            on_finished=self._on_input_collapse_finished,
        ):
            self._on_input_collapse_finished()
        elif isinstance(self.__dict__.get("_input_glow_underlay"), InputGlowUnderlay):
            full_height = round(end_h) if opening else self._input_card_uncollapsed_h
            self._input_glow_underlay.set_draft_fade(full_height, self._bottom_toolbar_strip.height())

    def _on_input_collapse_value(self, value):
        height = max(0, round(value))
        # 约束外层，让布局在同一帧分配输入卡和工具栏。只缩内层会被旧的
        # wrapper 居中一帧，上下各留一条空带。
        wrapper = self._input_card_wrapper
        if wrapper.maximumHeight() != height:
            wrapper.setMaximumHeight(height)
            # 高度限制会立即裁短控件，原点却要等下次布局。只同步输入区内的布局。
            self._bottom_input_layout.activate()

    def _on_input_collapse_finished(self):
        if isinstance(self.__dict__.get("_input_glow_underlay"), InputGlowUnderlay):
            self._input_glow_underlay.set_draft_fade()
        if self._system_cards_open:
            self.input_area.hide()
            self._input_card_wrapper.setMaximumHeight(0)
        else:
            self._input_card_wrapper.setMaximumHeight(16777215)
            self._on_input_area_height_changed()

    def _do_hide_input_area(self):
        """保留向后兼容 — 已在 _on_system_card_opened 同步执行 setVisible(False)

        原来通过 QTimer.singleShot(0) 延迟一帧再隐藏 input_area，
        正是这个延迟导致 toolbar 出现"短暂在容器外"的中间帧而视觉抖动。
        修复后改为同步执行，不再需要此方法。保留仅为防止外部引用断裂。
        """
        pass

    def _on_system_card_closed(self, card_id: str):
        """系统卡片关闭时检查是否还有其他同类卡片开着，没有则恢复文本输入框

        先在原限高内恢复编辑器，读取多行草稿和附件的实际目标高度，再解除约束。

        Args:
            card_id: 卡片 ID。特殊值 "hot_reload_restore" 表示强制恢复，
                     跳过系统卡片可见性检查（用于热重载/卡片强制删除后的兜底恢复）。
        """
        # 窗口拖拽中跳过，防止布局重算干扰窗口管理器
        from .utils.window_drag_state import any_window_dragging

        if any_window_dragging:
            return
        # 强制恢复模式：跳过系统卡片可见性检查，直接恢复输入区
        # 用于热重载后卡片已被强制删除，回调链可能断裂的场景
        if card_id != "hot_reload_restore":
            # 检查所有系统卡片是否都已关闭（含 UI 插件注册的卡片）。
            # 单一真相源：使用 self._system_card_ids，与 _on_system_card_opened
            # 的注册集合保持一致，确保开/关语义对称。
            for cid in self._system_card_ids:
                if self._card_manager.is_card_visible(cid, self._window_id):
                    return
        # 所有系统卡片已关闭，清除打开标记
        self._system_cards_open = False
        if footer := self.__dict__.get("_welcome_footer"):
            footer.set_suspended(False)

        if hasattr(self, "input_area"):
            self.input_area.setFocusPolicy(Qt.ClickFocus)
            self._input_area_collapsed = False
            self._apply_bottom_input_stack_style(self.input_area.hasFocus())
            if composer := self.__dict__.get("_composer_tray"):
                composer.set_suspended(False)
            # 恢复打开系统卡时让位的项目托盘：只在欢迎布局（空会话）下可见，
            # 与 _set_welcome_layout 同一判据，避免非欢迎页凭空露出托盘。
            tray = self.__dict__.get("_project_tray")
            if tray is not None:
                tray.setVisible(bool(getattr(self, "_welcome_layout_active", False)))
            card = self._input_card
            card.setMinimumHeight(0)
            start_h = max(card.height(), 0)
            self.input_area.setVisible(True)
            target_h = card.sizeHint().height()
            if target_h <= 0:
                target_h = getattr(self, "_input_card_uncollapsed_h", 91)
            self._start_input_collapse_anim(float(start_h), float(target_h))

    @staticmethod
    def _global_card_attr(attr: str):
        from .widgets.cards.global_card_controller import get_global_card_controller

        cc = get_global_card_controller()
        return getattr(cc, attr, None) if cc is not None else None

    @property
    def _settings_popup(self):
        return self._global_card_attr("_settings_popup")

    @property
    def _provider_edit_card(self):
        return self._global_card_attr("_provider_edit_card")

    def _restore_after_system_close(self):
        """配置卡关闭后恢复当前窗口的状态层。"""
        if self._model_config_card is None or not self._model_config_card.isVisible():
            self._card_manager.refresh_layer(self._window_id, "status")

    def _set_ai_state(self, state: str) -> None:
        """设置 AI 状态并发射信号（仅变化时）"""
        if state != self._ai_state:
            self._ai_state = state
            self.ai_state_changed.emit(state)
            # 🛡️ 团队实时状态同步：流式/思考/提问 → busy；空闲 → idle
            # （覆盖所有流式/思考阶段，供 team_manage(action=list) 查询路径可见）
            self._sync_team_member_runtime_status(state)
            # 当前会话的 _ai_state 是当前成员卡片状态的来源之一（thinking 等
            # 活动表不覆盖的状态）：状态变化时刷新共享团队抽屉，不依赖切会话。
            try:
                host = TabManagerWindow.get_instance()
                if host is not None and host.get_current_window() is self:
                    host._sync_team_tray()
            except Exception:  # noqa: BLE001 - 抽屉刷新失败不拦状态推进
                pass

    def _sync_team_member_runtime_status(self, state: str) -> None:
        """将 AI 状态同步到团队成员 runtime 状态（按当前会话成员身份；非成员静默跳过）"""
        from drifox_zero.application import submit
        from .dependencies import report_member_activity

        # 普通会话没有团队状态，首次绑定团队能力也不能发生在其流式路径上。
        if "_team_run_id" in self.__dict__ and not self._team_run_id:
            return
        member_id = _mw_team_member_id(self)
        if not member_id:
            return

        def done(reply):
            if error := reply.exception():
                logger.debug(f"[Team] 成员状态同步失败: {error}")

        try:
            submit(report_member_activity, done, member_id, state)
        except (LookupError, RuntimeError, OSError):
            logger.debug("[Team] 团队服务未就绪")

    def _toggle_tool_control_card(self):
        """切换工具控制卡片的显示"""
        self._ensure_tool_control_card()
        if not self._card_manager.is_card_visible("tool_control", self._window_id):
            # 通知 card 从 controller 拉取最新状态
            self._tool_control_card.set_toggles(self._tool_permission_controller.get_toggles())
        self._card_manager.toggle_card("tool_control", self._window_id)

    def _on_tool_registry_changed(self, _version: int):
        """registry 变更回调（可能来自后台 watcher 线程）：只 emit 排队，不碰 UI"""
        self._tool_registry_changed.emit(_version)

    def _model_config_payload(self):
        """当前窗口的参数快照：(标题, 参数字典, 模型名)。

        底部参数卡与选模浮层二级页共用同一口径，避免两处加载逻辑漂移。
        """
        current_name = self._current_provider_name if self._current_provider_name else "无"

        # 卡内能力查询（思考等级下拉等）需要 ProviderDef.name 走插件 per-model
        # 层；config_id 查注册表必落空（2026-10-13 用户实测：参数卡无思考配置）
        provider_def_name = self._current_provider_def_name()

        # 关键修复：从 _valid_configs 读取（已通过 _load_model_configs 合并了 providers 插件默认参数）
        # 而不是从 saved_providers 直接读（绕过默认值合并，会丢"温度"、"最大Token"等字段）
        config = {}
        if current_name in self._valid_configs:
            config = self._valid_configs[current_name].copy()

        # 叠加模型默认值（三层兜底：硬编码 > 模型能力 > 已有配置）
        # 当服务商不在 providers 插件（自定义服务商）时，温度/top_p 等参数仍能有合理默认值
        # declared 提前传声明子集：overrides 在下方才 update（P1-9 批 b effective 时序）
        config = model_metadata.apply_model_defaults(
            config,
            self._current_model_name,
            declared=self._current_model_declared_capabilities(),
            provider=provider_def_name,
        )

        # 叠加用户按模型名保存的覆盖值（最高优先级）
        # 按「服务商名||模型名」隔离同名模型
        model_overrides = getattr(self.cfg, "llm_model_overrides", None)
        if model_overrides and self._current_model_name:
            override_data = model_overrides.value or {}
            overrides = None
            if self._current_provider_name:
                pname = self._valid_configs.get(self._current_provider_name, {}).get(
                    "provider_name", self._current_provider_name
                )
                overrides = override_data.get(f"{pname}||{self._current_model_name}")
            # 向后兼容：旧格式（纯模型名）兜底
            if overrides is None:
                overrides = override_data.get(self._current_model_name, {})
            if overrides:
                config.update(overrides)
        # 模型覆盖数据可能回补思考字段，以 models.dev 为准重新检查
        self._ensure_thinking_fields(config)

        # 两个参数页都回传整表，先显示预算实际采用的值，避免改温度时把旧默认值写回声明。
        config["最大Token"] = model_metadata.resolve_context_limit(config)

        # 移除连接信息、元数据字段和无关的额外字段
        for pop_key in [
            "备注",
            "获取地址",
            "模型名称",
            "API_URL",
            "API_KEY",
            "provider_name",
            "name",
            "config_id",
            "display_name",
            "认证方式",
            *constants.PROVIDER_MANAGED_KEYS,  # 服务商级管理键（非模型参数）
            *constants.provider_quota_exclude_keys(),  # 套餐用量查询字段不应出现在模型参数配置中
        ]:
            config.pop(pop_key, None)

        return provider_def_name or current_name, config, self._current_model_name

    def _load_model_config_to_card(self):
        """加载当前模型配置到底部参数卡（仅参数配置，不显示连接信息）"""
        # 兜底：延迟构建未完成时立即构建内容，避免 _model_config_popup 为 None 崩溃
        self._ensure_model_config_popup()
        title, config, model_name = self._model_config_payload()
        self._model_config_popup.set_config(title, config, model_name)

    def _show_model_params_in_picker(self):
        """选模浮层 footer 的「模型参数」与设置按钮共用：切到二级页。"""
        content = self._model_selector_card_content
        if content is None:
            return
        title, config, model_name = self._model_config_payload()
        content.show_params(title, config, model_name, runtime=self._session_runtime_field())

    def _session_runtime_field(self):
        from .dependencies import agent_runtimes

        session = self.session_manager.get_current_session()
        if not session or not session.session_id:
            return None
        state = agent_runtimes.selection(self.cfg.llm_agent_runtime.value, session.metadata)
        return {
            "key": "agent_runtime", "type": "select", "label": "主智能体运行时",
            "sessionId": session.session_id, "options": list(state["labels"]), **state,
        }

    def _set_session_runtime(self, session_id: str, runtime_id: str) -> None:
        from .dependencies import agent_runtimes

        session = self.session_manager.get_current_session()
        try:
            if not agent_runtimes.set_session_choice(session, session_id, runtime_id):
                return
            _edit_session(self, session, "runtime", runtime_id=runtime_id)
        except ValueError:
            self._show_model_params_in_picker()
            return
        self._session_dirty = True
        self._save_current_session_to_history()

    def _close_history_panel(self):
        """历史会话卡让位收出口：隐藏左侧停靠区「历史会话」浮动卡

        「新建会话 = 真切换」的用户路径（新建会话 / 切项目 / 加载会话 / 归档
        当前项目 / 新建项目）都经本方法让历史卡让位。历史页曾为工作台页签，
        de49617c 起迁为 ``history-manager`` 插件的 ``container="left"`` 浮动卡
        （``card_id="history-manager"``，Tab 模式挂 GLOBAL_WINDOW_ID），让位
        动作随之从「切工作台页签」更新为「经 registry 公开通道隐藏浮动卡」；
        页签切换保留兜底（历史页若回挂工作台仍生效）。卡片本就不可见时为
        幂等 no-op；隐藏会把本卡从当前标签页可见集合移除（切回不再自动恢复），
        用户可从底部历史按钮 / ``/history`` 命令 / 标题栏项目 icon 重开。
        """
        try:
            tm = TabManagerWindow.get_instance()
            panel = getattr(tm, "workbench_panel", None) if tm is not None else None
            if panel is not None and panel.current_tab_id() == "history-manager":
                panel.apply_default_landing()
        except Exception:
            pass
        # 左侧停靠区「历史会话」浮动卡：经 registry 公开隐藏通道让位
        try:
            from .ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().hide_floating_card_globally("history-manager")
        except Exception as e:
            logger.warning(f"[OpenAIChatToolWindow] 隐藏历史会话浮动卡失败: {e}")

    def _refresh_history_page_if_active(self):
        """触发历史插件页自刷新（仅本窗口为活跃窗口且页面可见时）

        架构反转后页面自拉数据（HistoryManager 单例），窗口只负责"何时刷新"
        的时机通知，不再负责拉数据。
        """
        if not self._is_active_window():
            return
        # 历史页可能同时存在两份：侧栏嵌入页 + 左侧浮动卡页；逐页按可见性刷新
        svc = self._history_service()
        pages = svc.pages() if svc is not None and hasattr(svc, "pages") else []
        if not pages:
            page = getattr(self, "_history_card", None)
            pages = [page] if page is not None else []
        for page in pages:
            try:
                if page.isVisible():
                    page.refresh()
            except RuntimeError:
                continue

    def _on_history_revision(self):
        # 每个窗口直接订阅同一份版本，不能再次广播给其它窗口。
        if not getattr(self, "_is_destroyed", False) and not sip.isdeleted(self):
            self._notify_history_data_changed(broadcast=False)

    def _notify_history_data_changed(self, broadcast: bool = True):
        """会话数据变更统一通知：刷新历史卡片 + 失效欢迎卡片 + Tab 模式广播其他窗口

        收敛所有「会话状态变化 → 历史卡片/欢迎卡片同步」路径：
        1. 本窗口为活跃窗口且历史页可见时触发页面自刷新（页面按 current_tab
           分流历史/归档列表）
        2. 空会话缺少欢迎卡片时按需补建，已有卡片不受历史变化影响
        3. broadcast=True 时广播 Tab 管理器其他窗口（接收方 broadcast=False
           防递归），修复跨窗口会话状态不即时同步

        调用点（会话数据变更处）：
        - _save_current_session_to_history / _auto_save_current_session
        - _rename_history_session / _archive_history_session / 团队归档
        - _on_session_imported / _on_archived_session_restored/deleted/renamed
        - _on_history_project_selected / _on_session_dropped_on_project
        - TabManagerWindow._on_tab_selected（切回窗口补刷新，broadcast=False）
        """
        if getattr(self, "_is_destroyed", False):
            return
        # 1. 历史卡片可见时刷新
        # ★ 历史页已插件化 + 数据流反转：页面自拉数据（HistoryManager 单例），
        #   窗口只通知时机；仅本窗口为活跃窗口时触发（后台窗口数据变更不打扰
        #   活跃页面，多窗口串态防护语义不变）。
        self._refresh_history_page_if_active()
        # 2. 历史列表只在侧栏维护，已有首页和插件页面保持原样。
        if not self._refresh_welcome_card_data():
            self._invalidate_welcome_card()
            if (
                self._displayed_session_id is None
                and self.isVisible()
                and not getattr(self, "_welcome_render_pending", False)
            ):
                # [PERF] 首次欢迎卡（本窗口从未渲染过）改走交错调度：
                # 新建标签页时 _on_tab_selected 会先触发本方法（此刻会话还没建），
                # 同步建卡后紧接着的 _create_new_session 入口又会 invalidate 重健，
                # 真机上等于白付一次 QWebEngineView 创建（100~500ms 主线程）+ 一次
                # deleteLater。改走 _schedule_initial_welcome：pending 守卫把
                # 「选中刷新」与「新建会话后的调度」合并成一次渲染。
                if getattr(self, "_welcome_rendered_once", False):
                    self._show_initial_welcome()
                else:
                    self._schedule_initial_welcome()
        # 3. 工作区树刷新（新会话落库 / 标题、时间变化后历史行同步）：走 250ms 防抖，
        #    一次新建/保存里的多次通知会合并成一次重建
        try:
            tm = TabManagerWindow.get_instance()
            if tm is not None:
                tm.refresh_workspace_tree()
        except Exception:
            pass
        # 4. Tab 模式广播其他窗口
        if broadcast:
            self._broadcast_history_data_changed()

    def _broadcast_history_data_changed(self):
        """Tab 模式广播会话数据变更给其他窗口（接收方走 _notify_history_data_changed）

        遍历 TabManagerWindow._windows，跳过自身与已销毁窗口。仅广播不刷新本窗口
        （本窗口刷新由调用方完成），避免递归。

        [PERF] 下一拍去抖合并：一次「新建会话 / 切换会话」在同一事件循环批次内
        会连续触发多次变更通知（保存、创建、切页选中），每次广播都要遍历全部
        标签页窗口，接收方各自刷新历史页 + 软更新欢迎卡（实测 2~10ms/窗，
        5 窗时同步段 30~60ms）。标签页越多，新建对话越慢。合并到下一拍执行
        一次即可——数据此时已落库，UI 刷新晚一个事件循环无可见差异。
        """
        if getattr(self, "_history_broadcast_pending", False):
            return
        self._history_broadcast_pending = True
        QTimer.singleShot(0, lambda: self._safe_timer_call(self._flush_history_broadcast))

    def _flush_history_broadcast(self):
        """执行去抖合并后的跨窗口广播（_broadcast_history_data_changed 的落地段）"""
        self._history_broadcast_pending = False
        if getattr(self, "_is_destroyed", False):
            return
        try:
            tm = TabManagerWindow.get_instance()
            if tm is None:
                return
            for win in list(tm._windows):
                if win is self or getattr(win, "_is_destroyed", False):
                    continue
                if hasattr(win, "_notify_history_data_changed"):
                    try:
                        win._notify_history_data_changed(broadcast=False)
                    except Exception:
                        pass
        except Exception:
            pass

    def _on_history_session_selected(self, index: int):
        """从历史面板选择会话"""
        if getattr(self, "_is_destroyed", False):
            return
        # 🆕 流式保护：当前标签页流式输出时，选历史其他会话 / 新建会话改开新标签页，
        # 不强行停止当前对话。
        if self._is_streaming:
            tm = TabManagerWindow.get_instance()
            if tm is not None:
                if index == -1:
                    new = tm.enter_new_chat(temp_scope=bool(self.__dict__.get("_is_temp_scope", False)))
                else:
                    record = self._history_popup_card.get_history_at_index(index)
                    if record is not None:
                        sid = str(record.get("session_id") or "")
                        if tm.defer_session_activation(sid) or tm.activate_session_window(sid):
                            return
                    new = tm.spawn_tab(self, session_record=record) if record is not None else None
                if new is not None:
                    # 页签保持：开新标签页不改变工作台当前页签（无历史页强切）
                    return
            # 降级原行为
        if index == -1:
            # 新建会话：进入唯一新建页草稿（发消息前不占标签页；历史页签保持）
            tm = TabManagerWindow.get_instance()
            if tm is not None and hasattr(tm, "enter_new_chat"):
                tm.enter_new_chat(temp_scope=bool(self.__dict__.get("_is_temp_scope", False)))
            else:
                self._create_new_session()
        else:
            self._load_history_session_from_popup(index)
            # 🆕 加载会话 = 真切换：历史页签让位
            # （用户语义 2026-09-15：点开会话即开始在该项目下干活，页签使命完成；
            # 想再点其他会话重新打开页签即可。覆盖原「页签保持可连续点选」行为）
            self._close_history_panel()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        bar = getattr(self, "_message_search_bar", None)
        if bar is not None and bar.isVisible():
            self._position_message_search_bar()
        # 对话区横向下限恒 1px：宽度跟随所在窗格，内容随视口收缩。
        # 旧实现按「窗口总宽 - 左 dock 最小需求」在 320/0 之间切换，
        # 拖动中间 splitter 时下限反复跳变（320↔0）造成把手卡顿/回弹；
        # 现在 TabManagerWindow 已把中间窗格锁 1px，这里不再设可读宽保底。
        if hasattr(self, "chat_scroll_area"):
            if (
                self.chat_scroll_area.minimumWidth() != 1
                or self.chat_scroll_area.minimumHeight() != 1
            ):
                self.chat_scroll_area.setMinimumSize(1, 1)
        host = self.window()
        host_width = host.width()
        host_width_changed = host_width != getattr(self, "_last_resize_host_width", host_width)
        self._last_resize_host_width = host_width
        if getattr(self, "_sidebar_drag_live", False):
            if not self._sidebar_drag_resized:
                self._sidebar_drag_resized = True
                self._resize_complete_timer.stop()
                self._resize_debounce_timer.stop()
                # 作废上一轮尚未完成的分帧宽度任务，避免回写旧宽。
                self._restore_epoch += 1
                if self._resize_preview_active:
                    self._resize_preview_active = False
                    self._release_leftover_preview_placeholders()
            # 同一轮布局只同步一次，等滚动区分配好视口就更新可见卡片。
            if not self._resize_debounce_timer.isActive():
                self._resize_debounce_timer.start(0)
            self._position_bottom_toolbar()
            return
        # 动画期间宿主会抑制预览模式：中间对话区原样实时显示（#31）
        state_guard = getattr(host, "_window_state_guard_timer", None)
        if (host_width_changed and event.oldSize().width() != event.size().width()
                and not getattr(self, "_suppress_resize_preview", False)
                and not (state_guard is not None and state_guard.isActive())):
            self._set_cards_resize_preview_mode(True)
        # 当前回复保持可见，拖动窗口时即时同步这一张的宽度；其余卡片继续批量恢复。
        live_card = self._current_assistant_card
        if (
            event.oldSize().width() != event.size().width()
            and live_card is not None
            and not memory_governor._is_sip_deleted(live_card)
            and live_card._streaming
            and live_card.isVisible()
        ):
            self._sync_single_card_width(live_card, force=False)
        # resize 期间持续重置防抖，避免在拖拽过程中提前批量重排
        self._resize_debounce_timer.stop()
        self._resize_debounce_timer.start()
        self._resize_complete_timer.stop()
        self._resize_complete_timer.start()
        # 重新定位底部工具栏（绝对定位，不在 layout 里）
        self._position_bottom_toolbar()

    def _guard_workbench_relayout(self):
        # show/hide、松手均可能排入异步 LayoutRequest。保护到本轮几何静默，
        # 不在动画 finished / 鼠标 release 当拍就允许把正文换成占位。
        self._last_resize_host_width = self.window().width()
        self._resize_complete_timer.start()

    def _set_sidebar_drag_live(self, enabled: bool):
        self._sidebar_drag_live = enabled
        if not enabled and self._sidebar_drag_resized:
            self._sidebar_drag_resized = False
            if self._resize_debounce_timer.isActive():
                # 最后一次 move 和 release 可能在同一轮事件里，不能丢掉末次宽度。
                self._resize_debounce_timer.stop()
                self._do_debounced_resize()
            self._resize_debounce_timer.setInterval(self._RESIZE_DEBOUNCE_MS)
            self._resize_complete_timer.start()

    def _set_cards_resize_preview_mode(self, enabled: bool):
        if enabled == self._resize_preview_active:
            return

        # 用户要求 resize 全程内容实时可见，不要把卡片 viewer 隐藏成空白占位。
        # 因此进入占位（True）直接降级为 no-op：不翻转 _resize_preview_active、
        # 不向卡片下发 hide。该标志恒为 False 后，新卡入列处
        # `if self._resize_preview_active and ...` 守卫也自然不会再隐藏新卡。
        # 宽度同步与高度收敛由 _resize_debounce_timer / _resize_complete_timer
        # 独立驱动，不依赖占位是否真正进入。False（退出）路径保持原样：正常情况
        # 下标志恒 False 已在上方短路；仅当标志曾被异常置位时才遍历复位，兜底回收。
        if enabled:
            return

        self._resize_preview_active = False
        for i in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            if not (item and item.widget() and isinstance(item.widget(), MessageCard)):
                continue
            item.widget().set_resize_preview_mode(False)

    def _do_debounced_resize(self):
        """防抖执行卡片宽度同步 — resize 期间仅同步可见卡片。

        关键修复：使用 viewport 宽度直接计算目标宽度，避免循环依赖：
        卡片 minimumWidth 阻止 chat_container 缩小 → parent.width() 卡在旧值
        → sync_width 算出旧宽度 → 死锁。绕过方式：从视口直接推算。
        """
        # [L2] 后台页挂起：本页已被切到后台时不再推进恢复链。
        # QTimer 不受可见性约束，不挂起的话后台页的定时器会与前台页争抢主线程。
        orchestrator = ResizeOrchestrator.get_instance()
        if not orchestrator.is_current(self):
            orchestrator.mark_dirty(self)
            return

        scroll_area = getattr(self, "chat_scroll_area", None)
        if not scroll_area:
            return
        viewport = scroll_area.viewport()
        viewport_width = viewport.width()
        if viewport_width <= 0:
            return

        viewport_top = scroll_area.verticalScrollBar().value()
        viewport_bottom = viewport_top + viewport.rect().height()

        # 布局采用 4px 量化。拖窄时卡片仍须能收缩到视口内。
        full_width = max(4, viewport_width - 20)
        user_target_width = user_bubble_target_width(viewport_width)

        for card in _chat_message_cards(self.chat_layout):
            # 仅同步可见区域附近（缓冲 400px）的卡片，大幅降低 resize 期间 CPU 开销
            card_rect = card.geometry()
            if card_rect.bottom() < viewport_top - 400 or card_rect.top() > viewport_bottom + 400:
                continue

            bubble = card.role == "user" and not getattr(card, "_user_quote", None)
            card.sync_width(target_width=user_target_width if bubble else full_width)

    def _sync_all_cards_width(self):
        """resize 完成后恢复卡片：宽度同步分帧摊平 + 分批 GPU 恢复。

        ⚡ #侧栏动画卡顿：实测 30 张卡一次性全量宽度同步会冻结主线程
        44~132ms（约 1.4ms/张：setMin/MaxWidth 布局失效 + update_height 的
        runJavaScript IPC），表现为「侧边栏动画放完后界面顿一下」。现改为
        分帧批处理，每批限制卡片数量和耗时，批间让出主线程。
        """
        # [L2] 后台页：整条恢复链挂起，等该页重新激活时（on_activated）同步补跑。
        orchestrator = ResizeOrchestrator.get_instance()
        if not orchestrator.is_current(self):
            orchestrator.mark_paused(self)
            return

        scroll_area = getattr(self, "chat_scroll_area", None)

        # epoch 令牌提前到链头：宽度同步分帧链与后续恢复链共用同一代次，
        # 新一轮 resize 周期（complete timer 重新到期）会使旧链全部作废。
        self._restore_epoch += 1
        epoch = self._restore_epoch

        # [L1] 高度批量提交提前到宽度同步前开启：分帧期间 sync_width 驱动的
        # update_height → JS 高度回传同样要被收敛为「一次布局 + 一次锚点修正」。
        batch = self._ensure_height_batch()
        if batch is not None:
            batch.begin()

        # 第一阶段：全量同步所有卡片宽度（分帧批处理）。
        # 🐛 修复：不能只同步视口 ±buffer 内卡片——离屏卡片残留旧宽度(尤其窗口被拉宽又缩小后)
        # 会锁死 chat_container 无法缩小（parent.width()→旧宽度→死锁），滚动补同步也用错 parent 宽。
        # ⚡ [PERF #resize-long-list] 队列按「视口±buffer 内优先」排序：
        # 长列表下全量同步（8张/帧）要几十帧，旧实现把视口内卡按 layout 序排在队列
        # 中间，恢复链还要等全量同步跑完才启动 → 视口内容就位被推迟数百 ms。
        # 现在视口内卡排在队列头部，同步完视口内段立即流水线启动恢复链；
        # 离屏段同步在后台继续分帧推进（防死锁语义不变，仍全量同步）。
        viewport_rect = scroll_area.viewport().rect() if scroll_area else None
        viewport_top = scroll_area.verticalScrollBar().value() if scroll_area else 0
        viewport_bottom = viewport_top + viewport_rect.height() if viewport_rect else 0
        visible_cards: list = []
        offscreen_cards: list = []
        for card in _chat_message_cards(self.chat_layout):
            if viewport_rect is None:
                visible_cards.append(card)
                continue
            card_rect = card.geometry()
            if (
                card_rect.bottom() < viewport_top - self._RESTORE_VISIBLE_BUFFER
                or card_rect.top() > viewport_bottom + self._RESTORE_VISIBLE_BUFFER
            ):
                offscreen_cards.append(card)
            else:
                visible_cards.append(card)
        self._sync_width_queue = visible_cards + offscreen_cards
        self._sync_visible_boundary = len(visible_cards)
        self._restore_chain_started = False
        self._sync_width_idx = 0
        self._process_sync_width_batch(epoch)

    def _resize_batch_is_current(self, epoch: int | None) -> bool:
        # singleShot 的闭包可能活得比窗口更久，两个分帧阶段都要在访问 Qt 控件前退出。
        if self._is_destroyed or (epoch is not None and epoch != self._restore_epoch):
            return False
        scroll = self.chat_scroll_area
        return not isinstance(scroll, QWidget) or self._qt_widget_alive(scroll)

    def _process_sync_width_batch(self, epoch: int | None = None):
        """第一阶段：分帧推进全量宽度同步；完成后进入第二阶段恢复链。

        Args:
            epoch: 链代次。与 self._restore_epoch 不符说明本轮 resize 已作废本链。
        """
        if not self._resize_batch_is_current(epoch):
            return
        # [L2] 后台页挂起：切回激活时 on_activated 重跑 _sync_all_cards_width（新 epoch）。
        orchestrator = ResizeOrchestrator.get_instance()
        if not orchestrator.is_current(self):
            orchestrator.mark_paused(self)
            return

        scroll_area = getattr(self, "chat_scroll_area", None)
        viewport_width = scroll_area.viewport().width() if scroll_area else 0

        queue = self._sync_width_queue
        idx = self._sync_width_idx
        end = min(idx + _SYNC_WIDTH_BATCH, len(queue))
        timer = QElapsedTimer()
        timer.start()
        # 用户气泡目标宽全链唯一口径（见 user_bubble_target_width 注释）。
        # 🐛 修复：此处曾残留 0.06（94%），与拖拽路径的 0.25 分裂 → 松手落定瞬间
        # 气泡跳宽 → PlainTextViewer 重折行 → 高度变 → 二次收敛（用户报告的
        # 「松手后收敛慢/跳变」）。口径统一后落定与拖拽同宽，无二次重排。
        user_target_width = user_bubble_target_width(viewport_width) if viewport_width > 0 else 0
        for i in range(idx, end):
            card = queue[i]
            try:
                if viewport_width > 0:
                    if card.role == "user" and not getattr(card, "_user_quote", None):
                        card.sync_width(force=True, target_width=user_target_width)
                    else:
                        card.sync_width(force=True, target_width=max(4, viewport_width - 20))
                else:
                    card.sync_width(force=True)
            except RuntimeError:
                pass
            if timer.elapsed() >= _RESIZE_WORK_MS:
                end = i + 1
                break
        self._sync_width_idx = end
        # ⚡ [PERF #resize-long-list] 视口内段同步完成 → 立即流水线启动恢复链。
        # 幂等：只在第一越过边界时启动一次；收尾时若尚未越过（全离屏等极端分布）则补启动。
        if not self._restore_chain_started and self._sync_width_idx >= self._sync_visible_boundary:
            self._restore_chain_started = True
            # 宽度同步已用完时间时，避免在同一回调里继续唤醒复杂卡片。
            self._begin_restore_chain(epoch, defer=timer.elapsed() >= _RESIZE_WORK_MS)
        if end < len(queue):
            # 慢批次等一次事件循环处理输入和绘制，快批次仍可立即续上。
            delay = 1 if timer.elapsed() >= _RESIZE_WORK_MS else 0
            QTimer.singleShot(delay, lambda: self._process_sync_width_batch(epoch))
            return
        self._sync_width_queue = []
        self._sync_width_idx = 0
        # 宽度全部就位；恢复链若因边界尚未越过而未启动，此处补启动
        if not self._restore_chain_started:
            self._restore_chain_started = True
            self._begin_restore_chain(epoch)

    def _begin_restore_chain(self, epoch: int | None, *, defer: bool = False):
        """第二阶段：恢复**视口内**卡片 viewer（触发 GPU 分配故需摊平）。

        🐛 竞态修复（窗口拖拽时部分卡片永久空白的根因）：
        旧实现把全部卡片塞进同一个 _restore_queue，用 QTimer.singleShot 链式
        分批推进，但**没有任何机制取消上一条链**。连续 resize（拖拽必然产生）
        会启动多条链，它们共享 _restore_queue / _restore_batch_idx：
        先结束的那条把 _restore_queue 清空并置 _resize_preview_active=False，
        另一条链随后读到空队列直接收尾 → 大量卡片从未被 set_resize_preview_mode(False)
        → 永远停留在 placeholder 空白态，表现为"窗口变大后内容迟迟不刷新"。
        引入 epoch 令牌作废旧链，保证同一时刻只有一条恢复链存活
        （宽度同步分帧链同样受 epoch 约束，见 _sync_all_cards_width）。

        ⚡ 性能修复（#webview-resize）：视口内「一次性全量恢复」在 10+ 张卡片时
        单帧冻结 70~130ms（实测 viewer.show() 6.4ms/张，短消息；长回复 12ms/张）。
        视口内卡片交给 _process_restore_batch 按时间预算分批。

        ⚡ [PERF #resize-long-list] 长列表下离屏卡不再进恢复链：旧实现恢复
        全部卡片，离屏段以 30ms/批节奏拖数百 ms~秒级，离屏带 viewer 的卡还会
        与视口内卡争抢 Chromium renderer reflow（内容适配慢的主体）。
        现在离屏卡保持占位态，恢复交给滚动即时路径
        （_sync_visible_cards_on_scroll → _restore_card_now）。
        """
        scroll_area = getattr(self, "chat_scroll_area", None)
        viewport_rect = scroll_area.viewport().rect() if scroll_area else None
        viewport_top = scroll_area.verticalScrollBar().value() if scroll_area else 0
        viewport_bottom = viewport_top + viewport_rect.height() if viewport_rect else 0
        visible_cards = []
        for card in _chat_message_cards(self.chat_layout):
            # 正常拖动期间正文一直可见。仅确实切到占位态的卡片需要恢复。
            if not card._resize_preview_mode:
                continue
            if viewport_rect is None:
                # 无滚动区：没有滚动即时恢复路径兑底，保持旧全量恢复语义
                visible_cards.append(card)
                continue
            card_rect = card.geometry()
            if (
                card_rect.bottom() < viewport_top - self._RESTORE_VISIBLE_BUFFER
                or card_rect.top() > viewport_bottom + self._RESTORE_VISIBLE_BUFFER
            ):
                # 离屏卡：保持占位态，滚动接近时由 _restore_card_now 即时恢复
                continue
            visible_cards.append(card)

        # [PERF] 视口内卡片按时间预算分批推进（16ms 让帧，尽快把用户看到的内容就位）。
        self._restore_queue = visible_cards
        self._restore_batch_idx = 0
        self._restore_visible_count = len(visible_cards)
        self._restore_batch_size = _RESTORE_BATCH_INIT
        if not visible_cards:
            # 刚检查过当前布局，期间没有分帧或回调，无需再次扫描。
            self._end_resize_cycle(check_leftovers=False)
        elif defer:
            QTimer.singleShot(1, lambda: self._process_restore_batch(epoch))
        else:
            self._process_restore_batch(epoch)

    def _ensure_height_batch(self) -> "HeightCommitBatch | None":
        """惰性创建高度批量提交器（需要 chat_scroll_area 已构建）。"""
        batch = self.__dict__.get("_height_batch")
        if batch is not None:
            return batch
        scroll_area = getattr(self, "chat_scroll_area", None)
        container = scroll_area.widget() if scroll_area is not None else None
        if scroll_area is None or container is None:
            return None
        batch = HeightCommitBatch(
            scroll_area,
            container,
            self._should_follow_bottom,
            programmatic_scroll_fn=self._programmatic_scroll,
            reading_card_fn=self._mixed_height_anchor,
            reading_bounds_fn=lambda origin: reading_bounds(self, origin),
        )
        self._height_batch = batch
        return batch

    def _is_resize_cycle_active(self) -> bool:
        """判断 resize 周期是否真的在飞行中（而不是只残留一个标志位）。

        用于「新卡片入列时是否立刻进入占位模式」的判定。旧实现只看
        `_resize_preview_active`：该标志一旦因异常路径泄漏（卡片被删除、
        恢复链被 epoch 作废等），之后**所有**新建卡片都会一诞生就被 hide
        成占位 → 永久空白。这里改为「定时器在跑 或 恢复队列非空」，
        即使标志泄漏也不再有破坏性后果。
        """
        return (
            self._resize_debounce_timer.isActive()
            or self._resize_complete_timer.isActive()
            or bool(self._restore_queue)
        )

    def _end_resize_cycle(self, *, check_leftovers: bool = True):
        """resize 周期的唯一收口。

        旧实现把 `_resize_preview_active = False` 散落在多个出口，任一出口被
        异常 / 已删除卡片打断都会让标志泄漏。这里统一收口：任何退出路径
        （含被 epoch 作废的旧恢复链提前收尾）都保证队列与标志复位。

        ⚡ #侧栏动画卡顿：batch 不能在这里 end。Chromium 的高度回传是异步的
        （宽度同步 → JS reflow → IPC reportHeight），通常在恢复链收尾**之后**
        才陆续到达；立即 end 会让这些回传在 `_commit_viewer_height` 分流处
        因 active=False 全部直调 setFixedHeight（实测 31 次 / 57ms，绕过
        「一次布局 + 一次锚点修正」收敛）。改为续期 150ms 宽限（begin 的幂等
        分支会重启 idle timer），由最后一次回传后的静默期自然收尾。
        """
        self._restore_queue = []
        self._restore_batch_idx = 0
        self._restore_visible_count = 0
        self._resize_preview_active = False
        # 🐛 残留占位兜底：_restore_queue 是 _begin_restore_chain 时刻的 layout 快照，
        # resize 周期内新入列 / 批次重建的卡片不在其中；而
        # _set_cards_resize_preview_mode(True) 开头有 `enabled == _resize_preview_active`
        # 短路，标志长期为 True 的连续拖拽里后续 resize 事件整函数跳过，永远补不到
        # 这些卡片。没有这次扫描，它们的 viewer 被 hide 后无人 show → 永久空白。
        # 放在 batch 宽期之前：卡片退出占位时提交的高度仍能进本轮 batch 统一收敛。
        if check_leftovers:
            self._release_leftover_preview_placeholders()
        batch = getattr(self, "_height_batch", None)
        if batch is not None:
            batch.begin()

    def _release_leftover_preview_placeholders(self) -> None:
        """复位视口内仍停留在 resize 占位态的卡片（恢复链收口的兜底扫描）。

        只在 `_end_resize_cycle` 调用，O(布局卡片数)、每个 resize 周期一次：正常卡片
        此时 `_resize_preview_mode` 已为 False，循环里只多一次属性读取。

        [#resize-long-list] 离屏卡刻意保持占位态（恢复交给滚动即时路径
        `_restore_card_now`），本扫描只兑底复位视口±buffer 内的漏网卡：
        - `_restore_queue` 是 `_begin_restore_chain` 时刻的 layout 快照，周期内
          新入列/批次重建的卡不在其中，视口内靠这里补位；
        - 离屏卡若也在此复位，离屏恢复优化（不恢复看不见的卡）就被整体架空。
        """
        layout = getattr(self, "chat_layout", None)
        if layout is None:
            return
        scroll_area = getattr(self, "chat_scroll_area", None)
        viewport_rect = scroll_area.viewport().rect() if scroll_area else None
        viewport_top = scroll_area.verticalScrollBar().value() if scroll_area else 0
        viewport_bottom = viewport_top + viewport_rect.height() if viewport_rect else 0
        for card in _chat_message_cards(layout):
            if not card._resize_preview_mode:
                continue
            if viewport_rect is not None:
                card_rect = card.geometry()
                if (
                    card_rect.bottom() < viewport_top - self._RESTORE_VISIBLE_BUFFER
                    or card_rect.top() > viewport_bottom + self._RESTORE_VISIBLE_BUFFER
                ):
                    continue  # 离屏占位卡：保持占位，滚动接近时即时恢复
            try:
                card.set_resize_preview_mode(False)
            except RuntimeError:
                pass

    def _process_restore_batch(self, epoch: int | None = None):
        """按时间预算分批恢复卡片 viewer（视口内优先，触发 GPU 分配故需摊平）

        [PERF] 批大小按上一批实测耗时自适应：show 的成本随卡片内容长度浮动
        （短消息 ~6.4ms/张、长回复 ~12ms/张），固定批大小要么在小卡片场景
        白白多让几帧，要么在长内容场景仍冻帧。这里用「快则扩容、慢则缩容」
        调整下批上限，本批也逐张检查时间，避免首批连续恢复多张慢卡。

        Args:
            epoch: 恢复链代次。与 self._restore_epoch 不符说明本链已被新一轮
                resize 作废，立即退出，避免多链并存互相清空队列。
        """
        if not self._resize_batch_is_current(epoch):
            return
        # [L2] 链式恢复途中被切到后台：挂起剩余批次，激活时补跑。
        # 不挂起的话，后台页会继续以批间隔的节奏分配 GPU 缓冲，
        # 与前台页的恢复链争抢主线程。
        orchestrator = ResizeOrchestrator.get_instance()
        if not orchestrator.is_current(self):
            orchestrator.mark_paused(self)
            return
        batch_size = max(_RESTORE_BATCH_MIN, min(_RESTORE_BATCH_MAX, self._restore_batch_size))
        timer = QElapsedTimer()
        timer.start()
        end = min(self._restore_batch_idx + batch_size, len(self._restore_queue))
        for i in range(self._restore_batch_idx, end):
            card = self._restore_queue[i]
            try:
                card.set_resize_preview_mode(False)
            except RuntimeError:
                pass
            if timer.elapsed() >= _RESIZE_WORK_MS:
                end = i + 1
                break
        elapsed = timer.elapsed()
        # 自适应：以本批实测耗时调整下一批大小。
        if elapsed < _RESTORE_BATCH_FAST_MS:
            self._restore_batch_size = min(_RESTORE_BATCH_MAX, batch_size + 1)
        elif elapsed > _RESTORE_BATCH_SLOW_MS:
            self._restore_batch_size = max(_RESTORE_BATCH_MIN, batch_size - 1)
        else:
            self._restore_batch_size = batch_size
        self._restore_batch_idx = end
        if end < len(self._restore_queue):
            # 视口内段用 16ms（让出一帧，尽快把用户看到的内容就位）；
            # 越过视口内段后退回 30ms（离屏卡不急，避免与滚动/渲染抢占）
            interval = (
                _RESTORE_INTERVAL_VISIBLE_MS if end < self._restore_visible_count else _RESTORE_INTERVAL_OFFSCREEN_MS
            )
            QTimer.singleShot(interval, lambda: self._process_restore_batch(epoch))
        else:
            self._end_resize_cycle()

    def _sync_single_card_width(self, card, force: bool = True):
        """按当前滚动区 viewport 宽度同步单张卡片宽度（统一宽度来源）。"""
        scroll_area = getattr(self, "chat_scroll_area", None)
        viewport_width = scroll_area.viewport().width() if scroll_area else 0
        try:
            if viewport_width > 0:
                # 用户气泡目标宽全链唯一口径（见 user_bubble_target_width 注释）。
                # 🐛 此处同为 0.06 残留点：滚动同步 / 新增卡片路径会把已按 75%
                # 落定的气泡重新按 94% 撑宽 → 与拖拽路径互相打架。
                if card.role == "user" and not getattr(card, "_user_quote", None):
                    card.sync_width(force=force, target_width=user_bubble_target_width(viewport_width))
                else:
                    card.sync_width(force=force, target_width=max(4, viewport_width - 20))
            else:
                card.sync_width(force=force)
        except RuntimeError:
            pass

    def _scan_chat_layout_once(self) -> Optional[dict]:
        """滚动拍单次全量扫描：一次遍历 chat_layout 产出本拍全部视口判定。

        [#viewport-scan] 收口：原实现里 `_sync_visible_cards_on_scroll` 的卡
        遍历（±200px 缓冲、preview 恢复、宽度同步）与占位死区里
        `_viewport_batch_range` 的批遍历（严格相交、degenerate 探测）在同一
        拍内各扫一遍布局，长对话同拍双 O(N)。本函数把两套口径合并进单次遍历：

        - 卡口径：±200px 缓冲内的 MessageCard → ``visible_ids``（id 集合）、
          ``near_cards``（对象列表，供宽度同步）、``preview_cards``（待就地
          恢复的占位态卡）。
        - 批口径：与视口**严格相交**（无缓冲）的批次闭区间 → ``rng``；全部
          零高（degenerate）或无交集时为 None。批次 idx 取占位映射优先、卡片
          ``_message_index`` 兜底；spacer 无 ``_message_index`` 且无占位映射 →
          跳过（与原 `_viewport_batch_range` 特判一致，不参与 rng 与
          degenerate 判定）。
        - 占位死区：``ph_in_view`` / ``ph_near`` 按批区间与缓冲批数判定；
          ``rng`` 为 None（几何不可用）时两者恒 False，消费方本拍不动作。

        纯读，无副作用：preview 恢复、宽度同步、占位重建等动作全部留给消费方。
        布局传播是异步的（insertWidget / setFixedHeight 后立即读 geometry 是
        旧值），因此**禁止**基于本结果做增量索引维护——只在滚动拍入口做单次
        全量扫描，结果快照存 `self._last_layout_scan` 供同拍内
        `_viewport_batch_range` 复用（拍结束即失效）。

        Returns:
            扫描结果 dict；chat_scroll_area 不可用或遍历异常时 None（调用方
            直接放弃本拍，不更新可视集——对齐原实现几何异常时
            `_viewport_batch_range` 返回 None、占位分支不动作的行为）。
        """
        scroll_area = getattr(self, "chat_scroll_area", None)
        if not scroll_area:
            return None
        try:
            bar = scroll_area.verticalScrollBar()
            viewport_top = bar.value()
            viewport_bottom = viewport_top + scroll_area.viewport().height()
            reading_top, reading_bottom = reading_bounds(self, viewport_top)
            at_bottom = viewport_top > 0 and viewport_top == bar.maximum()
        except Exception:
            return None

        visible_ids: set = set()
        near_cards: list = []
        preview_cards: list = []
        visible_batches: List[int] = []
        question_anchor = None
        degenerate = True
        try:
            for widget, top, height, idx in _chat_layout_geometry(
                self.chat_layout, viewport_top - 200, viewport_bottom + 200, self._batch_placeholders
            ):
                bottom = top + height - 1
                if (
                    (question_anchor is None or at_bottom)
                    and height > 0
                    and bottom >= reading_top
                    and top < reading_bottom
                    and not widget.isHidden()
                ):
                    live_round = getattr(widget, "_question_live_round", None)
                    if live_round is not None and (idx is None or not 0 <= idx < len(self._message_batch) or not self._message_batch[idx]):
                        question_anchor = ("round", live_round)
                    elif idx is not None and idx >= 0:
                        question_anchor = ("batch", idx)
                if idx is not None:
                    if height > 0:
                        degenerate = False
                    if bottom >= viewport_top and top <= viewport_bottom:
                        visible_batches.append(int(idx))
                # 卡口径（±200px 缓冲）：只有 MessageCard 参与
                if isinstance(widget, MessageCard):
                    if bottom < viewport_top - 200 or top > viewport_bottom + 200:
                        continue
                    visible_ids.add(id(widget))
                    near_cards.append(widget)
                    if getattr(widget, "_resize_preview_mode", False):
                        preview_cards.append(widget)
        except Exception:
            return None

        rng = None
        if visible_batches and not degenerate:
            rng = (min(visible_batches), max(visible_batches))
        ph_in_view = False
        ph_near = False
        if self._batch_placeholders and rng is not None:
            try:
                buf = int(self._incremental_visible_batch_count) * int(self._virtual_scroll_buffer)
            except (AttributeError, RuntimeError, TypeError, ValueError):
                buf = 0
            vp_start, vp_end = rng
            # 长会话按可见批次查表，避免滚到底部时逐个扫描所有占位。
            # 乱序布局可能产生很宽的批区间，此时仍遍历较短的占位表。
            slots = self._batch_placeholders
            if vp_end - vp_start + 1 + 2 * max(0, buf) < len(slots):
                ph_in_view = any(i in slots for i in range(vp_start, vp_end + 1))
                if not ph_in_view:
                    ph_near = any(i in slots for i in range(vp_start - buf, vp_start)) or any(
                        i in slots for i in range(vp_end + 1, vp_end + buf + 1)
                    )
            else:
                for ph_idx in slots:
                    if vp_start <= ph_idx <= vp_end:
                        ph_in_view = True
                        break
                    if vp_start - buf <= ph_idx <= vp_end + buf:
                        ph_near = True
        return {
            "visible_ids": visible_ids,
            "near_cards": near_cards,
            "preview_cards": preview_cards,
            "ph_in_view": ph_in_view,
            "ph_near": ph_near,
            "rng": rng,
            "question_anchor": question_anchor,
        }

    def _sync_visible_cards_on_scroll(self):
        """滚动时更新新进入可见区域的卡片

        [T23 改动2] 增量可视集：只对**本拍新进入**视口的卡片跑 sync_width。
        常驻视口内的卡片在上一拍已同步过，宽度不变时重复同步纯属浪费
        （1.4ms/张）。集合每拍整体替换，离开视口的卡自然从集合消失，下次
        再滚入时会再次同步（保证宽度正确）。

        [#viewport-scan] 收口：本拍全部判定（可视集 / preview 恢复 / 占位
        死区分派）由 `_scan_chat_layout_once` 单次遍历产出，消除与
        `_viewport_batch_range` 的同拍双遍历；快照存 `self._last_layout_scan`
        供同拍内嵌套调用（`_restore_placeholders_in_viewport`）复用，拍结束
        即置 None——拍外消费方（timer 路径、回收链）一律走实时遍历兜底。
        """
        if self.__dict__.get("_chat_page_hidden"):
            return
        body = self.__dict__.get("chat_container")
        if body is None:
            body = self.chat_scroll_area.widget()
            if body is None:
                return
        if body.__dict__.get("_scene_pending") and not body._scene_idle.isActive():
            body._scene_idle.start(0)
        self._expand_history_at_viewport()
        landing = self.__dict__.pop("_thumb_release_position", None)
        if landing is not None and landing[0] is self._message_batch:
            idx, offset = landing[1]
            self._restore_batch_ui(idx)
            cards = self._batch_cards[idx] if idx < len(self._batch_cards) else None
            if cards and self._is_widget_alive(cards[0]):
                self._forget_reading_offset()
                card = cards[0]
                self.chat_layout.activate()
                self._viewport_reading_anchor = (card, offset)
                card.installEventFilter(self)
                self._restore_reading_offset()
        scan = self._scan_chat_layout_once()
        if scan is None:
            return
        # 观测：稳态下的并发渲染页 / 复用池占用（内部自带 2s 节流）
        self._log_render_quota("scroll")
        # 滚轮热路径用这份邻近卡片快照重选阅读锚点，避免每个输入事件都从
        # 布局首项遍历整个长会话。仅保留当前视口及 200px 缓冲范围内的卡片。
        self._scroll_anchor_candidates = scan["near_cards"]
        self._last_layout_scan = scan
        edge = self.__dict__.get("_question_edge")
        anchor = scan.get("question_anchor")
        pinned = self.__dict__.get("_jump_reading_card")
        if edge is not None and pinned is not None and self._is_widget_alive(pinned):
            edge.set_reading(pinned._round_index)
        elif edge is not None and self.__dict__.get("_pending_scroll_to_index") is None and anchor is not None:
            kind, value = anchor
            edge.set_reading(value if kind == "round" else self._get_user_round_index_for_batch_index(value))

        prev_visible = self._last_visible_card_ids

        # [PERF] 恢复链改为时间预算分批后，离屏卡就位比旧「20 张/30ms」慢。
        # 滚动进入视口的卡片若还停在 preview 占位态，就地立即恢复并从队列
        # 摘除，避免用户滚过去看到一片空白（分批换来的平滑不该由可见区买单）。
        # [#resize-long-list] 不再要求 _restore_queue 非空：离屏占位卡在
        # 收口（_end_resize_cycle）后仍存在，是唯一的恢复通道。
        for card in scan["preview_cards"]:
            self._restore_card_now(card)

        # [T23] 已在上一拍视口内的卡片：宽度已同步且未发生 resize，跳过。
        # 🐛 修复：必须用 viewport 宽度直接推算 target（_sync_single_card_width），
        # 不能走 card.sync_width()（内部用 parent.width()）——
        # chat_container 会被偏大的卡片最小宽撑宽，parent 返回旧大值 → 循环。
        # 滚动入视口时用 parent 推算会持续覆盖掉 resize 已修正的正确宽度。
        for card in scan["near_cards"]:
            if id(card) in prev_visible:
                continue
            self._sync_single_card_width(card)

        self._last_visible_card_ids = scan["visible_ids"]

        # 当前可见的占位优先。连续滚动时提前两屏准备前方的页面，
        # 给建卡、排版和首帧合成留出时间。拖动滑块仍只在松开后展开。
        bar = self.chat_scroll_area.verticalScrollBar()
        top = bar.value()
        previous = self.__dict__.get("_history_prefetch_top", top)
        self._history_prefetch_top = top
        if scan["ph_in_view"]:
            restored = self._restore_placeholders_in_viewport()
            # 已经追到冷页时也保留下一拍的补给机会。懒队列消费后会重新检查输入方向。
            if (
                body.__dict__.get("_retained_handoff") and top != previous and not bar.isSliderDown()
                and (motion := self.__dict__.get("_history_motion"))
                and self.__dict__.get("_history_continued") is not motion
            ):
                direction = 1 if top > previous else -1
                height = self.chat_scroll_area.viewport().height()
                fast = self._history_lookahead(height, direction) > 2 * height
                scene = body.__dict__.get("_session_scene")
                replayed = (
                    not restored
                    and not self._pending_lazy_cards
                    and body.__dict__.get("_scene_rows")
                    and scene is not None
                    and scene.active
                    and scene.prepared
                )
                # 回放中的占位始终与视口相交。普通滚速也要为前方未排版的回复留出首帧时间。
                if fast or (replayed and motion[1] * direction < 0 and time.monotonic() - motion[0] <= 0.1):
                    from .widgets.history_prefetch import continue_input

                    if fast and replayed:
                        self._restore_placeholders_in_viewport(ahead=direction)
                    self._history_continued = motion
                    continue_input(self, direction, motion, fast=fast)
        elif scan["ph_near"]:
            if (
                top != previous
                and not bar.isSliderDown()
                and self._has_recent_user_scroll_input()
                and not self._pending_lazy_cards
            ):
                direction = 1 if top > previous else -1
                motion = self.__dict__.get("_history_motion")
                height = self.chat_scroll_area.viewport().height()
                fast = bool(motion and self._history_lookahead(height, direction) > 2 * height)
                if fast and body.__dict__.get("_scene_replay"):
                    from .widgets.history_scene import reserve_mixed_rows

                    reserve_mixed_rows(self, scan["rng"])
                paired = fast and bool(body.__dict__.get("_retained_handoff"))
                # 两张连续冷页共用一次布局提交，插回时仍逐张检查索引和槽位。
                with _defer_placeholder_layout(self) if paired else contextlib.nullcontext():
                    restored = self._restore_placeholders_in_viewport(ahead=direction)
                    if restored and fast and self.__dict__.get("_history_continued") is not motion:
                        from .widgets.history_prefetch import continue_input

                        self._history_continued = motion
                        continue_input(self, direction, motion, fast=paired)
            self._virtual_scroll_timer.start()

        # 扫描结果只覆盖替换前的卡片。借用旧网页前必须重查最新布局。
        self._last_layout_scan = None
        # 同一轮布局后尽早发出正文，避免先重绘一次还未提交的卡片。
        if (
            body.__dict__.get("_retained_handoff") and self._pending_lazy_cards
            and top != previous and self._has_recent_user_scroll_input()
            and not self.__dict__.get("_thumb_dragging") and not self._is_jump_in_flight()
            and (timer := self.__dict__.get("_lazy_batch_timer")) is not None
            and timer.isActive() and timer.interval() == 0
            and self._is_lazy_render_page_active() and not self._loading_session
        ):
            timer.stop()
            self._process_next_lazy_batch()

    def _restore_card_now(self, card):
        """把卡片从恢复队列摘除并就地退出 preview（滚动即时命中路径）。

        队列里已移除的卡片不会被恢复链重复处理；链读到空/走完剩余项时
        照常经 _end_resize_cycle 收口，不受影响。
        """
        try:
            self._restore_queue.remove(card)
        except ValueError:
            pass
        try:
            card.set_resize_preview_mode(False)
        except RuntimeError:
            pass

    def _register_tool_reload_notice(self):
        """注册工具热重载风险通知监听（进程级一次，多窗口只注册首个）

        PluginToolWatcher 检测到插件工具目录变更并完成重扫后，后台线程触发
        listener → 桥接信号 QueuedConnection 到主线程 → 显示非阻塞提醒。
        仅 watcher 轮询路径触发；启动对齐 / 插件启停的重扫不触发（用户已知情）。
        """
        if OpenAIChatToolWindow._tool_reload_notice_registered:
            return
        OpenAIChatToolWindow._tool_reload_notice_registered = True
        try:
            from .dependencies import subscribe_tool_reloads

            if tool_window._tool_reload_notice_bridge is None:
                tool_window._tool_reload_notice_bridge = _ToolReloadNoticeBridge()
                tool_window._tool_reload_notice_bridge.notified.connect(OpenAIChatToolWindow._on_tool_reload_notice)
            if not subscribe_tool_reloads(tool_window._tool_reload_notice_bridge.reloaded.emit):
                OpenAIChatToolWindow._tool_reload_notice_registered = False
                return
            logger.debug("[ToolReloadNotice] 工具热重载风险通知监听已注册")
        except Exception as e:
            logger.warning(f"[ToolReloadNotice] 注册热重载监听失败: {e}")
            OpenAIChatToolWindow._tool_reload_notice_registered = False

    @staticmethod
    def _on_tool_reload_notice():
        """工具更新不打断输入，短时间内多次保存只显示一条提醒。"""
        try:
            from .qt.info_bar import InfoBarIcon

            cfg = base_settings()
            if not cfg.tool_reload_risk_notice.value:
                return  # 用户已选择「不再提醒」
            # 找主窗口作 parent（Tab 管理器优先，否则首个存活窗口）
            parent = TabManagerWindow.get_instance()
            if parent is None:
                for win in window_registry.alive_window_instances():
                    if not getattr(win, "_is_destroyed", False):
                        parent = win
                        break
            if parent is None:
                return
            for notice in parent.findChildren(InfoBar, options=Qt.FindDirectChildrenOnly):
                if notice.property("toolReloadNotice") and not notice.isHidden():
                    return
            bar = InfoBar(
                InfoBarIcon.INFORMATION,
                "工具已更新",
                "新对话启用新版。",
                position=InfoBarPosition.TOP,
                duration=8000,
                parent=parent,
            )
            bar.setProperty("toolReloadNotice", True)
            bar.titleLabel.setWordWrap(False)
            mute = PushButton("不再提醒", bar)
            mute.setAccessibleName("不再提醒工具更新")
            bar.contentLabel.setToolTip("历史记录中的工具调用可能与新版不同。")

            def disable_notices():
                cfg.set(cfg.tool_reload_risk_notice, False, save=True)
                bar.close()

            mute.clicked.connect(disable_notices)
            bar.addWidget(mute)
            bar.show()
        except Exception as e:
            logger.warning(f"[ToolReloadNotice] 显示提醒失败: {e}")

    @classmethod
    def _win_alive(cls, win, attr: str = "") -> bool:
        """热重载广播循环的窗口存活探测（防残骸实例阻断整个广播）

        _instances 可能残留两类残骸：C++ 对象已 deleteLater 但 wrapper 仍在列表、
        以及未完成 super().__init__ 的半成品。对它们做属性探测（hasattr /
        读 _is_destroyed）会抛 RuntimeError——而广播循环的存活判断位于 try 之外，
        一个残骸即中断 _on_plugin_hot_reload 整个槽，后续所有刷新分支（命令
        卡片/快捷键/输入区插件按钮/内容块重绘/各设置卡）静默失效（PyQt slot
        吞异常无感知）。统一在此拦截，残骸仅跳过自身，不影响其余窗口。
        attr 非空时附带探测该属性存在性（hasattr 对残骸同样会炸）。
        """
        try:
            if win._is_destroyed:
                return False
            return not attr or hasattr(win, attr)
        except (RuntimeError, AttributeError):
            return False

    @staticmethod
    def _reload_failure_detail(receipt: dict) -> str:
        """把热重载回执的机读原因翻成可操作提示，不暴露源码或异常正文。"""
        labels = {
            "import_changed": "模块顶层导入改变",
            "initialization_changed": "模块初始化语句改变",
            "definition_changed": "删除或更换了原有定义",
            "definition_removed": "删除了运行中的定义",
            "name_conflict": "新增名称与已有名称冲突",
            "cross_plugin_import": "跨插件导入未通过已声明服务",
            "import_in_use": "移除的导入仍被使用",
            "import_unavailable": "导入的模块尚未就绪",
            "definition_rejected": "定义无法在线替换",
            "callback_signature_changed": "回调参数签名改变",
            "dataclass_field_changed": "数据类字段改变",
            "closure_changed": "回调捕获变量改变",
            "unsupported_initializer": "模块初始化表达式不支持在线更新",
            "migration_rejected": "实例迁移被拒绝",
            "syntax_error": "源码语法错误",
            "missing_service": "服务契约缺失",
        }
        parts = []
        file = str(receipt.get("file") or "").strip()
        reason = str(receipt.get("reason_detail") or "") or str(receipt.get("reason") or "")
        if file:
            line = receipt.get("line")
            if line and reason == "definition_removed":
                parts.append(f"{file}（旧版第 {line} 行）")
            else:
                parts.append(f"{file}:{line}" if line else file)
        label = labels.get(reason, "")
        if label:
            parts.append(label)
        if reason == "definition_removed" and receipt.get("symbol"):
            parts.append(receipt["symbol"])
        return " ".join(parts)

    def _show_reload_status(self, name):
        """同一插件只显示一次失败提示，恢复或卸载时自动清掉。"""
        from .dependencies import plugin_catalog

        snapshot = plugin_catalog.runtime_snapshot(name) or {}
        components = snapshot.get("components", {})
        states = {components.get(key) for key in ("services", "ui")}
        parent = TabManagerWindow.get_instance() or self.window()
        existing = next(
            # 提示条直接挂在宿主下。普通保存不需要为此遍历所有历史消息及其子控件。
            (
                bar
                for bar in parent.findChildren(InfoBar, options=Qt.FindDirectChildrenOnly)
                if bar.property("reloadPlugin") == name and bar.isVisible()
            ),
            None,
        )
        from drifox_zero.loaders.live_source import reload_status

        receipt = reload_status(name)
        title = f"{name} 热重载未生效"
        if "failed" in states:
            text = "组件未能加载。请在插件设置中查看详情。"
        elif receipt.get("state") == "partial" and receipt.get("pending"):
            title = f"{name} 部分更新已生效"

            def files(paths):
                first = paths[0].rsplit("/", 1)[-1]
                return first if len(paths) == 1 else f"{first} 等 {len(paths)} 个文件"

            text = f"已更新 {files(receipt['applied'])}。{files(receipt['pending'])} 仍用旧版。"
        elif "retained" in states or receipt.get("state") == "retained" or receipt.get("error_type"):
            detail = self._reload_failure_detail(receipt)
            if receipt.get("reason") == "definition_removed":
                text = f"{detail}。重启 DriFox 后删除才会生效，或恢复原定义后保存重试。"
            elif detail:
                text = f"{detail}，正在使用旧版。修正后保存重试，或重启 DriFox。"
            else:
                text = "正在使用旧版。修正代码后保存可重试。"
        else:
            if existing is not None:
                existing.close()
            return
        if existing is not None:
            if existing.titleLabel.text() == title and existing.contentLabel.text() == text:
                return
            existing.close()
        bar = InfoBar.warning(
            title, text, parent=parent, duration=10000, position=InfoBarPosition.TOP
        )
        bar.setProperty("reloadPlugin", name)

    def _on_plugin_hot_reload(self, result: dict):
        """插件热更新完成时的回调（watchfiles 自动触发）

        多窗口广播：遍历所有窗口实例，逐一失效命令卡片缓存。
        如有窗口当前命令卡片可见，立即重建内容。
        """
        if not hasattr(self, "backend") or not self.backend:
            return

        if result.get("agent_runtimes"):
            picker = self.__dict__.get("_model_selector_card_content")
            if picker is not None and not sip.isdeleted(picker) and picker.isVisible() and picker.showing_params:
                self._show_model_params_in_picker()

        def check_input():
            if result.get("ui") or result.get("_plugin_name") == "qt_frontend":
                from .live_ui import schedule_input_check

                window = TabManagerWindow.get_instance()
                if window is not None and result.get("_plugin_name") == "qt_frontend":
                    window.enable_desktop_state()
                schedule_input_check(window, result.get("_plugin_name") or "ui")

        # 窗口级去重：plugin_changed 广播到全部 backend 实例（多窗口各一个 backend），
        # 同一事件每个窗口各执行一遍。类级指纹 + 10s 短窗抑制：只让首个窗口
        # 执行完整刷新链路（其内部遍历 _instances 覆盖所有窗口），其余窗口直接跳过。
        _fingerprint = repr(sorted(result.items()))
        _now = time.time()
        if (
            _fingerprint == window_registry.last_hot_reload_fingerprint
            and _now - OpenAIChatToolWindow._last_hot_reload_at < 10.0
        ):
            # 相同组件连续保存也要检查，不能受十秒刷新去重影响。
            check_input()
            return
        window_registry.last_hot_reload_fingerprint = _fingerprint
        OpenAIChatToolWindow._last_hot_reload_at = _now
        # 热重载性能定位（主线程同步执行整段）：分段计时，只在总耗时 >=30ms 时落一行
        _t0 = time.perf_counter()
        _marks: list = []

        def _mark(name: str) -> None:
            _marks.append((name, time.perf_counter()))

        # 常规成功不打断输入，只在失败或保留旧版时提示。
        logger.debug(
            f"[HotReload] plugin reloaded: agents={result.get('agents', 0)}, "
            f"commands={result.get('commands')}, themes={result.get('themes')}, "
            f"skills={result.get('skills')}, mcp={result.get('mcp')}, "
            f"ui={result.get('ui')}"
        )

        # UI 插件可能注册了浮动卡片命令，需要一并失效命令缓存
        needs_invalidation = (
            result.get("commands") or result.get("skills") or result.get("agents", 0) > 0 or result.get("ui")
        )

        # 广播给所有窗口实例
        for win in list(window_registry.alive_window_instances()):
            if not OpenAIChatToolWindow._win_alive(win, "_command_card"):
                continue

            if needs_invalidation:
                # 使用 refresh_if_visible 替代原先的 invalidate_cache + show_card
                # 修复点：
                # 1. 原代码强制调用 show_card(query) 会触发 _reset_detail_mode()，
                #    导致用户正在查看的 detail 模式参数提示突然消失
                # 2. 原代码从 input_area.toPlainText() 提取 query 会覆盖当前的过滤上下文
                # refresh_if_visible 在 detail 模式下保留参数视图，列表模式下保留过滤
                try:
                    win._command_card.refresh_if_visible()
                except (RuntimeError, AttributeError):
                    # 多窗口竞态：窗口已被销毁
                    pass
        _mark("命令卡片")

        # 命令变更：同步刷新快捷键绑定
        if result.get("commands"):
            # ⚠️ 不能用 _window_shortcut_cache.clear() 代替：那只丢 Python 引用，
            # C++ QShortcut 仍留在 QShortcutMap，重建后同键序列多套 → Qt 判
            # ambiguous → activated() 永不触发（快捷键全灭，仅重启可恢复）。
            OpenAIChatToolWindow._destroy_all_command_shortcuts()
            for win in list(window_registry.alive_window_instances()):
                if not OpenAIChatToolWindow._win_alive(win):
                    continue
                try:
                    win._register_command_shortcuts(force=True)
                except (RuntimeError, AttributeError):
                    pass
            logger.debug("[HotReload] 命令快捷键已重建（先销毁旧 QShortcut 再注册）")
        _mark("快捷键重建")
        # UI 插件增删：重建输入区插件按钮（幂等；未注册任何按钮时零渲染）
        # ⚠️ 本分支不重建命令快捷键（命令表没变）；只有上面的 commands 分支才重建。
        #
        # ★ 刷新动作一律**无条件**执行（2026-09 教训）：曾用「槽位溯源」推导该
        # 刷哪些位置——热重载是异步广播 + 多入口 + 可重入的，跨调用的「卸前/装后」
        # 槽位快照必然与真实时序错位，表现为「有时刷新、有时不刷、卸载后残留」。
        # 精准化只保留在**无状态可判定**的位置：右侧工作台页按插件归属定向重建
        # （见下方 refresh_workbench(force_plugin=...)）。
        _ui_plugin_name = (result.get("_plugin_name") or "").strip()
        if _ui_plugin_name:
            try:
                self._show_reload_status(_ui_plugin_name)
            except Exception as exc:  # 通知不可用不能阻断已有视图刷新
                logger.debug(f"[HotReload] 无法显示重载状态 {exc}")
        if result.get("ui"):
            if _ui_plugin_name:
                logger.debug(f"[HotReload] UI 刷新: plugin={_ui_plugin_name}")
            for win in list(window_registry.alive_window_instances()):
                if not OpenAIChatToolWindow._win_alive(win):
                    continue
                try:
                    win._build_plugin_input_buttons()
                except (RuntimeError, AttributeError):
                    pass
                # 补装标题栏新注册项并重挂托盘，已同步的标签保持原位。
                try:
                    win._rebuild_titlebar_widgets()
                except (RuntimeError, AttributeError):
                    pass
            _mark("输入区/标题栏")
            from .ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().refresh_custom_blocks(_ui_plugin_name)
            _mark("消息卡片调度")
            # ★ 右侧工作台插件页重建：ui 热重载后 registry 已更新，但面板
            # widget 是构建时快照，(page_id, label) 签名不变会被 sync_plugin_pages
            # 短路跳过——强制销毁重建，常驻插件页（工作树/文件树/自注册 tab）
            # 才真正换用新代码。下一帧执行，避开广播栈内重建。
            # ★ 精准且无状态：按**插件归属**定向重建（面板就地记录每页归属），
            # 其余插件页原样保留，不丢滚动位置/展开项/输入草稿。插件名缺失
            # （全量/合并重载）时退化为 force=True 全量重建。
            try:
                _tmw = TabManagerWindow.get_instance()
                if _tmw is not None:
                    _kw = {"force_plugin": _ui_plugin_name} if _ui_plugin_name else {"force": True}
                    QTimer.singleShot(0, lambda _kw=_kw: _tmw.refresh_workbench(**_kw))
            except Exception:
                pass
            # 欢迎卡片插件 tab 刷新不在此处兜底：任何 ui 组件变更（哪怕只动
            # input_button）都会进本分支，无条件刷会让每个窗口的欢迎卡片
            # QWebEngineView 重建一次（100-500ms/个，正显示欢迎卡片的窗口
            # 肉眼可见闪一下），且与 registry 自身的调度双刷。
            # 判定交给 registry：load_plugin 按 before_tabs/after_tabs、
            # unload_plugin 按 had_welcome_tabs 精准触发 _schedule_welcome_refresh
            # （带 debounce），插件不占 welcome 槽位时零刷新。
            # toggle-window 可能被用户插件覆盖 → 同步更新全局热键
            try:
                from .tray_manager import TrayManager

                tray = TrayManager.get_instance()
                tray._setup_global_hotkey()
            except Exception:
                pass
            _mark("工作台调度/全局热键")

        # 主题变更：刷新主题下拉列表（settings popup 全局单例，只刷一次）
        if result.get("themes"):
            for win in list(window_registry.alive_window_instances()):
                if not OpenAIChatToolWindow._win_alive(win):
                    continue
                try:
                    if not hasattr(win, "_settings_popup") or not win._settings_popup:
                        continue
                    win._settings_popup.refresh_theme_options()
                    break
                except (RuntimeError, AttributeError):
                    pass
            logger.debug("[HotReload] settings theme dropdown refreshed")

        _mark("设置卡族")
        # 服务商变更：刷新添加服务商卡片墙（provider 插件热装/卸载后注册表
        # 已更新，但卡片墙是构建时快照；refresh_provider_wall 内部按视图
        # 状态判定，非 picker 视图/卡片未打开时零成本）
        # 保留缺少组件回执的旧通知。明确未变更服务商时不重建打开的选择页。
        if result.get("providers", True):
            try:
                from .widgets.cards.global_card_controller import get_global_card_controller

                _cc = get_global_card_controller()
                if _cc is not None:
                    _cc.refresh_provider_wall()
            except (RuntimeError, AttributeError):
                # 多窗口竞态：窗口/卡片已被销毁
                pass

        # UI 组件变更：热重载可能已强制删除 UI 插件卡片，
        # 检查并恢复输入区（兜底：防止 _on_system_card_closed 回调链断裂）
        if result.get("ui"):
            for win in list(window_registry.alive_window_instances()):
                if not OpenAIChatToolWindow._win_alive(win):
                    continue
                try:
                    if not getattr(win, "_system_cards_open", False):
                        # 系统卡片未处于打开状态，无需恢复
                        continue
                    if not hasattr(win, "_card_manager") or not hasattr(win, "_window_id"):
                        continue
                    cm = win._card_manager
                    wid = win._window_id
                    # 检查是否所有系统卡片都已关闭
                    all_closed = True
                    for cid in list(getattr(win, "_system_card_ids", set())):
                        if cm.is_card_visible(cid, wid):
                            all_closed = False
                            break
                    if all_closed:
                        win._on_system_card_closed("hot_reload_restore")
                        logger.debug("[HotReload] UI 组件变更后兜底恢复输入区")
                except (RuntimeError, AttributeError):
                    pass
            logger.debug("[HotReload] UI 组件变更后系统卡片状态检查完成")

            # Tab 模式下刷新共享 Launcher（热重载可能新增 / 卸载了 UI 插件）
            # ★ 不加 isVisible() 门槛：隐藏窗口的 titleBar tab / 工作区页同样
            # 需要同步（刷新链幂等），否则隐藏期间重载的插件在重新显示后仍是旧版。
            try:
                _tm = TabManagerWindow.get_instance()
                if _tm is not None:
                    _tm._update_shared_launcher()
            except Exception:
                logger.exception("[HotReload] 刷新共享 Launcher 异常")
            logger.debug("[HotReload] UI 插件列表已刷新")

        # 放在工作台等延迟重建任务之后入队，避免读到旧布局。
        check_input()
        # 热重载性能分段汇总（主线程占用；只记 >=30ms，避免刷日志）
        _t_end = time.perf_counter()
        _total_ms = (_t_end - _t0) * 1000
        if _total_ms >= 30.0:
            _prev = _t0
            _seg = []
            for _name, _t in _marks:
                _seg.append(f"{_name}={(_t - _prev) * 1000:.0f}ms")
                _prev = _t
            _seg.append(f"尾部={(_t_end - _prev) * 1000:.0f}ms")
            logger.info(f"[HotReload-Perf] 广播总耗时 {_total_ms:.0f}ms（{', '.join(_seg)}）")

    def _on_input_area_height_changed(self):
        """输入框高度变化时同步调整卡片高度

        textChanged 触发的路径已由 input_area._adjust_height_to_content()
        内部一次完成（只动输入框高度，父卡片由布局自动撑大，无抖动）。
        此函数仅作为入口，实际工作转发给 _adjust_height_to_content，
        避免在两处各自手动 setFixedHeight 父卡片导致重复布局重算。
        """
        if not hasattr(self, "input_area"):
            return
        if getattr(self, "_is_destroyed", False):
            return
        try:
            self.input_area._adjust_height_to_content()
        except Exception:
            pass

    def handle_recommended_question(self, content: str, action: str):
        if action == "ask":
            self._clear_input_area()
            self.send_preset_question(content)
        elif action == "session":
            # session_id 直接就是 content
            session_id = content.strip()
            tm = TabManagerWindow.get_instance()
            if tm is None or not tm.defer_session_activation(session_id):
                self._switch_to_session_by_id(session_id)
        elif action == "session_ref":
            try:
                reference = json.loads(content)
            except Exception:
                logger.warning("[welcome] 会话引用数据无效")
                return
            if isinstance(reference, dict) and reference.get("session_id"):
                self._on_session_selected(
                    {
                        "session_id": str(reference["session_id"]),
                        "name": str(reference.get("title") or "历史会话"),
                    }
                )
        elif action == "draft":
            # 追加到末尾，不覆盖选区、附件或用户已有的草稿，也不直接发送。
            from PyQt5.QtGui import QTextCursor

            cursor = self.input_area.textCursor()
            cursor.movePosition(QTextCursor.End)
            cursor.insertText(("\n" if cursor.positionInBlock() else "") + content)
            self.input_area.setTextCursor(cursor)
            self.input_area.setFocus()
        elif action == "workbench_history":
            # 欢迎卡片「全部」快捷按钮：直开右侧工作台并跳转「历史会话」页签
            self._open_workbench_history()
        else:
            # 插件注册的自定义欢迎动作（如 marketplace-recommend 的点击安装）：
            # 无人接手则静默忽略，保持旧行为
            from .ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().dispatch_welcome_action(
                action,
                content,
                {"window_id": self._window_id, "main_widget": self},
            )

    @pyqtSlot(str, str)
    def _on_project_url_import_result(self, file_path: str, error: str):
        """后台下载完成后的回调（主线程执行）"""
        thread = self.sender()
        progress = self.__dict__.get("_project_downloads", {}).pop(thread, None)
        if self._qt_widget_alive(progress):
            progress.close()
        try:
            if error:
                InfoBar.error(
                    title="下载失败",
                    content=error,
                    duration=4000,
                    parent=TabManagerWindow.get_instance() or self.window(),
                )
                return
            if self._do_import_project_archive(file_path):
                self._refresh_project_selector()
                self._notify_history_data_changed()
        finally:
            # 仅清理本次下载实际创建的文件，不按用户选择或拖入的压缩包路径推断归属。
            if isinstance(thread, _ProjectUrlImportThread) and thread.download_path is not None:
                try:
                    thread.download_path.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning(f"清理项目下载缓存失败: {exc}")

    def _ensure_temp_workdir(self, project: str) -> str:
        """确保项目有临时工作目录

        默认位于「设置 → 通用 → 默认项目目录」（内置默认 ~/.drifox/workspaces）；
        指定 DRIFOX_DATA_DIR 时随该实例隔离。
        """
        try:
            base = self._default_workspaces_dir()
            directory = base / project
            if (
                not project
                or directory.parent != base
                or project in {".", ".."}
                or directory.resolve().parent != base.resolve()
            ):
                raise ValueError("请使用有效的项目目录名，或选择工作区")
            temp_dir = str(directory)
            os.makedirs(temp_dir, exist_ok=True)
            self._current_workdir[project] = temp_dir

            # 设定为项目工作目录
            try:
                if self.backend and self.backend.memory_manager:
                    self.backend.memory_manager.set_working_directory(project, temp_dir)
            except Exception as e:
                logger.warning(f"[MainWidget] Failed to persist temp workdir: {e}")

            # 刷新右侧工作台「工作树」页，使新增的根目录立即可见
            try:
                from .widgets.tab_manager_window import TabManagerWindow

                tm = TabManagerWindow.get_instance()
                if tm is not None:
                    tm.refresh_workbench()
            except Exception as e:
                logger.warning(f"[MainWidget] Failed to refresh worktree page: {e}")

            logger.info(f"[MainWidget] Created temp workdir for '{project}': {temp_dir}")
            return temp_dir
        except Exception as e:
            logger.warning(f"[MainWidget] Failed to create temp workdir: {e}")
            return ""

    def _ensure_temp_page_workdir(self) -> str:
        """临时对话页专用工作目录：{app_data}/tmp-sessions/{window_id}/

        - 不入 DB（不调 memory_manager.set_working_directory）
        - 不写 _current_workdir 实例缓存（避免项目切换/团队同步误读）
        - 窗口关闭时整目录删除；崩溃残留由启动清扫兜底
        - 每次同步刷新归属文件（pid + 进程启动时间），供跨进程清扫判活
        """
        try:
            window_id = str(self._window_id)
            # mkdir 前先登记：后台启动清扫并发枚举时不得清掉本进程刚建的目录
            _live_temp_window_ids.add(window_id)
            # 绝对路径：开发环境 get_app_data_dir() 返回相对 .drifox，workdir 会
            # 直接作为工具/子进程 cwd，相对路径依赖进程 cwd，换启动目录即失效
            temp_dir = os.path.abspath(str(base_paths.get_app_data_dir() / "tmp-sessions" / window_id))
            os.makedirs(temp_dir, exist_ok=True)
            self._write_temp_owner(window_id)
            if self.backend and self.backend.tool_resources:
                self.backend.tool_resources.set_workdir(temp_dir)
            return temp_dir
        except Exception as e:
            logger.warning(f"[MainWidget] 创建临时页工作目录失败: {e}")
            return ""

    @staticmethod
    def _temp_owner_dir() -> Path:
        """临时页目录归属登记目录（放在工作目录之外，不污染用户文件）"""
        return base_paths.get_app_data_dir() / "tmp-sessions" / ".owners"

    @classmethod
    def _write_temp_owner(cls, window_id: str) -> None:
        """登记临时页目录归属：pid + 进程启动时间

        单实例开关默认关闭，多开/调试时另一进程的首窗清扫会遍历
        tmp-sessions —— 没有归属信息就只能盲删，正在用的临时页目录
        会被清空。psutil 不可用时 create_time 记 0（仅按 pid 判活）。

        UI 线程只先落 pid（psutil 首次调用阻塞 55~156ms）；create_time 未就绪时
        由后台线程算好后回填（见 _fill_temp_owner_create_time）。
        """
        try:
            import json
            import time

            pid = os.getpid()
            owner_dir = cls._temp_owner_dir()
            owner_dir.mkdir(parents=True, exist_ok=True)
            with _temp_owner_write_lock:
                create_time = _prepare_temp_owner_create_time(window_id)
                payload = {
                    "pid": pid,
                    "create_time": float(create_time or 0.0),
                    "ts": time.time(),
                }
                _atomic_write_text(owner_dir / f"{window_id}.json", json.dumps(payload))
        except Exception as e:
            logger.warning(f"[MainWidget] 写临时页归属文件失败: {e}")

    @staticmethod
    def _pid_alive(pid: int, expect_create: float = 0.0) -> bool:
        """进程是否仍存活；给 expect_create 时同时比对启动时间（防 pid 复用）

        Windows 上不得用 os.kill(pid, 0) 判活：CPython 的 nt 实现把它
        当 TerminateProcess，会直接杀掉目标进程。
        """
        if not pid or pid <= 0:
            return False
        try:
            import psutil

            if not psutil.pid_exists(pid):
                return False
            if not expect_create:
                return True
            return abs(float(psutil.Process(pid).create_time()) - expect_create) <= 2.0
        except Exception:
            pass
        try:
            if sys.platform == "win32":
                import ctypes
                from ctypes import wintypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.OpenProcess.restype = wintypes.HANDLE
                handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
                if not handle:
                    return False
                try:
                    code = wintypes.DWORD()
                    if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                        return True  # 无法判定 → 保守保留
                    return code.value == 259  # STILL_ACTIVE
                finally:
                    kernel32.CloseHandle(handle)
            os.kill(pid, 0)
            return True
        except Exception:
            return True  # 无法判定 → 保守保留，宁留残留不误删

    @classmethod
    def _temp_owner_alive(cls, window_id: str) -> bool:
        """临时页目录的归属进程是否仍存活（无归属文件 → False）"""
        try:
            import json

            owner_file = cls._temp_owner_dir() / f"{window_id}.json"
            if not owner_file.is_file():
                return False
            data = json.loads(owner_file.read_text(encoding="utf-8"))
            return cls._pid_alive(int(data.get("pid") or 0), float(data.get("create_time") or 0.0))
        except Exception:
            return False

    @staticmethod
    def _rmtree_force(path) -> bool:
        """删除目录树（清只读位重试），返回是否彻底删除

        git 对象默认带只读属性，Windows 上裸 rmtree 会 WinError 5 静默失败，
        只留下 .git/objects 空壳 —— 历史清扫日志报「已删除 N 个」而目录仍在
        的根因。
        """
        import shutil
        import stat as _stat

        def _retry(func, failed_path, _excinfo):
            try:
                os.chmod(failed_path, _stat.S_IWRITE)
                func(failed_path)
            except OSError:
                pass

        try:
            shutil.rmtree(path, onexc=_retry)
            return not os.path.exists(path)
        except Exception:
            return False

    @staticmethod
    def _cleanup_orphan_temp_pages(skip_ids: set[str] | None = None):
        """启动清扫：删除归属进程已死的临时页残留目录

        临时页目录本应随窗口关闭删除；崩溃/强杀会残留。归属文件
        （.owners/<window_id>.json）记录的进程仍存活时跳过：单实例默认
        关闭，另一个实例启动时不得清空本实例正在用的临时工作目录。
        skip_ids: 调用方进程自己的窗口 id（后台清扫与本进程新建临时页并发时保护）；
        本进程已登记的临时页窗口（_live_temp_window_ids）自动并入跳过集合。
        """
        try:
            skip = set(skip_ids or ())
            skip.update(_live_temp_window_ids)
            base = base_paths.get_app_data_dir() / "tmp-sessions"
            if not base.is_dir():
                return
            removed = 0
            kept = 0
            failed = 0
            for child in list(base.iterdir()):
                if not child.is_dir() or child.name == ".owners":
                    continue
                if child.name in skip or OpenAIChatToolWindow._temp_owner_alive(child.name):
                    kept += 1
                    continue
                if OpenAIChatToolWindow._rmtree_force(child):
                    removed += 1
                else:
                    failed += 1
            # 清孤儿归属文件 + 空 .owners 目录
            owner_dir = base / ".owners"
            if owner_dir.is_dir():
                for owner_file in list(owner_dir.iterdir()):
                    if not (base / owner_file.stem).is_dir():
                        try:
                            owner_file.unlink()
                        except OSError:
                            pass
                try:
                    if not any(owner_dir.iterdir()):
                        owner_dir.rmdir()
                except OSError:
                    pass
            if removed or kept or failed:
                logger.info(
                    f"[MainWidget] 启动清扫：删除 {removed} 个临时页残留目录"
                    + (f"，保留 {kept} 个存活页（归属进程在跑）" if kept else "")
                    + (f"，{failed} 个删除失败（文件被占用）" if failed else "")
                )
        except Exception as e:
            logger.warning(f"[MainWidget] 启动清扫临时页目录失败: {e}")

    def _on_title_edit_finished(self):
        """标题编辑完成 - 保存用户编辑的标题"""
        new_title = self.title_edit.text().strip()
        if not new_title:
            return
        self._save_edited_title(new_title)

    def _save_edited_title(self, new_title: str):
        """保存用户编辑的标题"""
        session = self.session_manager.get_current_session()
        new_title = new_title.strip()
        if len(new_title) > 512:
            self.title_edit.setText(self._get_session_display_title(session))
            InfoBar.warning("标题未保存", "标题不能超过 512 个字符。", parent=self.window())
            return
        target_sid = str(getattr(session, "session_id", "") or "") or self._current_session_id
        # 草稿创建时就有 ID。仅当历史确实没有该记录时，才把改名留到首次保存。
        try:
            if target_sid and not getattr(session, "is_temp", False):
                history = _mw_attr(self, "history_manager")
                header = getattr(history, "get_session_header", None)
                saved = (
                    header(target_sid, allow_full_read=False) is not None
                    if callable(header)
                    else self._current_session_id
                )
                if saved:
                    if self._rename_history_session_by_id(target_sid, new_title):
                        return
                    raise OSError("历史记录未能改名")
                if history and history.is_archiving(target_sid):
                    raise OSError("会话正在归档")
            if session:
                _edit_session(self, session, "rename", title=new_title, manual=True)
                session.set_user_edited_title(True)
                session.set_topic_summary(new_title)
        except Exception:
            logger.exception("[Title] 会话改名失败")
            self.title_edit.setText(self._get_session_display_title(session))
            InfoBar.warning("标题未保存", "请稍后重试。", parent=self.window())
            return

        self.title_edit.setText(new_title)
        self._publish_team_title(new_title, overwrite=True)

        # 同步对话框窗口标题（便于 Windows 任务栏区分各窗口）
        self._sync_dialog_title()
        # 通知历史页 / 欢迎卡 / 其他窗口刷新标题
        self._notify_history_data_changed()

    @classmethod
    def _on_app_about_to_quit(cls):
        """应用退出时保存所有窗口的脏会话（单次注册，批量执行）"""
        # 托盘图标清理必须最先做：Shell_NotifyIcon 注册未摘除时，退出期
        # Windows Shell 会向正在销毁的宿主窗口投递 tray 消息（COM failfast
        # 诱因）。清理失败不阻塞退出，后续保存流程照常执行。
        try:
            from .tray_manager import TrayManager

            TrayManager.get_instance().cleanup()
        except Exception:
            pass

        # 停止全局子智能体日志清理定时器，避免退出后悬空回调（修 #3 timer：含 deleteLater 兜底）
        cls.stop_subagent_log_cleanup()
        # 停止自动归档定时器
        cls.stop_auto_archive_timer()
        for win in window_registry.alive_window_instances():
            if getattr(win, "_is_destroyed", False):
                continue
            # 临时对话页：退出时删除整页临时目录（对齐 closeEvent 行为）
            if win.__dict__.get("_is_temp_scope", False):
                try:
                    import shutil

                    shutil.rmtree(
                        str(base_paths.get_app_data_dir() / "tmp-sessions" / str(getattr(win, "_window_id", ""))),
                        ignore_errors=True,
                    )
                except Exception:
                    pass
            try:
                if getattr(win.history_manager, "writes_message_log", False) is not True:
                    try:
                        if getattr(win, "_is_streaming", False):
                            win._maybe_flush_partial_reply(exiting=True)
                    finally:
                        win._auto_save_current_session()
            except Exception:
                logger.exception("[Exit] 退出时保存窗口会话失败")
        # [PERF-log] enqueue=True 的 loguru sink：退出前冲后台写盘队列，
        # 防尾部日志（含崩溃前最后几行）随进程退出丢失。放在保存循环之后，保存过程日志也能冲盘。
        try:
            from loguru import logger as _logger

            _logger.complete()
        except Exception:
            pass

    def _release_drop_targets(self) -> None:
        """摘除本窗口全部拖放 OLE 注册（关闭路径首步）。

        QWidget 析构后若 OLE 端仍持有其拖放注册，系统会在 COM 回调里触达
        已释放的 drop target（CoreMessaging failfast 族，WER 口径 28.4%）。
        覆盖对话区与输入区模块建的热区——那些模块是 UIModule（非 QWidget，
        Qt 不会调用其 closeEvent），宿主窗口是唯一可靠的关闭时机。
        逐项容错，任一失败不影响关闭流程。
        """
        for _attr in (
            "chat_container",
            "_input_card",
            "_attach_container",
        ):
            try:
                _widget = getattr(self, _attr, None)
                if _widget is not None:
                    _widget.setAcceptDrops(False)
            except (RuntimeError, AttributeError):
                pass

    def closeEvent(self, event):
        self._release_drop_targets()
        # 清理本窗口的动作队列（防 _queues/_draining 随窗口数无界增长）
        try:
            from .dependencies import action_queue

            action_queue.get_action_queue().clear(self._window_id)
        except Exception:
            pass

        # 🛡️ 初始化未完成即关窗：会话保存与后台 finalize 依赖尚未就绪的
        # backend / session 状态（6b1858eac 曾把 5 处读点整批删掉，替代的
        # _safe_timer_call 只拦「已销毁/已删」，不拦「可见但仍在初始化」）。
        # 保守修：只跳过「保存会话 + 后台 finalize」并停掉延迟队列，
        # 其余清理（信号断开 / backend.cleanup / 缓存释放）照原流程走。
        _init_in_progress = bool(getattr(self, "_initialization_in_progress", False))
        if _init_in_progress:
            logger.warning("[ChatWindow] 初始化未完成即关窗，跳过会话保存与后台 finalize")
            try:
                self._deferred_queue.stop()
            except Exception:
                pass

        # 🔧 F14b: 注销 ToolRegistry 变更监听（注册于 __init__）。监听者虽以
        # 弱引用持有，但 close→deleteLater 间隙 wrapper 尚存，sip 硬判前的
        # 回调窗口仍在；此处主动幂等注销（off_change 对不存在监听静默）。
        try:
            from .dependencies import tools_registry

            tools_registry().off_change(self._on_tool_registry_changed)
        except Exception:
            pass

        # 🔧 F2: 主动断开 destroyed 清理连接 + 立即清理快捷键，避免窗口 C++ 对象
        # 销毁触发 destroyed 时 lambda 访问已删除的 self 抛 RuntimeError
        # （wrapped C/C++ object has been deleted）。
        self._disconnect_command_shortcut_cleanup()

        # ★ 泄漏修复（A1-3）：断开引用环——复制/分支窗口持有源窗口引用，
        # 不清空则已关闭窗口的对象树被源窗口持续持有（wrapper 不回收）。
        # 必须在 _disconnect_command_shortcut_cleanup 之后（该处可能访问
        # _source_window），置 None 后窗口对象树即刻可回收。
        try:
            self._source_window = None
        except Exception:
            pass

        # 标记窗口正在关闭，防止所有异步回调访问已销毁的 UI
        self._is_destroyed = True

        # 显式停止所有窗口级 timer，避免在 closeEvent 之后还触发回调
        # 访问已删除的 widget（_is_destroyed 守卫是第二道防线）
        for timer_attr in (
            "_scroll_bottom_timer",
            "_bottom_anchor_timer",
            "_virtual_scroll_timer",
            "_hidden_release_timer",
            "_quota_recheck_timer",
            "_resize_debounce_timer",
            "_resize_complete_timer",
            "_scroll_sync_timer",
        ):
            timer = getattr(self, timer_attr, None)
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass

        # ★ 用量聚合（T6）：注销本窗口 config 的用量轮询注册（active key + 快照）。
        # 套餐用量轮询已由 UsageService 单例统一驱动（窗口不再自建 60s timer），
        # 此处仅清理注册，避免已关闭窗口的配置持续触发后台请求。
        # 🐛 多窗口同 config：active key 按 (provider, config_id) 共享，若其它窗口
        # 仍在使用该配置，unregister 会误杀其轮询（plan key 只在切换模型时重新
        # 注册）→ 圆环永久停更。仅当无其它存活窗口使用同 config 时才注销。
        try:
            _cid = getattr(self, "_current_provider_name", "")
            if _cid:
                _same_config_alive = any(
                    w is not self and getattr(w, "_current_provider_name", "") == _cid
                    for w in window_registry.alive_window_instances()
                )
                if not _same_config_alive:
                    from .dependencies import base_usage

                    base_usage().unregister(_cid)
        except Exception:
            pass

        # 🔧 清理团队邮箱监听器
        if getattr(self, "_team_fs_watcher", None):
            try:
                # 🛡️ Bug5：先收尾团队邮件状态再停监听。流式中窗口关闭时，
                # 正在处理/hook 注入的邮件若不同步，会永久卡 running（done/pending
                # 收尾只在流式结束/手动停止路径触发，closeEvent 不触发则死锁）。
                # _sync_team_mail_on_stop 按 _mail_was_responded 收尾：有响应→done，
                # 无响应→回滚 pending（下次该窗口重建后可重新处理，不丢失）。
                self._sync_team_mail_on_stop()
            except Exception:
                pass
            try:
                self._stop_team_watcher()
            except Exception:
                pass

        # 后台任务池：应用级共享，窗口关闭不再同步等待。
        # 历史：此处 waitForDone(1000) 等标题生成任务（LLM HTTP 往返常 3-10s），
        # 实测同步段 1000.2ms 占关页耗时 94%（"刚对话完关页卡 1 秒"的主因）。
        # 共享池的生命周期不再与窗口绑定，析构等待亦不落在关页路径上。

        # 从全局实例列表中移除
        try:
            self._publish_request_activity("closed")
            window_registry.unregister_window(self)
        except Exception:
            pass

        # 离开团队并同步活跃窗口
        try:
            self._sync_active_windows_to_team_manager()
        except Exception:
            pass

        # 多窗口隔离：注销窗口及其卡片数据
        try:
            from .widgets.cards.card_manager import CardManager

            CardManager.get_instance().unregister_window(self._window_id)
            logger.debug(f"[OpenAIChatToolWindow] 注销窗口卡片: {self._window_id}")
        except Exception:
            pass

        # 历史会话页已插件化（history-manager）：页面归工作台面板所有、跟随活跃
        # 窗口投影，窗口关闭无需摘除（面板不持有本窗口的 widget 引用）。

        # ★ 泄漏修复（P0）：注销窗口的 UI 插件状态，释放注册表对窗口的强引用。
        # 窗口 __init__ 调用 ui_registry.set_main_widget(self) +
        # set_context_provider(self._build_ui_context, self._window_id)——
        # provider 闭包、_window_main_widgets、_card_widget_instances 均按
        # window_id 持有窗口引用，不清理则窗口对象树被全局单例持续持有。
        try:
            from .ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().unregister_window(self._window_id)
        except Exception:
            pass

        # 快捷键窗口级缓存（_window_shortcut_cache）无需在此清理：
        # 归属权修复后共享 QShortcut 为顶层窗口的 Qt 子对象，随窗口销毁自动销毁；
        # 缓存条目由注册路径挂接的 shortcut_parent.destroyed 钩子统一 pop。
        # （原 remaining<=1 判据 off-by-one：存活兄弟还剩 1 个时就 pop 缓存，
        # 导致持有者 tab 关闭后快捷键全灭无自愈，或放行新 tab 重复注册。）

        # 停止所有正在进行的流式输出 + 清理窗口独有资源（不影响其他窗口）
        if hasattr(self, "backend") and self.backend:
            # 🔧 内存泄漏修复：先断开信号连接，防止闭包持有窗口引用
            # （plugin_changed 已上移 PluginHostService——服务信号断开见下方）

            # 🔧 断开应用级 PluginHostService 的 plugin_changed（窗口销毁后
            # 服务常驻，不断开会向死窗口槽投递 → RuntimeError 刷屏）
            try:
                if release := self.__dict__.pop("_release_plugin_changes", None):
                    release()
            except (TypeError, RuntimeError):
                pass

            # 🔧 泄漏修复（M6）：断开全局单例 coding_plan_ready，关窗后不再幽灵回调
            try:
                from .dependencies import base_usage

                base_usage().coding_plan_ready.disconnect(self._on_coding_plan_result)
            except (TypeError, RuntimeError):
                pass

            # 非阻塞取消。等待 worker 退出和提交中断消息都在后台完成。
            try:
                self.backend.cancel_streaming()
            except Exception:
                pass

            # 临时对话页：关闭时删除整页临时工作目录（不入回收站，ignore_errors 防文件占用）。
            # ★ 必须在 cancel_streaming 之后：流式中关页时 worker 还持有 tmp 目录内
            # 文件句柄，先删会因 Windows 句柄锁基本失败（review m3）
            # 保留的临时会话（_temp_sessions）同样用这份目录，关窗一并清掉
            if self.__dict__.get("_is_temp_scope", False) or self.__dict__.get("_temp_sessions"):
                try:
                    import shutil

                    shutil.rmtree(str(base_paths.get_app_data_dir() / "tmp-sessions" / str(self._window_id)), ignore_errors=True)
                except Exception as e:
                    logger.warning(f"[MainWidget] 清理临时页目录失败: {e}")

            # 强制关窗不经过停止按钮，在主线程记录停止时刻，避免把后台等待计入本轮耗时。
            if self._response_start_time is not None:
                self._stop_elapsed = time.time() - self._response_start_time
                self._response_start_time = None

        # 标记初始化已完成（防止窗口在初始化期间关闭导致竞态条件）
        self._initialization_in_progress = False

        # 当前会话、成员 ID 和工作目录都依赖活连接。先保存，再释放缓存，最后断开。
        try:
            if not _init_in_progress and not window_registry.alive_window_instances():
                workdir = self._current_workdir.get(self._current_project)
                if workdir and self.backend and (memory := self.backend.memory_manager):
                    memory.set_working_directory(self._current_project, workdir)
        except Exception as exc:
            logger.warning(f"[MainWidget] 关窗保存工作目录失败: {exc}")

        try:
            # 日志引擎已在变更时提交，关窗不得用窗口快照覆盖较新的记录。
            hm = getattr(self, "history_manager", None)
            _pending_flush = None
            if not _init_in_progress and hm is not None and getattr(hm, "writes_message_log", False) is not True:
                _pending_flush = self._auto_save_current_session(flush_mode="async")
            if hm is not None and hasattr(hm, "release_messages_except"):
                # 后台刷盘可能已清掉 pending 标记，需同时保留本窗口及归档导入等正在刷盘的会话。
                own_ids = set(session_ids(self.session_manager)) if self.session_manager else set()
                hm.release_messages_except(own_ids, extra_skip={_pending_flush} if _pending_flush else None)
        except Exception as exc:
            logger.warning(f"[ChatWindow] 关窗保存会话或释放历史缓存失败: {exc}")
        finally:
            if getattr(self, "backend", None):
                # 旧存储先提交当前快照，后台收尾再领票。否则这次保存会作废自己的尾段。
                if not _init_in_progress:
                    try:
                        self._launch_background_finalize()
                    except Exception as exc:
                        logger.warning(f"[ChatWindow] closeEvent 启动后台 finalize 失败: {exc}")
                try:
                    self.backend.cleanup()
                except Exception as exc:
                    logger.warning(f"[ChatWindow] 关窗断开会话失败: {exc}")

        # ★ 泄漏修复（T6-B）：closeEvent 清理窗口 UI 缓存强引用
        # （_welcome_card_cache 持卡片 / _session_card_cache / batch 结构），
        # 避免已关闭窗口的卡片对象被缓存持续持有。
        try:
            self._message_batch = []
            self._batch_cards = []
            _clear_lazy_queue(self)
            self._prepared_history = None
            wc = self._welcome_card_cache.pop(self._window_id, None)
            if wc is not None and OpenAIChatToolWindow._qt_widget_alive(wc):
                if hasattr(wc, "cleanup"):
                    wc.cleanup()
                wc.deleteLater()
            self._session_card_cache.clear()
            # ★ 泄漏修复（M5）：_tool_card_map 按 tool_call_id 持有 MessageCard，
            # 切会话路径已 clear（_clear_chat_area），但「直接关窗」不走那里，
            # 映射连同其持的卡片引用一起把窗口对象图拖到进程结束。
            self._tool_card_map.clear()
            # 批次占位：remove_from_layout=False——窗口正在销毁，不需要再摘
            # layout（省一轮 O(n) 摘除），只清 dict 与 overhead 记账释放引用。
            self._clear_batch_placeholders(remove_from_layout=False)
        except Exception:
            pass

        # ★ 泄漏修复（A1-2）：显式清理窗口树内全部 MessageCard。
        # findChildren 覆盖未被缓存引用的消息卡片（如批量加载渲染中/虚拟
        # 滚动窗口外挂起的卡片），stop timer + viewer.cleanup + 断信号后
        # deleteLater，避免卡片持有的 QWebEngineView/定时器/信号闭包把
        # 窗口对象树拖住不回收。整体 try/except：清理失败不影响关闭流程。
        try:
            from .widgets.message_card import MessageCard

            for card in self.findChildren(MessageCard):
                try:
                    from PyQt5 import sip

                    if sip.isdeleted(card):
                        continue
                    if hasattr(card, "cleanup"):
                        card.cleanup()
                    card.deleteLater()
                except Exception:
                    continue
        except Exception:
            pass

        # ★ B4 温和层：窗口关闭时全局观测计数递减（本窗口已渲染卡片数）
        self._sync_global_rendered_pages(0)
        super().closeEvent(event)

    # ================================================================
    #  UI 插件对话服务（插件式对话引擎的服务门面）
    # ================================================================

    def _build_ui_capabilities(self):
        """能力池（全量；插件级裁剪由 UIPluginRegistry 按 plugin_name 重建）。

        能力池是插件能力面的唯一真相（见 drifox-zero/drifox_zero/capabilities/）。
        P4b：池进程一份（host=UIHost 动态代理当前活跃对话窗口，providers 零改动）；
        窗口重建/切会话后属性访问实时解析到当前窗口，不再因旧池固化死窗口而返空。
        构建失败时回退窗口级空池缓存（_cap_pool_cache）。
        """
        from .ui_host import get_ui_host, get_ui_pool

        pool = get_ui_pool()
        if pool is not None:
            return pool
        cached = getattr(self, "_cap_pool_cache", None)
        if cached is not None:
            return cached
        from drifox_zero.capabilities.pool import CapabilityPool

        pool = CapabilityPool(
            plugin="", surface="ui", host=get_ui_host(), declared=set(), providers={}, ungated=set()
        )
        self._cap_pool_cache = pool
        return pool

    def _build_ui_services(self) -> Dict[str, Any]:
        """UI 插件服务门面 —— 由能力池按 LEGACY_MAP 投影渲染。

        键集契约见 plugins/session_backend/contracts/engine_host.py（EngineHost Protocol）。
        实现唯一真相在 drifox-zero/drifox_zero/capabilities/providers/；本方法只做投影，
        不得再写服务实现（新增能力去 catalog 登记 + provider 注册）。

        插件取「任意服务商配置」走能力池 model.config / model.config_for：密钥模式下
        磁盘 API_KEY 为密文/空串，插件直读 app.config 会拿到不可用的 key。
        本方法只做 LEGACY_MAP 投影（get_provider_config 旧键已随兼容层退役删除）。
        """
        from .ui_plugin_registry import project_services

        try:
            return project_services(self._build_ui_capabilities())
        except Exception as e:
            logger.warning(f"[MainWidget] UI services 投影失败: {e}")
            return {}

    def _resolve_theme_snapshot(self) -> Dict[str, Any]:
        """主题快照（theme.read 能力的实现，与 _build_ui_context 共用）。"""
        from .utils.design_tokens import _get_global_font, get_ui_font_size, scale_font_size
        from .utils.theme_manager import theme_manager
        from .qt.config import isDarkTheme

        theme_data = theme_manager.get_current_theme()
        return {
            "theme_id": theme_manager.get_current_theme_id(),
            "theme_name": theme_data.get("name", "") if theme_data else "",
            "is_dark": isDarkTheme(),
            "font_family": _get_global_font(),
            "font_size": scale_font_size(get_ui_font_size()),
            "colors": theme_manager.get_current_colors(),
        }

    def _build_agent_tools_schema(self, agent_name: str) -> List[Dict]:
        """构建指定 agent 视角的工具 schema（过滤该 agent deny 的工具）"""
        return self.backend.tools_schema(agent_name)
    # ── 独占 UI 模式（插件运行期锁定会话操作）─────────────────

    def enter_exclusive_ui_mode(self, source_id: str) -> None:
        """进入独占模式 — 隐藏消息列表和输入框，禁止新建会话（引用计数）

        供 UI 插件（如 autoloop 运行卡）在长任务运行期锁定会话操作，
        同一 source_id 重复进入幂等（计数不叠加）。
        """
        if source_id in self._exclusive_ui_modes:
            return
        first = not self._exclusive_ui_modes
        self._exclusive_ui_modes.add(source_id)
        if not first:
            return
        # 清空输入框内容
        self._clear_input_area()
        # 隐藏消息列表（保持滚动位置不变）
        self.chat_scroll_area.setVisible(False)
        # 隐藏输入容器 + 工具栏
        self._set_bottom_input_visible(False)
        # 窗口自适应缩小（聊天区和输入框隐藏后只保留运行卡片）
        self.adjustSize()
        logger.info(f"[ExclusiveUI] locked by {source_id}")

    def exit_exclusive_ui_mode(self, source_id: str) -> None:
        """退出独占模式 — 全部 source 退出后恢复消息列表和输入框"""
        if source_id not in self._exclusive_ui_modes:
            return
        self._exclusive_ui_modes.discard(source_id)
        if self._exclusive_ui_modes:
            return  # 还有其他 source 持有锁
        # 恢复消息列表
        self.chat_scroll_area.setVisible(True)
        # 恢复输入容器 + 工具栏
        self._set_bottom_input_visible(True)
        # 重新聚焦输入框（仅当此窗口为活动 Tab 时）
        self._focus_input_if_active()
        logger.info("[ExclusiveUI] unlocked")


def _register_system_ui_modules() -> None:
    """从前端插件的装配服务取得模块。覆盖者停用时，基线实现仍在槽中。"""
    from drifox_zero.application import service
    from .ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry.get_instance()
    modules = service("service.qt_frontend:modules")()
    for module in modules:
        slot = registry._ui_modules.setdefault(module.module_id, [])
        slot[:] = [item for item in slot if item[0] != "qt_frontend"]
        slot.insert(0, ("qt_frontend", 0, module))


def _is_plugin_override(module_id: str) -> bool:
    from .ui_plugin_registry import UIPluginRegistry

    slot = UIPluginRegistry.get_instance()._ui_modules.get(module_id, ())
    if not slot:
        return False
    _, winner = max(enumerate(slot), key=lambda item: (item[1][1], item[0]))
    return winner[0] not in {"qt_frontend", "system"}
