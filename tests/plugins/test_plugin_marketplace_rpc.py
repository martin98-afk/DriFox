# -*- coding: utf-8 -*-
"""plugin-marketplace Web RPC 注册回归测试

view.js 里每个 ``call('<method>')`` 都必须在 MarketplacePage 上有对应的
``rpc_<method>``，否则用户点击时报「未注册的 RPC 方法」。
"""

import re
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN_MARKETPLACE = ROOT / "plugins" / "plugin-marketplace"
if str(PLUGIN_MARKETPLACE) not in sys.path:
    sys.path.insert(0, str(PLUGIN_MARKETPLACE))


def test_view_js_rpc_methods_all_registered():
    """view.js 调用的每个 RPC 方法都必须在 page 上注册。"""
    from ui.page import MarketplacePage

    js = (PLUGIN_MARKETPLACE / "ui" / "view.js").read_text(encoding="utf-8")
    methods = set(re.findall(r"call\('([a-z_]+)'", js))
    assert methods, "应能从 view.js 解析出 RPC 调用"
    missing = sorted(m for m in methods if not hasattr(MarketplacePage, "rpc_" + m))
    assert missing == [], f"view.js 调用了未注册的 RPC 方法: {missing}"


def test_rpc_confirm_install_forwards_to_controller():
    """rpc_confirm_install 必须转发到 controller.confirm_install。"""
    from ui.page import MarketplacePage

    calls = []

    class FakeCtl:
        def confirm_install(self, name):
            calls.append(name)
            return {"ok": True, "confirmed": True}

    page = SimpleNamespace(_ctl=FakeCtl())
    assert MarketplacePage.rpc_confirm_install(page, "demo") == {"ok": True, "confirmed": True}
    assert calls == ["demo"]
