"""只转换本基准所用的文本与函数调用，保留 Codex 自己的指令、工具和结果。"""

import json
import uuid

from .cross_clients import MODEL


def _text(parts):
    if isinstance(parts, str):
        return parts
    if not all(p.get("type") in ("input_text", "output_text", "text") for p in parts):
        raise ValueError("只接受文本任务")
    return "\n".join(p["text"] for p in parts)


class Bridge:
    def __init__(self, writer):
        self.writer = writer
        self.names = {}
        self.calls = {}
        self.text = []
        self.sequence = 0
        self.rid = "resp_" + uuid.uuid4().hex

    def translate(self, body) -> dict:
        if body.get("previous_response_id") or not body["stream"]:
            raise ValueError("仅支持完整会话的流式请求")
        tools = []
        for tool in body["tools"]:
            ns = tool["name"] if tool["type"] == "namespace" else None
            for func in tool["tools"] if ns else [tool]:
                if func["type"] != "function":
                    raise ValueError("不支持该工具协议")
                name = (ns + "__" if ns else "") + func["name"]
                self.names[name] = (ns, func["name"])
                fields = {k: v for k, v in func.items() if k in ("description", "parameters", "strict")}
                tools.append(dict(type="function", function=dict(name=name, **fields)))
        messages = []
        if body.get("instructions"):
            messages.append(dict(role="system", content=body["instructions"]))
        for item in body["input"]:
            match item.get("type", "message"):
                case "message":
                    role = item["role"]
                    messages.append(
                        dict(role="system" if role == "developer" else role, content=_text(item["content"]))
                    )
                case "function_call":
                    ns = item.get("namespace")
                    name = (ns + "__" if ns else "") + item["name"]
                    call = dict(
                        type="function", id=item["call_id"], function=dict(name=name, arguments=item["arguments"])
                    )
                    if not messages or messages[-1]["role"] != "assistant":
                        messages.append(dict(role="assistant", content=""))
                    messages[-1].setdefault("tool_calls", []).append(call)
                case "function_call_output":
                    messages.append(dict(role="tool", tool_call_id=item["call_id"], content=_text(item["output"])))
                case _:
                    raise ValueError("未支持的 Responses 输入")
        return dict(
            model=MODEL,
            stream=True,
            messages=messages,
            tools=tools,
            tool_choice=body.get("tool_choice", "auto"),
            parallel_tool_calls=body.get("parallel_tool_calls", True),
        )

    def event(self, kind, **payload):
        data = json.dumps(dict(type=kind, sequence_number=self.sequence, **payload), ensure_ascii=False)
        self.sequence += 1
        self.writer.write(f"event: {kind}\ndata: {data}\n\n".encode())
        self.writer.flush()

    def feed(self, chunk):
        if not self.sequence:
            self.event("response.created", response=dict(id=self.rid, status="in_progress", model=MODEL, output=[]))
        for choice in chunk.get("choices", []):
            delta = choice.get("delta") or {}
            if text := delta.get("content"):
                self.text.append(text)
            for part in delta.get("tool_calls", []):
                idx = part.get("index", 0)
                data = self.calls.setdefault(idx, dict(id="", name="", arguments=""))
                if part.get("id"):
                    data["id"] = part["id"]
                for k in ("name", "arguments"):
                    data[k] += part.get("function", {}).get(k) or ""

    def finish(self, rec):
        if rec.get("model") != MODEL or rec.get("finish") not in ("stop", "tool_calls", "length"):
            raise ValueError("缺失正常上游终态")
        output = []
        if self.text:
            iid = "msg_" + uuid.uuid4().hex
            msg = dict(id=iid, type="message", role="assistant", status="in_progress", content=[])
            self.event("response.output_item.added", output_index=0, item=msg)
            text = "".join(self.text)
            self.event("response.output_text.delta", item_id=iid, output_index=0, content_index=0, delta=text)
            msg.update(status="completed", content=[dict(type="output_text", text=text, annotations=[])])
            self.event("response.output_item.done", output_index=0, item=msg)
            output.append(msg)
        for idx, c in sorted(self.calls.items()):
            ns, name = self.names.get(c["name"], (None, c["name"]))
            item = dict(
                type="function_call",
                id="fc_" + uuid.uuid4().hex,
                call_id=c["id"],
                name=name,
                status="in_progress",
                arguments="",
            )
            if ns:
                item["namespace"] = ns
            self.event("response.output_item.added", output_index=len(output), item=item)
            item.update(status="completed", arguments=c["arguments"])
            self.event("response.output_item.done", output_index=len(output), item=item)
            output.append(item)
        usage = dict(
            input_tokens=rec["input"],
            output_tokens=rec["output"],
            total_tokens=rec["total"],
            input_tokens_details=dict(cached_tokens=rec["cached"] or 0),
            output_tokens_details=dict(reasoning_tokens=rec["reasoning"] or 0),
        )
        if rec["finish"] == "length":
            self.event(
                "response.incomplete",
                response=dict(
                    id=self.rid,
                    status="incomplete",
                    model=MODEL,
                    output=output,
                    usage=usage,
                    incomplete_details={"reason": "max_output_tokens"},
                ),
            )
            return
        self.event(
            "response.completed",
            response=dict(id=self.rid, status="completed", model=MODEL, output=output, usage=usage),
        )
