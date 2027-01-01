"""工具通道、流式正文、仅文字收尾和历史兼容。所有文件和模型都在测试进程内。"""

import json
from threading import Event

import pytest

from plugins.model_backend.contracts.stream_sink import StreamEvent
from tests.plugins.test_bot_activity import send
from tests.plugins.test_system_bot import bot  # noqa: F401

PACKET = (
    '<｜DSML｜ calls>\n<｜DSML｜ invoke name="bash">\n'
    '<｜DSML｜ parameter name="command" string="true">PRIVATE_ARGUMENT</｜DSML｜ parameter>\n'
    "</｜DSML｜ invoke>\n</｜DSML｜ calls>"
)


@pytest.mark.parametrize("bars", ["｜", "｜｜", "|", "||", " | "])
def test_protocol_split_at_every_boundary(bot, bars):
    guard = bot.tool_reply.TextGuard
    body = "小于号 <，普通 XML <ok>，原文如下。\n"
    packet = PACKET.replace("｜", bars)
    for i in range(len(packet) + 1):
        output = guard()
        shown = output.feed(body + packet[:i]) + output.feed(packet[i:]) + output.finish()
        assert shown == body and output.blocked
    output = guard()
    assert "".join(output.feed(s) for s in body + packet) + output.finish() == body
    for sample in ("a < b > c", "<p>例子</p>", "3 < 4", "表格 | 标题", "<|not-dsml|>", "最后是 <"):
        output = guard()
        assert "".join(output.feed(s) for s in sample) + output.finish() == sample and not output.blocked


@pytest.mark.parametrize("planner", [True, False])
def test_tenth_round_repairs_text_once_without_replaying_tools(bot, qtbot, monkeypatch, tmp_path, planner):
    c = bot.controller()
    b = c.primary
    b.update(files=True, hostTools=[], workDir=str(tmp_path), agentMode="planner" if planner else "agent")
    for number in range(10):
        (tmp_path / f"{number}.txt").write_bytes(f"row-{number}".encode())
    requests = []
    release = Event()
    waiting = Event()

    def stream(cfg, messages, tools, *args):
        i = len(requests)
        requests.append(bool(tools))
        if i < 10:
            yield StreamEvent(
                "tool_call_done", tool_call_id=str(i), name="read_file", arguments=json.dumps(dict(path=f"{i}.txt"))
            )
        elif i == 10:
            assert (
                not tools and "本轮工具：" not in messages[0]["content"] and "assignments" not in messages[0]["content"]
            )
            assert len([r for r in messages if r["role"] == "tool"]) == 10
            for ch in "已核对。\n" + PACKET:
                yield StreamEvent("content_delta", text=ch)
            waiting.set()
            assert release.wait(5)
        else:
            assert i == 11 and not tools
            evidence = json.dumps(messages, ensure_ascii=False)
            assert all(f"row-{n}" in evidence for n in range(10))
            assert "逐个核对" in evidence and "PRIVATE_ARGUMENT" not in evidence and "DSML" not in evidence
            assert all("tool_calls" not in m and m["role"] != "tool" for m in messages)
            yield StreamEvent("content_delta", text="已经核对 10 个文件。")
        yield StreamEvent("usage", usage={"total_tokens": 11})

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        send(c, "逐个核对这批文件")
        qtbot.waitUntil(lambda: bool(c.pending.get(b["id"])))
        c.answer(b["id"], c.pending[b["id"]][0], "read-task")
        qtbot.waitUntil(waiting.is_set)
        qtbot.waitUntil(lambda: "已核对" in b["chat"][-1]["text"])
        assert b["chat"][-1]["text"] == "已核对。\n"
        assert "DSML" not in c.api.web_state("team.state")
    finally:
        release.set()
    qtbot.waitUntil(lambda: not c.active)
    job = c.data["jobs"][-1]
    assert job["status"] == "completed" and job["toolCalls"] == 10
    assert requests == [True] * 10 + [False] * 2
    assert b["chat"][-1]["text"] == "已经核对 10 个文件。"
    assert b["chat"][-1]["tools"] == ["read_file"] * 10
    assert sum(r["usage"]["tokens"] for r in c.data["completions"]) == 12 * 11
    assert "DSML" not in c.store.path.read_text() and "PRIVATE_ARGUMENT" not in c.store.path.read_text()


