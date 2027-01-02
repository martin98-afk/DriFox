# -*- coding: utf-8 -*-
"""应用级插件宿主。桌面和无窗口入口共享一套发现、加载及资源回收流程。

桌面入口调用 ensure_started，首帧之后再完成非关键组件的预热。
无窗口入口用 start_runtime 同步装载服务。两种入口均在退出时调用 stop。
"""

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from loguru import logger
from .dependencies import dispatch

from . import reload_events
from drifox_zero.kernel import COMPONENT_ORDER, plugin_inactive
from drifox_zero.loaders.registration import registrations

# 读取期过滤型组件：细项开关在**读取/执行链路上**判定，改配置即生效，
# 不需要重载 registry（见 PluginHostService.on_plugin_item_toggled）。
# 其余组件属于注册期过滤型（条目是否进 registry 由 loader 在注册阶段决定），
# 细项开关必须重载该组件的注册才能落地。
_READ_THROUGH_COMPONENTS = frozenset({"hooks", "team_templates"})


@dataclass
class _ComponentWork:
    name: str
    plugin: Any
    remaining: list[str]
    result: dict
    had_agents: bool
    is_new_plugin: bool = False
    source_paths: tuple[Path, ...] = ()
    incremental_tools: bool = False


@dataclass
class _ReloadBatch:
    targets: dict[str, set[tuple[str, str]]]
    current: _ComponentWork | None = None
    deadline: float = 0.0
    preparing: bool = False
    prepared: str | None = None
    reprepared: str | None = None
    tool_edit: str | None = None
    ahead: tuple[str, tuple, Any] | None = None

    def __bool__(self) -> bool:
        return self.current is not None or bool(self.targets)


def _discover_with_tool_preparation(pm, app_data_dir, *, runtime_batch=None):
    """扫描期间只启动编译器，插件通过启用和加载门禁后再提交目录。"""
    from .loaders.tool_preflight import prepare_startup, startup_compiler, warm_frozen_compiler

    discovered = threading.Event()
    ready = threading.Event()
    directories = runtime_dirs = ()

    def prepare():
        warm_frozen_compiler(startup=True)
        # 只在工作线程等扫描结果。取消启动时交付空目录，照常回收编译器。
        discovered.wait()
        if runtime_batch is None:
            prepare_startup(directories, ready)
        else:
            with startup_compiler(runtime_batch):
                prepare_startup(directories, runtime=runtime_dirs)

    try:
        threading.Thread(target=prepare, daemon=True, name="startup-tool-compiler").start()
    except RuntimeError:
        ready.set()
        logger.debug("[PluginHost] 预编译线程不可用，沿用同步工具加载", exc_info=True)
    try:
        if runtime_batch is None:
            yield from pm.initialize_steps(app_data_dir, background=True)
        else:
            pm.initialize(app_data_dir)
        active = tuple(p for p in pm.get_enabled_plugins() if not p.load_blocked)
        directories = tuple(p.path for p in active)
        if runtime_batch is not None:
            try:
                from drifox_zero.loaders.registration import registrations

                # 只为执行端准备实际选中的入口。注册仍由组件加载器按原次序完成。
                runtime_dirs = tuple(
                    p.path / component
                    for component, (_, spec) in registrations().items()
                    if "registry" in spec
                    for p in active
                    if p.has_component(component) and pm.is_component_enabled(p.name, component)
                )
            except Exception:
                # 预测失败不能阻断启动，正式加载时再逐项检查当前启用状态。
                logger.debug("[PluginHost] 运行时入口将按需编译", exc_info=True)
    finally:
        discovered.set()
    return ready


def _yield_for_tool_compiler(ready: threading.Event):
    """Qt 每轮继续处理输入与绘制，不在界面线程 join 或重新编译仍在处理的工具。"""
    deadline = time.monotonic() + 0.25
    while not ready.is_set() and time.monotonic() < deadline:
        yield 4


def _has_enabled_mcp_server(servers: list[dict]) -> bool:
    """与 MCPClientManager 批量连接时的名称和启用条件保持一致。"""
    return any(s.get("name") and s.get("enabled", True) for s in servers)


# ── watcher 抑制引用计数（并发批量装卸安全）────────────────────────
# 历史问题：_suppress_watcher_until 是单一截止时间戳，enable/disable/install/
# uninstall/config_sync 各自写 it = now + duration，前一个操作结束立即清零 →
# 当多个插件**同时**安装/卸载（市场并发上限 3）时，先结束的 worker 会把
# 抑制窗口提前关掉，后结束的 worker 仍在大规模写/删 plugins 目录（整树
# rename/rmtree 产生成百上千 watchfiles 事件）→ watcher 风暴 + 半成品插件
# 被 import + 主线程重载风暴 → UI 卡死。
# 每个插件实例独立持有暂停请求，超时、撤权或卸载后回收。
# 配置同步使用单独的截止时间，安装器不能提前结束同步窗口。
_watcher_suppress_lock = threading.Lock()

# 聚合上限 500ms，给最后一批安装事件留出余量。
_WATCHER_RESUME_GRACE_S = 1.0


# 以作用域而非插件名区分持有者。同名重装、不同插件和宿主自己的暂停不能互相抵消。
_watcher_holds: dict[object, dict[object, tuple[float, Callable | None]]] = {}


def suppress_plugin_watcher(duration: float = 180.0, *, scope=None, check_access=None) -> None:
    """安装期间暂停派发。配对恢复、作用域结束或超时均可释放。"""
    import math

    if not math.isfinite(duration) or duration < 0:
        raise ValueError("暂停时长需要为有限的非负秒数")
    with _watcher_suppress_lock:
        if scope is not None and scope.closed:
            raise RuntimeError("插件已卸载，不能暂停监听")
        if scope not in _watcher_holds:
            if scope is not None:
                scope.on_dispose(lambda: _release_watcher_holds(scope, all_holds=True))
            _watcher_holds[scope] = {}
        until = time.time() + duration
        _watcher_holds[scope][object()] = (until, check_access)
        PluginHostService._watcher_suppress_refs += 1
        PluginHostService._suppress_watcher_until = max(PluginHostService._suppress_watcher_until, until)


def _release_watcher_holds(scope, *, all_holds: bool) -> None:
    with _watcher_suppress_lock:
        holds = _watcher_holds.get(scope)
        if all_holds:
            _watcher_holds.pop(scope, None)
        if not holds:
            return
        count = len(holds) if all_holds else 1
        if not all_holds:
            holds.popitem()
        PluginHostService._watcher_suppress_refs = max(0, PluginHostService._watcher_suppress_refs - count)
        if not PluginHostService._watcher_suppress_refs:
            PluginHostService._suppress_watcher_until = time.time() + _WATCHER_RESUME_GRACE_S


def resume_plugin_watcher(*, scope=None) -> None:
    """只释放调用方的一个暂停请求，重复释放不改变其它安装任务或宽限期。"""
    _release_watcher_holds(scope, all_holds=False)


def _expire_watcher_holds(now: float) -> None:
    """监听线程兜底，避免缺少 finally 的插件永久阻止后续所有更新。"""
    with _watcher_suppress_lock:
        current = [(owner, key, *item) for owner, group in _watcher_holds.items() for key, item in group.items()]
    # 授权检查可能获取能力注册表锁，不嵌套持有监听锁。使用令牌避免误撤同名新请求。
    expired = []
    for owner, key, until, check in current:
        if now < until:
            try:
                if check is not None:
                    check()
                continue
            except PermissionError:
                pass
        expired.append((owner, key))
    if expired:
        with _watcher_suppress_lock:
            for owner, key in expired:
                if _watcher_holds.get(owner, {}).pop(key, None) is not None:
                    PluginHostService._watcher_suppress_refs -= 1
            if not PluginHostService._watcher_suppress_refs and PluginHostService._suppress_watcher_until > now:
                PluginHostService._suppress_watcher_until = now + _WATCHER_RESUME_GRACE_S


def run_on_main_thread(fn: Callable[[], Any], wait: bool = False, timeout: float = 5.0) -> bool:
    """通过应用调度器向主线程投递。等待超时返回 False，回调仍可能稍后执行。"""
    if dispatch.is_owner_thread():
        fn()
        return True

    # 保留异常交给同步调用方，避免异常逸出主线程的事件循环。
    box: Dict[str, Any] = {}
    done = threading.Event()

    def _safe() -> None:
        try:
            box["result"] = fn()
        except Exception as e:  # noqa: BLE001 - 异常留待调用线程按需回抛
            box["error"] = e
            logger.warning(f"[PluginHost] 主线程投递的回调异常: {e}")
        finally:
            done.set()

    from .dependencies import info_bar_guard

    if not info_bar_guard.post_to_main(_safe):
        return False
    if not wait:
        return True
    if not done.wait(timeout):
        logger.warning(f"[PluginHost] 主线程投递超时（{timeout}s），已放弃等待")
        return False
    if "error" in box:
        raise box["error"]
    return True


def _watch_batches(watch, paths, watch_filter, stop):
    """原生监听失败时重建订阅，重新核对基线。退避等待可由关窗立即打断。"""
    delay = 0.1
    last_tick = time.time_ns()
    reconnecting = False
    while not stop.is_set():
        first = True
        try:
            for changes in watch(
                *paths,
                recursive=True,
                debounce=500,
                step=5,
                rust_timeout=500,
                yield_on_timeout=True,
                stop_event=stop,
                watch_filter=watch_filter,
            ):
                if stop.is_set():
                    return
                now = time.time_ns()
                yield first, changes, last_tick if first and reconnecting else None
                last_tick = now
                first = False
                delay = 0.1
            if stop.is_set():
                return
            logger.warning("[PluginHost] 文件监听提前结束，将重新订阅")
        except Exception:
            logger.exception("[PluginHost] 文件监听中断，{} 秒后重新订阅", delay)
        if stop.wait(delay):
            return
        reconnecting = True
        delay = min(delay * 2, 5.0)


