"""启动动画在单实例检查后、常规插件加载前播放。只探测选中项，不预启动插件宿主。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from PyQt5 import sip
from PyQt5.QtCore import QElapsedTimer, QProcess, QProcessEnvironment, Qt, QTimer
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import QApplication, QWidget

_FLAG = "--drifox-startup-animation"
_MAX_DURATION_MS = 6000
_FADE_MS = 140
_READY_PIPE = "DRIFOX_INTRO_READY_PIPE"


def animation_options() -> list[dict[str, str]]:
    from .dependencies import ui_sources

    return ui_sources.animation_options()


def resolve_animation(settings) -> Path | None:
    from .dependencies import ui_sources

    return ui_sources.resolve_animation(
        settings.ui_startup_animation.value,
        settings.disabled_plugins.value,
        settings.disabled_plugin_components.value,
        settings.enabled_plugins.value,
    )


class StartupAnimation:
    """主进程只管理播放窗口的寿命，主线程阻塞不会打断绘制。"""

    def __init__(self, app: QApplication, entry: Path, *, full=True):
        self._full = full
        self._show = None
        self._process = QProcess(app)
        # 只通过标准输入通知播放进程。避免将插件打印的全部内容缓存在应用进程直到退出。
        self._process.setStandardOutputFile(QProcess.nullDevice())
        self._process.setStandardErrorFile(QProcess.nullDevice())
        self._process.finished.connect(self.reveal)
        self._process.errorOccurred.connect(self.reveal)
        self._timeout = QTimer(self._process)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self.reveal)
        app.aboutToQuit.connect(self.cancel)
        args = [] if getattr(sys, "frozen", False) else [str(Path(__file__).resolve().parents[2] / "main.py")]
        # 子进程冷启动与首帧准备另留 1 秒，避免播放较长动画时提前截断。
        self._timeout.setTimerType(Qt.TimerType.PreciseTimer)
        self._timeout.start(_MAX_DURATION_MS + 1000)
        if not full:
            env = QProcessEnvironment.systemEnvironment()
            env.insert(_READY_PIPE, "1")
            self._process.setProcessEnvironment(env)
        self._process.start(sys.executable, [*args, _FLAG, str(entry)])

    def desktop_ready(self):
        """先交还真实窗口。播放子进程独立收尾，不阻塞第一笔输入。"""
        if self._full or self._show is None:
            return
        show, self._show = self._show, None
        self._timeout.start(800)
        self._process.write(b"1")
        self._process.closeWriteChannel()
        show()

    def show_after_playback(self, show):
        if self._timeout.isActive():
            self._show = show
        else:
            show()

    def cancel(self):
        self._show = None
        # 退出期间仍可能收到进程的结束信号，计时器随 QProcess 一起销毁。
        if sip.isdeleted(self._process):
            return
        self._timeout.stop()
        if self._process.state() != QProcess.ProcessState.NotRunning:
            self._process.kill()

    def reveal(self):
        show = self._show
        self.cancel()
        if show is not None and not sip.isdeleted(self._process):
            show()


def start_animation(app, settings) -> StartupAnimation | None:
    from .utils.design_tokens import Animations

    if settings.ui_startup_animation.value == "off" or not Animations.motion_enabled():
        return None
    entry = resolve_animation(settings)
    return StartupAnimation(app, entry, full=not settings.ui_early_entry.value) if entry else None


class _Player(QWidget):
    def __init__(self, animation, ready=None):
        self._ready = ready
        self._fade_start = None
        # 系统窗口阴影按透明区域轮廓生成，会透过半透明光晕、影子在边缘形成黑边圈。
        flags = (
            Qt.WindowFlags(Qt.WindowType.SplashScreen)
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint
        )
        if sys.platform != "darwin":
            # macOS 的 Qt.WindowType.SplashScreen 原生层级已是 NSPopUpMenuWindowLevel(101)，
            # 加 WindowStaysOnTopHint 会被 Qt 反而降到 NSModalPanelWindowLevel(8)。
            flags |= Qt.WindowType.WindowStaysOnTopHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        if sys.platform == "darwin":
            # Cocoa 把启动窗口建成 NSPanel。主进程取得前台时，默认会隐藏失焦的面板并停止重绘。
            self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self._animation = animation
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self.update)
        width, height = animation.SIZE
        if not (1 <= width <= 1024 and 1 <= height <= 1024 and 1 <= animation.DURATION_MS <= _MAX_DURATION_MS):
            raise ValueError("启动动画尺寸或时长超出限制")
        screen = self.screen()
        if screen is None:
            raise RuntimeError("启动动画没有可用屏幕")
        area = screen.availableGeometry()
        scale = min(1.0, area.width() / width, area.height() / height)
        self.setFixedSize(round(width * scale), round(height * scale))
        self.move(area.center() - self.rect().center())
        self._period = 1000 / min(120, max(60, screen.refreshRate()))
        self._timer.setSingleShot(True)

    def _finish_playback(self) -> None:
        self.close()

    def paintEvent(self, a0):
        if not self._clock.isValid():
            self._clock.start()
        ms = min(self._clock.nsecsElapsed() / 1e6, self._animation.DURATION_MS)
        if self._ready is not None and self._ready.is_set() and self._fade_start is None:
            self._fade_start = ms
        opacity = 1.0 if self._fade_start is None else max(0.0, 1 - (ms - self._fade_start) / _FADE_MS)
        painter = QPainter(self)
        try:
            painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            w, h = self._animation.SIZE
            painter.scale(self.width() / w, self.height() / h)
            self._animation.paint(painter, ms)
            if opacity < 1:
                # 插件可以自行设置画笔透明度。在成品上统一淡出，避免局部图层突然消失。
                painter.resetTransform()
                painter.setClipping(False)
                painter.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                painter.setOpacity(1.0)
                painter.fillRect(self.rect(), QColor(0, 0, 0, round(255 * opacity)))
        except Exception:
            self._timer.stop()
            QTimer.singleShot(0, self._finish_playback)
            return
        finally:
            painter.end()
        if not opacity or ms >= self._animation.DURATION_MS:
            self._timer.stop()
            QTimer.singleShot(round(self._period), self._finish_playback)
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
                import AppKit
                import objc

                level = getattr(AppKit, "NSPopUpMenuWindowLevel")
                view = getattr(objc, "objc_object")(c_void_p=int(self.winId()))
                native = view.window() if view is not None else None
                if native is None:
                    return
                if native.level() < level:
                    native.setLevel_(level)
                native.orderFrontRegardless()
            except Exception:
                pass

    def showEvent(self, a0):
        super().showEvent(a0)
        self._force_topmost()

    def mousePressEvent(self, a0):
        self.close()


def _parent_ready():
    """只读父进程专用管道。后台线程不访问任何 Qt 对象。"""
    import os
    from threading import Event, Thread

    if os.environ.pop(_READY_PIPE, None) != "1":
        return None
    ready = Event()

    def wait():
        try:
            os.read(0, 1)
        except OSError:
            return
        ready.set()

    Thread(target=wait, name="intro-ready", daemon=True).start()
    return ready


def play(entry: str) -> int:
    """仅由 main.py 的早期分流调用，不进入单实例、数据库和插件服务初始化。"""
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps)
    app = QApplication([sys.argv[0]])
    if app.platformName() == "cocoa":
        import AppKit

        application = getattr(AppKit, "NSApplication").sharedApplication()
        application.setActivationPolicy_(getattr(AppKit, "NSApplicationActivationPolicyAccessory"))
    from .dependencies import ui_sources

    path = ui_sources.animation_entry(entry)
    if path is None:
        return 1
    spec = importlib.util.spec_from_file_location("drifox_startup_animation", path)
    if not spec or not spec.loader:
        return 1
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    window = _Player(module, _parent_ready())
    # Qt.WindowType.SplashScreen 不参与 lastWindowClosed 的计数，显式结束子进程。
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    window.destroyed.connect(app.quit)
    window.show()
    return app.exec_()
