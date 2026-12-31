"""在临时分发副本中增删前端服务，使用普通插件验证跨代依赖和撤权。"""

import json
import shutil

from tools.eol_guard import write_text_keep_eol as write

_QUERY = "service.qt_frontend:measure_input"
_DOWNSTREAM = "service.zero-consumer:measure"


def prepare_consumer(project, root):
    # 只改临时分发副本。模拟发布前就已启动、设置页已创建的桌面。
    for key, path in _inspection_files(root).items():
        source = path.read_text(encoding="utf-8")
        write(root / f"original-{key}.txt", source)
        if key == "host":
            source = source.replace('        services.provide("inspect", _inspect)\n', '')
            source = source.split('    elif services.surface == "tool":')[0]
        elif key == "manifest":
            manifest = json.loads(source)
            manifest["capabilities"].remove("service.extension_host:inspect")
            source = json.dumps(manifest)
        elif key == "dependencies":
            source = source.replace('inspect_plugins = link("service.extension_host:inspect")', '')
        else:
            start = source.index('        self._monitor_button = PushButton(')
            end = source.index('        self._status_combo =', start)
            source = source[:start] + '        sidebar_layout.addWidget(self._search)\n' + source[end:]
            source = source.replace('        self._settings_body = QWidget(self)\n        body = QHBoxLayout(self._settings_body)', '        body = QHBoxLayout()')
            source = source.replace('layout.addWidget(self._settings_body, 1)', 'layout.addLayout(body, 1)')
            start = source.index('    def refresh_live(self, *, undo)')
            source = source[:start] + source[source.index('    def _open_monitor', start):]
        write(path, source)
    plugin = root / "data/plugins/zero-consumer"
    (plugin / ".drifox-plugin").mkdir(parents=True)
    (plugin / "services").mkdir()
    manifest = dict(
        name="zero-consumer",
        version="1.0.0",
        api_version=2,
        components=dict(services=True),
        capabilities=[_QUERY, _DOWNSTREAM],
    )
    write(plugin / ".drifox-plugin/plugin.json", json.dumps(manifest))
    shutil.copy2(project / "tests/ui/fixtures/zero_consumer.py", plugin / "services/__init__.py")
    shutil.copy2(project / "tools/verify_zero_services.py", root / "tools/verify_zero_services.py")


def _inspection_files(root):
    frontend = root / "plugins/qt_frontend"
    return {
        "host": root / "plugins/extension_host/services/__init__.py",
        "manifest": frontend / ".drifox-plugin/plugin.json",
        "dependencies": frontend / "dependencies.py",
        "page": frontend / "widgets/cards/settings/plugin_settings_page.py",
    }


