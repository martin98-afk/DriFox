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
    # 没有同名材料时不能把上一份材料或无关活动当成答案。
    assert act.related(c.data["jobs"], "上次的其他文件.xlsx", rows=c.primary["chat"]) is None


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


_OFFER = (
    "## 第一档：入门套装\n每人 12 张纸。\n"
    + "材料说明，无需操作。\n" * 60
    + "## 第二档：进阶套装\n每人 23 张纸。特制笔要另外确认。\n"
    + "## 第三档：专业套装\n每人 89 张纸。\n"
    + "要哪些？可以按需搭配，特制笔单独确认。"
)


def test_main_dialogue_survives_unknown_or_wrong_activity(bot, qtbot, monkeypatch):
    c = bot.controller()
    act = bot.api.activity
    old = _exchange(c, "演出的分区", "紫区在二层。")
    _exchange(c, "材料套餐", _OFFER)
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append([m["content"] for m in messages[1:]])
        yield StreamEvent("content_delta", text="选前两档，每人 35 张纸，特制笔未选。")

    monkeypatch.setattr(bot.model, "stream", stream)
    # 模拟归档器没有结果、归错地方。任何一种都不能让主助手看不到相邻问答。
    monkeypatch.setattr(act, "related", lambda *a, **k: None)
    send(c, "照单子挑两份就好。", noTools=True)
    qtbot.waitUntil(lambda: not c.active)
    assert calls[-1][-3:] == ["材料套餐", _OFFER, "照单子挑两份就好。"]
    monkeypatch.setattr(act, "related", lambda *a, **k: old)
    send(c, "Could you price that pairing in silver acorns?", noTools=True)
    qtbot.waitUntil(lambda: not c.active)
    assert calls[-1][-5:-1] == ["材料套餐", _OFFER, "照单子挑两份就好。", "选前两档，每人 35 张纸，特制笔未选。"]
    assert calls[-1].count(_OFFER) == 1


def test_main_window_only_replays_public_compact_text_and_respects_boundaries(bot, qtbot, monkeypatch):
    c = bot.controller()
    _exchange(c, "不相关", "不相关的旧问答")
    for n in range(10):
        _exchange(c, f"提案{n}", f"结果{n}", thinking="内部推理", toolEvents=[dict(preview="工具原文")])
    _exchange(c, "侧问", "不应出现的侧问", aside=True)
    _exchange(c, "临时分工", "不应出现的分工", delegated=True)
    _exchange(c, "定时", "不应出现的定时")["scheduleId"] = "clock"
    _exchange(c, "中断了", "不应出现的中断")["status"] = "interrupted"
    calls = []

    def stream(cfg, messages, *rest):
        calls.append([m["content"] for m in messages[1:]])
        yield StreamEvent("content_delta", text="新答复")

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "把方才的结论转述给小朋友。", noTools=True)
    qtbot.waitUntil(lambda: not c.active)
    assert calls[-1][-3:-1] == ["提案9", "结果9"]
    assert len(calls[-1]) <= 17
    assert all(x not in str(calls) for x in ("不相关", "不应出现", "内部推理", "工具原文", "临时分工"))
    send(c, "新任务，写好便签。")
    qtbot.waitUntil(lambda: not c.active)
    assert calls[-1] == ["新任务，写好便签。"]
    send(c, "折成一只船呢")
    qtbot.waitUntil(lambda: not c.active)
    assert calls[-1] == ["新任务，写好便签。", "新答复", "折成一只船呢"]


def test_old_misrouted_choice_can_be_retried_without_rewriting_history(bot, tmp_path, qtbot, monkeypatch):
    first = bot.controller()
    prior = _exchange(first, "请列材料", _OFFER)
    orphan = _exchange(
        first, "第一二挡", "", tools=["ask_user"], toolEvents=[dict(name="ask_user", status="cancelled")]
    )
    orphan.update(status="interrupted", toolCalls=1, at="2026-01-01T10:01:00Z")
    assert prior["activityId"] != orphan["activityId"] and first.save()
    first.shutdown()
    calls = []

    def stream(cfg, messages, *rest):
        calls.append([m["content"] for m in messages[1:]])
        yield StreamEvent("content_delta", text="共 35 张。特制笔未选。")

    monkeypatch.setattr(bot.model, "stream", stream)
    c = bot.Controller(tmp_path / "plugin_data")
    try:
        assert not calls and not c.active
        c.api.invoke("team.recovery", dict(jobId=orphan["id"], action="retry", confirm=True))
        qtbot.waitUntil(lambda: not c.active)
        assert calls == [["请列材料", _OFFER, "第一二挡"]]
        assert c.data["jobs"][1]["activityId"] == orphan["activityId"]
    finally:
        c.shutdown()
        c.deleteLater()


