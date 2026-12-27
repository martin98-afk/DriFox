"""文件树真实代理、搜索与磁盘目录扫描，时间只用于本机对照。"""

from importlib import import_module
from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

pytestmark = pytest.mark.perf


def test_tree_queries_and_bulk_refresh(qtbot, qapp, tmp_path):
    cards = import_module("plugins.file-tree.ui.cards")
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    root = str(tmp_path)
    card._context_provider = lambda: {"workspace_paths": [root], "project_root": root, "is_dark": False}
    card._apply_latest_theme()
    assert card._project_root == root
    model = card._source_model
    entries = [cards._DirEntry(f"log{i:05}.txt", str(tmp_path / f"log{i:05}.txt"), False) for i in range(12000)]
    model.set_project(root, entries)
    card._first_show_done = True  # 固定已装入的模型，避免 showEvent 重新扫描根目录。
    card.resize(450, 600)
    card._stack.setCurrentWidget(card._scroll_area)
    card.show()
    assert card._tree_view.isVisible()
    card._open_search()
    qapp.processEvents()
    samples = []
    for query in ("log0", "log00", "log001", "log00") * 4:
        expected = sum(e.name.startswith(query) for e in entries)
        start = perf_counter()
        card._search_edit.setText(query)
        card._search_timer.stop()
        assert card._proxy_model.rowCount() == expected
        assert not card.grab().isNull()
        samples.append((perf_counter() - start) * 1000)
        qapp.processEvents()
    print(f"树筛选 12000 行含抓图 中位 {median(samples[4:]):.2f} ms 最大 {max(samples[4:]):.2f} ms")
    card._close_search()
    extra = [cards._DirEntry(f"new{i:04}", str(tmp_path / f"new{i:04}"), False) for i in range(200)]
    samples = []
    for _ in range(4):
        start = perf_counter()
        model.refresh_root(entries + extra)
        assert card._proxy_model.rowCount() == 12200
        model.refresh_root(entries)
        assert card._proxy_model.rowCount() == 12000
        samples.append((perf_counter() - start) * 1000)
        qapp.processEvents()
    print(f"树增删 200 行 中位 {median(samples):.2f} ms")


def test_tree_search_discovery(qtbot, qapp, tmp_path):
    cards = import_module("plugins.file-tree.ui.cards")
    scanner = import_module("plugins.file-tree.ui.scanner")
    for i in range(60):
        folder = tmp_path / f"part{i:02}"
        folder.mkdir()
        for j in range(60):
            (folder / f"doc-{j}.txt").touch()
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    root = str(tmp_path)
    card._context_provider = lambda: {"workspace_paths": [root], "project_root": root, "is_dark": False}
    card._apply_latest_theme()
    assert card._project_root == root
    card._source_model.set_project(root, scanner.scan_directory(root))
    card._first_show_done = True  # 固定已装入的模型，避免 showEvent 重新扫描根目录。
    card.resize(450, 600)
    card._stack.setCurrentWidget(card._scroll_area)
    card.show()
    assert card._tree_view.isVisible()
    card._open_search()
    card._search_edit.setText("doc-11.")
    card._search_timer.stop()
    result = scanner.match_name_index(scanner.build_name_index(root), "doc-11.")
    qapp.processEvents()
    loop = QEventLoop()
    pulse = QTimer()
    ticks = []
    proxy = card._proxy_model

    def watched():
        watcher = card._watcher
        return watcher.active_paths if hasattr(watcher, "active_paths") else watcher._watcher.directories()

    def check():
        ticks.append(perf_counter())
        if (len(card._live_expanded) == 60 and len(watched()) == 50) or ticks[-1] - ticks[0] > 20:
            loop.quit()

    pulse.timeout.connect(check)
    pulse.start(4)
    ticks.append(perf_counter())
    card._apply_tree_search(result)
    dispatched = perf_counter()
    loop.exec_()
    pulse.stop()
    assert len(watched()) == 50
    assert proxy.rowCount() == 60
    for i in range(60):
        idx = proxy.index(i, 0)
        assert card._tree_view.isExpanded(idx) and proxy.index(0, 0, idx).data() == "doc-11.txt"
    print(
        f"60 个目录 搜索派发 {(dispatched - ticks[0]) * 1000:.2f} ms "
        f"心跳最大 {max(b - a for a, b in zip(ticks, ticks[1:])) * 1000:.2f} ms "
        f"展开及监听 {(ticks[-1] - ticks[0]) * 1000:.2f} ms"
    )
    qtbot.waitUntil(lambda: card._worker_thread is None)


def test_wide_directory_navigation(qapp, tmp_path):
    """末尾目录已经展开时，视图询问子行的父索引，并按路径定位其他目录。"""
    cards = import_module("plugins.file-tree.ui.cards")
    model = cards.FileTreeModel()
    entries = [cards._DirEntry(f"dir{i:05}", str(tmp_path / f"dir{i:05}"), True) for i in range(12000)]
    model.set_project(str(tmp_path), entries)
    folder = entries[-1].path
    model.populate_children(folder, [cards._DirEntry("item", str(tmp_path / entries[-1].name / "item"), False)])
    child = model.index(0, 0, model.index(len(entries) - 1, 0))
    times = []
    for _ in range(7):
        start = perf_counter()
        for entry in entries[-32:]:
            assert model.find_node(entry.path).name == entry.name
            assert child.parent().row() == len(entries) - 1
        times.append((perf_counter() - start) * 1000)
    print(f"1.2 万个目录末尾的 32 次定位和父索引查询 中位 {median(times):.3f} ms")
