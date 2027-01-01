"""持久子线程的工具入口与 SQLite 恢复回归。"""

import importlib.util
import json
import os
from copy import deepcopy
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "plugins" / "system-subagent"


def load_module(file):
    spec = importlib.util.spec_from_file_location(Path(file).stem, PLUGIN / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


AgentThreadStore = load_module("services/thread_store.py").AgentThreadStore
runtime = load_module("manager.py")
tools = load_module("tools/subagent_tools.py")


@pytest.fixture
def store(tmp_path, monkeypatch):
    from plugins.session_storage.capabilities.db_guard import PluginDBProxy
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    monkeypatch.setattr(DatabaseManager, "_instance", None)
    db = DatabaseManager()
    db.connect(str(tmp_path / "threads.sqlite"))
    try:
        yield AgentThreadStore(PluginDBProxy("system-subagent"), "first-process")
    finally:
        db.close()


def start(store, turn="first", source=""):
    store.start(turn, "first", "session", "session", source, "explore", "question", "", "model")


@pytest.mark.parametrize("kind", ["report", "question", "final"])
def test_only_live_task_owner_can_consume_inbox(store, manager, kind):
    """两个实例里打开同一会话，另一实例即使先轮询，也不能确认、领取或覆盖原实例的信。"""
    import psutil

    home = AgentThreadStore(store.db, f"{os.getpid()}@{psutil.Process().create_time():.3f}")
    start(home)
    if kind == "final":
        assert home.finish("first", "finished", "结果")
        key = "final-first"
    else:
        key = home.publish("first", kind, "内容")
    manager._current_session = lambda: SimpleNamespace(session_id="session", messages=[])
    manager._session_storage = lambda: {}
    sent = []
    manager.set_session_send(lambda text, **kw: sent.append(kw["event_id"]) or True)
    manager.deliver_parent_events()
    assert not sent
    assert not store.claim(key)
    store.hold_live(key)
    store.acknowledge(key)
    assert [row["event_id"] for row in home.deliveries("session")] == [key]
    assert home.claim(key)
    assert not home.claim(key)
    store.hold_live(key)
    store.acknowledge(key)
    assert not store.claim(key)
    assert home.deliveries("session")[0]["lease_owner"] == home.owner
    home.acknowledge(key)
    assert home.deliveries("session") == []


def test_recovery_claim_exclusive_until_lease_expires_or_process_exits(store):
    """原实例退出后有两个接管者，读取相同的旧事件也只能有一个成功。"""
    import psutil

    start(store)
    assert store.finish("first", "finished", "结果")
    key = "final-first"
    assert store.claim(key)
    live = AgentThreadStore(store.db, f"{os.getpid()}@{psutil.Process().create_time():.3f}")
    rival = AgentThreadStore(store.db, "recovering")
    assert live.deliveries("session") and rival.deliveries("session")
    assert live.claim(key)
    assert not rival.claim(key)
    rival.hold_live(key)
    rival.acknowledge(key)
    assert live.deliveries("session")[0]["lease_owner"] == live.owner
    store.execute(f"UPDATE {store.inbox} SET lease_until=0 WHERE event_id=?", (key,))
    assert rival.claim(key)
    rival.acknowledge(key)
    assert live.deliveries("session") == []


def test_recovery_isolation_and_concurrent_turns(store, tmp_path):
    start(store)
    store.checkpoint("first", [{"role": "user", "content": "question"}])
    with pytest.raises((RuntimeError, ValueError)):
        start(store, "overlap", "first")
    other_window = AgentThreadStore(store.db, store.owner)
    assert other_window.lookup("session", "first")["status"] == "running"
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    db = DatabaseManager()
    db.close()
    db.connect(str(tmp_path / "threads.sqlite"))
    new_process = AgentThreadStore(store.db, "second-process")
    assert new_process.lookup("session", "first")["status"] == "interrupted"
    assert new_process.messages("first")[0]["content"] == "question"
    assert new_process.lookup("different-session", "first") is None
    assert new_process.history("different-session", "first", 0, 10) == []
    start(new_process, "second", "first")
    new_process.status("second", "finished")
    with pytest.raises(ValueError):
        start(new_process, "stale", "first")
    new_process.status("second", "running")
    assert new_process.lookup("session", "first")["status"] == "finished"


def test_live_owner_from_other_instance_is_not_recovered(store):
    """多实例共用同一个库时，另一实例正在执行的轮次不得被判成崩溃遗留。

    owner 只比对字面量会把「别的进程」当成「已退出的进程」，于是父会话收到
    「进程退出，轮次已中断」，而那边的 execution 线程照跑且已失去交付通道。
    """
    import psutil

    live = f"{os.getpid()}@{psutil.Process().create_time():.3f}"
    helper = AgentThreadStore(store.db, live)
    helper.start("live-turn", "live-thread", "session", "session", "", "explore", "question", "", "model")

    other = AgentThreadStore(store.db, "dead@1.0")
    assert other.lookup("session", "live-thread")["status"] == "running"
    assert other.deliveries("session") == []


@pytest.mark.parametrize(
    "owner, expected",
    [
        ("999999@1.0", False),  # 进程不存在
        ("legacy-random-owner", False),  # 旧版 owner 不含进程信息，按遗留处理
        (f"{os.getpid()}@1.0", False),  # pid 命中但启动时刻不符：pid 复用
        (f"{os.getpid()}@0", True),  # 未取到启动时刻，只能验到进程存在
    ],
)
def test_owner_alive_judgement(owner, expected):
    assert AgentThreadStore._owner_alive(owner) is expected


@pytest.fixture
def manager(store, monkeypatch):
    agent = SimpleNamespace(steps=3, inherit_history=False, is_subagent=lambda: True)
    agents = SimpleNamespace(
        get_agent=lambda name: agent,
        get_agent_system_prompt=lambda *a, **kw: "system",
        get_agent_tools_schema=lambda *a, **kw: [],
    )
    executor = SimpleNamespace(get_workdir=lambda: "project", _builtin_tools=None)
    manager = runtime.SubAgentManager(agents, executor, lambda: {"model": "offline"})
    manager.thread_store = store
    manager.set_task_store(runtime.SubAgentTaskStore(store.db))
    worker = runtime.SubAgentExecutor
    monkeypatch.setattr(worker, "_serialize_for_api", lambda self, msgs, **kw: SimpleNamespace(messages=msgs.copy()))
    monkeypatch.setattr(worker, "_trigger_hook_sync", lambda *a, **kw: None)

    return manager


def test_dispatch_followup_and_historical_fork(store, manager, monkeypatch):
    requests = []
    worker = runtime.SubAgentExecutor
    monkeypatch.setattr(worker, "start", worker.run)

    def respond(self, messages, *args):
        requests.append(deepcopy(messages))
        return f"answer {len(requests)}", [], ""

    monkeypatch.setattr(worker, "_make_api_call", respond)
    ctx = {"session_id": "session", "sub_agent_manager": manager}
    launch = tools.dispatch_task(ctx, "explore", "first question")
    thread = launch.content["thread_ids"][0]
    assert launch.content["task_ids"] == [thread]

    def control(action, **kw):
        result = tools._subagent_thread_impl(ctx, thread_id=thread, action=action, **kw)
        assert result.success, result.error
        return result.content

    assert control("wait")["status"] == "finished"
    assert manager.get_task_logs(thread)["result"] == "answer 1"
    assert manager.latest_task_for_session("session")["summary"]["status"] == "finished"
    follow = control("send", message="second question")
    assert follow["thread_id"] == thread and follow["turn_id"] != thread
    # 追问换 turn 沿用同一 thread_id：运行面板按 thread_id 归并到同一行
    assert manager._task_thread_ids[follow["turn_id"]] == thread
    assert [msg["content"] for msg in requests[1][-3:]] == [
        "## 子任务\nfirst question",
        "answer 1",
        "## 子任务\nsecond question",
    ]
    fork = control("fork", turn_id=thread, message="branch question")
    assert fork["thread_id"] != thread
    assert manager._task_thread_ids[fork["turn_id"]] == fork["thread_id"]
    branch = store.lookup("session", fork["thread_id"])
    assert (branch["parent_id"], branch["source_turn"]) == (thread, thread)
    assert requests[2][:-1] == requests[1][:-1]
    control("retry")
    assert requests[3] == requests[1]
    first = control("history", limit=1)["events"][0]
    assert all(e["seq"] > first["seq"] for e in control("history", after=first["seq"])["events"])
    result = tools._subagent_thread_impl({**ctx, "session_id": "other"}, thread_id=thread, action="status")
    assert not result.success


def test_dispatch_cwd_uses_session_workdir_not_foreground(store, monkeypatch):
    """后台会话派发子代理：thread cwd 必须取会话目录，不能取前台共享 executor 的当前目录。"""
    agent = SimpleNamespace(steps=3, inherit_history=False, is_subagent=lambda: True)
    agents = SimpleNamespace(
        get_agent=lambda name: agent,
        get_agent_system_prompt=lambda *a, **kw: "system",
        get_agent_tools_schema=lambda *a, **kw: [],
    )
    executor = SimpleNamespace(
        get_workdir=lambda: "D:/foreground",
        _backend=SimpleNamespace(
            get_session_workdir=lambda sid: "C:/workspaces/pokemon" if sid == "bg" else "D:/foreground"
        ),
        _builtin_tools=None,
    )
    manager = runtime.SubAgentManager(agents, executor, lambda: {"model": "offline"})
    manager.thread_store = store
    manager.set_task_store(runtime.SubAgentTaskStore(store.db))
    worker = runtime.SubAgentExecutor
    monkeypatch.setattr(worker, "_serialize_for_api", lambda self, msgs, **kw: SimpleNamespace(messages=msgs.copy()))
    monkeypatch.setattr(worker, "_trigger_hook_sync", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "start", worker.run)
    monkeypatch.setattr(worker, "_make_api_call", lambda self, messages, *a: ("ok", [], ""))
    ctx = {"session_id": "bg", "sub_agent_manager": manager}
    launch = tools.dispatch_task(ctx, "explore", "question")
    thread = launch.content["thread_ids"][0]
    assert store.lookup("bg", thread)["cwd"] == "C:/workspaces/pokemon"
    assert tools._subagent_thread_impl(ctx, thread_id=thread, action="wait").success
    follow = tools._subagent_thread_impl(ctx, thread_id=thread, action="send", message="next")
    assert follow.success, follow.error


@pytest.mark.parametrize("stop", [False, True])
def test_input_during_request_pause_and_resume(manager, store, monkeypatch, stop):
    entered, release = Event(), Event()
    seen = []

    def respond(self, messages, *args):
        seen.append(deepcopy(messages))
        if len(seen) == 1:
            entered.set()
            assert release.wait(5)
        return "reply", [], ""

    monkeypatch.setattr(runtime.SubAgentExecutor, "_make_api_call", respond)
    ref = {}
    assert manager.execute_task("live", "explore", "start", session_id="session", executor_ref=ref)
    worker = ref["executor"]
    try:
        assert entered.wait(5)
        control = lambda action, **kw: manager.control_thread("session", action, "live", **kw)
        assert control("pause")["status"] == "paused"
        for msg in ("one", "two"):
            assert control("send", message=msg)["queued"]
        release.set()
        assert not worker.wait(40)
        control("stop" if stop else "resume")
        assert worker.wait(5000)
        if stop:
            assert control("status")["status"] == "cancelled"
            # 新轮从已保存的回答恢复，并按顺序合并尚未消费的消息。
            monkeypatch.setattr(runtime.SubAgentExecutor, "start", runtime.SubAgentExecutor.run)
            control("resume")
            assert [m["content"] for m in seen[-1][-3:-1]] == ["one", "two"]
        else:
            assert control("status")["status"] == "finished"
            assert [m["content"] for m in seen[-1][-3:]] == ["reply", "one", "two"]
        assert len(seen) == 2
        assert not store.enqueue("live", "late")
    finally:
        release.set()
        if worker.isRunning():
            worker.cancel()
            worker.wait(5000)


def test_tool_pairs_survive_fork(manager, store, monkeypatch):
    worker = runtime.SubAgentExecutor
    monkeypatch.setattr(worker, "start", worker.run)
    seen = []

    def respond(self, messages, *args):
        seen.append(deepcopy(messages))
        if len(seen) == 1:
            calls = [{"id": "call", "type": "function", "function": {"name": "read", "arguments": "{}"}}]
            return "", calls, "read the file"
        return "done", [], ""

    monkeypatch.setattr(worker, "_make_api_call", respond)
    monkeypatch.setattr(
        worker, "_call_child_tool", lambda *args: {"role": "tool", "content": "file", "tool_call_id": "call"}
    )
    assert manager.execute_task("source", "explore", "read", session_id="session")
    assert store.lookup("session", "source")["status"] == "finished"
    manager.control_thread("session", "fork", "source", message="review")
    assert seen[-1][:-2] == seen[1]
    assistant, tool = seen[1][-2:]
    assert assistant["tool_calls"][0]["id"] == tool["tool_call_id"]


def test_parent_chat_branch_follows_only_inherited_dispatch(manager, store, monkeypatch):
    worker = runtime.SubAgentExecutor
    requests = []
    monkeypatch.setattr(worker, "start", worker.run)

    def respond(self, messages, *args):
        requests.append(deepcopy(messages))
        return f"answer {len(requests)}", [], ""

    monkeypatch.setattr(worker, "_make_api_call", respond)
    ctx = {"session_id": "parent", "sub_agent_manager": manager}
    launch = tools.dispatch_task(ctx, "explore", "initial").content
    thread = launch["thread_ids"][0]
    parent = [
        {"role": "user", "_turn_id": "user-turn"},
        {"role": "tool", "name": "subagent", "tool_call_id": "dispatch", "content": str(launch)},
    ]
    child = SimpleNamespace(session_id="branch", messages=deepcopy(parent))
    manager._current_session = lambda: child
    manager._session_storage = lambda: {"parent": {"messages": parent}}
    after_cut = manager.control_thread("parent", "send", thread, message="parent only")
    parent.append({"role": "tool", "name": "subagent_thread", "tool_call_id": "follow", "content": after_cut})
    assert manager.control_thread("branch", "status", thread)["turn_id"] == thread
    events = manager.control_thread("branch", "history", thread)["events"]
    assert events and all(e["turn_id"] == thread for e in events)
    with pytest.raises(ValueError):
        manager.control_thread("branch", "status", thread, turn_id=after_cut["turn_id"])
    with pytest.raises(ValueError):
        manager.control_thread("branch", "stop", thread)
    for key, value in [("role", "user"), ("name", "subagent_status"), ("tool_call_id", "unrelated")]:
        with monkeypatch.context() as patch:
            patch.setitem(child.messages[1], key, value)
            with pytest.raises(ValueError):
                manager.control_thread("branch", "send", thread, message="invalid")

    sent = tools._subagent_thread_impl(
        {**ctx, "session_id": "branch"}, action="send", thread_id=thread, message="branch only"
    )
    assert sent.success, sent.error
    local = sent.content["thread_id"]
    assert local != thread
    assert [m["content"] for m in requests[-1][-3:]] == ["## 子任务\ninitial", "answer 1", "## 子任务\nbranch only"]
    manager.control_thread("branch", "send", thread, turn_id=thread, message="continue")
    assert requests[-1][-2]["content"] == "answer 3"
    assert store.lookup("parent", thread)["turn_id"] == after_cut["turn_id"]
    assert store.lookup("branch", local)["source_turn"] == sent.content["turn_id"]


def test_mail_survives_session_switch_and_restart(store, manager, tmp_path, monkeypatch):
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    monkeypatch.setattr(SessionStore, "_instance", None)
    history = SessionStore(str(tmp_path)).session_repo
    start(store)
    assert store.finish_if_drained("first", "final answer")
    live = SimpleNamespace(session_id="other", messages=[])
    assert history.save({"session_id": "session", "messages": []})
    sent = []

    def send(text, **params):
        sent.append((text, params))
        return True

    manager._current_session = lambda: live
    manager._session_storage = lambda: history
    manager.set_session_send(send)
    manager.deliver_parent_events()
    assert len(sent) == 1
    text, args = sent[0]
    assert "final answer" in text and args["expected_session_id"] == "session"
    msg = {
        "role": "user", "_delivery_id": args["event_id"], "_hook_event": args["hook_event"],
        "_hook_injected": True, "content": text,
    }
    live.session_id = "session"
    live.messages.append(msg)
    manager.deliver_parent_events()
    assert manager.thread_store.deliveries("session")
    # 消息已保存但还没 ack 就重启，仍然只出现一次。
    assert history.save({"session_id": "session", "messages": [msg.copy()]})
    db = DatabaseManager()
    db.close()
    db.connect(str(tmp_path / SessionStore.DB_FILENAME))
    manager.thread_store = AgentThreadStore(store.db, "next restart")
    manager.deliver_parent_events()
    assert not manager.thread_store.deliveries("session")
    assert len(sent) == 1


def _prepare_delivery(store, manager, tmp_path, monkeypatch, terminal="error", event_age=None, messages=None):
    from plugins.storage_backend.store.session_store import SessionStore

    monkeypatch.setattr(SessionStore, "_instance", None)
    history = SessionStore(str(tmp_path)).session_repo
    assert history.save({"session_id": "session", "messages": list(messages or [])})
    start(store)
    store.finish("first", terminal, "boom")
    if event_age is not None:
        store.execute(f"UPDATE {store.inbox} SET created_at=datetime('now', ?)", (event_age,))
    sent = []

    def send(text, **params):
        sent.append((text, params))
        return True

    manager._current_session = lambda: SimpleNamespace(session_id="session", messages=list(messages or []))
    manager._session_storage = lambda: history
    manager.set_session_send(send)
    return sent


def _msg_at(hours_ago):
    from datetime import datetime, timedelta

    ts = (datetime.now() - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M:%S")
    return {"role": "user", "content": "probe", "timestamp": ts}


def test_failed_final_does_not_start_turn_when_idle(store, manager, tmp_path, monkeypatch):
    """失败终态在空闲会话不补发：否则打开会话就被旧失败开一轮。"""
    sent = _prepare_delivery(store, manager, tmp_path, monkeypatch, terminal="error")
    manager._engine_busy_getter = lambda: False
    manager.deliver_parent_events()
    assert not sent
    assert not store.deliveries("session")


def test_interrupted_final_suppressed_when_idle(store, manager, tmp_path, monkeypatch):
    """崩溃恢复的 interrupted 同样按失败类处理：只进面板，不自动开轮。"""
    sent = _prepare_delivery(store, manager, tmp_path, monkeypatch, terminal="interrupted")
    manager._engine_busy_getter = lambda: False
    manager.deliver_parent_events()
    assert not sent
    assert not store.deliveries("session")


def test_failed_final_still_injected_while_streaming(store, manager, tmp_path, monkeypatch):
    """流式中仍按原通道静默注入，不丢失败信息。"""
    sent = _prepare_delivery(store, manager, tmp_path, monkeypatch, terminal="stalled")
    manager._engine_busy_getter = lambda: True
    manager.deliver_parent_events()
    assert len(sent) == 1
    assert sent[0][1]["event_id"] == "final-first"
    assert "[stalled]" in sent[0][0]


def test_failed_final_default_busy_still_delivers(store, manager, tmp_path, monkeypatch):
    """未注入判忙回调时保守按繁忙：维持原补投行为，不静默吞通知。"""
    sent = _prepare_delivery(store, manager, tmp_path, monkeypatch, terminal="error")
    manager._engine_busy_getter = None
    manager.deliver_parent_events()
    assert len(sent) == 1


def test_history_session_final_only_marked_acknowledged(store, manager, tmp_path, monkeypatch):
    """事件早于会话最后活动：打开历史会话只标记已读，成功类也不补发。"""
    sent = _prepare_delivery(
        store,
        manager,
        tmp_path,
        monkeypatch,
        terminal="finished",
        event_age="-2 hours",
        messages=[_msg_at(0)],
    )
    manager._engine_busy_getter = lambda: False
    manager.deliver_parent_events()
    assert not sent
    assert not store.deliveries("session")


def test_success_final_newer_than_last_activity_delivers(store, manager, tmp_path, monkeypatch):
    """任务在用户离开后才结束：事件晚于最后活动，回来时照常补投一次。"""
    sent = _prepare_delivery(
        store,
        manager,
        tmp_path,
        monkeypatch,
        terminal="finished",
        messages=[_msg_at(2)],
    )
    manager._engine_busy_getter = lambda: False
    manager.deliver_parent_events()
    assert len(sent) == 1
    assert sent[0][1]["event_id"] == "final-first"


def test_fresh_success_final_delivers_once(store, manager, tmp_path, monkeypatch):
    """没有历史活动时，刚结束的成功结果照常补投一次。"""
    sent = _prepare_delivery(store, manager, tmp_path, monkeypatch, terminal="finished")
    manager._engine_busy_getter = lambda: False
    manager.deliver_parent_events()
    assert len(sent) == 1
    assert sent[0][1]["event_id"] == "final-first"


@pytest.mark.parametrize("role,extra", [
    ("assistant", {}), ("tool", {}), ("user", {"_hook_event": "SubAgentMessage", "_hook_injected": True}),
])
def test_parent_reply_between_child_finish_and_poll_is_not_a_new_user_turn(
    store, manager, tmp_path, monkeypatch, role, extra
):
    """用户没开新话题，不能因父轮先保存回复就丢掉完成通知。"""
    sent = _prepare_delivery(
        store, manager, tmp_path, monkeypatch, terminal="finished", event_age="-2 seconds",
        messages=[_msg_at(1), dict(_msg_at(0), role=role, **extra)],
    )
    manager._engine_busy_getter = lambda: False
    manager.deliver_parent_events()
    assert [params["event_id"] for _, params in sent] == ["final-first"]


@pytest.mark.parametrize("encoding", ["mapping", "json", "repr"])
def test_query_with_complete_result_is_a_receipt_only_after_save(store, manager, tmp_path, monkeypatch, encoding):
    sent = _prepare_delivery(store, manager, tmp_path, monkeypatch, terminal="finished")
    manager._engine_busy_getter = lambda: False
    result = {"tasks": [{"task_id": "first", "status": "finished", "result": "boom"}]}
    data = {"mapping": result, "json": json.dumps(result), "repr": repr(result)}[encoding]
    message = {"role": "tool", "name": "subagent_status", "tool_call_id": "call", "success": True, "content": data}
    manager._current_session = lambda: SimpleNamespace(session_id="session", messages=[message])
    attempts = []
    manager._parent_session = SimpleNamespace(
        owns=lambda sid: True, get_current_session=lambda sid: manager._current_session(),
        persist_mail_receipt=lambda sid, key: attempts.append((sid, key)),
    )
    manager.deliver_parent_events()
    assert not sent and store.deliveries("session")
    assert attempts == [("session", "call")]
    assert manager._session_storage().save({"session_id": "session", "messages": [message]})
    manager.deliver_parent_events()
    assert not sent and not store.deliveries("session")


@pytest.mark.parametrize("override", [
    {"name": "other"}, {"tool_call_id": ""}, {"role": "user"}, {"success": False},
    {"content": {"tasks": [{"task_id": "first", "status": "finished"}]}},
    {"content": {"tasks": [{"task_id": "another", "status": "finished", "result": "boom"}]}},
    {"content": {"tasks": [{"task_id": "first", "status": "finished", "result": "incomplete"}]}},
])
def test_query_without_result_does_not_swallow_final(store, manager, tmp_path, monkeypatch, override):
    message = {
        "role": "tool", "name": "subagent_status", "tool_call_id": "call", "success": True,
        "content": {"tasks": [{"task_id": "first", "status": "finished", "result": "boom"}]}, **override,
    }
    sent = _prepare_delivery(store, manager, tmp_path, monkeypatch, terminal="finished", messages=[message])
    manager._engine_busy_getter = lambda: False
    manager.deliver_parent_events()
    assert len(sent) == 1 and sent[0][1]["event_id"] == "final-first"


def test_legacy_inbox_without_created_at_migrates(store):
    """旧库（无 created_at 列）自动补列；旧行 NULL 由投递侧按历史处理。"""
    store.execute(
        f"CREATE TABLE {store.inbox} (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
        "event_id TEXT NOT NULL UNIQUE, session_id TEXT NOT NULL, thread_id TEXT NOT NULL, "
        "turn_id TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, terminal TEXT NOT NULL DEFAULT '', "
        "answer TEXT, acknowledged INTEGER NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0, "
        "lease_owner TEXT NOT NULL DEFAULT '')"
    )
    store.ensure()
    assert store.execute(f"SELECT created_at FROM {store.inbox} LIMIT 1") == []
    store.ready = False  # 模拟另一窗口启动：重走 ensure 的探测/补列分支
    store.ensure()  # 已迁移后重复调用必须幂等（多窗口启动路径）


def test_multi_wait_report_question_and_targeted_answer(store, manager, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    start(store)
    store.start("observer", "observer", "session", "session", "", "explore", "observe", "", "offline")
    worker = runtime.SubAgentExecutor
    calls = []
    launched = Event()

    def respond(self, msgs, *args):
        calls.append(deepcopy(msgs))
        if len(calls) == 1:
            assert launched.wait(5)
            return (
                "",
                [
                    {
                        "id": "call1",
                        "type": "function",
                        "function": {"name": "send_parent", "arguments": '{"kind":"question","message":"which file?"}'},
                    }
                ],
                "",
            )
        return "done", [], ""

    # 走实际 worker 工具循环和插件 impl，只替换模型和工具宿主。
    def execute(name, args, *, hook_context, **kw):
        assert name == "send_parent"
        return tools._send_parent_impl({"parent_messenger": hook_context["parent_messenger"]}, **args)

    manager._tool_resources.bind = lambda name, context, **kw: lambda args: execute(name,args,hook_context=context)
    # 使用真实的子任务授权边界。这里的模拟 agent 默认没有任何工具，只给本例需要的通道。
    monkeypatch.setattr(
        manager._agent_manager,
        "get_agent_tools_schema",
        lambda *args, **kw: [{"type": "function", "function": {"name": "send_parent"}}] if kw["is_subagent_call"] else [],
    )
    monkeypatch.setattr(worker, "_make_api_call", respond)
    monkeypatch.setattr(worker, "_check_ui_tool_permission", lambda *args: "allow")
    ref = {}
    assert manager.execute_task("child", "explore", "inspect", session_id="session", executor_ref=ref)
    child = ref["executor"]
    ctx = {"sub_agent_manager": manager, "session_id": "session"}

    def wait(after):
        result = tools._subagent_thread_impl(
            ctx, action="wait", thread_ids=["child", "observer"], after=after, timeout=5
        )
        assert result.success, result.error
        return result.content

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(wait, 0)
            report = store.publish("observer", "report", "checking callers")
            result = future.result(5)
            assert [e["event_id"] for e in result["events"]] == [report]
            future = pool.submit(wait, result["cursor"])
            launched.set()
            result = future.result(5)
            question = result["events"][0]
            assert question["kind"] == "question" and question["thread_id"] == "child"
            assert not child.wait(40)
            with pytest.raises(ValueError):
                manager.control_thread("session", "send", "observer", question_id=question["event_id"], message="wrong")
            with pytest.raises(ValueError):
                manager.control_thread("other", "send", "child", question_id=question["event_id"], message="wrong")
            future = pool.submit(wait, result["cursor"])
            store.finish_if_drained("observer", "other result")
            assert future.result(5)["events"][0]["body"] == "other result"
            answered = tools._subagent_thread_impl(
                ctx, action="send", thread_id="child", question_id=question["event_id"], message="main.py"
            )
            assert answered.success, answered.error
            assert child.wait(5000)
            assert calls[-1][-1]["content"] == "main.py"
            assert store.lookup("session", "child")["status"] == "finished"
            with pytest.raises(ValueError):
                manager.control_thread(
                    "session", "send", "child", question_id=question["event_id"], message="duplicate"
                )
    finally:
        launched.set()
        child.cancel()
        child.wait(5000)


def test_busy_delivery_checks_session_and_deduplicates_on_consume(monkeypatch):
    from queue import Queue
    from plugins.model_backend.inference.model_exchange import ModelExchange
    from plugins.session_backend.capabilities import ui_core

    backend = SimpleNamespace(chat_engine=SimpleNamespace(is_streaming=True), _hook_message_queue=Queue())
    host = SimpleNamespace(_window_id="w", backend=backend)
    monkeypatch.setattr(ui_core, "_live_session", lambda wid, sid: host if (wid, sid) == ("w", "A") else None)
    send = ui_core._session_control(host)["send"]
    kwargs = {"hook_event": "SubAgentMessage", "event_id": "report-1", "expected_session_id": "A"}
    assert send("progress", **kwargs)
    assert send("progress", **kwargs)
    assert not send("progress", **{**kwargs, "expected_session_id": "B"})
    messages = [backend._hook_message_queue.get_nowait() for _ in range(2)]
    visible = []
    worker = SimpleNamespace(
        session_id="B", messages=visible, _live_session_messages=visible, _append_to_api_cache=lambda msgs: None
    )
    ModelExchange._append_injected_messages(worker, messages)
    assert not visible
    worker.session_id = "A"
    ModelExchange._append_injected_messages(worker, messages)
    ModelExchange._append_injected_messages(worker, messages)
    assert visible == [
        {"role": "user", "_delivery_id": "report-1", "_hook_event": "SubAgentMessage",
         "_hook_injected": True, "content": "progress"}
    ]


def test_lost_queue_replayed_after_restart(store, manager):
    start(store)
    message = store.publish("first", "report", "progress")
    manager._current_session = lambda: SimpleNamespace(session_id="session", messages=[])
    manager._session_storage = lambda: {}
    delivered = []
    manager.set_session_send(lambda text, **kw: delivered.append(kw["event_id"]))
    manager.deliver_parent_events()
    assert delivered == [message]
    # 上个进程已接受消息，但尚未写入会话历史。
    manager.thread_store = AgentThreadStore(store.db, "another process")
    manager.deliver_parent_events()
    assert delivered == [message, message]
    assert manager.thread_store.lookup("session", "first")["status"] == "interrupted"
    assert manager.thread_store.notifications(["first"], 0)[-1]["terminal"] == "interrupted"


def test_subagent_delivery_id_is_not_a_user_turn(manager):
    """父会话投递 ID 只负责回执幂等，不占用户轮次或撤销定位。"""
    from plugins.session_backend.core.conversation.message_content import (
        consolidate_messages, counts_as_session_input, find_turn_index, group_messages_for_display,
    )

    raw = {
        "role": "user", "content": "完成", "_delivery_id": "event-1",
        "_hook_event": "SubAgentFinished", "_hook_injected": True,
    }
    message = consolidate_messages([raw])[0]
    assert message["_delivery_id"] == "event-1"
    assert "_turn_id" not in message
    assert not counts_as_session_input(message)
    assert find_turn_index([message], "event-1") is None
    # 内联引用段展示：只出 assistant 展示块，不占 user round
    _qb = group_messages_for_display([message])
    assert len(_qb) == 1 and _qb[0][0].get('_subagent_quote') is True
    assert all(m.get('role') != 'user' for b in _qb for m in b)
    assert counts_as_session_input({"role": "user", "content": "真实用户", "_turn_id": "user-1"})


def test_parent_tool_registration_and_worker_only_context(monkeypatch):
    from plugins.tool_backend.execution.python_provider import bind_python
    from plugins.tool_backend.execution.resources import ToolResources
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    registry = ToolRegistry()
    from plugins.tool_backend.loaders.plugin_tool_loader import _PluginRegistryProxy

    tools.register(_PluginRegistryProxy(registry, "system-subagent"))
    from plugins.tool_backend.toolkit import compact_tool_schemas

    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: registry)
    full = registry.schemas()
    visible = {s["function"]["name"] for s in compact_tool_schemas(full)}
    assert visible == {"subagent", "subagent_status", "subagent_thread", "subagent_list"}
    assert {s["function"]["name"] for s in full} == visible | {"send_parent"}
    for removed in ("subagent_reply", "subagent_message", "subagent_close"):
        assert registry.get(removed) is None
    from plugins.qt_frontend.widgets.cards.settings.plugin_components_card import _estimate_tools_tokens

    monkeypatch.setattr("plugins.tool_backend.toolkit._ensure_plugin_tools_loaded", lambda: None)
    _, registered_count, visible_count = _estimate_tools_tokens("system-subagent")
    assert (registered_count, visible_count) == (5, 4)
    from plugins.session_backend.core.conversation.agent import Agent, AgentManager

    agent_manager = AgentManager()
    agent = Agent.from_dict({"name": "test", "mode": "all"})
    monkeypatch.setattr(agent_manager, "get_agent", lambda name: agent)
    monkeypatch.setattr("plugins.tool_backend.toolkit.get_builtin_tools_schema", lambda *args, **kwargs: full)
    for child, expected in [(False, visible), (True, {"send_parent"})]:
        schemas = agent_manager.get_agent_tools_schema("test", is_subagent_call=child)
        assert {tool["function"]["name"] for tool in schemas} == expected
    thread = registry.get("subagent_thread")
    assert thread is not None
    assert "close" in thread.schema["function"]["parameters"]["properties"]["action"]["enum"]
    sender = registry.get("send_parent")
    executor = ToolResources()
    assert not bind_python(executor, sender, {"message": "test"}, "parent")().success
    context = {"is_subagent_call": True, "parent_messenger": lambda kind, body: (kind, body)}
    assert bind_python(executor, sender, {"message": "test"}, "session", context)().content == (
        "report",
        "test",
    )


def test_restart_answer_resumes_checkpoint_and_does_not_reanswer(store, manager, monkeypatch):
    start(store)
    store.checkpoint("first", [{"role": "user", "content": "read directory"}])
    question = store.publish("first", "question", "which file?")
    manager.thread_store = AgentThreadStore(store.db, "new process")
    worker = runtime.SubAgentExecutor
    monkeypatch.setattr(worker, "start", worker.run)
    requests = []

    def respond(self, messages, *args):
        requests.append(deepcopy(messages))
        return "done", [], ""

    monkeypatch.setattr(worker, "_make_api_call", respond)
    manager._tool_resources.get_workdir = lambda: ""
    manager._model_config_for = lambda name: {"model": name}
    result = manager.control_thread("session", "send", "first", question_id=question, message="main.py")
    assert result["answered"] == question and result["thread_id"] == "first"
    assert result["turn_id"] != "first"
    assert manager.control_thread("session", "status", "first")["status"] == "finished"
    assert requests[0][0]["content"] == "read directory"
    assert "main.py" in requests[0][1]["content"]


def test_dispatch_from_parallel_tool_owns_worker_on_ui_thread(manager, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from PyQt5.QtCore import QEventLoop, QThread, QTimer
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    worker = runtime.SubAgentExecutor
    constructed = []
    original = worker.__init__

    def init(self, *args, **kwargs):
        constructed.append(QThread.currentThread())
        original(self, *args, **kwargs)

    monkeypatch.setattr(worker, "__init__", init)
    monkeypatch.setattr(worker, "_make_api_call", lambda *args: ("done", [], ""))
    ref = {}
    loop = QEventLoop()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="tool_parallel") as pool:
        pending = pool.submit(
            manager.execute_task, "parallel", "explore", "inspect", session_id="session", executor_ref=ref
        )
        timer = QTimer()
        timer.timeout.connect(lambda: loop.quit() if pending.done() else None)
        timer.start(5)
        QTimer.singleShot(3000, loop.quit)
        loop.exec_()
        timer.stop()
        assert pending.result(timeout=1)
    assert constructed == [app.thread()]
    assert manager.thread_store.lookup("session", "parallel")
    child = ref["executor"]
    assert child.wait(3000)
    assert child.isFinished()
    assert manager.thread_store.lookup("session","parallel")["status"] == "finished"


def test_send_from_older_turn_after_tool_followup(manager, store, monkeypatch):
    worker = runtime.SubAgentExecutor
    requests = []
    monkeypatch.setattr(worker, "start", worker.run)

    def respond(self, messages, *args):
        requests.append([m["content"] for m in messages])
        return f"answer {len(requests)}", [], ""

    monkeypatch.setattr(worker, "_make_api_call", respond)
    assert manager.execute_task("original", "explore", "start", session_id="session")
    later = manager.control_thread("session", "send", "original", message="from parent")
    reply = manager.control_thread("session", "send", "original", turn_id="original", message="from card")
    assert store.lookup("session", "original", reply["turn_id"])["source_turn"] == later["turn_id"]
    assert requests[-1][-3:] == ["## 子任务\nfrom parent", "answer 2", "## 子任务\nfrom card"]
    with pytest.raises(ValueError):
        manager.control_thread("session", "send", "original", turn_id="unknown", message="invalid")


def test_card_and_parallel_tool_send_share_active_turn(manager, store, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from PyQt5.QtCore import QEventLoop, QTimer
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    start(store)
    store.checkpoint("first", [{"role":"user","content":"initial"}, {"role":"assistant","content":"done"}])
    store.finish_if_drained("first", "done")
    manager._tool_resources.get_workdir = lambda: ""
    manager._model_config_for = lambda model: {"model": model}
    # 捕获确实创建的执行器；保持这一轮运行，以便核对并发输入的投递位置。
    launched = []
    monkeypatch.setattr(runtime.SubAgentExecutor, "start", lambda self: launched.append(self.task_id))
    receipt = manager.control_thread("session", "send", "first", message="first follow-up")
    ctx = {"sub_agent_manager": manager, "session_id": "session"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        other = pool.submit(tools._subagent_thread_impl, ctx, action="send", thread_id="first", message="from tool")
        card = manager.control_thread("session", "send", "first", turn_id="first", message="from old card")
        loop = QEventLoop()
        timer = QTimer()
        timer.timeout.connect(lambda: loop.quit() if other.done() else None)
        timer.start(5)
        QTimer.singleShot(2000, loop.quit)
        loop.exec_()
        timer.stop()
        result = other.result(timeout=1)
    assert app and result.success and result.content["queued"] and card["queued"]
    assert launched == [receipt["turn_id"]] == [result.content["turn_id"]] == [card["turn_id"]]
    assert [m["content"] for m in store.pending(card["turn_id"])[0]] == ["from old card", "from tool"]


def test_send_at_completion_boundary(manager, store, monkeypatch):
    start(store)
    store.checkpoint("first", [{"role":"user","content":"initial"}, {"role":"assistant","content":"done"}])
    # 最终事件先落库，模拟 worker 尚未发布 finished 状态的一瞬间。
    with monkeypatch.context() as patch:
        patch.setattr(store, "status", lambda *args: None)
        assert store.finish_if_drained("first","done")
    manager._tool_resources.get_workdir = lambda: ""
    manager._model_config_for = lambda model: {"model":model}
    monkeypatch.setattr(runtime.SubAgentExecutor, "start", lambda self: None)
    sent = manager.control_thread("session","send","first",message="more")
    assert store.lookup("session","first","first")["status"] == "finished"
    assert store.lookup("session","first",sent["turn_id"])["source_turn"] == "first"


def test_public_lifecycle_uses_current_turn_and_session(store, manager, monkeypatch):
    monkeypatch.setattr(runtime.SubAgentExecutor, "start", lambda self: None)
    ctx = {"session_id": "session", "sub_agent_manager": manager}
    other = {**ctx, "session_id": "other"}
    thread = tools.dispatch_task(ctx, task="first").content["thread_id"]
    def control(context, action, **kwargs):
        return tools._subagent_thread_impl(context, thread_id=thread, action=action, **kwargs)

    assert control(ctx, "send", message="first update").content["queued"]

    store.checkpoint(thread, [{"role": "user", "content": "first"}])
    store.finish(thread, "finished", "done")

    turn = control(ctx, "send", message="second").content["turn_id"]
    assert turn != thread
    assert not control(other, "send", message="wrong session").success
    assert not control(other, "close").success
    assert not control(ctx, "send", message="wrong turn", turn_id="unknown").success
    assert control(ctx, "send", message="steer", turn_id=turn).success
    assert store.pending(turn)[0][0]["content"] == "steer"
    assert tools._subagent_thread_impl(ctx, action="close", thread_id=thread, message="done").success
    store.finish(turn, "cancelled", "done")
    assert control(ctx, "close").success
    assert not control(ctx, "send", message="again").success
    recovered = AgentThreadStore(store.db, store.owner)
    assert recovered.lookup("session", thread)["turn_id"] == turn
    assert recovered.is_closed(thread)


def test_external_executor_dispatch_without_local_model(store, manager, monkeypatch):
    from plugins.session_backend.core.conversation.agent import Agent
    from plugins.runtime_bridge.registries.subagent_executor_registry import SubAgentExecutorRegistry

    agent = Agent.from_dict({"name": "remote", "executor": {"kind": "acp", "provider": "fixture"}})
    manager._agent_manager.get_agent = lambda name: agent
    manager._get_llm_config = lambda: pytest.fail("external dispatch requested local credentials")
    received = []

    def factory(*, executor_spec, **kwargs):
        received.append((executor_spec, kwargs["llm_config"]))
        return runtime.SubAgentExecutor(**kwargs)

    reg = SubAgentExecutorRegistry.get_instance()
    factory.id = "acp"
    reg.register(factory, source="plugin:fixture")
    monkeypatch.setattr(runtime.SubAgentExecutor, "start", lambda self: None)
    ctx = {"session_id": "session", "sub_agent_manager": manager}
    try:
        assert tools.dispatch_task(ctx, "remote", "first", model="remote-model").success
        assert received == [(agent.executor, {"model": "remote-model"})]
    finally:
        reg.unregister_plugin("fixture")
    failure = tools.dispatch_task(ctx, "remote", "second")
    assert not failure.success and "acp" in failure.error


def test_adapter_plugin_lifecycle_and_followup(store, manager, tmp_path, monkeypatch, plugin_enabled, request):
    request.addfinalizer(plugin_enabled("fixture-adapter"))
    from plugins.session_backend.core.conversation.agent import Agent
    from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
    from plugins.runtime_bridge.registries.subagent_executor_registry import SubAgentExecutorRegistry

    from tools.eol_guard import write_text_keep_eol
    registry = SubAgentExecutorRegistry()
    monkeypatch.setattr(SubAgentExecutorRegistry, "get_instance", lambda: registry)
    plugins = RuntimeComponentLoader("subagent_executors", registry)
    root = tmp_path / "fixture-adapter"
    source = root / "subagent_executors" / "remote.py"
    source.parent.mkdir(parents=True)
    (root / ".drifox-plugin").mkdir()
    write_text_keep_eol(root / ".drifox-plugin/plugin.json", json.dumps({
        "name": root.name, "version": "1.0.0", "components": {"subagent_executors": True},
        "capabilities": ["runtime.executor.register"]
    }))
    code = """from drifox_zero.sdk import ExternalSubAgentExecutor

class Remote(ExternalSubAgentExecutor):
    id = "acp"
    def execute_turn(self, messages, model):
        return f"{self.executor_spec['provider']}/{model}/{len(messages)}"

def register(pool):
    pool["runtime.executor.register"](Remote)
"""
    write_text_keep_eol(source, code)
    plugins.scan_roots([tmp_path])
    assert registry.kinds() == ["acp"]
    try:
        agent = Agent.from_dict({"name": "remote", "model": "demo", "executor": {"kind": "acp", "provider": "test"}})
        manager._agent_manager.get_agent = lambda name: agent
        manager._get_llm_config = lambda: pytest.fail("外部执行器读取了本地模型凭据")
        monkeypatch.setattr(runtime.SubAgentExecutor, "start", runtime.SubAgentExecutor.run)
        ctx = {"session_id": "session", "sub_agent_manager": manager}
        launched = tools.dispatch_task(ctx, "remote", "first")
        assert launched.success, launched.error
        thread = launched.content["thread_id"]
        assert store.messages(thread)[-1]["content"] == "test/demo/3"
        follow = tools._subagent_thread_impl(ctx, thread_id=thread, action="send", message="second")
        assert follow.success, follow.error
        assert store.messages(follow.content["turn_id"])[-1]["content"] == "test/demo/5"
        write_text_keep_eol(source, code.replace('"acp"', '"replacement"'))
        assert plugins.reload_plugin("fixture-adapter")
        assert registry.kinds() == ["replacement"]
        assert not tools.dispatch_task(ctx, "remote", "third").success
    finally:
        plugins.unload_plugin("fixture-adapter")
    assert registry.kinds() == []


def test_acp_stdio_echo_from_plugin(store, manager, monkeypatch, tmp_path, plugin_enabled, request):
    request.addfinalizer(plugin_enabled("acp-echo"))
    pytest.importorskip("acp", reason="通过 uv run --with agent-client-protocol 安装可选协议测试依赖")
    from plugins.session_backend.core.conversation.agent import AgentManager
    from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader

    demo = Path(__file__).parent / "e2e" / "acp-echo"
    from plugins.runtime_bridge.registries.subagent_executor_registry import SubAgentExecutorRegistry

    registry = RuntimeComponentLoader("subagent_executors", SubAgentExecutorRegistry.get_instance())
    manifest = json.loads((demo / ".drifox-plugin/plugin.json").read_text(encoding="utf-8"))
    assert manifest["components"]["subagent_executors"] and manifest["components"]["agents"]
    registry.scan_roots([demo.parent])
    assert SubAgentExecutorRegistry.get_instance().has(manifest["name"])
    try:
        agent = AgentManager(str(demo / "agents")).get_agent("acp-echo")
        assert agent is not None and agent.is_external()
        manager._agent_manager.get_agent = lambda name: agent
        manager._get_llm_config = lambda: pytest.fail("ACP 派发读取了本地凭据")
        manager._tool_resources.get_workdir = lambda: str(tmp_path)
        ref = {}
        assert manager.execute_task("echo", "acp-echo", "你好", session_id="session", executor_ref=ref)
        assert ref["executor"].wait(20000)
        assert ref["executor"].execution_error is None
        assert store.lookup("session", "echo")["status"] == "finished"
        assert store.messages("echo")[-1]["content"] == "来自 ACP：## 子任务\n你好"
    finally:
        registry.unload_plugin("acp-echo")


@pytest.mark.parametrize("tier", ["top", "high", "medium", "basic"])
def test_tiered_dispatch_from_plugin_settings(manager, store, monkeypatch, tier):
    from plugins.session_backend.core.conversation.agent import Agent

    settings = {"tiered_models": True, "subagent_model": "Common:shared", f"model_{tier}": f"Provider:{tier}"}
    pool = {
        "plugin.config.read": settings.get,
        "model.config_for": lambda query: {"模型名称": query.split(":")[-1]},
        "model.config": lambda: {"模型名称": "session-model"},
    }
    profile = Agent.from_dict({"name": "review", "model_tier": "high"})
    manager._agent_manager.get_agent = lambda name: profile
    backend = SimpleNamespace(agent_manager=manager._agent_manager, tool_resources=manager._tool_resources)
    managed = runtime.create_manager(backend, caps=pool)
    managed.thread_store = store
    seen = []
    worker = runtime.SubAgentExecutor
    monkeypatch.setattr(worker, "start", worker.run)
    def respond(self, *args):
        seen.append(self.llm_config["模型名称"])
        return "answer", [], ""
    monkeypatch.setattr(worker, "_make_api_call", respond)
    ctx = {"sub_agent_manager": managed, "session_id": "session"}
    launch = tools.dispatch_task(ctx, "review", "task", model_tier=tier)
    assert launch.success and seen[-1] == tier
    settings["tiered_models"] = False
    follow = tools._subagent_thread_impl(ctx, thread_id=launch.content["thread_id"], action="send", message="continue")
    assert follow.success and seen[-1] == tier
    assert tools.dispatch_task(ctx, "review", "task", model_tier=tier).success and seen[-1] == "shared"
    settings["tiered_models"] = True
    settings["model_high"] = "Pro:complex"
    assert tools.dispatch_task(ctx, "review", "task").success and seen[-1] == "complex"
    settings["model_high"] = ""
    assert tools.dispatch_task(ctx, "review", "task").success and seen[-1] == "shared"
    settings["subagent_model"] = ""
    assert tools.dispatch_task(ctx, "review", "task").success and seen[-1] == "session-model"
    assert not tools.dispatch_task(ctx, "review", "task", model_tier="unknown").success


def test_preset_discovery_searches_full_catalog_before_paging(manager):
    from plugins.session_backend.core.conversation.agent import Agent

    agents = [
        Agent.from_dict({"name": f"role-{i:03}", "description": "常规分析" * 80, "mode": "subagent"})
        for i in range(40)
    ]
    agents[20] = Agent.from_dict({
        "name": "role-020", "display_name": "故障审阅员", "description": "常规分析" * 80 + "罕见关键词"
    })
    manager._agent_manager.list_subagents = lambda: list(reversed(agents))
    ctx = {"sub_agent_manager": manager}
    first = tools.dispatch_task(ctx, agent="?").content
    assert first["total"] == 40 and first["next_offset"] == len(first["items"])
    ids = [p["id"] for p in first["items"]]
    page = first
    while page["next_offset"] is not None:
        page = tools._list_impl(ctx, offset=page["next_offset"]).content
        ids.extend(p["id"] for p in page["items"])
    assert ids == [a.name for a in agents]
    for query in ("  故障审阅员  ", "罕见关键词", "ROLE-020"):
        result = tools._list_impl(ctx, query=query).content
        assert result["total"] == 1 and result["next_offset"] is None
        assert result["items"][0]["id"] == "role-020"
        assert result["items"][0]["display_name"] == "故障审阅员"
    assert tools._list_impl(ctx, query="没有此预设").content["total"] == 0
    assert not tools._list_impl(ctx, offset=-1).success
    assert len(tools._list_impl(ctx, limit=10).content["items"]) == 10
    capped = tools._list_impl(ctx, limit=999).content
    assert len(capped["items"]) == 20 and capped["next_offset"] == 20
    assert not tools._list_impl(ctx, limit=0).success
    assert not tools._list_impl(ctx, limit="6").success

    from importlib import import_module
    from plugins.context_pipeline.core.context.pipeline import ContextPipeline
    from plugins.context_pipeline.registries.context_policy_registry import ContextPolicyRegistry

    tiers = ContextPolicyRegistry()
    for name in ("tool_normalize", "tool_offload", "tool_shape", "codex_tool_output"):
        import_module(f"plugins.system-context.context_tiers.{name}").register({"context.tier.register": tiers.register})
    pipeline = ContextPipeline(tiers)

    def project(payload):
        msg = {"role": "tool", "name": "subagent_list", "tool_call_id": "list",
               "content": json.dumps(payload, ensure_ascii=False)}
        # 窗口较小时整份目录会被裁剪，检索必须在裁剪前完成。
        config = {"context_limit": 8192}
        ingested = pipeline.ingest_tool_results([msg], config)
        return pipeline.project_for_send(ingested, config).messages[0]["content"]

    assert "role-020" not in project(manager.list_profiles())
    found = tools._list_impl(ctx, query="故障审阅员").content
    assert json.loads(project(found)) == found


def test_dispatch_name_snapshot_and_legacy_history(manager, monkeypatch):
    preset = manager._agent_manager.get_agent("sa-42")
    preset.display_name = "代码审阅员"
    monkeypatch.setattr(runtime.SubAgentExecutor, "start", lambda self: None)
    assert manager.execute_task("run", "sa-42", "审查代码", session_id="session")
    executor = manager._running_tasks["run"]
    assert executor.agent_name == "sa-42"
    assert executor.get_summary()["display_name"] == "代码审阅员"
    preset.display_name = "新名字"
    manager.mark_task_finished("run", "done")
    assert manager.get_task_logs("run")["summary"]["display_name"] == "代码审阅员"
    assert manager.latest_task_for_session("session")["summary"]["display_name"] == "代码审阅员"
    manager._task_store.save("old", "sa-42", "旧任务", session_id="old-session")
    assert manager.get_task_logs("old")["summary"]["display_name"] == "新名字"
    assert manager.latest_task_for_session("old-session")["summary"]["display_name"] == "新名字"
    manager._agent_manager.get_agent = lambda name: None
    assert manager.get_task_logs("old")["summary"]["display_name"] == "sa-42"


def test_checkpoint_only_appends_changed_interval_and_cursor(store):
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    start(store)
    conn = DatabaseManager()._conn
    original = [{"role": "user", "content": "x" * 50000}]
    store.checkpoint("first", original)
    before = conn.total_changes
    store.checkpoint("first", deepcopy(original))
    store.status("first", "running")
    assert conn.total_changes == before
    answer = {"role": "assistant", "content": "ok"}
    store.checkpoint("first", original + [answer])
    rows = store.execute(f"SELECT * FROM {store.checkpoints} ORDER BY revision")
    assert len(rows) == 2
    assert rows[1]["position"] == 1 and rows[1]["removed"] == 0
    assert json.loads(rows[1]["payload"]) == [answer]
    assert store.execute(f"SELECT checkpoint FROM {store.turns}")[0]["checkpoint"] == "[]"
    assert store.enqueue("first", "input")
    pending, cursor = store.pending("first")
    assert not store.finish_if_drained("first")
    edits = [{"role": "user", "content": "new"}, answer]
    store.checkpoint("first", edits)
    store.checkpoint("first", edits + pending, cursor=cursor)
    fresh = AgentThreadStore(store.db, store.owner)
    assert fresh.messages("first") == edits + pending
    assert fresh.lookup("session", "first")["initial_size"] == 1
    assert fresh.pending("first") == ([], 0)
    assert fresh.finish_if_drained("first")


def test_legacy_checkpoint_and_retry_after_failed_insert(store, monkeypatch):
    start(store)
    old = [{"role": "user", "content": "旧问题"}]
    store.execute(f"UPDATE {store.turns} SET checkpoint=?,initial_size=1", (json.dumps(old),))
    assert store.messages("first") == old
    newer = old + [{"role": "assistant", "content": "答复"}]
    store.enqueue("first", "pending")
    pending, cursor = store.pending("first")
    execute = store.execute

    def fail(sql, params=()):
        if sql.startswith(f"INSERT INTO {store.checkpoints}"):
            raise RuntimeError("disk full")
        return execute(sql, params)

    with monkeypatch.context() as patch:
        patch.setattr(store, "execute", fail)
        with pytest.raises(RuntimeError, match="disk full"):
            store.checkpoint("first", newer + pending, cursor)
    assert store.messages("first") == old
    assert store.pending("first") == (pending, cursor)
    store.checkpoint("first", newer + pending, cursor)
    store.checkpoint("first", newer)
    assert store.messages("first") == newer
    assert store.pending("first") == ([], 0)
    assert json.loads(store.execute(f"SELECT checkpoint FROM {store.turns}")[0]["checkpoint"]) == old


def test_stream_chunks_commit_before_the_deferred_write_window(store, tmp_path, monkeypatch):
    import sqlite3

    from plugins.storage_backend.utils.db_manager import DatabaseManager

    monkeypatch.setattr(DatabaseManager, "COMMIT_DELAY_SECONDS", 30)
    start(store)
    store.append_part("first", "attempt", "content", "already durable")
    assert not DatabaseManager()._pending_commit
    conn = sqlite3.connect(tmp_path / "threads.sqlite")
    try:
        assert conn.execute(f"SELECT piece FROM {store.parts}").fetchone()[0] == "already durable"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2
    finally:
        conn.close()


def test_stream_recovery_after_disconnect_keeps_retries_separate(store, manager, tmp_path):
    import sqlite3

    start(store)
    prompt = [{"role": "user", "content": "question"}]
    store.checkpoint("first", prompt)
    executor = runtime.SubAgentExecutor(
        task_id="first", agent_name="explore", task_description="test",
        llm_config={}, agent_manager=None, tool_resources=None,
    )
    executor.thread_store = store

    def interrupted(text):
        yield SimpleNamespace(type="reasoning_delta", text="thinking")
        yield SimpleNamespace(type="content_delta", text=text)
        yield SimpleNamespace(type="content_delta", text=text)
        raise RuntimeError("network")

    for text in ("old", "新"):
        with pytest.raises(RuntimeError, match="network"):
            executor._aggregate_events(interrupted(text))
    # 另一连接在没有 flush 或关闭的情况下必须已能看见每个片段。
    conn = sqlite3.connect(tmp_path / "threads.sqlite")
    try:
        assert conn.execute(f"SELECT count(*) FROM {store.parts}").fetchone()[0] == 6
    finally:
        conn.close()
    fresh = AgentThreadStore(store.db, store.owner)
    assert fresh.messages("first") == prompt
    assert fresh.partial_reply("first") == {
        "role": "assistant", "_partial": True, "content": "新新", "reasoning_content": "thinking",
    }
    history = tools._subagent_thread_impl(
        {"session_id": "session", "sub_agent_manager": manager},
        thread_id="first",
        action="history",
    )
    assert history.success
    assert history.content["partial_reply"]["content"] == "新新"
    assert manager._task_store.save(
        "first", "explore", "question", status="running", session_id="session", event_logs=True
    )
    assert fresh.finish("first", "error", "network")
    recovered_logs = manager.get_task_logs("first")["logs"]
    assert recovered_logs[-2]["content"] == "thinking"
    assert recovered_logs[-1]["content"] == "新新"
    assert recovered_logs[-1]["_partial"] is True
    fresh.checkpoint("first", prompt + [{"role": "assistant", "content": "完成"}])
    assert fresh.partial_reply("first") is None


def test_task_snapshot_dedup_and_event_log_projection(store, manager):
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    start(store)
    task = manager._task_store
    logs = [{"type": "progress", "content": "step"}]
    store.event("first", "progress", logs[0])
    args = ("first", "explore", "question")
    assert manager._save_task_to_store(*args, logs=logs, summary={"x": 1, "y": 2}, session_id="session")
    row = store.execute(f"SELECT logs,updated_at FROM {task._table}")[0]
    assert row["logs"] is None
    conn = DatabaseManager()._conn
    before = conn.total_changes
    assert manager._save_task_to_store(*args, logs=logs, summary={"y": 2, "x": 1}, session_id="session")
    assert task.update_status("first", "running", summary={"x": 1, "y": 2})
    assert conn.total_changes == before
    assert task.get("first")["updated_at"] == row["updated_at"]
    assert task.get("first")["logs"] == logs
    store.enqueue("first", "追问")
    store.event("first", "tool_call", {"type": "tool_call", "content": "read"})
    projected = task.latest_for_session("session")["logs"]
    assert [entry["type"] for entry in projected] == ["progress", "tool_call"]
    assert task.update_status("first", "finished", result="done", event_logs=True)
    assert task.get("first")["result"] == "done"
    assert task.get("first")["logs"] == projected


def test_live_process_blocks_second_sqlite_connection_until_exit(tmp_path, store):
    """两个真实 PID 共享 SQLite，进程退出后未确认的租约可以立即接管。"""
    import subprocess
    import sys

    child = """
import importlib.util
import os
import psutil
import sys
from plugins.session_storage.capabilities.db_guard import PluginDBProxy
from plugins.storage_backend.utils.db_manager import DatabaseManager

spec = importlib.util.spec_from_file_location('thread_store', sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
db = DatabaseManager()
db.connect(sys.argv[2])
store = mod.AgentThreadStore(PluginDBProxy("system-subagent"), f"{os.getpid()}@{psutil.Process().create_time():.3f}")
store.start("remote", "remote", "session", "session", "", "explore", "检查", "", "model")
report = store.publish("remote", "report", "进展")
assert store.claim(report)
assert store.finish("remote", "finished", "结果")
store.start("working", "working", "other", "other", "", "explore", "仍在执行", "", "model")
print("REPORT " + report, flush=True)
sys.stdin.readline()
assert store.find_turn("other", "working")["status"] == "running"
assert len(store.deliveries("session")) == 2
db.close()
"""
    store.ensure()
    with subprocess.Popen(
        [sys.executable, "-c", child, str(PLUGIN / "services/thread_store.py"), str(tmp_path / "threads.sqlite")],
        cwd=PLUGIN.parents[1],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as proc:
        try:
            report = next(line.strip().split()[1] for line in proc.stdout if line.startswith("REPORT "))
            store.recover_retired_service(runtime.SubAgentTaskStore(store.db))
            assert store.find_turn("other", "working")["status"] == "running"
            assert not store.pending_session_ids()
            assert not store.deliveries("session")
            assert not store.claim(report)
            assert not store.claim("final-remote")
            store.acknowledge(report)
            store.acknowledge("final-remote")
        finally:
            proc.communicate("\n", timeout=10)
        assert proc.returncode == 0
    assert [row["event_id"] for row in store.deliveries("session")] == [report, "final-remote"]
    assert store.claim(report)
    store.acknowledge(report)
    assert store.claim("final-remote")


def test_busy_prewrite_is_not_a_receipt_and_idle_polled_again(store, manager):
    start(store)
    key = store.publish("first", "report", "进展")
    message = {
        "role": "user", "_delivery_id": key, "_hook_injected": True, "_hook_event": "SubAgentMessage",
        "_subagent_mail": {"event_id": key, "kind": "report", "body": "进展", "pending": True},
    }
    assert store.claim(key)
    store.extend_lease(key)
    manager._current_session = lambda: SimpleNamespace(session_id="session", messages=[message])
    manager._session_storage = lambda: {"session": {"messages": [deepcopy(message)]}}
    manager._engine_busy_getter = lambda sid: True
    sent = []
    manager.set_session_send(lambda text, **kw: sent.append(kw["event_id"]) or True)
    manager.deliver_parent_events()
    assert store.deliveries("session") and sent == []
    manager._engine_busy_getter = lambda sid: False
    deferred = {key}
    manager._parent_session = SimpleNamespace(
        owns=lambda sid: True, get_current_session=lambda sid: manager._current_session(),
        deferred_mail=lambda sid: deferred,
    )
    manager.deliver_parent_events()
    assert store.deliveries("session") and sent == []
    deferred.clear()
    manager.deliver_parent_events()
    assert sent == [key]
    message["_subagent_mail"].pop("pending")
    manager.deliver_parent_events()
    assert sent == [key] and not store.deliveries("session")


def test_turn_headers_ordered_within_session_even_without_logs(store):
    start(store)
    assert store.finish_if_drained("first", "ok")
    store.start("another", "first", "session", "session", "first", "explore", "follow", "", "model")
    assert store.turn_headers("other", "first") == []
    assert store.turn_headers("session", "foreign") == []
    assert [(r["turn_id"], r["prompt"], r["status"]) for r in store.turn_headers("session", "first")] == [
        ("first", "question", "finished"), ("another", "follow", "running"),
    ]


def test_parent_shutdown_archives_before_executor_leaves_request(store, manager, monkeypatch):
    entered, release = Event(), Event()

    def respond(self, messages, *args):
        entered.set()
        assert release.wait(5)
        return "迟到的结果", [], ""

    monkeypatch.setattr(runtime.SubAgentExecutor, "_make_api_call", respond)
    ref = {}
    assert manager.execute_task("active", "explore", "等待关闭", session_id="session", executor_ref=ref)
    worker = ref["executor"]
    try:
        assert entered.wait(5)
        manager.cancel_all("父会话连接已关闭")
        assert store.lookup("session", "active")["status"] == "cancelled"
        assert manager._task_store.get("active")["status"] == "cancelled"
        assert not manager.get_running_tasks()
        # 旧任务退出时数据库能力可能已经被撤销，终态不能依赖工作线程退出后回写。
        assert worker._log_store_callback is None
        assert worker.thread_store is None
        manager.cancel_all("重复关闭")
    finally:
        release.set()
        worker.wait(5000)
    assert not worker.isRunning()
    assert [(e["kind"], e["terminal"]) for e in store.deliveries("session")] == [("final", "cancelled")]
    assert manager._task_store.get("active")["status"] == "cancelled"


def test_reenable_reconciles_revoked_service_without_cancelling_other_processes(store, manager, monkeypatch):
    peer = AgentThreadStore(store.db, f"{os.getpid()}@0")
    peer.ensure()
    store.ensure()
    peer.start("peer", "peer", "other", "other", "", "remote", "", "", "model")
    entered, release = Event(), Event()

    def respond(self, messages, *args):
        entered.set()
        assert release.wait(5)
        return "迟到的结果", [], ""

    monkeypatch.setattr(runtime.SubAgentExecutor, "_make_api_call", respond)
    ref = {}
    assert manager.execute_task("old", "explore", "等待", session_id="session", executor_ref=ref)
    worker = ref["executor"]
    try:
        assert entered.wait(5)
        # 旧服务卸载时已经失去 storage.db。不能靠卸载回调写入，也不能等 PID 消失。
        with monkeypatch.context() as revoked:
            revoked.setattr(store, "finish", lambda *a: pytest.fail("试图使用已撤销的数据库能力"))
            manager.cancel_all("服务已停用", persist=False)
        assert not manager.get_running_tasks()
        assert worker._log_store_callback is None and worker.thread_store is None
        new_store = AgentThreadStore(store.db, store.owner)
        new_store.recover_retired_service(manager._task_store)
        new_store.recover_retired_service(manager._task_store)
        assert new_store.find_turn("session", "old")["status"] == "cancelled"
        assert manager._task_store.get("old")["status"] == "cancelled"
        assert peer.find_turn("other", "peer")["status"] == "running"
        assert [e["terminal"] for e in new_store.deliveries("session")] == ["cancelled"]
        new_store.start("next", "old", "session", "session", "old", "explore", "继续", "", "model")
        other_window = AgentThreadStore(store.db, store.owner)
        assert other_window.find_turn("session", "next")["status"] == "running"
    finally:
        release.set()
        worker.wait(5000)
    assert not worker.isRunning()
    assert manager._task_store.get("old")["status"] == "cancelled"


def test_unwritten_live_receipt_retries_storage_only_when_idle(store, manager):
    start(store)
    key = store.publish("first", "report", "进展")
    message = {
        "role": "user", "_delivery_id": key, "_hook_injected": True, "_hook_event": "SubAgentMessage",
        "_subagent_mail": {"event_id": key, "kind": "report", "body": "进展"},
    }
    assert store.claim(key)
    current = SimpleNamespace(session_id="session", messages=[message])
    disk = {"session": {"messages": []}}
    attempts = []

    def persist(sid, event_id):
        attempts.append((sid, event_id))
        if len(attempts) == 1:
            return False
        disk[sid]["messages"] = deepcopy(current.messages)
        return True

    manager._current_session = lambda: current
    manager._session_storage = lambda: disk
    manager._parent_session = SimpleNamespace(
        owns=lambda sid: True, get_current_session=lambda sid: current, persist_mail_receipt=persist,
    )
    manager.set_session_send(lambda *args, **kwargs: pytest.fail("已读来信不能再次触发模型"))
    manager._engine_busy_getter = lambda sid: True
    manager.deliver_parent_events()
    assert store.deliveries("session") and not attempts
    manager._engine_busy_getter = lambda sid: False
    manager.deliver_parent_events()
    assert store.deliveries("session") and attempts == [("session", key)]
    manager.deliver_parent_events()
    assert attempts == [("session", key)] * 2
    manager.deliver_parent_events()
    assert not store.deliveries("session") and len(attempts) == 2


def test_runtime_manifest_only_offers_callable_methods_and_real_signals():
    manager = runtime.SubAgentManager(None, None, dict)
    exports = json.loads((PLUGIN / ".drifox-plugin/plugin.json").read_text())["service_placement"]["exports"]
    spec = exports["service.system-subagent:runtime"]
    assert [name for name in spec["methods"] if not callable(getattr(manager, name, None))] == []
    for name in spec["signals"]:
        assert callable(getattr(manager, name).connect)


def test_active_turn_lookup_is_newest_first_and_does_not_read_executors():
    manager = runtime.SubAgentManager(None, None, dict)
    manager._running_tasks.update(dict.fromkeys(["one", "other", "two"], object()))
    manager._task_thread_ids.update({"one": "thread", "two": "thread"})
    assert manager.list_active_tasks() == [
        {"task_id": "two", "thread_id": "thread"},
        {"task_id": "other", "thread_id": "other"},
        {"task_id": "one", "thread_id": "thread"},
    ]
    assert manager.get_running_tasks() == ["one", "other", "two"]


def test_burst_lease_snapshot_cannot_steal_another_process_claim(store):
    start(store)
    keys = [store.publish("first", "report", str(i)) for i in range(3)]
    before = store.deliveries("session")
    rival = AgentThreadStore(store.db, "rival")
    assert rival.claim(keys[1])
    assert store.update_deliveries(before) == {keys[0], keys[2]}
    assert not store.update_deliveries(before, acknowledge=set(keys))
    store.settle_delivery_leases(keys, accepted=False)
    assert [r["lease_owner"] for r in store.deliveries("session")] == ["", "rival", ""]


def test_burst_claim_and_acknowledgement_are_batched(store, manager):
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    start(store)
    keys = [store.publish("first", "report", str(i)) for i in range(10)]
    current = SimpleNamespace(session_id="session", messages=[])
    disk = {"session": {"messages": []}}
    manager._current_session = lambda: current
    manager._session_storage = lambda: disk
    sent = []
    manager.set_session_send(lambda text, **kw: sent.append(kw) or len(sent) > 1)
    manager.deliver_parent_events()
    assert all(not row["lease_owner"] for row in store.deliveries("session"))
    sql = []
    conn = DatabaseManager()._conn
    conn.set_trace_callback(sql.append)
    try:
        manager.deliver_parent_events()
        assert len(sent) == 2
        assert [sent[-1]["event_id"], *(item["event_id"] for item in sent[-1]["subagent_batch"])] == keys
        assert store.deliveries("session")
        disk["session"]["messages"] = [
            {"role": "user", "_delivery_id": key, "_hook_injected": True} for key in keys
        ]
        manager.deliver_parent_events()
        assert not store.deliveries("session")
        assert sql.count("COMMIT") == 3  # 领取、延长租约、读回确认各一次
    finally:
        conn.set_trace_callback(None)


def test_mail_batches_preserve_order_across_size_limits_and_mixed_kinds(store, manager):
    start(store)
    keys = [store.publish("first", "report", str(i)) for i in range(17)]
    large = "长" * 65537
    keys.append(store.publish("first", "report", large))
    keys.append(store.publish("first", "question", "需要复核吗"))
    assert store.finish("first", "finished", "结束")
    keys.append("final-first")
    batches = []
    saved = []

    def send(text, **kwargs):
        items = [dict(text=text, event_id=kwargs["event_id"]), *kwargs.get("subagent_batch", ())]
        batches.append(items)
        saved.extend({"role": "user", "_delivery_id": item["event_id"], "_hook_injected": True} for item in items)
        return True

    manager._current_session = lambda: SimpleNamespace(session_id="session", messages=saved)
    manager._session_storage = lambda: {"session": {"messages": saved}}
    manager.set_session_send(send)
    for _ in range(5):
        manager.deliver_parent_events()
    assert [len(batch) for batch in batches] == [16, 1, 1, 2]
    assert batches[2][0]["text"].endswith(large)
    assert [item["event_id"] for batch in batches for item in batch] == keys
    assert not store.deliveries("session")
