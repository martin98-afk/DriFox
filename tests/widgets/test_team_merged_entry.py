# -*- coding: utf-8 -*-
"""M5 测试收尾：团队合并条目 UI 测试（蓝图 #0c 场景 1-5）

覆盖：
1. 合并条目渲染：普通列表混排、缓存复用更新、清理、排序
2. 点击展开不触发恢复、成员行点击、归档/恢复按钮
3. 归档按钮链路：Web 视图点击与 team.session 转发 + main_widget 槽
4. 成员进入会话：_load_session_from_record 复用 + 成员直选
5. current_idx 高亮：当前会话是团队成员时命中合并条目 index
"""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PyQt5.QtWidgets import QApplication

from tests.main_window_source import method_module
from tests.widgets.history_web_harness import history as history


def _ensure_qapp():
    """确保 QApplication 可用"""
    return QApplication.instance() or QApplication(sys.argv)


def _merged_entry(run_id="R1", last_time="2026-01-02 10:00:00", agent_names=None, preview="首问内容"):
    """构造数据层合并条目（含 members）"""
    agent_names = agent_names or ["build", "plan"]
    return {
        "team_run_id": run_id,
        "team_name": "dev",
        "agent_names": list(agent_names),
        "member_count": len(agent_names),
        "message_count": 3,
        "team_merged": True,
        "session_id": f"{run_id}-latest",
        "last_time": last_time,
        "preview": preview,
        "members": [
            {
                "session_id": f"{run_id}-s{i}",
                "title": f"{a} 会话",
                "agent_name": a,
                "last_time": "2026-01-01 10:00:00",
            }
            for i, a in enumerate(agent_names, 1)
        ],
    }


def _normal_entry(session_id="n1", last_time="2026-01-01 09:00:00"):
    return {
        "session_id": session_id,
        "title": "普通会话",
        "last_time": last_time,
        "message_count": 2,
        "preview": "hi",
    }


class TestMergedEntryRender:
    """团队条目与普通会话在同一列表渲染、增量更新和回收。"""

    def test_merged_entry_renders_in_normal_list(self, history):
        history.refresh([_merged_entry(), _normal_entry()])
        assert history.js("row('history','R1:默认项目')._item.team") == "R1"
        assert history.js("row('history','n1')._item.session_id") == "n1"
        assert history.js("[...stateRowById.keys()]") == ["R1:默认项目", "n1"]

    def test_team_card_cache_reused_and_updated(self, history):
        history.refresh([_merged_entry()])
        history.js("const first = team()")
        assert history.js("first.querySelector('.member-count').textContent") == "2 人"
        history.refresh([_merged_entry(agent_names=["build", "plan", "review"])])
        assert history.js("team() === first")
        assert history.js("first.querySelector('.member-count').textContent") == "3 人"
        history.js("previewRow = row('history'); showSessionPreview()")
        [(method, payload)] = history.js("calls")
        assert method == "session_preview"
        assert "3轮" in payload["row"]["role"]
        assert payload["row"]["desc"] == "首问内容"

    def test_cleanup_does_not_delete_team_card_when_run_id_visible(self, history):
        history.refresh([_merged_entry()])
        history.js("const first = row('history')")
        assert history.js("stateRowById.has('R1:默认项目') && host.contains(first)")
        history.refresh([_normal_entry()])
        assert not history.js("stateRowById.has('R1:默认项目') || host.contains(first)")
        assert not history.js("stateMemberById.size")
        assert not history.page._member_lookup

    def test_merged_entry_sorted_by_last_time_with_normal(self, history):
        """数据层已降序排列，投影和挂载后的列表都要保持混排顺序。"""
        records = [
            _normal_entry("n1", "2026-01-03 10:00:00"),
            _merged_entry(last_time="2026-01-02 10:00:00"),
            _normal_entry("n2", "2026-01-01 10:00:00"),
        ]
        history.refresh(records)
        assert history.page._rows_cache[3] == ["2026-01-03 10:00:00", "2026-01-02 10:00:00", "2026-01-01 10:00:00"]
        assert history.js("nodes().filter(n=>n._item.zone==='recent').map(n=>n._item.team || n._item.id)") == [
            "n1",
            "R1",
            "n2",
        ]


