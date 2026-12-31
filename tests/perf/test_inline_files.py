"""大量行内引用后继续打字、核对附件与删除的离屏实测。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("count", (32, 384))
def test_edit_file_references(qapp, qtbot, count):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(640, 140)
    edit.show()
    files = [f"项目/数据{i}.csv" for i in range(count)]
    edit.insert_attachments(files)
    qapp.processEvents()

    def paths():
        assert edit.inline_file_paths() == files

    def type_and_paint():
        QTest.keyClick(edit, Qt.Key_X)
        qapp.processEvents()

    def remove_and_restore():
        assert edit.remove_mention_objects(files[-1])
        edit.undo()

    _sample(f"{count} 个文件读取路径", paths, qapp, rounds=20)
    _sample(f"{count} 个文件逐键含离屏绘制", type_and_paint, qapp, rounds=24)
    draft = edit.toPlainText()
    assert draft.endswith("x" * 29)
    _sample(f"{count} 个文件移除末项并撤销", remove_and_restore, qapp, rounds=9)
    assert edit.toPlainText() == draft
    paths()
