"""Qt 桌面入口。由插件启动器在选择桌面前端后载入。"""

import os
import sys
import time
import warnings
from pathlib import Path

# ========== 启动分段打点：stderr 直写通道（P3）==========
# 盲区补偿：loguru 在 setup_logging（壳显示后才执行，见 _setup_early_forensics）
# 之前未初始化，壳前段（顶层巨型 import / 兼容补丁 / 异常钩子安装）无日志可落。
# 此通道 os.write(2) 直写 stderr，行格式与 main() 内 [StartupMark] 日志行一致，
# 供 T2/T6 启动测量脚本用同一解析规则匹配（不含 fp= 后缀：读 proc_pid_rusage
# 需 ctypes 加载 libSystem，壳前段为诊断引入此开销得不偿失）。
# 守卫与 plugins.foundation.utils._startup_probe.trace_enabled() 同款：源码运行默认开、
# DRIFOX_STARTUP_PROBE=0/false/no 显式关、打包版默认关（诊断设施默认只对
# 源码运行开）。纯增输出，不改变任何既有行为。
_SM_SEG = time.perf_counter()

def _startup_stderr_enabled() -> bool:
    raw = os.environ.get("DRIFOX_STARTUP_PROBE", "").strip().lower()
    if raw in ("0", "false", "no"):
        return False
    return not (getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS"))

def _startup_stderr_write(line: str) -> None:
    """P3 底层直写（守卫见上）。供壳前打点与 main() 内 _smark 共用。"""
    if not _startup_stderr_enabled():
        return
    os.write(2, line.encode("utf-8", "replace"))

def _startup_mark_stderr(label: str) -> None:
    global _SM_SEG
    now = time.perf_counter()
    _startup_stderr_write(f"[StartupMark] {label} 耗时 {(now - _SM_SEG) * 1000:.0f}ms\n")
    _SM_SEG = now

_startup_mark_stderr("shell_core_import")

# 试制首帧检查只使用一次性数据目录，不启动聊天和单实例服务。
if sys.argv[1:] == ["--drifox-trial-check"] and os.environ.pop("DRIFOX_TRIAL_PROBE", "") == "1":
    from .ui_trial import run_trial_check

    sys.exit(run_trial_check())

# 动画进程只运行独立 Qt 绘制循环，必须在数据迁移、单实例锁和服务初始化前分流。
if len(sys.argv) == 3 and sys.argv[1] == "--drifox-startup-animation":
    os.environ.pop("QT_PLUGIN_PATH", None)
    from .startup_animation import play

    sys.exit(play(sys.argv[2]))


# ========== 开机自启提权 helper（最早处理，不加载 Qt）==========
# 拨动自启开关时主进程通过 runas 以管理员身份把本进程再次拉起，
# 命令行携带 --configure-auto-start=on|off。helper 写完 HKLM 注册表
# 立即退出，成败通过 --startup-error-file 回传（见 plugins/foundation/utils/startup_manager.py）。
# 必须放在 Qt 导入之前：helper 进程无需也不应加载 GUI 栈。
if os.name == "nt" and any(arg.startswith("--configure-auto-start=") for arg in sys.argv[1:]):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from .dependencies import startup_manager

    sys.exit(startup_manager.maybe_handle_startup_helper(sys.argv[1:]) or 0)

warnings.filterwarnings("ignore")


# TLS 根证书兜底：打包环境默认 CA 路径可能失效，导致进程内所有 HTTPS/wss
# 校验失败（飞书 WS 长连接即挂、urllib 报 self-signed certificate in chain）。
# 必须早于任何网络库 import，也早于业务代码里任何 ssl.create_default_context()；
# 幂等且不覆盖用户显式配置，详见 plugins/foundation/utils/ca_bundle.py。
try:
    from .dependencies import ca_bundle

    ca_bundle.ensure_ca_bundle()
except Exception:
    pass

# 内存治理(#21)：禁用 pypinyin 对 PINYIN_DICT/PHRASES_DICT 的二次 .copy()，省 ~一半拼音库内存
# 必须在任何 pypinyin 相关 import 之前设置（main.py 为进程启动最早期入口）
os.environ.setdefault("PYPINYIN_NO_DICT_COPY", "1")
os.environ["PYTHONIOENCODING"] = "utf-8"

# Qt 桌面图形配置须在 QApplication 创建前读取。
from .utils.render_env import apply_render_env, default_config_path

RENDER_SETTINGS = apply_render_env(default_config_path())
_startup_mark_stderr("shell_render_env")

# ========== [C2] 数据迁移前置 ==========
# 原在壳显示后的 _setup_early_forensics 内执行（保留幂等二次调用）。迁移必须先于后续任何数据目录 I/O
# （渲染配置、日志、会话库），避免迁移期间读到旧路径。失败不阻断启动（forensics 二次调用兜底）。
try:
    from .dependencies import base_resources

    base_resources.migrate_app_data_if_needed()
except Exception:
    pass
_startup_mark_stderr("shell_migrate_app_data")
_FRESH_INSTALL = not os.path.isfile(default_config_path())

# 防御：QSG_RHI* 残留会让场景图走 RHI D3D11 合成，WebEngine 的 GL 纹理接不上 → 整块黑。
for _env_key in ("QSG_RHI", "QSG_RHI_BACKEND"):
    os.environ.pop(_env_key, None)


# ========== qframelesswindow macOS 标题栏缺陷补丁 ==========
# 上游 paintEvent 每帧都重跑 7 次 AppKit 调用设置幂等窗口属性；用户点最大化
# /还原时窗口重绘多帧，实测主线程阻塞 513~537ms。补丁加幂等缓存，机制见
# plugins/qt_frontend/utils/qframelesswindow_compat.py。非 macOS 平台为空操作。
try:
    from .utils import qframelesswindow_compat

    qframelesswindow_compat.patch_qframelesswindow_mac()
except Exception:
    pass


# ========== 全局异常钩子（T44 提前安装）==========
# 原版安装在 _deferred_startup（主窗就绪后），启动早期（巨型 import / QApplication
# 创建 / 首窗构造期）存在未兜窗口：PyQt5.15 槽内裸异常默认 fastfail（T42 实测），
# 唯一救生索是 excepthook 被显式覆盖。现提前到 import 段后立即安装，三个钩子：
#   sys.excepthook        主线程未捕获异常
#   sys.unraisablehook    __del__ 中的被忽略异常
#   threading.excepthook  子线程未捕获异常（运行时/SubAgentExecutor 等，
#                         此前完全未兜，与本轮稳定性直接相关）
# _deferred_startup 内不再重复定义（合并为同一函数，行为一致：打日志、不退进程）。
import threading
import traceback as _exc_tb

from loguru import logger as _hook_logger


def _pyqt_exception_hook(exc_type, exc_val, exc_tb):
    _hook_logger.error(f"[UnhandledException] {exc_type.__name__}: {exc_val}")
    # tb 兜底：纯 C 层（PyQt 事件调度直接调用失效对象）产生的异常经 PyErr_Fetch
    # 时 tb 为 NULL，format_exception 只输出异常行、丢光现场。此时 exc_val 上
    # 可能挂着 __traceback__，仍无则 dump 主线程当前栈定位案发调用链。
    tb = exc_tb or getattr(exc_val, "__traceback__", None)
    if tb is not None:
        # 只将出错的视图交给布局管理器。原异常记录不依赖恢复是否成功。
        try:
            from .ui_plugin_registry import UIPluginRegistry

            registry = UIPluginRegistry._instance
            fault = getattr(registry.get_ui_module("desktop_customization"), "fault", None) if registry else None
            if callable(fault):
                node = tb
                while node.tb_next:
                    node = node.tb_next
                fault(node.tb_frame.f_locals.get("self"), exc_type.__name__)
        except Exception:
            _hook_logger.exception("撤回异常视图失败")
        _hook_logger.error("".join(_exc_tb.format_exception(exc_type, exc_val, tb)))
        return
    try:
        import threading as _th_mod

        _main_tid = _th_mod.main_thread().ident
        _frame = sys._current_frames().get(_main_tid)
        if _frame is not None:
            _hook_logger.error(
                "[no-tb] traceback 缺失（C 层异常），主线程当前栈:\n"
                + "".join(_exc_tb.format_stack(_frame))
            )
        else:
            _hook_logger.error("[no-tb] traceback 缺失且无法获取主线程栈")
    except Exception:
        _hook_logger.error("[no-tb] traceback 缺失，兜底栈获取失败")


def _unraisable_hook(unraisable):
    msg = getattr(unraisable.exc_value, "args", (str(unraisable.exc_value),))
    err_msg = msg[0] if msg else str(unraisable.exc_value)
    _hook_logger.error(f"[UnraisableException] {unraisable.exc_type.__name__}: {err_msg}")
    if unraisable.object:
        _hook_logger.error(f"  Object: {unraisable.object!r}")
    _hook_logger.error(f"  Err: {unraisable.err_msg}")


def _threading_excepthook_hook(args):
    thread_name = args.thread.name if args.thread is not None else "?"
    _hook_logger.error(f"[ThreadUnhandledException] {args.exc_type.__name__}: {args.exc_value} in thread {thread_name}")
    _hook_logger.error("".join(_exc_tb.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))


def _install_global_exception_hooks() -> None:
    """安装三钩子（幂等：重复调用只是重复赋值，行为一致）。"""
    sys.excepthook = _pyqt_exception_hook
    sys.unraisablehook = _unraisable_hook
    threading.excepthook = _threading_excepthook_hook


_install_global_exception_hooks()
_startup_mark_stderr("shell_patches_and_hooks")


# ========== 内存诊断开关 ==========
# 设为 True 可强制开启所有 [MEM] 诊断日志和 mem_diag.log 文件
# 源码运行也可用环境变量临时开启：DRIFOX_MEM_DIAG=1 python main.py
# 打包版由 perf_jsonl.env_flag 统一门卫恒关，环境变量撬不开
MEM_DIAG_ENABLED = False
if MEM_DIAG_ENABLED:
    os.environ["DRIFOX_MEM_DIAG"] = "1"

# ========== tracemalloc 深度追踪 ==========
# 当内存诊断开启且需要定位具体内存分配热点时，设为 True
# 会增加运行时开销，仅在排查时开启
# 也可用命令行临时覆盖：DRIFOX_MEM_TRACE=1 python main.py
MEM_TRACE_ENABLED = False
if MEM_TRACE_ENABLED:
    os.environ["DRIFOX_MEM_TRACE"] = "1"

# 添加项目根目录到 Python 路径
project_root = str(Path(__file__).resolve().parents[2])
sys.path.insert(0, project_root)

# ========== 崩溃捕获（VEH → minidump + C 栈，仅 Windows）==========
# Intel 核显驱动崩溃发生在 native 层，Python traceback 看不到调用链；
# 此捕获器在致命异常时自动落 logs/crash/*.dmp + 模块!RVA 级 C 栈日志。
# 回退：DRIFOX_NO_VEH=1 跳过安装。确认驱动修复稳定后可移除本段。
if os.name == "nt":
    try:
        from .dependencies import veh_minidump

        veh_minidump.install()
    except Exception:
        pass  # 捕获器失败绝不阻塞启动


def _warm_windows_platform():
    # qframelesswindow 首窗构造时用 platform() 判断 Win7。提前在后台填充标准库
    # 缓存，避免 Win32 的 WMI 查询占用绘制时段。首窗无需等待，也不改原生行为。
    try:
        import platform

        platform.platform()
    except Exception:
        pass


def main(*, runtime, instance="Drifox"):
    """启动 DriFox 桌面。"""

    if sys.platform == "win32":
        try:
            threading.Thread(target=_warm_windows_platform, daemon=True, name="windows-platform").start()
        except RuntimeError:
            pass

    # ========== 环境清理：避免与已安装 Drifox.app 的 Qt 冲突 ==========
    # macOS 上如果通过 Login Items 启动了已打包的 Drifox.app，其启动脚本可能
    # 将 QT_PLUGIN_PATH 设置为 App bundle 内 PyQt5 的 plugin 路径。该路径
    # 指向的 QtCore 与开发环境 .venv 中的 PyQt5 QtCore 不是同一份二进制，
    # 导致在 QApplication 创建时加载两套 Qt 框架 → 类重复注册 → 最终触发
    # CoreFoundation __CFDataValidateRange 断言失败（SIGABRT）。
    # 开发环境下 PyQt5 会自动感知自身 plugin 路径，无需外部 QT_PLUGIN_PATH。
    _qt_pp = os.environ.pop("QT_PLUGIN_PATH", "")

    from loguru import logger
    from PyQt5.QtCore import Qt, QTimer
    from PyQt5.QtWidgets import QApplication

    # 启动分段打点：壳前各段（巨型 import / 主窗口构造）历史上有累计 ~3s
    # 的无日志空窗，逐段 DEBUG 打点便于定位后续优化目标（行为零变更）
    import time as _sm_time

    # [PERF PROBE] 探针句柄：main() 内一次性取得，供 _smark 同步分段耗时。
    # 导入失败（诊断设施不得阻断启动）时降级为 None，_smark 静默跳过。
    try:
        from .dependencies import perf_probe
    except Exception:  # noqa: BLE001
        _perf_probe = None

    _sm_seg = _sm_time.perf_counter()

    def _smark(label: str, level: str = "debug") -> None:
        """启动分段打点。

        [T29 C1] level 参数：关键分界点（壳可见 / import 完成 / 首窗就绪）用
        "info" 提升可见性——普通用户的默认日志级别即可看到启动耗时分布，
        无需开 DEBUG。
        """
        nonlocal _sm_seg
        _now = _sm_time.perf_counter()
        msg = f"[StartupMark] {label} 耗时 {(_now - _sm_seg) * 1000:.0f}ms"
        # [MEM] 附真实物理占用（源码运行默认开，DRIFOX_STARTUP_PROBE=0 可关）。
        # 局部 import：_smark 的定义早于 main() 内的探针导入；诊断绝不能阻断启动。
        try:
            from .dependencies import startup_probe

            if startup_probe.trace_enabled():
                msg += f" fp={startup_probe.footprint_mb():.0f}MB"
        except Exception:
            pass
        if level == "info":
            logger.info(msg)
        else:
            logger.debug(msg)
        # [PERF PROBE] 探针开启时把同一分段耗时写入 JSONL（默认关闭零开销：
        # record_span 关闭态首行直接 return，不做 perf_counter / 不建目录）。
        if perf_probe is not None:
            try:
                perf_probe.record_span(f"startup.{label}", (_now - _sm_seg) * 1000.0)
            except Exception:  # noqa: BLE001 - 诊断不得反噬启动
                pass
        # P3：stderr 直写同款行（含 fp= 后缀，与日志行完全一致）。setup_logging
        # 前的点位靠它进 stderr；之后的点位双写（stderr+文件），仅源码运行发生。
        _startup_stderr_write(msg + "\n")
        _sm_seg = _now

    if _qt_pp:
        logger.info(f"[EnvCleanup] QT_PLUGIN_PATH 已清理: {_qt_pp}")

    # ========== 必须在创建 QApplication 之前设置 Qt 属性 ==========
    # 这些设置必须在任何 Qt 模块导入之前或 QApplication 创建之前完成

    # DPI 缩放设置
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    # Qt 窗口的 OpenGL 属性在 QApplication 构造前生效。
    if RENDER_SETTINGS.get("use_open_gles", True):
        QApplication.setAttribute(Qt.AA_UseOpenGLES)
    if RENDER_SETTINGS.get("share_gl_contexts", True):
        QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)

    # 创建应用 — 尽早创建 QApplication，让 Qt 事件循环尽快就绪
    app = QApplication(sys.argv)

    # 比插件、窗口和各个 QProcess 的退出槽更早接入。系统退出和托盘退出共用。
    exit_started = None
    exiting_mcp = None

    def _begin_shutdown():
        nonlocal exit_started, exiting_mcp
        if exit_started is not None:
            return
        exit_started = time.perf_counter()
        try:
            from .tray_manager import TrayManager

            exit_started = TrayManager.hide_for_exit()
            logger.info(f"[Exit] 已隐藏窗口和托盘，耗时 {(time.perf_counter() - exit_started) * 1000:.1f}ms")
        except Exception:
            logger.exception("[Exit] 隐藏窗口失败")
        try:
            from .dependencies import mcp_clients

            exiting_mcp = mcp_clients()
            exiting_mcp.begin_shutdown()
        except Exception:
            logger.exception("[Exit] 无法启动 MCP 回收")

    app.aboutToQuit.connect(_begin_shutdown)
    from .dispatch import install_dispatcher

    install_dispatcher()

    # 注册 Qt 资源文件中的图标 — 在 QApp 就绪后尽快导入
    from .utils import icons_rc  # noqa: F401
    from .utils import icons_light_rc  # noqa: F401

    app.setStyle("Fusion")
    app.setApplicationName("Drifox")
    app.setApplicationDisplayName("Drifox")

    # 🔍 paint 热点采样（源码仓默认开启，打包版默认关闭）：主进程在不操作时
    # 仍高 CPU、native 采样只看到 sipQWidget::paintEvent 看不出具体类时，靠它
    # 按控件类统计 Paint 事件次数。正常只在 DEBUG 留一行；超过 120 次/秒升级
    # 为 WARNING 并点名热点类（完整榜在 DEBUG）。
    # 打包版排障强开：DRIFOX_PAINT_PROFILE=1；关掉：=0；
    # 调窗口：DRIFOX_PAINT_PROFILE_WINDOW=60
    try:
        from .utils.paint_profiler import start as _start_paint_profiler

        _start_paint_profiler()
    except Exception:  # noqa: BLE001 - 诊断设施绝不能阻断启动
        pass

    # 🔬 性能探针内存采样（默认完全关闭，打包版强制不可用）：
    # 仅当 DRIFOX_PERF_PROBE=1 且 DRIFOX_PERF_PROBE_MEM=1 时起后台 daemon 线程，
    # 按 DRIFOX_PERF_PROBE_MEM_MS（默认 2000ms）落一行 RSS 到 .perf_out/。
    # 关闭态 start_mem_sampler() 立即返回 None：不开线程、不建目录、零副作用。
    if perf_probe is not None:
        try:
            perf_probe.start_mem_sampler()
        except Exception:  # noqa: BLE001 - 诊断设施绝不能阻断启动
            pass

    # 🐕 主线程阻塞看门狗：后台线程在阻塞持续期抓主线程栈，指名「让帧后等待」
    # 类警告背后的真正占用者（心跳 QTimer 阻塞期不跳，主线程自证不可能）。
    # 仓库版（源码运行）默认开启；打包版默认关闭：200ms 心跳 QTimer + 50ms
    # 监控线程是常驻开销，生产环境不做观测。打包版排障时 DRIFOX_WATCHDOG=1 强开。
    _watchdog_packaged = getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS")
    _watchdog_forced = os.environ.get("DRIFOX_WATCHDOG", "").strip().lower() in ("1", "true", "on", "yes")
    if not _watchdog_packaged or _watchdog_forced:
        from .utils import main_thread_watchdog

        # 阈值可 env 覆盖（T12 剧本按 200ms 探 500ms 阈下盲区）；非法值回退 500
        try:
            _watchdog_threshold_ms = int(os.environ.get("DRIFOX_WATCHDOG_THRESHOLD_MS", "500"))
        except ValueError:
            _watchdog_threshold_ms = 500
        main_thread_watchdog.install_watchdog(_watchdog_threshold_ms)

    # 🧵/🧹 埋点启动挂载（thread-dumper / gc-gen2 统计）已收拢进
    # plugins.foundation.infra.telemetry.startup（TELEMETRY-1），逐项自带 env 门控。
    from .dependencies import base_startup

    # 🧵 全线程周期 dump（T12/G7）：DRIFOX_CPU_TRACE=1 时每 60s 落一行
    # thread_dump（线程名→栈深），供主线程原生/GIL 等待归因；默认零行为。
    try:
        base_startup.start_thread_dumper()
    except Exception:  # noqa: BLE001 - 诊断设施绝不能阻断启动
        pass

    # 🧹 GC gen2 统计（T11/B5）：DRIFOX_GC_TRACE=1 时注册 gc.callbacks，记录
    # gen2 回收耗时与回收量（长跑 vm 级抖动归因）；默认零注册零行为。
    try:
        base_startup.start_gc_tracer()
    except Exception:  # noqa: BLE001 - 诊断设施绝不能阻断启动
        pass

    # 🎡 SpinBox 滚轮守卫：数字框不再吃滚轮改值（误改要等失焦才落盘，
    # 用户几乎无感）。滚轮转交外层滚动容器，页面照常滚动；插件里的 SpinBox
    # 同在应用级过滤范围内。详见 plugins/qt_frontend/utils/wheel_guard.py。
    from .utils.wheel_guard import install_guard as _install_wheel_guard

    _install_wheel_guard(app)

    # 过滤误标为 Resize 的输入事件。
    from .utils.scrollbar_guard import install_guard as _install_scrollbar_guard

    _install_scrollbar_guard()

    # 🖱️ 按钮点击夺焦守卫：QPushButton/QToolButton 默认带 ClickFocus，鼠标点过
    # 就留下焦点环（浅色主题下的一圈浅蓝描边，2026-11-15 标题栏、2026-11-29
    # 项目托盘二次复发）。FocusIn 时按 reason 释放鼠标/弹层回填的焦点，键盘
    # Tab 焦点照常保留。详见 plugins/qt_frontend/utils/click_focus_guard.py。
    from .utils.click_focus_guard import install_guard as _install_click_focus_guard

    _install_click_focus_guard(app)
    # ⌨️ macOS 原生文本编辑键：Qt5 没有「删到行首/行尾」，QTextEdit/QPlainTextEdit
    # 对 ⌘⌫ 静默忽略、QLineEdit 只删一个词，输入框里只能逐字退格。应用级过滤器
    # 补齐 ⌘⌫/⌘⌦/⌃K/⌥⌦（按视觉行，软换行一致）。详见 plugins/qt_frontend/utils/mac_text_keys.py。
    from .utils.mac_text_keys import install_guard as _install_mac_text_keys
    _install_mac_text_keys(app)
    # [T24] openai 资源预导入**不**在此处启动：预热线程会与主线程随后的
    # main_widget 级联 import 争 Python import 锁，实测拖慢主线程 26%
    # （首窗就绪 1948ms → 1433ms）。现推迟到首窗就绪之后启动，见 _show_popup
    # 内 singleShot(0) 处。预热仅影响首次 LLM 调用快慢，晚启动无正确性代价。

    # ========== 延迟启动的非关键 I/O 操作 ==========
    # 以下操作不阻塞首帧渲染，放到一次性定时器中执行

    # [T24 R4] 日志 + 原生崩溃捕获前置（壳显示后立即执行；幂等）。
    # 背景：setup_logging / faulthandler 原在 _deferred_startup 中（事件循环后），
    # 而 T7 把 main_widget 级联 import 移进了 _show_popup —— 壳已显示但 import
    # 期间（~3s）若崩溃，既无日志也无 dump，构成取证盲窗。现在提前到 tm.show()
    # 之后立即执行；_deferred_startup 中保留同函数调用（幂等，覆盖其它路径）。
    _early_forensics_state = {"done": False}

    def _prepare_log_files():
        # 打包版迁移可能替换目录，完成后才能打开日志文件。整个过程不接触窗口。
        try:
            from .dependencies import base_resources

            base_resources.migrate_app_data_if_needed()
        except Exception:
            logger.exception("[EarlyForensics] migrate_app_data_if_needed 失败")
        try:
            from .dependencies import logging_setup
            from .dependencies import base_paths

            logging_setup.setup_logging(base_paths.get_app_data_dir() / "logs", mem_diag_enabled=MEM_DIAG_ENABLED)
        except Exception:
            # 日志系统自身失败不能拖垮启动，但绝不能静默：2026-10-28 出现
            # POSIX semaphore 耗尽（Errno 28），setup_logging 抛出后被这里的
            # pass 吞掉 → 应用照常运行但零日志，事后完全无证据可查。
            # 落 stderr（打包版由 bootloader 转发）+ 数据目录留痕。
            import traceback

            _tb = traceback.format_exc()
            sys.stderr.write(f"[EarlyForensics] setup_logging 失败:\n{_tb}\n")
            sys.stderr.flush()
            try:
                from .dependencies import base_paths

                _diag = base_paths.get_app_data_dir() / "logs" / "logging_setup_failed.log"
                _diag.parent.mkdir(parents=True, exist_ok=True)
                with open(_diag, "a", encoding="utf-8") as _df:
                    _df.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n{_tb}")
            except Exception:
                pass

    def _setup_early_forensics(*, logs_ready=False):
        """在主线程安装崩溃捕获和 Qt 消息钩子，保留独立启动路径的同步兜底。"""
        if _early_forensics_state["done"]:
            return
        _early_forensics_state["done"] = True
        if not logs_ready:
            _prepare_log_files()
        try:
            from .utils import crash_handler
            from .dependencies import base_paths

            crash_handler.install_crash_handler(base_paths.get_app_data_dir() / "logs")
        except Exception:
            pass

    def _deferred_startup():
        """在事件循环启动后执行的非关键初始化"""
        # 分段计时：本函数整体在主线程串行执行，任一步骤拖慢都会顺延后续步骤
        # （历史上 openai resources 预导入独占 ~4s 无从察觉），逐段打点便于定位
        import time as _time

        _seg_t = _time.perf_counter()

        def _mark(label: str) -> None:
            nonlocal _seg_t
            _now = _time.perf_counter()
            logger.debug(f"[DeferredStartup] {label} 耗时 {(_now - _seg_t) * 1000:.0f}ms")
            _seg_t = _now

        _mark("enter")

        # [T24 R4] 迁移/日志/崩溃捕获已提前到壳显示后（_setup_early_forensics，
        # 见 _show_popup 内调用）。此处保留兜底调用：非 _show_popup 启动路径
        # （如测试直接调 _deferred_startup）仍需保证日志与 faulthandler 就绪；
        # 幂等 → 已执行过则为空操作。
        _setup_early_forensics()
        _mark("early_forensics(fallback)")

        # 同步开机自启注册表状态
        try:
            from .dependencies import startup_manager

            startup_manager.sync_auto_start_from_config()
        except Exception:
            logger.exception("[DeferredStartup] sync_auto_start_from_config 失败")

        # 电源请求属于整个进程。重启恢复偏好，关单个会话窗口不解除其他会话的请求。
        if sys.platform == "win32":
            try:
                from .dependencies import lock_screen_remote
                from .dependencies import base_settings

                remote = lock_screen_remote.get_lock_screen_remote_manager()
                app.aboutToQuit.connect(remote.disable)
                cfg = base_settings()
                if cfg.lock_screen_remote_enabled.value and not remote.enable(lock_now=False)["enabled"]:
                    cfg.set(cfg.lock_screen_remote_enabled, False, save=True)
            except Exception:
                logger.exception("[DeferredStartup] 恢复锁屏远程失败")

        # 备份容量清理（EU-G6）：分治配额，两类备份互不挤占
        # - FileRecorder 备份（高频产物）：独立配额 = backup_limit_mb，排除 deleted/
        # - 删除保护快照（误删后唯一恢复手段）：独立配额 = 总配额 1/4，下限 100MB
        #   ⚠ 派生规则（1/4 + 下限 100MB）刻意如此：共享一个 FIFO 配额会让日常
        #   编辑把快照挤干净 —— 安全功能静默失效，不可接受。
        # - backup_limit_mb <= 0 = 不限（函数内部自处理，无需在此判 0）
        # ⚠️ 必须走后台线程：实测扫盘 + 删除耗时随文件数线性增长
        #   （144 文件 ≈ 87ms；2000 文件 ≈ 800ms；10000 文件 ≈ 11.7s），
        #   主线程同步执行会冻结 UI 十秒级。清理本身无 UI 交互，后台安全。
        def _cleanup_backups() -> None:
            try:
                from .dependencies import sandbox_config
                from .dependencies import file_operation_recorder
                from .dependencies import base_paths

                limit = int(sandbox_config().get("backup_limit_mb") or 0)
                file_operation_recorder.cleanup_backups_partitioned(base_paths.get_app_data_dir() / "backups", limit)
            except Exception:
                logger.exception("[DeferredStartup] 备份容量清理失败")

        try:
            import threading

            _bk_t0 = _time.perf_counter()
            _bk_thread = threading.Thread(target=_cleanup_backups, daemon=True)
            _bk_thread.start()
            logger.debug(
                f"[DeferredStartup] 备份清理已派发后台线程（派发耗时 {(_time.perf_counter() - _bk_t0) * 1000:.1f}ms）"
            )
        except Exception:
            logger.exception("[DeferredStartup] 启动备份清理线程失败")
        _mark("backup_limit_cleanup(dispatch)")

        from .dependencies import rss_sampler as _rss_sampler_service
        from .dependencies import perf_jsonl

        diagnostics = perf_jsonl.env_flag("DRIFOX_HANDLE_TRACE") or perf_jsonl.env_flag("DRIFOX_GOVERNOR_TRACE")
        _rss_sampler_service.rss_sampler.ensure_started(interval_s=3 if diagnostics else 15)

        # 预热纯 Qt 块级渲染器（仅灰度开启时）。
        # [PERF] markdown_block_viewer 已从启动关键路径移除（延迟导入），
        # 开启灰度的实例在这里补热，避免首张 assistant 卡片渲染时抖动 ~340ms。
        try:
            from .dependencies import base_settings

            from .contracts.message_layout import selected_mode

            # 首次解析可能迁移旧版布局配置，避免在点击发送时同步落盘。
            selected_mode()
            if base_settings().qt_message_renderer.value:
                from .widgets.message_card import prewarm_markdown_block_viewer

                prewarm_markdown_block_viewer()
        except Exception:
            logger.exception("[DeferredStartup] prewarm_markdown_block_viewer 失败")

        # 后台同步 models.dev 最新模型元数据（不阻塞 UI）
        def _log_models_dev(result):
            if result is None:
                return
            dynamic_count = sum(len(v) for v in result.provider_models.values())
            logger.info(
                f"[DeferredStartup] models.dev 同步完成: {dynamic_count} 个动态模型, "
                f"from_cache={result.from_cache}, fetched_at={result.fetched_at}"
            )

        try:
            from .dependencies import model_catalog

            # 和窗口共用一次后台刷新，避免重复下载、解析和持有整份目录。
            model_catalog.refresh_dynamic_models_async(on_done=_log_models_dev, join_if_busy=True)
        except Exception:
            logger.exception("[DeferredStartup] 启动 models.dev 后台同步线程失败")

        # [PERF E7] 预热 resolve_context_limit：首次发送该链路实测 96~108ms 尖峰
        # （provider 插件模块加载 + AST 审计 + profile 缓存冷启动），后台预热后
        # 降至 ~48ms（E5 实测）。目的仅是消除首次发送尖峰，不是启动耗时优化：
        # daemon 线程、吞异常，不阻塞/不改序任何启动步骤；取不到模型名就跳过。
        def _prewarm_context_limit():
            try:
                from .dependencies import model_metadata
                from .dependencies import base_settings

                settings = base_settings()
                saved = dict(settings.llm_saved_providers.value or {})
                llm_cfg: dict = {}
                selected = settings.llm_selected_model.value or ""
                if selected and selected in saved and isinstance(saved[selected], dict):
                    llm_cfg = saved[selected]
                elif saved:
                    first = next(iter(saved.values()))
                    if isinstance(first, dict):
                        llm_cfg = first
                if not llm_cfg.get("模型名称"):
                    return
                model_metadata.resolve_context_limit(llm_cfg)
                logger.info("[DeferredStartup] resolve_context_limit 预热完成")
            except Exception:
                logger.debug("[DeferredStartup] resolve_context_limit 预热失败（忽略）")

        try:
            import threading

            threading.Thread(target=_prewarm_context_limit, daemon=True).start()
        except Exception:
            logger.exception("[DeferredStartup] 启动 context-limit 预热线程失败")

        # 崩溃取证自检（仅调试）：DRIFOX_CRASH_TEST=1 时在 faulthandler 安装后
        # 触发真实 SIGSEGV，验证 crash log/WER 链路。正常运行永不设置此变量。
        # ⚠️ 必须在主线程触发：Windows CRT 的 signal handler 只在主线程路由
        # 硬件异常，子线程触发时 faulthandler 不落盘（实测）。
        if os.environ.get("DRIFOX_CRASH_TEST") == "1":
            logger.warning("[CrashHandler] DRIFOX_CRASH_TEST=1，3 秒后触发测试性段错误")
            import faulthandler as _fh

            _fh._sigsegv()

    # 禁用 Qt 的 qFatal 默认行为（abort），改为记录 ERROR 日志
    from loguru import logger as _logger
    from PyQt5.QtCore import QtMsgType, qInstallMessageHandler

    def _qt_message_handler(msg_type, msg_context, msg_text):
        if msg_type == QtMsgType.QtFatalMsg:
            _logger.error(f"[QtFatal] {msg_text}")
        elif msg_type == QtMsgType.QtCriticalMsg:
            _logger.error(f"[QtCritical] {msg_text}")

    qInstallMessageHandler(_qt_message_handler)

    # 全局 Python 异常钩子（兜底）—— [T44] 已提前到模块级安装
    # （_pyqt_exception_hook / _unraisable_hook / _threading_excepthook_hook，
    # 见文件头部「全局异常钩子」段），此处不再重复定义。

    # 禁用默认退出行为
    app.setQuitOnLastWindowClosed(False)

    # ========== 单实例检查 ==========
    from .utils import single_instance
    from .dependencies import startup_probe
    from .dependencies import base_settings

    # [T24 R2] 二次启动 show 请求的接入口必须在拿到单实例锁后**立即**注册。
    # 此前注册在 _show_popup 末尾（首窗 add_window 之后）：T7 把 main_widget
    # 级联 import（~3s）后移到该点之前，窗口期内的二次启动请求会因
    # show_requested 无接收者而静默丢弃（用户感知：双击图标无反应）。
    # 现在改为：锁即注册；窗口未就绪时先记 pending，首窗就绪后补激活。
    _show_window_state: dict = {"window": None, "wanted": False}

    def _activate_window(window):
        """激活窗口：显示 + 置前 + 还原"""
        window.show()
        window.activateWindow()
        window.raise_()
        if window.isMinimized():
            window.showNormal()

    def _on_show_requested():
        """二次启动 show 请求：窗口就绪则激活，未就绪先记 pending（T24 R2）。"""
        win = _show_window_state["window"]
        if win is None:
            _show_window_state["wanted"] = True

            # [T36 P5] pending 超时兜底：首窗构造异常（如渲染环境崩溃）时，
            # 二次启动请求会一直挂在 wanted 上被静默丢弃 → 用户双击图标无反应。
            # 30s 后仍未就绪则清 wanted + 告警（对应 T24 R2 的"窗口期"上限）。
            def _expire_pending() -> None:
                if _show_window_state["window"] is None and _show_window_state["wanted"]:
                    _show_window_state["wanted"] = False
                    logger.warning("[Main] 二次启动 show 请求超时（30s 内首窗未就绪），已放弃")

            QTimer.singleShot(30000, _expire_pending)
            return
        if animation is not None:
            animation.reveal()
        _activate_window(win)

    # 离屏进程的 IPC 名称独立，避免把用户正在使用的窗口唤到前台。
    instance_name = f"Drifox-offscreen-{os.getpid()}" if app.platformName() == "offscreen" else instance
    _guard = single_instance.SingleInstanceGuard(instance_name)
    # 开关关闭时不取锁，允许多实例并行（改动重启生效）
    if base_settings().enable_single_instance.value and not _guard.try_lock():
        _guard.request_show_window()
        _guard.cleanup()
        return

    # [T24 R2] 锁就绪 → 立即接上 show 请求入口，覆盖后续 import 窗口期
    _guard.show_requested.connect(_on_show_requested)

    from .utils.preheat import run_startup_steps, warm_chat_bytecode

    chat_bytecode = warm_chat_bytecode()
    bytecode_deadline = time.monotonic() + 3.0
    animation = None
    try:
        from .startup_animation import start_animation

        animation = start_animation(app, base_settings())
    except Exception:
        logger.exception("[Startup] 启动动画不可用，继续显示原有占位")

    def _prepare_appearance():
        # 外观模式（自动跟随系统）对齐，必须在首次 setTheme 之前：
        # 界面控件首帧深浅由当前主题决定，晚了对不上会先渲染一帧旧配色
        try:
            from .utils.theme_mode import reconcile_on_startup

            reconcile_on_startup()
        except Exception as exc:
            logger.warning(f"外观模式初始化失败: {exc}")

        # 设置控件主题 — 跟随 DriFox 主题的 mode
        from .qt.config import Theme, setTheme, setFontFamilies

        startup_probe.mark("p1a.before_setTheme")
        try:
            from .utils.theme_manager import theme_manager

            if theme_manager.is_light_theme():
                setTheme(Theme.LIGHT)
            else:
                setTheme(Theme.DARK)
        except Exception:
            setTheme(Theme.DARK)
        startup_probe.mark("p1b.after_setTheme")

        from .utils.design_tokens import _get_global_font

        def apply_ui_family():
            from .utils.design_tokens import invalidate_font_cache
            from .utils.appearance import invalidate_font_family_css_cache

            invalidate_font_cache()
            invalidate_font_family_css_cache()
            setFontFamilies([_get_global_font()])

        apply_ui_family()
        base_settings().ui_font_family.valueChanged.connect(apply_ui_family)
        startup_probe.mark("p1c.after_font_config")

        # 注意：不在这里设置 QToolTip/ToolTip 样式，
        # 由 Colors.refresh() 在主题加载后用主题色统一设置。
        # 见 design_tokens.py: Colors.refresh() step 5。
        # 创建并显示窗口
        logger.info("DriFox 启动中...")

        QTimer.singleShot(1, _show_popup)

    _smark("pre_import（单实例/主题/字体）")

    def _show_popup():
        # 多窗口模式已暂时下线：无论配置如何，一律以 Tab 管理器模式启动。
        # 配置项 enable_tab_manager 与 ToolPopupDialog 路径暂保留，便于未来回退。
        settings = base_settings()
        if not settings.enable_tab_manager.value:
            settings.enable_tab_manager.value = True
            settings.save()
            logger.info("检测到多窗口模式配置，已强制修正为 Tab 管理器模式")

        # ── Tab 模式 ──
        from .ui_plugin_registry import UIPluginRegistry  # noqa: F401

        QTimer.singleShot(1, _import_tab_manager)

    def _import_tab_manager():
        from .widgets.tab_manager_window import TabManagerWindow, _apply_window_topmost

        _smark("import_tab_manager")
        QTimer.singleShot(1, lambda: _construct_popup(TabManagerWindow, _apply_window_topmost))

    def _construct_popup(TabManagerWindow, _apply_window_topmost):
        tm = TabManagerWindow.create_instance()
        _smark("tab_manager_create")
        # [体验] 置顶 hint 必须在首次 show 之前应用：setWindowFlags 在窗口已可见时
        # 会销毁并重建 native 窗口，表现为「窗口出现后闪一下（消失又出现）」。
        # 未 show 时改 flags 不触发重建，后续 tm.show() 一次性显示。
        _apply_window_topmost(tm)
        # 批5 壳先行：先显示壳窗口（空态占位「正在准备会话…」）→ 应用级服务启动
        # → 进程级预热（SessionStore/StorageRegistry/内置工具链）→ 首窗构造 → add_window。
        # [PERF 2026-09-14] GatewayService/PluginHostService.ensure_started() 从
        # TabManagerWindow.__init__ 挪到此处：插件发现 + tools/agents/hooks 注册
        # 实测 ~1.1s，不再挡在壳窗口出现之前。时序约束不变：首个 ChatWindow 仍
        # 必须在 ensure_started 之后构造——若先构造首窗，其 _load_all_ui_plugins
        # 会因 pm 未就绪静默 return 且无人重试，主窗口插件内容（卡片/侧边栏/
        # 输入按钮）全部缺失。
        if animation is None:
            tm.show()
        else:
            animation.show_after_playback(tm.show)
        tm.show_boot_placeholder()
        # MCP 非内置源确认条：插件工具直连 MCPClientManager 触发 need_confirm 时
        # 不走设置卡，这里建立全局信号桥让确认条在任何来源下都能弹出。
        try:
            from .widgets.mcp_confirm_bar import install as _install_mcp_confirm_bar

            _install_mcp_confirm_bar()
        except Exception:
            logger.debug("[MCP] 确认条初始化失败", exc_info=True)
        # [T24 R6] 同步重绘一次，让壳在 import 阻塞前真正画出来。
        # show() 是异步的（实际绘制等事件循环的 expose），而紧随其后的
        # main_widget 级联 import 会阻塞主线程 ~3s，期间事件循环不跑 →
        # 窗口始终未绘制（用户看到白屏/空窗而非「正在准备会话…」）。
        # repaint() 强制同步绘制当前帧且**不处理事件队列**：
        # - 方案 a（processEvents）实测会吸入 _deferred_startup 的 singleShot(0)，
        #   使其在 _show_popup 中途重入执行（打断启动时序约束），故不采用；
        # - 方案 b（占位文本前置）实测无效：占位在 show 前后设置都一样，
        #   回调内 paintEvent 根本不被调用（paint 必须等事件循环）。
        # 兜底：repaint 异常不影响启动主流程。
        try:
            tm.repaint()
        except Exception:
            pass
        # 壳首帧先交给 Qt。日志文件打开和数据库初始化留到下一轮。
        tm._opening_database = True
        QTimer.singleShot(1, lambda: _open_store_after_shell(tm))

    def _open_store_after_shell(tm):
        if not tm._opening_database:
            return
        from .utils.preheat import run_startup_io

        # 保持日志 → 崩溃捕获 → 会话库的顺序，文件系统慢时仍可处理绘制和关闭事件。
        def resume():
            if tm._opening_database:
                _open_store_after_logging(tm)

        run_startup_io(tm, _prepare_log_files, resume, resume, name="startup-logging")

    def _open_store_after_logging(tm):
        _setup_early_forensics(logs_ready=True)
        _smark("early_forensics")
        # [T29 C1] 关键分界点：壳可见 + 日志/崩溃捕获已就绪（import 盲窗已消除）。
        # info 级别：普通用户日志即可看到「壳可见 → 首窗就绪」的耗时分布。
        _smark("shell_visible_after_logging" if tm.isVisible() else "shell_prepared_after_logging", level="info")
        from .utils.preheat import open_session_store_async

        def _open_database():
            tm._opening_database = True
            tm.set_boot_status("正在打开会话数据库…")
            open_session_store_async(tm, lambda: _finish_startup(tm), _database_error)

        def _database_error():
            from PyQt5.QtWidgets import QMessageBox

            if not tm._opening_database:
                return
            if animation is not None:
                animation.reveal()
            tm.set_boot_status("会话数据库打开失败")
            choice = QMessageBox.warning(
                tm,
                "无法打开会话数据库",
                "请检查数据目录的读写权限、磁盘空间以及是否有其他程序占用数据库。",
                QMessageBox.Retry | QMessageBox.Close,
                QMessageBox.Retry,
            )
            if choice == QMessageBox.Retry:
                _open_database()
            else:
                app.quit()

        _open_database()

    def _finish_startup(tm):
        # 首窗和延迟任务都必须等数据库就绪。升级期间让 Qt 正常派发绘制与输入事件。
        if not tm._opening_database:
            return
        _smark("session_store_ready", level="info")
        tm.set_boot_status("正在准备会话…")
        _smark("import_services", level="info")
        from .utils.preheat import warm_render_imports

        # 与插件发现重叠。后台只装载不依赖 Qt 的解析模块，控件仍由 GUI 线程创建。
        worker = threading.Thread(target=warm_render_imports, name="render-imports", daemon=True)
        try:
            worker.start()
        except RuntimeError:
            logger.debug("无法预热渲染模块，沿用同步导入", exc_info=True)
        run_startup_steps(tm, _prepare_shell_modules(worker), lambda: _complete_shell(tm))

    def _prepare_shell_modules(worker):
        yield from runtime.steps()
        _smark("app_services_start")
        # 慢磁盘下继续派发事件，不在 GUI 线程等待另一个线程的导入锁。
        while worker.is_alive():
            yield 4
        # 保持消息卡和侧栏的加载次序，在每个耗时模块之后检查同一时间片。
        yield None
        from .widgets import card_render_core  # noqa: F401

        yield None
        from .widgets import card_viewers, webview_pool, history_scene  # noqa: F401

        yield None
        from .widgets import ui_helpers  # noqa: F401

        yield None
        from .widgets import tab_panel  # noqa: F401

        yield None
        from .widgets import workbench_panel  # noqa: F401

        # 字体度量必须在 GUI 线程进行。给冷启动单独的时间片，侧栏构造时复用缓存。
        yield None
        from .widgets.cards.settings.personal_account_row import warmup_avatar_text

        warmup_avatar_text()

    def _complete_shell(tm):
        if not tm._opening_database:
            return
        tm.complete_construction()
        _smark("tab_manager_complete")
        QTimer.singleShot(0, lambda: _prepare_chat(tm))

    def _prepare_chat(tm):
        if not tm._opening_database:
            return
        if chat_bytecode is not None and chat_bytecode.is_alive() and time.monotonic() < bytecode_deadline:
            QTimer.singleShot(8, lambda: _prepare_chat(tm))
            return
        from .utils.preheat import preheat_process_level

        preheat_process_level()
        _smark("preheat_process")
        run_startup_steps(tm, _prepare_chat_widgets(), lambda: _import_chat(tm))

    def _prepare_chat_widgets():
        # 首窗必经的控件按原导入顺序分批加载，类定义和后续构造都留在 GUI 线程。
        from .widgets import bottom_input_area  # noqa: F401

        yield None
        from .widgets import chat_viewport, question_edge_navigator  # noqa: F401

        yield None
        from .widgets.cards.settings import base_settings_card  # noqa: F401

        yield None
        from .widgets.conversation import history_first_paint_mixin  # noqa: F401

        yield None
        from .widgets.conversation import attachment_input_mixin  # noqa: F401

        yield None
        from .widgets.cards.floating import undo_delete_store  # noqa: F401

    def _import_chat(tm):
        if not tm._opening_database:
            return
        # [PERF T7] 巨型 import 后移：main_widget 级联 import（message_card/cards/
        # tab_manager_window/界面控件，历史实测 ~3s）原在顶层，挡住启动壳；
        # 现移到壳显示 + 应用级服务启动 + 进程级预热之后、首窗构造前。
        # 时序安全：WebEngine 已在启动早期预导入；首窗构造本就要求在
        # ensure_started/preheat 之后（见上方时序约束注释），import 与首窗
        # 构造同属此节点，无新增顺序依赖。
        from .main_widget import OpenAIChatToolWindow

        _smark("import_main_widget", level="info")
        run_startup_steps(tm, _prepare_layout_modules(), lambda: _create_chat(tm, OpenAIChatToolWindow))

    def _prepare_layout_modules():
        # 这里只加载内置布局的定义。模块注册、覆盖选择和控件装配仍由原服务负责。
        try:
            from .widgets.modules import bottom_toolbar_module, chat_area_module  # noqa: F401

            yield None
            from .widgets.modules import input_card_module, system_cards_module, title_bar_module  # noqa: F401

            yield None
            from .widgets import ui_composition  # noqa: F401

            yield None
            from .widgets.cards.floating import queue_message_card  # noqa: F401

            yield None
            from .widgets import live_row  # noqa: F401
        except Exception:
            # 插件可以覆盖默认布局。可选模块异常时仍由实际装配路径决定是否需要它。
            logger.debug("[Preheat] 内置布局预热失败，沿用窗口装配路径", exc_info=True)

    def _create_chat(tm, window_class):
        if not tm._opening_database:
            return
        tm._opening_database = False

        chat_window = window_class(tm)
        # 首窗构造时注册了脏会话保存，须先于注销窗口和断开 SessionClient。
        app.aboutToQuit.connect(_teardown_tab_windows)
        chat_window.enable_first_run_guide(_FRESH_INSTALL)
        _smark("first_chat_window", level="info")
        # 启动首窗挂为唯一新建页草稿：左侧标签列表先空着，发送首条消息才生成标签页
        tm.adopt_draft_window(chat_window)
        tm.remove_boot_placeholder()
        tm._mark_first_window_ready()
        if animation is not None:
            animation.desktop_ready()
        startup_probe.dump()
        # openai SDK 不在启动期预导入：build_openai_client 首次构造客户端时
        # 在同一把锁下按固定顺序加载 resources（防多线程首导死锁），
        # 未发起对话前不占常驻内存。

        # 首窗就绪后在后台准备插件和技能索引，首次展示直接复用结果。
        # MCP 传输 SDK 由连接线程按需加载，未启用服务器时无需预热。
        def _preload_heavy_imports():
            # 服务商与上下文已由启动序列加载，窗口只通知宿主准备首屏之后的索引。
            try:
                runtime.prepare_indexes()
            except Exception:
                logger.exception("[Startup] skills 索引预热失败（非致命）")

            # [T11] card_viewers/markdown 级联预热：import 级联下沉后该树退出
            # 启动路径，首卡渲染（首个 ChatWindow 的 markdown 渲染链）时才冷导入。
            # 后台线程预填充 sys.modules，首卡渲染时全命中，不把下沉转嫁为首卡卡顿
            # （照本函数 mcp/skills 预热先例；与主线程 import 在锁上互让，时序上
            # 预热先跑）。
            try:
                from .widgets import card_viewers, webview_pool, history_scene  # noqa: F401
                import markdown  # noqa: F401
            except Exception:
                logger.exception("[Startup] card_viewers/markdown 预导入失败（非致命）")
        QTimer.singleShot(0, lambda: threading.Thread(target=_preload_heavy_imports, daemon=True, name="heavy-import-preload").start())
        # [T24 R2] 窗口就绪 → 登记到共享状态；若 import 窗口期已有二次启动请求
        # （_on_show_requested 记了 pending），此处立即补激活，不再静默丢失。
        _show_window_state["window"] = tm
        if _show_window_state["wanted"]:
            if animation is not None:
                animation.reveal()
            _show_window_state["wanted"] = False
            _activate_window(tm)
        logger.info("DriFox 以 Tab 管理器模式启动（壳先行 + 进程级预热）")

        # 延迟检测上次原生崩溃 dump：主窗口就绪 8s 后逐条以 InfoBar 提示，不抢首帧。
        # 每条 InfoBar 创建成功即重命名 .reported（显示过就改状态），下次启动不再提示。
        def _check_last_crash():
            try:
                from .utils import crash_handler
                from .dependencies import base_settings
                from .dependencies import base_paths

                crash_handler.report_pending_crashes(
                    base_paths.get_app_data_dir() / "logs", enabled=base_settings().crash_notify_on_startup.value, parent=tm
                )
            except Exception:
                logger.exception("[CrashHandler] 检查上次崩溃失败")

        QTimer.singleShot(8000, _check_last_crash)
        from .utils import startup_idle

        startup_idle.StartupFreezeTimer(tm, _freeze_startup_objects, reload_idle_ms=runtime.reload_idle_ms)
        QTimer.singleShot(1500, _preheat_svg_icons)
        QTimer.singleShot(8000, _auto_start_config_sync)
        QTimer.singleShot(0, _deferred_startup)

    # 单实例锁保留到最后一次会话提交完成，避免新实例先读到旧快照。
    from .dependencies import session_records

    # ── M2 修复：全 app 退出（托盘退出等）不走任何 MainWidget.closeEvent ──
    # _quit_application 直接 quit()，TabManagerWindow.cleanup() 从未被执行：
    # 各 tab 的完整清理链（流式中断消息 finalize 收集落库 / backend 收尾 /
    # 桌宠停止）全部跳过，仅靠 _on_app_about_to_quit 的脏会话保存兜底。
    # 此处显式驱动 cleanup()（幂等）：逐窗 close() 走完整 closeEvent 链。
    # 数据库最终提交放到 Qt 所有退出槽执行完之后。
    def _teardown_tab_windows():
        try:
            from .widgets.tab_manager_window import TabManagerWindow

            _tm = TabManagerWindow.get_instance()
            if _tm is not None:
                _tm.cleanup()
                # 正式退出时 close() 仍遵循托盘隐藏语义。让 Qt 最后一轮 DeferredDelete
                # 按父子顺序销毁主窗口，避免把整棵窗口树留到 PyQt 的 atexit 遍历。
                _tm.deleteLater()
        except Exception:
            logger.warning("[M2] 退出时驱动 TabManagerWindow.cleanup 失败", exc_info=True)

    # 在首次会话创建前退出时同样要清理壳窗口。cleanup 会清空单例，重复调用安全。
    def _teardown_unfinished_shell():
        if _show_window_state["window"] is None:
            _teardown_tab_windows()

    app.aboutToQuit.connect(_teardown_unfinished_shell)

    # ── 插件独立弹窗：应用退出统一销毁（随主窗口关闭销毁的生命周期）──
    def _teardown_plugin_windows():
        try:
            from .ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().destroy_all_windows()
        except Exception:
            logger.warning("[M2] 退出时销毁插件独立弹窗失败", exc_info=True)

    app.aboutToQuit.connect(_teardown_plugin_windows)

    # ── 模型刷新服务：退出前停表（后台线程为 daemon，不阻塞退出）──
    def _teardown_model_refresh():
        try:
            from .dependencies import model_discovery

            if model_discovery.ModelRefreshService._instance is not None:
                model_discovery.ModelRefreshService._instance.stop()
        except Exception:
            logger.warning("[M2] 退出时停止模型刷新服务失败", exc_info=True)

    app.aboutToQuit.connect(_teardown_model_refresh)

    # 调度：主窗口先创建 → 再弹窗 → 最后执行延迟启动
    from .utils.preheat import prepare_appearance_async

    QTimer.singleShot(0, lambda: prepare_appearance_async(app, _prepare_appearance))

    # 启动期常驻对象移入永久代（gc.freeze）：全代 GC 的成本与扫描对象数
    # 成正比，本仓启动后 13 万对象全代 10.8ms，用户长时间使用后对象图上
    # 百万级，实测主线程阻塞 524ms（2026-12-13 03:00:15 watchdog，栈顶
    # gc.collect()）。freeze 后同样规模的运行期对象全代 10.8ms → 0.8ms。
    # 延迟 8s 是安全边界：必须晚于首帧与一次全代回收，否则启动期临时对象
    # 会被冻进永久代变成真泄漏。见 plugins/qt_frontend/utils/memory_governor.py。
    def _freeze_startup_objects() -> None:
        try:
            from drifox_zero import turns
            from .utils import memory_governor

            # 版本快照和会话订阅不能进入永久代。已经开始对话时取消本次可选优化。
            if turns.has_sessions() or turns.busy():
                return
            frozen = memory_governor.freeze_startup_objects()
            logger.debug(f"[GC] 启动期常驻对象已 freeze: {frozen} 个")
        except Exception:
            logger.warning("[GC] freeze_startup_objects 失败", exc_info=True)


    # SVG 图标预热：首次 AppIcon.paint 实测 50.8ms（QtSvg 首次加载 +
    # QSvgRenderer 首次解析 SVG），发生在用户第一次点发送/停止按钮时，
    # 表现为「第一次点发送卡一下」。提前渲染一次把成本移到启动后空闲期。
    # ⚠️ 不能放后台线程：QPixmap/QPainter 只能在 GUI 线程使用。
    def _preheat_svg_icons() -> None:
        try:
            from PyQt5.QtCore import Qt
            from PyQt5.QtGui import QColor, QPainter, QPixmap
            from .utils.app_icon import AppIcon

            icon = AppIcon.SEND.icon(color=QColor("#ffffff"))
            pm = QPixmap(23, 23)
            pm.fill(Qt.transparent)
            painter = QPainter(pm)
            try:
                icon.paint(painter, 0, 0, 23, 23)
            finally:
                painter.end()
        except Exception:
            logger.debug("[Startup] SVG 图标预热失败（非致命）", exc_info=True)

    # 首帧后恢复已连接的个人账户，和主窗口恢复路径共用幂等守卫。
    def _auto_start_config_sync():
        try:
            from .dependencies import cloud_settings

            cloud_settings.auto_enable_if_bound()
        except Exception as e:
            logger.warning(f"[DeferredStartup] 自动启用配置同步失败（非致命）: {e}")


    # ── UI 测试服务（默认关）：DRIFOX_UI_TEST_SERVER=host:port 开启（M2）──
    # 开启时 daemon 线程起 JSON-RPC 服务并置 ARM 总闸；打包产物无 tools/，
    # lazy import 失败仅 warning 跳过，不影响主程序。
    _ui_test_addr = os.environ.get("DRIFOX_UI_TEST_SERVER", "")
    if _ui_test_addr:
        try:
            from tools.ui_driver import init_main_caller, setArmed as _ui_test_setArmed
            from tools.ui_test_server.server import start_ui_test_server as _start_ui_test_server

            # _MainCaller 亲和性必须在主线程定型（工作线程构造会导致 queued 请求永不派发）
            init_main_caller()
            _host, _, _port = _ui_test_addr.rpartition(":")
            _ui_test_thread = threading.Thread(
                target=_start_ui_test_server,
                args=(_host or "127.0.0.1", int(_port)),
                daemon=True,
                name="ui-test-server",
            )
            _ui_test_thread.start()
            _ui_test_setArmed(True)
            logger.info(f"[ui-test-server] 已启动 {_ui_test_addr}，ARM 已置位")
        except Exception as exc:  # noqa: BLE001 — 打包态 ImportError / 端口耗尽均跳过
            logger.warning(f"[ui-test-server] 启动失败（跳过）: {exc}")
    # ── UI 测试服务接线结束 ──

    code = app.exec_()
    qt_done = time.perf_counter()
    try:
        if not session_records.SessionStore.mark_clean_shutdown():
            code = code or 1
    except Exception:
        logger.exception("[Exit] 最后一次会话提交失败")
        code = code or 1
    finally:
        _guard.cleanup()
    saved = time.perf_counter()
    if exiting_mcp is not None:
        exiting_mcp.shutdown()
    end = time.perf_counter()
    logger.info(
        f"[Exit] Qt收尾={(qt_done - (exit_started or qt_done)) * 1000:.1f}ms "
        f"最终提交={(saved - qt_done) * 1000:.1f}ms 等待MCP={(end - saved) * 1000:.1f}ms "
        f"合计={(end - (exit_started or qt_done)) * 1000:.1f}ms code={code}"
    )
    sys.exit(code)
