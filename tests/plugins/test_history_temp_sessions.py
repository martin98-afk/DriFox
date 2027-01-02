# -*- coding: utf-8 -*-
"""临时会话：历史列表「最近」显示（不属于任何项目）+ 切走保留 + 切回。"""

from __future__ import annotations

from importlib import import_module
from types import SimpleNamespace

import pytest


def _web():
    return import_module("plugins.history-manager.ui.history_web_page")


def _records():
    return [
        {
            "session_id": "s0",
            "title": "会话 A",
            "project": "项目 P",
            "last_time": "2026-12-20 03:00:00",
            "preview": "预览",
            "pinned": False,
        },
    ]


def _make_page(web, current_id="s0"):
    page = SimpleNamespace(
        _tab="history",
        _filter=web._FILTER_ALL,
        _preferences={},
        _member_lookup={},
        _last_states={},
        _rows_cache=None,
        _rows_cache_key=None,
        _rows_cache_records=None,
        _snapshot=lambda: {"session_id": current_id},
        _runtime_states=lambda: {},
        _relative_time=web.HistoryPage._relative_time,
        _branch=web.HistoryPage._branch,
        _dominant_state=web.HistoryPage._dominant_state,
        emitted=[],
    )
    page._history_rows = lambda: web.HistoryPage._history_rows(page)
    page.emit = lambda event, payload=None: page.emitted.append((event, payload))
    return page


def _temp_chat(name="临时对话", content="你好"):
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    session = ChatSession(name=name)
    session.is_temp = True
    if content:
        session.messages = [{"role": "user", "content": content}]
    return session


def test_history_rows_include_temp_sessions_without_project(monkeypatch):
    """临时会话行排在最前、temp=True、project 为空（不属于任何项目）、selected 跟随当前会话。"""
    web = _web()
    records = _records()
    temp = [
        {
            "session_id": "t1",
            "title": "临时对话",
            "preview": "临时预览",
            "last_time": "2026-12-20 04:00:00",
            "message_count": 2,
        }
    ]

    def api_for(cap):
        if cap != "session.history":
            return None
        return {"list": lambda *a: list(records), "temp_sessions": lambda: list(temp)}

    monkeypatch.setattr(web, "_api", api_for)
    page = _make_page(web, current_id="t1")
    rows = page._history_rows()
    assert rows[0]["id"] == "t1"
    assert rows[0]["temp"] is True
    assert rows[0]["project"] == ""
    assert rows[0]["selected"] is True
    assert rows[1]["id"] == "s0"
    assert not rows[1].get("temp")
    assert rows[1]["selected"] is False

    # 临时会话列表变化 → 缓存 key 失效重建
    temp.append(
        {
            "session_id": "t2",
            "title": "临时 2",
            "preview": "",
            "last_time": "2026-12-20 05:00:00",
            "message_count": 1,
        }
    )
    rows2 = page._history_rows()
    assert rows2 is not rows
    assert [row["id"] for row in rows2[:2]] == ["t1", "t2"]


def test_history_rows_cache_hit_keeps_temp_rows(monkeypatch):
    """临时会话未变时缓存命中复用骨架，且状态更新仍覆盖临时行。"""
    web = _web()
    records = _records()
    temp = [
        {
            "session_id": "t1",
            "title": "临时对话",
            "preview": "",
            "last_time": "2026-12-20 04:00:00",
            "message_count": 1,
        }
    ]

    def api_for(cap):
        if cap != "session.history":
            return None
        return {"list": lambda *a: list(records), "temp_sessions": lambda: list(temp)}

    monkeypatch.setattr(web, "_api", api_for)
    page = _make_page(web, current_id="s0")
    rows = page._history_rows()
    page._runtime_states = lambda: {"t1": "streaming"}
    rows2 = page._history_rows()
    assert rows2 is rows
    assert rows2[0]["state"] == "streaming"


