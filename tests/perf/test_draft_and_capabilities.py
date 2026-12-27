"""长草稿与能力管理的实际 Qt / Servo 操作，同负载下对比同步耗时。"""

from importlib import import_module
from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QTextCursor
from PyQt5.QtTest import QTest

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = pytest.mark.perf


def test_delete_and_restore(qtbot, qapp):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(680, 60)
    edit.show()
    log = "中文日志 0123456789\n" * 10000
    edit.setPlainText(log + "x" * 20)
    edit.moveCursor(QTextCursor.End)
    qapp.processEvents()
    samples = []
    for _ in range(20):
        start = perf_counter()
        QTest.keyClick(edit, Qt.Key_Backspace)
        samples.append((perf_counter() - start) * 1000)
        qapp.processEvents()
    assert edit.toPlainText() == log
    print("万行草稿退格 ms", median(samples), max(samples))

    names = [f"file{i}.txt" for i in range(100)]
    text = "\n".join(f"附件 [[{name}]] 内容" for name in names)
    times = []
    for _ in range(4):
        edit.setPlainText(text)
        start = perf_counter()
        edit.convert_placeholders_to_mentions(names)
        times.append((perf_counter() - start) * 1000)
        assert edit.toPlainText() == text
        assert edit.document().toRawText().count("\ufffc") == len(names)
    print("100 个历史引用还原 ms", median(times), max(times))


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
def test_capability_selection(qtbot, monkeypatch):
    page = import_module("plugins.capability-manager.ui.page")
    items = [dict(key=f"item:test:agents:{i}", label=f"Agent {i}", checked=True, detail="正文") for i in range(600)]
    monkeypatch.setattr(page.CapabilityPage, "payload", lambda self, tab: {"groups": [dict(label="示例", items=items)]})
    monkeypatch.setattr(
        page.CapabilityPage,
        "snapshot",
        lambda self: {"sections": [{"rows": [{"type": "capabilities", "tab": "agents"}]}], "values": {}},
    )
    panel = page.CapabilityPage()
    qtbot.addWidget(panel)
    panel.resize(810, 600)
    panel.show()

    def run(script):
        out = []
        panel._view.runJavaScript("(()=>{" + script + "})()", out.append)
        qtbot.waitUntil(lambda: bool(out), timeout=10000)
        return out[0]

    qtbot.waitUntil(lambda: not panel._loading, timeout=15000)
    qtbot.waitUntil(lambda: run("return document.querySelectorAll('.ca-name').length") == 600, timeout=10000)
    samples = []
    for i in range(1, 21):
        samples.append(
            run(f"""
            const b=document.querySelectorAll('.ca-name')[{i}];
            const start=performance.now();
            b.click();
            void document.querySelector('.ca-dtitle').offsetWidth;
            return performance.now()-start;
        """)
        )
    print("Servo 600 行切换详情 ms", median(samples), max(samples))
    assert run("return document.querySelectorAll('.ca-name.selected').length") == 1
    assert run("return document.querySelector('.ca-name[aria-expanded=true]').textContent") == "Agent 20"
    assert run("return document.querySelector('.ca-dtitle').textContent.includes('Agent 20')")

    durations = []
    for query in ("agent", "agent 1", "agent 13", "zzz", "") * 3:
        durations.append(
            run(f"""
            const q=document.querySelector('.ca-query');
            const t=performance.now();
            q.value='{query}';
            q.oninput();
            void document.querySelector('.ca-list').offsetHeight;
            return performance.now()-t;
        """)
        )
        expected = sum(all(word in item["label"].lower() for word in query.split()) for item in items)
        assert run("return [...document.querySelectorAll('.ca-name')].filter(n=>n.offsetHeight>0).length") == expected
    print("Servo 600 行筛选 ms", median(durations), max(durations))


def test_remove_one_of_many(qtbot, qapp, tmp_path):
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin
    from plugins.qt_frontend.widgets.flow_layout import FlowLayout

    class Tray(AttachmentInputMixin):
        _MAX_VISIBLE_CHIPS = 12

        def _preview_input_image(self, path):
            pass

    tray = Tray()
    host = tray._attach_container = QWidget()
    qtbot.addWidget(host)
    host.resize(740, 200)
    tray._attach_layout = FlowLayout(host)
    tray._attachments = [str(tmp_path / f"{i}.txt") for i in range(32)]
    tray._rebuild_attachment_chips()
    qapp.processEvents()
    samples = []
    for _ in range(20):
        tray._attachments.pop(1)
        start = perf_counter()
        tray._rebuild_attachment_chips()
        qapp.processEvents()
        host.grab()
        samples.append((perf_counter() - start) * 1000)
        assert tray._rendered_chips()[0] == tray._attachments[:12]
    print("连续移除附件至抓图 ms", median(samples), max(samples))


def test_skill_inventory(tmp_path):
    from plugins.qt_frontend.widgets.cards.settings.list_setting_card import _parse_skill_dir
    from tools.eol_guard import write_text_keep_eol

    folders = [tmp_path / f"demo-{i}" for i in range(240)]
    for folder in folders:
        folder.mkdir()
        write_text_keep_eol(
            folder / "SKILL.md", f"---\nname: {folder.name}\ndescription: 说明\n---\n" + "正文\n" * 1500
        )
    times = []
    for _ in range(9):
        start = perf_counter()
        entries = [_parse_skill_dir(folder) for folder in folders]
        times.append((perf_counter() - start) * 1000)
        assert [item["name"] for item in entries] == [folder.name for folder in folders]
    print("240 份技能首次和重复解析 ms", times[0], median(times[1:]))
    write_text_keep_eol(folders[-1] / "SKILL.md", "---\nname: updated\n---\n")
    assert _parse_skill_dir(folders[-1])["name"] == "updated"
