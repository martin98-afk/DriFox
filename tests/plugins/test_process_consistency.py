"""隔离的桌面与真实 Worker。仅用文件屏障驱动测试，不替换会话服务或 IPC。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import traceback
from types import SimpleNamespace

import pytest


def _worker():
    import main
    from drifox_zero import configure

    configure(Path.cwd(), mode="cli")
    from plugins.foundation.infra import dispatch

    root = Path(os.environ["DRIFOX_DATA_DIR"])
    turns = {}
    writes = []

    def audit(event, args):
        if event == "os.rename":
            path = args[1]
        elif event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR):
            path = args[0]
        else:
            return
        if isinstance(path, str) and Path(path).name in {"app.config", "app_state.json"}:
            writes.append(event)

    sys.addaudithook(audit)

    def step():
        from plugins.foundation.utils import app_state
        from plugins.session_backend.capabilities.tool_core import _session_handoff
        from plugins.session_backend.core.conversation.service import ev
        from plugins.session_backend.dependencies import base_settings
        from plugins.session_backend.services import clients
        from plugins.tool_backend.execution.execution_context import activate_tool_context, reset_tool_context

        backend = clients.by_scope("A").backend
        svc = backend.bind_service()
        sid = backend.get_current_session().session_id
        settings = base_settings()
        if not turns:
            from drifox_zero.capabilities.registry import CapabilityRegistry

            # 重新发现插件时，执行端不加载桌面入口，仍需保留经核对的远端消费权限。
            CapabilityRegistry.get_instance().invalidate_declared()
            for outcome in ("failed", "cancelled", "completed"):
                rid = svc.send(sid, "probe")
                host = SimpleNamespace(_backend=backend)
                token = activate_tool_context(dict(session_id=sid, tool_resources=host))
                try:
                    submit = _session_handoff(host)
                    args = dict(source_session_id=sid, title="交接", content=outcome, text="继续")
                    turns[outcome] = (rid, submit(**args), submit(**args))
                finally:
                    reset_tool_context(token)
                svc.publish(sid, ev.RUN_FINISHED, dict(request_id="late", ok=True))
                svc.publish(sid, ev.RUN_STOPPED, dict(request_id="queued", dropped=True))
                if outcome == "completed":
                    break
                if outcome == "failed":
                    svc.publish(sid, ev.RUN_FINISHED, dict(request_id=rid, ok=False))
                else:
                    svc.stop(sid)
            svc.publish(sid, ev.QUESTION_REQUESTED, dict(call_id="ask", question="本地测试", request_id=rid))
            return dict(
                pid=os.getpid(),
                turns=turns,
                compact=settings.ui_compact_tool_area.value,
                agent=settings.llm_primary_agent.value,
            )
        rid = turns["completed"][0]
        for _ in range(2):
            svc.publish(sid, ev.RUN_FINISHED, dict(request_id=rid, ok=True))
        # 让主进程先保存同一项，暂停 Worker 事件循环，模拟通知仍在传输途中。
        import time

        settings.ui_music_volume.value = 25
        (root / "edited").touch()
        deadline = time.monotonic() + 10
        while not (root / "resume").exists():
            assert time.monotonic() < deadline
            time.sleep(0.01)
        settings.tool_off_behavior.value = "ask"
        settings.save()
        app_state.set("worker", 2)

        # 只从执行端看到的桌面清单中撤回一项，验证现有连接立即收窄授权。
        from unittest.mock import patch

        from drifox_zero import distribution
        from drifox_zero.capabilities.registry import CapabilityRegistry

        read = distribution.read_system

        def narrowed(directory):
            manifest = read(directory)
            if directory.name == "qt_frontend":
                manifest["capabilities"].remove("service.tool_service:teams")
            return manifest

        with patch.object(distribution, "read_system", narrowed):
            CapabilityRegistry.get_instance().invalidate_declared("qt_frontend")
        return dict(
            theme=app_state.get("theme_mode_pref"),
            compact=settings.ui_compact_tool_area.value,
            volume=settings.ui_music_volume.value,
            style=settings.ui_theme_style.value,
            writes=writes,
        )

    def poll(index=1):
        if not (root / f"go{index}").exists():
            dispatch.call_later(10, lambda: poll(index))
            return
        try:
            result = step()
        except Exception:
            result = dict(error=traceback.format_exc())
        (root / f"result{index}").write_bytes(json.dumps(result).encode())
        (root / f"done{index}").touch()
        if index == 1:
            poll(2)

    dispatch.call_later(10, poll)
    main.main()


def _desktop():
    from drifox_zero import configure

    configure(Path.cwd(), mode="desktop")
    from drifox_zero.process_pool import start_process
    from plugins.foundation.utils import app_state, config
    from plugins.qt_frontend.dependencies import backend_connect, base_settings, dispatch, event_bus, window_actions
    from plugins.tool_backend.execution.tool_permission_controller import ToolPermissionController

    root = Path(os.environ["DRIFOX_DATA_DIR"])
    settings = base_settings()
    settings.secret_mode.value = config.MODE_NONE
    settings.ui_compact_tool_area.value = True
    settings.tool_off_behavior.value = "deny"
    settings.ui_music_volume.value = 60
    settings.save()
    hub = start_process(entry=__file__, flag="--backend-worker", post=dispatch.post)

    def step(index):
        (root / f"go{index}").touch()
        if index == 2:
            assert dispatch.wait_for((root / "edited").exists, 12000)
            settings.set(settings.ui_music_volume, 80, save=True)
            (root / "resume").touch()
        assert dispatch.wait_for((root / f"done{index}").exists, 15000)
        data = json.loads((root / f"result{index}").read_bytes())
        assert "error" not in data, data
        return data

    try:
        desktop = backend_connect()
        keys = [desktop.command("", "attach", scope_id=scope) for scope in ("A", "B")]
        key = keys[0]
        desktop.command(key, "initialize", workdir=str(Path.home()))
        desktop.command(keys[1], "initialize", workdir=str(Path.home()))
        session = desktop.command(key, "create_session", trigger_hook=False)
        desktop.command(key, "select", session.session_id, session)
        events = []
        event_bus().subscribe("session:turn_ended", lambda event: events.append(event))
        settings.set(settings.ui_compact_tool_area, False, save=True)
        app_state.set("theme_mode_pref", "light")
        controller = ToolPermissionController()
        desktop.command(key, "permissions", controller.snapshot())
        controller.close()
        settings.ui_theme_style.options.append("plugin-theme")
        settings.set(settings.ui_theme_style, "plugin-theme", save=True)
        settings.llm_primary_agent.value = "probe-agent"
        from plugins.qt_frontend.dependencies import teams

        assert not teams().is_team_member(session.session_id)
        replies = []
        desktop.command(key, "team_activity_v1", lambda *result: replies.append(result), session.session_id, "", "thinking")
        assert dispatch.wait_for(lambda: bool(replies), 5000)
        assert replies == [({"version": 1, "session_id": session.session_id, "applied": False}, None)]
        sid = session.session_id
        for operation, args in (("query_team_inbox", (sid,)), ("team_retry_v1", (sid, ""))):
            replies.clear()
            desktop.command(key, operation, lambda *result: replies.append(result), *args)
            assert dispatch.wait_for(lambda: bool(replies), 5000)
            receipt, error = replies[0]
            assert error is None and receipt["session_id"] == sid and receipt["version"] == 1
            if operation == "query_team_inbox":
                assert not receipt["blocked"] and receipt["pending"] == receipt["running"] == 0
            else:
                assert receipt["action"] == "continue"
        assert teams().join_team(sid, "leader", run_id="process-test") is not False
        for owner, run, applied in ((keys[1], "process-test", None), (key, "stale", False), (key, "process-test", True)):
            replies.clear()
            desktop.command(owner, "team_activity_v1", lambda *result: replies.append(result), sid, run, "thinking")
            assert dispatch.wait_for(lambda: bool(replies), 5000)
            receipt, error = replies[0]
            if applied is None:
                assert receipt is None and error is not None
            else:
                assert error is None and receipt["applied"] is applied
            assert teams().get_member_runtime_status(sid) == ("busy" if applied else "idle")
        teams().leave_team(sid)
        first = step(1)
        request = desktop.state(key, "pending_interaction", session_id=sid)
        assert request["request_id"] == first["turns"]["completed"][0] and request["call_id"] == "ask"
        assert not desktop.state(keys[1], "pending_interaction", session_id=sid)
        target = dict(session_id=sid, call_id="ask", request_id=request["request_id"], text="测试")
        for token, decision, rid in (
            (keys[1], "answer", request["request_id"]), (key, "answer", "old"), (key, "allow", request["request_id"])
        ):
            result = desktop.command(token, "respond_interaction", decision=decision, **dict(target, request_id=rid))
            assert result == {"accepted": False}
        assert desktop.state(key, "pending_interaction", session_id=sid) == request
        assert not teams().get_running_tasks(session.session_id)
        assert first["pid"] == hub.process.pid != os.getpid()
        dispatch.wait_for(lambda: len(events) >= 2, 500)
        pending = window_actions.pending("A")
        compact = json.loads(settings.file.read_bytes())["UI"]["CompactToolArea"]
        second = step(2)
        with pytest.raises(PermissionError):
            teams().get_running_tasks(session.session_id)
        assert desktop.state(key, "get_current_session") is session
        dispatch.wait_for(lambda: len(events) >= 3 and bool(window_actions.pending("A")), 1000)
        delivered = []
        window_actions.dispatch("A", sid, {"handoff": delivered.append}, busy=lambda: False, running=lambda _: False)
        received = []
        if delivered:
            target = desktop.command(key, "create_detached_session")
            desktop.command(
                key,
                "trigger_session_start_hook",
                target,
                handoff=dict(source_session_id=session.session_id, content=delivered[0]["content"]),
            )
            received = [m["_handoff_content"] for m in target.messages if m.get("_handoff_received")]
            assert desktop.state(key, "get_current_session") is session
        for token in keys:
            desktop.command(token, "detach")
        return dict(
            first=first,
            second=second,
            pending=pending,
            events=events,
            delivered=delivered,
            received=received,
            remaining=window_actions.pending("A") or window_actions.pending("B"),
            sid=session.session_id,
            compact=compact,
            saved=json.loads(settings.file.read_bytes())["UI"]["CompactToolArea"],
            behavior=settings.tool_off_behavior.value,
            worker=app_state.get("worker"),
            volume=settings.ui_music_volume.value,
            theme=json.loads(app_state._state_file().read_bytes()).get("theme_mode_pref"),
        )
    finally:
        hub.close()


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    home = tmp_path_factory.mktemp("desktop")
    root = Path(__file__).resolve().parents[2]
    env = dict(
        os.environ,
        HOME=str(home),
        USERPROFILE=str(home),
        DRIFOX_DATA_DIR=str(home / "data"),
        QT_QPA_PLATFORM="offscreen",
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_SERVO_SWEEP="0",
        PYTHONPATH=os.pathsep.join(map(str, (root, root / "drifox-zero"))),
    )
    proc = subprocess.run([sys.executable, __file__], env=env, cwd=root, capture_output=True, timeout=70, text=True)
    assert proc.returncode == 0, proc.stderr[-2500:]
    return json.loads(proc.stdout.splitlines()[-1])


def test_only_successful_handoff_crosses_process_boundary(result):
    assert not result["pending"]
    assert not result["remaining"]
    assert all(accepted and not duplicate for _, accepted, duplicate in result["first"]["turns"].values())
    assert result["delivered"] == [
        dict(expected_session_id=result["sid"], title="交接", content="completed", text="继续")
    ]


def test_background_target_receives_handoff_body(result):
    assert result["received"] == ["completed"]


def test_desktop_owns_writes_and_conflicting_updates(result):
    assert result["second"]["writes"] == []
    assert result["second"]["volume"] == result["volume"] == 80
    assert result["first"]["agent"] == "probe-agent"
    assert result["second"]["style"] == "plugin-theme"


def test_terminal_notifications_are_unique_across_windows(result):
    assert [(e["turn_id"], e["reason"]) for e in result["events"]] == [
        (turn[0], reason) for reason, turn in result["first"]["turns"].items()
    ]


def test_worker_permissions_preserve_desktop_preferences(result):
    assert result["first"]["compact"] is result["compact"] is result["saved"] is result["second"]["compact"] is False
    assert result["behavior"] == "ask"


def test_state_changes_are_visible_to_both_processes(result):
    assert result["theme"] == result["second"]["theme"] == "light"
    assert result["worker"] == 2


def test_independent_processes_merge_unrelated_changes(tmp_path):
    """CLI 与桌面没有共同 IPC 时，旧快照也不能覆盖另一进程的修改。"""
    root = Path(__file__).resolve().parents[2]
    env = dict(
        os.environ,
        HOME=str(tmp_path),
        USERPROFILE=str(tmp_path),
        DRIFOX_DATA_DIR=str(tmp_path / "data"),
        QT_QPA_PLATFORM="offscreen",
        PYTHONPATH=os.pathsep.join(map(str, (root, root / "drifox-zero"))),
    )
    setup = """
