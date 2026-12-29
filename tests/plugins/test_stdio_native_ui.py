"""独立 UI 入口经真实插件发现、Qt 事件循环和 stdio 往返，无插件侧 Python 入口。"""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PyQt5 import sip
from PyQt5.QtWidgets import QWidget

from plugins.cli.plugin_contracts import check_plugin
from plugins.cli.plugin_dev import _create
from plugins.extension_host.capabilities.permission_review import footprint, grant_issue
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def desktop(plugin_reload_host, monkeypatch, qtbot):
    pm, host = plugin_reload_host
    ui = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", ui)
    monkeypatch.setattr(host, "emit_plugin_changed", lambda *args: None)
    root = pm._app_data_dir / "plugins" / "sample"
    cards = []
    parent = QWidget()
    qtbot.addWidget(parent)

    def mount(runtime):
        grant = {str(root.resolve()): runtime}
        monkeypatch.setenv("DRIFOX_SERVICE_RUNTIMES", json.dumps(grant))
        assert not list(root.rglob("*.py"))
        assert check_plugin(root, {})["ok"]
        assert host._do_single_reload(root.name, "ui")["ui"]
        assert ui.sidebar_card_id(root.name) == root.name
        assert root.name in ui.get_ui_commands()
        card = ui._create_plugin_card(ui.get_floating_cards()[root.name], parent, "test")
        cards.append(card)
        wait(card)
        assert not card.session.error, card.session.error
        return card

    def wait(card):
        qtbot.waitUntil(lambda: not card.session.busy and not card.session.queue, timeout=22000)

    try:
        yield root, ui, host, mount, wait
    finally:
        ui.unload_plugin(root.name)
        for card in cards:
            if not sip.isdeleted(card):
                sip.delete(card)


@pytest.mark.parametrize("template", ["typescript-ui", "node-ui"])
def test_controls_bind_edit_hot_reload_retain_and_unload(desktop, node_for_template, template, qtbot):
    root, ui, host, mount, wait = desktop
    entry = Path(_create(root, template)["entry"])
    card = mount({"node": node_for_template(template)})
    session = card.session
    widgets = card.widgets.copy()
    field = widgets["name"]
    field.setText("Ada")
    wait(card)
    assert widgets["hello"].text() == "你好，Ada"
    field.setSelection(0, 2)
    widgets["confirm"].click()
    wait(card)
    assert widgets["result"].text() == "已确认 1 次"
    assert field.selectedText() == "Ad"

    old = session.current.worker.process
    text = entry.read_text()
    write(entry, text.replace("你好，", "欢迎，").replace("原生界面示例", "界面已更新"))
    assert host._do_single_reload(root.name, "ui")["ui"]
    wait(card)
    assert not session.error and session.generation == 2
    assert widgets == card.widgets
    assert widgets["title"].text() == "界面已更新"
    assert widgets["hello"].text() == "欢迎，Ada" and field.selectedText() == "Ad"
    assert session.state["count"] == 1
    qtbot.waitUntil(lambda: old.poll() is not None, timeout=3000)
    live = session.current.worker.process

    for broken in ("export function ui( {", text.replace('type: "label"', 'type: "eval"')):
        write(entry, broken)
        assert host._do_single_reload(root.name, "ui")["ui"]
        wait(card)
        assert session.error and session.current.worker.process is live
        assert widgets == card.widgets
        field.returnPressed.emit()
        wait(card)
    assert session.state["count"] == 3
    write(entry, text)
    assert host._do_single_reload(root.name, "ui")["ui"]
    wait(card)
    assert widgets["hello"].text() == "你好，Ada"
    assert not session.error
    final = session.current.worker.process
    host.on_plugin_component_toggled(root.name, "ui", False)
    qtbot.waitUntil(lambda: final.poll() is not None, timeout=4000)
    assert session.closed and root.name not in ui.get_floating_cards()


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("swiftc"), reason="需要 macOS Swift 编译器")
def test_appkit_real_view_event_and_state_across_stdio(desktop, tmp_path, qtbot, monkeypatch):
    import AppKit
    import objc

    AppKit.NSApplication.sharedApplication()
    root, ui, host, mount, wait = desktop
    _create(root, "swift-ui")
    lib = tmp_path / "NativeExample.dylib"
    subprocess.run(
        ["swiftc", "-module-name", "NativeExample", "-emit-library", root / "ui/View.swift", "-o", lib],
        timeout=60, check=True,
    )
    grant = {"path": str(lib.resolve()), "sha256": hashlib.sha256(lib.read_bytes()).hexdigest()}
    monkeypatch.setenv("DRIFOX_NATIVE_VIEWS", json.dumps({str(root.resolve()): grant}))
    card = mount({"swift": shutil.which("swift")})
    session = card.session
    view = session.native
    assert view.pointer == int(view.container.cocoaView())
    panel = objc.objc_object(c_void_p=view.pointer)
    assert isinstance(panel, AppKit.NSView)
    _, field, hello, button, result = panel.subviews()[0].arrangedSubviews()
    assert isinstance(field, AppKit.NSTextField) and isinstance(button, AppKit.NSButton)
    field.setStringValue_("Swift")
    button.performClick_(None)
    wait(card)
    assert hello.stringValue() == "你好，Swift"
    assert result.stringValue() == "已确认 1 次"
    old = session.current.worker.process
    code = root / "ui/main.swift"
    write(code, code.read_text().replace("你好，", "新版，"))
    assert host._do_single_reload(root.name, "ui")["ui"]
    wait(card)
    assert not session.error
    assert hello.stringValue() == "新版，Swift"
    assert view is session.native and field.stringValue() == "Swift"
    assert view.pointer == int(view.container.cocoaView()) == objc.pyobjc_id(panel)
    qtbot.waitUntil(lambda: old.poll() is not None, timeout=4000)
    button.performClick_(None)
    wait(card)
    assert result.stringValue() == "已确认 2 次"
    ui.unload_plugin(root.name)
    assert view.pointer is None and session.closed


def test_native_library_requires_separate_matching_grant(tmp_path, monkeypatch):
    from plugins.qt_frontend.loaders.appkit_view import approved_image

    path = tmp_path / "plugins/sample"
    _create(path, "swift-ui")
    info = json.loads((path / ".drifox-plugin/plugin.json").read_bytes())
    scope = footprint(info)
    assert scope["stdio"]["view"] == "appkit"
    receipt = tmp_path / "plugin_grants/sample.json"
    receipt.parent.mkdir()
    write(receipt, json.dumps({"schema": 1, "name": "sample", "scope": scope}))
    info["ui_worker"]["view"] = "controls"
    assert grant_issue(path, "sample", info)
    for value in ("{}", json.dumps({str(path.resolve()): {"path": str(path / "ui/main.swift"), "sha256": ""}})):
        monkeypatch.setenv("DRIFOX_NATIVE_VIEWS", value)
        with pytest.raises(PermissionError):
            approved_image(path)
