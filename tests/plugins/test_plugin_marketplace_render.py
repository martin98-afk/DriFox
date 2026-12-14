# -*- coding: utf-8 -*-
"""插件市场 Web 版（MarketplaceController / snapshot 契约）回归测试

原 Qt 渲染/布局测试随 cards.py 一并迁移：Web 前端按 snapshot 渲染，
控制器保证 payload 字段、代理保存语义、搜索状态保持与详情字段正确。

覆盖：
- 代理开关切换即落盘 enabled；非法地址时拒绝不回弹（不落盘）
- 代理 payload 形状（模式列表 / 帮助文案 / placeholder）
- 详情/列表 payload：author dict 规整、状态字段透传、插件字段完整
- 再次 show() 保留搜索词与过滤结果
- 快照形状（tab/filter/query/sort/counts/plugins/matched/explore/sources/records/proxy）
"""

import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent.parent
MARKETPLACE = ROOT / "plugins" / "plugin-marketplace"
if str(MARKETPLACE) not in sys.path:
    sys.path.insert(0, str(MARKETPLACE))


def _pump(seconds=0.2):
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    deadline = time.time() + seconds
    while time.time() < deadline:
        if app is not None:
            app.processEvents()
        time.sleep(0.01)


def _new_ctl(monkeypatch, plugins=None):
    from ui.controller import MarketplaceController
    from ui.installer import PluginInstaller
    from ui.marketplace_manager import MarketplaceSourceManager

    monkeypatch.setattr(MarketplaceSourceManager, "get_sources", lambda self: [])
    monkeypatch.setattr(
        MarketplaceSourceManager,
        "fetch_marketplace",
        lambda self, src, force=False: {"name": "", "plugins": []},
    )
    monkeypatch.setattr(PluginInstaller, "get_installed_map", lambda self, use_cache=True: {})
    monkeypatch.setattr(PluginInstaller, "get_status_map", lambda self, use_cache=True: {})
    ctl = MarketplaceController()
    if plugins is not None:
        ctl._plugin_data = plugins
        ctl._render_plugins(plugins)
    return ctl


def test_proxy_switch_toggled_saves_enabled(monkeypatch, tmp_path):
    """开关切换即自动落盘 enabled（无需再点保存）"""
    from ui.proxy import ProxyConfig

    fake = ProxyConfig(file=tmp_path / "proxy.json")
    import ui.controller as controller_mod

    monkeypatch.setattr(controller_mod, "get_proxy_config", lambda: fake)
    ctl = _new_ctl(monkeypatch)

    res = ctl.proxy_toggle(True, "http", "http://127.0.0.1:7890")
    assert res["ok"] is True, res
    data = json.loads((tmp_path / "proxy.json").read_text(encoding="utf-8"))
    assert data["enabled"] is True
    assert data["mode"] == "http"
    assert data["address"] == "http://127.0.0.1:7890"

    res = ctl.proxy_toggle(False, "http", "http://127.0.0.1:7890")
    assert res["ok"] is True, res
    data = json.loads((tmp_path / "proxy.json").read_text(encoding="utf-8"))
    assert data["enabled"] is False


def test_proxy_switch_bounces_on_invalid_address(monkeypatch, tmp_path):
    """地址非法时开开关应拒绝（不落盘 enabled）"""
    from ui.proxy import ProxyConfig

    fake = ProxyConfig(file=tmp_path / "proxy.json")
    import ui.controller as controller_mod

    monkeypatch.setattr(controller_mod, "get_proxy_config", lambda: fake)
    ctl = _new_ctl(monkeypatch)

    res = ctl.proxy_toggle(True, "http", "")
    assert res["ok"] is False, "空地址开开关必须被拒绝"
    if (tmp_path / "proxy.json").exists():
        data = json.loads((tmp_path / "proxy.json").read_text(encoding="utf-8"))
        assert data.get("enabled") is False


def test_proxy_payload_shape(monkeypatch, tmp_path):
    """代理 payload 提供模式列表、帮助文案与 placeholder（前端直接消费）"""
    from ui.proxy import ProxyConfig

    fake = ProxyConfig(file=tmp_path / "proxy.json")
    import ui.controller as controller_mod

    monkeypatch.setattr(controller_mod, "get_proxy_config", lambda: fake)
    ctl = _new_ctl(monkeypatch)
    payload = ctl.proxy_payload()

    assert set(payload) >= {"enabled", "mode", "address", "system_proxy", "modes", "texts", "placeholders"}
    values = [m["value"] for m in payload["modes"]]
    assert values == ["system", "prefix", "selfhost", "http"]
    for mode in values:
        assert mode in payload["texts"] and payload["texts"][mode]
        assert mode in payload["placeholders"]


