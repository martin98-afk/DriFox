"""通过真实清理面板和确认框，只操作临时实例创建的内容。"""

from importlib import import_module

import pytest
from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtWidgets import QLabel, QPushButton, QWidget

cards = import_module("plugins.system-cleaner.ui.cards")
cleaner = import_module("plugins.system-cleaner.ui.cleaner")
scanner = import_module("plugins.system-cleaner.ui.scanner")


def test_review_and_delete_only_selected_files(tmp_path, qtbot, monkeypatch):
    root = tmp_path / "instance"
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(root))
    assert scanner._drifox_dir() == root
    paths = [
        root / name
        for name in (
            "logs/test.log",
            "backups/edits/original.txt",
            "screenshots/example.png",
            "projects/chat/tool-results/test.txt",
            "projects/chat/notes.txt",
            "projects/meta.json",
        )
    ]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"sample")

    host = QWidget()
    qtbot.addWidget(host)
    host.resize(900, 800)
    card = cards.SystemCleanerCard(host)
    card.resize(360, 780)
    host.show()
    card.show_card()
    qtbot.waitUntil(lambda: not card._is_scanning)
    rows = card._cache_rows
    assert {key for key, row in rows.items() if row.is_checked()} == {"logs"}
    assert "6 B" in card._clean_cache_btn.text()
    image = rows["edits"]._icon_label.pixmap().toImage()
    assert any(image.pixelColor(x, y).alpha() for x in range(image.width()) for y in range(image.height()))
    card.resize(252, 780)
    qtbot.waitUntil(rows["edits"]._icon_chip.isHidden)
    card.resize(360, 780)
    qtbot.waitUntil(rows["edits"]._icon_chip.isVisible)
    qtbot.mouseClick(rows["edits"], Qt.RightButton)
    qtbot.mouseClick(rows["archived"], Qt.LeftButton)
    assert not rows["edits"].is_checked() and not rows["archived"].is_checked()
    qtbot.mouseClick(rows["projects"], Qt.LeftButton)
    assert "12 B" in card._clean_cache_btn.text()
    assert "已选 2" in card._count_lb.text()

    snapshots = []

    def respond(label):
        dialog = next(d for d in host.findChildren(cleaner._StyledCleanerDialog) if d.isVisible())
        snapshots.append(" ".join(w.text() for w in dialog.findChildren(QLabel)))
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        assert buttons["取消"].isDefault()
        qtbot.mouseClick(buttons[label], Qt.LeftButton)

    qtbot.mouseClick(rows["screenshots"], Qt.LeftButton)
    QTimer.singleShot(220, lambda: respond("取消"))
    qtbot.mouseClick(card._clean_cache_btn, Qt.LeftButton)
    assert all(p.exists() for p in paths) and not card._is_cleaning
    assert "日志文件" in snapshots[0] and "完整工具输出" in snapshots[0]
    assert "历史消息中的图片" in snapshots[0]
    qtbot.mouseClick(rows["screenshots"], Qt.LeftButton)
    QTimer.singleShot(220, lambda: respond("永久删除"))
    qtbot.mouseClick(card._clean_cache_btn, Qt.LeftButton)
    qtbot.waitUntil(lambda: not card._is_cleaning and not card._is_scanning)
    assert [p.exists() for p in paths] == [False, True, True, False, True, True]
    assert not card._clean_cache_btn.isEnabled()
    assert "12 B" in card._last_clean_lb.text()
    card._on_close()


def test_short_panel_keeps_action_visible_and_reopens_without_destructive_choices(tmp_path, qtbot, monkeypatch):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    for folder in ("logs", "archived", "backups/edits", "projects/chat/tool-results"):
        directory = tmp_path / folder
        directory.mkdir(parents=True)
        (directory / "sample").write_bytes(b"sample")

    card = cards.SystemCleanerCard()
    qtbot.addWidget(card)
    card.resize(330, 380)
    card.show_card()
    qtbot.waitUntil(lambda: not card._is_scanning)
    bar = card._scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    bar.setValue(bar.maximum())
    for key in ("archived", "projects"):
        qtbot.mouseClick(card._cache_rows[key], Qt.LeftButton)
    assert "18 B" in card._clean_cache_btn.text()

    def visible_at_center(widget):
        return card.childAt(widget.mapTo(card, widget.rect().center())) is widget

    assert visible_at_center(card._clean_cache_btn) and visible_at_center(card._count_lb)
    qtbot.mouseClick(card._refresh_btn, Qt.LeftButton)
    qtbot.waitUntil(lambda: not card._is_scanning)
    assert card._cache_rows["archived"].is_checked()
    prompts = []

    def cancel(_parent, _title, text, **_kwargs):
        prompts.append(text)
        return False

    monkeypatch.setattr(cards, "_styled_cleaner_confirm", cancel)
    qtbot.mouseClick(card._clean_cache_btn, Qt.LeftButton)
    assert "恢复对话" in prompts[0] and card._cache_rows["archived"].is_checked()
    card._on_close()
    card.show_card()
    qtbot.waitUntil(lambda: not card._is_scanning)
    assert {key for key, row in card._cache_rows.items() if row.is_checked()} == {"logs"}
    assert "6 B" in card._clean_cache_btn.text()
    assert visible_at_center(card._clean_cache_btn) and visible_at_center(card._count_lb)
    card._on_close()


def test_cleaner_skips_external_links(tmp_path, qtbot):
    root = tmp_path / "instance"
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "tool-results"
    target.mkdir()
    saved = target / "keep.txt"
    saved.write_bytes(b"keep")
    (root / "projects" / "chat").mkdir(parents=True)
    for link, dest in (
        (root / "logs", outside),
        (root / "backups", outside),
        (root / "projects" / "linked", outside),
        (root / "projects" / "chat" / "tool-results", target),
    ):
        try:
            link.symlink_to(dest, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("当前 Windows 账户没有创建符号链接的权限")
            raise
    worker = scanner._CleanWorker(root, scanner.CACHE_DEFS)
    with qtbot.waitSignal(worker.finished) as signal:
        worker.run()
    assert not any(signal.args[0].values())
    assert saved.read_bytes() == b"keep"
