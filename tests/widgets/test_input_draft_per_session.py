# -*- coding: utf-8 -*-
"""输入框草稿按会话隔离回归测试

问题：输入框属于唯一对话视图，切换会话时不清空也不恢复文本，
所有会话共享同一份输入内容（在 A 会话输入的文本切到 B 仍原样可见）。

修复：textChanged 把输入框文本写入 ``_input_draft_texts[当前 session_id]``；
会话切换/新建/归档后调用 ``_restore_input_draft_for_session`` 恢复目标会话
草稿（无草稿则清空），并屏蔽附件反向同步与斜杠命令触发。
"""

import ast
from pathlib import Path
from types import MethodType

from app.main_widget import OpenAIChatToolWindow
from app.widgets.bottom_input_area import SendableTextEdit

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_PATH = _REPO_ROOT / "app" / "main_widget.py"


def _make_host(initial_sid: str = "sid-a"):
    class _Host:
        _is_destroyed = False
        _input_draft_texts = {}
        _restoring_input_draft = False
        _attachments = []

    host = _Host()
    host._current_session_id = initial_sid
    host.input_area = SendableTextEdit()
    host.input_area._initializing = False
    host._on_input_draft_text_changed = MethodType(
        OpenAIChatToolWindow._on_input_draft_text_changed, host
    )
    host._restore_input_draft_for_session = MethodType(
        OpenAIChatToolWindow._restore_input_draft_for_session, host
    )
    host.input_area.textChanged.connect(host._on_input_draft_text_changed)
    return host


def test_drafts_are_saved_and_restored_per_session():
    """不同会话保留各自输入框文本，切换后不互相串台。"""
    host = _make_host("sid-a")
    area = host.input_area

    area.setPlainText("会话 A 的草稿")
    assert host._input_draft_texts == {"sid-a": "会话 A 的草稿"}

    # 切到会话 B：恢复 B 的草稿（无 → 清空），A 的文本留在 A 名下
    host._current_session_id = "sid-b"
    host._restore_input_draft_for_session("sid-b")
    assert area.toPlainText() == ""
    assert host._input_draft_texts == {"sid-a": "会话 A 的草稿"}

    area.setPlainText("会话 B 的草稿")
    assert host._input_draft_texts["sid-b"] == "会话 B 的草稿"

    # 切回 A 恢复 A 的草稿，再切 B 恢复 B 的草稿
    host._current_session_id = "sid-a"
    host._restore_input_draft_for_session("sid-a")
    assert area.toPlainText() == "会话 A 的草稿"
    host._current_session_id = "sid-b"
    host._restore_input_draft_for_session("sid-b")
    assert area.toPlainText() == "会话 B 的草稿"


def test_restore_does_not_trigger_attachment_removal_or_slash_card():
    """恢复草稿是程序化回填：不误删附件、不以 / 开头自动弹命令卡片。"""
    host = _make_host("sid-a")
    area = host.input_area
    removed = []
    area.attachmentsRemoved.connect(lambda names: removed.append(list(names)))

    area.setPlainText("[[note.txt]] 正文")
    assert "note.txt" in area.toPlainText()

    # 切到空白会话 B：正文占位符随回填消失，不得上报成用户删除附件
    host._current_session_id = "sid-b"
    host._restore_input_draft_for_session("sid-b")
    assert area.toPlainText() == ""
    assert removed == []

    # 切回 A：恢复以 / 开头的草稿不得走正常 / 触发链路
    host._input_draft_texts["sid-a"] = "/run"
    host._current_session_id = "sid-a"
    host._restore_input_draft_for_session("sid-a")
    assert area.toPlainText() == "/run"
    assert area._suppress_slash_trigger is False  # 已被此次 textChanged 消费
    assert area._slash_trigger_pos == -1


def _load_class() -> ast.ClassDef:
    tree = ast.parse(_SRC_PATH.read_text(encoding="utf-8"), filename=str(_SRC_PATH))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "OpenAIChatToolWindow":
            return node
    raise AssertionError("未找到 OpenAIChatToolWindow")


def _get_method(cls: ast.ClassDef, name: str) -> ast.FunctionDef:
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"未找到方法 {name}")


def _calls_attr(method: ast.FunctionDef, attr: str) -> bool:
    for node in ast.walk(method):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == attr:
            return True
    return False


def test_draft_wiring_in_session_switch_paths():
    """输入框信号已接线，且会话切换/新建路径都会恢复草稿。"""
    cls = _load_class()

    setup = _get_method(cls, "setup_ui")
    connected = False
    for node in ast.walk(setup):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "connect"
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "textChanged"
            and node.args
            and isinstance(node.args[0], ast.Attribute)
            and node.args[0].attr == "_on_input_draft_text_changed"
        ):
            connected = True
            break
    assert connected, "setup_ui 必须把 input_area.textChanged 接到 _on_input_draft_text_changed"

    for name in (
        "_display_current_session",
        "_create_new_session",
        "_reset_after_chat_removal",
        "_on_team_archive_requested",
    ):
        method = _get_method(cls, name)
        assert _calls_attr(method, "_restore_input_draft_for_session"), (
            f"{name} 必须恢复目标会话的输入框草稿"
        )
