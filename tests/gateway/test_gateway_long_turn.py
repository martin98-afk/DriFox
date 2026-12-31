"""通过真实后台进程验证 IM 工具批次存储、等待进度和最终投递。"""

import asyncio
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import Future
from http.server import ThreadingHTTPServer
from importlib import import_module
from pathlib import Path


def test_revoked_subscription_does_not_block_gateway_shutdown(monkeypatch):
    from unittest.mock import Mock

    from im_services.gateway import GatewayService

    monkeypatch.setattr(GatewayService, "_instance", None)
    service = GatewayService()
    manager = service._manager = Mock()
    first, second = Future(), Future()
    close = Mock()
    service._requests = {first: close, second: Mock(side_effect=PermissionError)}
    service.shutdown()
    close.assert_called_once()
    manager.shutdown.assert_called_once()
    assert first.result(timeout=0) == second.result(timeout=0) == ""
    assert not service._requests


async def test_slow_progress_never_blocks_final_or_timeout(monkeypatch):
    from types import SimpleNamespace

    from drifox_zero.sdk import SendResult
    from im_services.core import delivery

    monkeypatch.setattr(delivery, "_FIRST_PROGRESS", 0.01)
    for slow, failed in (("🤔", False), ("⏳", False), ("⏳", True)):
        pending, cancelled = asyncio.Event(), asyncio.Event()
        queue, future = asyncio.Queue(), Future()

        async def send(platform, chat_id, content):
            if content.startswith(slow):
                pending.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return SendResult(success=True)

        service = SimpleNamespace(_manager=None, _send_message=send)
        queue.put_nowait({"type": "run_started"})
        queue.put_nowait({"type": "tool_finished"})
        task = asyncio.create_task(delivery.deliver(service, "demo", "room", queue, future))
        await asyncio.wait_for(pending.wait(), 1)
        future.set_result({"type": "run_finished", "ok": not failed, "response": "OK", "error": "Request timed out."})
        queue.put_nowait(None)
        result = await asyncio.wait_for(task, 1)
        assert cancelled.is_set()
        if failed:
            assert "模型请求超时" in result and "1 次工具" in result and "/model" in result
        else:
            assert result == "OK"


def _run(data):
    from drifox_zero import configure

    configure(Path.cwd(), mode="desktop")
    from drifox_zero.capabilities.bootstrap import ensure_runtime
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.capabilities.scope import PluginScope
    from drifox_zero.process_pool import start_process
    from drifox_zero.sdk import MessageEvent, SendResult
    from plugins.foundation.infra import dispatch
    from plugins.session_storage.connection import store

    ensure_runtime()
    hub = start_process(entry="main.py", flag="--backend-worker", post=dispatch.post)
    scope = PluginScope("system-im", "services")
    service = import_module("plugins.system-im.services.gateway").GatewayService()
    delivery = import_module("plugins.system-im.services.core.delivery")
    delivery._FIRST_PROGRESS = 0.1
    delivery._PROGRESS_INTERVAL = 0.1
    sent, resumed = [], []
    sending, acknowledge = threading.Event(), threading.Event()

    class Adapter:
        def supports_streaming(self, chat_id):
            return False

        async def send(self, chat_id, content):
            if content == "IM-OK":
                sending.set()
                while not acknowledge.is_set():
                    await asyncio.sleep(0.01)
            sent.append(content)
            return SendResult(success=content != "IM-OK" or sent.count("IM-OK") > 1)

    try:
        assert hub.imports("session.background", "ui")
        service._capabilities = CapabilityRegistry.get_instance().runtime_pool(scope, "system-im", "ui", None)
        service.ensure_started()
        manager = service.get_manager()
        manager.get_adapter = lambda _: Adapter()
        message = MessageEvent(text="读取文件", platform="offline", user_id="user", chat_id="room")
        task = asyncio.run_coroutine_threadsafe(manager._message_handler.handle(message), manager._loop)
        assert dispatch.wait_for((data / "second-request").exists, 10000), sent
        assert scope.defer_reload(lambda: resumed.append(list(sent)))
        sid = manager.session_manager.list_sessions()[0].metadata["chat_session_id"]

        def roles():
            return [m["role"] for m in store().get_full_messages(sid)]

        assert dispatch.wait_for(lambda: roles()[-2:] == ["assistant", "tool"], 5000)
        assert dispatch.wait_for(lambda: any("1 次工具调用" in item for item in sent), 3000)
        # 独立窗口通过实际进程协议打开同一会话，不可替换执行器或吞掉后续消息。
        from plugins.qt_frontend.dependencies import backend_connect

        desktop = backend_connect()
        key = desktop.command("", "attach", scope_id="desktop-view")
        desktop.command(key, "initialize", workdir=str(data))
        events = []
        desktop.subscribe(key, "ui_session_event", lambda target, event: events.append((target, event)))
        restored = desktop.command(key, "restore_history", sid)
        assert desktop.command(key, "select", sid, restored)
        assert desktop.state(key, "runner", sid)["busy"]
        assert desktop.state(key, "worker", sid)["messages"][-1]["role"] == "tool"
        # 窗口关闭路径会调用 cancel_streaming。只能取消自己的任务，不能提前清掉后台槽位。
        desktop.command(key, "cancel_streaming")
        assert desktop.state(key, "session_snapshot", sid)["running"]
        desktop.command(key, "detach")
        key = desktop.command("", "attach", scope_id="desktop-reopened")
        desktop.command(key, "initialize", workdir=str(data))
        desktop.subscribe(key, "ui_session_event", lambda target, event: events.append((target, event)))
        restored = desktop.command(key, "restore_history", sid)
        assert desktop.command(key, "select", sid, restored)
        assert desktop.state(key, "session_snapshot", sid)["running"]
        (data / "resume").touch()
        assert dispatch.wait_for(sending.is_set, 5000)
        assert not resumed
        acknowledge.set()
        assert dispatch.wait_for(task.done, 3000)
        task.result()
        assert sent[0].startswith("🤔") and sent[-1] == "IM-OK"
        assert sent.count("IM-OK") == 1 and resumed == [sent]
        assert dispatch.wait_for(lambda: roles()[-3:] == ["assistant", "tool", "assistant"], 5000)
        assert roles().count("tool") == 1
        assert dispatch.wait_for(lambda: any(e["type"] == "run_finished" for _, e in events), 3000)
        assert all(target == sid and e.get("background_view") for target, e in events)
        assert "".join(e["text"] for _, e in events if e["type"] == "stream_chunk") == "IM-OK"
        assert restored.messages[-1]["content"] == "IM-OK"
        desktop.command(key, "create_session", trigger_hook=False)
        reopened = desktop.command(key, "restore_history", sid)
        assert reopened.messages[-1]["content"] == "IM-OK"
        assert sum(m["role"] == "tool" for m in reopened.messages) == 1

        # 实际跨进程查询、补发，原任务和工具均只执行一次。
        def command(text):
            event = MessageEvent(text=text, platform="offline", user_id="user", chat_id="room")
            future = asyncio.run_coroutine_threadsafe(manager._message_handler.handle(event), manager._loop)
            assert dispatch.wait_for(future.done, 3000)
            future.result()
            return sent[-1]

        before = store().get_full_messages(sid)
        assert sid[:12] in command("/session")
        assert "投递失败" in command("/pending")
        assert command("/resend") == "IM-OK"
        assert "没有待确认" in command("/pending")
        assert command("/last") == "IM-OK"
        assert roles().count("tool") == 1
        assert store().get_full_messages(sid) == before
        route = manager.session_manager.list_sessions()[0]
        manager.session_manager.bind(route, "missing", "默认项目")
        unavailable = command("继续")
        assert "/new" in unavailable, unavailable
        assert "chat_session_id" not in route.metadata
        desktop.command(key, "detach")
    finally:
        acknowledge.set()
        (data / "resume").touch()
        service.shutdown()
        scope.close()
        hub.close()


