"""十路子代理真实工具、父会话和桌面压测。仅模型使用本地固定响应。"""

import argparse
import json
import re
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from tools.eol_guard import write_text_keep_eol as write

START = "十路协作检查"
DONE = "十路结果及第七路复核均已收齐"
WORKERS = [f"{i:02}" for i in range(1, 11)]


class Burst:
    def __init__(self):
        self.parents = 0
        self.answers = set()
        self.follow = False
        self.barrier = threading.Barrier(10, timeout=10)
        self.sent = set()
        self.lock = threading.Lock()

    def tool_request(self, handler, messages):
        body = json.dumps(messages, ensure_ascii=False)
        handler.chunks = 2
        handler.interval = 0.01
        if "对话标题助手" in body or "根据对话生成标题" in body:
            handler.reply = "协作检查"
            return None

        def calls(name, entries):
            tools = [
                dict(index=i, id=key, type="function", function=dict(name=name, arguments=json.dumps(args)))
                for i, (key, args) in enumerate(entries)
            ]
            if len(tools) > 1:
                handler.send_delta({"tool_calls": tools[:-1]})
            return tools[-1]

        if START in body:
            self.parents += 1
            if self.parents == 1:
                return calls("subagent", [(f"launch_{w}", dict(agent="build", task=f"WORK_{w}")) for w in WORKERS])
            pending = []
            for thread, turn, key, w in re.findall(
                r"thread_id=([\w-]+), turn_id=([\w-]+)\)。请用 subagent_thread\(action=send, question_id=([\w-]+)\) 回答。\\nQUESTION_(\d\d)", body
            ):
                if w not in self.answers:
                    self.answers.add(w)
                    pending.append((f"answer_{w}", dict(action="send", thread_id=thread, turn_id=turn,
                                                        question_id=key, message=f"ANSWER_{w}")))
            finals = set(re.findall(r"FINAL_(\d\d)", body))
            print("parent", self.parents, "answers", len(self.answers), "finals", len(finals), flush=True)
            if pending:
                return calls("subagent_thread", pending)
            if len(finals) == 10 and not self.follow:
                self.follow = True
                thread = re.search(r"thread_id=([\w-]+), turn_id=[\w-]+\) \[finished\]\\nFINAL_07", body)
                assert thread
                return calls("subagent_thread", [("follow", dict(action="send", thread_id=thread[1], message="FOLLOW_07"))])
            handler.reply = DONE if "RECHECK_07" in body else "已记录当前进展，等待其他任务。"
            return None
        match = re.search(r"WORK_(\d\d)", body)
        assert match, body[-240:]
        w = match[1]
        if "FOLLOW_07" in body:
            assert w == "07" and "ANSWER_07" in body and "FINAL_07" in body
            handler.reply = "RECHECK_07"
            return None
        with self.lock:
            first = w not in self.sent
            self.sent.add(w)
        if first:
            self.barrier.wait()
            time.sleep(3)
            return calls("send_parent", [(f"report_{w}", dict(kind="report", message=f"REPORT_{w}"))])
        if f"ANSWER_{w}" not in body:
            time.sleep(1)
            return calls("send_parent", [(f"ask_{w}", dict(kind="question", message=f"QUESTION_{w}"))])
        handler.reply = f"FINAL_{w}"
        return None


@contextmanager
def scenario(project, root):
    from tools.verify_zero_stream import loopback

    shutil.copy2(__file__, root / "tools/verify_zero_scenario.py")
    burst = Burst()
    with loopback(project, root, delegate=burst):
        yield
    print("父模型业务请求", burst.parents)


