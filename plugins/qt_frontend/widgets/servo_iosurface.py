"""跨平台接收 Servo 的原生 GPU surface，并在 Qt 的 GL 上下文内合成。"""

from collections import OrderedDict
from contextlib import nullcontext
import ctypes as c
import os
import secrets
import socket
import tempfile
from pathlib import Path

from PyQt5.QtCore import QLibraryInfo, Qt
from PyQt5.QtGui import QOffscreenSurface, QOpenGLContext
from PyQt5.QtWidgets import QOpenGLWidget

if os.sys.platform == "darwin":
    _system = c.CDLL(None)
    _surface = c.CDLL("/System/Library/Frameworks/IOSurface.framework/IOSurface")
    _gl = c.CDLL("/System/Library/Frameworks/OpenGL.framework/OpenGL")
    _task = c.c_uint.in_dll(_system, "mach_task_self_").value
    _bootstrap = c.c_uint.in_dll(_system, "bootstrap_port").value
    _surface.IOSurfaceLookupFromMachPort.restype = c.c_void_p
    _surface.IOSurfaceGetWidth.restype = _surface.IOSurfaceGetHeight.restype = c.c_size_t
    _gl.CGLGetCurrentContext.restype = c.c_void_p
    _gl.CGLTexImageIOSurface2D.argtypes = [c.c_void_p, *([c.c_uint] * 6), c.c_void_p, c.c_uint]
    _gl.CGLTexImageIOSurface2D.restype = c.c_int
else:
    _system = _surface = _gl = None
    _task = _bootstrap = 0

# mach_msg_header_t 后预留 trailer 空间，消息本身没有描述符或数据。
_HEADER_BYTES = 24
_MESSAGE_ID = 0x44465831
_RECEIVE_NOW = 0x02 | 0x100

_EGL_D3D_TEXTURE_2D_SHARE_HANDLE_ANGLE = 0x3200
_EGL_DXGI_KEYED_MUTEX_ANGLE = 0x33A2
_EGL_BACK_BUFFER = 0x3084
_EGL_NONE = 0x3038


def _configure_egl(egl):
    # Win64 上未声明 argtypes 时，ctypes 会把 Python 整数作为 32 位 int 传入。
    ptr, uint, integer = c.c_void_p, c.c_uint, c.c_int
    ints, pointers = c.POINTER(integer), c.POINTER(ptr)
    signatures = {
        "eglGetCurrentDisplay": (ptr, []),
        "eglGetError": (integer, []),
        "eglQueryString": (c.c_char_p, [ptr, integer]),
        "eglGetProcAddress": (ptr, [c.c_char_p]),
        "eglChooseConfig": (uint, [ptr, ints, pointers, integer, ints]),
        "eglCreatePbufferFromClientBuffer": (ptr, [ptr, uint, ptr, ptr, ints]),
        "eglBindTexImage": (uint, [ptr, ptr, integer]),
        "eglReleaseTexImage": (uint, [ptr, ptr, integer]),
        "eglDestroySurface": (uint, [ptr, ptr]),
    }
    for name, (result, args) in signatures.items():
        function = getattr(egl, name)
        function.restype = result
        function.argtypes = args


def _egl_error(egl, operation):
    return OSError(f"ANGLE {operation} 失败，EGL {egl.eglGetError():#06x}")


