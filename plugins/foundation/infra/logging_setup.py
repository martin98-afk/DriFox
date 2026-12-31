# -*- coding: utf-8 -*-
"""集中式日志配置：按子系统拆分日志文件。

设计要点：
- 业务代码零改动：全局继续 ``from loguru import logger``，仅在配置层做多 sink 路由。
- 路由依据调用点模块名（``record["name"]``，即 ``__name__``）做路径段前缀匹配，
  先具体后模糊；一条日志可同时写入 ``all.log``（全量）与命中的分文件。
- 未命中任何分文件的日志（含第三方库）仅写 ``all.log``，保证无遗漏。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Callable

from loguru import logger

# 日志格式与历史版本保持一致
LOG_FORMAT = "{time:YYYY-MM-DD HH:mm:ss} | {level} | {message}"

# 分文件路由表：(文件名, 包含的模块名前缀, 排除的模块名前缀)。
# 排除优先于包含（例：plugins.tool_backend.toolkit 命中 tools.log，但 plugins.tool_backend.toolkit.mcp_tools 归 mcp.log）。
# 排查场景见各条目注释；后续增删子系统只需调整本表。
LOG_ROUTES: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [
    # 平台消息收发（QQ/微信/钉钉等网关）
    # drifox_rt_gateways：插件网关组件模块名（runtime_component_loader 拼成
    # drifox_rt_<comp_dir>_<plugin>_<stem>，下划线分段）。不纳入此路由时，
    # 飞书/微信等插件内的连接与消息日志只落 all.log，排查时误判"平台没启动"。
    (
        "gateway.log",
        (
            "plugins.integrations.gateway",
            "system_im_",
            "drifox_rt_gateways_",
        ),
        (),
    ),
    # MCP 连接与工具调用
    ("mcp.log", ("plugins.tool_backend.toolkit.mcp_tools",), ()),
    # 语言服务（LSP）
    ("lsp.log", ("plugins.tool_backend.lsp",), ()),
    # 团队协作与子智能体
    ("team.log", ("plugins.tool_backend.team", "plugins.tool_backend.team.team_manager", "plugins.session_backend.core.conversation.agent"), ()),
    # 会话/记忆/用量存储
    ("store.log", ("plugins.storage_backend.store", "plugins.foundation.infra.usage_service"), ()),
    # 工具框架与执行（mcp_tools 除外）
    (
        "tools.log",
        (
            "plugins.tool_backend.toolkit",
            "plugins.tool_backend.execution.resources",
            "plugins.tool_backend.execution.tool_permission_controller",
            "plugins.tool_backend.execution.tool_result_persister",
            "plugins.tool_backend.execution.tool_call_parser",
        ),
        ("plugins.tool_backend.toolkit.mcp_tools",),
    ),
    # 插件加载/热更/插件宿主/系统插件代码 + 用户插件的运行时模块
    # 后两个前缀是用户插件被 import 后的真实模块名（loader 拼的）：
    #   _plugin_tool_<插件>_<文件>        ← plugin_tool_loader
    #   drifox_rt_<组件>_<插件>_<文件>    ← runtime_component_loader（ui/gateways/...）
    # 不纳入时插件自身日志只会落 all.log，与宿主其他模块混在一起，开发时无法定位。
    (
        "plugins.log",
        (
            "drifox_zero",
            "plugins.extension_host.host",
            "plugins",
            "_plugin_tool_",
            "drifox_rt_",
            # plugin.log 能力产出的记录：name 形如 plugin.<插件名>
            # 用字面前缀（尾下划线规则不适用点号分隔，故直接给完整段）
            "plugin",
        ),
        (),
    ),
    # UI 组件与窗口
    (
        "ui.log",
        (
            "plugins.qt_frontend.widgets",
            "plugins.qt_frontend.main_widget",
            "plugins.qt_frontend.tray_manager",
            "plugins.qt_frontend.update_checker",
            "plugins.foundation.infra.ui_event_bus",
            "plugins.foundation.infra.window_registry",
        ),
        (),
    ),
    # 对话/模型请求（core 中未单独拆分的对话管线其余部分）
    (
        "llm.log",
        (
            "plugins.session_backend.core.conversation.backend",
            "plugins.session_backend.core.conversation.chat_session",
            "plugins.model_backend.inference",
            "plugins.session_backend.core.conversation",
            "plugins.session_backend.core.engines",
            "plugins.context_pipeline.core.context.builder",
            "plugins.context_pipeline.core.context.usage",
            "plugins.hook_dispatch.core.hooks.hook_manager",
            "plugins.session_backend.core.conversation.memory_manager",
            "plugins.foundation.infra.token_estimator",
            "plugins.model_backend.core.modelmeta.models_dev_sync",
            "plugins.session_backend.core.conversation.message_content",
            "plugins.model_backend.core.modelmeta.model_capabilities",
            "plugins.model_backend.core.modelmeta.provider_profile",
            "plugins.session_backend.core.commands.builtin_commands",
            "plugins.session_backend.core.commands.command_manager",
        ),
        (),
    ),
]


def _match_prefix(name: str, prefixes: tuple[str, ...]) -> bool:
    """按路径段匹配模块名前缀：精确相等，或以 ``prefix + "."`` 开头。

    避免子串误匹配（如 ``plugins.tool_backend.runtime.gateway_service`` 不应命中 ``plugins.session_backend.core.gateway``）。

    例外：以 ``_`` 结尾的前缀视为字面前缀（用于插件运行时模块名，如
    ``drifox_rt_gateways_``——插件模块名用下划线拼接，点号分段匹配不到）。
    显式书写尾下划线，避免 ``plugins.integrations.gateway`` 误吞 ``app.gateway_x``。
    """
    return any(
        name == p
        or name.startswith(p + ".")
        or (p.endswith("_") and name.startswith(p))
        for p in prefixes
    )


def make_module_filter(include: tuple[str, ...], exclude: tuple[str, ...] = ()) -> Callable[[Any], bool]:
    """构造按模块名路由的 loguru filter（排除优先于包含）。"""

    # 日志高峰期每行要经过所有分文件。前缀边界只在安装时展开一次。
    included = frozenset(include)
    excluded = frozenset(exclude)
    starts = tuple(p if p.endswith("_") else p + "." for p in include)
    stops = tuple(p if p.endswith("_") else p + "." for p in exclude)

    def _filter(record: Any) -> bool:
        name = record["name"]
        return (
            isinstance(name, str)
            and (name in included or name.startswith(starts))
            and not (name in excluded or name.startswith(stops))
        )

    return _filter


def _install_stdlib_logging_bridge() -> None:
    """把标准 ``logging`` 的记录接管进 loguru（幂等）。

    背景：本模块给 loguru 配 sink，但标准 logging 是独立体系 —— 第三方库
    （lark_oapi / openai / httpx / aiohttp / watchfiles 等）与部分插件用
    ``logging.getLogger(__name__)`` 输出，这些记录**一条都不落盘**。实证代价：
    飞书 WS 建连失败时 lark SDK 的 ``connect failed, err: [SSL:
    CERTIFICATE_VERIFY_FAILED] ...`` 完全不可见，只能靠盲猜定位（当时误判两轮）。

    做法：把 root logger 的 handler 换成转发器，逐条转投 loguru。
    - 保留 ``record.name`` 作 loguru 的 ``name`` → 命中 LOG_ROUTES 分文件路由
      （如 ``plugins.tool_backend.toolkit.mcp_tools`` 仍进 mcp.log）；不命中任何前缀的第三方库
      日志落 all.log，符合本模块「无遗漏」设计目标。
    - 保留原始 levelname 与调用点（filename/lineno），便于溯源。
    - ``logging`` 侧不设级别上限（level=0 / setLevel(NOTSET)），由 loguru sink
      的 level="DEBUG" 统一过滤，避免两套阈值不一致。

    幂等：重复调用只安装一次（标记挂在 root logger 上）。
    """
    import logging

    root = logging.getLogger()
    if getattr(root, "_drifox_loguru_bridge", False):
        return

    class _LoguruForwarder(logging.Handler):
        """标准 logging → loguru 转发器（保留模块名/级别/调用点）。"""

        def emit(self, record: logging.LogRecord) -> None:
            try:
                # 标准级别名 → loguru 级别名（数值语义一致，用名字更直观）
                level = record.levelname
                if level not in ("TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
                    level = "INFO"
                # 用 patch 显式把原 logger 名写进 loguru 记录的 name 字段：
                # 这样 LOG_ROUTES 的前缀匹配（plugins.tool_backend.toolkit / plugins 等）对插件与
                # 第三方库同样生效；不命中任何前缀的记录落 all.log（本模块
                # 「无遗漏」设计目标）。若不 patch，name 会是本模块名。
                logger.patch(lambda r: r.update(name=record.name)).opt(exception=record.exc_info).log(
                    level, record.getMessage()
                )
            except Exception:
                pass  # 日志链路自身异常绝不能影响业务

    handler = _LoguruForwarder()
    handler.setLevel(0)
    # 替换既有 handler（basicConfig(force=True) 语义）：默认 StreamHandler 会
    # 往 stderr 重复输出一份，且我们已全量接管，无需保留
    root.handlers = [handler]
    # 关键：root 保持 WARNING，**不设 0**。
    # 原因：未显式设级别的库（urllib3 / httpcore / httpx / asyncio / aiohttp /
    # watchfiles …）其 getEffectiveLevel() 继承 root。若 root 设 0，这些库的
    # 有效级别变成 NOTSET → DEBUG 全放行，all.log 会被连接池噪音淹没（实测
    # 100 条噪音全量落盘）。保持 WARNING 则维持库的原生默认（只出 WARNING+）。
    # 需要 DEBUG 的库/插件自己 setLevel，照常生效——正是我们要收的目标
    # （lark SDK 内部设 DEBUG、插件 setLevel 后同样透传）。
    root.setLevel(logging.WARNING)
    root._drifox_loguru_bridge = True  # type: ignore[attr-defined]


def _resolve_sink_level() -> str:
    """解析 sink 落盘级别（打包版默认 INFO，源码版 DEBUG）。

    动机（2026-10-31 运行日志实测）：主线程卡在建标签页链路时，栈顶落在
    ``loguru._handler.emit → multiprocessing.queues.put → _send_bytes``，
    阻塞 521ms。``enqueue=True`` 只把**写盘**转后台，入队这一步仍走
    ``SimpleQueue``（底层匿名 pipe）——管道满时 put 会阻塞，阻塞的是主线程。
    日志量越大，管道越容易满。

    打包版面向终端用户：他们不需要 DEBUG，只需要出事时有 INFO 以上的上下文。
    降到 INFO 后单条日志量大幅下降（实测本地某次会话 DEBUG 占 97%），
    管道满的概率随之下降，顺带减少磁盘占用。源码版（开发/排障）保持 DEBUG。

    覆盖方式：
    - ``DRIFOX_LOG_LEVEL=DEBUG``：强制指定级别（打包版排障用）
    - ``DRIFOX_LOG_LEVEL=TRACE``：需要更细粒度时
    """
    forced = os.environ.get("DRIFOX_LOG_LEVEL", "").strip().upper()
    if forced:
        return forced
    return "INFO" if getattr(sys, "frozen", False) else "DEBUG"


def _memoize_exception_formatter_lib_dirs() -> None:
    """记忆化 loguru 的 ExceptionFormatter._get_lib_dirs（每个 sink 调一次）。

    loguru 每个 sink 建一个 ExceptionFormatter（``_logger.py:986``），其
    ``__init__`` 调 ``_get_lib_dirs()``（``_better_exceptions.py:170``），
    内部对 ``sysconfig.get_scheme_names()`` × 4 种 path 名做全量展开——本机实测
    单次 ~2.6ms，11 个 sink 合计 ~28ms 纯浪费（结果只取决于进程启动时的
    sys.path，运行期不变）。

    只在本模块内打补丁，不修改第三方包（升级 loguru 不受影响，补丁失效时
    只是退回原开销）。幂等。
    """
    try:
        from loguru._better_exceptions import ExceptionFormatter
    except Exception:  # noqa: BLE001 - 补丁失败只是不回本，不影响日志功能
        return
    original = ExceptionFormatter._get_lib_dirs
    if getattr(original, "_drifox_memoized", False):
        return
    cached: list[str] = []

    def _cached_lib_dirs() -> list[str]:
        if not cached:
            cached.extend(original())
        return cached

    _cached_lib_dirs._drifox_memoized = True  # type: ignore[attr-defined]
    ExceptionFormatter._get_lib_dirs = staticmethod(_cached_lib_dirs)


def _thread_file_context():
    """独立安装日志的桌面进程用有界线程队列将文件输出交给后台。"""
    from collections import deque
    from multiprocessing.context import SpawnContext
    from threading import Condition, Event, Lock

    class FileLine(str):
        record: dict

    class FileQueue:
        def __init__(self):
            self._ready = Condition()
            self._items = deque()
            self._bytes = 0

        def put(self, item: Any) -> None:
            # 文件输出已完成格式化，按天轮转仍须使用日志发生时间。不能把插件对象、
            # 异常栈或窗口送入后台线程，也不能改动其它 sink 可见的共享记录。
            size = 0
            if isinstance(item, str):
                line = FileLine(item)
                line.record = {"time": getattr(item, "record")["time"]}
                item = line
                size = sys.getsizeof(line)
            # 保持 complete 和 remove 的控制消息顺序。超大行允许独占队列，不丢日志。
            with self._ready:
                while self._items and (len(self._items) >= 256 or self._bytes + size > 1024 * 1024):
                    self._ready.wait()
                self._items.append((item, size))
                self._bytes += size
                self._ready.notify_all()

        def get(self):
            with self._ready:
                while not self._items:
                    self._ready.wait()
                item, size = self._items.popleft()
                self._bytes -= size
                self._ready.notify_all()
                return item

    class FileContext(SpawnContext):
        def SimpleQueue(self) -> Any:
            return FileQueue()

        def Event(self) -> Any:
            return Event()

        def Lock(self) -> Any:
            return Lock()

    return FileContext()


def setup_logging(log_dir: Path, mem_diag_enabled: bool = False) -> None:
    """配置全量日志 + 分系统日志 + 内存诊断日志。

    - ``all.log``：全量兜底，10 MB 轮转并保留历史，供跨系统时间线排查。
    - 分文件：每日 0 点轮转，仅保留近七天，方便跨周回溯崩溃前的日志链。
    - ``mem_diag.log``：内存诊断（消息含 ``[MEM]``），受 ``mem_diag_enabled`` 控制。

    落盘级别由 ``_resolve_sink_level()`` 决定（打包版 INFO / 源码版 DEBUG）。
    loguru 在遍历 handler 时对低于 handler.levelno 的记录直接 continue，
    既不格式化也不入队，所以降级后高频 DEBUG 调用的成本基本只剩参数拼接。
    """
    log_dir.mkdir(parents=True, exist_ok=True)

    # 移除 loguru 默认 stderr sink（id=0）。
    # 它是**同步** StreamSink：每条日志都直接 write 到 stderr，而源码版从
    # 终端启动时 stderr 是 tty（实测 lsof 指向 /dev/ttys00x）。终端输出缓冲
    # 满/被用户暂停滚动时 write 会阻塞，卡的就是主线程。
    # 真实日志证据（2026-12-11 15:45:49，542ms）：
    #   main_widget.py:21415 _on_scroll_range_changed → logger.debug
    #   → loguru/_handler.py:206 emit → _simple_sinks.py:16 write
    #   → self._stream.write(message)     ← 栈顶就是这里
    # 我们已用 11 个文件 sink 全量接管（all.log 兜底 + 分系统），控制台这份
    # 纯属重复；移除后主线程不再有同步 tty 写。幂等：remove() 无参清空全部
    # 既有 handler，重复调用不会残留（此前重复 setup 会累积 11→21→31 个）。
    logger.remove()

    # 每个 sink 会新建 ExceptionFormatter（各自重算 sysconfig 路径展开），
    # 记忆化后再装 sink，省 ~20ms（见 _memoize_exception_formatter_lib_dirs）。
    _memoize_exception_formatter_lib_dirs()

    sink_level = _resolve_sink_level()

    # 标准 logging 接管（第三方库/插件日志 → loguru，链路见函数注释）。
    # 必须在加 sink 前安装：转发器只做转投，落盘由下面的 sink 决定。
    _install_stdlib_logging_bridge()

    # 逐个 sink 独立安装：单个 sink 失败不能连带其余全丢。
    # 2026-10-28 实测：POSIX semaphore 耗尽（Errno 28）时首个 enqueue=True 的
    # logger.add 直接抛错，此前顺序安装会让 11 个 sink 全部没装 → 应用能跑但
    # 零日志、事后无任何证据。失败原因写 stderr（此时日志链路本身不可信）。
    #
    # 降级策略：enqueue=True 依赖 multiprocessing 的 SimpleQueue/Event/Lock，
    # 每个都要一个 POSIX semaphore；enqueue=False 只用线程锁，不受该配额影响
    # （同一耗尽环境下实测：前者 Errno 28，后者正常写入）。所以失败时退回同步
    # 写盘 —— 牺牲吞吐换「日志永远有」，这类环境本就是排查期，日志比性能重要。
    #
    # ⚠️ 但降级只给 all.log 开：分系统日志是 all.log 的**子集**（同一批记录
    # 再按模块名分流），全部同步化会让每条日志在主线程做 10 次文件写。实测
    # semaphore 耗尽环境（本机 kern.posix.sem.max=10000 被打满，仅剩 6 个）
    # 下 10 个 sink 全降级，主线程每条 DEBUG 都要同步落 10 个文件。all.log
    # 已全量兜底，分系统日志在降级期缺失不影响事后排查（grep all.log 等价）。
    _failed: list[str] = []
    _degraded: list[str] = []
    _skipped: list[str] = []
    # 默认以 spawn 方式启动的桌面子进程各自安装日志。文件写入无需占用系统
    # 信号量，也不必让主线程序列化整条记录。显式使用 fork 时仍保留跨进程队列。
    file_context = None
    if sys.platform in ("win32", "darwin"):
        from inspect import signature
        from multiprocessing import get_start_method

        # 旧版 Loguru 会把未知参数转交给 open，保留其默认队列。
        if get_start_method(allow_none=True) in (None, "spawn") and "context" in signature(logger.add).parameters:
            file_context = _thread_file_context()

    def _add_sink(name: str, allow_sync: bool = True, **kwargs: Any) -> None:
        kwargs["diagnose"] = False  # 保留调用栈，不展开可能含凭据的局部变量。
        try:
            if file_context is not None:
                kwargs["context"] = file_context
            logger.add(**kwargs)
            return
        except Exception as exc:
            if not kwargs.get("enqueue"):
                _failed.append(name)
                sys.stderr.write(f"[logging_setup] sink 安装失败 {name}: {exc}\n")
                return
        if not allow_sync:
            # 分系统日志：enqueue 不可用时直接跳过，避免每条日志多一次同步写盘
            _skipped.append(name)
            return
        # 走到这里说明 enqueue=True 不可用，退回同步 sink
        kwargs.pop("context", None)
        kwargs["enqueue"] = False
        try:
            logger.add(**kwargs)
            _degraded.append(name)
            sys.stderr.write(f"[logging_setup] sink 降级为同步写入 {name}（enqueue 不可用）\n")
        except Exception as exc:  # noqa: BLE001
            _failed.append(name)
            sys.stderr.write(f"[logging_setup] sink 安装失败 {name}: {exc}\n")

    # 全量日志（兜底）
    # enqueue=True：写盘转 loguru 内部后台线程，调用线程只格式化入队。
    # 背景：主线程槽内高频 logger.info（工具结果/流式节拍）同步写 all.log，
    # DEBUG 全量 + 10MB 轮转下每条都摊文件 IO，累积成可感卡顿。
    # retention 判定线（与分系统日志对齐 7 days）：10MB 轮转 × 7 天留存，
    # 目录总量 ≤50MB 有界（dev 基线 13.7MB）——长跑无上限累积的最后一道。
    _add_sink(
        "all.log",
        sink=log_dir / "all.log",
        rotation="10 MB",
        retention="7 days",
        level=sink_level,
        format=LOG_FORMAT,
        enqueue=True,
    )

    # 分系统日志（enqueue=True 同 all.log：主线程高频写不再同步落盘）
    # allow_sync=False：enqueue 不可用时跳过，不让每条日志多摊 9 次同步写盘
    for file_name, include, exclude in LOG_ROUTES:
        _add_sink(
            file_name,
            allow_sync=False,
            sink=log_dir / file_name,
            rotation="00:00",
            retention="7 days",
            level=sink_level,
            format=LOG_FORMAT,
            filter=make_module_filter(include, exclude),
            enqueue=True,
        )

    # 单独的内存诊断日志文件
    # retention 同 all.log：7 days 对齐分系统日志，防止长跑 mem_diag 轮转
    # 文件无限累积（目录总量判定线 ≤50MB，dev 基线 13.7MB）
    if mem_diag_enabled:
        _add_sink(
            "mem_diag.log",
            allow_sync=False,
            sink=log_dir / "mem_diag.log",
            rotation="10 MB",
            retention="7 days",
            level=sink_level,
            format=LOG_FORMAT,
            filter=lambda r: "[MEM]" in r["message"],
            enqueue=True,
        )

    if _degraded:
        sys.stderr.write(f"[logging_setup] {len(_degraded)} 个 sink 降级为同步: {', '.join(_degraded)}\n")
    if _skipped:
        sys.stderr.write(
            f"[logging_setup] {len(_skipped)} 个分系统 sink 跳过（enqueue 不可用，"
            f"all.log 已全量兜底）: {', '.join(_skipped)}\n"
        )
    if _failed:
        sys.stderr.write(f"[logging_setup] {len(_failed)} 个 sink 未安装: {', '.join(_failed)}\n")
