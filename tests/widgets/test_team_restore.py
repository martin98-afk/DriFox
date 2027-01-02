# -*- coding: utf-8 -*-
"""历史面板团队恢复逻辑测试

覆盖：
1. tab_manager_window._resolve_tab_team_id：run_id 优先、回落 team_name、非团队空
2. 现行历史页团队合并条目的恢复操作、成员展开和增量刷新（F6 回归）
3. main_widget._on_team_restore_requested：按 run_id 收集会话、创建窗口、
   注入恢复数据、join_team（mock 窗口创建与 history_manager）
"""

import sys

import pytest
from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QApplication, QLabel

from tests.main_window_source import method_module
from tests.widgets.history_web_harness import history as history



def _mock_history():
    from unittest.mock import MagicMock
    from plugins.storage_backend.utils.history_manager import HistoryManager

    manager = MagicMock()
    manager.frontend_team_restore_snapshot.side_effect = lambda run_id: HistoryManager.frontend_team_restore_snapshot(manager, run_id)
    return manager


def _ensure_qapp():
    """确保 QApplication 可用"""
    return QApplication.instance() or QApplication(sys.argv)



def _history_samples():
    """构造含团队/非团队字段的历史会话样例"""
    return [
        # run-1 团队：build + plan 两个角色
        {
            "session_id": "s1",
            "title": "团队会话1",
            "last_time": "2026-01-01 10:00:00",
            "team_run_id": "run-1",
            "team_name": "dev-team",
            "agent_name": "build",
        },
        {
            "session_id": "s2",
            "title": "团队会话2",
            "last_time": "2026-01-02 10:00:00",
            "team_run_id": "run-1",
            "team_name": "dev-team",
            "agent_name": "plan",
        },
        # run-2 团队：单独 build
        {
            "session_id": "s3",
            "title": "团队会话3",
            "last_time": "2026-01-03 10:00:00",
            "team_run_id": "run-2",
            "team_name": "qa-team",
            "agent_name": "build",
        },
        # 非团队会话（无 run_id）→ 不进分组
        {
            "session_id": "s4",
            "title": "普通会话",
            "last_time": "2026-01-04 10:00:00",
            "team_run_id": "",
            "team_name": "",
            "agent_name": "",
        },
        # 老团队会话（agent_name 空）→ 不参与角色胶囊
        {
            "session_id": "s5",
            "title": "旧团队会话",
            "last_time": "2026-01-05 10:00:00",
            "team_run_id": "run-3",
            "team_name": "legacy-team",
            "agent_name": "",
        },
    ]



def _team_entry(run_id="run-9", agents=("build",)):
    """构造数据层团队合并条目（M4 新格式：merge_team=True 轻量条目）"""
    return {
        "team_run_id": run_id,
        "team_name": "dev",
        "agent_names": list(agents),
        "member_count": len(agents),
        "message_count": len(agents),
        "team_merged": True,
        "session_id": f"{run_id}-latest",
        "last_time": "2026-01-01 10:00:00",
        "preview": "团队首问",
        "members": [
            {
                "session_id": f"{run_id}-{a}",
                "title": f"{a} 会话",
                "agent_name": a,
                "last_time": "2026-01-01 10:00:00",
            }
            for a in agents
        ],
    }

def _record_restore_creates(win):
    """记录恢复结果：复用既有会话的 join_team + 快照补建的新成员。

    新恢复语义 = 复用既有成员会话（join_team）而非一律新建；快照里
    无历史会话的成员才走 _create_team_member_session 补建。
    """
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    created = []
    try:
        tm = win._get_team_manager.return_value
    except Exception:
        tm = None

    def _fake_join(window_id="", agent_name="", *args, **kwargs):
        entry = {
            "agent_name": agent_name or kwargs.get("agent_name", ""),
            "run_id": kwargs.get("run_id", ""),
            "team_label": kwargs.get("team_label", ""),
            "model_profile": kwargs.get("model_profile", ""),
            "session_id": str(window_id or ""),
            "initial_messages": [],
        }
        try:
            sessions = win.history_manager.get_team_sessions_by_run_id.return_value or []
            match = next(
                (s for s in sessions if str(s.get("session_id") or "") == entry["session_id"]),
                None,
            )
            if match is not None:
                entry["title"] = match.get("title") or match.get("name") or ""
                entry["project"] = match.get("project") or ""
                entry["initial_messages"] = win.history_manager.get_session_messages(entry["session_id"])
        except Exception:
            pass
        created.append(entry)

    if tm is not None:
        tm.join_team.side_effect = _fake_join

    def _fake_create(agent_name, **kwargs):
        created.append(
            {
                "agent_name": agent_name,
                "initial_messages": list(kwargs.get("initial_messages") or []),
                **kwargs,
            }
        )
        return SimpleNamespace(
            session_id=f"new-sess-{len(created)}",
            messages=list(kwargs.get("initial_messages") or []),
        )

    win._create_team_member_session = MagicMock(side_effect=_fake_create)
    return created

class TestResolveTabTeamId:
    def test_team_run_id_priority(self):
        """有 run_id 时优先用 run_id 分组"""
        from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

        class _Win:
            _team_agent_name = "build"
            _team_run_id = "run-x"
            _team_name = "dev-team"

        assert TabManagerWindow._resolve_tab_team_id(_Win()) == "run-x"

    def test_fallback_to_team_name(self):
        """老窗口无 run_id 回落 team_name"""
        from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

        class _Win:
            _team_agent_name = "build"
            _team_run_id = ""
            _team_name = "dev-team"

        assert TabManagerWindow._resolve_tab_team_id(_Win()) == "dev-team"

    def test_non_team_returns_empty(self):
        """非团队窗口返回空串（留在独立区）"""
        from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

        class _Win:
            _team_agent_name = ""
            _team_run_id = ""
            _team_name = ""

        assert TabManagerWindow._resolve_tab_team_id(_Win()) == ""


