# -*- coding: utf-8 -*-
"""临时复现：团队会话化后会话间模型隔离"""
import pytest
from PyQt5.QtCore import QObject, pyqtSignal
from unittest.mock import MagicMock

pytestmark = pytest.mark.ui


class _FakeConfirmDialog(QObject):
    confirmed = pyqtSignal()

    def __init__(self, *args, **kwargs):
        super().__init__()
        self._confirmed = False

    def exec_(self):
        self.confirmed.emit()
        return 1


def _wait_idle(mw, qtbot) -> None:
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)


def test_model_isolation_repro(ui_app, qtbot, tmp_path, monkeypatch):
    from app.core.team import team_manager as tm_mod
    from app.core.conversation.service import ConversationService
    import app.widgets.common_dialogs as dialogs_mod
    from types import SimpleNamespace

    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    _wait_idle(mw, qtbot)

    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    tm_mod.TeamManager.reset_instance()
    tmgr = tm_mod.TeamManager.get_instance()
    monkeypatch.setattr(dialogs_mod, "ConfirmDialog", _FakeConfirmDialog)

    agents = [SimpleNamespace(name=n, mode="all") for n in ("leader", "plan", "build", "review")]
    monkeypatch.setattr(mw.backend.agent_manager, "list_agents", lambda *a, **k: list(agents))

    try:
        mw._create_new_session()
        qtbot.wait(50)
        normal_sid = mw._current_session_id

        mw._valid_configs = {
            "cid-a": {"provider_name": "Provider A", "name": "Provider A", "模型名称": "model-a", "API_URL": "http://a"},
            "cid-b": {"provider_name": "Provider B", "name": "Provider B", "模型名称": "model-b", "API_URL": "http://b"},
        }
        mw._display_to_config_id = {}
        mw._on_model_selected_from_popup("cid-a", "model-a")
        mw.session_manager.get_current_session().metadata["model"]["provider_name"] = "Provider A"
        print("NORMAL", normal_sid, "meta", mw.session_manager.get_current_session().metadata.get("model"))

        mw._handle_team_load("default-team")
        qtbot.wait(100)
        members = tmgr.get_members()
        print("MEMBERS", [(m.get("agent_name"), m.get("window_id")) for m in members])
        by_agent = {m["agent_name"]: m["window_id"] for m in members}
        print("TEAM", {a: (mw.history_manager.get_session_by_session_id(s) or {}).get("metadata", {}).get("model") for a, s in by_agent.items()})

        tm._select_team_member(by_agent["plan"])
        qtbot.wait(100)
        print("BEFORE SELECT", mw._current_session_id, mw._current_provider_name, mw._current_model_name)
        cur = mw.session_manager.get_current_session()
        print("BEFORE SESSION OBJ", cur.session_id, cur.metadata.get("model"))
        mw._on_model_selected_from_popup("cid-b", "model-b")
        qtbot.wait(50)
        cur = mw.session_manager.get_current_session()
        print("AFTER SESSION OBJ", cur.session_id, cur.metadata.get("model"), "dirty", mw._session_dirty)
        mw._save_current_session_to_history()
        print("SAVED PLAN", (mw.history_manager.get_session_by_session_id(by_agent["plan"]) or {}).get("metadata", {}).get("model"))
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
        ConversationService.get_instance()
