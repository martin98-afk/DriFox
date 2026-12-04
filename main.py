# -*- coding: utf-8 -*-
"""
LLM Chatter 主入口
以独立弹窗模式启动，无需 FluentWindow 框架
"""

import os
import sys
import time
import warnings

# Loguru 创建默认 stderr 输出时即读取此设置。异常栈局部变量可能含模型凭据。
os.environ["LOGURU_DIAGNOSE"] = "NO"

# ========== 启动分段打点：stderr 直写通道（P3）==========
# 盲区补偿：loguru 在 setup_logging（壳显示后才执行，见 _setup_early_forensics）
# 之前未初始化，壳前段（顶层巨型 import / 兼容补丁 / 异常钩子安装）无日志可落。
# 此通道 os.write(2) 直写 stderr，行格式与 main() 内 [StartupMark] 日志行一致，
# 供 T2/T6 启动测量脚本用同一解析规则匹配（不含 fp= 后缀：读 proc_pid_rusage
# 需 ctypes 加载 libSystem，壳前段为诊断引入此开销得不偿失）。
# 守卫与 app.utils._startup_probe.trace_enabled() 同款：源码运行默认开、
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

# ========== 开机自启提权 helper（最早处理，不加载 Qt）==========
# 拨动自启开关时主进程通过 runas 以管理员身份把本进程再次拉起，
# 命令行携带 --configure-auto-start=on|off。helper 写完 HKLM 注册表
# 立即退出，成败通过 --startup-error-file 回传（见 app/utils/startup_manager.py）。
# 必须放在 qfluentwidgets/Qt 导入之前：helper 进程无需也不应加载 GUI 栈。
if os.name == "nt" and any(arg.startswith("--configure-auto-start=") for arg in sys.argv[1:]):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from app.utils.startup_manager import maybe_handle_startup_helper

    sys.exit(maybe_handle_startup_helper(sys.argv[1:]) or 0)

# Windows 版 Fluent 控件加载 NumPy 作图像处理。OpenBLAS 默认给每个工作线程
# 提交约 32 MiB 工作区；聊天界面不做大矩阵乘法。只在宿主首次导入期间给出默认值，
# 显式配置优先，外部工具和插件子进程仍继承用户原有环境。
_blas_thread_options = ("OPENBLAS_NUM_THREADS", "OPENBLAS_DEFAULT_NUM_THREADS", "GOTO_NUM_THREADS", "OMP_NUM_THREADS")
_limit_ui_blas = sys.platform == "win32" and not any(key in os.environ for key in _blas_thread_options)
if _limit_ui_blas:
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
try:
    from qfluentwidgets import setFontFamilies
finally:
    if _limit_ui_blas:
        del os.environ["OPENBLAS_NUM_THREADS"]

warnings.filterwarnings("ignore")
_startup_mark_stderr("shell_qfluentwidgets_import")

# TLS 根证书兜底：打包环境默认 CA 路径可能失效，导致进程内所有 HTTPS/wss
# 校验失败（飞书 WS 长连接即挂、urllib 报 self-signed certificate in chain）。
# 必须早于任何网络库 import，也早于业务代码里任何 ssl.create_default_context()；
# 幂等且不覆盖用户显式配置，详见 app/utils/ca_bundle.py。
try:
    from app.utils.ca_bundle import ensure_ca_bundle as _ensure_ca_bundle

    _ensure_ca_bundle()
except Exception:
    pass

# 内存治理(#21)：禁用 pypinyin 对 PINYIN_DICT/PHRASES_DICT 的二次 .copy()，省 ~一半拼音库内存
# 必须在任何 pypinyin 相关 import 之前设置（main.py 为进程启动最早期入口）
os.environ.setdefault("PYPINYIN_NO_DICT_COPY", "1")
os.environ["PYTHONIOENCODING"] = "utf-8"

# ========== 渲染配置 → 环境变量（QtWebEngine 首次初始化前一次性生效）==========
# 原 main.py 硬编码的 QT_OPENGL / QT_ANGLE_PLATFORM / QTWEBENGINE_CHROMIUM_FLAGS
# 已配置化：设置界面「渲染与性能」→ app.config [Render] 组，重启生效。
# app/utils/render_env.py 在 Qt 加载前裸 JSON 读取该组并换算环境变量，档位语义、
# 旧检测链（DRIFOX_SOFTWARE_RENDER / DRIFOX_ENABLE_WEBGL → ~/.drifox 标记文件）、
# 外部环境变量优先（setdefault）与平台限定（macOS 强设 d3d11 黑屏）见其模块注释。
# 返回值里还有两个「Qt 属性类」设置（AA_UseOpenGLES / AA_ShareOpenGLContexts）：
# 它们不是环境变量，只能在 QApplication 创建前 setAttribute，故由 main() 取用。
from app.utils.render_env import apply_render_env, default_config_path

RENDER_SETTINGS = apply_render_env(default_config_path())
_startup_mark_stderr("shell_render_env")

# ========== [C2] 数据迁移前置 ==========
# 原在壳显示后的 _setup_early_forensics 内执行（保留幂等二次调用）。迁移必须先于后续任何数据目录 I/O
# （渲染配置、日志、会话库），避免迁移期间读到旧路径。失败不阻断启动（forensics 二次调用兜底）。
try:
    from app.utils.utils import migrate_app_data_if_needed

    migrate_app_data_if_needed()