def drive(app, root):
    import psutil
    from PyQt5.QtCore import Qt, QTimer
    from PyQt5.QtTest import QTest

    while True:
        windows = {type(w).__name__: w for w in app.allWidgets() if w.isVisible()}
        chat = windows.get("OpenAIChatToolWindow")
        if chat and getattr(chat, "_current_model_name", "") == "fake-llm" and (root / "data/connected").exists():
            break
        yield 100
    def cards():
        widgets = [chat.chat_layout.itemAt(i).widget() for i in range(chat.chat_layout.count())]
        return [c for c in widgets if getattr(c, "role", "") == "assistant"]

    previous = root / "mailbox-first.json"
    if previous.exists():
        result = json.loads(previous.read_bytes())
        sid = (root / "burst-sid").read_text()
        record = chat.history_manager.get_session_by_session_id(sid, cache_messages=False)
        assert record
        start = time.monotonic()
        if chat.backend.selected_session_id != sid:
            chat._load_session_from_record(record)
        while time.monotonic() - start < 15:
            yield 50
            if chat.backend.selected_session_id != sid or not cards():
                continue
            card = cards()[-1]
            if not getattr(card.viewer, "_is_js_ready", False):
                continue
            seen = []
            card.viewer.page().runJavaScript("document.body.innerText", seen.append)
            while not seen and time.monotonic() - start < 15:
                yield 20
            if seen and DONE in str(seen[0]) and "RECHECK_07" in str(seen[0]):
                result["restore_dom_s"] = round(time.monotonic() - start, 3)
                break
        assert "restore_dom_s" in result, result
        yield 500
        assert not chat._is_streaming
        windows["TabManagerWindow"].grab().save(str(root / "stage-restored.png"))
        write(root / "result.json", json.dumps(result))
        return
    yield 500
    process = psutil.Process()
    samples = []
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            rss = 0
            for p in [process, *process.children(recursive=True)]:
                try:
                    rss += p.memory_info().rss
                except psutil.NoSuchProcess:
                    pass
            samples.append(round(rss / 2**20))
            stop.wait(0.25)

    threading.Thread(target=sample, daemon=True).start()
    ticks = [time.monotonic()]
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start(20)
    box = chat.input_area
    box.insertPlainText(START)
    QTest.mouseClick(box.send_btn, Qt.LeftButton)
    sid = chat.backend.selected_session_id
    while True:
        yield 40
        messages = chat.backend.get_current_session().messages
        if not chat._is_streaming and any(DONE in str(m.get("content")) for m in messages):
            break
        if time.monotonic() - ticks[0] > 65:
            raise TimeoutError(str(messages[-3:])[-1400:])
    elapsed = time.monotonic() - ticks[0]
    timer.stop()
    gaps = sorted((b - a) * 1000 for a, b in zip(ticks, ticks[1:]))
    db = next((root / "data").rglob("sessions.db"))
    conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        for _ in range(50):
            counts = dict(conn.execute(
                "SELECT kind,count(*) FROM plugin_system_subagent_parent_inbox "
                "WHERE session_id=? AND acknowledged=1 GROUP BY kind", (sid,)
            ))
            if counts == {"report": 10, "question": 10, "final": 11}:
                break
            yield 100
        else:
            raise AssertionError(counts)
    finally:
        conn.close()
    yield 1000
    stop.set()
    saved = chat.backend.session_store.get_full_messages(sid)
    mail = [m for m in saved if m.get("_subagent_mail")]
    assert len({m["_delivery_id"] for m in mail}) == len(mail) == 31
    assert not any(m["_subagent_mail"].get("pending") for m in mail)
    assert sum(bool(m["_subagent_mail"].get("answered")) for m in mail) == 10
    assert any(DONE in str(m.get("content")) for m in saved)
    write(root / "burst-sid", sid)
    quotes = [b for c in cards() for b in (c._content_data or c._pending_content or [])
              if b.get("custom_type") == "subagent_mail"]
    result = dict(elapsed_s=round(elapsed, 3), peak_rss_mib=max(samples), end_rss_mib=samples[-1],
                  gap_p95_ms=round(gaps[int((len(gaps)-1)*0.95)], 2), gap_max_ms=round(max(gaps), 2),
                  saved=len(mail), quotes=len(quotes), cards=len(cards()), gaps_over_50=sum(g > 50 for g in gaps),
                  wakes=sum(bool(m["_subagent_mail"].get("starts_reply")) for m in mail))
    windows["TabManagerWindow"].grab().save(str(root / "stage-burst.png"))
    write(root / "result.json", json.dumps(result))


if __name__ == "__main__":
    from tools.verify_zero_reload import verify

    parser = argparse.ArgumentParser()
    parser.add_argument("--application-root", type=Path)
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    print(verify(args.artifacts, scenario=scenario, scenario_timeout=85, scenario_servo=True, scenario_restart=True,
                 application_root=args.application_root))
