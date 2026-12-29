# -*- coding: utf-8 -*-
"""活动会话条（ActivityStrip）：活动表 → 侧栏 TabPanel tab 列表的投影。

行为规约：
- 活动会话（running / waiting_answer / error）出现在条上；
- 对话完成 / 停止（活动表移除 = row None）从条上消失；
- 状态迁移只更新同一行，不重复添加；
- 用户点条上的会话 → 激活对应 session。
"""

from __future__ import annotations

from plugins.conversation_engine.core.conversation.activity import ActivityRow, ActivityState
from plugins.qt_frontend.widgets.activity_strip import ActivityStrip


class FakePanel:
    """TabPanel 的最小替身：只实现 ActivityStrip 用到的方法。"""

    def __init__(self) -> None:
        self.tabs: list[dict] = []
        self.active_index = -1

    def add_tab(self, title="", **kwargs):
        self.tabs.append(
            {
                "title": title,
                "streaming": False,
                "error": False,
                "question": False,
                "unread": False,
                "project_icon": None,
            }
        )
        return len(self.tabs) - 1

    def update_tab_project(self, index: int, initials: str, color: str, text_color: str = ""):
        self.tabs[index]["project_icon"] = (initials, color)

    def remove_tab(self, index: int):
        self.tabs.pop(index)

    def update_tab_title(self, index: int, title: str):
        self.tabs[index]["title"] = title

    def update_tab_streaming(self, index: int, streaming: bool, error: bool = False):
        self.tabs[index]["streaming"] = streaming
        self.tabs[index]["error"] = error

    def update_tab_question(self, index: int, question: bool):
        self.tabs[index]["question"] = question

    def update_tab_unread(self, index: int, unread: bool):
        self.tabs[index]["unread"] = unread

    def set_active_index(self, index: int):
        self.active_index = index


def _row(sid: str, state: ActivityState, title: str = "会话", project: str = "") -> ActivityRow:
    return ActivityRow(session_id=sid, state=state, title=title, project=project)


def _strip():
    panel = FakePanel()
    activated: list[str] = []
    strip = ActivityStrip(panel, on_activate=activated.append)
    return strip, panel, activated


def test_row_with_project_sets_project_icon():
    strip, panel, _ = _strip()
    strip.apply("s1", _row("s1", ActivityState.RUNNING, "语音入口", project="DriFox"))
    from plugins.foundation.utils.project_meta import extract_project_initials

    icon = panel.tabs[0]["project_icon"]
    assert icon is not None, "活动行必须带项目 icon（折叠窄条只显示这个方块）"
    assert icon[0] == extract_project_initials("DriFox")
    assert icon[1], "项目 icon 色不能为空"


def test_row_without_project_skips_project_icon():
    strip, panel, _ = _strip()
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    assert panel.tabs[0]["project_icon"] is None


def test_running_row_adds_tab_with_streaming_marker():
    strip, panel, _ = _strip()
    strip.apply("s1", _row("s1", ActivityState.RUNNING, "语音入口"))
    assert len(panel.tabs) == 1
    assert panel.tabs[0]["title"] == "语音入口"
    assert panel.tabs[0]["streaming"] is True
    assert panel.tabs[0]["question"] is False


def test_active_session_finish_disappears_from_strip():
    strip, panel, _ = _strip()
    strip.set_active_session("s1")
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    strip.apply("s1", None)
    assert panel.tabs == []


def test_background_run_finish_keeps_unread_row():
    strip, panel, _ = _strip()
    strip.set_active_session("other")
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    strip.apply("s1", None)
    assert strip.session_ids() == ["s1"]
    assert len(panel.tabs) == 1
    assert panel.tabs[0]["unread"] is True
    assert panel.tabs[0]["streaming"] is False
    assert strip.is_unread("s1") is True


def test_background_waiting_answer_stop_becomes_unread():
    strip, panel, _ = _strip()
    strip.set_active_session("other")
    strip.apply("s1", _row("s1", ActivityState.WAITING_ANSWER))
    strip.apply("s1", None)
    assert panel.tabs[0]["unread"] is True
    assert panel.tabs[0]["question"] is False


def test_mark_read_by_switching_session_removes_unread_row():
    strip, panel, _ = _strip()
    strip.set_active_session("other")
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    strip.apply("s1", None)
    strip.set_active_session("s1")
    assert panel.tabs == []
    assert strip.session_ids() == []
    assert strip.is_unread("s1") is False


def test_activate_index_marks_unread_read():
    strip, panel, activated = _strip()
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    strip.apply("s1", None)
    assert strip.activate_index(0) == "s1"
    assert strip.session_ids() == []
    assert panel.tabs == []
    assert activated == ["s1"]


def test_unread_row_revives_streaming_when_run_restarts():
    strip, panel, _ = _strip()
    strip.set_active_session("other")
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    strip.apply("s1", None)
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    assert len(panel.tabs) == 1
    assert panel.tabs[0]["unread"] is False
    assert panel.tabs[0]["streaming"] is True
    assert strip.is_unread("s1") is False


def test_error_dismiss_removes_row_without_unread():
    strip, panel, _ = _strip()
    strip.set_active_session("other")
    strip.apply("s1", _row("s1", ActivityState.ERROR))
    strip.apply("s1", None)
    assert panel.tabs == []
    assert strip.is_unread("s1") is False


def test_discard_drops_unread_row():
    strip, panel, _ = _strip()
    strip.set_active_session("other")
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    strip.apply("s1", None)
    strip.discard("s1")
    assert panel.tabs == []
    assert strip.is_unread("s1") is False


