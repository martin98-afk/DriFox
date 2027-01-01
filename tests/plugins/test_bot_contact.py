"""主对话内的成员传话，复用实际分工、回执和断点恢复。"""

import json

import pytest

from plugins.model_backend.contracts.stream_sink import StreamEvent
from tests.plugins.test_bot_activity import send
from tests.plugins.test_system_bot import bot  # noqa: F401


def _team(bot):
    c = bot.controller()
    for name in ("test", "leader", "test 副本", "私人"):
        member = bot.store.new_bot(name)
        member.update(private=name == "私人", files=True, hostTools=["bash", "read"])
        c.data["bots"].append(member)
    return c


def _clarification(bot, c, text="和其他智能体打招呼"):
    chief = c.primary
    job, user = bot.activity.submission(chief, [], text, [], [], "", False, "")
    job.update(status="completed", needsInput=True)
    c.data["jobs"].append(job)
    chief["chat"].extend(
        [
            user,
            bot.store.line(
                chief["name"],
                "给 test、leader、test 副本 中的哪位发？确认一下对象和方式，我就发。",
                botId=chief["id"],
                runId=job["id"],
                activityId=job["activityId"],
            ),
        ]
    )
    return job


@pytest.mark.parametrize("confirm", [False, True])
def test_greet_each_actual_member_and_retain_receipts(bot, monkeypatch, qtbot, confirm):
    c = _team(bot)
    chief = c.primary
    chief["executionMode"] = "serial"  # 即便顺序投递，每一位也只能看到给自己的消息。
    requests = []

    def stream(cfg, messages, tools, *args):
        name = cfg["模型名称"]
        requests.append((name, messages, bool(tools)))
        yield StreamEvent("content_delta", text=f"{name} 收到问候了！")

    monkeypatch.setattr(bot.model, "stream", stream)
    prior = _clarification(bot, c) if confirm else None
    content = "全部" if confirm else "和其他智能体打招呼"
    send(c, content, clientMessageId="unique")
    send(c, content, clientMessageId="unique")
    qtbot.waitUntil(lambda: not c.active)
    assert [r[0] for r in requests] == ["test", "leader", "test 副本"]
    for _, messages, tools in requests:
        assert not tools and len(messages) == 2 and "你好" in messages[-1]["content"]
        assert not any(word in str(messages) for word in ("收到问候了", "哪位", "私人", "全部"))
    job = c.data["jobs"][-1]
    if prior:
        assert job["activityId"] == prior["activityId"]
    assert job["status"] == "completed" and not job["toolCalls"]
    assert set(job["directResults"]) == {m["id"] for m in c.data["bots"][1:4]}
    rows = [r for r in chief["chat"] if r.get("runId") == job["id"]]
    assert [r["text"] for r in rows if r.get("delegated")] == [r[0] + " 收到问候了！" for r in requests]
    assert rows[-1]["botId"] == chief["id"] and all(r[0] + " 收到问候了！" in rows[-1]["text"] for r in requests)
    assert json.loads(c.store.path.read_bytes())["jobs"][-1]["directResults"] == job["directResults"]
    send(c, "刚才他们说了什么？")
    qtbot.waitUntil(lambda: not c.active)
    assert len(requests) == 4 and requests[-1][0] == chief["name"]
    assert any(r["content"] == rows[-1]["text"] and r["role"] == "assistant" for r in requests[-1][1])