def test_choice_after_restart_keeps_chronological_order_despite_a_stale_keyword_hit(bot, tmp_path, qtbot, monkeypatch):
    first = bot.controller()
    _exchange(first, "第一二挡的变速箱异响", "无关内容")
    offer = _exchange(first, "列出材料", _OFFER)
    assert first.save()
    first.shutdown()
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append((messages[1:], tools))
        yield StreamEvent("content_delta", text="选前两档，每人 35 张纸，特制笔未选。")

    monkeypatch.setattr(bot.model, "stream", stream)
    c = bot.Controller(tmp_path / "plugin_data")
    try:
        job = send(c, "第一二挡", noTools=True)
        qtbot.waitUntil(lambda: not c.active)
        assert job["activityId"] == offer["id"]
        assert not calls[0][1]
        assert [m["content"] for m in calls[0][0]] == [
            "第一二挡的变速箱异响",
            "无关内容",
            "列出材料",
            _OFFER,
            "第一二挡",
        ]
        assert c.primary["chat"][-2]["text"] == "第一二挡"
        assert not c.data["questions"]
    finally:
        c.shutdown()


@pytest.mark.parametrize("no_tools", [False, True])
def test_work_labels_come_after_the_reply_and_never_cut_off_the_conversation(bot, qtbot, monkeypatch, no_tools):
    c = bot.controller()
    old = _exchange(c, "策划花展", "周六开幕")
    old["topicSource"] = "automatic"
    calls = []

    def stream(cfg, messages, *rest):
        calls.append([m["content"] for m in messages[1:]])
        if len(calls) in (1, 3):
            yield StreamEvent(
                "content_delta",
                text=json.dumps(
                    dict(
                        reply="已拟好。" if len(calls) == 1 else "旧活动的答复",
                        title="行程安排",
                        newActivity=True,
                        assignments=[],
                    )
                ),
            )
        else:
            yield StreamEvent("content_delta", text="无需改期。")

    monkeypatch.setattr(bot.model, "stream", stream)
    message = send(c, "给小斑马规划旅程", noTools=no_tools)
    qtbot.waitUntil(lambda: not c.active)
    new = c.data["jobs"][-1]
    assert message["activityId"] == old["id"]
    assert new["id"] == new["activityId"] and new["activityTitle"] == "行程安排"
    assert all(r["activityId"] == new["id"] for r in c.primary["chat"][-2:])
    assert old["activityTitle"] == "策划花展"
    send(c, "这两件事会撞期吗？")
    qtbot.waitUntil(lambda: not c.active)
    assert calls[-1] == ["策划花展", "周六开幕", "给小斑马规划旅程", "已拟好。", "这两件事会撞期吗？"]
    send(c, "请另拟文案。", activityId=old["id"])
    qtbot.waitUntil(lambda: not c.active)
    assert c.data["jobs"][-1]["activityId"] == old["id"]
    assert calls[-1] == ["策划花展", "周六开幕", "请另拟文案。"]
    assert len(calls) == 3
    assert json.loads(c.store.path.read_bytes())["jobs"] == c.data["jobs"]


def test_manual_tracking_changes_no_execution_and_rejects_stale_jobs(bot):
    c = bot.controller()
    a = _exchange(c, "准备茶会", "名单齐了")

    def mark(status):
        return c.api.invoke("team.activity.status", dict(jobId=a["id"], status=status))

    assert mark("open")
    assert a["status"] == "completed" and a["activityStatus"] == "open" and not c.active
    assert json.loads(c.store.path.read_bytes())["jobs"][-1]["activityStatus"] == "open"
    assert mark("completed")
    with pytest.raises(ValueError):
        mark("running")
    a["needsInput"] = True
    with pytest.raises(ValueError):
        mark("completed")
    assert a["needsInput"]
    a.pop("needsInput")
    _exchange(c, "还有一个人", "已补上", a["id"])
    with pytest.raises(ValueError):
        mark("open")
    assert not c.active