class TestMergedEntryExpand:
    def test_mouse_press_toggles_expand_not_restore(self, history):
        history.refresh([_merged_entry()])
        assert history.js("team().click(); team().getAttribute('aria-expanded')") == "true"
        assert history.js("team().click(); team().getAttribute('aria-expanded')") == "false"
        assert history.js("calls") == []

    def test_member_row_click_emits_member_selected(self, history):
        history.refresh([_merged_entry()])
        selected = []
        history.api["team.session"] = {"enter_member": lambda member, **kw: selected.append(member) or True}
        result = history.dispatch("team().click(); row('member')._parts.b.click()")
        assert result["ok"] and len(selected) == 1
        assert selected[0]["session_id"] == "R1-s1"
        assert selected[0]["agent_name"] == "build"
        assert selected[0]["team_run_id"] == "R1"

    def test_archive_btn_emits_archive(self, history):
        history.refresh([_merged_entry()])
        history.js("button(row('history').querySelector('.chat-actions'),'归档团队').click()")
        assert history.js("calls") == [["team", {"action": "archive", "run_id": "R1"}]]

    def test_restore_btn_still_works(self, history):
        history.refresh([_merged_entry()])
        history.js("button(row('history').querySelector('.chat-actions'),'恢复团队').click()")
        assert history.js("calls") == [["team", {"action": "restore", "run_id": "R1"}]]


class TestTeamArchiveChain:
    def test_history_card_forwards_archive_signal(self, history):
        history.refresh([_merged_entry()])
        captured = []
        history.api["team.session"] = {"archive": lambda run_id: captured.append(run_id) or True}
        result = history.dispatch("button(row('history').querySelector('.chat-actions'),'归档团队').click()")
        assert result["ok"]
        assert captured == ["R1"]

    def test_on_team_archive_requested_calls_archive_by_run_id(self):
        """main_widget 槽：当前会话不在组内 → 归档 + 刷新，不建新会话。"""
        _ensure_qapp()

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = MagicMock()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {"session_id": "s1", "agent_name": "build"},
            {"session_id": "s2", "agent_name": "plan"},
        ]
        win.history_manager.archive_sessions_by_run_id_async.return_value = 2
        win._current_session_id = "s3"  # 非团队成员 → 不切换新会话
        win._card_manager = MagicMock()
        win._history_card = MagicMock()
        win._history_card.isVisible.return_value = True

        def _fire_done(run_id, on_done=None):
            if on_done is not None:
                on_done(["s1", "s2"])
            return 2

        win.history_manager.archive_sessions_by_run_id_async.side_effect = _fire_done

        reset = method_module("_reset_after_chat_removal")
        with (
            patch.object(method_module("_on_team_archive_requested"), "InfoBar"),
            patch.object(reset, "create_new_session_state") as mock_state,
            patch.object(reset, "init_new_session_after_archive") as mock_init,
        ):
            OpenAIChatToolWindow._on_team_archive_requested(win, "R1")
        win._reset_after_chat_removal.assert_not_called()

        win.history_manager.get_team_sessions_by_run_id.assert_called_once_with("R1")
        win.history_manager.archive_sessions_by_run_id_async.assert_called_once()
        assert win.history_manager.archive_sessions_by_run_id_async.call_args.args == ("R1",)
        win._notify_history_data_changed.assert_called_once()
        mock_state.assert_not_called()  # 非当前会话归档不应创建新会话状态
        mock_init.assert_not_called()  # 非当前会话归档不应初始化新会话

    def test_archive_current_session_in_group_triggers_new_session(self):
        """当前会话是组内成员 → create_new_session_state + init_new_session_after_archive 被调。"""
        _ensure_qapp()

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_destroyed = False
        win.history_manager = MagicMock()
        win.history_manager.get_team_sessions_by_run_id.return_value = [
            {"session_id": "s1", "agent_name": "build"},
            {"session_id": "s2", "agent_name": "plan"},
        ]
        win.history_manager.archive_sessions_by_run_id_async.return_value = 2
        win._reset_after_chat_removal = OpenAIChatToolWindow._reset_after_chat_removal.__get__(win)
        win._current_session_id = "s1"  # 组内成员 → 归档后切换新会话
        win.session_manager = MagicMock()
        win.backend = MagicMock()
        win.backend.chat_engine = MagicMock()
        win.backend.tool_resources = MagicMock()
        win.backend.file_recorder = MagicMock()
        win._clear_chat_area = MagicMock()
        win._show_initial_welcome = MagicMock()
        win._history_card = MagicMock()
        win._history_card.isVisible.return_value = True

        def _fire_done(run_id, on_done=None):
            if on_done is not None:
                on_done(["s1", "s2"])
            return 2

        win.history_manager.archive_sessions_by_run_id_async.side_effect = _fire_done

        reset = method_module("_reset_after_chat_removal")
        with (
            patch.object(method_module("_on_team_archive_requested"), "InfoBar"),
            patch.object(reset, "create_new_session_state") as mock_state,
            patch.object(reset, "init_new_session_after_archive") as mock_init,
        ):
            mock_state.return_value = {"session_manager": MagicMock(), "new_session_id": "new-1"}
            OpenAIChatToolWindow._on_team_archive_requested(win, "R1")

        win.history_manager.archive_sessions_by_run_id_async.assert_called_once()
        mock_state.assert_called_once()  # 当前会话在组内应创建新会话状态
        mock_init.assert_called_once()  # 应初始化新会话
        # 清理文件操作记录
        assert win.backend.file_recorder.clear_session.call_count >= 1

    def test_archive_empty_run_noop(self):
        """无成员会话 → 不归档、不刷新（InfoBar 警告）。"""
        _ensure_qapp()

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win.history_manager = MagicMock()
        win.history_manager.get_team_sessions_by_run_id.return_value = []
        win._card_manager = MagicMock()
        win._history_card = MagicMock()
        win._history_card.isVisible.return_value = True

        with patch.object(method_module("_on_team_archive_requested"), "InfoBar") as _mock_infobar:
            OpenAIChatToolWindow._on_team_archive_requested(win, "R1")

        win.history_manager.get_team_sessions_by_run_id.assert_called_once_with("R1")
        win.history_manager.archive_sessions_by_run_id.assert_not_called()  # 无成员不应归档
        win.history_manager.archive_sessions_by_run_id_async.assert_not_called()
        win._notify_history_data_changed.assert_not_called()  # 无成员不应刷新
        _mock_infobar.warning.assert_called_once()  # 应提示未找到成员会话


