"""在临时 main.py 的 Qt 事件循环中运行。只向本窗口发送 QTest 事件。"""

import json
from time import monotonic

from tools.eol_guard import write_text_keep_eol as write


def _events(root):
    return sorted((json.loads(p.read_bytes()) for p in (root / "events").glob("*.json")), key=lambda x: x["time"])


def drive(app, root):
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QAbstractButton
    from drifox_zero.sdk import pool_for

    spec = json.loads((root / "case.json").read_bytes())
    team = spec["mode"] == "team"

    def wait(fn, label, timeout=12):
        start = monotonic()
        while not fn():
            if monotonic() - start > timeout:
                raise TimeoutError(label)
            yield 40

    def button(name):
        return next(
            (
                w
                for w in app.allWidgets()
                if isinstance(w, QAbstractButton) and w.objectName() == name and w.isVisible()
            ),
            None,
        )

    def click(w):
        assert w and w.isVisible() and w.isEnabled()
        QTest.mouseClick(w, Qt.LeftButton)

    def snap(stage):
        assert tm.grab().save(str(root / f"stage-{stage}.png"))

    def save():
        write(root / "result.json", json.dumps(result, ensure_ascii=False))

    def members():
        return {m["agent_name"]: m["window_id"] for m in manager.get_members()}

    while True:
        windows = {type(w).__name__: w for w in app.allWidgets() if w.isVisible()}
        tm, chat = windows.get("TabManagerWindow"), windows.get("OpenAIChatToolWindow")
        if (
            tm
            and chat
            and getattr(chat, "backend", None)
            and chat._current_model_name == spec["model"]
            and button("team-collaboration")
        ):
            break
        yield 100
    tm.resize(1220, 860)
    yield 600
    manager = chat._get_team_manager()
    box = chat.input_area
    assert not members() and not box.toPlainText()
    prompted = []
    chat.backend.permission_requested.connect(lambda *_: prompted.append(1))
    snap("home")
    box.insertPlainText(spec["prompt"])
    yield 100
    if team:
        start = monotonic()
        click(button("team-collaboration"))
        yield from wait(lambda: button("teamConfirm"), "团队入口")
        yield 320
        snap("launch")
        click(button("teamConfirm"))
        yield from wait(lambda: len(members()) == 4 and chat._current_session_id == members()["leader"], "队长会话")
        yield from wait(lambda: box.toPlainText() == spec["prompt"] and box.send_btn.isEnabled(), "队长草稿")
        entry = monotonic() - start
        yield 380
        snap("team")
    parent = chat._current_session_id
    by = members()
    pool = pool_for(surface="ui", host=chat, plugin="system-subagent")
    sub = pool["service.system-subagent:runtime"](chat._window_id)
    assert sub is not None
    assert box.toPlainText() == spec["prompt"]
    t0 = monotonic()
    click(box.send_btn)
    end = None
    stop = "timeout"
    last = None
    first_file = None
    output = root / "data/workspaces/默认项目/totals.csv"
    while monotonic() - t0 < spec["timeout"]:
        yield 110
        now = monotonic()
        if first_file is None and output.is_file() and output.stat().st_size:
            first_file = round(now - t0, 2)
        if prompted or (root / "aborted").exists():
            stop = "permission" if prompted else (root / "aborted").read_text()
            break
        events = _events(root)
        ids = {e["child"] for e in events if e["tool"] == "create_thread" and e.get("child")}
        pending = any(manager.get_member_busy_status(sid) == "busy" for sid in by.values())
        busy = (
            chat._is_streaming
            or pending
            or sub.get_running_tasks()
            or any(chat.backend.session_removal_busy(sid) for sid in ids | {parent} | set(by.values()))
        )
        session = chat.session_manager.get_current_session()
        state = (len(events), len(session.messages), len(list((root / "requests").iterdir())))
        if busy or state != last or state[-1] == 0:
            end = None
        elif end is None:
            end = now
        elif now - end >= 3:
            stop = "idle"
            break
        last = state
    finished = end if stop == "idle" else monotonic()
    session = chat.session_manager.get_current_session()
    messages = session.messages
    answer = chat._last_non_hook_assistant_text(session)
    result = {
        "start": t0,
        "end": finished,
        "elapsed": round(finished - t0, 2),
        "first_file": first_file,
        "entry": round(entry, 2) if team else 0,
        "stop": stop,
        "approvals": len(prompted),
        "answer": answer[-3000:],
        "parent": parent,
        "members": by,
        "sub_finished": list(sub._finished_tasks),
        "sub_notices": sum(m.get("_hook_event") == "SubAgentFinished" for m in messages),
        "tasks": [
            {k: t.get(k) for k in ("id", "owner", "status", "depends_on")}
            for t in manager.get_team_tasks(parent)["items"]
        ]
        if team
        else [],
    }
    save()
    yield 420
    snap("result")
    # 自动命名可能晚于主回复。计时已经停止，保留其真实用量再退出。
    if stop == "idle":
        yield from wait(lambda: not any((root / "requests").glob("*.pending")), "标题回执", 75)
    if team and stop == "idle":
        # 验证离开路径。截图、看板、退出及其后的普通聊天均在计时结束之后。
        for role in ("review", "build"):
            tray = tm._team_tray
            view = tray.member_view
            row = next(
                i for i in range(tray.model.rowCount()) if tray.model.data(tray.model.index(i, 0)).startswith(role)
            )
            pos = view.visualRect(tray.model.index(row, 0)).center()
            assert view.isVisible() and view.viewport().rect().contains(pos)
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)
            yield from wait(lambda: chat._current_session_id == by[role], "成员跳转")
            yield 600
            snap(role)
        click(tm._team_tray.leader)
        yield from wait(lambda: chat._current_session_id == parent, "回到队长")
        yield 560
        click(tm.titleBar._tabs["wp-tab:team-board"])
        yield 1050
        board = tm._content_area.currentWidget()
        result["board_rows"] = board.table.rowCount()
        if result["board_rows"]:
            board.table.selectRow(0)
            yield 250
        snap("board")
        click(board.nav_buttons[1])
        yield 900
        snap("flow")
        click(board.return_button)
        yield 470
        click(button("team-collaboration"))
        yield 420
        snap("exit")
        disband = button("teamDisband")
        if disband and not disband.isChecked():
            click(disband)
        click(button("teamConfirm"))
        yield from wait(lambda: not members() and button("team-collaboration").text() == "团队", "团队退出")
        yield 920
        snap("leave")

        def records():
            return [chat.history_manager.get_session_by_session_id(s) for s in by.values()]

        result["exit_ok"] = all(
            s and not s.get("team_run_id") and not (s.get("metadata") or {}).get("team") for s in records()
        )
        result["history_counts"] = [len(s.get("messages") or []) for s in records()]
        result["restored_agent"] = chat._current_agent
        save()
        if spec.get("follow_up"):
            write(root / "follow-up", "1")
            marker = "普通会话验证通过"
            box.insertPlainText("请只回复这八个字：" + marker + "。不用任何工具。")
            yield 150
            click(box.send_btn)
            yield from wait(
                lambda: chat._is_streaming or marker in chat._last_non_hook_assistant_text(session), "普通对话提交"
            )
            yield from wait(lambda: not chat._is_streaming, "普通对话答复", 45)
            yield 680
            result["follow_up"] = (
                not members()
                and marker in chat._last_non_hook_assistant_text(chat.session_manager.get_current_session())
                and all(not rec.get("team_run_id") for rec in records())
            )
            snap("normal")
            save()
