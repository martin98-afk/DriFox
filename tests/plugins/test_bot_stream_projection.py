"""Bot 的规划增量、只读回执、任务分页和成员生命周期。"""

import base64
import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from plugins.model_backend.contracts.stream_sink import StreamEvent
from tests.plugins.test_system_bot import bot  # noqa: F401


def _plan_events(bot, monkeypatch, chunks):
    c = bot.controller()
    member = c.current
    key = member["id"]
    turn = bot.turn.Turn(c.store.home, member, [], [member], {key: {"模型名称": "测试"}}, {"noTools": True})
    monkeypatch.setattr(bot.turn, "run_scoped", lambda *a, complete, **kw: complete([{}], 1))
    monkeypatch.setattr(bot.model, "stream", lambda *a: (StreamEvent("content_delta", text=part) for part in chunks))
    runtime = SimpleNamespace(terminal_mode="off", plan_terminals=None)
    raw, _ = turn._complete(member, [], "", "plan", runtime)
    assert raw == "".join(chunks)
    while not turn.events.empty():
        event, *args = turn.events.get_nowait()
        if event in {"replace", "delta"}:
            yield event, args[1]


@pytest.mark.parametrize("size", [1, 3, 10, 1024])
def test_planner_decodes_split_quotes_escapes_and_unicode_once(bot, monkeypatch, size):
    reply = '你好🦊\n\t"路径\\目录"' * 12
    raw = '前言\n{"reply"  \n :  ' + json.dumps(reply) + ', "assignments": [{"task":"不要展示"}]}'
    chunks = [raw[i : i + size] for i in range(0, len(raw), size)]
    pieces = list(_plan_events(bot, monkeypatch, chunks))
    assert pieces[0][0] == "replace"
    for _, piece in pieces:
        piece.encode("utf-8")  # 任何一拍都可能因收到工具事件而立即保存
    assert all(kind == "delta" for kind, _ in pieces[1:])
    assert "".join(piece for _, piece in pieces) == reply


def test_planner_stream_keeps_latency_and_hides_task_details(bot, monkeypatch):
    chunks = ['{"rep', 'ly":"A', "B", 'C","assignments":[{"task":"private"}]}']
    assert list(_plan_events(bot, monkeypatch, chunks)) == [("replace", "A"), ("delta", "B"), ("delta", "C")]


@pytest.mark.parametrize("room", [True, False])
def test_read_receipt_compact_skips_full_history_and_keeps_regular_state(bot, monkeypatch, room):
    c = bot.controller()
    t = c.current
    if room:
        t = c.api.invoke("team.room.save", {"members": [t["id"]], "compact": True})["room"]
    t["unread"] = True
    c.data["jobs"].append(dict(id="j", targetId=t["id"], status="completed", unread=True))
    opts = {"kind": "room" if room else "bot", "id": t["id"]}
    with monkeypatch.context() as m:
        m.setattr(c.api, "_snapshot_locked", lambda: pytest.fail("已读回执不应复制整份聊天记录"))
        result = c.api.invoke("team.pin", dict(opts, unread=False, compact=True))
    assert result == dict(opts, unread=False)
    assert not t["unread"] and not json.loads(c.store.path.read_bytes())["jobs"][0]["unread"]
    state = c.api.invoke("team.pin", dict(opts, pinned=True))
    assert state["rooms" if room else "bots"][0]["pinned"] and state["jobs"]


def test_attention_projects_only_requested_page_but_counts_all(bot):
    c = bot.controller()
    c.current["unread"] = True
    projected = []

    class Job(dict):
        def get(self, key, default=None):
            if key == "endedAt":
                projected.append(self["id"])
            return super().get(key, default)

    def job(i, status="failed", **kwargs):
        return Job(id=str(i), targetId=c.current["id"], status=status, endedAt=i, **kwargs)

    c.data["jobs"] = [job(i) for i in range(42)] + [job(42, seen=True), job(43, "completed", unread=True)]
    page = c.api.invoke("team.attention", dict(category="issues", offset=20))
    assert page["counts"] == {"needs": 0, "issues": 42, "done": 1}
    assert page["total"] == 42 and page["next"] == 40
    requested = [str(i) for i in range(21, 1, -1)]
    assert [row["id"] for row in page["rows"]] == requested == projected
    last = c.api.invoke("team.attention", dict(category="issues", offset=page["next"]))
    assert [row["id"] for row in last["rows"]] == ["1", "0"] and last["next"] is None


def test_new_bot_can_accept_review_before_reopening_and_edit_saves_once(bot):
    c = bot.controller()
    item = c.api.invoke("team.bot.save", dict(name="编辑", compact=True))["bot"]
    c.data["proposals"].append(
        dict(id="p", botId=item["id"], name="校对", kind="skill", description="", content="检查")
    )
    c.api.invoke("team.learning", dict(action="answer", id="p", approve=True))
    assert item["capabilities"] == ["校对"] and not c.data["proposals"]
    changes = []
    c.changed.connect(lambda: changes.append(item["name"]))
    c.api.invoke("team.bot.save", dict(id=item["id"], name="编辑二", compact=True, hidden=True))
    assert changes == ["编辑二"] and not item["hidden"]
    assert item["capabilities"] == ["校对"]


