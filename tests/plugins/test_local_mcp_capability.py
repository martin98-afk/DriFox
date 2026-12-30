# -*- coding: utf-8 -*-
"""mcp.register 注册型能力单测。

Run: pytest tests/plugins/test_local_mcp_capability.py -v
"""
from unittest.mock import MagicMock

from drifox_zero.capabilities import catalog
from plugins.tool_service.capabilities import ui_core
from drifox_zero.contracts.capabilities import PoolContext


def test_catalog_has_mcp_register():
    spec = catalog.CATALOG.get("mcp.register")
    assert spec is not None
    assert spec.group == "mcp"
    assert "ui" in spec.surfaces


def test_provider_returns_register_closure_and_records_plugin():
    reg = MagicMock()
    ui_core.register(reg)
    (provider,) = [call.args[1] for call in reg.register.call_args_list if call.args[0] == "mcp.register"]
    closure = provider(None, PoolContext("browser", "ui", reg))
    assert closure("browser", lambda req: {"text": "x"}, tools=[]) is True