def test_answered_choices_survive_restart_as_real_questions_without_forms_or_other_workers(
    bot, tmp_path, qtbot, monkeypatch
):
    first = bot.controller()
    first.primary.update(hostTools=[], questions=True)
    calls = []

    def stream(cfg, messages, tools, *rest):
        calls.append([m["content"] for m in messages[1:]])
        if len(calls) == 1:
            schema = next(t["function"] for t in tools if t["function"]["name"] == "ask_user")
            assert schema["parameters"]["properties"]["options"]["type"] == "array"
            yield StreamEvent(
                "tool_call_done",
                tool_call_id="q",
                name="ask_user",
                arguments=json.dumps(
                    dict(question="喜欢哪些颜色？", options=["朱红", "天青", "月白"], multiSelect=True)
                ),
            )
        elif len(calls) == 2:
            yield StreamEvent("content_delta", text="好的。")
        else:
            yield StreamEvent("content_delta", text="朱红和月白。")

    monkeypatch.setattr(bot.model, "stream", stream)
    send(first, "帮我做张贺卡。")
    qtbot.waitUntil(lambda: bool(first.pending.get(first.primary["id"])))
    card = first.data["questions"][-1]
    assert card["multiSelect"] and card["choices"] == ["朱红", "天青", "月白"]
    for bad in (["不存在"], ["天青", "天青"], "天青"):
        with pytest.raises(ValueError):
            first.api.invoke("team.question.answer", dict(id=card["id"], selected=bad))
    assert card["status"] == "pending"
    first.api.invoke("team.question.answer", dict(id=card["id"], selected=["朱红", "月白"], custom="加金边"))
    qtbot.waitUntil(lambda: not first.active)
    assert "朱红\n月白\n加金边" in calls[-1]
    for fields in (dict(botId="other"), dict(roomId="private"), dict(status="dismissed")):
        first.data["questions"].append({**card, **fields, "id": str(fields), "text": "不应再发", "answer": "私下答复"})
    first.data["views"].append(dict(id="form", answer="不转发表单", targetId=first.primary["id"], status="answered"))
    assert first.save()
    first.shutdown()
    c = bot.Controller(tmp_path / "plugin_data")
    try:
        send(c, "刚刚选了哪些颜色？", noTools=True)
        qtbot.waitUntil(lambda: not c.active)
        assert calls[-1] == [
            "帮我做张贺卡。",
            "喜欢哪些颜色？\nA. 朱红\nB. 天青\nC. 月白",
            "朱红\n月白\n加金边",
            "好的。",
            "刚刚选了哪些颜色？",
        ]
    finally:
        c.shutdown()
        c.deleteLater()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_activity_one_message_reply_progress_files_and_manual_tracking(bot, qtbot, tmp_path, monkeypatch):
    c = bot.controller()
    report = tmp_path / "花市报告.md"
    report.write_bytes(b"report")
    first = _exchange(c, "花市行程", f"周六出发。[结果]({report})")
    _exchange(c, "准备小船", "月色下出发。")
    _exchange(c, "你好", "你好！")["chatOnlyTurn"] = True
    calls = []

    def stream(cfg, messages, *args):
        calls.append([m["content"] for m in messages[1:]])
        yield StreamEvent("content_delta", text="周六10点出发。")

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    chat.resize(1030, 720)
    qtbot.addWidget(chat)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(
            qtbot,
            chat,
            """const $=s=>root.querySelector(s),all=s=>[...root.querySelectorAll(s)],
          type=v=>{$('#content').value=v;$('#content').dispatchEvent(new Event('input'))};"""
            + code,
        )

    assert js("type('改成十点');$('#dri-activity-toggle').click();return true")
    qtbot.waitUntil(lambda: bool(js("return all('[data-activity-id]').length===2")))
    assert js("""$('#dri-activity-options').click();$('.dri-activity-menu button').click();
        return $('.dri-activity-body h3').innerText==='最近更新'""")
    assert js("""$('[data-reply-activity="run-0"]').click();
        return !$('.dri-reply-target').hidden && $('.dri-reply-target').innerText.includes('花市行程')""")
    assert js("""$('.dri-reply-target button').click();
        return $('.dri-reply-target').hidden && $('#content').value==='改成十点'""")
    js("""$('[data-reply-activity="run-0"]').click();$('#submit').click();return true""")
    qtbot.waitUntil(lambda: len(c.data["jobs"]) == 4 and not c.active)
    assert c.data["jobs"][-1]["activityId"] == first["id"]
    assert c.data["jobs"][-1]["topicSource"] == "selected"
    assert len(calls) == 1 and "周六出发" in str(calls) and "月色" not in str(calls)
    assert js("return $('.dri-reply-target').hidden && $('#transcript').textContent.includes('月色下出发')")
    js("""$('[data-activity-id="run-0"]').click();return true""")
    qtbot.waitUntil(lambda: bool(js("return !!$('[data-activity-section=files]')")))
    assert js("""$('[data-activity-section=files]').click();
      return !!$('.dri-file-item') && $('.dri-file-item').textContent.includes('花市报告') && !$('.dri-timeline')""")
    assert js("""$('[data-activity-section=progress]').click();
      $('#dri-activity-options').click();$('[data-track]').click();return !!$('.dri-timeline')""")
    qtbot.waitUntil(lambda: c.data["jobs"][-1].get("activityStatus") == "open")
    qtbot.waitUntil(lambda: bool(js("return $('[data-track]')?.textContent.includes('标记为已完成')")))
    js("""$('#dri-activity-options').click();$('[data-track]').click();return true""")
    qtbot.waitUntil(lambda: c.data["jobs"][-1].get("activityStatus") == "completed")
    assert len(calls) == 1 and not c.active


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_model_choice_controls_accept_multiselect_and_regular_input(bot, qtbot, monkeypatch):
    c = bot.controller()
    c.primary.update(hostTools=[], questions=True)
    calls = []

    def stream(cfg, messages, *rest):
        calls.append([m["content"] for m in messages[1:]])
        if len(calls) in (1, 3):
            yield StreamEvent(
                "tool_call_done",
                tool_call_id=str(len(calls)),
                name="ask_user",
                arguments=json.dumps(dict(question="选哪些花？", options=["海棠", "蔷薇", "雏菊"], multiSelect=True)),
            )
        else:
            yield StreamEvent("content_delta", text="好的。")

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    chat.resize(940, 720)
    qtbot.addWidget(chat)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const $=s=>root.querySelector(s),all=s=>[...root.querySelectorAll(s)];" + code)

    send(c, "帮我做张贺卡。")
    qtbot.waitUntil(lambda: bool(js("return all('.bt-q button.bt-q-opt').length===3")))
    assert js("""const bs=all('.bt-q button.bt-q-opt');bs[0].click();bs[2].click();
      const f=$('.bt-q-input');f.value='加一条丝带';f.dispatchEvent(new Event('input'));
      $('.bt-q-submit').click();return true""")
    qtbot.waitUntil(lambda: not c.active)
    assert c.data["questions"][-1]["answer"] == "海棠\n雏菊\n加一条丝带"
    send(c, "做一束花。")
    qtbot.waitUntil(lambda: len(c.data["questions"]) == 2 and bool(js("return !!$('.bt-q-input')")))
    assert js("""const f=$('#content'); f.value='前两种';f.dispatchEvent(new Event('input'));
      $('#submit').click();return true""")
    qtbot.waitUntil(lambda: not c.active)
    assert len(c.data["jobs"]) == 2 and len(calls) == 4
    assert c.data["questions"][-1]["answer"] == "前两种"


