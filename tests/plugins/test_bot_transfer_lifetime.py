"""经真实插件入口验证 Bot 传输、历史投影与回收。"""

import base64
import json
from copy import deepcopy
from pathlib import Path

import pytest

from tests.plugins.test_system_bot import bot  # noqa: F401


def test_partial_attachment_cancel_retry_and_shutdown(bot):
    c = bot.controller()
    send = c.api._upload_attachment
    root = c.store.home / "attachments"
    key = send(dict(action="begin", size=5, name="../a.txt"))["id"]
    first = dict(action="chunk", id=key, chunk=base64.b64encode(b"abc").decode(), offset=0)
    assert send(first) == {"received": 4}
    with pytest.raises(ValueError, match="顺序"):
        send(first)
    with pytest.raises(ValueError, match="未完整"):
        send(dict(action="finish", id=key))
    assert not list(root.glob("*.txt"))
    send(dict(action="chunk", id=key, chunk="ZGU=", offset=4))
    result = send(dict(action="finish", id=key))
    path = Path(result["path"])
    assert path.parent == root and path.read_bytes() == b"abcde"
    assert result["name"] == "a.txt" and result["size"] == 5
    for _ in range(2):
        key = send(dict(action="begin", size=5))["id"]
        send(dict(first, id=key))
    assert len(c.api.uploads) == 2
    assert c.api.invoke("team.extensions", {"action": "pruneImages"}) == {"files": 1, "bytes": 5}
    send(dict(action="cancel", id=key))
    assert len(c.api.uploads) == 1
    c.shutdown()
    assert not c.api.uploads
    assert list(root.iterdir()) == [path]


def test_attachment_failed_publish_leaves_no_partial_file(bot, monkeypatch):
    c = bot.controller()
    send = c.api._upload_attachment
    key = send(dict(action="begin", size=3, name="a.txt"))["id"]
    send(dict(action="chunk", id=key, chunk="YWJj", offset=0))

    def fail(*args):
        raise OSError("写入失败")

    with monkeypatch.context() as m:
        m.setattr(bot.services.os, "replace", fail)
        with pytest.raises(OSError):
            send(dict(action="finish", id=key))
    assert not c.api.uploads and not list((c.store.home / "attachments").iterdir())


def test_restore_offsets_surrogate_boundaries_and_authorizations(bot):
    c = bot.controller()
    backup = c.api.backup
    c.data["secrets"] = {"x": "keep-local"}
    c.current.update(hostTools=["ask"], files=True)
    doc = json.loads(backup(dict(action="export")))
    assert "secrets" not in doc["team"] and "hostTools" not in doc["team"]["bots"][0]
    assert c.current["hostTools"] == ["ask"] and c.current["files"]
    doc["team"]["bots"][0].update(hostTools=["unexpected"], name="中文🦊")
    doc["team"]["secrets"] = {"x": "ignore"}
    text = json.dumps(doc, ensure_ascii=False)
    first, last = text.split("🦊")
    key = backup(dict(action="begin"))["id"]
    backup(dict(action="chunk", id=key, offset=0, chunk=first + "\ud83e"))
    with pytest.raises(ValueError, match="不连续"):
        backup(dict(action="chunk", id=key, offset=0, chunk=last))
    backup(dict(action="chunk", id=key, offset=len(first) + 1, chunk="\udd8a" + last))
    assert backup(dict(action="preview", id=key))["bots"] == 1
    assert backup(dict(action="commit", id=key))
    pending = json.loads((c.store.home / "backups" / "pending.json").read_bytes())
    assert pending["bots"][0]["name"] == "中文🦊"
    assert not pending["bots"][0]["hostTools"] and pending["secrets"] == c.data["secrets"]
    assert c.api.restore_upload is None
    backup(dict(action="begin"))
    assert c.api.restore_upload is not None
    handle = c.api.restore_upload[1]
    backup(dict(action="begin"))
    assert handle.closed
    backup(dict(action="cancel"))
    assert c.api.restore_upload is None


def test_backup_partial_write_failure_closes_stream(bot, monkeypatch):
    c = bot.controller()
    backup = c.api.backup
    key = backup(dict(action="begin"))["id"]
    stream = c.api.restore_upload[1]
    write = stream.write

    def fail(data):
        write(data[:2])
        raise OSError("写入失败")

    monkeypatch.setattr(stream, "write", fail)
    with pytest.raises(OSError, match="写入失败"):
        backup(dict(action="chunk", id=key, offset=0, chunk="备份"))
    assert stream.closed and c.api.restore_upload is None
    with pytest.raises(ValueError, match="无效"):
        backup(dict(action="preview", id=key))


def test_web_state_keeps_private_rows_and_python_snapshot_independent(bot):
    c = bot.controller()
    c.data["jobs"].append(dict(status="failed", id="retry"))
    c.current["chat"] = [
        dict(id="1", who="User", text="记住：喝茶", suggestMemory=True, recoveryId="retry"),
        dict(id="2", who="A", text="答", aside=True, toolEvents=[{"previewId": "missing"}]),
        dict(id="3", who="A", text="答", attachments=[{"name": "a"}]),
    ]
    before = deepcopy(c.data)
    for channel in ("team.state", "team.bootstrap"):
        answer = json.loads(c.api.web_state(channel))
        expected = c.api.invoke(channel, {})
        assert answer == {"ok": True, "data": expected}
        state = expected.get("state", expected)
        state["bots"][0]["chat"][2]["attachments"][0].clear()
        assert c.data == before


def test_history_ties_remain_stable_across_batches_and_archives(bot):
    c = bot.controller()
    c.current["chat"] = [dict(id=str(n), who="User", text="Straße", at="1") for n in range(3000)]
    archived = dict(id="old", kind="bot", name="旧", lines=[dict(id="new", who="A", text="Straße", at="2")])
    c.data["archives"].append(archived)
    rows = c.api.invoke("team.history.search", {"query": "STRASSE"})["results"]
    assert [r["lineId"] for r in rows] == ["new"] + [str(i) for i in range(199)]
    assert c.api.invoke("team.history.search", {"id": "old"})["results"] == rows[:1]


def test_extension_search_keeps_order_and_filters_all_terms(bot):
    c = bot.controller()
    c.current["name"] = ""
    c.current["chat"] = [dict(who=i, text="Straße 中文", at=1) for i in range(3000)]
    c.data["rooms"].append(
        dict(name="", log=[dict(who="群主", text="中文 STRASSE", at="2"), dict(text="中文", at="3")])
    )
    query = dict(action="search", query=" STRASSE   中文")
    rows = c.api.invoke("team.extensions", query)["results"]
    assert rows[0] == dict(name="群聊", who="群主", text="中文 STRASSE", at="2", sessionId=None)
    assert rows[1] == dict(name="Bot", who="", text="Straße 中文", at=1, sessionId=None)
    assert [r["who"] for r in rows[2:]] == list(range(1, 199))
    assert c.api.invoke("team.extensions", dict(action="search", query=" ")) == {"results": []}


def test_extension_search_does_not_limit_search_to_preview_or_prefix(bot):
    c = bot.controller()
    text = "a" * 125 + "Straße" + "b" * 2200 + "末尾"
    c.current["chat"] = [dict(text=text[:-1]), dict(text=text)]
    result = c.api.invoke("team.extensions", dict(action="search", query="STRASSE 末尾"))
    assert [row["text"] for row in result["results"]] == [text[:2000]]
