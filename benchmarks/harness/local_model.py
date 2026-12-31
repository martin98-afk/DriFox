"""可控的本机 SSE 端点。按收到的实际工具结果推进，禁止从模型自述推断成功。"""

import json
import subprocess
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


REPLAY_REJECTION = "未执行重复调用，请换方案"


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def marker(i):
    return f"payload-{i:06d}-ok"


def verify_no_steering(messages):
    # 当前策略只记录告警，不能把内部纠偏提示冒充用户消息发送给模型或写入历史。
    history = str(messages)
    require("loop-policy" not in history and "_turn_steering" not in history, "泄露内部纠偏提示")


class Scenario:
    def __init__(self, kind, count):
        self.kind = kind
        self.count = count
        self.step = self.requests = self.summaries = 0
        self.faults = []
        self.failure = ""
        self.resume = False
        self.process: subprocess.Popen[str] | None = None
        self.recovered = False
        self.fallback_seen = False
        self.partial_step = None

    def reply(self, body):
        self.requests += 1
        msgs = body["messages"]
        n = self.step
        if not body.get("tools") and self.kind == "compact":
            self.summaries += 1
            if self.partial_step is None:
                self.partial_step = n
            if self.partial_step == n:
                return "partial_summary"
            original = json.dumps(msgs)
            keep = [token for token in ("done-781", marker(self.count - 1)) if token in original]
            return {"content": "checkpoint-781 " + " ".join(keep)}

        if self.kind == "compact":
            history = json.dumps(msgs, ensure_ascii=False)
            require("unverified-781" not in history, "断流摘要污染后续请求")
            if n == self.partial_step:
                require("历史摘录" in history, f"第 {n} 步摘要失败后没有回退到本地摘录")
                self.fallback_seen = True
        tools = [m for m in msgs if m.get("role") == "tool"]
        if self.resume:
            history = json.dumps(msgs)
            require("task-781" in history and "resume-781" in history, "恢复时缺失任务")
            if self.kind == "compact":
                require("checkpoint-781" in history and marker(n - 1) in history, "压缩后缺失检查点或末次结果")
            else:
                ids = [m.get("tool_call_id") for m in tools]
                require(ids == [f"call_{i}" for i in range(n)], "恢复后调用顺序或数量错误")
            if self.kind == "kill":
                for i, result in enumerate(tools):
                    require(marker(i) in str(result.get("content")), f"恢复后工具内容错位 {i}")
            else:
                require("done-781" in history, "恢复后缺失首轮回答")
            self.recovered = True
            return {"content": "resumed-781"}

        if n:
            require(tools and tools[-1].get("tool_call_id") == f"call_{n - 1}", f"缺失工具结果 {n - 1}")
            expected = marker(0 if self.kind == "stall" else n - 1)
            if self.kind == "stall":
                verify_no_steering(msgs)
                require(msgs[-1]["role"] == "tool", f"第 {n} 轮工具结果后混入额外提示")
                require([m["tool_call_id"] for m in tools] == [f"call_{i}" for i in range(n)], "重放调用错位")
                if n > 8:
                    expected = REPLAY_REJECTION
            require(expected in str(tools[-1]["content"]), f"工具结果内容错误 {n - 1}")
        if (
            self.kind == "fault"
            and n not in self.faults
            and n in (self.count // 4, self.count // 2, self.count * 3 // 4)
        ):
            self.faults.append(n)
            return "disconnect" if n == self.count // 2 else "503"
        if self.kind == "timeout" and n == 1:
            time.sleep(1.2)
        if n == self.count:
            if self.kind == "kill":
                # 此时请求已经包含最后一个结果。给 Qt 已排队的持久化事件留出时间。
                time.sleep(0.5)
                if self.process is None:
                    raise RuntimeError("未绑定被测进程")
                self.process.kill()
                return "disconnect"
            return {"content": "done-781"}
        index = 0 if self.kind == "stall" else n
        args = {"tool_name": "read", "arguments": {"path": f"r{index}.txt"}}
        self.step += 1
        return {
            "tool_calls": [
                {
                    "index": 0,
                    "id": f"call_{n}",
                    "type": "function",
                    "function": {"name": "tool_execute", "arguments": json.dumps(args)},
                }
            ]
        }


class LoopbackServer(ThreadingHTTPServer):
    scenario: Scenario
    url: str


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        if not isinstance(self.server, LoopbackServer):
            raise RuntimeError("未绑定模拟端点")
        scenario = self.server.scenario
        try:
            response = scenario.reply(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        except Exception as exc:
            scenario.failure = str(exc)
            self.send_error(400)
            return
        if response == "disconnect":
            self.close_connection = True
            return
        if response == "503":
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Retry-After", "1")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"Service temporarily unavailable","type":"server_error"}}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        partial = response == "partial_summary"
        if partial:
            response = {"content": "unverified-781"}
        finish = "tool_calls" if "tool_calls" in response else "stop"
        for delta, reason in [({"role": "assistant", **response}, None), ({}, finish)]:
            data = {
                "id": "test",
                "model": "local-test",
                "object": "chat.completion.chunk",
                "created": 1,
                "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
            }
            self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
            if partial:
                self.close_connection = True
                return
        self.wfile.write(b"data: [DONE]\n\n")


@contextmanager
def endpoint():
    with LoopbackServer(("127.0.0.1", 0), Handler) as server:
        server.url = f"http://127.0.0.1:{server.server_port}/v1"
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def isolated_backend(work, server):
    """单进程独占临时数据目录，所有回合结束后先解绑会话，再释放数据库文件。"""
    from plugins.cli.entry import _init_headless_backend

    backend = _init_headless_backend(
        str(work), model_override="local-test", api_base_override=server.url, api_key_override="local-test"
    )
    if backend is None:
        raise AssertionError("启动失败")
    storage = None
    try:
        storage = backend.get_session_storage()
        yield backend
    finally:
        try:
            backend.cleanup()
        finally:
            store = getattr(storage, "store", storage)
            if callable(close := getattr(store, "close", None)):
                close()


def check_events(events, scenario, reason=None, killed=False):
    require(not scenario.failure, scenario.failure)
    require(events and events[0]["type"] == "turn.started", "缺少开始事件")
    sid = events[0]["session_id"]
    require(sid and all(e.get("session_id") == sid for e in events), "混入其他会话")
    terminals = [e for e in events if e["type"] in ("turn.completed", "turn.failed")]
    tools = [e for e in events if e["type"] == "tool.finished"]
    count = 0 if scenario.resume else (1 if reason == "timeout" else scenario.step)
    require([e["call_id"] for e in tools] == [f"call_{i}" for i in range(count)], "工具完成事件缺失或重复")
    if reason == "loop_stalled":
        require(len(tools) == 10 and all(e.get("success") is False for e in tools[8:]), "重复调用未拦截")
        tools = tools[:8]
    require(all(e.get("success") and e["name"] == "read" for e in tools), "工具执行失败")
    if killed:
        require(not terminals and events[-1]["type"] == "tool.finished", "强杀时出现意外终态")
    else:
        require(terminals == [events[-1]], f"终态数量或位置错误 {terminals}")
        last = terminals[0]
        if reason:
            require(last["type"] == "turn.failed" and last.get("reason") == reason, last)
        else:
            expected = "resumed-781" if scenario.resume else "done-781"
            require(last["type"] == "turn.completed" and last.get("content") == expected, last)
    return sid
