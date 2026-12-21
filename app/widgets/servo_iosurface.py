"""macOS 下通过 Mach 端口接收 Servo 的 IOSurface，在 Qt 的 GL 上下文内合成。"""

import ctypes as c
import secrets

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QOpenGLContext
from PyQt5.QtWidgets import QOpenGLWidget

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

# mach_msg_header_t 后预留 trailer 空间，消息本身没有描述符或数据。
_HEADER_BYTES = 24
_MESSAGE_ID = 0x44465831
_RECEIVE_NOW = 0x02 | 0x100


class SurfaceReceiver:
    def __init__(self):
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

    def close(self):
        if self.port.value:
            _system.mach_port_destroy(_task, self.port)
            self.port.value = 0

    def receive(self, width, height):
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
        _system.CFRelease(ref)


_TEXTURE_RECTANGLE = 0x84F5
_READ_FRAMEBUFFER = 0x8CA8
_DRAW_FRAMEBUFFER = 0x8CA9
_COLOR_ATTACHMENT = 0x8CE0
_FRAMEBUFFER_COMPLETE = 0x8CD5


def blit_surface(ref, width, height, target):
    """把共享纹理直接复制到 Qt 的持久 FBO。两端均使用 GL 左下原点。"""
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
        _gl.glBlitFramebufferEXT(0, 0, width, height, 0, 0, width, height, 0x4000, 0x2600)
        # Qt 后续重绘只读取自己的 FBO。确认 GPU 已经用完共享表面后才能回执。
        _gl.glFinish()
        if error := _gl.glGetError():
            raise OSError(f"共享纹理合成失败 GL {error:#x}")
    finally:
        _gl.glBindFramebufferEXT(_READ_FRAMEBUFFER, target)
        _gl.glBindTexture(_TEXTURE_RECTANGLE, 0)
        _gl.glDeleteFramebuffersEXT(1, c.byref(source))
        _gl.glDeleteTextures(1, c.byref(texture))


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

    def present(self, ref, width, height, y):
        ratio = self.devicePixelRatioF()
        self.setGeometry(0, y, round(width / ratio), round(height / ratio))
        self.show()
        if not self.isValid():
            raise OSError("Qt 无法初始化 OpenGL 控件")
        self.makeCurrent()
        try:
            blit_surface(ref, width, height, self.defaultFramebufferObject())
        finally:
            self.doneCurrent()
        self.update()
