"""本地回放插件查询、离屏历史分组和按工具调用检索文件变更。"""

import sqlite3
from datetime import date, timedelta
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

import pytest

from plugins.extension_host.registries.contribution_registry import ContributionRegistry
from plugins.storage_backend.store.file_operation_repository import FileOperationRepository
from tests.widgets.history_web_harness import history as history
from tests.widgets.test_history_pinned_split import _load_module

pytestmark = pytest.mark.perf


def _measure(label, fn):
    expected = fn()
    samples = []
    for _ in range(11):
        start = perf_counter_ns()
        actual = fn()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert actual == expected
    print(f"{label} median_ms={median(samples):.3f}")
    return expected


def test_plugin_contributions():
    reg = ContributionRegistry()
    for i in reversed(range(120)):
        plugin = f"plugin-{i:03}"
        reg.register_command(plugin, {"name": f"cmd-{i}"})
        reg.register_agent(plugin, {"name": f"agent-{i}"})
        reg.register_skill_source(plugin, f"skills-{i}", lambda wd: [])

    def lookup():
        return [(reg.get_command(f"cmd-{i}"), reg.get_agent_def(f"agent-{i}")) for i in range(180)]

    results = _measure("120 plugins, 360 lookups", lookup)
    assert results[119][0]["_plugin"] == "plugin-119"
    assert results[120] == (None, None)
    sources = _measure("120 plugins, 100 skill lists", lambda: [reg.iter_skill_sources() for _ in range(100)])
    assert sources[-1][0][0] == "plugin-000"


def test_history_queues(history):
    """同样验证 6000 条记录的首屏工作量。虚拟列表只挂载视口和预留行。"""
    today = date.today()
    rows = [
        {"session_id": str(i), "path": f"{i}.jsonl.zst", "last_time": f"{today - timedelta(days=i % 28)} 12:00:00"}
        for i in range(6000)
    ]
    history.page._preferences["layout"] = "merged"
    history.records[:] = rows
    history.js("host.clientHeight=960")

    def prepare():
        history.page._rows_cache = None
        data = history.page._data()
        # 每次送一份新快照，模拟首次绘制的完整数据投影。
        history.js("state.rev=undefined")
        history.emit("data", data)
        return history.js("""(() => {
            const rows = nodes().filter(n=>n._item.kind===state.tab);
            const first = rows.slice(0,30).map(n=>n._item.id);
            return [first,state.rows.length-first.length,rows.length,list.isVirtual()];
        })()""")

    history.page._tab = "archived"
    first, remaining, mounted, virtual = _measure("6000 archived, first page", prepare)
    assert first == [f"{i}.jsonl.zst" for i in range(30)]
    assert virtual and remaining == 5970 and 30 <= mounted <= 36

    history.page._tab = "history"
    for i, row in enumerate(rows):
        row["last_time"] = f"{today - timedelta(days=i % 7)} 12:00:00"
    first, remaining, mounted, virtual = _measure("6000 recent, first page", prepare)
    assert first == [str(i) for i in range(30)]
    assert virtual and remaining == 5970 and 30 <= mounted <= 36


@pytest.mark.parametrize("count", [1, 200])
def test_file_versions_for_calls(count):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        db.execute("CREATE TABLE file_operations(id INTEGER PRIMARY KEY, session_id TEXT, call_id TEXT, file_path TEXT)")
        db.execute("CREATE INDEX idx_file_ops_call ON file_operations(session_id, call_id)")
        db.executemany(
            "INSERT INTO file_operations(session_id,call_id,file_path) VALUES ('s',?,?)",
            ((f"call-{i // 2}" + (":1" if i % 2 else ""), f"src/mod-{i}.py") for i in range(6000)),
        )

        def execute(sql, params):
            return True, [dict(row) for row in db.execute(sql, params)]

        repo = FileOperationRepository(SimpleNamespace(is_connected=True, execute_sql=execute))
        calls = [f"call-{i * 13}" for i in reversed(range(count))]
        result = _measure(f"6000 edits, {count} calls", lambda: repo.get_for_calls("s", calls))
        assert [row["id"] for row in result] == [i * 26 + n for i in range(count) for n in (1, 2)]
    finally:
        db.close()


def test_web_history_refresh(monkeypatch, qapp):
    from tests.plugins.test_history_web_incremental import _api_for, _make_page, _web

    web = _web()
    page = _make_page(web)
    records = [
        {"session_id": str(i), "title": f"对话 {i}", "last_time": f"2025-03-01 01:{i // 60:02}:{i % 60:02}"}
        for i in range(3000)
    ]
    monkeypatch.setattr(web, "_api", _api_for(records))

    def reopen():
        page._rows_cache = None
        return page._history_rows()

    rows = _measure("3000 web rows, rebuild", reopen)
    assert len(rows) == len(records) and rows[5]["title"] == "对话 5"


def test_web_compressed_archive(tmp_path, monkeypatch, qapp):
    from compression import zstd
    from random import Random

    from tests.plugins.test_history_web_incremental import _make_page, _web

    web = _web()
    page = _make_page(web)
    page._archive_meta = web.HistoryPage._archive_meta
    payload = zstd.compress(b'{"archive_schema":2}\n{"content":"' + Random(0).randbytes(64000).hex().encode() + b'"}\n')
    records = []
    for i in range(120):
        path = tmp_path / f"chat-{i}.jsonl.zst"
        path.write_bytes(payload)
        records.append({"path": str(path), "title": f"归档 {i}"})
    monkeypatch.setattr(web, "_api", lambda cap: {"archived": records.copy})
    monkeypatch.setattr(web, "_ARCHIVE_META_CACHE", {})

    def visit():
        web._ARCHIVE_META_CACHE.clear()
        return web.HistoryPage._archived_rows(page)

    rows = _measure("120 compressed archive rows, first visit", visit)
    assert [r["title"] for r in rows] == [r["title"] for r in records]


def test_native_pinyin(qapp):
    match = _load_module()._matches_search
    rows = [{"title": f"历史记录{i}", "preview": "查找项目文件与代码", "session_id": str(i)} for i in range(180)]

    def search():
        cache = {}
        return [match(row, "xmwj", cache) for row in rows]

    assert all(_measure("180 native pinyin lookups, cold", search))


def test_web_sidebar_preference_echo(qapp):
    import copy

    from tests.plugins.test_history_web_incremental import _make_page, _web

    web = _web()
    page = _make_page(web)
    order = [f"session-{i:04}" for i in range(3000)]
    page._preferences = {"orders": {"recent": order}, "pinned": ["项目"]}
    page._prefs_saved = copy.deepcopy(page._preferences)
    assert _measure("3000 unchanged sidebar positions", lambda: web.HistoryPage._save_preferences(page))


def test_project_skill_refresh(tmp_path, monkeypatch):
    from plugins.assistant_hub.core import project_skills
    from tools.eol_guard import write_text_keep_eol

    monkeypatch.setattr(project_skills, "enabled_for_active_assistant", lambda: True)
    root = project_skills.skills_root(tmp_path)
    for i in range(80):
        folder = root / f"demo-{i:02}"
        folder.mkdir(parents=True)
        write_text_keep_eol(folder / "SKILL.md", f"---\nname: item-{i}\ndescription: 说明 {i}\n---\n" + "示例正文\n" * 800)
    data = _measure("80 project skills, rescan", lambda: project_skills.provider(tmp_path))
    assert [row["name"] for row in data] == [f"item-{i}" for i in range(80)]
