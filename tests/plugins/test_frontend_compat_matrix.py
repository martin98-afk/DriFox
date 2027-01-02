"""Historical desktop plugin contracts, independent of the current list of consumers."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MATRIX = json.loads((ROOT / "docs/plugins/frontend-compat.json").read_text(encoding="utf-8"))
QT = json.loads((ROOT / "plugins/qt_frontend/.drifox-plugin/plugin.json").read_text(encoding="utf-8"))[
    "system_services"
]


def test_historical_qt_contracts():
    for key, expected in MATRIX["contracts"].items():
        spec = QT["provides"][key]
        assert [spec["level"], sorted(spec["surfaces"])] == expected, key
    for name, binding in MATRIX["sdk"].items():
        assert QT["sdk"][name] == binding, name


def test_desktop_and_private_routes_stay_separate(qapp):
    from unittest.mock import Mock, call

    import pytest

    from plugins.qt_frontend.capabilities.frontend_binding import _Connection

    release = Mock()
    active = Mock(side_effect=[{"session_id": "desktop"}, {"seq": 5}, release])
    command, state, events = Mock(), Mock(), Mock(return_value=release)
    ready = {"session.active": active, "session.command": command, "session.state": state, "session.events": events}
    connection = _Connection(ready, None, True, features=["host.raw", "window.host"])
    assert not connection.features
    assert connection.state("desktop") == {"seq": 5}
    with pytest.raises(PermissionError):
        connection.state("desktop", query="pending")
    with pytest.raises(ValueError):
        connection.command("stop", session_id="desktop")
    with pytest.raises(ValueError):
        connection.command("permission", session_id="desktop", decision="allow")
    command.assert_not_called()
    state.assert_not_called()
    connection.state("private")
    state.assert_called_once_with("private", query="snapshot")
    connection.command("stop", session_id="private", request_id="r")
    command.assert_called_once_with("stop", session_id="private", request_id="r")
    callback = Mock()
    unsubscribe = connection.events("desktop", callback)
    connection.events("private", callback)
    events.assert_called_once_with("private", callback)
    assert active.call_args_list == [
        call("open"),
        call("state", session_id="desktop"),
        call("events", session_id="desktop", callback=callback),
    ]
    unsubscribe()
    connection.retire()
    unsubscribe()
    assert release.call_count == 2
    with pytest.raises(RuntimeError):
        connection.state("private")
    state.assert_called_once()


def test_swift_ui_scaffold_requests_no_desktop_capabilities():
    from plugins.cli.stdio_view_template import view_template

    manifest, files, entry = view_template("sample", "swift-ui")
    worker = manifest["ui_worker"]
    assert manifest["capabilities"] == []
    assert worker["view"] == "appkit"
    assert worker["stdio"] == {"runtime": "swift", "entry": "main.swift"}
    assert entry == "ui/View.swift"
    assert "import AppKit" in files[entry]
    assert 'reply(0, true, ["ui"])' in files["ui/main.swift"]


def test_gateway_js_client_uses_session_protocol_only():
    import shutil
    import subprocess

    import pytest

    if not shutil.which("node"):
        pytest.skip("Node.js required for the Electron main process adapter")
    subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            """
import assert from "node:assert/strict"
import { Sessions } from "./plugins/frontend-gateway/client.mjs"
const sent = []
const client = new Sessions(async ({id, method, params}) => {
  sent.push([method, params])
  return {id, result: {version: 1, features: [], events: [{session_id: "s", seq: 1}]}}
})
await client.handshake()
await client.open()
await client.state("s")
await client.send("s", "local", "r")
await client.permission("s", "r", "c", "deny")
await client.events("s").next()
assert.deepEqual(sent.map(([name]) => name), [
  "session.state", "session.command", "session.state", "session.command", "session.command", "session.events"
])
assert.deepEqual(sent[4][1], {
  session_id: "s", request_id: "r", call_id: "c", decision: "deny", reason: "", action: "permission"
})
assert.deepEqual(sent[3][1].features, [])
""",
        ],
        cwd=ROOT,
        timeout=15,
        check=True,
    )


def test_qt_registration_surfaces_and_legacy_aliases(qapp):
    from collections import defaultdict
    from types import SimpleNamespace

    from plugins.qt_frontend.services import register_system

    seen = defaultdict(set)
    aliases = {}

    def record(key, factory, *, surface=None, legacy_key=None, **options):
        assert callable(factory)
        assert surface in (None, services.surface)
        seen[key].add(services.surface)
        if legacy_key:
            aliases[legacy_key] = key

    for scope in ("ui", "tool"):
        services = SimpleNamespace(surface=scope, register=record)
        register_system(services)
    for key, (_, surfaces) in MATRIX["contracts"].items():
        assert seen[key] == set(surfaces), key
    assert aliases["enter_exclusive_ui_mode"] == aliases["exit_exclusive_ui_mode"] == "ui.exclusive"
    assert sorted(QT["process_pool"]["exports"]["host"]["tool"]) == sorted(MATRIX["host_tool_exports"])
    for key in MATRIX["host_tool_exports"]:
        assert seen[key] == {"tool"}


def test_history_projection_does_not_inherit_write_access(qapp):
    from unittest.mock import Mock

    import pytest

    from plugins.qt_frontend.capabilities.frontend_binding import _Connection

    rename = Mock(return_value=True)
    ready = {"session.history": {"list": lambda: [{"id": "s"}]}, "session.history.write": {"rename": rename}}
    reader = _Connection(ready, None, False, features=["session.history"])
    assert reader.desktop("session.history.list") == [{"id": "s"}]
    with pytest.raises(PermissionError):
        reader.desktop("session.history.write.rename", session_id="s", title="new")
    rename.assert_not_called()
    writer = _Connection(ready, None, False, features=["session.history.write"])
    assert writer.desktop("session.history.write.rename", session_id="s", title="new")
    rename.assert_called_once_with(session_id="s", title="new")
    with pytest.raises(PermissionError):
        writer.desktop("session.history.list")


def test_matrix_covers_historical_consumers_and_distinguishes_private_routes():
    routes = MATRIX["routes"]
    assert MATRIX["contracts"].keys() <= routes.keys()
    assert MATRIX["sdk_imports"].keys() <= MATRIX["sdk"].keys()
    for plugin, keys in MATRIX["historical_declarations"].items():
        for key in keys:
            assert key in routes
            direct = any(path.split("/")[1] == plugin for path in MATRIX["lookups"].get(key, {}))
            indirect = any(path.startswith(f"plugins/{plugin}/") for path in MATRIX["indirect"].get(key, {}))
            declared_only = key in MATRIX["declaration_only"].get(plugin, [])
            assert sum([direct, indirect, declared_only]) == 1, (plugin, key)
    for key, (kind, target, scope) in routes.items():
        assert kind in {"qt", "split", "private"}
        if kind == "qt":
            assert target is None
        elif kind == "private":
            assert target in MATRIX["clients"]["electron"]["methods"] and scope
        else:
            assert target.startswith("service.") and scope
    for key in ("host.raw", "window.host", "ui.slots", "ui.session_preview", "project.roots"):
        assert routes[key][0] == "qt"
