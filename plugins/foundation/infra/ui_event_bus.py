# -*- coding: utf-8 -*-
"""UI 事件总线 — 插件订阅主程序 UI 事件（主题切换/Tab 切换/卡片显隐等）

设计：
- 单例（与 UIPluginRegistry 生命周期对齐，reset_instance 供测试）
- 弱约定：事件名为字符串常量，payload 为 kwargs dict
- 回调异常隔离：单个订阅者抛异常不影响其他订阅者（记日志）
- 插件级退订：UIPluginRegistry.unload_plugin 时调用 unsubscribe_plugin，
  插件无需在 unload_ui 里手动退订（防止悬挂回调引用旧模块）
"""

import inspect
import weakref
from time import perf_counter
from typing import Any, Callable, Dict, List, Optional

from loguru import logger

# ── 事件常量（payload 字段在注释中约定）──
EV_SESSION_EXPORTED = "session.exported"  # session_id, project, title, message_count, format, path, url
EV_TURN_ENDED = "session:turn_ended"  # session_id, turn_id, reason, ok, error
EV_PROJECT_EXPORTED = "project.exported"  # project, path, url
EV_THEME_CHANGED = "theme_changed"  # payload: theme_id, theme_name, is_dark
EV_TEAM_MEMBERSHIP_CHANGED = "team.membership_changed"  # payload: window_id
EV_TAB_SWITCHED = "tab_switched"  # payload: tab_index, window_id
# 统一会话架构：唯一对话视图绑定的会话发生变化（切会话）。旧 EV_TAB_SWITCHED 过渡期同发。
# payload: session_id, prev_session_id, window_id
EV_SESSION_BOUND = "session_bound"
EV_CARD_VISIBILITY_CHANGED = "card_visibility_changed"  # payload: card_id, window_id, visible
EV_WELCOME_TAB_REFRESHED = "welcome_tab_refreshed"
# 欢迎卡片插件 tab 数据已更新（异步 fetcher 完成 / 数据源刷新等），
# 通知主程序对指定 mode_key 触发重渲染（不重建 QWebEngineView）。
# payload: mode_key, plugin_name, window_id（可选；缺省 = 全窗口）
EV_PROJECT_CHANGED = "project_changed"  # payload: project, workdir, window_id
# 对话报错（backend conversation_error 同步广播；能力池 ui.events 订阅）。
# payload: window_id, session_id, provider, model, message, error_type, timestamp。
# 全局监听插件（如自动换模型）按 window_id 定向操作目标窗口。
EV_CONVERSATION_ERROR = "conversation_error"
# 工作台页签徽标条目已变化（插件 register_slot_entry 到 "workbench:tab" region 后
# 由注册表发布，WorkbenchPanel 订阅并重挂徽标）。payload: 无（消费方全量重读 region）
EV_WORKBENCH_BADGES_CHANGED = "workbench.badges_changed"
# 输入托盘的插件条目增删或替换。由当前窗口按可用宽度重新排布。
EV_COMPOSER_ENTRIES_CHANGED = "composer.entries_changed"
# 工作台页签集合已变化（register_workbench_tab 后发布，WorkbenchPanel 订阅并
# 重跑 sync_plugin_pages reconcile——热加载新插件页时无需重启即可见）。payload: 无
EV_WORKBENCH_TABS_CHANGED = "workbench.tabs_changed"
# 侧栏插件条目集合/分组已变化（refresh_ui_plugins 真正重建后发布）。
# 消费方：自行渲染插件入口的插件（能力池 plugin.entries）。payload: window_id
EV_PLUGIN_ENTRIES_CHANGED = "plugin.entries_changed"
# 宿主判定「该生成标题」后发布，插件据此调 model.complete。
# payload: window_id, session_id, messages, fallback
EV_TITLE_REQUEST = "title.request"
# 项目 / 工作目录已变更（MainWidget._sync_working_directory 收尾处发布，按
# (project, workdir) 去重）。UI 插件实现可选协议 on_project_changed 即接收：
# 只对可见的工作台页与浮动卡派发，不可见的由切页 refresh_data() / 再次显示
# show_card() 自行补刷（详见 plugins/foundation/infra/project_changed.py 与
# docs/superpowers/specs/2026-09-12-ui-plugin-project-changed-design.md）

_Callback = Callable[[Dict[str, Any]], None]


class _BoundListener(weakref.WeakMethod):
    """退订时先按宿主筛选，避免给无关监听者逐个重建绑定方法。"""

    __slots__ = ("owner_id",)


def _resolve_callable(cb_ref):
    """只解引用 WeakMethod。探测普通回调会误执行无参函数或已撤销的订阅。"""
    return cb_ref() if isinstance(cb_ref, weakref.WeakMethod) else cb_ref


def _is_dead(cb_ref) -> bool:
    return _resolve_callable(cb_ref) is None


def _same_callable(pair_cb, callback) -> bool:
    """订阅表里的当前可调用与待退订 callback 是否同一目标。

    绑定方法每次属性访问产生新对象（h.on_theme != h.on_theme），身份比较
    须按 (__self__, __func__) 对齐；普通函数/lambda 的 __self__ 为 None，
    仍走 `is` 短路，语义不变。
    """
    cur = _resolve_callable(pair_cb)
    if cur is callback:
        return True
    cb_self = getattr(callback, "__self__", None)
    if cb_self is None:
        return False
    # 内建方法没有 __func__。同一对象上的 append 和 extend 必须分别退订。
    if inspect.isbuiltin(callback):
        return inspect.isbuiltin(cur) and cur == callback
    if not inspect.ismethod(callback):
        return False
    return (
        getattr(cur, "__self__", None) is cb_self
        and getattr(cur, "__func__", None) is getattr(callback, "__func__", None)
    )


