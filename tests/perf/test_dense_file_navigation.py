"""文件树和长日志查找。计时覆盖同步排版和可见区刷新，检查实际命中。"""

from importlib import import_module
from statistics import median
from time import perf_counter

import pytest

cards = import_module("plugins.file-tree.ui.cards")
preview = import_module("plugins.file-tree.ui.preview")
pytestmark = pytest.mark.perf


def _measure(qapp, operation, count):
    samples = []
    for _ in range(count + 1):
        qapp.processEvents()
        start = perf_counter()
        operation()
        samples.append(1000 * (perf_counter() - start))
    return f"中位 {median(samples[1:]):.3f} ms，最大 {max(samples[1:]):.3f} ms"


def test_filter_and_relayout(qtbot, qapp, tmp_path):
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    root = str(tmp_path)
    card._context_provider = lambda: {"workspace_paths": [root], "project_root": root, "is_dark": False}
    card._apply_latest_theme()
    card._first_show_done = True
    card.resize(430, 600)
    entries = [cards._DirEntry(f"log{i:05}.txt", str(tmp_path / f"log{i:05}.txt"), False) for i in range(12000)]
    card._apply_root_entries(root, entries)
    card.show()
    card._open_search()

    def filter_twice():
        for term, expected in (("log001", 100), ("log0", 10000)):
            card._search_edit.setText(term)
            card._search_timer.stop()
            assert card._proxy_model.rowCount() == expected
            assert not card.grab().isNull()

    try:
        print("12000 个文件，连续两次筛选含绘制", _measure(qapp, filter_twice, 9))
    finally:
        card._cleanup_worker()


@pytest.mark.parametrize("layout", ["rows", "dense", "nowrap"])
def test_query_and_step(qtbot, qapp, tmp_path, monkeypatch, layout):
    page = preview.FilePreviewPage()
    qtbot.addWidget(page)
    monkeypatch.setattr(page, "_refresh_opener_icon", lambda path: None)
    page.resize(540, 600)
    page.show()
    path = tmp_path / "log.txt"
    separator = "\n" if layout == "rows" else " "
    path.write_bytes(("🦊 log abc 中文" + separator).encode() * 4800)
    assert page.load(str(path))
    view = page._code_view
    if layout == "nowrap":
        view.set_wrap(False)
    page.open_find()

    def query():
        page._find_bar._edit.setText("log")
        page._find_bar._edit.setText("abc")
        qapp.processEvents()

    def step():
        page._step_find(1)
        qapp.processEvents()

    query_time = _measure(qapp, query, 5)
    assert len(page._find_ranges) == 1000 and page._find_truncated
    step_time = _measure(qapp, step, 9)
    assert page._find_index == 10 and view.textCursor().selectedText() == "abc"
    print(f"{layout} 两次查找 {query_time}，下一个 {step_time}，选区 {len(view.extraSelections())}")
