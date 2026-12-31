# -*- coding: utf-8 -*-
"""UI 事件总线 — 插件订阅主程序 UI 事件（主题切换/Tab 切换/卡片显隐等）

设计：
- 单例（与 UIPluginRegistry 生命周期对齐，reset_instance 供测试）
- 弱约定：事件名为字符串常量，payload 为 kwargs dict
- 回调异常隔离：单个订阅者抛异常不影响其他订阅者（记日志）
- 插件级退订：UIPluginRegistry.unload_plugin 时调用 unsubscribe_plugin，
  插件无需在 unload_ui 里手动退订（防止悬挂回调引用旧模块）
"""

import threading
import weakref
from itertools import count
from time import perf_counter
from types import BuiltinFunctionType, MethodType
from typing import Any, Callable, Dict, Optional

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


class _BoundListener:
    """分别弱引用宿主和函数，任一释放都立即退订，不需等到下次发布。"""

    __slots__ = ("owner_id", "owner", "function")

    def __init__(self, callback, cleanup):
        self.owner_id = id(callback.__self__)
        owner = callback.__self__
        try:
            self.owner = weakref.ref(owner, cleanup)
        except TypeError:
            # 未声明 __weakref__ 的槽对象只能随显式退订或插件卸载释放。
            self.owner = lambda: owner
        self.function = weakref.ref(callback.__func__, cleanup)

    def __call__(self):
        owner, fn = self.owner(), self.function()
        return MethodType(fn, owner) if owner is not None and fn is not None else None


class _Listeners:
    """按登记顺序投递。退订先按宿主查找，只核对同一宿主的回调。"""

    __slots__ = ("pairs", "by_owner")

    def __init__(self):
        self.pairs: dict[int, tuple] = {}
        # 多数窗口在同一事件只登记一次，第二次登记才建集合。
        self.by_owner: dict[int, int | set[int]] = {}

    def __iter__(self):
        return iter(self.pairs.values())

    def __len__(self):
        return len(self.pairs)


class _Retire:
    """宿主和函数共用一个轻量清理回调，不反向持有发布者。"""

    __slots__ = ("bus", "event", "token")

    def __init__(self, bus, event, token):
        self.bus = weakref.ref(bus)
        self.event = event
        self.token = token

    def __call__(self, _):
        if (bus := self.bus()) is not None:
            with bus._lock:
                bus._discard(self.event, self.token)


def _resolve_callable(target):
    return target() if isinstance(target, _BoundListener) else target


def _owner_id(callback):
    if isinstance(callback, _BoundListener):
        return callback.owner_id
    return id(callback.__self__) if isinstance(callback, (MethodType, BuiltinFunctionType)) else id(callback)


def _same_callable(target, callback):
    if isinstance(target, _BoundListener):
        return (
            isinstance(callback, MethodType)
            and target.owner() is callback.__self__
            and target.function() is callback.__func__
        )
    return target is callback or (
        isinstance(callback, BuiltinFunctionType) and isinstance(target, BuiltinFunctionType) and target == callback
    )


class UIEventBus:
    """UI 事件总线（单例）"""

    _instance: Optional["UIEventBus"] = None

    def __init__(self):
        self._subs: dict[str, _Listeners] = {}
        self._plugins: dict[str, dict[int, str]] = {}
        self._tokens = count()
        self._lock = threading.RLock()

    @classmethod
    def get_instance(cls) -> "UIEventBus":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    def subscribe(self, event: str, callback: _Callback, plugin_name: Optional[str] = None) -> None:
        """弱持有绑定方法。函数和闭包强持有至手动退订或卸载插件。"""
        token = next(self._tokens)
        target = callback
        if isinstance(callback, MethodType):
            target = _BoundListener(callback, _Retire(self, event, token))
        with self._lock:
            listeners = self._subs.get(event)
            if listeners is None:
                listeners = self._subs[event] = _Listeners()
            listeners.pairs[token] = (plugin_name, target)
            owner = _owner_id(target)
            previous = listeners.by_owner.get(owner)
            if previous is None:
                listeners.by_owner[owner] = token
            elif isinstance(previous, int):
                listeners.by_owner[owner] = {previous, token}
            else:
                previous.add(token)
            if plugin_name is not None:
                self._plugins.setdefault(plugin_name, {})[token] = event

    def _discard(self, event, token):
        """持锁移除单次登记及对应索引。"""
        listeners = self._subs.get(event)
        if listeners is None or (pair := listeners.pairs.pop(token, None)) is None:
            return
        plugin_name, target = pair
        owner = _owner_id(target)
        tokens = listeners.by_owner[owner]
        if isinstance(tokens, int):
            del listeners.by_owner[owner]
        else:
            tokens.remove(token)
            if not tokens:
                del listeners.by_owner[owner]
        if not listeners.pairs:
            del self._subs[event]
        if plugin_name in self._plugins:
            registrations = self._plugins[plugin_name]
            registrations.pop(token, None)
            if not registrations:
                del self._plugins[plugin_name]

    def unsubscribe(self, event: str, callback: _Callback) -> None:
        """同一回调的重复订阅一并撤销。"""
        with self._lock:
            listeners = self._subs.get(event)
            if listeners is None:
                return
            tokens = listeners.by_owner.get(_owner_id(callback))
            if tokens is None:
                return
            for token in (tokens,) if isinstance(tokens, int) else tuple(tokens):
                pair = listeners.pairs.get(token)
                if pair and _same_callable(pair[1], callback):
                    self._discard(event, token)

    def unsubscribe_plugin(self, plugin_name: str) -> None:
        """退订某插件的全部事件（unload_plugin 调用）"""
        with self._lock:
            for token, event in self._plugins.pop(plugin_name, {}).items():
                self._discard(event, token)

    def publish(self, event: str, **payload: Any) -> None:
        """发布事件；订阅回调异常隔离（吞掉记 warning）

        [PERF] 慢订阅者打点（>=50ms 记 WARNING）：publish 是**同步直调**，
        任一订阅者慢都会阻塞整条调用链（主题切换实测出现过 ev_publish 段
        秒级）。日志给出事件名 + plugin_name + 回调限定名 + 耗时，可直接
        定位是哪个订阅者吃掉了时间，不用逐个插件猜。
        """
        listeners = self._subs.get(event)
        if not listeners:
            return
        # 只快照登记号。前一个回调可以释放下一个窗口、卸载或重装插件；
        # 轮到它时才解引用，已撤销的跳过，新登记留到下一轮。
        pairs = listeners.pairs
        for token in tuple(pairs):
            pair = pairs.get(token)
            if pair is None:
                continue
            plugin_name, target = pair
            callback = _resolve_callable(target)
            if callback is None:
                continue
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
                del callback

    def subscriptions(self) -> Dict[str, int]:
        """当前各事件订阅数（调试/测试）。"""
        with self._lock:
            return {event: len(listeners) for event, listeners in self._subs.items()}
