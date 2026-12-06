# -*- coding: utf-8 -*-
"""页脚 Review 后台化回归：纯计算函数三态 + 回调会话竞态丢弃。

## 背景
_on_review_requested 原先在主线程同步跑文件 IO + difflib（大 diff 卡 UI）。
改为 _compute_review_task 后台计算 + _review_task_ready 信号回主线程。
本测试锁住两条契约：
1. 纯计算函数对「无操作 / 有操作无差异 / 有差异」返回正确 kind，且不碰 UI；
2. 主线程回调在会话已切换 / 窗口已销毁时丢弃结果，不串会话、不崩。
"""
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.main_widget import OpenAIChatToolWindow, _compute_review_task


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _recorder(ops):
    """最小 file_recorder 桩：get_operations_for_preview 返回给定操作。"""
    rec = MagicMock()
    rec.get_operations_for_preview = lambda sid, cid: ops.get(cid, [])
    return rec


WRITE = {"write", "edit"}


def test_no_operations(qapp):
    result = _compute_review_task(_recorder({}), "sid", ["c1"], WRITE)
    assert result == {"kind": "no_operations"}


def test_no_diff_when_no_write_tool(qapp):
    ops = {"c1": [{"backup_path": "/tmp/a.bak", "file_path": "a.py", "tool_name": "read"}]}
    result = _compute_review_task(_recorder(ops), "sid", ["c1"], WRITE)
    assert result == {"kind": "no_diff"}


def test_ok_builds_unified_diff(qapp):
    d = tempfile.mkdtemp()
    before = os.path.join(d, "a.before.bak")
    after = os.path.join(d, "a.after.bak")
    with open(before, "w", encoding="utf-8") as f:
        f.write("line1\nline2\n")
    with open(after, "w", encoding="utf-8") as f:
        f.write("line1\nchanged\n")
    # backup_path 形如 xxx.bak；with_suffix('.after.bak') 需得到 after 路径
    bp = os.path.join(d, "a.bak")
    ops = {"c1": [{"backup_path": bp, "file_path": "a.py", "tool_name": "write"}]}
    result = _compute_review_task(_recorder(ops), "sid", ["c1"], WRITE)
    assert result["kind"] == "ok"
    assert "a.py" in result["task_description"]
    assert "+changed" in result["task_description"]
    assert result["file_count"] == 1
    assert result["truncated"] is False


def _make_win(session_id):
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._review_in_flight = False
    session = SimpleNamespace(session_id=session_id)
    win.session_manager = SimpleNamespace(get_current_session=lambda: session)
    win._execute_subagent_task = MagicMock()
    return win, session


def _make_dispatch_win(monkeypatch):
    """可跑到 _on_review_requested 任务提交点的桩：绕开 round 校验与注册表。"""
    win, session = _make_win("sid")
    session.messages = []
    win._message_batch = []
    win.backend = SimpleNamespace(tool_executor=MagicMock(), file_recorder=MagicMock())
    win._get_tool_call_ids_in_round = lambda ri: ["c1"]
    win._gen_thread_pool = MagicMock()
    # round_index=0 需落在合法 round 范围：patch 掉消息聚合/round 推导
    monkeypatch.setattr(
        "app.core.conversation.message_content.consolidate_messages", lambda msgs: msgs
    )
    monkeypatch.setattr(
        "app.core.conversation.message_content.get_user_round_ranges", lambda msgs: [(0, 1)]
    )
    # 注册表取值返回空集即可（write_tools 只作参数传给纯计算函数，此处不真正执行）
    reg = MagicMock()
    reg.tools_in_group.return_value = set()
    monkeypatch.setattr("app.tools.registry.ToolRegistry.get_instance", lambda: reg)
    return win


def test_callback_discards_on_session_switch(qapp, monkeypatch):
    win, session = _make_win("new-sid")
    warns = []
    monkeypatch.setattr("app.main_widget.InfoBar.warning", lambda *a, **k: warns.append(a))
    # 到达结果属于旧会话 → 丢弃，不触发子代理、不弹提示
    win._on_review_task_ready("old-sid", {"kind": "no_diff"}, "")
    win._execute_subagent_task.assert_not_called()
    assert warns == []


def test_callback_discards_when_destroyed(qapp):
    win, _ = _make_win("sid")
    win._is_destroyed = True
    win._on_review_task_ready("sid", {"kind": "ok", "task_description": "x", "file_count": 1}, "")
    win._execute_subagent_task.assert_not_called()


def test_callback_ok_triggers_subagent(qapp, monkeypatch):
    win, _ = _make_win("sid")
    monkeypatch.setattr("app.main_widget.InfoBar.success", lambda *a, **k: None)
    monkeypatch.setattr("app.main_widget.TabManagerWindow.get_instance", lambda: MagicMock())
    win._on_review_task_ready("sid", {"kind": "ok", "task_description": "desc", "file_count": 2}, "")
    win._execute_subagent_task.assert_called_once_with(
        agent_name="code-reviewer", task_description="desc", with_context=False
    )


def test_double_click_submits_single_task(qapp, monkeypatch):
    """连点去重：两次 _on_review_requested 只提交一个后台任务。"""
    win = _make_dispatch_win(monkeypatch)
    win._on_review_requested(0)
    win._on_review_requested(0)  # 第二次应被 in-flight 守卫挡住
    assert win._gen_thread_pool.start.call_count == 1
    assert win._review_in_flight is True


def test_callback_error_clears_flag_and_shows_error(qapp, monkeypatch):
    """后台抛异常（error 分支）：InfoBar.error 提示 + in-flight 位清空。"""
    win, _ = _make_win("sid")
    win._review_in_flight = True
    errors = []
    monkeypatch.setattr("app.main_widget.InfoBar.error", lambda *a, **k: errors.append(a))
    monkeypatch.setattr("app.main_widget.TabManagerWindow.get_instance", lambda: MagicMock())
    win._on_review_task_ready("sid", None, "boom")
    assert errors and errors[0][0] == "Review 失败"
    assert win._review_in_flight is False


def test_callback_destroyed_clears_flag(qapp):
    """销毁态早退也必须清位，否则下次点击被永久挡住。"""
    win, _ = _make_win("sid")
    win._is_destroyed = True
    win._review_in_flight = True
    win._on_review_task_ready("sid", {"kind": "ok", "task_description": "x", "file_count": 1}, "")
    assert win._review_in_flight is False