def test_long_background_turn(tmp_path):
    from tools.eol_guard import write_text_keep_eol
    from tools.fake_llm import _Handler, _MODEL

    root = Path(__file__).resolve().parents[2]
    data = tmp_path / "data"
    data.mkdir()
    write_text_keep_eol(data / "sample.txt", "只读测试")

    class Model(_Handler):
        requests = 0
        reply = "IM-OK"
        chunks = 2

        def tool_request(self, request):
            import time

            Model.requests += 1
            if not any(m["role"] == "tool" for m in request["messages"]):
                return {
                    "index": 0,
                    "id": "test-id",
                    "type": "function",
                    "function": {"name": "read", "arguments": json.dumps({"file_path": str(data / "sample.txt")})},
                }
            (data / "second-request").touch()
            deadline = time.monotonic() + 12
            while not (data / "resume").exists() and time.monotonic() < deadline:
                time.sleep(0.02)

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        provider = {
            "provider": "openai",
            "provider_name": "openai",
            "模型名称": _MODEL,
            "API_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "API_KEY": "local-test",
            "认证方式": "bearer",
        }
        config = {
            "General": {"UseSystemKeyring": False, "SecretMode": "none", "AutoCheckUpdate": False},
            "LLM": {"SelectedModel": "fake", "SavedProviders": {"fake": provider}},
        }
        write_text_keep_eol(data / "app.config", json.dumps(config))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            run = subprocess.run(
                [sys.executable, __file__],
                cwd=root,
                env={
                    **os.environ,
                    "HOME": str(tmp_path),
                    "USERPROFILE": str(tmp_path),
                    "DRIFOX_DATA_DIR": str(data),
                    "QT_QPA_PLATFORM": "offscreen",
                    "DRIFOX_NO_CODEBUDDY_REFRESH": "1",
                    "DRIFOX_SERVO_SWEEP": "0",
                    "NO_PROXY": "localhost,127.0.0.1",
                    "PYTHONPATH": os.pathsep.join(map(str, (root, root / "drifox-zero"))),
                },
                capture_output=True,
                timeout=45,
                text=True,
            )
        finally:
            server.shutdown()
            thread.join(3)
    assert run.returncode == 0, run.stderr[-3500:]
    assert Model.requests == 2


if __name__ == "__main__":
    _run(Path(os.environ["DRIFOX_DATA_DIR"]))
