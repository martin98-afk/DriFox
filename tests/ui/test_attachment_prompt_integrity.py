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