class TestTeamMemberEnter:
    """场景 4：成员进入会话"""

    def test_load_session_from_record_reused_by_popup(self):
        """_load_history_session_from_popup 内部走 _load_session_from_record（不依赖 index 重新取数）。"""
        _ensure_qapp()

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        record = {"session_id": "s1", "title": "t1", "project": "proj-x"}
        win._history_popup_card = MagicMock()
        win._history_popup_card.get_history_at_index.return_value = record

        # 验证 popup 委托给 _load_session_from_record（显式注入实例 mock，
        # 避免 MagicMock 自动 mock 掩盖委托链）
        win._load_session_from_record = MagicMock()
        OpenAIChatToolWindow._load_history_session_from_popup(win, 3)

        win._history_popup_card.get_history_at_index.assert_called_once_with(3)
        win._load_session_from_record.assert_called_once_with(record)  # popup 应委托 _load_session_from_record

    def test_load_session_from_record_calls_create_session(self):
        """_load_session_from_record 本体：reset/create_session/init 全链路。"""
        _ensure_qapp()

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win._is_streaming = False
        win.backend = MagicMock()
        win.backend.chat_engine = MagicMock()
        win.backend.tool_resources = MagicMock()
        win.history_manager = MagicMock()
        win.history_manager.get_session_messages.return_value = [{"role": "user", "content": "hi"}]
        record = {"session_id": "s1", "title": "t1", "project": "proj-x"}
        win._get_current_worktree_path.return_value = ""
        win._project_label = MagicMock()
        win.title_edit = MagicMock()
        win._history_card = MagicMock()
        win._history_card.isVisible.return_value = False

        cached = {"messages": win.history_manager.get_session_messages.return_value}
        win.history_manager.peek_session_record.return_value = cached
        restored = SimpleNamespace(session_id="s1", name="t1", messages=cached["messages"])
        win.backend.restore_history.return_value = restored
        win._apply_loaded_history = OpenAIChatToolWindow._apply_loaded_history.__get__(win)
        load = method_module("_load_session_from_record")
        apply_history = method_module("_apply_loaded_history")
        with (
            patch.object(load, "create_session_from_record", return_value=restored) as create,
            patch.object(apply_history, "init_after_loading_session") as init,
            patch.object(apply_history, "base_state"),
            patch.object(apply_history, "builtin_commands"),
        ):
            OpenAIChatToolWindow._load_session_from_record(win, record)
        create.assert_called_once_with({**record, **cached}, cached["messages"], "t1")
        win.backend.restore_history.assert_called_once_with("s1")
        init.assert_called_once_with(win, restored, "s1", "t1", win.backend, bound=True)
        win._sync_team_markers_from_record.assert_called_once_with({**record, **cached})
        win._worktree_service().on_session_loaded.assert_called_once_with(win, {**record, **cached})

    def test_on_team_member_selected_enters_session(self):
        """成员直选：_on_team_member_selected → _load_session_from_record。"""
        _ensure_qapp()

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = MagicMock()
        win.history_manager = MagicMock()
        win.history_manager.get_session_by_session_id.return_value = {
            "session_id": "R1-s1",
            "title": "build 会话",
            "project": "proj-x",
        }
        win._load_session_from_record = MagicMock()
        win._card_manager = MagicMock()
        win._window_id = "w1"

        OpenAIChatToolWindow._on_team_member_selected(win, {"session_id": "R1-s1", "agent_name": "build"})

        win._load_session_from_record.assert_called_once()
        _args, _kwargs = win._load_session_from_record.call_args
        assert _args[0]["session_id"] == "R1-s1", "应加载成员会话记录"
        # 历史页属于插件工作台。选择成员只切换会话，保留用户所在的页签。
        win._card_manager.hide_card.assert_not_called()