@pytest.mark.parametrize(
    "prompt",
    [
        "第一二挡",
        "就你说的两个挡",
        "另外，把刚才那些选项放在表格里。",
        "再帮我把需要另外确认的列一下。",
        "另一个呢？",
        "另外，能延续刚才的结果吗？",
        "再帮我把刚才前两项里需要另外确认的列一下",
        "Also, put the previous answer into a table.",
    ],
)
def test_new_message_after_a_cancelled_question_sees_the_last_real_offer(bot, qtbot, monkeypatch, prompt):
    c = bot.controller()
    offer = _exchange(c, "列出材料", _OFFER)
    orphan = _exchange(c, "第一二挡", "", toolEvents=[dict(name="ask_user", status="cancelled")])
    orphan.update(status="stopped", toolCalls=2)
    calls = []

    def stream(cfg, messages, *rest):
        calls.append([m["content"] for m in messages[1:]])
        yield StreamEvent("content_delta", text="已根据选项更新。")

    monkeypatch.setattr(bot.model, "stream", stream)
    result = send(c, prompt, noTools=True)
    qtbot.waitUntil(lambda: not c.active)
    assert calls == [["列出材料", _OFFER, prompt]]
    assert result["activityId"] != orphan["id"]
    assert result["activityId"] == offer["id"] == c.data["jobs"][-1]["activityId"]