def test_remember_and_list_temp_sessions():
    """非空临时会话登记进保留表；空草稿不登记；列表含当前临时会话并带标题/预览。"""
    import plugins.qt_frontend.main_widget as mw

    session = _temp_chat()
    empty = _temp_chat(name="空草稿", content="")
    widget = SimpleNamespace(
        session_manager=SimpleNamespace(get_current_session=lambda: None),
        _session_is_running=lambda sid: False,
        _temp_sessions={},
    )
    mw.OpenAIChatToolWindow._remember_temp_session(widget, session)
    mw.OpenAIChatToolWindow._remember_temp_session(widget, empty)
    assert list(widget._temp_sessions) == [session.session_id]

    listed = mw.OpenAIChatToolWindow._list_temp_sessions(widget)
    assert [item["session_id"] for item in listed] == [session.session_id]
    assert listed[0]["title"] == "临时对话"
    assert listed[0]["preview"]

    # 当前会话是临时会话时也要出现在列表里（即便尚未登记）
    current = _temp_chat(name="当前临时", content="正在聊")
    widget.session_manager = SimpleNamespace(get_current_session=lambda: current)
    listed2 = mw.OpenAIChatToolWindow._list_temp_sessions(widget)
    assert {item["session_id"] for item in listed2} == {session.session_id, current.session_id}


def test_switch_to_session_by_id_restores_kept_temp_session():
    """切回保留的临时会话：恢复临时态、设为当前会话、刷新显示与历史页。"""
    import plugins.qt_frontend.main_widget as mw

    temp = _temp_chat()
    calls = []
    widget = SimpleNamespace(
        history_manager=SimpleNamespace(
            get_session_by_session_id=lambda sid, cache_messages=False: None,
            flush_async=lambda: None,
        ),
        session_manager=SimpleNamespace(get_current_session=lambda: None, get_all_sessions=lambda: []),
        backend=SimpleNamespace(
            session_runner=lambda sid: None,
            session_snapshot=lambda sid: {},
            reset_session_state=lambda: None,
            set_current_session=lambda s: calls.append(("set_current", s.session_id)),
            switch_session=lambda i: calls.append(("switch", i)),
        ),
        _is_streaming=False,
        _ai_state="idle",
        _current_session_id="",
        _temp_sessions={temp.session_id: temp},
        _set_ai_state=lambda state: None,
        _toggle_send_stop=lambda on: None,
        _dismiss_pending_overlay_cards=lambda: None,
        _save_current_session_to_history=lambda: None,
        _park_or_cache_current_session_cards=lambda: None,
        _sync_team_markers_from_record=lambda rec: calls.append(("team", rec.get("session_id"))),
        _display_current_session=lambda **kw: calls.append(("display", kw.get("history_first_paint"))),
        _resume_session_stream_ui=lambda sid: False,
        _release_inactive_session_messages=lambda: None,
        _notify_history_data_changed=lambda: calls.append(("notify",)),
        set_temp_scope=lambda enabled: calls.append(("temp_scope", bool(enabled))),
    )
    widget._remember_temp_session = lambda s: mw.OpenAIChatToolWindow._remember_temp_session(widget, s)
    mw.OpenAIChatToolWindow._switch_to_session_by_id(widget, temp.session_id)
    assert ("temp_scope", True) in calls
    assert ("set_current", temp.session_id) in calls
    assert ("display", True) in calls
    assert ("notify",) in calls