class PluginHostService:
    """插件宿主服务（应用级单例，主线程创建）"""

    _instance: Optional["PluginHostService"] = None

    # UI 广播：各窗口（OpenAIChatToolWindow）直连本信号刷新插件相关视图
    plugin_changed = dispatch.Event()
    desktop_changes_v1 = dispatch.Event()
    # watcher 线程 → 主线程（内部投递）
    _watch_batch_ready = dispatch.Event()  # 监听实例、整批定向请求、结构变更
    _hot_reload_requested = dispatch.Event()  # (插件名, 组件), ""=全量/空组件=全部组件

    _NEW_PLUGIN_SENTINEL = "__NEW__"

    @classmethod
    def get_instance(cls) -> "PluginHostService":
        if cls._instance is None:
            svc = cls()
            cls._instance = svc
        return cls._instance

    def __init__(self, parent=None):
        if PluginHostService._instance is not None:
            raise RuntimeError("PluginHostService is singleton, use get_instance()")
        super().__init__()

        # 全局组件（不绑任何窗口）
        from .dependencies import agents
        from .dependencies import hook_events

        # 插件 hooks 的注册目标。HookManager._hooks 类级共享（任一实例等效），
        # 注册到本专属实例后各 tab 均可触发；AgentManager 单例由此首次创建。
        self._host_hook_manager = hook_events.HookManager()
        self._agent_manager = agents(None, self._host_hook_manager)

        self._hot_reload_requested.connect(self._on_hot_reload_requested)

        # 生命周期标志（原 backend 引用计数体系随寄生一起废除——服务与 app 同寿）
        # [T31] 延迟队列 + LSP 幂等兜底（LspManager.initialize 的守卫在传入
        # 非空 lsp_configs 时不生效，见 _deferred_init_lsp docstring）
        self._deferred_queue = None
        self._pm_for_deferred = None
        self._deferred_once_lock = threading.Lock()
        self._lsp_initialized_once = False
        logger.info("[PluginHost] 已创建（应用级单例）")

    def ensure_started(self) -> None:
        """幂等启动：PluginManager 扫描 + 插件工具 watcher + 主题/LSP/MCP 延迟链。

        原 ChatBackend._init_plugin_system 整体语义；TabManagerWindow.__init__
        先于任何 tab backend 创建，同步扫描结果由全局单例供所有窗口复用。
        """
        if getattr(self, "_started", False):
            return
        self._started = True
        self._init_plugin_system()

    def pause_deferred(self, reason: str = "", only=None) -> None:
        """挂起延迟队列（幂等）。UI 插件装载期与后台预热错峰用。

        Args:
            only: 只挂起这些任务名（None = 全部）。装载期应只点名会与主线程
                import 争锁的 runtime_components / net_preheat；整体挂起会把
                provider 预热也推后，随后被读路径在主线程同步拉起，更慢。

        两段都 import 插件模块：后台线程持 import 锁时，主线程的 load_plugin
        会整段阻塞。实测让帧后等 3.3s，且恢复时刻精确等于后台 warmup 结束。
        """
        queue = getattr(self, "_deferred_queue", None)
        if queue is not None:
            queue.pause(reason, only=only)

    def resume_deferred(self, reason: str = "") -> None:
        """恢复延迟队列（幂等；重复调用无副作用）"""
        queue = getattr(self, "_deferred_queue", None)
        if queue is not None:
            queue.resume(reason)

    def stop(self) -> None:
        """停止 watcher 线程 + 延迟队列（应用退出时由 TabManagerWindow.cleanup 调用）"""
        self._finish_ui_compilation()
        # [T31 改动4] 先停延迟队列：未执行的 idle 任务静默丢弃，避免退出期
        # 泵循环继续调任务体（可能 spawn 线程 / 连网络）。
        queue = getattr(self, "_deferred_queue", None)
        if queue is not None:
            try:
                queue.stop("plugin_host_stop")
            except Exception as e:
                logger.warning(f"[PluginHost] 延迟队列 stop failed: {e}")
        try:
            # 先阻止下一批变更，后续服务清理失败也不能跳过监听线程的解释器回收。
            self._stop_plugin_watcher(wait=False)
            from .dependencies import event_bus

            from drifox_zero.loaders.service_loader import stop_services

            event_bus().publish("plugin.host.stopping")
            from .loaders import legacy_sdk

            stop_services()
            legacy_sdk.close()
            from .dependencies import execution

            execution.shutdown_tasks()
            self._started = False
        except Exception as e:
            logger.warning(f"[PluginHost] stop failed: {e}")
        # 单个插件的卸载失败也不能跳过进程台账。重启拉起的新实例不在此表内。
        try:
            from .dependencies import tools_process_registry

            self._stopped_registry = tools_process_registry.ProcessRegistry.get_instance()
            self._stopped_registry.shutdown()
        except Exception:
            logger.exception("[PluginHost] 回收插件进程失败")

    def start_runtime(self):
        """非交互启动时同步完成组件装载，之后才向下游宣布可接收请求。"""
        if getattr(self, "_started", False):
            return
        self._init_plugin_system(eager=True)
        self._started = True

    def desktop_steps(self, ready=None):
        """仅启动壳调用。服务启动后先完成工具注册，再解析智能体中的工具别名。"""
        if getattr(self, "_started", False):
            return
        self._started = True
        self._desktop = True
        yield from self._startup_steps(desktop=True, ready=ready)

    def _init_plugin_system(self, *, eager=False):
        for _ in self._startup_steps(eager=eager):
            pass

    def _startup_steps(self, *, eager=False, desktop=False, ready=None):
        """初始化 PluginManager，加载所有插件

        [PERF] 拆分为关键路径和非关键路径：
        - 关键路径：PluginManager 扫描 + AgentManager 重载（必须同步，智能体/命令需要）
        - 非关键路径：主题刷新 + 热更新监听 + LSP 初始化 → 延迟到窗口就绪后执行
        """
        if registry := getattr(self, "_stopped_registry", None):
            registry.reopen()
            self._stopped_registry = None
        runtime_batch = None
        try:
            from .managers.plugin_manager import PluginManager
            from .dependencies import base_paths

            pm = PluginManager.get_instance()
            app_data_dir = base_paths.get_app_data_dir()

            # 记录初始化前的状态，用于判断是否为首次初始化
            was_initialized = pm.is_initialized()
            _scan_t0 = time.perf_counter()
            if desktop:
                tools_ready = yield from _discover_with_tool_preparation(pm, app_data_dir)
            elif eager:
                runtime_batch = threading.Event()
                yield from _discover_with_tool_preparation(pm, app_data_dir, runtime_batch=runtime_batch)
                tools_ready = None
            else:
                tools_ready = None
                pm.initialize(app_data_dir)
            logger.debug(f"[StartupMark] plugin_scan 耗时 {(time.perf_counter() - _scan_t0) * 1000:.0f}ms")

            from drifox_zero.loaders.service_loader import start_services

            if tools_ready is not None:
                from drifox_zero.loaders.service_loader import service_startup_steps

                from .dependencies import plugin_tool_loader, provider_registry

                # 后台先保留热更新基线，UI 预编译与服务启动重叠。注册和授权时序不变。
                if not was_initialized:
                    self._start_source_warmup(pm)

                # IM 服务注入会读取默认模型。等注册表就绪再发布服务，避免主线程在
                # ensure_loaded 的跨线程等待中停顿，也不向调用方暴露半份服务商表。
                yield None
                providers = provider_registry.ProviderRegistry.get_instance()
                if not providers.is_ready():
                    worker = threading.Thread(target=providers.ensure_loaded, daemon=True, name="startup-providers")
                    worker.start()
                    while worker.is_alive():
                        yield 4
                # 服务可能立即读取存储，只允许无副作用的发现和编译提前执行。
                while ready and not ready():
                    # 支持通知的前端直接登记恢复回调。旧前端仍按原间隔检查。
                    yield getattr(ready, "when_ready", 8)
                yield from service_startup_steps(pm)
                # 工具加载器首次解析运行时依赖时会逐项核对分发路径。
                # 避免与上下文扫描同时争抢导入锁，并给已发布的服务一次事件派发机会。
                yield 1
                tool_steps = plugin_tool_loader.startup_steps()
                yield 1
                # 先让工具加载器完成导入，再给尚未交付的编译结果一个有界窗口。
                # 慢盘或编译器失败时仍由原加载器复核源码。
                yield from _yield_for_tool_compiler(tools_ready)

                yield from tool_steps
            else:
                start_services(pm)
                if eager:
                    from .dependencies import provider_registry

                    providers = provider_registry.ProviderRegistry.get_instance()
                    if not providers.is_ready():
                        # 执行进程须在发布 runtime.ready 前完成注册。与工具扫描并发导入
                        # 会争用导入锁，且首批模型查询可能拿到不完整的服务商表。
                        providers.ensure_loaded()

            # 首个会话开始前必须注册 hooks。只在同步加载失败时安排一次重试。
            self._retry_agents = False
            if self._agent_manager is not None:
                try:
                    _t_am = time.perf_counter()
                    self._agent_manager.reload_agents()
                    logger.debug(
                        f"[StartupMark] 同步段 reload_agents 耗时 "
                        f"{(time.perf_counter() - _t_am) * 1000:.0f}ms"
                    )
                except Exception as e:
                    self._retry_agents = True
                    logger.error(f"[PluginHost] 同步段加载 agents/hooks 失败: {e}")

            if eager:
                from .loaders.runtime_component_loader import warmup_host_components

                self._pm_for_deferred = pm
                self._deferred_register_reloaders()
                self._observe_warmup(warmup_host_components())
                self._start_plugin_watcher()
                self.finish_watcher_baseline()
                self._notify_runtime_ready()
            elif not was_initialized:
                self._defer_non_critical_plugin_init(pm)
            else:
                # ── 窗口重开场景：补启动插件热更新监听 ──
                # 应用托盘驻留（setQuitOnLastWindowClosed(False)），关闭全部窗口后进程
                # 仍存活，但 backend.cleanup() 已把 watcher 引用计数归零并停止监听线程
                # （_stop_plugin_watcher 会复位 _plugin_watcher_started=False）。
                # 而 PluginManager 单例仍保持已初始化状态，上方首次初始化分支被跳过，
                # 导致 watcher 永不重启 → 此后新增 agent/命令/技能文件均不触发热重载，
                # /命令列表看不到新增子智能体。
                # _start_plugin_watcher 内部有引用计数 + started 标志双重保护：
                # watcher 存活时调用只 +1 引用计数，不会重复创建线程。
                try:
                    self._start_plugin_watcher()
                except Exception as e:
                    logger.error(f"[PluginHost] 窗口重开重启插件监听失败: {e}")

            logger.info(
                f"[PluginHost] PluginManager 初始化完成，"
                f"已加载 {len(pm.list_plugins())} 个插件，"
                f"智能体 {len(self._agent_manager.list_agents()) if self._agent_manager is not None else 0} 个"
            )

        except Exception as e:
            if eager:
                raise
            logger.error(f"[PluginHost] PluginManager 初始化失败: {e}")
        finally:
            # 执行端没有「首窗完成」通知。成功和异常退出都不能留下本轮未领取的代码。
            if runtime_batch is not None:
                from .loaders.tool_preflight import finish_startup

                finish_startup(runtime_batch)

    def _defer_non_critical_plugin_init(self, pm):
        """非关键插件初始化：主题/LSP/热更新，延迟执行不阻塞 UI。

        [PERF T31] 原实现是 `dispatch.call_later(2000, _do_deferred)` 里 ~1.03s
        的**主线程无 yield 串行段**（10 个 try 块背靠背执行）：这 1s 内事件循环
        完全停摆，用户拖窗口/滚动/输入全部无响应（一级瓶颈）。
        现拆入 `DeferredTaskQueue`（idle 优先级 + delay_ms=2000 对齐原语义）：
        每项执行后 yield 一次事件循环，交互性恢复；同时保留三条关键保序
        （见下方 add_order_constraint 注释）与逐项计时日志。
        """
        from .dependencies import deferred_task_queue

        if getattr(self, "_source_warmup", None) is None:
            self._start_source_warmup(pm)
        self._pm_for_deferred = pm
        queue = deferred_task_queue.DeferredTaskQueue()
        self._deferred_queue = queue
        self._schedule_deferred(queue)
        queue.start()

    def _start_source_warmup(self, pm):
        from drifox_zero.loaders.live_source import track_sources

        batch = self._ui_compile_batch = threading.Event()

        def preload():
            from .loaders.tool_preflight import prepare_ui_startup, startup_compiler

            # 先记录当前可热更新的源码。预编译可能比首窗就绪慢，不能让期间
            # 保存的修改变成监听器的初始版本。监听器接管后由 Zero 补查差异。
            try:
                track_sources(refresh_only=True)
            except Exception:
                logger.warning("[PluginHost] 启动源码快照失败，监听接管时重试", exc_info=True)
            # 按界面装载顺序预编译，实际导入仍由主线程复核当下的源码和授权。
            try:
                with startup_compiler(batch):
                    prepare_ui_startup(
                        plugin.path
                        for plugin in pm.iter_load_order()
                        if plugin.has_component("ui")
                        and "ui_process" not in plugin.manifest
                        and not plugin_inactive(plugin)
                        and pm.is_component_enabled(plugin.name, "ui")
                    )
            except Exception:
                logger.debug("[PluginHost] 跳过启动期 UI 预编译", exc_info=True)

        self._source_warmup = threading.Thread(target=preload, daemon=True, name="plugin-source-preload")
        try:
            self._source_warmup.start()
        except RuntimeError:
            self._source_warmup = None
            logger.debug("[PluginHost] 预热线程不可用，沿用同步 UI 加载", exc_info=True)

    def _finish_ui_compilation(self):
        batch = getattr(self, "_ui_compile_batch", None)
        if batch is not None:
            from .loaders.tool_preflight import finish_startup

            self._ui_compile_batch = None
            finish_startup(batch)

    def _schedule_deferred(self, queue):
        """在提交前计时，不读取或改写队列内部任务。"""
        def schedule(name, callback, *, background=False, delay_ms=2000):
            def timed():
                start = time.perf_counter()
                try:
                    return callback()
                finally:
                    logger.debug(f"[PluginHost-Deferred] {name} 耗时 {(time.perf_counter() - start) * 1000:.0f}ms")

            submit = queue.register_async if background else queue.register
            submit(name, timed, delay_ms=delay_ms)

        schedule("reloader", self._deferred_register_reloaders)
        if getattr(self, "_retry_agents", False):
            schedule("reload_agents", self._deferred_reload_agents)
            queue.add_order_constraint("reloader", "reload_agents")
        schedule("themes", self._deferred_reload_themes)
        schedule("watcher", self._deferred_start_watcher)
        schedule("plugin_tools_rescan", self._deferred_rescan_plugin_tools)
        # 导入和审计在后台运行。消费者由 ensure_loaded 阻止读取半份注册表。
        schedule("provider_warmup", self._deferred_warmup_providers, background=True)
        schedule("runtime_components", self._deferred_warmup_runtime_components, background=True)
        schedule("net_preheat", self._deferred_preheat_http, background=True, delay_ms=0)
        schedule("runtime_ready", self._notify_runtime_ready)
        schedule("lsp_init", self._deferred_init_lsp)
        schedule("mcp_discover", self._deferred_discover_mcp)
        schedule("mcp_connect", self._deferred_connect_mcp)
        queue.add_order_constraint("reloader", "watcher")
        queue.add_order_constraint("runtime_components", "runtime_ready")
        queue.add_order_constraint("mcp_discover", "mcp_connect")

    def _deferred_register_reloaders(self):
        """内置组件 reloader 注册（幂等，进程一次 — 顶层注册表可能在
        PluginHostService 之前已被其他模块 import kernel 注册过，幂等保护）"""
        try:
            from .builtin_reloaders import bind_runtime, register_builtin_reloaders
            from drifox_zero.kernel import get_reloader_registry

            bind_runtime(self._agent_manager)
            register_builtin_reloaders(get_reloader_registry())
        except Exception as e:
            logger.error(f"[PluginHost] 内置 reloader 注册失败: {e}")

    def _component_registry(self):
        """首屏延迟任务前也允许手动装卸，不能把空注册表的 False 当作组件失败。"""
        from drifox_zero.kernel import ComponentReloaderRegistry, get_reloader_registry

        registry = get_reloader_registry()
        if isinstance(registry, ComponentReloaderRegistry) and not registry.known_components():
            self._deferred_register_reloaders()
        return registry

    def _deferred_reload_agents(self):
        """同步加载失败后重试一次。"""
        try:
            if self._agent_manager:
                t0 = time.perf_counter()
                self._agent_manager.reload_agents()
                logger.debug(
                    f"[StartupMark] reload_agents 耗时 {(time.perf_counter() - t0) * 1000:.0f}ms（deferred）"
                )
        except Exception as e:
            logger.error(f"[PluginHost] 延迟 reload_agents 失败: {e}")

    def _deferred_reload_themes(self):
        """刷新主题"""
        try:
            self._reload_themes_from_plugins()
        except Exception as e:
            logger.error(f"[PluginHost] 延迟主题刷新失败: {e}")

    def _deferred_start_watcher(self):
        """启动插件文件变更监听（热更新，仅启动一次）"""
        try:
            self._start_plugin_watcher()
        except Exception as e:
            logger.error(f"[PluginHost] 延迟启动插件监听失败: {e}")

    def _observe_warmup(self, loaded: dict[str, set[str]]) -> None:
        """只收编已有注册，不为查询状态额外创建加载器或探测空注册。"""
        pm = self._pm_for_deferred
        if pm is None:
            return
        for component, names in loaded.items():
            for name in names:
                plugin = pm.get_plugin(name)
                if plugin and not plugin_inactive(plugin) and plugin.has_component(component):
                    if pm.is_component_enabled(name, component):
                        plugin.runtime.observe(component)


    def _deferred_rescan_plugin_tools(self):
        """插件工具按启用状态对齐重扫：工具加载发生在 import 期（早于
        pm.initialize），彼时新插件尚未被 _restore_enabled_from_settings 补齐到
        enabled 列表 → 新装插件工具被过滤；pm.initialize 已在此前完成，重扫后
        新安装插件工具注册、被禁用插件工具注销，两边同时正确。"""
        try:
            from .dependencies import plugin_tool_loader

            loaded = plugin_tool_loader.align_enabled()
            if loaded is not None:
                self._observe_warmup({"tools": loaded})
        except Exception as e:
            logger.error(f"[PluginHost] 插件工具启用状态对齐重扫失败: {e}")

    def _deferred_warmup_providers(self):
        """服务商插件（providers）：延迟初始化加载 + 热重载 watcher
        （与工具插件并列；服务商核心数据在 UI 初始化前就绪）"""
        try:
            from .dependencies import provider_loader

            self._observe_warmup({"providers": provider_loader.align_enabled()})
        except Exception as e:
            logger.error(f"[PluginHost] 服务商插件初始化失败: {e}")

    def _deferred_warmup_runtime_components(self):
        """运行时组件（model_adapters / loop_policies / storages）：
        内置实现先注册，插件目录可覆盖内置

        以 register_async 投递：本函数在后台线程执行（组件模块 import 与 registry
        注册均不访问窗口控件），完成后由队列回主线程发布就绪事件。
        """
        try:
            from .loaders.runtime_component_loader import warmup_host_components

            if getattr(self, "_desktop", False):
                from .loaders.runtime_component_loader import warmup_component

                loaded = {k: warmup_component(k) or set() for k in ("agent_runtimes", "gateways")}
                self._observe_warmup(loaded)
            else:
                self._observe_warmup(warmup_host_components())
        except Exception as e:
            logger.error(f"[PluginHost] 运行时组件 warmup 失败: {e}")

    def _deferred_preheat_http(self):
        """后台预热 HTTP 栈（httpx 及其依赖）。

        httpx 首次导入实测 1.6s（连带 click/pygments/urllib.request/http.client）。
        它最终一定要导入（运行时 发请求、config_sync），放在启动同步段会
        直接冻结 UI；放后台线程则与插件装载并行。失败不影响功能（各调用点仍
        会自行惰性导入）。
        """
        try:
            from .dependencies import http_client

            _ = http_client.build_openai_client
        except Exception as e:
            logger.warning(f"[PluginHost] HTTP 栈预热失败（不影响功能）: {e}")

    def _notify_runtime_ready(self):
        from .dependencies import event_bus

        event_bus().publish("plugin.runtime.ready")

    def _deferred_init_lsp(self):
        """初始化 LSP 管理器（多窗口共享单例）。

        [T31 现场核实结论] ``LspManager.initialize`` 的幂等守卫为
        ``if self._initialized and self._clients and not lsp_configs: return``
        ——本调用点传入非空 ``lsp_configs``（``pm.get_lsp_configs()`` 结果），
        **该守卫不生效**：每次调用都会走完整重建（先 stop_all 旧客户端再重注册）。
        run 期本方法只被 ``_defer_non_critical_plugin_init`` 调用，而后者在
        ``_init_plugin_system`` 的「首次初始化」分支内、由 ``ensure_started``
        幂等保护，进程内只执行一次 → **当前无重复初始化风险**。
        为防未来新增调用点（窗口重开路径等）踩坑，此处加类级一次性标志兜底。
        """
        try:
            pm = self._pm_for_deferred
            if pm is None:  # 防御：绕过 _defer_non_critical_plugin_init 的直接调用（正常路径必已赋值）
                logger.warning("[PluginHost] LSP 延迟初始化缺少 PluginManager 引用，跳过")
                return
            with self._deferred_once_lock:
                if self._lsp_initialized_once:
                    logger.debug("[PluginHost] LSP 已初始化过（类级标志），跳过")
                    return
                self._lsp_initialized_once = True
            # [PERF #36] 配置守卫前置：lsp_manager 顶层拉起 lsprotocol/pygls 重链
            # （~255ms）。无 LSP 配置时跳过 import 与空初始化（原空配置路径仅置
            # _initialized 标志，无实质消费差异；消费接口 _ensure_started 按需拉起）。
            lsp_configs = pm.get_lsp_configs()
            # P2：消费端过滤 load_blocked 插件的 LSP 配置（被门禁拦截的插件不注册 LSP）
            lsp_configs = self._filter_blocked_lsp_configs(pm, lsp_configs)
            if not lsp_configs:
                logger.debug("[PluginHost] 无 LSP 配置，跳过 LSP 延迟初始化")
                return
            from .dependencies import lsp_manager

            lsp_mgr = lsp_manager.get_lsp_manager()
            workdir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            lsp_mgr.initialize(workdir, lsp_configs)
            logger.info(f"[PluginHost] LspManager 延迟初始化完成，已注册 {len(lsp_mgr._clients)} 个 LSP 服务器")
            # 按需启动：不再批量预热。所有 LSP 消费接口（lsp_tools 的
            # diagnostics/symbols/definition/references/hover 等操作，
            # 经 LspManager 的 sync_get_diagnostics/sync_hover/
            # sync_go_to_definition 等方法提交）调用前均会经
            # _ensure_started 自动拉起对应 server，
            # 避免启动窗口 6+ 个 LSP 子进程集中 spawn（性能优化 T5-1）。
            # 插件热重载场景（_reload_all_plugin_subsystems）仍主动 start_all_background。
        except Exception as e:
            logger.error(f"[PluginHost] LSP 延迟初始化失败: {e}")

    def _deferred_discover_mcp(self):
        """MCP 自动发现（仅首次）。

        修复：aa8f7a6b 重构把 _discover_mcp_servers/_init_mcp_connections 迁入
        PluginHostService 时调用点丢失（原 ChatBackend 延迟创建尾部两段 try），
        启动后已启用的 MCP 服务器不会自动连接（须手动关闭+开启才启动）。
        用于加载后补启。"""
        try:
            self._discover_mcp_servers()
            # 发现完成后才知道哪些连接已启用。将 SDK 首导放在连接前的后台间隙。
            from .dependencies import mcp_sdk_bootstrap
            from .managers.plugin_manager import PluginManager
            from .dependencies import base_settings

            if base_settings().mcp_enabled.value and _has_enabled_mcp_server(
                PluginManager.get_instance().get_mcp_servers()
            ):
                mcp_sdk_bootstrap.start_warmup()
        except Exception as e:
            logger.error(f"[PluginHost] MCP 自动发现失败: {e}")

    def _deferred_connect_mcp(self):
        """MCP 建立连接（后台异步，不阻塞 UI）"""
        try:
            self._init_mcp_connections()
        except Exception as e:
            logger.error(f"[PluginHost] MCP 连接初始化失败: {e}")

    def _reload_themes_from_plugins(self):
        """插件系统初始化后，重新加载插件主题"""
        try:
            from .dependencies import appearance

            if not appearance or not appearance.themes():
                return
            appearance.reload_themes()
            # 同时更新 Settings 中的主题选项
            from .dependencies import base_configuration

            base_configuration.update_theme_options()

            # 安全网：插件主题全部加载后，确保配置中保存的主题被正确恢复。
            # 读取配置文件中的保存值，与当前值比对。若被重置（启动过程中因列表不含
            # 插件主题而被回退到系统主题），在此修正。即使当前值恰好是列表中的某个
            # 系统主题，只要与保存值不同就恢复，保证用户选择不受中间状态影响。
            from .dependencies import base_settings

            settings = base_settings()
            themes = appearance.themes()
            current = settings.ui_theme_style.value
            from .dependencies import base_paths
            import orjson as json

            config_file = base_paths.get_app_data_dir() / "app.config"
            saved_theme = None
            if config_file.exists():
                try:
                    raw = config_file.read_text(encoding="utf-8")
                    data = json.loads(raw)
                    saved_theme = data.get("UI", {}).get("ThemeStyle")
                except Exception:
                    pass

            if saved_theme and saved_theme in themes:
                if current != saved_theme:
                    settings.ui_theme_style.value = saved_theme
                    logger.info(f"[PluginHost] 从配置文件恢复保存的主题: {saved_theme} (当前: {current})")
            elif saved_theme and saved_theme not in themes:
                # 保存的主题不可用（如插件已卸载），当前值如果也不在列表中才回退
                if current not in themes and themes:
                    fallback = next(iter(themes))
                    settings.ui_theme_style.value = fallback
                    logger.info(
                        f"[PluginHost] 保存的主题 {saved_theme} 不可用，当前值 {current} 也不可用，回退至: {fallback}"
                    )

            logger.info(
                f"[PluginHost] 插件主题刷新完成，共 {len(themes)} 个主题, 当前主题: {settings.ui_theme_style.value}"
            )
        except Exception as e:
            logger.error(f"[PluginHost] 刷新插件主题失败: {e}")

    # ========== 插件热更新（watchfiles） ==========

    _plugin_watcher_started = False  # 类级别标志，确保全局只启动一次
    # 🚀 P5e：云同步抑制窗口——config_sync 下载解压 user-custom 期间抑制
    # 本 watcher 热重载链（backend 独立 watchfiles 线程），避免与 config_sync
    # 应用链（Settings 写回 + 主题刷新）两条主线程重活链同时爆发叠加阻塞。
    # _suppress_watcher_until: 抑制截止时间戳（0=不抑制）；
    # _watcher_pending_reload: 抑制窗口内被跳过的 user-custom 变更标志，
    # 由 config_sync 下载完成后兜底合并触发一次 reload_plugin_subsystems。
    _suppress_watcher_until = 0.0
    _watcher_sync_until = 0.0
    # 启动基线期截止时间戳（0=已结束）：watcher 启动后的一段窗口内，
    # 插件自身在装载期写的 runtime 文件（日志/状态/控制端点 token 等）
    # 会被当成外部变更触发即时重载（实测 browser 启动后 8s 被自己触发的
    # mcp 重载拖住主线程 ~450ms）。基线期内变更进 pending，窗口结束后
    # 走既有的合并兑底重载一次消费，不丢变更。由 main_widget 在 UI 插件
    # 全部装载完成后调 finish_watcher_baseline() 提前收口（留 2s 缓冲）。
    _watcher_baseline_until = 0.0
    _watcher_baseline_finish = 0.0
    _watcher_pending_reload = False
    # 引用计数式抑制（suppress_plugin_watcher/resume_plugin_watcher 维护，
    # 并发安装/卸载互不清除的语义基础——见模块头注释）
    _watcher_suppress_refs = 0
    # ★ 泄漏修复（P1）：watcher 闭包持有首个 backend 实例引用（self._hot_reload_requested /
    # self.plugin_changed / self._identify_* 全部走实例成员），窗口关闭不停止则实例永不可回收。
    # 用引用计数 + stop_event 实现"最后一个窗口关闭时停止 watcher"：
    #   - refcount 在 __init__（_start_plugin_watcher）递增、cleanup 递减
    #   - 归零时设置 stop_event → watch() 生成器退出 → 线程结束 → 闭包释放 → 实例可回收
    #   - 新窗口启动时 refcount 从 0 递增会重新启动 watcher（stop_event 复位），热更新不丢失
    _plugin_watcher_refcount = 0  # 活跃 backend 引用计数
    _plugin_watcher_stop = None  # threading.Event：设置后 watch() 生成器退出
    _plugin_watcher_thread = None  # 当前 watcher 线程（cleanup 归零时 join 确保退出）

    @staticmethod
    def _watch_backend(watch_prefixes):
        """在监听线程加载 watchfiles 及其异步依赖，主线程只负责登记和投递。"""
        from watchfiles import DefaultFilter, watch

        # 自定义监听过滤器：在 watchfiles 默认 DefaultFilter（已排除 .git/__pycache__/
        # .pyc/.swp 等）基础上，额外排除插件内的“易变 / vendored”目录与产物文件。
        # 这是“文件多”插件（如带 lark_oapi SDK deps 的 gateway-feishu，deps 含数千 .py）
        # 热重载卡顿的根因：clone / 导入时成千上万的文件变更事件被 watchfiles 与后续
        # 分类逻辑处理，拖垮 watcher 线程并诱发主线程重载风暴。排除后事件量降 ~95%，
        # 且不影响各组件目录（agents/hooks/commands/... 与 deps 平级，不被排除）的热更新。
        class _PluginWatchFilter(DefaultFilter):
            # watchfiles 默认也屏蔽 .pyd。只对 services 下的原生文件开放事件。
            ignore_entity_patterns = tuple(
                r"\.py[co]$" if item == r"\.py[cod]$" else item for item in DefaultFilter.ignore_entity_patterns
            )
            # 额外排除的目录段（任意层级命中即忽略其下全部变更）
            _EXTRA_SKIP_DIRS = {
                "deps",
                "node_modules",
                ".venv",
                "venv",
                "build",
                "dist",
                "install_tmp",
                "__pycache__",
                ".git",
                ".hg",
                ".svn",
                ".mypy_cache",
                ".pytest_cache",
                ".ruff_cache",
                "tmp",
                "temp",
                # 插件运行期产物目录：写图片/导出文件等，非源码，
                # 变更不触发组件重载，只会在日志里刷「跳过重载」噪音
                "generated",
                "output",
                "outputs",
                "exports",
                "downloads",
                "uploads",
                "cache",
                "logs",
            }
            # 额外排除的产物 / 缓存文件
            _EXTRA_SKIP_EXTS = (
                ".pyc",
                ".pyo",
                ".egg-info",
                ".log",
                ".tmp",
                ".bak",
                ".swp",
            )

            def __call__(self, change, path):
                if not super().__call__(change, path):
                    return False
                norm = str(path).replace("\\", "/").lower()
                # 仅检查插件内部的目录，项目位于 /tmp、cache 等路径时仍要监听。
                for prefix in watch_prefixes:
                    if norm.startswith(prefix):
                        norm = norm[len(prefix) :].partition("/")[2]
                        break
                if any(seg in self._EXTRA_SKIP_DIRS for seg in norm.split("/")):
                    return False
                if norm.endswith((".so", ".pyd", ".dylib", ".dll")) and not norm.startswith("services/"):
                    return False
                if norm.endswith(self._EXTRA_SKIP_EXTS):
                    return False
                return True

        return watch, _PluginWatchFilter()

    def _start_plugin_watcher(self):
        """启动 watchfiles 插件文件变更监听（引用计数 +1，首个 backend 启动）"""
        self._plugin_watcher_refcount += 1
        if self._plugin_watcher_started:
            return
        self._plugin_watcher_started = True
        self._reload_stopped = False

        # 收集需要监听的插件目录
        from .managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()

        watch_paths = []
        from pathlib import Path as _Path

        # 系统插件目录
        if hasattr(pm, "_SYSTEM_PLUGIN_DIR") and pm._SYSTEM_PLUGIN_DIR.exists():
            watch_paths.append(str(pm._SYSTEM_PLUGIN_DIR.resolve()))
        # 用户插件目录（开发环境下可能是相对路径，统一 resolve 为绝对路径）
        if pm._app_data_dir:
            user_plugin_dir = pm._app_data_dir / pm._USER_PLUGIN_DIR_NAME
            # 确保目录存在，否则 watcher 无法监听（用户后创建目录时热更新不生效）
            user_plugin_dir.mkdir(parents=True, exist_ok=True)
            watch_paths.append(str(user_plugin_dir.resolve()))
        # Claude Code 插件目录（同时支持两种生态）
        claude_skills_dir = getattr(pm, "_CLAUDE_USER_SKILLS_DIR", _Path.home() / ".claude" / "skills")
        claude_skills_dir.mkdir(parents=True, exist_ok=True)
        watch_paths.append(str(claude_skills_dir.resolve()))
        # [T28 L2] 不再监听 ~/.claude/plugins/cache：该目录是插件安装缓存，
        # 子目录数量大（句柄随子目录数增长），且其中的变更只反映「缓存写入」
        # 而非「插件启用状态变化」，触发重载分类属无意义开销。
        # [T36 P3] 需要让缓存插件生效时**需重启应用生效**（应用内不再提供
        # 刷新入口：UI 变更超出本优化范围，重启是明确且无歧义的路径）。

        watch_prefixes = tuple(reload_events.normalize_path(root) + "/" for root in watch_paths)
        if not watch_paths:
            logger.warning("[PluginHost] 无插件目录可监听，跳过热更新")
            return

        # 启动基线期（兜底 15s，正常由 finish_watcher_baseline 提前收口）：
        # UI 插件装载期内插件自身写文件不再触发即时重载（风暴治理）。
        self._watcher_baseline_until = self._watcher_baseline_finish or time.time() + 15.0

        logger.info(f"[PluginHost] 启动插件文件变更监听: {watch_paths}")

        # 监听器重启时保留同一条投递路径，也兼容延迟创建的宿主。
        if not self._hot_reload_requested.has_listeners(self._on_hot_reload_requested):
            self._hot_reload_requested.connect(self._on_hot_reload_requested)
        if not self._watch_batch_ready.has_listeners(self._deliver_watcher_batch):
            self._watch_batch_ready.connect(self._deliver_watcher_batch)

        # 预计算插件路径 → 插件名映射（用于快速定位变更文件所属插件）
        plugin_prefixes = self._build_plugin_path_index()

        import threading as _threading

        # 上次全部窗口关闭后 stop_event 可能处于 set 状态（watch() 已退出），
        # 此处重建新事件，支持 watcher 在下一个 backend 上重启（热更新不丢失）。
        self._plugin_watcher_stop = _threading.Event()

        self._watcher_dedup_lock = threading.Lock()
        self._watcher_dedup_cache = {}
        self._recent_changes = reload_events.RecentChanges()
        self._watcher_prefixes_ref = [plugin_prefixes]
        self._watcher_pending_changes = set()
        self._watcher_pending_reload = False
        self._watcher_pending_lock = threading.Lock()
        stop = self._plugin_watcher_stop
        warmup = getattr(self, "_source_warmup", None)
        self._source_warmup = None

        def _watch_loop():
            from .loaders.tool_preflight import close_compiler, expire_pending

            # 只读路径和清单。注册、卸载、权限变更一律交给主线程。
            try:
                from drifox_zero.loaders import _service_code
                from drifox_zero.loaders.live_source import expire_prepared, missed_changes, track_sources

                try:
                    watch, watch_filter = self._watch_backend(watch_prefixes)
                except ImportError:
                    logger.warning("[PluginHost] watchfiles 未安装，插件热更新不可用。pip install watchfiles")
                    return
                if warmup is not None:
                    warmup.join()
                if stop.is_set():
                    return
                track_sources()
                for first_batch, changes, gap in _watch_batches(watch, watch_paths, watch_filter, stop):
                    if stop.is_set():
                        return
                    if first_batch:
                        # watch() 已注册文件事件，即使此时没有新事件也要核对启动期间的变更。
                        # 源码基线由进程共享，重启监听或切换分发目录后只补本次监听根内的修改。
                        changes = set(changes) | {
                            (2, str(path))
                            for path in missed_changes()
                            if reload_events.normalize_path(path).startswith(watch_prefixes)
                        }
                        if gap is not None:
                            index = self._watcher_prefixes_ref[0]
                            changes.update(reload_events.recover_edits(index, watch_prefixes, gap, watch_filter, stop))
                    # 静默时也能收口抑制期，不必等下一次编辑来唤醒 pending。
                    expire_pending()
                    expire_prepared()
                    _service_code.expire()
                    if not changes:
                        if self._watcher_pending_reload and not self._watcher_suppressed():
                            self.consume_watcher_pending()
                        continue
                    relevant_changes = []
                    for change_type, change_path in changes:
                        p = self._normalize_watch_path(change_path)
                        # 跳过 git/__pycache__/pyc 等无关文件
                        if ".git" in p or "__pycache__" in p or p.endswith(".pyc"):
                            continue
                        # 目录的 Change.modified 是子项变更的副作用（如 __pycache__ 创建/删除导致
                        # 父目录 ui/ 被标记为 modified），实际变更已被子项事件或 DefaultFilter 捕获，
                        # 过滤掉避免误触发跨插件重载。
                        if change_type == 2:  # Change.modified
                            # 以分隔符结尾 or 不含扩展名 → 疑似目录
                            if p.endswith(("\\", "/")) or "." not in p.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]:
                                continue
                        # 跳过用户自定义目录中的内部数据文件（避免自我触发）
                        # 这些是 hook 持久化的数据文件，不是插件源码，修改它们不需要触发插件热更新
                        if "user-custom" in p:
                            pname = change_path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
                            if pname in ("hooks_overrides.json", "hooks.json", "hook_states.json"):
                                continue
                        relevant_changes.append((change_type, change_path))

                    if not relevant_changes:
                        continue
                    if self._watcher_suppressed():
                        with self._watcher_pending_lock:
                            self._watcher_pending_changes.update(relevant_changes)
                            self._watcher_pending_reload = True
                        continue
                    if self._watcher_pending_reload:
                        with self._watcher_pending_lock:
                            relevant_changes.extend(self._watcher_pending_changes)
                            self._watcher_pending_changes.clear()
                            self._watcher_pending_reload = False
                    if stop is not self._plugin_watcher_stop or stop.is_set():
                        return
                    self._dispatch_watcher_changes(relevant_changes, self._watcher_prefixes_ref[0])
            except Exception as e:
                logger.error(f"[PluginHost] watchfiles 监听异常退出: {e}")
            finally:
                close_compiler()

        import threading as _threading

        t = _threading.Thread(target=_watch_loop, daemon=True, name="plugin-watcher")
        self._plugin_watcher_thread = t
        t.start()

    @classmethod
    def suppress_watcher_for_sync(cls, duration: float) -> None:
        """同步窗口可以续期。其它插件的安装、卸载或暂停超时不改变它。"""
        with _watcher_suppress_lock:
            cls._watcher_sync_until = max(cls._watcher_sync_until, time.time() + duration)

    def _watcher_suppressed(self) -> bool:
        """安装、配置同步和启动基线期任一未结束时均暂存变更。"""
        now = time.time()
        if self._watcher_suppress_refs:
            _expire_watcher_holds(now)
        return self._watcher_suppress_refs > 0 or now < max(
            self._suppress_watcher_until, self._watcher_sync_until, self._watcher_baseline_until
        )

    def consume_watcher_pending(self) -> bool:
        """Consume suppressed file changes without falling back to a global reload."""
        lock = self.__dict__.get("_watcher_pending_lock")
        if lock is None:
            if not getattr(self, "_watcher_pending_reload", False):
                return False
            pending_changes = list(self.__dict__.get("_watcher_pending_changes", []))
            self.__dict__.get("_watcher_pending_changes", []).clear()
        else:
            with lock:
                if not self._watcher_pending_reload:
                    return False
                pending_changes = list(self._watcher_pending_changes)
                self._watcher_pending_changes.clear()
                self._watcher_pending_reload = False
        if lock is None:
            self._watcher_pending_reload = False
        if not pending_changes:
            return False
        prefixes_ref = self.__dict__.get("_watcher_prefixes_ref")
        prefixes = prefixes_ref[0] if prefixes_ref else self._build_plugin_path_index()
        self._dispatch_watcher_changes(pending_changes, prefixes)
        return True

    def reload_idle_ms(self) -> int | None:
        """供界面安排启动维护。准备、排队和提交期间返回 0，尚无变更时返回 None。"""
        if self.__dict__.get("_reload_pending") or self.__dict__.get("_watch_preparing"):
            return 0
        last = self.__dict__.get("_last_reload_activity")
        return max(0, int((time.monotonic() - last) * 1000)) if last is not None else None

    def _dispatch_watcher_changes(self, changes, prefixes):
        self._watch_preparing = True
        try:
            self._emit_precise_known_changes(changes, prefixes)
        except Exception:
            logger.exception("[PluginHost] 插件变更批次解析失败，继续监听")
        finally:
            self._last_reload_activity = time.monotonic()
            self._watch_preparing = False

    def _identify_new_plugin_names(self, changes) -> set[str]:
        """只探测扫描器认可的直接子目录，不沿未知路径向上查找任意清单。"""
        from .managers.plugin_manager import PluginManager, _load_manifest_file, _normalize_plugin_name

        pm = PluginManager.get_instance()
        roots = {self._normalize_watch_path(root): kind for kind, root in pm._discovery_roots()}
        candidates = set()
        # 同批解压的文件常共用父目录。只记录不是发现根的目录，命中后其祖先已经查过。
        # 发现根本身不能跳过，否则同批的其他一级子目录会漏掉；下一批仍重新识别。
        visited = set()
        for _, change_path in changes:
            parent = Path(change_path)
            while True:
                base = parent.parent
                if base in visited:
                    break
                if self._normalize_watch_path(base) in roots:
                    candidates.add(parent)
                    break
                if base == parent:
                    break
                visited.add(base)
                parent = base
        names = set()
        for parent in candidates:
            manifest = pm._manifest_file_for(parent)
            if manifest is None:
                continue
            parsed = _load_manifest_file(manifest)
            if parsed is None:
                continue
            name = _normalize_plugin_name(parsed[0].get("name"), parent.name)
            if not name:
                continue
            kind = roots[self._normalize_watch_path(parent.parent)]
            active = pm.get_plugin(name)
            if active is not None:
                # 当前生效目录已被索引命中。未知目录只在它可能取代生效副本时触发重扫。
                if kind == "user":
                    if active.plugin_type == "user" or not pm._allow_user_override():
                        continue
                elif kind != "claude" or active.plugin_type != "system":
                    continue
            if name != parent.name:
                # 仅传路径线索。主线程再次按有效根、最新清单和覆盖策略核实。
                pm.note_discovery_path(kind, name, parent)
            names.add(name)
        return names

    def finish_watcher_baseline(self) -> None:
        """启动装载完成，提前收口 watcher 基线期（留 2s 缓冲后恢复即时热更新）。

        由 main_widget 在 UI 插件全部装载完成后调用；窗口内累积的变更
        由 _watch_loop 既有逻辑合并为一次兑底重载，不丢变更。
        """
        now = time.time()
        self._finish_ui_compilation()
        # 有时首窗先装完，延迟队列随后才注册监听器。保留收口时间，避免从头再等 15 秒。
        if not self._watcher_baseline_finish:
            self._watcher_baseline_finish = now + 2.0
        if self._watcher_baseline_until > now:
            self._watcher_baseline_until = min(self._watcher_baseline_until, now + 2.0)
            logger.debug("[PluginHost] watcher 启动基线期收口（2s 缓冲后恢复即时热更新）")
        elif self._watcher_baseline_until:
            # 过期残留时间戳直接清零：收口只收缩不置零的话，残留的过期正数
            # 会让后续每个新窗口的收口调用都误打本日志，看起来像热更新
            # 被反复重启/插件被重载（实际无任何行为）
            self._watcher_baseline_until = 0.0

    def _stop_plugin_watcher(self, wait: bool = True):
        """backend 关闭时递减 watcher 引用计数；归零时停止 watchfiles 线程。

        泄漏修复（P1）：watcher 闭包持有启动它的第一个 backend 实例引用
        （self._hot_reload_requested / self.plugin_changed / self._identify_*），
        若窗口关闭而线程不退出，该实例（及其整棵窗口对象树）永远无法被 GC。

        - refcount > 0：仍有活跃窗口，维持 watcher（热更新继续工作）
        - refcount == 0：设置 stop_event → watch() 生成器退出 → join 等待线程结束
          → 闭包释放 → 首个 backend 实例可回收；同时复位标志，允许新窗口
          重新启动 watcher（stop_event 在 _start_plugin_watcher 中重建），热更新不丢失。

        Args:
            wait: 归零时是否在调用线程（通常是主线程）等 watcher 线程退出。
                默认 True——窗口关闭但进程存活（托盘驻留）时必须等，否则闭包
                引用不释放、且新窗口重开 watcher 会与旧线程监听同一批目录。
                应用退出路径传 False，由非守护线程限时等待编译器回收，避免阻塞 Qt。
        """
        self._plugin_watcher_refcount = max(0, self._plugin_watcher_refcount - 1)
        if self._plugin_watcher_refcount > 0:
            return
        self._reload_stopped = True
        self._reload_timer = None
        self._reload_pending = False
        self._pending_reload_targets = set()
        self._pending_source_paths = {}
        self._pending_watch_roots = {}
        self._turn_waiting = {}
        self._pending_preflight = {}
        for key in ("_batch_compiler", "_ahead_compiler"):
            compiler = self.__dict__.pop(key, None)
            if compiler is not None:
                compiler.close()
        self._reload_batch = None
        stop = self._plugin_watcher_stop
        if stop is not None:
            stop.set()
        t = self._plugin_watcher_thread
        if t is not None and t is not threading.current_thread() and t.is_alive():
            try:
                if wait:
                    t.join(timeout=2.0)
                else:
                    # watchfiles 可能仍在等待下一轮超时。守护线程的 finally 会关闭子解释器，
                    # 不应与 CPython 终结主解释器并发，也不能在 Qt 退出信号里等这段时间。
                    threading.Thread(
                        target=t.join, kwargs={"timeout": 2.0}, daemon=False, name="plugin-watcher-shutdown"
                    ).start()
            except RuntimeError as exc:
                logger.warning(f"[PluginHost] 等待监听线程退出失败: {exc}")
        self._plugin_watcher_thread = None
        self._plugin_watcher_started = False

    @staticmethod
    def _confirm_plugin_root_deleted(plugin_name: str, plugin_prefixes: Dict[str, str], relevant_changes: list) -> bool:
        """核实「插件根目录被删除」事件是否属实（磁盘二次确认）。

        watchfiles 在 Windows 上可能对仍存在的目录误报 Deleted（杀毒扫描/索引服务/
        资源管理器刷新等批量触碰目录句柄，表现为多个插件根在数百 ms 内连续"被删除"）。
        若不核实直接全组件卸载，目录实际仍在 → 随后变更事件又触发重载 → 主线程同步
        重建全部 UI 组件（设置卡/欢迎卡/输入按钮），UI 插件越多阻塞越久，形成用户可
        感知的整软件卡死风暴。

        Returns:
            True: 删除事件属实（磁盘上目录确实不存在），调用方可安全触发全组件卸载；
            False: 无删除事件，或磁盘上目录仍存在（误报，忽略）。
        """
        for path, name in plugin_prefixes.items():
            if name != plugin_name:
                continue
            normalized_path = PluginHostService._normalize_watch_path(path)
            deleted = [
                cp for ct, cp in relevant_changes
                if ct == 3 and PluginHostService._normalize_watch_path(cp) == normalized_path
            ]
            if not deleted:
                continue
            # 索引已转小写，大小写敏感的卷还需要按原始事件路径复核。
            if any(os.path.isdir(cp) for cp in deleted) or os.path.isdir(path):
                logger.info(
                    f"[PluginHost] 插件 [{plugin_name}] 收到根目录删除事件，"
                    f"但磁盘上目录仍存在（watchfiles 误报），忽略全组件卸载"
                )
                return False
            return True
        return False

    def _build_plugin_path_index(self) -> Dict[str, str]:
        """构建插件路径前缀 → 插件名的映射表

        前缀不带尾部分隔符，匹配时同时支持目录本身和目录内文件。
        Returns:
            {小写路径: 插件名}
        """
        from .managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        epoch = getattr(pm, "watch_path_epoch", None)
        return reload_events.PathIndex(pm.list_plugins(), epoch)

    @staticmethod
    def _watch_index_current(index) -> bool:
        if not isinstance(index, reload_events.PathIndex) or index.epoch is None:
            return False
        from .managers.plugin_manager import PluginManager

        return index.epoch is getattr(PluginManager.get_instance(), "watch_path_epoch", None)

    _normalize_watch_path = staticmethod(reload_events.normalize_path)

    def _identify_plugin_from_changes(self, changes: list, plugin_prefixes: Dict[str, str]) -> Optional[str]:
        names = self._identify_all_affected_plugins(changes, plugin_prefixes)
        return "__ALL__" if len(names) > 1 else next(iter(names), None)

    def _identify_all_affected_plugins(self, changes: list, plugin_prefixes: Dict[str, str]) -> set:
        return set(reload_events.partition(changes, plugin_prefixes)[0])

    def _identify_component_from_changes(self, changes: list, plugin_prefixes: Dict[str, str], plugin_name: str) -> str:
        """从变更文件路径识别所属组件子目录

        Args:
            changes: [(Change, path_str), ...]
            plugin_prefixes: 插件路径 → 插件名 映射
            plugin_name: 已识别出的插件名

        Returns:
            "agents" | "hooks" | "commands" | "themes" | "skills" | "mcp" | "lsp" | "ui"
            | "" (根目录/无法确定)

        注意：watchfiles 会把同一批变更聚合。一次 batch 中可能同时
        修改多个组件目录下的文件（如同时编辑 commands/ 和 skills/）。
        本方法只返回第一个匹配的组件，多组件场景请使用
        `_identify_all_components_from_changes()` 并配合 watch_loop 多次 emit。
        """
        components = self._identify_all_components_from_changes(changes, plugin_prefixes, plugin_name)
        if not components:
            return ""
        # 优先返回优先级最高的组件（与原行为兼容：先匹配的先返回）
        return sorted(components, key=lambda c: self._COMPONENT_ORDER.get(c, 99))[0]

    # 组件优先级（用于在多组件批处理中决定先后顺序）
    # agents 最先：它会影响 commands 和 hooks 同步
    # G2：单一事实源在 kernel.COMPONENT_ORDER，此处仅转成 rank dict
    # （kernel 未登记的组件 get(c, 99) 兜底，行为与原 8 项本地表一致）
    _COMPONENT_ORDER = {name: rank for rank, name in enumerate(COMPONENT_ORDER)}

    def _identify_all_components_from_changes(
        self, changes: list, plugin_prefixes: Dict[str, str], plugin_name: str
    ) -> set:
        groups, _ = reload_events.partition(changes, plugin_prefixes)
        group = groups.get(plugin_name, {})
        reload_events.filter_tools(plugin_name, group, plugin_prefixes)
        return set(group) - {""}

    def _identify_components_from_changes_fallback(self, plugin_name: str, changes: list) -> list:
        from .managers.plugin_manager import PluginManager

        plugin = PluginManager.get_instance().get_plugin(plugin_name)
        if not plugin:
            return []
        components = self._identify_all_components_from_changes(changes, {str(plugin.path): plugin_name}, plugin_name)
        return sorted(components, key=lambda c: self._COMPONENT_ORDER.get(c, 99))

    @staticmethod
    def _coalesce_manifest_dispatch(components, plugin_name: str = ""):
        """同批变更含 __manifest__ 时归并为一次全量派发

        __manifest__ 分支会遍历该插件**全部**已声明组件逐个重载（见
        _reload_single_plugin），同批再派发 ui/agents 等具体组件等于白跑一遍。
        实测 29 文件批量保存同时命中 ui+__manifest__：ui 被完整 import 两次
        （rmtree __pycache__ + exec 整个 ui 包），主线程双倍占用。

        Returns:
            与入参同类型（set 或 list）；含 __manifest__ 时只保留它
        """
        if "__manifest__" not in components or len(components) <= 1:
            return components
        if plugin_name:
            logger.debug(
                f"[PluginHost] 插件 [{plugin_name}] 同批含 __manifest__，"
                f"归并派发（丢弃 {sorted(c for c in components if c != '__manifest__')}）"
            )
        return ["__manifest__"] if isinstance(components, list) else {"__manifest__"}

    def _emit_precise_known_changes(self, changes, prefixes) -> bool:
        """统一处理即时、抑制期和混合批次，未命中索引的子集独立重试。"""
        # 每批事件只向主线程投递一次。token 取自解析前，停止后排队中的旧信号不能复活。
        stop = self.__dict__.get("_plugin_watcher_stop")
        if stop is not None and stop.is_set():
            return False
        started = time.monotonic()
        requests = []
        sources = {}
        preflight = {}
        # 手动重扫也可能切换来源。先检查旧路径是否还属于该插件，不能只在未命中时补扫。
        if isinstance(prefixes, reload_events.PathIndex) and not self._watch_index_current(prefixes):
            prefixes = self._build_plugin_path_index()
        groups, unknown = reload_events.partition(changes, prefixes)
        if unknown and not self._watch_index_current(prefixes):
            prefixes = self._build_plugin_path_index()
            more, unknown = reload_events.partition(unknown, prefixes)
            for name, additions in more.items():
                group = groups.setdefault(name, {})
                for component, events in additions.items():
                    group.setdefault(component, []).extend(events)
        from drifox_zero.distribution import bundled

        # 只对实际改到 Python 源码的插件计数。随包源码和普通入口有独立的候选缓存，
        # 文档、资源或其它插件的大批安装不能让一次大模块编辑退回 Qt 线程编译。
        on_watcher = threading.current_thread() is self._plugin_watcher_thread
        from .loaders.batch_preflight import collect, needs_queue, needs_source_queue, prepare_group

        queued = False
        if on_watcher:
            queued = stop is not None and isinstance(prefixes, reload_events.PathIndex) and needs_queue(groups)
        remaining = {True: 8, False: 8}
        for name, group in sorted(groups.items()):
            if "" in group and self._confirm_plugin_root_deleted(name, prefixes, group[""]):
                requests.append((name, ""))
                continue
            group.pop("", None)
            # 先消重再做语法分析。大批安装不在监听线程逐插件编译，避免阻塞后续事件。
            components = {c for c, events in group.items() if not self._is_watcher_duplicate(name, c, events)}
            system_source = "services" in components and name in bundled()
            if components and isinstance(prefixes, reload_events.PathIndex) and name not in bundled():
                from .loaders.legacy_sdk import _helpers

                _helpers.mark(prefixes.paths.get(name), group, components)
            if on_watcher:
                root = prefixes.paths[name] if isinstance(prefixes, reload_events.PathIndex) else None
                # 按文件而非插件数分配候选名额，避免多入口插件挤出前面插件的候选。
                count = sum(kind != 3 and str(path).endswith(".py") for c in components for kind, path in group[c])
                defer = queued and bool(components - {"services", "__manifest__"})
                if system_source and stop is not None and root is not None:
                    defer |= needs_source_queue(group["services"])
                if count and not defer and (count <= remaining[system_source] or remaining[system_source] == 8):
                    remaining[system_source] = max(0, remaining[system_source] - count)
                    if prepare_group(name, root, components, group):
                        continue
                elif count and root is not None:
                    if files := collect(root, group, components):
                        preflight[name] = (root, files)
            if system_source:
                sources[name] = tuple({Path(path) for _, path in group["services"]})
            elif "__manifest__" in components and name in bundled() and isinstance(prefixes, reload_events.PathIndex):
                # 监听器只改清单也必须重新发布服务；空路径保留给手动整包核查。
                sources[name] = (prefixes.paths[name] / ".drifox-plugin/plugin.json",)
            if "tools" in components:
                reload_events.filter_tools(name, group, prefixes)
                if "tools" not in group:
                    components.discard("tools")
            components = self._coalesce_manifest_dispatch(components, name)
            for component in sorted(components, key=lambda c: self._COMPONENT_ORDER.get(c, 99)):
                requests.append((name, component))
        new_names = set()
        if unknown:
            try:
                new_names = self._identify_new_plugin_names(unknown)
            except Exception:
                # 已知组件已记录文件版本，不能让未知目录的探测失败吞掉本批有效请求。
                logger.exception("[PluginHost] 新插件探测失败，继续派发已识别的组件")
        if new_names:
            from .managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            for name in sorted(new_names):
                if pm.has_plugin(name):
                    requests.append((name, "__manifest__"))
                else:
                    requests.append((self._NEW_PLUGIN_SENTINEL, name))
        if requests:
            if stop is None:
                self._merge_source_paths(sources)
                for name, component in requests:
                    self._hot_reload_requested.emit(name, component)
            elif not stop.is_set():
                structural = (
                    bool(new_names)
                    or any(not c or c == "__manifest__" for _, c in requests)
                    or any(kind == 3 for kind, _ in changes)
                )
                # 来源可能在投递前或等待分片时切换。结构事件仍需重新发现，不绑定旧目录。
                roots = {}
                if isinstance(prefixes, reload_events.PathIndex) and prefixes.epoch is not None:
                    roots = {
                        (name, part): prefixes.paths[name]
                        for name, part in requests
                        if name in prefixes.paths and part and part != "__manifest__"
                    }
                args = (stop, tuple(requests), structural, sources, roots, started)
                if preflight:
                    self._watch_batch_ready.emit(*args, preflight)
                else:
                    self._watch_batch_ready.emit(*args)
        return bool(groups or new_names)

    def _merge_source_paths(self, sources):
        # 文件和请求一起送达。监听线程不能提前改动正在提交的批次，手动重载也不消费待投递的路径。
        if sources:
            pending = self.__dict__.setdefault("_pending_source_paths", {})
            for name, paths in sources.items():
                # None 表示这一批已有显式整插件刷新，随后抵达的修改不能把范围缩窄。
                if (files := pending.setdefault(name, set())) is not None:
                    files.update(paths)

    def _deliver_watcher_batch(
        self, stop, requests, structural: bool, sources=None, roots=None, started=None, preflight=None
    ) -> None:
        """主线程统一收齐后再开定时器。保持原来的单组件通知与顺序。"""
        if stop is not self._plugin_watcher_stop or stop.is_set():
            return
        from .managers.plugin_manager import PluginManager

        previous = self.__dict__.get("_watch_batch_delay"), self.__dict__.get("_watch_request")
        # 普通编辑从收到文件批次时计时。预编译和排队已花掉的时间不再重复等待。
        # 安装和清单写入仍保留完整稳定窗口，普通更新至少让出一次事件循环。
        elapsed = max(0, int((time.monotonic() - started) * 1000)) if started is not None else 0
        single_tool = started is not None and not preflight and len(requests) == 1 and requests[0][1] == "tools"
        self._watch_batch_delay = 35 if structural else 1 if single_tool else max(1, 5 - elapsed)
        try:
            for name, component in requests:
                if stop.is_set():
                    break
                key = (name, component)
                root = roots.get(key) if roots else None
                if root is not None and getattr(PluginManager.get_instance().get_plugin(name), "path", None) != root:
                    continue
                if component in ("services", "__manifest__") and sources and name in sources:
                    if self.__dict__.get("_pending_watch_roots", {}).get(key, root) != root:
                        pending = self.__dict__.get("_pending_source_paths", {})
                        if pending.get(name) is not None:
                            pending.pop(name, None)
                    self._merge_source_paths({name: sources[name]})
                if preflight and name in preflight:
                    directory, files = preflight.pop(name)
                    jobs = self.__dict__.setdefault("_pending_preflight", {})
                    old = jobs.get(name)
                    if old and old[0] == directory:
                        from .loaders.tool_preflight import _MAX_BATCH_FILES

                        for part, paths in old[1].items():
                            files[part] = set(sorted(paths | files.get(part, set()))[:_MAX_BATCH_FILES])
                    jobs[name] = (directory, files)
                self._watch_request = (key, root)
                self._hot_reload_requested.emit(name, component)
        finally:
            self._watch_batch_delay, self._watch_request = previous

    def _is_watcher_duplicate(self, plugin_name: str, component: str, events) -> bool:
        # Windows 可能只报告清单目录属性变化。按已加载清单的来源和内容判断，
        # 避免重启运行中的服务。目录时间戳也无法区分连续改写的清单。
        if component == "__manifest__" and events and all(
            kind == 2 and Path(path).name == ".drifox-plugin" for kind, path in events
        ):
            from .managers.plugin_manager import PluginManager

            plugin = PluginManager.get_instance().get_plugin(plugin_name)
            return bool(
                plugin
                and not plugin.manifest_pending
                and all(Path(path).parent == plugin.path for _, path in events)
                and plugin.manifest_matches_disk()
            )
        if "_watcher_dedup_cache" not in self.__dict__:
            return False
        if "_recent_changes" not in self.__dict__:
            self._recent_changes = reload_events.RecentChanges()
        key = (plugin_name, component)
        revision = reload_events.file_revision(events)
        with self._watcher_dedup_lock:
            return self._recent_changes.duplicate(key, revision, self._watcher_dedup_cache.get(key))

    def _on_hot_reload_requested(self, plugin_name: str, component: str):
        """实际监听先收齐同批信号。同步调用方保留首拍立即生效的行为。"""
        if self.__dict__.get("_reload_stopped"):
            return
        if self._plugin_watcher_started:
            delay = self.__dict__.get("_watch_batch_delay") or 25
            self._schedule_debounced_reload(plugin_name, component, delay=delay)
            return
        now = time.time()
        last = getattr(self, "_last_reload_at", 0.0)
        if now - last < 0.3:
            # 去抖窗口内：不立即重载，改为计划一次合并兜底（仅执行一次）
            # 精准请求保真（2026-11-01）：携带 (plugin, component) 攒入待重载集合，
            # 到期后逐个精准重载；原实现丢弃组件信息一律全量，
            # 而 reload_plugin_subsystems 的 rescan 门禁对系统插件内部文件变更恒空，
            # 导致 agents/hooks/commands 等修改被静默跳过、永不生效
            self._schedule_debounced_reload(plugin_name, component)
            return
        self._last_reload_at = now
        try:
            result = self._do_single_reload(plugin_name, component)
            # ★ __NEW__ 是哨兵而非真名：其真实插件名由 component 参数承载
            # （见 _do_single_reload → _reload_new_plugin(component)）。若原样广播，
            # 窗口拿到的 _plugin_name="__NEW__"，据此溯源 UI 槽位必然落空
            # （轨迹记在真实插件名下）→ 退化成全量刷新，新装插件的精准安装失效。
            # 此处解析成真实插件名再广播。
            _broadcast_name = component if plugin_name == self._NEW_PLUGIN_SENTINEL else plugin_name
            self.emit_plugin_changed(result, _broadcast_name)
        except Exception as e:
            logger.error(f"[PluginHost] 插件热更新失败: {e}")
        finally:
            # 重载完成后重建 watchfiles 路径索引（finally 保证异常路径也更新，
            # 否则已注册插件会被反复识别为"新插件"，触发 bridge.json 自触发循环）
            self._rebuild_watcher_prefixes()

    @staticmethod
    def _replay_pending_config_cards() -> int:
        """把 rescan 期间登记的 config_schema 自动设置卡回放到 UI 注册表

        PluginManager 扫描期只把 schema 写进 _pending_config_cards（零 UI import），
        真正的 register_settings_card 由 replay_config_cards 回放；该方法原先只在
        启动 _after_plugins_loaded 调一次。运行期热重载/安装/启停同样会经 rescan
        重新登记 pending，却无人回放——UIPluginRegistry 里仍是旧卡（或没有卡），
        已打开的系统配置重建也读不到新增配置项，只能新开窗口/标签页（新 backend
        走启动回放）才出现。

        放在插件变更广播前执行：各窗口收到 plugin_changed 后会重建插件设置卡，
        回放必须先落地，UI 才能拿到最新卡清单。幂等（pending 为空即返回 0），
        UI 栈不可用（headless）时 replay 内部降级为 0。
        """
        try:
            from .managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            if not pm.is_initialized():
                return 0
            count = pm.replay_config_cards()
            if count:
                logger.debug(f"[PluginHost] 插件变更前回放设置卡 {count} 张")
            return count
        except Exception as e:
            logger.warning(f"[PluginHost] 回放插件设置卡失败: {e}")
            return 0

    def emit_plugin_changed(self, result: dict, plugin_name: str = "", action: Optional[str] = None) -> None:
        """广播插件变更结果到全部活跃 backend 的 plugin_changed 信号

        附加事件标识（仅广播用，不污染业务 result 消费方）：
        - _event_seq：实例级递增序号——同一事件广播到多 backend/多窗口时
          指纹一致可去重；不同事件即使 result 相同（如 10s 内连续热重载
          两个插件均为 {ui: True}）也不会被窗口级指纹短窗误吞。
        - _plugin_name：本次变更的插件名（"" = 全量/合并路径），UI 据此
          精准重绘该插件已挂载的视图（消息内容块 / 浮动卡片 / 欢迎卡片）。

        PluginChanged hook：重载完成后同步触发（diff 明细见 _trigger_plugin_changed_hook），
        hook 输出经 on_hook_finished → _hook_message_queue 注入，AI 下一轮对话可见。

        Args:
            action: 变更动作语义。None 时按 plugin_name 自动推断：
                _NEW_PLUGIN_SENTINEL → installed；插件已不在注册表 → uninstalled；
                其余（热重载/全量/更新）→ updated。市场路径传精确值
                （installed/updated/uninstalled/enabled/disabled）
        """
        # 设置卡回放：热重载/安装/启停都经 rescan 重新登记 pending，启动期那次
        # replay 覆盖不到。先落地，随后的 UI 重建才能读到最新卡清单。
        self._replay_pending_config_cards()
        # PluginChanged hook 触发（广播前，result 尚未被 _event_seq 污染）
        try:
            self._trigger_plugin_changed_hook(result, plugin_name, action)
        except Exception as e:
            logger.debug(f"[PluginHost] PluginChanged hook trigger failed: {e}")

        seq = getattr(self, "_hot_reload_seq", 0) + 1
        self._hot_reload_seq = seq
        annotated = dict(result)
        annotated["_event_seq"] = seq
        annotated["_plugin_name"] = plugin_name
        self._last_reload_activity = time.monotonic()
        from .services.desktop_runtime import change_event_v1

        event = change_event_v1(result, plugin_name, seq)
        self.plugin_changed.emit(annotated)
        self.desktop_changes_v1.emit(event)

    def _infer_plugin_changed_action(self, plugin_name: str) -> str:
        """按 plugin_name 推断 PluginChanged 的 action 语义"""
        if plugin_name == self._NEW_PLUGIN_SENTINEL:
            return "installed"
        if plugin_name:
            try:
                from .managers.plugin_manager import PluginManager

                if not PluginManager.get_instance().has_plugin(plugin_name):
                    return "uninstalled"
            except Exception:
                pass
        return "updated"

    def _trigger_plugin_changed_hook(self, result: dict, plugin_name: str, action: Optional[str]) -> None:
        """在主线程通知会话服务，确保各标签页先收到 hook，再收到 UI 事件。"""
        from .dependencies import hook_events

        hook_events.trigger_plugin_changed_hook(
            {
                "action": action if action is not None else self._infer_plugin_changed_action(plugin_name),
                "plugin_name": plugin_name if plugin_name != self._NEW_PLUGIN_SENTINEL else "",
                "components": {k: v for k, v in result.items() if not k.startswith("_")},
            },
            synchronous=True,
        )

    def _schedule_debounced_reload(self, plugin_name: str = "", component: str = "", *, delay=300):
        """固定窗口合并，不因连续保存而推迟首批。"""
        # 尚未开始的插件可以就地合并。已经弹出的插件即使再次保存，也不得插到队首。
        batch = self.__dict__.get("_reload_batch")
        real_name = component if plugin_name == self._NEW_PLUGIN_SENTINEL else plugin_name
        waiting = batch.targets.get(real_name) if batch is not None else None
        targets = waiting if waiting is not None else self.__dict__.setdefault("_pending_reload_targets", set())
        key = (plugin_name, component)
        request = self.__dict__.get("_watch_request")
        if plugin_name and component == "__manifest__" and (not request or request[0] != key):
            self.__dict__.setdefault("_pending_source_paths", {})[plugin_name] = None
        roots = self.__dict__.setdefault("_pending_watch_roots", {})
        # 手动请求与内部依赖刷新对当前生效目录有效，不能被同批文件事件收窄。
        if not request or request[0] != key or request[1] is None:
            roots.pop(key, None)
        elif key not in targets or key in roots:
            roots[key] = request[1]
        targets.add(key)
        if waiting is not None or self.__dict__.get("_reload_pending"):
            return
        self._reload_pending = True
        self._arm_reload_timer(delay)

    def _arm_reload_timer(self, delay: int):
        # 静态 singleShot 无法取消。关闭后重新启动时旧回调不能消费新批次或触发全量扫描。
        token = self._reload_timer = object()

        def run():
            if self._reload_timer is token and (self._pending_reload_targets or self.__dict__.get("_reload_batch")):
                self._do_debounced_reload()

        dispatch.call_later(delay, run)

    _RELOAD_BUDGET_MS = 6.0

    def _take_reload_batch(self) -> _ReloadBatch:
        """一个批次只分组和拓扑排序一次，跨调度分片保留原来的先后顺序。"""
        from .managers.plugin_manager import PluginManager
        from drifox_zero.plugin_deps import declared_of, topo_order

        targets = self.__dict__.get("_pending_reload_targets", set())
        groups: dict[str, set[tuple[str, str]]] = {}
        for name, component in targets:
            if name:
                real_name = component if name == self._NEW_PLUGIN_SENTINEL else name
                groups.setdefault(real_name, set()).add((name, component))
        names = sorted(groups)
        if len(names) > 1:
            try:
                pm = PluginManager.get_instance()
                names = topo_order(names, {n: declared_of(pm.get_plugin(n)) for n in names})
            except Exception:
                # 插件发现异常也应允许后续编辑继续入队，实际装载仍逐个检查依赖门禁。
                logger.exception("[PluginHost] 依赖顺序读取失败，本批按插件名处理")
        # dict.popitem 从末尾取，空名全量请求始终在本批精准请求后执行。
        batch = {"": set()} if not targets or ("", "") in targets else {}
        batch.update((name, groups[name]) for name in reversed(names))
        self._pending_reload_targets = set()
        return _ReloadBatch(batch)

    def _current_watch_targets(self, name, group):
        roots = self.__dict__.get("_pending_watch_roots")
        if not roots or not any(key in roots for key in group):
            return group
        from .managers.plugin_manager import PluginManager

        path = getattr(PluginManager.get_instance().get_plugin(name), "path", None)
        for key in tuple(group):
            if roots.pop(key, path) != path:
                group.remove(key)
                if key[1] == "services":
                    self.__dict__.get("_pending_source_paths", {}).pop(name, None)
        return group

    def _prepare_next_entry(self, batch, files):
        """只预读下一份独立大入口。结果仍按原依赖次序在主线程复核并提交。"""
        if len(batch.targets) < 2 or not self._single_large_entry(files):
            return
        from concurrent.futures import Future

        from .loaders.batch_preflight import BatchCompiler
        from .managers.plugin_manager import PluginManager

        names = reversed(batch.targets)
        next(names)
        name = next(names)
        job = self._pending_preflight.get(name)
        if not job or not self._single_large_entry(job[1]):
            return
        root, files = job
        plugin = PluginManager.get_instance().get_plugin(name)
        if plugin is None or plugin.path != root or plugin_inactive(plugin):
            return
        compiler = self.__dict__.get("_ahead_compiler")
        if compiler is None:
            compiler = self._ahead_compiler = BatchCompiler(parallel=False)
        finished = Future()
        compiler.submit(name, root, files, lambda: finished.set_result(None))
        batch.ahead = (name, job, finished)

    @staticmethod
    def _single_large_entry(files):
        # 同一目标在主线程合并多次保存后，重新检查原来的单文件条件。
        return getattr(files, "parallel", False) and len(files) == 1 and len(next(iter(files.values()))) == 1

    def _prepare_batch_target(self, batch, name):
        """保留队首以合并新保存。大入口和随包源码最多补准备一次。"""
        job = self.__dict__.get("_pending_preflight", {}).pop(name, None)
        if batch.prepared == name:
            batch.prepared = None
            # 保存发生在预编译期间时，不让新版大文件的 AST 分析退回主线程。
            from drifox_zero.distribution import bundled

            if (
                not job
                or batch.reprepared == name
                or not (self._single_large_entry(job[1]) or ("services" in job[1] and name in bundled()))
            ):
                batch.reprepared = None
                return False
            batch.reprepared = name
        else:
            batch.reprepared = None
        if not job:
            return False
        from .loaders.batch_preflight import BatchCompiler
        from .managers.plugin_manager import PluginManager

        root, files = job

        def resume():
            if self._reload_batch is batch and batch.preparing:
                batch.preparing = False
                batch.prepared = name
                self._do_debounced_reload()

        post, later = dispatch.post, dispatch.call_later

        def deliver():
            try:
                post(resume)
            except Exception:
                logger.exception("[PluginHost] 预处理通知失败，改用定时器继续")
                later(1, resume)

        try:
            ahead, batch.ahead = batch.ahead, None
            plugin = PluginManager.get_instance().get_plugin(name)
            if plugin is None or plugin.path != root or plugin_inactive(plugin):
                return False
            if ahead and ahead[0] == name and ahead[1] is job:
                # 新保存会重新创建 job。只有原请求仍在队首时才复用准备信号。
                finished = ahead[2]
                if finished.done():
                    return False
                batch.preparing = True
                finished.add_done_callback(lambda _: deliver())
                return True
            if "service_process" in plugin.manifest:
                files.pop("services", None)
                if not files:
                    return False
            if "services" in files:
                from drifox_zero.distribution import bundled
                from .loaders.tool_preflight import _MAX_BATCH_FILES

                if name in bundled() and (pending := self.__dict__.get("_pending_source_paths", {}).get(name)):
                    # 同一插件的单文件通知可能已在监听线程准备，合并后需使用最新版本、
                    # 同一基线。目录/清单仍由现有加载路径检查。
                    paths = files["services"] | {str(p) for p in pending if p.suffix == ".py"}
                    files["services"] = set(sorted(paths)[:_MAX_BATCH_FILES])
            compiler = self.__dict__.get("_batch_compiler")
            if compiler is None:
                compiler = self._batch_compiler = BatchCompiler()
            batch.preparing = True
            compiler.submit(name, root, files, deliver)
            try:
                self._prepare_next_entry(batch, files)
            except Exception:
                logger.exception("[PluginHost] 下一入口预处理不可用，保留原队列")
        except Exception:
            batch.preparing = False
            logger.exception("[PluginHost] 无法启动批量预编译，继续常规加载")
        return batch.preparing

    def _do_debounced_reload(self):
        """在安全的组件边界让出事件循环，已经开始的插件再次保存时排入下一批。"""
        if self.__dict__.get("_reload_stopped"):
            return
        self._reload_timer = None
        self._reload_pending = True
        self._last_reload_at = time.time()
        batch = self.__dict__.get("_reload_batch")
        if batch and batch.preparing:
            return
        if not batch:
            batch = self._reload_batch = self._take_reload_batch()
        batch.deadline = time.perf_counter() + self._RELOAD_BUDGET_MS / 1000
        try:
            while batch and self._reload_batch is batch:
                work = batch.current
                if not work and (self.__dict__.get("_pending_preflight") or batch.prepared is not None):
                    if self._prepare_batch_target(batch, next(reversed(batch.targets))):
                        break
                name, group = (work.name, set()) if work else batch.targets.popitem()
                if not name:
                    self.emit_plugin_changed(self.reload_plugin_subsystems())
                    break
                try:
                    # _current_watch_targets 会消费监听来源。手动或依赖触发的刷新合并后也要完整执行。
                    batch.tool_edit = name if (name, "tools") in self.__dict__.get("_pending_watch_roots", {}) else None
                    if not work and not self._current_watch_targets(name, group):
                        if time.perf_counter() >= batch.deadline:
                            break
                        continue
                    if work:
                        batch.current = None
                        if not self._resume_components(batch, work):
                            if time.perf_counter() >= batch.deadline:
                                break
                            continue
                        result = work.result
                    elif (self._NEW_PLUGIN_SENTINEL, name) in group:
                        result = self._do_single_reload(self._NEW_PLUGIN_SENTINEL, name)
                    else:
                        components = self._coalesce_manifest_dispatch({c for _, c in group}, name)
                        ordered = sorted(components, key=lambda c: self._COMPONENT_ORDER.get(c, 99))
                        result = self._do_single_reload(name, ordered[0] if len(ordered) == 1 else tuple(ordered))
                    if batch.current is not None:
                        break
                    if self._reload_batch is batch:
                        self._emit_targeted_plugin_changed(result, name)
                except Exception:
                    logger.exception(f"[PluginHost] 插件 {name} 热更新失败，继续处理其余插件")
                # 下一大入口可能已经编译结束，避免在同一主线程回调连续执行两个大模块。
                if batch.ahead is not None or time.perf_counter() >= batch.deadline:
                    break
        finally:
            # 插件回调可能在本次循环里关闭、重启宿主。旧批次不得修改新计时器。
            if self._reload_batch is batch:
                self._reload_pending = bool(batch or self._pending_reload_targets)
                if self._reload_pending and not batch.preparing:
                    self._arm_reload_timer(1)
                self._rebuild_watcher_prefixes()

    def _emit_targeted_plugin_changed(self, result: dict, plugin_name: str) -> None:
        """Broadcast a debounced result with its plugin identity.

        A few headless callers replace ``emit_plugin_changed`` with a one-argument
        probe.  Keep those probes usable while the production signal receives the
        precise plugin name.
        """
        import inspect

        emitter = self.emit_plugin_changed
        try:
            inspect.signature(emitter).bind(result, plugin_name)
        except (TypeError, ValueError):
            emitter(result)
        else:
            emitter(result, plugin_name)

    def _do_single_reload(self, plugin_name: str, component: str | tuple[str, ...]) -> dict:
        """执行单条增量重载（不含 emit / 广播 / 索引重建，由调用方统一处理）"""
        t0 = time.perf_counter()
        try:
            pending = self.__dict__.get("_pending_source_paths", {})
            if plugin_name == self._NEW_PLUGIN_SENTINEL:
                pending.pop(component, None)
                # 新增插件：只扫描这一个插件目录，增量加载其组件。
                # 不再"已注册则降级为空组件跳过"——watch 线程可能在 emit 前
                # 对全新安装的插件做过 rescan 注册（组件尚未加载），此时
                # 降级为空组件（""）会全 False 跳过，导致重装后的插件组件
                # 永不生效。_reload_new_plugin 对已注册插件幂等（组件错重载，
                # UI/LSP 先卸载后加载），可直接复用。
                if not isinstance(component, str):
                    raise TypeError("新增插件事件只能携带一个插件名")
                return self._reload_new_plugin(component)
            elif plugin_name:
                batch = self.__dict__.get("_reload_batch")
                if not self.__dict__.get("_reload_pending"):
                    batch = None
                parts = (component,) if isinstance(component, str) else component
                if not component or "" in parts:
                    pending.pop(plugin_name, None)
                elif ("services" in parts or "__manifest__" in parts) and (paths := pending.pop(plugin_name, None)):
                    return self._reload_single_plugin(plugin_name, component, batch=batch, source_paths=tuple(paths))
                if batch is not None:
                    return self._reload_single_plugin(plugin_name, component, batch=batch)
                return self._reload_single_plugin(plugin_name, component)
            else:
                return self.reload_plugin_subsystems()
        finally:
            # 热重载性能定位：主线程同步执行的整段后端耗时（模块 import / 解析 /
            # 注册表重建），是热重载卡顿的第一段；广播段另见 main_widget。
            elapsed_ms = (time.perf_counter() - t0) * 1000
            if elapsed_ms >= 20.0:
                logger.info(
                    f"[HotReload-Perf] 后端重载 {plugin_name or '(全量)'}"
                    f" / {component or '(全部组件)'} 耗时 {elapsed_ms:.0f}ms"
                )

    def _rebuild_watcher_prefixes(self):
        """重建 watchfiles 线程的插件路径索引（主线程调用）"""
        prefixes_ref = getattr(self, "_watcher_prefixes_ref", None)
        if prefixes_ref is not None and not self._watch_index_current(prefixes_ref[0]):
            prefixes_ref[0] = self._build_plugin_path_index()

    def _apply_gate_changes(self, pm, target: str) -> None:
        """停止失去前置的插件，恢复项排在当前提供方完成之后，复用主线程分片。"""
        if not getattr(pm, "_pending_gate_changes", None) or target not in pm._pending_gate_changes:
            return
        blocked, resumed = pm.take_gate_changes(target)
        for plugin in blocked:
            try:
                result = self._deactivate_instance(plugin)
                self._emit_targeted_plugin_changed(result, plugin.name)
            except Exception:
                logger.exception(f"[PluginHost] 依赖变更后卸载 {plugin.name} 失败")
        for plugin in resumed:
            self._schedule_debounced_reload(plugin.name, "__manifest__", delay=1)

    def _deactivate_instance(self, plugin) -> dict:
        """门禁或来源切换时卸载旧实例，保留管理器里的当前发现结果。"""
        from drifox_zero.deps_loader import remove_deps_from_path

        remove_deps_from_path(plugin.path)
        result = {key: (0 if key == "agents" else False) for key in COMPONENT_ORDER}
        if plugin.components:
            self._cleanup_removed_plugin_components(
                plugin.name, dict(plugin.components), result, COMPONENT_ORDER,
                manifest=plugin.manifest, plugin_dir=plugin.path,
            )
        else:
            errors = self._release_plugin_host_resources(plugin.name)
            if getattr(plugin, "runtime", None) is not None:
                plugin.runtime.reset(errors)
        return result

    def _reload_new_plugin(self, plugin_name: str) -> dict:
        """新增事件也可能是同目录重装，不能在试载前释放仍可用的旧注册。"""
        self._deferred_register_reloaders()
        return self._reload_single_plugin(plugin_name, "__manifest__", is_new_plugin=True)

    @staticmethod
    def _load_gate(plugin) -> bool:
        """版本/平台门禁闸口：拦截 load_blocked 插件的任何加载/重载动作。

        行为：
        - plugin 为 None → False（无对象可供门禁，不放行）
        - plugin.load_blocked 为真 → logger.warning（带 reason）+ False
        - 其余 → True

        注：插件被删除的清理路径（_cleanup_removed_plugin_components）不调
        本门禁——清理时 plugin 已被 PluginManager 摘索引，必须允许走完。
        """
        if plugin is None:
            return False
        # 只认显式 True（真实 PluginInfo 计算出的判定）。测试 mock/鸭子类型对象
        # 的动态属性是 MagicMock（truthy 但不是 True），不得误拦。
        if getattr(plugin, "load_blocked", False) is True:
            reason = getattr(plugin, "version_reason", "") or "平台/版本不兼容"
            if getattr(plugin, "manifest_pending", False) is True:
                reason = "等待有效清单后再启用"
            logger.warning(
                f"[PluginHost] 插件 '{plugin.name}' 被门禁拦截（{reason}），跳过加载/重载"
            )
            return False
        return True

    @staticmethod
    def _refresh_gated_plugin_theme_sources(plugin) -> bool:
        """门禁拦截后的兜底刷新：重扫主题源，返回是否执行了刷新。

        门禁拦的是「执行插件代码」的组件（tools/hooks/ui/...）。主题是纯文件
        数据（YAML + 图片/音频资源），既不 import 插件模块也不注册回调，
        ThemeManager 的目录直扫本就不看门禁——被拦插件的主题已被加载。
        但列表刷新依赖 theme_manager.reload() 触发的 on_reload 回调链，
        拦截分支早退会把它一并跳过。

        插件未声明 themes 时跳过（避免每次拦截都白跑一次指纹计算）。
        plugin 为 None（扫描失败）或组件表不可读时保守刷新：目录直扫可能
        已经捡到该插件下的 themes/。
        """
        comps = getattr(plugin, "components", None)
        if isinstance(comps, dict) and not comps.get("themes"):
            return False
        try:
            from .dependencies import base_configuration
            from .dependencies import appearance

            if appearance:
                appearance.reload_themes()
            base_configuration.update_theme_options()
            return True
        except Exception as e:
            logger.warning(f"[PluginHost] 门禁拦截后刷新主题源失败: {e}")
            return False

    @staticmethod
    def _filter_blocked_lsp_configs(pm, lsp_configs: list) -> list:
        """过滤掉被门禁拦截的插件的 LSP 配置（P2 消费端防御）。

        即使 PluginManager._iter_enabled_plugins 未来变化，调用方仍能在此
        兜底一遍：load_blocked 插件的 LSP 不进入 LspManager.initialize。
        """
        out = []
        for c in lsp_configs:
            plugin_name = c.get("plugin", "")
            plugin = pm.get_plugin(plugin_name) if plugin_name else None
            if plugin is not None and getattr(plugin, "load_blocked", False):
                logger.debug(f"[PluginHost] LSP 配置跳过被门禁插件: {plugin_name}")
                continue
            out.append(c)
        return out

    @staticmethod
    def _purge_module_prefixes(prefixes: list, plugin_dir=None) -> list:
        """按声明前缀清理 sys.modules 中的手动加载模块（返回被清理的模块名）。

        通用化 purge：插件 plugin.json 声明 "module_prefixes" 后，热重载时
        其 importlib 手动注册的模块（如 assistant_hub_core.*）统一摘除，
        后续加载自然回到磁盘最新代码。前缀按 startswith 匹配（带点声明精确到包）。

        plugin_dir：归属校验根目录。前缀是裸匹配（插件名 openai 会连宿主 SDK 的
        openai.* 一起命中），传入后只摘除 __file__ 落在该目录内的模块，
        避免「装/改一个插件把宿主正在用的同名包清掉」。None 保持旧行为。
        """
        import importlib
        import sys as _sys

        root = None
        if plugin_dir:
            try:
                root = Path(plugin_dir).resolve()
            except (OSError, ValueError, TypeError, RuntimeError):
                return []

        # 同名 SDK 可能有上千个模块。只在本轮复用父目录的归属判断，
        # 目录外的普通文件无需逐个 resolve。文件链接仍以最终目标为准。
        outside: dict[str, bool] = {}

        def _owned(module) -> bool:
            if root is None:
                return True
            file = getattr(module, "__file__", None)
            if not file:
                return False
            try:
                parent, leaf = os.path.split(file)
                if parent not in outside:
                    outside[parent] = not Path(parent).resolve().is_relative_to(root)
                if outside[parent] and leaf not in ("", ".", "..") and not os.path.islink(file):
                    return False
                return Path(file).resolve().is_relative_to(root)
            except OSError, ValueError, TypeError, RuntimeError:
                return False

        # 只遍历一次模块表；归属核验后再确认对象未在其它线程被替换。
        matches = tuple(pref for pref in prefixes if isinstance(pref, str) and pref)
        if not matches:
            return []
        removed: list = []
        for name in tuple(_sys.modules):
            if not name.startswith(matches):
                continue
            module = _sys.modules.get(name)
            if module is not None and _owned(module) and _sys.modules.get(name) is module:
                _sys.modules.pop(name, None)
                removed.append(name)
        if removed:
            # 让解释器自行收集不可达循环，避免每个插件在 GUI 线程强制全堆扫描。
            importlib.invalidate_caches()
        return removed

    @staticmethod
    def _resolve_purge_prefixes(plugin_name: str, declared_prefixes: list) -> list:
        """P2-3：purge 自动化——目录名为合法 Python 标识符时，等价隐式声明
        module_prefixes=[目录名]（importlib 手动注册的同名前缀模块统一摘除）；
        非法标识符目录名（如 voice-input 含连字符，不可能被 import）不触发。
        声明前缀照常合并（声明优先，去重保序）。

        注意：自动前缀是裸名字（插件目录 openai → "openai"），会命中宿主
        同名包。调用方必须把插件目录传给 _purge_module_prefixes 做归属校验，
        只摘 __file__ 落在该目录内的模块。"""
        auto = [plugin_name] if plugin_name.isidentifier() else []
        valid = [item for item in (declared_prefixes or []) if isinstance(item, str) and item]
        return list(dict.fromkeys(valid + auto))

    @staticmethod
    def _release_plugin_host_resources(plugin_name: str) -> dict[str, str]:
        """回收插件在宿主级单例里留下的资源（删除/禁用路径共用，全部幂等）。

        与组件 reloader 的分工：reloader 管「某一组件类型的注册表」；本方法管
        「不属于任何组件、但以插件名记账」的宿主资源——后台子进程台账、贡献注册表
        （技能源/命令/智能体闭包）、能力池订阅、UI 事件总线订阅。

        漏掉任一项的后果都不是「少清一点」：插件代码已从磁盘删除，却仍被
        宿主单例引用，甚至继续被调用执行。历史上四项分散在 disable_plugin 与
        UI unload 里，走「删目录 / 市场卸载」的插件全部漏过。
        """
        errors = {}
        if not plugin_name:
            return errors
        try:
            from .loaders import legacy_sdk

            legacy_sdk.release(plugin_name)
        except (Exception, SystemExit) as e:
            errors["legacy_sdk"] = type(e).__name__
            logger.warning(f"[PluginHost] 释放旧版 SDK 失败 ({plugin_name}): {e}")
        # 1) 后台子进程：可执行文件可能就在被删目录里，不回收即孤儿进程。
        # 在主线程摘除本代台账，后台线程只等待快照内的进程，避免误杀同名重装的新一代。
        try:
            from .dependencies import tools_process_registry

            tools_process_registry.ProcessRegistry.get_instance().retire_plugin(plugin_name)
        except (Exception, SystemExit) as e:
            errors["processes"] = type(e).__name__
            logger.warning(f"[PluginHost] 回收插件后台进程失败 ({plugin_name}): {e}")
        # 2) 贡献注册表：技能源/命令/智能体都是插件模块里的闭包
        try:
            from .registries.contribution_registry import ContributionRegistry

            ContributionRegistry.get_instance().unregister_source(plugin_name)
        except (Exception, SystemExit) as e:
            errors["contributions"] = type(e).__name__
            logger.warning(f"[PluginHost] 注销插件贡献失败 ({plugin_name}): {e}")
        # 3) 能力池订阅（事件/流订阅闭包）
        try:
            from drifox_zero.capabilities.registry import CapabilityRegistry

            CapabilityRegistry.get_instance().release_plugin(plugin_name)
        except (Exception, SystemExit) as e:
            errors["capabilities"] = type(e).__name__
            logger.warning(f"[PluginHost] 释放插件能力订阅失败 ({plugin_name}): {e}")
        # 4) UI 事件总线订阅
        try:
            from .dependencies import event_bus

            event_bus().unsubscribe_plugin(plugin_name)
        except (Exception, SystemExit) as e:
            errors["events"] = type(e).__name__
            logger.warning(f"[PluginHost] 退订插件事件失败 ({plugin_name}): {e}")
        # 5) 窗口级服务槽：以前只有插件自己在 unload_ui 里清，宿主不兜底，
        #    删除/禁用后 WindowServiceRegistry 仍指向已删插件的实例（按窗口取用会拿到幽灵对象）
        try:
            from .dependencies import frontend_plugins

            drained = frontend_plugins.release(plugin_name) if frontend_plugins else 0
            if drained:
                logger.info(f"[PluginHost] 已摘除插件 '{plugin_name}' 窗口服务 {drained} 个")
        except (Exception, SystemExit) as e:
            errors["windows"] = type(e).__name__
            logger.warning(f"[PluginHost] 摘除插件窗口服务失败 ({plugin_name}): {e}")
        return errors

    @staticmethod
    def _cleanup_error(ctx, outcome) -> str:
        # LSP 卸载返回的是「移除了几个」，没有已启动的服务器也算清理完成。
        if ctx.error:
            return f"清理失败：{ctx.error}"
        if outcome is False and ctx.component != "lsp":
            return "组件清理未完成"
        return ""

    def _cleanup_removed_plugin_components(
        self,
        plugin_name: str,
        removed_components: dict,
        result: dict,
        result_keys: tuple,
        manifest: Optional[dict] = None,
        plugin_dir=None,
    ) -> dict:
        """精准清理已移除插件的全部组件（删除段核心，供两处复用）

        - `_reload_single_plugin` 删除段（rescan 前捕获的 removed_components）
        - `reload_plugin_subsystems` diff 的 removed 分支（rescan 后插件已不在索引，
          components 取自 rescan 返回的 Plugin 对象，避免「索引已移除 → 捕获为空 → 卸载不干净」）

        只处理该插件实际含有的组件：agents→cleanup_plugin_artifacts、hooks-only→unregister、
        commands→reload_all、themes→reload、skills→invalidate、ui→unload、lsp→remove_only。

        快照为空（插件从未成功注册，但其 tools/providers 已由独立扫描器注册）时回退全组件清理；
        manifest 用于删除后仍需清理声明式模块前缀（module_prefixes）的场景。
        """
        # 清空该插件的 watcher 去重缓存键（review B3）：
        # 防止"删除 → 3s 内重装"被 _is_duplicate 误判为重复而吞掉重装加载
        # 清理也可能发生在宿主尚未完成初始化时。
        dedup_cache = self.__dict__.get("_watcher_dedup_cache")
        if dedup_cache is not None:
            from contextlib import nullcontext

            stale_keys: list = []
            with (self.__dict__.get("_watcher_dedup_lock") or nullcontext()):
                stale_keys = [k for k in list(dedup_cache.keys()) if k[0] == plugin_name]
                for k in stale_keys:
                    dedup_cache.pop(k, None)
                recent = self.__dict__.get("_recent_changes")
                if recent is not None:
                    for key in list(recent.revisions):
                        if key[0] == plugin_name:
                            recent.revisions.pop(key, None)
            if stale_keys:
                logger.debug(f"[PluginHost] 插件 [{plugin_name}] 移除，清空 {len(stale_keys)} 个 watcher 去重键")

        from drifox_zero.kernel import COMPONENT_ORDER, ReloadContext

        # 快照缺失兜底：插件可能从未成功注册到 PluginManager（manifest 损坏、启动扫描
        # 遗漏），而 tools/providers/runtime 是独立扫目录注册的——此时 components 全空
        # 却确有注册项。清理动作全部按 source 幂等，宁可全跑也不能漏。
        if not any(removed_components.get(c) for c in COMPONENT_ORDER):
            logger.info(f"[PluginHost] 插件 [{plugin_name}] 组件快照为空，回退全组件清理")
            removed_components = {c: True for c in COMPONENT_ORDER}

        # 宿主级资源回收（子进程 / 贡献项 / 能力订阅 / 事件订阅）
        from .managers.plugin_manager import PluginManager

        pm = PluginManager._instance
        current = pm.get_plugin(plugin_name) if pm is not None else None
        runtime = getattr(current, "runtime", None)
        errors = self._release_plugin_host_resources(plugin_name) or {}

        # 仅凭清单不能删除宿主或其它插件模块。缺少原始目录时跳过。
        if plugin_dir:
            declared = (manifest or {}).get("module_prefixes") or []
            prefixes = self._resolve_purge_prefixes(plugin_name, declared)
            if prefixes:
                self._purge_module_prefixes(prefixes, plugin_dir)

        # 表分派：遍历该插件原有组件 → registry.reload(plugin=None) 走清理语义
        # 遍历序按 COMPONENT_ORDER（tuple）— KNOWN_COMPONENTS 是 set 序不确定，
        # 漏遍历会跳过某组件的清理。agents 置首：先于 hooks/commands 处理以保留其联动标记语义。
        registry = self._component_registry()
        for comp in COMPONENT_ORDER:
            if not removed_components.get(comp):
                continue
            ctx = ReloadContext(plugin_name, None, comp, False)
            reloaded = registry.reload(ctx)
            if error := self._cleanup_error(ctx, reloaded):
                errors[comp] = error
            if comp in result_keys:
                # agents 返回 int(数量)，其余 True/False — agents 删除归零
                result[comp] = reloaded if reloaded is not None else False
            # agents 联动标记：与旧 backend elif 语义一致 — agents 命中后置 commands=True 走 plugin_changed 广播
            # 重建快捷键（agents-only 插件无 commands 组件时也置，触发 _on_plugin_hot_reload 双保险）。
            # hooks 是否置位由下方 _reload_hooks 遍历按 removed_components.get("hooks") 自然决定，
            # 对齐旧代码 `result["hooks"] = removed_components.get("hooks", False)`。
            # 此处显式置 True 是保守保留旧行为：删除段可能由 watchfiles 单点事件触发而非完整
            # 遍历原 components，强制 hooks=True 保证窗口侧 UI 刷新链不漏。
            if comp == "agents":
                result["hooks"] = True
                result["commands"] = True

        if runtime is not None and (plugin_dir is None or (current is not None and current.path == plugin_dir)):
            runtime.reset(errors)
        logger.info(
            f"[PluginHost] Plugin '{plugin_name}' cleanup done via kernel: { {k: result[k] for k in result_keys} }"
        )
        return result

    def on_plugin_component_toggled(self, plugin_name: str, component: str, enabled: bool) -> dict:
        """插件组件开关后的热生效入口（系统设置「插件组件」卡调用，D9）

        - enabled=True  → 复用 _reload_single_plugin 精准重载（内部资源查询
          已过滤组件级禁用集，只载入未禁用部分）
        - enabled=False → plugin=None 走 reloader 清理分支（精准卸载该组件，
          不波及其他插件）；mcp 走 invalidate_mcp_cache 懒生效

        Returns:
            {component: 卸载/重载结果}；PluginManager 未初始化时返回 {}
        """
        from drifox_zero.kernel import ReloadContext
        from .managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        if not pm.is_initialized():
            logger.warning("[PluginHost] PluginManager not initialized, skip component toggle")
            return {}
        if enabled:
            result = self._reload_single_plugin(plugin_name, component)
            # ★ 广播到窗口：此前本方法只返回 result 从不上抛 plugin_changed，
            # 「启用组件」后窗口完全收不到通知 → 新启用的 UI 组件（输入区按钮 /
            # 欢迎卡片 tab / 工作台页）在已打开标签页中不出现，必须重启才可见。
            # 带上真实插件名，窗口侧才能精准刷新该插件的槽位而非全量重建。
            self.emit_plugin_changed(result, plugin_name, action="enabled")
            return result
        registry = self._component_registry()
        ctx = ReloadContext(plugin_name, None, component, False)
        reloaded = registry.reload(ctx)
        plugin = pm.get_plugin(plugin_name)
        if (runtime := getattr(plugin, "runtime", None)) is not None:
            runtime.retire(component, self._cleanup_error(ctx, reloaded))
        # mcp 依赖 30s TTL 缓存失效懒生效；其余组件卸载即时
        pm.invalidate_mcp_cache()
        logger.info(f"[PluginHost] Plugin '{plugin_name}' component '{component}' disabled → unloaded={reloaded}")
        result = {component: reloaded if reloaded is not None else False}
        # 同上：停用组件也要广播，否则已渲染的 UI 组件实例不会被摘除。
        self.emit_plugin_changed(result, plugin_name, action="disabled")
        return result

    def on_plugin_item_toggled(self, plugin_name: str, component: str, item_id: str, enabled: bool) -> dict:
        """插件细项开关后的热生效入口（系统设置「插件组件」卡调用，D10）

        细项 = 组件下的单个条目（某个 tool / 某条 hook / 某个模板）。
        热生效策略按组件分两类：

        - **注册期过滤型**（tools / model_adapters / storages / …）：条目是否
          注册由 loader 在注册阶段判定，必须重载该插件的这一类组件才能让
          开关落到 registry 上 → 走 _reload_single_plugin。
        - **读取期过滤型**（hooks / team_templates）：过滤发生在执行/读取
          链路上，开关本身就即时生效，无需重载，直接返回成功。

        Returns:
            {component: 重载结果}；PluginManager 未初始化时返回 {}
        """
        from .managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        if not pm.is_initialized():
            logger.warning("[PluginHost] PluginManager not initialized, skip item toggle")
            return {}

        # 读取期过滤：开关即时生效，不需要动 registry
        if component in _READ_THROUGH_COMPONENTS:
            logger.debug(f"[PluginHost] {plugin_name}:{component}:{item_id} 读取期过滤，无需重载")
            return {component: True}

        # agents 细项：精准增删单个智能体 + 单条命令，不走全量 reload
        # （全量路径每次开关要重登记整个插件的智能体 + 重建全部 agent 命令，
        # 日志 40+ 行；细项只影响一个条目）
        if component == "agents" and self._agent_manager is not None:
            ok = self._agent_manager.set_agent_item_enabled(plugin_name, item_id, enabled)
            try:
                from .dependencies import builtin_commands

                builtin_commands.set_agent_command_enabled(item_id, plugin_name, enabled)
            except Exception as e:
                logger.error(f"[PluginHost] agent 命令增删失败 {plugin_name}:{item_id}: {e}")
            return {component: ok}

        # 注册期过滤：重载该插件的这一类组件（内部会重新走一遍细项过滤）
        return self._reload_single_plugin(plugin_name, component)

    def _resume_components(self, batch: _ReloadBatch, work: _ComponentWork) -> bool:
        """只续用原扫描对象。等待期间手动停用、卸载或覆盖均使旧任务失效。"""
        from .managers.plugin_manager import PluginManager

        if not work.remaining:
            return False
        # 本批分片之间收到结构性变更时，旧快照不能继续加载磁盘上已替换的入口。
        pending = self._pending_reload_targets
        if (work.name, "") in pending:
            pending.add((work.name, "__manifest__"))
        if (work.name, "__manifest__") in pending or (self._NEW_PLUGIN_SENTINEL, work.name) in pending:
            return False
        pm = PluginManager.get_instance()
        # 同步设置可能先于下一次文件通知到达，前置被停用时也不能继续执行剩余入口。
        if pm.sync_disabled_gates():
            self._apply_gate_changes(pm, "")
            if self._reload_batch is not batch:
                return False
        current = pm.get_plugin(work.name)
        if current is None or current.disabled_by_user or not self._load_gate(current):
            return False
        if current is not work.plugin:
            # 另一轮发现可能只改动了其它组件。相同来源漏下的工作重新过门禁和扫描。
            if current.path == work.plugin.path:
                for component in work.remaining:
                    self._schedule_debounced_reload(work.name, component, delay=1)
            return False
        # 清单替换可能早于监听线程的下一批通知。重新扫描后再决定撤权、卸载或重载。
        if not current.manifest_matches_disk():
            self._schedule_debounced_reload(work.name, "__manifest__", delay=1)
            return False
        self._run_components(work, batch)
        return True

    def _retain_service_paths(self, work):
        if work.source_paths:
            self._merge_source_paths({work.name: work.source_paths})
        else:
            # 等待期间，随后抵达的定向修改不能缩窄整包请求的检查范围。
            self.__dict__.setdefault("_pending_source_paths", {})[work.name] = None

    def _resume_component_reload(self, target, path):
        if self.__dict__.get("_reload_stopped"):
            return
        previous = self.__dict__.get("_watch_request")
        try:
            self._watch_request = (target, path)
            self._schedule_debounced_reload(*target, delay=1)
        finally:
            self._watch_request = previous

    def _wait_for_service(self, work):
        from drifox_zero.loaders.service_loader import defer_source_reload

        target, path = (work.name, "services"), work.plugin.path
        if not defer_source_reload(work.plugin, lambda: dispatch.post(lambda: self._resume_component_reload(target, path))):
            return False
        self._retain_service_paths(work)
        return True

    def _wait_for_turn(self, work, component):
        # 每个插件和组件只保留一项，重试时从磁盘取最新内容，并复核目录和授权。
        waiting = self.__dict__.setdefault("_turn_waiting", {})
        key = work.name, component
        if component == "services":
            self._retain_service_paths(work)
        start = not waiting
        waiting[key] = work.plugin.path
        if not start:
            return

        def resume():
            from drifox_zero import turns

            if self.__dict__.get("_turn_waiting") is not waiting or self.__dict__.get("_reload_stopped"):
                return
            if not waiting:
                return
            if turns.busy():
                dispatch.call_later(120, resume)
                return
            self._turn_waiting = {}
            for target, path in waiting.items():
                self._resume_component_reload(target, path)

        dispatch.call_later(120, resume)

    def _run_components(self, work: _ComponentWork, batch: _ReloadBatch | None) -> None:
        from drifox_zero.kernel import ReloadContext, reload_error_location
        from .loaders.legacy_sdk import _helpers
        from .managers.plugin_manager import PluginManager

        from contextlib import nullcontext

        from drifox_zero import turns
        from drifox_zero.distribution import bundled

        registry = self._component_registry()
        pm = PluginManager.get_instance()
        runtime = getattr(work.plugin, "runtime", None)
        ran_callback = False
        while work.remaining:
            # 组件回调可能在同一帧内同步停用或换掉当前插件，不能继续运行旧清单。
            if plugin_inactive(work.plugin) or pm.get_plugin(work.name) is not work.plugin:
                return
            component_start = time.perf_counter() if batch is not None else 0.0
            # 回调可能同步写清单，下一项即使仍在同一时间片，也不能沿用旧授权。
            if (
                ran_callback
                and getattr(work.plugin, "_manifest_revision", None)
                and not work.plugin.manifest_matches_disk()
            ):
                if self.__dict__.get("_reload_pending"):
                    self._schedule_debounced_reload(work.name, "__manifest__", delay=1)
                elif runtime is not None:
                    runtime.issue("manifest", "注册期间清单改变，已中止剩余入口，请重新加载")
                return
            comp = work.remaining.pop(0)
            enabled = work.plugin.has_component(comp) and pm.is_component_enabled(work.name, comp)
            target = work.plugin if enabled else None
            ctx = ReloadContext(work.name, target, comp, work.is_new_plugin)
            if comp == "tools":
                ctx.incremental = work.incremental_tools
            if comp == "services":
                ctx.source_paths = work.source_paths
                if enabled and not work.is_new_plugin and self._wait_for_service(work):
                    continue
            bound = enabled and (
                (comp in registrations() and registrations()[comp][1].get("turn_bound", True))
                or (comp == "services" and bundled().get(work.name, {}).get("system_services", {}).get("turn_bound"))
            )
            # 共享服务使用会话分派，组件使用写时快照。只串行化提交，不等待其它回合结束。
            concurrent = comp != "services" or turns.versioned_owners()
            publication = turns.publication(concurrent=concurrent) if bound else nullcontext(True)
            with publication as safe:
                if not safe:
                    from drifox_zero.loaders.live_source import during_turn

                    if comp != "services" or not during_turn(work.name, work.source_paths):
                        self._wait_for_turn(work, comp)
                        continue
                self.__dict__.get("_turn_waiting", {}).pop((work.name, comp), None)
                token = runtime.begin(comp) if runtime is not None and enabled else None
                try:
                    if enabled and _helpers.refresh(getattr(work.plugin, "path", None), comp):
                        ctx.incremental = False
                except (SyntaxError, OSError) as exc:
                    ctx.error = type(exc).__name__
                    ctx.diagnostic = reload_error_location(work.plugin, exc)
                    ctx.diagnostic["reason"] = "syntax" if isinstance(exc, SyntaxError) else "exception"
                    outcome = False
                    logger.warning("[PluginHost] {} 的共享源码检查失败，保留 {} 旧注册: {}", work.name, comp, exc)
                else:
                    outcome = registry.reload(ctx)
                    ran_callback = True
            if runtime is not None:
                if enabled:
                    # 0 个智能体是成功的空集；广播附带的 hooks/commands 位并非加载回执。
                    ok = outcome is not False and outcome is not None
                    retained = not ok and self._component_registered(work.name, comp) is True
                    runtime.finish(comp, token, ok, error=ctx.error, retained=retained, diagnostic=ctx.diagnostic)
                else:
                    runtime.retire(comp, self._cleanup_error(ctx, outcome))
            work.result[comp] = (outcome or 0) if comp == "agents" else bool(outcome)
            if comp == "agents" and (target is not None or work.had_agents):
                work.result["hooks"] = work.result["commands"] = True
            if batch is not None and work.remaining:
                if self._reload_batch is not batch:
                    return
                # 单个入口不可抢占。剩余预算连刚完成的组件都容不下时，先让 Qt 处理输入。
                now = time.perf_counter()
                if batch.deadline - now <= now - component_start:
                    batch.current = work
                    return

    def _reload_single_plugin(
        self,
        plugin_name: str,
        component: str | tuple[str, ...] = "",
        previous_components: Optional[dict] = None,
        *,
        batch: _ReloadBatch | None = None,
        is_new_plugin: bool = False,
        source_paths: tuple[Path, ...] = (),
    ) -> dict:
        """增量重载单个插件（不清除其他插件的数据）

        根据变更的组件名精确重载，不触发无关子系统：

        - "agents"   → 重载智能体 + hooks
        - "hooks"    → 仅重载 hooks（不碰智能体）
        - "commands" → 重载命令
        - "themes"   → 重载主题
        - "skills"   → 重载技能（PluginManager 已更新，UI 下次调用 get_local_skills() 自动生效）
        - "mcp"      → 重载 MCP 配置（PluginManager 已更新，UI 下次调用 get_mcp_servers() 自动生效）
        - "lsp"      → 热重载 LSP 配置（使用增量 API：先移除旧服务 → 再注册新服务）
        - "ui"       → 热重载 UI 组件（先卸载后加载，reload_plugin）
        - ""         → 跳过（根目录文件变更如 README/LICENSE，不影响运行时）

        Args:
            plugin_name: 插件名称
            component: 变更的组件名
            previous_components: 外层已重扫时传入旧组件快照（新增传空字典），复用本轮扫描结果。
                缺省时由本函数负责重扫。

        Returns:
            dict: 各组件重载结果；key 集合基于 kernel.KNOWN_COMPONENTS 动态生成，
            agents → int（数量），其余 → bool。新增组件类型时无需改此处。
        """
        from drifox_zero.kernel import KNOWN_COMPONENTS as _KC

        # 表分派：原 8 分支 if 已在 builtin_reloaders（commit 0e141cd9）— 此处仅查注册表
        # result / result_keys 基于 KNOWN_COMPONENTS 动态生成：新增组件类型零改动（Task 7）
        result: dict = {k: (0 if k == "agents" else False) for k in _KC}
        result_keys = tuple(_KC)
        # 热重载性能定位：rescan（磁盘扫描/manifest 解析）与 purge（模块缓存清理）
        # 都跑在主线程，与组件分派一起构成后端耗时；异常路径也保留已采集值。
        _t_start = time.perf_counter()
        _t_rescan_done = _t_start
        _t_purge_done = _t_start
        plugin_before = None

        try:
            from .managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            if not pm.is_initialized():
                logger.warning("[PluginHost] PluginManager not initialized, cannot reload")
                return result

            # 1. 捕获移除前的插件组件信息，用于精确清理
            # previous_components：调用方在外层 rescan 之前拍下的组件快照。
            # reload_plugin_subsystems 的 changed 分支外层已 rescan 过（索引里的对象已换新），
            # 此时再读 get_plugin 只能拿到「新组件表」，被删组件的差集会丢失 → 旧注册永久残留。
            plugin_before = pm.get_plugin(plugin_name)
            # 合并而非二选一：reload_plugin_subsystems 的 changed 分支外层已 rescan 过，
            # 这里 get_plugin 拿到的是**新**组件表，只用它会丢掉「上一次声明过」的差集；
            # 只用 previous_components 又会让 watcher 直呼路径（无 previous）失去快照。
            removed_components = dict(previous_components or {})
            if plugin_before is not None and isinstance(plugin_before.components, dict):
                removed_components.update(plugin_before.components)
            # manifest 快照同理：删除后取不到 module_prefixes 声明
            removed_manifest = (
                dict(plugin_before.manifest)
                if plugin_before is not None and isinstance(getattr(plugin_before, "manifest", None), dict)
                else None
            )

            if previous_components is None:
                if pm.rescan_plugin(plugin_name) is False:
                    # 尚未进入源码事务，live_source 没有机会登记重试。等下次有效保存，
                    # 不自行轮询半写的清单。手动整包请求的范围仍优先于单个文件。
                    if source_paths and not self.__dict__.get("_reload_stopped"):
                        self._merge_source_paths({plugin_name: source_paths})
                    return result
                self._apply_gate_changes(pm, plugin_name)
            _t_rescan_done = time.perf_counter()

            # 1.5 通用模块缓存清理（热重载机制通用化）：插件可在 plugin.json 声明
            # "module_prefixes"（如 assistant_hub 手动 importlib 注册的 assistant_hub_core.*），
            # app 侧 sys.modules purge 只覆盖内置前缀（gateway/ui/tool 等），声明式前缀
            # 在 rescan（拿到最新 manifest）之后、组件分派之前统一清除，
            # 防旧模块对象滞留导致热更新代码不生效。
            plugin_rescanned = pm.get_plugin(plugin_name)
            if is_new_plugin and plugin_before is None and plugin_rescanned is None:
                # 目录尚未写完或已经消失，不能凭空对同名插件执行全组件清理。
                return result
            # 延迟中的编辑事件可能晚于停用操作送达。仍接受磁盘状态，禁止重挂已停用的代码。
            if getattr(plugin_rescanned, "disabled_by_user", False) is True:
                # 设置同步可能先于文件事件到达，首次观察到停用必须撤销所有旧注册。
                if plugin_before is not None and not plugin_inactive(plugin_before):
                    return self._deactivate_instance(plugin_before)
                return result
            if plugin_rescanned is not None and plugin_before is not None and plugin_inactive(plugin_before):
                component = "__manifest__"
                # 停用期间可能有未交付的源码更新，恢复时仍需核查整个插件。
                source_paths = ()
            switched = (
                plugin_before is not None
                and plugin_rescanned is not None
                and getattr(plugin_before, "path", None) != getattr(plugin_rescanned, "path", None)
            )
            if switched:
                # 同名跨来源不能延用旧实例的能力或失败时回滚到另一份代码。
                result = self._deactivate_instance(plugin_before)
                removed_components.clear()
                component = "__manifest__"
            declared_prefixes = (getattr(plugin_rescanned, "manifest", None) or {}).get("module_prefixes") or []
            plugin_path = getattr(plugin_rescanned, "path", None)
            if plugin_path and (declared_prefixes or (removed_manifest or {}).get("module_prefixes")):
                from .loaders.legacy_sdk import _helpers

                _helpers.set_prefixes(plugin_path, declared_prefixes)
            purge_prefixes = self._resolve_purge_prefixes(plugin_name, declared_prefixes)
            purged = []
            if purge_prefixes and plugin_path:
                purged = self._purge_module_prefixes(purge_prefixes, plugin_path)
                if purged:
                    logger.info(
                        f"[PluginHost] 已清理插件 '{plugin_name}' 模块缓存 {len(purged)} 个: {purged[:5]}"
                    )

            plugin = pm.get_plugin(plugin_name)
            _t_purge_done = time.perf_counter()
            if not plugin:
                # 插件已被删除（目录或 manifest 已不存在）—— 删除清理段并入 reloader 分派
                # 仅清理该插件实际含有的组件（按 kernel.KNOWN_COMPONENTS 优先级遍历）
                logger.info(
                    f"[PluginHost] Plugin '{plugin_name}' removed, "
                    f"components={ {k for k, v in removed_components.items() if v} or {'(unknown)'} }, "
                    f"cleaning up artifacts..."
                )
                return self._cleanup_removed_plugin_components(
                    plugin_name, removed_components, result, result_keys, manifest=removed_manifest,
                    plugin_dir=getattr(plugin_before, "path", None),
                )

            # P1/P2：版本/平台门禁闸口——被拦截的插件不进任何组件分派；
            # 清理路径已在上方处理完毕，本处只挡「插件对象存在但不该加载」情形。
            if not self._load_gate(plugin):
                if not switched and plugin_before is not None and not plugin_inactive(plugin_before):
                    result = self._deactivate_instance(plugin_before)
                # 主题是纯数据组件，拦截后仍须刷新主题源。
                if "themes" in result and self._refresh_gated_plugin_theme_sources(plugin):
                    result["themes"] = True
                return result

            # 2-N. 组件分派：查 kernel reloader 注册表（原 8 分支 if 已迁 builtin_reloaders）
            # 注册 / 注入 runtime 句柄由 _do_deferred + reload_plugin_subsystems 集中完成
            # （builtin_reloaders._BUILTIN_REGISTERED 幂等保护，此处不重复）
            # 单组件、多组件、声明变更共用一次快照和一次分派；声明移除仅做清理。
            if component == "__manifest__":
                from .loaders.legacy_sdk import _helpers

                _helpers.mark_all(getattr(plugin, "path", None))
                runtime = getattr(plugin, "runtime", None)
                if runtime is not None:
                    runtime.issue("dispatch")
                    runtime.issue("manifest")
                requested = [c for c in COMPONENT_ORDER if plugin.has_component(c)]
            elif not component:
                requested = [c for c in ("services", "ui", "tools") if plugin.has_component(c)]
            else:
                requested = list(component) if isinstance(component, tuple) else [component]
                if "" in requested:
                    requested = [c for c in COMPONENT_ORDER if c in requested or (
                        c in ("services", "ui", "tools") and plugin.has_component(c)
                    )]
            # 本次重扫会覆盖旧组件表。即便先收到其它组件的事件，也要在快照丢失前
            # 处理已消失的入口，并把实际清理结果带给窗口，避免留下按钮或快捷键。
            vanished = {c for c, existed in removed_components.items() if existed and not plugin.has_component(c)}
            if vanished:
                vanished.update(requested)
                requested = [c for c in COMPONENT_ORDER if c in vanished]
            incremental_tools = (
                component == "tools"
                and getattr(batch, "tool_edit", None) == plugin_name
                and not (is_new_plugin or switched or vanished or declared_prefixes or purged)
                and removed_manifest == getattr(plugin, "manifest", None)
                and (removed_manifest or {}).get("tool_reload") == "independent"
            )
            # 清单权限变化、跨来源、共享模块清理和消失的入口不能暴露半完成状态。
            # 仅将同一来源、同一清单下的独立组件更新分片。手动装卸始终同步。
            if (
                batch is None
                or len(requested) < 2
                or not getattr(plugin, "_manifest_revision", None)
                or switched
                or vanished
                or declared_prefixes
                or (removed_manifest or {}).get("reload_paths")
                or purged
                or removed_manifest != getattr(plugin, "manifest", None)
                or any(not plugin.has_component(c) for c in requested)
            ):
                batch = None
            if switched:
                source_paths = ()
            elif source_paths and component == "__manifest__":
                # 共享源码和清单同批保存时，既保留失败后的精确重试范围，也要重新发布服务入口。
                manifest_path = plugin.path / ".drifox-plugin/plugin.json"
                if manifest_path not in source_paths:
                    source_paths = (*source_paths, manifest_path)
            work = _ComponentWork(
                plugin_name, plugin, [c for c in requested if c in _KC], result,
                bool(removed_components.get("agents")), is_new_plugin, source_paths=source_paths,
                incremental_tools=incremental_tools,
            )
            self._run_components(work, batch)
            if batch is not None and batch.current is work:
                return result
            if component == "__manifest__":
                # 手动整插件刷新已覆盖暂停的组件，保留计时器处理同批其它插件。
                active = self.__dict__.get("_reload_batch")
                if active and active.current and active.current.name == plugin_name:
                    active.current.remaining.clear()

            changes = {key: value for key, value in result.items() if value}
            logger.info(f"[PluginHost] Plugin [{plugin_name}] reload changes: {changes}")
            _t_end = time.perf_counter()
            if (_t_end - _t_start) * 1000 >= 20.0:
                logger.info(
                    f"[HotReload-Perf] {plugin_name} 后端分段: "
                    f"rescan={(_t_rescan_done - _t_start) * 1000:.0f}ms "
                    f"purge={(_t_purge_done - _t_rescan_done) * 1000:.0f}ms "
                    f"组件分派={(_t_end - _t_purge_done) * 1000:.0f}ms "
                    f"合计={(_t_end - _t_start) * 1000:.0f}ms"
                )
        except Exception as e:
            runtime = getattr(plugin_before, "runtime", None)
            if runtime is not None:
                runtime.issue("dispatch", f"重载中断：{type(e).__name__}")
            logger.error(f"[PluginHost] Failed to reload plugin '{plugin_name}': {e}")

        return result

    def retry_plugin(self, name: str) -> dict:
        """主线程仅处理当前仍失败的组件。过期按钮不重启正常插件，也不改写启停意愿。"""
        from .managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        status = pm.runtime_snapshot(name)
        if not status or status["state"] not in ("failed", "degraded", "cleanup_failed"):
            return {}
        plugin = pm.get_plugin(name)
        if plugin is None:
            return {}
        if status["state"] == "cleanup_failed" and (not status["enabled"] or plugin_inactive(plugin)):
            result = self._deactivate_instance(plugin)
        elif not status["enabled"] or plugin_inactive(plugin):
            return {}
        else:
            issues = status["issues"]
            components = tuple(c for c in COMPONENT_ORDER if c in issues)
            if not components or "manifest" in issues or "dispatch" in issues:
                return self.reload_plugin_targeted(name)
            result = self._reload_single_plugin(name, components)
        self._emit_targeted_plugin_changed(result, name)
        self._rebuild_watcher_prefixes()
        return result

    def reload_plugin_targeted(self, plugin_name: str, action: Optional[str] = None) -> dict:
        """精准重载单个插件（UI 安装/更新/启用/禁用专用），不触发全量子系统重载

        与 reload_plugin_subsystems（全量：rescan + 所有 agents/hooks/commands/
        themes/skills/mcp/lsp/ui 重载）的区别：只处理目标插件，避免
        「卸载一个插件却把全部插件的 hooks 注销重注册、全部 agents 重载」。

        实现：复用 _reload_single_plugin 的 __manifest__ 分派——
        - 插件已不存在（禁用/卸载，目录已移走）→ rescan 后走删除段，仅清理该插件
          原有组件（agents/hooks/commands/lsp/ui/tools 按需精准清理）
        - 插件存在（安装/启用/更新）→ 遍历该插件全部组件精准加载
          （agents/hooks 按插件名精准，仅 commands 因全局注册表需全量重建）

        ★ 重载完成后主动 emit_plugin_changed：本方法由插件市场 Installer 调用
        （安装/更新/启停），不走 watcher 的 _on_hot_reload_requested（那条链路
        自己 emit）——若此处不广播，窗口收不到 ui=True，已打开标签页的输入区
        插件按钮/消息内容块全部不刷新（watcher 抑制解除后的 fallback 事件组件
        归类常为 root → ui=False，顶替不了本事件的刷新语义）。

        Args:
            action: PluginChanged hook 的动作语义（installer 传入精确值：
                installed/updated/uninstalled/enabled/disabled；None 时自动推断）
        """
        started_at = time.time()
        if not plugin_name:
            result = self.reload_plugin_subsystems()
        else:
            result = self._reload_single_plugin(plugin_name, "__manifest__")
        try:
            self.emit_plugin_changed(result, plugin_name, action=action)
        except Exception as e:
            logger.warning(f"[PluginHost] reload_plugin_targeted 广播失败: {e}")
        finally:
            # 重载后重建 watcher 路径索引：安装/卸载（rescan_plugin 已更新 PluginManager）
            # 会让 watchfiles 线程的插件前缀表过期，重建后残留事件按已知插件走增量/去重，
            # 避免被反复识别为 __NEW__ 全量加载（对齐 _on_hot_reload_requested 语义）。
            self._rebuild_watcher_prefixes()
            self._stamp_watcher_dedup_for(plugin_name, result, started_at)
        return result

    def _stamp_watcher_dedup_for(self, plugin_name: str, result: dict, started_at: float | None = None) -> None:
        """记录主动加载的起点，最多 10 秒内过滤安装前已写完的同组件文件事件。

        起点以后写入的版本、已删除文件及无法核实版本的大批次仍交给调度器处理。
        """
        dedup = self.__dict__.get("_watcher_dedup_cache")
        if (
            dedup is None
            or not plugin_name
            or plugin_name == self._NEW_PLUGIN_SENTINEL
            or not isinstance(result, dict)
        ):
            return
        # 插件已不在索引（卸载/禁用移走目录）：绝不能 stamp。
        # 删除段刚清掉该插件的全部去重键，stamp 会把键写回，使「删除 → 10s 内重装」
        # 的残留事件被判重复而吞掉 —— 清键动作被自己覆盖。
        try:
            from .managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            # 只在「注册表已就绪且确实查无此插件」时判定为已删除：
            # PM 未初始化（启动早期 / 测试）不作为插件已删除的依据。
            if pm.is_initialized() and pm.get_plugin(plugin_name) is None:
                return
        except Exception:
            pass
        # 加载开始后发生的保存不能被这次主动安装覆盖。
        now = started_at if started_at is not None else time.time()
        from contextlib import nullcontext

        with (self.__dict__.get("_watcher_dedup_lock") or nullcontext()):
            if started_at is not None and any(ok for comp, ok in result.items() if not comp.startswith("_")):
                dedup[(plugin_name, "__manifest__")] = now
            for comp, ok in result.items():
                if comp.startswith("_") or not ok:
                    continue
                dedup[(plugin_name, comp)] = now

    def reload_plugin_subsystems(self, force_full: bool = False) -> dict:
        """重载插件子系统（默认 diff 精准；force_full=True 走全量）

        默认行为（新增/移除/变更场景，全部调用方自动受益）：
        rescan 对比出 added/removed/changed 插件后**逐个精准处理**——
        - removed → 精准清理该插件实际含有的组件（agents/hooks/commands/lsp/ui/tools）
        - added/changed → 精准重载该插件全部组件（_reload_single_plugin "__manifest__"）
        不触碰无关插件的 agents/hooks/commands，避免「卸载一个插件却把全部插件的
        hooks 注销重注册、全部 agents 重载」的性能浪费；无变更时不重载任何子系统。

        force_full=True：设置面板「重载插件」按钮的显式语义——无论是否有变更，
        全量重载所有子系统（agents/hooks/commands/themes/skills/mcp/lsp/ui）。

        Returns:
            dict: 各子系统的重载结果；key 集合基于 kernel.KNOWN_COMPONENTS 动态生成，
            agents → int（数量），其余 → bool。新增组件类型时无需改此处。
        """
        from drifox_zero.kernel import KNOWN_COMPONENTS as _KC

        # result / result_keys 基于 KNOWN_COMPONENTS 动态生成：新增组件类型零改动（Task 7）
        result: dict = {k: (0 if k == "agents" else False) for k in _KC}
        result_keys = tuple(_KC)

        # 表分派：内置 reloader 注册（幂等）+ runtime 句柄注入
        try:
            from .builtin_reloaders import bind_runtime, register_builtin_reloaders
            from drifox_zero.kernel import get_reloader_registry

            bind_runtime(self._agent_manager)
            register_builtin_reloaders(get_reloader_registry())
        except Exception as e:
            logger.error(f"[PluginHost] 内置 reloader 注册失败: {e}")

        try:
            from .managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            if not pm.is_initialized():
                logger.warning("[PluginHost] PluginManager not initialized, cannot reload")
                return result

            # 1. 重新扫描插件目录，获取变更详情
            # 组件差集快照：rescan 会把索引里的 PluginInfo 换成新对象，
            # 「被删组件」的声明只存在这份快照里（新对象的 components 已经不含它）。
            previous = {p.name: p for p in pm.list_plugins()}
            blocked_before = {n for n, p in previous.items() if plugin_inactive(p)}
            before_components = {
                p.name: dict(p.components) if isinstance(p.components, dict) else {}
                for p in previous.values()
            }
            # force_full（设置面板显式「重载插件」）时绕过目录签名短路，强制全量重扫
            diff = pm.rescan(force=force_full, load_ui=False)
            added = diff.get("added", [])
            removed = diff.get("removed", [])
            changed = diff.get("changed", [])

            # S7：diff 点失效声明缓存——S1 去 stat 后 manifest 变更的唯一感知
            # 通道（原靠 resolve_declared 每次取用 os.stat(path) 的 mtime 签名）。
            # added/removed/changed 逐插件精细失效；_pool_specs 键含 declared
            # 签名，签名不变则旧 spec 仍正确，无需全量失效。
            if added or removed or changed:
                try:
                    from drifox_zero.capabilities.registry import CapabilityRegistry

                    _cap_reg = CapabilityRegistry.get_instance()
                    for _p in list(added) + list(removed) + list(changed):
                        _cap_reg.invalidate_declared(_p.name)
                except Exception as e:
                    logger.warning(f"[PluginHost] 能力池声明缓存失效失败: {e}")

            # ── 精准路径：无变更不重载任何子系统 ──
            if not added and not removed and not changed:
                if force_full:
                    return self._reload_all_subsystems(pm, result, result_keys)
                # 组件差异兑底（2026-08-28）：watcher 300ms 去抖会把同批后到的组件请求
                # 合并进本方法，而首拍组件的 rescan_plugin 已消费插件级 changed → 此处
                # diff 恒为空。精准型组件（tools/providers/ui）无自愈轮询，被吞后到重
                # 启前无人加载（实测：cron-tasks 同批 ui+tools+__manifest__，tools 漏载）。
                # 此处探测 manifest 声明 vs 运行时注册的差异并精准补载。
                missed = self._detect_unloaded_components(pm)
                if missed:
                    for pname, comps in missed.items():
                        logger.info(f"[PluginHost] 组件差异补载: [{pname}] ({comps})")
                        sub = self._reload_single_plugin(pname, comps[0] if len(comps) == 1 else tuple(comps))
                        self._merge_reload_result(result, sub, result_keys)
                    logger.info(f"[PluginHost] 组件差异补载完成: {missed}")
                else:
                    logger.debug("[PluginHost] 无插件变更，跳过子系统重载")
                return result

            logger.info(
                f"[PluginHost] 插件变更 diff: added={[p.name for p in added]}, "
                f"removed={[p.name for p in removed]}, changed={[p.name for p in changed]}"
            )

            # 旧图逆序停止，新图正序加载。清单没改的依赖方也可能被拦截或恢复。
            from drifox_zero.plugin_deps import declared_of, topo_order

            newly_blocked = {
                p.name for p in changed if p.name in previous and p.name not in blocked_before and plugin_inactive(p)
            }
            stopping = {p.name: p for p in removed}
            stopping.update((name, previous[name]) for name in newly_blocked)
            for item in changed:
                old = previous.get(item.name)
                if old is not None and getattr(old, "path", None) != getattr(item, "path", None):
                    stopping[item.name] = old
                    before_components.pop(item.name, None)
            for name in reversed(topo_order(sorted(stopping), {n: declared_of(p) for n, p in stopping.items()})):
                plugin = stopping[name]
                if name in newly_blocked:
                    self._merge_reload_result(result, self._deactivate_instance(plugin), result_keys)
                    if "themes" in result and self._refresh_gated_plugin_theme_sources(pm.get_plugin(name)):
                        result["themes"] = True
                    continue
                _manifest = dict(plugin.manifest) if isinstance(getattr(plugin, "manifest", None), dict) else None
                self._cleanup_removed_plugin_components(
                    name, dict(plugin.components), result, result_keys, manifest=_manifest,
                    plugin_dir=getattr(plugin, "path", None),
                )

            starting = {p.name: p for p in (*added, *changed) if p.name not in newly_blocked}
            for name in topo_order(sorted(starting), {n: declared_of(p) for n, p in starting.items()}):
                sub = self._reload_single_plugin(
                    name, "__manifest__", previous_components=before_components.get(name, {})
                )
                self._merge_reload_result(result, sub, result_keys)

            if force_full:
                return self._reload_all_subsystems(pm, result, result_keys)

            logger.info(f"[PluginHost] 插件精准重载完成: { {k: result[k] for k in result_keys} }")
        except Exception as e:
            logger.error(f"[PluginHost] Failed to reload plugin subsystems: {e}")

        return result

    @staticmethod
    def _merge_reload_result(result: dict, sub: dict, result_keys: tuple) -> None:
        """合并单插件重载结果到汇总 result（agents 计数累加，其余置 True）"""
        for k in result_keys:
            v = sub.get(k)
            if not v:
                continue
            if k == "agents":
                result[k] = result.get(k, 0) + v
            else:
                result[k] = True

    # ------------------------------------------------------------------
    #  组件差异探测（精准型组件漏载兑底）
    # ------------------------------------------------------------------

    def _detect_unloaded_components(self, pm) -> Dict[str, List[str]]:
        """启用列表和组件开关各取一次，跳过禁用、受阻和无法确定状态的组件。"""
        from .component_probe import find_missing

        return find_missing(pm.get_enabled_plugins(), pm.disabled_keys(), self._registration_probe())

    def _component_registered(self, plugin_name: str, comp: str) -> Optional[bool]:
        # 单插件重载失败后必须查实际保留的注册，不能复用之前的批量快照。
        return self._registration_probe()(plugin_name, comp)

    @staticmethod
    def _registration_probe():
        from .component_probe import make_probe
        from .dependencies import frontend_plugins, plugin_tool_loader, provider_loader

        def sources(comp):
            loader = plugin_tool_loader if comp == "tools" else provider_loader
            return loader.registered_plugins()

        def single(name, comp):
            if comp == "services":
                from drifox_zero.loaders.service_loader import is_loaded

                return is_loaded(name)
            if comp == "ui":
                return bool(frontend_plugins and frontend_plugins.loaded(name))
            return None

        def on_error(key, exc):
            logger.debug(f"[PluginHost] 组件注册探测失败: {key}: {exc}")

        return make_probe(sources, single, on_error)

    def _reload_all_subsystems(self, pm, result: dict, result_keys: tuple) -> dict:
        """全量重载所有子系统（设置面板「重载插件」显式语义，force_full=True）"""
        # S7：全量重载 = 能力池缓存与宿主绑定全面失效。invalidate_declared("")
        # 清 declared/池规格/无 host 特例池三缓存并递增注册表版本戳；
        # bootstrap 就绪标记复位（providers 等将随重载重新注册，原无产品调用点，
        # 此处是 S7 补上的接线）；插件→窗口绑定登记随全量重载作废，
        # 避免 _resolve_host 复用旧窗口死引用。
        try:
            from drifox_zero.loaders.service_loader import start_services
            from drifox_zero.capabilities.registry import CapabilityRegistry
            from .capabilities.resolve import forget_host

            CapabilityRegistry.get_instance().invalidate_declared("")
            result["services"] = start_services(pm, force=True)
            for _p in pm.list_plugins():
                forget_host(_p.name)
            logger.info("[PluginHost] 全量重载：能力池三缓存已失效，已重载服务插件")
        except Exception as e:
            logger.warning(f"[PluginHost] 全量重载能力池失效失败: {e}")

        # 2. 重载 AgentManager（智能体 + hooks）
        if self._agent_manager:
            self._agent_manager.reload_agents()
            result["agents"] = len(self._agent_manager.list_agents(include_hidden=True))
            result["hooks"] = True

        # 3. 重载命令
        try:
            from .dependencies import builtin_commands

            builtin_commands.reload_all_commands()
            result["commands"] = True
        except (ImportError, Exception) as e:
            logger.error(f"[PluginHost] Failed to reload commands: {e}")

        # 4. 无窗口入口未装配主题源。
        if "themes" in result:
            try:
                from .dependencies import appearance, base_configuration

                if appearance:
                    appearance.reload_themes()
                base_configuration.update_theme_options()
                result["themes"] = True
            except Exception as e:
                logger.error(f"[PluginHost] Failed to reload themes: {e}")

        # 5. 技能：PluginManager 已更新，UI 通过 get_local_skills() 懒加载
        result["skills"] = True

        # 6. MCP 配置：PluginManager 已更新，UI 通过 get_mcp_servers() 懒加载
        result["mcp"] = True

        # 7. LSP 配置：重新初始化 LspManager（停止旧服务 → 加载新配置 → 启动新服务）
        try:
            from .dependencies import lsp_manager

            lsp_mgr = lsp_manager.get_lsp_manager()
            lsp_configs = pm.get_lsp_configs()
            # P2：消费端过滤 load_blocked 插件的 LSP 配置（被门禁拦截的插件不注册 LSP）
            lsp_configs = self._filter_blocked_lsp_configs(pm, lsp_configs)
            workdir = os.getcwd()
            from .dependencies import mcp_clients

            mcp_workdir = getattr(mcp_clients(), "_workdir", None)
            if mcp_workdir:
                workdir = str(mcp_workdir)
            lsp_mgr.initialize(workdir, lsp_configs)
            lsp_mgr.start_all_background()
            result["lsp"] = True
            logger.info(f"[PluginHost] LSP 全量重载完成，已注册 {len(lsp_mgr._clients)} 个服务器")
        except Exception as e:
            logger.error(f"[PluginHost] LSP 全量重载失败: {e}")

        # 8. UI 组件：全量 rescan 已在 _load_plugin_ui/_unload_plugin_ui 中处理，
        #    此处标记为 True 以通知 UI 刷新
        if "ui" in result:
            result["ui"] = True

        changes = {key: value for key, value in result.items() if value}
        logger.info(f"[PluginHost] Plugin subsystem changes: {changes}")
        return result

    # ========== MCP 自动发现 ==========

    def _discover_mcp_servers(self):
        """自动发现其他工具的 MCP 配置并保存到 user-custom 插件（仅首次运行生效）"""
        from .managers.plugin_manager import PluginManager
        from .dependencies import base_settings

        cfg = base_settings()

        # 已处理过则跳过
        if cfg.mcp_discovered.value:
            return

        # 安全模式只加载系统插件：不向 user-custom 写入，也不消耗一次性标记
        from .dependencies import safe_mode

        if safe_mode.is_safe_mode():
            return

        from .dependencies import mcp

        merged, new_ones = mcp.discover_and_merge()
        if new_ones:
            # 将发现的服务器写入 user-custom 插件
            pm = PluginManager.get_instance()
            if pm.is_initialized():
                for server_data in new_ones:
                    name = server_data.get("name", "")
                    if name:
                        pm.add_mcp_server(name, server_data)
                logger.info(f"[PluginHost] MCP 自动发现完成，导入 {len(new_ones)} 个新服务器")

        # 标记已处理
        cfg.set(cfg.mcp_discovered, True, save=True)

    # ========== ChatEngine 代理方法 ==========

    def _init_mcp_connections(self):
        """初始化 MCP 服务器连接（后台异步，不阻塞 UI）

        MCP 配置完全由插件驱动，从 PluginManager 获取。
        """
        from .managers.plugin_manager import PluginManager
        from .dependencies import base_settings

        cfg = base_settings()
        # [PERF #36] 守卫前置：mcp_tools 顶层拉起整个 mcp SDK（冷导入 ~550ms/569
        # 模块）。原实现 import 在开关/配置检查之前，未配置 MCP 的用户也全额付费。
        # 配置读内存值幂等（deferred 2000ms 时 Settings/PluginManager 早已就绪）。
        # 行为保真：已配置用户走到的分支不变，仅未配置用户提前短路。
        if not cfg.mcp_enabled.value:
            logger.info("[PluginHost] MCP 全局开关已关闭，跳过连接")
            return
        pm = PluginManager.get_instance()
        servers = pm.get_mcp_servers()
        if not servers:
            logger.info("[PluginHost] 无 MCP 服务器配置，跳过连接")
            return

        from .dependencies import mcp

        # 全部禁用时不为状态查询创建事件循环。已有管理器仍须同步配置和清理旧连接。
        if mcp.MCPClientManager._instance is None and not _has_enabled_mcp_server(servers):
            return
        mcp_manager = mcp.MCPClientManager.get_instance()

        if mcp_manager.is_connected:
            logger.info("[PluginHost] MCP 已连接，复用现有连接")
            return

        mcp_manager.connect_all_background(
            servers,
            on_done=lambda ok, total, failed: logger.info(
                f"[PluginHost] MCP 后台连接完成: {ok}/{total}" + (f", 失败: {failed}" if failed else "")
            ),
        )
