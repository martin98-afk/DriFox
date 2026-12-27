"""本地模型驱动真实的 build 子代理派发、目录工具、任务查询与结果回传。"""

from __future__ import annotations

import json
import re
import threading
import time

from tools.eol_guard import write_text_keep_eol as write

PROMPT = "验证一次独立的子代理派发"
SUMMARY = "这是一个使用 Python 和插件架构的桌面对话项目。"


class Delegation:
    """只替换模型网络端。任务 ID、工具输出和完成状态都必须来自运行中的插件。"""

    def __init__(self, project, root):
        self.project = project
        self.root = root
        self.steps = []
        self.ready = threading.Event()
        self.requests = 0
        self.result = ""

    def tool_request(self, handler, messages):
        def tool(name, args):
            self.steps.append(name)
            print("DELEGATE", name, flush=True)
            return {
                "index": 0, "id": f"task_{len(self.steps)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }

        body = json.dumps(messages, ensure_ascii=False)
        last = next((str(message.get("content")) for message in reversed(messages) if message.get("role") == "tool"), "")
        if "对话标题助手" in body or "根据对话生成标题" in body:
            handler.reply = "验证子代理派发"
            return None
        handler.chunks = 3
        self.requests += 1
        if PROMPT in body:
            if "subagent" not in self.steps:
                return tool("subagent", {"agent": "build", "task": (
                    f"请做一个简单检查：列出当前工作目录（{self.project}）下的顶层目录和文件名（不递归），"
                    "并用一句话总结这个项目看起来是什么类型的项目。只输出列表和总结。"
                )})
            match = re.search(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", last)
            if "subagent_status" in self.steps and SUMMARY in last and "plugins" in last and "main.py" in last:
                if self.steps[-1] != "received":
                    self.steps.append("received")
                handler.reply = self.result
                write(self.root / "data/delegation.json", json.dumps(self.steps))
                return None
            if match and self.steps.count("subagent_status") < 4:
                write(self.root / "data/delegated-task", match.group(0))
                self.ready.wait(12)
                time.sleep(0.35)
                return tool("subagent_status", {"task_ids": [match.group(0)], "with_result": True})
            print("DISPATCH FAILED", last[:360], flush=True)
            handler.reply = "子代理回执缺失"
            return None
        if "只输出列表和总结" not in body:
            return None
        if "list" not in self.steps:
            return tool("list", {"path": str(self.project)})
        if not all(name in last for name in ("plugins", "main.py", "cli.py", "drifox-zero")):
            print("LIST FAILED", last[:320], flush=True)
        else:
            self.steps.append("listed")
            self.result = last + "\n" + SUMMARY
            handler.reply = self.result
        self.ready.set()
        return None


def drive_subagent(app, root, chat, tm, wait):
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest

    pool, disconnect = None, None
    sid, seen = "", []
    if (root / "verify-runtime").exists():
        from drifox_zero.capabilities.registry import CapabilityRegistry

        declared = {
            "service.fox-runtime:hooks", "service.fox-runtime:summary",
            "service.fox-runtime:subscribe", "service.fox-runtime:lineage",
        }
        pool = CapabilityRegistry.get_instance().build_pool(
            plugin="zero-loopback", surface="ui", host=None, declared=declared
        )
        sid = chat.backend.get_current_session().session_id
        chat._set_session_runtime(sid, (root / "verify-runtime").read_text())
        disconnect = pool["service.fox-runtime:subscribe"](sid, seen.append)

    box = chat.input_area
    box.insertPlainText(PROMPT)
    assert box.send_btn.isEnabled()
    QTest.mouseClick(box.send_btn, Qt.MouseButton.LeftButton)
    yield from wait(lambda: chat._is_streaming, "start")
    yield from wait(lambda: not chat._is_streaming, "finish", 24)
    yield 200
    tm.grab().save(str(root / "stage-subagent.png"))
    proof = root / "data/delegation.json"
    assert proof.is_file(), "父会话未收到子代理目录检查的结果"
    messages = chat.backend.get_current_session().messages
    reply = next(m["content"] for m in reversed(messages) if m["role"] == "assistant" and m.get("content"))
    assert SUMMARY in reply and "main.py" in reply and "plugins" in reply
    steps = json.loads(proof.read_bytes())
    assert steps[0] == "subagent" and steps.count("list") == 1 and steps[-1] == "received"
    report = {"agent": "build", "steps": steps, "received": True}
    if pool is not None and disconnect is not None:
        disconnect()
        report["subscribed"] = [e["event"] for row in seen for e in row["events"]]
        task = (root / "data/delegated-task").read_text()
        report["parent"] = pool["service.fox-runtime:summary"](sid)
        report["child"] = pool["service.fox-runtime:hooks"](sid, task_id=task)
        report["lineage"] = pool["service.fox-runtime:lineage"](sid, task_id=task)
    write(root / "result.json", json.dumps(report))
