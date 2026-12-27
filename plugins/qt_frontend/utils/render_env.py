"""在 Qt 导入前读取桌面图形配置。Windows 的软件 WARP 档同时应用于 Qt 和 Servo。"""

import json
import os
import sys

_ANGLE_PLATFORM = {"software": "warp", "hardware": "d3d11", "vulkan": "vulkan", "d3d9": "d3d9"}
_APPLIED: dict = {}
_generated_env: dict[str, str] = {}


def _set_default_env(key: str, value: str) -> None:
    if key not in os.environ:
        os.environ[key] = value
        _generated_env[key] = value


def restart_render_env() -> dict[str, str]:
    """新实例重新读取配置，同时继承启动者提供的环境变量。"""
    return {key: value for key, value in os.environ.items() if _generated_env.get(key) != value}


def compute_settings(render: dict) -> dict:
    backend = render.get("RenderBackend")
    if not isinstance(backend, str) or (backend not in _ANGLE_PLATFORM and backend != "software_gl"):
        # 旧 SwiftShader 档的 Qt 界面也使用 WARP。
        backend = "software"
    share = render.get("ShareGLContexts")
    return {
        "backend": backend,
        "use_open_gles": backend != "software_gl",
        "share_gl_contexts": share if isinstance(share, bool) else True,
    }


def apply_render_env(config_path) -> dict:
    render = _read_render_group(config_path)
    settings = compute_settings(render)
    _APPLIED.update(settings)
    if sys.platform == "darwin" and render.get("RenderBackend") in ("software", "software_gl", "swiftshader"):
        _set_default_env("DRIFOX_SERVO_SHARED_TEXTURE", "0")
    if sys.platform == "win32":
        backend_raw = render.get("RenderBackend")
        if backend_raw in ("software", "swiftshader"):
            _set_default_env("DRIFOX_SERVO_GRAPHICS", "warp")
        elif backend_raw in ("hardware", "vulkan", "d3d9"):
            # 硬件 ANGLE 档让 Servo 本地页面也用硬件 D3D11，与 Qt ANGLE 共享 DXGI 纹理。
            _set_default_env("DRIFOX_SERVO_GRAPHICS", "accelerated")
        backend = settings["backend"]
        if backend == "software_gl":
            _set_default_env("QT_OPENGL", "software")
        else:
            _set_default_env("QT_OPENGL", "angle")
            _set_default_env("QT_ANGLE_PLATFORM", _ANGLE_PLATFORM[backend])
    return settings


def applied_settings() -> dict:
    return dict(_APPLIED)


def describe_applied(env=None) -> dict:
    """Qt 启动参数，供界面和诊断程序查看。"""
    env = os.environ if env is None else env
    opengl = env.get("QT_OPENGL", "")
    angle = env.get("QT_ANGLE_PLATFORM", "")
    if opengl == "software":
        backend = "software_gl"
    elif opengl in ("", "angle") and angle in _ANGLE_PLATFORM.values():
        backend = next(name for name, value in _ANGLE_PLATFORM.items() if value == angle)
    else:
        backend = "custom" if opengl or angle else ""
    return {
        "backend": backend,
        "opengl": opengl,
        "servo_graphics": env.get("DRIFOX_SERVO_GRAPHICS", "") if sys.platform == "win32" else "",
        "angle": angle,
        "share_gl_contexts": _APPLIED.get("share_gl_contexts", True),
        "use_open_gles": _APPLIED.get("use_open_gles", True),
    }


def _read_render_group(config_path) -> dict:
    """裸 JSON 读取 [Render] 组；文件缺失 / JSON 损坏 / 结构不对一律回退空配置。"""
    try:
        with open(config_path, "rb") as f:
            data = json.loads(f.read())
    except Exception:
        return {}
    group = data.get("Render") if isinstance(data, dict) else None
    return group if isinstance(group, dict) else {}


def default_config_path() -> str:
    """app.config 路径，与 plugins.foundation.utils.utils.get_app_data_dir 对齐。

    不直接 import 它：该模块顶层拖 PyQt5 / Settings，而本模块必须能在
    Qt 加载之前独立运行。
    """
    # DRIFOX_DATA_DIR 隔离（与 get_app_data_dir 同规则；本函数是 Qt 前最早
    # 消费点，必须在 frozen 判断前短路，否则测试/多实例会读到真实配置）。
    env_dir = os.environ.get("DRIFOX_DATA_DIR")
    if env_dir:
        return os.path.join(env_dir, "app.config")
    if getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS"):
        if sys.platform == "darwin":
            base = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "Drifox", ".drifox")
        else:
            base = os.path.join(os.path.expanduser("~"), ".drifox")
    else:
        base = os.path.join(".drifox")
    return os.path.join(base, "app.config")
