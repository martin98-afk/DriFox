# -*- coding: utf-8 -*-
"""
PluginHostService — 应用级插件宿主服务（一个应用一个实例）

历史问题：插件系统寄生在 ChatBackend（每 tab 一个）——watcher 线程用类级
标志/引用计数伪装单例、闭包持有首个 backend、广播需遍历活跃 backend 打补丁
（T3/P1/P5e 系列修复皆源于此）。

修复：插件基础设施整体上移本服务（QObject 应用级单例，TabManagerWindow 持有）：
- PluginManager 初始化（系统+用户插件发现、AgentManager 重载）
- watchfiles 文件监听（watcher 线程、变更识别、去重、抑制窗口合并）
- 热重载调度（debounce / 精准重载 / 新插件注册 / 卸载清理）
- MCP 自动发现 + 连接
- PluginChanged hook 触发 + UI 广播（plugin_changed 信号，各窗口直连）

生命周期由 TabManagerWindow 驱动：__init__ → ensure_started()；cleanup() → stop()
"""

import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from loguru import logger
from PyQt5.QtCore import QObject, QTimer, pyqtSignal

from app.plugins.kernel import COMPONENT_ORDER

# 读取期过滤型组件：细项开关在**读取/执行链路上**判定，改配置即生效，
# 不需要重载 registry（见 PluginHostService.on_plugin_item_toggled）。
# 其余组件属于注册期过滤型（条目是否进 registry 由 loader 在注册阶段决定），
# 细项开关必须重载该组件的注册才能落地。
_READ_THROUGH_COMPONENTS = frozenset({"hooks", "team_templates"})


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
# 修复：引用计数式抑制。suppress 持有期在最后一个 release 前不会解除，
# 截止时间戳仅作旧调用方（config_sync 直接写）的兼容叠加。操作方应使用
# 下方模块级函数（线程安全），不要直接写类属性。
_watcher_suppress_lock = threading.Lock()

# resume 归零后的宽限期（秒）：覆盖 watchfiles flight 批次的最晚 yield 时刻
# （debounce 2000ms + step 2000ms = 4s），取 6s 留余量。
_WATCHER_RESUME_GRACE_S = 6.0


def suppress_plugin_watcher(duration: float = 180.0) -> None:
    """引用计数式抑制插件热重载 watcher（并发安装/卸载安全，幂等叠加）

    Args:
        duration: 截止时间戳叠加窗口（秒）。调用方忘记 release 时兜底自动过期。
    """
    try:
        with _watcher_suppress_lock:
            PluginHostService._watcher_suppress_refs += 1
            PluginHostService._suppress_watcher_until = max(
                PluginHostService._suppress_watcher_until, time.time() + duration
            )
    except Exception as e:  # pragma: no cover - 防御极端 import 时序
        logger.debug(f"[PluginHost] suppress_plugin_watcher 失败（不影响调用方）: {e}")


def resume_plugin_watcher() -> None:
    """释放一次 watcher 抑制引用。归零时解除抑制（截止时间戳清零）。

    注意：仅解抑制，**不**触发重载——调用方需自行按操作结果安排
    reload_plugin_targeted / reload_plugin_subsystems。
    """
    try:
        with _watcher_suppress_lock:
            PluginHostService._watcher_suppress_refs = max(0, PluginHostService._watcher_suppress_refs - 1)
            if PluginHostService._watcher_suppress_refs == 0:
                # 归零不立即清零，留短宽限期：watchfiles 的飞行中批次（debounce 2s +
                # step 2s 聚合，落盘尾声的事件最晚在 resume 后 ~4s 才 yield）在解除
                # 抑制后到达会穿透窗口，对刚被 reload_plugin_targeted 精准重载过的
                # 插件再触发 1~2 轮重复重载（2026-11-05 bili-scroll 实测：主动重载
                # 后 watcher 又触发 manifest-changed 全组件重载 + root fallback，
                # 主线程三轮 import bilibili_api + 插件 control_server.shutdown
                # 阻塞主线程 2.7s，UI 冻结十余秒）。
                # 宽限期内批次照旧转 pending（不 emit）；窗口结束后由既有 pending
                # 合并路径兜底（幂等，rescan diff 对已注册插件为空操作）。
                PluginHostService._suppress_watcher_until = time.time() + _WATCHER_RESUME_GRACE_S
    except Exception as e:  # pragma: no cover - 防御极端 import 时序
        logger.debug(f"[PluginHost] resume_plugin_watcher 失败（不影响调用方）: {e}")


def run_on_main_thread(fn: Callable[[], Any], wait: bool = False, timeout: float = 5.0) -> bool:
    """在 Qt 主线程执行 fn（跨线程安全，纯 threading 线程可用）

    纯 ``threading.Thread`` 没有 Qt 事件循环：``QTimer.singleShot`` 在这种
    线程里既不抛异常也不触发，投递静默丢失。实测 2026-10-29：市场自动更新
    在 ``threading.Thread`` 里跑，installer 用 ``QTimer.singleShot(0, reload)``
    投递重载 → 从未执行 → 插件目录已被替换且 sys.modules 已 purge，旧 UI 注册
    仍指向旧模块，点击页脚按钮报 ``No module named 'ui_plugin_voice_reply'``。
    本函数走 QObject 信号桥（``post_to_main``），跨线程 emit 由 Qt 排队到主线程
    事件循环，不依赖调用线程自身有无循环。

    Args:
        fn: 待执行回调
        wait: True 阻塞当前线程直到主线程执行完（或超时）
        timeout: wait=True 时的最长等待秒数

    Returns:
        True 表示已执行或已投递；False 表示投递桥不可用（无 QApplication /
        桥未预热）或等待超时，调用方需自行降级。
    """
    from PyQt5.QtCore import QThread
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None or QThread.currentThread() is app.thread():
        fn()
        return True

    # 回调异常必须在此吞掉：信号槽里的未捕获异常会走 excepthook（PyQt5 默认
    # 打印后 abort），不能让一个插件重载错误带走整个进程。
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

    from app.utils.info_bar_guard import post_to_main

    if not post_to_main(_safe):
        return False
    if not wait:
        return True
    if not done.wait(timeout):
        logger.warning(f"[PluginHost] 主线程投递超时（{timeout}s），已放弃等待")
        return False
    if "error" in box:
        raise box["error"]
    return True

