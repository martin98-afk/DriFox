"""完整 Bot 插件入口，分开测量块传输、历史搜索和网页状态序列化。"""

import base64
import json
import tracemalloc
from pathlib import Path
from statistics import median
from time import perf_counter

import pytest

from tests.plugins.test_system_bot import bot  # noqa: F401

pytestmark = pytest.mark.perf


def _measure(label, action):
    samples = []
    for _ in range(3):
        start = perf_counter()
        action()
        samples.append((perf_counter() - start) * 1000)
    tracemalloc.start()
    try:
        result = action()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    print(f"{label} median_ms={median(samples):.2f} peak_MiB={peak / 2**20:.3f}")
    return result


def test_bot_upload_costs(bot):
    c = bot.controller()
    api = c.api
    chunk = base64.b64encode(b"a" * 36_000).decode()
    count = 256

    def send():
        key = api.invoke("team.attachment.upload", dict(action="begin", name="demo.bin", size=count * 36_000))["id"]
        for i in range(count):
            api.invoke("team.attachment.upload", dict(action="chunk", id=key, chunk=chunk, offset=len(chunk) * i))
        return api.invoke("team.attachment.upload", dict(action="finish", id=key))

    result = _measure("attachment", send)
    assert Path(result["path"]).read_bytes() == b"a" * (count * 36_000)
    text = json.dumps({"at": 1, "team": c.data, "note": "示例🦊" * 320_000}, ensure_ascii=False)
    chunks = [text[i : i + 6000] for i in range(0, len(text), 6000)]

    def restore():
        key = api.backup({"action": "begin"})["id"]
        offset = 0
        for part in chunks:
            api.backup(dict(action="chunk", id=key, offset=offset, chunk=part))
            offset += len(part.encode("utf-16-le")) // 2
        return key

    key = _measure("restore receive", restore)
    assert api.backup(dict(action="preview", id=key))["bots"] == len(c.data["bots"])


def test_bot_history_costs(bot):
    c = bot.controller()
    c.current["chat"] = [
        dict(id=str(i), who="User", text=f"历史 {i}", at=f"{i:06}", attachments=[], references=[])
        for i in range(10_000)
    ]
    reply = _measure("history", lambda: c.api.invoke("team.history.search", {"query": "历史"}))
    assert [r["lineId"] for r in reply["results"]] == [str(i) for i in range(9999, 9799, -1)]

    from PyQt5.QtCore import QObject

    class Pane(QObject):
        def __init__(self, controller):
            super().__init__()
            self.c = controller

    pane = Pane(c)
    bridge = bot.webview.Bridge(pane)
    request = json.dumps({"channel": "team.state"})
    body = _measure("web state", lambda: bridge.invoke(request))
    assert json.loads(body) == dict(ok=True, data=c.api.invoke("team.state", {}))


def test_extension_search_costs(bot):
    c = bot.controller()
    raw = "Straße 测试" + "正文" * 1300
    c.current["chat"] = [dict(who=str(i), text=raw, at=f"{i:06}") for i in range(10_000)]
    reply = _measure(
        "extension search", lambda: c.api.invoke("team.extensions", dict(action="search", query="STRASSE 测试"))
    )
    assert [r["who"] for r in reply["results"]] == [str(i) for i in range(9999, 9799, -1)]
    assert all(r["text"] == raw[:2000] for r in reply["results"])
