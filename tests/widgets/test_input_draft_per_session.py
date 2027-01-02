# -*- coding: utf-8 -*-
"""输入框草稿按会话隔离回归测试

问题：输入框属于唯一对话视图，切换会话时不清空也不恢复文本，
所有会话共享同一份输入内容（在 A 会话输入的文本切到 B 仍原样可见）。

修复：textChanged 把输入框文本写入 ``_input_draft_texts[当前 session_id]``；
会话切换/新建/归档后调用 ``_restore_input_draft_for_session`` 恢复目标会话
草稿（无草稿则清空），并屏蔽附件反向同步与斜杠命令触发。
"""

import ast
from types import MethodType, SimpleNamespace

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin
from tests.main_window_source import method_module, method_node


def _make_host(initial_sid: str = "sid-a"):
    class _Host(SimpleNamespace):
        _is_destroyed = False
        _input_draft_texts = {}
        _restoring_input_draft = False
        _attachments = []
        _current_project = ""
        _is_temp_scope = False

    host = _Host()
    host._current_session_id = initial_sid
    host._attachments = []
    host._input_draft_attachments = {}
    host.input_area = SendableTextEdit()
    host.input_area._initializing = False
    host._input_draft_key = MethodType(
        OpenAIChatToolWindow._input_draft_key, host
    )
    host._on_input_draft_text_changed = MethodType(
        OpenAIChatToolWindow._on_input_draft_text_changed, host
    )
    host._restore_input_draft_for_session = MethodType(
        OpenAIChatToolWindow._restore_input_draft_for_session, host
    )
    host.input_area.draftTextChanged.connect(host._on_input_draft_text_changed)
    return host

class _FakeSessionManager:
    def __init__(self, current):
        self.current = current

    def get_current_session(self):
        return self.current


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


def _make_attachment_host(initial_sid: str = "sid-a"):
    host = _make_host(initial_sid)
    host._attachment_page = 0
    host._attach_container = SimpleNamespace(hide=lambda: None)
    host._rebuild_attachment_chips = lambda: None
    host._clear_attachment_chips = lambda: None
    host._add_attachment = MethodType(AttachmentInputMixin._add_attachment, host)
    host._clear_attachments = MethodType(AttachmentInputMixin._clear_attachments, host)
    host._sync_input_draft_attachments = MethodType(
        AttachmentInputMixin._sync_input_draft_attachments, host
    )
    return host


def test_attachments_are_saved_and_restored_per_session():
    """附件栏随会话草稿隔离：切会话恢复各自附件，无草稿则清空附件栏。"""
    host = _make_attachment_host("sid-a")
    area = host.input_area

    assert host._add_attachment("/tmp/a.txt") is True
    assert host._input_draft_attachments == {"sid-a": ["/tmp/a.txt"]}
    area.setPlainText("看下这个文件")

    # 切到无草稿会话 B：文本和附件都清空
    host._current_session_id = "sid-b"
    host._restore_input_draft_for_session("sid-b")
    assert area.toPlainText() == ""
    assert host._attachments == []
    assert host._input_draft_attachments["sid-a"] == ["/tmp/a.txt"]

    # B 自己加附件；切回 A 恢复 A 的文本 + 附件
    assert host._add_attachment("/tmp/b.png") is True
    assert host._input_draft_attachments["sid-b"] == ["/tmp/b.png"]
    host._current_session_id = "sid-a"
    host._restore_input_draft_for_session("sid-a")
    assert area.toPlainText() == "看下这个文件"
    assert host._attachments == ["/tmp/a.txt"]

    # 发送路径清空附件：当前会话的草稿附件同步移除
    host._clear_attachments()
    assert host._attachments == []
    assert "sid-a" not in host._input_draft_attachments
    assert host._input_draft_attachments["sid-b"] == ["/tmp/b.png"]


def _calls_attr(method: ast.FunctionDef, attr: str) -> bool:
    for node in ast.walk(method):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == attr:
            return True
    return False


