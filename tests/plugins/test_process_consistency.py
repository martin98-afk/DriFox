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
            return dict(pid=os.getpid(), turns=turns, compact=settings.ui_compact_tool_area.value)
        rid = turns["completed"][0]
        for _ in range(2):
            svc.publish(sid, ev.RUN_FINISHED, dict(request_id=rid, ok=True))
        settings.tool_off_behavior.value = "ask"
        settings.save()
        app_state.set("worker", 2)
        return dict(theme=app_state.get("theme_mode_pref"), compact=settings.ui_compact_tool_area.value)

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
    from plugins.qt_frontend.dependencies import action_queue, backend_connect, base_settings, dispatch, event_bus
    from plugins.tool_backend.execution.tool_permission_controller import ToolPermissionController

    root = Path(os.environ["DRIFOX_DATA_DIR"])
    settings = base_settings()
    settings.secret_mode.value = config.MODE_NONE
    settings.ui_compact_tool_area.value = True
    settings.tool_off_behavior.value = "deny"
    settings.save()
    hub = start_process(entry=__file__, flag="--backend-worker", post=dispatch.post)

    def step(index):
        (root / f"go{index}").touch()
        assert dispatch.wait_for((root / f"done{index}").exists, 15000)
        data = json.loads((root / f"result{index}").read_bytes())
        assert "error" not in data, data
        return data

    try:
        desktop = backend_connect()
        keys = [desktop.command("", "attach", scope_id=scope) for scope in ("A", "B")]
        key = keys[0]
        desktop.command(key, "initialize", workdir=str(Path.home()))
        session = desktop.command(key, "create_session", trigger_hook=False)
        desktop.command(key, "select", session.session_id, session)
        events = []
        event_bus().subscribe("session:turn_ended", lambda event: events.append(event))
        queue = action_queue.get_action_queue()
        settings.set(settings.ui_compact_tool_area, False, save=True)
        app_state.set("theme_mode_pref", "light")
        controller = ToolPermissionController()
        desktop.command(key, "permissions", controller.snapshot())
        controller.close()
        first = step(1)
        assert first["pid"] == hub.process.pid != os.getpid()
        dispatch.wait_for(lambda: len(events) >= 2, 500)
        pending = queue.peek("A")
        compact = json.loads(settings.file.read_bytes())["UI"]["CompactToolArea"]
        second = step(2)
        dispatch.wait_for(lambda: len(events) >= 3 and bool(queue.peek("A")), 1000)
        delivered = []
        queue.drain("A", {"handoff": delivered.append})
        for token in keys:
            desktop.command(token, "detach")
        return dict(
            first=first, second=second, pending=pending, events=events, delivered=delivered,
            remaining=queue.peek("A") + queue.peek("B"), sid=session.session_id, compact=compact,
            saved=json.loads(settings.file.read_bytes())["UI"]["CompactToolArea"],
            behavior=settings.tool_off_behavior.value, worker=app_state.get("worker"),
            theme=json.loads(app_state._state_file().read_bytes()).get("theme_mode_pref"),
        )
    finally:
        hub.close()


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    home = tmp_path_factory.mktemp("desktop")
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), DRIFOX_DATA_DIR=str(home / "data"),
               QT_QPA_PLATFORM="offscreen", DRIFOX_NO_CODEBUDDY_REFRESH="1", DRIFOX_SERVO_SWEEP="0",
               PYTHONPATH=os.pathsep.join(map(str, (root, root / "drifox-zero"))))
    proc = subprocess.run([sys.executable, __file__], env=env, cwd=root, capture_output=True, timeout=70, text=True)
    assert proc.returncode == 0, proc.stderr[-2500:]
    return json.loads(proc.stdout.splitlines()[-1])


def test_only_successful_handoff_crosses_process_boundary(result):
    assert not result["pending"]
    assert not result["remaining"]
    assert all(accepted and not duplicate for _, accepted, duplicate in result["first"]["turns"].values())
    assert result["delivered"] == [dict(expected_session_id=result["sid"], title="交接", content="completed", text="继续")]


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


if __name__ == "__main__":
    if "--backend-worker" in sys.argv:
        _worker()
    else:
        print(json.dumps(_desktop()))
