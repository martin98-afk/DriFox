# -*- coding: utf-8 -*-
"""历史 Web 页「新建会话」rpc：目标项目 == 当前项目时走纯新建，不切项目。"""

from importlib import import_module
from types import SimpleNamespace

import pytest


def _page(web):
    return SimpleNamespace(_result=web.HistoryPage._result)


def _patch_api(monkeypatch, web, mapping):
    monkeypatch.setattr(web, "_api", lambda cap: mapping.get(cap))


def _mapping(calls):
    return {
        "project.read": {"current": lambda: "DriFox"},
        "project.write": {"switch": lambda project: calls.append(("switch", project)) or True},
        "session.manage": {"new": lambda: calls.append(("new",)) or True},
    }


def test_new_session_same_project_uses_session_new(monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    calls = []
    _patch_api(monkeypatch, web, _mapping(calls))

    res = web.HistoryPage.rpc_new_session(_page(web), project="DriFox")

    assert res == {"ok": True}
    assert calls == [("new",)]


def test_new_session_other_project_switches(monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    calls = []
    _patch_api(monkeypatch, web, _mapping(calls))

    res = web.HistoryPage.rpc_new_session(_page(web), project="DriFox-Servo")

    assert res == {"ok": True}
    assert calls == [("switch", "DriFox-Servo")]


def test_new_session_without_project_uses_session_new(monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    calls = []
    _patch_api(monkeypatch, web, _mapping(calls))

    res = web.HistoryPage.rpc_new_session(_page(web))

    assert res == {"ok": True}
    assert calls == [("new",)]


@pytest.mark.parametrize("value", [None, "", "   ", "__all__", " __all__ ", object()])
def test_new_session_without_single_project_filter_only_uses_session_manage(monkeypatch, value):
    web = import_module("plugins.history-manager.ui.history_web_page")
    page = _page(web)
    page._filter = value
    calls, capabilities = [], []
    mapping = _mapping(calls)
    monkeypatch.setattr(web, "_api", lambda cap: capabilities.append(cap) or mapping.get(cap))

    assert web.HistoryPage.rpc_new_session(page) == {"ok": True}
    assert capabilities == ["session.manage"]
    assert calls == [("new",)]


@pytest.mark.parametrize(
    ("filtered", "project", "expected"),
    [
        ("DriFox", "", ("new",)),
        ("DriFox-Servo", "", ("switch", "DriFox-Servo")),
        ("DriFox-Servo", "DriFox", ("new",)),
        ("DriFox", "DriFox-Servo", ("switch", "DriFox-Servo")),
    ],
)
def test_new_session_explicit_row_takes_priority_over_filter(monkeypatch, filtered, project, expected):
    web = import_module("plugins.history-manager.ui.history_web_page")
    page = _page(web)
    page._filter = filtered
    calls = []
    _patch_api(monkeypatch, web, _mapping(calls))

    assert web.HistoryPage.rpc_new_session(page, project=project) == {"ok": True}
    assert calls == [expected]


def test_new_temp_session_uses_capability(monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    calls = []
    mapping = {"session.manage": {"new_temp": lambda: calls.append(("new_temp",)) or True}}
    _patch_api(monkeypatch, web, mapping)

    res = web.HistoryPage.rpc_new_temp_session(_page(web))

    assert res == {"ok": True}
    assert calls == [("new_temp",)]


def test_new_menu_icon_keys_resolve_to_app_icons():
    """「最近」分组新建菜单的两项图标 key 必须映射到存在的应用图标。"""
    tm = import_module("plugins.history-manager.ui.tree_menu")
    from plugins.qt_frontend.utils.icon_name_map import ICON_NAME_TO_FILE

    for key in ("compose", "hourglass"):
        assert key in tm._ICONS
        assert tm._ICONS[key] in ICON_NAME_TO_FILE