def test_detail_author_dict_not_dumped_raw(monkeypatch):
    """author 是 dict 时 payload 输出规整的作者名 + 链接，而不是 Python repr"""
    meta = {
        "name": "author-test",
        "version": "1.0.0",
        "description": "测试",
        "author": {"name": "Vincentwei1021", "url": "https://github.com/Vincentwei1021"},
        "homepage": "https://example.com/author-test",
    }
    ctl = _new_ctl(monkeypatch, [meta])
    snap = ctl.snapshot()
    payload = next(p for p in snap["plugins"] if p["name"] == "author-test")

    assert payload["author"] == "Vincentwei1021"
    assert payload["author_url"] == "https://github.com/Vincentwei1021"
    assert payload["homepage"] == "https://example.com/author-test"
    assert "{" not in str(payload["author"])


def test_detail_manage_actions_by_status(monkeypatch):
    """已安装/状态/可更新/兼容字段透传到 payload（前端据此生成管理操作）

    按钮规则（与旧详情弹窗一致）：
    - system：只有打开目录（无禁用/卸载）
    - builtin_enabled/builtin_disabled：禁用/启用，无卸载
    - enabled/disabled：禁用/启用 + 卸载
    - 未安装：安装
    """
    meta = {"name": "demo", "version": "1.0.0", "description": "x"}
    ctl = _new_ctl(monkeypatch, [meta])

    cases = {
        "enabled": {"toggle": True, "uninstall": True},
        "disabled": {"toggle": True, "uninstall": True},
        "builtin_enabled": {"toggle": True, "uninstall": False},
        "builtin_disabled": {"toggle": True, "uninstall": False},
        "system": {"toggle": False, "uninstall": False},
    }
    for status, expect in cases.items():
        ctl._installed_set = {"demo"}
        ctl._status_map = {"demo": status}
        payload = ctl._plugin_payload(meta)
        assert payload["installed"] is True
        assert payload["status"] == status
        can_toggle = payload["status"] != "system"
        can_uninstall = payload["status"] not in (
            "system", "builtin_enabled", "builtin_disabled",
        )
        assert can_toggle is expect["toggle"], f"status={status!r} toggle 判定不符"
        assert can_uninstall is expect["uninstall"], f"status={status!r} uninstall 判定不符"

    ctl._installed_set = set()
    ctl._status_map = {}
    payload = ctl._plugin_payload(meta)
    assert payload["installed"] is False
    assert payload["has_update"] is False
    assert payload["plat_ok"] is True


def test_show_card_keeps_search_query(monkeypatch):
    """再次 show()（切走再切回）必须保留搜索词与过滤结果"""
    plugins = [
        {
            "name": f"plugin-m-{i:03d}",
            "version": "1.0.0",
            "description": "x",
            "categories": ["工具"],
        }
        for i in range(40)
    ]
    ctl = _new_ctl(monkeypatch, plugins)
    ctl.show()
    _pump(0.2)

    ctl.set_view({"filter": "all", "query": "plugin-m-00"})
    snap = ctl.snapshot()
    matched_before = list(snap["matched"])
    assert 0 < len(matched_before) < 40, f"搜索过滤未生效: {len(matched_before)}"
    assert len(matched_before) == 10, f"plugin-m-00 应命中 10 个，实际 {len(matched_before)}"

    ctl.show()  # 模拟切走 tab 再切回
    _pump(0.2)

    snap2 = ctl.snapshot()
    assert snap2["query"] == "plugin-m-00", f"搜索词被 show 清空: {snap2['query']!r}"
    assert snap2["filter"] == "all"
    assert snap2["matched"] == matched_before, "再次 show 后过滤结果不一致"

    ctl._cleanup_fetch_worker()


def test_snapshot_shape(monkeypatch):
    """快照包含前端所需全部顶层字段"""
    plugins = [
        {
            "name": "s1",
            "version": "1.0.0",
            "description": "x",
            "categories": ["ui"],
        }
    ]
    ctl = _new_ctl(monkeypatch, plugins)
    snap = ctl.snapshot()
    assert set(snap) >= {
        "tab", "filter", "query", "sort", "active_tags", "source_filter",
        "loading", "has_market_data", "plugins", "matched", "explore",
        "counts", "updates", "update_count", "tag_counts", "source_counts",
        "source_total", "sources", "records", "proxy", "diagnostics_busy",
    }
    assert snap["plugins"], "插件 payload 列表不应为空"
    p = snap["plugins"][0]
    assert set(p) >= {
        "name", "display", "description", "version", "author", "author_url",
        "license", "categories", "tags", "downloads", "marketplace", "homepage",
        "platforms", "min_host_version", "host_version",
        "platform_ok", "platform_reason", "version_ok", "version_reason",
        "plat_ok", "plat_reason", "installed", "has_update", "local_version",
        "status", "busy", "busy_text", "cancellable", "progress", "local_only",
        "icon", "initial", "color",
    }
    counts = snap["counts"]
    assert counts["all"] == 1
    assert counts["installed"] == 0
    assert counts["uninstalled"] == 1
    assert counts["updates"] == 0
