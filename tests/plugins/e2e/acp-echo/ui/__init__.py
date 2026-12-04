"""DriFox 侧的测试适配器，仅连接随夹具提供的回显进程。"""

import asyncio
import sys
from pathlib import Path
from typing import cast

from acp import PROTOCOL_VERSION, Client, spawn_agent_process
from acp.schema import AgentMessageChunk, TextContentBlock

from app.plugins.sdk import ExternalSubAgentExecutor


class EchoClient:
    def __init__(self):
        self.chunks = []

    async def session_update(self, session_id, update, **kwargs):
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock):
            self.chunks.append(update.content.text)


class EchoExecutor(ExternalSubAgentExecutor):
    def execute_turn(self, messages, model):
        return asyncio.run(self.exchange(messages[-1]["content"]))

    async def exchange(self, text):
        client = EchoClient()
        script = Path(__file__).resolve().parents[1] / "echo_agent.py"
        async with asyncio.timeout(10), spawn_agent_process(cast(Client, client), sys.executable, str(script)) as (conn, _):
            handshake = await conn.initialize(protocol_version=PROTOCOL_VERSION)
            if handshake.protocol_version != PROTOCOL_VERSION:
                raise ValueError("ACP 协议版本不匹配")
            session = await conn.new_session(cwd=str(Path(self.thread_cwd).resolve()), mcp_servers=[])
            response = await conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(text=text)])
            if response.stop_reason != "end_turn":
                raise ValueError(f"ACP 回合提前结束：{response.stop_reason}")
        return "".join(client.chunks)


def register_ui(registry):
    registry.register_subagent_executor("acp-echo", "acp-echo", EchoExecutor)
