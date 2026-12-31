"""在临时桌面副本触发隔离失败、字段迁移、局部重建和提交前回滚。"""

import json
import shutil
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def prepare(project, root):
    from tools.eol_guard import write_text_keep_eol as write

    # 发布钩子须随启动版声明，在线新增特殊名称会在替换定义时被拒绝。
    target = root / "plugins/qt_frontend/widgets/context_usage_ring.py"
    write(target, target.read_text(encoding="utf-8") + "\n\ndef __drifox_health__():\n    return True\n")
    shutil.copy2(Path(__file__), root / "tools/verify_zero_scenario.py")
    yield


def install_backend_probe():
    """只在临时验收副本装配，正式应用不对外提供绕过审批的工具执行入口。"""
    from concurrent.futures import ThreadPoolExecutor

    from drifox_zero.process_pool import ProcessPool as Server
    from plugins.backend_host.dependencies import dispatch

    original = Server.receive

    def receive(self, op, **data):
        if op == "verify_context_components":
            from plugins.extension_host.managers.plugin_manager import PluginManager

            snapshot = PluginManager.get_instance().runtime_snapshot("system-context")
            assert snapshot is not None, "上下文插件没有运行快照"
            return snapshot["components"]
        if op == "verify_history_state":
            from pathlib import Path

            from drifox_zero.loaders.live_source import _retry, _sources
            from plugins.extension_host.managers.plugin_manager import PluginManager

            name = "storage_backend"
            path = Path.cwd() / "plugins" / name
            status = PluginManager.get_instance().runtime_snapshot(name) or {}
            return {
                "tracked": path / "utils/history_manager.py" in _sources,
                "retry": path in _retry,
                "manifest_issue": bool(status.get("issues", {}).get("manifest")),
                "batch": id(self.registry._service_batches.get((name, "runtime"))),
                "grants": sorted(self.registry.resolve_declared(name, runtime=True) or ()),
            }
        if op == "verify_subagent":
            from pathlib import Path

            current = self.registry._service_scopes["system-subagent"]
            if not hasattr(self, "initial_scope"):
                self.initial_scope = current
            source = Path.cwd() / "plugins/system-subagent/services/__init__.py"
            return {"generation": id(current), "closed": self.initial_scope.closed,
                    "revision": current._service_sources[source].hex()}
        if op == "verify_bridge":
            import sys
            from drifox_zero.loaders.live_source import reload_status

            live = sys.modules["plugins.runtime_bridge.connection"]
            if not hasattr(live, "VERSION_PROOF"):
                live.VERSION_PROOF = set()
            return dict(version=reload_status("runtime_bridge").get("generation", 0), proof=list(live.VERSION_PROOF))
        if op == "verify_studio_grants":
            from plugins.tool_backend.execution.workspace import executor_for

            executor = executor_for(data["scope"])
            assert executor is not None
            pool = self.registry.build_pool(surface="tool", host=executor, plugin="system-diagnostics")
            try:
                pool["service.qt_frontend:studio_edit"]
            except PermissionError:
                return True
            return False
        if op != "verify_tool":
            return original(self, op, **data)
        from plugins.tool_backend.execution.workspace import executor_for
        from plugins.tool_backend.toolkit.registry import ToolRegistry

        name = data["name"]
        executor = executor_for(data["scope"])
        entry = ToolRegistry.get_instance().get(name)
        assert executor is not None and entry is not None, name
        owner = "plugin:desktop-studio" if name == "qt_design" else "plugin:system-diagnostics"
        assert entry.source == owner and entry.danger == "dangerous"
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(executor.bind(name, context={"session_id": data["session"], "is_subagent_call": data.get("subagent", False)}), data["params"])
            future.add_done_callback(lambda _: dispatch.post(lambda: None))
            dispatch.wait_for(future.done)
            return future.result().to_dict()

    Server.receive = receive


