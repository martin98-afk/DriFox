# -*- coding: utf-8 -*-
r"""发送输入元数据 + 撤回保真回填（2026-09-16 回溯乱码 / 撤回渲染异常回归）

背景
----
带附件消息发送时占位符被替换为完整路径，消息上只留终态文本：
- 撤回（撤销到这里）回填的是不可逆的展开终态，附件 chips 丢失、
  再次编辑发送必然偏离原消息（渲染"不正常"的根因）
- @提及胶囊展开与路径替换零分隔粘连（"@空D:\..."），mention 语义失效
- 历史恢复全选导致键入首字符即静默清空整条正文

修复
----
- 发送链路在消息上挂 ``_raw_input_text``（占位符形式正文）+
  ``_input_attachments``（全量附件路径），撤回依此保真回填
- 占位符替换为路径时前后补空格分隔
- mention 还原后边界白名单补 ``[``（``@空[[b]]`` 场景）
- 历史恢复光标置尾替代全选

设计说明：重依赖用 __new__ 绕过 + MagicMock 隔离（同 test_team_mail_preserve_input）
"""

import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.conversation.message_content import normalize_message

# ==================== 数据层：session 消息标记 ====================


def test_add_user_message_persists_input_metadata():
    s = ChatSession(name="t")
    s.add_user_message(
        "正文",
        _input_attachments=["D:/x/hub", "D:/y/a.png"],
        _raw_input_text="当前 [[hub]] [[a.png]]",
    )
    assert s.messages[-1]["_input_attachments"] == ["D:/x/hub", "D:/y/a.png"]
    assert s.messages[-1]["_raw_input_text"] == "当前 [[hub]] [[a.png]]"


def test_add_user_message_skips_empty_input_metadata():
    s = ChatSession(name="t")
    s.add_user_message("纯文本", _input_attachments=[], _raw_input_text="")
    assert "_input_attachments" not in s.messages[-1]
    assert "_raw_input_text" not in s.messages[-1]


def test_normalize_message_keeps_input_metadata():
    """白名单验证：字段缺失会被 consolidate_messages 剥掉，撤回无法保真回填。"""
    msg = normalize_message(
        {
            "role": "user",
            "content": "正文",
            "_input_attachments": ["D:/x/hub"],
            "_raw_input_text": "[[hub]] 看下",
            "ts_ms": 1,
        }
    )
    assert msg["_input_attachments"] == ["D:/x/hub"]
    assert msg["_raw_input_text"] == "[[hub]] 看下"


def test_normalize_message_drops_invalid_input_metadata():
    msg = normalize_message(
        {"role": "user", "content": "x", "_input_attachments": "bad", "_raw_input_text": 123, "ts_ms": 1}
    )
    assert "_input_attachments" not in msg
    assert "_raw_input_text" not in msg


# ==================== 发送链路：engine_kwargs 透传 ====================


@pytest.mark.parametrize("with_image", [False, True])
def test_deferred_send_passes_input_metadata_to_engine(with_image):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    host = MagicMock()
    host._deferred_send_pending = 1
    host._is_destroyed = False
    host.backend.engine_state.is_streaming = False
    paths = ["D:/x/a.png" if with_image else "D:/x/a.txt"]
    raw = "看看 [[" + paths[0].split("/")[-1] + "]]"
    content = [{"type": "text", "text": "看看"}] if with_image else None
    OpenAIChatToolWindow._finish_deferred_send(
        host, "看看", None, paths if with_image else None, paths, raw,
        session=ChatSession(), assistant_card=MagicMock(), user_content=content,
    )

    kwargs = host.backend.send_message_to_engine.call_args.kwargs
    assert kwargs["_input_attachments"] == paths
    assert kwargs["_raw_input_text"] == raw


# ==================== 发送构建：mention 与路径分隔 ====================


def _make_builder(attachments):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    inst._attachments = list(attachments)
    return inst


def test_build_text_separates_mention_and_path():
    """@胶囊与占位符紧邻（用户删掉空格的编辑产物）→ 替换后不得粘连"""
    inst = _make_builder([r"D:\x\assistant_hub", r"C:\t\a.png"])
    out = inst._build_user_text_with_attachments("@空[[assistant_hub]]@空[[a.png]]@空")
    assert "@空D:" not in out, "mention 与路径不得粘连"
    assert "@空 D:\\x\\assistant_hub" in out
    assert "@空 C:\\t\\a.png" in out


def test_build_text_inline_placeholder_keeps_surroundings():
    """正文内联占位符：替换后前后留一个空格，多余空白压缩"""
    inst = _make_builder([r"C:\t\a.png"])
    out = inst._build_user_text_with_attachments("当前 [[a.png]] 上面的列表")
    assert out == "当前 C:\\t\\a.png 上面的列表"


def test_build_text_unused_appended_with_newline():
    """未在正文引用的附件：保持既有行为，换行拼到末尾"""
    inst = _make_builder([r"C:\t\a.png", r"C:\t\b.png"])
    out = inst._build_user_text_with_attachments("看这两个")
    assert out == "看这两个\nC:\\t\\a.png\nC:\\t\\b.png"