class TestHistoryCardTeamGroups:
    def test_signal_exists(self, history):
        """视图同时提供恢复按钮和右键恢复入口，绑定到同一团队 RPC。"""
        history.refresh([_team_entry()])
        assert callable(history.page.rpc_team)
        assert history.js("!!button(row('history').querySelector('.chat-actions'),'恢复团队')")
        history.js("chatMenu(team(),row('history')._item)")
        [(method, menu)] = history.js("calls.splice(0)")
        assert method == "menu"
        restore = next(item for item in menu["items"] if item and item["label"] == "恢复整个团队")
        history.emit("menu-choice", {"id": menu["id"], "index": restore["index"]})
        assert history.js("calls") == [["team", {"action": "restore", "run_id": "run-9"}]]

    def test_team_group_card_emits_restore(self, history):
        history.refresh([_team_entry()])
        captured = []
        history.api["team.session"] = {"restore": lambda run_id: captured.append(run_id) or True}
        result = history.dispatch("button(row('history').querySelector('.chat-actions'),'恢复团队').click()")
        assert result["ok"]
        assert captured == ["run-9"]

    def test_team_group_card_update_group_refreshes_members(self, history):
        """已展开的团队刷新时，人数、成员行和可点击成员要一起增减。"""
        history.refresh([_team_entry()])
        history.js("""
            const count = () => team().querySelector('.member-count').textContent;
            const names = () => nodes().filter(n=>n._item.kind==='member' && n._item.zone==='recent')
                .map(n=>n._parts.b.textContent);
        """)
        assert history.js("count()") == "1 人"
        assert history.js("names()") == []
        assert history.js("team().click(); names()") == ["build"]
        history.refresh([_team_entry("run-9", ["build", "plan", "review"])])
        assert history.js("count()") == "3 人"
        assert history.js("names()") == ["build", "plan", "review"]
        history.refresh([_team_entry()])
        assert history.js("count()") == "1 人"
        assert history.js("names()") == ["build"]
        assert list(history.page._member_lookup) == ["run-9-build"]


