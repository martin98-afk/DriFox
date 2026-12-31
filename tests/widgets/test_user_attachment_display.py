"""用户附件只影响展示，不改变发送文本、复制及回看结果。"""

from types import SimpleNamespace

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage, QTextCursor
from PyQt5.QtWidgets import QApplication, QScrollArea, QWidget

from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.conversation.message_content import normalize_message
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow as Window
from plugins.qt_frontend.widgets.bottom_input_area import (
    _FILE_MENTION_PATH_PROP,
    _FILE_MENTION_TYPE,
    FileMentionObject,
)
from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout
from plugins.qt_frontend.widgets.ui_helpers import add_message_to_layout


def _card(qtbot, raw, paths, content, images=None):
    card = MessageCard(role="user")
    qtbot.addWidget(card)
    card.set_input_attachments(raw, paths, images, content)
    card.finish_streaming()
    card.resize(340, 260)
    card.show()
    QApplication.processEvents()
    return card


def test_attachment_keeps_short_conversation_bottom_aligned(qtbot, tmp_path):
    """助手回复折叠后，空白应留在首条消息上方，附件与操作行之间不能被撑开。"""
    area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(920, 720)
    container = QWidget()
    layout = ChatMessageLayout(container, area)
    layout.setAlignment(Qt.AlignBottom)
    area.setWidget(container)
    area.show()

    card = MessageCard(role="user")
    card.set_input_attachments("查看目录", [str(tmp_path)], [], f"查看目录\n{tmp_path}")
    card.finish_streaming()
    add_message_to_layout(card, layout)
    card.sync_width()
    reply = QWidget()
    reply.setFixedHeight(800)
    layout.addWidget(reply)
    qtbot.waitUntil(lambda: area.verticalScrollBar().maximum() > 0)

    reply.setFixedHeight(120)
    qtbot.waitUntil(lambda: area.verticalScrollBar().maximum() == 0)
    strip = card._file_strip
    assert strip.height() == strip.heightForWidth(strip.width())
    assert card.height() == card.sizeHint().height()
    assert card.geometry().bottom() + 1 + layout.spacing() == reply.y()
    assert reply.geometry().bottom() + 1 == container.height() - layout.contentsMargins().bottom()


def test_files_survive_reload_with_empty_text(qtbot, tmp_path):
    paths = [str(tmp_path / name) for name in ("说明文件.pdf", "设计项目", "源代码.py")]
    text = "\n".join(paths)
    session = ChatSession()
    session.add_user_message(text, _input_attachments=paths, _raw_input_text="")
    msg = normalize_message(session.messages[-1])
    for raw, files in [("", paths), (msg["_raw_input_text"], msg["_input_attachments"])]:
        card = _card(qtbot, raw, files, text)
        assert card._user_bubble.isHidden()
        assert [c.toolTip() for c in card._file_chips] == paths
        assert all(not hasattr(c, "_close_btn") for c in card._file_chips)
        assert not card.grab().isNull()
        assert all(c.isVisible() and c.width() > 0 for c in card._file_chips)
        card._copy_user_message()
        assert QApplication.clipboard().text() == text
        card.hide()


def test_manual_path_inline_reference_and_same_names(qtbot, tmp_path):
    paths = [str(tmp_path / folder / "a.txt") for folder in ("src", "dst")]
    raw = f"{paths[0]} 对比 [[a.txt]]"
    content = Window._build_user_text_with_attachments(None, raw, paths)
    card = _card(qtbot, raw, paths, content)
    assert card.viewer.get_plain_text() == f"{paths[0]} 对比 a.txt"
    assert card.get_plain_text() == content
    assert [c._readonly_name for c in card._file_chips] == ["src/a.txt", "dst/a.txt"]
    assert len({c._label.text() for c in card._file_chips}) == 2
    card.refresh_theme()
    assert card.viewer.get_plain_text() == f"{paths[0]} 对比 a.txt"