def drive_services(root, chat, registry, report):
    from drifox_zero.capabilities.pool import CapabilityDenied
    from drifox_zero.loaders.live_source import _retry

    directory = root / "plugins/qt_frontend"
    target = directory / "services/__init__.py"
    original = target.read_text(encoding="utf-8")
    scope = registry._service_scopes["zero-consumer"]
    viewer = registry.build_pool(host=chat, surface="ui", plugin="zero-viewer", declared={_DOWNSTREAM})
    assert _QUERY not in viewer and _DOWNSTREAM not in viewer

    def version(n):
        point = '    if services.surface == "ui":\n'
        return original.replace(
            point,
            point
            + "        from ..capabilities.ui_core import _resolve_active_host\n"
            + f'        services.register("{_QUERY}", lambda host: lambda: ({n}, _resolve_active_host(host).input_area.height()))\n',
        )

    def wait(fn):
        for _ in range(120):
            if fn():
                assert registry._service_scopes["zero-consumer"] is scope and not scope.closed
                assert _QUERY not in viewer
                return
            yield 50
        raise AssertionError((viewer.status(_DOWNSTREAM), directory in _retry))

    def revoked(previous):
        try:
            previous()
        except CapabilityDenied:
            return
        raise AssertionError("下游服务停用后仍可以使用旧引用")

    def snapshot(key):
        value = viewer[_DOWNSTREAM]()
        assert value[1] == chat.input_area.height()
        results[key] = value
        return value

    # 桌面和工具执行器分属不同进程。使用当前桌面的诊断能力查询本进程的热重载状态。
    from plugins.tool_backend.loaders.plugin_tool_loader import _load_module, _PluginRegistryProxy
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    tools = ToolRegistry()
    module = _load_module("system-diagnostics", root / "plugins/system-diagnostics/tools/plugin_inspect.py", "system")
    assert module is not None
    module.register(_PluginRegistryProxy(tools, "system-diagnostics", root / "plugins"))
    entry = tools.get("plugin_inspect")
    assert entry is not None and entry.source == "plugin:system-diagnostics" and entry.danger == "safe"

    def inspect_consumer(plugin="zero-consumer"):
        result = entry.impl({"capabilities": probe}, action="detail", plugin=plugin)
        assert result.success, result.error
        return result.data

    chat._open_settings_popup()
    settings = chat._settings_popup
    settings._set_active_page("plugins")
    yield 500
    existing = settings.pluginSettingsPage
    assert not hasattr(existing, "_monitor_button")
    existing._search.setText("zero-consumer")
    cid = "service.extension_host:inspect"
    probe = registry.build_pool(host=None, surface="tool", plugin="system-diagnostics")
    assert probe.status(cid) == "unavailable"
    for key, path in _inspection_files(root).items():
        write(path, (root / f"original-{key}.txt").read_text(encoding="utf-8"))
    yield from wait(lambda: cid in probe and hasattr(existing, "_monitor_button"))
    from drifox_zero.loaders.live_source import reload_status

    receipt = reload_status("qt_frontend")
    report["inspection_reload"] = {key: receipt[key] for key in ("views_ms", "elapsed_ms", "prepared")}
    assert existing is settings.pluginSettingsPage and existing._search.text() == "zero-consumer"
    yield 300
    assert existing._monitor_button.isVisible()
    existing._monitor_button.click()
    yield 250
    assert existing._monitor._table.rowCount() > 0, existing._monitor._summary.text()
    existing._monitor.back.emit()
    report["live_inspection"] = True
    initial = inspect_consumer()
    assert initial["waiting"] == 1 and initial["bindings"][0]["missing"] == [_QUERY]
    results = report["consumer"] = {}
    write(target, version(1))
    yield from wait(lambda: _DOWNSTREAM in viewer)
    first = viewer[_DOWNSTREAM]
    assert snapshot("published") == (1, chat.input_area.height(), 1, 0)
    bound = inspect_consumer()
    assert bound["waiting"] == 0
    # 入口试载失败不会撤销已绑定服务。
    write(
        target,
        version(2).replace(
            "        from ..capabilities.ui_core import register", '        raise ValueError("拒绝候选入口")'
        ),
    )
    yield from wait(lambda: directory in _retry)
    assert first() == snapshot("rejected") == (1, chat.input_area.height(), 1, 0)
    rejected = inspect_consumer("qt_frontend")["reload"]
    assert rejected["state"] == "retained" and rejected["stage"] == "services"
    write(target, version(2))
    yield from wait(lambda: directory not in _retry)
    assert snapshot("updated") == (2, chat.input_area.height(), 2, 1)
    recovered = inspect_consumer("qt_frontend")["reload"]
    assert recovered["state"] == "committed" and recovered["services"]
    assert recovered["generation"] > rejected["generation"]
    report["reload_recovery"] = [rejected["state"], recovered["state"]]
    revoked(first)
    second = viewer[_DOWNSTREAM]
    write(target, original)
    yield from wait(lambda: _DOWNSTREAM not in viewer)
    revoked(second)
    # 再次提供后应唤醒同一个等待中的消费者，不能遗留旧的执行分支。
    write(target, version(3))
    yield from wait(lambda: _DOWNSTREAM in viewer)
    assert snapshot("rebound") == (3, chat.input_area.height(), 3, 2)
    write(target, original)
    yield from wait(lambda: _DOWNSTREAM not in viewer)
    assert directory not in _retry
    results["withdrawn"] = True
    withdrawn = inspect_consumer()
    assert withdrawn["waiting"] == 1
    yield 500
    page = settings.pluginSettingsPage
    page._monitor_button.click()
    yield 150
    monitor = page._monitor
    assert monitor.isVisible() and monitor._timer.isActive()
    assert monitor.grab().save(str(root / "stage-plugin-overview.png"))
    monitor._search.setText("zero-consumer")
    monitor._search.returnPressed.emit()
    assert monitor._selected() == "zero-consumer" and _QUERY in monitor._detail.toPlainText()
    assert monitor.grab().save(str(root / "stage-plugin-monitor.png"))
    report["plugin_inspect"] = {
        "waiting": [check["waiting"] for check in (initial, bound, withdrawn)],
        "missing": initial["bindings"][0]["missing"],
        "monitor": monitor.isVisible(),
    }
    monitor.back.emit()
    assert not monitor._timer.isActive()
