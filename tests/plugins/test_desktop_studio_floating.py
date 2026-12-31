"""界面工坊浮层的文字、内容布局和撤销回放。"""

from importlib import import_module

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLineEdit, QWidget


def test_floating_controls_follow_style_and_children(qtbot):
    scene_class = import_module("plugins.desktop-studio.ui.scene").Scene
    top = QWidget()
    qtbot.addWidget(top)
    top.resize(700, 360)
    editor = QLineEdit(top)
    editor.setObjectName("editor")
    editor.setGeometry(20, 200, 320, 40)
    editor.setText("已有草稿")
    top.show()
    scene = scene_class(top, lambda: None, None)
    scene.apply(
        [
            dict(
                op="add",
                kind="button",
                id="go",
                place="float",
                target="desktop",
                x=20,
                y=20,
                options={"text": "继续编辑", "focus": "#editor"},
                style={"font": 24, "padding": 12},
            ),
            dict(op="add", kind="row", id="shelf", place="float", target="desktop", x=20, y=110),
            dict(op="add", kind="label", id="item", target="shelf", options={"text": "预览"}),
        ]
    )
    go, shelf = scene.owned["go"], scene.owned["shelf"]
    qtbot.waitUntil(lambda: go.isVisible() and shelf.isVisible())
    assert go.size() == go.sizeHint()
    assert shelf.size() == shelf.sizeHint() and not shelf.size().isEmpty()
    go.setFocus()
    qtbot.mouseClick(go, Qt.LeftButton)
    assert top.focusWidget() is editor and editor.text() == "已有草稿"

    original = shelf.size()
    scene.apply([dict(op="style", target="item", style={"font": 24, "padding": 10})])
    enlarged = shelf.size()
    assert enlarged == shelf.sizeHint() and enlarged.width() > original.width()
    scene.undo()
    assert shelf.size() == original
    scene.redo()
    assert shelf.size() == enlarged

    scene.apply([dict(op="style", target="shelf", style={"width": 260})])
    assert shelf.width() == 260 and shelf.height() == enlarged.height()
    with pytest.raises(ValueError):
        scene.apply([dict(op="style", target="item", style={"height": 80}), dict(op="invalid", target="desktop")])
    assert shelf.width() == 260 and shelf.height() == enlarged.height()
    scene.undo()
    assert shelf.size() == enlarged
    saved = scene.plan()
    scene.clear()
    scene.resume(saved)
    assert scene.owned["shelf"].size() == enlarged
    assert editor.text() == "已有草稿"


def test_studio_revisions_are_process_unique_across_scenes(qtbot):
    scene_class = import_module("plugins.desktop-studio.ui.scene").Scene
    first_host, second_host = QWidget(), QWidget()
    qtbot.addWidget(first_host)
    qtbot.addWidget(second_host)
    first = scene_class(first_host, lambda: None, None)
    second = scene_class(second_host, lambda: None, None)
    initial = (first.revision, second.revision)
    assert 0 < initial[0] < initial[1] < (1 << 53)
    first.advance_revision()
    second.advance_revision()
    third = scene_class(first_host, lambda: None, None)
    assert initial[1] < first.revision < second.revision < third.revision < (1 << 53)
