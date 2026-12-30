"""配置读取、带行内代码的流式回复与长会话续写。只比较同机中位数，不设时间门限。"""

from random import Random
from statistics import median
from time import perf_counter

import pytest

from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
from plugins.qt_frontend.widgets.card_render_core import _render_inline_tail_uncached
from plugins.qt_frontend.widgets.render.live_rows import render_rows
from plugins.storage_backend.store.session_store import SessionStore
from plugins.storage_backend.utils.db_manager import DatabaseManager

pytestmark = pytest.mark.perf


def _measure(label, run):
    samples = []
    result = run()
    for _ in range(9):
        start = perf_counter()
        result = run()
        samples.append((perf_counter() - start) * 1000)
    print(f"{label} median_ms={median(samples):.3f}")
    return result


@pytest.mark.parametrize("configured", [False, True])
def test_config_reads(tmp_path, monkeypatch, configured):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    store = PluginConfigStore()
    if configured:
        assert store.set_values("bench-config", {"limit": 123})

    def read():
        return [store.get("bench-config", "limit", 0) for _ in range(300)]

    assert _measure(f"config x300 configured={configured}", read) == [123 if configured else 0] * 300


@pytest.mark.parametrize("kind", ["list", "table"])
def test_stream_inline_code(qapp, kind):
    if kind == "list":
        source = "".join(f"- **项目 {i}** 修改 `foo_{i}.py` 以确保版本正确。\n" for i in range(220))
    else:
        source = "| 参数 | 默认 | 说明 |\n|:---|---:|:---:|\n" + "".join(
            f"| `flag_{i}` | 0.1 | **可选** `a|b` |\n" for i in range(220)
        )

    def stream():
        previous = None
        html = ""
        for end in range(160, len(source) + 160, 160):
            html, previous = render_rows(source[:end], False, previous, _render_inline_tail_uncached)
        return html

    assert _measure(f"code {kind} 220", stream) == _render_inline_tail_uncached(source)


def test_open_and_extend_history(tmp_path, monkeypatch):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    store = SessionStore(str(tmp_path))
    try:
        repo = store.session_repo
        assert repo is not None
        rng = Random(44)
        messages = [
            {"role": "assistant", "content": str(i), "reasoning_content": rng.randbytes(16 * 1024).hex()}
            for i in range(500)
        ]
        tail = [{"role": "user", "content": str(i)} for i in range(3)]
        assert repo.save({"session_id": "bench", "messages": messages + tail})
        loaded = _measure("open 500", lambda: repo.get("bench"))
        assert loaded
        light = loaded["messages"]
        assert sum("_x_ref" in m for m in light) == len(messages)

        def append():
            light.append({"role": "user", "content": str(len(light))})
            assert repo.save({"session_id": "bench", "messages": light})

        _measure("append 500", append)
        full = repo.get_full_messages("bench")
        assert len(full) == len(light)
        assert [m["reasoning_content"] for m in full[:500]] == [m["reasoning_content"] for m in messages]
    finally:
        store.close()
