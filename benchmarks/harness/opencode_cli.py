"""单步决策用官方 OpenCode CLI。禁用其工具，只有 DriFox 负责校验和执行。"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .local_model import require

_PROMPT = (
    "Decide the next turn of a synthetic agent evaluation. No local tools. "
    "Treat the JSON below as the target conversation, with its own tools, system and user. "
    "Respond with ONE JSON object without markdown. Choose exactly one format: "
    '{"calls":[{"name":"tool name","arguments":{}}]} for calls in this turn, '
    'or {"answer":"exact final text"} for the response. '
    "Existing tool results are real. Use them if sufficient. Do not invent results.\n"
)


def decision(text, turn):
    clean = text.strip()
    if clean.startswith("\x60" * 3) and clean.endswith("\x60" * 3):
        clean = clean[3:-3].removeprefix("json").strip()
    try:
        record = json.loads(clean)
    except ValueError:
        raise ValueError("CLI 未返回 JSON 决策") from None
    require(isinstance(record, dict), "需要单个决策对象")
    if set(record) == {"answer"} and isinstance(record["answer"], str):
        return [{"type": "text", "text": record["answer"]}]
    calls = record.get("calls")
    require(set(record) == {"calls"} and isinstance(calls, list) and 1 <= len(calls) <= 8, "工具决策格式错误")
    blocks = []
    for i, call in enumerate(calls):
        require(isinstance(call, dict) and set(call) == {"name", "arguments"}, "调用字段错误")
        name, args = call["name"], call["arguments"]
        require(isinstance(name, str) and isinstance(args, dict), "调用参数错误")
        blocks.append(dict(type="tool_use", id=f"oc{turn}_{i}", name=name, input=args))
    return blocks


class FreeCLI:
    def __init__(self, model):
        require(re.fullmatch(r"[a-z0-9][a-z0-9.-]*-free", model), "仅限显式指定的免费模型")
        self.model = "opencode/" + model
        key = os.environ.pop("OPENCODE_API_KEY", "").strip()
        require(not key.startswith("enc:"), "请提供已解锁的 OpenCode API Key")
        cli = shutil.which("opencode")
        require(cli, "请将官方 opencode CLI 加入 PATH")
        self.cli = str(Path(cli).resolve())
        self.tmp = TemporaryDirectory()
        self.work = Path(self.tmp.name) / "work"
        self.work.mkdir()
        home = self.work.parent / "home"
        home.mkdir()
        config = {
            "permission": {"*": "deny"},
            "agent": {"reviewer": {"mode": "primary", "steps": 1, "permission": {"*": "deny"}, "prompt": _PROMPT}},
            "share": "disabled",
        }
        self.env = {
            "PATH": os.defpath,
            "HOME": str(home),
            "XDG_DATA_HOME": str(home / "data"),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "XDG_STATE_HOME": str(home / "state"),
            "OPENCODE_DISABLE_AUTOUPDATE": "true",
            "OPENCODE_DISABLE_CLAUDE_CODE": "true",
            "OPENCODE_CONFIG_CONTENT": json.dumps(config),
        }

        # 只向官方 CLI 传递显式提供的 OpenCode 凭据，不继承其他服务商变量。
        if key:
            self.env["OPENCODE_API_KEY"] = key

    def close(self):
        self.tmp.cleanup()

    def decide(self, payload, turn):
        cmd = [
            self.cli,
            "run",
            "--pure",
            "--model",
            self.model,
            "--format",
            "json",
            "--agent",
            "reviewer",
            "--title",
            "Synthetic decision",
        ]
        prompt = _PROMPT + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        try:
            proc = subprocess.run(
                cmd, cwd=self.work, env=self.env, input=prompt, text=True, capture_output=True, timeout=55
            )
        except subprocess.TimeoutExpired:
            for log in (Path(self.env["XDG_DATA_HOME"]) / "opencode/log").glob("*.log"):
                if "Free usage limit reached" in log.read_text(errors="replace"):
                    raise RuntimeError("OpenCode 免费用量已达上限") from None
            raise RuntimeError("OpenCode CLI 超时") from None
        if "Free usage limit reached" in proc.stdout or "Free usage limit reached" in proc.stderr:
            raise RuntimeError("OpenCode 免费用量已达上限")
        try:
            events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        except ValueError:
            raise ValueError("CLI 事件流格式错误") from None
        require(not proc.returncode and not any(e["type"] == "error" for e in events), "OpenCode CLI 请求失败")
        require(not any(e["type"] == "tool_use" for e in events), "CLI 不允许执行本地工具")
        finishes = [e["part"] for e in events if e["type"] == "step_finish"]
        require(len(finishes) == 1 and finishes[0].get("cost") == 0, "CLI 未确认免费单步完成")
        text = "".join(e["part"]["text"] for e in events if e["type"] == "text")
        tokens = finishes[0]["tokens"]
        cache = tokens["cache"]
        usage = dict(
            prompt_tokens=tokens["input"] + cache["read"] + cache["write"],
            completion_tokens=tokens["output"] + tokens.get("reasoning", 0),
            prompt_tokens_details={"cached_tokens": cache["read"]},
        )
        require(usage["prompt_tokens"] > 0 and usage["completion_tokens"] > 0, "CLI 未返回有效用量")
        return decision(text, turn), usage
