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
    monkeypatch.setattr(host, "emit_plugin_changed", lambda *args, **kwargs: None)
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
    AppKit = pytest.importorskip("AppKit")
    objc = pytest.importorskip("objc")

    AppKit.NSApplication.sharedApplication()
    root, ui, host, mount, wait = desktop
    _create(root, "swift-ui")
    lib = tmp_path / "NativeExample.dylib"
    subprocess.run(
        ["swiftc", "-module-name", "NativeExample", "-emit-library", root / "ui/View.swift", "-o", lib],
        timeout=60,
        check=True,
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
    for _ in range(12):
        button.performClick_(None)
    wait(card)
    assert result.stringValue() == "已确认 13 次"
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


def test_interleaved_inputs_actions_and_live_layout_change(desktop, node_for_template, qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QApplication

    assert QApplication.platformName() == "offscreen"
    root, _, host, mount, wait = desktop
    entry = Path(_create(root, "node-ui")["entry"])
    source = entry.read_text().replace(
        "export function ui(message) {",
        """export async function ui(message) {
  if (message.type === "event") await new Promise(resolve => setTimeout(resolve, 16))
""",
    )
    source = source.replace(
        "count: total,",
        """count: total,
    name,
    last: message.event === "click" || message.event === "submit" ? name : message.state.last || "",""",
    )
    write(entry, source)
    card = mount({"node": node_for_template("node-ui")})
    card.window().show()
    card.show()
    field, button = card.widgets["name"], card.widgets["confirm"]
    field.setFocus()
    qtbot.waitUntil(field.hasFocus)
    qtbot.keyClicks(field, "Rain")
    qtbot.keyClick(field, Qt.Key.Key_Return)
    assert card.session.busy
    write(
        entry,
        source.replace("你好，", "欢迎，").replace(
            '{ id: "title", type: "label", text: "原生界面示例" }',
            '{ id: "last", type: "label", bind: "last" }',
        ),
    )
    assert host._do_single_reload(root.name, "ui")["ui"]
    field.setSelection(0, 2)
    qtbot.keyClicks(field, "L")
    for _ in range(12):
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    field.setFocus()
    qtbot.keyClicks(field, "i")
    field.setSelection(1, 2)
    wait(card)
    assert not card.session.error and card.session.generation == 2
    assert field.hasFocus()
    assert card.widgets["name"] is field and field.text() == "Liin" and field.selectedText() == "ii"
    assert card.widgets["hello"].text() == "欢迎，Liin"
    assert card.widgets["result"].text() == "已确认 13 次"
    assert card.widgets["last"].text() == "Lin" and "title" not in card.widgets


def test_native_controls_two_cards_dependencies_and_dispose_busy(desktop, node_for_template, qtbot):
    from PyQt5.QtCore import Qt

    root, _, host, mount, wait = desktop
    entry = Path(_create(root, "node-ui")["entry"])
    source = (
        entry.read_text()
        .replace(
            "export function ui(message) {",
            """export async function ui(message) {
  if (message.event === "click") await new Promise(resolve => setTimeout(resolve, 3000))
""",
        )
        .replace("defaults: {", 'defaults: { show: false, number: 10, notes: "",')
        .replace(
            '      { id: "title", type: "label", text: "原生界面示例" },',
            """      { id: "show", type: "checkbox", bind: "show", text: "更多" },
      { id: "spin", type: "number", bind: "number", enabled: "show" },
      { id: "notes", type: "textarea", bind: "notes", visible: "show" },
      { id: "echo", type: "label", bind: "notes" },""",
        )
    )
    write(entry, source)
    card = mount({"node": node_for_template("node-ui")})
    other = type(card)(card.parentWidget())
    wait(other)
    a, b = card.widgets, other.widgets
    assert not a["spin"].isEnabled() and a["notes"].isHidden()
    a["show"].click()
    assert a["spin"].isEnabled() and not a["notes"].isHidden()
    qtbot.keyClick(a["spin"], Qt.Key.Key_Up)
    a["notes"].insertPlainText("试验\n第二行🛰")
    wait(card)
    assert a["echo"].text() == "试验\n第二行🛰" and card.session.state["number"] == 11
    assert not b["show"].isChecked() and b["spin"].value() == 10 and b["notes"].toPlainText() == ""
    sessions = (card.session, other.session)
    children = [s.current.worker.process for s in sessions]
    for view in (card, other):
        view.widgets["confirm"].click()
        assert view.session.busy
    sip.delete(other)
    assert sessions[1].closed and not sessions[0].closed
    host.on_plugin_component_toggled(root.name, "ui", False)
    qtbot.waitUntil(lambda: all(child.poll() is not None for child in children), timeout=2000)
    assert all(s.closed and not s.queue for s in sessions)


def test_save_through_real_watcher_and_recover(desktop, node_for_template, monkeypatch, qtbot):
    import threading
    from time import perf_counter

    import watchfiles
    from PyQt5.QtCore import QTimer

    root, _, host, mount, wait = desktop
    entry = Path(_create(root, "typescript-ui")["entry"])
    source = entry.read_text()
    card = mount({"node": node_for_template("typescript-ui")})
    field = card.widgets["name"]
    field.setText("DriFox")
    wait(card)
    field.setSelection(0, 3)
    ready = threading.Event()
    real_watch = watchfiles.watch

    def observe(*args, **kwargs):
        for batch in real_watch(*args, **kwargs):
            ready.set()
            yield batch

    monkeypatch.setattr(watchfiles, "watch", observe)
    ticks = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(perf_counter()) if card.session.busy else None)

    def save(text):
        before = card.session.ticket
        write(entry, text)
        qtbot.waitUntil(lambda: card.session.ticket > before, timeout=8000)
        wait(card)

    try:
        host._start_plugin_watcher()
        qtbot.waitUntil(ready.is_set, timeout=5000)
        host._watcher_baseline_until = host._suppress_watcher_until = 0
        timer.start(4)
        save("await new Promise(r=>setTimeout(r,150))\n" + source.replace("你好，", "已更新，"))
        timer.stop()
        assert len(ticks) >= 4
        print(
            "watcher Qt ticks", len(ticks), "max_gap_ms", round(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000, 2)
        )
        assert not card.session.error and card.widgets["hello"].text() == "已更新，DriFox"
        live = card.session.current
        save("export function ui( {")
        assert card.session.error and card.session.current is live
        card.widgets["confirm"].click()
        wait(card)
        assert card.session.state["count"] == 1
        save(source)
        assert card.widgets["name"] is field and field.selectedText() == "Dri"
        assert not card.session.error and card.widgets["hello"].text() == "你好，DriFox"
        assert card.session.state["count"] == 1
    finally:
        timer.stop()
        host._stop_plugin_watcher()


@pytest.mark.parametrize("reason", ["timeout", "revoke"])
def test_failed_transport_does_not_replay_click(desktop, node_for_template, monkeypatch, qtbot, reason):
    root, _, host, mount, wait = desktop
    entry = Path(_create(root, "node-ui")["entry"])
    original = entry.read_text()
    if reason == "timeout":
        manifest = root / ".drifox-plugin/plugin.json"
        data = json.loads(manifest.read_bytes())
        data["ui_worker"]["timeout_ms"] = 800
        write(manifest, json.dumps(data))
        write(
            entry,
            original.replace(
                "export function ui(message) {",
                """export async function ui(message) {
  if (message.event === "click") await new Promise(resolve => setTimeout(resolve, 5000))""",
            ),
        )
    node = node_for_template("node-ui")
    card = mount({"node": node})
    old = card.session.current.worker.process
    if reason == "revoke":
        monkeypatch.setenv("DRIFOX_SERVICE_RUNTIMES", "{}")
    card.widgets["confirm"].click()
    card.widgets["confirm"].click()
    wait(card)
    assert card.session.error == ("TimeoutError" if reason == "timeout" else "PermissionError")
    assert old.poll() is not None and not card.isEnabled() and card.session.current is None
    monkeypatch.setenv("DRIFOX_SERVICE_RUNTIMES", json.dumps({str(root.resolve()): {"node": node}}))
    write(entry, original)
    assert host._do_single_reload(root.name, "ui")["ui"]
    wait(card)
    assert card.isEnabled() and card.session.state["count"] == 0
    card.widgets["confirm"].click()
    wait(card)
    assert card.session.state["count"] == 1
