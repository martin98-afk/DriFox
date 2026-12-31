"""离屏桌面端使用本地 SSE 模型，验证一轮内跨工具请求的自动压缩。"""

from __future__ import annotations

import json
import time

from tools.eol_guard import write_text_keep_eol as write

# 选用允许直接输出正文的提问，工具任务的完成声明可能会被核验插件暂存。
START = "接着上一轮聊聊吧"
IN_FLIGHT = "我先看看当前目录中的文件。"
SEED = "以下为压缩前的历史记录"
SUMMARY = "已记录测试目录，并保留本轮最新的任务信息"
WINDOW = 550_000


def overrides(window):
    return {"openai||fake-llm": {"最大Token": window, "上下文长度": window}}


class ContextRun:
    def __init__(self, project, root):
        self.project = project
        self.data = root / "data"
        self.steps = []

    def wait_for_ui(self, name):
        deadline = time.monotonic() + 10
        while not (self.data / name).is_file():
            if time.monotonic() >= deadline:
                raise TimeoutError(name)
            time.sleep(0.025)

    def configure(self, config, *, window=1_048_576, percent=85):
        config["LLM"]["ModelOverrides"] = overrides(window)
        path = self.data / "plugin_data/system-context/config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        write(
            path,
            json.dumps(
                dict(
                    codex_auto_compact_limit=percent,
                    codex_compact_unit="percent",
                    codex_effective_percent=95,
                    codex_model_summary=True,
                )
            ),
        )

    def tool_request(self, handler, messages):
        body = json.dumps(messages, ensure_ascii=False)
        handler.chunks = 4
        # 续写器也会携带原问题，不能让它的请求覆盖本轮工具结果的验证记录。
        first = messages[0] if messages else {}
        if first.get("role") == "system" and str(first.get("content")).startswith("你是输入框的续写器"):
            handler.reply = "好的"
            return None
        if "对话标题助手" in body or "根据对话生成标题" in body:
            handler.reply = "验证同一轮自动压缩"
        elif "只总结本段已有记录" in body:
            self.steps.append("summary")
            self.wait_for_ui("running")
            handler.reply = SUMMARY
        elif START not in body:
            self.steps.append("seed")
            handler.reply = SEED + " alpha beta gamma delta" * 5100
            handler.prompt_tokens = 12000
        elif "list" not in self.steps:
            self.steps.append("list")
            for piece in (IN_FLIGHT, "然后", "核对", "结果。"):
                handler.send_delta({"content": piece})
                time.sleep(0.08)
            write(self.data / "started", "1")
            self.wait_for_ui("changed")
            handler.prompt_tokens = 342189
            return {
                "index": 0,
                "id": "test_list",
                "type": "function",
                "function": {"name": "list", "arguments": json.dumps({"path": str(self.project)})},
            }
        else:
            tool = any(
                m.get("role") == "tool" and m.get("tool_call_id") == "test_list" and "main.py" in str(m)
                for m in messages
            )
            self.steps.append("continue")
            proof = dict(
                steps=self.steps, summary=SUMMARY in body, old=" alpha beta gamma delta" * 200 in body, tool=tool
            )
            write(self.data / "proof.json", json.dumps(proof))
            handler.reply = "在同一轮中完成了目录检查。"
            handler.prompt_tokens = 14125
        return None


def drive_context(app, root, chat, tm, wait):
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest

    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.qt_frontend.dependencies import plugin_config_store

    box = chat.input_area
    assert chat._get_current_model_config()["最大Token"] == 1_048_576
    for prompt in ("请准备一些测试用的旧记录", START):
        box.insertPlainText(prompt)
        assert box.send_btn.isEnabled()
        QTest.mouseClick(box.send_btn, Qt.LeftButton)
        yield from wait(lambda: chat._is_streaming, "start")
        if prompt == START:
            yield from wait(
                lambda: (root / "data/started").exists()
                and chat._current_assistant_card
                and IN_FLIGHT in chat._current_assistant_card._stream_text_snapshot(),
                "正文已经到达，工具响应尚未结束",
            )
            assert chat._is_streaming
            tm.grab().save(str(root / "stage-in-flight.png"))
            store = plugin_config_store.PluginConfigStore()
            assert store.set_values("system-context", {"codex_auto_compact_limit": "62"})
            cfg = chat.cfg
            cfg.set(cfg.llm_model_overrides, overrides(WINDOW))
            assert chat._get_current_model_config().get("最大Token") == WINDOW
            write(root / "data/changed", "1")
            yield from wait(
                lambda: chat._current_assistant_card and chat._current_assistant_card._context_activity_running(),
                "running",
            )
            yield 200
            tm.grab().save(str(root / "stage-compressing.png"))
            write(root / "data/running", "1")
        yield from wait(lambda: not chat._is_streaming, "finish", 24)
        yield 250
    tm.grab().save(str(root / "stage-context.png"))
    proof = json.loads((root / "data/proof.json").read_bytes())
    current = chat.backend.get_current_session()
    original = current.messages
    ring = chat.context_usage_ring
    # 上下文组件在后端执行，桌面进程只有清单，不能据此判断是否加载。
    desktop = CapabilityRegistry.get_instance().process_pool
    assert desktop is not None, "桌面端没有连接后端"
    components = desktop.channel.call("verify_context_components")
    assert isinstance(components, dict), "后端没有返回组件状态"
    assert components["context_tiers"] == components["budget_resolvers"] == "active", components
    inputs = [m["token_usage"]["input"] for m in original if m.get("token_usage")]
    assert inputs == [12000, 342189, 14125]
    proof.update(
        changed_during_stream=True,
        before=inputs[-2],
        threshold=WINDOW * 62 // 100,
        after=current.last_api_prompt_tokens,
        ring=ring._used_tokens,
        budget=ring._budget_tokens,
        components=components,
    )
    assert any(e.get("kind") == "model" for m in original for e in m.get("_context_activity", []))
    assert ring._budget_tokens == WINDOW * 95 // 100
    assert 14125 <= ring._used_tokens < 20000 and ring._compaction["active"]
    assert current.compaction_cache["active"] and current.last_api_prompt_tokens == 14125
    assert any(SEED in str(m.get("content")) for m in original)
    assert sum(m["role"] == "user" and not m.get("_hook_event") for m in original) == 2
    assert proof["summary"] and not proof["old"] and proof["tool"], proof
    assert proof["steps"] == ["seed", "list", "summary", "continue"], proof
    write(root / "result.json", json.dumps(proof))
