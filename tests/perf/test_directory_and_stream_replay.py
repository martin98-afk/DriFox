"""独立插件更新、流式接收和界面扫描。重放固定输入，时间只作同机比较。"""

import json
from statistics import median
from time import perf_counter_ns

import pytest

from drifox_zero import PluginManager
from tests.plugins.test_stream_sink_content_batch import _content_batches, _Ctx, _load
from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf


def _measure(label, run, rounds=7):
    run()
    times = []
    for _ in range(rounds):
        start = perf_counter_ns()
        result = run()
        times.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} median_ms={median(times):.3f}")
    return result


def test_service_directory(tmp_path):
    entries = {}
    for i in range(80):
        name = f"service{i:03}"
        root = tmp_path / name
        manifest = root / ".drifox-plugin/plugin.json"
        entry = root / "services/__init__.py"
        manifest.parent.mkdir(parents=True)
        entry.parent.mkdir()
        info = {"name": name, "capabilities": [f"service.{name}:read"]}
        write_text_keep_eol(manifest, json.dumps(info))
        write_text_keep_eol(entry, 'def apply(ctx): ctx.provide("read", lambda: 10)')
        entries[name] = entry

    def start():
        manager = PluginManager(tmp_path)
        try:
            assert manager.start()["service079:read"]() == 10
        except BaseException:
            manager.close()
            raise
        return manager

    times = []
    for _ in range(8):
        before = perf_counter_ns()
        instance = start()
        times.append((perf_counter_ns() - before) / 1e6)
        instance.close()
    print(f"start 80 median_ms={median(times[1:]):.3f}")
    manager = start()
    try:
        _measure("rescan 80", manager.start)
        names = tuple(entries)[:8]
        times = []
        for version in range(11, 23):
            for name in names:
                write_text_keep_eol(entries[name], f'def apply(ctx): ctx.provide("read", lambda: {version})')
            before = perf_counter_ns()
            changed = manager.reload_changed(names)
            times.append((perf_counter_ns() - before) / 1e6)
            assert changed == names
            assert all(manager.ctx[f"{name}:read"]() == version for name in names)
        print(f"reload 8 median_ms={median(times[1:]):.3f}")
    finally:
        manager.close()


def test_content_deltas():
    mod = _load()
    text = "一段流式正文，含中英文 hello 🦊。" * 6000
    events = [mod.StreamEvent(type="content_delta", text=text[i : i + 6]) for i in range(0, len(text), 6)]
    sink = mod.OpenAIChatStreamSink()

    def consume():
        ctx = _Ctx()
        sink.consume(events, ctx)
        return ctx

    ctx = _measure(f"receive {len(events)} deltas", consume, 5)
    assert "".join(ctx.response_chunks) == "".join(_content_batches(ctx)) == text
    assert ctx.response_content_blocks == [{"type": "text", "text": text}]


@pytest.mark.parametrize("kind", ["prose", "mixed", "code"])
def test_stream_append(qapp, kind):
    from plugins.qt_frontend.widgets.stream_scan import StreamScan
    from tests.widgets.test_stream_scan_consistency import _viewer_stub

    samples = {
        "prose": "一段没有特殊标记的流式正文，含中英文 hello 以及标点符号。\n\n",
        "mixed": "段落 **加粗** 和 `行内`。\n\n```py\nx = 123\n```\n\n<svg><path/></svg>\n\n",
        "code": "    value = foo(bar, baz)  # 备注\n\n",
    }
    unit = samples[kind]
    text = unit * (96000 // len(unit))
    if kind == "code":
        text = "```python\n" + text + "\n```\n\n"
    chunks = [text[i : i + 120] for i in range(0, len(text), 120)]

    def append():
        viewer = _viewer_stub()
        for chunk in chunks:
            viewer._append_markdown_chunk(chunk)
        return viewer

    viewer = _measure(f"{kind} {len(chunks)} appends", append, 5)
    actual = viewer._stream_scan
    assert viewer._markdown_text == text and actual is not None
    expected = StreamScan.full(text)
    if kind == "code":
        assert actual.slice_to == expected.slice_to == len(text)
    for field in ("tail_cut", "svg_cut", "prose", "chart_fence", "tags", "backticks"):
        assert getattr(actual, field) == getattr(expected, field)


def test_desktop_agent_overrides(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from plugins.extension_host.managers.plugin_manager import PluginManager as DesktopManager

    manager = DesktopManager.__new__(DesktopManager)
    manager._safe_mode = True
    plugins = [SimpleNamespace(path=tmp_path / f"bundle{i}") for i in range(3)]
    monkeypatch.setattr(manager, "_iter_enabled_plugins", lambda component: iter(plugins))
    for plugin in plugins:
        folder = plugin.path / "agents"
        folder.mkdir(parents=True)
        for i in range(240):
            write_text_keep_eol(folder / f"role{i:03}.md", "role")
    roles = _measure("3 x 240 agent files", manager.get_agent_files)
    assert roles == sorted((plugins[-1].path / "agents").glob("*.md"))
