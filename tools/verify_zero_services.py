"""在临时分发副本中增删前端服务，使用普通插件验证跨代依赖和撤权。"""

import json
import shutil

from tools.eol_guard import write_text_keep_eol as write

_QUERY = "service.qt_frontend:measure_input"
_DOWNSTREAM = "service.zero-consumer:measure"


def prepare_consumer(project, root):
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

    results = report["consumer"] = {}
    write(target, version(1))
    yield from wait(lambda: _DOWNSTREAM in viewer)
    first = viewer[_DOWNSTREAM]
    assert snapshot("published") == (1, 44, 1, 0)
    # 入口试载失败不会撤销已绑定服务。
    write(
        target,
        version(2).replace(
            "        from ..capabilities.ui_core import register", '        raise ValueError("拒绝候选入口")'
        ),
    )
    yield from wait(lambda: directory in _retry)
    assert first() == snapshot("rejected") == (1, 44, 1, 0)
    write(target, version(2))
    yield from wait(lambda: directory not in _retry)
    assert snapshot("updated") == (2, 44, 2, 1)
    revoked(first)
    second = viewer[_DOWNSTREAM]
    write(target, original)
    yield from wait(lambda: _DOWNSTREAM not in viewer)
    revoked(second)
    # 再次提供后应唤醒同一个等待中的消费者，不能遗留旧的执行分支。
    write(target, version(3))
    yield from wait(lambda: _DOWNSTREAM in viewer)
    assert snapshot("rebound") == (3, 44, 3, 2)
    write(target, original)
    yield from wait(lambda: _DOWNSTREAM not in viewer)
    assert directory not in _retry
    results["withdrawn"] = True
