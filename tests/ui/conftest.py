# -*- coding: utf-8 -*-
"""tests/ui 脚手架（S3b）：A 档全链 UI 测试固定设施。

S2 硬约束（全部融入，见各 fixture/docstring）：
- 共享测试引导在导入应用之前启用 Qt offscreen 平台
- 全程零 runJavaScript（渲染证据用高度回报信号 + grab 像素）
- DRIFOX_DATA_DIR 指向临时目录（不碰用户 ~/.drifox，也不碰仓库 .drifox）

运行方式：``pytest tests/ui -m ui``（默认收集已排除 tests/ui）。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest

# ── 会话开始前完成环境隔离：必须先于任何 app 模块 import ──
_UI_DATA_DIR = Path(tempfile.mkdtemp(prefix="drifox_ui_tests_"))
os.environ["DRIFOX_DATA_DIR"] = str(_UI_DATA_DIR)
os.environ["DRIFOX_UI_VISIBLE"] = "0"
# 两种后端各启一个独立测试进程；Qt 在初始化时读取配置。
if backend := os.environ.get("DRIFOX_UI_RENDER_BACKEND"):
    from tools.eol_guard import write_text_keep_eol

    if backend not in {"hardware", "software"}:
        raise ValueError("DRIFOX_UI_RENDER_BACKEND 仅支持 hardware / software")
    write_text_keep_eol(_UI_DATA_DIR / "app.config", json.dumps({"Render": {"RenderBackend": backend}}))

# 与生产入口使用相同的 Qt 渲染设置。
from plugins.qt_frontend.utils.render_env import apply_render_env, default_config_path  # noqa: E402

_RENDER_SETTINGS = apply_render_env(default_config_path())

from PyQt5.QtWidgets import QApplication  # noqa: E402

pytest_plugins = ["pytestqt"]


@pytest.fixture(autouse=True)
def _ui_driver_armed():
    """tests/ui 全部用例默认 ARM（驱动库 guard 需要；用例结束复位）。"""
    from tools.ui_driver import setArmed

    setArmed(True)
    yield
    setArmed(False)


@pytest.fixture
def ui_capture(qtbot):
    """仅后台自测在关键操作后保留离屏截图，普通 UI 测试不额外等待或写盘。"""

    def capture(widget, name, delay=300):
        if directory := os.environ.get("DRIFOX_SELFTEST_OUTPUT"):
            from tools.ui_driver import screenshot

            qtbot.wait(delay)
            data = screenshot(widget)
            assert data, "没有获得截图"
            (Path(directory) / f"{name}.png").write_bytes(data)

    return capture


@pytest.fixture(scope="session")
def ui_app(request):
    """session 级：完整主窗口（含插件栈），不 exec_，由 qtbot 泵事件。

    构建链与 main.py 一致：Settings → FakePage → TabManagerWindow →
    OpenAIChatToolWindow → add_window。数据目录已被顶部 DRIFOX_DATA_DIR
    隔离，网关无配置自动跳过（S2 P7 验证）。
    """
    from unittest.mock import patch

    from PyQt5.QtCore import QCoreApplication, QEvent, Qt

    # AA 属性必须在 QApplication 创建前设置（main.py 同款双属性）
    app = QApplication.instance()
    if app is None:
        if _RENDER_SETTINGS.get("use_open_gles", True):
            QCoreApplication.setAttribute(Qt.AA_UseOpenGLES)
        if _RENDER_SETTINGS.get("share_gl_contexts", True):
            QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
        app = QApplication([])
    else:
        # 组合运行时先销毁前一组测试遗留的控件，再初始化全窗口主题。
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()
    assert app is not None

    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.qt import setFontFamilies, setTheme, Theme

    settings = Settings.get_instance()
    try:
        # 与 main.py 相同，先解析自动外观，再决定 Fluent 图标的明暗。
        from plugins.qt_frontend.utils.theme_manager import theme_manager
        from plugins.qt_frontend.utils.theme_mode import reconcile_on_startup

        reconcile_on_startup()
        setTheme(Theme.LIGHT if theme_manager.is_light_theme() else Theme.DARK)
    except Exception:  # noqa: BLE001 — 主题失败不阻断
        setTheme(Theme.DARK)
    setFontFamilies([settings.llm_font_family.value])

    from PyQt5.QtWidgets import QWidget

    class _FakePage(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = settings
            setFontFamilies([self.cfg.llm_font_family.value])

        def isActiveWindow(self):
            return True

        @property
        def workflow_name(self):
            return "ui_tests"

        @property
        def global_variables_changed(self):
            class _FakeSignal:
                def connect(self, *args, **kwargs):
                    pass

            return _FakeSignal()

        def setUpdatesEnabled(self, enabled):
            pass

        def update(self):
            pass

        def show_splitter(self):
            pass

        def hide_splitter(self):
            pass

    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    page = _FakePage()
    tm = TabManagerWindow.create_instance()
    tm.complete_construction()
    # 隔离窗口不启动联网更新检查，短测试退出时该 QThread 可能仍在请求中。
    with patch.object(OpenAIChatToolWindow, "_global_auto_update_checked", True):
        chat_window = OpenAIChatToolWindow(page)
    tm.add_window(chat_window)
    tm.show()

    yield {"tm": tm, "chat_window": chat_window, "app": app, "data_dir": _UI_DATA_DIR}

    # 会话收尾：走 TabManager 完整清理（保存/网关停机）
    try:
        tm.cleanup()
    finally:
        # 在 QApplication 和共享 profile 存活时销毁窗口，处理 WebView 的延迟删除。
        tm.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    from plugins.qt_frontend.widgets.webview_pool import WebViewPool

    pool = WebViewPool.get_instance()
    assert pool.size() == pool.size(light=True) == 0, "窗口退出后仍持有池化 WebView"


@pytest.fixture()
def ui_session(ui_app, qtbot):
    """function 级：预置 20 轮（≥20 批）文本大会话并切为当前，返回主窗口。"""
    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    sm = mw.session_manager
    session = sm.create_new_session()
    sm.set_current_session(session) if hasattr(sm, "set_current_session") else None
    cur = sm.get_current_session()
    for i in range(20):
        cur.messages.append({"role": "user", "content": f"问题 {i}：请回复一段较长的说明文本。" * 3})
        cur.messages.append({"role": "assistant", "content": f"回答 {i}：" + "这是用于撑起批次与滚动的填充内容。" * 20})
    mw._display_current_session()
    mw._release_inactive_session_messages()
    qtbot.wait(800)  # 等批次构建/懒渲染首屏落定
    return mw


@pytest.fixture()
def mem_sampler(qtbot):
    """内存与容器采样器：sample() 单次采样 / samples() 聚合中位数口径。"""
    import statistics

    from tools.ui_driver import observe

    class _Sampler:
        def __init__(self):
            self.points: list[dict] = []

        def sample(self, tag: str = "") -> dict:
            snap = observe.memory()
            snap["tag"] = tag
            self.points.append(snap)
            return snap

        def median_private(self, drop_first: bool = True) -> float:
            """Private Bytes 中位数（S1-r 建议⑤：≥5 采样、排除首帧）。"""
            pts = self.points[1:] if (drop_first and len(self.points) > 1) else self.points
            values = [p["main_private_mb"] for p in pts if isinstance(p.get("main_private_mb"), (int, float))]
            return statistics.median(values) if values else float("nan")

    return _Sampler()


@pytest.fixture()
def ui_shot(tmp_path):
    """widget.grab 存 tmp，返回保存路径（断言可另加像素多样性检查）。"""

    def _shot(widget, name: str) -> Path:
        pm = widget.grab()
        target = Path(tmp_path) / f"{name}.png"
        pm.save(str(target))
        return target

    return _shot
