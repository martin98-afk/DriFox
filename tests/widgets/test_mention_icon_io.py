"""引用图标的目录探测不占用界面线程，回执只影响图标。"""

from threading import Event, get_ident

from PyQt5.QtCore import QEvent
from PyQt5.QtGui import QImage, QPainter

from plugins.qt_frontend.widgets import bottom_input_area as inputs


def _draw(doc):
    frame = QImage(700, 160, QImage.Format_ARGB32_Premultiplied)
    frame.fill(0)
    painter = QPainter(frame)
    try:
        doc.drawContents(painter)
    finally:
        painter.end()
    return frame


def test_directory_icons_never_block_typing(qapp, qtbot, tmp_path, monkeypatch):
    edit = inputs.SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(680, 120)
    edit.show()
    folder = tmp_path / "folder.py"
    folder.mkdir()
    file = tmp_path / "main.py"
    file.touch()
    paths = [str(file), str(folder)]
    main = get_ident()
    probes = []
    release = Event()
    isdir = inputs.os.path.isdir

    def detect(path):
        if path in paths:
            probes.append((path, get_ident()))
            if main != get_ident():
                release.wait(5)
        return isdir(path)

    monkeypatch.setattr(inputs.os.path, "isdir", detect)
    try:
        edit.insert_attachments(paths)
        doc = edit.document()
        assert doc is not None
        _draw(doc)
        assert not any(tid == main for _, tid in probes)
        qtbot.waitUntil(lambda: bool(probes))
        edit.insertPlainText("补充说明")
        qapp.processEvents()
        assert edit.toPlainText() == "[[main.py]] [[folder.py]] 补充说明"
        before = _draw(doc)
        position = edit.cursorRect()
        revision = doc.revision()
        size = doc.size()
        updates = []
        layout = doc.documentLayout()
        assert layout is not None
        layout.update.connect(updates.append)
    finally:
        release.set()

    qtbot.waitUntil(lambda: bool(updates) and _draw(doc) != before)
    viewport = edit.viewport()
    assert viewport is not None
    for _ in range(6):
        assert not viewport.grab().isNull()
    assert sorted(p for p, _ in probes) == sorted(paths)
    assert all(tid != main for _, tid in probes)
    assert doc.revision() == revision and doc.size() == size
    assert edit.cursorRect() == position
    edit.undo()
    assert edit.toPlainText() == "[[main.py]] [[folder.py]] "


def test_discard_reply_after_document_closed(qapp, qtbot, tmp_path, monkeypatch):
    edit = inputs.SendableTextEdit()
    edit.resize(680, 120)
    edit.show()
    folder = str(tmp_path / "closing")
    release, started, finished = Event(), Event(), Event()
    main = get_ident()
    isdir = inputs.os.path.isdir

    def detect(path):
        if path == folder and get_ident() != main:
            started.set()
            release.wait(5)
            finished.set()
            return True
        return isdir(path)

    monkeypatch.setattr(inputs.os.path, "isdir", detect)
    try:
        edit.insert_attachments([folder])
        _draw(edit.document())
        qtbot.waitUntil(started.is_set)
    finally:
        edit.deleteLater()
        qapp.sendPostedEvents(edit, QEvent.Type.DeferredDelete)
        release.set()
    qtbot.waitUntil(finished.is_set)
    qapp.processEvents()


def test_directory_recheck_keeps_icon_until_result(qtbot, monkeypatch, tmp_path):
    from PyQt5.QtGui import QTextDocument

    from plugins.qt_frontend.widgets import mention_directories

    doc = QTextDocument()
    icons = mention_directories.MentionDirectories(doc)
    now = 0
    monkeypatch.setattr(mention_directories, "monotonic", lambda: now)
    path = tmp_path / "目录.txt"
    path.mkdir()
    target = str(path)
    assert not icons.is_directory(target, doc)
    qtbot.waitUntil(lambda: icons.is_directory(target, doc))
    path.rmdir()
    path.touch()
    now = 60
    assert icons.is_directory(target, doc)
    qtbot.waitUntil(lambda: not icons.is_directory(target, doc))