def test_build_text_no_attachments_preserves_literal_brackets():
    """无附件时不能仅凭双括号删除用户正文"""
    inst = _make_builder([])
    out = inst._build_user_text_with_attachments("当前 [[gone.png]] 上面的")
    assert out == "当前 [[gone.png]] 上面的"


# ==================== 撤回：保真回填 ====================


def _make_undo_instance():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    inst._message_batch = []
    inst._clear_attachments = MagicMock()
    inst._add_attachment = MagicMock()
    inst._rebuild_attachment_chips = MagicMock()
    inst.input_area = MagicMock()
    return inst


def test_extract_undo_input_meta_from_batch(qapp):
    """截断前元数据提取：从 _message_batch 按 card._message_index 取标记"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    inst = _make_undo_instance()
    inst._message_batch = [
        (
            {
                "role": "user",
                "_raw_input_text": "当前 [[hub]]",
                "_input_attachments": [r"D:\x\hub"],
            },
            MagicMock(),
        )
    ]
    card = MagicMock()
    card._message_index = 0
    raw, atts = OpenAIChatToolWindow._extract_undo_input_meta(inst, card)
    assert raw == "当前 [[hub]]"
    assert atts == [r"D:\x\hub"]


def test_extract_undo_input_meta_out_of_range(qapp):
    """截断后批次已重建（索引越界/指向非 user）→ 返回 (None, None) 走降级"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    inst = _make_undo_instance()
    inst._message_batch = [({"role": "assistant"}, MagicMock())]
    card = MagicMock()
    card._message_index = 0
    assert OpenAIChatToolWindow._extract_undo_input_meta(inst, card) == (None, None)

    card2 = MagicMock()
    card2._message_index = 99  # 越界
    assert OpenAIChatToolWindow._extract_undo_input_meta(inst, card2) == (None, None)


def test_restore_input_uses_raw_metadata(qapp, monkeypatch):
    """带原始输入元数据 → 回填占位符正文 + 重建 chips（保真路径）"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    monkeypatch.setattr(os.path, "exists", lambda p: True)
    inst = _make_undo_instance()
    card = MagicMock()
    OpenAIChatToolWindow._restore_input_after_undo(
        inst, card, raw_text="当前 [[hub]] [[a.png]]", atts=[r"D:\x\hub", r"C:\t\a.png"]
    )

    inst._rebuild_attachment_chips.assert_called_once()
    assert inst._add_attachment.call_count == 2
    # 正文回填为占位符形式，并做胶囊还原
    assert inst.input_area.setPlainText.call_args.args[0] == "当前 [[hub]] [[a.png]]"
    inst.input_area.convert_placeholders_to_mentions.assert_called_once_with([r"D:\x\hub", r"C:\t\a.png"])
    # 光标置尾
    assert inst.input_area.setTextCursor.called


def test_restore_input_skips_missing_files(qapp, monkeypatch):
    """失效路径不重建 chip（与历史模式附件恢复同口径）"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    monkeypatch.setattr(os.path, "exists", lambda p: p == r"D:\alive")
    inst = _make_undo_instance()
    card = MagicMock()
    OpenAIChatToolWindow._restore_input_after_undo(inst, card, raw_text="看下", atts=[r"D:\alive", r"D:\dead"])

    inst._add_attachment.assert_called_once_with(r"D:\alive")
    inst.input_area.convert_placeholders_to_mentions.assert_called_once_with([r"D:\alive"])


def test_restore_input_fallback_without_metadata(qapp, monkeypatch):
    """旧消息无标记 → 降级纯文本回填（旧行为）"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from tests.main_window_source import method_module

    inst = _make_undo_instance()
    card = MagicMock()
    restore = MagicMock()
    monkeypatch.setattr(method_module("_restore_input_after_undo"), "restore_input_from_card", restore)
    OpenAIChatToolWindow._restore_input_after_undo(inst, card)
    restore.assert_called_once_with(inst.input_area, card)
    inst._rebuild_attachment_chips.assert_not_called()


# ==================== 输入框：mention 还原 + 历史光标 ====================


def test_mention_span_matches_before_placeholder(qapp):
    """@空[[b]] 相邻形态（后边界补 `[`）：mention 可还原为胶囊"""
    from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit

    box = SendableTextEdit()
    spans = box._find_assistant_mention_spans("@空[[a.png]] @空", {"空": "#000000"})
    # 位置 0（[[ 前相邻）+ 串尾两处命中
    assert (0, 2) in [(s, e) for s, e, _ in spans]


def test_history_restore_cursor_at_end(qapp):
    """历史恢复后光标置尾（非全选）：键入首字符不再清空整条正文"""
    from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit

    box = SendableTextEdit()
    box.load_history([{"text": "hello 世界", "attachments": []}])
    box._navigate_history(1)
    assert box.toPlainText() == "hello 世界"
    assert box.textCursor().position() == len("hello 世界")