class SurfaceReceiver:
    def __init__(self):
        self._kind = os.sys.platform
        self._socket_path = None
        self._socket = None
        self._egl = None
        self._bind_surface = None
        self._windows_surfaces = OrderedDict()
        if os.sys.platform == "win32":
            self._init_windows()
            return
        if os.sys.platform != "darwin":
            self._init_linux()
            return
        # 在插入 QOpenGLWidget、改变整个窗口的合成方式前，先检查 Qt 的 GL 后端。
        context = QOpenGLContext.globalShareContext()
        if context is None:
            context = QOpenGLContext()
            context.create()
        if not context.isValid() or context.isOpenGLES():
            raise OSError("Qt 没有可用的桌面 OpenGL 上下文")
        self.name = "org.drifox.surface." + secrets.token_hex(24)
        self.port = c.c_uint()
        if _system.mach_port_allocate(_task, 1, c.byref(self.port)):
            raise OSError("创建 Mach 接收端口失败")
        if _system.mach_port_insert_right(_task, self.port, self.port, 20) or _system.bootstrap_register(
            _bootstrap, self.name.encode(), self.port
        ):
            self.close()
            raise OSError("注册 IOSurface 接收端口失败")

    def _init_windows(self):
        binaries = Path(QLibraryInfo.location(QLibraryInfo.BinariesPath))

        def load(name):
            library = binaries / name
            return c.WinDLL(str(library) if library.is_file() else name)

        try:
            self._egl = load("libEGL.dll")
            self._gles = load("libGLESv2.dll")
        except OSError as exc:
            raise OSError("Qt ANGLE 库不可用") from exc
        _configure_egl(self._egl)
        self._display = None
        self._query_surface = None
        self.name = "drifox.surface." + secrets.token_hex(24)

    def _prepare_windows(self):
        # ready 由 QProcess 派发，此时不一定有当前上下文。等控件 makeCurrent 后再查。
        # 若进入时仍无当前上下文，用离屏表面把共享上下文绑到 GUI 线程并持有它；
        # SurfaceWidget 首次 paint 后 Qt 接管绑定，同一 EGL display 不受影响。
        egl = self._egl
        display = egl.eglGetCurrentDisplay()
        if not display:
            context = QOpenGLContext.currentContext() or QOpenGLContext.globalShareContext()
            if context is None:
                raise OSError("Qt 没有可用的 ANGLE EGL 上下文")
            surface = QOffscreenSurface()
            surface.setFormat(context.format())
            surface.create()
            if not surface.isValid() or not context.makeCurrent(surface):
                if surface.isValid():
                    surface.destroy()
                raise OSError("Qt EGL display 不可用")
            self._bind_surface = surface
            display = egl.eglGetCurrentDisplay()
        if not display:
            raise OSError("Qt 控件没有当前 ANGLE EGL display")
        if self._display == display:
            return
        if self._display is not None:
            raise OSError("Qt EGL display 已改变，无法复用共享纹理")
        extensions = egl.eglQueryString(display, 0x3055)  # EGL_EXTENSIONS
        if extensions is None:
            raise _egl_error(egl, "eglQueryString")
        extensions = extensions.split()
        if b"EGL_ANGLE_d3d_share_handle_client_buffer" not in extensions:
            raise OSError("Qt ANGLE 不支持 EGL_ANGLE_d3d_share_handle_client_buffer")
        if b"EGL_ANGLE_keyed_mutex" in extensions:
            address = egl.eglGetProcAddress(b"eglQuerySurfacePointerANGLE")
            if not address:
                raise OSError("Qt ANGLE 缺少 eglQuerySurfacePointerANGLE")
            self._query_surface = c.WINFUNCTYPE(c.c_uint, c.c_void_p, c.c_void_p, c.c_int, c.POINTER(c.c_void_p))(
                address
            )
        self._configs = self._choose_egl_configs(display)
        self._display = display

    def _choose_egl_configs(self, display):
        # ANGLE 的 D3D 后端不支持 EGL_BIND_TO_TEXTURE_* config 属性（请求即 0 匹配），
        # D3D 共享纹理经 eglCreatePbufferFromClientBuffer 导入，不依赖该属性。
        attrs = (c.c_int * 13)(
            0x3033,
            0x0001,  # EGL_SURFACE_TYPE / EGL_PBUFFER_BIT
            0x3040,
            0x0004,  # EGL_RENDERABLE_TYPE / EGL_OPENGL_ES2_BIT
            0x3024,
            8,
            0x3023,
            8,
            0x3022,
            8,
            0x3021,
            8,
            _EGL_NONE,
        )
        count = c.c_int()
        choose = self._egl.eglChooseConfig
        if not choose(display, attrs, None, 0, c.byref(count)):
            raise _egl_error(self._egl, "eglChooseConfig")
        if not count.value:
            raise OSError("ANGLE 没有可导入纹理的 EGLConfig")
        configs = (c.c_void_p * count.value)()
        if not choose(display, attrs, configs, len(configs), c.byref(count)):
            raise _egl_error(self._egl, "eglChooseConfig")
        if not count.value:
            raise OSError("ANGLE 没有可导入纹理的 EGLConfig")
        return configs[: count.value]

    def _init_linux(self):
        if QOpenGLContext.currentContext() is None and QOpenGLContext.globalShareContext() is None:
            raise OSError("Qt 没有可用的 OpenGL 上下文")
        directory = tempfile.mkdtemp(prefix="drifox-surface-")
        self._socket_path = str(Path(directory) / "surface.sock")
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            self._socket.bind(self._socket_path)
            self._socket.setblocking(False)
        except OSError:
            self.close()
            raise
        self.name = self._socket_path

    def _receive_windows(self, width, height, event):
        handle = int(event.get("handle", 0))
        if not handle:
            raise OSError("DXGI shared handle 缺失")
        cached = self._windows_surfaces.get(handle)
        if cached is not None:
            if cached.width != width or cached.height != height or cached.surface is None:
                cached.destroy()
                del self._windows_surfaces[handle]
            else:
                self._windows_surfaces.move_to_end(handle)
                return cached
        return _WindowsSurface(self, handle, width, height)

    def _import_windows(self, ref):
        self._prepare_windows()
        if ref.surface:
            return
        attrs = (c.c_int * 9)(
            0x3057,
            ref.width,
            0x3056,
            ref.height,
            0x3080,
            0x305E,  # EGL_TEXTURE_FORMAT / EGL_TEXTURE_RGBA
            0x3081,
            0x305F,  # EGL_TEXTURE_TARGET / EGL_TEXTURE_2D
            _EGL_NONE,
        )
        # BGRA8 和 RGBA8 都能满足 RGBA 各 8 位。ANGLE 还会检查实际 DXGI 格式。
        error = None
        for config in self._configs:
            surface = self._egl.eglCreatePbufferFromClientBuffer(
                self._display, _EGL_D3D_TEXTURE_2D_SHARE_HANDLE_ANGLE, c.c_void_p(ref.handle), config, attrs
            )
            if surface:
                ref.surface = surface
                self._configs.remove(config)
                self._configs.insert(0, config)
                break
            error = self._egl.eglGetError()
            if error not in (0x3009, 0x300C):  # EGL_BAD_MATCH / EGL_BAD_PARAMETER
                break
        if not ref.surface:
            raise OSError(
                f"ANGLE eglCreatePbufferFromClientBuffer 失败，EGL {error:#06x}，"
                f"DXGI {ref.handle:#x} {ref.width}×{ref.height}，QT_ANGLE_PLATFORM={os.getenv('QT_ANGLE_PLATFORM', 'auto')}"
            )
        self._windows_surfaces[ref.handle] = ref
        while len(self._windows_surfaces) > 4:
            _, stale = self._windows_surfaces.popitem(last=False)
            stale.destroy()
        if self._query_surface:
            mutex = c.c_void_p()
            if not self._query_surface(self._display, ref.surface, _EGL_DXGI_KEYED_MUTEX_ANGLE, c.byref(mutex)):
                raise _egl_error(self._egl, "eglQuerySurfacePointerANGLE")
            if mutex:
                ref.mutex = _KeyedMutex(mutex)

    def _receive_linux(self, width, height, event):
        try:
            _, ancdata, flags, _ = self._socket.recvmsg(1, socket.CMSG_SPACE(c.sizeof(c.c_int)))
        except (BlockingIOError, OSError) as exc:
            raise OSError("未收到 dma-buf 文件描述符") from exc
        if flags & socket.MSG_CTRUNC:
            raise OSError("dma-buf ancillary 数据被截断")
        fds = []
        for level, kind, data in ancdata:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                if len(data) % c.sizeof(c.c_int):
                    raise OSError("dma-buf 文件描述符数据无效")
                fds.extend((c.c_int * (len(data) // c.sizeof(c.c_int))).from_buffer_copy(data))
        if not fds:
            raise OSError("dma-buf 文件描述符缺失")
        for extra in fds[1:]:
            os.close(int(extra))
        if int(event.get("fourcc", 0)) not in {0x34325241, 0x34325258, 0x34324241, 0x34324258}:
            os.close(int(fds[0]))
            raise OSError("不支持的 dma-buf 像素格式")
        if int(event.get("stride", 0)) < width * 4:
            os.close(int(fds[0]))
            raise OSError("dma-buf stride 无效")
        return _LinuxSurface(
            self,
            int(fds[0]),
            width,
            height,
            int(event.get("fourcc", 0)),
            int(event.get("stride", 0)),
            int(event.get("offset", 0)),
            int(event.get("modifier", 0)),
        )

    def close(self):
        if self._kind == "win32":
            for surface in self._windows_surfaces.values():
                surface.destroy()
            self._windows_surfaces.clear()
            bind_surface = getattr(self, "_bind_surface", None)
            if bind_surface is not None:
                bind_surface.destroy()
                self._bind_surface = None
            return
        if self._socket is not None:
            self._socket.close()
            self._socket = None
            if self._socket_path:
                try:
                    Path(self._socket_path).unlink()
                    Path(self._socket_path).parent.rmdir()
                except OSError:
                    pass
            return
        if self.port.value:
            _system.mach_port_destroy(_task, self.port)
            self.port.value = 0

    def receive(self, width, height, event=None):
        if self._kind == "win32":
            return self._receive_windows(width, height, event or {})
        if self._kind != "darwin":
            return self._receive_linux(width, height, event or {})
        # 宿主先投递 Mach 消息，再写 stdout 事件。任何错误都不能阻塞 GUI。
        msg = (c.c_uint * 32)()
        if _system.mach_msg(msg, _RECEIVE_NOW, 0, c.sizeof(msg), self.port, 0, 0):
            raise OSError("未收到 IOSurface 端口")
        try:
            if msg[0] & 0x800000FF != 17 or msg[1] != _HEADER_BYTES or msg[5] != _MESSAGE_ID:
                raise OSError("IOSurface 消息格式错误")
            ref = c.c_void_p(_surface.IOSurfaceLookupFromMachPort(msg[2]))
        finally:
            _system.mach_msg_destroy(msg)
        if not ref:
            raise OSError("无法打开 IOSurface")
        if _surface.IOSurfaceGetWidth(ref) != width or _surface.IOSurfaceGetHeight(ref) != height:
            self.release(ref)
            raise OSError("IOSurface 与帧尺寸不符")
        return ref

    @staticmethod
    def release(ref):
        if isinstance(ref, (_WindowsSurface, _LinuxSurface)):
            ref.release()
            return
        _system.CFRelease(ref)


class _KeyedMutex:
    """ANGLE 返回的 IDXGIKeyedMutex 由 EGL surface 持有，借用期间与 surfman 约定 key 0。"""

    def __init__(self, pointer):
        self._pointer = pointer
        # IUnknown、IDXGIObject、IDXGIDeviceSubObject 共占前 8 个 COM 方法。
        methods = c.cast(pointer, c.POINTER(c.POINTER(c.c_void_p)))[0]
        self._acquire = c.WINFUNCTYPE(c.c_int32, c.c_void_p, c.c_uint64, c.c_uint32)(methods[8])
        self._release = c.WINFUNCTYPE(c.c_int32, c.c_void_p, c.c_uint64)(methods[9])

    def __enter__(self):
        # 宿主已完成绘制。若驱动没有及时交出纹理，避免无限阻塞 GUI 线程。
        if result := self._acquire(self._pointer, 0, 16):
            raise OSError(f"DXGI AcquireSync 失败 {result & 0xFFFFFFFF:#010x}")

    def __exit__(self, *exc):
        if result := self._release(self._pointer, 0):
            raise OSError(f"DXGI ReleaseSync 失败 {result & 0xFFFFFFFF:#010x}")


class _WindowsSurface:
    def __init__(self, receiver, handle, width, height):
        self.receiver = receiver
        self.handle = handle
        self.surface = None
        self.mutex = None
        self.width = width
        self.height = height

    def release(self):
        # EGL surface 由 SurfaceReceiver 按 handle 缓存，不能在每帧回执时销毁。
        # eglReleaseTexImage 仍会在每次 blit 后释放 ANGLE 对共享纹理的占用。
        return None

    def destroy(self):
        if self.surface:
            self.receiver._egl.eglDestroySurface(self.receiver._display, self.surface)
            self.surface = None
            self.mutex = None


class _LinuxSurface:
    def __init__(self, receiver, fd, width, height, fourcc, stride, offset, modifier):
        self.receiver = receiver
        self.fd = fd
        self.width = width
        self.height = height
        self.fourcc = fourcc
        self.stride = stride
        self.offset = offset
        self.modifier = modifier

    def release(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


_TEXTURE_RECTANGLE = 0x84F5
_READ_FRAMEBUFFER = 0x8CA8
_DRAW_FRAMEBUFFER = 0x8CA9
_COLOR_ATTACHMENT = 0x8CE0
_FRAMEBUFFER_COMPLETE = 0x8CD5


def blit_surface(ref, width, height, target, dst_width=None, dst_height=None):
    """把共享纹理复制到 Qt 的持久 FBO。两端均使用 GL 左下原点。

    dst_width/dst_height 缺省时 1:1 复制；给出时按目标尺寸缩放铺满（resize 拖拽中
    旧尺寸帧跟随当前控件宽度，避免等到新帧才刷新）。
    """
    if isinstance(ref, _WindowsSurface):
        return _blit_windows(ref, width, height, target, dst_width, dst_height)
    if isinstance(ref, _LinuxSurface):
        return _blit_linux(ref, width, height, target, dst_width, dst_height)
    dst_width = width if dst_width is None else int(dst_width)
    dst_height = height if dst_height is None else int(dst_height)
    context = _gl.CGLGetCurrentContext()
    if not context or not target:
        raise OSError("Qt OpenGL 上下文不可用")
    texture, source = c.c_uint(), c.c_uint()
    _gl.glGenTextures(1, c.byref(texture))
    _gl.glGenFramebuffersEXT(1, c.byref(source))
    try:
        _gl.glBindTexture(_TEXTURE_RECTANGLE, texture)
        # 与 surfman CGL 的 RGBA / BGRA / UNSIGNED_INT_8_8_8_8_REV 完全一致。
        if _gl.CGLTexImageIOSurface2D(context, _TEXTURE_RECTANGLE, 0x1908, width, height, 0x80E1, 0x8367, ref, 0):
            raise OSError("无法导入 IOSurface 纹理")
        _gl.glBindFramebufferEXT(_READ_FRAMEBUFFER, source)
        _gl.glFramebufferTexture2DEXT(_READ_FRAMEBUFFER, _COLOR_ATTACHMENT, _TEXTURE_RECTANGLE, texture, 0)
        if _gl.glCheckFramebufferStatusEXT(_READ_FRAMEBUFFER) != _FRAMEBUFFER_COMPLETE:
            raise OSError("共享纹理帧缓冲不可读")
        _gl.glBindFramebufferEXT(_DRAW_FRAMEBUFFER, target)
        _gl.glDisable(0x0C11)  # GL_SCISSOR_TEST
        _gl.glBlitFramebufferEXT(0, 0, width, height, 0, 0, dst_width, dst_height, 0x4000, 0x2600)
        # Qt 后续重绘只读取自己的 FBO。确认 GPU 已经用完共享表面后才能回执。
        _gl.glFinish()
        if error := _gl.glGetError():
            raise OSError(f"共享纹理合成失败 GL {error:#x}")
    finally:
        _gl.glBindFramebufferEXT(_READ_FRAMEBUFFER, target)
        _gl.glBindTexture(_TEXTURE_RECTANGLE, 0)
        _gl.glDeleteFramebuffersEXT(1, c.byref(source))
        _gl.glDeleteTextures(1, c.byref(texture))


def _load_gl(name):
    library = "libGLESv2.dll" if os.sys.platform == "win32" else None
    gl = c.WinDLL(library) if library else c.CDLL(None)
    return getattr(gl, name, None) or getattr(gl, name + "ANGLE", None)


def _blit_texture(texture, width, height, target, texture_target, gl, dst_width=None, dst_height=None):
    dst_width = width if dst_width is None else int(dst_width)
    dst_height = height if dst_height is None else int(dst_height)
    source = c.c_uint()
    gen_framebuffers = getattr(gl, "glGenFramebuffers", None) or getattr(gl, "glGenFramebuffersEXT", None)
    bind_framebuffer = getattr(gl, "glBindFramebuffer", None) or getattr(gl, "glBindFramebufferEXT", None)
    attach_texture = getattr(gl, "glFramebufferTexture2D", None) or getattr(gl, "glFramebufferTexture2DEXT", None)
    check_framebuffer = getattr(gl, "glCheckFramebufferStatus", None) or getattr(
        gl, "glCheckFramebufferStatusEXT", None
    )
    delete_framebuffers = getattr(gl, "glDeleteFramebuffers", None) or getattr(gl, "glDeleteFramebuffersEXT", None)
    if not all((gen_framebuffers, bind_framebuffer, attach_texture, check_framebuffer, delete_framebuffers)):
        raise OSError("Qt OpenGL 没有 framebuffer API")
    # 调用方/Qt 可能遗留旧的 GL 错误；不清掉的话末尾 glGetError 会把它们误判成合成失败。
    pre_errors = 0
    for _ in range(8):
        if not gl.glGetError():
            break
        pre_errors += 1
    gen_framebuffers(1, c.byref(source))
    try:
        bind_framebuffer(0x8CA8, source.value)
        attach_texture(0x8CA8, _COLOR_ATTACHMENT, texture_target, texture, 0)
        if check_framebuffer(0x8CA8) != _FRAMEBUFFER_COMPLETE:
            raise OSError("共享纹理帧缓冲不可读")
        bind_framebuffer(0x8CA9, target)
        gl.glDisable(0x0C11)
        # Qt 的 ANGLE 上下文是 OpenGL ES 2.0：核心 glBlitFramebuffer 会 GL_INVALID_OPERATION，
        # 必须走 ES2 扩展入口 glBlitFramebufferANGLE。
        blit = getattr(gl, "glBlitFramebufferANGLE", None) or getattr(gl, "glBlitFramebuffer", None)
        if blit is None:
            raise OSError("Qt OpenGL 没有 framebuffer blit 扩展")
        blit(0, 0, width, height, 0, 0, dst_width, dst_height, 0x4000, 0x2600)
        gl.glFinish()
        if error := gl.glGetError():
            raise OSError(
                f"共享纹理合成失败 GL {error:#x}（{width}×{height}→{dst_width}×{dst_height}，"
                f"target={target}，texture_target={texture_target:#x}，pre_errors={pre_errors}）"
            )
    finally:
        bind_framebuffer(0x8CA8, target)
        delete_framebuffers(1, c.byref(source))


def _blit_windows(ref, width, height, target, dst_width=None, dst_height=None):
    receiver = ref.receiver
    receiver._import_windows(ref)
    egl, gl = receiver._egl, receiver._gles
    texture = c.c_uint()
    gl.glGenTextures(1, c.byref(texture))
    try:
        gl.glBindTexture(0x0DE1, texture.value)
        with ref.mutex or nullcontext():
            if not egl.eglBindTexImage(receiver._display, ref.surface, _EGL_BACK_BUFFER):
                raise _egl_error(egl, "eglBindTexImage")
            try:
                _blit_texture(texture.value, width, height, target, 0x0DE1, gl, dst_width, dst_height)
            finally:
                if not egl.eglReleaseTexImage(receiver._display, ref.surface, _EGL_BACK_BUFFER):
                    raise _egl_error(egl, "eglReleaseTexImage")
    finally:
        gl.glBindTexture(0x0DE1, 0)
        gl.glDeleteTextures(1, c.byref(texture))


def _blit_linux(ref, width, height, target, dst_width=None, dst_height=None):
    egl = c.CDLL("libEGL.so.1")
    egl.eglGetCurrentDisplay.restype = c.c_void_p
    egl.eglGetProcAddress.restype = c.c_void_p
    display = egl.eglGetCurrentDisplay()
    if not display:
        raise OSError("Qt EGL display 不可用")
    create_ptr = egl.eglGetProcAddress(b"eglCreateImageKHR")
    destroy_ptr = egl.eglGetProcAddress(b"eglDestroyImageKHR")
    target_ptr = egl.eglGetProcAddress(b"glEGLImageTargetTexture2DOES")
    if not create_ptr or not destroy_ptr or not target_ptr:
        raise OSError("EGL 没有 dma-buf image 扩展")
    create = c.CFUNCTYPE(c.c_void_p, c.c_void_p, c.c_void_p, c.c_uint, c.c_void_p, c.POINTER(c.c_int))(create_ptr)
    destroy = c.CFUNCTYPE(c.c_uint, c.c_void_p, c.c_void_p)(destroy_ptr)
    image_attrs = (c.c_int * 17)(
        0x3271,
        ref.fourcc,
        0x3272,
        ref.fd,
        0x3273,
        ref.offset,
        0x3274,
        ref.stride,
        0x3275,
        ref.modifier & 0xFFFFFFFF,
        0x3276,
        (ref.modifier >> 32) & 0xFFFFFFFF,
        0x3038,
    )
    image = create(display, c.c_void_p(0), 0x3270, c.c_void_p(0), image_attrs)
    if not image:
        raise OSError("EGL 无法导入 dma-buf")
    gl = c.CDLL(None)
    target_image = c.CFUNCTYPE(None, c.c_uint, c.c_void_p)(target_ptr)
    texture = c.c_uint()
    gl.glGenTextures(1, c.byref(texture))
    try:
        gl.glBindTexture(0x0DE1, texture.value)
        target_image(0x0DE1, image)
        _blit_texture(texture.value, width, height, target, 0x0DE1, gl, dst_width, dst_height)
    finally:
        gl.glBindTexture(0x0DE1, 0)
        gl.glDeleteTextures(1, c.byref(texture))
        destroy(display, image)


class SurfaceWidget(QOpenGLWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        # Qt 5 默认先合成 GL 子控件，会丢掉透明正文下方的卡片背景。
        if parent._transparent:
            self.setAttribute(Qt.WA_AlwaysStackOnTop)
        self.setFocusPolicy(Qt.NoFocus)
        self.setUpdateBehavior(QOpenGLWidget.PartialUpdate)
        fmt = self.format()
        fmt.setSamples(0)
        fmt.setAlphaBufferSize(8)
        self.setFormat(fmt)
        self.lower()

    def present(self, ref, width, height, y, target_width=None, target_height=None):
        ratio = self.devicePixelRatioF()
        logical_w, logical_h = round(width / ratio), round(height / ratio)
        if target_width is not None and target_height is not None:
            # 旧尺寸帧：控件铺到目标尺寸，合成时缩放，拖动中内容即时跟随。
            logical_w, logical_h = int(target_width), int(target_height)
        self.setGeometry(0, y, logical_w, logical_h)
        self.show()
        if not self.isValid():
            raise OSError("Qt 无法初始化 OpenGL 控件")
        self.makeCurrent()
        target = self.defaultFramebufferObject()
        dst_w, dst_h = round(logical_w * ratio), round(logical_h * ratio)
        try:
            blit_surface(ref, width, height, target, dst_w, dst_h)
        except OSError as exc:
            parent = self.parent()
            detail = (
                f"view={type(parent).__name__} src={width}x{height} widget={logical_w}x{logical_h} "
                f"dst={dst_w}x{dst_h} y={y} fbo={target} dpr={ratio:.3f} "
                f"view_size={getattr(parent, 'width', lambda: 0)()}x{getattr(parent, 'height', lambda: 0)()} "
                f"paint_y={getattr(parent, '_paint_y', 0)} full={getattr(parent, '_full_card_height', None)} "
                f"band={getattr(parent, '_band_pending', None) is not None}"
            )
            raise OSError(f"{exc}（{detail}）") from exc
        finally:
            self.doneCurrent()
        self.update()