class TestTeamRestoreLogic:
    def test_restore_collects_by_run_id(self):
        """恢复按 run_id 收集成员会话 → 重新登记原成员会话（复用原 run，不建新团队）。"""
        _ensure_qapp()
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            s for s in _history_samples() if s["team_run_id"] == "run-1"
        ]
        win.history_manager.get_session_messages.side_effect = lambda sid: [{"role": "user", "content": sid}]
        win._get_team_manager = MagicMock()
        tm = MagicMock()
        tm.get_template.return_value = {"name": "dev-team"}
        win._get_team_manager.return_value = tm
        created = _record_restore_creates(win)

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")

        # 2 个成员会话（build s1 + plan s2）原样复用，归属原 run_id
        assert len(created) == 2, f"应恢复 2 个成员会话，实际 {len(created)}"
        assert sorted(c["agent_name"] for c in created) == ["build", "plan"]
        assert sorted(c["session_id"] for c in created) == ["s1", "s2"], "必须复用既有 session_id"
        assert {c["run_id"] for c in created} == {"run-1"}, "必须复用原 run_id"
        for c in created:
            assert c["initial_messages"], "既有会话消息仍在历史中"
            assert c["project"] is not None
        tm.rebuild_team_members_snapshot.assert_called_once()
        snap_entries = tm.rebuild_team_members_snapshot.call_args.args[0]
        assert len(snap_entries) == 2, "快照应含 2 个恢复成员（成员 id = 原 session_id）"
        for entry in snap_entries:
            assert entry[2] == "run-1", f"快照 run_id 应为原 run_id，实际: {entry[2]!r}"

    def test_restore_reuses_original_run_id_regardless_of_existing(self):
        """恢复复用目标团队自己的 run_id，不受其它团队新 run_id 影响。"""
        _ensure_qapp()
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            s for s in _history_samples() if s["team_run_id"] == "run-1"
        ]
        win.history_manager.get_session_messages.side_effect = lambda sid: [{"role": "user", "content": sid}]
        win._get_team_manager = MagicMock()
        tm = MagicMock()
        tm.get_team_run_id.return_value = "fresh-run-1"
        win._get_team_manager.return_value = tm
        created = _record_restore_creates(win)

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")

        assert len(created) == 2, "应恢复 2 个成员会话"
        for c in created:
            assert c["run_id"] == "run-1", f"恢复必须复用目标 run_id，实际 {c['run_id']!r}"
            assert c["run_id"] != "fresh-run-1", "不得套用其它团队 run_id"
        tm.start_team_run.assert_not_called()

    def test_restore_dedups_by_agent_keeps_latest(self):
        """恢复按 agent_name 去重：同角色多轮只恢复最新一条（无快照时），空消息 agent 照常恢复。"""
        _ensure_qapp()
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {
                "session_id": "s-build-old", "title": "build 旧", "last_time": "2026-01-01 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "build",
            },
            {
                "session_id": "s-build-new", "title": "build 新", "last_time": "2026-01-02 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "build",
            },
            {
                "session_id": "s-plan", "title": "plan", "last_time": "2026-01-03 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "plan",
            },
            {
                "session_id": "s-review", "title": "review 无消息", "last_time": "2026-01-04 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "review",
            },
        ]
        win.history_manager.get_session_messages.side_effect = lambda sid: (
            [{"role": "user", "content": sid}] if sid != "s-review" else []
        )
        win._get_team_manager = MagicMock()
        tm = MagicMock()
        win._get_team_manager.return_value = tm
        created = _record_restore_creates(win)

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")

        # 3 个 agent（build 去重为 1 + plan + review）→ 3 个成员会话
        assert len(created) == 3, f"应创建 3 个成员会话（build 去重），实际 {len(created)}"
        agent_names = sorted(c["agent_name"] for c in created)
        assert agent_names == ["build", "plan", "review"], f"agent 集合错误: {agent_names}"
        # build 取最新会话（标题来自旧记录标题）
        build = next(c for c in created if c["agent_name"] == "build")
        assert build["title"] == "build 新", "build 应取 last_time 最新会话"
        # 空消息 agent 也恢复（消息为空）
        review = next(c for c in created if c["agent_name"] == "review")
        assert not review["initial_messages"], "空消息成员 initial_messages 应为空"

    def test_restore_uses_team_name_from_session(self):
        """恢复成员会话 team_label 用会话记录 team_name（不 set_template 篡改模板）。"""
        _ensure_qapp()
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {
                "session_id": "s1", "title": "团队会话1", "last_time": "2026-01-01 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "build",
                "project": "proj-x",
            }
        ]
        win.history_manager.get_session_messages.side_effect = lambda sid: [{"role": "user", "content": sid}]
        win._get_team_manager = MagicMock()
        tm = MagicMock()
        win._get_team_manager.return_value = tm
        created = _record_restore_creates(win)

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")

        assert len(created) == 1
        assert created[0]["team_label"] == "dev-team", "恢复成员会话团队名应来自会话记录"
        tm.set_template.assert_not_called()
        assert created[0]["project"] == "proj-x", "project 应透传旧会话记录"

    @pytest.mark.parametrize("connected", [False, True])
    def test_save_current_session_passes_team_kwargs(self, connected, local_session_client):
        """逐轮保存使用会话自身的团队元数据，普通会话不写入团队字段。"""
        _ensure_qapp()
        from copy import deepcopy
        from unittest.mock import MagicMock

        from plugins.session_backend.core.conversation.chat_session import ChatSession
        from plugins.tool_backend.team.team_manager import set_session_team_meta
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._team_run_id = "stale-run"
        win._current_project = "默认项目"
        win._get_current_worktree_path.return_value = ""
        win._get_team_members_snapshot_json.return_value = "[]"
        client, backend = local_session_client
        win.backend = client if connected else None
        backend._history_manager = win.history_manager
        backend._session_manager = MagicMock()
        for name in (
            "_write_session_history",
            "_persist_authority",
            "_team_kwargs_for_session",
            "_session_has_history_to_save",
        ):
            setattr(win, name, getattr(OpenAIChatToolWindow, name).__get__(win))
        win._api_usage_kwargs = OpenAIChatToolWindow._api_usage_kwargs
        win._persistable_session_metadata = OpenAIChatToolWindow._persistable_session_metadata
        for sid in ("team", "plain"):
            session = ChatSession(messages=[{"role": "user", "content": "hi"}])
            session.session_id = sid
            if sid == "team":
                set_session_team_meta(session, run_id="run-rid", name="dev-team", agent="build")
            source = ChatSession(messages=[{"role": "user", "content": "后端原文"}])
            source.session_id = sid
            source.metadata.update(deepcopy(session.metadata))
            backend._session_manager.get_current_session.return_value = source
            backend._session_manager.get_all_sessions.return_value = [source]
            win._current_session_id = sid
            win._session_dirty = True
            win.session_manager.get_current_session.return_value = session
            OpenAIChatToolWindow._save_current_session_to_history(win)
            args, kwargs = win.history_manager.update_session_by_id.call_args
            assert args[0] == sid
            assert args[1] == (source.messages if connected else session.messages)
            assert not win._session_dirty
            if sid == "team":
                assert kwargs["team_run_id"] == "run-rid"
                assert kwargs["team_name"] == "dev-team"
                assert kwargs["agent_name"] == "build"
                assert kwargs["team_members"] == "[]"
            else:
                assert not {"team_run_id", "team_name", "agent_name", "team_members"}.intersection(kwargs)

    def test_create_branched_session_passes_project(self):
        """F2/L4 回归：_create_branched_session 支持 project 透传并同步窗口/backend。

        历史会话"无法加载"的根因之一：恢复时 project 未透传导致会话归属
        漂移。此处验证 project 参数生效、无 project 时回落当前项目。
        """
        _ensure_qapp()
        from unittest.mock import MagicMock

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win._is_streaming = False
        win.backend = MagicMock()
        win.backend.engine_state = MagicMock()
        win.backend.tool_resources = MagicMock()
        win._cache_current_session_cards = MagicMock()
        win._batch_cards = []
        win._message_batch = []
        win._clear_chat_area = MagicMock()
        win._display_current_session = MagicMock()
        win._load_agent_list = MagicMock()
        win._virtual_scroll_timer = MagicMock()
        win._virtual_scroll_timer.stop = MagicMock()
        win.title_edit = MagicMock()
        win.node_preview = MagicMock()
        win.node_preview.clear_nodes = MagicMock()
        win.input_area = MagicMock()
        win.input_area.setFixedHeight = MagicMock()
        win._current_project = "旧项目"
        win.backend.create_session.return_value = MagicMock()
        win.backend.create_session.return_value.messages = []
        win.backend.create_session.return_value.session_id = "new-sid"
        win.backend.create_session.return_value.metadata = {}

        OpenAIChatToolWindow._create_branched_session(
            win, [{"role": "user", "content": "hi"}], "分支", project="proj-x"
        )

        # project 透传生效：metadata + 窗口 + backend 同步
        assert win.backend.create_session.return_value.metadata["project"] == "proj-x"
        assert win._current_project == "proj-x"
        win.backend.tool_resources.set_current_project.assert_called_once_with("proj-x")

        # 无 project（空串）→ 回落当前项目（重置 _current_project 模拟新窗口）
        win._current_project = "旧项目"
        OpenAIChatToolWindow._create_branched_session(win, [{"role": "user", "content": "hi"}], "分支2", project="")
        assert win.backend.create_session.return_value.metadata["project"] == "旧项目", (
            "空 project 应回落 _current_project"
        )

    def test_create_branch_commits_messages_without_inheriting_team(self):
        """有消息的分支立即提交变更，来源会话的团队身份不随分支复制。"""
        _ensure_qapp()
        from unittest.mock import MagicMock

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        def _make_win(team_run_id: str):
            win = MagicMock()
            win._is_destroyed = False
            win._is_streaming = False
            win._team_run_id = team_run_id
            win._session_dirty = False
            win.backend = MagicMock()
            win.backend.engine_state = MagicMock()
            win.backend.tool_resources = MagicMock()
            win._cache_current_session_cards = MagicMock()
            win._batch_cards = []
            win._message_batch = []
            win._clear_chat_area = MagicMock()
            win._display_current_session = MagicMock()
            win._load_agent_list = MagicMock()
            win._virtual_scroll_timer = MagicMock()
            win._virtual_scroll_timer.stop = MagicMock()
            win.title_edit = MagicMock()
            win.node_preview = MagicMock()
            win.node_preview.clear_nodes = MagicMock()
            win.input_area = MagicMock()
            win.input_area.setFixedHeight = MagicMock()
            win._current_project = "默认项目"
            win.backend.create_session.return_value = MagicMock()
            win.backend.create_session.return_value.messages = []
            win.backend.create_session.return_value.session_id = "new-sid"
            win.backend.create_session.return_value.metadata = {}
            win._commit_message_change = OpenAIChatToolWindow._commit_message_change.__get__(win)
            win.history_manager.writes_message_log = True
            return win

        for run_id in ("run-x", ""):
            win = _make_win(run_id)
            OpenAIChatToolWindow._create_branched_session(win, [{"role": "user", "content": "hi"}], "分支")
            win._restore_normal_session_context.assert_called_once_with()
            assert "team" not in win.backend.create_session.return_value.metadata
            assert win._session_dirty is True
            win._save_current_session_to_history.assert_called_once_with()

    def test_restore_duplicate_role_members_with_snapshot(self):
        """同角色多成员（快照含多个同 agent 成员）恢复时各建独立成员会话。"""
        _ensure_qapp()
        import json as _json
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        snap = _json.dumps(
            [
                {"agent_name": "build", "window_id": "win_02"},
                {"agent_name": "build", "window_id": "win_03"},
                {"agent_name": "plan", "window_id": "win_01"},
                {"agent_name": "review", "window_id": "win_04"},
            ],
            ensure_ascii=False,
        )
        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {
                "session_id": "s-build-old", "title": "build 旧", "last_time": "2026-01-01 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "build", "team_members": snap,
            },
            {
                "session_id": "s-build-new", "title": "build 新", "last_time": "2026-01-02 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "build", "team_members": snap,
            },
            {
                "session_id": "s-plan", "title": "plan 会话", "last_time": "2026-01-03 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "plan", "team_members": snap,
            },
        ]
        win.history_manager.get_session_messages.side_effect = lambda sid: (
            [{"role": "user", "content": sid}] if sid else []
        )
        win._get_team_manager = MagicMock()
        tm = MagicMock()
        win._get_team_manager.return_value = tm
        created = _record_restore_creates(win)

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")

        assert len(created) == 4, f"应恢复 4 个成员会话（2 build + plan + review），实际 {len(created)}"
        build_items = [c for c in created if c["agent_name"] == "build"]
        assert len(build_items) == 2, "同角色 build 应恢复 2 个独立成员会话"
        assert {c["title"] for c in build_items} == {"build 旧", "build 新"}, "build 两条会话各分配一条"
        plan = next(c for c in created if c["agent_name"] == "plan")
        assert plan["title"] == "plan 会话"
        review = next(c for c in created if c["agent_name"] == "review")
        assert not review["initial_messages"], "快照成员无会话记录 → 空会话"
        snap_entries = tm.rebuild_team_members_snapshot.call_args.args[0]
        assert len(snap_entries) == 4, "重建快照应含 4 个新成员会话"

    def test_restore_same_agent_window_two_rounds_takes_latest(self):
        """同角色同成员多轮会话只恢复一条（取 last_time 最新）；成员数按快照计。"""
        _ensure_qapp()
        import json as _json
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        snap = _json.dumps(
            [{"agent_name": "build", "window_id": "win_02"}, {"agent_name": "plan", "window_id": "win_01"}],
            ensure_ascii=False,
        )
        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {
                "session_id": "s-build-old", "title": "build 首轮", "last_time": "2026-01-01 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "build", "team_members": snap,
            },
            {
                "session_id": "s-build-new", "title": "build 次轮", "last_time": "2026-01-02 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "build", "team_members": snap,
            },
            {
                "session_id": "s-plan", "title": "plan 会话", "last_time": "2026-01-03 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "plan", "team_members": snap,
            },
        ]
        win.history_manager.get_session_messages.side_effect = lambda sid: (
            [{"role": "user", "content": sid}] if sid else []
        )
        win._get_team_manager = MagicMock()
        tm = MagicMock()
        win._get_team_manager.return_value = tm
        created = _record_restore_creates(win)

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")

        build_items = [c for c in created if c["agent_name"] == "build"]
        assert len(build_items) == 1, f"同角色同成员两轮应只恢复 1 个，实际 {len(build_items)}"
        assert build_items[0]["title"] == "build 次轮", "应取 last_time 最新会话"
        assert len([c for c in created if c["agent_name"] == "plan"]) == 1
        assert len(created) == 2, "总恢复数 = build×1 + plan×1"

    def test_restore_template_agents_not_duplicated(self):
        """模板 agents（无 wid）不得与快照成员重复恢复（每角色恰好 1 个）。"""
        _ensure_qapp()
        import json as _json
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        snap = _json.dumps(
            [
                {"agent_name": "build", "window_id": ""},
                {"agent_name": "plan", "window_id": ""},
                {"agent_name": "review", "window_id": ""},
                {"agent_name": "build", "window_id": "win_01"},
                {"agent_name": "plan", "window_id": "win_02"},
                {"agent_name": "review", "window_id": "win_03"},
            ],
            ensure_ascii=False,
        )
        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {
                "session_id": "s-build", "title": "build 会话", "last_time": "2026-01-02 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "build", "team_members": snap,
            },
            {
                "session_id": "s-plan", "title": "plan 会话", "last_time": "2026-01-03 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "plan", "team_members": snap,
            },
            {
                "session_id": "s-review", "title": "review 会话", "last_time": "2026-01-04 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "review", "team_members": snap,
            },
        ]
        win.history_manager.get_session_messages.side_effect = lambda sid: (
            [{"role": "user", "content": sid}] if sid else []
        )
        win._get_team_manager = MagicMock()
        tm = MagicMock()
        win._get_team_manager.return_value = tm
        created = _record_restore_creates(win)

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")

        assert len(created) == 3, f"模板 agents 不应重复恢复，应 3 个，实际 {len(created)}"
        agent_names = sorted(c["agent_name"] for c in created)
        assert agent_names == ["build", "plan", "review"], f"恢复 agent 集合: {agent_names}"
        from collections import Counter

        counts = Counter(c["agent_name"] for c in created)
        assert all(v == 1 for v in counts.values()), f"各 agent 应恰好 1 个: {counts}"

    def test_restore_template_role_without_member_still_created(self):
        """模板角色无实际成员（无 wid 记录）时仍兜底恢复 1 个成员会话。"""
        _ensure_qapp()
        import json as _json
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        snap = _json.dumps(
            [
                {"agent_name": "build", "window_id": ""},
                {"agent_name": "plan", "window_id": ""},
                {"agent_name": "review", "window_id": ""},
                {"agent_name": "build", "window_id": "win_01"},
            ],
            ensure_ascii=False,
        )
        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {
                "session_id": "s-build", "title": "build 会话", "last_time": "2026-01-02 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "build", "team_members": snap,
            }
        ]
        win.history_manager.get_session_messages.side_effect = lambda sid: (
            [{"role": "user", "content": sid}] if sid else []
        )
        win._get_team_manager = MagicMock()
        tm = MagicMock()
        win._get_team_manager.return_value = tm
        created = _record_restore_creates(win)

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")

        assert len(created) == 3, f"build(有成员) + plan/review(模板兜底) 应 3 个，实际 {len(created)}"
        agent_names = sorted(c["agent_name"] for c in created)
        assert agent_names == ["build", "plan", "review"], f"恢复 agent 集合: {agent_names}"

    def test_restore_two_rounds_window_count_stable(self):
        """恢复 → 再次恢复，成员数恒定不膨胀（模板 agents 不与快照成员重复）。"""
        _ensure_qapp()
        import json as _json
        from collections import Counter
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        def _build_sessions(team_members_snap):
            snap_str = _json.dumps(team_members_snap, ensure_ascii=False)
            return [
                {
                    "session_id": f"s-{agent}-{i}",
                    "title": f"{agent} 会话",
                    "last_time": f"2026-01-0{i} 10:00:00",
                    "team_run_id": "run-1",
                    "team_name": "dev-team",
                    "agent_name": agent,
                    "team_members": snap_str,
                }
                for i, agent in enumerate(["build", "plan", "review"], start=1)
            ]

        template_agents = [
            {"agent_name": "build", "window_id": ""},
            {"agent_name": "plan", "window_id": ""},
            {"agent_name": "review", "window_id": ""},
        ]

        def _run_restore(sessions_snap_members):
            win = MagicMock()
            win._is_destroyed = False
            win.history_manager = _mock_history()
            win.history_manager.get_team_sessions_by_run_id.return_value = _build_sessions(
                sessions_snap_members
            )
            win.history_manager.get_session_messages.side_effect = lambda sid: (
                [{"role": "user", "content": sid}] if sid else []
            )
            win._get_team_manager = MagicMock()
            tm = MagicMock()
            win._get_team_manager.return_value = tm
            created = _record_restore_creates(win)
            with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
                OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")
            return created

        initial_snap = template_agents + [
            {"agent_name": "build", "window_id": "win_01"},
            {"agent_name": "plan", "window_id": "win_02"},
            {"agent_name": "review", "window_id": "win_03"},
        ]

        r1 = _run_restore(initial_snap)
        assert len(r1) == 3, f"第一轮应 3 个，实际 {len(r1)}"
        assert all(v == 1 for v in Counter(c["agent_name"] for c in r1).values())

        rebuilt_snap = template_agents + [
            {"agent_name": c["agent_name"], "window_id": f"win_{10 + i}"} for i, c in enumerate(r1)
        ]
        r2 = _run_restore(rebuilt_snap)
        assert len(r2) == 3, f"第二轮应仍 3 个（不累积），实际 {len(r2)}"

        rebuilt_snap2 = template_agents + [
            {"agent_name": c["agent_name"], "window_id": f"win_{20 + i}"} for i, c in enumerate(r2)
        ]
        r3 = _run_restore(rebuilt_snap2)
        assert len(r3) == 3, f"第三轮应仍 3 个（恒定），实际 {len(r3)}"

    def test_restore_empty_run_id_returns_early(self):
        """场景5：team_run_id 为空 → 恢复守卫直接返回，不建窗。

        非团队会话（run_id=""）不应触发合并/恢复链路：_on_team_restore_requested
        首行守卫 `if not run_id: return`，不查询历史、不调任何团队接口。
        """
        _ensure_qapp()
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win._get_team_manager = MagicMock()

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "")

        win.history_manager.get_team_sessions_by_run_id.assert_not_called()  # 空 run_id 不应查询会话
        win._get_team_manager.assert_not_called()  # 空 run_id 不应触发 TeamManager
        win._create_team_member_session.assert_not_called()  # 空 run_id 不应创建成员会话


