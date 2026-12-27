"""旧实例、组件替换和业务状态在一次 Qt 更新中的提交与还原。"""

import ast
import sys

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QElapsedTimer, QEvent, Qt, QTimer
from PyQt5.QtWidgets import QHBoxLayout, QLineEdit, QPushButton, QWidget

from drifox_zero.loaders.live_source import Change, ReloadTransaction
from plugins.qt_frontend import live_ui
from plugins.qt_frontend.widgets.context_usage_ring import ContextUsageRing
from plugins.qt_frontend.widgets.live_component import bind_live_widget


def constructor(cls, before, after):
    def parse(body):
        return ast.parse("def __init__(self):\n" + "\n".join("    " + line for line in body.splitlines())).body[0]

    return Change(sys.modules[cls.__module__], cls, "__init__", parse(before), parse(after))


def test_fields_migrate_without_touching_live_values_calls_or_descriptors(qtbot):
    class Panel(QWidget):
        @property
        def private(self):
            raise AssertionError("不能读取描述符")

    first, second = Panel(), Panel()
    for widget in (first, second):
        qtbot.addWidget(widget)
        widget.level = 12
    first.pending = True
    change = constructor(
        Panel,
        "self.level = 1",
        """self.level = 2
self.pending = False
self.items: list = [{"x": []}]
self.private = 1
self.expensive = run()
if True:
    self.maybe = 2
self.ambiguous = 1
self.ambiguous = 2""",
    )
    for commit in (False, True):
        with ReloadTransaction() as undo:
            live_ui.refresh([change], undo)
            first.items[0]["x"].append(1)
            assert first.level == second.level == 12 and first.pending and not second.pending
            assert second.items == [{"x": []}]
            assert not {"private", "maybe", "ambiguous", "expensive"}.intersection(vars(first))
            if commit:
                undo.commit()
        assert first.pending is True and hasattr(first, "items") is commit and hasattr(second, "pending") is commit


def test_migration_avoids_early_return_and_inherited_conflicts(qtbot):
    class Base(QWidget):
        pass

    class Panel(Base):
        pass

    panel = Panel()
    qtbot.addWidget(panel)
    with ReloadTransaction() as undo:
        live_ui.refresh(
            [
                constructor(Base, "pass", "self.count = 1"),
                constructor(Panel, "pass", "self.count = 2\nif hidden:\n    return\nself.visible_only = True"),
            ],
            undo,
        )
        assert "count" not in vars(panel) and "visible_only" not in vars(panel)


def test_explicit_migration_rolls_back_all_windows(qtbot):
    calls = []

    class Panel(QWidget):
        def migrate_live(self, *, changes, undo):
            assert self.flag and changes[0].name == "__init__"
            calls.append(self)
            undo.callback(setattr, self, "count", self.count)
            self.count += 2
            return True

        def validate_live_update(self):
            return len(calls) < 2

    windows = [Panel(), Panel()]
    for widget in windows:
        qtbot.addWidget(widget)
        widget.count = 3
    with pytest.raises(ValueError, match="状态检查"), ReloadTransaction() as undo:
        live_ui.refresh([constructor(Panel, "pass", "self.flag = True")], undo)
    assert len(calls) == 2 and all(w.count == 3 and not hasattr(w, "flag") for w in windows)


def test_replace_then_rollback_keeps_slot_focus_and_siblings(qtbot):
    class Item(QPushButton):
        def export_live_state(self):
            return self.text()

        def restore_live_state(self, text):
            self.setText(text)
            return True

    clicks = []
    owner = QWidget()
    qtbot.addWidget(owner)
    row = QHBoxLayout(owner)
    edit = QLineEdit(owner)
    edit.insert("草稿")
    row.addWidget(edit)
    owner.item = old = Item(owner)
    old.setText("按钮")
    row.addWidget(old, 3, Qt.AlignVCenter)
    bind_live_widget(owner, "item", connect=lambda host, w: w.clicked.connect(lambda: clicks.append(w)))
    owner.show()
    qtbot.waitUntil(owner.isVisible)
    old.setFocus()
    assert owner.focusWidget() is old
    change = constructor(Item, "pass", "self.setText('new')")
    for commit in (False, True):
        with ReloadTransaction() as undo:
            live_ui.refresh([change], undo)
            new = owner.item
            assert new is not old and new.text() == "按钮" and row.indexOf(new) == 1
            assert not sip.isdeleted(old)
            if commit:
                undo.commit()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert sip.isdeleted(old if commit else new)
        assert owner.item is (new if commit else old)
        assert row.itemAt(1).widget() is owner.item and row.stretch(1) == 3
        assert row.itemAt(1).alignment() == Qt.AlignVCenter
        assert owner.focusWidget() is owner.item
        assert row.count() == 2 and row.indexOf(edit) == 0
        assert owner.item.isVisible() and edit.isUndoAvailable() and edit.text() == "草稿"
        owner.item.click()
    assert clicks == [old, new]