def test_draft_wiring_in_session_switch_paths():
    """输入框信号已接线，且会话切换/新建路径都会恢复草稿。"""
    setup = method_node("setup_ui")
    connected = False
    for node in ast.walk(setup):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "connect"
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "draftTextChanged"
            and node.args
            and isinstance(node.args[0], ast.Attribute)
            and node.args[0].attr == "_on_input_draft_text_changed"
        ):
            connected = True
            break
    assert connected, "setup_ui 必须把 input_area.draftTextChanged 接到 _on_input_draft_text_changed"

    assert _calls_attr(method_node("_on_team_archive_requested"), "_reset_after_chat_removal")
    # Both synchronous and receipt-based new chat converge on the same finish
    # helper; verify that connection rather than requiring a duplicated call.
    assert _calls_attr(method_node("_create_new_session"), "_finish_new_session")
    for name in (
        "_display_current_session",
        "_finish_new_session",
        "_reset_after_chat_removal",
    ):
        method = method_node(name)
        assert _calls_attr(method, "_restore_input_draft_for_session"), (
            f"{name} 必须恢复目标会话的输入框草稿"
        )

def test_new_chat_draft_isolated_per_project():
    """新建草稿页输入内容按项目独立保存：切项目各自恢复，互不覆盖。"""
    host = _make_host("sid-draft-a")
    host.session_manager = _FakeSessionManager(SimpleNamespace(session_id="sid-draft-a", messages=[]))
    host._current_project = "项目A"
    area = host.input_area

    area.setPlainText("项目A的草稿")
    assert host._input_draft_texts == {"__draft__:项目A": "项目A的草稿"}

    # 切到项目 B：新建会话是空白草稿页，恢复 B 自己的草稿（空）
    host._current_project = "项目B"
    host._current_session_id = "sid-draft-b"
    host.session_manager.current = SimpleNamespace(session_id="sid-draft-b", messages=[])
    host._restore_input_draft_for_session("sid-draft-b")
    assert area.toPlainText() == ""
    assert host._input_draft_texts["__draft__:项目A"] == "项目A的草稿"

    area.setPlainText("项目B的草稿")
    assert host._input_draft_texts["__draft__:项目B"] == "项目B的草稿"

    # 切回项目 A（新 session_id 也是空白草稿页）：恢复 A 的草稿
    host._current_project = "项目A"
    host._current_session_id = "sid-draft-a2"
    host.session_manager.current = SimpleNamespace(session_id="sid-draft-a2", messages=[])
    host._restore_input_draft_for_session("sid-draft-a2")
    assert area.toPlainText() == "项目A的草稿"

    # 临时会话独立草稿槽：进入临时态恢复临时草稿（空），退出恢复项目草稿
    # 临时态仍属当前项目草稿页：输入框内容原样保留，不串到其他项目
    host._is_temp_scope = True
    host._restore_input_draft_for_session("sid-draft-a2")
    assert area.toPlainText() == "项目A的草稿"
    area.setPlainText("临时态编辑")
    assert host._input_draft_texts["__draft__:项目A"] == "临时态编辑"
    host._is_temp_scope = False

    # 草稿页清空输入框：删除该项目草稿，不残留旧文本
    area.setPlainText("")
    assert "__draft__:项目A" not in host._input_draft_texts
    area.setPlainText("")
    assert "__draft__:项目A" not in host._input_draft_texts


def test_input_after_first_send_belongs_to_streaming_session_before_user_is_saved(monkeypatch):
    host = _make_host()
    host._is_streaming = True
    monkeypatch.setattr(method_module("_input_draft_key"), "is_session_empty", lambda s: True)
    assert host._input_draft_key(session=SimpleNamespace(session_id="sid-a")) == "sid-a"
    assert host._input_draft_key(session=SimpleNamespace(session_id="sid-b")) == "__draft__:"
    host._is_streaming = False
    assert host._input_draft_key(session=SimpleNamespace(session_id="sid-a")) == "__draft__:"


