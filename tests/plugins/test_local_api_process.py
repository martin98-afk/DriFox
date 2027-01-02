"""真实桌面/执行进程 + 本机 HTTP/SSE：本地 API 仅交付及取消自己的回合。"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import traceback
from http.server import ThreadingHTTPServer
from pathlib import Path


def _run():
    from drifox_zero import configure
    from tools.eol_guard import write_text_keep_eol
    from tools.fake_llm import _Handler, _MODEL

    data = Path(os.environ["DRIFOX_DATA_DIR"])
    data.mkdir(parents=True, exist_ok=True)

    class Model(_Handler):
        chunks = 40
        interval = 0.05

        def tool_request(self, request):
            users = [m["content"] for m in request["messages"] if m["role"] == "user"]
            for name in ("PUBLIC-FIRST", "API-FIRST", "AFTER-FINISH", "TO-STOP", "KEEP-RUNNING", "COMPETING"):
                if name in str(users[-1]):
                    self.reply = (name + "-") * self.chunks
                    (data / f"model-{name}").touch()
                    return None
            return super().tool_request(request)

    model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    write_text_keep_eol(
        data / "app.config",
        json.dumps(
            {
                "General": {"UseSystemKeyring": False, "SecretMode": "none", "AutoCheckUpdate": False},
                "LLM": {
                    "SelectedModel": "fake",
                    "SavedProviders": {
                        "fake": {
                            "provider": "openai",
                            "provider_name": "openai",
                            "模型名称": _MODEL,
                            "API_URL": f"http://127.0.0.1:{model.server_port}/v1",
                            "API_KEY": "local-test",
                            "认证方式": "bearer",
                        }
                    },
                },
            }
        ),
    )
    configure(Path.cwd(), mode="desktop")
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.process_pool import start_process
    from PyQt5.QtWidgets import QApplication
    from plugins.backend_host.dependencies import bind_desktop
    from plugins.integrations.local_service.api_server import LLMAPIService
    from plugins.integrations.local_service.session_handler import APISessionHandler
    from plugins.qt_frontend.dependencies import backend_connect, dispatch, desktop_lifecycle, shared_history
    from plugins.qt_frontend.dispatch import install_dispatcher
    from importlib import import_module

    app = QApplication([])
    assert app.platformName() == "offscreen"
    install_dispatcher()
    bind_desktop()
    hub = start_process(entry="main.py", flag="--backend-worker", post=dispatch.post, parallel=True)
    assert hub.process.pid != os.getpid()
    handler = APISessionHandler(lambda: None)
    api = LLMAPIService(host="127.0.0.1", port=0)
    pool = bridge = views = token = None
    shared, errors = {}, []
    try:
        assert dispatch.wait_for(lambda: hub.ready, 15000) and desktop_lifecycle.storage_ready()
        LLMAPIService.set_session_handler(handler)
        api.start()
        assert dispatch.wait_for(lambda: api.server is not None and api.server.started, 10000)
        port = api.server.servers[0].sockets[0].getsockname()[1]
        root = CapabilityRegistry.get_instance().build_pool(plugin="frontend-gateway", surface="ui", host=None)
        pool = root.branch("session.command", "session.state", "session.events")
        bridge = import_module("plugins.frontend-gateway.services.protocol").Bridge(pool)
        public_sid = bridge._invoke("session.command", {"action": "open", "title": "公开前端"})["session_id"]
        bridge._invoke(
            "session.command",
            {"action": "send", "session_id": public_sid, "text": "PUBLIC-FIRST", "request_id": "public"},
        )
        assert dispatch.wait_for((data / "model-PUBLIC-FIRST").exists, 15000)

        async def exercise():
            import httpx

            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=25, trust_env=False) as cli:

                async def create(title):
                    response = await cli.post("/sessions", json={"title": title})
                    assert response.status_code == 200, response.text
                    sid = response.json()["session"]["id"]
                    response = await cli.get(f"/sessions/{sid}")
                    assert response.json()["session"]["messages"] == []
                    return sid

                async def chat(sid, text, *, stop=False):
                    events = []
                    async with cli.stream("POST", f"/sessions/{sid}/chat/stream", json={"message": text}) as response:
                        assert response.status_code == 200
                        async for line in response.aiter_lines():
                            if not line.startswith("data: "):
                                continue
                            event = json.loads(line[6:])
                            events.append(event)
                            if stop and event.get("event") == "content" and "stopped_id" not in shared:
                                rid = event["stream_id"]
                                rejected = await cli.post(f"/sessions/{sid}/chat/stream", json={"message": "COMPETING"})
                                assert "正在生成中" in rejected.text
                                stopped = await cli.post("/chat/stop", json={"stream_id": rid})
                                assert stopped.status_code == 200, stopped.text
                                shared["stopped_id"] = rid
                    return events

                denied = await chat(public_sid, "COMPETING")
                assert len(denied) == 1 and "error" in denied[0] and "其他前端" in denied[0]["error"]
                shared["public_denied"] = True
                sid = await create("本地 API")
                shared["sid"] = sid
                events = await chat(sid, "API-FIRST")
                assert events[-1]["content"] == "API-FIRST-" * Model.chunks
                assert events[-1]["ok"] and events[-1]["outcome"] == "success"
                response = await cli.get(f"/sessions/{sid}")
                assert response.json()["session"]["messages"][-1]["content"] == events[-1]["content"]
                shared["first"] = True
                for _ in range(1800):
                    if shared.get("continued"):
                        break
                    await asyncio.sleep(0.01)
                assert shared.get("continued")

                stopped_id = await create("应停止")
                kept_id = await create("不受影响")
                kept_task = asyncio.create_task(chat(kept_id, "KEEP-RUNNING"))
                stopped = await chat(stopped_id, "TO-STOP", stop=True)
                kept = await kept_task
                assert stopped[-1]["event"] == "complete" and not stopped[-1]["ok"]
                assert stopped[-1]["outcome"] == "stopped"
                assert 0 < len(stopped[-1]["content"]) < len("TO-STOP-" * Model.chunks)
                assert kept[-1]["content"] == "KEEP-RUNNING-" * Model.chunks and kept[-1]["ok"]
                assert (await cli.post("/chat/stop", json={"stream_id": shared["stopped_id"]})).status_code == 409
                assert (await cli.delete(f"/sessions/{kept_id}")).status_code == 200
                assert (await cli.get(f"/sessions/{kept_id}")).status_code == 404
                shared["done"] = True

        def run_api():
            try:
                asyncio.run(exercise())
            except BaseException:
                traceback.print_exc()
                errors.append(True)

        threading.Thread(target=run_api, daemon=True).start()
        assert dispatch.wait_for(
            lambda: bool(errors) or bool(shared.get("sid")) and (data / "model-API-FIRST").exists(), 20000
        )
        assert not errors and shared["public_denied"]
        sid = shared["sid"]
        views = backend_connect()
        token = views.command("", "attach", scope_id="local-api-competing-ui")
        views.command(token, "initialize", workdir=str(Path.home()))
        views.command(token, "ensure_deferred_components")
        views.command(token, "restore_history", sid)
        assert not views.command(token, "send_message_to_engine", "COMPETING", _target_session_id=sid)
        assert dispatch.wait_for(lambda: shared.get("first") or bool(errors), 15000)
        assert not errors
        assert not (data / "model-COMPETING").exists()

        # 同一会话真正结算后恢复普通前端的续聊功能。
        views.command(token, "restore_history", sid)
        assert views.command(token, "send_message_to_engine", "AFTER-FINISH", _target_session_id=sid)
        assert dispatch.wait_for((data / "model-AFTER-FINISH").exists, 10000)
        assert dispatch.wait_for(lambda: not views.state(token, "session_removal_busy", sid), 15000)
        history = shared_history().get_session_by_session_id(sid, cache_messages=False)
        assert history["messages"][-1]["content"] == "AFTER-FINISH-" * Model.chunks
        public = bridge._invoke("session.state", {"session_id": public_sid, "query": "snapshot"})
        assert public["messages"][-1]["content"] == "PUBLIC-FIRST-" * Model.chunks
        shared["continued"] = True
        assert dispatch.wait_for(lambda: shared.get("done") or bool(errors), 30000)
        assert not errors and shared["done"]
        print("REAL_LOCAL_API_PASS", flush=True)
    finally:
        api.stop()
        LLMAPIService.set_session_handler(None)
        if token:
            views.command(token, "detach")
        if bridge:
            bridge.close()
        if pool:
            pool.close()
        hub.close()
        model.shutdown()


def test_local_api_cross_frontend_real_worker(tmp_path):
    root = Path(__file__).resolve().parents[2]
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "DRIFOX_DATA_DIR": str(tmp_path / "data"),
        "QT_QPA_PLATFORM": "offscreen",
        "DRIFOX_NO_CODEBUDDY_REFRESH": "1",
        "DRIFOX_SERVO_SWEEP": "0",
        "NO_PROXY": "localhost,127.0.0.1",
        "PYTHONPATH": os.pathsep.join(filter(None, (str(root), str(root / "drifox-zero"), os.environ.get("PYTHONPATH")))),
    }
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
    run = subprocess.run([sys.executable, __file__], cwd=root, env=env, capture_output=True, timeout=110, text=True)
    assert run.returncode == 0, (run.stdout + run.stderr)[-14000:]
    assert "REAL_LOCAL_API_PASS" in run.stdout


if __name__ == "__main__":
    _run()
