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
            if len(requests) in (1, 2):
                if len(requests) == 1:
                    tool, args = "read", {"path": "sample.txt"}
                else:
                    tool, args = "skill", {"name": "drifox-help", "reference": "harness.md"}
                function = {"name": "tool_execute", "arguments": json.dumps(
                    {"tool_name": tool, "arguments": args}
                )}
                chunks = [({"role": "assistant", "tool_calls": [
                    {"index": 0, "id": f"call_{tool}", "type": "function", "function": function}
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
    packed = os.environ.get("DRIFOX_TEST_CLI_EXE")
    executable = [str(Path(packed).resolve(strict=True))] if packed else [sys.executable, str(root / "cli.py")]
    project = tmp_path / "project"
    project.mkdir()
    (project / "sample.txt").write_bytes(b"content from target tool")

    def run(prompt, *args, code=0):
        proc = subprocess.run(
            [*executable, "chat", "-w", str(project), "-z", "-", "--jsonl",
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
        first = run("first unique question")
        assert first[0]["type"] == "turn.started"
        assert first[-1]["type"] == "turn.completed" and first[-1]["content"] == '{"answer":42}'
        assert any(event["type"] == "text.delta" for event in first)
        assert any(e["type"] == "tool.finished" and e["name"] == "read" and e["success"] for e in first), [msg.get("content") for msg in requests[2]["messages"] if msg.get("role") == "tool"]
        assert any("content from target tool" in str(msg.get("content")) for msg in requests[1]["messages"]
                   if msg.get("role") == "tool")
        assert any("drifox-cli.exe" in str(msg.get("content")) for msg in requests[2]["messages"]
                   if msg.get("role") == "tool")
        sid = first[-1]["session_id"]
        second = run("new question", "--resume", sid)
        assert second[-1]["session_id"] == sid
        assert "first unique question" in json.dumps(requests[-1]["messages"])
        schema = tmp_path / "schema.json"
        schema.write_bytes(b'{"type":"object","required":["different"]}')
        branch = run("branch question", "--fork", sid, "--output-schema", str(schema), code=1)
        assert branch[-1]["session_id"] != sid and branch[-1]["type"] == "turn.failed"
    finally:
        server.shutdown()
        server.server_close()
