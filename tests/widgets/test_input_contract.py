"""输入能力的窗口隔离与用户操作反馈。"""

from importlib import import_module
from types import SimpleNamespace

import pytest
from PyQt5.QtWidgets import QTextEdit

from plugins.qt_frontend.capabilities import ui_core
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit


@pytest.fixture
def draft(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("已有草稿")
    return SimpleNamespace(
        input_area=edit,
        _window_id="bound",
        _current_session_id="draft",
        _attachments=["synthetic.txt"],
        _input_draft_key=lambda: "key",
    )


def test_read_projection_is_detached_and_destroyed_host_is_empty(draft):
    read = ui_core._input_read(draft)
    snapshot = read()
    assert snapshot == {"text": "已有草稿", "attachments": ["synthetic.txt"]}
    snapshot["attachments"].clear()
    assert draft._attachments == ["synthetic.txt"]
    assert read(with_scope=True)["draft_key"] == "key"
    draft._is_destroyed = True
    assert read() == {"text": "", "attachments": []}
    assert not read(with_scope=True)["available"]


def test_suggest_readiness_is_bound_boolean_without_lease(draft):
    begin = ui_core._input_suggest(draft, None)
    check = dict(check_only=True, window_id="bound", session_id="draft")
    assert begin(**check, allow_draft=True) is False
    draft._attachments.clear()
    assert begin(**check) is False
    assert begin(**check, allow_draft=True) is True
    draft.input_area.clear()
    assert begin(**check) is True
    assert begin(**dict(check, window_id="other")) is False
    assert begin(**dict(check, session_id="other")) is False
    assert draft.input_area._suggestion_close is None


def test_no_fallback_to_registered_draft(draft, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    monkeypatch.setattr(UIPluginRegistry.get_instance(), "_window_main_widgets", {"bound": draft})
    host = SimpleNamespace(_windows=[draft], _tab_panel=SimpleNamespace(_active_index=-1))
    with pytest.raises(RuntimeError, match="不可用"):
        ui_core._input_write(host)("意外覆盖")
    assert draft.input_area.toPlainText() == "已有草稿"


@pytest.mark.parametrize("preserve", [True, False])
def test_readonly_and_history_reject_write(draft, preserve):
    write = ui_core._input_write(draft)
    draft.input_area.setReadOnly(True)
    with pytest.raises(RuntimeError, match="不可编辑"):
        write("禁止", preserve_mentions=preserve)
    draft.input_area.setReadOnly(False)
    draft.input_area._history_index = 0
    with pytest.raises(RuntimeError, match="不可编辑"):
        write("禁止", preserve_mentions=preserve)
    assert draft.input_area.toPlainText() == "已有草稿"


def test_file_tree_selection_appends_without_read_and_undo_restores_draft(draft, monkeypatch):
    quote = import_module("plugins.file-tree.ui.quote")
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: None)
    calls = []

    def resolve(name):
        calls.append(name)
        return ui_core._input_write(draft) if name == "input.write" else None

    monkeypatch.setattr(quote, "_cap", resolve)
    assert quote.quote_to_input("demo.py", 2, 2, "print(1)", language="python") == (True, "text")
    assert calls == ["input.write"]
    assert draft.input_area.toPlainText().startswith("已有草稿\n引用 demo.py:2")
    draft.input_area.undo()
    assert draft.input_area.toPlainText() == "已有草稿"


def test_old_editor_does_not_notify_after_replacement(draft, monkeypatch, qtbot):
    import drifox_zero.capabilities.injection as injection

    old = draft.input_area
    events = []
    monkeypatch.setattr(injection, "BoundResource", lambda ctx, cap, close: SimpleNamespace(close=close))
    sub = ui_core._input_subscribe(draft, None)(changed=lambda *args: events.append(args))
    old.clear()
    draft.input_area = QTextEdit()
    qtbot.addWidget(draft.input_area)
    old.setPlainText("已被替换")
    sub.close()
    assert events == [()]


_INPUT_IDS = {"input.read", "input.subscribe", "input.suggest", "input.attach", "input.write"}


@pytest.mark.parametrize("granted", sorted(_INPUT_IDS))
def test_input_grants_are_independent_and_ui_only(granted, draft):
    from drifox_zero.capabilities.registry import CapabilityRegistry

    registry = CapabilityRegistry()
    ui_core.register(registry)
    for surface in ("ui", "tool"):
        pool = registry.build_pool(surface=surface, host=draft, plugin="input-test", declared={granted})
        assert {name for name in _INPUT_IDS if name in pool} == ({granted} if surface == "ui" else set())


def test_attachment_feedback_only_reports_registered_paths(draft, tmp_path):
    path = tmp_path / "synthetic.txt"
    path.touch()
    draft._on_files_dropped = lambda paths: None
    assert ui_core._input_attach(draft)([str(path)]) == []


def test_file_tree_user_chip_never_scans_inactive_tabs(draft, monkeypatch, tmp_path):
    quote = import_module("plugins.file-tree.ui.quote")
    path = tmp_path / "chosen.txt"
    path.touch()
    panel = SimpleNamespace(_active_index=-1)
    tabs = SimpleNamespace(_windows=[draft], _tab_panel=panel)
    monkeypatch.setattr(quote, "_cap", lambda name: (lambda: tabs) if name == "window.host" else None)
    attached = []
    draft.input_area.fileMentionConfirmed.connect(attached.append)
    assert not quote.insert_file_chip(str(path))
    assert attached == []
    panel._active_index = 0
    assert quote.insert_file_chip(str(path))
    assert attached == [str(path)]
