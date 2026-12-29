"""启动动画在单实例检查后、常规插件加载前播放。只探测选中项，不预启动插件宿主。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from PyQt5.QtCore import QElapsedTimer, QProcess, Qt, QTimer
from PyQt5.QtGui import QPainter
from PyQt5.QtWidgets import QApplication, QWidget

_COMPONENT = "startup_animation"
_FLAG = "--drifox-startup-animation"
_MAX_DURATION_MS = 6000


def _eligible(plugin) -> bool:
    from drifox_zero.plugin_deps import declared_of

    # 动画先于运行时，不可依赖其他插件、第三方 deps 或宿主服务。
    return (
        plugin.plugin_type in ("system", "user")
        and plugin.has_component(_COMPONENT)
        and plugin.name == plugin.path.name
        and not plugin.load_blocked
        and not declared_of(plugin)
        and not (plugin.path / "deps").exists()
    )


def animation_options() -> list[dict[str, str]]:
    from .dependencies import plugin_display
    from .dependencies import extensions_manager

    pm = extensions_manager()
    options = [{"value": "off", "label": "关闭"}]
    for plugin in pm.get_enabled_plugins():
        if _eligible(plugin) and pm.is_component_enabled(plugin.name, _COMPONENT):
            options.append(
                {
                    "value": f"{plugin.plugin_type}/{plugin.name}",
                    "label": plugin_display.plugin_display_name(plugin.manifest) or plugin.name,
                }
            )
    return options


def resolve_animation(settings) -> Path | None:
    from .dependencies import extensions_manager
    from drifox_zero.plugin_deps import PLUGIN_NAME_RE
    from .dependencies import base_paths
    from .dependencies import safe_mode

    kind, _, name = str(settings.ui_startup_animation.value).partition("/")
    if safe_mode.is_safe_mode() or kind not in ("system", "user") or not PLUGIN_NAME_RE.fullmatch(name):
        return None
    if name in (settings.disabled_plugins.value or []) or f"{name}:{_COMPONENT}" in (
        settings.disabled_plugin_components.value or []
    ):
        return None
    # 系统默认项首次运行还没有 enabled 记录。用户插件必须已启用且明确选中。
    if kind == "user" and name not in (settings.enabled_plugins.value or []):
        return None
    pm = extensions_manager()
    root = pm._SYSTEM_PLUGIN_DIR if kind == "system" else base_paths.get_app_data_dir() / pm._USER_PLUGIN_DIR_NAME
    directory = root / name
    entry = directory / _COMPONENT / "__init__.py"
    if not entry.is_file() or not entry.resolve().is_relative_to(root.resolve()):
        return None
    plugin = pm._scan_one_plugin_dir(directory, kind, activate=False)
    return entry.resolve() if plugin and _eligible(plugin) else None


class StartupAnimation:
    """主进程只管理播放窗口的寿命，主线程阻塞不会打断绘制。"""

    def __init__(self, app: QApplication, entry: Path):
        self._show = None
        self._process = QProcess(app)
        self._process.finished.connect(self.reveal)
        self._process.errorOccurred.connect(self.reveal)
        self._timeout = QTimer(self._process)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self.reveal)
        app.aboutToQuit.connect(self.cancel)
        args = [] if getattr(sys, "frozen", False) else [str(Path(__file__).resolve().parents[2] / "main.py")]
        # 子进程冷启动与首帧准备另留 1 秒，避免播放较长动画时提前截断。
        self._timeout.setTimerType(Qt.PreciseTimer)
        self._timeout.start(_MAX_DURATION_MS + 1000)
        self._process.start(sys.executable, [*args, _FLAG, str(entry)])

    def show_after_playback(self, show):
        if self._timeout.isActive():
            self._show = show
        else:
            show()

    def cancel(self):
        self._show = None
        self._timeout.stop()
        if self._process.state() != QProcess.NotRunning:
            self._process.kill()

    def reveal(self):
        show = self._show
        self.cancel()
        if show is not None:
            show()


def start_animation(app, settings) -> StartupAnimation | None:
    from .utils.design_tokens import Animations

    if settings.ui_startup_animation.value == "off" or not Animations.motion_enabled():
        return None
    entry = resolve_animation(settings)
    return StartupAnimation(app, entry) if entry else None


class _Player(QWidget):
    def __init__(self, animation):
        # 系统窗口阴影按透明区域轮廓生成，会透过半透明光晕、影子在边缘形成黑边圈。
        flags = Qt.SplashScreen | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint
        if sys.platform != "darwin":
            # macOS 的 Qt.SplashScreen 原生层级已是 NSPopUpMenuWindowLevel(101)，
            # 加 WindowStaysOnTopHint 会被 Qt 反而降到 NSModalPanelWindowLevel(8)。
            flags |= Qt.WindowStaysOnTopHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        if sys.platform == "darwin":
            # Cocoa 把启动窗口建成 NSPanel。主进程取得前台时，默认会隐藏失焦的面板并停止重绘。
            self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self._animation = animation
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self.update)
        width, height = animation.SIZE
        if not (1 <= width <= 1024 and 1 <= height <= 1024 and 1 <= animation.DURATION_MS <= _MAX_DURATION_MS):
            raise ValueError("启动动画尺寸或时长超出限制")
        screen = self.screen()
        area = screen.availableGeometry()
        scale = min(1.0, area.width() / width, area.height() / height)
        self.setFixedSize(round(width * scale), round(height * scale))
        self.move(area.center() - self.rect().center())
        self._period = 1000 / min(120, max(60, screen.refreshRate()))
        self._timer.setSingleShot(True)

    def paintEvent(self, event):
        if not self._clock.isValid():
            self._clock.start()
        ms = min(self._clock.nsecsElapsed() / 1e6, self._animation.DURATION_MS)
        painter = QPainter(self)
        try:
            painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            w, h = self._animation.SIZE
            painter.scale(self.width() / w, self.height() / h)
            self._animation.paint(painter, ms)
        except Exception:
            self._timer.stop()
            QTimer.singleShot(0, self.close)
            return
        finally:
            painter.end()
        if ms >= self._animation.DURATION_MS:
            self._timer.stop()
            QTimer.singleShot(round(self._period), self.close)
        else:
            # 对齐下一次采样的绝对时刻。整数毫秒的计时器不累计舍入误差，迟到时跳过旧帧。
            now = self._clock.nsecsElapsed() / 1e6
            next_frame = max(round(ms / self._period) + 1, int(now / self._period) + 1)
            self._timer.start(max(1, round(next_frame * self._period - now)))

    def _force_topmost(self):
        """强制置顶：盖住普通窗口，应用失焦或主进程激活时也不被压下去。"""
        self.raise_()
        if sys.platform == "darwin" and QApplication.platformName() == "cocoa":
            try:
                import objc
                from AppKit import NSPopUpMenuWindowLevel

                view = objc.objc_object(c_void_p=int(self.winId()))
                native = view.window() if view is not None else None
                if native is None:
                    return
                if native.level() < NSPopUpMenuWindowLevel:
                    native.setLevel_(NSPopUpMenuWindowLevel)
                native.orderFrontRegardless()
            except Exception:
                pass

    def showEvent(self, event):
        super().showEvent(event)
        self._force_topmost()

    def mousePressEvent(self, event):
        self.close()


def play(entry: str) -> int:
    """仅由 main.py 的早期分流调用，不进入单实例、数据库和插件服务初始化。"""
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    app = QApplication([sys.argv[0]])
    if app.platformName() == "cocoa":
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory

        NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    path = Path(entry).resolve()
    if path.parts[-2:] != (_COMPONENT, "__init__.py") or len(path.parents) < 3:
        return 1
    from .dependencies import extensions_plugin_management
    from .dependencies import base_paths

    if path.parents[2] not in (
        extensions_plugin_management.PluginManager._SYSTEM_PLUGIN_DIR.resolve(),
        (base_paths.get_app_data_dir() / extensions_plugin_management.PluginManager._USER_PLUGIN_DIR_NAME).resolve(),
    ):
        return 1
    spec = importlib.util.spec_from_file_location("drifox_startup_animation", entry)
    if not spec or not spec.loader:
        return 1
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    window = _Player(module)
    # Qt.SplashScreen 不参与 lastWindowClosed 的计数，显式结束子进程。
    window.setAttribute(Qt.WA_DeleteOnClose)
    window.destroyed.connect(app.quit)
    window.show()
    return app.exec_()