except Exception:
    pass
_startup_mark_stderr("shell_migrate_app_data")
_FRESH_INSTALL = not os.path.isfile(default_config_path())

# 防御：QSG_RHI* 残留会让场景图走 RHI D3D11 合成，WebEngine 的 GL 纹理接不上 → 整块黑。
for _env_key in ("QSG_RHI", "QSG_RHI_BACKEND"):
    os.environ.pop(_env_key, None)


# ========== qfluentwidgets RoundMenu 缺陷补丁 ==========
# 上游 removeAction 只清 item 属性、不断开 changed 信号，退出清理期偶发
# AttributeError（menu.py:764 item 为 None）。必须早于任何菜单实例化，
# 机理与调用时机见 app/core/infra/qfluentwidgets_compat.py。
try:
    from app.core.infra.qfluentwidgets_compat import patch_qfluentwidgets_menu

    patch_qfluentwidgets_menu()
except Exception:
    pass


# ========== 全局异常钩子（T44 提前安装）==========
# 原版安装在 _deferred_startup（主窗就绪后），启动早期（巨型 import / QApplication
# 创建 / 首窗构造期）存在未兜窗口：PyQt5.15 槽内裸异常默认 fastfail（T42 实测），
# 唯一救生索是 excepthook 被显式覆盖。现提前到 import 段后立即安装，三个钩子：
#   sys.excepthook        主线程未捕获异常
#   sys.unraisablehook    __del__ 中的被忽略异常
#   threading.excepthook  子线程未捕获异常（chat_worker/subagent_worker 等，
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
# 设为 False 可禁用所有 [MEM] 诊断日志和 mem_diag.log 文件
# 关闭后 Worker 内也不再执行内存快照和自适应 GC 日志
MEM_DIAG_ENABLED = False

# 同步给 Worker（Worker 读取 MEM_DIAG 环境变量）
if MEM_DIAG_ENABLED:
    os.environ["MEM_DIAG"] = "1"
else:
    os.environ.pop("MEM_DIAG", None)  # 不设任何值，Worker 默认启用

# ========== tracemalloc 深度追踪 ==========
# 当 MEM_DIAG_ENABLED=True 且需要定位具体内存分配热点时，设为 True
# 会增加运行时开销，仅在排查时开启
# 可通过命令行 MEM_TRACE=1 python main.py 临时覆盖
MEM_TRACE_ENABLED = False
if MEM_TRACE_ENABLED:
    os.environ["MEM_TRACE"] = "1"
else:
    os.environ.pop("MEM_TRACE", None)

# 添加项目根目录到 Python 路径
project_root = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, project_root)

# ========== 崩溃捕获（VEH → minidump + C 栈，仅 Windows）==========
# Intel 核显驱动崩溃发生在 native 层，Python traceback 看不到调用链；
# 此捕获器在致命异常时自动落 logs/crash/*.dmp + 模块!RVA 级 C 栈日志。
# 回退：DRIFOX_NO_VEH=1 跳过安装。确认驱动修复稳定后可移除本段。
if os.name == "nt":
    try:
        from app.utils.veh_minidump import install as _install_veh

        _install_veh()
    except Exception:
        pass  # 捕获器失败绝不阻塞启动


def _maybe_create_webengine_preheat(app) -> None:
    """[PERF L4] 首帧后缓拉 WebEngine 预热视图（与真实渲染互斥）。

    原行为：_deferred_startup 启动期立即创建隐藏 QWebEngineView——Chromium
    子进程拉起 + GPU 上下文 + 15-30MB 空白 renderer，启动内存峰值直接垫高
    （-60~90MB 量级）且与首帧渲染争 CPU。
    新行为：首窗 show 后 1.5s 才创建。互斥规则：
    - 真实渲染（欢迎卡/首条消息）先发生：任意 QWebEngineView 实例已存在 →
      Chromium 基础设施已就绪，预热目的已达成 → 跳过创建
    - 预热先创建：真实渲染复用同一 Chromium 基础设施（browser process 级
      共享），两者互不冲突
    保底语义不变：空闲时仍预热，消除首次 WebEngine 卡顿的目的保留。5s 后仍
    销毁空白 renderer（无保留价值），释放时机从创建时刻顺延。
    """
    try:
        from loguru import logger

        from PyQt5.QtCore import QTimer
        from PyQt5.QtWebEngineWidgets import QWebEngineView
        from PyQt5.QtWidgets import QApplication

        # 互斥检测：真实渲染已发生（任意 WebEngineView 实例在册）→ 跳过
        if any(isinstance(w, QWebEngineView) for w in QApplication.allWidgets()):
            logger.info("[DeferredStartup] 检测到真实 WebEngine 视图已存在，预热跳过（互斥）")
            return

        _preheat_view = QWebEngineView()
        _preheat_view.setHtml("<html><body></body></html>")
        _preheat_view.hide()
        # 保持引用，防止 GC 回收导致进程退出
        app._preheat_webengine = _preheat_view

        # [MEM] 预热完成后销毁视图本身：Chromium 基础设施（browser process /
        # profile）此时已初始化完毕且随 app 级 profile 常驻，空白 renderer
        # 约占 15-30MB 无保留价值。延时 5s（自创建时刻起）。
        def _release_preheat():
            try:
                _preheat_view.deleteLater()
                app._preheat_webengine = None
            except Exception:
                pass

        QTimer.singleShot(5000, _release_preheat)
        logger.debug("[DeferredStartup] WebEngine 预热视图已创建（首帧后 1.5s 缓拉，5s 后释放）")
    except Exception:
        logger.exception("[DeferredStartup] WebEngine 预热失败（非致命）")