def test_load_reuses_persisted_message_ids(bot, monkeypatch):
    c = bot.controller()
    c.current["chat"] = [dict(id="existing", text="保留"), dict(text="旧版")]
    calls = []
    monkeypatch.setattr(bot.store, "uid", lambda: calls.append(1) or "new")
    bot.store.normalize(c.data)
    assert [entry["id"] for entry in c.current["chat"]] == ["existing", "new"]
    assert len(calls) == 1


def test_model_history_ignores_tool_presentations_and_detaches_files(bot, monkeypatch):
    c = bot.controller()
    member = c.current
    file = dict(name="资料.txt", path="local", mimeType="text/plain")
    ref = dict(name="项目", text="引用材料")
    member["chat"] = [
        bot.store.line("User", "之前", attachments=[file], references=[ref]),
        bot.store.line("Bot", "答复", botId=member["id"], toolEvents=[dict(name="read", status="completed")]),
        bot.store.line("Bot", "侧问", aside=True),
    ]
    expected = bot.turn.messages_for(member["chat"], member, "说明", {})
    monkeypatch.setattr(c, "launch", lambda turn: True)
    assert c.start(member, "继续")
    turn = c.active[member["id"]]
    file["name"] = ref["text"] = "界面后来修改的内容"
    assert bot.turn.messages_for(turn.history, member, "说明", {}) == expected + [dict(role="user", content="继续")]
    assert "toolEvents" not in turn.history[1]
    assert turn.history[0]["attachments"][0]["path"] == "local"


def test_group_validates_members_once_and_keeps_caller_order(bot, monkeypatch):
    c = bot.controller()
    reads = []

    class Member(dict):
        def __getitem__(self, key):
            if key == "id":
                reads.append(key)
            return super().__getitem__(key)

    members = [Member(bot.store.new_bot(str(i)), id=str(i)) for i in range(32)]
    c.data["bots"].extend(members)
    request = [str(i) for i in reversed(range(32))] + ["missing", "7"]
    monkeypatch.setattr(c.api, "_save_locked", lambda: None)
    room = c.api.invoke("team.room.save", dict(members=request, compact=True))["room"]
    assert c.members(room) == members[::-1]
    assert room["adminId"] == "31"
    assert len(reads) <= 3 * len(members)


@pytest.mark.parametrize("cut", [0, 1])
def test_skill_chunk_offsets_follow_web_utf16_and_preview_is_reusable(bot, cut):
    c = bot.controller()

    def send(**params):
        return c.api.invoke("team.skill.import", params)

    key = send(action="begin")["id"]
    data = base64.b64encode("内容".encode()).decode()
    text = json.dumps([dict(path="🦊/SKILL.md", data=data)], ensure_ascii=False).encode("utf-16-le")
    end = text.index("🦊".encode("utf-16-le")) + (2 if cut else 4)
    for begin, part in ((0, text[:end]), (end, text[end:])):
        result = send(action="chunk", id=key, offset=begin // 2, chunk=part.decode("utf-16-le", "surrogatepass"))
        assert result["received"] == (begin + len(part)) // 2
    preview = send(action="preview", id=key)
    assert preview["skills"][0]["name"] == "🦊"
    assert not c.api.skill_uploads[key].get("chunks")
    assert send(action="preview", id=key) == preview
    with pytest.raises(ValueError):
        send(action="chunk", id=key, offset=len(text) // 2, chunk="more")
    assert send(action="commit", id=key) == {"imported": [{"name": "🦊"}]}
    assert c.data["capabilities"][-1]["content"] == "内容" and key not in c.api.skill_uploads


def test_skill_preview_counts_non_markdown_assets_and_cleans_temp_data_on_exit(bot):
    c = bot.controller()
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("demo/assets/blob.bin", b"binary")
        archive.writestr("demo/SKILL.md", "说明")
        archive.writestr("other/abc.txt", "其他")
    key = c.api.invoke("team.skill.import", dict(action="begin", format="zip"))["id"]
    chunk = base64.b64encode(payload.getvalue()).decode()
    c.api.invoke("team.skill.import", dict(action="chunk", id=key, chunk=chunk))
    result = c.api.invoke("team.skill.import", dict(action="preview", id=key))
    assert result["skills"] == [dict(name="demo", description="", files=2, characters=2)]
    c.api.invoke("team.template", dict(action="preview", text='{"bots":[{"name":"协作者"}]}'))
    c.shutdown()
    assert not c.api.skill_uploads and not c.api.template_cache
