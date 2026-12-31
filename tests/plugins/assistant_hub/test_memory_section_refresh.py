"""助手切换时不回写配置，复用列表控件，关闭表单后释放窗口子树。"""

import sys

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QPushButton, QWidget

from plugins.assistant_hub import assistant_manager


@pytest.fixture
def sections(monkeypatch):
    # UI 入口可能热重载共享 manager。仅在用例内导入，并恢复宿主原有的模块。
    monkeypatch.setitem(sys.modules, "assistant_hub_manager", assistant_manager)
    from plugins.assistant_hub.ui import sections

    return sections


def test_rebinding_assistant_does_not_save_or_invalidate_prompts(qtbot, sections):
    project, memory, experience = sections.ProjectSection(), sections.MemorySection(), sections.ExperienceSection()
    for section in (project, memory, experience):
        qtbot.addWidget(section)
    for switch, fill, signal in (
        (project._notes_switch, project.set_notes, project.toggleNotes),
        (project._skills_switch, project.set_skills, project.toggleSkills),
        (project._context_switch, project.set_context_enabled, project.toggleContext),
        (memory._memory_switch, memory.set_memory_enabled, memory.toggleMemory),
        (experience._exp_switch, experience.set_enabled, experience.toggleExperience),
    ):
        changes = []
        signal.connect(changes.append)
        fill(False)
        fill(True)
        assert not changes
        assert switch.isChecked() and switch.label.text() == "开"
        switch.click()
        assert changes == [False]


@pytest.mark.parametrize("confirm", [False, True])
def test_one_shot_forms_release_after_confirm_or_cancel(qtbot, confirm, sections):
    host = QWidget()
    qtbot.addWidget(host)
    for dialog, expected in (
        (sections.MemoryLimitDialog(1234, 4321, host), (1234, 4321)),
        (sections.SectionEditDialog("说明", "这里是介绍", parent=host), ("说明", "这里是介绍", "rational")),
    ):
        seen = []
        dialog.confirmed.connect(lambda *args: seen.append(args))
        buttons = {b.text(): b for b in dialog.widget.findChildren(QPushButton)}
        assert buttons["确定"].isDefault()
        buttons["确定" if confirm else "取消"].click()
        assert seen == ([expected] if confirm else [])
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert not host.findChildren(type(dialog))


def test_refresh_reuses_categories_and_memory_but_updates_text_and_quotas(qtbot, sections):
    experience = sections.ExperienceSection()
    memory = sections.MemorySection()
    qtbot.addWidget(experience)
    qtbot.addWidget(memory)
    docs = [{"category": "测试", "count": 2}]
    experience.reload_categories(docs)
    category = experience._chips_row.itemAt(0).widget()
    experience.reload_categories([dict(docs[0])])
    assert experience._chips_row.itemAt(0).widget() is category
    with qtbot.waitSignal(experience.viewCategory) as signal:
        category.clicked.emit()
    assert signal.args == ["测试"]
    docs[0]["count"] = 11
    experience.reload_categories(docs)
    assert "11" in experience._chips_row.itemAt(0).widget()._intro.text()

    args = ([{"name": "测试"}], {"测试": 50}, {"测试": 100})
    memory.set_sections(*args)
    first = memory._chips_row.itemAt(0).widget()
    memory.set_sections(*args)
    assert memory._chips_row.itemAt(0).widget() is first
    memory.set_section_quotas({"测试": 90})
    assert first._usage.text() == "50 / 90 字"
    memory.set_sections(*args)
    assert memory._chips_row.itemAt(0).widget()._usage.text() == "50 / 100 字"
    memory.set_health({"stale_days": 35})
    assert memory._meta.text().count("⚠") == 1