def main():
    """启动 LLM Chatter"""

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
        from app.core.infra.telemetry import perf_probe as _perf_probe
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
            from app.utils._startup_probe import footprint_mb, trace_enabled

            if trace_enabled():
                msg += f" fp={footprint_mb():.0f}MB"
        except Exception:
            pass
        if level == "info":
            logger.info(msg)
        else:
            logger.debug(msg)
        # [PERF PROBE] 探针开启时把同一分段耗时写入 JSONL（默认关闭零开销：
        # record_span 关闭态首行直接 return，不做 perf_counter / 不建目录）。
        if _perf_probe is not None:
            try:
                _perf_probe.record_span(f"startup.{label}", (_now - _sm_seg) * 1000.0)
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
    # OpenGL 走 ANGLE(D3D11)：绕开 Intel OpenGL ICD 缺陷路径（见文件顶部说明）。
    # 必须在 QApplication 与 WebEngine 导入之前设置。
    # 由 RenderBackend 推导（见 render_env.compute_settings）：hardware / software
    # 走 ANGLE 才需要；software_gl 是 Mesa llvmpipe 桌面 GL 兜底档，强制 ES 反而
    # 与「最慢最稳」的初衷冲突 —— 故该档位下不设这个属性。
    if RENDER_SETTINGS.get("use_open_gles", True):
        QApplication.setAttribute(Qt.AA_UseOpenGLES)
    # [MEM] 共享 GL 上下文：默认每个 QWebEngineView 会创建自己的 OpenGL 上下文，
    # 并发对话下 40+ 张消息卡 = 40+ 个独立上下文，每个都要独立的命令缓冲与合成
    # 表面后备存储。开启后所有 view 复用同一上下文，per-view 常驻开销下降
    # （实测 12 个 view 总增量 250MB → 218MB，约 -12.7%）。
    # 必须在 QApplication 创建之前设置（benchmarks/README.md 同样要求此项）。
    # [Render] ShareGLContexts 可关：多卡共用上下文被怀疑与卡片/图表闪烁相关，
    # 出问题时关掉即可验证是否由它引起。
    if RENDER_SETTINGS.get("share_gl_contexts", True):
        QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)

    # ========== 导入可能触发 WebEngine 的模块（在 QApplication 创建之前）==========
    # 必须在 QApplication 创建之前导入所有 QWebEngine 类，
    # 否则后续模块（如 message_card.py）中延迟导入会导致：
    #   ImportError: QtWebEngineWidgets must be imported before a QCoreApplication instance is created
    from PyQt5.QtWebEngineWidgets import QWebEngineView, QWebEnginePage, QWebEngineSettings  # noqa: F401

    # 创建应用 — 尽早创建 QApplication，让 Qt 事件循环尽快就绪
    app = QApplication(sys.argv)

    # 注册 Qt 资源文件中的图标 — 在 QApp 就绪后尽快导入
    from app.utils import icons_rc  # noqa: F401
    from app.utils import icons_light_rc  # noqa: F401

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
        from app.utils.paint_profiler import start as _start_paint_profiler

        _start_paint_profiler()
    except Exception:  # noqa: BLE001 - 诊断设施绝不能阻断启动
        pass

    # 🔬 性能探针内存采样（默认完全关闭，打包版强制不可用）：
    # 仅当 DRIFOX_PERF_PROBE=1 且 DRIFOX_PERF_PROBE_MEM=1 时起后台 daemon 线程，
    # 按 DRIFOX_PERF_PROBE_MEM_MS（默认 2000ms）落一行 RSS 到 .perf_out/。
    # 关闭态 start_mem_sampler() 立即返回 None：不开线程、不建目录、零副作用。
    if _perf_probe is not None:
        try:
            _perf_probe.start_mem_sampler()
        except Exception:  # noqa: BLE001 - 诊断设施绝不能阻断启动
            pass

    # 🛡️ InfoBar 系统级守卫：死壳清洗 + notify 主线程投递桥预热。
    # 只在 GUI 分支装（qfluentwidgets 仅 GUI 需要）；CLI 不加载。
    # 背景：后台线程直弹 InfoBar 被析构后 manager 列表留死壳，新 InfoBar
    # 弹出时 _pos 遍历死壳崩溃（2026-10-24，详见 app/utils/info_bar_guard.py）。
    from app.utils.info_bar_guard import install_guard as _install_info_bar_guard

    _install_info_bar_guard()

    # 🐕 主线程阻塞看门狗：后台线程在阻塞持续期抓主线程栈，指名「让帧后等待」
    # 类警告背后的真正占用者（心跳 QTimer 阻塞期不跳，主线程自证不可能）。
    # 仓库版（源码运行）默认开启；打包版默认关闭：200ms 心跳 QTimer + 50ms
    # 监控线程是常驻开销，生产环境不做观测。打包版排障时 DRIFOX_WATCHDOG=1 强开。
    _watchdog_packaged = getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS")
    _watchdog_forced = os.environ.get("DRIFOX_WATCHDOG", "").strip().lower() in ("1", "true", "on", "yes")
    if not _watchdog_packaged or _watchdog_forced:
        from app.utils.main_thread_watchdog import install_watchdog as _install_watchdog

        # 阈值可 env 覆盖（T12 剧本按 200ms 探 500ms 阈下盲区）；非法值回退 500
        try:
            _watchdog_threshold_ms = int(os.environ.get("DRIFOX_WATCHDOG_THRESHOLD_MS", "500"))
        except ValueError:
            _watchdog_threshold_ms = 500
        _install_watchdog(_watchdog_threshold_ms)

    # 🧵/🧹 埋点启动挂载（thread-dumper / gc-gen2 统计）已收拢进
    # app.core.infra.telemetry.startup（TELEMETRY-1），逐项自带 env 门控。
    from app.core.infra.telemetry.startup import start_gc_tracer, start_thread_dumper

    # 🧵 全线程周期 dump（T12/G7）：DRIFOX_CPU_TRACE=1 时每 60s 落一行
    # thread_dump（线程名→栈深），供主线程原生/GIL 等待归因；默认零行为。
    try:
        start_thread_dumper()
    except Exception:  # noqa: BLE001 - 诊断设施绝不能阻断启动
        pass

    # 🧹 GC gen2 统计（T11/B5）：DRIFOX_GC_TRACE=1 时注册 gc.callbacks，记录
    # gen2 回收耗时与回收量（长跑 vm 级抖动归因）；默认零注册零行为。
    try:
        start_gc_tracer()
    except Exception:  # noqa: BLE001 - 诊断设施绝不能阻断启动
        pass

    # 🎡 SpinBox 滚轮守卫：数字框不再吃滚轮改值（误改要等失焦才落盘，
    # 用户几乎无感）。滚轮转交外层滚动容器，页面照常滚动；插件里的 SpinBox
    # 同在应用级过滤范围内。详见 app/utils/wheel_guard.py。
    from app.utils.wheel_guard import install_guard as _install_wheel_guard

    _install_wheel_guard(app)

    # 🧯 qfluentwidgets ScrollBar 事件类型混淆守卫：底层合成事件可能出现
    # 「动态类型 QWheelEvent + type=Resize」的错位对象，库内 eventFilter
    # 直接 e.size() 会崩（2026-11-02 两连发）。详见 app/utils/scrollbar_guard.py。
    from app.utils.scrollbar_guard import install_guard as _install_scrollbar_guard

    _install_scrollbar_guard()

    # 🖱️ 按钮点击夺焦守卫：QPushButton/QToolButton 默认带 ClickFocus，鼠标点过
    # 就留下焦点环（浅色主题下的一圈浅蓝描边，2026-11-15 标题栏、2026-11-29
    # 项目托盘二次复发）。FocusIn 时按 reason 释放鼠标/弹层回填的焦点，键盘
    # Tab 焦点照常保留。详见 app/utils/click_focus_guard.py。
    from app.utils.click_focus_guard import install_guard as _install_click_focus_guard

    _install_click_focus_guard(app)
    # 🪟 MaskDialog 关闭兜底：qfluentwidgets 的 done() 把真正的关闭推迟到淡出
    # 动画 finished；effect 被替换或 done 被重入打断时该信号永不发射，QDialog.done
    # 不执行 → exec_ 不返回、窗口保持模态，表现为「按钮点不动、遮罩也点不掉」。
    # 兜底保证 400ms 内一定收尾。详见 app/utils/mask_dialog_guard.py。
    from app.utils.mask_dialog_guard import install_guard as _install_mask_dialog_guard

    _install_mask_dialog_guard()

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

    def _setup_early_forensics():
        """启用日志与 faulthandler（幂等）。

        顺序：数据迁移 → 日志 → 崩溃捕获。迁移必须先于日志——打包版迁移会
        rmtree 目标目录后重建，若日志先开，句柄会指向被删除的文件。
        """
        if _early_forensics_state["done"]:
            return
        _early_forensics_state["done"] = True
        try:
            from app.utils.utils import migrate_app_data_if_needed

            migrate_app_data_if_needed()
        except Exception:
            logger.exception("[EarlyForensics] migrate_app_data_if_needed 失败")
        try:
            from app.core.infra.logging_setup import setup_logging
            from app.utils.utils import get_app_data_dir

            setup_logging(get_app_data_dir() / "logs", mem_diag_enabled=MEM_DIAG_ENABLED)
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
                from app.utils.utils import get_app_data_dir

                _diag = get_app_data_dir() / "logs" / "logging_setup_failed.log"
                _diag.parent.mkdir(parents=True, exist_ok=True)
                with open(_diag, "a", encoding="utf-8") as _df:
                    _df.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n{_tb}")
            except Exception:
                pass
        try:
            from app.core.infra.crash_handler import install_crash_handler
            from app.utils.utils import get_app_data_dir

            install_crash_handler(get_app_data_dir() / "logs")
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
            from app.utils.startup_manager import sync_auto_start_from_config

            sync_auto_start_from_config()
        except Exception:
            logger.exception("[DeferredStartup] sync_auto_start_from_config 失败")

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
                from app.tools.sandbox import SandboxConfig
                from app.utils.file_operation_recorder import cleanup_backups_partitioned
                from app.utils.utils import get_app_data_dir

                limit = int(SandboxConfig.get_instance().get("backup_limit_mb") or 0)
                cleanup_backups_partitioned(get_app_data_dir() / "backups", limit)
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

        # 初始化共享 WebEngine Profile（轻量，不启动 Chromium 进程）
        # [PERF] 从主线程关键路径移到这里，首帧不再阻塞
        try:
            from app.core.infra.webengine_profile import init_shared_web_profile

            init_shared_web_profile(parent=app)
        except Exception:
            logger.exception("[DeferredStartup] init_shared_web_profile 失败")
        _mark("init_shared_web_profile")

        # 启动后台 RSS 采样器：把 psutil 进程表遍历从主线程搬走。
        # 采样结果供 B4 强回收阈值判定使用（原为每 content chunk 同步采样，
        # 单次 20-80ms，是流式卡顿主因之一）。
        try:
            from app.core.infra.rss_sampler import rss_sampler

            rss_sampler.ensure_started()
        except Exception:
            logger.exception("[DeferredStartup] rss_sampler 启动失败（降级为同步采样）")

        # 预热纯 Qt 块级渲染器（仅灰度开启时）。
        # [PERF] markdown_block_viewer 已从启动关键路径移除（延迟导入），
        # 开启灰度的实例在这里补热，避免首张 assistant 卡片渲染时抖动 ~340ms。
        try:
            from app.utils.config import Settings

            if Settings.get_instance().qt_message_renderer.value:
                from app.widgets.message_card import prewarm_markdown_block_viewer

                prewarm_markdown_block_viewer()
        except Exception:
            logger.exception("[DeferredStartup] prewarm_markdown_block_viewer 失败")

        # [PERF L4] 预热 WebEngine Chromium 进程：原实现启动期即创建隐藏
        # QWebEngineView（Chromium 子进程拉起 + GPU 上下文 + 15-30MB 空白
        # renderer），启动内存峰值直接垫高且与首帧渲染争 CPU。改首窗 show 后
        # 1.5s 缓拉；真实渲染（欢迎卡/首条消息）先行则跳过（互斥——预热目的
        # 已达成），预热先创建时真实渲染复用同一 Chromium 基础设施，互不冲突。
        # 保底语义不变：空闲时仍预热，消除首次 WebEngine 卡顿的目的保留。
        QTimer.singleShot(1500, lambda: _maybe_create_webengine_preheat(app))
        _mark("webengine_preheat(deferred 1.5s)")

        # 后台同步 models.dev 最新模型元数据（不阻塞 UI）
        def _sync_models_dev():
            try:
                from app.core.modelmeta.models_dev_sync import load_dynamic_models

                result = load_dynamic_models()
                dynamic_count = sum(len(v) for v in result.provider_models.values())
                logger.info(
                    f"[DeferredStartup] models.dev 同步完成: {dynamic_count} 个动态模型, "
                    f"from_cache={result.from_cache}, fetched_at={result.fetched_at}"
                )
            except Exception:
                logger.exception("[DeferredStartup] models.dev 同步失败")

        try:
            import threading

            threading.Thread(target=_sync_models_dev, daemon=True).start()
        except Exception:
            logger.exception("[DeferredStartup] 启动 models.dev 后台同步线程失败")

        # [PERF E7] 预热 resolve_context_limit：首次发送该链路实测 96~108ms 尖峰
        # （provider 插件模块加载 + AST 审计 + profile 缓存冷启动），后台预热后
        # 降至 ~48ms（E5 实测）。目的仅是消除首次发送尖峰，不是启动耗时优化：
        # daemon 线程、吞异常，不阻塞/不改序任何启动步骤；取不到模型名就跳过。
        def _prewarm_context_limit():
            try:
                from app.core.modelmeta.model_capabilities import resolve_context_limit
                from app.utils.config import Settings

                settings = Settings.get_instance()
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
                resolve_context_limit(llm_cfg)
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
    from app.core.infra.single_instance import SingleInstanceGuard
    from app.utils._startup_probe import dump as _probe_dump, mark as _probe
    from app.utils.config import Settings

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
        _activate_window(win)

    # 离屏进程的 IPC 名称独立，避免把用户正在使用的窗口唤到前台。
    instance_name = f"Drifox-offscreen-{os.getpid()}" if app.platformName() == "offscreen" else "Drifox"
    _guard = SingleInstanceGuard(instance_name)
    # 开关关闭时不取锁，允许多实例并行（改动重启生效）
    if Settings.get_instance().enable_single_instance.value and not _guard.try_lock():
        _guard.request_show_window()
        _guard.cleanup()
        return

    # [T24 R2] 锁就绪 → 立即接上 show 请求入口，覆盖后续 import 窗口期
    _guard.show_requested.connect(_on_show_requested)

    # 外观模式（自动跟随系统）对齐，必须在首次 setTheme 之前：
    # qfluentwidgets 首帧深浅由当前主题决定，晚了对不上会先渲染一帧旧配色
    try:
        from app.utils.theme_mode import reconcile_on_startup

        reconcile_on_startup()
    except Exception as exc:
        logger.warning(f"外观模式初始化失败: {exc}")

    # 设置 qfluentwidgets 主题 — 跟随 DriFox 主题的 mode
    from qfluentwidgets import Theme, setTheme

    _probe("p1a.before_setTheme")
    try:
        from app.utils.theme_manager import theme_manager

        if theme_manager.is_light_theme():
            setTheme(Theme.LIGHT)
        else:
            setTheme(Theme.DARK)
    except Exception:
        setTheme(Theme.DARK)
    _probe("p1b.after_setTheme")

    from app.utils.config import Settings
    from app.utils.design_tokens import _get_global_font

    def apply_ui_family():
        from app.utils.design_tokens import invalidate_font_cache
        from app.utils.utils import invalidate_font_family_css_cache

        invalidate_font_cache()
        invalidate_font_family_css_cache()
        setFontFamilies([_get_global_font()])

    apply_ui_family()
    Settings.get_instance().ui_font_family.valueChanged.connect(apply_ui_family)
    _probe("p1c.after_font_config")

    # 注意：不在这里设置 QToolTip/ToolTip 样式，
    # 由 Colors.refresh() 在主题加载后用主题色统一设置。
    # 见 design_tokens.py: Colors.refresh() step 5。
    # 创建并显示窗口
    logger.info("LLM Chatter 启动中...")

    from PyQt5.QtWidgets import QWidget

    _smark("pre_import（单实例/主题/字体）")

    class FakePage(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = Settings.get_instance()

        def isActiveWindow(self):
            return True

        @property
        def workflow_name(self):
            return "standalone_llm_chatter"

        @property
        def global_variables_changed(self):
            class FakeSignal:
                def connect(self, *args, **kwargs):
                    pass

            return FakeSignal()

        def setUpdatesEnabled(self, enabled):
            pass

        def update(self):
            pass

        def show_splitter(self):
            pass

        def hide_splitter(self):
            pass

    fake_page = FakePage()
    _smark("fake_page")

    def _show_popup():
        from app.utils.config import Settings

        # 多窗口模式已暂时下线：无论配置如何，一律以 Tab 管理器模式启动。
        # 配置项 enable_tab_manager 与 ToolPopupDialog 路径暂保留，便于未来回退。
        settings = Settings.get_instance()
        if not settings.enable_tab_manager.value:
            settings.enable_tab_manager.value = True
            settings.save()
            logger.info("检测到多窗口模式配置，已强制修正为 Tab 管理器模式")

        # ── Tab 模式 ──
        from app.widgets.tab_manager_window import TabManagerWindow, _apply_window_topmost

        _smark("import_tab_manager")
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
        tm.show()
        tm.show_boot_placeholder()
        # MCP 非内置源确认条：插件工具直连 MCPClientManager 触发 need_confirm 时
        # 不走设置卡，这里建立全局信号桥让确认条在任何来源下都能弹出。
        try:
            from app.widgets.mcp_confirm_bar import install as _install_mcp_confirm_bar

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
        # [T24 R4] 壳已可见 → 立即启用日志与崩溃捕获，缩小 import 期的取证盲窗
        _setup_early_forensics()
        _smark("early_forensics")
        # [T29 C1] 关键分界点：壳可见 + 日志/崩溃捕获已就绪（import 盲窗已消除）。
        # info 级别：普通用户日志即可看到「壳可见 → 首窗就绪」的耗时分布。
        _smark("shell_visible_after_logging", level="info")
        from app.core.services.plugin_host_service import PluginHostService

        _smark("import_services", level="info")
        # IM 网关服务由 system-im 插件在其 ui 组件加载时自行启动（受设置卡总开关约束），
        # 宿主不再直接拉取。
        PluginHostService.get_instance().ensure_started()
        _smark("app_services_start")
        # perf(startup): 两阶段构造阶段二：壳已可见（show+repaint 已画占位），此处
        # 同步补建 TabPanel/容器树/signals/workbench（~400ms）。必须在首窗构造前
        # 完成（add_window 同拍消费 UI 树，singleShot 会时序倒挂）；放 ensure_started
        # 之后让「壳+占位」窗口最大化（服务启动期用户可见稳定反馈）。
        tm.complete_construction()
        _smark("tab_manager_complete")
        from app.utils.preheat import preheat_process_level

        preheat_process_level()
        _smark("preheat_process")
        # [PERF T7] 巨型 import 后移：main_widget 级联 import（message_card/cards/
        # tab_manager_window/qfluentwidgets，历史实测 ~3s）原在顶层，挡住启动壳；
        # 现移到壳显示 + 应用级服务启动 + 进程级预热之后、首窗构造前。
        # 时序安全：WebEngine 已在启动早期预导入；首窗构造本就要求在
        # ensure_started/preheat 之后（见上方时序约束注释），import 与首窗
        # 构造同属此节点，无新增顺序依赖。
        from app.main_widget import OpenAIChatToolWindow

        _smark("import_main_widget", level="info")
        chat_window = OpenAIChatToolWindow(fake_page)
        chat_window.enable_first_run_guide(_FRESH_INSTALL)
        _smark("first_chat_window", level="info")
        tm.add_window(chat_window)
        tm.remove_boot_placeholder()
        tm._mark_first_window_ready()
        _probe_dump()
        # [T24] openai 资源预导入推迟到此处（原在 QApp 就绪处）：预热线程的
        # 串行 import 与主线程 main_widget 级联 import 争 Python import 锁，
        # 实测拖慢主线程 26%。singleShot(0) 保证不阻塞首帧后的第一次交互；
        # 预热失败不得阻塞启动。
        def _preload_openai_resources():
            try:
                from app.utils.http_client import preload_openai_resources_async

                preload_openai_resources_async()
                logger.debug("[Startup] openai resources 子模块预导入已转后台线程（首窗就绪后）")
            except Exception:
                logger.exception("[Startup] openai resources 预导入失败（非致命）")

        # 已配置模型的窗口保留首条消息预热。空配置时由首次构造客户端的
        # worker 通过同一把锁加载 SDK，浏览历史无需常驻端点模型。
        if Settings.get_instance().llm_saved_providers.value:
            QTimer.singleShot(0, _preload_openai_resources)

        # 首窗就绪后在后台准备插件和技能索引，首次展示直接复用结果。
        # MCP 传输 SDK 由连接线程按需加载，未启用服务器时无需预热。
        def _preload_heavy_imports():
            # provider 插件 warmup：plugin_host 的 register_async 通道 delay 2s，
            # 窗口 deferred 段的 _load_model_configs 更早消费 provider_default_config
            # → ensure_loaded 首调落在主线程，冷加载全部 provider 插件 ~500ms
            # （MainThreadWatchdog 实证 2026-10-30 19:52:04）。此处提前后台加载，
            # 与该通道经 ensure_loaded 的 _loading/_load_done 互斥语义协调，
            # 谁先到谁加载，后到者等待或直接命中 _warmup_done。
            try:
                from app.plugins.registries.provider_registry import ProviderRegistry

                ProviderRegistry.get_instance().ensure_loaded()
            except Exception:
                logger.exception("[Startup] provider 插件预热失败（非致命）")
            # perf: (#6b) 上下文组件预热：context_tiers / budget_resolvers 是对话
            # 主链路依赖（tier 截断），原在 UI 装载段主线程同步扫（~0.5s，
            # MainThreadWatchdog 实证）。迁到本预热线程提前扫，装载段改为
            # wait_done 等待（常态秒回）；与装载段调用经 _warmup_component_done
            # Event 互斥，谁先到谁扫。
            try:
                from app.plugins.loaders.runtime_component_loader import warmup_component

                warmup_component("context_tiers")
                warmup_component("budget_resolvers")
            except Exception:
                logger.exception("[Startup] 上下文组件预热失败（非致命）")
            # skills 索引预热仅在 PluginManager 已初始化时做：未初始化时
            # get_local_skills 只能扫到 fallback 路径，写入的残缺缓存会被
            # 后续 key（含插件目录）判 miss，预热白做还污染 key TTL。
            try:
                from app.plugins.managers.plugin_manager import PluginManager

                if PluginManager.get_instance().is_initialized():
                    from app.utils.utils import get_local_skills

                    get_local_skills()
            except Exception:
                logger.exception("[Startup] skills 索引预热失败（非致命）")

            # [T11] card_viewers/markdown 级联预热：import 级联下沉后该树退出
            # 启动路径，首卡渲染（首个 ChatWindow 的 markdown 渲染链）时才冷导入。
            # 后台线程预填充 sys.modules，首卡渲染时全命中，不把下沉转嫁为首卡卡顿
            # （照本函数 mcp/skills 预热先例；与主线程 import 在锁上互让，时序上
            # 预热先跑）。
            try:
                import app.widgets.card_viewers  # noqa: F401
                import markdown  # noqa: F401
            except Exception:
                logger.exception("[Startup] card_viewers/markdown 预导入失败（非致命）")
        QTimer.singleShot(0, lambda: threading.Thread(target=_preload_heavy_imports, daemon=True, name="heavy-import-preload").start())
        # [T24 R2] 窗口就绪 → 登记到共享状态；若 import 窗口期已有二次启动请求
        # （_on_show_requested 记了 pending），此处立即补激活，不再静默丢失。
        _show_window_state["window"] = tm
        if _show_window_state["wanted"]:
            _show_window_state["wanted"] = False
            _activate_window(tm)
        logger.info("DriFox 以 Tab 管理器模式启动（壳先行 + 进程级预热）")

        # 延迟检测上次原生崩溃 dump：主窗口就绪 8s 后逐条以 InfoBar 提示，不抢首帧。
        # 每条 InfoBar 创建成功即重命名 .reported（显示过就改状态），下次启动不再提示。
        # 用户在系统设置 → 通知 → 「进入时崩溃通知」可关闭弹窗，但 dump 文件仍保留在日志目录。
        def _check_last_crash():
            try:
                from app.core.infra.crash_handler import check_pending_crashes, prompt_crash_report
                from app.utils.config import Settings
                from app.utils.utils import get_app_data_dir

                dumps = check_pending_crashes(get_app_data_dir() / "logs")
                if not dumps:
                    return
                # 用户关闭了「进入时崩溃通知」：扫描仍会跑、把 dump 标记已读
                # （避免下次开启时历史崩溃全部冒头），但不弹横幅。
                cfg = Settings.get_instance()
                notify_enabled = bool(getattr(cfg.crash_notify_on_startup, "value", True))
                for dump in dumps:
                    logger.warning(f"[CrashHandler] 检测到上次崩溃报告: {dump}")
                    if not notify_enabled:
                        logger.info("[CrashHandler] 用户已关闭进入时崩溃通知，跳过 InfoBar")
                        # 同样改名标记已读，否则下次开启开关会被旧 dump 淹没
                        try:
                            dump.rename(dump.with_name(dump.name + ".reported"))
                        except Exception:
                            pass
                        continue
                    prompt_crash_report(dump, parent=tm)
            except Exception:
                pass

        QTimer.singleShot(8000, _check_last_crash)

    # 应用退出时清理
    app.aboutToQuit.connect(_guard.cleanup)
    from app.core.store.session_store import SessionStore

    app.aboutToQuit.connect(SessionStore.mark_clean_shutdown)

    # ── M2 修复：全 app 退出（托盘退出等）不走任何 MainWidget.closeEvent ──
    # _quit_application 直接 quit()，TabManagerWindow.cleanup() 从未被执行：
    # 各 tab 的完整清理链（流式中断消息 finalize 收集落库 / backend 收尾 /
    # 桌宠停止）全部跳过，仅靠 _on_app_about_to_quit 的脏会话保存兜底。
    # 此处显式驱动 cleanup()（幂等）：逐窗 close() 走完整 closeEvent 链。
    # 尽力而为语义：finalize 为 daemon 线程自同步落盘，不等 join。
    def _teardown_tab_windows():
        try:
            from app.widgets.tab_manager_window import TabManagerWindow

            _tm = TabManagerWindow.get_instance()
            if _tm is not None:
                _tm.cleanup()
                # 正式退出时 close() 仍遵循托盘隐藏语义。让 Qt 最后一轮 DeferredDelete
                # 按父子顺序销毁主窗口，避免把整棵窗口树留到 PyQt 的 atexit 遍历。
                _tm.deleteLater()
        except Exception:
            logger.warning("[M2] 退出时驱动 TabManagerWindow.cleanup 失败", exc_info=True)

    app.aboutToQuit.connect(_teardown_tab_windows)

    # ── 插件独立弹窗：应用退出统一销毁（随主窗口关闭销毁的生命周期）──
    def _teardown_plugin_windows():
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

            UIPluginRegistry.get_instance().destroy_all_windows()
        except Exception:
            logger.warning("[M2] 退出时销毁插件独立弹窗失败", exc_info=True)

    app.aboutToQuit.connect(_teardown_plugin_windows)

    # ── 模型刷新服务：退出前停表（后台线程为 daemon，不阻塞退出）──
    def _teardown_model_refresh():
        try:
            from app.core.modelmeta.model_refresh_service import ModelRefreshService

            if ModelRefreshService._instance is not None:
                ModelRefreshService._instance.stop()
        except Exception:
            logger.warning("[M2] 退出时停止模型刷新服务失败", exc_info=True)

    app.aboutToQuit.connect(_teardown_model_refresh)

    # 调度：主窗口先创建 → 再弹窗 → 最后执行延迟启动
    QTimer.singleShot(0, _show_popup)
    QTimer.singleShot(0, _deferred_startup)
    # [PERF #37 条 3 分支 B] 已配置同步的用户「进软件就开始同步」：首帧稳定后
    # 8s 自动启用 ConfigSyncService（原唯一入口是点设置才构造的 GiteeCard，
    # 冷启动不点设置永不自动同步）。未绑定零网络；与卡片 _auto_enable_sync
    # 共用 auto_enable_if_bound 幂等（_state 判重），绝不双拉线程。
    def _auto_start_config_sync():
        try:
            from app.core.sync.config_sync import auto_enable_if_bound

            auto_enable_if_bound()
        except Exception as e:
            logger.warning(f"[DeferredStartup] 自动启用配置同步失败（非致命）: {e}")

    QTimer.singleShot(8000, _auto_start_config_sync)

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

    sys.exit(app.exec_())


if __name__ == "__main__":
    # PyInstaller 打包后 sys.executable 是 app 二进制本身，multiprocessing 拉起
    # 的辅助子进程（resource_tracker / spawn worker）不再由 python 解释器执行 ——
    # bootloader 不认 `-c`，会把它当「正常启动」重跑整个应用。而 loguru 每个
    # enqueue=True sink 都会创建 SimpleQueue/Event/Lock，首次调用即拉起
    # resource_tracker → 子进程重跑 app → 它又建 sink 又拉 tracker → 无限自激。
    # 实测（2026-10-28 打包版）：每 1-2s 派生一个主实例，17 分钟累计 221 个 PID。
    #
    # PyInstaller 的 pyi_rth_multiprocessing 已把本函数换成分流实现：命中
    # `-c "from multiprocessing.resource_tracker import main"` 时只 exec 那段代码
    # 然后 sys.exit()，不再进入 main()。源码运行时它是 no-op（先判 sys.frozen）。
    # 位置必须在 __main__ 块内、main() 之前：rthook 在解释器启动时已完成替换。
    import multiprocessing

    multiprocessing.freeze_support()
    main()
