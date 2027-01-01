"""十路子代理真实工具、父会话和桌面压测。仅模型使用本地固定响应。"""

import argparse
import ctypes
import json
import re
import shutil
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from tools.eol_guard import write_text_keep_eol as write

PROFILE = False
CPU_LOAD = 0
ROUNDS = 1
CHECKPOINTS = None
SERVO_HOST = None


def load_worker():
    """仅测试副本在首轮请求前启动有时间上限的本地压缩线程。"""
    import os
    import zlib

    import psutil

    root = Path.cwd()
    if (root / "mailbox-first.json").exists():
        return
    count = int((root / "cpu-count").read_text())
    running = threading.Event()
    started = threading.Barrier(count + 1, timeout=5)

    def spin():
        data = bytes(range(256)) * 2048
        started.wait()
        until = time.monotonic() + 15
        while running.is_set() and time.monotonic() < until:
            zlib.compress(data)

    def control():
        deadline = time.monotonic() + 60
        while not (root / "cpu-start").exists():
            if time.monotonic() > deadline:
                return
            time.sleep(0.02)
        running.set()
        threads = [threading.Thread(target=spin, daemon=True) for _ in range(count)]
        for thread in threads:
            thread.start()
        started.wait()
        info = dict(threads=count, priority=psutil.Process().nice(), pid=os.getpid())
        if hasattr(os, "sched_getaffinity"):
            info["cpus"] = sorted(os.sched_getaffinity(0))
        write(root / "cpu-state", json.dumps(info))
        write(root / "cpu-ready", "1")
        deadline = time.monotonic() + 15
        while not (root / "cpu-stop").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        running.clear()

    threading.Thread(target=control, daemon=True).start()


START = "十路协作检查"
DONE = "十路结果及第七路复核均已收齐"
WORKERS = [f"{i:02}" for i in range(1, 11)]


class Burst:
    def __init__(self, root):
        self.root = root
        self.parents = 0
        self.answers = set()
        self.follow = False
        self.barrier = threading.Barrier(10, timeout=10)
        self.sent = set()
        self.lock = threading.Lock()

    def tool_request(self, handler, messages):
        with self.lock:
            index = (self.root / "round").read_text()
            if getattr(self, "index", None) != index:
                self.index = index
                self.current = Burst(self.root)
            current = self.current
        # 十路请求必须在锁外会合。
        return current.respond(handler, messages)

    def respond(self, handler, messages):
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
            write(self.root / "parents", str(self.parents))
            if self.parents == 1:
                return calls("subagent", [(f"launch_{w}", dict(agent="build", task=f"WORK_{w}")) for w in WORKERS])
            pending = []
            for thread, turn, key, w in re.findall(
                r"thread_id=([\w-]+), turn_id=([\w-]+)\)。请用 subagent_thread\(action=send, question_id=([\w-]+)\) 回答。\\nQUESTION_(\d\d)",
                body,
            ):
                if w not in self.answers:
                    self.answers.add(w)
                    pending.append(
                        (
                            f"answer_{w}",
                            dict(action="send", thread_id=thread, turn_id=turn, question_id=key, message=f"ANSWER_{w}"),
                        )
                    )
            finals = set(re.findall(r"FINAL_(\d\d)", body))
            print("parent", self.parents, "answers", len(self.answers), "finals", len(finals), flush=True)
            if pending:
                return calls("subagent_thread", pending)
            if len(finals) == 10 and not self.follow:
                self.follow = True
                thread = re.search(r"thread_id=([\w-]+), turn_id=[\w-]+\) \[finished\]\\nFINAL_07", body)
                assert thread
                return calls(
                    "subagent_thread", [("follow", dict(action="send", thread_id=thread[1], message="FOLLOW_07"))]
                )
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


def host_name():
    return "drifox-servo-host.exe" if sys.platform == "win32" else "drifox-servo-host"