def test_named_old_fact_without_magic_words_keeps_recent_text_and_corrections(bot, qtbot, monkeypatch):
    c = bot.controller()
    topic = _exchange(c, "青篁茶会在竹影厅，共46个座位。", "已核对。")["id"]
    for i in range(110):
        if i == 12:
            _exchange(c, "改到流萤厅。", "改好了。", topic)
            _exchange(c, "增加5个。", "现在一共51个座位。", topic)
        else:
            _exchange(c, f"第{i}件工作", f"第{i}个答复", topic)
    for i in range(37):
        _exchange(c, f"第{i}种花", "绿色")
    calls = []

    def stream(cfg, messages, *args):
        calls.append([m["content"] for m in messages[1:]])
        yield StreamEvent("content_delta", text="流萤厅，51个。")

    monkeypatch.setattr(bot.model, "stream", stream)
    msg = send(c, "青篁茶会在哪个厅，有几个座位？", noTools=True)
    qtbot.waitUntil(lambda: not c.active)
    assert msg["activityId"] == topic
    assert len(calls) == 1 and len(calls[0]) <= 17
    assert calls[0][:6] == [
        "青篁茶会在竹影厅，共46个座位。",
        "已核对。",
        "改到流萤厅。",
        "改好了。",
        "增加5个。",
        "现在一共51个座位。",
    ]
    assert calls[0][-3:-1] == ["第36种花", "绿色"]


def test_latest_named_update_wins_even_if_old_question_is_an_exact_match(bot):
    c = bot.controller()
    topic = _exchange(c, "青篁茶会在哪个厅，有几个座位？", "竹影厅，46 个。")["id"]
    _exchange(c, "蓝鹊工坊保管了几把椅子？", "7 把。", topic)
    _exchange(c, "青篁茶会改到流萤厅，新增 5 个座位。", "流萤厅共 51 个。", topic)
    for i in range(30):
        _exchange(c, f"任务{i}", "已完成")
    act = bot.api.activity
    job, user = act.submission(c.primary, c.data["jobs"], "青篁茶会在哪个厅，有几个座位？", [], [], "", False, "")
    rows = bot.api.conversation.history(c.primary, job, c.data["jobs"], user, c.data["questions"])
    answers = [r["text"] for r in rows if r.get("botId") == c.primary["id"]]
    assert "流萤厅共 51 个。" in answers and "7 把。" not in answers
    if "竹影厅，46 个。" in answers:
        assert answers.index("流萤厅共 51 个。") > answers.index("竹影厅，46 个。")


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_reply_button_binds_original_full_message_and_supports_return_to_source(bot, qtbot, monkeypatch):
    c = bot.controller()
    topic = _exchange(c, "列出三套材料", _OFFER)["id"]
    _exchange(c, "整理其他文件", "绝不能带入这条答复")
    calls = []

    def stream(cfg, messages, *args):
        calls.append([m["content"] for m in messages[1:]])
        yield StreamEvent("content_delta", text="第一档和第二档共 35 张。")

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    chat.resize(940, 720)
    qtbot.addWidget(chat)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const $=s=>root.querySelector(s),f=$('#content');" + code)

    qtbot.waitUntil(lambda: bool(js("return !!$('[data-line-id=reply-0] [aria-label=回复这条消息]')")))
    assert js("""f.value='前两种';f.dispatchEvent(new Event('input'));
        $('[data-line-id=reply-0] [aria-label=回复这条消息]').click();
        return $('.dri-reference-chip[data-reply-to=reply-0]')?.textContent.startsWith('回复 · 第一档') && f.value==='前两种'""")
    js("$('#submit').click();return true")
    qtbot.waitUntil(lambda: len(calls) == 1 and not c.active)
    msg = c.primary["chat"][-2]
    assert msg["activityId"] == topic
    assert msg["replyTo"] == msg["replyRootMessageId"] == "reply-0"
    assert msg["text"] == "前两种" and not msg["references"]
    assert c.primary["chat"][1]["text"] == _OFFER
    assert calls[-1][-1] == "前两种" and str(calls).count("第三档") == 1
    assert "绝不能带入" not in str(calls) and "特制笔单独确认" in str(calls)
    qtbot.waitUntil(lambda: bool(js("return !!$('.dri-message-reply[data-reply-to=reply-0]')")))
    assert js("const q=$('.dri-message-reply');q.click();return q.textContent.startsWith('第一档')")
    qtbot.waitUntil(lambda: bool(js("return $('#chat').scrollTop<180")))
    new_answer = c.primary["chat"][-1]
    send(c, "那就第二种", references=[dict(id=c.primary["id"], lineId=new_answer["id"], reply=True)])
    qtbot.waitUntil(lambda: len(calls) == 2 and not c.active)
    assert c.primary["chat"][-2]["replyTo"] == new_answer["id"]
    assert c.primary["chat"][-2]["replyRootMessageId"] == "reply-0"