def test_inline_attachment_renders_as_pill(qtbot, tmp_path):
    """气泡里的 [[basename]] 占位符渲染为附件胶囊，复制口径不变。"""
    path = str(tmp_path / "截图_1224_204114.png")
    raw = "看下 [[截图_1224_204114.png]] 这个效果"
    content = raw.replace("[[截图_1224_204114.png]]", path)
    card = _card(qtbot, raw, [path], content)
    assert card.viewer.get_plain_text() == "看下 截图_1224_204114.png 这个效果"
    assert card.get_plain_text() == content
    doc = card.viewer.text_edit.document()
    pills = []
    block = doc.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.isValid() and frag.charFormat().objectType() == _FILE_MENTION_TYPE:
                pills.append(frag.charFormat().stringProperty(_FILE_MENTION_PATH_PROP))
            it += 1
        block = block.next()
    assert pills == [path]
    # 输入框默认完整显示文件名（不设上限），气泡仍限制宽度避免顶开排版
    assert FileMentionObject()._MAX_TEXT_WIDTH is None
    assert card.viewer._mention_object._MAX_TEXT_WIDTH == PlainTextViewer.MENTION_MAX_TEXT_WIDTH
    # 选中复制：胶囊展开为文件名，不留 U+FFFC
    cursor = card.viewer.text_edit.textCursor()
    cursor.select(QTextCursor.Document)
    card.viewer.text_edit.setTextCursor(cursor)
    card.viewer._copy_to_clipboard()
    assert QApplication.clipboard().text() == "看下 截图_1224_204114.png 这个效果"


def test_mixed_images_decode_failure_and_wrap(qtbot, tmp_path):
    pic = QImage(60, 60, QImage.Format_RGB32)
    pic.fill(0x3377AA)
    paths = [str(tmp_path / name) for name in ("image.png", "broken.png", "一个非常非常长的文件名测试专用文档.pdf", "notes.md")]
    assert pic.save(paths[0])
    (tmp_path / "broken.png").touch()
    card = _card(qtbot, "看下", paths, "看下\n" + "\n".join(paths), paths[:2])
    qtbot.waitUntil(lambda: not card._thumbnail_jobs, timeout=5000)
    assert card.viewer.get_plain_text() == "看下"
    # 流式布局只包含图片，损坏的图片仍走下方文件标签。
    layout = card._image_strip_lay
    assert layout is not None and layout.count() == 1
    item = layout.itemAt(0)
    assert item is not None
    thumb = item.widget()
    assert thumb is not None and thumb.toolTip() == paths[0]
    assert {c.toolTip() for c in card._file_chips} == set(paths[1:])
    card.resize(285, 360)
    qtbot.wait(30)
    assert not card.grab().isNull()
    area = card._file_strip.rect()
    assert all(area.contains(c.geometry()) for c in card._file_chips), (area, [c.geometry() for c in card._file_chips])
    assert len({c.y() for c in card._file_chips}) > 1


def test_queue_edit_replaces_stale_snapshot():
    host = SimpleNamespace(
        _pending_message_queue=[], _pending_message_seq=0, _refresh_queue_card=lambda: None,
        _get_session_model_config=lambda sid: {},
    )
    meta = {"_input_attachments": ["file.pdf"], "_raw_input_text": "旧"}
    Window._enqueue_pending_message(host, "旧\nfile.pdf", [], input_meta=meta)
    entry = host._pending_message_queue[0]
    Window._on_queue_edit_requested(host, entry["id"], "新\nfile.pdf")
    assert entry["input_meta"]["_raw_input_text"] == "新"
    Window._on_queue_edit_requested(host, entry["id"], "修改为纯文本")
    assert not entry.get("input_meta")


def test_interject_snapshot_reaches_worker_and_card():
    messages = []
    shown = []
    host = SimpleNamespace(
        _get_session_model_config=lambda sid: {},
        session_manager=SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="s1", metadata={})),
        history_manager=SimpleNamespace(writes_message_log=True),
        backend=SimpleNamespace(queue_hook=lambda message: messages.append(message) is None),
        _append_user_message=lambda text, **kwargs: shown.append(kwargs), _should_follow_bottom=lambda: False,
    )
    meta = {"_input_attachments": ["file.pdf"], "_raw_input_text": ""}
    Window._interject_entry(host, {"text": "file.pdf", "input_meta": meta}, show_user_card=True)
    assert messages[0]["_delivery_session_id"] == "s1"
    assert messages[0]["content"] == "file.pdf"
    assert messages[0]["_input_attachments"] == ["file.pdf"]
    assert shown[0]["input_meta"] == meta