class UIEventBus:
    """UI 事件总线（单例）"""

    _instance: Optional["UIEventBus"] = None

    def __init__(self):
        # {event: [(plugin_name or None, callback), ...]}
        self._subs: Dict[str, List[tuple]] = {}

    @classmethod
    def get_instance(cls) -> "UIEventBus":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    def subscribe(self, event: str, callback: _Callback, plugin_name: Optional[str] = None) -> None:
        """订阅事件；plugin_name 非空时随插件 unload 自动退订

        [LEAK-FIX P1-6] 绑定方法改 weakref.WeakMethod 弱持有：单例窗口等宿主
        以绑定方法订阅且无插件名，旧实现 _subs 强引用 callback，宿主销毁后
        旧窗口整树仍被总线常驻（真实泄漏，详见 ISSUE_LIST P1-6）。弱引用使
        回调随宿主对象销毁自然失效，publish 沿途惰性清理死引用；普通函数 /
        lambda / 闭包不可安全弱引用（会提前失效），维持强持有，生命周期仍由
        unsubscribe_plugin / unsubscribe 手动通道管理。
        """
        if inspect.ismethod(callback):
            target = _BoundListener(callback)
            target.owner_id = id(callback.__self__)
        else:
            target = callback
        self._subs.setdefault(event, []).append((plugin_name, target))

    def unsubscribe(self, event: str, callback: _Callback) -> None:
        """按 callback 退订（主程序对象生命周期管理：widget 销毁时释放悬挂回调）

        ``plugin_name=None`` 的订阅者不走 ``unsubscribe_plugin``，需调用方手动退订
        防止 callback 引用已销毁对象。
        """
        pairs = self._subs.get(event)
        if not pairs:
            return
        if inspect.ismethod(callback):
            owner_id = id(callback.__self__)
            # id 仅作预筛。宿主回收后 id 可复用，命中仍核对实际对象及函数。
            kept = [
                pair
                for pair in pairs
                if not isinstance(pair[1], _BoundListener)
                or pair[1].owner_id != owner_id
                or not _same_callable(pair[1], callback)
            ]
        elif inspect.isbuiltin(callback):
            kept = [pair for pair in pairs if not _same_callable(pair[1], callback)]
        else:
            kept = [pair for pair in pairs if pair[1] is not callback]
        if len(kept) == len(pairs):
            return
        if kept:
            self._subs[event] = kept
        else:
            del self._subs[event]

    def unsubscribe_plugin(self, plugin_name: str) -> None:
        """退订某插件的全部事件（unload_plugin 调用）"""
        for event, pairs in list(self._subs.items()):
            kept = [pair for pair in pairs if pair[0] != plugin_name]
            if len(kept) == len(pairs):
                continue
            if kept:
                self._subs[event] = kept
            else:
                del self._subs[event]

    def publish(self, event: str, **payload: Any) -> None:
        """发布事件；订阅回调异常隔离（吞掉记 warning）

        [PERF] 慢订阅者打点（>=50ms 记 WARNING）：publish 是**同步直调**，
        任一订阅者慢都会阻塞整条调用链（主题切换实测出现过 ev_publish 段
        秒级）。日志给出事件名 + plugin_name + 回调限定名 + 耗时，可直接
        定位是哪个订阅者吃掉了时间，不用逐个插件猜。
        """
        pairs = self._subs.get(event)
        if not pairs:
            return
        deliverable: List[tuple] = []
        for pair in pairs:
            cb = _resolve_callable(pair[1])
            if cb is None:
                continue  # 弱引用宿主已销毁：不投递，顺带惰性清理
            deliverable.append((pair, cb))
        if len(deliverable) != len(pairs):
            # 仅在确实有死引用时重建订阅表。
            if deliverable:
                self._subs[event] = [pair for pair, _ in deliverable]
            else:
                del self._subs[event]

        # 回调内部可能卸载并立即重装另一个插件。退订会替换列表，只有这时才
        # 核对原登记的身份。相同回调的新登记留到下一次发布，避免旧实例继续收消息。
        active = self._subs.get(event)
        retained = None
        for pair, callback in deliverable:
            current = self._subs.get(event)
            if current is not active:
                active = current
                retained = {id(item) for item in current or ()}
            if retained is not None and id(pair) not in retained:
                continue
            plugin_name = pair[0]
            _t0 = perf_counter()
            try:
                callback(payload)
            except Exception as e:
                logger.warning(f"[UIEventBus] {event} 订阅回调异常 ({plugin_name}): {e}")
            finally:
                _ms = (perf_counter() - _t0) * 1000
                if _ms >= 50:
                    owner = getattr(callback, "__qualname__", None) or getattr(callback, "__name__", "?")
                    logger.warning(f"[UIEventBus] 慢订阅者 {event}: {plugin_name or 'main'} {owner} = {_ms:.0f}ms")

    def subscriptions(self) -> Dict[str, int]:
        """当前各事件订阅数（调试/测试；已死弱引用不计入）"""
        return {
            event: sum(1 for pair in pairs if not _is_dead(pair[1]))
            for event, pairs in self._subs.items()
        }
