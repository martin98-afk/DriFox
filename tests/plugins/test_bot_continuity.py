"""连续主对话、历史定位和上下文隔离。只生成本地记录，不使用真实模型或系统输入。"""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from plugins.model_backend.contracts.stream_sink import StreamEvent
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_bot_activity import send
from tests.plugins.test_system_bot import bot, evaluate, wait_web  # noqa: F401


def _exchange(c, prompt, answer, topic="", **flags) -> dict[str, Any]:
    key = c.primary["id"]
    number = len(c.data["jobs"])
    rid = f"run-{number}"
    uid = f"user-{number}"
    shared = dict(runId=rid, activityId=topic or rid)
    c.primary["chat"].extend(
        [
            dict(
                id=uid, who="User", text=prompt, at=f"2026-01-01T10:{number // 60:02}:{number % 60:02}.000Z", **shared
            ),
            dict(
                id=f"reply-{number}",
                who="Chief",
                botId=key,
                text=answer,
                at=f"2026-01-01T10:{number // 60:02}:{number % 60:02}.010Z",
                **shared,
                **flags,
            ),
        ]
    )
    job = dict(
        id=rid,
        botId=key,
        targetId=key,
        userId=uid,
        task=prompt,
        activityId=topic or rid,
        status="completed",
        activityTitle=topic or prompt,
    )
    c.data["jobs"].append(job)
    return job


