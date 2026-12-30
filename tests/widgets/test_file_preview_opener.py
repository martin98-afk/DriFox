"""文件预览的系统默认程序查询不得阻塞输入，也不能覆盖后来打开的文件。"""

import threading
from importlib import import_module
from pathlib import Path

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, QPoint, QTimer
from PyQt5.QtGui import QColor, QIcon, QImage, QPixmap
from PyQt5.QtWidgets import QWidget

preview = import_module("plugins.file-tree.ui.preview")
openwith = import_module("plugins.file-tree.ui.openwith")


@pytest.fixture
def page(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    page = preview.FilePreviewPage(host)
    page.resize(480, 400)
    page._code_view.set_highlight_enabled(False)
    host.show()
    yield page


def _load(page, path):
    path.write_bytes(b"hello")
    assert page.load(str(path))


def test_opener_lookup_coalesces_loads_and_updates_only_latest(page, tmp_path, qtbot, monkeypatch):
    calls, icons = [], []
    started = threading.Event()
    release = threading.Event()

    def lookup(path):
        ext = Path(path).suffix
        calls.append((ext, threading.current_thread() is threading.main_thread()))
        if ext == ".py":
            started.set()
            release.wait(5)
        return [openwith.Opener(ext, ext, is_default=True)]

    def read_image(exe):
        assert threading.current_thread() is not threading.main_thread()
        return exe

    def icon(exe, *, image):
        assert image == exe
        icons.append((exe, threading.current_thread() is threading.main_thread()))
        return QIcon(QPixmap(16, 16))

    monkeypatch.setattr(openwith, "list_openers", lookup)
    monkeypatch.setattr(openwith, "_read_icon_image", read_image)
    monkeypatch.setattr(openwith, "icon_for_exe", icon)
    try:
        _load(page, tmp_path / "skipped.txt")
        _load(page, tmp_path / "first.py")
        qtbot.waitUntil(started.is_set)
        assert calls == [(".py", False)]
        _load(page, tmp_path / "intermediate.js")
        final = tmp_path / "current.csv"
        _load(page, final)
        # 旧任务没返回时，打开按钮始终指向新文件。
        with qtbot.waitSignal(page.open_default_requested) as emitted:
            page._open_with_btn._icon_btn.click()
        assert emitted.args == [str(final)]
    finally:
        release.set()
    qtbot.waitUntil(lambda: page._opener_ext == ".csv")
    assert calls == [(".py", False), (".csv", False)]
    assert icons == [(".csv", True)]
    assert page._open_with_btn._icon_btn.toolTip() == "用 .csv 打开"
    _load(page, tmp_path / "same.CSV")
    assert not page._opener_timer.isActive()
    assert page._has_opener_icon
    _load(page, tmp_path / "next.md")
    assert not page._has_opener_icon
    assert page._open_with_btn._icon_btn.toolTip() == "用默认程序打开"
    qtbot.waitUntil(lambda: page._opener_ext == ".md")
    assert icons[-1] == (".md", True)


def test_close_page_cancels_pending_association(page, qtbot, tmp_path, monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def lookup(path):
        started.set()
        release.wait(5)
        return []

    monkeypatch.setattr(openwith, "list_openers", lookup)
    try:
        _load(page, tmp_path / "first.py")
        qtbot.waitUntil(started.is_set)
        task = page._opener_job
        page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert task.cancelled()
    finally:
        release.set()


def test_missing_background_capability_keeps_open_action(page, qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(preview, "pool_for", lambda *a, **kw: None)
    path = tmp_path / "a.txt"
    _load(page, path)
    qtbot.waitUntil(lambda: not page._opener_timer.isActive())
    assert page._opener_job is None and not page._has_opener_icon
    with qtbot.waitSignal(page.open_default_requested) as emitted:
        page._open_with_btn._icon_btn.click()
    assert emitted.args == [str(path)]


def test_preview_and_menu_share_icon_without_file_access(qapp, tmp_path, monkeypatch):
    exe = str(tmp_path / "fake.app")
    opener = openwith.Opener("测试应用", exe, is_default=True)
    pixels = QImage(16, 16, QImage.Format_ARGB32)
    pixels.fill(QColor("#4488cc"))
    reads = []
    monkeypatch.setattr(openwith, "_ICON_CACHE", {})
    monkeypatch.setattr(openwith, "list_openers", lambda _: [opener])
    monkeypatch.setattr(openwith, "_read_icon_image", lambda path: reads.append(path) or pixels)
    target, image = openwith.preview_opener("test.py")
    assert target == opener and image is pixels
    icon = openwith.icon_for_exe(exe, image=image)
    assert icon.pixmap(16, 16).toImage().pixelColor(1, 1) == QColor("#4488cc")
    assert openwith.preview_opener("other.txt") == (opener, None)
    assert openwith.icon_for_exe(exe).cacheKey() == icon.cacheKey()
    assert reads == [exe]


def test_transient_lookup_error_allows_next_file(page, qtbot, tmp_path, monkeypatch):
    def lookup(path):
        if path.endswith(".py"):
            raise OSError("查询失败")
        return [openwith.Opener("文本", "text", is_default=True)]

    monkeypatch.setattr(openwith, "list_openers", lookup)
    monkeypatch.setattr(openwith, "_read_icon_image", lambda _: QImage())
    monkeypatch.setattr(openwith, "_ICON_CACHE", {})
    _load(page, tmp_path / "first.py")
    qtbot.waitUntil(lambda: page._opener_ext == ".py")
    assert not page._has_opener_icon
    _load(page, tmp_path / "next.txt")
    qtbot.waitUntil(lambda: page._opener_ext == ".txt")
    assert page._open_with_btn._icon_btn.toolTip() == "用 文本 打开"
    assert not page._open_with_btn.icon().isNull()


@pytest.mark.parametrize("folder", [True, False])
def test_menu_usable_before_app_scan_and_resizes_when_ready(qapp, qtbot, monkeypatch, tmp_path, folder):
    cards = import_module("plugins.file-tree.ui.cards")
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    card._colors["font_family"] = qapp.font().family()
    card.show()
    qapp.processEvents()
    path = tmp_path if folder else tmp_path / "test.py"
    if not folder:
        path.write_bytes(b"hello")
    observed, launched = [], []
    ready = threading.Event()
    choice = openwith.Opener("应用测试", str(tmp_path / "test.app"))
    manager = openwith.Opener("管理器", str(tmp_path / "manager.app"), is_default=True)
    original = card._style_menu

    def lookup(_):
        assert threading.current_thread() is not threading.main_thread()
        assert ready.wait(6)
        return [manager, choice] if folder else [choice]

    def observe(menu):
        original(menu)
        timer = QTimer(menu)

        def shown():
            observed.append([a.text() for a in menu.actions() if a.isEnabled() and not a.isSeparator()])
            ready.set()
            timer.start(10)
            QTimer.singleShot(5000, menu.close)

        def check():
            if menu.actions()[-1].text() != choice.label:
                return
            timer.stop()
            action = menu.actions()[-1]
            observed.append(menu.mask().contains(menu.actionGeometry(action).center()))
            observed.append([a.text() for a in menu.actions()])
            action.trigger()
            menu.close()

        timer.timeout.connect(check)
        menu.aboutToShow.connect(shown)

    monkeypatch.setattr(card, "_style_menu", observe)
    monkeypatch.setattr(card, "_launch_with", lambda opener, target: launched.append((opener, target)))
    monkeypatch.setattr(openwith, "list_folder_openers" if folder else "list_openers", lookup)
    monkeypatch.setattr(openwith, "_read_icon_image", lambda _: QImage())
    monkeypatch.setattr(openwith, "_ICON_CACHE", {})
    try:
        card._show_open_with_menu(str(path), QPoint(300, 100))
        assert len(observed[0]) == (1 if folder else 2)
        assert observed[1] and manager.label not in observed[2]
        assert launched == [(choice, str(path))]
    finally:
        card._cleanup_worker()


def test_cancelled_menu_skips_icon_decode(monkeypatch):
    item = openwith.Opener("应用测试", "unused")
    monkeypatch.setattr(openwith, "list_openers", lambda _: [item])
    monkeypatch.setattr(openwith, "_read_icon_image", lambda _: pytest.fail("菜单关闭后仍在解码图标"))
    assert openwith.menu_openers("test.py", False, lambda: True) == []
