# -*- coding: utf-8 -*-
"""回归测试：精选 tab 在无缓存/远端未到达时不得把「全部」插件塞进一个框

修复（现由 MarketplaceController 承担）：
- _rebuild_explore 只用 _all_plugins（市场数据），不再混入本地 extras
- 精选数据为空时 explore == []，前端按 has_market_data/loading 渲染空占位
- 列表 tab 不受影响，远端到达后精选分组恢复
"""

import os
import sys
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN_MARKETPLACE = ROOT / "plugins" / "plugin-marketplace"
if str(PLUGIN_MARKETPLACE) not in sys.path:
    sys.path.insert(0, str(PLUGIN_MARKETPLACE))


def _pump(seconds=0.2):
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    deadline = time.time() + seconds
    while time.time() < deadline:
        if app is not None:
            app.processEvents()
        time.sleep(0.01)


def _patch_no_sources(monkeypatch):
    from ui.installer import PluginInstaller
    from ui.marketplace_manager import MarketplaceSourceManager

    monkeypatch.setattr(MarketplaceSourceManager, "get_sources", lambda self: [])
    monkeypatch.setattr(
        MarketplaceSourceManager,
        "fetch_marketplace",
        lambda self, src, force=False: {"name": "", "plugins": []},
    )
    return PluginInstaller


def _new_ctl(monkeypatch):
    """构造控制器：无市场源 → _all_plugins 始终为空；本地已装 5 个插件"""
    from ui.controller import MarketplaceController

    PluginInstaller = _patch_no_sources(monkeypatch)
    fake_local = {
        "local-plugin-a": "enabled",
        "local-plugin-b": "enabled",
        "local-plugin-c": "disabled",
        "local-plugin-d": "manual",
        "local-plugin-e": "enabled",
    }
    monkeypatch.setattr(
        PluginInstaller,
        "get_installed_map",
        lambda self, use_cache=True: {k: "1.0.0" for k in fake_local},
    )
    monkeypatch.setattr(PluginInstaller, "get_status_map", lambda self, use_cache=True: fake_local)
    return MarketplaceController()


def test_rebuild_explore_empty_market_data_no_fallback_section(monkeypatch):
    """精选 tab + _all_plugins=[] + 本地有插件 → _rebuild_explore 不渲染任何分组"""
    ctl = _new_ctl(monkeypatch)
    ctl.show()
    _pump(0.2)

    assert ctl._all_plugins == [], "前置条件：_all_plugins 应为空"
    ctl._rebuild_explore()

    assert ctl._explore_sections == [], (
        f"_rebuild_explore 不应渲染任何分组，但 _explore_sections={len(ctl._explore_sections)}"
    )

    ctl._cleanup_fetch_worker()


def test_apply_browse_mode_featured_empty_data_shows_placeholder(monkeypatch):
    """精选 tab + 无市场数据 → 快照标记 has_market_data=False / explore=[]（前端渲染占位）"""
    ctl = _new_ctl(monkeypatch)
    ctl.show()
    _pump(0.3)

    snap = ctl.snapshot()
    assert snap["filter"] == "featured"
    assert snap["has_market_data"] is False, "无市场数据时必须标记 has_market_data=False"
    assert snap["explore"] == [], "无市场数据时精选不得有任何分组"

    ctl._cleanup_fetch_worker()


def test_apply_browse_mode_featured_with_data_shows_explore(monkeypatch):
    """精选 tab + 有市场数据 → 快照 explore 非空且带分组"""
    ctl = _new_ctl(monkeypatch)
    plugins = [
        {"name": f"market-plugin-{i}", "version": "1.0.0", "categories": ["tool"]}
        for i in range(10)
    ]
    ctl._plugin_data = plugins
    ctl._render_plugins(plugins)

    snap = ctl.snapshot()
    assert snap["filter"] == "featured"
    assert snap["has_market_data"] is True
    assert snap["explore"], "有市场数据时精选应有分组"
    assert snap["explore"][0]["plugins"], "分组应包含插件名"

    ctl._cleanup_fetch_worker()


