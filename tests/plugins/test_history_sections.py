"""历史侧栏的分区偏好、失败恢复和归档边界。"""

import copy
from importlib import import_module

import pytest

from plugins.extension_host.managers.plugin_config_store import PluginConfigStore


@pytest.fixture
def sidebar(monkeypatch, qtbot):
    web = import_module("plugins.history-manager.ui.history_web_page")
    stored = {}
    api = {}
    monkeypatch.setattr(web, "_api", api.get)
    monkeypatch.setattr(PluginConfigStore, "get", lambda self, plugin, key, default: copy.deepcopy(stored.get(key)))
    monkeypatch.setattr(PluginConfigStore, "set_values", lambda self, plugin, values: stored.update(values) or True)
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    return web, page, api


def test_section_preferences_restore_and_project_rename(sidebar):
    web, page, api = sidebar
    api["project.write"] = {"edit": lambda project: "新项目"}
    prefs = {
        "sections": [{"name": "发布", "id": "custom:1", "items": ["a", "project:旧项目"], "sort": "manual"}],
        "sectionOrder": ["recent", "custom:1", "pins", "projects"],
        "orders": {"project:旧项目": ["c", "b"], "recent": ["a", "b"]},
        "pinOrder": ["older", "project:其他"],
    }
    assert page.rpc_preferences(prefs)["ok"]
    assert web.HistoryPage._load_preferences() == page._preferences
    assert page.rpc_project("edit", "旧项目")["ok"]
    restored = web.HistoryPage._load_preferences()
    assert restored["sections"][0]["items"] == ["a", "project:新项目"]
    assert restored["orders"] == {"project:新项目": ["c", "b"], "recent": ["a", "b"]}
    page._update_project_placement("新项目")
    assert page._preferences["sections"][0]["items"] == ["a"]
    assert page._preferences["orders"] == {"recent": ["a", "b"]}


@pytest.mark.parametrize("failure", ["second", "save"])
def test_failed_batch_restores_original_positions(sidebar, monkeypatch, failure):
    _, page, api = sidebar
    records = [{"session_id": k, "project": "源", "pinned": True} for k in ("a", "b")]
    original = copy.deepcopy(records)

    def update(sid, **patch):
        if failure == "second" and sid == "b" and patch.get("project") == "目标":
            return False
        next(r for r in records if r["session_id"] == sid).update(patch)
        return True

    api["session.history"] = {"list": lambda *args: records}
    api["session.history.write"] = {
        "move_to_project": lambda sid, p: update(sid, project=p),
        "set_pinned": lambda sid, v: update(sid, pinned=v),
    }
    if failure == "save":
        monkeypatch.setattr(page, "_save_preferences", lambda: False)
    assert not page.rpc_place(["a", "b"], False, "目标", {"orders": {"project:目标": ["a", "b"]}})["ok"]
    assert records == original
    assert not page._preferences.get("orders")
    assert [r["project"] for r in page._history_rows()] == ["源", "源"]


def test_section_archive_rechecks_ownership_and_running_state(sidebar, monkeypatch):
    web, page, api = sidebar
    page._preferences["sections"] = [
        {"id": "custom:1", "name": "发布", "items": ["a", "project:甲"]},
        {"id": "custom:2", "name": "测试", "items": ["b"]},
    ]
    rows = [
        {"id": sid, "project": p, "pinned": sid == "p", "team": "", "state": ""}
        for sid, p in [("a", "乙"), ("b", "甲"), ("p", "甲"), ("c", "甲"), ("d", "甲"), ("e", "乙")]
    ]
    archived = []
    api["session.history.write"] = {"archive": lambda sid: archived.append(sid) or True}
    monkeypatch.setattr(page, "_history_rows", lambda: rows)

    def confirm(parent, title, prompt, *args):
        assert "3 条" in prompt
        rows[3]["state"] = "streaming"
        return web.QMessageBox.Yes

    monkeypatch.setattr(web.QMessageBox, "question", confirm)
    assert page.rpc_archive_section("custom:1")["ok"]
    assert archived == ["a", "d"]
