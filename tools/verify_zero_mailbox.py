"""只使用本地模型。验证主会话繁忙时消费进展、空闲时响应进度、提问和最终结果、子任务收到答复。"""

from __future__ import annotations

import json
import re
import threading
import time

from tools.eol_guard import write_text_keep_eol as write

START = "主会话投递验收"
TASK = "子流程检查联系主会话"
PROGRESS = "进展已经到达甲"
SECOND = "补充汇报第二条进度"
IDLE_READ = "主会话已收到空闲时的汇报"
QUESTION = "需要确认乙目录"
ANSWER = "同意选择乙目录"
FINAL = "子任务已读答复丙"
REASONING = "仅限子会话的推理测试标记"
READ = "主会话已收到进展"
ACK = "主会话已回答问题"
DONE = "主会话已收到最终结果"
FOLLOW = "再确认一次目录是否可用"
CHECKED = "乙目录可以使用"
CLOSED = "已收到第二轮核对结果"


class Mailbox:
    def __init__(self, root):
        self.data = root / "data"
        self.steps = []
        self.requests = 0
        self.reported = threading.Event()
        self.before_tool = ""
        self.after_tool = ""

    def mark(self, step):
        self.steps.append(step)
        print("MAIL", step, flush=True)
        write(self.data / "mailbox.json", json.dumps(self.steps))

    def wait_for(self, marker):
        deadline = time.monotonic() + 22
        while not (self.data / marker).exists():
            if time.monotonic() >= deadline:
                raise TimeoutError(marker)
            time.sleep(0.03)

    def tool_request(self, handler, messages):
        body = json.dumps(messages, ensure_ascii=False)
        handler.chunks = 3
        if "对话标题助手" in body or "根据对话生成标题" in body:
            handler.reply = "验收子代理消息"
            return None
        self.requests += 1

        def tool(name, args):
            return {
                "index": 0,
                "id": f"mail_{self.requests}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }

        if START in body:
            # 直接核对父模型实际收到的请求，防止仅在 UI 里把推理隐藏。
            if REASONING in body:
                self.mark("reasoning_leaked")
            if CHECKED in body:
                self.mark("followup_read")
                handler.reply = CLOSED
                return None
            if "dispatch" not in self.steps:
                self.mark("dispatch")
                return tool("subagent", {"agent": "build", "task": TASK})
            if FINAL in body:
                if "done" not in self.steps:
                    self.mark("done")
                handler.reply = DONE
            elif QUESTION in body:
                if "answer" not in self.steps:
                    thread = re.search(r"thread_id=([\w-]+), turn_id=([\w-]+)", body)
                    key = re.search(r"question_id=([\w-]+)", body)
                    assert thread and key
                    self.mark("answer")
                    return tool(
                        "subagent_thread",
                        {
                            "action": "send",
                            "thread_id": thread[1],
                            "turn_id": thread[2],
                            "question_id": key[1],
                            "message": ANSWER,
                        },
                    )
                self.mark("answered")
                handler.reply = ACK
            elif SECOND in body:
                self.mark("idle_read")
                if (self.data / "desktop").exists():
                    write(self.data / "reading", "yes")
                    self.wait_for("continue")
                handler.reply = IDLE_READ
            elif PROGRESS in body:
                if self.before_tool:
                    position = next(
                        i
                        for i, m in enumerate(messages)
                        if PROGRESS in str(m.get("content")) and m.get("role") == "user"
                    )
                    assert messages[position - 1].get("tool_call_id") == self.before_tool, messages[position - 1].keys()
                    assert "复核" in str(messages[position - 1].get("content"))
                    if not self.after_tool:
                        call = tool("list", {"path": "复核"})
                        self.after_tool = call["id"]
                        return call
                    assert any(
                        m.get("tool_call_id") == self.after_tool and "通过.txt" in str(m.get("content"))
                        for m in messages[position + 1 :]
                    )
                self.mark("read")
                handler.reply = READ
            elif (self.data / "desktop").exists():
                # 正文还在流式生成时收信，下一步仍是本次请求里的工具。
                handler.send_delta({"content": "等待子任务。"})
                write(self.data / "tool-begin", "yes")
                self.wait_for("pending")
                call = tool("list", {"path": "."})
                self.before_tool = call["id"]
                return call
            else:
                self.reported.wait(5)
                time.sleep(1.25)
                handler.reply = "等待子任务。"
            return None

        if FOLLOW in body:
            self.mark("followup")
            write(self.data / "followup", "yes")
            self.wait_for("complete")
            # 兼容直接把思考标签混入 content 的服务商，分片可能切在标签中间。
            handler.reply = f"<think>{REASONING}</think>\n\n{CHECKED}"
            return None
        if TASK not in body:
            return None
        if "report" not in self.steps:
            if (self.data / "desktop").exists():
                self.wait_for("tool-begin")
            self.mark("report")
            return tool("send_parent", {"kind": "report", "message": PROGRESS})
        if "idle_report" not in self.steps:
            self.reported.set()
            self.wait_for("idle")
            self.mark("idle_report")
            return tool("send_parent", {"kind": "report", "message": SECOND})
        if "question" not in self.steps:
            self.wait_for("ask")
            self.mark("question")
            return tool("send_parent", {"kind": "question", "message": QUESTION})
        if ANSWER in body:
            self.wait_for("finish")
            self.mark("child_resumed")
            handler.send_delta({"reasoning_content": REASONING})
            handler.reply = FINAL
        else:
            self.mark("no_answer")
        return None


def drive_mailbox(app, root, chat, tm, wait):
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest

    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.window_services import get_window_services

    def cards():
        widgets = [chat.chat_layout.itemAt(i).widget() for i in range(chat.chat_layout.count())]
        return [w for w in widgets if isinstance(w, MessageCard) and w.role == "assistant"]

    def blocks(card):
        return card._content_data or card._pending_content or []

    def timeline():
        return [
            [b.get("data", {}).get("body") for b in blocks(card) if b.get("custom_type") == "subagent_mail"]
            for card in cards()
        ]

    def dom(card, expr):
        result = []
        card.viewer.page().runJavaScript(expr, result.append)
        yield from wait(lambda: bool(result), "chat DOM")
        return result[0]

    def assert_replies(*pairs):
        assert timeline() == [[body] for body, _ in pairs], timeline()
        for card, (body, reply) in zip(cards(), pairs, strict=True):
            raw = json.dumps(blocks(card), ensure_ascii=False)
            assert raw.index(body) < raw.index(reply), raw[-500:]
            assert reply in card.get_plain_text(), card.get_plain_text()[-160:]
            if body == PROGRESS:
                assert raw.index("等待子任务") < raw.index(body), raw[-500:]
                sequence = [
                    b.get("name") if b.get("type") == "tool_result" else b.get("custom_type")
                    for b in blocks(card)
                    if b.get("type") in ("tool_result", "custom")
                ]
                assert sequence == ["subagent", "list", "subagent_mail", "list"], sequence
                assert all(b.get("success", True) for b in blocks(card) if b.get("type") == "tool_result")
            if body == QUESTION:
                assert raw.index(body) < raw.index("subagent_thread") < raw.index(reply), raw[-500:]
                question = next(b["data"] for b in blocks(card) if b.get("custom_type") == "subagent_mail")
                assert question.get("answered"), question
        if not restarted:
            assert box.toPlainText() == "未发送的草稿"

    def open_quote():
        clicked = yield from dom(
            cards()[-1],
            """(() => {
                const link = document.querySelector('.smp-foot .context-tag');
                if (!link) return false;
                link.click();
                return true;
            })()""",
        )
        assert clicked

        def find_panel():
            return next(
                (w for w in app.allWidgets() if type(w).__name__ == "SubAgentSessionCard" and w.isVisible()), None
            )

        yield from wait(find_panel, "child panel")
        return find_panel()

    def headers():
        return [b["data"] for b in blocks(panel._message_card) if b.get("custom_type") == "subagent_turn"]

    def visible_turns(*states):
        # set_content 更新数据早于 Servo 排版。实际卡片要在下一轮仍在等待时就显示分隔线。
        expected = [[f"第 {n} 轮", text, state] for n, (text, state) in enumerate(zip((TASK, FOLLOW), states), 1)]
        script = """JSON.stringify(Array.from(document.querySelectorAll('.subagent-turn'), el => {
            const rect = el.getBoundingClientRect();
            const fields = ['.st-number', '.st-prompt', '.st-state'].map(s => el.querySelector(s)?.textContent);
            return [fields, rect.top, rect.bottom, el.querySelector('.st-line')?.getBoundingClientRect().width];
        }))"""
        deadline = time.monotonic() + 6
        while True:
            raw = yield from dom(panel._message_card, script)
            rows = json.loads(raw) if raw else []
            if [r[0] for r in rows] == expected and all(r[2] > r[1] and r[3] > 0 for r in rows):
                assert all(a[2] < b[1] for a, b in zip(rows, rows[1:])), rows
                return
            assert time.monotonic() < deadline, (expected, rows)
            yield 50

    data = root / "data"
    box = chat.input_area
    previous = root / "mailbox-first.json"
    restarted = previous.exists()
    if restarted:
        # 新进程没有首轮的卡片、管理器和 worker。只从常规历史记录恢复，不能重投。
        report = json.loads(previous.read_bytes())
        sid = (root / "mail-sid").read_text()
        record = chat.history_manager.get_session_by_session_id(sid, cache_messages=False)
        assert record, sid
        if chat.backend.selected_session_id != sid:
            chat._load_session_from_record(record)
        yield from wait(lambda: chat.backend.selected_session_id == sid and bool(cards()), "mailbox restarted")
        scrollbar = chat.chat_scroll_area.verticalScrollBar()
        scrollbar.setValue(0)
        yield from wait(lambda: [PROGRESS] in timeline(), "restore original tools")
        scrollbar.setValue(scrollbar.maximum())
        yield from wait(lambda: [CHECKED] in timeline(), "restore followup")
        pairs = [(PROGRESS, READ), (SECOND, IDLE_READ), (QUESTION, ACK), (FINAL, DONE), (CHECKED, CLOSED)]
        yield 500
        assert_replies(*pairs)
        yield from wait(lambda: chat._subagent_service() is not None, "fresh service")
        panel = yield from open_quote()
        yield from wait(lambda: len(headers()) == 2, "restore both turns")
        assert [h["prompt"] for h in headers()] == [TASK, FOLLOW], headers()
        assert [h["status"] for h in headers()] == ["finished", "finished"]
        yield from visible_turns("已完成", "已完成")
        yield 1500
        assert_replies(*pairs)
        assert not chat._is_streaming
        saved = chat.backend.session_store.get_full_messages(sid)
        ids = [m["_delivery_id"] for m in saved if m.get("_delivery_id") and m.get("_hook_injected")]
        assert len(set(ids)) == len(ids) == len(pairs)
        assert json.loads((data / "mailbox.json").read_bytes()) == report["steps"] + ["followup", "followup_read"]
        assert tm.grab().save(str(root / "stage-mail-restarted.png"))
        write(root / "result.json", json.dumps(dict(report, restarted=True)))
        return

    fixture = data / "workspaces" / (chat._current_project or "默认项目") / "复核"
    fixture.mkdir(parents=True, exist_ok=True)
    write(fixture / "通过.txt", "本地验收")
    write(data / "desktop", "yes")
    box.insertPlainText(START)
    QTest.mouseClick(box.send_btn, Qt.LeftButton)
    yield from wait(lambda: chat._is_streaming, "start")
    sid = chat.backend.selected_session_id
    box.insertPlainText("未发送的草稿")
    first = chat._current_assistant_card
    yield from wait(
        lambda: any(m.get("_subagent_mail", {}).get("pending") for m in chat.backend.get_current_session().messages),
        "queued during stream",
    )
    assert timeline() == [[]], timeline()
    write(data / "pending", "yes")
    yield from wait(lambda: not chat._is_streaming, "parent idle", 15)
    assert READ in first.get_plain_text(), first.get_plain_text()[-160:]
    pairs = [(PROGRESS, READ)]
    assert_replies(*pairs)
    # 冷启动时正文状态可能先于页面就绪。先等到真实视图能呈现数据，再检查工具与来信顺序。
    yield from wait(lambda: getattr(first.viewer, "_is_js_ready", False), "mailbox viewer ready", 16)
    yield 450
    order = yield from dom(
        first,
        """
        JSON.stringify(Array.from(document.querySelectorAll('.dfx-group-overview,.smp-body'), el => el.textContent))
    """,
    )
    assert json.loads(order) == ["执行过程 · 2 次操作", PROGRESS, "执行过程 · 1 次操作"], order
    assert tm.grab().save(str(root / "stage-mail-inline.png"))
    facade = chat._subagent_service()
    manager = facade.manager
    tasks = list(manager.get_running_tasks())
    assert len(tasks) == 1
    services = get_window_services()
    sibling = object()
    services.register("sibling", sibling, plugin_name="acceptance", scope=chat._window_id)
    host = root / "plugins/system-subagent/ui/host.py"
    source = host.read_text(encoding="utf-8")
    assert "子代理管理器已就绪" in source
    write(host, source.replace("子代理管理器已就绪", "子代理管理器重新就绪"))

    def reloaded():
        view = chat._subagent_service()
        return view is not None and view is not facade and view.manager is not None and view.manager._identity == manager._identity

    yield from wait(reloaded, "subagent view reloaded")
    manager = chat._subagent_service().manager
    assert manager.get_running_tasks() == tasks
    # 热重载后，旧消息卡上的运行行须继续展示同一个任务及其已执行的工具。
    panel = first.get_inline_panel("subagent_run")
    assert panel is not None and len(panel.task_ids()) == 1
    row = panel._rows[panel.task_ids()[0]]
    assert row.is_running and row.current_task_id == tasks[0] and row._tool_count == 1
    header = panel._header
    metrics = yield from dom(first, """JSON.stringify([
        document.querySelector('.smp-avatar').offsetWidth,
        document.querySelector('.smp-icon').offsetWidth,
        ...['.smp-who', '.smp-body', '.smp-verb'].map(selector =>
            Math.round(parseFloat(getComputedStyle(document.querySelector(selector)).fontSize)))
    ])""")
    title = header._title_label.font().pixelSize()
    expected = [header._icon_label.width(), 16, title, title, header._extra_label.font().pixelSize()]
    assert json.loads(metrics) == expected, (metrics, expected)
    assert services.get("sibling", scope=chat._window_id) is sibling
    assert services.unregister("sibling", sibling, scope=chat._window_id)
    history = chat.history_manager
    other = "zero-mail-other"
    history.save_session(
        title="另一个会话",
        session_id=other,
        project=chat._current_project or "默认项目",
        messages=[{"role": "user", "content": "另一轮"}, {"role": "assistant", "content": "消息隔离测试"}],
    )
    history.flush()
    chat._notify_history_data_changed()
    switches = []

    def switch(target, step):
        chat._switch_to_session_by_id(target)
        yield from wait(lambda: chat.backend.selected_session_id == target and bool(cards()), step)
        yield 500
        switches.append(step)
        if target == other:
            assert timeline() == [[]] and box.toPlainText() == "", timeline()
            assert "消息隔离测试" in cards()[0].get_plain_text()

    def received(text):
        messages = chat.backend.session_store.get_full_messages(sid)
        state = chat.backend.session_snapshot(sid)
        return (
            not state["running"]
            and not state["queued"]
            and any(text in str(m.get("content")) for m in messages if m["role"] == "assistant")
        )

    yield from switch(other, "away")
    yield from switch(sid, "back")
    assert_replies(*pairs)
    write(data / "idle", "yes")
    yield from wait(lambda: (data / "reading").exists(), "idle model reading")
    yield from switch(other, "away-during-reply")
    yield from switch(sid, "back-during-reply")
    assert timeline() == [[PROGRESS], [SECOND]], timeline()
    write(data / "continue", "yes")
    yield from wait(lambda: received(IDLE_READ) and not chat._is_streaming, "idle reply")
    pairs.append((SECOND, IDLE_READ))
    assert_replies(*pairs)

    yield from switch(other, "away-question")
    write(data / "ask", "yes")
    yield from wait(lambda: received(ACK), "background answer", 16)
    assert timeline() == [[]] and chat.backend.selected_session_id == other
    yield from switch(sid, "back-after-answer")
    pairs.append((QUESTION, ACK))
    assert_replies(*pairs)
    write(data / "finish", "yes")
    yield from wait(lambda: received(DONE) and not chat._is_streaming, "finish")
    pairs.append((FINAL, DONE))
    assert_replies(*pairs)
    yield from switch(other, "away-final")
    yield from switch(sid, "back-final")
    # 历史列表按视口加载。上下滚动检查离屏的第一段也能按原锚点恢复。
    scrollbar = chat.chat_scroll_area.verticalScrollBar()
    scrollbar.setValue(0)
    yield from wait(lambda: [PROGRESS] in timeline(), "restore first quote")
    yield 450
    assert tm.grab().save(str(root / "stage-mail-top.png"))
    scrollbar.setValue(scrollbar.maximum())
    yield from wait(lambda: [FINAL] in timeline(), "restore final quote")
    yield 500
    assert_replies(*pairs)
    assert tm.grab().save(str(root / "stage-mailbox.png"))
    steps = json.loads((data / "mailbox.json").read_bytes())
    assert steps.count("answer") == steps.count("child_resumed") == 1, steps
    assert "done" in steps and "no_answer" not in steps
    saved = chat.backend.session_store.get_full_messages(sid)
    assert sum(m.get("role") == "user" and m.get("content") == START for m in saved) == 1
    delivered = [m for m in saved if m.get("_delivery_id") and m.get("_hook_injected")]
    assert len({m["_delivery_id"] for m in delivered}) == len(delivered) == 4, len(delivered)
    assert all(not m["_subagent_mail"].get("pending") for m in delivered)
    assert delivered[2]["_subagent_mail"]["answered"]
    assert delivered[-1]["_subagent_mail"]["body"] == FINAL
    assert REASONING not in str(delivered) and "reasoning_leaked" not in steps
    logs = manager.get_task_logs(tasks[0])
    assert logs["summary"]["result"] == FINAL
    assert any(log["type"] == "thinking" and log["content"] == REASONING for log in logs["logs"])

    label = yield from dom(cards()[-2], "document.querySelector('.smp-tag')?.textContent")
    assert label == "已回复", label
    panel = yield from open_quote()
    yield from wait(lambda: len(headers()) == 1, "first turn")
    assert headers()[0]["prompt"] == TASK, headers()
    yield from visible_turns("已完成")
    panel._message.setText(FOLLOW)
    QTest.mouseClick(panel._apply_button, Qt.LeftButton)
    yield from wait(lambda: (data / "followup").exists() and len(headers()) == 2, "followup")
    assert [h["prompt"] for h in headers()] == [TASK, FOLLOW], headers()
    assert [h["status"] for h in headers()] == ["finished", "running"]
    yield from visible_turns("已完成", "执行中")
    yield 180
    assert tm.grab().save(str(root / "stage-turn-running.png"))
    # 第二轮正在等模型返回。连续两次保存服务源码，不得取消任务或留下一条假运行记录。
    registry = CapabilityRegistry.get_instance()
    assert "system-subagent" not in registry._service_scopes

    def service_status():
        return registry.process_pool.channel.call("verify_subagent")

    old = service_status()
    service_file = root / "plugins/system-subagent/services/__init__.py"
    source = service_file.read_text(encoding="utf-8")
    running = manager.get_running_tasks()
    assert len(running) == 1
    for revision in (1, 2):
        write(service_file, source + f"\n# acceptance {revision}\n")
        yield 850
        assert service_status() == old
        assert manager.get_running_tasks() == running
    write(data / "complete", "yes")
    yield from wait(lambda: received(CLOSED) and not chat._is_streaming, "second receipt", 16)
    yield from wait(lambda: [h["status"] for h in headers()] == ["finished", "finished"], "two completed turns")

    def service_updated():
        view = chat._subagent_service()
        return (
            service_status()["closed"] and view is not None and view.manager is not None
            and view.manager._identity != manager._identity
        )

    yield from wait(service_updated, "deferred service updated", 12)
    from drifox_zero.loaders._service_code import revision as source_revision

    current = service_status()
    assert current["generation"] != old["generation"]
    assert current["revision"] == source_revision(service_file.read_bytes()).hex()
    assert chat._subagent_service().manager.get_task_logs(running[0])["status"] == "finished"
    yield from visible_turns("已完成", "已完成")
    yield 250
    assert tm.grab().save(str(root / "stage-turns.png"))
    assert [h["number"] for h in headers()] == [1, 2]
    assert CHECKED in panel._message_card.get_plain_text()
    pairs.append((CHECKED, CLOSED))
    assert_replies(*pairs)
    all_steps = json.loads((data / "mailbox.json").read_bytes())
    assert all_steps == steps + ["followup", "followup_read"], all_steps
    assert sid == chat.backend.selected_session_id
    write(root / "mail-sid", sid)
    write(
        root / "result.json",
        json.dumps(
            dict(
                steps=steps,
                deliveries=len(delivered),
                draft=True,
                same_session=True,
                reloaded=True,
                switches=switches,
                background=True,
                order=True,
                turns=len(headers()),
                total_deliveries=len(pairs),
                answered=True,
                opened_from_quote=True,
                between_tools=True,
                reply_metrics=json.loads(metrics),
                reasoning_isolated=True,
                deferred_service=True,
            )
        ),
    )
