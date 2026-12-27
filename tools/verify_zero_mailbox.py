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
READ = "主会话已收到进展"
ACK = "主会话已回答问题"
DONE = "主会话已收到最终结果"


class Mailbox:
    def __init__(self, root):
        self.data = root / "data"
        self.steps = []
        self.requests = 0
        self.reported = threading.Event()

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
                "index": 0, "id": f"mail_{self.requests}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }

        if START in body:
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
                    return tool("subagent_thread", {"action": "send", "thread_id": thread[1], "turn_id": thread[2],
                                                     "question_id": key[1], "message": ANSWER})
                self.mark("answered")
                handler.reply = ACK
            elif SECOND in body:
                self.mark("idle_read")
                handler.reply = IDLE_READ
            elif PROGRESS in body:
                self.mark("read")
                handler.reply = READ
            else:
                self.reported.wait(5)
                time.sleep(1.25)
                handler.reply = "等待子任务。"
            return None

        if TASK not in body:
            return None
        if "report" not in self.steps:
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
            handler.reply = FINAL
        else:
            self.mark("no_answer")
        return None


def drive_mailbox(app, root, chat, tm, wait):
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from plugins.qt_frontend.window_services import get_window_services

    box = chat.input_area
    box.insertPlainText(START)
    QTest.mouseClick(box.send_btn, Qt.LeftButton)
    yield from wait(lambda: chat._is_streaming, "start")
    sid = chat.backend.selected_session_id
    session = chat.backend.get_current_session()
    box.insertPlainText("未发送的草稿")
    first = chat._current_assistant_card
    yield from wait(lambda: not chat._is_streaming, "parent idle", 12)
    assert READ in first.get_plain_text(), first.get_plain_text()[-160:]
    data = root / "data"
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
        return view is not None and view is not facade and view.manager is manager

    yield from wait(reloaded, "subagent view reloaded")
    assert manager.get_running_tasks() == tasks
    assert services.get("sibling", scope=chat._window_id) is sibling
    assert services.unregister("sibling", sibling, scope=chat._window_id)
    cards = [first]
    for marker, expected in (("idle", IDLE_READ), ("ask", ACK), ("finish", DONE)):
        write(data / marker, "yes")

        def received(text=expected):
            return not chat._is_streaming and any(
                text in str(m.get("content")) for m in session.messages if m["role"] == "assistant"
            )

        yield from wait(received, marker, 16)
        card = chat._current_assistant_card
        assert card not in cards and expected in card.get_plain_text()
        cards.append(card)
        assert box.toPlainText() == "未发送的草稿"
    yield 300
    tm.grab().save(str(root / "stage-mailbox.png"))
    steps = json.loads((data / "mailbox.json").read_bytes())
    assert steps.count("answer") == steps.count("child_resumed") == 1, steps
    assert "done" in steps and "no_answer" not in steps
    saved = chat.backend.session_store.get_full_messages(sid)
    assert sum(m.get("role") == "user" and m.get("content") == START for m in saved) == 1
    delivered = [m for m in saved if m.get("_delivery_id") and m.get("_hook_injected")]
    assert len({m["_delivery_id"] for m in delivered}) == len(delivered) == 4, len(delivered)
    assert box.toPlainText() == "未发送的草稿"
    assert READ in first.get_plain_text() and DONE not in first.get_plain_text()
    assert chat._current_assistant_card is not first
    assert DONE in chat._current_assistant_card.get_plain_text()
    assert sid == chat.backend.selected_session_id
    write(root / "result.json", json.dumps(dict(steps=steps, deliveries=len(delivered), draft=True, same_session=True, reloaded=True)))
