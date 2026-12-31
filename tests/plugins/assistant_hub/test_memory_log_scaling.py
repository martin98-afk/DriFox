"""执行日志的分页边界、检索复用与归档后失效。所有数据均在临时目录。"""

import gc
import os
import weakref

import pytest

from plugins.assistant_hub.assistant_manager import AssistantManager
from tools.eol_guard import write_text_keep_eol

DAY = "2025-01-02"


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.delenv("DRIFOX_MEMORY_ENCODER", raising=False)
    monkeypatch.setattr(AssistantManager, "_instance", None)
    mgr = AssistantManager.get_instance(root_dir=str(tmp_path / "hub"))
    return mgr, mgr.active_id(), str(tmp_path / "project")


@pytest.mark.parametrize("end", ["", "\r", "\n", "\r\n"])
def test_append_after_manual_log_preserves_record_boundary(memory, end):
    mgr, aid, wd = memory
    path = mgr._core_store().daily_path(wd, aid, DAY)
    path.parent.mkdir(parents=True)
    write_text_keep_eol(path, "手工条目" + end)
    result = mgr.append_daily(aid, wd, "新条目", DAY, summary="复测")
    assert result["chars"] == len(mgr.read_daily(aid, wd, DAY))
    assert mgr.append_daily(aid, wd, "新条目", DAY, summary="复测")["duplicate"]
    assert mgr.read_daily_paged(aid, wd, DAY)["total"] == 2
    assert " #2 p1 " in mgr.recall_memory(aid, wd, "新条目")


@pytest.mark.parametrize(("page", "actual", "lines"), [(1, 1, [0, 2]), (2, 2, [4, 6]), (999, 3, [8])])
def test_query_formats_only_selected_matches_across_archive_and_tail(memory, monkeypatch, page, actual, lines):
    mgr, aid, wd = memory
    store = mgr._core_store()
    for i in range(10):
        day = DAY if i < 7 else "2025-01-03"
        mgr.append_daily(aid, wd, f"正文 {i}", day, "WARNING" if i % 2 == 0 else "INFO", f"摘要 {i}")
        if i == 2:
            mgr.mark_daily_distilled(aid, wd, DAY)
    seen = []
    original = store.format_daily_entry

    def track(entry, summary_only):
        seen.append(entry["body"])
        return original(entry, summary_only)

    monkeypatch.setattr(store, "format_daily_entry", track)
    result = mgr.query_daily(aid, wd, levels=["warning"], search="正文", summary_only=True, page=page, per_page=2)
    assert (result["total"], result["matched"], result["page"], result["pages"]) == (10, 5, actual, 3)
    assert result["days"] == [DAY, "2025-01-03"]
    assert [line.split(" | ")[-1] for line in result["content"].splitlines()] == [f"摘要 {i}" for i in lines]
    assert seen == [f"正文 {i}" for i in lines]


def test_auto_recall_drops_old_daily_revision(memory):
    mgr, aid, wd = memory
    mgr.append_daily(aid, wd, "版本历史第一条", DAY)
    recall = mgr._core_recall()
    first = weakref.ref(next(recall._logs(mgr._core_store(), wd, aid, True)))
    assert first() is not None
    mgr.append_daily(aid, wd, "版本历史第二条", DAY)
    assert "第二条" in mgr.recall_memory(aid, wd, "版本历史", session_id="new")
    gc.collect()
    assert first() is None


def test_repeated_recall_refreshes_after_external_edit_with_restored_mtime(memory):
    mgr, aid, wd = memory
    store = mgr._core_store()
    mgr.append_daily(aid, wd, "光纤校准甲版", DAY)
    path = store.daily_path(wd, aid, DAY)
    for sid in ("", "before"):
        assert "甲版" in mgr.recall_memory(aid, wd, "光纤校准", session_id=sid)
    info = path.stat()
    write_text_keep_eol(path, path.read_text(encoding="utf-8").replace("甲版", "乙版"))
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    if path.stat().st_ctime_ns == info.st_ctime_ns:
        pytest.skip("文件系统缺少可区分此修改的 ctime")
    for sid in ("", "after"):
        text = mgr.recall_memory(aid, wd, "光纤校准", session_id=sid)
        assert "乙版" in text and "甲版" not in text


def test_manual_recall_reuses_matches_and_invalidates_archive_or_tail(memory, monkeypatch):
    mgr, aid, wd = memory
    store = mgr._core_store()
    mgr.append_daily(aid, wd, "讯道状态首测", DAY)
    mgr.append_daily(aid, wd, "无关记录", "2024-01-01")
    visits = []
    original = store.daily_contents

    def read(path):
        visits.append(path)
        return original(path)

    monkeypatch.setattr(store, "daily_contents", read)
    query = "讯道状态"
    initial = mgr.recall_memory(aid, wd, query)
    assert "首测" in initial and "已归档" not in initial
    visits.clear()
    assert mgr.recall_memory(aid, wd, query) == initial
    assert not visits
    mgr.mark_daily_distilled(aid, wd, DAY)
    assert "已归档" in mgr.recall_memory(aid, wd, query)
    mgr.append_daily(aid, wd, "讯道状态复测", DAY)
    rows = mgr.search_memory_records(aid, wd, query)
    assert [row.text for row in rows] == ["讯道状态复测", "讯道状态首测"]
    assert not mgr.recall_memory(aid, wd + "_other", query)


def test_status_counts_nonempty_dates_once_without_reading_log_bodies(memory, monkeypatch):
    mgr, aid, wd = memory
    store = mgr._core_store()
    mgr.append_daily(aid, wd, "先归档", DAY)
    mgr.mark_daily_distilled(aid, wd, DAY)
    mgr.append_daily(aid, wd, "再补记", DAY)
    path = store.daily_path(wd, aid, "2024-01-02")
    write_text_keep_eol(path, "   \n")
    monkeypatch.setattr(store, "daily_contents", lambda _: pytest.fail("刷新状态无须展开原文"))
    health = mgr.memory_health(aid, wd)
    assert health["daily_days"] == 1 and health["last_distill"] == DAY
    mgr.append_daily(aid, wd, "补写新日期", "2024-01-02")
    assert mgr.memory_health(aid, wd)["daily_days"] == 2
    assert mgr.memory_health(aid, "")["daily_days"] == 0


def test_manual_ranking_refreshes_feedback_and_matches_fullwidth_identifiers(memory, monkeypatch):
    mgr, aid, wd = memory
    for i in range(25):
        mgr.append_daily(aid, wd, f"ｔｏｏｌ＿ｒｅａｄ，运行第{i}项", DAY)
    rows = mgr.search_memory_records(aid, wd, "tool_read")
    assert len(rows) == 12 and "24项" in rows[0].text
    feedback = mgr._core_feedback()
    token = mgr._core_recall().log_by_ref(mgr._core_store(), wd, aid, DAY + "#1").binding_key.hex()
    monkeypatch.setattr(feedback, "weights", lambda *args: {token: 4})
    assert "第0项" in mgr.recall_memory(aid, wd, "tool_read", limit=1)
