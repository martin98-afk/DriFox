"""主对话、活动分流和真实 Servo 面板。只使用隔离工作区和可控的流。"""

import json
import os
import threading
from pathlib import Path

import pytest

from plugins.model_backend.contracts.stream_sink import StreamEvent
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_system_bot import bot, evaluate, wait_web  # noqa: F401


def send(c, text, **opts):
    return c.api.invoke("team.private.send", dict(content=text, botId=c.primary["id"], **opts))


def _capture(qtbot, widget, name):
    if folder := os.environ.get("DRIFOX_SELFTEST_OUTPUT"):
        qtbot.wait(350)
        assert widget.grab().save(str(Path(folder) / (name + ".png")))


def test_activity_runs_overlap_and_followups_wait(bot, qtbot, monkeypatch):
    c = bot.controller()
    release = threading.Event()
    streams = {}
    sessions = set()

    def stream(cfg, messages, tools, session, token):
        task = messages[-1]["content"]
        streams[task] = [row["content"] for row in messages[1:]]
        sessions.add(session)
        if task == "准备会议材料":
            yield StreamEvent("content_delta", text="材料")
            release.wait(10)
            yield StreamEvent("content_delta", text="已就绪")
        else:
            yield StreamEvent("content_delta", text="收到" + task)

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        first = send(c, "准备会议材料", clientMessageId="unique")
        send(c, "准备会议材料", clientMessageId="unique")
        qtbot.waitUntil(lambda: len(c.primary["chat"]) == 2)
        follow = send(c, "补充核对时间")
        other = send(c, "另外写一首诗")
        assert first["activityId"] == follow["activityId"] != other["activityId"]
        assert [j["status"] for j in c.data["jobs"]] == ["running", "queued", "running"]
        qtbot.waitUntil(lambda: c.data["jobs"][-1]["status"] == "completed")
        assert streams["另外写一首诗"] == ["另外写一首诗"]
        assert "补充核对时间" not in streams
        state = c.api.invoke("team.bootstrap", {})
        assert [m["text"] for m in state["bots"][0]["chat"] if m.get("progress")] == ["材料"]
        assert len(c.data["bots"]) == 1 and not c.data["rooms"]
    finally:
        release.set()
    qtbot.waitUntil(lambda: not c.active)
    assert streams["补充核对时间"] == ["准备会议材料", "材料已就绪", "补充核对时间"]
    assert len(sessions) == 3
    assert [j["status"] for j in c.data["jobs"]] == ["completed"] * 3
    assert json.loads(c.store.path.read_bytes())["jobs"] == c.data["jobs"]


