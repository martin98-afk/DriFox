"""在临时数据根验证实际试制、热安装和回滚，不触碰真实用户目录。"""

import sys

import pytest
from PyQt5.QtWidgets import QWidget

from app.core.services.plugin_host_service import PluginHostService
from app.plugins.managers.plugin_manager import PluginManager
from app.plugins.ui_trial import UITrial
from tools.eol_guard import write_text_keep_eol as write

NAME = "studio-scratchpad"
ENTRY = """from PyQt5.QtWidgets import QLineEdit
from app.plugins.sdk import caps_for

def register_ui(registry):
    registry.register_floating_card("studio-scratchpad", "studio-scratchpad", Editor, "right", title="试用输入框")

class Editor(QLineEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.writer = caps_for("input.write", plugin="studio-scratchpad", surface="ui")
"""


@pytest.fixture
def project(tmp_path, monkeypatch, fresh_registry, qtbot):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    manager = PluginManager()
    manager._app_data_dir = tmp_path
    manager._initialized = True
    monkeypatch.setattr(PluginManager, "_instance", manager)
    monkeypatch.setattr(PluginHostService, "_instance", PluginHostService())
    trial = UITrial()
    root = trial.work / NAME
    (root / "ui").mkdir(parents=True)
    (root / ".drifox-plugin").mkdir()
    write(
        root / ".drifox-plugin/plugin.json",
        (
            '{"name":"studio-scratchpad","api_version":2,"version":"0.1.0",'
            '"components":{"ui":true},"capabilities":["input.write"]}'
        ),
    )
    write(root / "ui/__init__.py", ENTRY)
    parent = QWidget()
    qtbot.addWidget(parent)
    try:
        yield trial, parent, root, tmp_path / "plugins" / NAME
    finally:
        trial.close()
        fresh_registry.unload_plugin(NAME)


def test_scoped_live_ui_then_install_and_update(project, fresh_registry):
    trial, host, work, live = project
    widget = trial.load(host)
    module = widget.__class__.__module__
    widget.setText("试用")
    assert widget.text() == "试用" and widget.writer is None
    assert module in sys.modules
    assert not live.exists() and not fresh_registry.is_loaded(NAME)
    trial.install()
    assert live.is_dir() and fresh_registry.is_loaded(NAME)
    assert fresh_registry.get_floating_cards()[NAME].widget_class is not type(widget)
    trial.close()
    assert module not in sys.modules
    write(live / "config.json", '{"pref":"keep"}')
    edit = UITrial(NAME)
    assert not (edit.work / NAME / "config.json").exists()
    assert edit.work / NAME != work
    new_code = ENTRY.replace("试用输入框", "改进版")
    write(edit.work / NAME / "ui/__init__.py", new_code)
    assert (live / "ui/__init__.py").read_text() == ENTRY
    try:
        edit.load(host)
        edit.install()
        assert (live / "ui/__init__.py").read_text() == new_code
        assert (live / "config.json").read_text() == '{"pref":"keep"}'
        assert fresh_registry.get_floating_cards()[NAME].title == "改进版"
        assert next(edit.folder.glob("backup-*/ui/__init__.py")).read_text() == ENTRY
    finally:
        edit.close()


def test_refuse_changed_code_existing_destination_and_links(project, tmp_path):
    trial, host, work, live = project
    trial.load(host)
    path = work / "ui/__init__.py"
    write(path, ENTRY + "# changed\n")
    with pytest.raises(ValueError, match="源码已改变"):
        trial.install()
    assert not live.exists()
    write(path, ENTRY)
    live.mkdir(parents=True)
    with pytest.raises(ValueError, match="同名"):
        trial.install()
    (work / "redirect").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="链接"):
        trial.load(host)
    assert not trial.ready


def test_install_failure_restores_old_files(project, monkeypatch):
    trial, host, work, live = project
    trial.load(host)
    trial.install()
    edit = UITrial(NAME)
    write(edit.work / NAME / "ui/__init__.py", ENTRY + "# trial\n")
    edit.load(host)
    service = PluginHostService.get_instance()
    monkeypatch.setattr(service, "reload_plugin_targeted", lambda *a, **k: {"ui": False})
    try:
        with pytest.raises(RuntimeError, match="注册失败"):
            edit.install()
        assert (live / "ui/__init__.py").read_text() == ENTRY
    finally:
        edit.close()


@pytest.mark.parametrize("position", ["left", "right", "bottom", "full", "completion", "window"])
def test_starter_uses_real_registry_and_persists_only_after_install(project, fresh_registry, position):
    from importlib import import_module

    from PyQt5.QtCore import Qt

    _, parent, _, live = project
    create = import_module("plugins.plugin-hub.ui.starter").create_starter
    trial = UITrial()
    title = "下班前的 '清单'"
    create(trial, "checklist", position, title, "#087864")
    try:
        draft = trial.load(parent)
        assert draft.path is None and trial.ready
        assert trial.ready.title == title and trial.ready.placement == position
        assert trial.ready.capabilities == ["storage.data_dir"]
        draft.input.setText("试用数据")
        draft.add.click()
        trial.install()
        assert fresh_registry.is_loaded(trial.plugin)
        if position == "window":
            entry = fresh_registry.get_window_info(trial.plugin)
        else:
            entry = fresh_registry.get_floating_cards()[trial.plugin]
            assert entry.container == position
        assert entry is not None
        card = entry.widget_class(parent=parent)
        assert card.tasks.count() == 0
        assert card.path and card.path.is_relative_to(live.parent.parent)
        card.input.setText("正式数据")
        card.add.click()
        card.tasks.item(0).setCheckState(Qt.CheckState.Checked)
        opened = entry.widget_class(parent=parent)
        assert opened.tasks.item(0).text() == "正式数据"
        assert opened.tasks.item(0).checkState() == Qt.CheckState.Checked
    finally:
        trial.close()
        if trial.plugin:
            fresh_registry.unload_plugin(trial.plugin)
