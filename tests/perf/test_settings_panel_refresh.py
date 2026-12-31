"""快捷键与工具面板刷新，计入一次事件处理和上一批控件的销毁。"""

from importlib import import_module
from pathlib import Path
from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QLabel, QScrollArea

pytestmark = pytest.mark.perf


def _measure(title, action):
    elapsed = []
    for i in range(10):
        start = perf_counter()
        action(i)
        QCoreApplication.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        elapsed.append((perf_counter() - start) * 1000)
    print(f"{title} first={elapsed[0]:.3f} ms median={median(elapsed[1:]):.3f} ms max={max(elapsed[1:]):.3f} ms")


def test_shortcuts_refresh(qtbot, monkeypatch):
    cards = import_module("plugins.shortcut-manager.ui.cards")
    commands = [{"name": f"example-{i:03}", "description": f"操作说明 {i}", "shortcut": ""} for i in range(160)]
    monkeypatch.setattr(cards, "_load_all_items", lambda: commands)
    monkeypatch.setattr(cards, "_caps", lambda *_: None)
    card = cards.ShortcutManagerCard(embedded=True)
    monkeypatch.setattr(card, "_get_customized_names", lambda: set())
    host = QScrollArea()
    qtbot.addWidget(host)
    host.setWidgetResizable(True)
    host.setWidget(card)
    host.resize(740, 520)
    host.show()
    card.refresh_style()
    QCoreApplication.processEvents()
    start = perf_counter()
    card._refresh()
    sync = (perf_counter() - start) * 1000
    QCoreApplication.processEvents()
    count = sum(hasattr(row, "edit_btn") for row in card._rows)
    first = (perf_counter() - start) * 1000
    assert len(card._rows) == len(commands)
    assert all(hasattr(row, "edit_btn") for row in card._rows[:12])
    previous = perf_counter()
    max_gap = 0.0
    while not all(hasattr(row, "edit_btn") for row in card._rows):
        qtbot.wait(1)
        now = perf_counter()
        max_gap = max(max_gap, now - previous)
        previous = now
        assert now - start < 5
    print(
        f"160 commands initial={first:.3f} ms complete={(perf_counter() - start) * 1000:.3f} ms "
        f"sync={sync:.3f} ms first_rows={count} fill_gap={max_gap * 1000:.3f} ms"
    )
    _measure("160 commands refresh", lambda i: card._refresh())

    def change(i):
        commands[3]["shortcut"] = "Ctrl+J" if i % 2 else "Ctrl+K"
        card._refresh()
        assert card._rows[3]._shortcut == commands[3]["shortcut"]

    _measure("160 commands edit one", change)
    _measure("160 commands restyle", lambda i: card.refresh_style())
    card.set_context_provider(lambda: {"font_size": size})

    def resize_font(i):
        nonlocal size
        size = 14 + i % 2
        card.refresh_style()
        label = card._rows[0].findChild(QLabel, "cmdRowName")
        assert label.font().pixelSize() == size + 1

    size = 14
    _measure("160 commands change font", resize_font)
    _measure("160 commands filter", lambda i: card._search.setText("example-01" if i % 2 else "example-0"))
    assert sum(not row.isHidden() for row in card._rows) == 10


def test_tool_refresh(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.settings.tool_control_card import ToolControlCardContent
    from plugins.tool_backend.execution.tool_permission_controller import ToolPermissionController
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    from plugins.tool_backend import toolkit

    monkeypatch.setattr(toolkit, "_plugin_tools_loaded", True)
    registry = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", registry)

    def register(i):
        registry.register(
            f"demo_{i}",
            schema={"type": "object"},
            impl=lambda: None,
            group=f"操作 {i // 8}",
            cn_name=f"示例工具 {i}",
            description=f"用于测试的操作说明 {i}",
            source="plugin:test",
            danger="dangerous" if i % 16 == 0 else "safe",
        )

    for i in range(96):
        register(i)
    controller = ToolPermissionController()
    try:
        card = ToolControlCardContent(controller=controller)
        host = QScrollArea()
        qtbot.addWidget(host)
        host.setWidgetResizable(True)
        host.setWidget(card)
        host.resize(740, 520)
        start = perf_counter()
        card.show_content()
        host.show()
        QCoreApplication.processEvents()
        print(f"96 tools initial={(perf_counter() - start) * 1000:.3f} ms")
        assert len(card._toggle_widgets) == 96
        _measure("96 tools restyle", lambda i: card.refresh_style())

        def update(i):
            registry.unregister(f"demo_{95 + i}")
            register(96 + i)
            card.show_content()
            assert f"demo_{96 + i}" in card._toggle_widgets

        _measure("96 tools replace one", update)
        _measure("96 tools revisit", lambda i: card.show_content())

        def recolor(i):
            from plugins.qt_frontend.utils.design_tokens import Colors

            monkeypatch.setattr(Colors, "TEXT_PRIMARY", "#142536" if i % 2 else "#364758")
            card.refresh_style()

        _measure("96 tools change text color", recolor)
    finally:
        controller.close()


def test_theme_parsing_without_cache(monkeypatch):
    from plugins.qt_frontend.utils.theme_manager import ThemeManager

    paths = sorted((Path(__file__).parents[2] / "plugins/system-themes/themes").rglob("*.yaml"))
    assert paths
    monkeypatch.setattr(ThemeManager, "_load_yaml_agg", staticmethod(dict))
    monkeypatch.setattr(ThemeManager, "_store_yaml_agg_entry", staticmethod(lambda *_: None))

    def parse(i):
        ThemeManager._parse_yaml_cached.cache_clear()
        for path in paths:
            stat = path.stat()
            assert ThemeManager._parse_yaml_cached(str(path), stat.st_mtime_ns, stat.st_size)["id"]

    try:
        _measure(f"{len(paths)} uncached themes", parse)
    finally:
        ThemeManager._parse_yaml_cached.cache_clear()
