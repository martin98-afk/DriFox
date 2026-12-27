"""固定输入回放。测量时间与峰值分开，不用本机速度作为断言。"""

import tracemalloc
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.perf


def _measure(label, action):
    expected = action()
    samples = []
    for _ in range(15):
        start = perf_counter_ns()
        result = action()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert result == expected
    print(f"{label} median_ms={median(samples):.3f}")


def test_card_markdown(qapp):
    from plugins.qt_frontend.widgets.card_render_core import _render_inline_tail_uncached
    from plugins.qt_frontend.widgets.render.block_render import _thread_markdown

    table = "| 参数 | 默认 | 说明 |\n|---|---|---|\n" + "".join(f"| 参数{i} | 0.1 | **动态值** |\n" for i in range(420))
    items = "".join(f"- **测试** {i}. 需要检查这段文字的渲染速度。\n" for i in range(390))
    mixed = "".join(f"问题 {i} **重点** 与 `code` 翻阅 [文档](/docs)。\n\n" for i in range(100))
    for label, source in (("table", table), ("list", items), ("mixed", mixed)):
        _measure(label + "-tail", lambda: _render_inline_tail_uncached(source))
        _measure(label + "-block", lambda: _thread_markdown().reset().convert(source))


def test_runtime_entry_scan(tmp_path, monkeypatch):
    from plugins.extension_host.loaders._roots import _ordered_plugin_dirs
    from plugins.extension_host.loaders.runtime_component_loader import _entry_paths
    from plugins.extension_host.managers.plugin_manager import PluginManager

    for index in range(128):
        for name in (f"item{index}.py", f"_helper{index}.py", f"item{index}.json"):
            (tmp_path / name).touch()
    expected = tuple(sorted(p for p in tmp_path.iterdir() if p.match("*.py") and not p.name.startswith("_")))
    assert _entry_paths(tmp_path) == expected
    _measure("runtime-entries-128-of-384", lambda: _entry_paths(tmp_path))

    manager = SimpleNamespace(
        is_initialized=lambda: True,
        iter_load_order=lambda: [SimpleNamespace(name=f"item{i}.py") for i in reversed(range(128))],
    )
    monkeypatch.setattr(PluginManager, "get_instance", lambda: manager)
    assert _ordered_plugin_dirs(tmp_path)[:128] == [tmp_path / f"item{i}.py" for i in reversed(range(128))]
    _measure("plugin-order-128-of-384", lambda: _ordered_plugin_dirs(tmp_path))


def test_select_history_extras(tmp_path, monkeypatch):
    from plugins.session_storage.store import message_log
    from plugins.session_storage.store.session_store import SessionStore
    from plugins.session_storage.utils.db_manager import DatabaseManager

    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    store = SessionStore(str(tmp_path))
    try:
        # 相同对象在不同位置上仍为独立消息。少量对象可避免建库时间影响基准。
        messages = [{"role": "assistant", "content": str(i), "diff": f"补丁{i}"} for i in range(80)]
        repo = store.session_repo
        assert repo is not None
        assert repo.save({"session_id": "long", "messages": messages * 250})
        indices = list(range(19800, 19816))

        def load():
            return repo.load_extras_for_session("long", indices)

        assert load() == {i: {"diff": f"补丁{i % 80}"} for i in indices}
        _measure("extras-16-of-20000", load)
        assert store._db is not None and store._db._conn is not None
        conn = store._db._conn
        assert len(message_log.replay(conn, "long", 1)) == 20000
        _measure("replay-20000", lambda: message_log.replay(conn, "long", 1))
        if tracemalloc.is_tracing():
            return  # 外部采样器有自己的峰值统计，不能在这里中断。
        tracemalloc.start()
        try:
            load()
            print(f"extras peak_kib={tracemalloc.get_traced_memory()[1] / 1024:.1f}")
        finally:
            tracemalloc.stop()
    finally:
        store.close()