def test_sent_reflow(qtbot, tmp_path, monkeypatch):
    from plugins.qt_frontend.utils import input_context

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(805, 450)
    container = QWidget()
    layout = ChatMessageLayout(container, area)
    layout.setContentsMargins(6, 8, 6, 2)
    layout.setAlignment(Qt.AlignBottom)
    area.setWidget(container)
    area.show()
    names = ["三个认识误区与解读相关的新闻报道内容", "div:nth-of-type(2)"]
    paths = [input_context.create_context(f"元素 {i} · {names[i % 2]}", "内容") for i in range(1, 17)]
    card = MessageCard(role="user")
    card.set_input_attachments("1231", paths, [], "1231\n内容")
    card.finish_streaming()
    add_message_to_layout(card, layout)
    strip = card._file_strip
    chips = card._file_chips
    assert len(chips) == 16
    for w, rows in ((805, 6), (383, 8), (300, 16), (383, 8), (805, 6)):
        area.resize(w, 450)
        card.sync_width(force=True)
        if w == 300:
            for chip in chips:
                chip._label.setStyleSheet("font-size: 18px; border: none; padding: 0")
        qtbot.waitUntil(
            lambda: len({c.y() for c in chips}) == rows
            and strip.height() == strip.heightForWidth(strip.width())
            and strip.rect().contains(chips[-1].geometry())
            and card.height() == card.sizeHint().height()
        )
        assert card.rect().contains(strip.geometry())
        assert strip.geometry().bottom() < card._footer_wrap.y()
        assert card._user_bubble.width() < strip.width()
        assert chips[-1].geometry().right() == strip.width() - strip.layout().contentsMargins().right() - 1
        for i, chip in enumerate(chips, 1):
            assert chip.isVisible() and strip.rect().contains(chip.geometry())
            label = chip._label
            assert label.text().startswith(f"元素 {i}")
            assert label.fontMetrics().horizontalAdvance(label.text()) <= label.contentsRect().width()


def test_file_links_keep_unreferenced_attachments_and_ignore_drag(qapp, qtbot, tmp_path):
    from PyQt5.QtCore import QEvent, QPoint, QPointF
    from PyQt5.QtGui import QMouseEvent

    folder = str(tmp_path / "nox_controller") + "/"
    extra = str(tmp_path / "记录.md")
    raw = "核对 [[nox_controller]] 目录"
    card = _card(qtbot, raw, [folder, extra], raw.replace("[[nox_controller]]", folder))
    assert [chip.filepath for chip in card._file_chips] == [extra]
    assert isinstance(card.viewer, PlainTextViewer)
    assert card.viewer.get_plain_text() == "核对 nox_controller 目录"
    opened = []
    card._on_open_file_requested = opened.append
    edit = card.viewer.text_edit
    assert edit is not None
    view, doc = edit.viewport(), edit.document()
    assert doc is not None and view is not None
    rect = edit.cursorRect(doc.find(chr(65532)))
    hit = QPoint(rect.x() - 4, rect.center().y())
    qtbot.mouseClick(view, Qt.MouseButton.LeftButton, pos=hit)
    assert opened == [str(tmp_path / "nox_controller")]
    qtbot.mouseClick(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, pos=hit)
    qtbot.mousePress(view, Qt.MouseButton.LeftButton, pos=hit)
    end = QPoint(5, hit.y())
    drag = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(end),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    qapp.sendEvent(view, drag)
    qtbot.mouseRelease(view, Qt.MouseButton.LeftButton, pos=end)
    assert len(opened) == 1 and edit.textCursor().hasSelection()
    card.viewer._copy_to_clipboard()
    clipboard = QApplication.clipboard()
    assert clipboard is not None and clipboard.text() == "核对 nox_controller"
