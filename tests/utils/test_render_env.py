"""Qt 外壳配置、旧 WebEngine 配置升级及设置页诊断。"""

import json
import os

import pytest

from plugins.qt_frontend.utils import render_env
from plugins.qt_frontend.utils.render_env import apply_render_env, compute_settings, describe_applied


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in ("QT_OPENGL", "QT_ANGLE_PLATFORM", "QTWEBENGINE_CHROMIUM_FLAGS", "DRIFOX_SERVO_GRAPHICS"):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)
    monkeypatch.setattr(render_env, "_generated_env", {})
    monkeypatch.setattr(render_env, "_APPLIED", {})


def _write_config(tmp_path, render):
    path = tmp_path / "app.config"
    path.write_text(json.dumps({"Render": render}), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "backend, gl, angle",
    [
        ("hardware", "angle", "d3d11"),
        ("software", "angle", "warp"),
        ("software_gl", "software", None),
        ("vulkan", "angle", "vulkan"),
        ("d3d9", "angle", "d3d9"),
        ("swiftshader", "angle", "warp"),
        ("auto", "angle", "warp"),
        ([], "angle", "warp"),
    ],
)
def test_windows_shell_backend(monkeypatch, tmp_path, backend, gl, angle):
    monkeypatch.setattr(render_env.sys, "platform", "win32")
    apply_render_env(_write_config(tmp_path, {"RenderBackend": backend}))
    assert os.environ.get("QT_OPENGL") == gl
    assert os.environ.get("QT_ANGLE_PLATFORM") == angle
    expected_servo = "warp" if backend in ("software", "swiftshader") else (
        "accelerated" if backend in ("hardware", "vulkan", "d3d9") else None
    )
    assert os.environ.get("DRIFOX_SERVO_GRAPHICS") == expected_servo
    assert "DRIFOX_SERVO_GRAPHICS" not in render_env.restart_render_env()
    assert "QTWEBENGINE_CHROMIUM_FLAGS" not in os.environ


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_native_qt_default_on_other_platforms(monkeypatch, tmp_path, platform):
    monkeypatch.setattr(render_env.sys, "platform", platform)
    apply_render_env(_write_config(tmp_path, {"RenderBackend": "hardware", "ExtraChromiumFlags": "--legacy"}))
    assert "QT_OPENGL" not in os.environ
    assert "QT_ANGLE_PLATFORM" not in os.environ
    assert "QTWEBENGINE_CHROMIUM_FLAGS" not in os.environ
    assert describe_applied()["backend"] == ""


@pytest.mark.parametrize("data", [None, "{bad", "[]", '{"Render": null}'])
def test_missing_or_invalid_config_uses_factory_settings(tmp_path, data):
    path = tmp_path / "app.config"
    if data is not None:
        path.write_text(data, encoding="utf-8")
    assert apply_render_env(path) == {"backend": "software", "use_open_gles": True, "share_gl_contexts": True}


def test_legacy_chromium_config_ignored(tmp_path):
    config = {"WebglEnabled": "on", "ExtraChromiumFlags": "--legacy", "JsHeapMb": 1024, "SmoothScrolling": True}
    assert apply_render_env(_write_config(tmp_path, config)) == compute_settings({})
    assert "QTWEBENGINE_CHROMIUM_FLAGS" not in os.environ


def test_external_flags_cannot_change_reported_qt_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(render_env.sys, "platform", "win32")
    monkeypatch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", "--use-angle=swiftshader")
    monkeypatch.setenv("QT_OPENGL", "desktop")
    apply_render_env(_write_config(tmp_path, {"RenderBackend": "hardware"}))
    assert os.environ["QT_OPENGL"] == "desktop"
    assert os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] == "--use-angle=swiftshader"
    assert describe_applied()["backend"] == "custom"


@pytest.mark.parametrize(
    "gl, angle, backend",
    [
        ("software", "", "software_gl"),
        ("angle", "warp", "software"),
        ("angle", "d3d11", "hardware"),
        ("angle", "vulkan", "vulkan"),
        ("angle", "d3d9", "d3d9"),
    ],
)
def test_describe_qt_backend(gl, angle, backend):
    assert describe_applied({"QT_OPENGL": gl, "QT_ANGLE_PLATFORM": angle})["backend"] == backend


def test_use_open_gles_follows_backend():
    """不单独暴露开关：ANGLE 档开启，software_gl（Mesa 桌面 GL）关闭"""
    assert compute_settings({"RenderBackend": "hardware"})["use_open_gles"] is True
    assert compute_settings({"RenderBackend": "software"})["use_open_gles"] is True
    assert compute_settings({"RenderBackend": "software_gl"})["use_open_gles"] is False


def test_share_gl_contexts_default_on_and_invalid_fallback():
    """共享 GL 上下文默认开（历史行为）；非法值回退默认"""
    assert compute_settings({})["share_gl_contexts"] is True
    assert compute_settings({"ShareGLContexts": False})["share_gl_contexts"] is False
    assert compute_settings({"ShareGLContexts": "no"})["share_gl_contexts"] is True


def test_apply_render_env_records_applied_settings(tmp_path, monkeypatch):
    """apply 后留档可被回显读到（这两个是 Qt 属性，无法从环境变量反查）"""
    import plugins.qt_frontend.utils.render_env as render_env

    monkeypatch.setattr(render_env, "_APPLIED", {}, raising=False)
    apply_render_env(_write_config(tmp_path, {"RenderBackend": "software_gl", "ShareGLContexts": False}))

    applied = render_env.applied_settings()
    assert applied["backend"] == "software_gl"
    assert applied["use_open_gles"] is False
    assert applied["share_gl_contexts"] is False
    # describe_applied 应带上留档值（默认位为 True，与 main.py 历史行为一致）
    s = describe_applied({})
    assert s["use_open_gles"] is False
    assert s["share_gl_contexts"] is False


def test_external_servo_graphics_survives_settings_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(render_env.sys, "platform", "win32")
    monkeypatch.setenv("DRIFOX_SERVO_GRAPHICS", "warp")
    apply_render_env(_write_config(tmp_path, {"RenderBackend": "hardware"}))
    assert render_env.restart_render_env()["DRIFOX_SERVO_GRAPHICS"] == "warp"


@pytest.mark.parametrize(("backend", "expected"), [("software", "warp"), ("hardware", "accelerated"), ("auto", "")])
def test_servo_process_receives_selected_backend(qtbot, tmp_path, monkeypatch, backend, expected):
    from plugins.qt_frontend.widgets.servo_view import ServoView

    cfg = _write_config(tmp_path, {"RenderBackend": backend})
    monkeypatch.setattr(render_env.sys, "platform", "win32")
    apply_render_env(cfg)
    view = ServoView(storage_dir=tmp_path / "profile")
    qtbot.addWidget(view)
    assert view._process.processEnvironment().value("DRIFOX_SERVO_GRAPHICS") == expected


@pytest.mark.parametrize("backend", ["software", "software_gl", "swiftshader"])
def test_mac_explicit_software_disables_shared_texture(tmp_path, monkeypatch, backend):
    monkeypatch.setattr(render_env.sys, "platform", "darwin")
    monkeypatch.delenv("DRIFOX_SERVO_SHARED_TEXTURE", raising=False)
    apply_render_env(_write_config(tmp_path, {"RenderBackend": backend}))
    assert os.environ["DRIFOX_SERVO_SHARED_TEXTURE"] == "0"
    assert "DRIFOX_SERVO_SHARED_TEXTURE" not in render_env.restart_render_env()