class PluginHostService(QObject):
    """插件宿主服务（应用级单例，主线程创建）"""

    _instance: Optional["PluginHostService"] = None

    # UI 广播：各窗口（OpenAIChatToolWindow）直连本信号刷新插件相关视图
    plugin_changed = pyqtSignal(dict)
    # watcher 线程 → 主线程（内部投递）
    _hot_reload_requested = pyqtSignal(str, str)  # (插件名, 组件), ""=全量/空组件=全部组件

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
        super().__init__(parent)

        # 全局组件（不绑任何窗口）
        from app.core.conversation.agent import AgentManager
        from app.core.hooks.hook_manager import HookManager

        # 插件 hooks 的注册目标。HookManager._hooks 类级共享（任一实例等效），
        # 注册到本专属实例后各 tab 均可触发；AgentManager 单例由此首次创建。
        self._host_hook_manager = HookManager()
        self._agent_manager = AgentManager.get_instance(None, self._host_hook_manager)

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
        # [T31 改动4] 先停延迟队列：未执行的 idle 任务静默丢弃，避免退出期
        # 泵循环继续调任务体（可能 spawn 线程 / 连网络）。
        queue = getattr(self, "_deferred_queue", None)
        if queue is not None:
            try:
                queue.stop("plugin_host_stop")
            except Exception as e:
                logger.warning(f"[PluginHost] 延迟队列 stop failed: {e}")
        try:
            # wait=False：应用退出路径。watchfiles 的 rust 侧要等当前
            # debounce/step 窗口结束才检出 stop_event（实测主线程 join 阻塞
            # 535ms，看门狗日志 4 次），而线程是 daemon、进程马上就要退出，
            # 在主线程干等只换来关软件那半秒卡顿。
            self._stop_plugin_watcher(wait=False)
        except Exception as e:
            logger.warning(f"[PluginHost] stop failed: {e}")

    def _init_plugin_system(self):
        """初始化 PluginManager，加载所有插件

        [PERF] 拆分为关键路径和非关键路径：
        - 关键路径：PluginManager 扫描 + AgentManager 重载（必须同步，智能体/命令需要）
        - 非关键路径：主题刷新 + 热更新监听 + LSP 初始化 → 延迟到窗口就绪后执行
        """
        try:
            from app.plugins.managers.plugin_manager import PluginManager
            from app.utils.utils import get_app_data_dir

            pm = PluginManager.get_instance()
            app_data_dir = get_app_data_dir()

            # 记录初始化前的状态，用于判断是否为首次初始化
            was_initialized = pm.is_initialized()
            # perf: 插件启动段子打点——拆黑盒 app_services_start 为
            # plugin_scan / dir_signature / reload_agents 三段（纯打点零行为），
            # 供 S2 裁决；dir_signature 段用运行时包装计时（实现体在
            # plugin_manager.py，所有权在 #31，此处不改其文件）
            _scan_t0 = time.perf_counter()
            _sig_total_ms = 0.0
            _orig_sig = getattr(pm, "_plugins_dir_signature", None)
            if _orig_sig is not None:

                def _timed_dir_signature(*args, **kwargs):
                    nonlocal _sig_total_ms
                    _t0 = time.perf_counter()
                    try:
                        return _orig_sig(*args, **kwargs)
                    finally:
                        _sig_total_ms += (time.perf_counter() - _t0) * 1000

                pm._plugins_dir_signature = _timed_dir_signature
            try:
                pm.initialize(app_data_dir)
            finally:
                if _orig_sig is not None:
                    try:
                        pm._plugins_dir_signature = _orig_sig
                    except Exception:
                        pass
            logger.debug(f"[StartupMark] plugin_scan 耗时 {(time.perf_counter() - _scan_t0) * 1000:.0f}ms")
            logger.debug(f"[StartupMark] dir_signature 耗时 {_sig_total_ms:.0f}ms")

            # 首个会话即可解析角色并执行 SessionStart 的技能配置。
            if self._agent_manager is not None:
                try:
                    _t_am = time.perf_counter()
                    self._agent_manager.reload_agents()
                    logger.debug(
                        f"[StartupMark] 同步段 reload_agents 耗时 "
                        f"{(time.perf_counter() - _t_am) * 1000:.0f}ms"
                    )
                except Exception as e:
                    logger.error(f"[PluginHost] 同步段加载 agents/hooks 失败: {e}")

            # 首次初始化时才需要全量重载智能体
            # 后续窗口复用已有的 PluginManager/AgentManager 单例数据
            if not was_initialized:
                # perf: [S1-B] reload_agents 延迟化（#36）：原同步段实测 172ms
                # （#35 归因：首 agent 解析隐式触发插件工具全量冷加载，C 步已归位）。
                # 挪入 deferred 队列（idle, 2s）后启动直减；消费方（欢迎页/命令
                # 面板 agent 列表）由「计划一次」重载链与单例读时兜底补刷
                # （先例 ：1452 主线程重载改计划一次）
                self._reload_agents_deferred = True

                # ── 非关键路径：延迟到窗口就绪后执行 ──
                # 主题刷新、插件热更新监听、LSP 初始化不需要阻塞首帧显示
                # 使用 QTimer 推迟执行（backend 本身不依赖 Qt，由调用方确保）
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
                f"智能体 {len(self._agent_manager.list_agents())} 个"
            )

        except Exception as e:
            logger.error(f"[PluginHost] PluginManager 初始化失败: {e}")

    def _defer_non_critical_plugin_init(self, pm):
        """非关键插件初始化：主题/LSP/热更新，延迟执行不阻塞 UI。

        [PERF T31] 原实现是 `QTimer.singleShot(2000, _do_deferred)` 里 ~1.03s
        的**主线程无 yield 串行段**（10 个 try 块背靠背执行）：这 1s 内事件循环
        完全停摆，用户拖窗口/滚动/输入全部无响应（一级瓶颈）。
        现拆入 `DeferredTaskQueue`（idle 优先级 + delay_ms=2000 对齐原语义）：
        每项执行后 yield 一次事件循环，交互性恢复；同时保留三条关键保序
        （见下方 add_order_constraint 注释）与逐项计时日志。
        """
        from app.core.infra.deferred_task_queue import DeferredTaskQueue

        self._pm_for_deferred = pm
        queue = DeferredTaskQueue()
        self._deferred_queue = queue
        queue.register("reloader", self._deferred_register_reloaders, delay_ms=2000)
        # perf: [S1-B] reload_agents 延迟任务（#36）：agents/hooks 全量重载挪出启动段；
        # 放在 reloader 之后执行无强依赖（bind_runtime 只绑实例不读注册表），
        # 但排在其后可保证重载器注册表先就绪（热更新链一致）
        queue.register("reload_agents", self._deferred_reload_agents, delay_ms=2000)
        queue.add_order_constraint("reloader", "reload_agents")
        queue.register("themes", self._deferred_reload_themes, delay_ms=2000)
        queue.register("watcher", self._deferred_start_watcher, delay_ms=2000)
        queue.register("plugin_tools_rescan", self._deferred_rescan_plugin_tools, delay_ms=2000)
        # register_async：服务商模块 import（openai 等重依赖）+ AST 审计实测
        # 1.1s，同步跑会占主线程一个整段；与 runtime_components 同模式挪后台。
        # 消费方经 ProviderRegistry.ensure_loaded 的加载中等待语义兜底，
        # 不会读到半成品注册表。
        queue.register_async("provider_warmup", self._deferred_warmup_providers, delay_ms=2000)
        # runtime_components：11 组件全量扫描实测 7.4s（transports/openai_chat.py
        # 单文件就 2.5s，其中 httpx 首次导入连带 click/pygments/urllib.request 1.6s）。
        # 同步执行时整段无 yield，主线程硬冻结——改后台线程，主线程只投递。
        queue.register_async("runtime_components", self._deferred_warmup_runtime_components, delay_ms=2000)
        # 网络栈预热：与 warmup 无依赖，越早越好；httpx 首次导入从同步段挤出来
        queue.register_async("net_preheat", self._deferred_preheat_http, delay_ms=0)
        queue.register("gateway_sync", self._deferred_sync_gateway_platforms, delay_ms=2000)
        queue.register("lsp_init", self._deferred_init_lsp, delay_ms=2000)
        queue.register("mcp_discover", self._deferred_discover_mcp, delay_ms=2000)
        queue.register("mcp_connect", self._deferred_connect_mcp, delay_ms=2000)

        # 保序约束（T14 代码证据）：
        # 1) reloader → watcher：watcher 首轮扫描会触发热重载分类，需要 reloader
        #    注册表已就绪（否则新插件识别路径缺 builtin 重载器）。
        # 2) runtime_components → gateway_sync：gateway 平台由 runtime component
        #    loader 注册进 registry（warmup 未完成时 sync_platforms 看不到平台，
        #    漏启连接）。
        # 3) mcp_discover → mcp_connect：连接前必须先完成发现（发现结果决定连接目标）。
        queue.add_order_constraint("reloader", "watcher")
        queue.add_order_constraint("runtime_components", "gateway_sync")
        queue.add_order_constraint("mcp_discover", "mcp_connect")

        # 逐项计时：定位队列内慢项（每项 yield 后单测耗时才有意义）
        self._wrap_deferred_timings(queue)

        logger.debug(f"[PluginHost-Deferred] 队列已注册 {len(queue._tasks)} 项（idle, delay=2000ms）")
        queue.start()

    def _wrap_deferred_timings(self, queue) -> None:
        """给队列内每个任务包一层耗时计时（T31 改动3）。

        包在 ``fn`` 外层而非改写各私有方法：计时是横切关注点，且队列任务名
        与实际方法一一对应，日志可直接对号入座。
        """
        for task in queue._tasks.values():
            inner = task.fn

            def timed(_inner=inner, _name=task.name):
                t0 = time.perf_counter()
                try:
                    _inner()
                finally:
                    logger.debug(f"[PluginHost-Deferred] {_name} 耗时 {(time.perf_counter() - t0) * 1000:.0f}ms")

            task.fn = timed

    # ── 延迟任务项（原 _do_deferred 内 10 个 try 块，逐块提取） ──

    def _deferred_register_reloaders(self):
        """内置组件 reloader 注册（幂等，进程一次 — 顶层注册表可能在
        PluginHostService 之前已被其他模块 import kernel 注册过，幂等保护）"""
        try:
            from app.plugins.builtin_reloaders import bind_runtime, register_builtin_reloaders
            from app.plugins.kernel import get_reloader_registry

            bind_runtime(self._agent_manager)
            register_builtin_reloaders(get_reloader_registry())
        except Exception as e:
            logger.error(f"[PluginHost] 内置 reloader 注册失败: {e}")

    def _deferred_reload_agents(self):
        """[S1-B] 延迟执行 agents/hooks 全量重载（原 _init_plugin_system 同步段）。

        幂等性：reload_agents 全量刷新（clear + 重装），mtime 缓存命中时 ~1ms。
        """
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

    def _deferred_rescan_plugin_tools(self):
        """插件工具按启用状态对齐重扫：工具加载发生在 import 期（早于
        pm.initialize），彼时新插件尚未被 _restore_enabled_from_settings 补齐到
        enabled 列表 → 新装插件工具被过滤；pm.initialize 已在此前完成，重扫后
        新安装插件工具注册、被禁用插件工具注销，两边同时正确。"""
        try:
            from app.plugins.loaders.plugin_tool_loader import ensure_plugin_tool_watcher

            watcher = ensure_plugin_tool_watcher()
            if watcher is not None:
                # 启动对齐场景：注册集无差异时走快路径跳过（force=False），
                # 避免与热更新 scan_now(force=True) 语义混用
                watcher.scan_now(force=False)
        except Exception as e:
            logger.error(f"[PluginHost] 插件工具启用状态对齐重扫失败: {e}")

    def _deferred_warmup_providers(self):
        """服务商插件（providers）：延迟初始化加载 + 热重载 watcher
        （与工具插件并列；服务商核心数据在 UI 初始化前就绪）"""
        try:
            from app.plugins.loaders.provider_loader import ensure_provider_watcher
            from app.plugins.registries.provider_registry import ProviderRegistry

            ProviderRegistry.get_instance().ensure_loaded()
            pwatcher = ensure_provider_watcher()
            if pwatcher is not None:
                pwatcher.scan_now()
        except Exception as e:
            logger.error(f"[PluginHost] 服务商插件初始化失败: {e}")

    def _deferred_warmup_runtime_components(self):
        """运行时组件（model_adapters / loop_policies / storages）：
        内置实现先注册，插件目录可覆盖内置

        以 register_async 投递：本函数在后台线程执行（组件模块 import 与 registry
        注册均不碰 Qt widget），完成后由队列回主线程放行 gateway_sync。
        """
        try:
            from app.plugins.loaders.runtime_component_loader import warmup_runtime_components

            warmup_runtime_components()
        except Exception as e:
            logger.error(f"[PluginHost] 运行时组件 warmup 失败: {e}")

    def _deferred_preheat_http(self):
        """后台预热 HTTP 栈（httpx 及其依赖）。

        httpx 首次导入实测 1.6s（连带 click/pygments/urllib.request/http.client）。
        它最终一定要导入（chat_worker 发请求、config_sync），放在启动同步段会
        直接冻结 UI；放后台线程则与插件装载并行。失败不影响功能（各调用点仍
        会自行惰性导入）。
        """
        try:
            import app.utils.http_client  # noqa: F401
        except Exception as e:
            logger.warning(f"[PluginHost] HTTP 栈预热失败（不影响功能）: {e}")

    def _deferred_sync_gateway_platforms(self):
        """gateway 平台此时才注册进 registry（warmup 晚于 GatewayService
        ensure_started 的 start_all_async → 启动期平台漏启）。注册完成后补一次
        同步：对"已注册 + 已启用 + 未连接"的平台补启连接（幂等）。
        修复：初始化时已启用的 gateway 插件必须手动关闭/打开才连接。"""
        try:
            from app.core.services.gateway_access import get_gateway_service

            svc = get_gateway_service()
            if svc is not None:
                svc.sync_platforms()
        except Exception as e:
            logger.error(f"[PluginHost] gateway 平台补启失败: {e}")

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
            from app.core.lsp.lsp_manager import get_lsp_manager

            lsp_mgr = get_lsp_manager()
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
        与上方 gateway sync_platforms() 补启同构。"""
        try:
            self._discover_mcp_servers()
            # 发现完成后才知道哪些连接已启用。将 SDK 首导放在连接前的后台间隙。
            from app.core.services.mcp_sdk_bootstrap import start_warmup
            from app.plugins.managers.plugin_manager import PluginManager
            from app.utils.config import Settings

            if Settings.get_instance().mcp_enabled.value and _has_enabled_mcp_server(
                PluginManager.get_instance().get_mcp_servers()
            ):
                start_warmup()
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
            from app.utils.theme_manager import theme_manager

            theme_manager.reload()
            # 同时更新 Settings 中的主题选项
            from app.utils.config import update_theme_options

            update_theme_options()

            # 安全网：插件主题全部加载后，确保配置中保存的主题被正确恢复。
            # 读取配置文件中的保存值，与当前值比对。若被重置（启动过程中因列表不含
            # 插件主题而被回退到系统主题），在此修正。即使当前值恰好是列表中的某个
            # 系统主题，只要与保存值不同就恢复，保证用户选择不受中间状态影响。
            from app.utils.config import Settings

            settings = Settings.get_instance()
            themes = theme_manager.list_themes()
            current = settings.ui_theme_style.value
            from app.utils.utils import get_app_data_dir
            import orjson as json

            config_file = get_app_data_dir() / "app.config"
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
    # 启动基线期截止时间戳（0=已结束）：watcher 启动后的一段窗口内，
    # 插件自身在装载期写的 runtime 文件（日志/状态/控制端点 token 等）
    # 会被当成外部变更触发即时重载（实测 browser 启动后 8s 被自己触发的
    # mcp 重载拖住主线程 ~450ms）。基线期内变更进 pending，窗口结束后
    # 走既有的合并兑底重载一次消费，不丢变更。由 main_widget 在 UI 插件
    # 全部装载完成后调 finish_watcher_baseline() 提前收口（留 2s 缓冲）。
    _watcher_baseline_until = 0.0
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

    def _start_plugin_watcher(self):
        """启动 watchfiles 插件文件变更监听（引用计数 +1，首个 backend 启动）"""
        self._plugin_watcher_refcount += 1
        if self._plugin_watcher_started:
            return
        self._plugin_watcher_started = True

        try:
            from watchfiles import watch
        except ImportError:
            logger.warning("[PluginHost] watchfiles 未安装，插件热更新不可用。pip install watchfiles")
            return

        # 自定义监听过滤器：在 watchfiles 默认 DefaultFilter（已排除 .git/__pycache__/
        # .pyc/.swp 等）基础上，额外排除插件内的“易变 / vendored”目录与产物文件。
        # 这是“文件多”插件（如带 lark_oapi SDK deps 的 gateway-feishu，deps 含数千 .py）
        # 热重载卡顿的根因：clone / 导入时成千上万的文件变更事件被 watchfiles 与后续
        # 分类逻辑处理，拖垮 watcher 线程并诱发主线程重载风暴。排除后事件量降 ~95%，
        # 且不影响各组件目录（agents/hooks/commands/... 与 deps 平级，不被排除）的热更新。
        from watchfiles import DefaultFilter

        class _PluginWatchFilter(DefaultFilter):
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
                ".pyd",
                ".so",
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
                if any(seg in self._EXTRA_SKIP_DIRS for seg in norm.split("/")):
                    return False
                if norm.endswith(self._EXTRA_SKIP_EXTS):
                    return False
                return True

        watch_filter = _PluginWatchFilter()

        # 收集需要监听的插件目录
        from app.plugins.managers.plugin_manager import PluginManager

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
        claude_skills_dir = _Path.home() / ".claude" / "skills"
        claude_skills_dir.mkdir(parents=True, exist_ok=True)
        watch_paths.append(str(claude_skills_dir.resolve()))
        # [T28 L2] 不再监听 ~/.claude/plugins/cache：该目录是插件安装缓存，
        # 子目录数量大（句柄随子目录数增长），且其中的变更只反映「缓存写入」
        # 而非「插件启用状态变化」，触发重载分类属无意义开销。
        # [T36 P3] 需要让缓存插件生效时**需重启应用生效**（应用内不再提供
        # 刷新入口：UI 变更超出本优化范围，重启是明确且无歧义的路径）。

        if not watch_paths:
            logger.warning("[PluginHost] 无插件目录可监听，跳过热更新")
            return

        # 启动基线期（兜底 15s，正常由 finish_watcher_baseline 提前收口）：
        # UI 插件装载期内插件自身写文件不再触发即时重载（风暴治理）。
        self._watcher_baseline_until = time.time() + 15.0

        logger.info(f"[PluginHost] 启动插件文件变更监听: {watch_paths}")

        # 连接收敛（守卫式）：信号连接只建一次——__init__（:112）已连则跳过，
        # watcher 重启反复进入本方法不会叠加连接（PyQt 重复 connect 同一 bound
        # method 不去重，emit 一次执行 N 次）。receivers==0 的场景（如测试夹具
        # 用 __new__ 绕过 __init__）由此建立唯一连接。
        if self.receivers(self._hot_reload_requested) == 0:
            self._hot_reload_requested.connect(self._on_hot_reload_requested)

        # 预计算插件路径 → 插件名映射（用于快速定位变更文件所属插件）
        plugin_prefixes = self._build_plugin_path_index()

        import threading as _threading

        # 上次全部窗口关闭后 stop_event 可能处于 set 状态（watch() 已退出），
        # 此处重建新事件，支持 watcher 在下一个 backend 上重启（热更新不丢失）。
        self._plugin_watcher_stop = _threading.Event()

        # 去重缓存：(plugin_name, component) → 上次重载时间
        _dedup_cache: Dict[tuple, float] = {}
        # watchfiles 每 ~8s 对每个组件 emit 一次重载（防抖 2s + 触发间隙），
        # 3s 窗口拦不住 → 放宽到 10s 覆盖组件重载间隔，同插件+组件 10s 内重复请求只执行一次
        _DEDUP_INTERVAL = 10.0
        # 去重表的读写跨线程：watcher 线程在 _is_duplicate 里写，主线程在插件删除段
        # 遍历清键。不加锁时上侧清键可能撞上「dict changed size during iteration」，
        # 异常会一路抛到清理段的大 try 外部→中断整场卸载。
        _dedup_lock = threading.Lock()
        self._watcher_dedup_lock = _dedup_lock

        def _is_duplicate(plugin_name: str, component: str) -> bool:
            now = time.time()
            key = (plugin_name, component)
            with _dedup_lock:
                last = _dedup_cache.get(key, 0.0)
                if now - last < _DEDUP_INTERVAL:
                    return True
                _dedup_cache[key] = now
            return False

        # 用可变容器包装 plugin_prefixes，闭包内可更新
        _prefixes_ref = [plugin_prefixes]
        # 保存引用给主线程的 _on_hot_reload_requested，在重载完成后重建索引
        self._watcher_prefixes_ref = _prefixes_ref
        # 保存 dedup 缓存引用给主线程：插件删除/清理路径需清空对应键，
        # 防止"删除 → 3s 内重装"被 _is_duplicate 误吞（review B3）
        self._watcher_dedup_cache = _dedup_cache
        self._watcher_pending_changes = []
        self._watcher_pending_lock = threading.Lock()

        def _rebuild_prefixes():
            """重建插件路径索引（在 watch 线程中调用）"""
            _prefixes_ref[0] = self._build_plugin_path_index()

        def _try_identify_new_plugins(changes) -> set:
            """直接扫描变更路径的父目录链，检测所有新增插件的首次变更

            当 _identify_plugin_from_changes 返回 None 时调用此方法，
            作为 fallback 直接从文件系统查找插件清单。

            修复：原 _try_identify_new_plugin 找到第一个插件就 return，
            导致一次性复制多个新插件时只检测到 1 个。现改为返回所有新插件名集合。

            🛡️ 双重校验（2026-08-23 bug fix）：父目录链匹配 .drifox-plugin/plugin.json
            会把任何运行时数据目录（如 .drifox/backups/、.drifox/logs/、sessions.db）
            的变更误识别为插件变更（change_path 在 .drifox/backups/ 下，父目录链
            上溯到 .drifox/plugins/calendar/.drifox-plugin/plugin.json → 标记为
            calendar 新插件变更，但 change_path 实际不在 calendar 代码目录里 →
            _identify_components_from_changes_fallback 返回空 → emit("") →
            _reload_single_plugin(calendar, "") → "root change, skip component reload"
            → ui 组件永远不被 reload → 已打开标签页欢迎卡片消失 + 新建会话不出现）。
            修复：父目录链找到插件 manifest 后，再校验 change_path 必须**直接**
            在该插件的 plugin.path 子树下，否则丢弃该误判。
            """
            import json as _json
            from pathlib import Path as _Path

            from app.plugins.managers.plugin_manager import PluginManager as _PM

            found: set = set()
            for _, change_path in changes:
                p = _Path(change_path)
                # 遍历变更路径及其所有父目录
                for parent in [p] + list(p.parents):
                    if not parent.exists() or not parent.is_dir():
                        continue
                    # 检查 .drifox-plugin 格式
                    manifest = parent / ".drifox-plugin" / "plugin.json"
                    if not manifest.exists():
                        # 检查 .claude-plugin 格式
                        manifest = parent / ".claude-plugin" / "plugin.json"
                        if not manifest.exists():
                            continue
                    try:
                        data = _json.loads(manifest.read_text(encoding="utf-8"))
                        candidate_name = data.get("name", parent.name)
                    except Exception:
                        candidate_name = parent.name
                    # 双重校验：candidate_name 是否已注册，且 change_path 必须**直接**
                    # 在其 plugin.path 子树下（排除 .drifox/backups/ 等运行时目录
                    # 通过父目录链误命中插件 manifest 的情况）。
                    plugin = _PM.get_instance().get_plugin(candidate_name)
                    if plugin is None:
                        # 未注册：manifest 位于受监控的插件根目录下 → 这是真正的新装
                        # 插件（整目录复制进 plugins/ 的场景），交给后续 rescan_plugin
                        # 注册；否则（.drifox/backups/ 等运行时数据目录）按误判丢弃。
                        # 旧逻辑无条件 break 导致「新装插件的首次变更」永远无法触发
                        # 注册，用户必须手动重启/重载才能看到新插件。
                        parent_lower = self._normalize_watch_path(parent)
                        in_watch_root = any(
                            parent_lower.startswith(self._normalize_watch_path(w) + "/") for w in watch_paths
                        )
                        if in_watch_root:
                            found.add(candidate_name)
                        else:
                            logger.debug(
                                f"[PluginHost] _try_identify_new_plugins: 未注册插件 "
                                f"candidate={candidate_name} 的 manifest={parent} 不在监控"
                                f"插件根目录下，丢弃"
                            )
                        break  # 未注册分支处理完毕，跳出父目录链
                    plugin_root = self._normalize_watch_path(plugin.path)
                    cp_lower = self._normalize_watch_path(change_path)
                    if cp_lower == plugin_root or cp_lower.startswith(plugin_root + "/"):
                        found.add(candidate_name)
                    else:
                        logger.debug(
                            f"[PluginHost] _try_identify_new_plugins: 丢弃误判 "
                            f"change_path={change_path} 命中 manifest={candidate_name} "
                            f"但不在 plugin.path={plugin_root} 子树下"
                        )
                    break  # 跳出父目录链，处理下一个变更路径
            return found

        def _watch_loop():
            """后台线程: 监听插件目录文件变更，识别所属插件后请求主线程增量重载

            stop_event 被设置时 watch() 生成器正常退出（cleanup 归零引用后触发），
            线程随之结束，闭包对 self（PluginHostService 实例）的引用被释放。
            """
            logger.debug("[PluginHost] watchfiles 监听线程已启动")
            # 跟踪抑制窗口状态，用于“退出抑制时消费 pending 触发一次兜底重载”
            _prev_suppressed = False
            try:
                for changes in watch(
                    *watch_paths,
                    recursive=True,
                    debounce=2000,  # 聚合上限：到点即 yield（不是静默期）
                    step=2000,  # 静默阈值：距最后一次变更 2s 才成批 yield
                    yield_on_timeout=False,
                    stop_event=self._plugin_watcher_stop,
                    watch_filter=watch_filter,  # 排除 deps/node_modules 等易变目录
                ):
                    # changes: set of (Change, Path)
                    if not changes:
                        continue
                    # 过滤掉 .git/ __pycache__/ .pyc 等无关变更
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

                    # 🚀 P5e：外部批量变更期间（云同步解压 user-custom、或插件市场
                    # installer 落盘 plugins/ 目录）抑制 watcher 热重载链。窗口内所有
                    # 变更先标记 pending 并跳过 emit，避免 watcher 链（rescan + agents
                    # 重载 + reload_all_commands ~2500ms + LSP 子进程 + plugin_changed
                    # 广播）与「clone/解压期间成百上千文件涌入」同时爆发叠加阻塞主线程；
                    # 也避免半安装插件被提前 import 报错。窗口结束后由调用方
                    # （config_sync 下载完成 / installer 安装完成）主动触发一次
                    # reload_plugin_subsystems 兜底加载，pending 事件不丢失。
                    if self._watcher_suppressed():
                        self._watcher_pending_reload = True
                        with self._watcher_pending_lock:
                            self._watcher_pending_changes.extend(relevant_changes)
                        logger.info(
                            f"[PluginHost] 抑制窗口内收到 {len(relevant_changes)} 处变更，标记 pending 待合并重载"
                        )
                        _prev_suppressed = True
                        continue

                    current_prefixes = _prefixes_ref[0]

                    # 刚退出抑制窗口：消费已保存的路径变更，按插件精准派发。
                    # 旧实现只保存 bool 并发出空名请求，任何插件安装/同步都会
                    # 进入全量重载，正在使用的其他插件也随之被销毁重建。
                    if _prev_suppressed and self._watcher_pending_reload:
                        with self._watcher_pending_lock:
                            pending_changes = list(self._watcher_pending_changes)
                            self._watcher_pending_changes.clear()
                            self._watcher_pending_reload = False
                        logger.info(
                            f"[PluginHost] 抑制窗口结束，消费 {len(pending_changes)} 处变更并精准派发"
                        )
                        if not self._emit_precise_known_changes(pending_changes, current_prefixes):
                            current_prefixes = self._build_plugin_path_index()
                            _prefixes_ref[0] = current_prefixes
                        if not self._emit_precise_known_changes(pending_changes, current_prefixes):
                            for new_name in sorted(_try_identify_new_plugins(pending_changes)):
                                if _PM.get_instance().has_plugin(new_name):
                                    continue
                                self._hot_reload_requested.emit(self._NEW_PLUGIN_SENTINEL, new_name)
                    _prev_suppressed = False

                    # 识别变更所属插件
                    plugin_name = self._identify_plugin_from_changes(relevant_changes, current_prefixes)

                    if plugin_name == "__ALL__":
                        # 跨插件批次仍按插件和组件拆分。把不同插件折叠成空名请求
                        # 会进入全量重载链，导致无关插件的 UI 和正在进行的对话被重建。
                        affected_plugins = self._identify_all_affected_plugins(relevant_changes, current_prefixes)
                        logger.info(
                            f"[PluginHost] 跨插件文件变更 ({len(relevant_changes)} 处，"
                            f"涉及 {len(affected_plugins)} 个插件: {', '.join(sorted(affected_plugins))})，"
                            f"按插件精准派发"
                        )
                        for affected_name in sorted(affected_plugins):
                            affected_components = self._identify_all_components_from_changes(
                                relevant_changes, current_prefixes, affected_name
                            )
                            if affected_components:
                                affected_components = self._coalesce_manifest_dispatch(
                                    affected_components, affected_name
                                )
                                for component in sorted(
                                    affected_components,
                                    key=lambda c: self._COMPONENT_ORDER.get(c, 99),
                                ):
                                    if _is_duplicate(affected_name, component):
                                        continue
                                    self._hot_reload_requested.emit(affected_name, component)
                                continue
                            if self._confirm_plugin_root_deleted(
                                affected_name, current_prefixes, relevant_changes
                            ):
                                self._hot_reload_requested.emit(affected_name, "")
                    elif plugin_name:
                        # 识别变更所属组件（agents/hooks/commands/themes/skills/mcp/lsp/ui）
                        # 多组件批处理：一次 watchfiles batch 中可能同时修改多个组件目录
                        # 原代码用 _identify_component_from_changes 只返回第一个组件，导致
                        # 多组件变更时只有第一个被处理，其他被静默忽略 → UI 不更新。
                        # 现改为识别所有涉及的组件，按优先级顺序逐个 emit。
                        all_components = self._identify_all_components_from_changes(
                            relevant_changes, current_prefixes, plugin_name
                        )
                        if all_components:
                            # __manifest__ 覆盖全组件：同批再派发 ui/agents 等具体组件等于白跑
                            # 一遍（ui 会被完整 import 两次），见 _coalesce_manifest_dispatch。
                            all_components = self._coalesce_manifest_dispatch(all_components, plugin_name)
                            # 按优先级排序（agents 先于 commands 先于 skills 等）
                            ordered = sorted(all_components, key=lambda c: self._COMPONENT_ORDER.get(c, 99))
                            for component in ordered:
                                detail = f" ({component})"
                                # 去重：同一插件+组件短时间内重复触发则跳过
                                if _is_duplicate(plugin_name, component):
                                    logger.debug(f"[PluginHost] 插件 [{plugin_name}]{detail} 文件变更，去重跳过...")
                                    continue
                                logger.info(
                                    f"[PluginHost] 插件 [{plugin_name}]{detail} "
                                    f"文件变更 ({len(relevant_changes)} 处)，请求主线程增量重载..."
                                )
                                self._hot_reload_requested.emit(plugin_name, component)
                        else:
                            # 变更不在已知组件目录中（如 data/ 等非相关目录），跳过不触发重载
                            # 特殊 case：插件根目录被删除（整个插件被移出），此时 path 精确等于
                            # plugin_path，被 _identify_all_components_from_changes 跳过（continue），
                            # 导致 all_components 为空。需要在此处兜底检测并触发全组件卸载。
                            # 磁盘二次核实：watchfiles 误报删除时忽略，避免卸载→重载风暴卡死主线程。
                            _root_deleted = self._confirm_plugin_root_deleted(
                                plugin_name, current_prefixes, relevant_changes
                            )
                            if _root_deleted:
                                logger.info(f"[PluginHost] 插件 [{plugin_name}] 目录已被删除，触发全组件卸载...")
                                self._hot_reload_requested.emit(plugin_name, "")
                            else:
                                logger.debug(
                                    f"[PluginHost] 插件 [{plugin_name}] 文件变更不涉及已知组件，"
                                    f"跳过重载: {relevant_changes[0][1]}"
                                )
                    else:
                        # 无法通过路径索引识别：尝试直接从文件系统检测新插件
                        new_names = _try_identify_new_plugins(relevant_changes)
                        if new_names:
                            logger.info(
                                f"[PluginHost] 检测到 {len(new_names)} 个新插件文件变更"
                                f"「{', '.join(sorted(new_names))}」，逐一请求增量重载..."
                            )
                            from app.plugins.managers.plugin_manager import PluginManager as _PM

                            for new_name in sorted(new_names):
                                # 已注册插件（索引未及时重建导致路径识别失败）：
                                # 不再走 __NEW__ 全量路径，改按组件增量重载，
                                # 避免 bridge.json 等运行时文件变更反复触发全量加载
                                if _PM.get_instance().has_plugin(new_name):
                                    # 路径索引过期时，使用插件实际路径识别变更组件，
                                    # 避免空组件导致 _reload_single_plugin 跳过所有子系统重载
                                    _identified = self._identify_components_from_changes_fallback(
                                        new_name, relevant_changes
                                    )
                                    if _identified:
                                        # 同批含 __manifest__ → 全量分支已覆盖，丢弃其余组件
                                        _identified = self._coalesce_manifest_dispatch(_identified, new_name)
                                        for _comp in _identified:
                                            if _is_duplicate(new_name, _comp):
                                                continue
                                            logger.info(
                                                f"[PluginHost] 插件 [{new_name}] ({_comp}) "
                                                f"文件变更（索引未更新），请求主线程增量重载..."
                                            )
                                            self._hot_reload_requested.emit(new_name, _comp)
                                        continue
                                    # fallback 未识别到组件变更（仅根目录文件变更）→ 空组件重载（跳过子系统）
                                    logger.debug(
                                        f"[PluginHost] 插件 [{new_name}] fallback 未识别到组件变更 "
                                        f"({len(relevant_changes)} 处)，按已知插件增量重载（跳过子系统）..."
                                    )
                                    logger.info(
                                        f"[PluginHost] 插件 [{new_name}] 已注册（索引未更新），改按已知插件增量重载..."
                                    )
                                    self._hot_reload_requested.emit(new_name, "")
                                    continue
                                # 未注册：先 rescan_plugin 复查——对目录存在 + plugin.json
                                # 有效但注册表缺失的插件（如 user-custom），rescan 会直接注册成功，
                                # 此时应走已知插件增量路径，避免误判为「新插件」触发 __NEW__ 全量加载
                                _PM.get_instance().rescan_plugin(new_name)
                                if _PM.get_instance().has_plugin(new_name):
                                    # 全新安装/重装判定：本批变更含"新增"(Changed.added==1)事件
                                    # 落在插件根目录或其下（根目录/组件目录被重建），说明插件此前
                                    # 未注册且组件从未加载 → 走 __NEW__ 全组件加载，避免空组件
                                    # 跳过导致 new_build 组件永不生效（卸载后重装必触发此分支）。
                                    # 仅运行时数据文件变更（如 bridge.json 等 Modified/已存在目录）
                                    # 不算新增，继续走已知插件增量/跳过，避免全量加载。
                                    _plugin = _PM.get_instance().get_plugin(new_name)
                                    _root_path = self._normalize_watch_path(_plugin.path)
                                    _is_fresh_install = any(
                                        ct == 1
                                        and (
                                            self._normalize_watch_path(cp) == _root_path
                                            or self._normalize_watch_path(cp).startswith(_root_path + "/")
                                        )
                                        for ct, cp in relevant_changes
                                    )
                                    if _is_fresh_install:
                                        # 10s 去重：抑制窗口后残留的同一批 added 事件会反复
                                        # 走到本分支（路径索引尚未重建），同一插件只应触发一次
                                        # __NEW__ 全量加载——首拍预填充 dedup，后续批直接跳过，
                                        # 避免并发安装多个插件时每个插件被重复全量加载（主线程
                                        # 重载风暴）。
                                        if _is_duplicate(new_name, ""):
                                            logger.debug(
                                                f"[PluginHost] 插件 [{new_name}] __NEW__ 请求 10s 内重复，去重跳过"
                                            )
                                            continue
                                        logger.info(
                                            f"[PluginHost] 插件 [{new_name}] 检测到新增事件，"
                                            f"判定为全新安装，请求 __NEW__ 全组件加载..."
                                        )
                                        self._hot_reload_requested.emit(self._NEW_PLUGIN_SENTINEL, new_name)
                                        continue
                                    # 非全新安装：使用插件实际路径识别变更组件
                                    _identified = self._identify_components_from_changes_fallback(
                                        new_name, relevant_changes
                                    )
                                    if _identified:
                                        # 同批含 __manifest__ → 全量分支已覆盖，丢弃其余组件
                                        _identified = self._coalesce_manifest_dispatch(_identified, new_name)
                                        for _comp in _identified:
                                            if _is_duplicate(new_name, _comp):
                                                continue
                                            logger.info(
                                                f"[PluginHost] 插件 [{new_name}] ({_comp}) "
                                                f"rescan 后文件变更，请求主线程增量重载..."
                                            )
                                            self._hot_reload_requested.emit(new_name, _comp)
                                        continue
                                    # fallback 未识别到组件变更 → 空组件重载（跳过子系统）
                                    logger.debug(
                                        f"[PluginHost] 插件 [{new_name}] rescan 后 fallback 未识别到组件变更 "
                                        f"({len(relevant_changes)} 处)，按已知插件增量重载（跳过子系统）..."
                                    )
                                    logger.info(
                                        f"[PluginHost] 插件 [{new_name}] rescan 后已注册，改按已知插件增量重载..."
                                    )
                                    self._hot_reload_requested.emit(new_name, "")
                                    continue
                                # 发射新插件标记，走 _reload_new_plugin 增量路径
                                # 只扫描这一个插件目录，不触发全量 rescan。
                                # 10s 去重：未注册插件在批量落盘期间会跨多批 watch 事件反复
                                # 走到本分支，同一插件只触发一次 __NEW__ 全量加载。
                                if _is_duplicate(new_name, ""):
                                    logger.debug(
                                        f"[PluginHost] 插件 [{new_name}] __NEW__ 请求 10s 内重复，去重跳过"
                                    )
                                    continue
                                self._hot_reload_requested.emit(self._NEW_PLUGIN_SENTINEL, new_name)
                        else:
                            # 无法识别的新增文件变更（如编辑器临时文件、git 残留等）
                            # 跳过不处理，等下次事件重试。不触发全量重扫
                            logger.debug(f"[PluginHost] 文件变更无法识别所属插件，跳过: {relevant_changes[0][1]}")
            except Exception as e:
                logger.error(f"[PluginHost] watchfiles 监听异常退出: {e}")

        import threading as _threading

        t = _threading.Thread(target=_watch_loop, daemon=True, name="plugin-watcher")
        self._plugin_watcher_thread = t
        t.start()

    def _watcher_suppressed(self) -> bool:
        """watcher 当前是否处于抑制窗口（引用计数 + 截止时间戳 + 启动基线期任一命中）"""
        return (
            self._watcher_suppress_refs > 0
            or time.time() < self._suppress_watcher_until
            or time.time() < self._watcher_baseline_until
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
        if self._emit_precise_known_changes(pending_changes, prefixes):
            return True
        prefixes = self._build_plugin_path_index()
        if prefixes_ref is not None:
            prefixes_ref[0] = prefixes
        if self._emit_precise_known_changes(pending_changes, prefixes):
            return True
        for new_name in sorted(self._identify_new_plugin_names(pending_changes)):
            from app.plugins.managers.plugin_manager import PluginManager

            if PluginManager.get_instance().has_plugin(new_name):
                continue
            self._hot_reload_requested.emit(self._NEW_PLUGIN_SENTINEL, new_name)
        return True

    def _identify_new_plugin_names(self, changes) -> set[str]:
        """Find newly written plugin manifests in a suppressed batch."""
        import json

        names: set[str] = set()
        from app.plugins.managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        watch_roots = []
        if getattr(pm, "_SYSTEM_PLUGIN_DIR", None) is not None:
            watch_roots.append(Path(pm._SYSTEM_PLUGIN_DIR))
        if getattr(pm, "_app_data_dir", None) is not None:
            watch_roots.append(Path(pm._app_data_dir) / pm._USER_PLUGIN_DIR_NAME)
        for _, change_path in changes:
            path = Path(change_path)
            for parent in (path, *path.parents):
                manifest = parent / ".drifox-plugin" / "plugin.json"
                if not manifest.exists():
                    manifest = parent / ".claude-plugin" / "plugin.json"
                if not manifest.exists():
                    continue
                try:
                    name = json.loads(manifest.read_text(encoding="utf-8")).get("name", parent.name)
                except (OSError, ValueError):
                    name = parent.name
                if any(self._normalize_watch_path(parent).startswith(self._normalize_watch_path(root) + "/") for root in watch_roots):
                    names.add(name)
                break
        return names

    def finish_watcher_baseline(self) -> None:
        """启动装载完成，提前收口 watcher 基线期（留 2s 缓冲后恢复即时热更新）。

        由 main_widget 在 UI 插件全部装载完成后调用；窗口内累积的变更
        由 _watch_loop 既有逻辑合并为一次兑底重载，不丢变更。
        """
        now = time.time()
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
                应用退出路径传 False：daemon 线程随进程死亡，主线程干等只是白掉帧。
        """
        self._plugin_watcher_refcount = max(0, self._plugin_watcher_refcount - 1)
        if self._plugin_watcher_refcount > 0:
            return
        stop = self._plugin_watcher_stop
        if stop is not None:
            stop.set()
        t = self._plugin_watcher_thread
        if wait and t is not None and t.is_alive():
            try:
                t.join(timeout=2.0)
            except Exception:
                pass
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
            if not any(
                ct == 3 and PluginHostService._normalize_watch_path(cp) == normalized_path
                for ct, cp in relevant_changes
            ):
                continue
            # prefix 为小写路径；Windows 文件系统大小写不敏感，isdir 可直接核实
            if os.path.isdir(path):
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
        from app.plugins.managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        prefixes = {}
        for plugin in pm.list_plugins():
            path = self._normalize_watch_path(plugin.path)
            prefixes[path] = plugin.name
        return prefixes

    @staticmethod
    def _normalize_watch_path(path: Any) -> str:
        """Normalize watchfiles paths before plugin-prefix comparisons.

        相对路径必须绝对化：开发环境 get_app_data_dir() 返回 Path(".drifox")，
        PluginInfo.path 因此是相对的（.drifox/plugins/<name>），而 watcher 侧
        watch_paths 用 resolve() 注册，watchfiles 吐出的 change_path 是绝对路径。
        只做斜杠/大小写归一，两侧前缀永不相等——用户插件变更被 _identify_plugin
        判为「不属于任何已知插件」，再被 _try_identify_new_plugins 判为「不在
        plugin.path 子树下」丢弃，热重载静默失效（系统插件因 _SYSTEM_PLUGIN_DIR
        本就是绝对路径而不受影响）。
        """
        if path is None:
            return ""
        raw = str(path)
        if not raw.strip():
            return ""
        p = Path(raw)
        if not p.is_absolute():
            p = p.resolve()
        return str(p).replace("\\", "/").rstrip("/").lower()

    def _identify_plugin_from_changes(self, changes: list, plugin_prefixes: Dict[str, str]) -> Optional[str]:
        """从变更文件路径识别所属插件名称

        Args:
            changes: [(Change, path_str), ...]
            plugin_prefixes: 插件根路径 → 插件名 映射

        Returns:
            - 插件名: 单一插件变更，可增量重载
            - "__ALL__": 跨插件变更，需要全量重载
            - None: 无法识别（不属于任何已知插件），跳过
        """
        # 按路径长度降序排列（优先精确匹配）
        sorted_prefixes = sorted(plugin_prefixes.keys(), key=len, reverse=True)

        found = set()
        for _, change_path in changes:
            cp = self._normalize_watch_path(change_path)
            for prefix in sorted_prefixes:
                prefix = self._normalize_watch_path(prefix)
                # 精确匹配目录本身 或 匹配目录内文件
                if cp == prefix or cp.startswith(prefix + "/"):
                    found.add(plugin_prefixes[prefix])
                    break

        if not found:
            return None

        if len(found) == 1:
            return next(iter(found))

        # 跨插件变更，需要全量重载
        logger.debug(f"[PluginHost] 跨插件变更: {found}，触发全量重载")
        return "__ALL__"

    def _identify_all_affected_plugins(self, changes: list, plugin_prefixes: Dict[str, str]) -> set:
        """从变更文件路径识别所有涉及的插件名集合

        与 _identify_plugin_from_changes 共享路径匹配逻辑，但返回完整集合
        而非在跨插件时返回 __ALL__。用于 watch_loop 在跨插件变更时
        逐个插件增量重载。

        Args:
            changes: [(Change, path_str), ...]
            plugin_prefixes: 插件路径 → 插件名 映射

        Returns:
            set[str]: 受影响的所有插件名集合
        """
        sorted_prefixes = sorted(plugin_prefixes.keys(), key=len, reverse=True)
        found: set = set()
        for _, change_path in changes:
            cp = self._normalize_watch_path(change_path)
            for prefix in sorted_prefixes:
                prefix = self._normalize_watch_path(prefix)
                if cp == prefix or cp.startswith(prefix + "/"):
                    found.add(plugin_prefixes[prefix])
                    break
        return found

    def _identify_component_from_changes(self, changes: list, plugin_prefixes: Dict[str, str], plugin_name: str) -> str:
        """从变更文件路径识别所属组件子目录

        Args:
            changes: [(Change, path_str), ...]
            plugin_prefixes: 插件路径 → 插件名 映射
            plugin_name: 已识别出的插件名

        Returns:
            "agents" | "hooks" | "commands" | "themes" | "skills" | "mcp" | "lsp" | "ui"
            | "" (根目录/无法确定)

        注意：watchfiles 的 2 秒防抖会把同一批变更聚合。一次 batch 中可能同时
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
        """从变更文件路径识别所有涉及的组件子目录（多组件批处理）

        一次 watchfiles batch 中可能同时修改多个组件目录下的文件。
        原 _identify_component_from_changes 只返回第一个组件，导致多组件
        同时变更时只有一个被处理，其他被静默忽略，UI 不刷新。
        本方法返回所有涉及的组件，让 watch_loop 拆分多次 emit。

        Args:
            changes: [(Change, path_str), ...]
            plugin_prefixes: 插件路径 → 插件名 映射
            plugin_name: 已识别出的插件名

        Returns:
            set[str]: 涉及的所有组件名；空 set 表示根目录/无法识别
        """
        # 找到该插件的路径前缀
        plugin_path = None
        for path, name in plugin_prefixes.items():
            if name == plugin_name:
                plugin_path = path
                break
        if not plugin_path:
            return set()

        from app.plugins.kernel import KNOWN_COMPONENTS, ROOT_FILE_COMPONENTS
        from app.plugins.managers.plugin_manager import PluginManager

        components: set = set()
        pm = PluginManager.get_instance()
        plugin = pm.get_plugin(plugin_name) if hasattr(pm, "get_plugin") else None
        plugin_root = Path(plugin.path) if plugin is not None else Path(plugin_path)
        for _, change_path in changes:
            cp = self._normalize_watch_path(change_path)
            normalized_plugin_path = self._normalize_watch_path(plugin_path)
            if cp == normalized_plugin_path:
                continue  # 插件根目录本身变更，留给后续逻辑判断
            if cp.startswith(normalized_plugin_path + "/"):
                rel = cp[len(normalized_plugin_path) + 1 :]
                first_seg = rel.split("/")[0]
                if first_seg in KNOWN_COMPONENTS:
                    if first_seg == "tools":
                        from app.plugins.managers.plugin_manager import _has_tool_register

                        if not _has_tool_register(plugin_root / "tools"):
                            continue
                    components.add(first_seg)
                    continue
                # 根目录的关键文件（如 .mcp.json）映射到对应组件
                if first_seg in ROOT_FILE_COMPONENTS:
                    components.add(ROOT_FILE_COMPONENTS[first_seg])
        return components

    def _identify_components_from_changes_fallback(self, plugin_name: str, changes: list) -> list:
        """从变更文件路径识别涉及的组件（使用插件实际路径，不依赖路径索引）

        当路径索引过期（新安装/更新插件后索引尚未重建）时，
        _identify_all_components_from_changes 无法找到插件路径，
        导致返回空 set，最终空组件 emit 使 _reload_single_plugin 跳过所有重载。
        本方法直接从 pm.get_plugin() 获取插件实际路径，绕过过期索引。

        Args:
            plugin_name: 已识别出的插件名
            changes: [(Change, path_str), ...]

        Returns:
            list[str]: 按优先级排序的组件名列表；空列表表示无组件变更
        """
        from app.plugins.managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        plugin = pm.get_plugin(plugin_name)
        if not plugin:
            return []

        plugin_path = self._normalize_watch_path(plugin.path)
        from app.plugins.kernel import KNOWN_COMPONENTS, ROOT_FILE_COMPONENTS

        components: set = set()
        for _, change_path in changes:
            cp = self._normalize_watch_path(change_path)
            if cp == plugin_path:
                continue
            if cp.startswith(plugin_path + "/"):
                rel = cp[len(plugin_path) + 1 :]
                first_seg = rel.split("/")[0]
                if first_seg in KNOWN_COMPONENTS:
                    if first_seg == "tools":
                        from app.plugins.managers.plugin_manager import _has_tool_register

                        if not _has_tool_register(Path(plugin.path) / "tools"):
                            continue
                    components.add(first_seg)
                    continue
                if first_seg in ROOT_FILE_COMPONENTS:
                    components.add(ROOT_FILE_COMPONENTS[first_seg])

        if not components:
            return []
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
        """Emit per-plugin requests for a batch whose paths are already known."""
        identified = self._identify_plugin_from_changes(changes, prefixes)
        if identified == "__ALL__":
            names = self._identify_all_affected_plugins(changes, prefixes)
        elif identified:
            names = {identified}
        else:
            return False
        for name in sorted(names):
            components = self._identify_all_components_from_changes(changes, prefixes, name)
            if components:
                components = self._coalesce_manifest_dispatch(components, name)
                for component in sorted(components, key=lambda c: self._COMPONENT_ORDER.get(c, 99)):
                    if not self._is_watcher_duplicate(name, component):
                        self._hot_reload_requested.emit(name, component)
            elif self._confirm_plugin_root_deleted(name, prefixes, changes):
                self._hot_reload_requested.emit(name, "")
        return True

    def _is_watcher_duplicate(self, plugin_name: str, component: str) -> bool:
        """Check and stamp a watcher request in a thread-safe way."""
        cache = self.__dict__.get("_watcher_dedup_cache")
        lock = self.__dict__.get("_watcher_dedup_lock")
        if cache is None:
            return False
        now = time.time()
        key = (plugin_name, component)
        if lock is None:
            previous = cache.get(key, 0.0)
            if now - previous < 10.0:
                return True
            cache[key] = now
            return False
        with lock:
            previous = cache.get(key, 0.0)
            if now - previous < 10.0:
                return True
            cache[key] = now
        return False

    def _on_hot_reload_requested(self, plugin_name: str, component: str):
        """主线程中执行的插件热更新

        单次请求同步执行（保持原有增量语义与单元测试同步断言）；300ms 内的
        重复 / 风暴请求走去抖合并：首次立即执行，窗口内的后续请求不再逐个触发
        主线程重载（reload_agents / reload_all_commands ~2500ms），改为计划一次
        合并的 reload_plugin_subsystems，避免“文件多”的插件在批量写入 / clone 时
        每批都重载阻塞 UI。

        Args:
            plugin_name: 插件名
                - "" (空) → 全量重载（走 reload_plugin_subsystems）
                - _NEW_PLUGIN_SENTINEL → 新增插件（component 参数存储插件名）
                - 其他 → 已知插件的增量重载（component 为具体组件名或 "" 表示根目录变更）
            component: 组件名（"" 表示该插件的全部组件，否则为 agents/hooks/commands/themes/skills/mcp/lsp）
        """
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
            from app.plugins.managers.plugin_manager import PluginManager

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
        self.plugin_changed.emit(annotated)

    def _infer_plugin_changed_action(self, plugin_name: str) -> str:
        """按 plugin_name 推断 PluginChanged 的 action 语义"""
        if plugin_name == self._NEW_PLUGIN_SENTINEL:
            return "installed"
        if plugin_name:
            try:
                from app.plugins.managers.plugin_manager import PluginManager

                if not PluginManager.get_instance().has_plugin(plugin_name):
                    return "uninstalled"
            except Exception:
                pass
        return "updated"

    def _trigger_plugin_changed_hook(self, result: dict, plugin_name: str, action: Optional[str]) -> None:
        """触发 PluginChanged hook 并广播到全部活跃 backend（多标签页统一出口）

        主线程同步触发（prompt hook 注入顺序）；diff 由
        hook_manager.trigger_plugin_changed_hook 统一计算（模块级基线，
        与 mcp/启停触发点共享）。

        ★ 多标签页修复：此前只在宿主 backend 上触发，其余标签页的
        _hook_message_queue 收不到注入（plugin_changed UI 刷新信号已广播，
        但 hook 输出未广播）。现对宿主 + 全部活跃 backend 各自触发一次
        trigger_event——_hooks 注册表类级共享（任一实例等效），但
        on_hook_finished 闭包与 _hook_message_queue 是实例级的，必须用每个
        backend 自己的 hook_manager 实例触发，输出才进各自队列。
        ★ diff 在宿主上只算一次，广播时携带已算好的 diff/sub_actions——
        模块级快照基线首次消费后第二次 _compute_plugin_snapshot_diff()
        返回 None，逐个重算会导致非宿主 backend 拿不到 diff。

        context 经 stdin JSON 传给 command hook，字段：
        - action: installed/updated/uninstalled/enabled/disabled
        - plugin_name: 变更插件名（sentinel 解析后置空）
        - components: 各组件重载结果（agents 数量/其余布尔）
        - diff: 工具与 MCP 服务器增减明细（tools_added/tools_removed/mcp_added/mcp_removed）
        """
        from app.core.conversation.backend import ChatBackend

        instances = [
            b
            for b in list(ChatBackend._active_instances)
            if getattr(b, "_ui_valid", True) and b._hook_manager is not None
        ]
        if not instances or "PluginChanged" not in instances[0]._hook_manager._hooks:
            # 无注册 hook 仍刷新基线（懒导入失败静默，不影响主流程）
            try:
                from app.core.hooks.hook_manager import _compute_plugin_snapshot_diff

                _compute_plugin_snapshot_diff()
            except Exception:
                pass
            return
        if action is None:
            action = self._infer_plugin_changed_action(plugin_name)
        name = plugin_name if plugin_name != self._NEW_PLUGIN_SENTINEL else ""
        context: Dict[str, Any] = {
            "action": action,
            "plugin_name": name,
            "components": {k: v for k, v in result.items() if not k.startswith("_")},
        }
        try:
            from app.core.hooks.hook_manager import _compute_plugin_snapshot_diff, _sub_actions_from_diff

            diff = _compute_plugin_snapshot_diff()
        except Exception:
            diff = None
        if diff:
            context["diff"] = diff
            context["sub_actions"] = _sub_actions_from_diff(diff)
            # 工具快照不因插件工具增删改而换代：tools 定义会话内冻结（prompt 缓存保护），
            # 新增工具经 PluginChanged hook 注入 schema + tool_execute 中转调用，
            # 移除工具调用时由 ToolExecutor 返 Unknown tool。
        # 广播：全部活跃 backend 的 hook_manager 各自触发（hook 输出进各自队列）。
        # 服务自身的 _host_hook_manager 仅作 AgentManager 重载时的注册目标
        # （_hooks 类级共享，注册即全局可见），无对话队列、不作为触发目标。
        targets = [
            _b._hook_manager
            for _b in list(ChatBackend._active_instances)
            if getattr(_b, "_ui_valid", True) and _b._hook_manager is not None
        ]
        for _hm in targets:
            try:
                _hm.trigger_event("PluginChanged", dict(context))
            except RuntimeError:
                pass  # 窗口关闭竞态：backend 已 deleteLater 但未 cleanup

    def _schedule_debounced_reload(self, plugin_name: str = "", component: str = ""):
        """风暴期合并重载：300ms 后执行一次合并重载（仅触发一次）

        修 #2 timer：改用 QTimer.singleShot 静态方法，不持有 QTimer 实例
        （PyQt5 下即便 stop+deleteLater 仍残留 +1 QTimer，singleShot 零实例）。
        用 _reload_pending 守卫保留"风暴期合并"语义：多次调用只在首个 300ms 后触发一次。

        精准请求保真（2026-11-01）：窗口内被合并的 (plugin_name, component)
        攒入 _pending_reload_targets，到期逐个精准重载。原实现丢弃组件信息、
        一律全量 reload_plugin_subsystems，而其 rescan 门禁（added/removed/changed）
        对系统插件内部文件变更恒空 → agents/hooks/commands 等修改被静默跳过、
        永不生效（实测：改 system-agents/agents/leader.md 热重载无效）。
        """
        targets = getattr(self, "_pending_reload_targets", None)
        if targets is None:
            targets = self._pending_reload_targets = set()
        targets.add((plugin_name, component))
        if getattr(self, "_reload_pending", False):
            return
        self._reload_pending = True
        QTimer.singleShot(300, self._do_debounced_reload)

    def _do_debounced_reload(self):
        """去抖到期：合并执行一次重载

        精准目标（带插件名）逐个 _do_single_reload（幂等，内部自做 rescan_plugin）
        后合并广播；含空名目标（"", ""，全量语义）或无目标时回退全量
        reload_plugin_subsystems（已内部对 added/changed/removed 增量处理）。
        """
        self._reload_pending = False
        self._last_reload_at = time.time()
        targets = getattr(self, "_pending_reload_targets", set())
        self._pending_reload_targets = set()
        try:
            # 精准目标与全量目标共存时，精准目标不能被丢弃。按插件聚合结果，
            # 这样同一插件的一批组件只广播一次，同时保留每个插件的归属。
            global_full = ("", "") in targets
            precise = sorted(t for t in targets if t != ("", ""))
            results_by_plugin: dict[str, dict] = {}
            for plugin_name, component in precise:
                sub = self._do_single_reload(plugin_name, component)
                current = results_by_plugin.get(plugin_name)
                if current is None:
                    results_by_plugin[plugin_name] = dict(sub)
                else:
                    self._merge_reload_result(current, sub, tuple(sub.keys()))
            if global_full or not targets:
                full = self.reload_plugin_subsystems()
                self.emit_plugin_changed(full)
            for plugin_name, result in results_by_plugin.items():
                self._emit_targeted_plugin_changed(result, plugin_name)
        except Exception as e:
            logger.error(f"[PluginHost] 插件热更新失败: {e}")
        finally:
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

    def _do_single_reload(self, plugin_name: str, component: str) -> dict:
        """执行单条增量重载（不含 emit / 广播 / 索引重建，由 _flush_reload_intents 统一处理）"""
        t0 = time.perf_counter()
        try:
            if plugin_name == self._NEW_PLUGIN_SENTINEL:
                # 新增插件：只扫描这一个插件目录，增量加载其组件。
                # 不再"已注册则降级为空组件跳过"——watch 线程可能在 emit 前
                # 对全新安装的插件做过 rescan 注册（组件尚未加载），此时
                # 降级为空组件（""）会全 False 跳过，导致重装后的插件组件
                # 永不生效。_reload_new_plugin 对已注册插件幂等（组件错重载，
                # UI/LSP 先卸载后加载），可直接复用。
                return self._reload_new_plugin(component)
            elif plugin_name:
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
        if prefixes_ref is not None:
            prefixes_ref[0] = self._build_plugin_path_index()

    def _reload_new_plugin(self, plugin_name: str) -> dict:
        """增量加载新增插件的所有组件，不重启已有子系统

        与 _reload_single_plugin 的区别：
        - 由 _watch_loop 检测到全新插件时调用（emit "__NEW__"）
        - 只扫描这一个插件目录（避免全量 rescan）
        - 只注册/启动该插件新增的 LSP 服务器（不碰已有的）
        - 不触发全量 rescan 也就不触发全量 reload_plugin_subsystems

        Args:
            plugin_name: 新增插件名

        Returns:
            dict: 各组件重载结果；key 集合基于 kernel.KNOWN_COMPONENTS 动态生成，
            agents → int（数量），其余 → bool。新增组件类型时无需改此处。
        """
        from app.plugins.kernel import KNOWN_COMPONENTS as _KC

        # result 基于 KNOWN_COMPONENTS 动态生成：新增组件类型零改动（Task 7）
        result: dict = {k: (0 if k == "agents" else False) for k in _KC}

        try:
            from app.plugins.managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            if not pm.is_initialized():
                logger.warning("[PluginHost] PluginManager not initialized, cannot reload")
                return result

            # 1. 只重新扫描这一个插件目录（不走全量 rescan）
            # 重装快照：「先删后装」/「装同名前先有旧版」时，旧注册必须先清。
            _legacy = pm.get_plugin(plugin_name)
            legacy_components = (
                dict(_legacy.components)
                if _legacy is not None and isinstance(getattr(_legacy, "components", None), dict)
                else {}
            )
            legacy_manifest = (
                dict(_legacy.manifest)
                if _legacy is not None and isinstance(getattr(_legacy, "manifest", None), dict)
                else None
            )
            pm.rescan_plugin(plugin_name)

            plugin = pm.get_plugin(plugin_name)
            if not plugin:
                logger.warning(f"[PluginHost] New plugin '{plugin_name}' not found after scan")
                return result

            # P1/P2：版本/平台门禁闸口——被拦截的插件不进任何组件分派
            if not self._load_gate(plugin):
                # 主题是纯文件数据（YAML + 资源），不执行插件代码，ThemeManager 的
                # 目录直扫本就不过门禁。此处直接 return 会让 themes reloader 不跑 →
                # UI 收不到 on_reload → 装纯主题插件时主题列表不刷新（要等下一次
                # 别的插件热重载才突然出现）。故拦截后仍补一次主题源刷新。
                if self._refresh_gated_plugin_theme_sources(plugin):
                    result["themes"] = True
                return result

            comps = plugin.components
            # 重装清理（同名插件此前已注册）：按「插件已删除」语义把旧注册清干净再加载。
            # 不清理则 hooks/agents/commands/lsp 沿用旧注册（旧模块闭包），
            # 重装后仍能被旧代码执行，且新代码的 hooks 可能被去重跳过。
            if legacy_components:
                from app.plugins.loaders.runtime_component_loader import _LOADER_SPECS

                # 仍存在的运行时组件自行事务替换；预先卸载会丢掉失败时可用的旧版。
                legacy_components = {
                    key: present for key, present in legacy_components.items()
                    if key not in _LOADER_SPECS or not comps.get(key)
                }
                _scratch = {k: (0 if k == "agents" else False) for k in _KC}
                if any(legacy_components.values()):
                    self._cleanup_removed_plugin_components(
                        plugin_name, legacy_components, _scratch, tuple(_KC), manifest=legacy_manifest
                    )
                logger.info(f"[PluginHost] 新插件「{plugin_name}」存在旧注册，已先执行完整卸载")
            logger.info(f"[PluginHost] 检测到新插件「{plugin_name}」，执行增量加载")

            # 2. 智能体 + hooks
            if comps.get("agents") and self._agent_manager:
                result["agents"] = self._agent_manager.reload_plugin_agents(plugin_name)
                result["hooks"] = True  # agents 组件包含 hooks 重载
                try:
                    from app.core.commands.builtin_commands import reload_agent_commands

                    reload_agent_commands()
                    result["commands"] = True
                except (ImportError, Exception) as e:
                    logger.error(f"[PluginHost] Failed to reload commands after agent change: {e}")

            if comps.get("hooks") and not comps.get("agents") and self._agent_manager:
                self._agent_manager.reload_plugin_hooks(plugin_name)
                result["hooks"] = True

            # 3. 命令
            if comps.get("commands") and not result["commands"]:
                try:
                    # #25 问题 3：新装插件高频路径改按 source 精准重载，
                    # 不再全表重建 + 全窗口快捷键重建（~2500ms 级）
                    from app.core.commands.builtin_commands import reload_plugin_commands

                    reload_plugin_commands(plugin_name)
                    result["commands"] = True
                except (ImportError, Exception) as e:
                    logger.error(f"[PluginHost] Failed to reload commands: {e}")

            # 4. 主题
            if comps.get("themes"):
                try:
                    from app.utils.config import update_theme_options
                    from app.utils.theme_manager import theme_manager

                    theme_manager.reload()
                    update_theme_options()
                    result["themes"] = True
                except (ImportError, Exception) as e:
                    logger.error(f"[PluginHost] Failed to reload themes: {e}")

            # 5. 技能 / MCP：懒加载，只需标记
            if comps.get("skills"):
                from app.utils.utils import invalidate_skills_cache

                invalidate_skills_cache()
            result["skills"] = bool(comps.get("skills"))
            result["mcp"] = bool(comps.get("mcp"))

            # 6. LSP：先移除旧服务再注册新服务（幂等，避免对已注册插件重复加载）
            if comps.get("lsp"):
                try:
                    from app.core.lsp.lsp_manager import get_lsp_manager

                    lsp_mgr = get_lsp_manager()
                    # 先移除该插件已有的 LSP 服务器（若此前已加载），再注册新配置
                    lsp_mgr.remove_plugin_servers(plugin_name)
                    lsp_config = pm.get_plugin_lsp_config(plugin_name)
                    if lsp_config:
                        count = lsp_mgr.add_plugin_servers(
                            plugin_name,
                            lsp_config["config"],
                            source_path=lsp_config.get("source", "") or "",
                        )
                        result["lsp"] = count > 0
                    logger.info(f"[PluginHost] Plugin '{plugin_name}' LSP 增量加载完成")
                except Exception as e:
                    logger.error(f"[PluginHost] Plugin '{plugin_name}' LSP 增量加载失败: {e}")

            # 7. UI 组件：增量加载，不重复加载已存在的插件
            if comps.get("ui"):
                try:
                    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

                    result["ui"] = UIPluginRegistry.get_instance().ensure_plugin_loaded(plugin_name, plugin.path)
                except Exception as e:
                    logger.error(f"[PluginHost] Plugin '{plugin_name}' UI 加载失败: {e}")

            # 8. 其余组件：与 builtin_reloaders 同构的 kernel 分派
            # 走内核注册表而非硬编码 if，保持单源真理（新增组件类型零改动）。
            # 遍历 COMPONENT_ORDER（排除上方 1-7 已手工处理的组件），覆盖
            # tools/providers/team_templates/model_adapters/loop_policies/
            # storages/serializers/gateways 全部 registry 分派组件——
            # 历史 bug：此处曾硬编码 3 项漏掉 gateways，卸载重装（__NEW__ 路径）
            # 后 gateway 平台 def 不注册/adapter 不建/连接不启 → 机器人无响应。
            from app.plugins.builtin_reloaders import bind_runtime, register_builtin_reloaders
            from app.plugins.kernel import COMPONENT_ORDER, ReloadContext, get_reloader_registry

            bind_runtime(self._agent_manager)
            registry = get_reloader_registry()
            register_builtin_reloaders(registry)  # 幂等
            _MANUAL_STEPS = {"agents", "hooks", "commands", "themes", "skills", "mcp", "lsp", "ui"}
            for comp in COMPONENT_ORDER:
                if comp in _MANUAL_STEPS or not comps.get(comp):
                    continue
                reloaded = registry.reload(
                    ReloadContext(
                        plugin_name=plugin_name,
                        plugin=plugin,
                        component=comp,
                        is_new_plugin=True,
                    )
                )
                result[comp] = reloaded if reloaded is not None else False

            logger.info(
                f"[PluginHost] 新插件增量加载「{plugin_name}」完成: "
                f"agents={result['agents']}, commands={result['commands']}, "
                f"themes={result['themes']}, skills={result['skills']}, "
                f"mcp={result['mcp']}, lsp={result['lsp']}, ui={result['ui']}, "
                f"tools={result['tools']}, providers={result['providers']}, "
                f"team_templates={result['team_templates']}"
            )
        except Exception as e:
            logger.error(f"[PluginHost] Failed to reload new plugin '{plugin_name}': {e}")

        return result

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
            from app.utils.config import update_theme_options
            from app.utils.theme_manager import theme_manager

            theme_manager.reload()
            update_theme_options()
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
        import gc
        import importlib
        import sys as _sys

        root = None
        if plugin_dir:
            try:
                from pathlib import Path

                root = Path(plugin_dir).resolve()
            except Exception:  # noqa: BLE001 —— 路径异常退化为旧行为
                root = None

        def _owned(module) -> bool:
            if root is None:
                return True
            file = getattr(module, "__file__", None)
            if not file:
                return False
            try:
                from pathlib import Path

                return Path(file).resolve().is_relative_to(root)
            except (OSError, ValueError):
                return False

        removed: list = []
        for pref in prefixes:
            pref = str(pref)
            if not pref:
                continue
            hit = [
                m
                for m in list(_sys.modules.keys())
                if (m == pref or m.startswith(pref)) and _owned(_sys.modules.get(m))
            ]
            for m in hit:
                _sys.modules.pop(m, None)
            removed.extend(hit)
        if removed:
            importlib.invalidate_caches()
            gc.collect()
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
        return list(dict.fromkeys(list(declared_prefixes or []) + auto))

    @staticmethod
    def _release_plugin_host_resources(plugin_name: str) -> None:
        """回收插件在宿主级单例里留下的资源（删除/禁用路径共用，全部幂等）。

        与组件 reloader 的分工：reloader 管「某一组件类型的注册表」；本方法管
        「不属于任何组件、但以插件名记账」的宿主资源——后台子进程台账、贡献注册表
        （技能源/命令/智能体闭包）、能力池订阅、UI 事件总线订阅。

        漏掉任一项的后果都不是「少清一点」：插件代码已从磁盘删除，却仍被
        宿主单例引用，甚至继续被调用执行。历史上四项分散在 disable_plugin 与
        UI unload 里，走「删目录 / 市场卸载」的插件全部漏过。
        """
        if not plugin_name:
            return
        # 1) 后台子进程：可执行文件可能就在被删目录里，不回收即孤儿进程。
        # kill_plugin 内部 proc.wait(timeout=5) 等进程退出——删除插件发生在主线程
        # （watchfiles 链路），同步跑最长卡 UI 5s，必须丢后台线程。
        try:
            from app.plugins.capabilities.process_registry import ProcessRegistry

            def _kill_processes() -> None:
                try:
                    killed = ProcessRegistry.get_instance().kill_plugin(plugin_name)
                    if killed:
                        logger.info(f"[PluginHost] 已回收插件 '{plugin_name}' 后台进程 {killed} 个")
                except Exception as e:
                    logger.warning(f"[PluginHost] 回收插件后台进程失败 ({plugin_name}): {e}")

            if threading.current_thread() is threading.main_thread():
                threading.Thread(
                    target=_kill_processes, name=f"plugin-proc-kill-{plugin_name}", daemon=True
                ).start()
            else:
                _kill_processes()
        except Exception as e:
            logger.warning(f"[PluginHost] 回收插件后台进程失败 ({plugin_name}): {e}")
        # 2) 贡献注册表：技能源/命令/智能体都是插件模块里的闭包
        try:
            from app.plugins.registries.contribution_registry import ContributionRegistry

            ContributionRegistry.get_instance().unregister_source(plugin_name)
        except Exception as e:
            logger.warning(f"[PluginHost] 注销插件贡献失败 ({plugin_name}): {e}")
        # 3) 能力池订阅（事件/流订阅闭包）
        try:
            from app.plugins.capabilities.registry import CapabilityRegistry

            CapabilityRegistry.get_instance().release_plugin(plugin_name)
        except Exception as e:
            logger.warning(f"[PluginHost] 释放插件能力订阅失败 ({plugin_name}): {e}")
        # 4) UI 事件总线订阅
        try:
            from app.core.infra.ui_event_bus import UIEventBus

            UIEventBus.get_instance().unsubscribe_plugin(plugin_name)
        except Exception as e:
            logger.warning(f"[PluginHost] 退订插件事件失败 ({plugin_name}): {e}")
        # 5) 窗口级服务槽：以前只有插件自己在 unload_ui 里清，宿主不兜底，
        #    删除/禁用后 WindowServiceRegistry 仍指向已删插件的实例（按窗口取用会拿到幽灵对象）
        try:
            from app.plugins.registries.window_services import get_window_services

            drained = get_window_services().unregister_plugin(plugin_name)
            if drained:
                logger.info(f"[PluginHost] 已摘除插件 '{plugin_name}' 窗口服务 {len(drained)} 个")
        except Exception as e:
            logger.warning(f"[PluginHost] 摘除插件窗口服务失败 ({plugin_name}): {e}")
        # 6) 子代理执行器：外部执行器（ACP 等）由插件注册，卸载后必须摘掉，
        #    否则残留工厂会被已删插件的类继续调用（幽灵执行器）。
        try:
            from app.plugins.registries.subagent_executor_registry import SubAgentExecutorRegistry

            n = SubAgentExecutorRegistry.get_instance().unregister_plugin(plugin_name)
            if n:
                logger.info(f"[PluginHost] 已摘除插件 '{plugin_name}' 子代理执行器 {n} 个")
        except Exception as e:
            logger.warning(f"[PluginHost] 摘除插件子代理执行器失败 ({plugin_name}): {e}")

    def _cleanup_removed_plugin_components(
        self,
        plugin_name: str,
        removed_components: dict,
        result: dict,
        result_keys: tuple,
        manifest: Optional[dict] = None,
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
        # 实例字典直查：QObject 未初始化桩（测试 / __new__ 构造）上 getattr 缺失属性
        # 会落到 C++ 描述符抛 RuntimeError，把整场清理打断。
        dedup_cache = self.__dict__.get("_watcher_dedup_cache")
        if dedup_cache is not None:
            from contextlib import nullcontext

            stale_keys: list = []
            with (self.__dict__.get("_watcher_dedup_lock") or nullcontext()):
                stale_keys = [k for k in list(dedup_cache.keys()) if k[0] == plugin_name]
                for k in stale_keys:
                    dedup_cache.pop(k, None)
            if stale_keys:
                logger.debug(f"[PluginHost] 插件 [{plugin_name}] 移除，清空 {len(stale_keys)} 个 watcher 去重键")

        from app.plugins.kernel import COMPONENT_ORDER, ReloadContext, get_reloader_registry

        # 快照缺失兜底：插件可能从未成功注册到 PluginManager（manifest 损坏、启动扫描
        # 遗漏），而 tools/providers/runtime 是独立扫目录注册的——此时 components 全空
        # 却确有注册项。清理动作全部按 source 幂等，宁可全跑也不能漏。
        if not any(removed_components.get(c) for c in COMPONENT_ORDER):
            logger.info(f"[PluginHost] 插件 [{plugin_name}] 组件快照为空，回退全组件清理")
            removed_components = {c: True for c in COMPONENT_ORDER}

        # 宿主级资源回收（子进程 / 贡献项 / 能力订阅 / 事件订阅）
        self._release_plugin_host_resources(plugin_name)

        # 声明式模块前缀清理：重载路径在 _reload_single_plugin 前置清过，删除路径
        # 此前没有清理点（rescan 后 manifest 已取不到声明，只能靠调用方传快照）。
        # 只清显式声明的前缀：_resolve_purge_prefixes 的「插件名同名包」是裸前缀匹配，
        # 删除路径上让它对任意插件名生效会误伤标准库同名模块（如插件名 time/json）。
        try:
            declared = list((manifest or {}).get("module_prefixes") or [])
            purged = self._purge_module_prefixes([str(p) for p in declared if p])
            if purged:
                logger.info(f"[PluginHost] 已清理插件 '{plugin_name}' 模块缓存 {len(purged)} 个: {purged[:5]}")
        except Exception as e:
            logger.warning(f"[PluginHost] 清理插件 '{plugin_name}' 模块缓存失败: {e}")

        # 表分派：遍历该插件原有组件 → registry.reload(plugin=None) 走清理语义
        # 遍历序按 COMPONENT_ORDER（tuple）— KNOWN_COMPONENTS 是 set 序不确定，
        # 漏遍历会跳过某组件的清理。agents 置首：先于 hooks/commands 处理以保留其联动标记语义。
        registry = get_reloader_registry()
        for comp in COMPONENT_ORDER:
            if not removed_components.get(comp):
                continue
            reloaded = registry.reload(
                ReloadContext(
                    plugin_name=plugin_name,
                    plugin=None,
                    component=comp,
                    is_new_plugin=False,
                )
            )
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
        from app.plugins.kernel import ReloadContext, get_reloader_registry
        from app.plugins.managers.plugin_manager import PluginManager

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
        registry = get_reloader_registry()
        reloaded = registry.reload(
            ReloadContext(plugin_name=plugin_name, plugin=None, component=component, is_new_plugin=False)
        )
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
        from app.plugins.managers.plugin_manager import PluginManager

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
                from app.core.commands.builtin_commands import set_agent_command_enabled

                set_agent_command_enabled(item_id, plugin_name, enabled)
            except Exception as e:
                logger.error(f"[PluginHost] agent 命令增删失败 {plugin_name}:{item_id}: {e}")
            return {component: ok}

        # 注册期过滤：重载该插件的这一类组件（内部会重新走一遍细项过滤）
        return self._reload_single_plugin(plugin_name, component)

    def _reload_single_plugin(
        self, plugin_name: str, component: str = "", previous_components: Optional[dict] = None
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
            previous_components: 调用方在外层 rescan 前拍下的组件快照（识别「已删组件」差集）；
                缺省用本函数 rescan 前的索引对象

        Returns:
            dict: 各组件重载结果；key 集合基于 kernel.KNOWN_COMPONENTS 动态生成，
            agents → int（数量），其余 → bool。新增组件类型时无需改此处。
        """
        from app.plugins.kernel import KNOWN_COMPONENTS as _KC

        # 表分派：原 8 分支 if 已在 builtin_reloaders（commit 0e141cd9）— 此处仅查注册表
        # result / result_keys 基于 KNOWN_COMPONENTS 动态生成：新增组件类型零改动（Task 7）
        result: dict = {k: (0 if k == "agents" else False) for k in _KC}
        result_keys = tuple(_KC)
        # 热重载性能定位：rescan（磁盘扫描/manifest 解析）与 purge（模块缓存清理）
        # 都跑在主线程，与组件分派一起构成后端耗时；异常路径也保留已采集值。
        _t_start = time.perf_counter()
        _t_rescan_done = _t_start
        _t_purge_done = _t_start

        try:
            from app.plugins.managers.plugin_manager import PluginManager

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

            pm.rescan_plugin(plugin_name)
            _t_rescan_done = time.perf_counter()

            # 1.5 通用模块缓存清理（热重载机制通用化）：插件可在 plugin.json 声明
            # "module_prefixes"（如 assistant_hub 手动 importlib 注册的 assistant_hub_core.*），
            # app 侧 sys.modules purge 只覆盖内置前缀（gateway/ui/tool 等），声明式前缀
            # 在 rescan（拿到最新 manifest）之后、组件分派之前统一清除，
            # 防旧模块对象滞留导致热更新代码不生效。
            plugin_rescanned = pm.get_plugin(plugin_name)
            if plugin_before and plugin_rescanned and getattr(plugin_before, "path", None) != getattr(plugin_rescanned, "path", None):
                component = "__manifest__"
            declared_prefixes = (getattr(plugin_rescanned, "manifest", None) or {}).get("module_prefixes") or []
            purge_prefixes = self._resolve_purge_prefixes(plugin_name, declared_prefixes)
            if purge_prefixes:
                purged = self._purge_module_prefixes(
                    purge_prefixes, getattr(plugin_rescanned, "path", None)
                )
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
                    plugin_name, removed_components, result, result_keys, manifest=removed_manifest
                )

            # P1/P2：版本/平台门禁闸口——被拦截的插件不进任何组件分派；
            # 清理路径已在上方处理完毕，本处只挡「插件对象存在但不该加载」情形。
            if not self._load_gate(plugin):
                # 同 _reload_new_plugin：主题是纯数据组件，拦截后仍须刷新主题源，
                # 否则列表停留在旧快照（详见上方同款注释）。
                if self._refresh_gated_plugin_theme_sources(plugin):
                    result["themes"] = True
                return result

            # 2-N. 组件分派：查 kernel reloader 注册表（原 8 分支 if 已迁 builtin_reloaders）
            # 注册 / 注入 runtime 句柄由 _do_deferred + reload_plugin_subsystems 集中完成
            # （builtin_reloaders._BUILTIN_REGISTERED 幂等保护，此处不重复）
            from app.plugins.kernel import ReloadContext, get_reloader_registry

            registry = get_reloader_registry()

            if component == "__manifest__":
                # manifest 变更 = 组件清单可能增删，必须全组件重载以重新探测差异
                # rescan 已在函数前置（pm.rescan_plugin(plugin_name)）保证 plugin.components 是最新
                # 遍历按 COMPONENT_ORDER：agents 先 → tools/providers/team_templates 后（保 hooks/commands 联动标记自然置位）
                from app.plugins.kernel import COMPONENT_ORDER

                for comp in COMPONENT_ORDER:
                    if not plugin.has_component(comp):
                        continue
                    reloaded = registry.reload(
                        ReloadContext(
                            plugin_name=plugin_name,
                            plugin=plugin,
                            component=comp,
                            is_new_plugin=False,
                        )
                    )
                    if comp in result_keys:
                        result[comp] = reloaded if reloaded is not None else False
                    # agents 联动标记保持旧行为
                    if comp == "agents":
                        result["hooks"] = True
                        result["commands"] = True
                # 「此前声明过、现在没有」= 组件被删（目录删除或 manifest 删掉声明）。
                # 只重载现存组件会让旧注册永久残留：典型如插件更新后移除 ui 组件，
                # 卡片/输入区按钮/设置卡仍在界面上，直到进程重启。
                # 这些卸载不进 result —— 它们是「删除」而非「重载」，窗口侧无需重建。
                for comp in COMPONENT_ORDER:
                    if not removed_components.get(comp) or plugin.has_component(comp):
                        continue
                    try:
                        purged = registry.reload(
                            ReloadContext(
                                plugin_name=plugin_name,
                                plugin=None,
                                component=comp,
                                is_new_plugin=False,
                            )
                        )
                        logger.info(
                            f"[PluginHost] Plugin [{plugin_name}] component '{comp}' 已从声明中移除，"
                            f"执行卸载清理: outcome={purged}"
                        )
                    except Exception as e:
                        logger.warning(
                            f"[PluginHost] Plugin [{plugin_name}] 清理已移除组件 '{comp}' 失败: {e}"
                        )
                logger.info(
                    f"[PluginHost] Plugin '{plugin_name}' manifest changed, reloaded all components: "
                    f"{ {k: result[k] for k in result_keys} }"
                )
            elif component:
                # 组件不在当前声明里 = 「刚被删掉」或「本就没有」。前者必须卸载：
                # 旧实现直接 skip，删掉 ui/ 目录或从 components 移除声明后，热重载
                # 会把「组件已删除」当成「无需重载」，旧注册永久留在注册表里。
                # 卸载路径对「本就没有」的组件是幂等空操作，不产生副作用。
                if plugin is not None and not plugin.has_component(component):
                    # 未在 kernel 登记的组件名不派发：那是脏数据/插件写错名字，
                    # reloader 不应被调用（保持未知组件静默跳过的安全边界）。
                    if component not in _KC:
                        logger.debug(
                            f"[PluginHost] Plugin '{plugin_name}' has unknown component '{component}', skip"
                        )
                    else:
                        purged = registry.reload(
                            ReloadContext(
                                plugin_name=plugin_name,
                                plugin=None,
                                component=component,
                                is_new_plugin=False,
                            )
                        )
                        if component in result_keys:
                            result[component] = purged if purged is not None else False
                        logger.info(
                            f"[PluginHost] Plugin [{plugin_name}] component '{component}' 不在声明中，"
                            f"执行卸载清理: outcome={purged}"
                        )
                else:
                    reloaded = registry.reload(
                        ReloadContext(
                            plugin_name=plugin_name,
                            plugin=plugin,
                            component=component,
                            is_new_plugin=False,
                        )
                    )
                    if component in result_keys:
                        result[component] = reloaded if reloaded is not None else False
                    # agents 联动标记保持旧行为：agents 变更 → hooks/commands 视为已处理
                    if component == "agents":
                        result["hooks"] = True
                        result["commands"] = True
                    logger.info(
                        f"[PluginHost] Plugin [{plugin_name}] reloaded via kernel: "
                        f"component={component}, outcome={reloaded} → {result}"
                    )
            else:
                # 🛡️ 根因修复（2026-08-23 bug fix）：component="" 原本仅在纯根文件变更
                # （README/LICENSE）时由 _watch_loop 传入。但 _identify_components_from_changes_fallback
                # 在路径索引过期（rescan 路径 vs plugin.path 不一致）时也会误传空字符串，
                # 导致有 ui 组件的插件（如 calendar / context-stats / project-dashboard）
                # 装/卸后 ui 组件不重载 → registry 里的 welcome tabs / 浮动卡片 残留陈旧快照
                # → 已打开标签页欢迎卡片消失、新建会话不出现。
                # 修复：component="" 且插件实际拥有 ui/tools 组件时，主动按组件重载，
                # 不再全跳过——否则 ui=False 路径走完后 _on_plugin_hot_reload
                # 完全不刷新已打开标签页（输入区插件按钮 / 欢迎卡片 / launcher 全不刷）。
                if plugin is None:
                    logger.debug(f"[PluginHost] Plugin [{plugin_name}] root change, plugin missing, skip")
                else:
                    _reloaded_any = False
                    for comp in ("ui", "tools"):
                        if not plugin.has_component(comp):
                            continue
                        try:
                            _r = registry.reload(
                                ReloadContext(
                                    plugin_name=plugin_name,
                                    plugin=plugin,
                                    component=comp,
                                    is_new_plugin=False,
                                )
                            )
                        except Exception as _re:
                            logger.warning(
                                f"[PluginHost] Plugin [{plugin_name}] root change, {comp} reload failed: {_re}"
                            )
                            continue
                        if comp in result_keys:
                            result[comp] = _r if _r is not None else False
                        if _r:
                            _reloaded_any = True
                            logger.info(
                                f"[PluginHost] Plugin [{plugin_name}] root change fallback "
                                f"reloaded component={comp} outcome={_r}"
                            )
                    if not _reloaded_any:
                        logger.debug(
                            f"[PluginHost] Plugin [{plugin_name}] root change, no ui/tools components to reload"
                        )

            logger.info(
                f"[PluginHost] Plugin [{plugin_name}] reloaded: "
                f"agents={result['agents']}, commands={result['commands']}, "
                f"themes={result['themes']}, skills={result['skills']}, "
                f"mcp={result['mcp']}, lsp={result.get('lsp', False)}, "
                f"ui={result.get('ui', False)}, tools={result.get('tools', False)}, "
                f"providers={result.get('providers', False)}, "
                f"team_templates={result.get('team_templates', False)}"
            )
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
            logger.error(f"[PluginHost] Failed to reload plugin '{plugin_name}': {e}")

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
            self._stamp_watcher_dedup_for(plugin_name, result)
        return result

    def _stamp_watcher_dedup_for(self, plugin_name: str, result: dict) -> None:
        """把本次已成功重载的组件写入 watcher 10s 去重缓存。

        安装/更新完成后的 targeted 重载会重建前缀索引，但本批文件事件中属于该
        插件组件目录的残留事件仍会在随后 ~2s（watchfiles debounce）到达 watcher
        并触发一次重复组件重载。预写去重键使残留事件被 _is_duplicate 跳过，
        避免「市场装一个插件 → 组件被全量重载两次」的主线程重复开销。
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
            from app.plugins.managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            # 只在「注册表已就绪且确实查无此插件」时判定为已删除：
            # PM 未初始化（启动早期 / 测试）不作为插件已删除的依据。
            if pm.is_initialized() and pm.get_plugin(plugin_name) is None:
                return
        except Exception:
            pass
        # 时间戳必须是「当前时刻」：判定式是 now - last < 10s（过去时语义），
        # 写 time.time() + 10 会让 now - last 为负值恒命中，抑制窗口翻倍成 20s
        # （市场装/更新后 20s 内的真实修改事件全被丢弃，改文件永不生效）。
        now = time.time()
        from contextlib import nullcontext

        with (self.__dict__.get("_watcher_dedup_lock") or nullcontext()):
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
        from app.plugins.kernel import KNOWN_COMPONENTS as _KC

        # result / result_keys 基于 KNOWN_COMPONENTS 动态生成：新增组件类型零改动（Task 7）
        result: dict = {k: (0 if k == "agents" else False) for k in _KC}
        result_keys = tuple(_KC)

        # 表分派：内置 reloader 注册（幂等）+ runtime 句柄注入
        try:
            from app.plugins.builtin_reloaders import bind_runtime, register_builtin_reloaders
            from app.plugins.kernel import get_reloader_registry

            bind_runtime(self._agent_manager)
            register_builtin_reloaders(get_reloader_registry())
        except Exception as e:
            logger.error(f"[PluginHost] 内置 reloader 注册失败: {e}")

        try:
            from app.plugins.managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            if not pm.is_initialized():
                logger.warning("[PluginHost] PluginManager not initialized, cannot reload")
                return result

            # 1. 重新扫描插件目录，获取变更详情
            # 组件差集快照：rescan 会把索引里的 PluginInfo 换成新对象，
            # 「被删组件」的声明只存在这份快照里（新对象的 components 已经不含它）。
            before_components = {
                p.name: dict(p.components) if isinstance(p.components, dict) else {}
                for p in pm.list_plugins()
            }
            # force_full（设置面板显式「重载插件」）时绕过目录签名短路，强制全量重扫
            diff = pm.rescan(force=force_full)
            added = diff.get("added", [])
            removed = diff.get("removed", [])
            changed = diff.get("changed", [])

            # S7：diff 点失效声明缓存——S1 去 stat 后 manifest 变更的唯一感知
            # 通道（原靠 resolve_declared 每次取用 os.stat(path) 的 mtime 签名）。
            # added/removed/changed 逐插件精细失效；_pool_specs 键含 declared
            # 签名，签名不变则旧 spec 仍正确，无需全量失效。
            if added or removed or changed:
                try:
                    from app.plugins.capabilities.registry import CapabilityRegistry

                    _cap_reg = CapabilityRegistry.get_instance()
                    for _p in list(added) + list(removed) + list(changed):
                        _cap_reg.invalidate_declared(_p.name)
                except Exception as e:
                    logger.warning(f"[PluginHost] 能力池声明缓存失效失败: {e}")

            if force_full:
                # ── 全量路径：设置面板「重载插件」显式语义 ──
                return self._reload_all_subsystems(pm, result, result_keys)

            # ── 精准路径：无变更不重载任何子系统 ──
            if not added and not removed and not changed:
                # 组件差异兑底（2026-08-28）：watcher 300ms 去抖会把同批后到的组件请求
                # 合并进本方法，而首拍组件的 rescan_plugin 已消费插件级 changed → 此处
                # diff 恒为空。精准型组件（tools/providers/ui）无自愈轮询，被吞后到重
                # 启前无人加载（实测：cron-tasks 同批 ui+tools+__manifest__，tools 漏载）。
                # 此处探测 manifest 声明 vs 运行时注册的差异并精准补载。
                missed = self._detect_unloaded_components(pm)
                if missed:
                    for pname, comps in missed.items():
                        for comp in comps:
                            logger.info(f"[PluginHost] 组件差异补载: [{pname}] ({comp})")
                            sub = self._reload_single_plugin(pname, comp)
                            self._merge_reload_result(result, sub, result_keys)
                    logger.info(f"[PluginHost] 组件差异补载完成: {missed}")
                else:
                    logger.debug("[PluginHost] 无插件变更，跳过子系统重载")
                return result

            logger.info(
                f"[PluginHost] 插件变更 diff: added={[p.name for p in added]}, "
                f"removed={[p.name for p in removed]}, changed={[p.name for p in changed]}"
            )

            # 2. removed：精准清理。注意 rescan 已把插件移出索引，
            #    组件信息必须取自 rescan 返回的 Plugin 对象（get_plugin 已反查不到，
            #    否则 removed_components 为空 → 卸载不干净）。
            for plugin in removed:
                _manifest = dict(plugin.manifest) if isinstance(getattr(plugin, "manifest", None), dict) else None
                self._cleanup_removed_plugin_components(
                    plugin.name, dict(plugin.components), result, result_keys, manifest=_manifest
                )

            # 3. added/changed：逐插件精准加载全部组件（__manifest__ 语义）
            # previous_components 用于识别「上一次声明过、本次已删」的组件并卸载。
            for plugin in list(added) + list(changed):
                sub = self._reload_single_plugin(
                    plugin.name, "__manifest__", previous_components=before_components.get(plugin.name)
                )
                self._merge_reload_result(result, sub, result_keys)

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
        """扫描 manifest 声明 vs 运行时已注册，返回漏载组件 {插件名: [组件名]}

        只探测可轻量判定的精准型组件（tools/providers/ui）：
        - runtime 系 7 类（storages/serializers/gateways/engines/model_adapters/
          loop_policies/hook_policies）自带 5s 轮询自愈，无需重复探测；
        - agents/hooks/commands 等全量/懒生效组件变更通常伴随插件级 changed，
          走上方精准路径即可。
        禁用插件跳过（其组件本就不该加载）。
        """
        missed: Dict[str, List[str]] = {}
        try:
            from app.utils.config import Settings

            disabled_components = set(Settings.get_instance().disabled_plugin_components.value or [])
        except Exception:
            disabled_components = set()
        for plugin in pm.list_plugins():
            if not pm.is_enabled(plugin.name):
                continue
            declared = {c for c, v in (plugin.components or {}).items() if v}
            if not declared:
                continue
            # 组件级禁用（D9）不算漏载：加载链本就跳过它们，补载会被
            # 再次跳过，白耗 rescan + reload（实测启动期 3 个禁用插件
            # 被误补载一遍）。
            declared = {c for c in declared if f"{plugin.name}:{c}" not in disabled_components}
            if not declared:
                continue
            lack = [c for c in sorted(declared) if self._component_registered(plugin.name, c) is False]
            if lack:
                missed[plugin.name] = lack
        return missed

    def _component_registered(self, plugin_name: str, comp: str) -> Optional[bool]:
        """单组件运行时注册探测。True=已注册 False=未注册 None=无法判定（不补载）"""
        try:
            if comp == "tools":
                from app.plugins.loaders.plugin_tool_loader import ensure_plugin_tool_watcher

                watcher = ensure_plugin_tool_watcher()
                if watcher is None:
                    return None
                if watcher._loaded.get(plugin_name):
                    return True
                # 兑底：_loaded 记忆失真时以注册表实际内容为准（对齐 unload_plugin 防御）
                return any(reg.source == f"plugin:{plugin_name}" for reg in watcher._registry.list())
            if comp == "providers":
                from app.plugins.loaders.provider_loader import ensure_provider_watcher

                watcher = ensure_provider_watcher()
                if watcher is None:
                    return None
                # ProviderWatcher 无自身记忆，以注册表实际内容为准（对齐 scan_now 语义）
                return f"plugin:{plugin_name}" in watcher._registry.provider_sources()
            if comp == "ui":
                from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

                return UIPluginRegistry.get_instance().is_loaded(plugin_name)
        except Exception as e:
            logger.debug(f"[PluginHost] 组件注册探测失败: {plugin_name}/{comp}: {e}")
        return None

    def _reload_all_subsystems(self, pm, result: dict, result_keys: tuple) -> dict:
        """全量重载所有子系统（设置面板「重载插件」显式语义，force_full=True）"""
        # S7：全量重载 = 能力池缓存与宿主绑定全面失效。invalidate_declared("")
        # 清 declared/池规格/无 host 特例池三缓存并递增注册表版本戳；
        # bootstrap 就绪标记复位（providers 等将随重载重新注册，原无产品调用点，
        # 此处是 S7 补上的接线）；插件→窗口绑定登记随全量重载作废，
        # 避免 _resolve_host 复用旧窗口死引用。
        try:
            from app.plugins.capabilities.bootstrap import reset_bootstrap
            from app.plugins.capabilities.registry import CapabilityRegistry
            from app.plugins.capabilities.resolve import forget_host

            CapabilityRegistry.get_instance().invalidate_declared("")
            reset_bootstrap()
            for _p in pm.list_plugins():
                forget_host(_p.name)
            logger.info("[PluginHost] 全量重载：能力池三缓存已失效，bootstrap 已复位")
        except Exception as e:
            logger.warning(f"[PluginHost] 全量重载能力池失效失败: {e}")

        # 2. 重载 AgentManager（智能体 + hooks）
        if self._agent_manager:
            self._agent_manager.reload_agents()
            result["agents"] = len(self._agent_manager.list_agents(include_hidden=True))
            result["hooks"] = True

        # 3. 重载命令
        try:
            from app.core.commands.builtin_commands import reload_all_commands

            reload_all_commands()
            result["commands"] = True
        except (ImportError, Exception) as e:
            logger.error(f"[PluginHost] Failed to reload commands: {e}")

        # 4. 重载主题
        try:
            from app.utils.config import update_theme_options
            from app.utils.theme_manager import theme_manager

            theme_manager.reload()
            update_theme_options()
            result["themes"] = True
        except (ImportError, Exception) as e:
            logger.error(f"[PluginHost] Failed to reload themes: {e}")

        # 5. 技能：PluginManager 已更新，UI 通过 get_local_skills() 懒加载
        result["skills"] = True

        # 6. MCP 配置：PluginManager 已更新，UI 通过 get_mcp_servers() 懒加载
        result["mcp"] = True

        # 7. LSP 配置：重新初始化 LspManager（停止旧服务 → 加载新配置 → 启动新服务）
        try:
            from app.core.lsp.lsp_manager import get_lsp_manager

            lsp_mgr = get_lsp_manager()
            lsp_configs = pm.get_lsp_configs()
            # P2：消费端过滤 load_blocked 插件的 LSP 配置（被门禁拦截的插件不注册 LSP）
            lsp_configs = self._filter_blocked_lsp_configs(pm, lsp_configs)
            workdir = os.getcwd()
            from app.tools.mcp_tools import MCPClientManager

            workdir_src = MCPClientManager.get_instance()
            if workdir_src and getattr(workdir_src, "_workdir", None):
                workdir = str(workdir_src._workdir)
            lsp_mgr.initialize(workdir, lsp_configs)
            lsp_mgr.start_all_background()
            result["lsp"] = True
            logger.info(f"[PluginHost] LSP 全量重载完成，已注册 {len(lsp_mgr._clients)} 个服务器")
        except Exception as e:
            logger.error(f"[PluginHost] LSP 全量重载失败: {e}")

        # 8. UI 组件：全量 rescan 已在 _load_plugin_ui/_unload_plugin_ui 中处理，
        #    此处标记为 True 以通知 UI 刷新
        result["ui"] = True

        logger.info(
            f"[PluginHost] Plugin subsystems reloaded: agents={result['agents']}, "
            f"commands={result['commands']}, themes={result['themes']}, "
            f"skills={result['skills']}, mcp={result['mcp']}, lsp={result.get('lsp', False)}, "
            f"ui={result['ui']}, tools={result.get('tools', False)}, "
            f"providers={result.get('providers', False)}, "
            f"team_templates={result.get('team_templates', False)}"
        )
        return result

    # ========== MCP 自动发现 ==========

    def _discover_mcp_servers(self):
        """自动发现其他工具的 MCP 配置并保存到 user-custom 插件（仅首次运行生效）"""
        from app.plugins.managers.plugin_manager import PluginManager
        from app.utils.config import Settings

        cfg = Settings.get_instance()

        # 已处理过则跳过
        if cfg.mcp_discovered.value:
            return

        # 安全模式只加载系统插件：不向 user-custom 写入，也不消耗一次性标记
        from app.utils.safe_mode import is_safe_mode

        if is_safe_mode():
            return

        from app.tools.mcp_tools import discover_and_merge

        merged, new_ones = discover_and_merge()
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
        from app.plugins.managers.plugin_manager import PluginManager
        from app.utils.config import Settings

        cfg = Settings.get_instance()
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

        from app.tools.mcp_tools import MCPClientManager

        # 全部禁用时不为状态查询创建事件循环。已有管理器仍须同步配置和清理旧连接。
        if MCPClientManager._instance is None and not _has_enabled_mcp_server(servers):
            return
        mcp_manager = MCPClientManager.get_instance()

        if mcp_manager.is_connected:
            logger.info("[PluginHost] MCP 已连接，复用现有连接")
            return

        mcp_manager.connect_all_background(
            servers,
            on_done=lambda ok, total, failed: logger.info(
                f"[PluginHost] MCP 后台连接完成: {ok}/{total}" + (f", 失败: {failed}" if failed else "")
            ),
        )
