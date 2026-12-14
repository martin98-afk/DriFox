# -*- coding: utf-8 -*-
"""精选/目录视图的控制器层回归（原 Qt 布局测试迁移）。

Web 版前端按快照渲染卡片网格；控制器保证：
- 进行中的任务进度在重建后保留（payload 派生）
- 精选页搜索自动切到「全部」并清空标签/来源筛选
- 列表过滤后 matched 完整、搜索后无残留
- 已安装/禁用状态进入 payload（前端据此显示标记）
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
MARKETPLACE = ROOT / "plugins" / "plugin-marketplace"
if str(MARKETPLACE) not in sys.path:
    sys.path.insert(0, str(MARKETPLACE))


def _new_ctl(monkeypatch):
    from ui.controller import MarketplaceController
    from ui.installer import PluginInstaller

    monkeypatch.setattr(PluginInstaller, "get_installed_map", lambda self, use_cache=True: {})
    monkeypatch.setattr(PluginInstaller, "get_status_map", lambda self, use_cache=True: {})
    return MarketplaceController()


def test_featured_reflow_preserves_download_in_progress(monkeypatch):
    from ui.cancel import CancelToken

    ctl = _new_ctl(monkeypatch)
    plugins = [
        {"name": f"demo-{i}", "description": "插件说明", "version": "1.0", "categories": ["工具"]}
        for i in range(4)
    ]
    ctl._plugin_data = plugins
    ctl._render_plugins(plugins)

    ctl._active_tasks["demo-2"] = {
        "kind": "update",
        "name": "demo-2",
        "busy_text": "下载中",
        "progress": 0.4,
        "progress_text": "",
        "token": CancelToken(),
        "cancellable": True,
    }

    # 重建列表（切 tab 回来）后 payload 仍保留 busy / progress
    ctl._render_plugins(plugins)
    payload = ctl._plugin_payload(plugins[2])
    assert payload["busy"], "重建后 busy 丢失"
    assert payload["progress"] == 0.4, "重建后进度丢失"
    assert payload["busy_text"] == "下载中"
    assert payload["cancellable"]

    ctl._cleanup_worker()


def test_featured_search_opens_unfiltered_catalogue(monkeypatch):
    ctl = _new_ctl(monkeypatch)
    ctl._plugin_data = [{"name": f"plugin-m-{i:03d}", "categories": ["工具"]} for i in range(3)]
    ctl._render_plugins(ctl._plugin_data)
    ctl.set_view({"filter": "featured"})
    ctl._active_tags = {"旧分类"}
    ctl._source_filter = "旧来源"

    ctl.set_view({"query": "plugin-m-002"})

    assert ctl._current_filter == "all"
    assert [p["name"] for p in ctl._matched] == ["plugin-m-002"]
    assert not ctl._active_tags and not ctl._source_filter


def test_catalog_reflows_filtered_cards_and_footer(monkeypatch):
    ctl = _new_ctl(monkeypatch)
    plugins = [{"name": f"grid-test-{i:02d}"} for i in range(19)]
    ctl._plugin_data = plugins
    ctl.set_view({"filter": "all"})
    ctl._render_plugins(plugins)

    assert len(ctl.snapshot()["matched"]) == 19, "全部列表应包含 19 个插件"

    ctl.set_view({"query": "grid-test-0"})
    matched = ctl.snapshot()["matched"]
    assert len(matched) == 10, f"搜索 grid-test-0 应命中 10 个，实际 {len(matched)}"

    ctl.set_view({"query": "grid-test-18"})
    assert ctl.snapshot()["matched"] == ["grid-test-18"]


def test_disabled_mark_tracks_changes_in_both_views(monkeypatch):
    ctl = _new_ctl(monkeypatch)
    ctl._installed_set = {"mark-test"}
    ctl._version_map = {"mark-test": "1"}
    meta = {"name": "mark-test", "version": "1"}

    for status in ("disabled", "enabled", "builtin_disabled", "builtin_enabled"):
        ctl._status_map = {"mark-test": status}
        payload = ctl._plugin_payload(meta)
        assert payload["installed"], "已安装插件 payload.installed 应为 True"
        assert payload["status"] == status, f"状态未透传: {payload['status']}"

    ctl._installed_set = set()
    ctl._status_map = {}
    payload = ctl._plugin_payload(meta)
    assert not payload["installed"]
