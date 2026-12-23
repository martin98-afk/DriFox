# -*- coding: utf-8 -*-
"""临时复现：团队会话化后会话间模型隔离"""
import pytest
from unittest.mock import MagicMock

pytestmark = pytest.mark.ui


def _wait_idle(mw, qtbot):
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)


def test_model_isolation_repro(ui_app, qtbot, tmp_path, monkeypatch):
    from app.core.team import team_manager as tm_mod
    import app.widgets.common_dialogs as dialogs_mod
    from types import SimpleNamespace

    class _FakeConfirmDialog:
        confirmed = MagicMock()
        def __init__(self, *args, **kwargs):
            pass
        def exec_(self):
            return 1

    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    _wait_idle(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    tm_mod.TeamManager.reset_instance()
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)
    agents = [SimpleNamespace(name=n, mode="all") for n in ("leader", "plan", "build", "review")]
    monkeypatch.setattr(mw.backend.agent_manager, "list_agents", lambda *a, **k: list(agents))
    monkeypatch.setattr(mw, "_schedule_initial_welcome", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_show_initial_welcome", lambda *a, **k: None)
    monkeypatch.setattr(mw, "_load_model_configs", lambda *a, **k: None)

    mw._valid_configs = {
        "cid-a": {"provider_name": "Provider A", "name": "Provider A", "模型名称": "model-a", "API_URL": "http://a"},
        "cid-b": {"provider_name": "Provider B", "name": "Provider B", "模型名称": "model-b", "API_URL": "http://b"},
    }
    mw._display_to_config_id = {}
    mw._update_model_selector_btn = MagicMock()
    mw._refresh_context_usage_indicator = MagicMock()
    mw._update_balance_display = MagicMock()
    mw._refresh_coding_plan = MagicMock()
    mw._save_current_session_to_history = MagicMock()
    mw._on_model_selected_from_popup("cid-a", "model-a")

    try:
        mw._create_new_session()
        qtbot.wait(50)
        normal_sid = mw._current_session_id
        print("NORMAL", normal_sid, "meta", mw.session_manager.get_current_session().metadata.get("model"))

        mw._handle_team_load("default-team")
        qtbot.wait(100)
        members = tmgr.get_members()
        by_agent = {m["agent_name"]: m["window_id"] for m in members}
        print("TEAM", {a: (mw.history_manager.get_session_by_session_id(s) or {}).get("metadata", {}).get("model") for a, s in by_agent.items()})

        tm._select_team_member(by_agent["plan"])
        qtbot.wait(100)
        before = mw._current_session_id
        print("BEFORE SELECT", before, mw._current_provider_name, mw._current_model_name)
        mw._on_model_selected_from_popup("cid-b", "model-b")
        qtbot.wait(50)
        rec_plan = mw.history_manager.get_session_by_session_id(by_agent["plan"])
        print("PLAN DB AFTER SELECT", (rec_plan or {}).get("metadata", {}).get("model"))

        tm._select_team_member(by_agent["review"])
        qtbot.wait(100)
        print("REVIEW UI", mw._current_provider_name, mw._current_model_name, "resolved", mw._get_session_model_config(by_agent["review"]).get("模型名称"))
        tm._select_team_member(by_agent["plan"])
        qtbot.wait(100)
        print("PLAN UI", mw._current_provider_name, mw._current_model_name, "resolved", mw._get_session_model_config(by_agent["plan"]).get("模型名称"))
        print("NORMAL RESOLVED", mw._get_session_model_config(normal_sid).get("模型名称"))
    finally:
        try:
            mw._stop_team_watcher()
        except Exception:
            pass
        for m in list(tmgr.get_members() or []):
            tmgr.leave_team(m.get("window_id", ""))
        tm_mod.TeamManager.reset_instance()