def test_full_flow_no_market_data_does_not_dump_all_into_featured(monkeypatch):
    """全流程：打开（无源）→ 快照精选无分组、无兜底分组"""
    ctl = _new_ctl(monkeypatch)
    ctl.show()
    _pump(0.3)

    snap = ctl.snapshot()
    assert snap["explore"] == [], "精选页不应出现兜底「全部插件」分组"
    assert snap["has_market_data"] is False

    ctl._cleanup_fetch_worker()


def test_filter_bar_other_tabs_unaffected(monkeypatch):
    """精选无数据时，其他列表 tab 不受影响"""
    ctl = _new_ctl(monkeypatch)
    plugins = [
        {"name": f"market-plugin-{i}", "version": "1.0.0", "categories": ["tool"]}
        for i in range(10)
    ]
    ctl._plugin_data = plugins
    ctl._render_plugins(plugins)

    ctl.set_view({"filter": "all"})
    snap = ctl.snapshot()
    assert snap["filter"] == "all"
    assert len(snap["matched"]) == 10, "全部 tab 应匹配全部插件"
    assert len(snap["plugins"]) == 10

    ctl._cleanup_fetch_worker()


def _make_market_plugins(n, market_name="fake", categories=("tool",)):
    return [
        {
            "name": f"{market_name}-plugin-{i:03d}",
            "version": "1.2.3",
            "description": "测试插件",
            "categories": [categories[i % len(categories)]],
        }
        for i in range(n)
    ]


def _new_ctl_with_mock_market(monkeypatch):
    """构造控制器 + 无网络市场源 + 已装 8 个（旧版本，可更新）"""
    from ui.controller import MarketplaceController

    PluginInstaller = _patch_no_sources(monkeypatch)
    installed_names = {f"fake-plugin-{i:03d}" for i in range(8)}
    installed_map = {n: "0.9.0" for n in installed_names}
    status_map = {n: "enabled" for n in installed_names}
    monkeypatch.setattr(PluginInstaller, "get_installed_map", lambda self, use_cache=True: dict(installed_map))
    monkeypatch.setattr(PluginInstaller, "get_status_map", lambda self, use_cache=True: dict(status_map))
    return MarketplaceController()


def test_remote_arrival_switches_featured_from_placeholder_to_explore(monkeypatch):
    """端到端：远端数据到达后精选从空占位切到分组视图"""
    ctl = _new_ctl_with_mock_market(monkeypatch)
    ctl.show()
    _pump(0.2)
    assert ctl.snapshot()["has_market_data"] is False

    plugins = _make_market_plugins(15)
    ctl._plugin_data = list(plugins)
    ctl._render_plugins(plugins)

    snap = ctl.snapshot()
    assert ctl._all_plugins, "远端到达后 _all_plugins 应被填充"
    assert snap["has_market_data"] is True
    assert snap["explore"], "远端到达后精选应有分组"

    ctl._cleanup_fetch_worker()


@pytest.mark.parametrize(
    "target_tab,expected",
    [("all", 15), ("installed", 8), ("uninstalled", 7), ("updates", 8)],
)
def test_remote_arrival_other_tabs_switch_to_scroll(monkeypatch, target_tab, expected):
    """远端到达后 4 个列表 tab 的 _matched 都非空且数量正确"""
    ctl = _new_ctl_with_mock_market(monkeypatch)
    ctl.show()
    _pump(0.2)

    plugins = _make_market_plugins(15)
    ctl._plugin_data = list(plugins)
    ctl._render_plugins(plugins)
    ctl.set_view({"filter": target_tab})
    snap = ctl.snapshot()

    assert ctl._all_plugins, "远端到达后 _all_plugins 应被填充"
    assert len(snap["matched"]) == expected, (
        f"{target_tab} tab 匹配数不符: {len(snap['matched'])} != {expected}"
    )

    ctl._cleanup_fetch_worker()
