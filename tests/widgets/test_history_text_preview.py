"""慢启动时短正文先可读，网页就绪和滚动锚点仍按真实状态判断。"""

from PyQt5.QtWidgets import QWidget


def test_cold_history_paints_only_current_public_text(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    # 固定在网页没有交付第一帧的状态，比较实际绘制的像素。
    monkeypatch.setattr(CodeWebViewer, "_load_skeleton", lambda self: None)
    card = QWidget()
    qtbot.addWidget(card)
    viewer = card.viewer = CodeWebViewer(QWidget(card))
    viewer.resize(460, 40)
    viewer._is_history = True
    viewer._streaming = False
    text = "第六个回答\n\n这是一段短回复。"
    viewer._markdown_text = text
    card._content_data = [{"type": "text", "text": text}]
    card._source_message = {}

    def image():
        return viewer.grab().toImage()

    blank = image()
    card._source_message = {"role": "assistant", "content": text}
    preview = image()
    assert preview != blank
    assert viewer.height() == 40 and not viewer._is_js_ready
    assert viewer._page._dom_text_len < 0

    for key, value in (("reasoning_content", "隐藏"), ("tool_calls", [{}]), ("content", "另一轮")):
        card._source_message[key] = value
        assert image() == blank
        card._source_message.pop(key)
    card._source_message["content"] = text
    card._content_data.append({"type": "tool_result"})
    assert image() == blank
    card._content_data.pop()
    viewer._page._dom_text_len = 8
    assert image() == blank
    viewer._page._dom_text_len = -1
    viewer._streaming = True
    assert image() == blank
    viewer._streaming = False
    assert image() == preview
    viewer._is_js_ready = True
    assert image() == blank
    viewer.cleanup()


def test_cold_long_reply_draws_body_until_web_text_arrives(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    monkeypatch.setattr(CodeWebViewer, "_load_skeleton", lambda self: None)
    card = QWidget()
    qtbot.addWidget(card)
    viewer = card.viewer = CodeWebViewer(QWidget(card))
    viewer.resize(640, 40)
    viewer._is_history = True
    viewer._streaming = False

    def bind(text):
        viewer._markdown_text = text
        card._content_data = [{"type": "text", "text": text}]
        card._source_message = {"role": "assistant", "content": text}

    text = "标题\n\n" + "正文内容。" * 420
    for extra in ("**格式**", "<标签>", "\n\n  代码", "[链接](url)"):
        bind(text + extra)
        viewer._prepare_cold_document(640)
        assert viewer.height() == 40
    bind(text)
    for key in ("reasoning_content", "tool_calls", "_image_attachments"):
        card._source_message[key] = ["隐藏"]
        viewer._prepare_cold_document(640)
        assert viewer.height() == 40
        del card._source_message[key]
    viewer._prepare_cold_document(640)
    assert viewer.height() > 500 and viewer._page._dom_text_len < 0
    assert viewer._cold_document.toPlainText().endswith("正文内容。" * 420)
    preview = viewer.grab().toImage()
    viewer._is_js_ready = True
    assert viewer.grab().toImage() == preview
    viewer._page._dom_text_len = len(text)
    blank = viewer.grab().toImage()
    assert preview.copy(0, 300, 640, 200) != blank.copy(0, 300, 640, 200)
    assert viewer._cold_document is None
    viewer._page._dom_text_len = -1
    viewer._is_js_ready = False
    viewer._prepare_cold_document(640)
    viewer._markdown_text = ""
    assert viewer.grab().toImage() == blank
    viewer.cleanup()


def test_resumed_stream_preview_stops_on_new_content(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    monkeypatch.setattr(CodeWebViewer, "_load_skeleton", lambda self: None)
    card = QWidget()
    qtbot.addWidget(card)
    viewer = card.viewer = CodeWebViewer(QWidget(card))
    viewer.resize(640, 40)
    viewer._is_history = False
    viewer._streaming = True
    viewer._is_js_ready = True
    card.role = "assistant"
    text = "后台收到的普通段落。\n\n" * 60
    block = {"type": "text", "text": text}
    card._content_data = [block]
    assert not viewer._cold_history_excerpt()
    viewer._prepare_cold_document(640)
    assert viewer.height() > 500
    preview = viewer.grab().toImage()
    block["_pend"] = ["后续内容"]
    assert viewer.grab().toImage() != preview
    assert viewer._cold_document is None
    viewer.cleanup()