class TestTeamRestoreIndependence:
    """M1' 恢复路径重构：恢复 = 独立新团队，不解散现有团队。

    覆盖：
    - 恢复路径**不**调用 disband（独立新团队，保留现有团队不动）
    - 恢复路径**不**复用现有 run_id，而是直接生成 UUID（新团队框）
    - 现有团队 JSON 顶层 run_id 保持不变（不影响后续 /team --join）
    - _join_new_window_for_template 恢复路径参数：
      track_arrange=False 不递减 _pending_arrange_count，
      keep_team_name=True 保留会话记录团队名
    """

    def test_restore_does_not_disband_existing_team(self):
        """恢复路径不再解散现有团队（多团队并存）。"""
        _ensure_qapp()
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {
                "session_id": "s1",
                "title": "t",
                "last_time": "2026-01-01 10:00:00",
                "team_run_id": "run-1",
                "team_name": "dev-team",
                "agent_name": "build",
            }
        ]
        win.history_manager.get_session_messages.return_value = [{"role": "user", "content": "x"}]
        win._get_team_manager = MagicMock()
        tm = MagicMock()
        # 即使有现有 run_id，恢复路径也不复用
        tm.get_team_run_id.return_value = "existing-run"
        tm.start_team_run.return_value = "unused"
        win._get_team_manager.return_value = tm
        win._card_manager = MagicMock()
        # 旧 disband 方法已删除——若有人引用它会抛 AttributeError
        win._disband_current_team_for_restore = MagicMock()

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")

        # 不应再调用 disband（多团队并存：保留现有团队）
        win._disband_current_team_for_restore.assert_not_called()
        # 不复用现有 run_id、不调 start_team_run（避免改 team.json 顶层 run_id）
        tm.get_team_run_id.assert_not_called()
        tm.start_team_run.assert_not_called()

    def test_restore_reuses_original_run_id(self):
        """恢复复用团队自身 run_id，不被其它团队顶层 run_id 替换。"""
        _ensure_qapp()
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {
                "session_id": "s1", "title": "t", "last_time": "2026-01-01 10:00:00",
                "team_run_id": "run-1", "team_name": "dev-team", "agent_name": "build",
            }
        ]
        win.history_manager.get_session_messages.return_value = [{"role": "user", "content": "x"}]
        win._get_team_manager = MagicMock()
        tm = MagicMock()
        tm.get_team_run_id.return_value = "existing-run"
        win._get_team_manager.return_value = tm
        created = _record_restore_creates(win)

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")

        assert created, "恢复必须登记既有成员会话"
        for c in created:
            assert c["run_id"] == "run-1", f"恢复必须复用原 run_id，实际: {c['run_id']!r}"
            assert c["run_id"] != "existing-run", "不得套用其它团队顶层 run_id"
        tm.start_team_run.assert_not_called()
        if tm.rebuild_team_members_snapshot.called:
            entries_arg = tm.rebuild_team_members_snapshot.call_args.args[0]
            for entry in entries_arg:
                assert entry[2] == "run-1", f"快照 run_id 应为原 run_id，实际: {entry[2]!r}"