def test_temporary_team_reuses_model_without_persistent_setup(bot, qtbot, monkeypatch):
    c = bot.controller()
    c.primary.update(modelKey="example:model", hostTools=["read", "bash", "write"])
    calls = []

    def resolve(member):
        calls.append(member["id"])
        return {"模型名称": member["modelKey"]}

    def stream(cfg, messages, tools, session, token):
        assert cfg["模型名称"] == "example:model"
        if len(messages) == 2:
            prompt = messages[0]["content"]
            assert "独立复核" in prompt
            helper = "helper-review-" + c.primary["id"]
            yield StreamEvent(
                "content_delta",
                text=json.dumps(
                    dict(reply="我来核验", title="接口复核", assignments=[dict(botId=helper, task="核验文档")])
                ),
            )
        elif "管理员分派的任务" in messages[-1]["content"]:
            assert {t["function"]["name"] for t in tools} <= {"read"}
            yield StreamEvent("content_delta", text="版本正确")
        else:
            assert not tools and "版本正确" in messages[-1]["content"]
            yield StreamEvent("content_delta", text="接口与说明一致。")

    monkeypatch.setattr(bot.model, "resolve", resolve)
    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "检查接口说明")
    qtbot.waitUntil(lambda: not c.active)
    job = c.data["jobs"][0]
    assert job["activityTitle"] == "接口复核"
    assert job["status"] == "completed", job.get("error")
    assert [m["text"] for m in c.primary["chat"]] == ["检查接口说明", "我来核验", "版本正确", "接口与说明一致。"]
    assert len(c.data["bots"]) == 1 and calls == [c.primary["id"]]


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_activity_drawer_and_focused_followup(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    c.primary["avatar"] = {"shape": "pi-custom-079"}
    manager = bot.webview.theme_manager
    monkeypatch.setattr(manager, "get_current_theme_id", lambda: "lumia")
    monkeypatch.setattr(
        c.api,
        "models",
        lambda: [
            dict(key="Demo:one", providerName="Demo", alias="Model A", label="Model A", thinkingLevels=[]),
        ],
    )
    history = []

    def stream(cfg, messages, tools, *args):
        final = messages[-1]["content"]
        history.append(str(messages[1:]))
        if final == "整理会议纪要":
            yield StreamEvent("content_delta", text="**会议纪要已整理。**\n\n- 周四核对计划\n- 周五交付样稿")
        elif final == "另外检查项目改动":
            yield StreamEvent(
                "content_delta",
                text=json.dumps(
                    dict(reply="我需要确认本次评审的版本范围。", title="项目改动评审", needsInput=True, assignments=[])
                ),
            )
        else:
            yield StreamEvent("content_delta", text="可以，我会把两项日期都写入表格。")

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    chat.resize(1040, 780)
    qtbot.addWidget(chat)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(
            qtbot,
            chat,
            """const $=s=>root.querySelector(s), field=$('#content'), panel=$('#dri-activity');
            const type=t=>{field.value=t;field.dispatchEvent(new Event('input'))};"""
            + code,
        )

    _capture(qtbot, chat, "empty")
    assert js("return !!$('.dri-portrait .bt-mark') && panel.hidden")
    assert js("type('整理会议纪要');$('#submit').click();return true")
    qtbot.waitUntil(lambda: len(c.data["jobs"]) == 1 and not c.active)
    first = c.data["jobs"][0]["activityId"]
    assert js("type('另外检查项目改动');$('#submit').click();return true")
    qtbot.waitUntil(lambda: len(c.data["jobs"]) == 2 and not c.active)
    report = tmp_path / "项目评审.md"
    report.write_bytes(b"demo")
    c.primary["chat"][-1]["text"] += f"\n\n[项目评审]({report})"
    c.refresh()
    qtbot.waitUntil(lambda: bool(js("return !!$('.dri-delivery')")))
    _capture(qtbot, chat, "conversation")
    output = tmp_path / "另存为.md"
    monkeypatch.setattr(bot.webview.QFileDialog, "getSaveFileName", lambda *args: (str(output), ""))
    assert js("$('.dri-delivery .dri-save-file').click();return true")
    qtbot.waitUntil(output.is_file)
    assert output.read_bytes() == report.read_bytes()
    with pytest.raises(ValueError, match="消息内没有"):
        chat.bridge.save_file({"lineId": c.primary["chat"][-1]["id"], "path": str(output)})
    js("$('#dismiss').click();return true")
    assert js("type('主对话草稿');$('#dri-activity-toggle').click();return true")
    qtbot.waitUntil(lambda: js("return !panel.hidden && panel.querySelectorAll('[data-activity-id]').length===2"))
    _capture(qtbot, chat, "activities")
    assert js("""return panel.textContent.includes('需要关注') &&
        $('#send').getBoundingClientRect().right <= panel.getBoundingClientRect().left""")
    assert js("panel.querySelectorAll('[data-activity-id]')[1].click();return true")
    _capture(qtbot, chat, "details")
    assert js("""return !!$('.dri-timeline') && !field.value && $('#transcript').textContent.includes('会议纪要')
        && !$('#transcript').textContent.includes('项目改动')""")
    assert js("type('改成表格');$('#submit').click();return true")
    qtbot.waitUntil(lambda: len(c.data["jobs"]) == 3 and not c.active)
    assert c.data["jobs"][-1]["activityId"] == first
    assert "会议纪要已整理" in history[-1] and "项目改动" not in history[-1]
    assert js("$('#dri-activity-exit').click();return field.value==='主对话草稿'")
    assert js(
        """$('[data-tab="文件"]').click();return !!$('[data-file]') && panel.textContent.includes('项目评审.md')"""
    )
    _capture(qtbot, chat, "files")
    assert js("""$('[data-tab="自定义"]').click();return $('#dri-main-model').textContent.includes('跟随 DriFox')""")
    _capture(qtbot, chat, "custom")
    assert js("$('#dri-main-model').click();return true")
    qtbot.waitUntil(
        lambda: bool(js("return !![...root.querySelectorAll('button')].find(n=>n.textContent==='Model A')"))
    )
    assert js("[...root.querySelectorAll('button')].find(n=>n.textContent==='Model A').click();return true")
    qtbot.waitUntil(lambda: c.primary["modelKey"] == "Demo:one")
    assert js("return field.value==='主对话草稿'")
    chat.resize(355, 532)
    qtbot.waitUntil(lambda: js("return !!$('[data-activity-overlay]')"))
    js("""$('[data-tab="活动"]').click();$('[data-activity-id]').click();return true""")
    _capture(qtbot, chat, "narrow")
    assert js("return panel.hidden && $('#submit').getBoundingClientRect().right <= innerWidth")


def test_all_avatar_rigs_and_photo_framing(bot, qtbot):
    import base64

    from PyQt5.QtCore import QPointF, Qt
    from PyQt5.QtGui import QPainter, QPixmap

    from importlib import import_module

    avatars = import_module(bot.__name__ + ".avatar")
    assets = avatars.WEB / "assets" / "avatars"
    eyes = avatars.AVATARS["eyes"]
    assert {p.name for p in assets.iterdir() if p.suffix in {".png", ".webp"}} == set(eyes)
    assert len(eyes) == 114
    screens = set(avatars.AVATARS["screen"])
    shine = set(avatars.AVATARS["shine"])
    assert "11.png" in screens and screens.isdisjoint(shine) and screens | shine <= set(eyes)
    # 在统一的显示尺寸下验证每一张素材都加载原图，且闭眼的实际像素与睁眼不同。
    sheet = QPixmap(1000, 1200)
    sheet.fill(Qt.GlobalColor.white)
    for i, asset in enumerate([*eyes, "vector"]):
        source, rig = avatars.picture(bot.controller().primary, asset, "")
        assert not source.isNull()
        if asset != "vector":
            assert source.size().width() == 256 and rig == asset
        captures = []
        for ratio in (1, 0.085):
            rendered = QPixmap(100, 100)
            rendered.fill(Qt.GlobalColor.white)
            painter = QPainter(rendered)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.translate(50, 50)
            avatars.paint_avatar(painter, source, rig, ratio, QPointF())
            painter.end()
            captures.append(rendered.toImage())
        assert captures[0] != captures[1], asset
        if asset == "11.png":
            # 蓝焰的白色灯带真实收拢为发光的横线，额外高光不能替代眨眼。
            opened, closed = captures
            assert opened.pixelColor(37, 59).lightness() > closed.pixelColor(37, 59).lightness() + 85
            assert closed.pixelColor(37, 64).lightness() > 155
        painter = QPainter(sheet)
        painter.drawImage(i % 10 * 100, i // 10 * 100, captures[1])
        painter.end()
    if folder := os.environ.get("DRIFOX_SELFTEST_OUTPUT"):
        assert sheet.save(str(Path(folder) / "blink.png"))
    data = base64.b64encode((assets / "01.png").read_bytes()).decode()
    avatar = dict(image="data:image/png;base64," + data, crop="circle", zoom=2, focusX=0.45)
    framed, rig = avatars.picture(dict(avatar=avatar), "", "")
    assert rig is None and not framed.toImage().pixelColor(0, 0).alpha()
    assert framed.toImage().pixelColor(100, 100).alpha()
    assert avatars.picture({}, "../../01.png", "")[1] == "vector"
    assert avatars.picture(dict(avatar="legacy", color=None), "", "")[1] == "vector"


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_animated_bot_and_desktop_entry_share_selection(bot, qtbot):
    from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QApplication

    c = bot.controller()
    c.primary["avatar"] = {"shape": "pi-custom-079"}
    c.data["bots"].append(bot.store.new_bot("B"))
    chat, side = bot.webview.Chat(), bot.webview.Sidebar()
    for pane, w in [(chat, 760), (side, 230)]:
        qtbot.addWidget(pane)
        pane.resize(w, 560)
        pane.show()
        wait_web(qtbot, pane)

    def js(code):
        return evaluate(
            qtbot,
            chat,
            """const $=s=>root.querySelector(s), face=$('.dri-portrait .bt-mark'),
              field=$('#content');"""
            + code,
        )

    def bounds(pane, selector):
        return evaluate(
            qtbot,
            pane,
            f"""const node = root.querySelector('{selector}');
            return [getComputedStyle(node).animationName, node.getBoundingClientRect().top]""",
        )

    for pane, selector in [(chat, ".dri-portrait .bt-mark"), (side, "#list .bt-tile>.bt-mark")]:
        before = bounds(pane, selector)
        assert before[0] == "dri-breathe", before
        qtbot.waitUntil(lambda: bounds(pane, selector)[1] != before[1], timeout=2400)
    assert js("return face.querySelector('img').src.endsWith('custom-079.webp')")
    js("""window.dispatchEvent(new MouseEvent("pointermove",{clientX:740,clientY:550}));
      field.value='别弄丢这里的草稿';field.dispatchEvent(new Event('input'));
      return true""")
    qtbot.waitUntil(lambda: js('return Number(face.style.getPropertyValue("--bt-gx"))>0'))
    qtbot.waitUntil(lambda: js("return !!face.querySelector('canvas.dri-lids')"), timeout=5100)
    js("""$('#dri-main-more').click();$('[data-companion]').click();return true""")
    qtbot.waitUntil(lambda: bool(chat.companion and chat.companion.isVisible()))
    chip = chat.companion
    assert chip.timer.isActive() and chip.eyes == "custom-079.webp"
    assert c.current is c.primary and not c.data["jobs"]
    _capture(qtbot, chip, "floating")
    chip.place(QPoint(50, 50))

    def event(kind, offset):
        button = Qt.MouseButton.LeftButton
        point = QPointF(20, 20)
        e = QMouseEvent(kind, point, QPointF(70 + offset, 70), button, button, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(chip, e)

    c.select(c.data["bots"][1])
    qtbot.waitUntil(lambda: js("return $('#title').textContent.includes('B')"))
    event(QEvent.Type.MouseButtonPress, 0)
    event(QEvent.Type.MouseMove, 84)
    event(QEvent.Type.MouseButtonRelease, 84)
    assert chip.x() == 134 and c.current is not c.primary
    event(QEvent.Type.MouseButtonPress, 84)
    event(QEvent.Type.MouseButtonRelease, 84)
    qtbot.waitUntil(lambda: js("return field.value==='别弄丢这里的草稿'"))
    assert c.current is c.primary and not c.data["jobs"]

    assert js("""$('#dri-activity-toggle').click();$('[data-tab="自定义"]').click();
        $('.dri-profile .bt-avatar-trigger').click();return !!$('.dri-profile .bt-avedit')""")
    _capture(qtbot, chat, "choose-avatar")
    assert js("""const editor=$('.dri-profile .bt-avedit'), bounds=editor.getBoundingClientRect();
        const next=editor.querySelector('.bt-shape[aria-pressed=false]');next.click();
        return editor.isConnected && bounds.left>0 && bounds.right<=innerWidth""")
    qtbot.waitUntil(lambda: chip.eyes != "custom-079.webp" and c.primary["avatar"]["shape"] != "pi-custom-079")
    assert js("""$('.dri-profile .bt-avatar-trigger').click();$('.dri-rename').click();
        const rename=$('.dri-profile input');rename.value="小助手";rename.blur();return true""")
    qtbot.waitUntil(lambda: c.primary["name"] == "小助手" and js("return $('.dri-rename').textContent==='小助手'"))
    assert js("""$('[data-motion="lively"]').click();return true""")
    qtbot.waitUntil(lambda: chip.lively)
    assert js("return field.value==='别弄丢这里的草稿'")
    c.primary["avatar"] = {"shape": "pi-otter"}
    c.refresh()
    qtbot.waitUntil(lambda: chip.eyes == "11.png" and js("return !!$('.dri-profile canvas.dri-lids')"), timeout=8000)
    assert js("return face.querySelector('img').src.endsWith('11.png')")
    c.primary["avatar"] = {"shape": "pi-bot"}
    c.refresh()
    qtbot.waitUntil(lambda: chip.eyes == "vector")
    assert js("return !!face.querySelector('svg .bt-eyes')")
    assert js("""$('[data-motion="quiet"]').click();return true""")
    qtbot.waitUntil(lambda: js("return getComputedStyle(face).animationName==='none'"))
    assert not chip.timer.isActive()
    c.shutdown()
    assert not chip.isVisible() and not chip.timer.isActive()


def test_file_projection_uses_original_workdir_and_stored_attachments(bot, tmp_path, monkeypatch):
    from PyQt5.QtWidgets import QMessageBox

    c = bot.controller()
    origin = tmp_path / "原始 目录"
    origin.mkdir()
    report = origin / "a (v2).md"
    report.write_bytes(b"checked")
    upload = c.store.attach(report)
    c.primary["workDir"] = str(tmp_path)
    row = bot.store.line(
        c.primary["name"],
        "[报告](a%20(v2).md) [网页](https://example.com/doc) [锚点](#x) [共享](file://host/private.txt)",
        fileBase=str(origin),
        toolEvents=[
            {"file": str(report), "status": "completed"},
            {"file": str(tmp_path / "missing.zip"), "status": "failed"},
        ],
    )
    user = bot.store.line("User", "上传", attachments=[upload])
    c.primary["chat"].extend((user, row))
    snapshot = json.loads(c.api.web_state("team.bootstrap"))["data"]
    files = snapshot["bots"][0]["chat"]
    assert files[0]["deliveries"] == [dict(name=report.name, path=upload["path"], source="附件")]
    assert files[1]["deliveries"] == [dict(name=report.name, path=str(report), source="已写入")]
    assert "deliveries" not in row and "deliveries" not in user
    row["toolEvents"] = []
    assert bot.api.delivery.files(row)[0]["path"] == str(report)
    assert bot.api.delivery.source(c, dict(lineId=row["id"], path=str(report))) == (report.resolve(), report.name)
    assert bot.api.delivery.local_path(report.as_uri()) == str(report.resolve())
    assert bot.api.delivery.local_path("https://example.com/a.png") == ""
    confirmations = []

    def cancel(owner, title, text, **kwargs):
        confirmations.append(text)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", cancel)
    for href in ["a%20(v2).md", report.as_uri()]:
        assert c.api.invoke("team.file.open", dict(id=c.primary["id"], lineId=row["id"], href=href))["cancelled"]
        assert confirmations[-1].endswith(str(report))
    with pytest.raises(ValueError, match="仅支持"):
        c.api.invoke("team.file.open", dict(id=c.primary["id"], lineId=row["id"], href="file://server/private.txt"))


def test_activity_routing_migrates_existing_messages_and_preserves_ordinary_json(bot, qtbot, monkeypatch):
    activity = bot.activity

    c = bot.controller()
    primary = c.primary
    first = bot.store.line("User", "评审 DriFox 代码")
    reply = bot.store.line(primary["name"], "评审记录", botId=primary["id"])
    other = bot.store.line("User", "本周会议")
    primary["chat"] = [first, reply, other]
    c.data["jobs"] = [
        dict(
            id="old",
            targetId=primary["id"],
            botId=primary["id"],
            userId=first["id"],
            status="completed",
            task=first["text"],
        ),
        dict(
            id="meeting",
            targetId=primary["id"],
            botId=primary["id"],
            userId=other["id"],
            status="completed",
            task=other["text"],
        ),
    ]
    assert c.save()
    c.shutdown()
    second = bot.Controller(c.store.home.parent)
    observed = []
    example = '{"reply":"用户要求的 JSON","code":200}'

    def stream(cfg, messages, *rest):
        observed.append([m["content"] for m in messages[1:]])
        yield StreamEvent("content_delta", text=example)

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        assert [r["activityId"] for r in second.primary["chat"]] == ["old", "old", "meeting"]
        assert send(second, "继续 DriFox 的改动")["activityId"] == "old"
        qtbot.waitUntil(lambda: not second.active)
        assert observed[0] == ["评审 DriFox 代码", "评审记录", "继续 DriFox 的改动"]
        assert second.primary["chat"][-1]["text"] == example
        quoted = dict(id=primary["id"], lineId=other["id"], text=other["text"])
        assert send(second, "压缩到 100 字", references=[quoted])["activityId"] == "meeting"
        qtbot.waitUntil(lambda: not second.active)
        assert observed[-1][0] == "本周会议" and "评审记录" not in str(observed[-1])
        assert activity.related(second.data["jobs"], "新任务 评审 DriFox 代码") is None
        assert activity.related(second.data["jobs"], "实际测试看看")["activityId"] == "meeting"
        assert activity.related(second.data["jobs"], "用第二个")["activityId"] == "meeting"
        assert activity.metadata('解释 {"reply":"不要派发","assignments":[]} 的结构') is None
        with pytest.raises(ValueError, match="原活动"):
            send(second, "改成蓝色", activityId="missing")
    finally:
        second.shutdown()


def test_cancel_isolated_work_and_queued_messages_do_not_replay(bot, qtbot, monkeypatch):
    c = bot.controller()
    release = threading.Event()
    started = set()

    def stream(cfg, messages, *rest):
        task = messages[-1]["content"]
        started.add(task)
        yield StreamEvent("content_delta", text="先检查" + task)
        release.wait(5)
        yield StreamEvent("content_delta", text="最终答复")

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        a = send(c, "排查产品页面")
        b = send(c, "另外整理会议纪要")
        blocked = send(c, "补充一个要求", activityId=a["activityId"])
        cancelled = send(c, "也列出日期", activityId=b["activityId"])
        qtbot.waitUntil(lambda: len(started) == 2 and len(c.primary["chat"]) == 6)
        c.api.invoke("team.job.cancel", {"jobId": cancelled["jobId"]})
        assert len(c.queue) == 1 and c.queue[0][0]["id"] == blocked["jobId"]
        c.api.invoke("team.job.cancel", {"jobId": a["jobId"]})
        assert not c.queue and len(c.active) == 1
        assert next(iter(c.active.values())).job["id"] == b["jobId"]
        assert [job["status"] for job in c.data["jobs"]] == ["stopped", "running", "interrupted", "stopped"]
        assert c.data["jobs"][2]["unstarted"]
        proof = c.api.recovery({"action": "inspect", "jobId": a["jobId"]})
        assert "排查产品页面" in proof["result"] and "会议纪要" not in proof["result"]
    finally:
        release.set()
    qtbot.waitUntil(lambda: not c.active)
    assert c.data["jobs"][1]["status"] == "completed"
    assert started == {"排查产品页面", "另外整理会议纪要"}
    assert "最终答复" not in c.api.recovery({"action": "inspect", "jobId": a["jobId"]})["result"]
    fresh = bot.Controller(c.store.home.parent)
    try:
        assert not fresh.queue and not fresh.active
        assert fresh.data["jobs"][2]["status"] == "interrupted"
        assert fresh.data["jobs"][3]["status"] == "stopped"
    finally:
        fresh.shutdown()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_concurrent_activity_approvals_and_live_updates(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    c.primary.update(workDir=str(tmp_path), hostTools=["list"])
    calls = []

    def stream(cfg, messages, tools, session, token):
        if messages[-1]["role"] == "tool":
            calls.append(messages[-1])
            yield StreamEvent("content_delta", text="目录已核对。")
        else:
            yield StreamEvent("content_delta", text="我先核对目录。")
            yield StreamEvent("tool_call_begin", tool_call_id="ls", index=0, name="list")
            yield StreamEvent("tool_args_delta", index=0, text='{"path":"."}')

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(990, 710)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const $=s=>root.querySelector(s),field=$('#content');" + code)

    first = send(c, "核对发布包")
    qtbot.waitUntil(lambda: chat.approval is not None)
    qtbot.waitUntil(lambda: js("return !!$('.dri-progress-text') && !!$('.composer-wrap').offsetHeight"))
    assert js("""field.value='另外确认开发项目';field.dispatchEvent(new Event('input'));
        $('#submit').click();return true""")
    qtbot.waitUntil(lambda: sum(map(len, c.pending.values())) == 2)
    assert not calls
    assert js("$('#dri-activity-toggle').click();return true")
    qtbot.waitUntil(lambda: js("return root.querySelectorAll('[data-activity-id]').length===2"))
    assert js("$('[data-activity-id]').click();return true")
    qtbot.waitUntil(lambda: bool(chat.approval and chat.approval.request["activityTitle"] == "另外确认开发项目"))
    assert chat.approval.geometry().right() <= js("return $('#dri-activity').getBoundingClientRect().left")
    assert chat.approval.geometry().bottom() <= js("return $('.composer-wrap').getBoundingClientRect().top")
    _capture(qtbot, chat, "approval")
    chat.approval.once.click()
    qtbot.waitUntil(lambda: len(c.active) == 1 and len(calls) == 1 and chat.approval is None)
    assert c.data["jobs"][1]["status"] == "completed"
    assert c.data["jobs"][0]["id"] == first["jobId"] and c.data["jobs"][0]["status"] == "running"
    assert js("$('#dri-activity-exit').click();return true")
    qtbot.waitUntil(lambda: bool(chat.approval and chat.approval.request["activityTitle"] == "核对发布包"))
    chat.approval.stop()
    qtbot.waitUntil(lambda: not c.active and chat.approval is None)
    assert len(calls) == 1
    assert [job["status"] for job in c.data["jobs"]] == ["stopped", "completed"]
    final = next(row for row in c.primary["chat"] if row["text"] == "目录已核对。")
    assert [u["text"] for u in final["updates"]] == ["我先核对目录。"]
    assert final["toolEvents"][0]["status"] == "completed"


def test_voice_source_uses_host_provider_and_packs_wav(bot, monkeypatch):
    import io
    import wave

    from importlib import import_module

    speech = import_module(bot.__name__ + ".speech")

    model = bot.model
    audio = speech.Recording.__new__(speech.Recording)
    audio.rate = 16000
    audio.channels = 1
    audio.buffer = b"\x00\x02" * 8000
    audio.last_sound = 1
    wav = audio.finish()
    with wave.open(io.BytesIO(wav), "rb") as stream:
        assert stream.getframerate() == 16000 and stream.getnchannels() == 1
        assert stream.readframes(8000) == audio.buffer

    def choose(key, capability_type):
        assert key == "local-rec" and capability_type == "speech_recognition"
        return dict(capability_type=capability_type, 模型名称="example", API_URL="http://localhost/transcriptions")

    def request(url, **params):
        assert url == "http://localhost/transcriptions" and params["method"] == "POST"
        assert b"example" in params["data"] and wav in params["data"]
        assert "multipart/form-data" in params["headers"]["Content-Type"]
        return {"ok": True, "status": 200, "text": json.dumps({"text": "test"})}

    caps = {
        "provider.list": lambda: [
            dict(id="unused"),
            dict(id="local-rec", display_name="本地识别", capability_type="speech_recognition"),
        ],
        "model.config_for": choose,
        "net.http": request,
    }
    monkeypatch.setattr(model, "capability", caps.__getitem__)
    label, recognize = speech.recognizer(None)
    assert label == "本地识别" and recognize(wav) == {"text": "test"}
    caps["provider.list"] = lambda: []
    caps[speech.VOICE_INPUT] = lambda name, *args: True if name == "available" else {"text": "服务已复用"}
    assert speech.recognizer(None)[1](wav) == {"text": "服务已复用"}


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_voice_dictation_call_and_switch_cancellation(bot, qtbot, monkeypatch):
    from importlib import import_module

    speech = import_module(bot.__name__ + ".speech")

    c = bot.controller()
    chat = bot.webview.Chat()
    chat.resize(880, 650)
    qtbot.addWidget(chat)
    chat.show()
    wait_web(qtbot, chat)
    devices, said, recognized = [], [], []
    permit = False

    class Mic:
        def __init__(self):
            devices.append(self)
            self.closed = False

        def read(self, continuous):
            return False

        def finish(self):
            return b"sample"

        def close(self):
            self.closed = True

    def recognize(data):
        assert data == b"sample"
        recognized.append(data)
        return {"text": "明天见"}

    def stream(*args):
        yield StreamEvent("content_delta", text="明天见。")

    def speak(self, text):
        said.append(text)
        self.report("paused")

    monkeypatch.setattr(bot.model, "stream", stream)
    monkeypatch.setattr(speech, "Recording", Mic)
    monkeypatch.setattr(speech, "recognizer", lambda parent: ("模拟转写", recognize))
    monkeypatch.setattr(speech, "confirm", lambda *args: permit)
    monkeypatch.setattr(speech.Speech, "speak", speak)

    def js(code):
        return evaluate(qtbot, chat, "const $=s=>root.querySelector(s),field=$('#content');" + code)

    assert js("""field.value='草稿';field.dispatchEvent(new Event('input'));
        field.setSelectionRange(2,2);
        $('#dri-main-mic').click();return true""")
    qtbot.waitUntil(lambda: chat.speech is not None)
    assert not devices and not chat.speech.state
    permit = True
    assert js("""$('#dri-main-mic').click();return true""")
    qtbot.waitUntil(lambda: js("return !$('.dri-audio-bar').hidden"))
    _capture(qtbot, chat, "dictation")
    assert js("$('#dri-main-mic').click();return true")
    qtbot.waitUntil(lambda: js("return field.value==='草稿明天见'"))
    assert not c.data["jobs"] and devices[0].closed
    assert js("$('#dri-main-call').click();return true")
    qtbot.waitUntil(lambda: chat.speech.continuous and chat.speech.state == "listening")
    chat.speech.finish()
    qtbot.waitUntil(lambda: chat.speech.state == "paused")
    assert said == ["明天见。"]
    assert c.data["jobs"][0]["task"] == "明天见"
    assert js("return field.value==='草稿明天见'")
    chat.speech.control("next")
    assert not devices[-1].closed
    chat.hide()
    assert devices[-1].closed and not chat.speech.timer.isActive()
    assert recognized == [b"sample", b"sample"]
    assert not chat.speech.state and not c.active


def test_auto_model_uses_default_or_one_unambiguous_chat_provider(bot, monkeypatch):
    cfg = {"模型名称": "default", "API_URL": "http://localhost"}
    providers = [{"id": "mic", "capability_type": "speech_recognition", "is_current": True}, {"id": "local"}]
    options, calls = [], []

    def config_for(query):
        calls.append(query)
        return cfg if query in {"local", "local:default"} else {}

    caps = {
        "model.config": lambda: {},
        "provider.list": lambda: providers,
        "model.enumerate": lambda p: options,
        "model.config_for": config_for,
    }
    monkeypatch.setattr(bot.model, "capability", caps.__getitem__)
    assert bot.model._host_default() == cfg and calls == ["local"]
    calls.clear()
    providers.append({"id": "other"})
    assert bot.model._host_default() == {} and not calls
    providers[1]["is_current"] = True
    options.extend([{"name": "other"}, {"name": "default", "is_current": True}])
    assert bot.model._host_default() == cfg and calls == ["local:default"]
    caps["model.config"] = lambda: dict(cfg, 模型名称="preferred")
    assert bot.model._host_default()["模型名称"] == "preferred"


def test_chat_schedule_understands_explicit_actions_only(bot, monkeypatch):
    from datetime import datetime
    from importlib import import_module

    preview = import_module(bot.__name__ + ".chat_schedule").preview

    start = datetime(2026, 12, 31, 16, 8)

    def parse(text):
        return preview(text, start)

    assert parse("明天早上九点提醒我吃早餐")["label"] == "2027-01-01 09:00"
    assert parse("每周一 9:15 帮我检查项目")["when"] == dict(kind="weekly", time="09:15", weekdays=[1])
    assert parse("每个工作日下午三点半汇总数据")["when"]["time"] == "15:30"
    assert parse("每隔十分钟检查构建")["when"] == dict(kind="every", minutes=10)
    assert parse("十分钟后提醒我休息")["label"] == "2026-12-31 16:18"
    assert parse("明晚七点通知我下班")["label"] == "2027-01-01 19:00"
    for text in [
        "明天下午三点有会吗？",
        "明天九点开会",
        "每天早上九点吃什么好",
        "10分钟前检查文件",
        "能每天生成工作日报吗",
        "今天9点提醒我提交",
        "明天25点检查更新",
        "每天 12:71 运行任务",
        "新任务 每周六 18:00 运行测试",
        "我明天要开会",
        "今天提醒我",
        "每天9点提醒我吗？",
    ]:
        assert not parse(text), text


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_chat_schedule_confirmation_is_explicit_and_links_result(bot, qtbot, monkeypatch):
    c = bot.controller()
    c.clock.stop()
    calls = []

    def stream(cfg, messages, *rest):
        calls.append(messages[-1]["content"])
        yield StreamEvent("content_delta", text="已收到")

    monkeypatch.setattr(bot.model, "stream", stream)
    chat = bot.webview.Chat()
    qtbot.addWidget(chat)
    chat.resize(880, 710)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(
            qtbot,
            chat,
            """const $=s=>root.querySelector(s), field=$('#content'),
            send=t=>{field.value=t;field.dispatchEvent(new Event('input'));$('#submit').click()};"""
            + code,
        )

    assert js("send('每天上午九点检查工作计划');return true")
    qtbot.waitUntil(lambda: js("return !!$('.dri-schedule-preview[open]')"))
    assert not c.data["schedules"] and not calls
    _capture(qtbot, chat, "schedule")
    js("$('.dri-schedule-preview button').click();return true")
    qtbot.waitUntil(lambda: js("return !$('.dri-schedule-preview')"))
    assert not c.data["schedules"] and not calls and js("return field.value.includes('工作计划')")
    js("$('#submit').click();return true")
    qtbot.waitUntil(lambda: js("return !!$('#dri-confirm-schedule')"))
    token = c.api._chat_plan[0]
    js("$('#dri-confirm-schedule').click();return true")
    qtbot.waitUntil(lambda: len(c.data["schedules"]) == 1 and js("return !field.value && !!$('.dri-activity-link')"))
    assert not calls
    assert len(c.primary["chat"]) == 2 and "定时任务已创建" in c.primary["chat"][1]["text"]
    task = c.data["schedules"][0]
    assert task["when"]["time"] == "09:00" and task["prompt"] == "检查工作计划"
    with pytest.raises(ValueError, match="失效"):
        c.api.invoke("drifox.confirmSchedule", dict(token=token))
    js("$('.dri-activity-link').click();return true")
    qtbot.waitUntil(
        lambda: js("return !!$('.dri-timeline') && $('.dri-timeline').textContent.includes('定时任务已创建')")
    )
    assert js("return $('.dri-activity-intro').textContent.includes('下次')")
    task["nextAt"] = 1
    c.due()
    qtbot.waitUntil(lambda: len(calls) == 1 and not c.active)
    assert calls == ["检查工作计划"]
    assert c.data["jobs"][-1]["activityId"] == task["activityId"]
    assert len(c.data["schedules"]) == 1 and task["enabled"]
    qtbot.waitUntil(lambda: js("return $('.dri-timeline').textContent.includes('定时任务已触发')"))
    js("send('十分钟后提醒我休息');return true")
    qtbot.waitUntil(lambda: js("return !!$('#dri-confirm-schedule')"))
    js("$('.dri-schedule-preview button:nth-child(2)').click();return true")
    qtbot.waitUntil(lambda: len(calls) == 2 and not c.active)
    assert calls[-1] == "十分钟后提醒我休息" and len(c.data["schedules"]) == 1


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_uploaded_photo_can_move_and_be_shared_without_guessing_eyes(bot, qtbot, monkeypatch, tmp_path):
    from PyQt5.QtGui import QImage, QColor

    c = bot.controller()
    photo = tmp_path / "测试头像.png"
    pixels = QImage(840, 480, QImage.Format.Format_ARGB32)
    pixels.fill(QColor("#fab641"))
    assert pixels.save(str(photo))
    chosen = []

    def pick(*_):
        chosen.append(True)
        return str(photo), ""

    monkeypatch.setattr(bot.webview.QFileDialog, "getOpenFileName", pick)
    chat, side = bot.webview.Chat(), bot.webview.Sidebar()
    for pane, w in [(chat, 890), (side, 220)]:
        qtbot.addWidget(pane)
        pane.resize(w, 650)
        pane.show()
        wait_web(qtbot, pane)

    def js(code):
        return evaluate(qtbot, chat, """const $=s=>root.querySelector(s), face=$('.dri-profile .bt-mark');""" + code)

    assert js("""$('#dri-main-more').click();$('[data-companion]').click();return true""")
    qtbot.waitUntil(lambda: bool(chat.companion and chat.companion.isVisible()))
    assert js("""$('.dri-portrait').click();$('.dri-profile .bt-avatar-trigger').click();
      $('.dri-profile .bt-avedit-tab:nth-child(3)').click();$('.pi-avatar-dropzone').click();return true""")
    qtbot.waitUntil(lambda: bool(chosen))
    qtbot.waitUntil(lambda: bool(c.primary.get("avatar", {}).get("image")))
    qtbot.waitUntil(lambda: js("return face.querySelector('img')?.naturalWidth>0"))
    assert js("""return getComputedStyle(face).animationName==='dri-breathe' &&
        face.querySelector('.pi-avatar-photo')?.dataset.crop==='circle' &&
        face.querySelector('img').naturalWidth>face.querySelector('img').naturalHeight""")
    _capture(qtbot, chat, "photo")
    chip = chat.companion
    assert chip.eyes is None and chip.timer.isActive()
    assert chip.raster.toImage().pixelColor(100, 100).red() > 234
    assert chip.raster.toImage().pixelColor(1, 1).alpha() == 0
    assert js("""const square=[...root.querySelectorAll('.pi-avatar-shapes button')].find(b=>b.textContent==='方形');
      square.click();$('.bt-avatar-library-save button').click();return true""")
    qtbot.waitUntil(lambda: js("return !!$('.bt-library-pick')"))
    qtbot.waitUntil(lambda: c.primary["avatar"].get("crop") == "square")
    assert chip.raster.toImage().pixelColor(1, 1).alpha() == 255
    assert len(c.data["avatars"]) == 1 and c.data["avatars"][0]["name"] == photo.stem
    assert js("$('.bt-library-pick').click();return true")
    qtbot.waitUntil(lambda: bool(c.primary["avatar"].get("libraryId")))
    assert js("""$('.dri-profile .bt-avatar-trigger').click();$('.dri-activity-top button:last-child').click();
        return !!$('.dri-portrait .pi-avatar-photo')""")
    qtbot.waitUntil(lambda: evaluate(qtbot, side, "return !!root.querySelector('#list .pi-avatar-photo')"))
    assert js("return getComputedStyle($('.dri-portrait .bt-mark')).animationName==='dri-breathe'")
    assert c.primary["avatar"]["libraryId"] == c.data["avatars"][0]["id"]
    assert str(tmp_path) not in c.primary["avatar"]["image"]
    assert not c.data["jobs"]


def test_fragmented_reply_only_streams_display_text(bot, qtbot, monkeypatch):
    c = bot.controller()
    release = threading.Event()

    def stream(cfg, messages, *rest):
        for part in [" ", "{", '"tit', 'le":"检查材料",', '"re', "pl", 'y":', '"请提供']:
            yield StreamEvent("content_delta", text=part)
        release.wait(5)
        yield StreamEvent("content_delta", text='原稿。","needsInput":true,"assignments":[]}')

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        send(c, "材料检查")
        qtbot.waitUntil(lambda: len(c.primary["chat"]) == 2 and bool(c.primary["chat"][-1]["text"]))
        assert c.primary["chat"][-1]["text"] == "请提供"
    finally:
        release.set()
    qtbot.waitUntil(lambda: not c.active)
    assert c.primary["chat"][-1]["text"] == "请提供原稿。"
    assert c.data["jobs"][-1]["activityTitle"] == "检查材料" and c.data["jobs"][-1]["needsInput"]


def test_capacity_and_shutdown_do_not_replay_inflight_work(bot, qtbot, monkeypatch):
    c = bot.controller()
    gate = threading.Event()
    calls = []

    def stream(cfg, messages, *rest):
        calls.append(messages[-1]["content"])
        yield StreamEvent("content_delta", text="正在执行")
        gate.wait(8)
        yield StreamEvent("content_delta", text="已完成")

    monkeypatch.setattr(bot.model, "stream", stream)
    try:
        for i in range(7):
            send(c, f"新任务 {i}")
        qtbot.waitUntil(lambda: len(calls) == 4)
        assert len(c.active) == 4 and len(c.queue) == 3
        assert [j["status"] for j in json.loads(c.store.path.read_bytes())["jobs"]] == ["running"] * 4 + ["queued"] * 3
        c.shutdown()
        assert c.closed and not c.queue and not c.active
    finally:
        gate.set()
    fresh = bot.Controller(c.store.home.parent)
    try:
        assert len(calls) == 4 and not fresh.active and not fresh.queue
        assert [j["status"] for j in fresh.data["jobs"]] == ["stopped"] * 4 + ["interrupted"] * 3
        assert [j["task"] for j in fresh.data["jobs"] if j.get("unstarted")] == [f"新任务 {i}" for i in range(4, 7)]
    finally:
        fresh.shutdown()


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_long_activity_progress_tracks_stream_and_theme(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    manager = bot.webview.theme_manager
    monkeypatch.setattr(manager, "get_current_theme_id", lambda: "lumia")
    report = tmp_path / "发布检查清单.md"
    summary = (
        "**发布检查已完成。** 预览版的三项检查都通过了。\n\n"
        "| 检查项 | 结果 |\n| --- | --- |\n| 安装与首次启动 | 通过 |\n"
        "| 导入历史对话 | 已恢复草稿与附件 |\n| 后台任务 | 退出前能收到提醒 |\n\n"
        "**还需确认**\n\n- 公告发布日期\n- 支持团队的联系人\n"
    )
    report.write_bytes(summary.encode())
    pairs = [
        ("准备新版发布清单", "把准备工作分为文案、安装和用户数据三部分。"),
        ("汇总版本改动", "已按用户能看到的变化分组。"),
        ("核对安装说明", "安装路径和兼容版本已核对。"),
        ("更新帮助文档", "已补上快捷键和恢复草稿的说明。"),
        ("整理预览版反馈", "已汇总三项需要复测的功能。"),
        ("核对历史附件", "历史对话中的附件均能打开。"),
        ("补上定时任务的检查", "已添加后台提醒的验证步骤。"),
        ("按优先级排序", "首次启动和历史恢复优先检查。"),
        ("实际测试看看", summary + f"\n[发布检查清单]({report})"),
    ]
    replies = dict(pairs)
    release = threading.Event()

    def stream(cfg, messages, *rest):
        question = messages[-1]["content"]
        if question in replies:
            yield StreamEvent("content_delta", text=replies[question])
        elif question == "核对发布日期":
            yield StreamEvent("content_delta", text="正在比对公告日期。")
            if release.wait(7):
                yield StreamEvent("content_delta", text="文稿里还没有填日期。")
        else:
            yield StreamEvent(
                "content_delta",
                text=json.dumps(
                    dict(
                        reply="公告已整理好，发布日用周四还是周五？",
                        title="新版发布准备",
                        needsInput=True,
                        assignments=[],
                    )
                ),
            )

    monkeypatch.setattr(bot.model, "stream", stream)
    activity_id = ""
    for task, _ in pairs:
        ticket = send(c, task, activityId=activity_id)
        activity_id = ticket["activityId"]
        qtbot.waitUntil(lambda: not c.active)
        assert c.data["jobs"][-1]["status"] == "completed"
    chat = bot.webview.Chat()
    chat.resize(1090, 900)
    qtbot.addWidget(chat)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(qtbot, chat, "const $=s=>root.querySelector(s), panel=$('#dri-activity');" + code)

    assert js("$('#dri-activity-toggle').click();$('[data-activity-id]').click();return true")
    qtbot.waitUntil(lambda: js("return !!$('.dri-earlier') && !!$('.dri-delivery')"))
    assert js("""return panel.querySelectorAll('.dri-event').length===8 &&
        $('#transcript').scrollWidth <= $('#transcript').clientWidth+1 && !!$('#transcript table')""")
    _capture(qtbot, chat, "report")
    assert js("""$('.dri-earlier').click();return panel.querySelectorAll('.dri-event').length===9 &&
        panel.textContent.includes('把准备工作分为')""")
    try:
        send(c, "核对发布日期", activityId=activity_id)
        qtbot.waitUntil(
            lambda: js("return !!$('.dri-activity-intro') && $('.dri-activity-intro').textContent.includes('比对公告')")
        )
    finally:
        release.set()
    qtbot.waitUntil(lambda: not c.active)
    send(c, "准备公告", activityId=activity_id)
    qtbot.waitUntil(lambda: not c.active and js("return panel.textContent.includes('需要关注')"))
    assert js("return !!$('.dri-event [data-status=waiting]')")
    assert js("$('#dri-activity-exit').click();$('[data-activity-id]').click();return true")
    qtbot.waitUntil(lambda: js("return !!$('.dri-earlier') && !!$('.dri-activity-heading')"))
    assert js("return !panel.textContent.includes('---') && !panel.textContent.includes('| 检查项')")
    _capture(qtbot, chat, "progress")
    monkeypatch.setattr(manager, "get_current_theme_id", lambda: bot.webview.DEFAULT_DARK_THEME)
    chat.refresh_style()
    qtbot.waitUntil(lambda: js("return !!$('[data-main-chat][data-ds-dark-theme]')"))
    _capture(qtbot, chat, "dark")
    assert js("return !!$('.dri-timeline') && !panel.hidden && !!$('.dri-delivery')")


def test_reply_terms_and_files_stay_with_their_activity(bot, qtbot, monkeypatch, tmp_path):
    c = bot.controller()
    data = tmp_path / "库存样表.csv"
    data.write_bytes(b"apples,17\npears,38\n")
    inputs = []

    def stream(cfg, messages, *rest):
        inputs.append(messages)
        if len(inputs) == 1:
            yield StreamEvent("content_delta", text="导入逻辑已检查，Mac 上还有改动需要复核。")
        elif len(inputs) == 4:
            yield StreamEvent(
                "content_delta",
                text=json.dumps(dict(reply="周四还是周五发公告？", title="发布公告", needsInput=True, assignments=[])),
            )
        else:
            yield StreamEvent("content_delta", text="已核对。")

    monkeypatch.setattr(bot.model, "stream", stream)

    def request(text, **opts):
        topic = send(c, text, **opts)["activityId"]
        qtbot.waitUntil(lambda: not c.active)
        return topic

    first = request("验证库存导入", attachments=[c.store.attach(data)])
    assert request("审核我mac上修改") == first
    assert request("实际测试看看") == first
    assert all("pears,38" in str(history) for history in inputs)
    second = request("另外拟一份公告")
    assert second != first
    third = request("帮我查天气")
    assert third not in (first, second)
    assert request("周五") == second
    assert "周四还是周五" in str(inputs[-1]) and "天气" not in str(inputs[-1])
    assert all("pears,38" not in str(history) and "库存" not in str(history) for history in inputs[3:])
    assert request("新任务 Mac 键盘推荐") not in (first, second, third)
    assert "pears,38" not in str(inputs[-1])


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_every_picker_avatar_moves_and_can_be_paused_in_servo(bot, qtbot, monkeypatch):
    chat = bot.webview.Chat()
    monkeypatch.setattr(bot.webview.theme_manager, "get_current_theme_id", lambda: "lumia")
    chat.resize(770, 770)
    qtbot.addWidget(chat)
    chat.show()
    wait_web(qtbot, chat)

    def js(code):
        return evaluate(
            qtbot,
            chat,
            """const $=s=>root.querySelector(s), app=$('[data-main-chat]'),
            gallery=$('#avatar-fixture'), marks=()=>[...gallery.querySelectorAll('.bt-mark')];"""
            + code,
        )

    # 从真正的选择器逐页读形象，使用应用自身的头像控件，避免向个人设置写入 115 次选择。
    assert js("""
        $('#dri-activity-toggle').click();
        $('[data-tab="自定义"]').click();
        $('.dri-profile .bt-avatar-trigger').click();
        const grid=document.createElement('div');
        grid.id='avatar-fixture';
        grid.style.cssText='position:absolute;inset:0;display:grid;grid-template-columns:repeat(11,1fr);'
          +'justify-items:center;align-items:center;pointer-events:none;background:white;z-index:300';
        app.append(grid);
        for(let page=0;page<10;page++){
          for (const mark of root.querySelectorAll('.bt-avedit .bt-shape .bt-mark')) {
            const shape=mark.dataset.shape;
            const preview=DriBotControls.avatarTrigger({id:shape,avatar:{shape}},()=>{},48);
            grid.append(preview.querySelector('.bt-mark'));
          }
          const next=$('[aria-label="下一页头像"]');
          if (!next || next.disabled) break;
          next.click();
        }
        $('.dri-profile .bt-avatar-trigger').click();
        return new Set([...grid.children].map(node=>node.dataset.shape)).size===115;
    """)
    qtbot.waitUntil(
        lambda: js("""return marks().every(m=>m.querySelector('.bt-raster')?.naturalWidth ||
        m.querySelector('.bt-eye'))"""),
        timeout=12000,
    )
    assert js("""return marks().length===115 && marks().every(m=>getComputedStyle(m).animationName==='dri-breathe') &&
        new Set(marks().map(m=>m.querySelector('.bt-raster')?.getAttribute('src')).filter(Boolean)).size===114""")
    js("""for(const m of marks()) m.firstY=m.getBoundingClientRect().top;return true""")
    qtbot.waitUntil(
        lambda: js("""for (const m of marks()) if (m.firstY!==m.getBoundingClientRect().top) m.moved=true;
        return marks().every(m=>m.moved)"""),
        timeout=5000,
    )
    _capture(qtbot, chat, "all-avatars")
    assert js("""$('[data-motion="quiet"]').click();return true""")
    qtbot.waitUntil(lambda: js("""return marks().every(m=>getComputedStyle(m).animationName==='none')"""))
    first = js("return marks().map(m=>m.getBoundingClientRect().top)")
    qtbot.wait(150)
    assert first == js("return marks().map(m=>m.getBoundingClientRect().top)")
