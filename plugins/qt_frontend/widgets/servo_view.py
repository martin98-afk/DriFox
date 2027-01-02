"""Servo 内嵌网页视图。通过 QProcess 交换命令，按能力使用共享纹理或像素帧。"""

import atexit
from collections.abc import Buffer, Callable
from functools import cache, partial
import math
import mmap
import secrets
import shutil
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
from threading import Thread, Timer
import time
from typing import cast
from weakref import WeakSet, ref

import orjson
from PyQt5 import sip
from PyQt5.QtCore import (
    QCoreApplication,
    QDir,
    QEvent,
    QFile,
    QIODevice,
    QLibraryInfo,
    QObject,
    QPoint,
    QPointF,
    QProcess,
    QProcessEnvironment,
    QRectF,
    QTemporaryDir,
    QTemporaryFile,
    QTimer,
    QUrl,
    Qt,
    pyqtSignal,
    pyqtSlot,
)
from PyQt5.QtGui import (
    QCursor,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QKeySequence,
    QPainter,
    QPalette,
    QRegion,
    QTouchDevice,
    QTouchEvent,
)
from PyQt5.QtWidgets import QSplitter, QWidget

from loguru import logger

from ..dependencies import base_paths


@cache
def _scrollbar_script(local_ui=False, smooth_wheel=False):
    script = (Path(__file__).resolve().parents[1] / "resources/web/servo-scrollbars.js").read_text(encoding="utf-8")
    if smooth_wheel:
        script = script.replace("/*DRIFOX_NOTCH*/false", "true")
    return script.replace("/*DRIFOX_WHEEL*/false", "true") if local_ui else script


def _servo_proxy_environment() -> dict[str, str]:
    """把 urllib 解析出的系统代理设置传给 Servo 子进程。"""
    from urllib.request import getproxies

    proxies = getproxies() or {}
    http_proxy = str(proxies.get("http") or proxies.get("all") or "").strip()
    https_proxy = str(proxies.get("https") or proxies.get("all") or http_proxy).strip()
    environment = {}
    for key, value in (("HTTP_PROXY", http_proxy), ("HTTPS_PROXY", https_proxy)):
        if value:
            environment[key] = value
            environment[key.lower()] = value

    bypass = str(proxies.get("no_proxy") or proxies.get("no") or "").strip()
    if not bypass and sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                bypass = str(winreg.QueryValueEx(key, "ProxyOverride")[0] or "")
        except (OSError, ImportError):
            pass
    if bypass:
        entries = [item.strip() for item in bypass.replace(";", ",").split(",") if item.strip()]
        if any(item.casefold() == "<local>" for item in entries):
            entries = [item for item in entries if item.casefold() != "<local>"]
            entries.extend(("localhost", "127.0.0.1", "::1"))
        value = ",".join(dict.fromkeys(entries))
        environment["NO_PROXY"] = value
        environment["no_proxy"] = value
    return environment


# Servo 的光标枚举由原生宿主通过 JSON 传回。Qt 5 没有单独的缩放光标。
_CURSOR_SHAPES = {
    "Default": Qt.ArrowCursor,
    "Pointer": Qt.PointingHandCursor,
    "Text": Qt.IBeamCursor,
    "VerticalText": Qt.IBeamCursor,
    "None": Qt.BlankCursor,
    "Help": Qt.WhatsThisCursor,
    "Wait": Qt.WaitCursor,
    "Progress": Qt.BusyCursor,
    "Cell": Qt.CrossCursor,
    "Crosshair": Qt.CrossCursor,
    "Alias": Qt.DragLinkCursor,
    "Copy": Qt.DragCopyCursor,
    "Move": Qt.SizeAllCursor,
    "AllScroll": Qt.SizeAllCursor,
    "NoDrop": Qt.ForbiddenCursor,
    "NotAllowed": Qt.ForbiddenCursor,
    "Grab": Qt.OpenHandCursor,
    "Grabbing": Qt.ClosedHandCursor,
    "EResize": Qt.SizeHorCursor,
    "WResize": Qt.SizeHorCursor,
    "EwResize": Qt.SizeHorCursor,
    "NResize": Qt.SizeVerCursor,
    "SResize": Qt.SizeVerCursor,
    "NsResize": Qt.SizeVerCursor,
    "NeResize": Qt.SizeBDiagCursor,
    "SwResize": Qt.SizeBDiagCursor,
    "NeswResize": Qt.SizeBDiagCursor,
    "NwResize": Qt.SizeFDiagCursor,
    "SeResize": Qt.SizeFDiagCursor,
    "NwseResize": Qt.SizeFDiagCursor,
    "ColResize": Qt.SplitHCursor,
    "RowResize": Qt.SplitVCursor,
    "ZoomIn": Qt.CrossCursor,
    "ZoomOut": Qt.CrossCursor,
}


def servo_host_path() -> Path | None:
    override = os.environ.get("DRIFOX_SERVO_HOST")
    name = "drifox-servo-host.exe" if sys.platform == "win32" else "drifox-servo-host"
    bundle = getattr(sys, "_MEIPASS", None)
    if override:
        paths = [Path(override)]
    elif bundle:
        paths = [Path(bundle) / "native" / "bin" / name]
    else:
        native = Path(__file__).resolve().parents[3] / "native"
        target = native / "servo-host" / "target"
        paths = [target / "release" / name, native / "bin" / name, target / "debug" / name]
    return next((path.resolve() for path in paths if path.is_file()), None)


_COOKIE_FIELD_NAMES = {
    "name": "name",
    "value": "value",
    "domain": "domain",
    "path": "path",
    "secure": "secure",
    "http_only": "http_only",
    "httpOnly": "http_only",
    "same_site": "same_site",
    "sameSite": "same_site",
    "max_age": "max_age",
    "maxAge": "max_age",
    "expires": "expires",
    "partitioned": "partitioned",
}


def _allow_shared_surfaces() -> bool:
    # 共享纹理路径暂不使用，所有平台统一走像素帧。
    return False


def _frame_buffer_capacity(size: int, maximum: int) -> int:
    """按所需像素字节分配共享映射，避免每页额外向上占满一个 MiB。"""
    return min(max(0, size), maximum)


class _QtFrameMapping:
    """macOS 共享帧。QFile 借用临时文件描述符，像素只能在归还宿主前读取。"""

    def __init__(self, fd: int, size: int):
        self._file = QFile()
        if not self._file.open(fd, QIODevice.OpenModeFlag.ReadOnly):
            raise OSError(self._file.errorString())
        address = self._file.map(0, size)
        if not address:
            raise OSError(self._file.errorString())
        address.setsize(size)
        address.setwriteable(False)
        self._address = address
        self._readers = 0
        self.closed = False

    def __buffer__(self, flags: int) -> memoryview:
        if self.closed:
            raise ValueError("共享帧已释放")
        view = memoryview(cast(Buffer, self._address))  # sip.voidptr 在 C 层导出缓冲区。
        self._readers += 1
        return view

    def __release_buffer__(self, view: memoryview) -> None:
        self._readers -= 1
        if self.closed and not self._readers:
            self._unmap()

    def __len__(self):
        return len(self._address)

    def __getitem__(self, key):
        # 角点标记必须和 mmap 切片一样是独立的 bytes，不能跨 presented 借用地址。
        with memoryview(self) as pixels:
            return bytes(pixels[key]) if isinstance(key, slice) else pixels[key]

    def _unmap(self) -> None:
        self._file.unmap(self._address)
        self._file.close()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        # 尺寸变化可能发生在 framePresented 回调中，等最后一个 Qt 读取者退出。
        if not self._readers:
            self._unmap()


def _map_frame_file(fd: int, capacity: int):
    # 本机 macOS 上 Python 文件映射每次约 3–4 ms，一张消息从占位到落高可能换代三次。
    if sys.platform == "darwin":
        try:
            return _QtFrameMapping(fd, capacity)
        except OSError:
            pass
    return mmap.mmap(fd, capacity, access=mmap.ACCESS_READ)


def _profile_root() -> Path:
    if sys.platform != "win32":
        return base_paths.get_app_data_dir().resolve() / "servo"
    # Windows 低完整性渲染进程可以写 LocalAppDataLow；系统 TEMP 和普通应用目录可能拒绝写入。
    import ctypes
    from uuid import UUID

    folder_id = UUID("A520A1A4-1780-4FF6-BD18-167343C5AF16").bytes_le
    pointer = ctypes.c_void_p()
    result = ctypes.windll.shell32.SHGetKnownFolderPath(folder_id, 0, None, ctypes.byref(pointer))
    if result != 0:
        raise OSError(f"无法解析 Windows LocalAppDataLow 目录（HRESULT {result:#x}）")
    try:
        return Path(ctypes.wstring_at(pointer)) / "DriFox" / "Servo"
    finally:
        ctypes.windll.ole32.CoTaskMemFree(pointer)