def test_send_only_addressed_members_and_resume_only_missing_reply(bot, monkeypatch, qtbot):
    c = _team(bot)
    seen = []
    failed = True

    def stream(cfg, messages, tools, *args):
        name = cfg["模型名称"]
        seen.append((name, messages[-1]["content"], bool(tools)))
        if name == "leader" and failed:
            raise ValueError("测试服务暂时离线")
        yield StreamEvent("content_delta", text=name + " 明白了")

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "请给 test 副本、leader 发消息：明天 9:20 可以开会吗？")
    qtbot.waitUntil(lambda: not c.active)
    job = c.data["jobs"][-1]
    assert sorted(seen) == [(name, "明天 9:20 可以开会吗？", False) for name in ("leader", "test 副本")]
    assert job["status"] == "error" and len(job["directResults"]) == 1
    assert "test 副本 明白了" in c.primary["chat"][-2]["text"] and "leader 明白了" not in str(c.primary["chat"])
    assert "leader" in c.primary["chat"][-1]["text"]
    failed = False
    c.api.invoke("team.recovery", dict(action="continue", jobId=job["id"], confirm=True))
    qtbot.waitUntil(lambda: not c.active)
    assert len(seen) == 3 and seen[-1] == ("leader", "明天 9:20 可以开会吗？", False)
    assert c.data["jobs"][-1]["status"] == "completed"
    assert all(name + " 明白了" in c.primary["chat"][-1]["text"] for name in ("test 副本", "leader"))


@pytest.mark.parametrize(
    "text",
    [
        "全部",
        "不要和其他智能体打招呼",
        "给我写一段和其他智能体打招呼的文案",
        "给所有客户发消息：你好",
        "怎么给 test 发消息？",
        "给 test、陌生人发消息：你们好",
        "给私人发消息：你好",
    ],
)
def test_never_infer_authority_from_unrelated_or_ambiguous_text(bot, qtbot, monkeypatch, text):
    c = _team(bot)
    _clarification(bot, c, "整理现有助手的配置")
    requests = []

    def stream(cfg, *args):
        requests.append(cfg["模型名称"])
        yield StreamEvent("content_delta", text="只在这里回复。")

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, text)
    qtbot.waitUntil(lambda: not c.active)
    assert requests == [c.primary["name"]]


def test_empty_team_does_not_invent_contacts(bot, monkeypatch, qtbot):
    c = bot.controller()
    calls = []

    def stream(cfg, *args):
        calls.append(cfg["模型名称"])
        yield StreamEvent("content_delta", text="已收到回复。")

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "请跟其他智能体打个招呼")
    qtbot.waitUntil(lambda: not c.active)
    assert not calls and "没有可联系" in c.primary["chat"][-1]["text"]
    assert not c.data["jobs"][-1].get("autoTeam")


def test_followup_to_member_receipt_or_independent_code_task(bot, qtbot, monkeypatch):
    c = _team(bot)
    captured = []

    def stream(cfg, messages, tools, *_):
        if cfg["模型名称"] == "Chief":
            captured.append(messages)
            yield StreamEvent(
                "content_delta",
                text="# DriFox 当前架构梳理\n\nDriFox 是一个桌面 AI 智能体工作台，入口在 main.py，业务通过插件注册。",
            )
        else:
            yield StreamEvent("content_delta", text="你好，已经收到你的问候。")

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "和其他智能体打招呼")
    qtbot.waitUntil(lambda: not c.active)
    first = c.data["jobs"][-1]
    assert "noTools" not in c.primary["chat"][0]
    for query in ("整理他们的回复", "刚才他们说了什么？", "请给我分析一下 leader 的回答"):
        assert bot.api.activity.related(c.data["jobs"], query, rows=c.primary["chat"]) == first
    second = send(c, "整理我当前软件的架构")
    qtbot.waitUntil(lambda: not c.active)
    assert first["activityId"] != second["activityId"] == c.data["jobs"][-1]["activityId"]
    assert len(captured) == 1 and "收到 3 位成员" in str(captured[0])
    assert c.data["jobs"][-1]["activityTitle"] == "整理我当前软件的架构"


def test_repeated_chinese_word_only_in_report_cannot_join_unrelated_work(bot):
    act = bot.api.activity
    job = dict(
        id="new",
        activityId="old",
        targetId="chief",
        task="整理我当前软件的架构",
        topicSource="automatic",
        activityTitle="和其他智能体打招呼",
    )
    rows = [dict(activityId="old", who="User", text="和其他智能体打招呼"), dict(who="User", text=job["task"])]
    summary = "DriFox 当前架构梳理。DriFox 是桌面 AI 智能体工作台，入口在 main.py，业务通过插件注册。"
    assert act.independent_result(job, rows, summary)
    assert not act.independent_result(dict(job, task="整理他们的回复和架构建议"), rows, summary)