@contextmanager
def scenario(project, root):
    from tools.verify_zero_stream import loopback

    shutil.copy2(__file__, root / "tools/verify_zero_scenario.py")
    if PROFILE:
        write(root / "profile-main", "1")
    if CPU_LOAD:
        write(root / "cpu-count", str(CPU_LOAD))
        entry = root / "main.py"
        marker = '            return launch("backend", channel)'
        assert marker in entry.read_text()
        write(
            entry,
            entry.read_text().replace(
                marker,
                "            from tools.verify_zero_scenario import load_worker\n            load_worker()\n" + marker,
            ),
        )
    if SERVO_HOST:
        # 使用桌面优先查找的开发构建位置，保留与正常启动一致的渲染开关。
        path = root / "native/servo-host/target/release" / host_name()
        path.parent.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.parent.symlink_to(SERVO_HOST.resolve().parent, target_is_directory=True)
        except OSError:
            # Windows 普通用户可能没有创建目录链接的权限。DLL 必须和宿主一起落在临时目录。
            path.parent.mkdir(exist_ok=True)
            shutil.copy2(SERVO_HOST, path)
            for dll in SERVO_HOST.parent.glob("*.dll"):
                shutil.copy2(dll, path.parent)
            if (SERVO_HOST.parent / "lib").is_dir():
                shutil.copytree(SERVO_HOST.parent / "lib", path.parent / "lib")
    write(root / "round", "1")
    write(root / "rounds", str(ROUNDS))
    if CHECKPOINTS:
        CHECKPOINTS.mkdir(parents=True, exist_ok=True)
        write(root / "checkpoints", str(CHECKPOINTS.resolve()))
    burst = Burst(root)
    with loopback(project, root, delegate=burst):
        yield
    if (root / "result.json").exists():
        assert burst.current.parents == json.loads((root / "result.json").read_bytes())["parent_requests"]


def drive(app, root):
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
        saved = chat.backend.session_store.get_full_messages(sid)
        assert len({m["_delivery_id"] for m in saved if m.get("_subagent_mail")}) == 31
        expected = [m["_delivery_id"] for m in saved if m.get("_subagent_mail")]
        projected = [
            m["_quote_delivery_id"] for batch in chat._message_batch for m in batch if m.get("_subagent_quote")
        ]
        assert projected == expected, (len(projected), len(expected))
        # 长会话只挂载邻近视口的卡片，滚到顶部后再验证首批引用。
        scrollbar = chat.chat_scroll_area.verticalScrollBar()
        # 翻页会为新加入的历史卡片保留原滚动位置，需逐页回到顶部。
        for _ in range(100):
            scrollbar.setValue(0)
            yield 80
            mounted = [
                b["data"]["event_id"]
                for c in cards()
                for b in (c._content_data or c._pending_content or [])
                if b.get("custom_type") == "subagent_mail"
            ]
            if expected[0] in mounted:
                break
        assert expected[0] in mounted, len(mounted)
        result["restored_quotes"] = len(projected)
        scrollbar.setValue(scrollbar.maximum())
        yield 500
        windows["TabManagerWindow"].grab().save(str(root / "stage-restored.png"))
        write(root / "result.json", json.dumps(result))
        return
    rounds = []
    count = int((root / "rounds").read_text())
    for index in range(1, count + 1):
        if index > 1:
            windows["TabManagerWindow"].enter_new_chat()
            yield 400
            assert chat.backend.selected_session_id != rounds[-1]["session_id"]
            write(root / "round.next", str(index))
            (root / "round.next").replace(root / "round")
        yield 500
        row = yield from run_round(app, root, chat, windows, cards)
        row["round"] = index
        rounds.append(row)
        if (root / "checkpoints").exists():
            out = Path((root / "checkpoints").read_text())
            write(out / f"round-{index:02}.json", json.dumps(row))
    result = dict(rounds[-1])
    if count > 1:
        result["rounds"] = rounds
    write(root / "result.json", json.dumps(result))


