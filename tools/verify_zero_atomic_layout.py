"""真实文件监听验证纯布局候选的作用域、原生组件身份和交互状态。"""

import json
import shutil
from contextlib import contextmanager
from pathlib import Path

NAME = "atomic-layout-probe"

ENTRY = """
from PyQt5.QtWidgets import QApplication, QLineEdit

class Probe(QLineEdit):
    def __init__(self, parent, options):
        super().__init__("candidate-version", parent)
        self.setObjectName("atomicProbe")
        self.textChanged.connect(lambda: self.setProperty("callbackVersion", "candidate-version"))

def register_ui(registry):
    registry.mount_layout([
        dict(op="add", id="work", target="desktop", kind="column", place="cover"),
        dict(op="add", id="native", target="work", kind="probe"),
        dict(op="move", id="#bottomContainer", target="work"),
    ], widgets={"probe": Probe}, health=lambda: True)
"""


@contextmanager
def prepare(project, root):
    from tools.eol_guard import write_text_keep_eol as write

    folder = root / "incoming"
    (folder / ".drifox-plugin").mkdir(parents=True)
    (folder / "ui").mkdir()
    manifest = dict(
        name=NAME, type="user", version="1.0.0", api_version=2, components={"ui": True},
        capabilities=["service.desktop-studio:layout"], ui_atomic_layout=True,
    )
    write(folder / ".drifox-plugin/plugin.json", json.dumps(manifest))
    write(folder / "ui/__init__.py", ENTRY)
    shutil.copy2(Path(__file__), root / "tools/verify_zero_scenario.py")
    shutil.copy2(project / "tools/verify_zero_user_layout.py", root / "tools")
    shutil.copy2(project / "tools/verify_zero_components.py", root / "tools")
    yield