def test_load_history_session_keeps_temp_and_exits_temp_scope():
    """读盘期间保留当前临时态，成功绑定后才登记并退出临时态。"""
    import plugins.qt_frontend.main_widget as mw

    temp = _temp_chat()
    calls = []
    widget = SimpleNamespace(
        _promote_draft_tab=lambda: None,
        session_manager=SimpleNamespace(get_current_session=lambda: temp),
        _session_is_running=lambda sid: False,
        _temp_sessions={},
        _pending_history_load=None,
        _loading_session_id="",
        _target_session_record=None,
        _cancel_history_first_paint=lambda: None,
        _is_streaming=False,
        _ai_state="idle",
        _set_ai_state=lambda state: None,
        _toggle_send_stop=lambda on: None,
        _dismiss_pending_overlay_cards=lambda: None,
        _auto_save_current_session=lambda **kw: None,
        _session_switched=False,
        _refresh_queue_card=lambda: None,
        backend=SimpleNamespace(reset_session_state=lambda: None),
        history_manager=SimpleNamespace(peek_session_record=lambda sid: None),
        _kick_load_history_messages=lambda rec, sid: calls.append(("kick", sid)),
        set_temp_scope=lambda enabled: calls.append(("temp_scope", bool(enabled))),
    )
    widget._remember_temp_session = lambda s: mw.OpenAIChatToolWindow._remember_temp_session(widget, s)
    mw.OpenAIChatToolWindow._load_session_from_record(widget, {"session_id": "s0"})
    assert calls == [("kick", "s0")]
    assert not widget._temp_sessions

    # 到达绘制边界即可检查绑定结果，无需构造完整的历史消息卡树。
    class BeginPaint(Exception):
        pass

    def begin_paint(sid):
        assert sid == "s0"
        raise BeginPaint

    restored = SimpleNamespace(session_id="s0", name="历史", messages=[])
    widget.backend.restore_history = lambda sid: restored
    widget._capture_session_frame = begin_paint
    with pytest.raises(BeginPaint):
        mw.OpenAIChatToolWindow._apply_loaded_history(widget, {"session_id": "s0"}, restored)
    assert widget._temp_sessions[temp.session_id] is temp
    assert calls == [("kick", "s0"), ("temp_scope", False)]


def test_temp_scope_exit_keeps_dir_when_temp_sessions_kept(monkeypatch, tmp_path):
    """退出临时态时还有保留的临时会话 → 不删临时目录；没有保留才删。"""
    from pathlib import Path

    from plugins.foundation.utils import temporary_pages

    import plugins.qt_frontend.main_widget as mw

    monkeypatch.setattr(temporary_pages.app_paths, "get_app_data_dir", lambda: tmp_path)
    directory = Path(temporary_pages.open_page("win_kept_test"))
    assert directory == tmp_path / "tmp-sessions" / "win_kept_test"
    widget = SimpleNamespace(
        _is_temp_scope=True,
        session_manager=SimpleNamespace(get_current_session=lambda: None),
        _temp_sessions={"t1": object()},
        _project_branch_container=None,
        _last_synced_wd_key=None,
        _sync_working_directory=lambda: None,
        _place_branch_widget=lambda: None,
        _refresh_project_branch_style=lambda: None,
        _sync_dialog_title=lambda: None,
        _window_id="win_kept_test",
    )
    mw.OpenAIChatToolWindow.set_temp_scope(widget, False)
    assert directory.is_dir()

    widget._is_temp_scope = True
    widget._temp_sessions = {}
    mw.OpenAIChatToolWindow.set_temp_scope(widget, False)
    assert not directory.exists()


def test_temp_session_messages_never_released():
    """临时会话不落盘：release_messages 拒绝释放，避免切走后消息丢失。"""
    session = _temp_chat()
    released = session.release_messages()
    assert released == 0
    assert session.messages and not session.messages_released


def test_close_temp_session_removes_kept_session():
    """关闭非当前临时会话：从保留表移除并通知历史刷新；不存在的 id 返回 False。"""
    import plugins.qt_frontend.main_widget as mw

    temp = _temp_chat()
    calls = []
    widget = SimpleNamespace(
        _temp_sessions={temp.session_id: temp},
        session_manager=SimpleNamespace(get_current_session=lambda: None),
        _is_streaming=False,
        _notify_history_data_changed=lambda: calls.append("notify"),
        _reset_after_chat_removal=lambda: calls.append("reset"),
    )
    assert mw.OpenAIChatToolWindow._close_temp_session(widget, temp.session_id) is True
    assert temp.session_id not in widget._temp_sessions
    assert calls == ["notify"]
    assert mw.OpenAIChatToolWindow._close_temp_session(widget, "missing") is False


def test_close_current_temp_session_resets_to_temp_blank():
    """关闭当前临时会话：流式中拒绝；否则重置为空白会话并继承临时态。"""
    import plugins.qt_frontend.main_widget as mw

    temp = _temp_chat()
    blank = _temp_chat(name="新对话", content="")
    blank.is_temp = False
    holder = {"current": temp}
    calls = []
    widget = SimpleNamespace(
        _temp_sessions={},
        session_manager=SimpleNamespace(get_current_session=lambda: holder["current"]),
        _is_streaming=True,
        _is_temp_scope=True,
        _notify_history_data_changed=lambda: calls.append("notify"),
    )
    assert mw.OpenAIChatToolWindow._close_temp_session(widget, temp.session_id) is False
    assert calls == []

    widget._is_streaming = False

    def _reset():
        calls.append("reset")
        holder["current"] = blank

    widget._reset_after_chat_removal = _reset
    assert mw.OpenAIChatToolWindow._close_temp_session(widget, temp.session_id) is True
    assert calls == ["reset", "notify"]
    assert blank.is_temp is True


