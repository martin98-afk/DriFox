"""按真实 UI 作用域验证原控件装饰、权限、换代和资源回收。"""

import pytest
from PyQt5.QtCore import QRect, Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QWidget

from drifox_zero.capabilities.bootstrap import ensure_registered
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.capabilities.ui_entry import UIEntry


@pytest.fixture
def desktop(qapp, qtbot, fresh_registry, monkeypatch):
    caps = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", caps)
    ensure_registered("ui")
    monkeypatch.setattr(caps, "resolve_declared", lambda plugin: frozenset({"ui.surfaces"}))
    chat = QWidget()
    qtbot.addWidget(chat)
    chat.resize(480, 360)
    chat._chat_frame = QWidget(chat)
    chat._chat_frame.setGeometry(10, 12, 320, 290)
    chat._welcome_layout_active = True
    chat.show()
    fresh_registry._window_main_widgets["demo"] = chat
    yield caps, fresh_registry, chat
    caps.clear()


def test_discovery_and_isolation(desktop):
    caps, reg, chat = desktop
    for surface, declared in [("tool", {"ui.surfaces"}), ("ui", set())]:
        assert "ui.surfaces" not in caps.build_pool(plugin="untrusted", host=None, surface=surface, declared=declared)
    with pytest.raises(KeyError):
        UIEntry(reg)["ui.surfaces"]
    with pytest.raises(PermissionError):
        UIEntry(reg, "native", object())["ui.surfaces"]("list")
    ui = UIEntry(reg, "decor")["ui.surfaces"]
    assert {row["id"] for row in ui("list")} >= {"chat", "composer.editor", "bubble.user"}
    (row,) = ui("snapshot", target="chat")
    assert "widget" not in row and row["geometry"] == (10, 12, 320, 290) and row["welcome"]
    assert ui("resolve", target="chat")[0]["widget"] is chat._chat_frame
    assert not ui("snapshot", window_id="other")
    for args in (
        {"target": "missing"},
        {"target": "composer.editor", "layer": "replace"},
        {"target": "chat", "fps": 61},
    ):
        with pytest.raises(ValueError):
            ui("register", entry_id="bad", paint=lambda p, c: None, **args)


def test_rebind_scope_and_idle(desktop, qtbot):
    caps, reg, chat = desktop
    pool = caps.build_pool(surface="ui", plugin="decor", declared={"ui.surfaces"}, host=None)
    branch = pool.branch("ui.surfaces")
    ui = branch["ui.surfaces"]
    calls = []
    ui(
        "register",
        target="chat",
        entry_id="demo",
        paint=lambda p, c: calls.append(c["elapsed"]),
        fps=12,
        pause=False,
        when="welcome",
    )
    qtbot.waitUntil(lambda: len(calls) > 2, timeout=2000)
    (overlay,) = chat._chat_frame.findChildren(QWidget)
    assert overlay.testAttribute(Qt.WA_TransparentForMouseEvents)
    assert ui("update", entry_id="demo", rect=QRect(0, 0, 10, 10))
    assert not pool["ui.surfaces"]("unregister", entry_id="demo")
    chat._welcome_layout_active = False
    qtbot.waitUntil(lambda: ui("stats")[0]["matched"] == 0)
    old = len(calls)
    qtbot.wait(160)
    assert len(calls) == old
    chat._chat_frame.deleteLater()
    chat._chat_frame = QWidget(chat)
    chat._chat_frame.show()
    chat._welcome_layout_active = True
    qtbot.waitUntil(lambda: len(calls) > old)
    assert ui("stats")[0]["paints"] == len(calls)
    branch.close()
    assert not reg._surface_handles
    qtbot.waitUntil(lambda: not chat._chat_frame.findChildren(QWidget))


def test_replace_conflict_and_recovery(desktop, qtbot):
    caps, reg, chat = desktop
    ui = UIEntry(reg, "decor")["ui.surfaces"]
    other = UIEntry(reg, "other")["ui.surfaces"]
    args = dict(target="chat", entry_id="bg", layer="replace")
    frame = chat._chat_frame

    def color():
        return frame.grab().toImage().pixelColor(20, 20)

    old = color()

    def paint(p, c):
        p.fillRect(c["rect"], QColor("#386af5"))

    ui("register", **args, paint=paint)
    assert color() == QColor("#386af5")
    assert not other("unregister", entry_id="bg")
    with pytest.raises(ValueError):
        other("register", **args, paint=paint)
    assert ui("unregister", entry_id="bg")
    assert color() == old

    def fail(p, c):
        raise ValueError("paint error")

    ui("register", **args, paint=fail)
    assert color() == old
    assert not ui("stats")
    other("register", **args, paint=paint)
    caps.release_plugin("other")
    assert color() == old and not reg._surface_handles