@pytest.mark.parametrize("where", ["constructor", "restore", "validate"])
def test_failed_candidate_leaves_no_children(qtbot, where):
    class Item(QWidget):
        reject = False

        def __init__(self, parent):
            super().__init__(parent)
            if self.reject and where == "constructor":
                raise ValueError("constructor")

        def export_live_state(self):
            return 1

        def restore_live_state(self, state):
            return where != "restore"

        def validate_live_update(self):
            return where != "validate"

    owner = QWidget()
    qtbot.addWidget(owner)
    row = QHBoxLayout(owner)
    owner.item = old = Item(owner)
    row.addWidget(old)
    bind_live_widget(owner, "item")
    Item.reject = True
    with pytest.raises(ValueError), ReloadTransaction() as undo:
        live_ui.refresh([constructor(Item, "pass", "self.setVisible(True)")], undo)
    assert owner.item is old and row.indexOf(old) == 0 and owner.findChildren(Item) == [old]


def test_all_windows_receive_new_defaults_before_first_migration(qtbot):
    class Panel(QWidget):
        def migrate_live(self, *, changes, undo):
            return all(widget.flag == 4 for widget in windows)

    windows = [Panel(), Panel()]
    for widget in windows:
        qtbot.addWidget(widget)
    with ReloadTransaction() as undo:
        live_ui.refresh([constructor(Panel, "pass", "self.flag = 4")], undo)
        undo.commit()
    assert all(w.flag == 4 for w in windows)


def test_late_window_failure_restores_earlier_replacement_and_nested_data(qtbot):
    calls = []

    class Item(QWidget):
        def export_live_state(self):
            return self.data

        def restore_live_state(self, state):
            state[0]["values"].append(2)
            self.data = state
            calls.append(self)
            return len(calls) < 2

    owners = [QWidget(), QWidget()]
    originals = []
    for owner in owners:
        qtbot.addWidget(owner)
        owner.item = item = Item(owner)
        originals.append(item)
        item.data = [{"values": [1]}]
        QHBoxLayout(owner).addWidget(item)
        bind_live_widget(owner, "item")

    with pytest.raises(ValueError, match="未接受旧状态"), ReloadTransaction() as undo:
        live_ui.refresh([constructor(Item, "pass", "self.setMouseTracking(True)")], undo)
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert len(calls) == 2 and all(sip.isdeleted(w) for w in calls)
    for owner, old in zip(owners, originals):
        assert owner.item is old and owner.layout().itemAt(0).widget() is old
        assert old.data == [{"values": [1]}] and owner.findChildren(Item) == [old]


def test_timer_migration_and_rollback(qtbot):
    class Panel(QWidget):
        def tick(self):
            self.ticks += 1

    widget = Panel()
    qtbot.addWidget(widget)
    widget.ticks = 0
    change = constructor(Panel, 'pass', '''self.clock = QElapsedTimer()
self.timer = QTimer(self)
self.timer.setSingleShot(True)
self.timer.setTimerType(Qt.PreciseTimer)
self.timer.timeout.connect(self.tick)''')
    for commit in (False, True):
        with ReloadTransaction() as undo:
            live_ui.refresh([change], undo)
            assert isinstance(widget.clock, QElapsedTimer)
            assert widget.timer.isSingleShot() and widget.timer.timerType() == Qt.PreciseTimer
            assert not widget.timer.isActive()
            if commit:
                undo.commit()
        assert hasattr(widget, 'clock') is commit
        assert len(widget.findChildren(QTimer)) == int(commit)
    widget.timer.timeout.emit()
    assert widget.ticks == 1


def test_missing_resource_blocks_method_publication(qtbot):
    class Panel(QWidget):
        pass

    widget = Panel()
    qtbot.addWidget(widget)
    method = ast.parse('def refresh(self): self.resource.start()').body[0]
    with pytest.raises(ValueError, match='missing_instance_field'), ReloadTransaction() as undo:
        live_ui.refresh([constructor(Panel, 'pass', 'self.resource = unknown_factory()'),
                         Change(sys.modules[__name__], Panel, 'refresh', None, method)], undo)


