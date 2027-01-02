"""通过自制前端和 Web 模板的实际入口验证展示合同。"""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import runpy
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtWidgets import QWidget

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.capabilities import presentation, ui_bridge, ui_core
from plugins.qt_frontend.capabilities.frontend_binding import _Connection
from plugins.qt_frontend.qt.info_bar import InfoBar
from plugins.qt_frontend.tray_manager import TrayManager

NOTICE = {"title": "任务", "message": "完成"}


@pytest.fixture
def desktop(qtbot, monkeypatch):
    host = QWidget()
    qtbot.addWidget(host)
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: None)
    colors = {"background": "#111", "native": host}
    host._resolve_theme_snapshot = lambda: dict(is_dark=True, colors=colors, widget=host)
    reg = CapabilityRegistry()
    ui_core.register(reg)
    ready = reg.build_pool(plugin="demo", host=host, surface="ui", declared=set(presentation.ACTIONS))
    link = _Connection(ready, None, False, features=presentation.ACTIONS)
    yield reg, link
    link.retire()
    reg.clear()


def test_web_presentation(desktop, monkeypatch):
    _, owner = desktop
    links = []

    def setup(ready):
        link = _Connection(ready, None, False, features=presentation.ACTIONS)
        links.append(link)
        return link.retire

    release = owner._ready.inject(presentation.ACTIONS, setup)
    (link,) = links
    path = Path(__file__).resolve().parents[2] / "plugins/system-skills/skills/ui-plugin-creator/assets/web_frontend"
    bridge = runpy.run_path(str(path / "__init__.py"))["Bridge"](None, link, None)
    shown = Mock()
    monkeypatch.setattr(InfoBar, "info", shown)

    def call(action, **params):
        return json.loads(bridge.call(json.dumps(dict(action=action, params=params))))

    assert set(presentation.ACTIONS) <= set(call("describe")["result"]["actions"])
    assert call("theme.read")["result"] == {"is_dark": True, "colors": {"background": "#111"}}
    icons = call("ui.icons")["result"]
    assert icons == sorted(icons) and "SEND" in icons and "CARE_DOWN_SOLID" in icons
    assert "error" in call("ui.icons", name="SEND")
    assert "error" in call("ui.post", callback="run")
    assert call("ui.post", channel="ui.notify", notice=dict(NOTICE, kind="info")) == {"result": None}
    shown.assert_called_once()
    release()
    assert "error" in call("theme.read")


def test_post_needs_both_capabilities_and_only_data():
    post = Mock()
    ready = {"ui.post": post, "ui.notify": Mock()}
    for features in (["ui.post"], ["ui.notify"]):
        link = _Connection(ready, None, False, features=features)
        assert "ui.post" not in link.desktop("describe")["actions"]
        with pytest.raises(PermissionError):
            link.desktop("ui.post", channel="ui.notify", notice=NOTICE)
    link = _Connection(ready, None, False, features=ready)
    for channel in ("ui.tray.notify", "ui.post", "theme.read"):
        with pytest.raises(PermissionError):
            link.desktop("ui.post", channel=channel, notice=NOTICE)
    for invalid in (dict(callback=post), dict(duration=True), dict(kind="close"), dict(message=post)):
        with pytest.raises(ValueError):
            link.desktop("ui.post", channel="ui.notify", notice={**NOTICE, **invalid})
    post.assert_not_called()


@pytest.mark.parametrize("release", ["ui.notify", "ui.post", "retire", "none"])
def test_post_lifetime(desktop, monkeypatch, release):
    reg, link = desktop
    queue = []
    shown = Mock()
    monkeypatch.setattr(InfoBar, "success", shown)
    monkeypatch.setattr(ui_bridge, "_dispatch", lambda fn, wait: queue.append(fn))
    notice = dict(NOTICE)
    link.desktop("ui.post", channel="ui.notify", notice=notice)
    notice["message"] = "changed"
    if release == "retire":
        link.retire()
    elif release != "none":
        reg.unregister(release, surface="ui")
    queue.pop()()
    if release == "none":
        assert shown.call_args.args == ("任务", "完成")
    else:
        shown.assert_not_called()


@pytest.mark.parametrize("channel", presentation.NOTICES)
@pytest.mark.parametrize("revoke", [False, True])
def test_worker_delivery(desktop, qtbot, monkeypatch, channel, revoke):
    reg, link = desktop
    seen = []

    def show(*args, **kwargs):
        seen.append(threading.current_thread())

    monkeypatch.setattr(InfoBar, "success", show)
    monkeypatch.setattr(TrayManager, "get_instance", lambda: SimpleNamespace(notify=show))
    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(link.desktop, channel, **NOTICE).result(timeout=3)
    assert not seen
    if revoke:
        reg.unregister(channel, surface="ui")
        qtbot.wait(50)
        assert not seen
    else:
        qtbot.waitUntil(lambda: bool(seen))
        assert seen == [threading.main_thread()]
