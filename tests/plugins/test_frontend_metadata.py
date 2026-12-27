"""调用帮助应可在装载目标插件之前查询，权限由具体的池报告。"""

import pytest

from drifox_zero.capabilities.pool import CapabilityPool


def test_discovery_does_not_instantiate_or_modify_providers():
    def unavailable(*_):
        raise AssertionError("查询不能初始化 provider")

    pool = CapabilityPool(
        plugin="reader",
        surface="ui",
        host=None,
        declared={"session.command"},
        providers={"session.command": unavailable},
        ungated=set(),
    )
    help_item = pool.describe("session.command")
    assert help_item["status"] == "available"
    examples = help_item["contract"]["examples"]
    assert examples.keys() >= {"open", "send", "stop"}
    examples.clear()
    assert "session_id=sid" in pool.example("session.command", "send")
    assert pool.describe("session.active")["status"] == "undeclared"
    assert pool.describe("unknown.value") == {"id": "unknown.value", "status": "unknown"}
    assert pool.example("unknown.value") == ""
    assert pool.search("当前桌面对话", limit=1)[0]["id"] == "session.active"
    assert pool.names() == ["session.command"]
    assert pool.describe("service.desktop-studio:layout")["contract"]["signature"]


def test_authoring_help_and_surface():
    from drifox_zero.sdk import capability_help

    found = capability_help("session.active")
    assert len(found) == 1
    assert "request_id" in found[0]["contract"]["examples"]["stop"]
    found[0]["contract"].clear()
    assert capability_help("session.active")[0]["contract"]["example"]
    pool = CapabilityPool.empty("reader", "tool")
    assert pool.describe("session.active")["status"] == "unsupported_surface"
    assert all(item["id"] != "session.active" for item in pool.search("session.active"))
    for query, limit in [("  ", 2), ("a" * 161, 1), ("甲", 51), ("a", True)]:
        with pytest.raises(ValueError):
            pool.search(query, limit=limit)