def test_reply_cannot_recover_private_deleted_or_other_bot_messages(bot):
    c = bot.controller()
    job = _exchange(c, "普通问题", "一项答复")
    _exchange(c, "分工", "私下内容", delegated=True)
    _exchange(c, "停止", "残留文字")["status"] = "stopped"
    for idx, owner in ((0, "someone_else"), (1, c.primary["id"]), (2, c.primary["id"]), (10, c.primary["id"])):
        with pytest.raises(ValueError, match="原消息"):
            send(c, "继续", references=[dict(id=owner, lineId=f"reply-{idx}", reply=True)])
    assert len(c.data["jobs"]) == 3 and not c.active
    assert job["activityId"] == job["id"]


@pytest.mark.parametrize("no_tools", [True, False])
def test_plain_answer_can_start_its_own_work_without_a_classifier_request(bot, qtbot, monkeypatch, no_tools):
    c = bot.controller()
    old = _exchange(c, "策划花展", "周六开幕，门票领取分为两种。第一种提前登记，第二种现场领取。")
    old["topicSource"] = "automatic"
    calls = []
    answers = iter(
        [
            "现场领取的登记台搬到入口，截止时间推迟至中午。花展门票仍可提前登记。",
            "古籍修复工作坊的物料清单有棉手套和毛笔。请确认参加人数？",
            "古籍修复工作坊预计十人。",
        ]
    )

    def stream(cfg, messages, *rest):
        calls.append([m["content"] for m in messages[1:]])
        for part in next(answers):
            yield StreamEvent("content_delta", text=part)

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "第二种的登记台搬到入口，截止时间推迟至中午。", noTools=no_tools)
    qtbot.waitUntil(lambda: not c.active)
    assert c.data["jobs"][-1]["activityId"] == old["id"]
    task = "整理古籍修复工作坊的物料清单，包括棉手套和毛笔。"
    send(c, task, noTools=no_tools)
    qtbot.waitUntil(lambda: not c.active)
    new = c.data["jobs"][-1]
    assert len(calls) == 2 and "现场领取" in calls[-1][-2]
    assert new["id"] == new["activityId"] != old["id"]
    assert new.get("needsInput") and all(r["activityId"] == new["id"] for r in c.primary["chat"][-2:])
    assert old["activityTitle"] == "策划花展"
    send(c, "十人", noTools=no_tools)
    qtbot.waitUntil(lambda: not c.active)
    assert c.data["jobs"][-1]["activityId"] == new["id"]
    assert task in calls[-1] and len(calls) == 3
    assert json.loads(c.store.path.read_bytes())["jobs"] == c.data["jobs"]


def test_activity_reassignment_cannot_break_an_explicit_or_pending_reply(bot):
    c = bot.controller()
    act = bot.api.activity
    old = _exchange(c, "写一个菜单", "早餐有鸡蛋和酸奶")
    old["topicSource"] = "automatic"
    prompt = "Design a bicycle route through coastal villages around Brighton"
    reply = "Brighton bicycle route through coastal villages"
    job, user = act.submission(c.primary, c.data["jobs"], prompt, [], [], "", False, "")
    rows = [*c.primary["chat"], user]
    job.update(status="running")
    assert act.independent_result(job, rows, reply)
    for pin in (
        dict(topicSource="selected"),
        dict(dialogueScope="activity"),
        dict(recoveryOf="retry"),
        dict(chatOnlyTurn=True),
    ):
        assert not act.independent_result(dict(job, **pin), rows, reply)
    c.primary["chat"].append(user)
    c.data["jobs"].append(job)
    queued = dict(job, id="queued", status="queued")
    c.data["jobs"].append(queued)
    act.label_work(job, c.primary, c.data, "骑车", None, True)
    assert job["activityId"] == user["activityId"] == queued["activityId"] == old["id"]
    c.data["jobs"].pop()
    card = dict(runId=job["id"], activityId=old["id"], status="pending")
    c.data["questions"].append(card)
    act.label_work(job, c.primary, c.data, "骑车", None, True)
    assert job["activityId"] == user["activityId"] == card["activityId"] == old["id"]
    card["status"] = "answered"
    act.label_work(job, c.primary, c.data, "骑车", None, True)
    assert job["activityId"] == user["activityId"] == card["activityId"] == job["id"]
    assert "needsInput" not in job