@pytest.mark.parametrize("bad", ["again", "native", "empty", "error"])
def test_failed_fallback_is_bounded_and_not_a_success(bot, qtbot, monkeypatch, bad):
    c = bot.controller()
    c.primary.update(hostTools=[], questions=True)
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append(bool(tools))
        if len(calls) == 1 or bad == "again":
            yield StreamEvent("content_delta", text=PACKET)
        elif bad == "native":
            yield StreamEvent(
                "tool_call_done", tool_call_id="fake", name="ask_user", arguments=json.dumps({"question": "ignore"})
            )
        elif bad == "error":
            raise OSError("offline")
        else:
            yield StreamEvent("content_delta", text=" ")

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "帮忙处理")
    qtbot.waitUntil(lambda: not c.active)
    assert calls == [True, False] and not c.pending
    job = c.data["jobs"][-1]
    assert job["status"] == "error" and not job["toolCalls"]
    assert c.primary["chat"][-1]["recoveryId"] == job["id"]
    assert "DSML" not in c.store.path.read_text() and not c.data["questions"]


def test_regular_calls_stay_separate_and_planner_does_not_dispatch_text(bot, qtbot, monkeypatch):
    c = bot.controller()
    c.primary.update(hostTools=[], questions=True)
    requests = []

    def stream(cfg, messages, tools, *args):
        requests.append(bool(tools))
        if len(requests) == 1:
            yield StreamEvent("content_delta", text="我先确认。\n" + PACKET)
            yield StreamEvent(
                "tool_call_done", tool_call_id="a", name="ask_user", arguments=json.dumps({"question": "几件？"})
            )
        elif len(requests) == 2:
            assert "PRIVATE_ARGUMENT" not in str(messages) and "3 件" in str(messages)
            for ch in json.dumps(dict(reply=PACKET, assignments=[])):
                yield StreamEvent("content_delta", text=ch)
        else:
            assert not tools
            yield StreamEvent(
                "content_delta",
                text=json.dumps(dict(reply="共有 3 件。", assignments=[dict(botId="x", task="不能分派")])),
            )

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "核对件数")
    qtbot.waitUntil(lambda: bool(c.pending.get(c.primary["id"])))
    request = c.pending[c.primary["id"]][0]
    assert request["name"] == "ask_user"
    c.answer(c.primary["id"], request, "3 件")
    qtbot.waitUntil(lambda: not c.active)
    job = c.data["jobs"][-1]
    assert job["status"] == "completed" and job["toolCalls"] == 1 and requests == [True, True, False]
    assert c.primary["chat"][-1]["text"] == "共有 3 件。"
    assert not c.primary["chat"][-1].get("assignments") and "DSML" not in c.store.path.read_text()


def test_old_tool_protocol_hidden_on_load_without_rewriting_original(bot, tmp_path):
    c = bot.controller()
    rows = c.primary["chat"]
    human = bot.store.line("User", "核对文件")
    entry = bot.store.line(
        "Chief",
        "前面的结论。\n" + PACKET,
        botId=c.primary["id"],
        runId="run",
        toolStop="已完成 10 轮工具请求",
        toolEvents=[dict(name="read", status="completed")],
    )
    rows.extend([human, entry])
    c.data["jobs"].append(
        dict(id="run", status="completed", targetId=c.primary["id"], userId=human["id"], activityId="run")
    )
    assert c.save()
    c.shutdown()
    restored = bot.Controller(tmp_path / "plugin_data")
    try:
        note = restored.primary["chat"][-1]
        assert "前面的结论" in note["text"] and "没有执行" in note["text"]
        assert restored.data["jobs"][-1]["needsInput"] and note["toolEvents"] == entry["toolEvents"]
        assert "DSML" not in restored.api.web_state("team.state")
        assert not restored.api.invoke("team.history.search", {"query": "PRIVATE_ARGUMENT"})["results"]
        assert "DSML" not in str(bot.turn.messages_for(restored.primary["chat"], restored.primary, "bot", {}))
        assert restored.save()
        assert json.loads(restored.store.path.read_bytes())["bots"][0]["chat"][-1]["text"] == entry["text"]
        note["text"] = "后来的编辑"
        assert restored.save()
        assert json.loads(restored.store.path.read_bytes())["bots"][0]["chat"][-1]["text"] == "后来的编辑"
    finally:
        restored.shutdown()
        restored.deleteLater()


