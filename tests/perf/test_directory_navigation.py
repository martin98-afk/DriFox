"""真实 @ 文件卡。工作线程装入大清单，再分别计同步查找和含绘制的目录导航。"""

from itertools import cycle
from statistics import median
from time import perf_counter_ns, sleep

import pytest

from plugins.qt_frontend.widgets.cards.floating import file_mention_card as mention
from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


def test_large_workspace_directory_navigation(qapp, qtbot, tmp_path, monkeypatch):
    def item(path, kind="file"):
        return dict(type=kind, name=path.rsplit("/", 1)[-1], relative_path=path, path=f"/root/{path}")

    files = [item(name, "dir") for name in ("src", "tests", "docs")]
    for directory in ("src", "tests"):
        files.extend(item(f"{directory}/component_{i}.py") for i in range(32))
    files.extend(item(f"docs/component_{i}.md") for i in range(60000))
    monkeypatch.setattr(mention, "_scan_tree", lambda *args: (files, {}, set(), False))
    card = mention.FileMentionCard()
    qtbot.addWidget(card)
    card.resize(580, 320)
    # 此处只测已就绪的清单。机器繁忙时旧版跨过 2 秒 TTL 会把重扫混进下一项。
    monkeypatch.setattr(card, "_CACHE_TTL_S", 300)
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    monkeypatch.setattr(card, "_fetch_session_items", lambda project: [])
    card.show_card(str(tmp_path))
    qtbot.waitUntil(lambda: not card._cache_dirty)
    folders = cycle(("tests", "src"))

    def browse():
        folder = next(folders)
        card.show_card(str(tmp_path), folder.upper() + "/")
        card._flush_pending_filter()
        assert card._browse_rel == folder and len(card._filtered_items) == 33
        assert not card.grab().isNull()

    _sample("6 万文件切换子目录至首帧", browse, qapp, rounds=20)
    # 每次先从大目录退回小目录，避免测到留在原地时可以复用的行。
    opens = []
    for _ in range(25):
        browse()
        qapp.processEvents()
        start = perf_counter_ns()
        card.show_card(str(tmp_path), "docs/")
        card._flush_pending_filter()
        assert len(card._filtered_items) == 60001
        assert not card.grab().isNull()
        opens.append((perf_counter_ns() - start) / 1e6)
        qapp.processEvents()
    samples = sorted(opens[5:])
    print(f"6 万文件全在一层至首帧  P50 {median(samples):.3f} ms  P95 {samples[18]:.3f} ms")

    # 改变搜索词，覆盖全量模糊匹配，避免重复命中同一查询的缓存。
    terms = cycle(("cmp", "cpo", "cnt", "cmt", "cme"))

    def search():
        card.load_items(next(terms))
        card._filter_timer.stop()
        assert len(card._filtered_items) == 60065

    _sample("6 万文件三字母模糊查询", search, qapp, rounds=20)

    # 连续输入经 show_card，计时直到列表确实绑定完最后一个查询并绘出首帧。
    dispatched, peaks, landed = [], [], []
    for _ in range(16):
        term = next(terms)
        start = perf_counter_ns()
        card.show_card(str(tmp_path), term)
        first = (perf_counter_ns() - start) / 1e6
        blocks = [first]
        while card._filter_timer.isActive():
            tick = perf_counter_ns()
            qapp.processEvents()
            blocks.append((perf_counter_ns() - tick) / 1e6)
            assert len(blocks) < 100
        assert card._window_query[-1] == term and not card.grab().isNull()
        assert len(card._filtered_items) == 60065
        dispatched.append(first)
        peaks.append(max(blocks))
        landed.append((perf_counter_ns() - start) / 1e6)
    for label, samples in (("派发", dispatched), ("最长事件处理", peaks), ("到首帧", landed)):
        print(f"6 万文件输入{label} 中位 {median(samples[2:]):.3f} ms  最慢 {max(samples[2:]):.3f} ms")


def test_warm_workspace_first_mention(qapp, qtbot, tmp_path, monkeypatch):
    """单独模拟 50 ms 会话存储延迟，计文件首帧与历史标题到达时间。"""
    card = mention.FileMentionCard()
    qtbot.addWidget(card)
    card.resize(580, 320)
    (tmp_path / "demo.py").touch()
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])

    def fetch(project):
        sleep(0.05)
        return [dict(type="session", name="demo", path="session://demo", relative_path="demo")]

    monkeypatch.setattr(card, "_fetch_session_items", fetch)
    card.ensure_cache(str(tmp_path))
    qtbot.waitUntil(lambda: not card._cache_dirty)
    frames, complete = [], []
    for i in range(10):
        start = perf_counter_ns()
        card.show_card(str(tmp_path), "demo", project=f"project-{i}")
        card._flush_pending_filter()
        assert card._filtered_items[1]["name"] == "demo.py" and not card.grab().isNull()
        frames.append((perf_counter_ns() - start) / 1e6)
        while card._filtered_items[-1]["type"] != "session":
            qapp.processEvents()
            qtbot.wait(1)
            assert perf_counter_ns() - start < 3_000_000_000
        card._flush_pending_filter()
        assert not card.grab().isNull()
        complete.append((perf_counter_ns() - start) / 1e6)
        card.dismiss()
    print(f"会话模拟延迟 50 ms  文件首帧中位 {median(frames[2:]):.3f} ms  会话齐备中位 {median(complete[2:]):.3f} ms")
