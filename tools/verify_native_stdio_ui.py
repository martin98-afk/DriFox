"""在隐藏、禁止激活的 macOS 窗口验证 Swift 原生视图。独立运行，不在 pytest 中改变 Qt 平台。"""

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from tools.eol_guard import write_text_keep_eol as write


def verify(root):
    os.environ.update(
        DRIFOX_DATA_DIR=str(root / "data"),
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_SERVO_SWEEP="0",
        QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM="1",
    )
    from importlib import import_module

    from PyQt5 import sip
    from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget

    from drifox_zero import configure

    configure(Path(__file__).resolve().parents[1])
    from plugins.cli.plugin_dev import _create
    from plugins.cli.stdio_view_template import build_view
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    ak = import_module("AppKit")
    objc = import_module("objc")
    app = ak.NSApplication.sharedApplication()
    app.setActivationPolicy_(ak.NSApplicationActivationPolicyProhibited)
    q = QApplication([])
    assert q.platformName() == "cocoa"
    print("Qt platform", q.platformName(), flush=True)
    ui = UIPluginRegistry()
    path = root / "swift-panel"
    lib = root / "panel.dylib"
    _create(path, "swift-ui")
    grant = build_view(path, lib)["DRIFOX_NATIVE_VIEWS"]
    os.environ["DRIFOX_NATIVE_VIEWS"] = json.dumps(grant)
    os.environ["DRIFOX_SERVICE_RUNTIMES"] = json.dumps({str(path): {"swift": shutil.which("swift")}})
    wrapper = QWidget()
    wrapper.resize(520, 420)
    layout = QVBoxLayout(wrapper)
    win = objc.objc_object(c_void_p=int(wrapper.winId())).window()

    def wait(*, failed=False):
        start = time.monotonic()
        while card.session.busy or card.session.queue:
            assert time.monotonic() - start < 20
            q.processEvents()
            time.sleep(0.002)
        assert bool(card.session.error) == failed, card.session.error
        assert not win.isVisible() and not win.isKeyWindow()

    assert not win.isVisible()
    try:
        assert ui.load_plugin(path.name, path)
        card = ui._create_plugin_card(ui.get_floating_cards()[path.name], wrapper, "isolated")
        layout.addWidget(card)
        wait()
        view = card.session.native
        view.container.winId()
        layout.activate()
        card_layout = card.layout()
        assert card_layout is not None
        card_layout.activate()
        q.processEvents()
        panel = objc.objc_object(c_void_p=view.pointer)
        assert panel.window() is not None
        print(
            "native",
            type(panel),
            "superview",
            type(panel.superview()),
            "same window",
            panel.window() == win,
            "window visible",
            win.isVisible(),
            flush=True,
        )
        assert panel.window() == win and panel.superview() is not None
        title, field, hello, button, result = panel.subviews()[0].arrangedSubviews()
        assert win.makeFirstResponder_(field)
        editor = field.currentEditor()
        assert editor is not None
        editor.insertText_replacementRange_("DriFox", (0, 0))
        wait()
        print("input", field.stringValue(), hello.stringValue(), flush=True)
        assert hello.stringValue() == "你好，DriFox"
        assert editor.allowsUndo()
        manager = editor.undoManager()
        editor.breakUndoCoalescing()
        while manager.groupingLevel():
            manager.endUndoGrouping()
        manager.setGroupsByEvent_(False)
        manager.beginUndoGrouping()
        editor.setSelectedRange_((0, 3))
        editor.insertText_replacementRange_("编程🚀", (0, 3))
        editor.breakUndoCoalescing()
        manager.endUndoGrouping()
        manager.setGroupsByEvent_(True)
        wait()
        assert hello.stringValue() == "你好，编程🚀Fox"
        editor.setSelectedRange_((0, 2))
        for _ in range(12):
            button.performClick_(None)
        wait()
        print("after click", result.stringValue(), "selection", editor.selectedRange(), flush=True)
        assert result.stringValue() == "已确认 12 次"
        source = path / "ui/main.swift"
        original = source.read_text()
        write(
            source,
            original.replace("你好，", "已更新，")
            .replace("原生界面示例", "热重载")
            .replace('"spacing": 12', '"spacing": 20'),
        )
        try:
            assert ui.reload_plugin(path.name, path)
            wait()
            print("reload", hello.stringValue(), editor.selectedRange(), flush=True)
            assert title.stringValue() == "热重载" and panel.subviews()[0].spacing() == 20
            assert editor.selectedRange() == (0, 2)
            assert field.currentEditor() == editor and hello.stringValue() == "已更新，编程🚀Fox"
            assert view.pointer == int(view.container.cocoaView()) and panel.window() == win
            manager.undo()
            q.processEvents()
            wait()
            print("undo", hello.stringValue(), flush=True)
            assert hello.stringValue() == "已更新，DriFox"
            manager.redo()
            wait()
            print("redo", hello.stringValue(), flush=True)
            assert hello.stringValue() == "已更新，编程🚀Fox"
            live = card.session.current.worker.process
            write(source, "func broken(")
            assert ui.reload_plugin(path.name, path)
            wait(failed=True)
            assert card.session.current.worker.process is live
            button.performClick_(None)
            wait(failed=True)
            assert result.stringValue() == "已确认 13 次"
        finally:
            write(source, original)
        assert ui.reload_plugin(path.name, path)
        wait()
        assert field.currentEditor() == editor and hello.stringValue() == "你好，编程🚀Fox"
        assert title.stringValue() == "原生界面示例" and panel.subviews()[0].spacing() == 12
        assert result.stringValue() == "已确认 13 次"
        last = card.session.current.worker.process
    finally:
        ui.unload_plugin(path.name)
        sip.delete(wrapper)
        q.processEvents()

    assert view.pointer is None and card.session.closed
    last.wait(timeout=4)
    print("隐藏 Cocoa 窗口验证通过，视图和业务进程已释放")


if __name__ == "__main__":
    if (
        not __debug__
        or sys.platform != "darwin"
        or os.getenv("QT_QPA_PLATFORM") not in (None, "cocoa")
        or "PYTEST_CURRENT_TEST" in os.environ
    ):
        raise SystemExit("请在 macOS 的 Cocoa 环境中单独运行此检查，并启用断言")
    with tempfile.TemporaryDirectory(prefix="drifox-native-ui-") as directory:
        verify(Path(directory).resolve())