def test_team_members_keep_independent_drafts_before_their_first_mail():
    host = _make_host()
    leader = SimpleNamespace(session_id="sid-a", metadata={"team": {"run_id": "run"}}, messages=[])
    plan = SimpleNamespace(session_id="sid-b", metadata={"team": {"run_id": "run"}}, messages=[])
    host.session_manager = _FakeSessionManager(leader)
    host.input_area.setPlainText("先核对")
    assert host._input_draft_texts == {"sid-a": "先核对"}
    host.session_manager.current = plan
    host._restore_input_draft_for_session("sid-b")
    assert host.input_area.toPlainText() == ""
    host.input_area.setPlainText("成员自己的草稿")
    leader.messages.append({"role": "user", "content": "自动收到的首封邮件", "_hook_event": "TeamMail"})
    host.session_manager.current = leader
    host._restore_input_draft_for_session("sid-a")
    assert host.input_area.toPlainText() == "先核对"
    assert host._input_draft_texts == {"sid-a": "先核对", "sid-b": "成员自己的草稿"}


def test_switch_equal_drafts_cannot_undo_previous_session():
    host = _make_host()
    area = host.input_area
    area.setPlainText("仅属于 A")
    area.selectAll()
    area.insertPlainText("相同")
    assert area.document().isUndoAvailable()
    host._input_draft_texts["sid-b"] = "相同"
    host._current_session_id = "sid-b"
    host._restore_input_draft_for_session("sid-b")
    area.undo()
    assert area.toPlainText() == "相同"
    assert host._input_draft_texts["sid-b"] == "相同"


def test_switch_blank_drafts_cannot_redo_previous_session():
    host = _make_host()
    area = host.input_area
    area.insertPlainText("仅属于 A")
    area.undo()
    assert area.document().isRedoAvailable()
    host._current_session_id = "sid-b"
    host._restore_input_draft_for_session("sid-b")
    area.redo()
    assert area.toPlainText() == ""


def test_same_session_refresh_keeps_undo():
    host = _make_host()
    area = host.input_area
    area.insertPlainText("修改")
    host._restore_input_draft_for_session("sid-a")
    area.undo()
    assert area.toPlainText() == ""



def test_async_activation_switches_draft_owner_at_visible_commit():
    host = _make_host("sid-a")
    a = SimpleNamespace(session_id="sid-a", messages=[{"role": "user", "content": "A"}])
    b = SimpleNamespace(session_id="sid-b", messages=[{"role": "user", "content": "B"}])
    host.session_manager = _FakeSessionManager(a)
    host.input_area.setPlainText("A draft")
    host._history_activation_pending = {"previous": a}
    # Worker mirror is already B but the editor remains on A.
    host.session_manager.current = b
    host.input_area.setPlainText("A latest")
    assert host._input_draft_texts == {"sid-a": "A latest"}
    # The visible session is now B, while the activation callback still owns
    # its gate (recovered text may be inserted synchronously at this point).
    host._current_session_id = "sid-b"
    host._restore_input_draft_for_session("sid-b")
    host.input_area.setPlainText("B recovered")
    assert host._input_draft_texts == {"sid-a": "A latest", "sid-b": "B recovered"}
    host._history_activation_pending = None
    host.session_manager.current = a
    host._current_session_id = "sid-a"
    host._restore_input_draft_for_session("sid-a")
    assert host.input_area.toPlainText() == "A latest"


def test_async_activation_attachment_owner_matches_text_owner():
    host = _make_attachment_host("sid-a")
    a = SimpleNamespace(session_id="sid-a", messages=[{"role": "user", "content": "A"}])
    b = SimpleNamespace(session_id="sid-b", messages=[{"role": "user", "content": "B"}])
    host.session_manager = _FakeSessionManager(b)
    host._history_activation_pending = {"previous": a}
    host._attachments = ["a.txt"]
    AttachmentInputMixin._sync_input_draft_attachments(host)
    assert host._input_draft_attachments["sid-a"] == ["a.txt"]
    host._current_session_id = "sid-b"
    host._attachments = ["b.txt"]
    AttachmentInputMixin._sync_input_draft_attachments(host)
    assert host._input_draft_attachments == {"sid-a": ["a.txt"], "sid-b": ["b.txt"]}
