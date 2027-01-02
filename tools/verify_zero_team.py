"""由 verify_zero_reload.py --team 启动，实际运行团队工具和成员审批。仅模型返回本机脚本应答。"""

import json
import re
from time import monotonic, sleep
from unittest.mock import patch

from tools.eol_guard import write_text_keep_eol as write

_BUSY = "请先核对分工，留意接下来的文件读取申请。"
_READ = ("核对交付清单中的文件。", "同步检查计划中的示例文件。", "再读取一次刚才的文件。", "请在交接后重新核对文件。")
_WRITE = ("请在临时目录保存本轮检查记录。", "请在临时目录创建重复的副本。")
_MARKER = "DRIFOX_APPROVED_READ"
_DENIED = "文件已由开发成员核对，无需重复读取"


def _tool(call_id, name, **args):
    return {
        "index": 0,
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    }


class TeamRun:
    """根据客户端实际发送的工具回执推进，每个操作只下发一次。"""

    def __init__(self, root):
        self.root = root
        self.ids = set()
        self.tickets = []

    def tool_request(self, handler, request):
        handler.chunks = 2
        messages = request.get("messages", [])
        whole = json.dumps(messages, ensure_ascii=False)
        if "对话标题助手" in whole or "根据对话生成标题" in whole:
            handler.reply = "核验团队协作"
            return
        if "请核对单条通知，收到后回复。" in whole:
            # 与 HY 实际回信相同的尾部条件。闭合围栏后直接停流，没有换行或下一个分块。
            handler.reply = '邮件已收到，已经核对。\n\n```json\n{"verified": true}\n```'
            handler.chunks = 8
            handler.interval = 0.1
            return
        actions = {m.get("tool_call_id", ""): str(m.get("content", "")) for m in messages if m["role"] == "tool"}
        steps = self.root / "steps"
        if steps.is_file():
            spec = json.loads(steps.read_text())
            prefix = spec["prefix"]
            if prefix == "review":
                return self._review(handler, request, whole, actions)
            if spec["prompt"] in whole:
                if prefix == "lifecycle01" and "默认轨道" in whole:
                    write(self.root / "create-prompt", "1")
                responses = [v for k, v in actions.items() if k.startswith("call_" + prefix + "_")]
                n = len(responses)
                call_id = f"call_{prefix}_{n}"
                if n < len(spec["calls"]) and call_id not in self.ids:
                    self.ids.add(call_id)
                    name, args = spec["calls"][n]
                    return _tool(call_id, name, **args)
                write(self.root / (prefix + ".json"), json.dumps(responses))
                handler.reply = "本次核对已结束。"
                return
        handler.reply = "邮件已收到，已经核对。"

    def _review(self, handler, request, whole, actions):
        found = re.findall(r"request_id=(approval_[0-9a-f]{32})", whole)
        if _BUSY in whole or found:
            if not found:
                write(self.root / "busy", "1")
                start = monotonic()
                while not (self.root / "release").exists() and monotonic() - start < 12:
                    sleep(0.04)
                handler.reply = "已核对分工。"
                return
            names = {t.get("function", {}).get("name") for t in request.get("tools", [])}
            if "team_review_permission" not in names:
                write(self.root / "missing-tool", json.dumps(sorted(map(str, names))))
                handler.reply = "审批工具不可见。"
                return
            for token in found:
                if token in self.tickets:
                    continue
                self.tickets.append(token)
                if len(self.tickets) == 3:
                    # 第三份申请已进入 Leader 上下文，切回来后才发第一个字节。
                    write(self.root / "third-ready", "1")
                    start = monotonic()
                    while not (self.root / "leader-returned").exists() and monotonic() - start < 15:
                        sleep(0.025)
                allow = len(self.tickets) in (1, 4, 6)
                return _tool(
                    "call_" + token,
                    "team_review_permission",
                    request_id=token,
                    decision="allow" if allow else "deny",
                    reason="文件在本次核对范围内" if allow else _DENIED if len(self.tickets) <= 3 else "不需要重复写入",
                )
            if all("call_" + token in actions for token in found):
                write(self.root / "decisions", str(len(self.tickets)))
            handler.reply = {
                2: "已批准开发成员读取文件，计划成员无需重复读取。",
                3: "已拒绝重复读取。",
                4: "已同意保存本轮检查记录。",
                5: "已拒绝创建重复副本。",
                6: "我已接任，批准本次核对。",
            }.get(len(self.tickets), "已完成审批。")
            return
        # 交接后同一会话先前已有读写记录，只响应最后一个指令。
        latest = max(_WRITE + _READ, key=whole.rfind)
        if latest not in whole:
            handler.reply = "已收到。"
            return
        for index, prompt in enumerate(_WRITE):
            if prompt != latest:
                continue
            call = f"call_writer_{index}"
            if call in actions:
                write(self.root / call, actions[call])
                handler.reply = "检查记录已保存。" if index == 0 else "未创建重复副本。"
                return
            if call not in self.ids:
                self.ids.add(call)
                return _tool(
                    call,
                    "write",
                    description="保存核对记录",
                    path=str(self.root / f"report-{index}.txt"),
                    content="核对完成",
                )
        for index, prompt in enumerate(_READ):
            if prompt != latest:
                continue
            call = f"call_reader_{index}"
            if call in actions:
                write(self.root / call, actions[call])
                handler.reply = "文件内容已核对。" if index in (0, 3) else "审批未通过，已停止读取。"
                return
            if call not in self.ids:
                self.ids.add(call)
                return _tool(call, "read", path=str(self.root / "sample.txt"))
        handler.reply = "已收到。"