def test_recall_after_restart_uses_latest_correction_and_complete_pairs(bot, tmp_path, qtbot, monkeypatch):
    first = bot.controller()
    topic = _exchange(first, "青篁茶会在竹影厅，有46个座位", "已收到")["activityId"]
    for i in range(120):
        if i == 33:
            _exchange(first, "改到流萤厅。", "青篁茶会改在流萤厅，仍有46个座位。", topic)
        elif i == 34:
            _exchange(first, "增加5个。", "现在一共51个座位。", topic)
        else:
            _exchange(first, f"第{i}项日程", f"第{i}项已经确认", topic)
    for i in range(100):
        _exchange(first, f"无关资料第{i}件", f"来自其他活动的内容{i}")
    assert first.save()
    first.shutdown()
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append((messages[1:], tools))
        yield StreamEvent("content_delta", text="流萤厅，51个座位。")

    monkeypatch.setattr(bot.model, "stream", stream)
    c = bot.Controller(tmp_path / "plugin_data")
    try:
        count = len(c.primary["chat"])
        assert send(c, "之前的青篁茶会，最后是在哪个厅？有多少个座位？不用工具。")["activityId"] == topic
        qtbot.waitUntil(lambda: not c.active)
        messages, tools = calls[-1]
        assert not tools and len(messages) < 42
        text = [m["content"] for m in messages]
        assert text[0].startswith("青篁茶会在竹影厅")
        assert "改到流萤厅。" in text and "增加5个。" in text and "现在一共51个座位。" in text
        assert text[-2] == "第119项已经确认" and "其他活动" not in str(text)
        assert [m["role"] for m in messages[:-1]] == ["user", "assistant"] * (len(messages) // 2)
        assert send(c, "那如果再加6个座位呢？不用工具。")["activityId"] == topic
        qtbot.waitUntil(lambda: not c.active)
        assert "流萤厅，51个座位。" in str(calls[-1][0])
        assert len(c.primary["chat"]) == count + 4
        assert c.start(c.primary, "蓝桥以外，之前青篁茶会在哪里？", aside=True)
        qtbot.waitUntil(lambda: not c.sides)
        assert "流萤厅" in str(calls[-1][0]) and "其他活动" not in str(calls[-1][0])
        assert len(c.primary["chat"]) == count + 4
    finally:
        c.shutdown()
        c.deleteLater()


def test_explicit_choice_deleted_data_and_unrelated_activities(bot):
    c = bot.controller()
    act = bot.api.activity
    target = c.primary
    jobs = c.data["jobs"]
    a = _exchange(c, "准备岩彩展览", "场地是晚星画廊")
    b = _exchange(c, "准备船模展览", "与清风书局协作")
    _exchange(c, "准备下周日程", "私有数据隐藏", delegated=True)
    _exchange(c, "无人值守", "夏至诗社排练")["scheduleId"] = "daily"
    _exchange(c, "已撤下", "霞光剧社排练")["status"] = "stopped"
    _exchange(c, "复核结果", "山海之声合唱团", temporary=True)
    for i in range(60):
        _exchange(c, f"小实验{i}", "已完成")

    def submit(text, requested="", refs=()):
        job, _ = act.submission(target, jobs, text, [], refs, "", False, requested)
        return job["activityId"] if job["id"] != job["activityId"] else None

    assert submit("上次晚星画廊是什么事？") == a["id"]
    assert submit("之前岩彩展览在哪里办？") == a["id"]
    assert submit("回到清风书局的合作") == b["id"]
    assert submit("晚星画廊", b["id"]) == b["id"]
    assert submit("我们第一次聊了什么？") == a["id"]
    assert submit("新任务，写一篇晚星画廊介绍") is None
    assert submit("晚星画廊", refs=[dict(id=target["id"], lineId=a["userId"], excerptOnly=True)]) is None
    for private in ("私有数据隐藏", "夏至诗社排练", "霞光剧社排练", "山海之声合唱团"):
        assert submit(private) is None
    target["chat"][:] = [r for r in target["chat"] if r.get("runId") != a["id"]]
    assert submit("晚星画廊的事情") is None


def test_followup_with_quoted_early_turn_and_latest_material(bot):
    c = bot.controller()
    topic = _exchange(c, "活动起点", "收到")["activityId"]
    chosen = ""
    for i in range(50):
        job = _exchange(c, f"第{i}项", "好", topic)
        if i in (4, 8):
            c.primary["chat"][-2]["attachments"] = [dict(name=f"{i}.txt")]
        if i == 17:
            chosen = job["userId"]
    act = bot.api.activity
    context = act.history(
        c.primary,
        dict(activityId=topic, task="用选中的原话继续"),
        c.data["jobs"],
        refs=[dict(id=c.primary["id"], lineId=chosen)],
    )
    ids = [r["id"] for r in context]
    assert chosen in ids and "user-9" in ids and "user-5" not in ids
    assert context[0]["text"] == "活动起点" and len(context) < 42


def test_stream_hides_fenced_plan_but_keeps_code(bot, monkeypatch):
    c = bot.controller()
    member = c.primary
    key = member["id"]
    monkeypatch.setattr(bot.turn, "run_scoped", lambda *a, complete, **kw: complete([{}], 1))
    fence = "\x60" * 3
    for raw, expected in [
        (
            fence + "json\n" + json.dumps(dict(reply="正在核实。", assignments=[dict(task="仅供助手")])) + "\n" + fence,
            "正在核实。",
        ),
        (fence + "python\nx = 3\n" + fence, fence + "python\nx = 3\n" + fence),
    ]:
        turn = bot.turn.Turn(
            c.store.home, member, [], [member], {key: {"模型名称": "测试"}}, dict(noTools=True, activityId="a", id="b")
        )
        monkeypatch.setattr(bot.model, "stream", lambda *a: (StreamEvent("content_delta", text=ch) for ch in raw))
        runtime = SimpleNamespace(terminal_mode="off", plan_terminals=None)
        turn._complete(member, [], "", "plan", runtime)
        parts = []
        while not turn.events.empty():
            event, *args = turn.events.get_nowait()
            if event in ("replace", "delta"):
                parts.append(args[1])
        assert "".join(parts) == expected


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_long_chat_scroll_find_and_latest(bot, qtbot):
    c = bot.controller()
    _exchange(c, "开篇青篁茶会", "青篁茶会在流萤厅")
    for i in range(75):
        _exchange(c, f"记录{i}", "收到")
    chat = bot.webview.Chat()
    chat.resize(940, 720)
    qtbot.addWidget(chat)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const $=s=>root.querySelector(s),all=s=>[...root.querySelectorAll(s)];" + code)

    qtbot.waitUntil(lambda: bool(js("return !!$('#dri-earlier') && $('#chat').scrollTop > 100")))
    assert js("return all('#transcript [data-line-id]').length<=40 && !$('#dri-later')")
    js("$('#chat').scrollTop=1;return true")
    qtbot.waitUntil(lambda: bool(js("return !!$('#dri-later') && $('#chat').scrollTop>100")))
    assert js("""$('#dri-main-more').click();
        all('button').find(b=>b.innerText==='查找消息').click();
        const f=$('.pi-chat-find input');f.value='青篁茶会';f.dispatchEvent(new Event('input'));
        return true""")
    qtbot.waitUntil(
        lambda: bool(
            js("return $('.pi-find-count').innerText==='1 / 2' && $('[data-find-current]')?.dataset.lineId==='user-0'")
        )
    )
    assert js("""$('.pi-chat-find button[title=下一个匹配]').click();
                 return $('[data-find-current]')?.dataset.lineId==='reply-0'""")
    js("""$('.pi-chat-find button[title=关闭聊天查找]').click();
          $('.pi-bot-to-bottom .bt-news-jump').click();return true""")
    qtbot.waitUntil(
        lambda: bool(js("return !$('#dri-later') && !!$('#dri-earlier') && !!$('#transcript [data-line-id=reply-75]')"))
    )
    assert len(c.primary["chat"]) == 152


def test_spoken_new_question_is_not_a_numbered_choice(bot):
    c = bot.controller()
    job = _exchange(c, "查库存清单里的数量", "我需要读取库存清单")
    job["status"] = "running"
    act = bot.api.activity
    assert act.related([job], "请用五句话解释晚霞为什么是红色的 ？") is None
    assert act.related([job], "用第二个") is job
    assert act.related([job], "请用三句话总结。") is job
    assert act.related([job], "按2") is job


@pytest.mark.parametrize(
    "text,expected",
    [
        ("又来了 7 人呢？", True),
        ("后来又有 6 个小朋友报名，现在呢？", True),
        ("回到云杉绘本班。如果有两个小朋友请假，最终要几张桌子？", True),
        ("写一条咖啡店周三闭店盘点的门口告示，25 字以内。", True),
        ("再加 2 个按钮", False),
        ("再加 6 个人到日历安排", False),
        ("再加 6 个人，生成一份新文件", False),
        ("请两位助手复核，增加 4 个人需要几排？", False),
        ("帮我写一条告示，参考工作区的资料", False),
        ("20+15等于多少？", True),
    ],
)
def test_direct_chat_does_not_hide_requested_tools(bot, text, expected):
    assert bot.api.activity.conversation_only(text) == expected


def test_old_correction_and_attachment_name_without_opening_it(bot):
    c = bot.controller()
    act = bot.api.activity
    topic = _exchange(c, "水杉读书会在海棠厅。", "收到。")["activityId"]
    assert act.related(c.data["jobs"], "更正一下，改到南厅。")["id"] == topic
    revised = _exchange(c, "更正一下，改到南厅。", "好。", topic)
    pending = _exchange(c, "请查看附件。", "已核对。")
    c.primary["chat"][-2]["attachments"] = [dict(name="金轮库存单.xlsx")]
    for i in range(60):
        _exchange(c, f"第{i}项日程", "已完成。", topic)
    context = act.history(c.primary, dict(activityId=topic, task="水杉读书会在哪？"), c.data["jobs"])
    assert revised["userId"] in {row["id"] for row in context}
    assert act.related(c.data["jobs"], "上次的金轮库存单有几张表？", rows=c.primary["chat"])["id"] == pending["id"]
    assert act.related(c.data["jobs"], "上次的其他文件.xlsx", rows=c.primary["chat"])["id"] != pending["id"]


def test_voice_interrupt_cancels_only_its_request(bot, qtbot, monkeypatch):
    from importlib import import_module
    from queue import SimpleQueue
    from threading import Event

    from PyQt5.QtWidgets import QWidget

    speech = import_module(bot.__name__ + ".speech")
    c = bot.controller()
    release = Event()
    prompts = {}
    listening = []

    class Pane(QWidget):
        activity_id = ""

        def __init__(self):
            super().__init__()
            self.c = c

        def emit_web(self, *args):
            pass

    pane = Pane()
    qtbot.addWidget(pane)
    pane.show()

    def stream(cfg, messages, *args):
        prompts[messages[-1]["content"]] = messages[0]["content"]
        assert release.wait(5)
        yield StreamEvent("content_delta", text="已核对。")

    def listen(self):
        listening.append(self.job)
        self.report("listening")

    monkeypatch.setattr(bot.model, "stream", stream)
    monkeypatch.setattr(speech.Speech, "listen", listen)
    record = speech.Speech(pane)
    record.continuous = True
    record.results = SimpleQueue()
    words = "请用五句话解释晚霞为什么是红色的？"
    record.results.put((words, ""))
    record.report("transcribing")
    try:
        main = send(c, "新任务，读一下库存清单。")
        record.poll()
        qtbot.waitUntil(lambda: len(prompts) == 2)
        assert record.state == "waiting" and len(c.active) == 2
        voice = c.data["jobs"][-1]
        assert voice["spoken"] and voice["id"] == record.job and voice["activityId"] != main["activityId"]
        assert "语音通话" in prompts[words] and "语音通话" not in prompts["新任务，读一下库存清单。"]
        assert record.control("interrupt")
        assert listening == [""] and record.state == "listening" and voice["status"] == "stopped"
        assert not record.control("interrupt") and len(c.active) == 1
        assert record.control("stop")
    finally:
        release.set()
    qtbot.waitUntil(lambda: not c.active)
    assert c.data["jobs"][0]["status"] == "completed"
    assert not record.timer.isActive() and not record.state


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_retry_keeps_audit_in_activity_and_hides_empty_failed_attempt(bot, qtbot):
    c = bot.controller()
    job = _exchange(c, "查行程", "旧模型需要登录。")
    job.update(status="error", modelIssue=401, dismissed=True)
    old = c.primary["chat"][-1]
    old.pop("botId")
    old.update(who="System", modelIssue=401, recoveryId=job["id"])
    replacement = _exchange(c, "查行程", "明天去蓝桥。", job["activityId"])
    replacement.update(recoveryOf=job["id"], rootUserId=job["userId"])
    chat = bot.webview.Chat()
    chat.resize(940, 720)
    qtbot.addWidget(chat)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const $=s=>root.querySelector(s),all=s=>[...root.querySelectorAll(s)];" + code)

    qtbot.waitUntil(lambda: bool(js("return !!$('.dri-activity-link')")))
    assert js("return all('#transcript .bt-urow').length===1 && !$('#transcript .dri-system')")
    js("$('.dri-activity-link').click();return true")
    qtbot.waitUntil(lambda: bool(js("return !!$('#transcript .dri-system')")))
    assert js("return all('#transcript .bt-urow').length===2 && $('#dri-activity-exit').offsetWidth>0")
    assert len(c.primary["chat"]) == 4
