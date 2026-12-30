"""只在隔离副本的数据目录热装用户插件，覆盖授权、原生控件接管和卸载。"""

import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path

NAME = "layout-probe"

ENTRY = """from drifox_zero.sdk import pool_for
from PyQt5.QtWidgets import QPushButton

CAP = "service.desktop-studio:layout"

class Probe(QPushButton):
    def __init__(self, parent, options):
        super().__init__("first", parent)
        self.setObjectName("userProbe")
        self.clicked.connect(lambda: self.setText("clicked"))

def mount(ready):
    layout = ready[CAP]
    assert any(n["movable"] for n in layout("targets", "bottomContainer")["nodes"])
    return layout("mount", [
        dict(op="add", id="work", target="desktop", kind="column", place="cover"),
        dict(op="add", id="native", target="work", kind="probe", stretch=1),
        dict(op="move", id="#bottomContainer", target="work"),
    ], widgets={"probe": Probe})

def register_ui(registry):
    pool_for(surface="ui").inject(CAP, mount)
"""


@contextmanager
def prepare(project, root):
    from tools.eol_guard import write_text_keep_eol as write

    folder = root / "incoming"
    (folder / ".drifox-plugin").mkdir(parents=True)
    (folder / "ui").mkdir()
    manifest = dict(
        name=NAME,
        type="user",
        version="1.0.0",
        api_version=2,
        components={"ui": True},
        capabilities=["service.desktop-studio:layout"],
    )
    write(folder / ".drifox-plugin/plugin.json", json.dumps(manifest))
    write(folder / "ui/__init__.py", ENTRY)
    # 启动时的另一份用户插件不声明布局服务，服务上线后也不能借工坊的权限查询。
    reader = root / "data/plugins/layout-reader"
    (reader / ".drifox-plugin").mkdir(parents=True)
    (reader / "ui").mkdir()
    write(reader / ".drifox-plugin/plugin.json", json.dumps(dict(manifest, name="layout-reader", capabilities=["ui.slots", "task.background"])))
    write(
        reader / "ui/__init__.py",
        """from drifox_zero.sdk import pool_for

def register_ui(registry):
    pool = pool_for(surface="ui")
    def check():
        cap = "service.desktop-studio:layout"
        return cap not in pool and not hasattr(registry, "get_service")
    registry["ui.slots"]("register", slot="module", entry_id="probe_permission", factory=check)
    registry["ui.slots"]("register", slot="module", entry_id="probe_job", factory=lambda: pool["task.background"])
""",
    )
    shutil.copy2(Path(__file__), root / "tools/verify_zero_scenario.py")
    shutil.copy2(project / "tools/verify_zero_components.py", root / "tools")
    yield


def wait(check, stage):
    for _ in range(260):
        if check():
            return
        yield 50
    raise AssertionError(stage)


def desktop(root, name):
    from plugins.extension_host.host import PluginHostService
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    yield from wait(lambda: TabManagerWindow.get_instance() is not None, "等待主窗口")
    tm = TabManagerWindow.get_instance()
    assert tm is not None
    host = PluginHostService.get_instance()
    yield from wait(
        lambda: (
            tm.isVisible()
            and (view := tm.get_current_window()) is not None
            and view.isVisible()
            and host._plugin_watcher_started
            and not host._watcher_suppressed()
        ),
        "等待用户目录监听",
    )
    yield 450
    folder = root / "data/plugins" / name
    folder.parent.mkdir(exist_ok=True)
    assert not (root / "plugins" / name).exists()
    return tm, folder