def _mail_quotes(chat):
    for i in range(chat.chat_layout.count()):
        card = chat.chat_layout.itemAt(i).widget()
        blocks = getattr(card, "_content_data", None)
        if isinstance(blocks, list):
            for block in blocks:
                if block.get("custom_type") == "team_mail":
                    yield card, block["data"]


def _mail_view(chat, match):
    for card, data in _mail_quotes(chat):
        if match(data) and card.viewer and getattr(card.viewer, "_is_js_ready", False):
            return card.viewer


def _exercise_review(root, chat, manager, by, wait, change, submit, snap):
    """让忙碌的 Leader 同时收到两份申请，随后原成员申请相同参数，检验授权范围和生命周期。"""
    write(root / "steps", json.dumps({"prefix": "review"}))
    write(root / "sample.txt", _MARKER)
    prompted = []
    chat.backend.permission_requested.connect(lambda *args: prompted.append(args))  # 监测任何意外人工审批
    yield from submit(_BUSY)
    yield from wait(lambda: (root / "busy").exists(), "leader active")

    def request(i, sid=None):
        yield from change(sid or by["plan" if i == 1 else "build"])
        controller = chat._tool_permission_controller
        controller.set_user_toggle("read", False)
        controller.set_user_tool_policy("read", "ask")
        yield from submit(_READ[i])

    def result(i):
        output = root / f"call_reader_{i}"
        missing = root / "missing-tool"
        yield from wait(lambda: output.exists() or prompted or missing.exists(), "review " + str(i), 14)
        assert not missing.exists(), missing.read_text()
        assert not prompted
        data = output.read_text()
        if i in (0, 3):
            assert _MARKER in data, data
        else:
            assert _DENIED in data and _MARKER not in data, data

    for i in [0, 1]:
        yield from request(i)
        yield from wait(lambda: manager.pending_permission_count() == i + 1 or prompted, "pending " + str(i))
        assert not prompted
    yield 200
    write(root / "release", "1")
    for i in [0, 1]:
        yield from result(i)
    assert chat._current_session_id == by["plan"]
    yield from wait(lambda: (root / "decisions").is_file() and (root / "decisions").read_text() == "2", "two decisions")
    yield 600
    yield from request(2)
    yield from wait(lambda: (root / "third-ready").exists(), "leader before first token")
    assert chat._current_session_id == by["build"]
    yield from change(by["leader"])

    def review_view():
        return _mail_view(chat, lambda data: data.get("review") and data.get("from_window") == by["plan"])

    # 不能把第 3 份申请刷到第 1、2 份所在的回复卡上。
    def visible_reviews():
        return [data["from_window"] for _, data in _mail_quotes(chat) if data.get("review")]

    expected = [by["build"], by["plan"], by["build"]]
    try:
        yield from wait(lambda: review_view() and visible_reviews() == expected, "three pending quotes", 8)
        assert chat._is_streaming and manager.pending_permission_count() == 1
        yield 400
        snap("before-reply")
    finally:
        write(root / "leader-returned", "1")
    yield from result(2)
    yield from wait(lambda: (root / "decisions").read_text() == "3", "one-time decision")
    assert not prompted and not manager.pending_permission_count()
    yield from wait(lambda: not chat._is_streaming, "leader settled")
    # 同一轮里第二位申请人的详情和跳转必须指向他自己的会话。
    yield from wait(review_view, "review quote ready")
    assert visible_reviews() == expected
    yield 450
    snap("leader")
    selector = (
        "Array.from(document.querySelectorAll('.smp-quote[data-kind=approval]')).find(el => "
        "JSON.parse(el.querySelector('.smp-foot button').dataset.content).from_window === "
        + json.dumps(by["plan"])
        + ")"
    )
    expanded = []
    review_view().page().runJavaScript(
        "(() => {const el = " + selector + "; if (!el || el.dataset.expanded !== 'false') return ''; "
        "el.querySelector('.smp-who').click();return el.dataset.expanded + ' ' + el.textContent;})()",
        expanded.append,
    )
    yield from wait(lambda: bool(expanded), "review expanded")
    details = expanded[0]
    assert details.startswith("true ") and all(t in details for t in ("权限申请", "sample.txt", "工作目录")), details
    assert "request_id" not in details and "team_review_permission" not in details, details
    yield 400
    snap("review")
    review_view().page().runJavaScript(selector + ".querySelector('.smp-foot button').click()")
    yield from wait(lambda: chat._current_session_id == by["plan"], "review sender opened")
    yield from change(by["leader"])
    # plan 角色原生要求确认 write。保持 Leader 在前台，由文件监听器调度后台成员。
    rid = manager.get_member_run_id(by["leader"])
    for index, prompt in enumerate(_WRITE):
        assert manager.send_task(by["leader"], "leader", "plan@" + by["plan"], prompt, from_run_id=rid, to_run_id=rid)
        out = root / f"call_writer_{index}"
        yield from wait(lambda: out.is_file() or prompted, "background review", 12)
        assert not prompted and chat._current_session_id == by["leader"]
        dest = root / f"report-{index}.txt"
        if index == 0:
            assert dest.read_text() == "核对完成"
        else:
            assert not dest.exists() and "不需要重复写入" in out.read_text()
        yield from wait(
            lambda: (
                not manager.get_running_tasks(by["plan"])
                and not manager.get_pending_tasks(by["plan"])
                and not chat._is_streaming
            ),
            "settled",
        )
    yield 600
    snap("writes")
    assert not prompted and not manager.pending_permission_count()
    saved = chat.backend.session_store.get_full_messages(by["leader"])
    routes = [m["_team_mail"] for m in saved if str(m.get("_team_mail", {}).get("id", "")).startswith("approval_")]
    assert len(routes) == len(set(m["id"] for m in routes)) == 5
    assert [m["from_window"] for m in routes] == [by[k] for k in ("build", "plan", "build", "plan", "plan")], routes

    def handover(successor):
        # 接任者并未改变其角色名，审批仍应路由给它。
        write(root / "steps", json.dumps({"prefix": "review"}))
        other = by["plan"] if by["build"] == successor else by["build"]
        yield from request(3, other)
        yield from result(3)
        yield from wait(lambda: (root / "decisions").read_text() == "6", "handover decision")
        yield from change(successor)
        yield from wait(lambda: not chat._is_streaming, "successor settled")
        saved = chat.backend.session_store.get_full_messages(successor)
        routed = [m["_team_mail"] for m in saved if str(m.get("_team_mail", {}).get("id", "")).startswith("approval_")]
        assert len(routed) == 1 and routed[0]["from_window"] == other and routed[0]["to_window"] == successor
        assert not prompted
        (root / "steps").unlink()
        yield 500
        snap("handover")

    return handover


