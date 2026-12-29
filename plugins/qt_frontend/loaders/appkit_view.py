"""可信的进程内 NSView。插件通过稳定的 C 函数创建视图，DriFox 不重绘、不转发鼠标事件。"""

import ctypes
import hashlib
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

from PyQt5 import sip

from drifox_zero.loaders._source_file import read_source

ENV = "DRIFOX_NATIVE_VIEWS"
_LIBRARIES = {}
_PTR = ctypes.c_void_p
_EMIT = ctypes.CFUNCTYPE(None, _PTR, ctypes.c_size_t)


def _grant(root):
    """后台校验宿主独立授权，仅使用已校验的字节。用户目录不能自带进程内库。"""
    if sys.platform != "darwin" or os.getenv("DRIFOX_REQUIRE_ISOLATED_UI") == "1":
        raise PermissionError("当前平台或隔离策略不允许进程内 AppKit")
    root = root.resolve(strict=True)
    try:
        grant = json.loads(os.environ.get(ENV, "{}"))[str(root)]
        path, digest = Path(grant["path"]), grant["sha256"]
    except (ValueError, KeyError, TypeError) as exc:
        raise PermissionError("需要宿主单独授权原生视图") from exc
    if not isinstance(digest, str) or len(digest) != 64:
        raise PermissionError("原生库缺少有效的 SHA-256")
    return root, path, digest


def approved_image(root):
    root, path, digest = _grant(root)
    if not path.is_absolute() or path.suffix != ".dylib" or path.is_symlink():
        raise PermissionError("仅允许可信的外部动态库")
    path = path.resolve(strict=True)
    if path.is_relative_to(root) or path.stat().st_size > 32 * 1024 * 1024:
        raise PermissionError("原生库须在插件目录外，最大 32 MiB")
    image = read_source(path, 32 * 1024 * 1024 + 1, confined=True, private=True)
    if len(image) > 32 * 1024 * 1024 or hashlib.sha256(image).hexdigest() != digest:
        raise PermissionError("原生视图库与授权不一致")
    # 大文件的读取、校验和私有副本都在工作线程完成。
    directory = tempfile.TemporaryDirectory(prefix="drifox-view-", ignore_cleanup_errors=True)
    try:
        temporary = Path(directory.name) / "view.dylib"
        with temporary.open("xb") as target:
            target.write(image)
    except Exception:
        directory.cleanup()
        raise
    return digest, directory


def _library(digest, directory):
    # Swift / Objective-C 注册的类型可能比视图长寿，不对已装入的动态库执行 dlclose。
    if digest in _LIBRARIES:
        return _LIBRARIES[digest]
    lib = ctypes.CDLL(str(Path(directory.name) / "view.dylib"))
    lib.drifox_create_v1.argtypes = [_EMIT]
    lib.drifox_create_v1.restype = _PTR
    lib.drifox_patch_v1.argtypes = [_PTR, ctypes.c_char_p, ctypes.c_size_t]
    lib.drifox_patch_v1.restype = ctypes.c_int
    lib.drifox_release_v1.argtypes = [_PTR]
    lib.drifox_release_v1.restype = None
    _LIBRARIES[digest] = lib
    return lib


class AppKitView:
    def __init__(self, card, session, image):
        from PyQt5.QtWidgets import QMacCocoaViewContainer

        self.digest = image[0]
        self.check_grant(session.group.path)
        self.lib = _library(*image)
        self.pointer = None

        @_EMIT
        def emit(data, size):
            if (
                not self.pointer
                or not data
                or size > 65536
                or threading.current_thread() is not threading.main_thread()
            ):
                return
            try:
                event = json.loads(ctypes.string_at(data, size))
                session.send_event(event["id"], event["event"], event.get("patch", {}))
            except ValueError, TypeError, KeyError, RuntimeError, RecursionError:
                session.error = "InvalidNativeEvent"

        self.emit = emit
        self.pointer = self.lib.drifox_create_v1(self.emit)
        if not self.pointer:
            raise RuntimeError("原生库未返回 NSView")
        self.container = None
        try:
            self.container = QMacCocoaViewContainer(sip.voidptr(self.pointer), card)
            view = self.container.cocoaView()
            if view is None or int(view) != self.pointer:
                raise RuntimeError("原生视图挂载失败")
            card.layout().insertWidget(0, self.container, 1)
        except Exception:
            self.close()
            raise

    def check_grant(self, root):
        if _grant(root)[2] != self.digest:
            raise PermissionError("原生视图授权已变更，替换库需重启")

    def patch(self, values):
        data = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()
        if self.lib.drifox_patch_v1(self.pointer, data, len(data)) != 1:
            raise ValueError("原生视图拒绝更新")

    def close(self):
        pointer, self.pointer = self.pointer, None
        if pointer:
            if self.container is not None and not sip.isdeleted(self.container):
                self.container.setCocoaView(None)
                self.container.deleteLater()
            self.lib.drifox_release_v1(pointer)