def test_signal_addition_rebuilds_through_source_loader(qtbot, tmp_path, monkeypatch):
    import json
    import types
    from pathlib import Path
    from drifox_zero.loaders import live_source as source
    from plugins.qt_frontend import services

    directory = tmp_path / 'sample'
    directory.mkdir()
    path = directory / 'button.py'
    original = '''from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QPushButton
class Button(QPushButton):
    def export_live_state(self): return self.text()
    def restore_live_state(self, text):
        self.setText(text)
        return True
    def label(self): return 'old'
'''
    path.write_text(original, encoding='utf-8')
    module = types.ModuleType('plugins.sample.button')
    module.__file__ = str(path)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec(compile(original, str(path), 'exec'), vars(module))
    manifest = json.loads((Path(live_ui.__file__).parent / '.drifox-plugin/plugin.json').read_text('utf-8'))
    manifest['reload_paths'] = {'button.py': 'services'}
    monkeypatch.setattr(source, 'bundled', lambda: {'sample': manifest})
    monkeypatch.setattr(source, 'trusted_path', lambda p: p == directory)
    for key in ('_sources', '_prepared', '_receipts', '_retry'):
        monkeypatch.setattr(source, key, {})
    monkeypatch.setattr('drifox_zero.application._resolve', lambda _: services._refresh_views)
    source.track('sample', directory)
    host = QWidget()
    qtbot.addWidget(host)
    host.item = old = module.Button('保留状态', host)
    QHBoxLayout(host).addWidget(old)
    updated = original + '    chosen = pyqtSignal(str)\n'
    path.write_text(updated.replace('return True', 'return False'), encoding='utf-8')
    with pytest.raises(ValueError):
        source.refresh('sample', directory, [path])
    assert module.Button is type(old) and host.item is old and not hasattr(old, 'chosen')
    assert source.reload_status('sample')['reason'] == 'rebuild_failed'
    path.write_text(updated, encoding='utf-8')
    source.prepare_changes('sample', directory, [path])
    assert source.refresh('sample', directory, [path])
    assert source.reload_status('sample')['instances_rebuilt'] == 1
    button = host.item
    assert type(button) is module.Button and button.text() == '保留状态'
    values = []
    button.chosen.connect(values.append)
    button.chosen.emit('ok')
    assert values == ['ok']
    path.write_text(updated.replace("'old'", "'new'"), encoding='utf-8')
    assert source.refresh('sample', directory, [path])
    assert host.item is button and button.label() == 'new'


def test_schema_upgrade_switches_only_owned_widgets(qtbot):
    from types import ModuleType
    from PyQt5.QtCore import pyqtSignal

    class Old(QPushButton):
        def export_live_state(self):
            return self.text()

        def restore_live_state(self, text):
            self.setText(text)
            return True

    class New(QPushButton):
        activated = pyqtSignal()
        restore_live_state = Old.restore_live_state

    module = ModuleType('sample')
    module.Item = New
    node = ast.parse('class Item: pass').body[0]
    change = Change(module, module, 'Item', node, node, Old)
    host = QWidget()
    qtbot.addWidget(host)
    host.item = old = Old('保留输入', host)
    row = QHBoxLayout(host)
    row.addWidget(old)
    for commit in (False, True):
        with ReloadTransaction() as undo:
            live_ui.refresh([change], undo)
            assert type(host.item) is New and host.item.text() == '保留输入'
            assert host.item.metaObject().indexOfSignal(b'activated()') >= 0
            if commit:
                undo.commit()
        assert (host.item is old) is not commit
        assert row.itemAt(0).widget() is host.item
    qtbot.waitUntil(lambda: sip.isdeleted(old))
    unmanaged = Old()
    qtbot.addWidget(unmanaged)
    with pytest.raises(ValueError, match='rebuild_required'), ReloadTransaction() as undo:
        live_ui.refresh([change], undo)


def test_ring_keeps_usage_and_recreates_only_its_own_timers(qtbot):
    owner = QWidget()
    qtbot.addWidget(owner)
    row = QHBoxLayout(owner)
    owner.ring = old = ContextUsageRing(owner)
    row.addWidget(old)
    bind_live_widget(owner, "ring")
    old.set_usage(32, 32, 100, breakdown=[{"tokens": 32}], pruned_tokens=9)
    old.set_cache_stats(0.7, 1400, cache_hits=4, requests=6, live=True, pending=True, session_id="ring")
    state = old.export_live_state()
    tooltip = old._tooltip
    with ReloadTransaction() as undo:
        live_ui.refresh([constructor(ContextUsageRing, "pass", "self.setMouseTracking(True)")], undo)
        assert owner.ring is not old
        assert owner.ring.export_live_state() == state
        assert owner.ring._wave_timer is not old._wave_timer
        assert owner.ring._wave_timer.parent() is owner.ring
        undo.commit()
    assert row.count() == 1 and row.itemAt(0).widget() is owner.ring
    qtbot.waitUntil(lambda: sip.isdeleted(old) and sip.isdeleted(tooltip), timeout=600)
    assert owner.ring._tooltip_obj is None
