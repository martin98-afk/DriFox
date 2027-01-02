"""离屏用户动作与真实能力池，不调用系统程序。"""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QPushButton

from drifox_zero import sdk
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.capabilities import ui_core
from plugins.qt_frontend.widgets.card_viewers import ConsoleMonitorPage
from plugins.qt_frontend.widgets.conversation import message_actions_mixin as actions
from plugins.qt_frontend.widgets.conversation.project_mixin import ProjectMixin


@pytest.fixture
def desktop(monkeypatch):
    calls = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: calls.append(url) or True)
    return calls


def make_pool(host, *ids):
    reg = CapabilityRegistry()
    ui_core.register(reg)
    return reg, reg.build_pool(surface="ui", host=host, plugin="sample", declared=set(ids))


def test_tool_card_click(qtbot, tmp_path, desktop, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    file = root / "a.md"
    file.touch()
    outside = tmp_path / "other.md"
    outside.touch()
    owner = SimpleNamespace(_current_project="p", _current_workdir={"p": str(root)}, window=lambda: None)
    owner._display_project_workdir = lambda: ProjectMixin._display_project_workdir(owner)
    owner._resolve_tool_diff_text = lambda cid: "diff"
    errors, opened = [], []
    monkeypatch.setattr(actions.TabManagerWindow, "get_instance", lambda: None)
    monkeypatch.setattr(actions.InfoBar, "error", lambda **kw: errors.append(kw))
    monkeypatch.setattr(actions.InfoBar, "warning", lambda **kw: errors.append(kw))
    button = QPushButton()
    qtbot.addWidget(button)
    page = ConsoleMonitorPage(button)
    page.openFileRequested.connect(lambda path, cid: actions.MessageActionsMixin._on_open_file_requested(owner, path, cid))

    def dispatch():
        message = "pywebview_action:open_file:" + quote(button.text(), safe="") + ":id"
        page.javaScriptConsoleMessage(0, message, 1, "js")

    button.clicked.connect(dispatch)

    def click(path):
        button.setText(path)
        with qtbot.waitSignal(page.openFileRequested, timeout=3000):
            qtbot.mouseClick(button, Qt.LeftButton)

    monkeypatch.setattr(sdk, "caps_for", lambda *a, **kw: None)
    click("a.md")
    assert len(errors) == 1 and not desktop
    api = {"open": lambda path, meta: opened.append((path, meta)) or True}
    monkeypatch.setattr(sdk, "caps_for", lambda cid, **kw: api if cid == "file.open" else None)
    click("a.md")
    click("../other.md")
    click(str(outside))
    owner._current_workdir.clear()
    click("a.md")
    assert len(errors) == 4 and not desktop
    assert opened == [(str(file.resolve()), {"tool_call_id": "id", "diff": "diff"})]


def test_artifact_actions(qtbot, tmp_path, desktop, monkeypatch):
    panel = import_module("plugins.artifacts-manager.ui.artifact_panel").InlineArtifactPanel()
    qtbot.addWidget(panel)
    file = tmp_path / "note.txt"
    file.touch()
    monkeypatch.setattr(sdk, "caps_for", lambda *a, **kw: None)
    panel._on_row_activate(str(file), "text")
    panel._reveal_in_folder(str(file))
    assert not desktop
    calls = []
    monkeypatch.setattr(sdk, "caps_for", lambda cid, **kw: {"open": calls.append} if cid == "file.open" else None)
    panel._on_row_activate(str(file), "text")
    panel._reveal_in_folder(str(file))
    assert calls == [str(file), str(tmp_path)]


def test_separate_grants_and_local_paths(qapp, tmp_path, desktop):
    delivered = []
    card = SimpleNamespace(push_inline_items=lambda key, items: delivered.extend(items) or len(items))
    host = SimpleNamespace(_current_assistant_card=card)
    reg, pool = make_pool(host, "ui.artifacts.show", "file.open")
    assert "ui.url.open" not in pool and "ui.clipboard.write" not in pool and "ui.diff.review" not in pool
    show = pool["ui.artifacts.show"]
    for path in ("https://example.invalid/", "file:///tmp/x", "//share/x", r"\\share\x", "a.txt", None):
        assert not pool["file.open"]["open"](path)
        assert not show([{"path": path}])
    items = [{"path": str(tmp_path / "file.txt")}]
    assert not show(items, target="call", call_id="missing")
    assert not show(items, target="call")
    assert not show(items, target="unknown")
    assert not delivered and not desktop
    assert show(items) == 1 and delivered == items


@pytest.mark.parametrize("revoke", [True, False])
def test_queued_delivery(qapp, tmp_path, desktop, monkeypatch, revoke):
    queued, delivered = [], []
    card = SimpleNamespace(push_inline_items=lambda *args: delivered.append(args))
    host = SimpleNamespace(_current_assistant_card=card, _current_session_id="a")
    reg, pool = make_pool(host, "ui.artifacts.show", "file.open")
    guard = SimpleNamespace(post_to_main=lambda fn: queued.append(fn) or True)
    monkeypatch.setattr(ui_core, "info_bar_guard", guard)
    path = str(tmp_path / "test.txt")
    with ThreadPoolExecutor(1) as jobs:
        assert jobs.submit(pool["ui.artifacts.show"], [{"path": path}]).result() == 1
        if revoke:
            assert jobs.submit(pool["file.open"]["open"], path).result()
    if revoke:
        reg.release_plugin("sample", surface="ui")
    else:
        host._current_session_id = "b"
    assert queued and not any(fn() for fn in queued)
    assert not delivered and not desktop


def test_download_and_marketplace_respect_url_grant(qapp, monkeypatch, desktop):
    import webbrowser

    mobile = import_module("plugins.mobile-remote.ui.settings_page")
    market = import_module("plugins.plugin-marketplace.ui.controller")
    monkeypatch.setattr(webbrowser, "open", lambda url: desktop.append(url) or True)
    monkeypatch.setattr(sdk, "caps_for", lambda *a, **kw: None)
    url = "https://example.invalid/"
    mobile.MobileRemoteSettingsPage._tailscale(None)
    assert not market.MarketplaceController.open_url(None, url)["ok"]
    assert not desktop
    sent = []

    def route(url):
        sent.append(url)
        return True

    monkeypatch.setattr(sdk, "caps_for", lambda cid, **kw: route if cid == "ui.url.open" else None)
    mobile.MobileRemoteSettingsPage._tailscale(None)
    assert market.MarketplaceController.open_url(None, url)["ok"]
    assert sent == [mobile.DOWNLOAD, url] and not desktop


def test_artifact_copy_is_separate(qtbot, tmp_path, monkeypatch):
    from PyQt5.QtCore import QPoint
    from PyQt5.QtWidgets import QMenu

    panel = import_module("plugins.artifacts-manager.ui.artifact_panel").InlineArtifactPanel()
    qtbot.addWidget(panel)
    grants, copied, menus = {}, [], []

    def choose_copy(menu, pos):
        actions = {action.text(): action for action in menu.actions()}
        menus.append(list(actions))
        if "复制路径" in actions:
            actions["复制路径"].trigger()

    monkeypatch.setattr(QMenu, "exec_", choose_copy)
    monkeypatch.setattr(sdk, "caps_for", lambda cid, **kw: grants.get(cid))
    path = str(tmp_path / "note.md")
    panel._show_context_menu(QPoint(), path, "text")
    assert "复制路径" not in menus[-1]
    grants["ui.clipboard.write"] = copied.append
    panel._show_context_menu(QPoint(), path, "text")
    assert copied == [path]
