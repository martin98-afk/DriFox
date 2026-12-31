"""真实 Qt 发送路径。用内存引擎记录最终提交的输入。"""

from pathlib import Path

import pytest

from tests.ui.test_unified_session_flow import flow as flow

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("kind", ["file", "inline", "code", "array", "plain"])
def test_prompt_integrity(flow, monkeypatch, tmp_path, kind):
    mw = flow["mw"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    path = tmp_path / ("A  B.txt" if kind in ("file", "inline") else "data.txt")
    path.touch()
    prompt = {
        "file": "请打开附件",
        "inline": "请打开 [[A  B.txt]]",
        "code": "def f(x):\n    if x:\n        return 1\n    return 0",
        "array": "解释 x = [[1, 2]]",
        "plain": "def f(x):\n    if x:\n        return 1\n    return 0",
    }[kind]
    mw._on_send_clicked(prompt, attachment_paths=[] if kind == "plain" else [str(path)])
    flow["qtbot"].waitUntil(lambda: bool(engine.sent))
    text = engine.sent[0][0]
    engine.emit("stream_finished", "完成")
    if kind in ("file", "inline"):
        assert str(path) in text and Path(text.removeprefix("请打开附件").removeprefix("请打开").strip()).is_file()
    else:
        assert prompt in text


def test_same_basename_follows_editor_order(flow, monkeypatch, tmp_path):
    from PyQt5.QtGui import QTextCursor

    mw = flow["mw"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    a, b = [tmp_path / subdir / "同名.txt" for subdir in ("A", "B")]
    for path in (a, b):
        path.parent.mkdir()
        path.touch()
    area = mw.input_area
    area.insert_attachments([str(a)])
    area.moveCursor(QTextCursor.Start)
    area.insert_attachments([str(b)])
    assert area.inline_file_paths() == [str(b), str(a)]
    mw._on_send_clicked()
    flow["qtbot"].waitUntil(lambda: bool(engine.sent))
    text = engine.sent[0][0]
    engine.emit("stream_finished", "完成")
    assert text.split() == [str(b), str(a)]
    assert mw._input_history_cache[0]["attachments"] == [str(b), str(a)]


def test_explicit_attachments_are_recorded_in_history(flow, monkeypatch, tmp_path):
    mw = flow["mw"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    path = tmp_path / "实际发送.txt"
    path.touch()
    mw._on_send_clicked("打开", attachment_paths=[str(path)])
    flow["qtbot"].waitUntil(lambda: bool(engine.sent))
    engine.emit("stream_finished", "完成")
    assert mw._input_history_cache[0]["attachments"] == [str(path)]


def test_replacing_same_named_file_keeps_only_current_path_on_undo_and_redo(flow, tmp_path):
    mw = flow["mw"]
    mw._create_new_session(force_in_place=True)
    flow["history_sids"].add(mw._current_session_id)
    area = mw.input_area
    a, b = [tmp_path / subdir / "同名.txt" for subdir in ("A", "B")]
    for path in (a, b):
        path.parent.mkdir()
        path.touch()
    area.insert_attachments([str(a)])
    area.selectAll()
    area.insert_attachments([str(b)])
    snapshots = []
    try:
        for action in (None, area.undo, area.redo):
            if action:
                action()
            snapshots.append((area.inline_file_paths(), list(mw._attachments)))
    finally:
        mw._clear_input_area()
        mw._clear_attachments()
    assert snapshots == [([str(path)], [str(path)]) for path in (b, a, b)]


def test_session_title_cannot_consume_a_file_placeholder(flow, monkeypatch, tmp_path):
    mw = flow["mw"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    mw._create_new_session(force_in_place=True)
    sid = mw._current_session_id
    flow["history_sids"].add(sid)
    engine = flow["engines"][sid]
    path = tmp_path / "记录.md"
    path.touch()
    area = mw.input_area
    title = "🦊 回看 [[记录.md]]"
    area.insert_session_mention("ref-b", title)
    area.insertPlainText("请比较 ")
    area.insert_attachments([str(path)])
    mw._on_send_clicked()
    flow["qtbot"].waitUntil(lambda: bool(engine.sent))
    text = engine.sent[0][0]
    engine.emit("stream_finished", "完成")
    assert text == f"@{title} 请比较 {path}"
