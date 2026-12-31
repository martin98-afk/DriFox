"""旧窗口先启动，完整插件后到。使用主窗口真实命中区域和原生 Qt 事件验收。"""

import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def prepare(project, root):
    (root / "plugins/desktop-studio").rename(root / "incoming")
    shutil.copy2(Path(__file__), root / "tools/verify_zero_scenario.py")
    shutil.copy2(project / "tools/verify_zero_components.py", root / "tools")
    yield


def drive(app, root):
    from plugins.extension_host.host import PluginHostService
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from tools.eol_guard import write_text_keep_eol as write

    def wait(check, stage):
        for _ in range(240):
            if check():
                return
            yield 50
        raise AssertionError(stage)

    yield from wait(lambda: TabManagerWindow.get_instance() is not None, "等待主窗口")
    tm = TabManagerWindow.get_instance()
    assert tm is not None
    reg = UIPluginRegistry.get_instance()
    host = PluginHostService.get_instance()
    yield from wait(
        lambda: (
            tm.isVisible()
            and (view := tm.get_current_window()) is not None
            and view.isVisible()
            and host._plugin_watcher_started
            and not host._watcher_suppressed()
        ),
        "未进入监听状态",
    )
    yield 450
    pid = os.getpid()
    chat = tm.get_current_window()
    assert chat is not None
    box = chat.input_area
    backend = chat.backend
    box.insertPlainText("改造前已经存在的草稿")
    assert reg.get_ui_module("desktop_customization") is None
    original = tm._shell_content
    tm.grab().save(str(root / "stage-original.png"))
    (root / "incoming").rename(root / "plugins/desktop-studio")
    yield from wait(lambda: reg.get_ui_module("desktop_customization") is not None, "未加载工坊")
    assert "studio" not in reg.get_ui_commands()
    customization = reg.get_ui_module("desktop_customization")
    assert customization is not None
    studio = customization.suspend.__self__
    assert studio is not None
    scene = studio.ensure()
    assert scene.desktop is tm
    assert not scene.owned and tm._shell_content is original
    from tools.verify_zero_components import invoke_tool

    inspection = yield from invoke_tool(chat, "qt_design", dict(action="inspect", query="toolTransparentBg"))
    assert inspection.success, inspection.error
    result = inspection.data
    assert "label" in result["kinds"] and "草稿" not in str(result)
    assert any(node["id"] == "#toolTransparentBg" and node["box"] for node in result["nodes"]), result
    denied = yield from invoke_tool(chat, "qt_design", dict(action="inspect"), session="wrong")
    assert not denied.success and "当前会话" in denied.error, denied.error
    child = yield from invoke_tool(chat, "qt_design", dict(action="inspect"), subagent=True)
    assert not child.success and "权限" in child.error, child.error
    from concurrent.futures import ThreadPoolExecutor
    from drifox_zero.capabilities.registry import CapabilityRegistry

    desktop = CapabilityRegistry.get_instance().process_pool
    with ThreadPoolExecutor(max_workers=1) as pool:
        grants = pool.submit(desktop.channel.call, "verify_studio_grants", scope=backend.tool_resources.scope_id)
        while not grants.done():
            yield 20
        assert grants.result(), "其它工具插件未声明工坊操作，不能获得此能力"
    change = [
        dict(
            op="add",
            id="rail",
            kind="row",
            target="#chatFrame",
            index=0,
            style={"height": 38, "background": "#145b62", "radius": 10},
        ),
        dict(
            op="add",
            id="title",
            kind="label",
            target="rail",
            options={"text": "   我的工作室"},
            style={"color": "#ffffff", "font": 16},
        ),
        dict(
            op="add", id="badge", kind="label", target="desktop", place="float", x=24, y=260, options={"text": "预览"}
        ),
    ]
    edited = yield from invoke_tool(chat, "qt_design", dict(action="apply", revision=result["revision"], steps=change))
    assert edited.success, edited.error
    yield 150
    assert scene.owned["rail"].isVisible() and scene.owned["badge"].isVisible()
    tm.grab().save(str(root / "stage-custom.png"))
    stale = yield from invoke_tool(chat, "qt_design", dict(action="undo", revision=result["revision"]))
    assert not stale.success and "版本" in stale.error
    invalid = yield from invoke_tool(
        chat,
        "qt_design",
        dict(
            action="apply",
            revision=edited.data["revision"],
            steps=[
                dict(op="style", target="rail", style={"hidden": True}),
                dict(op="add", id="broken", kind="undefined", target="rail"),
            ],
        ),
    )
    assert not invalid.success and scene.owned["rail"].isVisible()
    saved = yield from invoke_tool(chat, "qt_design", dict(action="save", revision=edited.data["revision"]))
    assert saved.success, saved.error
    removed = yield from invoke_tool(chat, "qt_design", dict(action="undo", revision=edited.data["revision"]))
    assert removed.success and not scene.owned, removed.error
    redone = yield from invoke_tool(chat, "qt_design", dict(action="redo", revision=removed.data["revision"]))
    assert redone.success and scene.owned["title"].isVisible(), redone.error
    assert box.toPlainText() == "改造前已经存在的草稿" and backend is chat.backend
    # 保存的方案与当前编辑分离。整窗接管、重建、撤销时重复使用真正的输入框。
    from PyQt5 import sip
    from PyQt5.QtCore import QEvent, Qt, QPointF
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QPushButton

    class NativeControl(QPushButton):
        def __init__(self, parent, options):
            super().__init__("新组件", parent)
            getattr(self, "clicked").connect(lambda: self.setText("已命中"))

    reg.register_ui_module("studio.probe", lambda: NativeControl, plugin_name="studio-acceptance")
    source = chat._bottom_input_container
    parent = source.parentWidget()
    draft = box.toPlainText()
    steps = [
        dict(op="add", target="desktop", kind="column", id="workspace", place="cover", style={"background": "#071326"}),
        dict(op="add", target="workspace", kind="studio.probe", id="canvas", stretch=1),
        dict(op="move", id="#bottomContainer", target="workspace"),
    ]
    takeover = yield from invoke_tool(chat, "qt_design", dict(action="apply", revision=scene.revision, steps=steps))
    assert takeover.success, takeover.error
    yield 150
    canvas = scene.owned["canvas"]
    work = scene.owned["workspace"]
    assert work.size() == tm.size() and work.isAncestorOf(box) and source.parentWidget() is work
    assert chat._bottom_toolbar_strip.parentWidget() is work and box.send_btn.parentWidget() is work
    assert tm.childAt(canvas.mapTo(tm, canvas.rect().center())) is canvas
    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton

    def mouse(event, point, button, buttons):
        app.sendEvent(canvas, QMouseEvent(event, point, button, buttons, Qt.KeyboardModifier.NoModifier))

    tm.grab().save(str(root / "stage-enter.png"))
    mouse(QEvent.Type.MouseButtonPress, QPointF(canvas.rect().center()), left, left)
    mouse(QEvent.Type.MouseMove, QPointF(canvas.width() * 0.7, canvas.height() * 0.56), none, left)
    mouse(QEvent.Type.MouseButtonRelease, QPointF(canvas.width() * 0.7, canvas.height() * 0.56), left, none)
    yield 210
    assert canvas.text() == "已命中"
    tm.grab().save(str(root / "stage-flight.png"))
    assert box.toPlainText() == draft
    edit = box.textCursor()
    edit.beginEditBlock()
    edit.insertText(" · 变形中仍可编辑")
    edit.endEditBlock()
    assert box is chat.input_area and box.toPlainText() != draft
    box.undo()
    assert box.toPlainText() == draft
    bad = yield from invoke_tool(
        chat,
        "qt_design",
        dict(
            action="apply",
            revision=scene.revision,
            steps=[
                dict(op="add", kind="row", id="pending", target="workspace"),
                dict(op="move", id="canvas", target="pending"),
                *[dict(op="add", kind="label", id=f"p{i}", target="pending") for i in range(96)],
                dict(op="add", kind="missing", id="fail", target="pending"),
            ],
        ),
    )
    assert not bad.success and canvas.parentWidget() is work and canvas.isVisible()
    assert "pending" not in scene.owned and len(scene.owned) == 5
    tm.resize(tm.width() + 64, tm.height() + 30)
    yield 80
    assert work.size() == tm.size() and work.isAncestorOf(box)
    info = yield from invoke_tool(chat, "qt_preview", {"target": "frontend"})
    assert info.success, info.error
    rebuilt = yield from invoke_tool(
        chat,
        "qt_rebuild",
        dict(
            target="frontend",
            generation=info.data["revision"]["generation"],
            frontend_generation=info.data["frontend_generation"],
        ),
    )
    assert rebuilt.success, rebuilt.error
    yield 150
    assert scene.owned["workspace"].isAncestorOf(box) and sip.isdeleted(work)
    assert scene.owned["title"].isVisible() and box.toPlainText() == draft
    assert tm._shell_content is not original
    scene.undo()
    assert source.parentWidget() is parent and source.isVisible() and source.isAncestorOf(box)
    assert chat._bottom_toolbar_strip.parentWidget() is parent and box.send_btn.parentWidget() is parent
    scene.undo()
    assert not scene.owned and scene.exit_key is None
    yield 200
    assert tm.get_current_window() is chat and chat.backend is backend and box.toPlainText() == draft
    box.undo()
    assert not box.toPlainText()
    box.redo()
    assert box.toPlainText() == draft
    tm.grab().save(str(root / "stage-restored.png"))
    before_reload = yield from invoke_tool(chat, "qt_design", dict(action="inspect"))
    assert before_reload.success, before_reload.error
    # 只撤销前端发布，后端的工具入口仍存在，不能通过旧 capability 继续编辑。
    assert reg.unload_plugin("desktop-studio")
    assert reg.get_ui_module("desktop_customization") is None
    withdrawn = yield from invoke_tool(chat, "qt_design", dict(action="inspect"))
    assert not withdrawn.success and ("未加载" in withdrawn.error or "权限" in withdrawn.error), withdrawn.error
    # 同一工具、同一执行器和会话重新接到新发布。旧 revision 不能匹配新 Scene。
    assert reg.load_plugin("desktop-studio", root / "plugins/desktop-studio")
    yield from wait(lambda: reg.get_ui_module("desktop_customization") is not None, "未重新加载工坊")
    fresh = yield from invoke_tool(chat, "qt_design", dict(action="inspect"))
    assert fresh.success and before_reload.data["revision"] < fresh.data["revision"] < (1 << 53), fresh.error
    probe_steps = [dict(op="add", id="reload-probe", kind="label", target="desktop", place="float")]
    stale_reload = yield from invoke_tool(chat, "qt_design", dict(action="apply", revision=before_reload.data["revision"], steps=probe_steps))
    assert not stale_reload.success and "版本" in stale_reload.error, stale_reload.error
    authorized = yield from invoke_tool(chat, "qt_design", dict(action="apply", revision=fresh.data["revision"], steps=probe_steps))
    assert authorized.success and "reload-probe" in authorized.data["added"], authorized.error
    removed_reload = yield from invoke_tool(chat, "qt_design", dict(action="undo", revision=authorized.data["revision"]))
    assert removed_reload.success and "reload-probe" not in removed_reload.data["added"], removed_reload.error
    assert reg.unload_plugin("desktop-studio")
    assert chat.input_area is box and chat.backend is backend and box.toPlainText() == draft
    write(
        root / "result.json",
        json.dumps(
            dict(pid=pid, same_process=pid == os.getpid(), native=True, rollback=99, rebuilt=True, design=redone.data,
                 denied_wrong_session=True, denied_child=True, denied_undeclared=True, denied_withdrawn=True,
                 denied_stale_generation=True)
        ),
    )