def test_cancel_after_protocol_stops_the_summary_and_no_more_requests(bot, qtbot, monkeypatch):
    c = bot.controller()
    c.primary.update(hostTools=[], questions=True)
    reached = Event()
    cancelled = Event()
    calls = []

    def stream(cfg, messages, tools, session, token):
        calls.append(bool(tools))
        if len(calls) == 1:
            yield StreamEvent("content_delta", text=PACKET)
            return
        reached.set()
        try:
            assert token.stopped.wait(5)
            token.check()
        finally:
            cancelled.set()

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "核对资料")
    qtbot.waitUntil(reached.is_set)
    c.stop(c.primary["id"])
    qtbot.waitUntil(cancelled.is_set)
    assert c.data["jobs"][-1]["status"] == "stopped" and not c.active
    assert calls == [True, False] and "DSML" not in c.store.path.read_text()


def test_explicit_protocol_example_is_text_and_never_invoked(bot, qtbot, monkeypatch):
    c = bot.controller()
    c.primary.update(hostTools=[], questions=True)
    calls = []

    def stream(*args):
        calls.append(1)
        yield StreamEvent("content_delta", text="示例\n" + PACKET)

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "解释 DSML 语法，给一个示例。仅对话。")
    qtbot.waitUntil(lambda: not c.active)
    assert calls == [1] and c.primary["chat"][-1]["text"] == "示例\n" + PACKET
    assert c.data["jobs"][-1]["toolCalls"] == 0


def test_acknowledged_issue_stays_closed_after_restart(bot, tmp_path):
    c = bot.controller()
    b = c.primary
    entry = bot.store.line("Chief", PACKET, botId=b["id"], runId="run", toolStop="仅对话")
    human = bot.store.line("User", PACKET)
    b["chat"].extend([human, entry])
    c.data["jobs"].append(dict(id="run", status="completed", targetId=b["id"], userId=human["id"], activityId="run"))
    assert c.save()
    c.shutdown()
    first = bot.Controller(tmp_path / "plugin_data")
    try:
        assert first.primary["chat"][0]["text"] == PACKET
        assert first.data["jobs"][-1]["needsInput"]
        assert first.api.invoke("team.activity.resolve", {"jobId": "run"})
        backup = json.loads(first.api.backup({"action": "export"}))
        assert backup["team"]["bots"][0]["chat"][-1]["text"] == PACKET
    finally:
        first.shutdown()
        first.deleteLater()
    second = bot.Controller(tmp_path / "plugin_data")
    try:
        assert not second.data["jobs"][-1]["needsInput"]
        assert "DSML" not in second.primary["chat"][-1]["text"]
    finally:
        second.shutdown()
        second.deleteLater()