class TestLoadSessionTeamMarks:
    """团队身份跟随会话。切换窗口的投影不能改写先前会话的角色。"""

    @pytest.fixture
    def context(self, qapp, monkeypatch):
        from plugins.session_backend.services import team_identity as dependencies
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        window = MagicMock()
        window._window_id = "window"
        window._restore_normal_session_context = OpenAIChatToolWindow._restore_normal_session_context.__get__(window)
        window._team_run_id = "previous"
        window._team_name = "dev"
        window._team_agent_name = "build"
        sessions = {sid: SimpleNamespace(session_id=sid, metadata={}) for sid in ("a", "b")}
        window.backend.get_current_session.side_effect = sessions.get
        teams = MagicMock()
        teams.get_members.return_value = []
        monkeypatch.setattr(dependencies, "teams", lambda: teams)

        def load(sid, run="", agent="build"):
            record = {"session_id": sid, "team_run_id": run, "team_name": "dev", "agent_name": agent}
            window.history_manager = SimpleNamespace(peek_session_record=lambda key: record.copy())
            OpenAIChatToolWindow._sync_team_markers_from_record(window, record)

        return load, window, sessions, teams

    def test_normal_session_clears_team_marks(self, context):
        load, window, sessions, teams = context
        sessions["a"].metadata.update(team={"run_id": "previous"}, agent="build", other=1)
        load("a")
        assert (window._team_run_id, window._team_name, window._team_agent_name) == ("", "", "")
        assert sessions["a"].metadata == {"other": 1}
        teams.join_team.assert_not_called()

    def test_team_member_keeps_marks_on_normal_session(self, context):
        load, window, sessions, _ = context
        load("a", "run-keep")
        load("b")
        assert window._team_run_id == "" and "team" not in sessions["b"].metadata
        assert sessions["a"].metadata["team"]["run_id"] == "run-keep"
        assert sessions["a"].metadata["agent"] == "build"

    def test_team_session_sets_team_marks(self, context):
        load, window, sessions, teams = context
        load("a", "run-1")
        assert (window._team_run_id, window._team_name, window._team_agent_name) == ("run-1", "dev", "build")
        assert sessions["a"].metadata["team"] == {"run_id": "run-1", "name": "dev", "agent": "build"}
        teams.join_team.assert_called_once_with(window_id="a", agent_name="build", run_id="run-1", team_label="dev")

    def test_member_window_keeps_current_run_on_old_record(self, context):
        load, window, sessions, teams = context
        load("a", "current")
        load("b", "old", "plan")
        assert window._team_run_id == "old"
        assert sessions["a"].metadata["team"]["run_id"] == "current"
        assert sessions["b"].metadata["team"]["run_id"] == "old"
        teams.get_members.return_value = [{"window_id": "a", "agent_name": "build", "run_id": "current"}]
        teams.join_team.reset_mock()
        load("a", "current")
        assert window._team_run_id == "current" and window._team_agent_name == "build"
        teams.join_team.assert_not_called()

    def test_non_member_window_takes_record_run(self, context):
        load, window, sessions, teams = context
        window._team_run_id = ""
        load("b", "run-2", "plan")
        assert (window._team_run_id, window._team_name, window._team_agent_name) == ("run-2", "dev", "plan")
        assert sessions["b"].metadata["agent"] == "plan"
        teams.join_team.assert_called_once_with(window_id="b", agent_name="plan", run_id="run-2", team_label="dev")


class TestMergedCurrentIndex:
    """使用历史插件真实的 window.current 能力消费路径。"""

    @pytest.mark.parametrize(("sid", "expected"), [("R1-s1", 0), ("n1", 1), ("not-a-member", None)])
    def test_current_session_matches_member_or_normal_session(self, sid, expected, history):
        current = MagicMock(return_value={"session_id": sid})
        history.api["window.current"] = current
        history.records[:] = [_merged_entry(), _normal_entry()]
        rows = history.page._history_rows()
        current.assert_called_once_with()
        assert next((i for i, row in enumerate(rows) if row["selected"]), None) == expected
        assert sum(row["selected"] for row in rows) == int(expected is not None)
        assert history.page._selected_row == (rows[expected]["id"] if expected is not None else "")
