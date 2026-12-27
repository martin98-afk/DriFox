"""迁移时只改需要的文本，保留原文件的 BOM、行尾和末行状态。"""

from tools.eol_guard import write_text_keep_eol


def test_keep_line_endings_when_moving_and_then_editing(tmp_path):
    original = b"\xef\xbb\xbfheader\r\none\ntwo\r\nlast"
    destination = tmp_path / "module.py"
    assert write_text_keep_eol(destination, original.decode(), reference=original) == "\r\n"
    assert destination.read_bytes() == original
    write_text_keep_eol(destination, destination.read_text(encoding="utf-8").replace("one", "changed"))
    assert destination.read_bytes() == original.replace(b"one", b"changed")


def test_mixed_insertions_only_use_dominant_style_for_new_lines(tmp_path):
    original = b"one\ntwo\r\nthree\r\n"
    path = tmp_path / "source.py"
    write_text_keep_eol(path, "one\ninserted\ntwo\nthree\n", reference=original)
    assert path.read_bytes() == b"one\ninserted\r\ntwo\r\nthree\r\n"
    write_text_keep_eol(path, "one\nthree\n")
    assert path.read_bytes() == b"one\nthree\r\n"