def drive(app, root):
    from PyQt5 import sip
    from PyQt5.QtCore import QEvent, QPointF, Qt
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QPushButton
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from tools.eol_guard import write_text_keep_eol as write
    from tools.verify_zero_components import invoke_tool

    pid = os.getpid()
    tm, folder = yield from desktop(root, NAME)
    chat = tm.get_current_window()
    assert chat is not None
    box, source, backend = chat.input_area, chat._bottom_input_container, chat.backend
    parent = source.parentWidget()
    draft = "用户插件安装前的草稿"
    box.insertPlainText(draft)
    manager = PluginManager.get_instance()

    def probe():
        return tm.findChild(QPushButton, "userProbe")

    # 另一个插件的任务必须跨过挂载、重载、失败、卸载与自动撤回。
    import threading

    registry = UIPluginRegistry.get_instance()
    done = []
    started = threading.Event()
    release = threading.Event()

    def work(handle):
        started.set()
        return release.wait(50) and not handle.cancelled()

    registry.get_ui_module("probe_job")(work, name="layout-independent-task", on_done=done.append)
    yield from wait(started.is_set, "后台任务未启动")
    assert not probe() and source.parentWidget() is parent
    (root / "incoming").rename(folder)
    yield from wait(probe, "用户目录未接管")
    info = manager.get_plugin(NAME)
    assert info and info.plugin_type == "user" and info.path.resolve() == folder
    first = probe()
    assert first and first.text() == "first"
    yield 140
    assert tm.childAt(first.mapTo(tm, first.rect().center())) is first
    # 缩放会使桌面重新抬起原生标题栏，整窗接管期间顶部仍应命中用户界面。
    layer = first.parentWidget()
    original_size = tm.size()
    for width, height in ((1080, 755), (original_size.width(), original_size.height())):
        tm.resize(width, height)
        yield 240
        assert layer and layer.size() == tm.size()
        for x in (86, tm.width() - 24):
            target = tm.childAt(x, 18)
            assert target is layer or (target and layer.isAncestorOf(target)), type(target).__name__
    left = Qt.MouseButton.LeftButton
    point = QPointF(first.rect().center())
    for event, buttons in (
        (QEvent.Type.MouseButtonPress, left),
        (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton),
    ):
        app.sendEvent(first, QMouseEvent(event, point, left, buttons, Qt.KeyboardModifier.NoModifier))
    assert first.text() == "clicked" and first.parentWidget() is source.parentWidget() is not parent
    reg = UIPluginRegistry.get_instance()
    assert reg.get_ui_module("probe_permission") is True
    assert "studio" not in reg.get_ui_commands()
    customization = reg.get_ui_module("desktop_customization")
    assert customization is not None
    studio = customization.suspend.__self__
    assert not studio.ensure().plan() and len(studio.layers) == 1
    try:
        studio.mount([dict(op="add", target="desktop", kind="column", id="cover", place="cover")])
    except ValueError:
        pass
    else:
        raise AssertionError("两份整窗方案会占用同一个恢复快捷键")
    assert probe() is first and first.isVisible()
    preview = yield from invoke_tool(chat, "qt_preview", {"target": "frontend"})
    assert preview.success, preview.error
    result = yield from invoke_tool(
        chat,
        "qt_rebuild",
        dict(
            target="frontend",
            generation=preview.data["revision"]["generation"],
            frontend_generation=preview.data["frontend_generation"],
        ),
    )
    assert result.success, result.error
    yield 200
    assert sip.isdeleted(first)
    old = probe()
    assert old and old.parentWidget() is source.parentWidget() is not parent
    entry = folder / "ui/__init__.py"
    write(entry, ENTRY + "\nif broken syntax\n")
    yield 1600
    assert probe() is old and old.isVisible()
    # 语法合法、register_ui 正常返回，却在延迟依赖激活的 QWidget 构造阶段失败。
    broken = ENTRY.replace('"first"', '"bad"').replace(
        '        self.setObjectName("userProbe")',
        '        self.setObjectName("userProbe")\n        raise ValueError("布局构造失败")',
    )
    write(entry, broken)
    yield from wait(
        lambda: sip.isdeleted(old) and (p := probe()) is not None and p.text() == "first" and p.isVisible(),
        "构造失败后未恢复旧用户布局",
    )
    restored = probe()
    assert restored is not None and restored.parentWidget() is source.parentWidget() is not parent
    assert len(studio.layers) == 1 and box.toPlainText() == draft
    write(entry, ENTRY.replace('"first"', '"second"'))
    yield from wait(lambda: (p := probe()) and p.text() == "second", "修正后未热替换")
    latest = probe()
    yield 200
    assert latest and sip.isdeleted(restored) and len(studio.layers) == 1
    folder.rename(root / "withdrawn")
    yield from wait(lambda: sip.isdeleted(latest) and manager.get_plugin(NAME) is None, "用户插件未卸载")
    assert not studio.layers and source.parentWidget() is parent and source.isVisible()
    # 不能在用户回调栈内销毁正在绘制的控件。故障只撤回自己的覆盖层。
    recovery = [dict(op="add", target="desktop", kind="column", id="rescue", place="cover")]
    healthy = [True]
    stop = studio.mount(recovery, health=lambda: healthy[0])
    yield 620
    assert len(studio.layers) == 1
    healthy[0] = False
    yield from wait(lambda: not studio.layers, "失效覆盖层未撤回")
    assert studio.health()["last_failure"] == "健康检查未通过"
    stop()
    stop = studio.mount(recovery)
    ghost = studio.layers[0].owned["rescue"]
    studio.fault(ghost, "LateError")
    stop()
    studio.mount(recovery)
    yield 60
    assert len(studio.layers) == 1
    from plugins.qt_frontend.desktop import _pyqt_exception_hook

    class ViewError(Exception):
        pass

    class BrokenButton(QPushButton):
        def fail(self):
            raise ViewError("layout callback probe")

    button = BrokenButton(studio.layers[0].owned["rescue"])
    try:
        button.fail()
    except ViewError as exc:
        _pyqt_exception_hook(type(exc), exc, exc.__traceback__)
    assert len(studio.layers) == 1
    yield from wait(lambda: not studio.layers, "异常回调未还原界面")
    assert studio.health()["last_failure"] == "ViewError"
    assert chat is tm.get_current_window() and box is chat.input_area and chat.backend is backend
    assert box.toPlainText() == draft and pid == os.getpid()
    assert not done
    release.set()
    yield from wait(lambda: done == [True], "其他插件的后台任务受到影响")
    write(root / "result.json", json.dumps(dict(pid=pid, user=True, click=True, rollback=True, constructor_rollback=True, restored=True, background=True)))