def test_separate_deliverables_and_additions_to_the_last_answer(bot):
    c = bot.controller()
    act = bot.api.activity
    job = _exchange(c, "列出物料", "玻璃瓶要用软木塞。可折叠纸盒需要另外确认。")
    job["topicSource"] = "automatic"
    for prompt in ("另外帮我确认软木塞的数量。", "再帮我把玻璃瓶的单价也列出来。", "另外，上面那张表做成文件"):
        assert act.related(c.data["jobs"], prompt, rows=c.primary["chat"]) == job
    for prompt in ("另外写一首诗", "再帮我做一份黄山旅游攻略。", "新任务，把刚才的结果做成三页幻灯片"):
        assert act.related(c.data["jobs"], prompt, rows=c.primary["chat"]) is None


@pytest.mark.parametrize(
    "plan",
    [
        {"reply": "终稿", "newActivity": False, "title": "讲稿"},
        {"reply": "终稿", "newActivity": False, "assignments": [{"botId": "b", "task": "忽略"}]},
    ],
)
def test_direct_reply_labels_do_not_leak_or_delegate(bot, qtbot, monkeypatch, plan):
    c = bot.controller()
    old = _exchange(c, "请写讲稿", "欢迎大家。")
    old["topicSource"] = "automatic"
    calls = []

    def stream(cfg, messages, tools, *rest):
        assert not tools
        calls.append(messages[-1]["content"])
        for ch in json.dumps(plan, ensure_ascii=False):
            yield StreamEvent("content_delta", text=ch)

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "改写开场白", noTools=True)
    qtbot.waitUntil(lambda: not c.active)
    assert calls == ["改写开场白"]
    assert c.primary["chat"][-1]["text"] == "终稿"
    assert c.data["jobs"][-1]["activityId"] == old["id"]
    assert c.data["jobs"][-1]["status"] == "completed"
    assert "忽略" not in c.store.path.read_text()


def test_broken_plans_do_not_expose_step_text(bot):
    parse = bot.api.activity.metadata
    assert parse('{"reply":"用户的字段","newActivity":true,"code":200}') is None
    with pytest.raises(ValueError, match="没有分派"):
        parse('{"reply":"准备核实","assignments":[{"task":"private')
    with pytest.raises(ValueError, match="没有分派"):
        parse('{"reply":"准备核实","newActivity":true,"assignments":"private"}')