def test_planner_can_request_member_replies_without_files_or_other_messages(bot, qtbot, monkeypatch):
    c = _team(bot)
    chief = c.primary
    sentinel = "之前的上下文不应转交"
    prompt = "麻烦挨个问一下另外几位小伙伴，现在都在线吗？让他们每人回我一句。"
    _clarification(bot, c, sentinel)
    calls = []

    def stream(cfg, messages, tools, *_):
        name = cfg["模型名称"]
        available = {s["function"]["name"]: s["function"] for s in tools}
        calls.append((name, messages, list(available)))
        if name == chief["name"]:
            schema = available["ask_members"]
            roster = schema["parameters"]["properties"]["members"]["items"]["enum"]
            assert set(roster) == {"test", "leader", "test 副本"}
            assert sentinel in str(messages)
            yield StreamEvent(
                "tool_call_done",
                tool_call_id="route",
                name="ask_members",
                arguments=json.dumps(dict(members=["leader", "test", "test 副本", "test"])),
            )
        else:
            assert len(messages) == 2 and messages[-1]["content"] == prompt and not tools
            assert sentinel not in str(messages)
            yield StreamEvent("content_delta", text="我在线。")

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, prompt)
    qtbot.waitUntil(lambda: not c.active)
    assert sorted(n for n, _, _ in calls) == sorted(["test", "leader", "test 副本", chief["name"]])
    j = c.data["jobs"][-1]
    assert j["status"] == "completed" and not j["toolCalls"] and len(j["directResults"]) == 3
    assert j["activityId"] == j["id"] and chief["chat"][-1]["text"].count("我在线。") == 3
    assert all(r.get("kind") != "plan" for r in chief["chat"] if r.get("runId") == j["id"])
    assert not c.data["rooms"]


@pytest.mark.parametrize("bad", ["private", "mixed", "empty", "extra"])
def test_member_selection_is_atomic_and_cannot_supply_a_new_message(bot, qtbot, monkeypatch, bad):
    c = _team(bot)
    calls = []

    def stream(cfg, messages, tools, *_):
        calls.append(cfg["模型名称"])
        assert "ask_members" in [s["function"]["name"] for s in tools]
        names = {"private": ["test", "私人"], "empty": []}.get(bad, ["test"])
        args = dict(members=names)
        if bad == "extra":
            args["message"] = "来自别处的原文"
        yield StreamEvent("tool_call_done", tool_call_id="member", name="ask_members", arguments=json.dumps(args))
        if bad == "mixed":
            yield StreamEvent("tool_call_done", tool_call_id="files", name="list", arguments='{"path":"."}')

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "问问其他成员，各自能做什么？")
    qtbot.waitUntil(lambda: not c.active)
    j = c.data["jobs"][-1]
    assert calls == [c.primary["name"]] and not j.get("directIds") and j["status"] == "error"
    assert j["toolCalls"] == 0 and "成员" in j["error"]


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("让 test 副本说说自己擅长什么。", ["test 副本"]),
        ("单独问 leader 在不在", ["leader"]),
        ("问问这些队友分别有什么建议", ["test", "leader", "test 副本"]),
        ("不要联系其他成员，先给我一句问候语。", []),
        ("刚才他们说了什么？", []),
        ("怎么给 test 发消息？", []),
        ("整理我的软件架构，看看 pytest 目录。", []),
        ("给 test、陌生人发消息：早晨好", []),
        ("把这段话翻译成英文：问一下所有助手", []),
    ],
)
def test_selector_limits_the_roster_for_the_current_turn(bot, text, names):
    c = _team(bot)
    assert [b["name"] for b in bot.contact.candidates(c.members(c.primary), c.primary["id"], text)] == names