def run_round(app, root, chat, windows, cards):
    import psutil
    from PyQt5.QtCore import Qt, QTimer
    from PyQt5.QtTest import QTest

    process = psutil.Process()
    samples = []
    stop = threading.Event()

    rusage = ctypes.CDLL("/usr/lib/libSystem.B.dylib").proc_pid_rusage if sys.platform == "darwin" else None
    # Darwin rusage_info_v4 的 UUID 后为 8 个 uint64 字段，最后一个是 ri_phys_footprint。
    buf = ctypes.create_string_buffer(1024)
    stacks = []
    cpu = {}
    if (root / "cpu-count").exists():
        write(root / "cpu-start", "1")
        for _ in range(500):
            if (root / "cpu-ready").exists():
                break
            yield 20
        cpu = json.loads((root / "cpu-state").read_bytes())
        worker = psutil.Process(cpu["pid"])
        worker.cpu_percent()
    ticks = [time.monotonic()]

    def sample():
        while not stop.is_set():
            row = dict(t=round(time.monotonic() - ticks[0], 3), main=0, servo=0, other=0, hosts=0)
            for p in [process, *process.children(recursive=True)]:
                try:
                    group = "main" if p == process else "servo" if "servo" in p.name().lower() else "other"
                    if group == "servo":
                        row["hosts"] += 1
                    row[group] += p.memory_info().rss
                    if rusage and rusage(p.pid, 4, buf) == 0:
                        key = group + "_footprint"
                        row[key] = row.get(key, 0) + ctypes.c_uint64.from_buffer(buf, 72).value
                except psutil.NoSuchProcess, psutil.AccessDenied:
                    pass
            row["total"] = row["main"] + row["servo"] + row["other"]
            samples.append({k: round(v / 2**20, 2) if k not in ("t", "hosts") else v for k, v in row.items()})
            stop.wait(0.25)

    def profile():
        while not stop.wait(0.005):
            now = time.monotonic()
            if now - ticks[-1] > 0.025:
                frame = sys._current_frames().get(threading.main_thread().ident)
                stack = []
                while frame and len(stack) < 14:
                    stack.append(f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno}/{frame.f_code.co_name}")
                    frame = frame.f_back
                del frame
                stacks.append([round(now - ticks[0], 3), round((now - ticks[-1]) * 1000), stack])

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    profiling = (root / "profile-main").exists()
    if profiling:
        import gc

        from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout

        geometry = ChatMessageLayout.setGeometry
        layout_ms = []

        def timed_geometry(layout, rect):
            if layout._resizing_area:
                return geometry(layout, rect)
            started = time.monotonic()
            try:
                return geometry(layout, rect)
            finally:
                layout_ms.append(round((time.monotonic() - started) * 1000, 3))

        ChatMessageLayout.setGeometry = timed_geometry
        gc_times = []
        generations = []
        starts = {}

        def track_gc(phase, info):
            gen = info["generation"]
            if phase == "start":
                starts[gen] = time.monotonic()
                if gen:
                    generations.append((round(starts[gen] - ticks[0], 3), gen, gc.get_count(), gc.get_threshold()))
            elif gen in starts:
                cost = time.monotonic() - starts.pop(gen)
                if cost > 0.005:
                    gc_times.append([round(time.monotonic() - ticks[0], 3), gen, round(cost * 1000)])

        gc.callbacks.append(track_gc)
        threading.Thread(target=profile, daemon=True).start()
    from drifox_zero.duplex import DuplexChannel

    original_call = DuplexChannel.call
    ui_thread = threading.current_thread()
    waits = []

    def observe_call(channel, operation, **kwargs):
        if threading.current_thread() is not ui_thread:
            return original_call(channel, operation, **kwargs)
        frame = sys._getframe(1)
        path = [operation]
        while frame and len(path) < 15:
            code = frame.f_code
            path.append(f"{Path(code.co_filename).name}:{frame.f_lineno}:{code.co_name}")
            frame = frame.f_back
        start = time.monotonic()
        try:
            return original_call(channel, operation, **kwargs)
        finally:
            waits.append([round(start - ticks[0], 4), round((time.monotonic() - start) * 1000, 3), path])

    DuplexChannel.call = observe_call
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start(20)
    box = chat.input_area
    box.insertPlainText(START)
    QTest.mouseClick(box.send_btn, Qt.LeftButton)
    sid = chat.backend.selected_session_id
    running_rows = None
    while True:
        yield 40
        if running_rows is None and time.monotonic() - ticks[0] > 2.5:
            running_rows = max(
                (len(w.task_ids()) for w in app.allWidgets() if type(w).__name__ == "SubAgentRunPanel"),
                default=0,
            )
        messages = chat.backend.get_current_session().messages
        if not chat._is_streaming and any(DONE in str(m.get("content")) for m in messages):
            break
        if time.monotonic() - ticks[0] > 65:
            raise TimeoutError(str(messages[-3:])[-1400:])
    elapsed = time.monotonic() - ticks[0]
    active_ticks = ticks.copy()
    if cpu:
        cpu["percent"] = worker.cpu_percent()
        write(root / "cpu-stop", "1")
    gaps = sorted((b - a) * 1000 for a, b in zip(active_ticks, active_ticks[1:]))
    db = next((root / "data").rglob("sessions.db"))
    conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        for _ in range(50):
            counts = dict(
                conn.execute(
                    "SELECT kind,count(*) FROM plugin_system_subagent_parent_inbox "
                    "WHERE session_id=? AND acknowledged=1 GROUP BY kind",
                    (sid,),
                )
            )
            if counts == {"report": 10, "question": 10, "final": 11}:
                break
            yield 100
        else:
            raise AssertionError(counts)
    finally:
        conn.close()
    while time.monotonic() - ticks[0] < elapsed + 10:
        yield 100
    DuplexChannel.call = original_call
    timer.stop()
    stop.set()
    sampler.join(timeout=1)
    assert samples and samples[-1]["t"] >= elapsed + 9.5, "缺少恢复阶段采样"
    active = [r for r in samples if r["t"] <= elapsed]
    hosts = {}
    from plugins.qt_frontend.widgets.servo_view import _ServoProcess

    for host in tuple(_ServoProcess.instances):
        if not hasattr(host, "_live_views"):
            continue
        view = next(host._live_views(), None)
        if view is not None:
            view.requestDebugStats(lambda stats, pid=host.processId(): hosts.update({pid: stats}))
    yield 150
    saved = chat.backend.session_store.get_full_messages(sid)
    mail = [m for m in saved if m.get("_subagent_mail")]
    assert len({m["_delivery_id"] for m in mail}) == len(mail) == 31
    assert not any(m["_subagent_mail"].get("pending") for m in mail)
    assert sum(bool(m["_subagent_mail"].get("answered")) for m in mail) == 10
    assert any(DONE in str(m.get("content")) for m in saved)
    write(root / "burst-sid", sid)
    quotes = [
        b
        for c in cards()
        for b in (c._content_data or c._pending_content or [])
        if b.get("custom_type") == "subagent_mail"
    ]
    result = dict(
        backend_load=cpu,
        ui_rpc_count=len(waits),
        ui_rpc_ms=round(sum(row[1] for row in waits), 2),
        ui_rpc_max_ms=max((row[1] for row in waits), default=0),
        ui_rpc=waits,
        elapsed_s=round(elapsed, 3),
        active_peak_rss_mib=max(r["total"] for r in active),
        peak_rss_mib=max(r["total"] for r in samples),
        end_rss_mib=samples[-1]["total"],
        servo_peak_rss_mib=max(r["servo"] for r in samples),
        servo_end_rss_mib=samples[-1]["servo"],
        recovery_over_50=sum((b - a) > 0.05 for a, b in zip(ticks, ticks[1:]) if b - ticks[0] > elapsed),
        memory=samples,
        long_ticks=[[round(b - ticks[0], 3), round((b - a) * 1000)] for a, b in zip(ticks, ticks[1:]) if b - a > 0.04],
        stacks=stacks,
        servo_stats=hosts,
        parent_requests=int((root / "parents").read_text()),
        gap_p95_ms=round(gaps[int((len(gaps) - 1) * 0.95)], 2),
        gap_max_ms=round(max(gaps), 2),
        running_rows=running_rows,
        saved=len(mail),
        quotes=len(quotes),
        cards=len(cards()),
        gaps_over_50=sum(g > 50 for g in gaps),
        wakes=sum(bool(m["_subagent_mail"].get("starts_reply")) for m in mail),
    )
    if profiling:
        gc.callbacks.remove(track_gc)
        ChatMessageLayout.setGeometry = geometry
        result["chat_layout_ms"] = layout_ms
        result["gc"] = gc_times
        result["generations"] = generations
        vp = chat._resolve_viewport_range()
        from plugins.qt_frontend.widgets.webview_pool import WebViewPool

        result["pool"] = WebViewPool.get_instance().stats
        result["layout"] = [
            vp,
            chat._restore_batch_margins(*vp),
            chat.chat_scroll_area.viewport().height(),
            [
                [
                    len(b or []),
                    chat._batch_height_estimate(i),
                    chat._batch_must_stay_loaded(i),
                    chat._batch_fully_rendered(b) if b else False,
                ]
                for i, b in enumerate(chat._batch_cards)
            ],
            [len(b or []) for b in chat._message_batch],
            chat._rendered_card_count,
        ]
    # 已挂载的引用应与落库的先后顺序一致，长会话只挂载其子集。
    visible = [b["data"]["event_id"] for b in quotes]
    assert visible and visible == [m["_delivery_id"] for m in mail if m["_delivery_id"] in visible]
    windows["TabManagerWindow"].grab().save(str(root / "stage-burst.png"))
    scrollbar = chat.chat_scroll_area.verticalScrollBar()
    waits = []
    DuplexChannel.call = observe_call
    for bottom, event_id in ((False, mail[0]["_delivery_id"]), (True, mail[-1]["_delivery_id"])):
        for _ in range(60):
            scrollbar.setValue(scrollbar.maximum() if bottom else 0)
            yield 80
            if any(
                b.get("custom_type") == "subagent_mail" and b["data"]["event_id"] == event_id
                for c in cards()
                for b in (c._content_data or c._pending_content or [])
            ):
                break
        else:
            raise AssertionError(("scroll", bottom, event_id))
        if not bottom:
            for _ in range(40):
                rows = max(
                    (len(w.task_ids()) for w in app.allWidgets() if type(w).__name__ == "SubAgentRunPanel"),
                    default=0,
                )
                if rows >= 10:
                    break
                yield 50
            result["history_rows"] = rows
    assert running_rows == 10, running_rows
    for _ in range(50):
        seen = []
        last = cards()[-1]
        if getattr(last.viewer, "_is_js_ready", False):
            last.viewer.page().runJavaScript("document.body.innerText", seen.append)
        yield 60
        if seen and DONE in str(seen[0]) and "RECHECK_07" in str(seen[0]):
            break
    else:
        raise AssertionError("滚回底部后复核与总结未恢复")
    DuplexChannel.call = original_call
    result["scroll_rpc_count"] = len(waits)
    result["scroll_rpc"] = waits
    result["live_scroll_verified"] = True
    result.update(
        session_id=sid,
        desktop_pid=process.pid,
        servo_pids=sorted(hosts),
        active_gaps_ms=[round((b - a) * 1000, 3) for a, b in zip(active_ticks, active_ticks[1:])],
        recovery_gaps_ms=[round((b - a) * 1000, 3) for a, b in zip(ticks, ticks[1:]) if b - ticks[0] > elapsed],
    )
    return result