def drive(app, root):
    from PyQt5 import sip
    from PyQt5.QtCore import QEvent, QObject
    from PyQt5.QtWidgets import QLineEdit

    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.extension_host.host import PluginHostService
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.loaders.webview_imports import ui_package
    from tools.eol_guard import write_text_keep_eol as write
    from tools.verify_zero_user_layout import desktop, wait

    tm, folder = yield from desktop(root, NAME)
    chat = tm.get_current_window()
    box, source, backend = chat.input_area, chat._bottom_input_container, chat.backend
    parent = source.parentWidget()
    box.insertPlainText("atomic layout draft")
    session_id = backend.selected_session_id
    caps = CapabilityRegistry.get_instance()
    registry = UIPluginRegistry.get_instance()
    events = []
    PluginHostService.get_instance().plugin_changed.connect(
        lambda event: events.append(event) if event.get("_plugin_name") == NAME else None
    )

    def probe():
        return tm.findChild(QLineEdit, "atomicProbe")

    def unchanged():
        assert chat.input_area is box and chat.backend is backend and backend.selected_session_id == session_id
        assert box.toPlainText() == "atomic layout draft"

    def edit(text):
        count = len(events)
        write(entry, text)
        yield from wait(lambda: len(events) > count, "未收到真实文件监听通知")
        yield 100

    fault = ENTRY.replace('self.setObjectName("atomicProbe")',
                          'self.setObjectName("atomicProbe")\n        raise ValueError("constructor")')
    entry = root / "incoming/ui/__init__.py"
    write(entry, fault)
    (root / "incoming").rename(folder)
    entry = folder / "ui/__init__.py"
    yield from wait(lambda: events, "首次安装失败未通知")
    assert probe() is None and source.parentWidget() is parent
    unchanged()
    yield from edit(ENTRY)
    yield from wait(probe, "首次错误修复后未加载")
    old = probe()
    assert old.isVisible()
    old.setText("custom layout state")
    old.setCursorPosition(4)
    old.setFocus()
    scope = caps.scope_for(NAME, "ui")
    module_name, modules = ui_package(NAME)
    previous_module = modules[module_name]

    def mounts():
        return [item for item in registry.get_layout_mounts() if item["plugin_name"] == NAME]

    saved_mounts = mounts()
    assert len(saved_mounts) == 1 and saved_mounts[0]["places"]
    studio = registry.get_ui_module("desktop_customization").suspend.__self__
    try:
        studio.stage(None, None, [])
    except PermissionError:
        pass
    else:
        raise AssertionError("未经内部试载入口调用 stage")
    nested = []

    class Reentry(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.DynamicPropertyChange and bytes(event.propertyName()) == b"qaAtomicReenter":
                nested.append(registry.reload_plugin(NAME, folder))
            return False

    observer = Reentry(app)
    app.installEventFilter(observer)
    faults = (
        fault,
        "def register_ui(",
        ENTRY + '\n    raise RuntimeError("register")',
        ENTRY + '\n    registry.register_ui_module("forbidden", lambda: None)',
        ENTRY.replace("health=lambda: True", "health=lambda: False"),
        fault.replace('ValueError("constructor")', 'SystemExit("constructor exit")'),
        ENTRY.replace("health=lambda: True", 'health=lambda: QApplication.instance().setProperty("qaAtomicReenter", True)'),
    )
    for broken in faults:
        yield from edit(broken)
        assert probe() is old and old.isVisible() and not sip.isdeleted(old)
        assert old.text() == "custom layout state" and old.cursorPosition() == 4
        assert caps.scope_for(NAME, "ui") is scope and not scope.closed and len(studio.layers) == 1
        assert ui_package(NAME)[1][module_name] is previous_module
        assert mounts() == saved_mounts
        old.setText("old callback proof")
        assert old.property("callbackVersion") == "candidate-version"
        old.setText("custom layout state")
        old.setCursorPosition(4)
        unchanged()
    app.removeEventFilter(observer)
    assert nested == [False]

    yield from edit(ENTRY.replace("candidate-version", "replacement-version"))
    yield from wait(lambda: (p := probe()) is not None and p.text() == "replacement-version", "候选修复失败")
    assert sip.isdeleted(old) and scope.closed and len(studio.layers) == 1
    assert ui_package(NAME)[1][module_name] is not previous_module
    assert len(mounts()) == 1 and mounts()[0]["mount_id"] != saved_mounts[0]["mount_id"]
    fresh = probe()
    fresh.setText("new callback proof")
    assert fresh.property("callbackVersion") == "replacement-version"
    unchanged()
    # 用户先退出覆盖层再写新版本；过期租约不得导致永久无法试载。
    studio.layers[0].on_exit()
    assert not studio.layers and not mounts()
    yield from edit(ENTRY.replace("candidate-version", "reopened-version"))
    yield from wait(lambda: (p := probe()) is not None and p.text() == "reopened-version", "退出后无法重新挂载")
    current = probe()
    manifest = folder / ".drifox-plugin/plugin.json"
    original = json.loads(manifest.read_bytes())
    write(manifest, json.dumps(dict(original, capabilities=[])))
    yield from wait(lambda: sip.isdeleted(current) and not studio.layers, "撤权后仍保留布局")
    assert not mounts()
    unchanged()
    yield from edit(ENTRY.replace("candidate-version", "revoked-version"))
    assert not studio.layers and probe() is None
    write(manifest, json.dumps(original))
    yield from wait(lambda: (p := probe()) is not None and p.text() == "revoked-version", "重新授权未加载新方案")
    current = probe()
    folder.rename(root / "removed")
    yield from wait(lambda: sip.isdeleted(current) and not studio.layers, "卸载未归还控件")
    assert source.parentWidget() is parent and source.isVisible() and not mounts()
    unchanged()
    write(root / "result.json", json.dumps(dict(faults=len(faults), instance=True, scope=True, module=True, state=True, restored=True, reentry=True, revoke=True, mount_ledger=True)))