def test_waiting_answer_shows_question_marker():
    strip, panel, _ = _strip()
    strip.apply("s1", _row("s1", ActivityState.WAITING_ANSWER))
    assert panel.tabs[0]["question"] is True
    assert panel.tabs[0]["streaming"] is False


def test_error_keeps_tab_with_error_marker():
    strip, panel, _ = _strip()
    strip.apply("s1", _row("s1", ActivityState.ERROR))
    assert panel.tabs[0]["error"] is True
    assert panel.tabs[0]["streaming"] is False


def test_state_transitions_reuse_same_tab():
    strip, panel, _ = _strip()
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    strip.apply("s1", _row("s1", ActivityState.WAITING_ANSWER))
    strip.apply("s1", _row("s1", ActivityState.ERROR))
    assert len(panel.tabs) == 1
    assert panel.tabs[0]["error"] is True
    assert panel.tabs[0]["question"] is False


def test_index_mapping_stays_correct_after_removal():
    strip, panel, _ = _strip()
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    strip.apply("s2", _row("s2", ActivityState.RUNNING))
    # 报错行 dismiss（非运行结束）直接移出，不转未读
    strip.apply("s1", _row("s1", ActivityState.ERROR))
    strip.apply("s1", None)
    assert len(panel.tabs) == 1
    strip.apply("s2", _row("s2", ActivityState.WAITING_ANSWER, "改了名"))
    assert panel.tabs[0]["title"] == "改了名"
    assert panel.tabs[0]["question"] is True
    assert strip.session_at(0) == "s2"
    assert strip.index_of("s2") == 0


def test_strip_index_after_sparse_removals_and_reinsert():
    strip, panel, _ = _strip()
    for sid in "abcdef":
        strip.apply(sid, _row(sid, ActivityState.RUNNING, sid))
    for sid in "db":
        strip.discard(sid)
    strip.apply("b", _row("b", ActivityState.RUNNING, "b"))
    assert strip.index_of("d") == -1
    assert strip.index_of("b") == 4
    assert [strip.index_of(sid) for sid in "acefb"] == list(range(5))
    assert [tab["title"] for tab in panel.tabs] == list("acefb")
    strip.sync([])
    assert not strip._positions


def test_activate_index_returns_session_and_calls_callback():
    strip, panel, activated = _strip()
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    strip.apply("s2", _row("s2", ActivityState.RUNNING))
    assert strip.activate_index(1) == "s2"
    assert activated == ["s2"]


def test_set_active_session_selects_matching_tab():
    strip, panel, _ = _strip()
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    strip.apply("s2", _row("s2", ActivityState.RUNNING))
    strip.set_active_session("s2")
    assert panel.active_index == 1
    strip.set_active_session("unknown")
    assert panel.active_index == 1  # 不在条上：不动选中态


def test_sync_reconciles_full_state():
    strip, panel, _ = _strip()
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    strip.sync([_row("s2", ActivityState.RUNNING), _row("s3", ActivityState.ERROR)])
    assert strip.session_ids() == ["s2", "s3"]
    assert len(panel.tabs) == 2
    assert panel.tabs[1]["error"] is True
    strip.sync([])
    assert panel.tabs == []


def test_apply_mutes_panel_events_during_projection():
    """投影期（增删行触发 TabPanel 自动选中/发 tabSelected）muted 必须为 True，结束后复位。"""
    panel = FakePanel()
    strip = ActivityStrip(panel, on_activate=lambda sid: None)
    seen: list[bool] = []
    orig_add = panel.add_tab

    def add_tab(title="", **kw):
        seen.append(strip.muted)
        return orig_add(title, **kw)

    panel.add_tab = add_tab
    strip.apply("s1", _row("s1", ActivityState.RUNNING))
    assert seen == [True]
    assert strip.muted is False
    strip.apply("s1", None)
    assert strip.muted is False


def test_sync_batches_are_muted_and_metadata_only_updates_skip_render():
    from dataclasses import replace
    from unittest.mock import Mock

    strip, panel, activated = _strip()
    calls = []

    def boundary(action):
        def record():
            assert strip.muted
            calls.append(action)

        return record

    for name in ("begin_batch_add", "end_batch_add", "begin_batch_remove", "end_batch_remove"):
        setattr(panel, name, boundary(name))
    panel.update_tab_title = Mock(wraps=panel.update_tab_title)
    rows = [_row(sid, ActivityState.RUNNING, title=sid) for sid in ("a", "b", "c")]
    strip.sync(rows)
    strip.sync([replace(row, seq=42, updated_at=12.3) for row in rows])
    assert panel.update_tab_title.call_count == 3 and strip._rows["a"].seq == 42
    strip.apply("b", None)
    strip.sync([])
    assert strip.is_unread("b") and strip.session_ids() == ["b"]
    assert calls == ["begin_batch_add", "end_batch_add", "begin_batch_remove", "end_batch_remove"]
    assert not strip.muted and not activated
    strip.apply("b", replace(rows[1], state=ActivityState.WAITING_ANSWER, title="新任务"))
    assert not strip.is_unread("b")
    assert panel.tabs[0]["question"] and panel.tabs[0]["title"] == "新任务"


def test_failed_add_can_retry_same_snapshot():
    from unittest.mock import patch

    import pytest

    strip, panel, _ = _strip()
    row = _row("a", ActivityState.RUNNING)
    with patch.object(panel, "add_tab", side_effect=RuntimeError), pytest.raises(RuntimeError):
        strip.apply("a", row)
    assert not strip.muted
    strip.sync([row])
    assert strip.session_ids() == ["a"] and panel.tabs[0]["streaming"]