if __name__ == "__main__":
    from tools.verify_zero_reload import verify

    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", action="store_true", help="额外采样长心跳的主线程栈，仅用于定位")
    parser.add_argument("--canvas", choices=("default", "portable", "off"), default="default")
    parser.add_argument("--cpu-load", type=int, default=0, help="附加后端压缩线程数，默认关闭")
    parser.add_argument("--require-zero-rpc", action="store_true", help="在压测窗口发现主线程同步调用时失败")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--servo-host", type=Path)
    parser.add_argument("--application-root", type=Path)
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    PROFILE = args.profile
    if not 0 <= args.cpu_load <= 32:
        parser.error("--cpu-load 取值范围为 0 到 32")
    CPU_LOAD = args.cpu_load
    if not 1 <= args.rounds <= 100 or args.rounds > 1 and CPU_LOAD:
        parser.error("连续压测支持 1 至 100 轮，额外 CPU 加压限单轮")
    ROUNDS = args.rounds
    CHECKPOINTS = args.artifacts
    SERVO_HOST = args.servo_host
    if SERVO_HOST is None:
        project = args.application_root or Path(__file__).resolve().parents[1]
        candidate = project / "native/servo-host/target/release" / host_name()
        if candidate.is_file():
            SERVO_HOST = candidate
    elif SERVO_HOST.name != host_name() or not SERVO_HOST.is_file():
        parser.error(f"--servo-host 需要可执行文件 {host_name()}")
    result = verify(
        args.artifacts,
        scenario=scenario,
        scenario_timeout=85 + (ROUNDS - 1) * 55,
        scenario_servo=True,
        scenario_canvas=args.canvas,
        scenario_restart=True,
        application_root=args.application_root,
    )
    rows = result.get("rounds", [result])
    assert len({r["session_id"] for r in rows}) == ROUNDS
    assert len({r["desktop_pid"] for r in rows}) == 1
    assert all(r["history_rows"] >= 10 for r in rows)
    if ROUNDS > 1:
        assert rows[0]["servo_pids"] and all(r["servo_pids"] == rows[0]["servo_pids"] for r in rows), "Servo 进程变化"
    if args.require_zero_rpc and any(r["ui_rpc_count"] or r["scroll_rpc_count"] for r in rows):
        raise SystemExit(
            f"Qt 主线程同步 RPC，执行与回收 {sum(r['ui_rpc_count'] for r in rows)} 次，"
            f"滚动 {sum(r['scroll_rpc_count'] for r in rows)} 次"
        )
    print(
        {
            k: v
            for k, v in result.items()
            if k
            not in (
                "rounds",
                "active_gaps_ms",
                "recovery_gaps_ms",
                "memory",
                "stacks",
                "servo_stats",
                "ui_rpc",
                "scroll_rpc",
                "generations",
            )
        }
    )