def test_on_user_added_notifies_for_temp_session_only():
    """临时会话发消息后通知历史列表刷新；普通会话仍走保存链。"""
    import plugins.qt_frontend.main_widget as mw

    temp = _temp_chat()
    calls = []
    widget = SimpleNamespace(
        session_manager=SimpleNamespace(get_current_session=lambda: temp),
        _is_destroyed=False,
        _commit_message_change=lambda: calls.append("commit"),
        _notify_history_data_changed=lambda: calls.append("notify"),
    )
    mw.OpenAIChatToolWindow._on_user_added(widget, temp)
    assert calls == ["commit", "notify"]

    calls.clear()
    normal = _temp_chat()
    normal.is_temp = False
    widget.session_manager = SimpleNamespace(get_current_session=lambda: normal)
    mw.OpenAIChatToolWindow._on_user_added(widget, normal)
    assert calls == ["commit"]


def test_title_commit_temp_notifies_history():
    """临时会话标题只刷 UI：提交后通知历史列表刷新标题。"""
    from plugins.qt_frontend.capabilities.title_core import _session_title_commit

    session = _temp_chat(name="旧标题")
    calls = []
    target = SimpleNamespace(
        backend=SimpleNamespace(get_current_session=lambda: session),
        _current_session_id=session.session_id,
        title_edit=SimpleNamespace(setText=lambda t: calls.append(("title", t))),
        _sync_dialog_title=lambda: calls.append(("sync",)),
        _notify_history_data_changed=lambda: calls.append(("notify",)),
    )
    commit = _session_title_commit(target)
    assert commit(title="新标题") is True
    assert session.topic_summary == "新标题"
    assert ("notify",) in calls


def test_session_manage_close_temp_and_rpc(monkeypatch):
    """session.manage.close_temp 转发宿主关闭；历史页 rpc_close_temp 调该动作。"""
    from plugins.qt_frontend.capabilities.history_core import _session_manage

    seen = []
    host = SimpleNamespace(_close_temp_session=lambda sid: (seen.append(sid), True)[1])
    api = _session_manage(host)
    assert api["close_temp"]("t1") is True
    assert seen == ["t1"]

    web = _web()
    monkeypatch.setattr(web, "_api", lambda cap: api if cap == "session.manage" else None)
    page = SimpleNamespace(_result=lambda ok: {"ok": bool(ok)})
    assert web.HistoryPage.rpc_close_temp(page, "t2")["ok"] is True
    assert seen == ["t1", "t2"]


def test_session_manage_new_exits_temp_scope():
    """session.manage.new 是普通新建：临时态下先退出临时态再新建。

    修复前：临时态下历史面板同项目/无项目新建走 new() → _new_chat_action 继承
    临时态 → 建出来还是临时会话、项目抽屉仍显示「临时会话」。
    """
    from plugins.qt_frontend.capabilities.history_core import _session_manage

    calls = []
    host = SimpleNamespace(
        set_temp_scope=lambda enabled: calls.append(("temp_scope", bool(enabled))),
        _new_chat_action=lambda: calls.append(("new_chat",)),
    )
    api = _session_manage(host)
    assert api["new"]() is True
    assert calls == [("temp_scope", False), ("new_chat",)]

    # 对照：new_temp 仍走临时新建（不经过 new() 的退出逻辑，最后切回临时态）
    calls.clear()
    host2 = SimpleNamespace(
        set_temp_scope=lambda enabled: calls.append(("temp_scope", bool(enabled))),
        _new_chat_action=lambda: calls.append(("new_chat",)),
    )
    api2 = _session_manage(host2)
    assert api2["new_temp"]() is True
    assert calls == [("new_chat",), ("temp_scope", True)]
