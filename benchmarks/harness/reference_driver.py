"""仅供隔离的 A/B 回放。应用目录和正式运行时注册表均不安装此插件。"""


class ReferenceLoop:
    id = "benchmark-reference"
    label = "测试基准"

    native_tools = ()

    @staticmethod
    def prepare_input(prepare):
        from contextvars import copy_context
        from threading import Thread

        events = ("UserPromptSubmit", "PreUserMessage", "PostUserMessage")
        Thread(target=copy_context().run, args=(prepare, events), daemon=True).start()

    @staticmethod
    def create_session(config, services):
        return ReferenceSession(config, services)


class ReferenceSession:
    from fox_runtime.inference import project

    project_messages = staticmethod(project)

    def __init__(self, config, services):
        from fox_runtime.inference import InferencePolicy

        self.inference_policy = InferencePolicy()
        from threading import Event

        self.config, self.services = config, services
        self.stopped = Event()

    def start(self):
        from contextvars import copy_context
        from threading import Thread

        Thread(target=copy_context().run, args=(self._run,), daemon=True).start()

    def interrupt(self):
        self.stopped.set()

    dispose = interrupt

    def _run(self):
        import json

        port = self.services
        messages = self.config["messages"]
        error = ""
        try:
            while not (self.stopped.is_set() or port.cancelled()):
                port.hook("PreAssistantMessage", {})
                messages.extend(port.pending())
                port.emit(dict(type="thinking"))
                reply = port.complete(messages, self.config["tools"])
                if reply.get("retry"):
                    continue
                port.emit(dict(type="assistant", **reply))
                port.hook("PostAssistantMessage", {"assistant_response": reply["text"]})
                calls = reply["calls"]
                row = dict(role="assistant", content=reply["text"])
                if reply.get("reasoning"):
                    row["reasoning_content"] = reply["reasoning"]
                messages.append(row)
                if not calls:
                    port.hook("Stop", {"reason": "completed", "last_assistant_message": reply["text"]})
                    pending = port.pending()
                    if not pending:
                        return
                    messages.extend(pending)
                    continue
                row["tool_calls"] = [
                    dict(
                        id=c["id"],
                        type="function",
                        function=dict(name=c["name"], arguments=json.dumps(c["arguments"], ensure_ascii=False)),
                    )
                    for c in calls
                ]
                for call in calls:
                    if self.stopped.is_set() or port.cancelled():
                        return
                    cid = call["id"]
                    before = port.hook("PreToolUse", dict(id=cid))
                    target = before.get("target", call)
                    if reason := before.get("blocked"):
                        result = dict(ok=False, content=reason)
                    else:
                        result = port.invoke(cid, target["name"], target["arguments"])
                        after = port.hook("PostToolUse", dict(id=cid, **result))
                        result["content"] = after.get("content", result["content"])
                    messages.append(dict(role="tool", name=target["name"], tool_call_id=cid, content=result["content"]))
                    port.emit(dict(type="result", id=cid, text=result["content"], ok=result["ok"]))
                    if result.get("end_turn"):
                        return
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        finally:
            port.close(error)


def register(pool):
    pool["runtime.register"](ReferenceLoop())


def install_reference(data):
    from pathlib import Path

    from tools.eol_guard import write_text_keep_eol

    root = data / "plugins" / ReferenceLoop.id
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    write_text_keep_eol(
        manifest,
        '{"name":"benchmark-reference","version":"0.0.1","api_version":2,"type":"user",'
        '"components":{"agent_runtimes":true},"capabilities":[]}',
    )
    module = root / "agent_runtimes" / "reference.py"
    module.parent.mkdir(exist_ok=True)
    write_text_keep_eol(module, Path(__file__).read_text(encoding="utf-8"))
