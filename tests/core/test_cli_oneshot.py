"""使用本地 SSE 服务验证 CLI 进程、真实事件循环和跨进程会话恢复。"""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def test_cli_stream_resume_fork_and_schema(tmp_path):
    requests = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(data)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = [({"role": "assistant", "content": '{"answer":42}'}, None), ({}, "stop")]
            tool_calls = [
                ("tool_search", {"queries": ["skill"], "top_k": 1}),
                ("tool_execute", {"tool_name": "skill", "arguments": {"name": "drifox-help", "reference": "harness.md"}}),
                ("tool_execute", {"tool_name": "read", "arguments": {"path": "sample.txt"}}),
            ]
            if len(requests) <= len(tool_calls):
                name, arguments = tool_calls[len(requests) - 1]
                function = {"name": name, "arguments": json.dumps(arguments)}
                chunks = [({"role": "assistant", "tool_calls": [
                    {"index": 0, "id": f"call_{len(requests)}", "type": "function", "function": function}
                ]}, None), ({}, "tool_calls")]
            for delta, reason in chunks:
                chunk = {"id": "test", "model": "local-test", "object": "chat.completion.chunk", "created": 1,
                         "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
                self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(__file__).resolve().parents[2]
    project = tmp_path / "project"
    project.mkdir()
    (project / "sample.txt").write_bytes(b"content from target tool")

    def run(prompt, *args, code=0):
        proc = subprocess.run(
            [sys.executable, str(root / "cli.py"), "chat", "-w", str(project), "-z", "-", "--jsonl",
             "--model", "local-test", "--api-base", f"http://127.0.0.1:{server.server_port}/v1",
             "--api-key", "local-test", *args],
            input=prompt, capture_output=True, text=True, encoding="utf-8", cwd=project, timeout=40,
            env={**os.environ, "DRIFOX_DATA_DIR": str(tmp_path / "data"), "QT_QPA_PLATFORM": "offscreen",
                 "PYTHONUTF8": "1", "NO_PROXY": "127.0.0.1,localhost"},
        )
        assert proc.returncode == code, (proc.stdout, proc.stderr[-3000:])
        events = [json.loads(line) for line in proc.stdout.splitlines()]
        return events

    try:
        first = run("第一次提问：请查 DriFox 使用手册")
        assert first[0]["type"] == "turn.started"
        assert first[-1]["type"] == "turn.completed" and first[-1]["content"] == '{"answer":42}'
        assert any(event["type"] == "text.delta" for event in first)
        completed_tools = {e["name"] for e in first if e["type"] == "tool.finished" and e["success"]}
        assert {"tool_search", "skill", "read"} <= completed_tools
        expected_results = ('"reference"', "记录后续回合", "content from target tool")
        for request, expected in zip(requests[1:4], expected_results, strict=True):
            tool_messages = [msg for msg in request["messages"] if msg.get("role") == "tool"]
            assert expected in tool_messages[-1]["content"]
        sid = first[-1]["session_id"]
        second = run("new question", "--resume", sid)
        assert second[-1]["session_id"] == sid
        assert "第一次提问" in json.dumps(requests[-1]["messages"], ensure_ascii=False)
        schema = tmp_path / "schema.json"
        schema.write_bytes(b'{"type":"object","required":["different"]}')
        branch = run("branch question", "--fork", sid, "--output-schema", str(schema), code=1)
        assert branch[-1]["session_id"] != sid and branch[-1]["type"] == "turn.failed"
    finally:
        server.shutdown()
        server.server_close()