def test_internal_tool_preamble_never_appears_even_before_question(bot, qtbot, monkeypatch):
    c = bot.controller()
    c.primary.update(hostTools=[], questions=True)
    ready = Event()
    release = Event()
    notes = "用户说「前两个」，我需要先决定问什么。"
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append(True)
        if len(calls) == 1:
            for char in notes:
                yield StreamEvent("content_delta", text=char)
            ready.set()
            assert release.wait(5)
            yield StreamEvent(
                "tool_call_done",
                tool_call_id="q",
                name="ask_user",
                arguments=json.dumps({"question": "特制笔要带吗？"}),
            )
        else:
            assert notes not in str(messages)
            yield StreamEvent("content_delta", text="用户说的原句是「前两个」。")

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        send(c, "请核对选材")
        qtbot.waitUntil(ready.is_set)
        c.drain()
        assert c.primary["chat"][-1]["text"] == ""
        assert "用户说" not in c.api.web_state("team.state")
    finally:
        release.set()
    qtbot.waitUntil(lambda: bool(c.pending.get(c.primary["id"])))
    assert not c.primary["chat"][-1].get("updates")
    card = c.data["questions"][-1]
    c.api.invoke("team.question.answer", dict(id=card["id"], text="不用带"))
    qtbot.waitUntil(lambda: not c.active)
    assert c.primary["chat"][-1]["text"] == "用户说的原句是「前两个」。"
    assert card["answer"] == "不用带" and notes not in c.store.path.read_text()


def test_old_preamble_is_filtered_from_the_view_but_kept_in_the_store(bot):
    note = "用户说要第一二挡。我不能猜，先问一下。"
    updates = [dict(text="我先核对一下。"), dict(text=note)]
    row = dict(who="Chief", botId="test", text="", updates=updates.copy(), toolEvents=[dict(name="ask_user")])
    data = dict(bots=[dict(chat=[row])], rooms=[], archives=[], jobs=[])
    saved = bot.tool_reply.SavedReplies(data)
    assert row["updates"] == updates[:1]
    assert saved.snapshot(data)["bots"][0]["chat"][0]["updates"] == updates
    assert row["updates"] == updates[:1]


def _seed_failed_turns(bot, c):
    chief = c.primary
    notice = bot.tool_reply.NOTICE
    for i, (q, a) in enumerate(
        [
            ("原来具体目标", "主入口名叫栀子花。"),
            ("失败的旧操作", "开头进度\n" + PACKET),
            ("失败的第二个操作", PACKET),
            ("上一轮也没做成", notice),
            ("选哪一个", "请在甲、乙里选。"),
        ]
    ):
        props = dict(runId=f"case{i}", activityId="case0")
        human = bot.store.line("User", q, **props)
        row = bot.store.line("Chief", a, botId=chief["id"], **props)
        if i in (1, 2):
            row.update(toolStop="已完成 10 轮工具请求", toolEvents=[dict(name="read", status="completed")])
        chief["chat"].extend([human, row])
        c.data["jobs"].append(
            dict(
                id=props["runId"],
                targetId=chief["id"],
                botId=chief["id"],
                userId=human["id"],
                at=human["at"],
                status="completed",
                activityId="case0",
                activityTitle="原来目标",
                task=q,
                topicSource="automatic",
                toolCalls=int(i in (1, 2)),
            )
        )
    assert c.save()


def test_notices_do_not_turn_into_conversation_or_displace_real_choices(bot, qtbot, tmp_path, monkeypatch):
    c = bot.controller()
    _seed_failed_turns(bot, c)
    original = json.loads(c.store.path.read_bytes())["bots"][0]["chat"]
    c.shutdown()
    restored = bot.Controller(tmp_path / "plugin_data")
    calls = []

    def stream(cfg, messages, *rest):
        calls.append([m["content"] for m in messages[1:]])
        yield StreamEvent("content_delta", text="已选甲。")

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        job = restored.data["jobs"][3]
        assert job["needsInput"] and job["attention"]
        chief = restored.primary
        act = bot.api.activity
        aside = act.aside_history(chief, restored.data["jobs"], "选甲", "case0", {})
        scoped = act.history(chief, job, restored.data["jobs"])
        for src in (aside, scoped, chief["chat"]):
            projected = bot.turn.messages_for(src, chief, "system", {})
            assert [r["content"] for r in projected[1:]] == [
                "原来具体目标",
                "主入口名叫栀子花。",
                "选哪一个",
                "请在甲、乙里选。",
            ]
        send(restored, "选甲")
        qtbot.waitUntil(lambda: not restored.active)
        assert calls == [["原来具体目标", "主入口名叫栀子花。", "选哪一个", "请在甲、乙里选。", "选甲"]]
        assert restored.save()
        stored = json.loads(restored.store.path.read_bytes())["bots"][0]["chat"]
        assert stored[: len(original)] == original
    finally:
        restored.shutdown()
        restored.deleteLater()


