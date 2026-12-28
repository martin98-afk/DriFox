# -*- coding: utf-8 -*-
"""回归测试：插件市场搜索不得缺行（搜索结果必须包含全部匹配插件）

现状（MarketplaceController）：搜索结果由 _recompute_view 一次性计算
`_matched`（全量匹配，没有分批渲染），快照 `matched` 直接给前端。
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN_MARKETPLACE = ROOT / "plugins" / "plugin-marketplace"
if str(PLUGIN_MARKETPLACE) not in sys.path:
    sys.path.insert(0, str(PLUGIN_MARKETPLACE))


def _make_plugins(n, market="m"):
    """名字 p00..p(n-1)：搜索词可精确控制命中集合"""
    return [
        {
            "name": f"p{i:02d}",
            "version": "1.2.3",
            "description": "测试插件描述文本",
            "categories": ["工具"],
        }
        for i in range(n)
    ]


def _new_ctl(monkeypatch):
    from ui.controller import MarketplaceController
    from ui.installer import PluginInstaller
    from ui.marketplace_manager import MarketplaceSourceManager

    monkeypatch.setattr(
        MarketplaceSourceManager,
        "get_sources",
        lambda self: [{"name": "fake", "source": {"source": "url", "url": "x"}}],
    )
    monkeypatch.setattr(
        MarketplaceSourceManager,
        "fetch_marketplace",
        lambda self, src, force=False: {"name": "fake", "plugins": _make_plugins(40)},
    )
    monkeypatch.setattr(PluginInstaller, "get_installed_map", lambda self, use_cache=True: {})
    monkeypatch.setattr(PluginInstaller, "get_status_map", lambda self, use_cache=True: {})

    ctl = MarketplaceController()
    ctl.set_view({"filter": "all"})
    ctl._plugin_data = _make_plugins(40)
    ctl._render_plugins(ctl._plugin_data)
    return ctl


def test_search_renders_matches_outside_first_batch(monkeypatch):
    """40 个插件 p00..p39，搜索 "3" 命中 13 个（含列表后段 p30..p39）"""
    ctl = _new_ctl(monkeypatch)
    ctl.set_view({"query": "3"})
    snap = ctl.snapshot()

    expected = sorted({"p03", "p13", "p23"} | {f"p{i:02d}" for i in range(30, 40)})
    assert sorted(snap["matched"]) == expected, f"搜索结果集合不符: {sorted(snap['matched'])} != {expected}"

    # 清空搜索：恢复全部 40 个匹配
    ctl.set_view({"query": ""})
    assert len(ctl.snapshot()["matched"]) == 40

    ctl._cleanup_fetch_worker()


def test_search_match_less_than_rendered_still_complete(monkeypatch):
    """搜索 "2" 命中名字含 '2' 的插件（含前部与后部）"""
    ctl = _new_ctl(monkeypatch)
    ctl.set_view({"query": "2"})
    snap = ctl.snapshot()

    expected = sorted({"p02", "p12", "p32"} | {f"p{i:02d}" for i in range(20, 30)})
    assert sorted(snap["matched"]) == expected, f"搜索结果集合不符: {sorted(snap['matched'])} != {expected}"

    ctl._cleanup_fetch_worker()


def test_search_no_match_shows_empty_state(monkeypatch):
    """搜索无命中：matched 为空（前端渲染空态）"""
    ctl = _new_ctl(monkeypatch)
    ctl.set_view({"query": "zzz-no-match"})
    snap = ctl.snapshot()

    assert snap["matched"] == [], "无命中时 matched 应为空"

    ctl._cleanup_fetch_worker()


def test_search_after_rebuild_not_overridden_by_reveal(monkeypatch):
    """重建后搜索：过滤结果保持（新渲染模型无 reveal 覆盖问题）"""
    ctl = _new_ctl(monkeypatch)
    ctl.set_view({"query": "3"})
    expected = sorted({"p03", "p13", "p23"} | {f"p{i:02d}" for i in range(30, 40)})

    # 数据重建（模拟刷新）后，搜索条件仍生效
    ctl._render_plugins(_make_plugins(40))
    assert sorted(ctl.snapshot()["matched"]) == expected, "重建覆盖了过滤结果"

    ctl._cleanup_fetch_worker()


def test_default_search_prioritizes_names_and_respects_explicit_sort(monkeypatch):
    ctl = _new_ctl(monkeypatch)
    plugins = _make_plugins(5)
    for plugin, name in zip(plugins, ["downloader", "another-git", "git-panel", "git", "panel"]):
        plugin.update(name=name, description="git clone")
    plugins[-1]["display_name"] = {"zh": "Git 工具"}
    ctl._render_plugins(plugins)
    ctl.set_view({"query": "GIT"})
    assert ctl.snapshot()["matched"] == ["git", "git-panel", "panel", "another-git", "downloader"]
    ctl.set_view({"sort": "name_asc"})
    assert ctl.snapshot()["matched"] == sorted(p["name"] for p in plugins)
    ctl.set_view({"sort": "default", "query": ""})
    assert ctl.snapshot()["matched"] == [p["name"] for p in plugins]
    ctl._cleanup_fetch_worker()
