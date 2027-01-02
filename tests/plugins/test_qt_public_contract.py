"""Qt 公共边界的静态登记。旧 ID 本身就是兼容键，不生成新授权或运行时别名。

portable 指可迁移的交互语义，并不承诺现有参数已可序列化。backend 的 owner
指主要业务实现文件，via 指访问服务，Qt 仍负责窗口联动。qt_only 保留具体对象、控件与宿主扩展。
high 严格复现权限等级，sensitive 另列需关注的对象出口及决策入口，不改变权限。
"""

import ast
from collections import Counter
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
QT = ROOT / "plugins/qt_frontend"
REGISTER = ROOT / "tests/fixtures/qt_public_contract.json"


def unique(pairs):
    result = {}
    for key, value in pairs:
        assert key not in result, f"duplicate key: {key}"
        result[key] = value
    return result


def read(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def check_manifest(plugin, register):
    assert plugin["name"] == register["provider"] == "qt_frontend"
    services = plugin["system_services"]
    caps = register["provides"]
    assert caps.keys() == services["provides"].keys()
    assert len(caps) == 62
    for name, row in caps.items():
        expected = row.copy()
        kind, owner = expected.pop("class"), expected.pop("owner")
        if kind == "backend":
            via = expected.pop("via")
            assert via.startswith("service.") and via in plugin["capabilities"], name
            assert not via.startswith("service.qt_frontend:"), name
            assert owner.split("/")[0] not in ("qt_frontend", ".."), name
            assert (ROOT / "plugins" / owner).is_file(), name
        else:
            assert kind in ("portable", "qt_only"), name
            assert owner == ("frontend" if kind == "portable" else "qt_frontend"), name
        actual = services["provides"][name].copy()
        actual.pop("summary", None)
        if "contract" in actual:
            actual["contract"] = {k: v for k, v in actual["contract"].items() if k not in ("example", "examples")}
        assert actual == expected, name

    assert register["high"] == sorted(k for k, v in caps.items() if v["level"] == "high")
    sdk = register["sdk"]
    assert sdk["class"] == "qt_only"
    assert services["sdk"] == sdk["exports"]
    assert len(services["sdk"]) == 147
    assert sorted(services["stable"]) == sdk["stable"]
    roles = register["implements"]
    assert len(roles) == 17
    assert all(v["class"] in ("portable", "qt_only") for v in roles.values())
    assert services["implements"] == {k: v["target"] for k, v in roles.items()}
    for section, names in register["sensitive"].items():
        assert set(names) <= services[section].keys()
    for name in ("host.raw", "window.current", "window.active", "window.host"):
        assert caps[name]["class"] == "qt_only" and name in register["sensitive"]["provides"]
    for name in ("permission.control", "session.approval", "session.history.write", "host.raw"):
        assert name in register["high"]


def test_qt_public_contract():
    check_manifest(read(QT / ".drifox-plugin/plugin.json"), read(REGISTER))


def calls(path, function):
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    body = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == function)
    return (n for n in ast.walk(body) if isinstance(n, ast.Call))


def test_capability_registration_by_surface():
    caps = read(REGISTER)["provides"]
    expected = Counter((k, s) for k, row in caps.items() for s in row["surfaces"])
    actual = Counter()
    legacy = Counter()
    bindings = {}
    for module in ("ui_core", "conversation", "history_core", "tool_core"):
        for call in calls(QT / f"capabilities/{module}.py", "register"):
            if ast.unparse(call.func) != "registry.register":
                continue
            name = ast.literal_eval(call.args[0])
            kwargs = {kw.arg: ast.literal_eval(kw.value) for kw in call.keywords}
            assert kwargs.get("owner", "qt_frontend") == "qt_frontend", name
            surface = "tool" if module == "tool_core" else "ui"
            assert kwargs.get("surface", surface) == surface, name
            if name.startswith("service.qt_frontend:"):
                continue
            if "legacy_key" in kwargs:
                legacy[name, surface, kwargs["legacy_key"]] += 1
            else:
                binding = (surface, module, ast.unparse(call.args[1]))
                assert binding not in bindings, (bindings.get(binding), name)
                bindings[binding] = name
                actual[name, surface] += 1
    assert actual == expected
    assert legacy == Counter(("ui.exclusive", "ui", key) for key in caps["ui.exclusive"]["legacy"])


def test_sdk_members_and_host_services_are_published():
    register = read(REGISTER)
    targets = Counter()
    members = Counter()
    for filename, function in (("__init__", "register_system"), ("api", "register")):
        for call in calls(QT / f"services/{filename}.py", function):
            api = ast.unparse(call.func)
            if api not in ("services.provide", "publish_module"):
                continue
            name = ast.literal_eval(call.args[0])
            targets[name] += 1
            if api == "publish_module":
                names = [ast.literal_eval(arg) for arg in call.args[2:]]
                names.extend(kw.arg for kw in call.keywords)
                members.update(f"{name}.{key}" for key in names)
    for role, row in register["implements"].items():
        assert targets[row["target"]] == 1, role
    for symbol, target in register["sdk"]["exports"].items():
        assert members[target] == 1, symbol


@pytest.mark.parametrize("change", ["removed", "merge", "level", "surface", "flags", "legacy", "action", "sdk", "role"])
def test_breaking_contract_changes_are_rejected(change):
    plugin = read(QT / ".drifox-plugin/plugin.json")
    services = plugin["system_services"]
    caps = services["provides"]
    if change == "removed":
        caps["replacement"] = caps.pop("session.history.write")
    elif change == "merge":
        caps["session.history.write"] = caps["session.history"]
    elif change == "level":
        caps["host.raw"]["level"] = "low"
    elif change == "surface":
        caps["session.approval"]["surfaces"].append("tool")
    elif change == "flags":
        caps["session.active"]["flags"].remove("guard")
    elif change == "legacy":
        caps["ui.notify"].pop("legacy")
    elif change == "action":
        caps["plugin.preferences"]["contract"]["actions"].append("delete")
    elif change == "sdk":
        services["sdk"]["Action"] = services["sdk"]["AppIcon"]
    elif change == "role":
        services["implements"]["frontend.mcp_launch_consent"] = "confirm_process"
    with pytest.raises(AssertionError):
        check_manifest(plugin, read(REGISTER))


def test_duplicate_ids_are_rejected():
    with pytest.raises(AssertionError, match="duplicate key"):
        json.loads('{"host.raw": {}, "host.raw": {}}', object_pairs_hook=unique)