from pathlib import Path
from drifox_zero import configure
configure(Path.cwd(), mode="cli")
from plugins.foundation.utils import app_state, config
settings = config.Settings.get_instance()
"""
    subprocess.run(
        [
            sys.executable,
            "-c",
            setup
            + """
settings.secret_mode.value = config.MODE_NONE
settings.ui_compact_tool_area.value = True
settings.tool_off_behavior.value = "deny"
settings.save()
""",
        ],
        check=True,
        env=env,
        cwd=root,
        timeout=15,
    )
    code = (
        setup
        + """
import sys, time
home = Path.home()
side = sys.argv[1]
app_state.set(side, "pending", save=False)
(home / side).touch()
end = time.monotonic() + 8
while not ((home / "a").exists() and (home / "b").exists()):
    assert time.monotonic() < end
    time.sleep(0.01)
if side == "a":
    settings.ui_compact_tool_area.value = False
else:
    settings.tool_off_behavior.value = "ask"
settings.save()
for i in range(10):
    app_state.set(side + str(i), i)
settings.save()
"""
    )
    processes = [subprocess.Popen([sys.executable, "-c", code, name], cwd=root, env=env) for name in ("a", "b")]
    try:
        for proc in processes:
            assert proc.wait(timeout=20) == 0
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    data = json.loads((tmp_path / "data/app.config").read_bytes())
    assert data["UI"]["CompactToolArea"] is False
    assert data["Tools"]["OffBehavior"] == "ask"
    state = json.loads((tmp_path / "data/cache/app_state.json").read_bytes())
    for name in ("a", "b"):
        assert state[name] == "pending"
        assert all(state[name + str(i)] == i for i in range(10))


def test_callbacks_use_live_backend_sessions(monkeypatch):
    from plugins.session_backend.capabilities.ui_core import _session_invalidate
    from plugins.session_backend.core.conversation.backend import ChatBackend

    monkeypatch.setattr(ChatBackend, "_active_instances", set())
    backend = ChatBackend()
    assert backend._build_chat_cards_context() == ""
    backend._get_chat_cards = lambda: ["one", "two"]
    assert backend._build_chat_cards_context().endswith("one\ntwo")
    foreground, background = [
        SimpleNamespace(session_id=sid, system_prompt="old", _system_prompt_agent="agent") for sid in ("a", "b")
    ]
    backend._session_manager = SimpleNamespace(get_all_sessions=lambda: [foreground])
    backend._session_runners = {s.session_id: SimpleNamespace(session=s) for s in (foreground, background)}
    invalidate = _session_invalidate(None)
    assert invalidate("b") == 1
    assert background.system_prompt == background._system_prompt_agent == ""
    assert foreground.system_prompt == "old"
    assert invalidate() == 2
    assert foreground.system_prompt == foreground._system_prompt_agent == ""


if __name__ == "__main__":
    if "--backend-worker" in sys.argv:
        _worker()
    else:
        print(json.dumps(_desktop()))