def _ensure_low_integrity_dir(path: Path) -> bool:
    """Windows：给持久目录设低完整性标签（带 OI|CI 继承），让低完整性 Servo host 可写。

    低完整性进程受强制完整性控制，不能写入中完整性目录（os error 5）；目录标签设为
    Low 后子对象动态继承，宿主与主进程（Medium）都能读写。个别环境下目录 ACL 没给当前
    用户 WRITE_OWNER（被外部工具改写），先用 owner 隐含的 WRITE_DAC 补 FullControl 再设标签。
    失败不阻断：正常用户环境宿主以中完整性运行，不需要该标签。
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        advapi32 = ctypes.windll.advapi32
        kernel32 = ctypes.windll.kernel32
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
        ]
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
        advapi32.GetSecurityDescriptorSacl.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL),
        ]
        advapi32.GetSecurityDescriptorSacl.restype = wintypes.BOOL
        advapi32.GetSecurityDescriptorDacl.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL),
        ]
        advapi32.GetSecurityDescriptorDacl.restype = wintypes.BOOL
        advapi32.SetNamedSecurityInfoW.argtypes = [
            wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ]
        advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD
        advapi32.GetNamedSecurityInfoW.argtypes = [
            wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
        advapi32.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
        advapi32.GetAce.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        file_object = 1
        label_info = 0x10
        dacl_info = 0x4

        def low_label_ok() -> bool:
            sd = ctypes.c_void_p()
            if advapi32.GetNamedSecurityInfoW(str(path), file_object, label_info, None, None, None, None, ctypes.byref(sd)) != 0:
                return False
            try:
                present = wintypes.BOOL()
                defaulted = wintypes.BOOL()
                sacl = ctypes.c_void_p()
                if not advapi32.GetSecurityDescriptorSacl(sd, ctypes.byref(present), ctypes.byref(sacl), ctypes.byref(defaulted)):
                    return False
                if not present.value or not sacl.value:
                    return False
                index = 0
                while True:
                    ace = ctypes.c_void_p()
                    if not advapi32.GetAce(sacl, index, ctypes.byref(ace)):
                        return False
                    raw = ctypes.string_at(ace.value, 8)
                    size = int.from_bytes(raw[2:4], "little")
                    if raw[0] == 0x11 and size >= 16:  # SYSTEM_MANDATORY_LABEL_ACE
                        sid = ctypes.string_at(ace.value + 8, size - 8)
                        count = sid[1]
                        rid = int.from_bytes(sid[8 + 4 * (count - 1): 8 + 4 * count], "little") if count else 0
                        if rid == 0x1000 and (raw[1] & 0x3) == 0x3:
                            return True
                    index += 1
            finally:
                kernel32.LocalFree(sd)

        def apply_label() -> int:
            sd = ctypes.c_void_p()
            if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW("S:(ML;OICI;NW;;;LW)", 1, ctypes.byref(sd), None):
                return -1
            try:
                present = wintypes.BOOL()
                defaulted = wintypes.BOOL()
                sacl = ctypes.c_void_p()
                if not advapi32.GetSecurityDescriptorSacl(sd, ctypes.byref(present), ctypes.byref(sacl), ctypes.byref(defaulted)):
                    return -1
                return int(advapi32.SetNamedSecurityInfoW(str(path), file_object, label_info, None, None, None, sacl))
            finally:
                kernel32.LocalFree(sd)

        def current_user_sid() -> str | None:
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
            advapi32.OpenProcessToken.restype = wintypes.BOOL
            advapi32.GetTokenInformation.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            ]
            advapi32.GetTokenInformation.restype = wintypes.BOOL
            advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
            advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            token = wintypes.HANDLE()
            if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x8, ctypes.byref(token)):
                return None
            try:
                size = wintypes.DWORD()
                advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
                if not size.value:
                    return None
                buf = ctypes.create_string_buffer(size.value)
                if not advapi32.GetTokenInformation(token, 1, buf, size.value, ctypes.byref(size)):
                    return None
                sid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
                text = wintypes.LPWSTR()
                if not advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(text)):
                    return None
                try:
                    return text.value
                finally:
                    kernel32.LocalFree(text)
            finally:
                kernel32.CloseHandle(token)

        def grant_full_control() -> int:
            sid = current_user_sid()
            if not sid:
                return -1
            sd = ctypes.c_void_p()
            if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(f"D:AI(A;OICI;FA;;;{sid})", 1, ctypes.byref(sd), None):
                return -1
            try:
                present = wintypes.BOOL()
                defaulted = wintypes.BOOL()
                dacl = ctypes.c_void_p()
                if not advapi32.GetSecurityDescriptorDacl(sd, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)):
                    return -1
                return int(advapi32.SetNamedSecurityInfoW(str(path), file_object, dacl_info, None, None, dacl, None))
            finally:
                kernel32.LocalFree(sd)

        if low_label_ok():
            return True
        if apply_label() == 0:
            return True
        if grant_full_control() == 0 and apply_label() == 0:
            return True
        return False
    except Exception:
        return False


class _PersistentProfile:
    """不随视图销毁的存储目录。

    默认视图用 QTemporaryDir，视图一销毁整目录就删，localStorage 与 HTTP
    缓存跟着丢。插件需要跨会话保留数据（如搜索历史）时传 storage_dir，
    目录由调用方管理，本类只负责提供与 QTemporaryDir 相同的 remove() 接口。
    """

    def __init__(self, path):
        self._path = Path(path)
        self._path.mkdir(parents=True, exist_ok=True)
        _ensure_low_integrity_dir(self._path)

    def path(self):
        return str(self._path)

    def isValid(self):
        return self._path.is_dir()

    def errorString(self):
        return "" if self.isValid() else f"存储目录不可用：{self._path}"

    def remove(self):
        # 持久目录由调用方决定何时清理，视图销毁不删。
        return None


class _SharedProfile:
    """共享宿主的视图引用：目录归宿主进程所有，视图销毁不删。

    共享视图不再各自创建 view-XXXXXX 目录，document 文件直接写进宿主
    profile（chat-XXXXXX 或持久 profile），随视图销毁由 QTemporaryFile 清理；
    目录本身由 _ChatServoProcess 退出时统一删除。
    """

    def __init__(self, profile):
        self._profile = profile

    def path(self):
        return self._profile.path()

    def isValid(self):
        return self._profile.isValid()

    def errorString(self):
        return self._profile.errorString()

    def remove(self):
        return None


_profiles_swept = False


def _servo_host_running() -> bool | None:
    """是否有其它 Servo 宿主进程在运行（排除本进程的子进程）；None 表示无法判定。"""
    try:
        import psutil

        own = {child.pid for child in psutil.Process().children(recursive=True)}
        for proc in psutil.process_iter(["name"]):
            if proc.pid in own:
                continue
            name = (proc.info.get("name") or "").lower()
            if name.removesuffix(".exe") == "drifox-servo-host":
                return True
        return False
    except Exception:
        return None


def _sweep_stale_profiles_once() -> Thread | None:
    """首次建页只调度一次。进程枚举和过期临时目录清扫都不占用 Qt 线程。"""
    global _profiles_swept
    if _profiles_swept:
        return None
    _profiles_swept = True
    if os.environ.get("DRIFOX_SERVO_SWEEP", "").strip().lower() in {"0", "off", "false", "no"}:
        return None
    try:
        # 固定清理边界，后台任务绝不接触窗口、QTemporaryDir 或新建的 profile。
        # 即便在后台，进程枚举也会与首张卡片加载样式争用 GIL。让首屏先完成排版。
        worker = Timer(0.5, _sweep_stale_profiles, args=(_profile_root(), time.time() - 3600))
        worker.name = "servo-profile-sweep"
        worker.daemon = True
        worker.start()
        return worker
    except (OSError, RuntimeError):
        return None


def _sweep_stale_profiles(root: Path, cutoff: float) -> None:
    checked_hosts = False
    try:
        for entry in root.iterdir():
            if not entry.name.startswith(("view-", "chat-")):
                continue
            try:
                if entry.is_symlink() or not entry.is_dir() or entry.stat().st_mtime > cutoff:
                    continue
                if not checked_hosts:
                    if _servo_host_running() is not False:
                        return
                    checked_hosts = True
                # 枚举进程期间目录可能又被使用。
                if entry.stat().st_mtime <= cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                continue
    except OSError:
        return


_MODIFIER_KEYS = {
    Qt.Key_Control: Qt.ControlModifier,
    Qt.Key_Meta: Qt.MetaModifier,
    Qt.Key_Shift: Qt.ShiftModifier,
    Qt.Key_Alt: Qt.AltModifier,
}
_MODIFIER_MASK = Qt.ControlModifier | Qt.MetaModifier | Qt.ShiftModifier | Qt.AltModifier


class _ServoProcess(QProcess):
    """持有单个视图的临时文件，允许视图先于子进程销毁。"""

    instances = set()

    def __init__(self, profile, remote=False):
        app = QCoreApplication.instance()
        super().__init__(app)
        self.profile = profile
        self.remote = bool(remote)
        self.keyboard_modifiers = Qt.NoModifier
        self.retiring = False
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.kill)
        self.finished.connect(self._retire_if_stopped)
        self.errorOccurred.connect(self._retire_if_stopped)
        self.instances.add(self)
        app.aboutToQuit.connect(self.finish_at_exit)
        app.destroyed.connect(self.finish_at_exit)

    @pyqtSlot()
    def finish_at_exit(self):
        # Qt 即将销毁应用的子对象，不能再依赖 finished 或超时回调收尾。
        self.blockSignals(True)
        self.retiring = True
        if self.state() != QProcess.NotRunning:
            self.kill()
            self.waitForFinished(1000)
        self._retire_if_stopped()

    @pyqtSlot()
    def close_view(self):
        if self.retiring:
            return
        self.retiring = True
        if self.state() == QProcess.NotRunning:
            self._retire_if_stopped()
            return
        self.timeout.start(1000)
        self.write(b'{"command":"close"}\n')
        self.closeWriteChannel()

    @pyqtSlot()
    def _retire_if_stopped(self):
        if self.retiring and self.state() == QProcess.NotRunning:
            self.timeout.stop()
            for document in self.findChildren(QTemporaryFile):
                document.remove()
            self.profile.remove()
            self.instances.discard(self)
            self.deleteLater()


@atexit.register
def _finish_servo_processes():
    # 解释器退出后事件循环不再运行，最后一次同步收尾只在此处执行。
    for process in list(_ServoProcess.instances):
        if sip.isdeleted(process):
            continue
        process.finish_at_exit()


class _GlobalChatServoOwner(QObject):
    """进程级 Servo 宿主属主。Windows 的聊天画布与普通文档分别共享进程。"""

    # 设置后共享进程用该目录作为持久 profile（Cookie / localStorage 跨会话保留），
    # 否则每次新建进程都用一次性临时目录。
    profile_dir = None


_global_chat_servo_owner: "_GlobalChatServoOwner | None" = None


def _chat_servo_global_owner() -> "_GlobalChatServoOwner":
    global _global_chat_servo_owner
    owner = _global_chat_servo_owner
    if owner is None or sip.isdeleted(owner):
        owner = _GlobalChatServoOwner(QCoreApplication.instance())
        _global_chat_servo_owner = owner
    return owner


def chat_servo_owner(parent):
    """返回全应用共用的 Servo 宿主属主。

    原先按聊天面板返回，每个会话标签一个宿主进程。实测 4 页时独立宿主
    4 进程 296.7 MiB、共享宿主 1 进程 108.2 MiB；共享宿主的 RSS 高水位
    也不随页面销毁回落（6 页 131.4 MiB，摘掉一半只降 8 MiB），只有进程
    退出才真正归还，所以进程越少、空闲时越容易整体退出。
    """
    if os.environ.get("DRIFOX_SHARED_SERVO") == "0":
        return None
    return _chat_servo_global_owner()


_global_plugin_servo_owner: "_GlobalChatServoOwner | None" = None
_global_plugin_local_servo_owner: "_GlobalChatServoOwner | None" = None


def plugin_servo_owner(remote: bool = True):
    """插件网页共用的 Servo 宿主属主，与聊天宿主进程相互独立。

    共享粒度是「全部插件视图」，进程随最后一个视图销毁退出，与聊天宿主
    同一套回收语义。

    **按页面类型分两个宿主**：同一个 Servo 进程只能承载一种页面（本地文档 vs
    HTTP(S)），`_ChatServoProcess.remote` 不允许两类混用。原先只服务远程页，
    现在本地文档也用共享宿主（否则每个插件页一个独立进程，20~100MB × N），
    因此各给一个单例。

    Args:
        remote: True = HTTP(S) 页面宿主；False = 本地文档宿主。
    """
    global _global_plugin_servo_owner, _global_plugin_local_servo_owner
    if os.environ.get("DRIFOX_SHARED_PLUGIN_SERVO") == "0":
        return None
    slot = "_global_plugin_servo_owner" if remote else "_global_plugin_local_servo_owner"
    owner = globals()[slot]
    if owner is None or sip.isdeleted(owner):
        owner = _GlobalChatServoOwner(QCoreApplication.instance())
        globals()[slot] = owner
    return owner

_global_browser_servo_owner: "_GlobalChatServoOwner | None" = None

def browser_servo_owner(storage_dir=None, *, remote: bool = True):
    """系统浏览器专用的共享 Servo 宿主属主。

    与插件共享宿主相互独立，remote 页面用 ``storage_dir`` 作为持久 profile
    （Cookie / localStorage / IndexedDB 跨会话保留）；本地文档页面沿用插件
    本地宿主。进程仍随最后一个视图销毁（空闲 5s）退出，只保留磁盘 profile。
    """
    global _global_browser_servo_owner
    if not remote:
        return plugin_servo_owner(remote=False)
    owner = _global_browser_servo_owner
    if owner is None or sip.isdeleted(owner):
        owner = _GlobalChatServoOwner(QCoreApplication.instance())
        owner.profile_dir = str(storage_dir) if storage_dir else None
        _global_browser_servo_owner = owner
    return owner


def _servo_diag_interval_ms() -> int:
    """宿主诊断轮询间隔；默认关闭，设置 DRIFOX_SERVO_DIAG_SECONDS 可启用。"""
    raw = os.environ.get("DRIFOX_SERVO_DIAG_SECONDS", "0").strip().lower()
    if raw in ("", "0", "false", "no", "off"):
        return 0
    try:
        return max(1000, int(float(raw) * 1000))
    except ValueError:
        return 30_000


def _canvas_options(platform, requested, portable=False):
    """本地聊天共享画布。Windows 使用可移植像素行，保留独立页面回退。"""
    if platform == "darwin" and requested != "0":
        return {"canvas": True, "native_rows": not portable}
    if (platform == "win32" and requested is None) or (platform in ("win32", "linux") and requested == "1"):
        return {"canvas": True, "native_rows": False}
    return {}


def _apply_servo_process_defaults(environment: QProcessEnvironment, platform: str | None = None) -> None:
    """应用已测平台的 Servo 偏好，保留调用者显式配置。"""
    if (platform or sys.platform) != "darwin":
        return
    # 仅对子进程启用 libmalloc 的节省空间策略，减少长会话切换后的常驻内存。
    if not environment.contains("MallocSpaceEfficient"):
        environment.insert("MallocSpaceEfficient", "1")
    if not environment.contains("DRIFOX_SERVO_PREFS"):
        environment.insert("DRIFOX_SERVO_PREFS", '{"layout_threads":2}')


_FRAME_NOTICE = struct.Struct("<4sQQ8I")


def _decode_frame_notice(payload):
    if len(payload) != _FRAME_NOTICE.size:
        raise ValueError("共享帧通知长度无效")
    tag, generation, band, w, h, top, bottom, left, right, pixels, native = _FRAME_NOTICE.unpack(payload)
    if (
        tag != b"\0DF1" or native > 1 or not 0 < w <= 16000 or not 0 < h <= 16000
        or not 0 <= top < bottom <= h or not 0 <= left < right <= w or not 0 < pixels <= w * h
    ):
        raise ValueError("共享帧通知范围无效")
    return dict(event="frame", generation=generation, band_token=band, width=w, height=h,
                first_row=top, end_row=bottom, first_col=left, end_col=right, read_pixels=pixels,
                native_rows=bool(native), canvas=True)


# 同一拍还要处理消息卡、滚动区和绘制。积压时每轮最多占用约 2 ms，
# 至少消费一个完整包，结束时仍排空。
_PACKET_BUDGET_NS = 2_000_000


def _defer_packets(owner, callback):
    """每个宿主最多挂起一次续读，Qt 销毁宿主时一并取消。"""
    if sip.isdeleted(owner):
        return
    timer = owner.__dict__.get("_packet_timer")
    if timer is None:
        timer = owner._packet_timer = QTimer(owner)
        timer.setSingleShot(True)
        timer.timeout.connect(callback)
    timer.start(0)


def _take_packet(buffer: bytearray, start: int, end: int, pixels: bool):
    """大像素包移交原缓冲区，只复制较短的尾包。回调重入时使用新的接收区。"""
    if pixels and end - start >= 256 * 1024 and len(buffer) - end < end - start:
        return memoryview(buffer)[start:end], buffer[end:]
    payload = buffer[start:end]
    del buffer[:end]
    return payload, buffer


class _ChatServoProcess(_ServoProcess):
    _header = struct.Struct("<IIII")
    # 插件网页常开开关关：最后一个视图卸下后留一段复用窗口，避免每次重开都
    # 重启宿主进程（实测启动 100~500ms）。聊天宿主仍即时关闭。
    _IDLE_CLOSE_MS = 5000
    # 连续复用数千次后，宿主的脚本和绘制内存高水位仍会上涨。只在全部归还时轮换。
    _MAX_POOLED_RETURNS = 4096

    def __init__(self, profile, remote=False):
        super().__init__(profile, remote)
        self.views = {}
        self.next_id = 0
        self._pooled_returns = 0
        self.buffer = bytearray()
        self.stderr = ""
        self._idle_close = QTimer(self)
        self._idle_close.setSingleShot(True)
        self._idle_close.timeout.connect(self.close_view)
        self._publishing = False
        self.started.connect(self._start_views)
        self.readyReadStandardOutput.connect(self._route_packets)
        self.readyReadStandardError.connect(self._read_stderr)
        self.errorOccurred.connect(self._on_error)
        self.finished.connect(self._on_finished)
        self._diag_timer = QTimer(self)
        self._diag_pending = False
        interval = _servo_diag_interval_ms()
        if interval:
            self._diag_timer.setInterval(interval)
            self._diag_timer.timeout.connect(self._log_diag)

    def attach(self, view):
        self._idle_close.stop()
        self.next_id += 1
        view_id = self.next_id
        self.views[view_id] = ref(view)
        # Qt 可能在 Python 包装器回收后才连带析构子控件。用宿主的原生槽
        # 接收 destroyed，编号保存在 Qt 对象上，不再依赖临时 Python 回调。
        view.setProperty("_drifoxServoViewId", view_id)
        view.destroyed.connect(self._view_destroyed)
        if self._diag_timer.interval() and not self._diag_timer.isActive():
            self._diag_timer.start()
        return view_id

    @pyqtSlot(QObject)
    def _view_destroyed(self, view):
        view_id = view.property("_drifoxServoViewId")
        if view_id is not None:
            self.detach(view_id)

    def detach(self, view_id, *_):
        if self.views.pop(view_id, None) is None:
            return
        if sip.isdeleted(self):
            return
        if not self.views and not self.remote:
            self.close_view()
            return
        # 空闲复用窗口内重建时进程不会退出，最后一个视图此时也必须通知宿主关闭，
        # 否则旧 HostView 一直留在共享宿主里，反复销毁重建内存线性增长。
        if not self.retiring and self.state() == QProcess.Running:
            self.write(json.dumps({"command": "close_view", "view_id": view_id}).encode() + b"\n")
        if not self.views:
            self._idle_close.start(self._IDLE_CLOSE_MS)

    def retire_if_all_pooled(self, pool_host) -> bool:
        """高频复用后仅在所有聊天页归还时退出，保留活动页及滚动中的同帧交接。"""
        self._pooled_returns += 1
        if self._pooled_returns < self._MAX_POOLED_RETURNS or self.remote or self.retiring or not self.views:
            return False
        if not isinstance(self.profile, QTemporaryDir):
            return False
        for ref_view in self.views.values():
            view = ref_view()
            if (
                view is None
                or sip.isdeleted(view)
                or not view.__dict__.get("_pool_idle_since")
                or view.parent() is not pool_host
                or view.__dict__.get("_history_transfer")
                or view.__dict__.get("_transfer_in_pool")
            ):
                return False
        self.close_view()
        return True

    def _live_views(self):
        for weak_view in list(self.views.values()):
            view = weak_view()
            if view is not None and not sip.isdeleted(view) and not view._closed:
                yield view

    def _clear_diag_pending(self):
        if not sip.isdeleted(self):
            self._diag_pending = False

    def _log_diag(self):
        if self.retiring or self.state() != QProcess.Running or self._diag_pending:
            return
        views = list(self._live_views())
        if not views:
            return
        self._diag_pending = True

        def done(value):
            self._clear_diag_pending()
            if isinstance(value, dict):
                self._on_debug_stats(value)

        # 旧宿主不识别 debug_stats 时不回包，超时复位避免卡住后续轮询。
        QTimer.singleShot(5000, self._clear_diag_pending)
        views[0].requestDebugStats(done)

    def _on_debug_stats(self, value):
        views = value.get("views") or []
        # 共享画布的临时读回区由整个进程复用，独立视图仍按页统计。
        readback = (
            sum(int(v.get("readback_bytes") or 0) for v in views) + int(value.get("canvas_scratch_bytes") or 0)
        ) / 1048576
        frame = sum(int(v.get("frame_buffer_bytes") or 0) for v in views) / 1048576
        pid = value.get("pid")
        private = ws = 0.0
        handles = None
        try:
            import psutil

            process = psutil.Process(int(pid))
            info = process.memory_info()
            private = info.private / 1048576
            ws = info.rss / 1048576
            if sys.platform == "win32":
                handles = process.num_handles()
        except Exception:
            pass
        logger.info(
            "[servo-diag] pid={} remote={} views={} private={:.1f}MiB ws={:.1f}MiB "
            "readback={:.1f}MiB frame={:.1f}MiB attached_total={} handles={} canvases={}".format(
                pid if pid is not None else "?",
                self.remote,
                len(views),
                private,
                ws,
                readback,
                frame,
                self.next_id,
                handles if handles is not None else "-",
                sum(bool(v.get("shared_canvas")) for v in views),
            )
        )
        for item in views:
            document = str(item.get("document") or "")
            if len(document) > 80:
                document = document[:40] + "…" + document[-36:]
            logger.info(
                "[servo-diag] view={} paused={} awaiting={} shared_texture={} rb={:.1f}MiB fb={:.1f}MiB "
                "popups={} zoom={:.2f} doc={}".format(
                    item.get("view_id"),
                    bool(item.get("paused")),
                    bool(item.get("awaiting_frame")),
                    item.get("shared_texture") or "-",
                    (item.get("readback_bytes") or 0) / 1048576,
                    (item.get("frame_buffer_bytes") or 0) / 1048576,
                    item.get("popups", 0),
                    float(item.get("zoom") or 1.0),
                    document,
                )
            )

    def _publish_handoff(self):
        if self._publishing or self.retiring or self.state() != QProcess.Running:
            return
        self._publishing = True
        try:
            # QProcess 每次可写通知可能只提交一个块。只推进已入队的数据，管道满时
            # 立刻交回原来的通知机制，不等待宿主，也不在 GUI 线程无限追赶新写入。
            remaining = self.bytesToWrite()
            for _ in range(12):
                if remaining <= 0 or self.retiring or self.state() != QProcess.Running:
                    break
                if not self.waitForBytesWritten(0):
                    break
                pending = self.bytesToWrite()
                if pending >= remaining:
                    break
                remaining = pending
        finally:
            self._publishing = False

    def _start_views(self):
        self.buffer.clear()
        self.stderr = ""
        for view in self._live_views():
            if view._url:
                view._open_shared_page()

    def _read_stderr(self):
        self.stderr = (self.stderr + bytes(self.readAllStandardError()).decode(errors="replace"))[-2000:]

    def _on_error(self, error):
        if error == QProcess.FailedToStart:
            for view in self._live_views():
                view._process_error(error)

    def _on_finished(self, code, status):
        if (timer := self.__dict__.get("_packet_timer")) is not None and timer.isActive():
            timer.stop()
            self._route_packets(finishing=True)
        self.buffer.clear()
        for view in self._live_views():
            view._stderr = self.stderr
            view._finished(code, status)

    def _route_packets(self, *, finishing=False):
        # 零等待写入时 Qt 也可能同步通知可读。交接栈仍在搬移控件与映射，
        # 此时只预约一次读取。进程退出时仍同步排空最后一批消息。
        if self.__dict__.get("_publishing") and not finishing:
            _defer_packets(self, self._route_packets)
            return
        if (timer := self.__dict__.get("_packet_timer")) is not None and timer.isActive():
            return
        self.buffer.extend(self.readAllStandardOutput())
        deadline = time.perf_counter_ns() + _PACKET_BUDGET_NS
        first = True
        while len(self.buffer) >= self._header.size:
            view_id, length, width, height = self._header.unpack_from(self.buffer)
            if length > ServoView._max_bytes or ((width or height) and
                    (not width or not height or width * height * 4 != length)):
                self.stderr = "Servo 返回的画面尺寸无效，请检查宿主版本"
                self.kill()
                return
            end = self._header.size + length
            if len(self.buffer) < end:
                return
            if not first and not finishing and time.perf_counter_ns() >= deadline:
                _defer_packets(self, self._route_packets)
                return
            first = False
            weak_view = self.views.get(view_id)
            view = weak_view() if weak_view else None
            if view is None or sip.isdeleted(view) or view._closed:
                # 快速切页后仍可能收到已经关闭的视图帧，直接跳过，避免复制整帧。
                del self.buffer[:end]
                continue
            payload, self.buffer = _take_packet(self.buffer, self._header.size, end, bool(width))
            view._consume_packet(payload, width, height)


class ServoView(QWidget):
    _manage_hidden_frame_pause = True
    _silent_scripts = False
    _preview_splitter_resize = True
    _preview_viewport_resize = False
    _pending_splitter_views: WeakSet["ServoView"] = WeakSet()
    _resize_columns: tuple[tuple[int, int, int], ...] = ()
    _resize_preview: QImage | None = None
    _resize_guard: QTimer | None = None

    loadStarted = pyqtSignal()
    loadFinished = pyqtSignal(bool)
    urlChanged = pyqtSignal(QUrl)
    titleChanged = pyqtSignal(str)
    consoleMessage = pyqtSignal(str)
    consoleEvents = pyqtSignal(object)
    controlWheel = pyqtSignal(float, float, float)
    renderFailed = pyqtSignal(str)
    framePresented = pyqtSignal()
    renderProcessTerminated = pyqtSignal(int, int)
    popupRequested = pyqtSignal(str)
    diagnosticMessage = pyqtSignal(str, str)
    accessibilityTreeUpdated = pyqtSignal(object)
    mediaSessionChanged = pyqtSignal(object)
    fullScreenChanged = pyqtSignal(bool)
    statusTextChanged = pyqtSignal(str)
    faviconChanged = pyqtSignal(object)
    _header = struct.Struct("<III")
    _max_bytes = 128 * 1024 * 1024

    def __init__(self, parent=None, *, executable: Path | None = None, remote: bool = False, transparent: bool = False, chat_owner=None, storage_dir: Path | None = None, user_zoom: bool = False):
        super().__init__(parent)
        self._executable = executable
        self._remote = remote
        self._display_signals = []
        self._shared_canvas = False
        self._transparent = transparent
        self._page_zoom = 1.0
        # 系统内页面默认禁止用户缩放（捏合/Command 滚轮/多指触摸）；插件 WebView 传 True。
        self._user_zoom = bool(user_zoom)
        self.can_go_back = False
        self.can_go_forward = False
        self._document: QTemporaryFile | None = None
        self._closed = False
        self._page_created = False
        self._view_id = 0
        if chat_owner is None:
            if storage_dir is None:
                profile_root = _profile_root()
                profile_root.mkdir(parents=True, exist_ok=True)
                _sweep_stale_profiles_once()
                self._profile = QTemporaryDir(str(profile_root / "view-XXXXXX"))
            else:
                self._profile = _PersistentProfile(storage_dir)
            self._process = _ServoProcess(self._profile, remote=remote)
            self.destroyed.connect(self._process.close_view)
            self._process.readyReadStandardOutput.connect(self._read)
            self._process.readyReadStandardError.connect(self._read_error)
            self._process.started.connect(self._started)
            self._process.errorOccurred.connect(self._process_error)
            self._process.finished.connect(self._finished)
        else:
            if not remote and not transparent:
                raise ValueError("共享宿主仅接受本地透明页面或远程页面")
            self._canvas_transport = {}
            if not remote and getattr(self, "_canvas_candidate", False):
                self._canvas_transport = _canvas_options(
                    sys.platform, os.getenv("DRIFOX_SERVO_SHARED_CANVAS"), os.getenv("DRIFOX_CANVAS_GL_READ") == "1"
                )
            # Windows 最后一张画布关闭后，ANGLE 仍保留设备，但下一张画布已无法借用。
            # 让画布随最后一页退出，避免常驻的侧栏、设置页把历次设备留在进程里。
            persistent = getattr(chat_owner, "profile_dir", None)
            split_canvas = sys.platform == "win32" and self._canvas_transport and not persistent
            self._servo_process_slot = "_canvas_servo_process" if split_canvas else "_chat_servo_process"
            process = getattr(chat_owner, self._servo_process_slot, None)
            if process is None or sip.isdeleted(process) or process.retiring:
                if persistent:
                    profile = _PersistentProfile(persistent)
                else:
                    root = _profile_root()
                    root.mkdir(parents=True, exist_ok=True)
                    _sweep_stale_profiles_once()
                    profile = QTemporaryDir(str(root / "chat-XXXXXX"))
                process = _ChatServoProcess(profile, remote=remote)
                setattr(chat_owner, self._servo_process_slot, process)
                chat_owner.destroyed.connect(process.close_view)
            elif process.remote != remote:
                raise ValueError("共享宿主不接受与已建进程不同类型的页面")
            self._process = process
            self._profile = (
                _PersistentProfile(storage_dir) if storage_dir is not None else _SharedProfile(process.profile)
            )
            self._view_id = process.attach(self)
        if self._process.state() == QProcess.NotRunning:
            environment = QProcessEnvironment.systemEnvironment()
            _apply_servo_process_defaults(environment)
            # 仅本地共享进程默认接收预塑形提示，保留显式关闭开关。
            if chat_owner is not None and not remote:
                from .servo_features import history_frames_enabled, scene_rows_enabled, session_rows_enabled

                if not environment.contains("DRIFOX_STREAM_PLAN"):
                    environment.insert("DRIFOX_STREAM_PLAN", "1")
                if not environment.contains("DRIFOX_STAGE17") and history_frames_enabled():
                    environment.insert("DRIFOX_STAGE17", "1")
                if (
                    not environment.contains("DRIFOX_STAGE18") and history_frames_enabled()
                    and not os.getenv("DRIFOX_SERVO_HOST")
                ):
                    environment.insert("DRIFOX_STAGE18", "1")
                if not environment.contains("DRIFOX_STAGE19") and scene_rows_enabled():
                    environment.insert("DRIFOX_STAGE19", "1")
                if not environment.contains("DRIFOX_STAGE20") and session_rows_enabled():
                    environment.insert("DRIFOX_STAGE20", "1")
            # Windows 系统代理通常只保存在 Internet Settings 注册表中，
            # 不会出现在子进程环境里；Servo 通过 HTTP(S)_PROXY 读取代理。
            for key, value in _servo_proxy_environment().items():
                environment.insert(key, value)
            profile_path = self._process.profile.path()
            environment.insert("DRIFOX_SERVO_PROFILE", profile_path)
            if sys.platform == "win32":
                directory = QLibraryInfo.location(QLibraryInfo.BinariesPath)
                environment.insert("DRIFOX_ANGLE_LIBRARY", str(Path(directory, "libEGL.dll").resolve()))
                # 宿主以低完整性运行，系统 TEMP 写不进（os error 5），servo 的临时存储
                # 没有 cache 目录可回退会直接 panic，所以指到 profile 内的可写目录。
                scratch = Path(profile_path) / "tmp"
                scratch.mkdir(parents=True, exist_ok=True)
                environment.insert("TEMP", str(scratch))
                environment.insert("TMP", str(scratch))
                # GStreamer downloadbuffer 用 g_get_user_cache_dir()（默认 INetCache）放临时文件，
                # 低完整性宿主写不进，改指向 profile 内的可写目录。
                environment.insert("XDG_CACHE_HOME", str(scratch))
            self._process.setProcessEnvironment(environment)
        self._buffer = bytearray()
        self._image = QImage()
        self._url = ""
        self._committed_url = QUrl()
        self._title = ""
        self._error = ""
        self._stderr = ""
        self._request_id = 0
        self._screenshot_id = None
        self._callbacks: dict[int, Callable] = {}
        self._frame_mapping = None
        self._frame_name = ""
        self._frame_capacity = 0
        self._frame_file = None
        self._image_generation = None
        self._early_ready = False
        self._frame_generation = 0
        self._surface_capable = False
        self._surface_receiver = None
        self._surface_widget = None
        self._frame_metrics_enabled = os.environ.get("DRIFOX_SERVO_FRAME_METRICS", "").lower() in {"1", "true", "yes"}
        self._frame_metrics_samples = {}
        self._frame_sent_at_unix_ns = None
        self._paint_y = 0
        self._image_y = 0
        self._last_resize = None
        self._last_screen = None
        self._resize_coalesce_interval_ms = 0
        self._resize_coalesce_timer: QTimer | None = None
        self._frames_paused = False
        self._preserve_hidden_frame = False
        self._ready = False
        self._dialogs = {}
        self._ime = None
        self._hold_input_method = False
        self._composing = False
        self._user_content = ([], [])
        self._location_sources = {}
        self._touch_points = {}
        self._ignore_multi_touch = False
        self._lock_anchor = None
        self._pointer_restore_position = None
        self._last_pointer = QPoint()
        self._pointer_warp_pending = False
        self._hover_safe_point = None
        self._page_cursor = Qt.ArrowCursor
        self.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

    def setHtml(self, html: str | bytes):
        if self._closed or sip.isdeleted(self._process) or self._process.retiring:
            return
        if self._remote:
            raise ValueError("远程网页视图只接受 HTTP 或 HTTPS 地址")
        if not html:
            self.clear()
            return
        document = QTemporaryFile(QDir(self._profile.path()).filePath("document-XXXXXX.html"), self if self._view_id else self._process)
        content = html if isinstance(html, bytes) else html.encode("utf-8")
        if not document.open() or document.write(content) != len(content) or not document.flush():
            self._fail(document.errorString())
            document.deleteLater()
            return
        document.close()
        self.setUrl(QUrl.fromLocalFile(document.fileName()))
        self._document = document

    def setUrl(self, url: QUrl):
        if self._closed or sip.isdeleted(self._process) or self._process.retiring:
            return
        encoded = bytes(url.toEncoded()).decode("ascii")
        allowed = url.scheme() in {"http", "https"} if self._remote else url.isLocalFile()
        if not url.isValid() or (not allowed and encoded != "about:blank"):
            raise ValueError("当前 Servo 视图不允许加载此地址")
        if self._document is not None:
            self._document.deleteLater()
            self._document = None
        self._url = encoded
        self._error = ""
        if not self._profile.isValid():
            self._fail("无法创建 Servo 临时存储目录：" + self._profile.errorString())
            return
        state = self._process.state()
        if state == QProcess.ProcessState.NotRunning:
            # 滚动建卡共享同一进程，只在启动或重启时查找宿主，避免逐页同步访问磁盘。
            executable = self._executable or servo_host_path()
            if executable is None:
                self._fail("缺少 drifox-servo-host，请先构建 native/servo-host。")
                return
            self._ready = False
            self._early_ready = False
            self._buffer.clear()
            self._stderr = ""
            arguments = ["--remote"] if self._process.remote else []
            if self._view_id:
                arguments.append("--shared")
            if self._transparent:
                arguments.append("--transparent")
            self._process.keyboard_modifiers = Qt.NoModifier
            self._process.start(str(executable), arguments)
        elif self._view_id and not self._page_created and state == QProcess.ProcessState.Running:
            self._open_shared_page()
        elif self._ready and state == QProcess.ProcessState.Running:
            self._send("load", url=self._url, zoom=self._page_zoom)

    def url(self) -> QUrl:
        return QUrl(self._url)

    def title(self) -> str:
        return self._title

    def setPageZoom(self, factor: float):
        self._page_zoom = factor
        if self._ready:
            self._send("set_zoom", factor=factor)

    def back(self):
        if self.can_go_back:
            self._send("back")

    def forward(self):
        if self.can_go_forward:
            self._send("forward")

    def reload(self):
        if self._ready:
            self._send("reload")

    def _commit_url(self, url):
        address = QUrl(url)
        self._url = url
        if self._committed_url != address:
            self._committed_url = address
            self.urlChanged.emit(QUrl(address))

    def clear(self):
        if self._url:
            self.setUrl(QUrl("about:blank"))
        self._image = QImage()
        self._discard_surface_widget()
        if self._resize_preview is not None:
            self._cancel_resize_preview()
            self._resize_page()
        self.update()

    def _flush_history_scripts(self):
        # 只跨同一次同步交接。异步回调、导航、尺寸和其他协议命令都是边界。
        if scripts := self.__dict__.pop("_history_scripts", None):
            self._send("evaluate_batch", scripts=scripts)
            if self.__dict__.get("_retained_frontier") and self._view_id and not self._closed:
                self._process._publish_handoff()

    def _finish_history_transfer(self):
        self._flush_history_scripts()
        if self.__dict__.pop("_history_palette_changed", False) and self._ready:
            self._send_theme()

    def runJavaScript(self, script: str, callback: Callable | None = None):
        if callback is None and (self._silent_scripts or self.__dict__.get("_frame_budget")):
            if (scripts := self.__dict__.get("_history_scripts")) is not None:
                scripts.append(script)
                return
            # 没有调用者等待时省去返回值。
            self._send("evaluate", id=0, script=script, silent=True)
            return
        if "_history_scripts" in self.__dict__:
            self._flush_history_scripts()
        self._request("evaluate", callback, script=script)

    def setUserContent(self, scripts, styles):
        self._user_content = (list(scripts), list(styles))
        if self._ready:
            self._send("user_content", scripts=self._user_content[0], styles=self._user_content[1])

    def captureFrame(self, callback: Callable):
        self._request("screenshot", callback)

    def outlineSvg(self, svg: str, callback: Callable):
        self._request("outline_svg", callback, svg=svg)

    def exportSvg(self, svg: str, background: list[int], callback: Callable):
        self._request("export_svg", callback, svg=svg, background=background)

    def getCookies(self, url: QUrl, callback: Callable, source: str = "http"):
        """读取该地址的 cookie。回调收到列表或 None，每项含 name、value、domain、path、
        secure、http_only、same_site、expires（Unix 秒）、max_age（秒）、partitioned。
        source="http" 返回含 HttpOnly 的全部 cookie；"non_http" 按 document.cookie 语义过滤 HttpOnly。
        """
        fields = {"url": bytes(url.toEncoded()).decode("ascii")}
        if source != "http":
            fields["source"] = source
        self._request("get_cookies", callback, **fields)

    def setCookie(self, url: QUrl, cookie, callback: Callable | None = None):
        """写入 cookie。回调收到 True（成功）或 False（参数无效）。

        cookie 可以是 Set-Cookie 格式字符串（如 "MUSIC_U=xxx; Path=/; HttpOnly"），
        也可以是字典：name、value 及可选 domain、path、secure、http_only、
        same_site（"strict"/"lax"/"none"）、max_age（秒）、expires（Unix 秒）、partitioned。
        同时接受 httpOnly、sameSite、maxAge 键名。
        """
        fields = {"url": bytes(url.toEncoded()).decode("ascii")}
        if isinstance(cookie, str):
            fields["cookie"] = cookie
        elif isinstance(cookie, dict):
            for key, value in cookie.items():
                field = _COOKIE_FIELD_NAMES.get(key)
                if field is None:
                    raise ValueError(f"未知的 cookie 属性：{key}")
                fields[field] = value
        else:
            raise TypeError("cookie 必须是字符串或字典")
        self._request("set_cookie", callback, **fields)

    def deleteCookie(self, url: QUrl, name: str, callback: Callable | None = None, *, domain: str | None = None, path: str | None = None):
        """删除该地址下的指定 cookie。回调收到 True（成功）或 False（参数无效）。"""
        fields = {"url": bytes(url.toEncoded()).decode("ascii"), "name": name}
        if domain is not None:
            fields["domain"] = domain
        if path is not None:
            fields["path"] = path
        self._request("delete_cookie", callback, **fields)

    def clearCookies(self, callback: Callable | None = None):
        """清空当前进程中的全部 cookie。回调收到 True。"""
        self._request("clear_cookies", callback)

    def clearSessionCookies(self, callback: Callable | None = None):
        """清空会话 cookie（无 Max-Age/Expires）。回调收到 True。"""
        self._request("clear_session_cookies", callback)

    def requestDebugStats(self, callback: Callable):
        """向宿主查询视图与内存诊断（宿主 debug_stats 命令）。"""
        self._request("debug_stats", callback)
    def _request(self, command, callback, **fields):
        if self._closed or sip.isdeleted(self._process) or self._process.retiring or self._process.state() != QProcess.Running:
            if callback is not None:
                callback(None)
            return
        self._request_id += 1
        if callback is not None:
            self._callbacks[self._request_id] = callback
        self._send(command, id=self._request_id, **fields)

    def _send(self, command: str, **fields):
        if "_history_scripts" in self.__dict__:
            self._flush_history_scripts()
        if not self._closed and not sip.isdeleted(self._process) and not self._process.retiring and self._process.state() == QProcess.Running:
            if self._view_id:
                fields["view_id"] = self._view_id
            packet = {"command": command, **fields}
            if command in {
                "evaluate",
                "evaluate_batch",
                "user_content",
                "presented",
                "move",
                "button",
                "wheel",
                "touch",
                "key",
                "composition",
                "resize",
                "geometry",
            }:
                # 高频输入和长脚本都直接生成一行 UTF-8，保持输入顺序和每个事件的原始精度。
                try:
                    data = orjson.dumps(packet, option=orjson.OPT_APPEND_NEWLINE)
                except orjson.JSONEncodeError:
                    pass
                else:
                    self._process.write(data)
                    return
            self._process.write(json.dumps(packet, ensure_ascii=False).encode() + b"\n")

    def _activate_canvas(self):
        """共享画布由实现绘制带的子类启用。"""

    def _fit_canvas_to_viewport(self):
        # 屏幕报告的可用高度可能比嵌入容器小。按实际视口选择能覆盖整屏的画布组，
        # 避免长图表后的正文落到绘制带之外。只在建页时收紧能力，不改变卡片排版。
        from PyQt5.QtWidgets import QAbstractScrollArea

        area = self.parentWidget()
        while area is not None and not isinstance(area, QAbstractScrollArea):
            area = area.parentWidget()
        viewport = area.viewport() if area is not None else self.window()
        ratio = viewport.devicePixelRatioF()
        height = math.ceil(viewport.height() * ratio)
        if height > 3200 or math.ceil(viewport.width() * ratio) > 4000:
            self._dense_canvas = False
        if height > 1600 or not self._dense_canvas:
            self._quad_requested = False
        return self._dense_canvas

    def _open_shared_page(self):
        self._page_created = True
        # 仅本地助手卡片声明分区能力。旧宿主忽略附加字段，仍按独立视图收帧。
        # 建页与进程选择共用同一份配置，重启时重新计算分区选项。
        options = self._canvas_transport.copy()
        canvas = self._canvas_requested = bool(options)
        if canvas and getattr(self, "_compact_canvas", False):
            options["compact_canvas"] = True
            if getattr(self, "_dense_canvas", False) and self._fit_canvas_to_viewport():
                options["dense_canvas"] = True
                if self.__dict__.get("_quad_requested"):
                    options["quad_canvas"] = True
                    self._quad_canvas = True
        elif canvas and getattr(self, "_paired_canvas", False):
            options["paired_canvas"] = True
            if getattr(self, "_raster_canvas", False):
                options["raster_canvas"] = True
        from .servo_features import scene_rows_enabled

        self._frame_notice_requested = canvas and scene_rows_enabled()
        if self._frame_notice_requested:
            options["frame_notice"] = True
        self._send("create_view", **options)
        self._started()

    def _started(self):
        self._shared_canvas = False
        self._last_resize = None
        self._last_screen = None
        self._close_surface_stream()
        self._release_frame_mapping()
        self._resize_page()
        self._send("focus", focused=self.hasFocus())
        if self._early_ready:
            event, self._early_ready = self._early_ready, False
            self._dispatch(event)

    def _read_error(self):
        self._stderr = (self._stderr + bytes(self._process.readAllStandardError()).decode(errors="replace"))[-2000:]

    def _process_error(self, error):
        if error == QProcess.FailedToStart:
            self._fail(self._process.errorString())

    def _reset_frame_state(self):
        # 进程退出和主动关闭都可能早于控件销毁。旧截图标记也不能吞掉重启后的第一帧。
        self._page_created = self._ready = self._early_ready = False
        self._screenshot_id = None
        self._buffer.clear()
        if self._resize_coalesce_timer is not None:
            self._resize_coalesce_timer.stop()
        self._release_frame_mapping()

    def _finished(self, code, status):
        if (timer := self.__dict__.get("_packet_timer")) is not None and timer.isActive():
            timer.stop()
            self._read(finishing=True)
        self._reset_frame_state()
        termination = 2 if status == QProcess.CrashExit else int(code != 0)
        self.renderProcessTerminated.emit(termination, code)
        if self._error:
            # 页面曾报错后仍可发起请求。退出时结清后续回调，不重复投递失败事件。
            self._discard_page()
            self._cancel_requests()
        else:
            self._fail(self._stderr.strip() or f"Servo 渲染进程退出（{code}）")

    def _discard_page(self):
        self._release_pointer()
        self._reset_controls()
        self.can_go_back = self.can_go_forward = False
        self._cancel_resize_preview()
        self._close_surface_stream()
        self._image = QImage()

    def _fail(self, error):
        self._error = error
        self._discard_page()
        self.update()
        self._cancel_requests(error)

    def _cancel_requests(self, error=None):
        callbacks, self._callbacks = self._callbacks, {}
        if error is not None:
            self.loadFinished.emit(False)
            self.renderFailed.emit(error)
        # 一页的旧回调可能还指向已销毁的 Qt 控件，不能打断其余请求或共享宿主的清理。
        for callback in callbacks.values():
            try:
                callback(None)
            except Exception as exc:
                logger.warning("Servo 取消未完成请求时回调异常 {}", exc)

    def _read(self, *, finishing=False):
        if self._closed or (timer := self.__dict__.get("_packet_timer")) is not None and timer.isActive():
            return
        self._buffer.extend(self._process.readAllStandardOutput())
        deadline = time.perf_counter_ns() + _PACKET_BUDGET_NS
        first = True
        while len(self._buffer) >= self._header.size:
            length, width, height = self._header.unpack_from(self._buffer)
            if length > self._max_bytes or ((width or height) and
                    (not width or not height or width * height * 4 != length)):
                self._fail("Servo 返回的画面尺寸无效")
                self._process.kill()
                return
            end = self._header.size + length
            if len(self._buffer) < end:
                return
            if not first and not finishing and time.perf_counter_ns() >= deadline:
                _defer_packets(self, self._read)
                return
            first = False
            payload, self._buffer = _take_packet(self._buffer, self._header.size, end, bool(width))
            self._consume_packet(payload, width, height)

    def _consume_packet(self, payload, width, height):
        try:
            if width:
                self._receive_pixels(payload, width, height)
            elif payload and not payload[0] and self.__dict__.get("_frame_notice_requested"):
                # 共享画布的二进制通知仍需经过换代、帧带、映射容量和回执检查。
                self._dispatch(_decode_frame_notice(payload))
            else:
                self._dispatch(json.loads(cast(bytearray, payload)))
        except (ValueError, TypeError, KeyError) as exc:
            self._fail(f"Servo 渲染协议错误（{exc}）")
            if not self._view_id:
                self._process.kill()

    def _receive_pixels(self, pixels, width, height):
        if self._screenshot_id is not None:
            callback = self._callbacks.pop(self._screenshot_id, None)
            self._screenshot_id = None
            if callback is not None:
                image = QImage(pixels, width, height, width * 4, QImage.Format_RGBA8888_Premultiplied)
                callback(image.copy())
        elif self._frames_paused:
            self._send("presented")
        else:
            self._present_frame(pixels, width, height)

    def _dispatch(self, event):
        match event["event"]:
            case "ready":
                # 快速宿主可能先交付标准输出，随后 Qt 才发出 started。
                if self._process.state() == QProcess.Starting:
                    self._early_ready = event
                    return
                self._ready = True
                self._shared_canvas = bool(event.get("canvas"))
                self._canvas_requested = False
                if self._shared_canvas:
                    self._activate_canvas()
                self._surface_capable = bool(event.get("shared_texture") or event.get("iosurface")) and _allow_shared_surfaces()
                self._start_surface_stream()
                self._send_theme()
                scripts, styles = self._user_content
                if scripts or styles:
                    self._send("user_content", scripts=scripts, styles=styles)
                if self._frames_paused:
                    self._send("pause_frames", paused=True)
                self._send("load", url=self._url, zoom=self._page_zoom)
            case "load_started":
                self._release_pointer()
                # 热替换文档会复用视图，旧页的窗口模态框不能等到渲染进程退出才关闭。
                for key in list(self._dialogs):
                    self._hide_control(key)
                self.loadStarted.emit()
            case "pointer_lock":
                if event["value"] and self._remote and self.hasFocus() and self.isVisible():
                    self._lock_pointer()
                else:
                    self._release_pointer()
            case "cursor":
                self._page_cursor = _CURSOR_SHAPES.get(event["shape"], Qt.ArrowCursor)
                if self._lock_anchor is None:
                    self.setCursor(self._page_cursor)
            case "title":
                if self._title != event["title"]:
                    self._title = event["title"]
                    self.titleChanged.emit(self._title)
            case "url":
                self.can_go_back = event.get("can_back", False)
                self.can_go_forward = event.get("can_forward", False)
                address = QUrl(event["url"])
                if self._remote or address.matches(self.url(), QUrl.RemoveFragment):
                    self._commit_url(event["url"])
            case "loaded":
                if event["url"] == self._url or (
                    self._remote and QUrl(event["url"] or "").scheme() in {"http", "https"}
                ):
                    if event["ok"]:
                        self._commit_url(event["url"])
                        if self.__dict__.get("_local_ui_wheel"):
                            from ..utils.scroll_elasticity import WebScrollElasticity

                            if self.__dict__.get("_wheel_spring") is None:
                                self._wheel_spring = WebScrollElasticity(self)
                            else:
                                self._wheel_spring.cancel()
                        self.runJavaScript(
                            _scrollbar_script(
                                self.__dict__.get("_local_ui_wheel", False),
                                self.__dict__.get("_smooth_web_wheel", False),
                            )
                        )
                    self.loadFinished.emit(event["ok"])
            case "surface_frame":
                self._receive_surface(event)
            case "surface_failed":
                self._fallback_surface("宿主无法导入共享 GPU surface")
            case "frame":
                width, height = event["width"], event["height"]
                length = width * height * 4
                if self._frames_paused or event["generation"] != self._frame_generation:
                    self._send("presented")
                elif min(width, height) < 1 or length > self._frame_capacity:
                    raise ValueError("共享帧尺寸无效")
                else:
                    # 回执前由本进程独占该帧。复制到 Qt 持有的图像，再允许宿主复用映射。
                    if self._frame_mapping is None:
                        try:
                            self._frame_mapping = mmap.mmap(
                                -1, self._frame_capacity, tagname=self._frame_name, access=mmap.ACCESS_READ
                            )
                        except OSError:
                            self._release_frame_mapping()
                            self._send("frame_buffer", name="", capacity=0, generation=self._frame_generation)
                            self._send("presented")
                            return
                    first, end = event.get("first_row", 0), event.get("end_row", height)
                    first_col = event.get("first_col", 0)
                    end_col = event.get("end_col", width)
                    self._frame_sent_at_unix_ns = event.get("sent_at_unix_ns")
                    if not 0 <= first <= end <= height:
                        raise ValueError("共享帧行区间无效")
                    if not 0 <= first_col <= end_col <= width:
                        raise ValueError("共享帧列区间无效")
                    self._native_rows = bool(event.get("canvas") and event.get("native_rows"))
                    self._present_frame(
                        self._frame_mapping,
                        width,
                        height,
                        first,
                        end,
                        self._frame_generation,
                        first_col=first_col,
                        end_col=end_col,
                    )
            case "frame_metrics":
                self.diagnosticMessage.emit("frame_metrics", json.dumps(event, ensure_ascii=False))
            case "devtools_started":
                self.diagnosticMessage.emit("DevTools", f"127.0.0.1:{event['port']}")
            case "devtools_connection":
                self._confirm_debugger(event["id"])
            case "accessibility":
                self.accessibilityTreeUpdated.emit(event["update"])
            case "diagnostic":
                self.diagnosticMessage.emit(event["level"], event["text"])
            case "locate":
                self._locate(event["key"], event["watch"])
            case "stop_location":
                self._stop_location(event["key"])
            case "notification":
                from ..tray_manager import TrayManager

                TrayManager.get_instance().notify("网页通知 · " + event["title"], event["body"])
            case "media_session":
                self.mediaSessionChanged.emit(event["value"])
            case "favicon":
                self.faviconChanged.emit(event)
            case "fullscreen":
                self.fullScreenChanged.emit(event["value"])
            case "status":
                self.statusTextChanged.emit(event["text"])
            case "control":
                self._show_control(event)
            case "hide_control":
                self._hide_control(event["id"])
            case "console":
                if (spring := self.__dict__.get("_wheel_spring")) is not None and event["text"].startswith("drifox-scroll-edge:"):
                    spring.receive(event["text"].partition(":")[2])
                    return
                self.consoleMessage.emit(event["text"])
            case "console_events":
                self.consoleEvents.emit(event)
                # 已订阅的旧版开发者工具仍通过 diagnosticMessage 接收脱敏文本。
                for entry in event["events"]:
                    self.diagnosticMessage.emit(entry["level"], entry["text"])
            case "popup":
                self.popupRequested.emit(event["url"])
            case "screenshot":
                self._screenshot_id = event["id"]
            case "result":
                callback = self._callbacks.pop(event["id"], None)
                if callback is not None:
                    callback(event["value"])
            case "error":
                self._fail(event["text"])

    def _confirm_debugger(self, key):
        from PyQt5.QtWidgets import QMessageBox

        if not self.isVisible():
            self._send("devtools_reply", key=key, allow=False)
            return
        dialog = QMessageBox(QMessageBox.Question, "Servo 开发者工具", "允许本机调试客户端读取和控制此标签页？",
                             QMessageBox.Yes | QMessageBox.No, self)
        dialog.setDefaultButton(QMessageBox.No)

        def finished(result):
            self._send("devtools_reply", key=key, allow=result == QMessageBox.Yes)
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.open()

    def _show_control(self, event):
        key = event["id"]
        if event["kind"] == "ime":
            self._ime = event
            self.setAttribute(Qt.WA_InputMethodEnabled, True)
            hints = {"Password": Qt.ImhHiddenText | Qt.ImhSensitiveData | Qt.ImhNoPredictiveText,
                     "Email": Qt.ImhEmailCharactersOnly, "Url": Qt.ImhUrlCharactersOnly,
                     "Number": Qt.ImhFormattedNumbersOnly, "Tel": Qt.ImhDialableCharactersOnly}
            self.setInputMethodHints(hints.get(event["type"], Qt.ImhNone))
            QGuiApplication.inputMethod().update(Qt.ImQueryAll)
            return
        if not self.isVisible():
            self._send("control_reply", key=key, value=None)
            return
        if event["kind"] == "select" and event.get("rect"):
            x, y, width, height = event["rect"]
            scale = self.devicePixelRatioF()
            event = dict(event, anchor=[x / scale, self._paint_y + y / scale, width / scale, height / scale])
        from .servo_controls import page_dialog

        # 相同请求 id 被复用时，旧窗口不得向新请求发送回执。
        if key in self._dialogs:
            self._hide_control(key)
        dialog, read = page_dialog(self, event)
        is_select_popup = bool(dialog.property("_servo_select_popup"))
        if is_select_popup:
            # 每个页面只保留一个下拉。通过 finished 同步撤掉旧的应用级事件过滤器。
            for old in list(self._dialogs.values()):
                if not sip.isdeleted(old) and old.property("_servo_select_popup"):
                    old.reject()

        self._dialogs[key] = dialog
        pop_filter = None

        def finished(result):
            nonlocal pop_filter
            if pop_filter is not None:
                pop_filter.detach()
                pop_filter.deleteLater()
                pop_filter = None
            if self._dialogs.get(key) is dialog:
                self._dialogs.pop(key, None)
                # 单选取消也需回传当前项，让 Servo 清掉 :open。多选只在确认时提交。
                value = read() if result or (is_select_popup and not event["multiple"]) else None
                self._send("control_reply", key=key, value=value)
                if not self._dialogs:
                    self._send("focus", focused=self.hasFocus())
            dialog.deleteLater()

        dialog.finished.connect(finished)
        popup_pos = getattr(dialog, "_servo_popup_pos", None)
        if is_select_popup:
            from .servo_select_popup import _SelectPopupFilter

            dialog.setWindowModality(Qt.NonModal)
            pop_filter = _SelectPopupFilter(dialog, self)
            QCoreApplication.instance().installEventFilter(pop_filter)
            dialog.show()
            dialog.raise_()
            if popup_pos is not None:
                dialog.move(*popup_pos)
        else:
            dialog.open()
            if popup_pos is not None:
                dialog.move(*popup_pos)

    def _hide_control(self, key):
        if self._ime and self._ime["id"] == key:
            self._ime = None
            self._composing = False
            if not getattr(self, "_hold_input_method", False):
                self.setAttribute(Qt.WA_InputMethodEnabled, False)
            QGuiApplication.inputMethod().update(Qt.ImQueryAll)
        dialog = self._dialogs.pop(key, None)
        if dialog is not None and not sip.isdeleted(dialog):
            dialog.reject()

    def _locate(self, key, watch):
        try:
            from PyQt5.QtPositioning import QGeoPositionInfo, QGeoPositionInfoSource

            source = QGeoPositionInfoSource.createDefaultSource(self)
        except (ImportError, RuntimeError):
            source = None
        if source is None:
            self._send("position", key=key, position=None)
            return
        self._location_sources[key] = source

        def finish(position):
            if self._location_sources.get(key) is source:
                self._send("position", key=key, position=position)
                if not watch:
                    self._stop_location(key)

        def updated(info):
            coord = info.coordinate()
            if not info.isValid() or not info.hasAttribute(QGeoPositionInfo.HorizontalAccuracy):
                finish(None)
                return
            finish({"latitude": coord.latitude(), "longitude": coord.longitude(),
                    "accuracy": info.attribute(QGeoPositionInfo.HorizontalAccuracy),
                    "altitude": coord.altitude() if coord.type() == coord.Coordinate3D else None,
                    "altitude_accuracy": None, "heading": None, "speed": None})

        source.positionUpdated.connect(updated)
        source.updateTimeout.connect(lambda: finish(None))
        source.error.connect(lambda _: finish(None))
        if watch:
            source.startUpdates()
        else:
            source.requestUpdate()

    def _stop_location(self, key):
        if source := self._location_sources.pop(key, None):
            source.stopUpdates()
            source.deleteLater()

    def _reset_controls(self):
        for key in list(self._location_sources):
            self._stop_location(key)
        for key in list(self._dialogs):
            self._hide_control(key)
        if self._ime:
            self._hide_control(self._ime["id"])

    def inputMethodQuery(self, query):
        if query == Qt.ImCursorRectangle and self._ime:
            x, y, w, h = self._ime["rect"]
            scale = self.devicePixelRatioF()
            return QRectF(x / scale, self._paint_y + y / scale, w / scale, h / scale)
        return super().inputMethodQuery(query)

    def inputMethodEvent(self, event):
        # Servo 对部分由脚本聚焦的 input / 弹窗文本框不会发 InputMethod
        # control，self._ime 为空；但只要 Qt 输入法事件已到达，仍需把组合串
        # 转发给 host（host 的 composition 直接送入 Servo 当前焦点元素），
        # 否则这些输入框完全无法用中文输入法打字。
        commit = event.commitString()
        preedit = event.preeditString()
        if commit or (self._composing and not preedit):
            if not self._composing:
                self._send("composition", state="Start", data="")
            self._send("composition", state="Update", data=commit)
            self._send("composition", state="End", data=commit)
            self._composing = False
        if preedit:
            if not self._composing:
                self._send("composition", state="Start", data="")
            self._send("composition", state="Update", data=preedit)
            self._composing = True
        event.accept()

    def _send_theme(self):
        if "_history_scripts" in self.__dict__:
            # 入池和出池时父控件的调色板不同，只发布交接落定后的主题。
            self._history_palette_changed = True
            return
        dark = self.palette().color(QPalette.Window).lightness() < 128
        self._send("set_theme", dark=dark)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.PaletteChange and getattr(self, "_ready", False):
            self._send_theme()

    def _record_frame_metric(self, stage, elapsed_ns):
        if not self._frame_metrics_enabled:
            return
        samples = self._frame_metrics_samples.setdefault(stage, [])
        samples.append(elapsed_ns)
        if len(samples) > 512:
            del samples[:256]
        frame_samples = self._frame_metrics_samples[stage]
        if stage not in {"qimage_update", "iosurface_blit"} or len(frame_samples) < 120:
            return

        def summarize(values):
            if not values:
                return {"count": 0, "avg_us": 0, "p95_us": 0, "max_us": 0}
            ordered = sorted(values)
            return {
                "count": len(values),
                "avg_us": round(sum(values) / len(values) / 1000, 2),
                "p95_us": round(ordered[(len(ordered) - 1) * 95 // 100] / 1000, 2),
                "max_us": round(ordered[-1] / 1000, 2),
            }

        summary = {
            "pipeline": "qt",
            "frames": len(frame_samples),
            "ipc_notice_to_qt": summarize(self._frame_metrics_samples.get("ipc_notice_to_qt", [])),
            stage: summarize(frame_samples),
            "qt_paint": summarize(self._frame_metrics_samples.get("qt_paint", [])),
        }
        self._frame_metrics_samples.clear()
        self.diagnosticMessage.emit("frame_metrics", json.dumps(summary, ensure_ascii=False))

    def _finish_frame_metrics(self, started, stage="qimage_update"):
        if not self._frame_metrics_enabled:
            return
        if started is not None:
            self._record_frame_metric(stage, time.perf_counter_ns() - started)
        sent_at = self._frame_sent_at_unix_ns
        self._frame_sent_at_unix_ns = None
        if sent_at is not None:
            try:
                self._record_frame_metric("ipc_notice_to_qt", max(0, time.time_ns() - int(sent_at)))
            except (TypeError, ValueError):
                pass

    def _start_surface_stream(self):
        if not self._surface_capable or self._closed or not self.isVisible():
            return
        if self._surface_receiver is None:
            try:
                from .servo_iosurface import SurfaceReceiver

                receiver = SurfaceReceiver()
            except (ImportError, AttributeError, OSError, ValueError) as exc:
                self._surface_capable = False
                logger.warning("Servo 无法启用共享纹理，继续使用像素帧 {}", exc)
                return
            self._surface_receiver = receiver
            self.destroyed.connect(partial(receiver.close))
            # 作废启用前已经在管道里的共享内存帧。
            self._frame_generation += 1
            self._release_frame_mapping()
        # 再次显示时请求一帧，覆盖隐藏期间跳过的更新。
        self._send("surface_stream", service=self._surface_receiver.name)
        if self.__dict__.get("_band_pending") is not None:
            self._send("surface_probe", enabled=True)

    def _discard_surface_widget(self):
        widget = self.__dict__.get("_surface_widget")
        if widget is not None:
            self._surface_widget = None
            widget.hide()
            widget.deleteLater()

    def _close_surface_stream(self):
        self._surface_capable = False
        if self._surface_receiver is not None:
            self._surface_receiver.close()
            self._surface_receiver = None
        self._discard_surface_widget()

    def _fallback_surface(self, reason):
        if self._surface_receiver is None:
            return
        logger.warning("Servo 共享纹理不可用，切回像素帧 {}", reason)
        self._close_surface_stream()
        self._image_generation = None
        # 先建立全新映射，再要求宿主重画。即使网页静止也会收到完整的基准帧。
        self._resize_page()
        self._send("surface_stream", service=None)

    def _receive_surface(self, event):
        receiver = self._surface_receiver
        width, height = event["width"], event["height"]
        if receiver is None:
            self._send("presented")
            return
        try:
            if min(width, height) < 1 or width * height * 4 > self._max_bytes:
                raise ValueError("共享纹理尺寸无效")
            try:
                ref = receiver.receive(width, height, event)
            except TypeError:
                # 保持第三方 receiver 与旧版测试替身的兼容性。
                ref = receiver.receive(width, height)
            try:
                stale = bool(self._last_resize) and (width, height) != self._last_resize[:2]
                if (
                    self._frames_paused
                    or not self.isVisible()
                    or not self._last_resize
                    or (stale and not self._can_present_stale_frame(width, height))
                ):
                    self._send("presented")
                    return
                # 切带时只附带左上角的 RGBA。沿用聊天卡片的标记与输入排队逻辑。
                self._frame_sent_at_unix_ns = event.get("sent_at_unix_ns")
                self._present_frame(bytes(event.get("pixel") or ()), width, height, surface=ref)
            finally:
                receiver.release(ref)
        except (ImportError, AttributeError, OSError, RuntimeError, ValueError) as exc:
            self._fallback_surface(exc)
            self._send("presented")

    def initial_frame_has_ink(self) -> bool | None:
        """透明文档首帧是否已有可见像素。只在需要撤掉加载占位时调用。

        原生 IOSurface 不做 GPU 读回；None 表示沿用宿主帧到达判据。
        软件图像在 Qt 自有缓冲内，以小尺寸 C++ 缩图检查 alpha，不扫描/复制完整帧。
        """
        if self._surface_widget is not None:
            return None
        image = self._image
        if image.isNull():
            return False
        if not image.hasAlphaChannel():
            return True
        sample = image.scaled(
            min(48, image.width()), min(48, image.height()),
            Qt.IgnoreAspectRatio, Qt.SmoothTransformation,
        )
        return any(
            sample.pixel(x, y) >> 24
            for y in range(sample.height())
            for x in range(sample.width())
        )

    def _can_present_stale_frame(self, width, height) -> bool:
        """resize 拖拽中到达的旧尺寸帧能否拉伸呈现。

        全页视图（``_paint_y == 0``、无分段切带）把旧帧按当前尺寸缩放铺满，
        拖动中内容即时跟随（时间列等右侧列不再等新帧才回位）；长卡片分段视图
        的帧高随宽度变化，拉伸会错位，仍丢弃等匹配帧。Windows 的 Qt ANGLE 是
        ES2 上下文，glBlitFramebufferANGLE 不接受缩放 blit（GL_INVALID_OPERATION），
        同样丢弃旧帧等下一张匹配尺寸的帧。
        """
        if self._paint_y or self.__dict__.get("_band_pending") is not None:
            return False
        if sys.platform == "win32":
            return False
        return width >= 16 and height >= 16

    def _present_frame(
        self, pixels, width, height, first=0, end=None, generation=None, first_col=0, end_col=None, *, surface=None
    ):
        metrics_started = time.perf_counter_ns() if self._frame_metrics_enabled else None
        if surface is not None:
            if self._surface_widget is None:
                from .servo_iosurface import SurfaceWidget

                self._surface_widget = SurfaceWidget(self)
                page = self.__dict__.get("_page")
                cover = page.__dict__.get("_history_cover") if page is not None else None
                if cover is not None:
                    cover.hold_surface(self._surface_widget)
            last = self._last_resize
            if last and (width, height) != last[:2]:
                # 旧尺寸帧：按当前控件尺寸缩放铺满，跟随 resize 拖动。
                self._surface_widget.present(
                    surface, width, height, self._paint_y, self.width(), self._surface_height()
                )
            else:
                self._surface_widget.present(surface, width, height, self._paint_y)
            self._image_y = self._paint_y
            if not self._image.isNull():
                self._image = QImage()
                self.update()
            self._send("presented")
            self.framePresented.emit()
            self._finish_frame_metrics(metrics_started, "iosurface_blit")
            return
        # 第一次到达新尺寸的像素帧可能仍是旧排版。下一帧同尺寸才换掉预览，
        # 并在退出当前回调、释放共享映射的临时引用之后提交最新尺寸。
        if (
            self._resize_preview is not None
            and self._resize_guard is not None
            and self._last_resize
            and self._last_resize[:2] == (width, height)
            and self._image.width() == width
            and self._image.height() == height
        ):
            self._resize_guard.start(0)
        ratio = self.devicePixelRatioF()
        # 管道、截图和旧宿主始终使用 RGBA。只有本次明确标记的 macOS 共享映射为 BGRA。
        image_format = (
            QImage.Format_ARGB32_Premultiplied
            if self.__dict__.get("_native_rows") and pixels is self._frame_mapping
            else QImage.Format_RGBA8888_Premultiplied
        )
        stride = width * 4
        end_col = width if end_col is None else end_col
        if (
            end is None
            or generation != self._image_generation
            or self._image.format() != image_format
            or self._image_y != self._paint_y
            or self._image.width() != width
            or self._image.height() != height
            or self._image.devicePixelRatioF() != ratio
        ):
            first, end, first_col, end_col = 0, height, 0, width
        if first == end or first_col == end_col:
            self._send("presented")
            self._finish_frame_metrics(None)
            return
        full_width = first_col == 0 and end_col == width
        if full_width:
            if (
                self._image.isNull()
                or self._image.width() != width
                or self._image.height() != height
                or self._image.format() != image_format
            ):
                self._image = QImage(width, height, image_format)
            # Servo 的共享映射会在 presented 回执后立即复用。复制进 Qt 自有图像，
            # 但复用目标缓冲区，避免逐帧分配整幅图像和像素格式转换。
            image_bits = self._image.bits()
            if image_bits is None:
                raise ValueError("无法为 Servo 分配图像缓冲区")
            image_bits.setsize(stride * height)
            # 整行连续，可以直接按物理像素复制。局部列仍交给 Qt 处理跨行步长。
            start, stop = first * stride, end * stride
            image_bits[start:stop] = memoryview(pixels)[start:stop]
        else:
            column_width = end_col - first_col
            offset = first * stride + first_col * 4
            image = QImage(
                memoryview(pixels)[offset:],
                column_width,
                end - first,
                stride,
                image_format,
            )
            painter = QPainter(self._image)
            painter.scale(1 / ratio, 1 / ratio)
            painter.setCompositionMode(QPainter.CompositionMode_Source)
            painter.drawImage(QPoint(first_col, first), image)
            painter.end()
            # framePresented 可能同步切换映射，先释放临时 QImage 借用的 mmap。
            del image
        if full_width and first == 0 and end == height:
            self._image.setDevicePixelRatio(ratio)
            # 预览只在控件变动和交接时画，收到中间帧无需重复缩放同一张图。
            if self._resize_preview is None:
                self.update()
        else:
            top = math.floor(first / ratio)
            left = math.floor(first_col / ratio)
            self.update(
                left,
                self._paint_y + top,
                math.ceil(end_col / ratio) - left,
                math.ceil(end / ratio) - top,
            )
        self._image_generation = generation
        self._image_y = self._paint_y
        # Servo 的共享缓冲区只有在像素复制完成后才可复用。
        self._send("presented")
        self.framePresented.emit()
        self._finish_frame_metrics(metrics_started)

    def shutdownRenderer(self):
        process = self._process
        if self._closed:
            return
        self._closed = True
        self._disconnect_display()
        self._discard_page()
        self._callbacks.clear()
        self._user_content = ([], [])
        self.__dict__.pop("_history_scripts", None)
        if (timer := self.__dict__.get("_packet_timer")) is not None:
            timer.stop()
        self._reset_frame_state()
        if self._view_id:
            process.detach(self._view_id)
            return
        if sip.isdeleted(process) or process.retiring:
            return
        process.readyReadStandardOutput.disconnect(self._read)
        process.readyReadStandardError.disconnect(self._read_error)
        process.started.disconnect(self._started)
        process.errorOccurred.disconnect(self._process_error)
        process.finished.disconnect(self._finished)
        process.close_view()

    def setResizeColumns(self, columns: tuple[tuple[int, int, int], ...]) -> None:
        """整页列表可指定随右缘平移的区域，每项为逻辑像素 (上沿, 下沿, 距右边缘宽度)。"""
        self._resize_columns = columns

    def setViewportResizePreview(self, enabled: bool) -> None:
        """Allow the resize preview even when this view is outside a splitter."""
        self._preview_viewport_resize = bool(enabled)

    def _begin_resize_preview(self, width: int, height: int, scale: float) -> None:
        image = self._image
        if (
            image.isNull() or self._closed or not self.isVisible() or self._surface_receiver is not None
            or image.devicePixelRatioF() != scale or (image.width(), image.height()) == (width, height)
            or self._paint_y or self._image_y or height != round(self.height() * scale)
            or self.__dict__.get("_band_pending") is not None
        ):
            return
        columns = bool(self._resize_columns) and image.height() == height
        if not columns:
            # 只对分栏内的完整页面做临时预览。收起时的占位小图不能拿来放大。
            if min(width, height, image.width(), image.height()) < 16 * scale:
                return
            if not self._preview_viewport_resize:
                parent = self.parentWidget()
                while parent is not None and not isinstance(parent, QSplitter):
                    parent = parent.parentWidget()
                if parent is None:
                    return
        if self._resize_guard is None:
            self._resize_guard = QTimer(self)
            self._resize_guard.setSingleShot(True)
            self._resize_guard.timeout.connect(self._finish_resize_preview)
        # 隐式共享 Qt 已持有的成品帧，旧尺寸迟到的脏区不能改写这份预览。
        if self._resize_preview is None:
            self._resize_preview = QImage(image)
        # 正常由第二张同尺寸帧交接。静态页可能只有一帧，超时也要提交最新尺寸。
        self._resize_guard.start(90)
        self.update()

    @classmethod
    def flush_splitter_resizes(cls, window: QWidget) -> None:
        # 拖动中可以合并中间尺寸。松手不等下一帧或超时，直接下发末次视口。
        # 只访问确实推迟过提交的视图，不遍历主窗口中的消息和后台插件。
        for view in tuple(cls._pending_splitter_views):
            if not sip.isdeleted(view) and view.window() is window and view.isVisible():
                cls._pending_splitter_views.discard(view)
                view._resize_page()

    def _cancel_resize_preview(self):
        self._pending_splitter_views.discard(self)
        self._resize_preview = None
        if self._resize_guard is not None:
            self._resize_guard.stop()

    def _finish_resize_preview(self):
        self._pending_splitter_views.discard(self)
        guard = self._resize_guard
        if guard is not None and self.isVisible() and not self._closed and not self._frames_paused:
            # 0 表示已收到第二张匹配帧，才可用它做下一次预览的底图。
            # 超时且仍在拖动时只推进视口，避免把首帧的旧排版带入下一拍。
            if guard.interval() == 0:
                self._resize_preview = None
            self._resize_page()
            if guard.isActive():
                return
        self._resize_preview = None
        self.update()

    def setResizeCoalescingInterval(self, interval_ms: int) -> None:
        # 连续尺寸变化合并处理，只向 Servo 提交最新视口。
        self._resize_coalesce_interval_ms = max(0, int(interval_ms))
        if self._resize_coalesce_interval_ms and self._resize_coalesce_timer is None:
            self._resize_coalesce_timer = QTimer(self)
            self._resize_coalesce_timer.setSingleShot(True)
            self._resize_coalesce_timer.timeout.connect(self._resize_page)
        elif not self._resize_coalesce_interval_ms and self._resize_coalesce_timer is not None:
            self._resize_coalesce_timer.stop()

    def setHoverSafePoint(self, x: float, y: float) -> None:
        """指针离开视口时把 Servo 指针挪到该逻辑坐标（页面在此放 1×1 无样式元素）。

        Servo 不向页面发 mouseleave：指针移出控件后 :hover 与标题滑动会卡在最后一行。
        离开时 move 到安全点让渲染器重新命中并派发 mouseleave；未设置时不改变行为。
        """
        self._hover_safe_point = QPointF(float(x), float(y))

    def leaveEvent(self, event):
        super().leaveEvent(event)
        safe = self.__dict__.get("_hover_safe_point")
        if safe is not None and getattr(self, "_lock_anchor", None) is None:
            self._send_pointer("move", safe)
    def setFramesPaused(self, paused):
        if paused == self._frames_paused:
            return
        self._frames_paused = paused
        if paused:
            self._cancel_resize_preview()
        if self._resize_coalesce_timer is not None:
            self._resize_coalesce_timer.stop()
        if not paused:
            # 宿主暂停时把 Servo surface 缩到了 1×1。即使 QWidget 尺寸未变，
            # 恢复前也必须重发 viewport 尺寸，再解除暂停。
            self._last_resize = None
        self._resize_page()
        self._send("pause_frames", paused=paused)
        # 保留最后一帧，最小化恢复时在 Servo 新帧到达前继续显示已绘制内容，
        # 避免清空图像后短暂露出 QWidget 的白色默认背景。
        if paused and not self._preserve_hidden_frame:
            self._image = QImage()
            self._discard_surface_widget()

    def _disconnect_display(self):
        for connection in self._display_signals:
            QObject.disconnect(connection)
        self._display_signals.clear()

    @pyqtSlot()
    def _watch_display(self):
        """跟随当前窗口所在屏幕，切屏后解除旧屏幕的刷新率监听。"""
        self._disconnect_display()
        if self._closed or not self.isVisible():
            return
        window = self.window().windowHandle()
        if window is not None:
            self._display_signals.append(window.screenChanged.connect(self._watch_display))
            screen = window.screen()
            if screen is not None:
                self._display_signals.append(screen.refreshRateChanged.connect(self._watch_display))
        self._resize_page()

    def hideEvent(self, event):
        """隐藏即暂停帧。子类自带延迟冻结策略时用 ``_manage_hidden_frame_pause=False`` 接管。"""
        # 父窗口销毁时，Qt 仍可能向已清空 Python 状态的包装对象发送隐藏和失焦事件。
        if self.__dict__.get("_closed", True):
            return super().hideEvent(event)
        if self._lock_anchor is not None:
            self._send("focus", focused=False)
        self._release_pointer()
        self._stop_web_wheel()
        # Qt 的下拉是独立顶层窗口，页面被热替换或切走时不会跟随父控件隐藏。
        for dialog in list(self._dialogs.values()):
            if not sip.isdeleted(dialog) and dialog.objectName() == "servoSelectDialog":
                dialog.reject()
        super().hideEvent(event)
        self._disconnect_display()
        if self._manage_hidden_frame_pause:
            self.setFramesPaused(True)

    def showEvent(self, event):
        super().showEvent(event)
        if self._manage_hidden_frame_pause:
            self.setFramesPaused(False)
        self._start_surface_stream()
        if self._remote or self.__dict__.get("_composite_band"):
            self._watch_display()
        if self._remote and self.hasFocus():
            self._send("focus", focused=True)

    def _release_frame_mapping(self):
        if self._frame_mapping is not None:
            self._frame_mapping.close()
            self._frame_mapping = None
        if self._frame_file is not None:
            self._frame_file.close()
            self._frame_file = None
        self._frame_capacity = 0
        self._frame_name = ""

    def _resize_frame_mapping(self, size):
        if self._closed or sip.isdeleted(self._process) or self._process.retiring or self._process.state() != QProcess.Running:
            return
        if self._frames_paused:
            size = 0
        needed = _frame_buffer_capacity(size, self._max_bytes)
        current = self._frame_capacity
        if needed == current:
            return
        # 混排交接时只借用原页自己的映射，不复用别页字节。停滚归还多余容量。
        reserved = self.__dict__.get("_sparse_canvas") and self.__dict__.get("_reserve_rows")
        if reserved and 0 < needed < current <= 6 * 1024 * 1024:
            return
        if needed > current:
            # 连续拖拽放大时，每 1px 宽度都会增加几 KB 像素字节；按精确容量重映射会让
            # 每一帧都重建临时文件/mmap 并通知 Servo host 重新映射（在途帧作废 → 画面发滞）。
            # 初始按精确容量（不额外占内存），之后的扩容预留 25%（至少 64KB）余量。
            capacity = needed
            if current > 0:
                headroom = max(64 * 1024, needed // 4)
                capacity = min(self._max_bytes, needed + headroom)
            if reserved and needed <= 6 * 1024 * 1024:
                # 文件容量和实际发布高度分离，新增像素按需提交，映射只在跨段时更换。
                quantum = 1024 * 1024
                capacity = min(self._max_bytes, 6 * quantum, ((capacity + quantum - 1) // quantum) * quantum)
        elif current >= needed > current // 2:
            return  # 缩容不超过一半：沿用旧映射
        else:
            capacity = needed  # 缩到一半以下（或暂停归零）：释放多余内存
        name = ""
        self._release_frame_mapping()
        if capacity and size <= capacity:
            if sys.platform == "win32":
                name = "DriFox-Servo-" + secrets.token_hex(16)
            else:
                try:
                    self._frame_file = tempfile.NamedTemporaryFile(prefix="DriFox-Servo-")
                    self._frame_file.truncate(capacity)
                    self._frame_mapping = _map_frame_file(self._frame_file.fileno(), capacity)
                    name = self._frame_file.name
                except OSError:
                    self._release_frame_mapping()
            if name:
                self._frame_name = name
                self._frame_capacity = capacity
        self._frame_generation += 1
        self._send("frame_buffer", name=name, capacity=self._frame_capacity, generation=self._frame_generation)

    def _surface_height(self):
        return self.height()

    def _resize_page(self, *, band_height=None):
        if self._resize_coalesce_timer is not None and self._resize_coalesce_timer.isActive():
            self._resize_coalesce_timer.stop()
        # 暂停期（离屏/隐藏）不下发尺寸：宿主的 hide() 会跳过绘制，而 resize 会
        # 重新唤醒 viewport 更新，等于把刚停下的页面又拉起来。帧映射仍要在这里
        # 释放（capacity=0），否则共享内存会一直挂在暂停的页面上。
        if self._frames_paused:
            self._resize_frame_mapping(0)
            return
        scale = self.devicePixelRatioF()
        screen = self.screen()
        if screen:
            rect = self.window().frameGeometry()
            full, available = screen.size(), screen.availableSize()
            follow_screen = self._remote or self.__dict__.get("_composite_band", False)
            hz = screen.refreshRate() if follow_screen else 0.0
            hz = hz if math.isfinite(hz) else 0.0
            if follow_screen and self.__dict__.get("_stream_rows") and 50 <= hz < 90:
                # macOS 已隔离静态区域时每帧留约 12 ms，减少文字揭示的重复合成。
                # 不降低高刷屏本身的频率，结束或换为复杂内容时恢复系统时钟。
                cadence = 84.0 if sys.platform == "darwin" and self.__dict__.get("_compact_lines") else 90.0
                hz = max(hz, cadence)
            # 文字揭示和指针移动都会触发绘制带检查。窗口未动时复用物理像素坐标。
            metrics = (rect, full, available, scale, hz)
            if self._last_screen is None or metrics != self.__dict__.get("_screen_metrics"):
                self._screen_metrics = metrics
                dimensions = (full.width(), full.height(), available.width(), available.height(), *rect.getRect())
                pixels = tuple(round(v * scale) for v in dimensions)
                if (pixels, hz) != self._last_screen:
                    self._last_screen = (pixels, hz)
                    timing = {"refresh_hz": hz} if follow_screen else {}
                    self._send("geometry", size=pixels[:2], available=pixels[2:4], rect=pixels[4:], **timing)
        width = max(1, round(self.width() * scale))
        height = max(1, round((self._surface_height() if band_height is None else band_height) * scale))
        if (
            self.__dict__.get("_retained_frontier") and self.__dict__.get("_compact_canvas")
            and (visibility := self.__dict__.get("_canvas_visibility")) is not None
            and visibility.defer_growth(self, width, height)
        ):
            return
        size = (width, height, scale)
        if self._surface_receiver is None:
            # 相同尺寸也可能刚释放了映射，或停滚后需要归还预留空间。
            needed = width * height * 4
            if size != self._last_resize or not needed <= self._frame_capacity < 2 * needed:
                self._resize_frame_mapping(needed)
        if size == self._last_resize:
            return
        if self._last_resize is not None and self._preview_splitter_resize:
            self._begin_resize_preview(width, height, scale)
        self._last_resize = size
        self._send(
            "resize",
            width=width,
            height=height,
            scale=scale,
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._resize_preview is not None and not self._frames_paused:
            self._pending_splitter_views.add(self)
            self.update()
            return
        timer = self.__dict__.get("_resize_coalesce_timer")
        if timer is None or self._frames_paused or not self._resize_coalesce_interval_ms:
            self._resize_page()
        elif not timer.isActive():
            timer.start(self._resize_coalesce_interval_ms)
        # 长卡片由 Qt 高度变化触发重排时，Servo 仍可能保留上一绘制带的页面偏移。
        # 折叠框展开/收起会在同一帧改变卡片高度，旧绘制带继续显示就会把内容画到
        # 可视区域上方，并在下方留下空白。CodeWebViewer 提供的带同步需要等本次
        # resize 完成后再读 visibleRegion，延后一帧可避开旧尺寸布局。
        if self.__dict__.get("_is_js_ready") and not self.__dict__.get("_band_sync_queued"):
            self._band_sync_queued = True
            QTimer.singleShot(0, self._flush_band_sync)

    def _flush_band_sync(self):
        # 同一轮布局可能多次改变尺寸，只用最终可见区域校正一次。
        self._band_sync_queued = False
        if self.__dict__.get("_is_js_ready") and not self.__dict__.get("_closed"):
            sync_band = getattr(self, "_sync_visible_band", None)
            if callable(sync_band):
                sync_band()

    def _frame_draw_y(self):
        return self._image_y

    def _draw_resize_preview(self, painter: QPainter, image: QImage) -> None:
        ratio = image.devicePixelRatioF()
        if self._resize_columns and image.height() == round(self.height() * ratio):
            self._draw_resized_columns(painter, image)
            return

        # 通用页没有 DOM 列边界。只在右侧/底部找到连续的背景带时平移边栏，
        # 缩小时裁掉多余内容，放大时只补一列/行背景，不能把正文当成九宫格拉伸。
        def spans(source: int, target: int, horizontal: bool):
            # 源起点、源长度、目标起点、目标长度均为物理像素。
            length = min(source, target)
            if source != target:
                pad = round(4 * ratio)
                for inset in (40, 48, 32, 56, 64, 24, 16, 8):
                    edge = round(inset * ratio)
                    if edge + pad >= length:
                        continue
                    split = source - edge
                    # 相邻切片错开 1px 比较，整条带内每行（列）都必须沿拖动方向等色。
                    start = split - pad
                    if horizontal:
                        a = image.copy(start, 0, 2 * pad, image.height())
                        b = image.copy(start + 1, 0, 2 * pad, image.height())
                    else:
                        a = image.copy(0, start, image.width(), 2 * pad)
                        b = image.copy(0, start + 1, image.width(), 2 * pad)
                    if a != b:
                        continue
                    yield 0, length - edge, 0, length - edge
                    if target > source:
                        yield split, 1, split, target - source
                    yield split, edge, target - edge, edge
                    return
            # 图片、渐变或密集文字没有安全拼缝，保留原尺寸等待新帧。
            yield 0, length, 0, length

        painter.scale(1 / ratio, 1 / ratio)
        columns = tuple(spans(image.width(), round(self.width() * ratio), True))
        for sy, sh, y, h in spans(image.height(), round(self.height() * ratio), False):
            for sx, sw, x, w in columns:
                painter.drawImage(QRectF(x, y, w, h), image, QRectF(sx, sy, sw, sh))

    def _draw_resized_columns(self, painter: QPainter, image: QImage) -> None:
        # 原图只裁切和平移。按行取标题与右栏之间的留白，拉宽时补齐选中行的底色。
        ratio = image.devicePixelRatioF()
        source = round(image.width() / ratio)
        delta = self.width() - source
        if not delta:
            painter.drawImage(QPoint(), image)
            return
        left = QRegion(self.rect())
        right = QRegion()
        for top, bottom, inset in self._resize_columns:
            split = source - inset
            if split <= 0 or bottom <= top or top >= self.height():
                continue
            right |= QRegion(split + delta, top, inset, bottom - top)
            left -= QRegion(min(split, split + delta), top, inset + abs(delta), bottom - top)
            if delta > 0:
                # 只复制间隙内的一列背景像素，保留搜索框上下边线和选中行底色。
                painter.drawImage(
                    QRectF(split, top, delta, bottom - top),
                    image,
                    QRectF(round(split * ratio), top * ratio, 1, (bottom - top) * ratio),
                )
        painter.setClipRegion(left)
        painter.drawImage(QPoint(), image)
        painter.setClipRegion(right)
        painter.drawImage(QPoint(delta, 0), image)

    def paintEvent(self, event):
        metrics_started = time.perf_counter_ns() if self._frame_metrics_enabled else None
        painter = QPainter(self)
        if self._image.isNull() and self._preserve_hidden_frame:
            painter.fillRect(self.rect(), self.palette().window())
        if self._error:
            painter.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap, self._error)
        elif not self._image.isNull():
            if self._resize_preview is not None:
                self._draw_resize_preview(painter, self._resize_preview)
            elif (spring := self.__dict__.get("_wheel_spring")) is not None and spring.shift:
                spring.paint(painter, self._image, QPoint(0, self._frame_draw_y()))
            else:
                painter.drawImage(QPoint(0, self._frame_draw_y()), self._image)
        painter.end()
        if metrics_started is not None:
            self._record_frame_metric("qt_paint", time.perf_counter_ns() - metrics_started)

    def _sync_mouse_modifiers(self, modifiers):
        # Servo 的同一进程共用修饰键状态，button 命令本身不带修饰键。
        # 切换焦点可能漏掉按下或松开，只在状态不符时补齐差异，先松开再按下。
        target = modifiers & _MODIFIER_MASK
        current = self._process.keyboard_modifiers
        if current == target:
            return
        for down in (False, True):
            changed = (target & ~current) if down else (current & ~target)
            for key, flag in _MODIFIER_KEYS.items():
                if changed & flag:
                    current ^= flag
                    kind = QEvent.KeyPress if down else QEvent.KeyRelease
                    self._key(QKeyEvent(kind, key, current), down)

    def _send_pointer(self, command, point, *, clamp_drag=False, modifiers=None, **fields):
        # 长卡片可能先排队，等新画面到达才发送。此时再用最终绘制带裁剪拖动与松键坐标。
        if modifiers is not None:
            self._sync_mouse_modifiers(modifiers)
        if clamp_drag:
            point = self._left_drag_point(point)
        scale = self.devicePixelRatioF()
        self._send(command, x=point.x() * scale, y=(point.y() - self._paint_y) * scale, **fields)

    def event(self, event):
        kind = event.type()
        if kind == QEvent.WindowActivate and getattr(self, "_remote", False) and self.hasFocus():
            self._send("focus", focused=True)
        if kind == QEvent.WindowDeactivate and getattr(self, "_lock_anchor", None) is not None:
            self._release_pointer()
            self._send("focus", focused=False)
        if kind == QEvent.ShortcutOverride and (
            (self._lock_anchor is not None and event.key() == Qt.Key_Escape)
            or any(event.matches(action) for action in (QKeySequence.Paste, QKeySequence.Copy, QKeySequence.Cut, QKeySequence.SelectAll))
        ):
            event.accept()
            return True
        # Cocoa 单独派发像素滚动和原生捏合。原始触控板坐标再送 Servo 会叠加独立的视口缩放。
        if sys.platform == "darwin" and isinstance(event, QTouchEvent):
            device = event.device()
            if device is not None and device.type() == QTouchDevice.TouchPad:
                event.accept()
                return True
        if kind in (QEvent.TouchBegin, QEvent.TouchUpdate, QEvent.TouchEnd):
            if not self.__dict__.get("_user_zoom", False):
                if kind == QEvent.TouchBegin:
                    self._ignore_multi_touch = False
                if len(event.touchPoints()) > 1 and not self._ignore_multi_touch:
                    # 第二指加入时取消已发给 Servo 的按下并忽略整组触点，避免宿主按多点触摸捏合缩放。
                    for key, pos in self._touch_points.items():
                        self._send_pointer("touch", pos, phase="Cancel", id=key, pen=False)
                    self._touch_points.clear()
                    self._ignore_multi_touch = True
                if self._ignore_multi_touch:
                    if kind == QEvent.TouchEnd:
                        self._ignore_multi_touch = False
                    event.accept()
                    return True
            phases = {Qt.TouchPointPressed: "Down", Qt.TouchPointMoved: "Move", Qt.TouchPointReleased: "Up"}
            for point in event.touchPoints():
                phase = phases.get(point.state())
                if phase:
                    self._send_pointer("touch", point.pos(), phase=phase, id=point.id(), pen=False)
                    if phase == "Up":
                        self._touch_points.pop(point.id(), None)
                    else:
                        self._touch_points[point.id()] = point.pos()
            event.accept()
            return True
        if kind == QEvent.TouchCancel:
            self._ignore_multi_touch = False
            for key, pos in self._touch_points.items():
                self._send_pointer("touch", pos, phase="Cancel", id=key, pen=False)
            self._touch_points.clear()
            event.accept()
            return True
        if kind == QEvent.NativeGesture and event.gestureType() == Qt.ZoomNativeGesture:
            factor = min(2.0, max(0.5, 1.0 + event.value()))
            if self.receivers(self.controlWheel):
                pos = event.localPos()
                self.controlWheel.emit(factor, pos.x(), pos.y())
            elif self.__dict__.get("_user_zoom", False):
                self.setPageZoom(min(5.0, max(0.25, self._page_zoom * factor)))
            event.accept()
            return True
        return super().event(event)

    def tabletEvent(self, event):
        phases = {QEvent.TabletPress: "Down", QEvent.TabletRelease: "Up", QEvent.TabletMove: "Move"}
        if phase := phases.get(event.type()):
            self._send_pointer("touch", event.posF(), phase=phase, id=-1, pen=True)
            event.accept()

    def _left_drag_point(self, point):
        # Qt 在按下期间继续投递控件外的事件。Servo 会丢弃视口外的移动和松键，
        # 将越界的轴限制到画面边缘，另一轴仍能驱动滑块。长卡片只绘制当前分段。
        return QPointF(
            min(max(0.0, point.x()), max(0, self.width() - 1)),
            self._paint_y + min(max(0.0, point.y() - self._paint_y), max(0, self._surface_height() - 1)),
        )

    def _lock_pointer(self):
        if self._lock_anchor is not None:
            return
        self._lock_anchor = QPoint(self._last_pointer)
        self._last_pointer = self.rect().center()
        self._pointer_warp_pending = True
        self._pointer_restore_position = QCursor.pos()
        self.setCursor(Qt.BlankCursor)
        if QGuiApplication.platformName() not in ("offscreen", "minimal"):
            self.grabMouse(QCursor(Qt.BlankCursor))
            QCursor.setPos(self.mapToGlobal(self._last_pointer))

    def _release_pointer(self):
        if self._lock_anchor is None:
            return
        self._lock_anchor = None
        self._pointer_warp_pending = False
        if QWidget.mouseGrabber() is self:
            self.releaseMouse()
        self.setCursor(self._page_cursor)
        if self._pointer_restore_position is not None:
            QCursor.setPos(self._pointer_restore_position)
            self._pointer_restore_position = None

    def mouseMoveEvent(self, event):
        previous = self._last_pointer
        if self._lock_anchor is None:
            self._last_pointer = event.pos()
            self._send_pointer("move", event.localPos(), clamp_drag=bool(event.buttons() & Qt.LeftButton))
        elif self._pointer_warp_pending and event.pos() == previous:
            self._pointer_warp_pending = False
        else:
            self._pointer_warp_pending = False
            self._last_pointer = event.pos()
            delta = self._last_pointer - previous
            if not delta.isNull():
                self._send_pointer("move", self._lock_anchor, movement=[delta.x(), delta.y()])
                # Limit absolute cursor drift before it reaches the edge. A single
                # recenter preserves total motion and avoids per-event view jumps.
                margin_x = min(48, self.width() // 4)
                margin_y = min(48, self.height() // 4)
                inner = self.rect().adjusted(margin_x, margin_y, -margin_x, -margin_y)
                if not inner.contains(self._last_pointer):
                    self._last_pointer = self.rect().center()
                    self._pointer_warp_pending = True
                    if QGuiApplication.platformName() not in ("offscreen", "minimal"):
                        QCursor.setPos(self.mapToGlobal(self._last_pointer))
        event.accept()

    def _mouse_button(self, event, down):
        buttons = {Qt.LeftButton: 0, Qt.MiddleButton: 1, Qt.RightButton: 2}
        if event.button() in buttons:
            if self._lock_anchor is None:
                self._last_pointer = event.pos()
            self._send_pointer(
                "button",
                self._lock_anchor if self._lock_anchor is not None else event.localPos(),
                clamp_drag=not down and event.button() == Qt.LeftButton,
                button=buttons[event.button()],
                modifiers=event.modifiers(),
                down=down,
            )
        event.accept()

    def mousePressEvent(self, event):
        self._mouse_button(event, True)

    def mouseReleaseEvent(self, event):
        self._mouse_button(event, False)

    def mouseDoubleClickEvent(self, event):
        self._mouse_button(event, True)

    def zoomPage(self, factor: float):
        self._send("zoom_page", factor=factor)

    def enableDocumentWheel(self):
        """普通阅读页在首次导航前选择整格平滑。仅本地 UI 允许边界回弹。"""
        self._smooth_web_wheel = True
        self._local_ui_wheel = not self._remote

    def _stop_web_wheel(self):
        if self.__dict__.pop("_web_wheel_active", False):
            self._send("evaluate", id=0, silent=True, script="window.__drifoxNotch?.(false)")

    def _prepare_web_wheel(self, event):
        delta = event.angleDelta()
        if (
            event.pixelDelta().isNull()
            and not event.modifiers()
            and not event.buttons()
            and event.phase() == Qt.NoScrollPhase
            and not delta.x()
            and delta.y()
            and delta.y() % 120 == 0
        ):
            from ..utils.motion import Animations

            if Animations.motion_enabled():
                # DOM 无法区分触控板的 40px 与整格的 120/3。按输入顺序只预告整格，
                # 原始事件仍由 Servo 派发。切到直接输入时同步撤销未消费的预告。
                self._web_wheel_active = True
                self._send("evaluate", id=0, silent=True, script="window.__drifoxNotch?.(true)")
                return
        self._stop_web_wheel()

    def wheelEvent(self, event):
        # mac 默认把 Command 映射为 ControlModifier；若关闭交换则走 MetaModifier，两者都接。
        zoom_held = event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier)
        if zoom_held and ((zoom_receiver := self.receivers(self.controlWheel)) or self.__dict__.get("_user_zoom", False)):
            # 高精度设备（触控板）给出细粒度 pixelDelta，按 40px 一步；
            # 普通滚轮 pixelDelta 为空或 angleDelta 给出整格，用 angleDelta/120（一格 120）。
            pixel = event.pixelDelta().y()
            steps = event.angleDelta().y() / 120.0
            if pixel and abs(steps) < 0.1:
                steps = pixel / 40.0
            if steps:
                self._stop_web_wheel()
                factor = 1.15 ** max(-8, min(8, steps))
                if zoom_receiver:
                    pos = event.posF()
                    self.controlWheel.emit(factor, pos.x(), pos.y())
                else:
                    self.setPageZoom(min(5.0, max(0.25, self._page_zoom * factor)))
                event.accept()
                return
        delta = event.pixelDelta()
        if delta.isNull():
            delta = event.angleDelta()
        if (spring := self.__dict__.get("_wheel_spring")) is not None:
            delta = spring.wheel(event, delta)
            if delta is None:
                event.accept()
                return
        if event.pixelDelta().isNull():
            delta = delta / 3
        scale = self.devicePixelRatioF()
        if self.__dict__.get("_smooth_web_wheel"):
            self._prepare_web_wheel(event)
        self._send_pointer("wheel", event.posF(), dx=delta.x() * scale, dy=delta.y() * scale)
        event.accept()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._send("focus", focused=True)

    def focusOutEvent(self, event):
        if self.__dict__.get("_closed", True):
            return super().focusOutEvent(event)
        self._release_pointer()
        super().focusOutEvent(event)
        # Qt 表单对话框接管键盘期间，保留网页焦点直到 Servo 收到选择结果。
        if not self._dialogs:
            self._send("focus", focused=False)

    def _key(self, event, down):
        named = {
            Qt.Key_Return: "Enter",
            Qt.Key_Enter: "Enter",
            Qt.Key_Escape: "Escape",
            Qt.Key_Tab: "Tab",
            Qt.Key_Backspace: "Backspace",
            Qt.Key_Delete: "Delete",
            Qt.Key_Left: "ArrowLeft",
            Qt.Key_Right: "ArrowRight",
            Qt.Key_Up: "ArrowUp",
            Qt.Key_Down: "ArrowDown",
            Qt.Key_Home: "Home",
            Qt.Key_End: "End",
            Qt.Key_PageUp: "PageUp",
            Qt.Key_PageDown: "PageDown",
            Qt.Key_Control: "Control",
            Qt.Key_Shift: "Shift",
            Qt.Key_Alt: "Alt",
            Qt.Key_Meta: "Meta",
        }
        # Qt/macOS 默认将 Command 映射为 Control。DOM 和 Servo 编辑快捷键使用物理修饰键。
        swap = sys.platform == "darwin" and not QCoreApplication.testAttribute(Qt.AA_MacDontSwapCtrlAndMeta)
        if swap:
            named[Qt.Key_Control], named[Qt.Key_Meta] = "Meta", "Control"
        key = named.get(event.key(), event.text())
        modifiers = event.modifiers()
        ctrl = bool(modifiers & (Qt.MetaModifier if swap else Qt.ControlModifier))
        meta = bool(modifiers & (Qt.ControlModifier if swap else Qt.MetaModifier))
        code = named.get(event.key(), "Unidentified")
        if Qt.Key_A <= event.key() <= Qt.Key_Z:
            code = "Key" + chr(event.key())
        elif Qt.Key_0 <= event.key() <= Qt.Key_9:
            code = "Digit" + chr(event.key())
        elif event.key() == Qt.Key_Space:
            code = "Space"
        elif code in ("Control", "Meta", "Shift", "Alt"):
            code += "Left"
        # Ctrl+C 的 text() 可能是控制码或空串；可打印文本仍采用当前键盘布局。
        if Qt.Key_A <= event.key() <= Qt.Key_Z and (not key or not key.isprintable()):
            key = chr(event.key()) if modifiers & Qt.ShiftModifier else chr(event.key()).lower()
        if key:
            # 与 Servo 一致，记录按键生效后的状态。修饰键自身的事件可能携带变更前的值。
            active = modifiers & _MODIFIER_MASK
            if flag := _MODIFIER_KEYS.get(event.key()):
                active = active | flag if down else active & ~flag
            self._process.keyboard_modifiers = active
            # 仅在当前焦点页实际按下粘贴快捷键时读取。让 Servo 负责可取消的
            # keydown、paste、beforeinput 和选区替换，避免给各标签缓存剪贴板。
            extra = {}
            if (down and self._remote and self.hasFocus() and event.key() == Qt.Key_V
                    and (meta if sys.platform == "darwin" else ctrl)
                    and not modifiers & (Qt.AltModifier | Qt.ShiftModifier) and not (ctrl and meta)):
                extra["paste_text"] = QGuiApplication.clipboard().text()
            self._send(
                "key",
                key=key,
                code=code,
                down=down,
                repeat=event.isAutoRepeat(),
                ctrl=ctrl,
                shift=bool(modifiers & Qt.ShiftModifier),
                alt=bool(modifiers & Qt.AltModifier),
                meta=meta,
                **extra,
            )

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self._release_pointer()
        actions = {Qt.Key_MediaPlay: "Play", Qt.Key_MediaPause: "Pause", Qt.Key_MediaStop: "Stop",
                   Qt.Key_MediaNext: "NextTrack", Qt.Key_MediaPrevious: "PreviousTrack"}
        if action := actions.get(event.key()):
            self._send("media_action", action=action)
        else:
            self._key(event, True)

    def keyReleaseEvent(self, event):
        self._key(event, False)
