"""Claude Code 的 Messages 文本与工具流映射到同一 Chat Completions 上游。"""

import json

from .cross_bridge import Bridge, _text
from .cross_clients import MODEL


class MessagesBridge(Bridge):
    def translate(self, body) -> dict:
        if not body.get("stream"):
            raise ValueError("只支持 Claude Code 流式请求")
        messages = []
        if body.get("system"):
            messages.append(dict(role="system", content=_text(body["system"])))
        for message in body["messages"]:
            role = message["role"]
            blocks = message["content"]
            if isinstance(blocks, str):
                messages.append(dict(role=role, content=blocks))
                continue
            calls = []
            texts = []
            for block in blocks:
                match block["type"]:
                    case "text":
                        texts.append(block["text"])
                    case "tool_result":
                        messages.append(
                            dict(
                                role="tool", tool_call_id=block["tool_use_id"], content=_text(block.get("content", ""))
                            )
                        )
                    case "tool_use":
                        calls.append(
                            dict(
                                type="function",
                                id=block["id"],
                                function=dict(
                                    name=block["name"],
                                    arguments=json.dumps(block["input"], ensure_ascii=False, separators=(",", ":")),
                                ),
                            )
                        )
                    case _:
                        raise ValueError("非文本或工具内容")
            if texts or calls:
                entry: dict = dict(role=role, content="\n".join(texts))
                if calls:
                    entry["tool_calls"] = calls
                messages.append(entry)
        tools = [
            dict(
                type="function",
                function=dict(name=t["name"], description=t.get("description", ""), parameters=t["input_schema"]),
            )
            for t in body.get("tools", [])
        ]
        request: dict = dict(model=MODEL, stream=True, messages=messages)
        if tools:
            request["tools"] = tools
            choice = body.get("tool_choice", {})
            kind = choice.get("type", "auto")
            if kind == "tool":
                request["tool_choice"] = dict(type="function", function=dict(name=choice["name"]))
            else:
                request["tool_choice"] = {"any": "required", "auto": "auto", "none": "none"}[kind]
            request["parallel_tool_calls"] = not choice.get("disable_parallel_tool_use", False)
        return request

    def event(self, kind, **payload):
        self.sequence += 1
        data = json.dumps(dict(type=kind, **payload), ensure_ascii=False)
        self.writer.write(f"event: {kind}\ndata: {data}\n\n".encode())
        self.writer.flush()

    def feed(self, chunk):
        if not self.sequence:
            self.event(
                "message_start",
                message=dict(
                    id="msg_" + self.rid,
                    type="message",
                    role="assistant",
                    model=MODEL,
                    content=[],
                    stop_reason=None,
                    stop_sequence=None,
                    usage=dict(input_tokens=0, output_tokens=0),
                ),
            )
        super().feed(chunk)

    def finish(self, rec):
        if rec.get("model") != MODEL or not self.sequence or rec.get("error"):
            raise ValueError("上游回执异常")
        reason = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens"}[rec["finish"]]
        index = 0
        if self.text:
            self.event("content_block_start", index=index, content_block=dict(type="text", text=""))
            self.event("content_block_delta", index=index, delta=dict(type="text_delta", text="".join(self.text)))
            self.event("content_block_stop", index=index)
            index += 1
        for _, c in sorted(self.calls.items()):
            self.event(
                "content_block_start",
                index=index,
                content_block=dict(type="tool_use", id=c["id"], name=c["name"], input={}),
            )
            self.event(
                "content_block_delta", index=index, delta=dict(type="input_json_delta", partial_json=c["arguments"])
            )
            self.event("content_block_stop", index=index)
            index += 1
        self.event(
            "message_delta",
            delta=dict(stop_reason=reason, stop_sequence=None),
            usage=dict(input_tokens=rec["input"], output_tokens=rec["output"]),
        )
        self.event("message_stop")
