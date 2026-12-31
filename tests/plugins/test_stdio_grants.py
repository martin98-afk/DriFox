"""市场授权收据只绑定跨语言服务声明，不保存解释器路径或环境。"""

import json

import pytest

from plugins.extension_host.capabilities.permission_review import footprint, grant_issue
from tools.eol_guard import write_text_keep_eol as write


def _service(runtime="node", entry="main.mjs", **options):
    spec = {"actions": ["ping"], **options}
    if runtime is not None:
        spec["stdio"] = {"runtime": runtime, "entry": entry}
    return {"name": "sample", "service_process": spec, "capabilities": ["service.sample:ping"]}


def _record(root, scope):
    receipt = root / "plugin_grants/sample.json"
    receipt.parent.mkdir(exist_ok=True)
    write(receipt, json.dumps({"schema": 1, "name": "sample", "scope": scope}))


def test_legacy_python_receipt_cannot_authorize_external_runtime(tmp_path):
    plugin = tmp_path / "plugins/sample"
    legacy = {"compatibility": False, "capabilities": ["service.sample:ping"], "isolation": ["service_process"]}
    assert footprint(_service(None)) == legacy
    _record(tmp_path, legacy)
    assert not grant_issue(plugin, "sample", _service(None))
    assert "运行时" in grant_issue(plugin, "sample", _service())


def test_stdio_receipt_matches_runtime_and_entry_in_both_plugin_directories(tmp_path, monkeypatch):
    monkeypatch.setenv("DRIFOX_SERVICE_RUNTIMES", json.dumps({"sample": {"node": "/private/bin/node"}}))
    scope = footprint(_service())
    assert scope["stdio"] == {"runtime": "node", "entry": "main.mjs"}
    assert "/private" not in json.dumps(scope)
    _record(tmp_path, scope)
    for plugin in (tmp_path / "plugins/sample", tmp_path / "plugins-disabled/sample"):
        assert not grant_issue(plugin, "sample", _service(timeout_ms=3000))
        for changed in (_service("bun"), _service(entry="alternate.mjs"), _service(None)):
            assert "运行时" in grant_issue(plugin, "sample", changed)


@pytest.mark.parametrize(
    "spec", [_service("/private/bin/node"), _service(entry="../main.mjs"), _service(sandbox="wasi")]
)
def test_bad_runtime_declarations_are_never_recorded(tmp_path, spec):
    with pytest.raises(ValueError):
        footprint(spec)
    _record(tmp_path, footprint(_service()))
    assert grant_issue(tmp_path / "plugins/sample", "sample", spec)


def test_corrupt_scope_fails_closed(tmp_path):
    _record(tmp_path, [])
    assert "无法读取" in grant_issue(tmp_path / "plugins/sample", "sample", _service(None))