def _exercise_mail_retry(root, chat, tm, manager, wait, snap):
    """以一次本地 403 验证失败停留、人工重试、来信去重与结束团队。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QAbstractButton, QApplication

    def button(name):
        return next(
            (
                w
                for w in QApplication.allWidgets()
                if isinstance(w, QAbstractButton) and w.objectName() == name and w.isVisible()
            ),
            None,
        )

    def click(name):
        target = button(name)
        assert target is not None and target.isEnabled(), name
        QTest.mouseClick(target, Qt.MouseButton.LeftButton)

    tm.enter_new_chat()
    yield from wait(lambda: button("team-collaboration"), "team button")
    click("team-collaboration")
    yield from wait(lambda: button("teamConfirm"), "team dialog")
    yield 360
    snap("team-picker")
    click("teamConfirm")
    yield from wait(lambda: len(manager.get_members()) == 4, "team created")
    members = {m["agent_name"]: m["window_id"] for m in manager.get_members()}
    sid = members["leader"]
    yield from wait(lambda: chat._current_session_id == sid, "team leader")
    run_id = manager.get_member_run_id(sid)
    yield 300
    fail = root / "team-model-failure"
    write(fail, "1")
    try:
        assert manager.send_task(
            members["build"], "build", "leader", "请核对单条通知，收到后回复。", from_run_id=run_id, to_run_id=run_id
        )
        yield from wait(
            lambda: sid in chat.backend.team_view(sid).get("failed", ()) and not chat._is_streaming and button("errorCardRetry"),
            "retry available",
            15,
        )
        yield 600
        assert len(manager.get_pending_tasks(sid)) == 1 and not manager.get_running_tasks(sid)
        assert manager.get_member_runtime_status(sid) == "idle"
        snap("retry")
        click("team-collaboration")
        yield from wait(lambda: button("teamLeaveOne"), "leave despite failure")
        assert button("teamLeaveOne").isChecked()
        yield 380
        snap("exit-error")
        click("teamCancel")
        yield 300
    finally:
        fail.unlink(missing_ok=True)
    draft = "重试时保留的草稿"
    chat.input_area.setPlainText(draft)
    session = chat.session_manager.get_current_session()
    before = len(session.messages)
    click("errorCardRetry")
    yield from wait(
        lambda: manager.get_mailbox_mails(sid)[0]["status"] == "done" and not chat._is_streaming, "mail recovered", 15
    )
    yield 700
    assert len(manager.get_mailbox_mails(sid)) == 1 and sid not in chat.backend.team_view(sid).get("failed", ())
    assert chat.input_area.toPlainText() == draft and not button("errorCardRetry")
    assert len([m for m in session.messages if m.get("_hook_event") == "TeamMail"]) == 1
    assert len(session.messages) == before + 1 and session.messages[-1]["role"] == "assistant"
    quotes = [(card.role, data.get("id"), data.get("event_id")) for card, data in _mail_quotes(chat)]
    assert len(quotes) == 1, quotes
    snap("recovered")
    replies = [
        widget
        for i in range(chat.chat_layout.count())
        if getattr((widget := chat.chat_layout.itemAt(i).widget()), "role", "") == "assistant"
    ]
    reply = replies[-1].viewer
    state = []
    reply.page().runJavaScript(
        "[document.body.innerText.includes('verified'), !!document.getElementById('dfx-stream-note')]", state.append
    )
    yield from wait(lambda: bool(state), "delivery markdown")
    assert state == [[True, False]] and not getattr(reply, "_fence_note_shown", False), state
    # 用户自己的消息失败时没有待办邮件。也必须能直接离开，不能卡在“忙碌”。
    write(fail, "1")
    try:
        QTest.mouseClick(chat.input_area.send_btn, Qt.MouseButton.LeftButton)
        yield from wait(lambda: button("errorCardRetry") and not chat._is_streaming, "direct failure", 15)
        yield 380
        assert not chat._session_is_running(sid) and manager.get_member_runtime_status(sid) == "idle"
        click("team-collaboration")
        yield from wait(lambda: button("teamDisband"), "disband after failure")
        assert button("teamDisband").isChecked()
        yield 350
        click("teamConfirm")
        yield from wait(lambda: not manager.get_members(), "team left")
        yield 650
        labels = []
        for role, member in members.items():
            row = chat.history_manager.get_session_by_session_id(member)
            assert row and not row.get("team_run_id") and not row.get("team_members")
            assert not (row.get("metadata") or {}).get("team")
            if role != "leader":
                labels.append(row["title"])
                assert row["title"].startswith(role + "@"), row["title"]
        assert len(set(labels)) == 3
        assert chat.title_edit.text() == session.topic_summary
        snap("left-history")
        # 点旧来信的真实链接。目标只作为普通历史会话打开，不得重新组队。
        viewer = _mail_view(chat, lambda data: data.get("from_window") == members["build"])
        assert viewer is not None
        viewer.page().runJavaScript("document.querySelector('.smp-foot button').click()")
        yield from wait(lambda: chat._current_session_id == members["build"], "open after leaving", 7)
        yield 600
        assert not manager.get_members() and not chat._team_run_id
        assert button("team-collaboration").text() == "团队"
        snap("former-member")
    finally:
        fail.unlink(missing_ok=True)


def drive_team(root, chat, tm, wait):
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QInputDialog

    tm.resize(1220, 860)
    manager = chat._get_team_manager()
    box = chat.input_area

    def snap(stage):
        assert tm.grab().save(str(root / f"stage-{stage}.png"))

    def active(run=None):
        return {m["agent_name"]: m["window_id"] for m in manager.get_members(run_id=run)}

    def change(sid):
        tm._select_team_member(sid)
        yield from wait(lambda: chat._current_session_id == sid, "member-open")
        yield 250

    def submit(prompt):
        yield from wait(lambda: not chat._is_streaming, "can submit")
        box.setPlainText(prompt)
        yield 100
        assert box.send_btn.isEnabled()
        QTest.mouseClick(box.send_btn, Qt.LeftButton)

    def run(prefix, *calls):
        prompt = (
            "/team --create=请组建交付核对团队" if prefix == "lifecycle01" else "请核对团队协作步骤 " + prefix + "。"
        )
        write(root / "steps", json.dumps(dict(prefix=prefix, calls=calls, prompt=prompt), ensure_ascii=False))
        yield from submit(prompt)
        yield from wait(lambda: (root / (prefix + ".json")).is_file() and not chat._is_streaming, prefix, 15)
        responses = json.loads((root / (prefix + ".json")).read_text())

        assert len(responses) == len(calls), responses
        return responses

    def manage(action, **args):
        return "team_manage", dict(action=action, **args)

    def task(action, **args):
        return "team_task", dict(action=action, **args)

    def send(target, text, tid=""):
        return "team_send_message", dict(to_agent=target, message=text, task_id=tid)

    def finish(report):
        write(root / "result.json", json.dumps(report))

    def create(name, roles):
        return manage(
            "create", team_name=name, team_role="测试协作", members=[dict(agent_name=r, description=r) for r in roles]
        )

    yield from submit("/team --join=leader")
    sid = chat._current_session_id
    yield from wait(lambda: manager.is_team_member(sid), "manual join")
    assert manager.get_leader_window_id(run_id=manager.get_member_run_id(sid)) == sid
    yield from submit("/team --leave")
    yield from wait(lambda: not manager.is_team_member(sid), "manual leave")
    yield from run("lifecycle01", create("交付核对", ["build", "plan"]), manage("list"))
    assert (root / "create-prompt").is_file()
    origin = chat._current_session_id
    by = active()

    snap("created")
    assert set(by) == {"leader", "build", "plan"}
    leader = by["leader"]
    rid = manager.get_member_run_id(leader)
    assert rid and not manager.is_team_member(origin) and rid in manager.origin_runs(origin)
    yield from wait(lambda: getattr(tm._team_tray, "enter", None), "origin tray")
    tray = tm._team_tray
    with patch.object(QInputDialog, "getMultiLineText", return_value=("请核对本次交付的计划。", True)):
        tray.send.click()
    yield from wait(lambda: manager.origin_runs(origin)[rid].get("reply"), "origin-ack")
    assert chat._current_session_id == origin
    tray.enter.click()
    yield from wait(lambda: chat._current_session_id == leader, "open leader")
    yield 450
    yield from run("lifecycle02", manage("add", agent_name="review", role="审查"), manage("list"))
    by = active(rid)
    assert len(by) == 4
    responses = yield from run(
        "lifecycle03",
        task("create", title="页面核对"),
        task("create", title="审核结果", assignee="review", depends_on=["T-001"]),
        task("list"),
    )
    assert [t["id"] for t in manager.get_team_tasks(leader)["items"]] == ["T-001", "T-002"]
    assert responses[2].index("T-002") < responses[2].index("T-001")
    assert not manager.get_mailbox_mails(by["review"])
    yield from change(by["build"])
    yield from run(
        "lifecycle04",
        task("claim", task_id="T-001"),
        task("update", task_id="T-001", progress=60),
        task("update", task_id="T-001", status="completed"),
    )
    yield from wait(
        lambda: any(m.get("status") == "done" for m in manager.get_mailbox_mails(by["review"])), "dependent assignment"
    )
    yield from change(leader)
    yield from run(
        "lifecycle05",
        send("build", "请确认已完成的任务。", "T-001"),
        send(["plan", "review"], "请各自补充核对记录。"),
        send("*", "请准备交付。"),
    )
    yield 1200
    snap("tools")

    tab = "wp-tab:team-board"
    yield from wait(lambda: tab in tm.titleBar._tabs, "board-entry")
    QTest.mouseClick(tm.titleBar._tabs[tab], Qt.LeftButton)
    board = tm._content_area.currentWidget()
    yield from wait(lambda: board.table.rowCount() == 2, "board-tasks")
    snap("board")
    board.tabs.setCurrentIndex(1)
    yield from wait(lambda: len(board.flow_model.mails) >= 8, "board-mail")
    board.flow.selectRow(board.flow_model.rowCount() - 1)
    yield 350
    snap("flow")
    assert board.detail.toPlainText()
    tm._show_conversation_view()
    yield 300
    yield from wait(
        lambda: all(not manager.get_pending_tasks(m) and not manager.get_running_tasks(m) for m in by.values()),
        "drained",
    )
    assert [len(manager.get_mailbox_mails(by[k])) for k in ("leader", "build", "plan", "review")] == [1, 2, 2, 3]
    assert all(m["status"] == "done" for key in by.values() for m in manager.get_mailbox_mails(key))
    yield from change(by["build"])
    mail = next(m for m in manager.get_mailbox_mails(by["build"]) if m.get("team_task_id") == "T-001")
    resp = yield from run(
        "lifecycle06",
        task("read_mail", task_id=mail["id"], limit=3),
        task("read_mail", task_id=mail["id"], offset=3),
        task("list", since_version=1, limit=1),
    )
    assert json.loads(resp[0])["text"] + json.loads(resp[1])["text"] == "请确认已完成的任务。"
    assert "m=true" in resp[2]
    yield from change(by["review"])
    resp = yield from run(
        "lifecycle07",
        task("read_mail", task_id=mail["id"]),
        task("update", task_id="T-002", status="blocked", blocked_reason="等待复核"),
        task("update", task_id="T-002", assignee="plan"),
    )
    assert (
        "没有这封邮件" in resp[0]
        and json.loads(resp[1])["status"] == "blocked"
        and json.loads(resp[2])["owner"] == "plan"
    ), resp
    yield from wait(
        lambda: not manager.get_running_tasks(by["plan"]) and not manager.get_pending_tasks(by["plan"]), "reassigned"
    )
    yield from change(by["plan"])
    resp = yield from run(
        "lifecycle08",
        task("update", task_id="T-002", status="in_progress"),
        task("update", task_id="T-002", status="completed"),
        task("update", task_id="T-002", status="completed"),
    )
    assert json.loads(resp[1])["progress"] == 100 and json.loads(resp[2])["outcome"] == "already_completed", resp
    yield from change(leader)
    resp = yield from run(
        "lifecycle09", task("delete", task_id="T-002"), task("list", status="completed"), manage("list")
    )
    assert json.loads(resp[0])["deleted"] and "T-001" in resp[1] and "T-002" not in resp[1]
    handover = yield from _exercise_review(root, chat, manager, by, wait, change, submit, snap)
    from plugins.qt_frontend.dependencies import templates

    yield from submit("/team --save=qa-reload-test")
    yield from wait(lambda: templates().exists("qa-reload-test"), "saved")
    assert templates().exists("qa-reload-test")
    assert {a.agent_name for a in templates().load("qa-reload-test").agents} == set(by)
    yield from run("lifecycle10", manage("remove", agent_name="review"), manage("list"))
    assert set(active(rid)) == {"leader", "plan", "build"}
    yield from run("lifecycle11", manage("leave"))
    yield from wait(lambda: not manager.is_team_member(leader), "leave confirmed")
    assert manager.get_leader_window_id(run_id=rid) in [by["plan"], by["build"]]
    nextlead = manager.get_leader_window_id(run_id=rid)
    yield from handover(nextlead)
    from plugins.qt_frontend.widgets.common_dialogs import ConfirmDialog

    with patch.object(ConfirmDialog, "exec_", lambda obj: obj.confirmed.emit()):
        yield from submit("/team --load=qa-reload-test")
    yield from wait(lambda: len(manager.get_members()) == 6, "reload team")
    other = manager.get_member_run_id(chat._current_session_id)
    assert other != rid and set(active(other)) == set(by)
    receiver = active(other)["leader"]
    yield from change(receiver)
    mail_id = manager.send_task(
        nextlead,
        manager.get_member_agent_name(nextlead),
        "leader@" + receiver,
        "请和上一组确认交付范围。",
        from_run_id=rid,
        to_run_id=other,
    )
    assert mail_id

    def cross_view():
        return _mail_view(chat, lambda data: data.get("id") == mail_id)

    yield from wait(lambda: cross_view() and not chat._is_streaming, "cross-team quote")
    yield 500
    snap("cross")
    cross_view().page().runJavaScript("document.querySelector('.smp-foot button').click()")
    yield from wait(lambda: chat._current_session_id == nextlead, "cross-team sender opened")
    yield from change(receiver)
    tm._on_team_close_requested(rid)
    tm._on_team_close_requested(rid)
    assert set(active(other)) == set(by) and not active(rid)
    tm._on_team_new_task_requested(other)
    newrid = manager.get_member_run_id(chat._current_session_id)
    assert newrid and newrid != other and set(active(newrid)) == set(by)
    tm._on_team_close_requested(newrid)
    yield 350
    assert not active(), active()
    yield from submit("/team --delete=qa-reload-test")
    yield from wait(lambda: not templates().exists("qa-reload-test"), "template deleted")
    assert not templates().exists("qa-reload-test")
    yield from _exercise_mail_retry(root, chat, tm, manager, wait, snap)
    finish(
        {
            "team": True,
            "team_entry": True,
            "retry_same_letter": True,
            "exit_after_error": True,
            "former_member_link": True,
            "tools": True,
            "board": True,
            "members": True,
            "templates": True,
            "slash_commands": ["join", "leave", "create", "save", "load", "delete"],
            "disband": True,
            "cross_team": True,
            "leader_review": {
                "approved": 3,
                "acting_leader": True,
                "details_and_sender": True,
                "switch_before_first_token": True,
                "denied": 3,
                "background_write": True,
                "concurrent": True,
                "human_prompts": 0,
            },
        }
    )
