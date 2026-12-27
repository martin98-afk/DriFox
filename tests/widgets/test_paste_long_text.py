from pathlib import Path

from PyQt5.QtCore import QMimeData

from plugins.qt_frontend.utils.input_context import read_context
from plugins.qt_frontend.widgets import bottom_input_area
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit


def _paste(edit, text):
    mime = QMimeData()
    mime.setText(text)
    edit.insertFromMimeData(mime)


def test_short_text_pastes_inline(qapp):
    edit = SendableTextEdit()
    dropped = []
    edit.files_dropped.connect(dropped.extend)
    _paste(edit, "短文本")
    assert edit.toPlainText() == "短文本"
    assert dropped == []
    edit.close()


def test_long_text_becomes_context_attachment(qapp, tmp_path, monkeypatch):
    from plugins.qt_frontend.utils import input_context

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    edit = SendableTextEdit()
    dropped = []
    edit.files_dropped.connect(dropped.extend)
    text = "长文本内容\n" * 3000  # 18000 字符 > 阈值
    _paste(edit, text)
    assert len(dropped) == 1
    path = dropped[0]
    assert Path(path).parent.parent == tmp_path / "input-context"
    assert read_context(path) == text
    plain = edit.toPlainText()
    assert plain.startswith("[[粘贴文本_") and plain.endswith("]] ")
    edit.close()


def test_long_text_strips_object_replacement(qapp, tmp_path, monkeypatch):
    from plugins.qt_frontend.utils import input_context

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    edit = SendableTextEdit()
    dropped = []
    edit.files_dropped.connect(dropped.extend)
    text = "\ufffc" + "a" * 12000
    _paste(edit, text)
    assert len(dropped) == 1
    assert read_context(dropped[0]) == "a" * 12000
    edit.close()


def test_huge_text_falls_back_to_txt_attachment(qapp, tmp_path, monkeypatch):
    from plugins.qt_frontend.utils import input_context

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    edit = SendableTextEdit()
    dropped = []
    edit.files_dropped.connect(dropped.extend)
    text = "x" * (256 * 1024 + 10)  # 超过 input-context 256 KiB 上限
    _paste(edit, text)
    assert len(dropped) == 1
    path = dropped[0]
    assert Path(path).parent == tmp_path / "attachments" / "paste"
    assert Path(path).suffix == ".txt"
    assert Path(path).read_text(encoding="utf-8") == text
    assert read_context(path) is None
    assert edit.toPlainText().startswith("[[粘贴文本_")
    edit.close()