@pytest.mark.parametrize("structured", [True, False])
def test_unexecuted_notice_retries_once_with_real_tools_and_never_flashes(
    bot, qtbot, monkeypatch, tmp_path, structured
):
    c = bot.controller()
    chief = c.primary
    chief.update(files=True, workDir=str(tmp_path), hostTools=[], questions=False)
    (tmp_path / "entry.txt").write_bytes(b"app -> engine")
    calls = []
    held = Event()
    release = Event()
    notice = bot.tool_reply.NOTICE

    def stream(cfg, messages, tools, *args):
        calls.append([t["function"]["name"] for t in tools])
        assert notice not in str(messages)
        if len(calls) == 1:
            raw = json.dumps(dict(reply=notice, assignments=[])) if structured else notice
            for ch in raw:
                yield StreamEvent("content_delta", text=ch)
            held.set()
            assert release.wait(5)
        elif len(calls) == 2:
            assert "read_file" in calls[-1]
            yield StreamEvent(
                "tool_call_done",
                tool_call_id="read-once",
                name="read_file",
                arguments=json.dumps(dict(path="entry.txt")),
            )
        else:
            assert len(calls) == 3
            assert "app -> engine" in str(messages)
            yield StreamEvent("content_delta", text="入口是 app，核心是 engine。")
        yield StreamEvent("usage", usage=dict(total_tokens=5))

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        send(c, "整理当前软件架构")
        qtbot.waitUntil(held.is_set)
        c.drain()
        assert notice not in c.api.web_state("team.state")
    finally:
        release.set()
    qtbot.waitUntil(lambda: bool(c.pending.get(chief["id"])) or not c.active)
    assert c.pending.get(chief["id"])
    c.answer(chief["id"], c.pending[chief["id"]][0], "read-task")
    qtbot.waitUntil(lambda: not c.active)
    assert len(calls) == 3
    assert chief["chat"][-1]["text"] == "入口是 app，核心是 engine。"
    assert c.data["jobs"][-1]["toolCalls"] == 1 and c.data["jobs"][-1]["status"] == "completed"
    assert sum(r["usage"]["tokens"] for r in c.data["completions"]) == 15


def test_repeated_notice_becomes_retryable_error_not_success(bot, qtbot, monkeypatch):
    c = bot.controller()
    calls = []

    def stream(*args):
        calls.append(1)
        yield StreamEvent("content_delta", text=bot.tool_reply.NOTICE)

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "帮我核实当前软件的启动入口")
    qtbot.waitUntil(lambda: not c.active)
    job = c.data["jobs"][-1]
    assert len(calls) == 2 and job["status"] == "error" and not job["toolCalls"]
    assert c.primary["chat"][-1]["recoveryId"] == job["id"]
    assert bot.tool_reply.NOTICE not in c.store.path.read_text()


def test_echo_after_a_real_tool_never_reexecutes_it(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    c.primary.update(files=True, workDir=str(tmp_path), hostTools=[], questions=False)
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append(bool(tools))
        if len(calls) == 1:
            yield StreamEvent("tool_call_done", tool_call_id="only", name="list_files", arguments='{"path":"."}')
        elif len(calls) == 2:
            yield StreamEvent("content_delta", text=bot.tool_reply.NOTICE)
        else:
            assert "main.py" in str(messages) and not tools
            yield StreamEvent("content_delta", text="找到 main.py")

    (tmp_path / "main.py").touch()
    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "列出工作目录里的入口文件")
    qtbot.waitUntil(lambda: bool(c.pending.get(c.primary["id"])))
    c.answer(c.primary["id"], c.pending[c.primary["id"]][0], "read-task")
    qtbot.waitUntil(lambda: not c.active)
    assert calls == [True, True, False]
    assert c.data["jobs"][-1]["toolCalls"] == 1
    assert c.primary["chat"][-1]["text"] == "找到 main.py"