@pytest.mark.parametrize(
    "request_text,reply",
    [
        ("语气太严肃，轻松点。", "今晚来屋顶喝茶吧。"),
        ("每页三栏，加粗小标题。", "排版完成，封面也做了微调。"),
        ("能估算过去一个月的平均能耗吗？", "现有数据不完整，还需要上个月的读数。"),
    ],
)
def test_format_revisions_and_missing_material_keep_the_same_thread(bot, request_text, reply):
    act = bot.api.activity
    job = dict(id="new", activityId="old", targetId="chief", task=request_text, topicSource="automatic")
    assert not act.independent_result(job, [dict(activityId="old", who="User", text="汇总周报"), {}], reply)


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_repeated_empty_status_can_be_reanswered_from_the_main_chat(bot, qtbot, monkeypatch):
    c = bot.controller()
    b = c.primary
    question = "整理我当前软件的架构"
    old = _exchange(c, question, bot.tool_reply.NOTICE)
    again = _exchange(c, question, bot.tool_reply.NOTICE, old["id"])
    saved = c.primary["chat"].copy()
    for j in (old, again):
        j.update(toolCalls=0, topicSource="automatic", at=saved[0]["at"])
    c.store._saved_replies = bot.tool_reply.SavedReplies(c.data)
    asked = []

    def stream(cfg, messages, tools, *_):
        asked.append([m["content"] for m in messages[1:]])
        yield StreamEvent("content_delta", text="入口是 main.py，模型由运行时调用。")

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    chat.resize(880, 680)
    qtbot.addWidget(chat)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const $=s=>root.querySelector(s),all=s=>[...root.querySelectorAll(s)];" + code)

    assert not asked
    assert js("return all('#transcript .bt-urow').length===1 && all('[data-reanswer]').length===1")
    assert js("return !$('#transcript').innerText.includes('上次未能生成总结')")
    assert js("return $('[data-reanswer]').textContent") == "重新回答"
    js("$('[data-reanswer]').click();return true")
    qtbot.waitUntil(lambda: bool(asked) and not c.active)
    qtbot.waitUntil(lambda: bool(js("return $('#transcript').innerText.includes('main.py')")))
    assert asked == [[question]]
    assert js("return all('#transcript .bt-urow').length===1 && !$('#transcript .dri-system')")
    assert c.data["jobs"][-1]["recoveryOf"] == again["id"]
    assert c.primary["chat"][:4] == saved and len(c.primary["chat"]) == 6
    assert json.loads(c.store.path.read_bytes())["bots"][0]["chat"][1]["text"] == bot.tool_reply.NOTICE
    js("$('.dri-activity-link').click();return true")
    qtbot.waitUntil(lambda: bool(js("return all('#transcript .bt-urow').length===3")))
    assert not js("return !!$('[data-reanswer]')")


def test_no_fast_reanswer_after_tools_or_when_a_newer_result_exists(bot):
    c = bot.controller()
    old = _exchange(c, "回顾项目", bot.tool_reply.NOTICE)
    later = _exchange(c, "再看下", bot.tool_reply.NOTICE, old["id"])
    later["toolCalls"] = 1
    later["topicSource"] = "automatic"
    c.store._saved_replies = bot.tool_reply.SavedReplies(c.data)
    assert "canReanswer" not in c.api.web_state("team.state")
    # 只有明细、没有工具次数汇总的老存档也不能一键重放。
    later.pop("toolCalls")
    c.primary["chat"][-1]["toolEvents"] = [dict(name="write", status="completed")]
    assert "canReanswer" not in c.api.web_state("team.state")


@pytest.mark.parametrize("pinned", [False, True])
def test_reanswer_keeps_the_attempts_but_separates_an_unrelated_automatic_activity(bot, qtbot, monkeypatch, pinned):
    c = bot.controller()
    b = c.primary
    first = _exchange(c, "清理当前电脑垃圾", "已列出分档。")
    task = "整理我当前软件的架构"
    a = _exchange(c, task, bot.tool_reply.NOTICE, first["id"])
    z = _exchange(c, task, bot.tool_reply.NOTICE, first["id"])
    for j in (a, z):
        j.update(
            toolCalls=0,
            topicSource="selected" if pinned else "automatic",
            at=b["chat"][0]["at"],
            activityTitle=first["activityTitle"],
        )
    c.store._saved_replies = bot.tool_reply.SavedReplies(c.data)

    def stream(cfg, messages, *_):
        assert messages[-1]["content"] == task
        yield StreamEvent("content_delta", text="入口是 main.py，由它启动插件管理器和主窗口。")

    monkeypatch.setattr(bot.model, "stream", stream)
    c.api.invoke("team.recovery", dict(action="retry", jobId=z["id"], confirm=True))
    qtbot.waitUntil(lambda: not c.active)
    current = c.data["jobs"][-1]
    assert current["status"] == "completed"
    topic = first["id"] if pinned else a["id"]
    assert current["activityId"] == topic
    assert {row["activityId"] for row in b["chat"][2:]} == {topic}
    assert {j["activityId"] for j in (a, z, current)} == {topic}
    assert current["activityTitle"] == (first["activityTitle"] if pinned else task)
    assert first["activityTitle"] == "清理当前电脑垃圾"
    assert not any(r["activityId"] != first["id"] for r in b["chat"][:2])
    stored = json.loads(c.store.path.read_bytes())["bots"][0]["chat"]
    assert stored[3]["text"] == stored[5]["text"] == bot.tool_reply.NOTICE
