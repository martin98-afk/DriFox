"""隔离的技能目录与 Bot 流式队列。仅比较同机时间，同时核对可见内容和顺序。"""

from queue import SimpleQueue
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

import pytest

from plugins.model_backend.contracts.stream_sink import StreamEvent
from tests.plugins.test_system_bot import bot  # noqa: F401
from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf


def _measure(label, action, rounds=9):
    samples = []
    for i in range(rounds + 1):
        start = perf_counter_ns()
        result = action(i)
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} first_ms={samples[0]:.3f} median_ms={median(samples[1:]):.3f}")
    return result


def test_plugin_skills(tmp_path, monkeypatch):
    from plugins.foundation import dependencies as foundation
    from plugins.foundation.utils import utils as resources
    from plugins.extension_host.services import skill_inventory
    from plugins.qt_frontend.widgets.cards.settings import list_setting_card as page

    roots = []
    for i in range(8):
        base = tmp_path / f"demo{i}" / "skills"
        roots.append(dict(path=base, plugin_name=f"demo{i}", is_system=i % 2 == 0))
        for j in range(16):
            path = base / f"skill{i}-{j}" / "SKILL.md"
            path.parent.mkdir(parents=True)
            write_text_keep_eol(
                path,
                f"---\nname: skill{i}-{j}\ndescription: 说明 {j}\nmetadata:\n  short-description: 简述\n---\n"
                + "只在调用时使用的正文。\n" * 800,
            )

    manager = SimpleNamespace(is_initialized=lambda: True, get_skills_with_plugin=lambda: roots)
    monkeypatch.setattr(foundation, "extensions_manager", lambda: manager)
    monkeypatch.setattr(skill_inventory, "_manager", lambda: manager)
    monkeypatch.setattr(resources, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(resources.Path, "home", lambda: tmp_path)
    resources.invalidate_skills_cache()
    skill_inventory._skill_header.cache_clear()

    def reload_plugins(_):
        resources.invalidate_skills_cache()
        return resources.get_local_skills()

    def switch(i):
        return resources.get_local_skills(str(tmp_path / f"project{i % 2}"))

    try:
        initial = _measure("refresh 128 plugin skills", reload_plugins)
        assert _measure("switch with 128 plugin skills", switch) == initial
        rows = _measure("show 128 skill settings", lambda _: page.discover_skills())
        names = [entry["name"] for entry in initial if entry["plugin_name"]]
        assert len(names) == 128 and names == [entry["name"] for entry in rows if entry["plugin_name"]]
    finally:
        resources.invalidate_skills_cache()
        skill_inventory._skill_header.cache_clear()


def test_bot_tool_arguments(bot):
    raw = '{"path":"notes.md","text":"' + "中文🦊abcdefghijk" * 12000 + '"}'
    events = [StreamEvent(type="tool_call_begin", tool_call_id="a", name="create_file", index=2)]
    events.extend(StreamEvent(type="tool_args_delta", text=raw[i : i + 12], index=2) for i in range(0, len(raw), 12))

    def receive(_):
        response = bot.model.requests.ToolStream().complete([], lambda _: events, lambda _: None, lambda _: None)
        return response["calls"]

    import json

    assert _measure("Bot tool arguments", receive, 5) == [
        {"id": "a", "name": "create_file", "arguments": json.loads(raw)}
    ]


def test_bot_chat_pump(bot):
    c = bot.controller()
    key = c.current["id"]
    pending = SimpleNamespace(events=SimpleQueue(), job={"userId": "u"})
    c.active[key] = pending
    text = "已有回复🦊" * 25000
    row = dict(id="r", text=text, who="Bot", thinking="想法")
    c.current["chat"].extend([dict(id="u", text="开始", who="User"), row])
    changes = []
    c.progress.connect(lambda _, data: changes.append(data))
    try:
        def update(_):
            row.update(text=text, thinking="想法")
            for _ in range(512):
                pending.events.put(("delta", "r", "正文"))
                pending.events.put(("thinking", "r", "思"))
            c.drain()
            return row

        result = _measure("Bot 1024 queued deltas", update)
        assert result["text"] == text + "正文" * 512 and result["thinking"] == "想法" + "思" * 512
        assert changes == [{"r": (len(text), 2)}] * 10
    finally:
        c.active.clear()