class TestTeamMergedCard:
    """M4 UI 层：团队合并条目卡片 + 混排渲染 + 归档链路 + 成员进入会话"""

    def _merged_entry(self, run_id="run-9", preview="首问内容", members=None):
        """构造数据层合并条目（含 members）"""
        if members is None:
            members = [
                {
                    "session_id": "s1",
                    "title": "build 会话",
                    "agent_name": "build",
                    "last_time": "2026-01-01 10:00:00",
                },
                {
                    "session_id": "s2",
                    "title": "plan 会话",
                    "agent_name": "plan",
                    "last_time": "2026-01-02 10:00:00",
                },
            ]
        return {
            "team_run_id": run_id,
            "team_name": "dev",
            "agent_names": ["build", "plan"],
            "member_count": 2,
            "message_count": 3,
            "team_merged": True,
            "session_id": "s-latest",
            "last_time": "2026-01-02 10:00:00",
            "preview": preview,
            "members": members,
        }

    def test_card_click_toggles_expand_not_restore(self, history):
        history.refresh([self._merged_entry()])
        history.js("team().click()")
        assert history.js("row('history')._item.opened") is True
        assert history.js("!!row('member')")
        history.js("team().click()")
        assert history.js("row('history')._item.opened") is False
        assert not history.js("!!row('member')")
        assert history.js("calls") == []

    def test_card_expand_shows_member_rows(self, history):
        history.refresh([self._merged_entry()])
        selected = []
        history.api["team.session"] = {"enter_member": lambda member, **kw: selected.append(member) or True}
        history.js("team().click()")
        for sid, title in (("s1", "build 会话"), ("s2", "plan 会话")):
            assert history.js(f"row('member','{sid}')._parts.b.getAttribute('aria-description')") == title
        result = history.dispatch("row('member','s1')._parts.b.click()")
        assert result["ok"] and len(selected) == 1
        assert selected[0]["session_id"] == "s1"

    def test_card_expand_shows_window_id_suffix_for_same_role(self, history):
        """同角色多窗口要以短后缀区分，仍以原始角色名恢复成员。"""
        members = [
            {
                "session_id": "s1",
                "title": "build 初版",
                "agent_name": "build",
                "window_id": "win_02",
                "last_time": "2026-01-01 10:00:00",
            },
            {
                "session_id": "s2",
                "title": "build 二版",
                "agent_name": "build",
                "window_id": "win_03",
                "last_time": "2026-01-02 10:00:00",
            },
            {
                "session_id": "s3",
                "title": "plan 会话",
                "agent_name": "plan",
                "last_time": "2026-01-03 10:00:00",
            },
        ]
        history.refresh([self._merged_entry(members=members)])
        history.js("team().click()")
        for sid, name, title in (
            ("s1", "build·w02", "build 初版"),
            ("s2", "build·w03", "build 二版"),
            ("s3", "plan", "plan 会话"),
        ):
            assert history.js(f"row('member','{sid}')._parts.b.textContent") == name
            assert history.js(f"row('member','{sid}')._parts.b.getAttribute('aria-description')") == title
        assert history.page._member_lookup["s1"]["agent_name"] == "build"

    def test_existing_suffix_and_single_member_are_preserved(self, history):
        members = [
            {"agent_name": "build·w02", "window_id": "win_02", "session_id": "s1"},
            {"agent_name": "build", "window_id": "win_03", "session_id": "s2"},
            {"agent_name": "plan", "window_id": "win_04", "session_id": "s3"},
        ]
        history.refresh([self._merged_entry(members=members)])
        assert history.js("state.rows[0].members.map(m=>m.name)") == ["build·w02", "build·w03", "plan"]

    def test_archive_button_emits_archive_requested(self, history):
        history.refresh([self._merged_entry()])
        captured = []
        history.api["team.session"] = {"archive": lambda run_id: captured.append(run_id) or True}
        result = history.dispatch("button(row('history').querySelector('.chat-actions'),'归档团队').click()")
        assert result["ok"]
        assert captured == ["run-9"]

    def test_preview_shows_first_question(self, history):
        history.refresh([self._merged_entry(preview="首问：实现登录")])
        history.js("previewRow = row('history'); showSessionPreview()")
        [(method, payload)] = history.js("calls")
        assert method == "session_preview"
        assert payload["row"]["desc"] == "首问：实现登录"
        assert history.js("team().getAttribute('aria-description')") == "首问：实现登录"

    def test_mixed_render_queue_places_team_card_inline(self, history):
        merged = self._merged_entry()
        merged["last_time"] = "2026-01-05 10:00:00"
        normal = {
            "session_id": "normal-1",
            "title": "普通会话",
            "last_time": "2026-01-05 09:00:00",
            "message_count": 2,
            "preview": "hi",
        }
        history.refresh([merged, normal])
        assert history.js("nodes().filter(n=>n._item.zone==='recent').map(n=>[n._item.team,n._item.id])") == [
            ["run-9", "run-9:默认项目"],
            ["", "normal-1"],
        ]

    def test_on_team_archive_requested_archives_members(self):
        """B-4：main_widget 归档槽收集成员 → archive_sessions_by_run_id。"""
        _ensure_qapp()
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {"session_id": "s1", "agent_name": "build"},
            {"session_id": "s2", "agent_name": "plan"},
        ]
        win.history_manager.archive_sessions_by_run_id_async.return_value = 2
        win._current_session_id = "s3"  # 非团队成员 → 不切换新会话
        win._card_manager = MagicMock()

        with patch.object(method_module("_on_team_archive_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_archive_requested(win, "run-9")

        win.history_manager.get_team_sessions_by_run_id.assert_called_once_with("run-9")
        win.history_manager.archive_sessions_by_run_id_async.assert_called_once()
        assert win.history_manager.archive_sessions_by_run_id_async.call_args.args == ("run-9",)

    def test_on_team_member_selected_loads_record(self):
        """B-5：成员进入会话直接调 _load_session_from_record，不依赖面板 index。"""
        _ensure_qapp()
        from unittest.mock import MagicMock

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win.history_manager = _mock_history()
        win.history_manager.get_session_by_session_id.return_value = {
            "session_id": "s1",
            "title": "build 会话",
            "project": "proj-x",
        }
        win._load_session_from_record = MagicMock()
        win._card_manager = MagicMock()
        win._window_id = "w1"

        OpenAIChatToolWindow._on_team_member_selected(win, {"session_id": "s1"})

        win._load_session_from_record.assert_called_once()
        _args, _kwargs = win._load_session_from_record.call_args
        assert _args[0]["session_id"] == "s1", "应加载成员会话记录"
        # 加载成员会话时保留历史面板，方便连续切换。
        win._card_manager.hide_card.assert_not_called()

    def test_member_without_session_triggers_restore(self):
        """快照成员（无 session_id）点击 → 触发整队恢复并指定进入该成员。"""
        _ensure_qapp()
        from unittest.mock import MagicMock

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._on_team_restore_requested = MagicMock()
        win._load_session_from_record = MagicMock()

        OpenAIChatToolWindow._on_team_member_selected(
            win,
            {"session_id": "", "team_run_id": "run-1", "agent_name": "plan", "window_id": "win_2"},
        )

        win._on_team_restore_requested.assert_called_once_with(
            "run-1", target_agent="plan", target_window_id="win_2"
        )
        win._load_session_from_record.assert_not_called()

    def test_restore_enters_target_member_session(self):
        """指定 target_agent/window_id 时恢复后切到该成员的新会话，而非 leader。"""
        _ensure_qapp()
        import json as _json
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = _mock_history()
        snap = _json.dumps(
            [
                {"agent_name": "leader", "window_id": "win_1"},
                {"agent_name": "plan", "window_id": "win_2"},
            ]
        )
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {
                "session_id": "s1",
                "title": "leader 会话",
                "last_time": "2026-01-01 10:00:00",
                "team_run_id": "run-1",
                "team_name": "dev-team",
                "agent_name": "leader",
                "team_members": snap,
            }
        ]
        win.history_manager.get_session_messages.return_value = [{"role": "user", "content": "hi"}]
        win._get_team_manager = MagicMock()
        win._get_team_manager.return_value = MagicMock()
        created = _record_restore_creates(win)

        owner = method_module("_on_team_restore_requested")
        with patch.object(owner, "InfoBar"), patch.object(owner, "TabManagerWindow") as mock_tmw:
            tmw = MagicMock()
            mock_tmw.get_instance.return_value = tmw
            OpenAIChatToolWindow._on_team_restore_requested(
                win, "run-1", target_agent="plan", target_window_id="win_2"
            )

        assert [c["agent_name"] for c in created] == ["leader", "plan"]
        tmw._bind_session.assert_called_once_with("new-sess-2")


class TestCommandShortcutDestroyedGuard:
    """子任务 #B：关闭软件 RuntimeError（wrapped C/C++ object has been deleted）防护

    背景：update_command_shortcuts 首次执行时连接 self.destroyed → lambda 调
    _clear_command_shortcuts()；窗口 C++ 对象销毁触发 destroyed 时 lambda 访问
    已删除的 self 抛 RuntimeError。修复 = F1（sip 守卫）+ F2（closeEvent 主动断开）。
    """

    def test_is_sip_deleted_util(self):
        """_is_sip_deleted 工具函数：正常对象 False，销毁后 True，异常兜底 False。"""
        from PyQt5 import sip

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
        from plugins.qt_frontend.utils.memory_governor import _is_sip_deleted

        w = QLabel("x")
        assert _is_sip_deleted(w) is False
        assert _is_sip_deleted(None) is False
        assert _is_sip_deleted(123) is False  # 非 Qt 对象 → 异常兜底 False
        sip.delete(w)  # 立即销毁 C++ 对象（确定性，不等事件循环）
        assert sip.isdeleted(w) is True
        assert _is_sip_deleted(w) is True

    def test_clear_command_shortcuts_sip_deleted_silent(self):
        """F1：C++ 对象已销毁后调用 _clear_command_shortcuts 静默返回，不抛 RuntimeError。"""
        from PyQt5 import sip

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
        from plugins.qt_frontend.utils.memory_governor import _is_sip_deleted

        w = QLabel("x")
        w._command_shortcuts = []
        w._is_destroyed = True
        sip.delete(w)
        assert _is_sip_deleted(w) is True, "前置：对象已被 C++ 侧销毁"
        # 关键断言：不抛 RuntimeError（修复前此处直接访问 self.window() 会崩）
        OpenAIChatToolWindow._clear_command_shortcuts(w)

    def test_destroyed_signal_lambda_guard_no_crash(self):
        """F1：destroyed 信号触发时 lambda 经 sip 守卫静默跳过，不抛 RuntimeError。

        模拟真实场景：窗口 close + deleteLater → destroyed 触发（若 closeEvent
        未断开连接，此 lambda 是兜底防线）。
        """
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
        from plugins.qt_frontend.utils.memory_governor import _is_sip_deleted

        w = QLabel("x")
        w._command_shortcuts = []
        w._is_destroyed = False
        # 复刻 _register_command_shortcuts 中的守卫 lambda（sip 删除态 → None）
        w.destroyed.connect(lambda *a: None if _is_sip_deleted(w) else OpenAIChatToolWindow._clear_command_shortcuts(w))
        w.close()
        w.deleteLater()
        # processEvents 不保证派发 DeferredDelete，避免槽跨用例延迟执行。
        QApplication.sendPostedEvents(w, QEvent.Type.DeferredDelete)
        assert _is_sip_deleted(w)

    def test_disconnect_command_shortcut_cleanup(self):
        """F2：_disconnect_command_shortcut_cleanup 断开 destroyed 连接并立即清理。"""
        from unittest.mock import MagicMock

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._cmd_shortcuts_destroy_connected = True
        win._cmd_shortcuts_destroy_slot = lambda *a: None
        win._command_shortcuts = []
        win._is_destroyed = False

        OpenAIChatToolWindow._disconnect_command_shortcut_cleanup(win)

        # 精确断开保存的 slot（而非全断，避免误伤 destroyed 其他连接）
        win.destroyed.disconnect.assert_called_once_with(win._cmd_shortcuts_destroy_slot)
        assert win._cmd_shortcuts_destroy_connected is False, "连接标记应复位"
        win._clear_command_shortcuts.assert_called_once()  # 应主动清理快捷键

    def test_disconnect_cleanup_tolerates_missing_slot(self):
        """F2：无保存 slot（旧实例）时全断兜底，异常容错不抛。"""
        from unittest.mock import MagicMock

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock(spec_set=["destroyed", "_clear_command_shortcuts", "_cmd_shortcuts_destroy_connected"])
        win._cmd_shortcuts_destroy_connected = True
        win._clear_command_shortcuts.side_effect = RuntimeError("wrapped C/C++ object has been deleted")
        assert not hasattr(win, "_cmd_shortcuts_destroy_slot")

        OpenAIChatToolWindow._disconnect_command_shortcut_cleanup(win)

        win.destroyed.disconnect.assert_called_once_with()
        assert win._cmd_shortcuts_destroy_connected is False
        win._clear_command_shortcuts.assert_called_once()


class TestTeamRestoreReuseOriginalRun:
    """恢复团队：复用原 run_id + 既有成员会话，合并所有会话快照；不新建团队/会话。"""

    def test_restore_unions_partial_snapshots_and_reuses_sessions(self, local_session_client):
        _ensure_qapp()
        from unittest.mock import MagicMock, patch

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        snap_plan_only = '[{"agent_name": "plan", "window_id": "s-plan", "model_profile": ""}]'
        win = MagicMock()
        win._is_destroyed = False
        win._current_session_id = "normal-sid"
        win._team_run_id = ""
        win.history_manager = _mock_history()
        # 真实库形态：同秒 last_time + 每条快照都只含部分成员（缺 leader）
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {
                "session_id": "s-leader", "title": "leader", "last_time": "2026-10-16 17:41:29",
                "project": "proj", "team_run_id": "run-1", "team_name": "dev-team",
                "agent_name": "leader", "team_members": snap_plan_only,
            },
            {
                "session_id": "s-plan", "title": "plan", "last_time": "2026-10-16 17:41:29",
                "project": "proj", "team_run_id": "run-1", "team_name": "dev-team",
                "agent_name": "plan", "team_members": snap_plan_only,
            },
        ]
        win._get_team_manager = MagicMock()
        tm = MagicMock()
        tm.get_leader_window_id.return_value = ""
        tm.get_team_label_by_run.return_value = "dev-team"
        tm.get_template_for_run_id.return_value = None
        win._get_team_manager.return_value = tm
        win._create_team_member_session = MagicMock()
        win.backend, _ = local_session_client

        with patch.object(method_module("_on_team_restore_requested"), "InfoBar"):
            OpenAIChatToolWindow._on_team_restore_requested(win, "run-1")

        win._create_team_member_session.assert_not_called()
        joined = {
            (kw.get("window_id"), kw.get("agent_name"), kw.get("run_id"))
            for _a, kw in tm.join_team.call_args_list
        } if tm.join_team.call_args_list else set()
        # join_team 可能以位置参数或关键字调用，统一解析
        if not joined:
            joined = set()
            for call in tm.join_team.call_args_list:
                args, kwargs = call
                sid = kwargs.get("window_id") or (args[0] if args else "")
                agent = kwargs.get("agent_name") or (args[1] if len(args) > 1 else "")
                rid = kwargs.get("run_id") or (args[3] if len(args) > 3 else "")
                joined.add((sid, agent, rid))
        assert ("s-leader", "leader", "run-1") in joined, f"快照缺 leader 也必须用既有会话登记: {joined}"
        assert ("s-plan", "plan", "run-1") in joined, f"plan 应登记原会话: {joined}"
        assert win.backend.owned_session_ids == {"s-leader", "s-plan"}
        tm.set_leader_window_id.assert_called_once_with("s-leader")
