"""插件使用自己的列表和书签，复用聊天的刻度导航。"""

import shiboken6 as sip
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QListWidget

from app.plugins.capabilities.bootstrap import ensure_registered
from app.plugins.capabilities.registry import CapabilityRegistry


def test_plugin_edge_navigation(qapp):
    ensure_registered("ui")
    registry = CapabilityRegistry.get_instance()
    cap = "ui.widgets.edge_navigator"
    assert not registry.has(cap, "tool")
    pool = registry.build_pool(surface="ui", host=None, plugin="test-rail", declared={cap})
    listing = QListWidget()
    listing.resize(400, 200)
    listing.addItems([str(i) for i in range(100)])
    listing.show()
    qapp.processEvents()
    viewport = listing.viewport()
    rail = pool[cap](viewport)
    rail.set_items([{"key": str(i), "title": f"记录 {i}"} for i in range(100)])
    rail.set_bookmarks(["99"])
    before = rail.surface.geometry()
    listing.currentRowChanged.connect(rail.set_reading)
    listing.setCurrentRow(99)
    qapp.processEvents()
    assert listing.verticalScrollBar().value() > 0
    assert rail.surface.geometry() == before
    activated = []
    bookmarks = []
    rail.itemActivated.connect(activated.append)
    rail.bookmarkToggled.connect(lambda key, checked: bookmarks.append((key, checked)))
    QTest.keyClick(rail, Qt.Key_Return)
    rail.anim.setCurrentTime(rail.anim.duration())
    assert rail.preview.title == "记录 99"
    assert rail.preview.bookmark.isChecked()
    assert not rail.preview.isWindow()
    assert viewport.geometry().contains(rail.preview.geometry())
    QTest.keyClick(rail, Qt.Key_B)
    QTest.keyClick(rail, Qt.Key_Return)
    assert bookmarks == [("99", False)]
    assert activated == [99]
    rail.set_items([])
    assert rail.surface.isHidden() and rail.preview.isHidden()
    listing.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert all(not sip.isValid(widget) for widget in (rail, rail.surface, rail.preview))