@pytest.mark.parametrize("fenced", [False, True])
def test_followup_with_duplicate_plan_shows_one_reply_and_no_extra_actions(bot, qtbot, monkeypatch, fenced):
    c = bot.controller()
    peer = bot.store.new_bot("test 副本")
    c.data["bots"].append(peer)
    answer = "刚才 **test 副本** 回你的一句是：\n\n> “简短”地回答。🦊"
    packet = dict(
        reply=answer,
        newActivity=True,
        title="内部标题",
        needsInput=True,
        assignments=[dict(botId=peer["id"], task="不要分派", dependsOn=[])],
    )
    tail = json.dumps(packet, ensure_ascii=fenced, indent=2 if fenced else None)
    if fenced:
        tail = f"```json\n{tail}\n```"
    mixed = answer + "\n\n" + tail
    held, release = Event(), Event()
    requests = []

    def stream(cfg, messages, *rest):
        requests.append(messages)
        assert cfg["模型名称"] == c.primary["name"]
        if len(requests) == 1:
            for ch in mixed:
                yield StreamEvent("content_delta", text=ch)
            held.set()
            assert release.wait(5)
        else:
            yield StreamEvent("content_delta", text="好的。")

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        send(c, "刚才它说了什么？")
        qtbot.waitUntil(held.is_set)
        c.drain()
        partial = c.primary["chat"][-1]["text"]
        assert partial.rstrip() == answer
    finally:
        release.set()
    qtbot.waitUntil(lambda: not c.active)
    assert c.primary["chat"][-1]["text"] == answer
    assert len(requests) == 1 and not c.data["jobs"][-1].get("needsInput")
    assert "内部标题" not in c.store.path.read_text()
    send(c, "好")
    qtbot.waitUntil(lambda: not c.active)
    assert [r["content"] for r in requests[1] if r["role"] == "assistant"] == [answer]


def test_saved_mixed_reply_keeps_user_examples_and_backup(bot):
    clean = "原来的回复。"
    packet = json.dumps(dict(reply=clean, newActivity=False, title="", needsInput=False, assignments=[]))
    mixed = clean + "\n" + packet
    normal = [
        "请解释 " + packet,
        clean + '\n{"reply":"原来的回复。","code":200}',
        '答：{"reply":"a"} 是一个 JSON 对象。',
    ]
    rows = [bot.store.line("Chief", t, botId="chief", kind="plan") for t in (mixed, *normal)]
    rows.append(bot.store.line("User", mixed))
    data = dict(bots=[dict(chat=rows)], jobs=[], rooms=[], archives=[])
    saved = bot.tool_reply.SavedReplies(data)
    assert [r["text"] for r in rows] == [clean, *normal, mixed]
    assert saved.snapshot(data)["bots"][0]["chat"][0]["text"] == mixed
    assert rows[0]["text"] == clean


def test_followup_plan_header_split_at_every_boundary(bot):
    bot.controller()
    text = "刚才说的是“🦊”，路径是 `path/file`。"
    packet = json.dumps(dict(reply=text, newActivity=False, assignments=[]), ensure_ascii=False)
    for tail in (packet, f"```json\n{packet}\n```"):
        raw = text + "\n\n" + tail
        for split in range(len(raw) + 1):
            stream = bot.turn._PlanReply()
            visible = stream.prose(raw[:split]) + stream.prose(raw[split:])
            assert visible.rstrip() == text
        assert bot.tool_reply.without_duplicate_plan(raw) == text
    example = '返回对象 {status: ok}，正文是 `reply` 字段。\n```json\n{"count": 1}\n```\n完毕。'
    stream = bot.turn._PlanReply()
    assert "".join(stream.prose(ch) for ch in example) == example
