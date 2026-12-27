# -*- coding: utf-8 -*-
"""工作区树 × 活动会话条：行身份必须按 session_id，不按 host 窗口下标。

回归背景（单窗口化后）：
- TabPanel._items 是活动会话条上的会话行，host._windows 至多只有唯一视图一项；
- 旧实现用 windows[i] 给第 i 行取项目/会话：i≥1 落到「默认项目」、
  _opened_session_id 返回空串拿错 record（新会话发起时活动条两行即错位）；
- _open_session_ids 只收窗口当前会话，活动条上其它运行中会话在历史区重复出现。
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from plugins.conversation_engine.core.conversation.activity import ActivityRow, ActivityState
from plugins.qt_frontend.widgets.activity_strip import ActivityStrip
from plugins.qt_frontend.widgets.tab_panel import PANEL_MODE_LIST, TabPanel
from plugins.qt_frontend.widgets.workspace_tree import KIND_PROJECT, KIND_SESSION, KIND_WIDGET


@pytest.fixture
def panel(qtbot):
    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
        p = TabPanel()
    p.set_mode(PANEL_MODE_LIST, persist=False)
    qtbot.addWidget(p)
    return p


def _rec(sid, title, project="项目甲", pinned=False):
    return {
        "session_id": sid,
        "title": title,
        "pinned": pinned,
        "last_time": "2026-10-12 10:00:00",
        "preview": "",
        "project": project,
        "worktree_path": "",
    }


def _row(sid, project):
    return ActivityRow(session_id=sid, state=ActivityState.RUNNING, title=sid, project=project)


def _host(history, current_sid="s2"):
    win = SimpleNamespace(
        _current_project="窗口项目",
        _current_workdir={},
        backend=SimpleNamespace(history_manager=history, memory_manager=None),
        session_manager=SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id=current_sid)),
    )
    return SimpleNamespace(_windows=[win], get_current_window=lambda: win)


def _patch_activity(monkeypatch, rows):
    from plugins.conversation_engine.core.conversation import service as service_mod

    monkeypatch.setattr(
        service_mod.ConversationService,
        "get_instance",
        classmethod(lambda cls: SimpleNamespace(activity=lambda sid: rows.get(sid))),
    )


def _collect(panel, history, host):
    with patch.object(panel, "_resolve_tab_host", return_value=host):
        return panel._collect_tree_specs()


def test_second_activity_row_keeps_its_project_and_record(panel, monkeypatch):
    history = MagicMock()
    history.get_projects.return_value = ["项目甲", "项目乙"]
    history.get_history_list.return_value = [
        _rec("s1", "旧会话", project="项目甲", pinned=True),
        _rec("s3", "历史会话", project="项目甲"),
    ]
    _patch_activity(monkeypatch, {"s1": SimpleNamespace(project="项目甲"), "s2": SimpleNamespace(project="项目乙")})
    host = _host(history, current_sid="s2")

    strip = ActivityStrip(panel)
    strip.apply("s1", _row("s1", "项目甲"))
    strip.apply("s2", _row("s2", "项目乙"))

    assert panel._item_sids == ["s1", "s2"]
    specs = _collect(panel, history, host)

    project_titles = [s.title for s in specs if s.kind == KIND_PROJECT]
    assert "默认项目" not in project_titles, f"活动行不应被归到幽灵默认项目: {project_titles}"

    widgets = {s.key: s for s in specs if s.kind == KIND_WIDGET}
    assert set(widgets) == {"tab:s1", "tab:s2"}
    widget_projects = {}
    cur = ""
    for s in specs:
        if s.kind == KIND_PROJECT:
            cur = s.title
        elif s.kind == KIND_WIDGET:
            widget_projects[s.key] = cur
    assert widget_projects == {"tab:s1": "项目甲", "tab:s2": "项目乙"}, "第 2 条活动行应留在自己的项目下"
    # record 不串：s1 的置顶记录不能套到 s2 行上
    assert (widgets["tab:s1"].record or {}).get("session_id") == "s1"
    assert (widgets["tab:s2"].record or {}).get("session_id") in (None, "")

    # 活动条会话从历史区剔除，避免「活动行 + 历史行」重复
    session_sids = [str((s.record or {}).get("session_id") or "") for s in specs if s.kind == KIND_SESSION]
    assert session_sids == ["s3"]


def test_item_sids_shift_on_activity_remove(panel):
    strip = ActivityStrip(panel)
    # 当前会话完成 → 直接移除（后台完成的未读滞留见 test_activity_strip）
    strip.set_active_session("s1")
    strip.apply("s1", _row("s1", "项目甲"))
    strip.apply("s2", _row("s2", "项目乙"))
    strip.apply("s1", None)
    assert panel._item_sids == ["s2"]
    assert len(panel._items) == 1


def test_collect_limits_worktree_probes_to_displayed_paths(panel):
    history = MagicMock()
    history.get_projects.return_value = ["项目甲"]
    history.get_history_list.return_value = [
        dict(_rec(f"s{i}", f"记录 {i}", pinned=i == 80), worktree_path=("/shared" if i < 50 else f"/root{i}"))
        for i in range(90)
    ]
    host = _host(history, current_sid="")
    with patch.object(panel, "_resolve_worktree", return_value="") as resolve:
        specs = _collect(panel, history, host)
        assert [s.key for s in specs if s.kind == KIND_SESSION][0] == "session:s80"
        assert sorted(call.args[0] for call in resolve.call_args_list) == ["/root80", "/shared"]
        # 下一次刷新重新校验，已删除的工作树不能沿用旧结果。
        _collect(panel, history, host)
        assert resolve.call_count == 4


def test_pin_change_alone_refreshes_tree(panel):
    from plugins.qt_frontend.widgets.workspace_tree import TreeNodeSpec

    rec = _rec("session", "历史")
    specs = [TreeNodeSpec("session", KIND_SESSION, "历史", record=rec)]
    with patch.object(panel, "_collect_tree_specs", return_value=specs):
        panel._rebuild_tree_layout()
        assert not panel._tree_widget._rows["session"]._pinned
        rec["pinned"] = True
        panel._rebuild_tree_layout()
        assert panel._tree_widget._rows["session"]._pinned