def invoke_tool(chat, name, args, *, session=None, subagent=False):
    """经实际后端执行器、工具能力池和反向连接回到 Qt 线程。"""
    from concurrent.futures import ThreadPoolExecutor
    from drifox_zero.sdk import ToolResult

    from drifox_zero.capabilities.registry import CapabilityRegistry
    desktop = CapabilityRegistry.get_instance().process_pool
    sid = chat.backend.selected_session_id if session is None else session
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            desktop.channel.call, "verify_tool", scope=chat.backend.tool_resources.scope_id, name=name, params=args,
            session=sid, subagent=subagent,
        )
        while not future.done():
            yield 20
        result = future.result()
        assert isinstance(result, dict), "后端没有返回工具结果"
        return ToolResult(**result)


def drive(app, root):
    from PyQt5 import sip

    from drifox_zero.loaders.live_source import _retry, _sources, reload_status
    from plugins.extension_host.host import PluginHostService
    from plugins.qt_frontend.loaders import isolated_ui
    from tools.eol_guard import write_text_keep_eol as write

    directory = root / "plugins/qt_frontend"
    target = directory / "widgets/context_usage_ring.py"
    fault = directory / "loaders/isolated_ui.py"
    source, loader = (path.read_text(encoding="utf-8") for path in (target, fault))
    assert Path(isolated_ui.__file__).resolve() == fault

    def wait(step, ready):
        for _ in range(160):
            if ready():
                return
            yield 50
        raise AssertionError((step, reload_status("qt_frontend"), _retry.get(directory)))

    while True:
        chat = next((w for w in app.allWidgets() if type(w).__name__ == "OpenAIChatToolWindow" and w.isVisible()), None)
        host = PluginHostService.get_instance()
        if (
            chat
            and getattr(chat, "context_usage_ring", None)
            and getattr(chat, "backend", None)
            and target in _sources
            and fault in _sources
            and host._plugin_watcher_started
            and not host._watcher_suppressed()
        ):
            break
        yield 100
    yield 350
    box, backend = chat.input_area, chat.backend
    session = backend.selected_session_id
    draft = "热更新期间保留的草稿"
    box.insertPlainText(draft)
    model, neighbor, old = chat.current_model_btn, chat.coding_plan_ring, chat.context_usage_ring
    timer, clicks = old._wave_timer, old.receivers(old.clicked)
    row = old.parentWidget().layout()
    index, count = row.indexOf(old), row.count()
    assert index >= 0 and clicks > 0

    def verify_ring(ring, interval):
        assert chat.context_usage_ring is ring and not sip.isdeleted(ring)
        assert row.count() == count and row.indexOf(ring) == index
        assert ring._wave_timer.interval() == interval and ring._wave_timer.parent() is ring
        assert ring.receivers(ring.clicked) == clicks
        assert chat.current_model_btn is model and chat.coding_plan_ring is neighbor
        assert chat.input_area is box and box.toPlainText() == draft
        assert chat.backend is backend and backend.selected_session_id == session

    def warning_text():
        return [
            (w.titleLabel.text(), w.contentLabel.text())
            for w in app.allWidgets()
            if w.isVisible() and w.property("reloadPlugin") == "qt_frontend"
        ]

    def marker(ring):
        image = ring.grab().toImage()
        return image.pixelColor(image.width() // 2, image.height() // 2).name()

    initial = marker(old)
    assert initial != "#cb2460"
    broken = loader.replace("class _Views:", "class _Views(dict):", 1)
    assert broken != loader
    write(fault, broken)
    yield from wait("隔离模块拒绝更新", lambda: fault in _retry.get(directory, ()))
    assert isolated_ui._Views.__bases__ == (object,)

    migrated = source.replace("self._percent = 0\n", "self._percent = 0\n        self._reload_probe = 17\n", 1)
    migrated = migrated.replace(
        "def paintEvent(self, a0):",
        """def paintEvent(self, a0):
        if self._reload_probe == 17:
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor("#cb2460"))
            painter.end()
            return""",
        1,
    )
    write(target, migrated)
    yield from wait("圆环迁移", lambda: getattr(chat.context_usage_ring, "_reload_probe", 0) == 17)
    verify_ring(old, 50)
    assert old._wave_timer is timer and marker(old) == "#cb2460"
    partial = reload_status("qt_frontend")
    assert partial["state"] == "partial" and partial["pending"] == ["loaders/isolated_ui.py"]
    assert partial["applied"] == ["widgets/context_usage_ring.py"]
    yield from wait(
        "独立更新提示",
        lambda: any("部分更新已生效" in title and "isolated_ui.py" in text for title, text in warning_text()),
    )

    import base64

    from PyQt5.QtGui import QImage

    result = yield from invoke_tool(chat, "qt_preview", {"target": "context_usage_ring"})
    assert result.success, result.error
    preview = QImage.fromData(base64.b64decode(result.image_data["data"]), "PNG")
    assert preview.pixelColor(0, 0).name() == "#cb2460"
    revision = result.data["revision"]
    assert revision["state"] == "current" and revision["disk_sha256"] == revision["published_sha256"]
    assert result.data["reload"]["pending"] == ["loaders/isolated_ui.py"]
    assert draft not in result.content
    forbidden = yield from invoke_tool(chat, "qt_preview", {"target": "input_area"})
    assert not forbidden.success and not forbidden.image_data
    foreign = yield from invoke_tool(chat, "qt_preview", {"target": "context_usage_ring"}, session="other")
    assert not foreign.success and not foreign.image_data

    rebuilt = migrated.replace("_wave_timer.setInterval(50)", "_wave_timer.setInterval(63)", 1)
    write(target, rebuilt)
    yield from wait("圆环重建", lambda: chat.context_usage_ring is not old and sip.isdeleted(old))
    current = chat.context_usage_ring
    verify_ring(current, 63)
    assert sip.isdeleted(timer) and marker(current) == "#cb2460"

    rejected = rebuilt.replace("setInterval(63)", "setInterval(78)", 1)
    write(
        target,
        rejected.replace("def __drifox_health__():\n    return True", "def __drifox_health__():\n    return False"),
    )
    yield from wait("提交前的健康检查拒绝候选", lambda: target in _retry.get(directory, ()))
    failure = reload_status("qt_frontend")
    assert failure["stage"] == "health" and failure["views"], failure
    retained = yield from invoke_tool(chat, "qt_preview", {"target": "context_usage_ring", "image": False})
    assert retained.success and not retained.image_data, retained.error
    revision = retained.data["revision"]
    assert revision["state"] == "pending" and revision["disk_sha256"] != revision["published_sha256"]
    verify_ring(current, 63)
    assert marker(current) == "#cb2460"

    write(target, source)
    yield from wait("圆环恢复", lambda: chat.context_usage_ring is not current and sip.isdeleted(current))
    restored = chat.context_usage_ring
    verify_ring(restored, 50)
    assert marker(restored) != "#cb2460" and not hasattr(restored, "_reload_probe")
    assert _retry[directory] == {fault}
    write(fault, loader)
    yield from wait("修复隔离模块", lambda: directory not in _retry)
    yield from wait("故障提示清除", lambda: not warning_text())
    verify_ring(restored, 50)
    box.undo()
    assert not box.toPlainText()
    box.redo()
    verify_ring(restored, 50)
    # 保存真实控件源码。显示数据和服务广播均保留，旧实例及子对象在提交后回收。
    plan, balance, effort = chat.coding_plan_ring, chat.balance_display, chat.effort_btn
    plan.set_usage(weekly={"percent": 64, "reset_sec": 7200})
    balance._current_config_id = "live-test"
    balance.show_balance_result("test", "live-test", {"balance": 5.2, "currency": "¥", "provider": "test"})
    effort.set_level("high", ["low", "high"])
    expected = [w.export_live_state() for w in (plan, balance, effort)]
    receivers = effort.receivers(effort.clicked)
    for name, old_text, new_text in (
        ("coding_plan_ring", 'setAccessibleName("套餐用量")', 'setAccessibleName("编码用量")'),
        ("balance_display", "layout.setSpacing(4)", "layout.setSpacing(7)"),
        ("composer_buttons", 'setObjectName("effortCycleBtn")', 'setObjectName("effortNext")'),
    ):
        path = directory / "widgets" / f"{name}.py"
        original = path.read_text(encoding="utf-8")
        assert old_text in original
        write(path, original.replace(old_text, new_text, 1))
    yield from wait("三个独立控件更新", lambda: all(sip.isdeleted(w) for w in (plan, balance, effort)))
    updated = (chat.coding_plan_ring, chat.balance_display, chat.effort_btn)
    assert [w.export_live_state() for w in updated] == expected
    assert updated[0].accessibleName() == "编码用量" and updated[1].layout().spacing() == 7
    assert updated[2].objectName() == "effortNext" and updated[2].receivers(updated[2].clicked) == receivers
    assert chat._settings_effort_label is updated[2].label
    assert not balance._singleton_connections and len(updated[1]._singleton_connections) == 1
    assert chat.context_usage_ring is restored and box.toPlainText() == draft and chat.backend is backend
    # 保存前没有这个类、按钮、字段，未调用任何登记 API。
    toolbar = directory / "widgets/modules/bottom_toolbar_module.py"
    original = toolbar.read_text(encoding="utf-8")
    new = original.replace(
        "class BottomToolbarModule(",
        """from PyQt5.QtWidgets import QPushButton


class QuickProbe(QPushButton):
    def __init__(self):
        super().__init__("试验")
        self.setStyleSheet("QPushButton { color: #155e63; background: #e6f8f6; border: 1px solid #a4dcd6; border-radius: 6px; padding: 3px; }")
        self.clicked.connect(self.mark)

    def mark(self):
        self.setText("生效")


class BottomToolbarModule(""",
    ).replace(
        "        capsule_layout.addWidget(host.attachment_btn)",
        """        host.probe_button = QuickProbe()
        host.probe_button.setObjectName("hotProbe")
        host.probe_button.setFixedWidth(48)
        capsule_layout.addWidget(host.probe_button)
        capsule_layout.addWidget(host.attachment_btn)""",
    )
    capsule = chat._toolbar_capsule.layout()
    index, count = capsule.indexOf(chat.attachment_btn), capsule.count()
    assert not hasattr(chat, "probe_button")
    chat._bottom_toolbar_strip.grab().save(str(root / "stage-toolbar-before.png"))
    write(toolbar, new)
    yield from wait("自动挂载新按钮", lambda: hasattr(chat, "probe_button"))
    probe = chat.probe_button
    assert probe.isVisible() and probe.text() == "试验" and probe.width() == 48
    assert capsule.indexOf(probe) == index and capsule.count() == count + 1
    assert not probe.grab().isNull()
    live = yield from invoke_tool(chat, "qt_preview", {"target": "frontend"})
    identifier = next(key for key in live.data["targets"] if key.endswith("host.probe_button"))
    added = yield from invoke_tool(chat, "qt_preview", {"target": identifier})
    assert added.success and added.image_data and added.data["type"] == "QuickProbe", added.error
    chat._bottom_toolbar_strip.grab().save(str(root / "stage-toolbar-added.png"))
    probe.click()
    assert probe.text() == "生效"
    previous_x = probe.x()
    move_to = 0 if index else count
    write(
        toolbar,
        new.replace(
            "capsule_layout.addWidget(host.probe_button)", f"capsule_layout.insertWidget({move_to}, host.probe_button)"
        ),
    )
    yield from wait("调整按钮位置", lambda: capsule.indexOf(probe) == move_to and probe.x() != previous_x)
    assert chat.probe_button is probe and probe.text() == "生效"
    positions = [previous_x, probe.x()]
    chat._bottom_toolbar_strip.grab().save(str(root / "stage-toolbar-moved.png"))
    assert capsule.indexOf(probe) == move_to != index and capsule.count() == count + 1
    write(toolbar, original)
    yield from wait("撤回新增按钮", lambda: not hasattr(chat, "probe_button") and sip.isdeleted(probe))
    assert capsule.count() == count and capsule.indexOf(chat.attachment_btn) == index
    chat._bottom_toolbar_strip.grab().save(str(root / "stage-toolbar-restored.png"))
    removed = yield from invoke_tool(chat, "qt_preview", {"target": identifier})
    assert not removed.success and not removed.image_data
    assert box.toPlainText() == draft and chat.input_area is box and chat.backend is backend
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
    from plugins.qt_frontend import live_frontend

    tm = TabManagerWindow.get_instance()
    assert tm is not None
    old_tree = (tm._shell_content, tm._tab_panel, tm._chat_frame, tm._content_area, tm._workbench_frame)
    old_ring = chat.context_usage_ring
    info = yield from invoke_tool(chat, "qt_preview", {"target": "frontend"})
    assert info.success and info.image_data is None, info.error
    request = dict(
        target="frontend",
        generation=info.data["revision"]["generation"],
        frontend_generation=info.data["frontend_generation"],
    )
    from PyQt5.QtWidgets import QWidget

    # 已挂载工作区页和活动接收器不属于旧外框，连续换代不能销毁或重复连接它们。
    workspace = QWidget()
    tm._content_area.addWidget(workspace)
    workbench = tm.workbench_panel
    counts = (tm.receivers(tm.activeTabChanged), tm.receivers(tm.teamMembershipChanged))
    validate = live_frontend._Handoff.validate

    def reject(self, tm):
        validate(self, tm)
        raise ValueError("late rejection")

    live_frontend._Handoff.validate = reject
    try:
        rejected_tree = yield from invoke_tool(chat, "qt_rebuild", request)
    finally:
        live_frontend._Handoff.validate = validate
    assert not rejected_tree.success and "late rejection" in rejected_tree.error, rejected_tree.error
    assert old_tree == (tm._shell_content, tm._tab_panel, tm._chat_frame, tm._content_area, tm._workbench_frame)
    assert tm.get_current_window() is chat and chat.context_usage_ring is old_ring and box.isVisible()
    for _ in range(2):
        result = yield from invoke_tool(chat, "qt_rebuild", request)
        assert result.success, result.error
        assert result.data["widgets"] >= 4
        assert tm.get_current_window() is chat and box.isVisible() and box.toPlainText() == draft
        assert chat.input_area is box and chat.backend is backend and chat.backend.selected_session_id == session
        assert chat.context_usage_ring is not old_ring
        assert tm._content_area.currentWidget() is chat and not tm.grab().isNull()
        assert tm._activity_strip is not None and tm._activity_strip._panel is tm._tab_panel
        assert tm._content_area.indexOf(workspace) > 0 and not sip.isdeleted(workspace)
        assert workbench is tm.workbench_panel and tm._workbench_frame.isAncestorOf(workbench)
        assert counts == (tm.receivers(tm.activeTabChanged), tm.receivers(tm.teamMembershipChanged))
        stale = yield from invoke_tool(chat, "qt_rebuild", request)
        assert not stale.success and "版本" in stale.error
        request["frontend_generation"] = result.data["frontend_generation"]
        yield from wait("旧视图回收", lambda: all(sip.isdeleted(w) for w in (*old_tree, old_ring)))
        old_tree = (tm._shell_content, tm._tab_panel, tm._chat_frame, tm._content_area, tm._workbench_frame)
        old_ring = chat.context_usage_ring
    partial_request = dict(request, target="context_usage_ring")
    single = yield from invoke_tool(chat, "qt_rebuild", partial_request)
    assert single.success and single.data["widgets"] == 1, single.error
    assert tm._shell_content is old_tree[0] and chat.context_usage_ring is not old_ring
    assert tm.get_current_window() is chat and chat.backend is backend and chat.input_area is box
    box.undo()
    assert box.toPlainText() == ""
    box.redo()
    assert box.toPlainText() == draft
    write(
        root / "result.json",
        json.dumps(
            {
                "partial": partial,
                "rollback": failure["stage"],
                "tree": result.data,
                "added": added.data["type"],
                "button_x": positions,
                "recovered": reload_status("qt_frontend")["state"],
            }
        ),
    )
